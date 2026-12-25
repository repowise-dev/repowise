"""Where the names in ``identifiers`` stand when the reply lists none of their files.

The names only nudge the ranking, so a reply can lead elsewhere and never
mention the one file that holds a name. This says where it is, beside the ranked
files and never among them. Read per call from the live tree, so no cached reply
carries another call's names.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from repowise.core.code_origin import unscored_origin
from repowise.server.mcp_server._helpers import read_repo_file_text
from repowise.server.mcp_server._line_hits import (
    _definition_rows,
    _exact_symbols,
    _files_holding,
    _literal,
    _order_and_filter_files,
    _scan_rank,
    _stopped_on_budget,
    _word_bounded,
    line_read_memo,
    scan_flags,
    scan_literal,
)
from repowise.server.mcp_server._page_paths import in_scope
from repowise.server.mcp_server._query_shape import _unmistakably_code
from repowise.server.mcp_server.tool_answer.config import _SPECIFIC_TOKEN_MAX_FILES
from repowise.server.mcp_server.tool_answer.symbols import _TEST_NAME_RE

_log = logging.getLogger("repowise.mcp.answer")

#: Files named per reply.
_MAX_FILES = 2
#: Characters the two fields may add together, about 60 tokens.
_MAX_CHARS = 240
_COPIED = frozenset({"generated", "vendored"})


async def attach_named_lines(
    payload: dict[str, Any],
    repo: str | None,
    scope: str | None,
    names: tuple[str, ...],
    listed: list[str],
) -> None:
    """Add ``identifiers_elsewhere`` (a line for a name only unlisted files hold)
    and ``identifiers_not_found`` (names no file holds) to *payload*, whose
    files are *listed*.

    Nothing is added for a name a listed file holds, one written in too many
    files to point at, or one the lookup could not settle. Never raises.
    """
    words = [n for n in names if (lit := _literal(n)) and lit[1]]
    if not words or repo == "all" or payload.get("error"):
        return
    try:
        elsewhere, missing = await _look_up(payload, repo, scope, words, listed)
    except Exception:
        _log.debug("get_answer: named lines skipped", exc_info=True)
        return
    left = _MAX_CHARS
    placed: dict[str, str] = {}
    files: set[str] = set()
    for name, (path, line) in elsewhere.items():
        cost = len(name) + len(path) + len(str(line))
        if cost <= left and len(files | {path}) <= _MAX_FILES:
            placed[name] = f"{path}:{line}"
            files.add(path)
            left -= cost
    absent = []
    for name in missing:
        if len(name) <= left:
            absent.append(name)
            left -= len(name)
    if placed:
        payload["identifiers_elsewhere"] = placed
    if absent:
        payload["identifiers_not_found"] = absent


async def _look_up(
    payload: dict[str, Any],
    repo: str | None,
    scope: str | None,
    names: list[str],
    listed: list[str],
) -> tuple[dict[str, tuple[str, int]], list[str]]:
    """``({name: (path, line)}, names no file holds)``, both in the caller's order."""
    from repowise.core.evidence.ingest import load_origins
    from repowise.core.persistence.database import get_session
    from repowise.server.mcp_server._graph_files import graph_file_tests
    from repowise.server.mcp_server._helpers import (
        _get_repo,
        _resolve_repo_context,
        serves_no_source,
    )
    from repowise.server.mcp_server._meta import served_root
    from repowise.server.mcp_server.tool_answer.scope import resolve_scope

    if serves_no_source():
        return {}, []
    ctx = await _resolve_repo_context(repo)
    async with get_session(ctx.session_factory) as session:
        repository = await _get_repo(session)
        served = served_root(repository, ctx.path)
        if not served:
            return {}, []
        root = Path(served)
        # Reading the few listed files settles most names without a grep.
        names = await asyncio.to_thread(_not_in, root, listed, names)
        if not names:
            return {}, []
        held = await _holders(root, names)
        defs = {n: await _exact_symbols(session, repository.id, n, [n]) for n in held}
        for name, nodes in defs.items():
            # ``Owner.member`` is written apart where it is defined.
            held[name] = sorted({*held[name], *(n.file_path for n in nodes)})
        reply = json.dumps(payload, ensure_ascii=False)
        open_names = {
            n: files for n, files in held.items() if not any(_names_file(reply, f) for f in files)
        }
        if not open_names:
            return {}, []
        flags = await graph_file_tests(session, repository.id)
        paths = {f for files in open_names.values() for f in files}
        origins = await load_origins(session, repository.id, paths, test_flags=flags)
        scoped = await resolve_scope(session, repository.id, scope, root)
    missing = [
        n for n, files in open_names.items() if not files and _is_missing(n, reply, flags, root)
    ]
    if scoped.missing and scoped.scope is None:
        return {}, missing

    def place(name: str) -> tuple[str, int] | None:
        files = [f for f in open_names[name] if in_scope(f, scoped.scope)]
        best = _worth_naming(root, name, files, origins, flags)
        return _line_of(root, name, best, defs[name]) if best else None

    with scan_flags(flags):
        # A name whose files cannot be read costs its own line only.
        places = await asyncio.gather(
            *(asyncio.to_thread(place, n) for n in open_names), return_exceptions=True
        )
    found = zip(open_names, places, strict=True)
    return {n: at for n, at in found if isinstance(at, tuple)}, missing


