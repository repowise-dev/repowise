"""Query-time exclusion: compile a repo's exclude rules and filter rows.

Excluded files are skipped at ingest time, but DB rows may predate an
``exclude_patterns`` / gitignore change, so read paths (MCP tools, editor-file
generation) filter again at query time. This module is the single home for
that logic; ``repowise.server.mcp_server._helpers`` delegates here. Traversal
and Git history compile ``exclude_patterns`` through the same rewrites
(:func:`file_patterns`, :func:`directory_patterns`), so ingest, history and
query time agree on every path.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from functools import lru_cache
from pathlib import Path
from typing import Any

# Per-spec memo ceiling. Comfortably above any real repo's distinct path count,
# low enough that 64 cached specs cannot pin unbounded memory.
_MEMO_MAX = 200_000


def file_patterns(patterns: Iterable[str]) -> list[str]:
    """Keep ``/**/`` from matching the directory preceding it."""
    result = []
    for pattern in patterns:
        stripped = pattern.rstrip(" ")
        if stripped.endswith("/**/"):
            pattern = stripped[:-1] + "/*/" + pattern[len(stripped) :]
        result.append(pattern)
    return result


def directory_patterns(patterns: Iterable[str]) -> list[str]:
    """Keep the directory itself traversable for a trailing ``/**`` rule."""
    result = []
    for pattern in file_patterns(patterns):
        stripped = pattern.rstrip(" ")
        if stripped.endswith("/**"):
            pattern = stripped + "/*" + pattern[len(stripped) :]
        result.append(pattern)
    return result


def excluded_file(path: str, files: Any, directories: Any) -> bool:
    """A file is excluded if it or any parent directory is excluded."""
    if files.match_file(path):
        return True
    parts = path.split("/")
    return any(directories.match_file("/".join(parts[:i]) + "/") for i in range(1, len(parts)))


def _gitignore_files(root: Path) -> tuple[Path, ...]:
    """The gitignore-stack and .repowiseIgnore files unioned into the spec."""
    from repowise.core.ingestion.traverser import REPOWISE_IGNORE_FILENAME

    return (
        root / ".gitignore",
        root / ".git" / "info" / "exclude",
        root / REPOWISE_IGNORE_FILENAME,
    )


def _rule_files(root: Path) -> tuple[Path, ...]:
    """Every file whose contents define the spec, config file included.

    Read from ``repo_config`` rather than spelled out again: a stamp that
    missed the config file would cache a spec across an ``exclude_patterns``
    edit and keep serving rows the user just excluded.
    """
    from repowise.core.repo_config import CONFIG_FILENAME, get_repowise_dir

    return (get_repowise_dir(root) / CONFIG_FILENAME, *_gitignore_files(root))


def _rules_stamp(root: Path) -> tuple[tuple[int, int], ...]:
    """``(mtime_ns, size)`` per rule source, ``(0, 0)`` when absent.

    Size is in the key because mtime alone is not a reliable invalidator on
    Windows: measured on NTFS, 25 of 199 back-to-back writes shared an identical
    ``st_mtime_ns``. A rules edit that landed inside one timestamp tick would
    otherwise pin the stale spec for the life of the process, with no way to
    force a recompile short of restarting the server. A pattern edit essentially
    always changes the file size, and it rides the same ``stat`` call.
    """
    stamp = []
    for path in _rule_files(root):
        try:
            st = path.stat()
            stamp.append((st.st_mtime_ns, st.st_size))
        except OSError:
            stamp.append((0, 0))
    return tuple(stamp)


# Sized for workspace mode, not for one repo. A workspace can register many
# repos, and an agent sweeping them round-robin past the cache size gets a 0%
# hit rate — which is worse than no cache, since a miss now also pays
# ``Path.resolve()`` and three ``stat`` calls. Specs are small; the mtime/size
# stamp in the key means stale entries are unreachable rather than merely old.
@lru_cache(maxsize=64)
def _compile_spec(root_key: str, _stamp: tuple[int, ...]) -> Any:
    """Compile and cache one repo's spec. Keyed by root + rule-file mtimes."""
    from repowise.core.ingestion.traverser import _compile_gitignore, repowise_ignore_lines
    from repowise.core.repo_config import load_repo_config

    root = Path(root_key)
    patterns: list[str] = []
    for ignore_file in _gitignore_files(root):
        patterns.extend(repowise_ignore_lines(ignore_file.parent, ignore_file.name))
    # Config last, so an ignore file's "!" line cannot re-include a file the
    # config excludes: the traverser applies the two separately.
    patterns.extend(file_patterns(load_repo_config(root).get("exclude_patterns") or []))
    if not patterns:
        return None
    spec = _compile_gitignore(patterns)
    # Per-path decision memo, carried on the spec so it lives exactly as long as
    # the compiled spec does. ``match_file`` is a regex sweep over every pattern;
    # a repo-wide read filters the same few thousand paths over and over, both
    # within one call (findings outnumber files ~3:1) and across calls.
    spec._repowise_memo = {}  # type: ignore[attr-defined]
    return spec


def build_exclude_spec(repo_path: Path | str) -> Any:
    """Compile the repo's exclusion rules into a PathSpec, or ``None``.

    Unions ``.repowise/config.yaml`` ``exclude_patterns`` with the repo's
    gitignore stack (``.gitignore`` + ``.git/info/exclude``) and the root
    ``.repowiseIgnore``. Indexes built
    before the traverser honoured ``info/exclude`` still contain rows for
    local-only scratch dirs; filtering them at query time keeps those paths
    out of generated output without forcing a reindex.

    Cached per repo root and invalidated by the rule files' mtimes: every MCP
    tool builds this on each request, and compiling it is pure overhead when
    nothing changed.
    """
    root = Path(repo_path)
    try:
        root_key = str(root.resolve())
    except OSError:
        root_key = str(root)
    return _compile_spec(root_key, _rules_stamp(root))


def is_excluded(path: str | None, spec: Any) -> bool:
    """True if *path* matches *spec* (None spec or path -> not excluded)."""
    if spec is None or not path:
        return False
    memo = getattr(spec, "_repowise_memo", None)
    if memo is None:
        return bool(spec.match_file(path))
    cached = memo.get(path)
    if cached is None:
        if len(memo) >= _MEMO_MAX:
            # Bounded rather than merely finite. The natural ceiling is the
            # repo's distinct paths, but this is also fed symbol ids and
            # decision-anchored paths by other tools, so nothing guarantees
            # that. Dropping the whole memo costs one repopulation pass and
            # keeps a long-lived server from growing without limit.
            memo.clear()
        cached = memo[path] = bool(spec.match_file(path))
    return cached


def spec_key(spec: Any) -> tuple[str, ...] | None:
    """The rules *spec* was compiled from: equal rules give equal keys.

    For caches of anything filtered by a spec, so a rules edit is a new entry.
    """
    if spec is None:
        return None
    return tuple(str(p.pattern) for p in spec.patterns)


def node_is_excluded(node_id: str | None, spec: Any) -> bool:
    """True if the file a graph node id names is excluded.

    A file id is its path and a symbol id (``path::Name``) is judged by its
    file. ``external:`` and other prefixed ids name no repository file, so they
    are never excluded here.
    """
    if spec is None or not node_id:
        return False
    from repowise.core.ids import file_path_of

    return is_excluded(file_path_of(node_id), spec)


def edge_is_excluded(source_id: str | None, target_id: str | None, spec: Any) -> bool:
    """True if either endpoint of a graph edge is excluded.

    An edge with an excluded end is a hop through a file the user asked to
    leave out, so read paths drop it before ranking, capping or walking.
    """
    return node_is_excluded(source_id, spec) or node_is_excluded(target_id, spec)


def _edge_endpoints(row: Any) -> tuple[str | None, str | None]:
    return row.source_node_id, row.target_node_id


async def fetch_allowed_edges(
    session: Any,
    stmt: Any,
    spec: Any,
    *,
    limit: int,
    endpoints: Callable[[Any], Iterable[str | None]] = _edge_endpoints,
    keep_excluded: bool = False,
) -> list:
    """The first *limit* rows of an edge query with no excluded endpoint.

    The exclusion runs before the cap, so excluded rows never take the place of
    allowed ones. It is one query with ``LIMIT``, as before, unless that page
    was full and held an excluded row; then the same ordering is read on in
    bounded pages until the cap is filled or the rows run out. Stale excluded
    rows are rare, so the extra reads almost never run. *stmt* must be fully
    ordered for the pages to be disjoint.

    *endpoints* names the node ids (or paths) a row carries; the default reads
    ``source_node_id`` and ``target_node_id``. With *keep_excluded*, the
    excluded rows read before the last allowed one stay in the result, in
    order, for a caller that reports what it skipped; only allowed rows count
    toward *limit*.
    """
    page = (await session.execute(stmt.limit(limit))).all()
    if not spec:
        return list(page)
    out: list = []
    allowed = 0
    offset = 0
    size = limit
    while True:
        for row in page:
            if allowed >= limit:
                break
            if any(node_is_excluded(n, spec) for n in endpoints(row)):
                if keep_excluded:
                    out.append(row)
                continue
            out.append(row)
            allowed += 1
        if allowed >= limit or len(page) < size:
            return out
        offset += size
        size = limit * 4
        page = (await session.execute(stmt.limit(size).offset(offset))).all()


def decision_is_excluded(decision_row: Any, spec: Any) -> bool:
    """True when a DecisionRecord is anchored entirely in excluded paths.

    Decision mining can predate an exclude_patterns / info-exclude change, so
    records anchored in vendored trees (a checked-in venv's site-packages, a
    local-only scratch dir) survive in the DB and would surface as the repo's
    "top decisions". A record whose affected files are ALL excluded is noise;
    one with no affected files at all is kept (nothing to judge it by).
    Paths are normalized to forward slashes — ``affected_files_json`` stores
    OS-native separators.

    Confirmed records are exempt. The file list is where an extractor *read* a
    decision, not what makes it true, and once a human has marked one ``active``
    that provenance has been superseded by their judgement. Measured on this
    repo: all 18 records this rule dropped were ``active``, a quarter of the
    confirmed corpus, and they included both records answering "why ruff check
    and not ruff format" — a rule so plainly repo-wide that it had been written
    into CLAUDE.md by hand while the store already held it. What the rule is
    aimed at is unreviewed machine output from a tree the user said to ignore,
    and that is exactly what ``proposed`` marks.
    """
    if spec is None:
        return False
    if getattr(decision_row, "status", None) == "active":
        return False
    try:
        affected = json.loads(getattr(decision_row, "affected_files_json", None) or "[]")
    except (ValueError, TypeError):
        return False
    paths = [p.replace("\\", "/") for p in affected if isinstance(p, str) and p]
    if not paths:
        return False
    return all(is_excluded(p, spec) for p in paths)
