"""The source read behind a missing route: is the word written anywhere, and who makes the call.

:mod:`.missing_routes` picks the few calls worth asking about from stored facts.
Here each one is checked against the checkout that should serve it, and a call
that passes gets a :class:`~.diagnostics.MissingRoute` on its unmatched row. A
repo that git or its index cannot answer for confirms nothing.
"""

from __future__ import annotations

import asyncio
import logging
import re
import subprocess
from collections import defaultdict
from collections.abc import Callable, Mapping
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, TypeVar

from repowise.core.analysis.git_cli import run_git
from repowise.core.support_paths import DOC_EXTENSIONS
from repowise.core.workspace.diagnostics import (
    ExtractionDiagnostics,
    MissingRoute,
    RouteCallerUsage,
    UnmatchedConsumer,
)
from repowise.core.workspace.missing_routes import Suspect, find_suspects

if TYPE_CHECKING:
    from repowise.core.workspace.contracts import ContractStore

_T = TypeVar("_T")
#: Each name's ``(file, line)`` places in one checkout.
_Mentions = dict[str, list[tuple[str, int]]]

_log = logging.getLogger("repowise.workspace.missing_routes")

#: Files whose words are prose, translations or styles, never a route.
_PROSE_SUFFIXES = DOC_EXTENSIONS | {".csv", ".po", ".pot", ".svg", ".css", ".scss"}
_TRANSLATION_DIRS = frozenset({"locales", "locale", "langs", "i18n", "messages", "translations"})
#: Both, for git to leave out of a search.
_NOT_PROSE = (
    *(f":(exclude,icase)*{suffix}" for suffix in sorted(_PROSE_SUFFIXES)),
    *(f":(exclude,icase,glob)**/{name}/**" for name in sorted(_TRANSLATION_DIRS)),
)
#: Code that may name a route the repo does not serve.
_NOT_SERVING = frozenset({"test", "docs_example", "vendored"})

#: Frameworks whose routes are stored without what opens the last parameter: the
#: converters of Flask, Django and Rocket are rewritten, and Laravel's ``where``
#: follows the path.
_OPEN_LOST = frozenset({"flask", "django", "drf", "laravel", "rocket"})
_OPEN_ROUTE_RE = re.compile(r"<path:|\.\.>|\.[*+]|\[[^\]\n]*/[^\]\n]*\][*+]")

#: What a decorator, attribute or annotation line starts with.
_DECORATOR_STARTS = ("@", "#[", "[")
#: How the last line of one that spans lines ends.
_DECORATOR_ENDS = (")", "]")
_COMMENT_RE = re.compile(r"//|/?\*|#(?!\[)")
#: A class that builds on nothing: a base may call its methods by a name it knows.
_PLAIN_CLASS_RE = re.compile(r"(?:\w+ +)*class +\w+ *(?:\{|(?:\( *\))? *:(?: *#.*)?$)")


async def mark_missing_routes(
    diagnostics: ExtractionDiagnostics, store: ContractStore, repo_paths: Mapping[str, Path]
) -> None:
    """Set ``missing_route`` on each unmatched call that surely has no route."""
    suspects = find_suspects(store.contracts, store.contract_links, diagnostics)
    if not suspects:
        return
    from repowise.core.workspace.repo_index import read_each_index

    by_target: dict[str, list[Suspect]] = defaultdict(list)
    for s in suspects:
        if s.repo in repo_paths and not _open_above(repo_paths, s):
            by_target[s.repo].append(s)
    writing = await _in_each(
        {a: repo_paths[a] for a in by_target},
        lambda alias, root: _files_writing(root, {s.word for s in by_target[alias]}),
    )

    async def unwritten(alias: str, session: Any, repo_id: str) -> list[Suspect]:
        files = writing[alias]
        return [
            s
            for s in by_target[alias]
            if files is not None and not await _serves(files[s.word], s, session, repo_id)
        ]

    targets = {a: repo_paths[a] for a in by_target}
    sure = [s for found in (await read_each_index(targets, unwritten)).values() for s in found]
    if not sure:
        return
    by_caller: dict[str, list[Suspect]] = defaultdict(list)
    for s in sure:
        by_caller[s.row.repo].append(s)
    names = {_function_name(s) for s in sure}
    mentions = await _in_each(repo_paths, lambda _, root: _mentions(root, names))

    async def usages(
        alias: str, session: Any, repo_id: str
    ) -> list[tuple[str | None, str, list[str]]]:
        root, own = repo_paths[alias], mentions[alias]
        return [await _usage(root, own, s, session, repo_id) for s in by_caller[alias]]

    callers = {a: repo_paths[a] for a in by_caller if a in repo_paths}
    known = await read_each_index(callers, usages)
    for alias, calls in by_caller.items():
        found = known.get(alias) or [(None, RouteCallerUsage.UNKNOWN, [])] * len(calls)
        for s, (function, usage, used_in) in zip(calls, found, strict=True):
            s.row.missing_route = MissingRoute(
                repo=s.repo,
                commit=store.repo_provenance.get(s.repo, {}).get("head") or None,
                line=s.call.line,
                function=function,
                usage=usage,
                used_in=used_in,
            )
    await _ask_other_repos([s.row for s in sure], repo_paths, mentions)


