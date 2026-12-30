"""What every first-look section reads, loaded once per report.

The facts are :func:`load_repo_facts`, the same filtered rows ``repowise next``
ranks, so the report and ``next`` cannot disagree about a finding. The health
metrics are the stored rows every health surface serves (worst first, exclude
rules applied), and each file's origin is its stored ``code_origin``, read off
``path_origin()`` only for a file with no row.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from repowise.core.code_origin import path_origin

#: The one origin whose findings the report lists; Hygiene is the exception,
#: where the origin is the finding.
PRODUCTION = "production"


class UnavailableError(Exception):
    """A section's store could not be read; the report names it instead."""


@dataclass
class FirstLookContext:
    session: Any
    repository_id: str
    #: The checkout; ``None`` where none is at hand (a served snapshot).
    repo_root: Path | None
    #: :class:`~repowise.core.analysis.actions.facts.RepoFacts`.
    facts: Any
    #: Stored health metric rows, worst first.
    metrics: list[Any] = field(default_factory=list)
    #: What scopes every item id to this repository (:func:`repository_scope`).
    repository: str = ""
    #: Do next's order, by action id (:func:`do_next_places`), after the
    #: person's answers, as the overview lists it.
    places: Mapping[str, int] = field(default_factory=dict)
    #: The same before any answer, so a section's rows do not move as items close.
    order: Mapping[str, int] = field(default_factory=dict)
    #: ``lookup`` and ``alias`` for the dead-code cross-repo cut
    #: (``dead_code.serving.serve_findings``); ``None`` outside a workspace.
    cross_repo: Mapping[str, Any] | None = None
    _origins: dict[str, str] = field(default_factory=dict)
    _cache: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        from repowise.core.analysis.finding_registry import stored_origin

        self._origins = {
            m.file_path: stored_origin(m.code_origin, m.is_test)
            for m in self.metrics
            if getattr(m, "file_path", None)
        }

    def origin(self, path: str) -> str:
        """The stored origin of *path*, else ``path_origin()``."""
        return self._origins.get(path) or path_origin(path)

    def is_production(self, path: str) -> bool:
        return self.origin(path) == PRODUCTION

    def fix_place(self, fix_id: str) -> int | None:
        """The Do next place of the Fix first item *fix_id*; ``None`` when not listed."""
        from repowise.core.analysis.actions.model import action_id

        return self.places.get(action_id("fix_first", fix_id))

    def metric(self, path: str) -> Any | None:
        """The stored health metric row of *path*, or ``None``."""
        if "metrics" not in self._cache:
            self._cache["metrics"] = {m.file_path: m for m in self.metrics}
        return self._cache["metrics"].get(path)

    @property
    def origins(self) -> dict[str, str]:
        """Stored origin per file with a health row."""
        return self._origins

    @property
    def rules(self) -> Any:
        """The rules' :class:`~repowise.core.analysis.actions.context.RepoContext`."""
        if "rules" not in self._cache:
            from repowise.core.analysis.actions.context import build_context

            self._cache["rules"] = build_context(self.facts)
        return self._cache["rules"]

    def require(self, store: str) -> None:
        """Raise :class:`UnavailableError` when the facts could not read *store*."""
        reason = self.facts.unavailable.get(store)
        if reason:
            raise UnavailableError(reason)


async def load_context(
    session: Any,
    repository_id: str,
    repo_root: Path | None = None,
    *,
    facts: Any | None = None,
    cross_repo: Mapping[str, Any] | None = None,
) -> FirstLookContext:
    """The context at the index now; *facts* are :func:`load_repo_facts`, read here when not given."""
    from repowise.core.persistence.crud.analysis.actions import load_repo_facts
    from repowise.core.persistence.crud.analysis.health.metrics import get_health_metrics

    if facts is None:
        facts = await load_repo_facts(session, repository_id, **(cross_repo or {}))
    metrics = await get_health_metrics(session, repository_id)
    scope = await repository_scope(session, repository_id, repo_root)
    places, order = await _do_next(session, repository_id, facts)
    return FirstLookContext(
        session,
        repository_id,
        repo_root,
        facts,
        metrics,
        repository=scope,
        places=places,
        order=order,
        cross_repo=cross_repo,
    )


async def _do_next(
    session: Any, repository_id: str, facts: Any
) -> tuple[dict[str, int], dict[str, int]]:
    """Do next's places after the person's answers, and before any."""
    from repowise.core.analysis.actions import rank_actions, rule_actions
    from repowise.core.analysis.actions.engine import do_next_places
    from repowise.core.persistence.crud.analysis.actions import get_action_states

    try:
        async with session.begin_nested():
            states = await get_action_states(session, repository_id)
    except Exception:  # an index from before answers were kept
        states = {}
    ruled, now = rule_actions(facts), datetime.now(UTC)
    order = do_next_places(rank_actions(ruled, now=now))
    return do_next_places(rank_actions(ruled, states, now=now)) if states else order, order


async def repository_scope(session: Any, repository_id: str, repo_root: Path | None) -> str:
    """What scopes the repository's item ids: its remote as a ``host/path`` key
    (:func:`~repowise.core.forges.remote.canonical_key`), which survives a moved
    or renamed checkout and tells two same-named repositories apart; else the
    index's name for it, else the checkout's folder."""
    from repowise.core.forges.remote import canonical_key
    from repowise.core.persistence.models import Repository

    repo = await session.get(Repository, repository_id)
    if repo is not None and (key := canonical_key(repo.url or "")):
        return key
    if repo is not None and repo.name:
        return repo.name
    return repo_root.name if repo_root else ""


__all__ = ["PRODUCTION", "FirstLookContext", "UnavailableError", "load_context", "repository_scope"]
