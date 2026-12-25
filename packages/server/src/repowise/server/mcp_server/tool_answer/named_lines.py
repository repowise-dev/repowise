"""Where the names in ``identifiers`` stand when the reply lists none of their files.

The names only nudge the ranking, so a reply can lead elsewhere and never
mention the one file that holds a name. This says where it is, beside the ranked
files and never among them. Read per call from the live tree, so no cached reply
carries another call's names.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from repowise.core.code_origin import unscored_origin
from repowise.server.mcp_server._line_hits import (
    MAX_SCAN_SECONDS,
    _definition_rows,
    _exact_symbols,
    _order_and_filter_files,
    _scan_rank,
    _stopped_on_budget,
    _word_bounded,
    files_holding_each,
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
#: Files whose head is read for a generated banner; a name in more is common.
_MAX_HEADS = 12
# A name, a dotted name or a hyphenated key, whose ends git and the scan bound alike.
_NAME = re.compile(r"(?:[^\W\d]|\$)(?:[\w$.\-]*\w)?")

#: What :func:`find_names` returns: the files of each name, and the names no file holds.
_Holders = tuple[dict[str, set[str]], set[str]]


async def find_names(repo: str | None, names: tuple[str, ...]) -> _Holders | None:
    """The files of the called repository holding each of *names*, or None when
    it cannot say. Started beside retrieval, which takes longer. Never raises."""
    from repowise.server.mcp_server._helpers import serves_no_source

    words = [n for n in names if _NAME.fullmatch(n)]
    if not words or repo == "all" or serves_no_source():
        return None
    try:
        root = await _live_root(repo)
        return root and await asyncio.to_thread(files_holding_each, root, words)
    except Exception:
        _log.debug("get_answer: names not looked up", exc_info=True)
        return None


async def _live_root(repo: str | None) -> Path | None:
    from repowise.core.persistence.database import get_session
    from repowise.server.mcp_server._helpers import _get_repo, _resolve_repo_context
    from repowise.server.mcp_server._meta import served_root

    ctx = await _resolve_repo_context(repo)
    async with get_session(ctx.session_factory) as session:
        served = served_root(await _get_repo(session), ctx.path)
    return Path(served) if served else None


async def attach_named_lines(
    payload: dict[str, Any], repo: str | None, scope: str | None, lookup: asyncio.Task
) -> None:
    """Add ``identifiers_elsewhere`` (a line for a name only unlisted files hold)
    and ``identifiers_not_found`` (names no file holds) to *payload*, from
    *lookup* (:func:`find_names`).

    Nothing is added for a name a listed file holds, one written in too many
    files to point at, or a lookup still running past the scan limit. Never raises.
    """
    if payload.get("error"):
        return
    await asyncio.wait({lookup}, timeout=MAX_SCAN_SECONDS)
    if not lookup.done() or not (found := lookup.result()):
        return
    try:
        elsewhere, missing = await _unlisted(payload, repo, scope, *found)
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


async def _unlisted(
    payload: dict[str, Any],
    repo: str | None,
    scope: str | None,
    held: dict[str, set[str]],
    absent: set[str],
) -> tuple[dict[str, tuple[str, int]], list[str]]:
    """``({name: (path, line)}, names no file holds)``, both in the caller's order."""
    from repowise.core.evidence.ingest import load_origins
    from repowise.core.persistence.database import get_session
    from repowise.server.mcp_server._graph_files import graph_file_tests
    from repowise.server.mcp_server._helpers import _get_repo, _resolve_repo_context
    from repowise.server.mcp_server.tool_answer.scope import resolve_scope

    # A line break in the dump is ``\n``, whose letter would join the next word.
    reply = re.sub(r"\\[nrt]", " ", json.dumps(payload, ensure_ascii=False))
    held = {n: files for n, files in held.items() if not any(_names_file(reply, f) for f in files)}
    root = await _live_root(repo) if held else None
    if root is None:
        return {}, []
    ctx = await _resolve_repo_context(repo)
    async with get_session(ctx.session_factory) as session:
        repo_id = (await _get_repo(session)).id
        defs: dict[str, list[Any]] = {}
        for n in held:
            # A name whose lookup fails costs its own line only.
            with contextlib.suppress(Exception):
                defs[n] = await _exact_symbols(session, repo_id, n, [n])
        # ``Owner.member`` is written apart where it is defined.
        held = {n: held[n] | {d.file_path for d in found if "." in n} for n, found in defs.items()}
        held = {
            n: files for n, files in held.items() if not any(_names_file(reply, f) for f in files)
        }
        flags = await graph_file_tests(session, repo_id)
        paths = {f for files in held.values() for f in files}
        origins = await load_origins(session, repo_id, paths, test_flags=flags)
        scoped = await resolve_scope(session, repo_id, scope, root)
    missing = [n for n in held if n in absent and _is_missing(n, reply, flags)]
    if scoped.missing and scoped.scope is None:
        return {}, missing

    def place(name: str) -> tuple[str, int] | None:
        files = [f for f in held[name] if in_scope(f, scoped.scope)]
        best = _worth_naming(root, name, files, origins)
        return _line_of(root, name, best, defs[name]) if best else None

    with scan_flags(flags):
        # A name whose files cannot be read costs its own line only.
        places = await asyncio.gather(
            *(asyncio.to_thread(place, n) for n in held), return_exceptions=True
        )
    found = zip(held, places, strict=True)
    return {n: at for n, at in found if isinstance(at, tuple)}, missing


