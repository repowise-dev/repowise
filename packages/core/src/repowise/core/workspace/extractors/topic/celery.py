"""Celery tasks: task decorators as consumers, send_task / .delay() / .apply_async() as providers.

A task decorated with ``@app.task(name="...")`` or ``@shared_task(name="...")``
is a ``ROUTE_REGISTRATION`` consumer on that explicit name, carrying its
default ``<module>.<function>`` path in ``meta["task_path"]`` so matching joins
callers using ``.delay()`` / ``.apply_async()`` on the imported symbol. A task
without an explicit ``name=`` is a ``NAME_CONVENTION`` consumer of
``<module>.<function>``.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from repowise.core.workspace.contracts import TOPIC_KIND_QUEUE
from repowise.core.workspace.origins import ContractOrigin

from ..base import line_at
from ..calls import call_arguments, call_sites
from ..langs import PYTHON
from ..strings import Arg
from .dialect import TopicCall, topic_contract

if TYPE_CHECKING:
    from repowise.core.workspace.contracts import Contract

    from ..base import ScanContext

_BROKER = "celery"

_SEND_TASK_CALLS = (
    TopicCall(
        head=re.compile(r"\.\s*send_task\s*\("),
        role="provider",
        label="send_task",
        extensions=PYTHON,
        name=Arg(keys=("name",), pos=0),
        kind=TOPIC_KIND_QUEUE,
        origin=ContractOrigin.CLIENT_CALL,
        requires=("send_task",),
    ),
)

_TASK_DECORATOR_RE = re.compile(
    r"^[ \t]*@(?P<dec>(?:shared_task|[\w.]+\.task))\s*(?P<paren>\()?",
    re.M,
)
_DEF_RE = re.compile(r"^[ \t]*(?:async\s+)?def\s+(?P<name>[A-Za-z_]\w*)\s*\(", re.M)
_NAME_KW_RE = re.compile(r"""\bname\s*=\s*['"](?P<name>[^'"]+)['"]""")

_FROM_IMPORT_RE = re.compile(r"^[ \t]*from\s+(?P<mod>[\w.]+)\s+import\s+(?P<names>[^\n#]+)", re.M)
_PLAIN_IMPORT_RE = re.compile(r"^[ \t]*import\s+(?P<names>[^\n#]+)", re.M)
_DELAY_CALL_RE = re.compile(r"(?<![\w.])(?P<target>[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)\s*\.\s*(?P<method>delay|apply_async)\s*\(")


def _module_from_path(rel_path: str) -> str:
    path = rel_path.replace("\\", "/")
    if path.endswith(".py"):
        path = path[:-3]
    if path.endswith("/__init__"):
        path = path[:-9]
    parts = [p for p in path.split("/") if p]
    if len(parts) > 1 and parts[0] == "src":
        parts = parts[1:]
    return ".".join(parts)


def _imported_symbols(content: str) -> tuple[dict[str, str], dict[str, str]]:
    """Return ``(symbol_map, module_map)`` from top-level Python imports."""
    symbols: dict[str, str] = {}
    modules: dict[str, str] = {}
    for m in _FROM_IMPORT_RE.finditer(content):
        mod = m.group("mod").lstrip(".")
        for item in m.group("names").split(","):
            item = item.strip().strip("()")
            if not item or item == "*":
                continue
            parts = item.split()
            if len(parts) == 3 and parts[1] == "as":
                orig, local = parts[0], parts[2]
            else:
                orig = local = parts[0]
            if mod:
                symbols[local] = f"{mod}.{orig}"
                modules[local] = f"{mod}.{orig}"
            else:
                symbols[local] = orig
                modules[local] = orig
    for m in _PLAIN_IMPORT_RE.finditer(content):
        for item in m.group("names").split(","):
            item = item.strip()
            if not item:
                continue
            parts = item.split()
            if len(parts) == 3 and parts[1] == "as":
                mod, alias = parts[0], parts[2]
            else:
                mod = alias = parts[0]
            modules[alias] = mod
    return symbols, modules


def _extract_decorators(ctx: ScanContext, module: str) -> tuple[list[Contract], dict[str, str]]:
    out: list[Contract] = []
    local_tasks: dict[str, str] = {}
    content = ctx.content
    for m in _TASK_DECORATOR_RE.finditer(content):
        offset = m.start()
        if ctx.comment_only_line(line_at(content, offset)):
            continue
        explicit_name: str | None = None
        search_from = m.end()
        if m.group("paren"):
            args_text = call_arguments(content, m.end() - 1)
            if args_text is not None:
                joined = ", ".join(args_text)
                kw = _NAME_KW_RE.search(joined)
                if kw:
                    explicit_name = kw.group("name")
                # Advance past closing paren of decorator
                depth = 1
                idx = m.end()
                while idx < len(content) and depth > 0:
                    ch = content[idx]
                    if ch == "(":
                        depth += 1
                    elif ch == ")":
                        depth -= 1
                    idx += 1
                search_from = idx
        def_match = _DEF_RE.search(content, search_from)
        if not def_match:
            continue
        # Ensure only whitespace, comments, or other decorators sit between this decorator and def
        between = content[search_from : def_match.start()]
        if any(
            line.strip() and not line.strip().startswith(("@", "#"))
            for line in between.splitlines()
        ):
            continue
        func_name = def_match.group("name")
        default_path = f"{module}.{func_name}" if module else func_name
        if explicit_name:
            extra: dict[str, str | bool] = {}
            if default_path and default_path != explicit_name:
                extra["task_path"] = default_path
            out.append(
                topic_contract(
                    ctx,
                    name=explicit_name,
                    broker=_BROKER,
                    kind=TOPIC_KIND_QUEUE,
                    role="consumer",
                    label=f"@{m.group('dec')}",
                    origin=ContractOrigin.ROUTE_REGISTRATION,
                    offset=offset,
                    **extra,
                )
            )
            local_tasks[func_name] = explicit_name
        else:
            out.append(
                topic_contract(
                    ctx,
                    name=default_path,
                    broker=_BROKER,
                    kind=TOPIC_KIND_QUEUE,
                    role="consumer",
                    label=f"@{m.group('dec')}",
                    origin=ContractOrigin.NAME_CONVENTION,
                    offset=offset,
                )
            )
            local_tasks[func_name] = default_path
    return out, local_tasks


def _resolve_target(
    target: str,
    symbols: dict[str, str],
    modules: dict[str, str],
    local_tasks: dict[str, str],
) -> str | None:
    if target in local_tasks:
        return local_tasks[target]
    if target in symbols:
        return symbols[target]
    if "." in target:
        head, tail = target.split(".", 1)
        if head in modules:
            return f"{modules[head]}.{tail}"
        for mod_name in modules.values():
            if target.startswith(mod_name + "."):
                return target
    return None


class CeleryDialect:
    name = _BROKER
    extensions = PYTHON
    requires = ("celery", "shared_task", ".delay(", "apply_async", "send_task")

    def extract(self, ctx: ScanContext) -> list[Contract]:
        content = ctx.content
        module = _module_from_path(ctx.rel_path)
        out: list[Contract] = []
        local_tasks: dict[str, str] = {}

        if "shared_task" in content or ".task" in content:
            dec_contracts, local_tasks = _extract_decorators(ctx, module)
            out.extend(dec_contracts)

        if "send_task" in content:
            for call, args, match, strings in call_sites(ctx, _SEND_TASK_CALLS):
                names, _ = strings.resolve(args, call.name)
                for name in names:
                    if name:
                        out.append(
                            topic_contract(
                                ctx,
                                name=name,
                                broker=_BROKER,
                                kind=TOPIC_KIND_QUEUE,
                                role="provider",
                                label=call.label,
                                origin=ContractOrigin.CLIENT_CALL,
                                offset=match.start(),
                            )
                        )

        if ".delay(" in content or "apply_async" in content:
            symbols, modules = _imported_symbols(content)
            for m in _DELAY_CALL_RE.finditer(content):
                target = m.group("target")
                resolved = _resolve_target(target, symbols, modules, local_tasks)
                if not resolved:
                    continue
                out.append(
                    topic_contract(
                        ctx,
                        name=resolved,
                        broker=_BROKER,
                        kind=TOPIC_KIND_QUEUE,
                        role="provider",
                        label=m.group("method"),
                        origin=ContractOrigin.CLIENT_CALL,
                        offset=m.start(),
                    )
                )
        return out


CELERY = CeleryDialect()

__all__ = ["CELERY"]
