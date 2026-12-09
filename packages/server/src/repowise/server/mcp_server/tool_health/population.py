"""The file population one get_health call describes, and the targets within it."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select

from repowise.core.analysis.health.counts import parse_counts
from repowise.core.analysis.health.counts import project as project_counts
from repowise.core.analysis.health.models import split_by_origin
from repowise.core.analysis.health.rows import scored_rows
from repowise.core.analysis.health.scope import parse_scope, rows_in_scope
from repowise.core.persistence.crud.analysis.health import health_exclude_spec
from repowise.core.persistence.crud.analysis.plain_rows import plain_rows
from repowise.core.persistence.models import HealthFileMetric
from repowise.server.mcp_server._helpers import filter_rows_by_attr
from repowise.server.mcp_server.tool_health.request import HealthRequest
from repowise.server.mcp_server.tool_health.targets import _expand_module_targets


@dataclass
class Population:
    """Metric rows after exclude config, ``scope`` and ``counts``, plus targets."""

    all_metrics: list[HealthFileMetric]
    exclude_spec: Any
    excluded_paths: set[str]
    reported_scope: str
    scope_paths: set[str] | None
    # Indexed files the ``scope`` left out, so a target among them says that
    # instead of ``not_indexed``.
    out_of_scope_paths: set[str]
    reported_counts: str
    unscored_files: int
    unscored_paths: set[str]
    # Files stored with no score because health has no dialect for their
    # language. Out of every block; a target among them says so.
    unanalysed_paths: set[str]
    file_targets: list[str]
    matched_modules: set[str]
    scoped: bool
    effective_targets: list[str]
    #: Every stored metric row by path, before any narrowing: the file holds
    #: read a finding's file origin and test flag off it.
    files: dict[str, Any] = field(default_factory=dict)

    @property
    def code_shape(self) -> bool:
        return self.reported_counts == "code_shape"

    @property
    def nothing_resolved(self) -> bool:
        return self.scoped and not self.effective_targets

    @property
    def target_paths(self) -> tuple[str, ...] | None:
        """The targets as a read filter; ``None`` means the whole repository."""
        return tuple(self.effective_targets) if self.scoped else None

    def in_scope_rows(self, rows: list, attr: str = "file_path") -> list:
        rows = filter_rows_by_attr(rows, attr, self.exclude_spec)
        if self.scope_paths is None:
            return rows
        return [r for r in rows if getattr(r, attr, None) in self.scope_paths]

    def in_counts_findings(self, rows: list) -> list:
        """A history finding cannot explain a score its half was taken out
        of, so it is not part of the code-shape reading."""
        return split_by_origin(rows)[0] if self.code_shape else rows


async def load_population(
    session: Any, repository: Any, repo_path: Any, req: HealthRequest
) -> Population:
    """Read the metric rows and narrow them the way every block will see them."""
    # Plain rows, not entities: every block only reads them, and an entity per
    # file costs most of a call's fixed time on a large repository.
    all_metrics_q = select(*HealthFileMetric.__table__.columns).where(
        HealthFileMetric.repository_id == repository.id
    )
    # The rule the CLI, get_overview and status count files by. The MCP-wide
    # spec adds the gitignore stack, which hid a tracked file its pattern
    # matched and left get_health one file short of every other surface.
    exclude_spec = await health_exclude_spec(session, repository.id, repo_path)
    indexed_rows = plain_rows(await session.execute(all_metrics_q))
    all_metrics = filter_rows_by_attr(indexed_rows, "file_path", exclude_spec)
    # Lets an unresolved target report "excluded" rather than "no_such_path".
    # Computed before ``scope`` narrows, or test files would count as excluded.
    excluded_paths = {m.file_path for m in indexed_rows} - {m.file_path for m in all_metrics}

    # The production scope drops whole files from every block at once, like
    # the exclude config, so every block agrees on the file set.
    reported_scope = parse_scope(req.scope)
    scope_paths: set[str] | None = None
    out_of_scope_paths: set[str] = set()
    if reported_scope == "production":
        in_config = {m.file_path for m in all_metrics}
        all_metrics = rows_in_scope(reported_scope, all_metrics)
        scope_paths = {m.file_path for m in all_metrics}
        out_of_scope_paths = in_config - scope_paths

    # Before ``counts``, so a file nobody measured is reported as that rather
    # than as a code-shape reading with no recorded split.
    listed = all_metrics
    unanalysed_paths = {m.file_path for m in all_metrics if m.score is None}
    all_metrics = scored_rows(all_metrics)

    # Composes with the scope: a re-read off the stored structure/history
    # split, not a rescore. Findings narrow by origin, not by path, so a row
    # it cannot read lands in ``unscored_files`` with its findings intact.
    reported_counts = parse_counts(req.counts)
    unscored_files = 0
    unscored_paths: set[str] = set()
    if reported_counts == "code_shape":
        before = {m.file_path for m in all_metrics}
        all_metrics, unscored_files = project_counts(req.counts, all_metrics)
        unscored_paths = before - {m.file_path for m in all_metrics}

    file_targets, matched_modules = _expand_module_targets(
        listed, req.module_targets, req.file_targets
    )
    # Keyed off the raw targets, not the resolved ones: a target that resolves
    # to nothing must not fall through to repo-wide numbers.
    scoped = bool(req.raw_targets)
    return Population(
        all_metrics=all_metrics,
        exclude_spec=exclude_spec,
        excluded_paths=excluded_paths,
        reported_scope=reported_scope,
        scope_paths=scope_paths,
        out_of_scope_paths=out_of_scope_paths,
        reported_counts=reported_counts,
        unscored_files=unscored_files,
        unscored_paths=unscored_paths,
        unanalysed_paths=unanalysed_paths,
        file_targets=file_targets,
        matched_modules=matched_modules,
        scoped=scoped,
        effective_targets=file_targets if scoped else [],
        files={m.file_path: m for m in indexed_rows},
    )