def _names_file(reply: str, path: str) -> bool:
    """Whether the serialized *reply* names *path*, not a longer path ending in it."""
    # The plain test first: a common name has many files. A closing full stop
    # ends the path, ``.map`` continues it.
    return path in reply and (
        re.search(rf"(?<![\w./-]){re.escape(path)}(?![\w/-]|\.\w)", reply) is not None
    )


def _is_missing(name: str, reply: str, indexed: Mapping[str, bool]) -> bool:
    """Whether the reply should say that no file holds *name*.

    Not for a plain word, a dotted or hyphenated name (its parts may stand
    apart), or a name the reply already speaks of or a path spells.
    """
    return (
        re.fullmatch(r"[\w$]+", name) is not None
        and _unmistakably_code(name)
        and not re.search(_word_bounded(name), reply)
        and not any(name in path for path in indexed)
    )


def _worth_naming(root: Path, name: str, files: list[str], origins: Mapping[str, str]) -> list[str]:
    """The best kind of *files*, production before tests (a test's own name the
    other way round), without copied code; none when too many write the name."""
    own = [f for f in _order_and_filter_files(root, files)[0] if origins.get(f) not in _COPIED]
    if not own:
        return []
    ranks = {f: _scan_rank(f) for f in own}
    tests = _TEST_NAME_RE.search(name) and [f for f in own if ranks[f] == 1]
    best = tests or [f for f in own if ranks[f] == ranks[own[0]]]
    if len(best) > _MAX_HEADS:
        return []
    # Not every file has a stored origin: a generated one's banner tells.
    best = [f for f in best if unscored_origin(f, root) not in _COPIED]
    return best if len(best) <= _SPECIFIC_TOKEN_MAX_FILES else []


def _line_of(root: Path, name: str, files: list[str], defs: list[Any]) -> tuple[str, int] | None:
    """The path and line of *name* in *files*: its indexed definition where the
    live line still names it, else a line that defines it, else a use. None when
    the scan ran out of time."""
    rows = _definition_rows(root, [n for n in defs if n.file_path in files])
    # The index may be older than the file: ``total`` can now be ``total_v2``.
    word = re.compile(_word_bounded(name.rsplit(".", 1)[-1]))
    rows = [r for r in rows if word.search(r["text"])]
    if not rows:
        rows, reasons = scan_literal(root, files, name, True)
        if _stopped_on_budget(reasons):
            return None
    row = min(rows, key=lambda r: r["kind"] != "definition", default=None)
    return (row["path"], row["line"]) if row else None
