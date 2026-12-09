"""What to call next: one shape for every surface that hands an agent its next call.

Actions, Fix first, the ``get_health`` pillar summaries and the ``get_risk`` PR
directive all carry :class:`ActionCommand`. It lives in a leaf module because
``analysis.health.fix_first`` needs it and ``analysis.actions`` imports
``fix_first`` back.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any


def _value(v: Any) -> str:
    # bool before int: ``True`` is an int too.
    if v is None or isinstance(v, bool):
        return repr(v)
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, Mapping):
        return "{" + ", ".join(f"{_value(str(k))}: {_value(x)}" for k, x in v.items()) + "}"
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(_value(x) for x in v) + "]"
    return json.dumps(str(v), ensure_ascii=False)


def render_call(tool: str, arguments: Mapping[str, Any] | None = None) -> str:
    """``tool(key=value, ...)`` as an agent types it: strings double-quoted, lists
    ``["a", "b"]``, ``True``/``None`` as Python literals, numbers plain."""
    args = ", ".join(f"{k}={_value(v)}" for k, v in (arguments or {}).items())
    return f"{tool}({args})"


@dataclass(frozen=True, slots=True)
class ActionCommand:
    """A way to see more: the MCP call an agent makes, the CLI line a person runs.

    ``tool`` and ``arguments`` are the structured call; ``mcp`` is that call
    rendered by :func:`render_call`. Build one with :meth:`call`.
    """

    purpose: str
    mcp: str | None = None
    cli: str | None = None
    tool: str | None = None
    arguments: Mapping[str, Any] | None = None

    @classmethod
    def call(
        cls,
        purpose: str,
        tool: str,
        arguments: Mapping[str, Any] | None = None,
        *,
        cli: str | None = None,
    ) -> ActionCommand:
        arguments = dict(arguments or {})
        return cls(purpose, render_call(tool, arguments), cli, tool, arguments)

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"purpose": self.purpose, "mcp": self.mcp, "cli": self.cli}
        if self.tool is not None:
            out["tool"] = self.tool
            out["arguments"] = dict(self.arguments or {})
        return out

    def __hash__(self) -> int:
        # ``arguments`` is a dict; the rendered call stands in for it, so equal
        # commands still hash equal and ``Action``/``FixItem`` stay hashable.
        args = render_call("", self.arguments) if self.arguments is not None else None
        return hash((self.purpose, self.mcp, self.cli, self.tool, args))


#: How a ``repowise`` command takes a repository other than the current
#: directory's, by its leading words: the ``--path`` option or a PATH
#: argument. A test holds every entry to the CLI. A command not listed is
#: left as it is (``plugins add`` installs where repowise runs, not into one
#: repository).
_PATH_OPTION = frozenset(
    {"config", "coverage", "evidence", "sources sync", "context", "why", "risk"}
)
_PATH_ARGUMENT = frozenset(
    {
        "update",
        "next",
        "hook",
        "generate",
        "doctor",
        "status",
        "decision",
        "init",
        "dead-code",
        "doc-drift",
        "agents add",
    }
)


def for_member(command: str, path: str | None) -> str:
    """*command* aimed at the workspace member at *path*; unchanged without one.

    *path* is the member's directory relative to the workspace root, so the
    command does what it says when run from there, not to the default repo.
    A command that already names a repository (``--path``, ``--repo``) keeps
    its own.
    """
    words = command.split()
    if not path or len(words) < 2 or words[0] != "repowise":
        return command
    if "--path" in words or "--repo" in words:
        return command
    keys = (" ".join(words[1:3]), words[1])
    key = next((k for k in keys if k in _PATH_OPTION or k in _PATH_ARGUMENT), None)
    if key is None:
        return command
    import shlex

    quoted = shlex.quote(path)
    if key in _PATH_ARGUMENT:
        return f"{command} {quoted}"
    head, sep, tail = command.partition(" -- ")
    return f"{head} --path {quoted}{sep}{tail}"


def view_for_member(view: dict[str, Any], path: str | None) -> dict[str, Any]:
    """An actions view with every row's ``command`` run through :func:`for_member`;
    *view* itself without a *path*."""
    if not path:
        return view
    horizons = {
        name: {
            **horizon,
            "actions": [
                {**a, "command": for_member(a["command"], path)} if a.get("command") else a
                for a in horizon.get("actions") or []
            ],
        }
        for name, horizon in (view.get("horizons") or {}).items()
    }
    return {**view, "horizons": horizons}
