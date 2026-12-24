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
from collections.abc import Mapping
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from repowise.core.analysis.git_cli import run_git
from repowise.core.workspace.diagnostics import (
    ExtractionDiagnostics,
    MissingRoute,
    RouteCallerUsage,
)
from repowise.core.workspace.missing_routes import Suspect, find_suspects

if TYPE_CHECKING:
    from repowise.core.workspace.contracts import ContractStore

_log = logging.getLogger("repowise.workspace.missing_routes")

#: Files whose words are prose, translations or styles, never a route.
_PROSE_SUFFIXES = frozenset(
    {".md", ".mdx", ".rst", ".txt", ".adoc", ".csv", ".po", ".pot", ".svg", ".css", ".scss"}
)
_TRANSLATION_DIRS = frozenset({"locales", "locale", "langs", "i18n", "messages", "translations"})
#: Code that may name a route the repo does not serve.
_NOT_SERVING = frozenset({"test", "docs_example", "vendored"})

#: What a decorator, attribute or annotation line starts with.
_DECORATOR_STARTS = ("@", "#[", "[")
#: How the last line of one that spans lines ends.
_DECORATOR_ENDS = (")", "]")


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
        by_target[s.repo].append(s)

    async def unwritten(alias: str, session: Any, repo_id: str) -> list[Suspect]:
        root = repo_paths[alias]
        names = await asyncio.to_thread(_file_names, root)
        return [
            s
            for s in by_target[alias]
            if names is not None and not await _writes(root, names, s, session, repo_id)
        ]

    targets = {a: repo_paths[a] for a in by_target if a in repo_paths}
    sure = [s for found in (await read_each_index(targets, unwritten)).values() for s in found]
    by_caller: dict[str, list[Suspect]] = defaultdict(list)
    for s in sure:
        by_caller[s.row.repo].append(s)

    async def usages(
        alias: str, session: Any, repo_id: str
    ) -> list[tuple[str | None, str, list[str]]]:
        root = repo_paths[alias]
        return [await _usage(root, s, session, repo_id) for s in by_caller[alias]]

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


# ---------------------------------------------------------------------------
# Is the word written in the repo that should serve it
# ---------------------------------------------------------------------------


async def _writes(
    root: Path, names: list[str], suspect: Suspect, session: Any, repo_id: str
) -> bool:
    """Whether the repo's code writes the path's last word, as a path piece or a file name.

    A route built in a form no extractor reads still spells its own path
    somewhere, so the word standing nowhere is what makes its absence certain.
    """
    from repowise.core.evidence.ingest import load_origins

    files = await asyncio.to_thread(_files_writing, root, suspect.word)
    if files is None:
        return True
    files |= {p for p in names if suspect.word in re.split(r"[/.]", p.lower())}
    files = {f for f in files - suspect.callers if not _is_prose(f)}
    origins = await load_origins(session, repo_id, files) if files else {}
    return any(origins[f] not in _NOT_SERVING for f in files)


def _files_writing(root: Path, word: str) -> set[str] | None:
    """Files of the checkout that write *word* as a path piece."""
    # A bracket expression, since POSIX leaves an escaped "-" undefined.
    piece = word.replace(".", "[.]")
    pattern = f"[\"'`/:]{piece}([\"'`/?{{(<[:space:]\\]|$)"
    text = _git(root, "grep", "--untracked", "-l", "-z", "-I", "-i", "-E", "-e", pattern)
    return None if text is None else {p for p in text.split("\0") if p}


def _file_names(root: Path) -> list[str] | None:
    names = _git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
    return None if names is None else names.split("\0")


def _is_prose(path: str) -> bool:
    p = PurePosixPath(path.lower())
    return p.suffix in _PROSE_SUFFIXES or not _TRANSLATION_DIRS.isdisjoint(p.parts[:-1])


# ---------------------------------------------------------------------------
# Who uses the function that makes the call
# ---------------------------------------------------------------------------


async def _usage(
    root: Path, suspect: Suspect, session: Any, repo_id: str
) -> tuple[str | None, str, list[str]]:
    """``(function name, usage, the files outside tests that use it)``."""
    from sqlalchemy import select

    from repowise.core.evidence.ingest import load_origins
    from repowise.core.ingestion.models import SYMBOL_USE_EDGE_TYPES
    from repowise.core.ingestion.resolution_basis import supports_claim
    from repowise.core.ingestion.symbol_identity import file_of_symbol
    from repowise.core.persistence.models import GraphEdge, GraphNode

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
    edges = await session.execute(
        select(GraphEdge.source_node_id, GraphEdge.resolution_origin).where(
            GraphEdge.repository_id == repo_id,
            GraphEdge.target_node_id == function.node_id,
            GraphEdge.source_node_id != function.node_id,
            GraphEdge.edge_type.in_(SYMBOL_USE_EDGE_TYPES),
        )
    )
    users = [(file_of_symbol(source), supports_claim(origin, source)) for source, origin in edges]
    origins = await load_origins(session, repo_id, {f for f, _ in users}) if users else {}
    used_in = sorted({f for f, sure in users if sure and origins[f] != "test"})
    if used_in:
        return function.name, RouteCallerUsage.USED, used_in

    mentions = await asyncio.to_thread(_other_mentions, root, function)
    if mentions is None:
        return function.name, RouteCallerUsage.UNKNOWN, []
    tests = {f for f, _ in users if origins[f] == "test"}
    if tests and mentions <= tests:
        return function.name, RouteCallerUsage.TESTS_ONLY, []
    if users or mentions or await _may_be_run_by_framework(root, function, session, repo_id):
        return function.name, RouteCallerUsage.UNKNOWN, []
    return function.name, RouteCallerUsage.UNUSED, []


def _other_mentions(root: Path, function: Any) -> set[str] | None:
    """Files that write the function's name anywhere but in the function itself."""
    found = _git(root, "grep", "--untracked", "-n", "-z", "-I", "-w", "-F", "-e", function.name)
    if found is None:
        return None
    files = set()
    for line in found.splitlines():
        path, _, rest = line.partition("\0")
        number = rest.partition("\0")[0]
        own = (
            path == function.file_path
            and number.isdigit()
            and function.start_line <= int(number) <= function.end_line
        )
        if not own:
            files.add(path)
    return files


async def _may_be_run_by_framework(root: Path, function: Any, session: Any, repo_id: str) -> bool:
    """Whether something no graph shows may call the function: a decorator, or a file nobody imports.

    A route handler, a scheduled job and a page component have no caller either.
    """
    from sqlalchemy import select

    from repowise.core.persistence.models import GraphEdge

    imported = (
        await session.execute(
            select(GraphEdge.source_node_id)
            .where(
                GraphEdge.repository_id == repo_id,
                GraphEdge.target_node_id == function.file_path,
                GraphEdge.edge_type == "imports",
            )
            .limit(1)
        )
    ).first()
    return imported is None or await asyncio.to_thread(_is_decorated, root, function)


def _is_decorated(root: Path, function: Any) -> bool:
    try:
        text = (root / function.file_path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return True
    lines = text.splitlines()
    start = function.start_line - 1
    above = next((ln.strip() for ln in reversed(lines[:start]) if ln.strip()), "")
    here = lines[start].strip() if start < len(lines) else ""
    return (
        here.startswith(_DECORATOR_STARTS)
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
