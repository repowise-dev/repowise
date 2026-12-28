"""The append-only registry of store-format migrations.

Each :class:`Migration` describes the upgrade impact of moving the store *to*
a given :data:`~repowise.core.upgrade.version.STORE_FORMAT_VERSION`. Adding a
future migration is a single appended entry — there is no control flow to edit,
which keeps the upgrade path scalable as the format evolves.

A migration applies to a store whose recorded version is ``< to_version`` and
whose target (the running build) is ``>= to_version``; :func:`migrations_between`
returns exactly those, in order.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from .verdict import UpgradeActionKind, UpgradeTier


@dataclass(frozen=True, slots=True)
class Migration:
    """One step in the store-format history.

    ``to_version``
        The store format version this entry introduces.
    ``tier``
        The upgrade impact (see :class:`UpgradeTier`).
    ``summary``
        One line shown to the user in "what's new" / upgrade notices.
    ``action``
        Optional auto action to run for ``AUTO``/``RE_PARSE`` tiers. ``None``
        for ``COMPATIBLE`` (nothing to do) and ``REINDEX_RECOMMENDED`` (never
        auto-run — we only inform).
    ``shared_store_only``
        The action is due only when the database holds more than one
        repository. Every other store passes through with nothing to do.
    """

    to_version: int
    tier: UpgradeTier
    summary: str
    action: UpgradeActionKind | None = None
    shared_store_only: bool = False


#: Ordered history of store-format migrations. APPEND ONLY — never reorder or
#: mutate shipped entries; older stores in the wild are assessed against this.
MIGRATIONS: tuple[Migration, ...] = (
    # v0 -> v1: the baseline. Legacy stores (no ``store_format_version`` field)
    # are version 0; reaching v1 needs nothing beyond the additive schema
    # reconcile that ``init_db`` already performs on every open.
    Migration(
        to_version=1,
        tier=UpgradeTier.COMPATIBLE,
        summary="Baseline store format (additive schema reconcile is automatic).",
        action=None,
    ),
    # v1 -> v2: the derived concept tree. Old stores carry per-directory module
    # pages; the current build groups files into named subsystem pages with
    # written prose and a navigable tree. No reconcile can rebuild that from the
    # old pages, so this is REINDEX_RECOMMENDED: we inform, never auto-run, and
    # `stamp` holds an un-reindexed store at v1 so the notice persists.
    Migration(
        to_version=2,
        tier=UpgradeTier.REINDEX_RECOMMENDED,
        summary=(
            "This wiki predates concept subsystem pages. A re-index builds a "
            "navigable page tree with a written page for each subsystem."
        ),
        action=None,
    ),
    # v2 -> v3: the reorganized wiki (directory-ordered chapters, per-symbol
    # spotlight selection, flow walkthroughs, rewritten subsystem prompts).
    # Page ids, selection and prompts all moved, so the first update after the
    # upgrade rebuilds the wiki once through the whole generation ladder; model
    # spend goes through the update's cost question.
    Migration(
        to_version=3,
        tier=UpgradeTier.AUTO,
        summary=(
            "This release reorganizes the wiki. The next update rebuilds it once: "
            "pages the new build no longer makes retire, and pages built from code "
            "refresh at no cost."
        ),
        action=UpgradeActionKind.REBUILD_WIKI,
    ),
    # v3 -> v4: pages are keyed by repository. Repositories in one database had
    # overwritten each other's page for the same path, and no row says which, so
    # each of them rebuilds its wiki once.
    Migration(
        to_version=4,
        tier=UpgradeTier.AUTO,
        summary=(
            "Repositories that share a database now keep their own pages. The next "
            "update of each one rebuilds its wiki once, so that every page describes "
            "its own repository."
        ),
        action=UpgradeActionKind.REBUILD_WIKI,
        shared_store_only=True,
    ),
)


def migrations_between(from_version: int, to_version: int) -> Sequence[Migration]:
    """Return migrations with ``from_version < to_version <= to_version``.

    Ordered ascending by ``to_version``. Empty when the store is already at or
    ahead of the target (e.g. a store written by a newer repowise opened by an
    older one — we never downgrade, just report nothing to do).
    """
    return tuple(m for m in MIGRATIONS if from_version < m.to_version <= to_version)


__all__ = ["MIGRATIONS", "Migration", "migrations_between"]