async def _in_each(
    repo_paths: Mapping[str, Path], read: Callable[[str, Path], _T]
) -> dict[str, _T]:
    """*read* over each checkout, at once: git searches cost the most here."""
    found = await asyncio.gather(
        *[asyncio.to_thread(read, alias, root) for alias, root in repo_paths.items()]
    )
    return dict(zip(repo_paths, found, strict=True))


# ---------------------------------------------------------------------------
# Is the word written in the repo that should serve it
# ---------------------------------------------------------------------------


def _open_above(repo_paths: Mapping[str, Path], suspect: Suspect) -> bool:
    """Whether a route above the call may be open to every path below it.

    Asked of the files the route is written in, for the frameworks whose stored
    path no longer shows it. One that cannot be read counts as open.
    """
    files = {
        (route.repo, file)
        for route in suspect.above
        if route.meta.get("framework") in _OPEN_LOST
        for file in {
            route.file_path,
            str(route.meta.get("registered_in", route.file_path)).partition("::")[0],
        }
    }
    for repo, file in files:
        try:
            text = (repo_paths[repo] / file).read_text(encoding="utf-8", errors="replace")
        except (KeyError, OSError):
            return True
        if _OPEN_ROUTE_RE.search(text):
            return True
    return False


async def _serves(files: set[str], suspect: Suspect, session: Any, repo_id: str) -> bool:
    """Whether one of the *files* that write the path's last word may be what serves it.

    A route built in a form no extractor reads still spells its own path
    somewhere, so the word standing nowhere is what makes its absence certain.
    """
    from repowise.core.evidence.ingest import load_origins

    files = {f for f in files - suspect.callers if not _is_prose(f)}
    origins = await load_origins(session, repo_id, files) if files else {}
    return any(origins[f] not in _NOT_SERVING for f in files)


def _files_writing(root: Path, words: set[str]) -> dict[str, set[str]] | None:
    """The files that write each of *words* as a path piece or a file name.

    One search for them all, then each line is asked which of them it writes.
    A file not added yet counts: it may serve the call already.
    """
    # One pattern with the words listed inside: git is many times slower on one each.
    # A bracket expression for a dot, since POSIX leaves an escaped "-" undefined.
    any_word = _piece("(" + "|".join(sorted(w.replace(".", "[.]") for w in words)) + ")")
    search = ("grep", "--no-color", "--untracked", "-z", "-I", "-i", "-E", "-e", any_word)
    lines = _git(root, *search, "--", ".", *_NOT_PROSE)
    names = _git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
    if lines is None or names is None:
        return None
    files: dict[str, set[str]] = {
        w: {p for p in names.split("\0") if w in re.split(r"[/.]", p.lower())} for w in words
    }
    pieces = {w: re.compile(_piece(re.escape(w)), re.IGNORECASE) for w in words}
    path = ""
    for line in lines.split("\n"):
        head, named, text = line.partition("\0")
        # A lone carriage return in the file is read as a line end, with no path after it.
        path, text = (head, text) if named else (path, line)
        for word, piece in pieces.items():
            if path not in files[word] and piece.search(text):
                files[word].add(path)
    return files


def _piece(word: str) -> str:
    # After an opening bracket it is a path piece only in a list of them, as in ``(a|b)``.
    return f"[\"'`/:^|]{word}([^0-9A-Za-z_-]|$)|[(]{word}[|]"


