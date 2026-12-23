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
        "health",
        "decision",
        "init",
        "dead-code",
        "doc-drift",
        "agents add",
    }
)
#: Commands whose own arguments are files read from the current directory:
#: for a member they are named from the workspace root too.
_FILE_ARGS = frozenset({"coverage add"})


def for_member(command: str, path: str | None) -> str:
    """*command* aimed at the workspace member at *path*; unchanged without one.

    *path* is the member's directory relative to the workspace root, so the
    command does what it says when run from there, not to the default repo.
    A command that already names a repository (``--path``, ``--repo``) keeps
    its own, and so does a member at the root itself (``.``).
    """
    words = command.split()
    key = _repo_key(words) if path and path != "." else None
    if key is None:
        return command
    from repowise.core.test_runners.packages import quote_arg

    if key in _PATH_ARGUMENT:
        return f"{command} {quote_arg(path)}"
    if " ".join(words[1:3]) in _FILE_ARGS:
        command = " ".join([*words[:3], *(_under(w, path) for w in words[3:])])
    head, sep, tail = command.partition(" -- ")
    return f"{head} --path {quote_arg(path)}{sep}{tail}"


def _repo_key(words: list[str]) -> str | None:
    """The table entry a ``repowise`` command's *words* match, or ``None`` for
    another program, an unlisted command or one that names its repository."""
    if len(words) < 2 or words[0] != "repowise" or "--path" in words or "--repo" in words:
        return None
    keys = (" ".join(words[1:3]), words[1])
    return next((k for k in keys if k in _PATH_OPTION or k in _PATH_ARGUMENT), None)


def _under(word: str, path: str) -> str:
    """A file argument *word* (maybe quoted) named from the workspace root; a flag as is."""
    if word.startswith("-"):
        return word
    import posixpath

    quote = word[0] if len(word) > 1 and word[0] == word[-1] and word[0] in "'\"" else ""
    inner = word[1:-1] if quote else word
    return f"{quote}{posixpath.join(path, inner)}{quote}"


def view_for_member(view: dict[str, Any], path: str | None) -> dict[str, Any]:
    """An actions view with every row's ``command`` and ``commands[].cli`` run
    through :func:`for_member`; *view* itself without a *path*."""
    if not path:
        return view

    def row(a: dict[str, Any]) -> dict[str, Any]:
        out = {**a, "command": for_member(a["command"], path)} if a.get("command") else a
        if a.get("commands"):
            out["commands"] = [
                {**c, "cli": for_member(c["cli"], path)} if c.get("cli") else c
                for c in a["commands"]
            ]
        return out

    horizons = {
        name: {**horizon, "actions": [row(a) for a in horizon.get("actions") or []]}
        for name, horizon in (view.get("horizons") or {}).items()
    }
    return {**view, "horizons": horizons}