def _not_in(root: Path, files: list[str], names: list[str]) -> list[str]:
    """Those of *names* that none of *files* holds as a whole word."""
    texts = [t for f in files if (t := read_repo_file_text(root, f, allow_extracted=False))]
    words = {n: re.compile(_word_bounded(n)) for n in names}
    return [n for n, word in words.items() if not any(word.search(t) for t in texts)]


async def _holders(root: Path, names: list[str]) -> dict[str, list[str]]:
    """The files holding each name as a whole word, over the whole repository;
    a name git could not settle in time is left out."""
    with line_read_memo():
        found = await asyncio.gather(
            *(asyncio.to_thread(_files_holding, root, n, word=True) for n in names),
            return_exceptions=True,
        )
    return {n: files for n, files in zip(names, found, strict=True) if isinstance(files, list)}


def _names_file(reply: str, path: str) -> bool:
    """Whether the serialized *reply* names *path*, not a longer path ending in it."""
    return re.search(rf"(?<![\w./-]){re.escape(path)}(?![\w/-])", reply) is not None


def _is_missing(name: str, reply: str, indexed: Mapping[str, bool], root: Path) -> bool:
    """Whether the reply should say that no file holds *name*.

    Not for a plain word, a dotted name (its parts may stand apart), a name the
    reply already speaks of or a path spells, or a repository whose submodules
    the lookup does not read.
    """
    return (
        "." not in name
        and _unmistakably_code(name)
        and name not in reply
        and not (root / ".gitmodules").exists()
        and not any(name in path for path in indexed)
    )


def _worth_naming(
    root: Path, name: str, files: list[str], origins: Mapping[str, str], indexed: Mapping[str, bool]
) -> list[str]:
    """The best kind of *files*, production before tests (a test's own name the
    other way round), without copied code; none when too many write the name."""
    own = [
        f
        for f in _order_and_filter_files(root, files)[0]
        if origins.get(f) not in _COPIED
        # The index stores no origin for a file it skipped: its banner tells.
        and (f in indexed or unscored_origin(f, root) not in _COPIED)
    ]
    if not own:
        return []
    ranks = {f: _scan_rank(f) for f in own}
    tests = _TEST_NAME_RE.search(name) and [f for f in own if ranks[f] == 1]
    best = tests or [f for f in own if ranks[f] == ranks[own[0]]]
    return best if len(best) <= _SPECIFIC_TOKEN_MAX_FILES else []


def _line_of(root: Path, name: str, files: list[str], defs: list[Any]) -> tuple[str, int] | None:
    """The path and line of *name* in *files*: its indexed definition where the
    live line still names it, else a line that defines it, else a use. None when
    the scan ran out of time."""
    rows = _definition_rows(root, [n for n in defs if n.file_path in files])
    if not rows:
        rows, reasons = scan_literal(root, files, name, True)
        if _stopped_on_budget(reasons):
            return None
    row = min(rows, key=lambda r: r["kind"] != "definition", default=None)
    return (row["path"], row["line"]) if row else None