def _is_prose(path: str) -> bool:
    p = PurePosixPath(path.lower())
    return p.suffix in _PROSE_SUFFIXES or not _TRANSLATION_DIRS.isdisjoint(p.parts[:-1])


# ---------------------------------------------------------------------------
# Who uses the function that makes the call
# ---------------------------------------------------------------------------


def _function_name(suspect: Suspect) -> str:
    return (suspect.call.symbol_id or "").rpartition("::")[2]


async def _usage(
    root: Path, written: _Mentions | None, suspect: Suspect, session: Any, repo_id: str
) -> tuple[str | None, str, list[str]]:
    """``(function name, usage, the files outside tests that use it)``."""
    from sqlalchemy import select

    from repowise.core.persistence.models import GraphNode

    function = (
        await session.execute(
            select(GraphNode).where(
                GraphNode.repository_id == repo_id,
                GraphNode.node_id == suspect.call.symbol_id,
                GraphNode.kind.in_(("function", "method")),
            )
        )
    ).scalar_one_or_none()
    if function is None:
        return None, RouteCallerUsage.UNKNOWN, []
    used_in, users, tests = await _graph_users(function.node_id, session, repo_id)
    if used_in:
        return function.name, RouteCallerUsage.USED, used_in

    mentions = _files_naming(function, (written or {}).get(_function_name(suspect), []))
    if mentions is None:
        return function.name, RouteCallerUsage.UNKNOWN, []
    if tests and mentions <= tests:
        return function.name, RouteCallerUsage.TESTS_ONLY, []
    if users or mentions or await _may_be_run_by_framework(root, function, session, repo_id):
        return function.name, RouteCallerUsage.UNKNOWN, []
    return function.name, RouteCallerUsage.UNUSED, []


async def _graph_users(
    symbol_id: str, session: Any, repo_id: str
) -> tuple[list[str], set[str], set[str]]:
    """``(files outside tests that surely use the symbol, every file that may, the tests)``."""
    from sqlalchemy import select

    from repowise.core.evidence.ingest import load_origins
    from repowise.core.ingestion.models import SYMBOL_USE_EDGE_TYPES
    from repowise.core.ingestion.resolution_basis import supports_claim
    from repowise.core.ingestion.symbol_identity import file_of_symbol
    from repowise.core.persistence.models import GraphEdge

    edges = await session.execute(
        select(GraphEdge.source_node_id, GraphEdge.resolution_origin).where(
            GraphEdge.repository_id == repo_id,
            GraphEdge.target_node_id == symbol_id,
            GraphEdge.source_node_id != symbol_id,
            GraphEdge.edge_type.in_(SYMBOL_USE_EDGE_TYPES),
        )
    )
    users = [(file_of_symbol(source), supports_claim(origin, source)) for source, origin in edges]
    files = {f for f, _ in users}
    origins = await load_origins(session, repo_id, files) if files else {}
    tests = {f for f in files if origins[f] == "test"}
    return sorted({f for f, sure in users if sure} - tests), files, tests


def _files_naming(function: Any, places: list[tuple[str, int]]) -> set[str] | None:
    """The files that write the function's name outside its own code, from *places*.

    None when its own code is not among them: the search has not seen it.
    """
    own = {
        (path, line)
        for path, line in places
        if path == function.file_path and function.start_line <= line <= function.end_line
    }
    return {path for path, line in places if (path, line) not in own} if own else None


async def _ask_other_repos(
    rows: list[UnmatchedConsumer],
    repo_paths: Mapping[str, Path],
    mentions: Mapping[str, _Mentions | None],
) -> None:
    """Take back "no use" of a function another repo names and does not define itself.

    A client one repo exports may be called from another.
    """
    from sqlalchemy import select

    from repowise.core.persistence.models import GraphNode
    from repowise.core.workspace.repo_index import read_each_index

    quiet = {RouteCallerUsage.UNUSED, RouteCallerUsage.TESTS_ONLY}
    asked = [
        (row.repo, m)
        for row in rows
        if (m := row.missing_route) and m.function and m.usage in quiet
    ]
    if not asked:
        return
    names = {m.function for _, m in asked}
    # A repo git cannot answer for may name them all.
    written = {a: names if m is None else names & m.keys() for a, m in mentions.items()}

    async def defined(alias: str, session: Any, repo_id: str) -> set[str]:
        found = await session.scalars(
            select(GraphNode.name).where(
                GraphNode.repository_id == repo_id, GraphNode.name.in_(written[alias])
            )
        )
        return set(found)

    own = await read_each_index({a: p for a, p in repo_paths.items() if written[a]}, defined)
    for repo, missing in asked:
        if any(
            missing.function in found - own.get(alias, set())
            for alias, found in written.items()
            if alias != repo
        ):
            missing.usage = RouteCallerUsage.UNKNOWN


