"""ASP.NET (C#) HTTP provider dialect.

Covers:

* attribute routing — ``[HttpGet("path")]`` or ``[HttpGet] [Route("path")]``
  stitched onto the class ``[RoutePrefix("api/users")]`` or ``[Route("api/users")]``
  prefix;
* parameterless attributes — ``[HttpPost]`` whose route is the class prefix;
* tilde prefix overrides — ``[Route("~/healthz")]`` ignoring class prefix;
* an inherited class route — a controller with no ``[Route]`` of its own
  serves under the nearest base class's (``[Route("[controller]")]`` on a
  shared base, in another file), as ASP.NET Core's application model reads it;
* route tokens — ``[controller]`` (the class name without ``Controller``),
  ``[action]`` (the method name without ``Async``, or its ``[ActionName]``)
  and ``[area]`` (the class's ``[Area]``), replaced per action;
* minimal APIs — ``app.MapGet("/users", ...)``, prefix-stitched onto the
  ``MapGroup`` chain the receiver is bound to rather than onto a class route.

The minimal-API shape is recognised by ``ingestion.framework_routes``, shared
with the graph-edge builder that reads the same call for its handler argument.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from typing import TYPE_CHECKING

from repowise.core.analysis.security.masking import mask_comments_and_strings, mask_dialect
from repowise.core.ingestion.framework_routes import aspnet_groups, aspnet_routes

from ..base import line_at
from ..calls import code_matches, outside_comments
from ..langs import CSHARP
from ..strings import match_paren
from .dialect import build_provider_contract
from .mounts import compose_prefix, declare_mount, declared_mount, group_prefixes

if TYPE_CHECKING:
    from collections.abc import Mapping

    from repowise.core.workspace.contracts import Contract

    from ..base import ScanContext

# A class, record or struct declaration on the masked code: its name (group 1)
# and the first type it derives from (group 2, generic arguments left off).
_CLASS_DECL_RE = re.compile(
    r"""(?:^|(?<=\]))[ \t]*"""
    r"""(?:(?:public|private|protected|internal|abstract|sealed|static|partial|unsafe|new|file)\s+)*"""
    r"""(?:record\s+(?:class|struct)|class|record|struct)\s+(\w+)\s*(?:<[^<>{;]*(?:<[^<>{;]*>[^<>{;]*)*>)?\s*"""
    r"""(?:\([^(){;]*\))?\s*(?::\s*(?:global::)?([\w.]+))?""",
    re.MULTILINE,
)

# A class route; ``[Route("")]`` is one too, and stops a base class's applying.
_ROUTE_PREFIX_RE = re.compile(
    r"""\b(?:RoutePrefix|Route)\s*\(\s*(?:template\s*[=:]\s*)?['"]([^'\"]*)['"]""",
    re.IGNORECASE,
)

# Action-level HTTP verb: [HttpGet], [HttpPost("path", Name = "n")], [HttpGet, Route("path")].
# Anchored to attribute context: must immediately follow an opening bracket '[' or comma ','.
# Group 2 is the argument list's paren, group 3 a literal path argument.
_ASPNET_VERB_ATTR_RE = re.compile(
    r"""(?<=[\[,])\s*Http(Get|Post|Put|Delete|Patch)\b"""
    r"""(?:(\s*\()\s*(?:template\s*[=:]\s*)?(?:['"]([^'"]*)['"])?)?""",
    re.IGNORECASE,
)

# Action-level [Route("path")] in an attribute list
_ASPNET_ACTION_ROUTE_RE = re.compile(
    r"""\bRoute\s*\(\s*(?:template\s*[=:]\s*)?['"]([^'"]+)['"]""",
    re.IGNORECASE,
)

# A minimal-API group, and a call chained on another. The lookbehind keeps a long
# word (an embedded base64 string) from being rescanned from each of its letters. A prefix
# built from parts is not read.
_MAP_GROUP_RE = re.compile(
    r"""(?<!\w)(?P<receiver>\w*)\s*\.\s*MapGroup\s*(?P<paren>\()\s*(?P<verbatim>@?)"(?P<prefix>(?:[^"\\]|\\.)*)"\s*[,)]"""
)
_CHAINED_CALL_RE = re.compile(r"\s*\.\s*(?P<name>\w+)\s*(?:<[^()]*>\s*)?(?P<paren>\()")

_AREA_RE = re.compile(r"""\bArea\s*\(\s*['"]([^'"]+)['"]""", re.IGNORECASE)
_ACTION_NAME_RE = re.compile(r"""\bActionName\s*\(\s*['"]([^'"]+)['"]""", re.IGNORECASE)
# Any [Route]/[RoutePrefix] or [ActionName] attribute, literal argument or not.
_ANY_ROUTE_RE = re.compile(r"\b(?:RoutePrefix|Route)\s*\(", re.IGNORECASE)
_ANY_ACTION_NAME_RE = re.compile(r"\bActionName\s*\(", re.IGNORECASE)
# The method an action's attribute block sits on: its name before the parameter list.
_METHOD_NAME_RE = re.compile(r"""\b(\w+)\s*(?:<[^<>(){};]*(?:<[^<>(){};]*>)*[^<>(){};]*>)?\s*\(""")
# ASP.NET Core's route tokens, read without regard to case.
_TOKEN_RE = re.compile(r"\[(controller|action|area)\]", re.IGNORECASE)

#: Mount key of a class's route and base type, repo-wide: ``base \t route``,
#: the route :data:`_NO_ROUTE` when the class declares none.
_CLASS_KEY = "aspnet-class:"
_NO_ROUTE = "\x01"
#: Base classes followed at most, past which the route reads as unknown.
_MAX_BASES = 16


def _attribute_blocks(code: str) -> list[tuple[int, int]]:
    """The ``[...]`` runs of *code* (comments and strings blanked, offsets kept):
    outermost brackets, with lists separated only by whitespace merged, so
    ``[HttpGet]`` and ``[Route("x")]`` on the lines above an action are one block.
    """
    blocks: list[tuple[int, int]] = []
    depth = start = 0
    for i, ch in enumerate(code):
        if ch == "[":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "]" and depth:
            depth -= 1
            if depth:
                continue
            if blocks and not code[blocks[-1][1] : start].strip():
                blocks[-1] = (blocks[-1][0], i + 1)
            else:
                blocks.append((start, i + 1))
    return blocks


class _Class:
    """A class declaration: where it starts and its body ends, its name, the type
    it derives from, and its own attribute block (``None`` when it has none)."""

    __slots__ = ("base", "block", "end", "name", "offset")

    def __init__(self, offset: int, end: int, name: str, base: str, block: str | None) -> None:
        self.offset, self.end, self.name, self.base, self.block = offset, end, name, base, block

    @property
    def route(self) -> str | None:
        """The class's own ``[Route]`` or ``[RoutePrefix]`` template, None without one."""
        found = _ROUTE_PREFIX_RE.search(self.block) if self.block else None
        return found.group(1).rstrip("/") if found else None

    @property
    def route_unreadable(self) -> bool:
        """Whether the class declares a route this cannot read (a constant's):
        it still replaces any base class's route."""
        return self.route is None and bool(self.block and _ANY_ROUTE_RE.search(self.block))


def _classes(content: str, code: str, blocks: list[tuple[int, int]]) -> list[_Class]:
    """The file's class declarations in order, each with the attribute block
    directly above it."""
    ends = {end: start for start, end in blocks}
    out: list[_Class] = []
    for m in _CLASS_DECL_RE.finditer(code):
        # The block the declaration follows, with only whitespace between.
        at = m.start()
        while at > 0 and code[at - 1].isspace():
            at -= 1
        start = ends.get(at)
        block = content[start:at] if start is not None else None
        base = (m.group(2) or "").rpartition(".")[2]
        out.append(_Class(m.start(), _body_end(code, m.end()), m.group(1), base, block))
    return out


def _body_end(code: str, at: int) -> int:
    """Where the body opened at the first ``{`` from *at* closes; *at* when a
    ``;`` comes first (a record with no body) or the braces never close."""
    opened = code.find("{", at)
    if opened < 0 or code.find(";", at, opened) >= 0:
        return at
    depth = 0
    for i in range(opened, len(code)):
        if code[i] == "{":
            depth += 1
        elif code[i] == "}":
            depth -= 1
            if depth == 0:
                return i
    return at


def _class_entries(classes: list[_Class]) -> dict[str, str]:
    """Mount entries for each class's base type and own route (:data:`_CLASS_KEY`);
    unreadable for a route this cannot read or a name the file declares twice
    differently (two namespaces' ``BaseApi``)."""
    values: dict[str, set[str | None]] = {}
    for cls in classes:
        route = cls.route
        value = (
            None if cls.route_unreadable else f"{cls.base}\t{_NO_ROUTE if route is None else route}"
        )
        values.setdefault(cls.name, set()).add(value)
    out: dict[str, str] = {}
    for name, seen in values.items():
        out.update(declare_mount(_CLASS_KEY + name, next(iter(seen)) if len(seen) == 1 else None))
    return out


def _class_prefix(cls: _Class, mounts: Mapping[str, str]) -> str | None:
    """The route *cls* serves its actions under: its own, else the nearest base
    class's that declares one (another file's, through the repo-wide map), else
    ``""``. ``None`` when a base on the way is declared twice with different
    routes or bases: which one this class derives from is not readable here.

    Ceiling: base classes are matched by simple name, so two same-named classes
    that disagree refuse rather than guess; a namespace-aware lookup would
    settle them.
    """
    route = cls.route
    if route is not None or cls.route_unreadable:
        return route
    base, seen = cls.base, {cls.name}
    while base and base not in seen and len(seen) <= _MAX_BASES:
        seen.add(base)
        declared, value = declared_mount(mounts, _CLASS_KEY + base)
        if not declared:
            return ""  # a framework or library base: no route of the repo's
        if value is None:
            return None
        base, _, inherited = value.partition("\t")
        if inherited != _NO_ROUTE:
            return inherited
    # Out of bases: no route to inherit. A cycle or too deep a chain: unknown.
    return "" if not base else None


def _enclosing(classes: list[_Class], pos: int) -> _Class | None:
    """The innermost class whose body holds *pos*: a class nested before an
    action in its controller does not take the action."""
    inside = [c for c in classes if c.offset < pos < c.end]
    return inside[-1] if inside else None


def _controller_name(name: str) -> str:
    """What ``[controller]`` stands for: *name* without a ``Controller`` suffix in
    any case, as ASP.NET Core reads it."""
    return (
        name[: -len("Controller")]
        if name.lower().endswith("controller") and len(name) > 10
        else name
    )


def _action_name(code: str, block: str, block_end: int) -> str | None:
    """The action name ``[action]`` stands for: the ``[ActionName]`` in *block*,
    else the method declared after it, ``Async`` left off as ASP.NET Core does."""
    named = _ACTION_NAME_RE.search(block)
    if named or _ANY_ACTION_NAME_RE.search(block):
        return named.group(1) if named else None
    head = re.split(r"[{;]|=>", code[block_end:], maxsplit=1)[0]
    found = _METHOD_NAME_RE.search(head)
    if not found:
        return None
    name = found.group(1)
    return name.removesuffix("Async") or name


def _replace_tokens(template: str, values: Mapping[str, str | None]) -> str | None:
    """*template* with each route token replaced; None when one has no value."""
    missing = False

    def sub(m: re.Match[str]) -> str:
        nonlocal missing
        value = values.get(m.group(1).lower())
        if value is None:
            missing = True
            return m.group(0)
        return value

    out = _TOKEN_RE.sub(sub, template)
    return None if missing else out


def _block_at(blocks: list[tuple[int, int]], pos: int) -> tuple[int, int] | None:
    """The attribute block holding *pos*, None outside every block."""
    idx = bisect_right(blocks, (pos, float("inf"))) - 1
    if idx >= 0 and blocks[idx][0] <= pos < blocks[idx][1]:
        return blocks[idx]
    return None


def _chained_groups(content: str, code: str, prefixes: Mapping[str, str]) -> dict[int, str]:
    """The prefix of each call chained on a ``MapGroup(...)``, by its opening paren."""
    out: dict[int, str] = {}
    for m in _MAP_GROUP_RE.finditer(content):
        paren = m.start("paren")
        outer = out.get(paren, prefixes.get(m.group("receiver"), ""))
        literal = m.group("prefix")
        if not m.group("verbatim"):
            if re.search(r"\\[^\\\"']", literal.replace("\\\\", "")):
                continue  # an escape that stands for another character, as ``\u0076`` does
            literal = re.sub(r"\\(.)", r"\1", literal)
        prefix = compose_prefix(outer, literal)
        while (close := match_paren(code, paren)) != -1:
            link = _CHAINED_CALL_RE.match(code, close + 1)
            if link is None:
                break
            paren = link.start("paren")
            out[paren] = prefix
            if link.group("name") == "MapGroup":
                break
    return out


def _compose_aspnet_path(prefix: str, action_path: str) -> str:
    if action_path.startswith("~"):
        # Absolute route override in ASP.NET Web API / MVC
        return action_path.lstrip("~").lstrip("/")
    if prefix and action_path:
        return prefix.rstrip("/") + "/" + action_path.lstrip("/")
    if prefix:
        return prefix
    return action_path


class AspNetDialect:
    name = "aspnet"
    extensions = CSHARP
    # `[HttpGet(...)]` and `.MapGet(...)`, read without regard to case.
    requires = ("Http", "http", "HTTP", "MapGet", "MapPost", "MapPut", "MapDelete", "MapPatch")

    # The repo-wide pass reads every file declaring a type: a base class
    # between a controller and the one with the route may name neither.
    mount_requires = ("class", "record", "struct")

    def collect_mounts(self, ctx: ScanContext) -> dict[str, str]:
        """Each class's base type and own route, for a controller in another
        file that inherits its route."""
        code = _masked(ctx)
        return _class_entries(_classes(ctx.content, code, _attribute_blocks(code)))

    def extract(self, ctx: ScanContext) -> list[Contract]:
        content = ctx.content
        code = _masked(ctx)
        blocks = _attribute_blocks(code)
        classes = _classes(content, code, blocks)
        out: list[Contract] = []

        # Action method attribute routing
        for m in code_matches(ctx, _ASPNET_VERB_ATTR_RE):
            path_raw = self._action_path(ctx, code, blocks, classes, m)
            if not path_raw:
                continue
            c = build_provider_contract(
                ctx,
                method=m.group(1).upper(),
                path_raw=path_raw,
                framework="aspnet",
                line=line_at(content, m.start()),
            )
            if c is not None:
                out.append(c)

        # Minimal API — the prefix comes from the MapGroup chain its receiver
        # is bound to, not from a class [Route(...)].
        prefixes = group_prefixes(aspnet_groups(content))
        chained = _chained_groups(content, code, prefixes)
        for route in outside_comments(ctx, aspnet_routes(content)):
            c = build_provider_contract(
                ctx,
                method=route.verb,
                path_raw=compose_prefix(
                    chained.get(route.paren_offset, prefixes.get(route.receiver or "", "")),
                    route.path or "",
                ),
                framework="aspnet-minimal",
                line=line_at(content, route.offset),
                handler=route.handler,
            )
            if c is not None:
                out.append(c)

        return out

    @staticmethod
    def _action_path(
        ctx: ScanContext,
        code: str,
        blocks: list[tuple[int, int]],
        classes: list[_Class],
        m: re.Match[str],
    ) -> str | None:
        """The route template of the action whose verb attribute *m* is, with
        the class route stitched on and tokens replaced; None when unreadable."""
        span = _block_at(blocks, m.start())
        block = "" if span is None else ctx.content[span[0] : span[1]]
        action_path = None if span is None else _action_template(block, m)
        if span is None or action_path is None:
            return None
        cls = _enclosing(classes, m.start())
        # An absolute template (``~/healthz``) ignores the class route, read or not.
        absolute = action_path.startswith("~")
        prefix = "" if cls is None or absolute else _class_prefix(cls, ctx.mounts)
        if prefix is None:
            return None
        path_raw = _compose_aspnet_path(prefix, action_path)
        if "[[" in path_raw or "]]" in path_raw:
            return None  # an escaped bracket is literal there; not read
        if not path_raw or not _TOKEN_RE.search(path_raw):
            return path_raw
        return _replace_tokens(path_raw, _token_values(cls, code, block, span[1]))


def _action_template(block: str, m: re.Match[str]) -> str | None:
    """The action's own template: the verb's literal argument, else the block's
    ``[Route]``, else ``""``; None for a constant or expression argument, whose
    path is not readable here."""
    paren, inline_path = m.group(2), m.group(3)
    if paren and inline_path is None:
        return None
    if inline_path is not None:
        return inline_path
    route_match = _ASPNET_ACTION_ROUTE_RE.search(block)
    return route_match.group(1) if route_match else ""


def _token_values(
    cls: _Class | None, code: str, block: str, block_end: int
) -> dict[str, str | None]:
    """What ``[controller]``, ``[action]`` and ``[area]`` stand for in the action
    whose attribute *block* ends at *block_end*; None where nothing says."""
    area = _AREA_RE.search(cls.block) if cls is not None and cls.block else None
    return {
        "controller": None if cls is None else _controller_name(cls.name),
        "action": _action_name(code, block, block_end),
        "area": area.group(1) if area else None,
    }


def _masked(ctx: ScanContext) -> str:
    """*ctx*'s code with comments and strings blanked, offsets kept."""
    return mask_comments_and_strings(
        ctx.content, strings=True, hash_comments=False, **mask_dialect(ctx.suffix)
    )
