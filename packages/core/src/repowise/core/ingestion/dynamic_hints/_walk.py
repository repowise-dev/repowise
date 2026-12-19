"""Pruned filesystem walk for dynamic-hint extractors.

The implementation now lives in :mod:`repowise.core.fs_walk` — the single
shared pruned walk used by every repo-wide scan (resolvers, external
systems, tsconfig discovery, dynamic hints). This module re-exports it so
existing extractor imports keep working.

Behavior note vs the historical private copy: the shared walk also prunes
**nested git repositories** (a subdirectory with its own ``.git``), which
is what dynamic hints want too — settings/router files from a vendored or
sibling checkout are not this repo's hints.

Dynamic hints keep the *derived-output* prune set and skip build and report
output through the traverser's ``is_output_dir``: hint extraction reads
source files, and derived copies of them only add noise, while a source
package named ``build`` or ``coverage`` is indexed and must be read. They
also skip the index's policy-blocked dirs (``vendor``, ``fixtures``), so a
standalone walk reads the same trees the indexed file list feeds them.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

from repowise.core.fs_walk import POLICY_BLOCKED_DIRS, PRUNED_DIRS_DERIVED
from repowise.core.fs_walk import iter_files as _shared_iter_files
from repowise.core.fs_walk import iter_glob as _shared_iter_glob
from repowise.core.ingestion.traverser import is_output_dir

PRUNED_DIRS: frozenset[str] = PRUNED_DIRS_DERIVED | POLICY_BLOCKED_DIRS

__all__ = ["PRUNED_DIRS", "is_output_dir", "iter_files", "iter_glob"]


def iter_glob(root: Path, pattern: str) -> Iterator[Path]:
    """Historical dynamic-hints walk: shared iter_glob + derived-dirs pruning."""
    return _shared_iter_glob(root, pattern, prune_dirs=PRUNED_DIRS, prune=is_output_dir)


def iter_files(root: Path) -> Iterator[Path]:
    return _shared_iter_files(root, prune_dirs=PRUNED_DIRS, prune=is_output_dir)
