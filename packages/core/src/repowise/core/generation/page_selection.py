"""Resolve a user intent into the set of wiki page ids to (re)generate.

``repowise generate`` lets a user name *which* pages to write with a model:
everything unwritten, everything, a path prefix, explicit ids, or the stale
ones. This module turns that intent into a concrete id set, evaluated against
the pages that already exist in the wiki.

It is deliberately pure: it takes a list of lightweight :class:`PageRecord`
views (built by the CLI/server from the persisted pages) plus a
:class:`PageSelectionIntent`, and returns a ``set[str]`` of page ids. The
scoped generation engine (``generate_all(only_page_ids=...)``) consumes that
set verbatim, and the cascade layer expands it before it reaches the engine.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from repowise.core.generation.models import MODEL_WRITTEN_PAGE_TYPES

# Page freshness values that count as "needs refresh" for ``--stale``.
#
# Public because it is the product's one definition of the word. The MCP
# ``get_context`` freshness block reports the same judgement to an agent that
# ``repowise generate --stale`` acts on, and it used to reach that judgement by
# thresholding ``confidence`` instead, which is a different axis and on a
# keyless index a permanently wrong answer. Two spellings of "stale" in one
# product is how they drift apart, so there is one.
STALE_STATUSES = frozenset({"stale", "expired"})


def is_stale_status(status: str | None) -> bool:
    """Whether a page's ``freshness_status`` counts as stale."""
    return status in STALE_STATUSES


@dataclass(frozen=True)
class PageRecord:
    """A minimal view of one persisted wiki page.

    Built by the caller from the page store (id, type, target path, provenance
    and freshness). Kept tiny so the resolver never depends on persistence
    models and stays trivially unit-testable.
    """

    page_id: str
    page_type: str
    target_path: str
    is_template: bool
    freshness_status: str = "fresh"
    # A user hand-requested this page (UI "Generate doc"): it must be
    # regenerated every run regardless of the selection heuristic (issue
    # #812), so the doc keeps following the code.
    pinned: bool = False
    # Built from code on every run, whatever its type (``is_model_free``).
    model_free: bool = False

    @property
    def is_stale(self) -> bool:
        return is_stale_status(self.freshness_status)


@dataclass(frozen=True)
class PageSelectionIntent:
    """What the user asked to generate.

    The flags and filters are additive: the resolved set is the union of every
    non-empty selector. An intent with nothing set resolves to the default the
    caller chooses (``repowise generate`` defaults to ``unwritten``); this
    module does not invent a default, it just unions what it is given.
    """

    all_pages: bool = False
    unwritten: bool = False
    stale: bool = False
    path_globs: tuple[str, ...] = ()
    page_ids: tuple[str, ...] = ()
    # Literal directory prefixes under the repository root (the server's
    # ``path_prefix``). Not globs: ``src`` selects ``src`` and ``src/...`` only,
    # and characters like ``[``, ``*`` or a trailing space are part of the name.
    # Last, so positional construction of the earlier fields keeps its order.
    path_prefixes: tuple[str, ...] = ()

    def is_empty(self) -> bool:
        return not (
            self.all_pages
            or self.unwritten
            or self.stale
            or self.path_globs
            or self.path_prefixes
            or self.page_ids
        )


@dataclass
class PageSelectionResult:
    """Resolved id set plus what was asked for but not found.

    ``unknown_page_ids`` lets the caller warn on an explicit ``--page`` id that
    matches no existing page (a typo, or a page type that must be generated
    fresh) rather than silently dropping it.
    """

    page_ids: set[str] = field(default_factory=set)
    unknown_page_ids: tuple[str, ...] = ()

    def __len__(self) -> int:
        return len(self.page_ids)


def _compile_globs(globs: tuple[str, ...]) -> list[Any]:
    """Compile each glob with the one engine for user-written globs (#5779).

    Gitignore semantics, as in health rules and exclude patterns: a lone ``*``
    stops at one directory, ``**/x`` also matches ``x`` at the root, and a bare
    prefix like ``packages/cli`` matches everything under it, so callers can
    pass a directory without a trailing ``/**``. Backslashes are taken as path
    separators, so a Windows-style ``src\\cli`` works.
    """
    from repowise.core.analysis.health.config import compile_glob

    return [compile_glob(raw.replace("\\", "/")) for raw in globs]


# Page types whose ``target_path`` is a directory (written without a trailing
# slash). Only these are also tried as a directory, so a directory-only glob
# like ``src/`` selects the ``src`` module page but ``*.py/`` never selects a
# file page.
_DIRECTORY_PAGE_TYPES = frozenset({"module_page"})


def _matches_glob(record: PageRecord, matchers: list[Any]) -> bool:
    """True if *record*'s target path (slash-normalized) matches any compiled glob."""
    norm = record.target_path.replace("\\", "/")
    candidates = [norm, f"{norm}/"] if record.page_type in _DIRECTORY_PAGE_TYPES else [norm]
    return any(m.match_file(c) for m in matchers for c in candidates)


def _under_prefix(record: PageRecord, prefixes: tuple[str, ...]) -> bool:
    """True if *record*'s target path is a root-relative prefix or lies under it.

    Compared literally at a path-separator boundary: ``src`` matches ``src`` and
    ``src/a.py``, not ``srcs/c.py`` nor ``vendor/src/b.py``.
    """
    norm = record.target_path.replace("\\", "/")
    return any(norm == p or norm.startswith(f"{p}/") for p in prefixes)


def resolve_page_selection(
    records: list[PageRecord],
    intent: PageSelectionIntent,
) -> PageSelectionResult:
    """Resolve *intent* against the existing *records* into a page-id set.

    The result is the union of every selector the intent sets:

    * ``all_pages`` — every existing page.
    * ``unwritten`` — every model-written page type (``MODEL_WRITTEN_PAGE_TYPES``)
      still stamped template, i.e. the pages a model has not written yet.
      Structural pages are always templates and never written by a model, so
      they are not "unwritten"; seeding them would also make the ``dependents``
      cascade pull in the module pages above them even when those are written.
    * ``stale`` — every page whose freshness is stale or expired.
    * ``path_globs`` — every page whose ``target_path`` matches a glob/prefix.
    * ``path_prefixes`` — every page at or under a literal root-relative directory.
    * ``page_ids`` — the named ids, when they exist. Names that match no record
      are returned in ``unknown_page_ids`` instead of being included.
    """
    by_id = {r.page_id: r for r in records}
    selected: set[str] = set()

    if intent.all_pages:
        selected.update(by_id)
    if intent.unwritten:
        selected.update(
            r.page_id for r in records if r.is_template and r.page_type in MODEL_WRITTEN_PAGE_TYPES
        )
    if intent.stale:
        selected.update(r.page_id for r in records if r.is_stale)
    # Pinned pages are regenerated unconditionally: the user asked for this
    # doc once and it should keep following the code (issue #812).
    selected.update(r.page_id for r in records if r.pinned)
    if intent.path_globs:
        matchers = _compile_globs(intent.path_globs)
        selected.update(r.page_id for r in records if _matches_glob(r, matchers))
    if intent.path_prefixes:
        selected.update(r.page_id for r in records if _under_prefix(r, intent.path_prefixes))

    unknown: list[str] = []
    for pid in intent.page_ids:
        if pid in by_id:
            selected.add(pid)
        else:
            unknown.append(pid)

    return PageSelectionResult(page_ids=selected, unknown_page_ids=tuple(unknown))