def _mentions(root: Path, names: set[str]) -> _Mentions | None:
    """Every ``(file, line)`` of the checkout that writes each of *names* as a word."""
    asked = [arg for name in sorted(filter(None, names)) for arg in ("-e", name)]
    if not asked:
        return {}
    found = _git(
        root, "grep", "--no-color", "--untracked", "-n", "-o", "-z", "-I", "-w", "-F", *asked
    )
    if found is None:
        return None
    places: _Mentions = defaultdict(list)
    # One "path NUL line NUL name" per match.
    for row in (ln.split("\0") for ln in found.split("\n") if ln):
        if len(row) != 3:
            return None
        places[row[-1]].append((row[0], int(row[1])))
    return places


async def _may_be_run_by_framework(root: Path, function: Any, session: Any, repo_id: str) -> bool:
    """Whether something no graph shows may call the function.

    A route handler, a scheduled job, a page component and a lifecycle method have
    no caller either.
    """
    from sqlalchemy import select

    from repowise.core.analysis.dead_code.constants import never_flag_path
    from repowise.core.analysis.dead_code.symbol_rules import _ENTRY_POINT_SYMBOL_NAMES
    from repowise.core.evidence.ingest import load_origins
    from repowise.core.persistence.models import GraphEdge, GraphNode

    if function.name in _ENTRY_POINT_SYMBOL_NAMES or never_flag_path(function.file_path):
        return True
    importers = set(
        await session.scalars(
            select(GraphEdge.source_node_id).where(
                GraphEdge.repository_id == repo_id,
                GraphEdge.target_node_id == function.file_path,
                GraphEdge.edge_type == "imports",
            )
        )
    )
    origins = await load_origins(session, repo_id, importers) if importers else {}
    if all(origins[f] == "test" for f in importers):
        return True
    owner = None
    if function.kind == "method":
        owner = await session.scalar(
            select(GraphNode.start_line).where(
                GraphNode.repository_id == repo_id,
                GraphNode.node_id == function.node_id.rpartition("::")[0],
                GraphNode.kind == "class",
            )
        )
        if owner is None:
            return True
    return await asyncio.to_thread(_is_declared_for_framework, root, function, owner)


def _is_declared_for_framework(root: Path, function: Any, owner: int | None) -> bool:
    """Whether a decorator, or the class at line *owner*, lets a framework run the function."""
    try:
        text = (root / function.file_path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return True
    lines = [ln.strip() for ln in text.splitlines()]
    if owner is not None:
        header = "".join(lines[owner - 1 : owner])
        if lines[owner : owner + 1] == ["{"]:
            header += "{"
        # Elsewhere a colon that ends the line is followed by a base on the next.
        plain = _PLAIN_CLASS_RE.match(header) and (
            "{" in header or function.file_path.endswith(".py")
        )
        if not plain or _is_decorated(lines, owner):
            return True
    return _is_decorated(lines, function.start_line)


def _is_decorated(lines: list[str], line: int) -> bool:
    """Whether the declaration at 1-based *line* carries a decorator or attribute."""
    above = next((ln for ln in reversed(lines[: line - 1]) if ln and not _COMMENT_RE.match(ln)), "")
    return (
        "".join(lines[line - 1 : line]).startswith(_DECORATOR_STARTS)
        or above.startswith(_DECORATOR_STARTS)
        or above.endswith(_DECORATOR_ENDS)
    )


def _git(root: Path, *args: str) -> str | None:
    """Output of a git read, ``""`` for a grep with no match, ``None`` when git cannot answer."""
    try:
        done = run_git([*args], root)
    except (OSError, subprocess.SubprocessError):
        _log.debug("git %s failed in %s", args[0], root, exc_info=True)
        return None
    return done.stdout if done.returncode in (0, 1) else None
