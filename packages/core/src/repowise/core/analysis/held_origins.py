"""The stored origins a surface holds out, and the one scope every hotspot count uses.

Import-light on purpose: the portable folds (module health, area rollups) count
hotspots too, and must not pull in the analyzer, the parser or the database to
do it. :mod:`.finding_registry` re-exports the held sets and
:func:`stored_origin` from here.
"""

from __future__ import annotations

from typing import Any

__all__ = [
    "HELD_ORIGINS",
    "HOTSPOT_HELD_ORIGINS",
    "MAP_HELD_ORIGINS",
    "counts_as_hotspot",
    "shown_hotspot_count",
    "stored_origin",
]

#: The stored ``code_origin`` values a health finding is never served on.
HELD_ORIGINS: tuple[str, ...] = ("vendored", "generated")

#: The stored ``code_origin`` values the area map leaves out until the reader
#: brings them back: tests, docs examples, build files and data folders' code,
#: plus everything no health finding is served on. Prose docs have no health
#: row, so never appear.
MAP_HELD_ORIGINS: tuple[str, ...] = ("test", "docs_example", "build", "data", *HELD_ORIGINS)

#: The origins the Code Health hotspot list holds out until the reader brings
#: one back. Every hotspot count a page quotes uses this scope, so the number on
#: a card is the number of rows its link opens.
HOTSPOT_HELD_ORIGINS: frozenset[str] = frozenset(MAP_HELD_ORIGINS)


def stored_origin(code_origin: Any, is_test: Any, *, unscored_path: str | None = None) -> str:
    """A row's origin, reading a row stamped before ``code_origin`` off ``is_test``.

    *unscored_path* names a file with no health row: its origin comes from the
    path (:func:`repowise.core.code_origin.path_origin`), so a test fixture that
    was never parsed reads ``test``, not ``production``.
    """

    if isinstance(code_origin, str) and code_origin:
        return code_origin

    if unscored_path:
        from repowise.core.code_origin import path_origin

        return path_origin(unscored_path)

    return "test" if is_test is True else "production"


def counts_as_hotspot(
    is_hotspot: Any,
    code_origin: Any,
    is_test: Any,
    held: frozenset[str] = HOTSPOT_HELD_ORIGINS,
    *,
    unscored_path: str | None = None,
) -> bool:
    """Whether a file is one of the hotspots the list shows in *held*'s scope.

    The in-memory form of ``services.hotspots.count_hotspots``: a flagged file
    counts unless its stored origin is held. A file with no health row reads
    its origin from *unscored_path* when the caller passes it, as the list does.
    """
    return (
        bool(is_hotspot)
        and stored_origin(code_origin, is_test, unscored_path=unscored_path) not in held
    )


def shown_hotspot_count(git_meta_map: Any, origins: Any) -> int:
    """How many hotspots the list shows, from a run's git rows and its files' origins.

    ``count_hotspots`` before the rows are stored: *origins* maps a scored
    file to its ``code_origin``, and a file with none reads its path.
    """
    return sum(
        counts_as_hotspot(
            meta.get("is_hotspot"),
            origins.get(path),
            None,
            unscored_path=None if path in origins else path,
        )
        for path, meta in (git_meta_map or {}).items()
    )
