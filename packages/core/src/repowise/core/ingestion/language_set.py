"""Which source-code file extensions were supported when the index was last written.

An index records the supported extension set from :data:`EXTENSION_TO_LANGUAGE`
in ``state.json`` next to ``last_sync_commit``. When a release adds language
support, files with the newly covered extensions are unchanged in git, so the
commit diff alone never parses them. :func:`resolve_newly_covered_extensions`
identifies those newly covered extensions so every incremental update path can
feed their tracked files back into the parse without requiring ``update --full``
or a provider.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from pathlib import Path, PurePosixPath
from typing import Any

import structlog

from .models import EXTENSION_TO_LANGUAGE

_log = structlog.get_logger(__name__)

#: ``state.json`` key: sorted list of supported lowercase file extensions.
SUPPORTED_EXTENSIONS_KEY = "supported_extensions"


def current_supported_extensions() -> frozenset[str]:
    """Lowercase file extensions currently mapped to a language."""
    return frozenset(ext.lower() for ext in EXTENSION_TO_LANGUAGE)


def stamp_supported_extensions(state: dict[str, Any]) -> None:
    """Record the running supported extension set in *state*.

    Call only after a clean persist (or on a confirmed no-op) so a failed run
    leaves the previous stamp in place and retries on the next update.
    """
    state[SUPPORTED_EXTENSIONS_KEY] = sorted(current_supported_extensions())


def stored_supported_extensions(state: Mapping[str, Any]) -> frozenset[str] | None:
    """The stamped extension set in *state*, or ``None`` if absent or invalid."""
    stored = state.get(SUPPORTED_EXTENSIONS_KEY)
    if not isinstance(stored, list):
        return None
    if not all(isinstance(ext, str) for ext in stored):
        return None
    return frozenset(ext.lower() for ext in stored)


def newly_covered_extensions(
    stored: Iterable[str],
    current: Iterable[str] | None = None,
) -> frozenset[str]:
    """Extensions present in *current* that were not in *stored*."""
    curr = (
        current_supported_extensions()
        if current is None
        else frozenset(ext.lower() for ext in current)
    )
    prev = frozenset(ext.lower() for ext in stored)
    return curr - prev


def language_set_moved(state: Mapping[str, Any]) -> bool:
    """Whether the supported extension set differs from the stamp (offline).

    An index written before this key existed returns ``True`` so the next
    update checks whether any tracked supported extension is missing from the
    store and then backfills the stamp. Once stamped, matching sets short-circuit
    with no git or database reads.
    """
    stored = stored_supported_extensions(state)
    if stored is None:
        return True
    return stored != current_supported_extensions()


async def resolve_newly_covered_extensions(
    repo_path: Path,
    state: Mapping[str, Any],
    *,
    exclude_patterns: Iterable[str] = (),
) -> frozenset[str] | None:
    """Extensions this update owes a re-parse for *repo_path*, or ``None`` if unknown.

    When *state* carries a stamped extension set, this returns the pure set
    difference ``current - stored``. When *state* predates the stamp, it
    inspects tracked files whose suffix is currently supported and checks which
    of those extensions have no file node in the stored graph yet: existing
    indexes that already hold their repo's languages avoid a wasted re-parse,
    while repos that gained newly supported files (e.g. ``.vb`` after upgrading
    to a release with VB.NET support) automatically index them.

    Returns ``None`` when the tracked-file listing or store read fails so the
    caller leaves ``supported_extensions`` unstamped and retries on the next
    update rather than silently marking the set as current.
    """
    current = current_supported_extensions()
    stored = stored_supported_extensions(state)
    if stored is not None:
        return current - stored

    candidate = _tracked_supported_extensions(repo_path, current, exclude_patterns=exclude_patterns)
    if candidate is None:
        return None
    if not candidate:
        return frozenset()
    try:
        from .extractor_claims import _indexed_extensions

        indexed = await _indexed_extensions(repo_path, candidate)
    except Exception:
        _log.debug("language_set_inference_failed", exc_info=True)
        return None
    return frozenset(candidate - indexed)


def _tracked_supported_extensions(
    repo_path: Path,
    supported: frozenset[str],
    *,
    exclude_patterns: Iterable[str] = (),
) -> set[str] | None:
    """Subset of *supported* seen among git-tracked files under *repo_path*.

    Returns ``set()`` for non-git paths (no ``git ls-files`` to retry later)
    and ``None`` when listing a git repo fails unexpectedly.
    """
    from fnmatch import fnmatch

    from git import InvalidGitRepositoryError, NoSuchPathError, Repo

    try:
        repo = Repo(str(repo_path), search_parent_directories=True)
        raw = repo.git.ls_files("-z")
    except (InvalidGitRepositoryError, NoSuchPathError):
        return set()
    except Exception:
        _log.debug("language_set_ls_files_failed", exc_info=True)
        return None

    patterns = [p for p in exclude_patterns if p]
    found: set[str] = set()
    for path in raw.split("\0"):
        if not path:
            continue
        if patterns and any(fnmatch(path, pat) for pat in patterns):
            continue
        suffix = PurePosixPath(path).suffix.lower()
        if suffix in supported:
            found.add(suffix)
    return found
