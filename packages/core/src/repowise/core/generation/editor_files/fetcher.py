"""EditorFileDataFetcher: queries the repowise DB and returns EditorFileData.

All queries operate on already-persisted data — no LLM calls required.
Uses the existing CRUD layer where possible; raw selects for aggregate queries.
"""

from __future__ import annotations

import dataclasses
import json
import re
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from repowise.core.analysis.health.grading import (
    BAND_LABEL,
    analysed_note,
    analysed_share,
    headline_band,
)
from repowise.core.analysis.health.perf.coverage import coverage_for_metrics
from repowise.core.analysis.health.ranking import worst_in_scope
from repowise.core.analysis.health.rows import split_unscored
from repowise.core.analysis.health.scoring import hotspot_health, nloc_weighted_score
from repowise.core.analysis.health.trends import DECLINE_LOOKBACK, hotspot_trend
from repowise.core.entry_candidacy import conventional_entry_stems
from repowise.core.generation.entry_points import (
    orientation_entry_points_view,
    rank_entry_points,
)
from repowise.core.index_scope import load_index_scope, resolve_index_scope
from repowise.core.ingestion.languages.registry import REGISTRY
from repowise.core.ingestion.tech_stack import detect_build_commands, detect_tech_stack
from repowise.core.persistence import crud
from repowise.core.persistence.crud.analysis.fix_first import load_fix_first, without_sources
from repowise.core.persistence.crud.analysis.performance import measured_hotspot_ids
from repowise.core.persistence.crud.decision_private import servable_rows
from repowise.core.persistence.models import (
    DecisionRecord,
    GitMetadata,
    GraphNode,
    HealthFileMetric,
    Page,
)

from .data import (
    CodeHealthBlock,
    DecisionSummary,
    EditorFileData,
    HotspotFile,
    KeyModule,
    KGLayerSummary,
    KGTourStepSummary,
)
from .sections import load_sections, resolve_sections

# Maximum items per section: the block is read into every agent turn.
_MAX_MODULES = 6
_MAX_ENTRY_POINTS = 10
_MAX_HOTSPOTS = 5
#: Pinned decisions are the only ones listed by name; the rest are a pointer.
_MAX_PINNED_DECISIONS = 5
#: A pinned line is paid on every turn; the full record is one ``get_why`` away.
_MAX_PIN_TITLE_CHARS = 80
_MAX_FIX_FIRST = 3


def _pinned(records: list, pinned_ids: set[str]) -> list:
    """The records a person pinned as law, in the order given."""
    return [r for r in records if r.id in pinned_ids]


def _signed_by(signature) -> str:
    """The mark for a decision a person did not sign, else ``""``.

    An agent reads this block as standing rules, so one it accepted itself has
    to be legible as that rather than as the team's. A person's acceptance is
    the ordinary case and is left unmarked, which is also what keeps the line
    cheap: these files are read into every session.
    """
    if signature is None or signature.kind == "person":
        return ""
    if signature.kind == "agent":
        who = signature.accepter or "an agent"
        return f" [accepted by {who}, not a person]"
    if signature.kind == "import":
        return " [accepted by a tracked file]"
    return " [signer not recorded]"


class EditorFileDataFetcher:
    """Fetches all data needed to render an editor-file template."""

    def __init__(
        self,
        session: AsyncSession,
        repo_id: str,
        repo_path: Path,
        *,
        sections: Iterable[str] | None = None,
    ) -> None:
        self._session = session
        self._repo_id = repo_id
        self._repo_path = repo_path
        # ``None`` reads ``editor_files.sections`` from the repo's config.
        self._sections = (
            load_sections(repo_path) if sections is None else resolve_sections(list(sections))
        )

    async def fetch(self) -> EditorFileData:
        """Run the queries the configured sections need and return EditorFileData."""
        s = self._sections
        repo = await crud.get_repository(self._session, self._repo_id)
        repo_name = repo.name if repo else self._repo_path.name

        kg_layers, kg_tour = await self._get_kg_data()

        # The index's sync time, never the render time. The API reports it; the
        # files name neither date nor commit: they are often tracked in git, where
        # either would change them on every sync and conflict between branches.
        # The MCP ``_meta`` envelope reports freshness instead.
        synced_at = crud.index_synced_at(repo)
        from repowise.core.analysis.decisions.policy_store import layer_mode

        mode = layer_mode(self._repo_path)
        decisions_in_force, pinned = (
            await self._get_decisions() if "decisions" in s and mode != "off" else (False, [])
        )

        return EditorFileData(
            repo_name=repo_name,
            indexed_at=synced_at.strftime("%Y-%m-%d") if synced_at else "unknown",
            architecture_summary=(
                await self._get_architecture_summary() if "architecture" in s else ""
            ),
            key_modules=await self._get_key_modules() if "key_modules" in s else [],
            entry_points=await self._get_entry_points() if "entry_points" in s else [],
            tech_stack=detect_tech_stack(self._repo_path),
            hotspots=await self._get_hotspots() if "hotspots" in s else [],
            decisions=pinned,
            decisions_in_force=decisions_in_force,
            record_decisions=mode == "full",
            seed_declined=await self._seed_declined(s, mode, decisions_in_force),
            measured_evidence=await self._has_measured_evidence(),
            error_evidence=await self._has_error_runs(),
            build_commands=detect_build_commands(self._repo_path) if "commands" in s else {},
            avg_confidence=await self._get_avg_confidence(),
            code_health=(
                await self._get_code_health(full="code_health" in s, fix_first="fix_first" in s)
                if s & {"health", "code_health", "fix_first"}
                else None
            ),
            kg_layers=kg_layers,
            kg_tour=kg_tour,
            index_scope=self._get_index_scope(),
            sections=s,
            mcp_tools=self._get_mcp_tools(),
        )

    async def _has_measured_evidence(self) -> bool:
        """Whether ``get_answer`` leads a speed question with stored evidence:
        a run ranks a function (``crud.measured_costs``), or the newest run of
        a leading class ranks none for a reason it states (its time is outside
        repo code, or it was too short: ``crud.newest_unranked_note``).

        Only the pointer is written, never the rows or the note: they change
        with every run, and the file is read on every turn.
        """
        from repowise.core.evidence.payloads import view_leads

        if not self._sections & {"how_to_work", "how_to_work_full"}:
            return False  # no moment line renders it
        try:
            async with self._session.begin_nested():
                view = await crud.measured_costs(self._session, self._repo_id, limit=1)
                # The rows get_answer leads with, not benchmarks or unit-test runs alone.
                if view_leads(view):
                    return True
                # The same test get_answer's no-rows reply makes before it leads with the note.
                if await crud.unranked_reason(self._session, self._repo_id) != "not_ranked":
                    return False
                note = await crud.newest_unranked_note(self._session, self._repo_id, lead_only=True)
        except Exception:  # an index from before the evidence tables
            return False
        return note is not None

    async def _has_error_runs(self) -> bool:
        """Whether a production error run is stored (``crud.error_groups``).
        Only the pointer is written, never a group: they change every window."""
        if not self._sections & {"how_to_work", "how_to_work_full"}:
            return False  # no moment line renders it
        try:
            async with self._session.begin_nested():
                found = await crud.error_groups(self._session, self._repo_id, limit=0)
        except Exception:  # an index from before the error store
            return False
        return found is not None

    def _get_index_scope(self) -> dict:
        return load_index_scope(self._repo_path) or resolve_index_scope({})

    def _get_mcp_tools(self) -> str | list[str] | None:
        """The ``mcp.tools`` setting the server resolves its tool list from."""
        from repowise.core.repo_config import load_repo_config

        try:
            mcp = load_repo_config(self._repo_path).get("mcp")
        except Exception:  # a broken config is reported by the commands that need it
            return None
        tools = mcp.get("tools") if isinstance(mcp, dict) else None
        # A hand-edited value of another shape must not fail the write.
        return tools if isinstance(tools, (str, list)) else None

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    async def _get_architecture_summary(self) -> str:
        """The lead sentence of the repo_overview wiki page."""
        pages = await crud.list_pages(
            self._session,
            self._repo_id,
            page_type="repo_overview",
            limit=1,
        )
        return overview_lead(pages[0]) if pages else ""

    async def _get_key_modules(self) -> list[KeyModule]:
        """Top modules by PageRank with owner from git metadata."""
        # Fetch module pages sorted by their target_path (proxy for PageRank
        # ordering is applied by joining with graph_nodes).
        pages_result = await self._session.execute(
            select(Page, GraphNode.pagerank)
            .join(
                GraphNode,
                (GraphNode.repository_id == Page.repository_id)
                & (GraphNode.node_id == Page.target_path),
                isouter=True,
            )
            .where(
                Page.repository_id == self._repo_id,
                Page.page_type == "module_page",
            )
            .order_by(GraphNode.pagerank.desc().nulls_last())
            .limit(_MAX_MODULES)
        )
        rows = pages_result.all()

        if not rows:
            return []

        # Build a lookup of primary owners from git_metadata
        target_paths = [row[0].target_path for row in rows]
        owner_map = await self._get_owners_for_paths(target_paths)

        modules: list[KeyModule] = []
        for page, _pagerank in rows:
            skip_preamble = _is_structure_only(page)
            purpose = _extract_sentences(
                page.content or "", max_sentences=1, skip_preamble=skip_preamble
            )
            # 80 chars cut every purpose mid-thought ("…is the **test-layer
            # ingestion subsystem** for…"); 140 fits one real clause.
            purpose = _truncate_at_word(purpose, 140).rstrip(".") if purpose else ""
            modules.append(
                KeyModule(
                    name=page.target_path,
                    purpose=purpose,
                    owner=owner_map.get(page.target_path),
                )
            )
        return modules

    async def _get_entry_points(self) -> list[str]:
        """Curated orientation entry points (re-export barrels and sinks demoted).

        Prefers the curated ``kg_project_meta`` list, and falls back to the raw
        ``is_entry_point`` flag whenever that list is absent or empty — an
        index written before the curation pass, a run with
        ``REPOWISE_KG_CURATION=0``, or a repo whose candidates were all
        filtered out.

        The fallback used to read ``ORDER BY pagerank DESC``, which is the
        ordering :mod:`repowise.core.generation.entry_points` exists to argue
        against: centrality rewards fan-in, so a package-root ``types/index.ts``
        floated above the real front door precisely because everything imports
        it. It now ranks on execution-start evidence and keeps PageRank as the
        tiebreak the shared key already defines.

        Ranking has to happen after the read, not in the ``ORDER BY``, so the
        query is bounded by the flag rather than by ``LIMIT``. Measured over 42
        local indexes the widest flag set is 9,644 rows of one path and two
        floats. That is per call, and the call is not once per run: the CLI
        makes one per editor file, and ``GET /repos/{id}/claude-md`` makes one
        per request.
        """
        meta = await crud.get_kg_project_meta(self._session, self._repo_id)
        if meta is not None:
            try:
                curated = json.loads(meta.entry_points_json or "[]")
            except (json.JSONDecodeError, TypeError):
                curated = []
            if curated:
                return orientation_entry_points_view(curated)[:_MAX_ENTRY_POINTS]

        result = await self._session.execute(
            select(GraphNode.node_id, GraphNode.pagerank, GraphNode.betweenness).where(
                GraphNode.repository_id == self._repo_id,
                GraphNode.is_entry_point == True,  # noqa: E712
            )
        )
        candidates = [(node_id, pr or 0.0, bt or 0.0) for node_id, pr, bt in result.all()]
        ranked = rank_entry_points(candidates, conventional_entry_stems())
        return orientation_entry_points_view(ranked)[:_MAX_ENTRY_POINTS]

    async def _get_hotspots(self) -> list[HotspotFile]:
        """Top attention-worthy files: bug-fix history first, churn as fallback.

        Two populations, deliberately unioned rather than re-sorted. Ranking by
        fix mass inside ``is_hotspot`` alone would still be churn-gated: a file
        fixed four times last month that simply is not busy could never appear.
        So the filter admits bug magnets too, and the order puts fix evidence
        ahead of commit counts, because the section's own instruction is to call
        ``get_risk`` (a defect tool) before editing.

        Churn stays the fallback and the tie-break. A repo whose commit messages
        do not follow a fix convention has zero fix mass everywhere, and this
        degrades to exactly the churn ordering it had before rather than to an
        empty section.

        The fix columns come from the same row the churn columns already did, so
        this is the same single query it was.

        Filtered to files that exist in the checkout. A ``git_metadata`` row
        outlives its file when the deleted-file prune refuses a run that looks
        like a broken checkout, and a fix-heavy file that was deleted would
        otherwise rank first in "files that need care" forever. The limit is
        applied after the filter, so a dropped row cannot leave the list short.
        """
        result = await self._session.execute(
            select(
                GitMetadata.file_path,
                GitMetadata.churn_percentile,
                GitMetadata.commit_count_90d,
                GitMetadata.primary_owner_name,
                GitMetadata.prior_defect_count,
                GitMetadata.bug_magnet,
                GitMetadata.last_fix_at,
            )
            .where(
                GitMetadata.repository_id == self._repo_id,
                (GitMetadata.is_hotspot == True)  # noqa: E712
                | (GitMetadata.bug_magnet == True),  # noqa: E712
            )
            .order_by(
                GitMetadata.bug_magnet.desc(),
                GitMetadata.fix_mass.desc(),
                GitMetadata.churn_percentile.desc(),
                GitMetadata.file_path.asc(),  # deterministic tie-break
            )
        )
        hotspots: list[HotspotFile] = []
        for row in result.all():
            if len(hotspots) >= _MAX_HOTSPOTS:
                break
            if not (self._repo_path / row[0]).exists():
                continue
            last_fix_at = row[6]
            fixed_on: str | None = None
            if isinstance(last_fix_at, datetime):
                # SQLite hands these back naive; re-attach UTC before converting
                # or the date can shift by the local offset (see signals.iso_utc).
                moment = last_fix_at if last_fix_at.tzinfo else last_fix_at.replace(tzinfo=UTC)
                fixed_on = moment.astimezone(UTC).strftime("%Y-%m-%d")
            hotspots.append(
                HotspotFile(
                    path=row[0],
                    churn_percentile=round(row[1] * 100, 1),  # stored as 0.0-1.0
                    commit_count_90d=row[2],
                    owner=row[3],
                    fix_count=row[4] or 0,
                    # Never claim "bug magnet" without a date to anchor it.
                    bug_magnet=bool(row[5]) and fixed_on is not None,
                    last_fix_date=fixed_on,
                )
            )
        return hotspots

    async def _get_decisions(self) -> tuple[bool, list[DecisionSummary]]:
        """Whether any decision is in force here, and the pinned ones by name.

        These files are read into every session, so the block is a one-line
        pointer to where decisions are served (the edit-time notice and
        ``get_why``) plus the few a person pinned as law. In force is the set
        every other surface counts (``count_decisions_by_lane``'s
        ``in_force``: accepted, outside history), less records anchored
        entirely in excluded paths.

        A pinned line a person did not sign says so, because an agent reads
        this block as the team's rules.

        Working agreements are not listed by name: they are rules about how
        the work is done, which belong in the agent's own instruction files.
        They still count as in force, as they do everywhere else.
        """
        from repowise.core.analysis.decisions.lifecycle import AGREEMENT_KIND
        from repowise.core.exclusion import build_exclude_spec, decision_is_excluded
        from repowise.core.persistence.crud.authority import (
            accepted_decision_ids,
            accepted_predicate,
            decision_signatures,
            pinned_decision_ids,
        )

        # The in-force set as a set, by the rule ``in_force`` counts with.
        in_force_ids = await accepted_decision_ids(
            self._session, self._repo_id, governing_only=True
        )
        if not in_force_ids:
            return False, []
        pinned_ids = await pinned_decision_ids(self._session, self._repo_id)
        accepted = (
            select(DecisionRecord)
            .where(
                DecisionRecord.repository_id == self._repo_id,
                accepted_predicate(),
                await servable_rows(self._session),
            )
            # Pinned first, so the window below always holds them, and named
            # decisions before agreements, so agreements never crowd them out.
            .order_by(
                DecisionRecord.id.in_(pinned_ids).desc(),
                (func.coalesce(DecisionRecord.kind, "") == AGREEMENT_KIND).asc(),
                DecisionRecord.staleness_score.asc(),
                DecisionRecord.id,
            )
        )
        # Over-fetch: records anchored entirely in excluded paths (vendored
        # venvs mined before exclude rules changed) are dropped below.
        window = _MAX_PINNED_DECISIONS * 3
        exclude_spec = build_exclude_spec(self._repo_path)

        def kept(rows: Iterable[DecisionRecord]) -> list[DecisionRecord]:
            return [
                r
                for r in rows
                if r.id in in_force_ids and not decision_is_excluded(r, exclude_spec)
            ]

        rows = (await self._session.execute(accepted.limit(window))).scalars().all()
        records = kept(rows)
        if not records and len(rows) == window:
            # A full window of excluded records says nothing about the rest,
            # and "none in force" turns on the seed offer, so read past it.
            rest = await self._session.execute(accepted.offset(window))
            return bool(kept(rest.scalars())), []
        named = [r for r in records if (r.kind or "") != AGREEMENT_KIND]
        pinned = _pinned(named, pinned_ids)[:_MAX_PINNED_DECISIONS]
        signatures = await decision_signatures(self._session, self._repo_id, pinned)
        summaries = [
            DecisionSummary(
                title=_truncate_at_word(rec.title or "", _MAX_PIN_TITLE_CHARS),
                status=rec.status,
                rationale=_truncate_at_word(rec.rationale or "", 100),
                decision=_truncate_at_word(rec.decision or "", 120),
                signed_by=_signed_by(signatures.get(rec.id)),
            )
            for rec in pinned
        ]
        return bool(records), summaries

    async def _seed_declined(self, sections: frozenset[str], mode: str, in_force: bool) -> bool:
        """Whether the person declined the offer to seed decisions
        (``repowise next --dismiss decisions``), so it is not made again.
        Read only where the offer would show."""
        if "decisions" not in sections or mode != "full" or in_force:
            return False
        from repowise.core.persistence.crud.analysis.setup_facts import decisions_seed_declined

        return await decisions_seed_declined(self._session, self._repo_id)

    async def _get_avg_confidence(self) -> float:
        """Average confidence score across all wiki pages for this repo."""
        result = await self._session.execute(
            select(func.avg(Page.confidence)).where(
                Page.repository_id == self._repo_id,
            )
        )
        avg = result.scalar_one_or_none()
        return round(float(avg), 2) if avg is not None else 0.0

    async def _get_code_health(
        self, *, full: bool = True, fix_first: bool = True
    ) -> CodeHealthBlock | None:
        """Build the compact code-health block for CLAUDE.md.

        The headline KPIs, then (``full``) the pillar and performance figures and
        (``fix_first``) the lead of the Fix-first queue every other surface
        renders. ``None`` when no health data yet.
        """
        # Scored rows only: a file in a language health has no dialect for
        # carries no score, and a repository of nothing else has no block.
        # The rest are counted, so the line can say how much was analysed.
        metric_rows, unanalysed = split_unscored(
            (
                await self._session.execute(
                    select(HealthFileMetric).where(
                        HealthFileMetric.repository_id == self._repo_id,
                    )
                )
            )
            .scalars()
            .all()
        )
        if not metric_rows:
            return None

        # KPIs. The weighting is the shared one rather than a fourth copy of it:
        # this reimplemented ``nloc_weighted_score`` exactly, including the
        # zero-total-weight fallback to a plain mean. The empty case cannot
        # reach it — ``metric_rows`` is checked above.
        avg = nloc_weighted_score(metric_rows)
        # The worst file is the one ``get_overview`` and ``get_health`` name:
        # in Fix first's scope, so not a test, script or generated file.
        worst, _ = worst_in_scope(
            metric_rows, await crud.get_deduction_by_path(self._session, self._repo_id)
        )

        # Hotspot-flagged paths, and the hotspot KPI over them. Both come from
        # the shared owners now; this file used to re-derive the same weighted
        # average inline and the same path query inline, and agreed with the
        # canonical KPI only by coincidence.
        hotspot_paths = await crud.get_hotspot_file_paths(self._session, self._repo_id)
        hotspot_kpi = hotspot_health(metric_rows, hotspot_paths)

        # CEILING: when the repo has no hotspot files the honest answer is "no
        # hotspots", and every other surface now says so by omitting the number.
        # This one still substitutes the repo average, because saying nothing
        # means making the figure optional in ``claude_md.j2`` / ``agents_md.j2``
        # — and that same template line is the subject of issue #1490, which an
        # outside contributor has claimed. UPGRADE PATH: once #1490 lands and the
        # line renders conditionally, drop this fallback and pass ``hotspot_kpi``
        # straight through. Affects only repos with no recent churn at all.
        hotspot_for_claude_md = hotspot_kpi if hotspot_kpi is not None else avg
        band = headline_band(round(avg, 2), analysed_share(len(metric_rows), unanalysed))
        headline = CodeHealthBlock(
            hotspot_health=round(hotspot_for_claude_md, 2),
            average_health=round(avg, 2),
            band=BAND_LABEL[band] if band is not None else "",
            analysed_note=analysed_note(len(metric_rows), unanalysed),
            worst_score=round(worst.score, 2) if worst is not None else None,
            worst_path=worst.file_path if worst is not None else None,
            fix_first=await self._get_fix_first() if fix_first else [],
        )
        if not full:
            return headline

        # Maintainability pillar headline: NLOC-weighted over the per-file
        # maintainability scores, skipping rows that predate the split. ``None``
        # when unmeasured so the section omits the line rather than printing 10.0.
        maint_rows = [
            m for m in metric_rows if getattr(m, "maintainability_score", None) is not None
        ]
        maintainability_average: float | None = None
        if maint_rows:
            m_nloc = sum(max(m.nloc, 1) for m in maint_rows)
            maintainability_average = (
                sum(m.maintainability_score * max(m.nloc, 1) for m in maint_rows) / m_nloc
                if m_nloc
                else sum(m.maintainability_score for m in maint_rows) / len(maint_rows)
            )

        # Performance pillar headline: same NLOC-weighted average over the
        # per-file performance scores (static performance RISK). ``None`` when
        # unmeasured so the section omits the line rather than printing 10.0.
        perf_rows = [m for m in metric_rows if getattr(m, "performance_score", None) is not None]
        performance_average: float | None = None
        if perf_rows:
            p_nloc = sum(max(m.nloc, 1) for m in perf_rows)
            performance_average = (
                sum(m.performance_score * max(m.nloc, 1) for m in perf_rows) / p_nloc
                if p_nloc
                else sum(m.performance_score for m in perf_rows) / len(perf_rows)
            )

        # Honest performance headline: how much of the analyzed code a perf
        # detector actually ran on. Restricted to real code (LANGUAGE_MAPS), so a
        # mostly-C++/Kotlin repo reads a low coverage %, never a bare 10/10.
        lang_by_path = await crud.get_file_language_map(self._session, self._repo_id)
        perf_coverage = coverage_for_metrics(metric_rows, lang_by_path)

        # The causes worth fixing now lead; production and every cause are context.
        # Generated agent files carry no runtime evidence: a cause minted
        # from a measurement alone is not counted here.
        performance_causes = await crud.performance_headline(
            self._session,
            self._repo_id,
            covered_nloc=perf_coverage.covered_nloc,
            include_measured_hotspots=False,
        )

        # The trend the snapshots record, or nothing: a repository indexed once
        # has no trend, and the section used to print "stable" for it anyway.
        history = await crud.list_health_snapshots(
            self._session, self._repo_id, limit=DECLINE_LOOKBACK + 1
        )

        return dataclasses.replace(
            headline,
            hotspot_trend=hotspot_trend(history),
            maintainability_average=(
                round(maintainability_average, 2) if maintainability_average is not None else None
            ),
            performance_average=(
                round(performance_average, 2) if performance_average is not None else None
            ),
            performance_causes=performance_causes,
            performance_coverage_pct=(
                perf_coverage.pct_loc if perf_coverage.analyzed_files else None
            ),
            performance_skipped_files=perf_coverage.skipped_files,
            performance_unsupported_languages=perf_coverage.unsupported_languages,
        )

    async def _get_fix_first(self) -> list[dict]:
        """The queue's top due items (never the backlog), or nothing on a store
        that cannot build it."""
        try:
            async with self._session.begin_nested():
                queue = await load_fix_first(
                    self._session, self._repo_id, limit=None, part="queue"
                )
                # No runtime evidence in agent files: see ``without_sources``.
                hidden = await measured_hotspot_ids(self._session, self._repo_id)
        except Exception:  # an index from before the refactoring or perf tables
            return []
        return [
            {
                "title": item.title,
                "where": item.target.file_path
                + (f":{item.target.line_start}" if item.target.line_start else ""),
                "why": item.why,
            }
            for item in without_sources(queue, hidden).items[:_MAX_FIX_FIRST]
        ]

    async def _get_kg_data(
        self,
    ) -> tuple[list[KGLayerSummary], list[KGTourStepSummary]]:
        """Fetch KG layers and tour steps from the DB."""
        import json

        db_layers = await crud.get_kg_layers(self._session, self._repo_id)

        layers = [
            KGLayerSummary(
                name=layer.name,
                file_count=len(json.loads(layer.node_ids_json) if layer.node_ids_json else []),
                description=_truncate_at_word(layer.description or "", 80),
            )
            for layer in db_layers
        ]

        # Guided tour: the overview page's metadata_json carries the
        # authoritative tour (order/title/target_path) — the same source
        # the MCP get_overview tool renders. The KG tour-step rows often
        # persist empty node_ids_json, which used to leave every CLAUDE.md
        # tour step path-less ("3. **index.ts**" with no way to tell which
        # of the five index.ts re-export hubs it meant).
        tour: list[KGTourStepSummary] = []
        pages = await crud.list_pages(
            self._session,
            self._repo_id,
            page_type="repo_overview",
            limit=1,
        )
        if pages:
            try:
                ov_meta = json.loads(pages[0].metadata_json or "{}")
            except (json.JSONDecodeError, TypeError):
                ov_meta = {}
            for s in ov_meta.get("guided_tour") or []:
                tour.append(
                    KGTourStepSummary(
                        order=s.get("order") or len(tour) + 1,
                        title=s.get("title") or "",
                        primary_file=s.get("target_path") or "",
                        reason=s.get("reason") or "",
                    )
                )
        if not tour:
            db_tour = await crud.get_kg_tour_steps(self._session, self._repo_id)
            for s in db_tour:
                node_ids = json.loads(s.node_ids_json) if s.node_ids_json else []
                primary = node_ids[0].removeprefix("file:") if node_ids else ""
                tour.append(
                    KGTourStepSummary(
                        order=s.step_order,
                        title=s.title,
                        primary_file=primary,
                    )
                )

        return layers, tour

    async def _get_owners_for_paths(self, paths: list[str]) -> dict[str, str]:
        """Return {path: primary_owner_name} for the given paths."""
        if not paths:
            return {}
        result = await self._session.execute(
            select(GitMetadata.file_path, GitMetadata.primary_owner_name).where(
                GitMetadata.repository_id == self._repo_id,
                GitMetadata.file_path.in_(paths),
                GitMetadata.primary_owner_name.isnot(None),
            )
        )
        return {row[0]: row[1] for row in result.all()}


# ------------------------------------------------------------------
# Utility
# ------------------------------------------------------------------


def _is_all_emphasis(paragraph: str) -> bool:
    """True when one emphasis span wraps the whole paragraph."""
    p = paragraph.strip()
    for marker in ("**", "*", "__", "_"):
        if len(p) > 2 * len(marker) and p.startswith(marker) and p.endswith(marker):
            inner = p[len(marker) : -len(marker)]
            if marker[0] not in inner and not inner[0].isspace():
                return True
    return False


def _is_structure_only(page: object) -> bool:
    """True when no model wrote *page*: it was rendered from structure.

    Structure-only pages are stored with ``provider_name='template'``. Their
    preamble (directory line, ``**Language:** ...`` row, scope sentence) is
    page furniture, not prose about what the module is for.
    """
    return getattr(page, "provider_name", "") == "template"


def overview_lead(page: Any, sentences: int = 1) -> str:
    """What a repository is, in the first *sentences* of its repo_overview page."""
    return _extract_sentences(
        page.content or "", max_sentences=sentences, skip_preamble=_is_structure_only(page)
    )


# One or more backticked `path:lines` in a row, as the page writer cites them. Not the
# text of a link, which a later pass unwraps.
_CITE = r"`[^`\s]+:\d+(?:-\d+)?`"
_CITE_RUN_RE = re.compile(
    rf"[ \t]*(?P<open>[(\[])?(?P<cites>{_CITE}(?:[,;]?[ \t]?{_CITE})*)(?(open)[)\]](?!\())"
    r"(?P<stop>\.(?=\s|$))?"
)
_CITE_PARTS_RE = re.compile(r"`([^`\s]+):(\d+(?:-\d+)?)`")


def _cites_file(path: str, lines: str) -> bool:
    """Whether ``path:lines`` names a file's lines, not a host's port or an image's tag."""
    folder, _, name = path.rpartition("/")
    if (
        PurePosixPath(name).suffix.lower() in REGISTRY.all_extensions()
        or name in REGISTRY.all_special_filenames()
    ):
        return "://" not in path
    # A kind of file the registry does not list, in a folder. A dot in the first
    # folder is a registry or a host: `ghcr.io/acme/app:18`.
    return bool(folder) and "." not in folder.split("/")[0] and ("-" in lines or "." in name)


def _without_citations(text: str) -> str:
    """*text* without its source citations, which mean nothing outside the page.

    One in brackets, or after a finished sentence, goes whole. One that is a word
    of its sentence keeps the file and loses the lines.
    """

    def drop(run: re.Match[str]) -> str:
        cited = _CITE_PARTS_RE.findall(run["cites"])
        if not all(_cites_file(path, lines) for path, lines in cited):
            return run[0]
        if run["open"]:
            return run["stop"] or ""
        before = text[: run.start()].rstrip()
        # A small letter after it goes on with the sentence that it opens.
        opens_sentence = text[run.end() :].lstrip()[:1].islower()
        if (not before or before[-1] in ".!?") and not opens_sentence:
            return ""
        return _CITE_PARTS_RE.sub(r"`\1`", run[0])

    return _CITE_RUN_RE.sub(drop, text)


def _extract_sentences(text: str, max_sentences: int, *, skip_preamble: bool = False) -> str:
    """Return up to *max_sentences* prose sentences from the start of *text*.

    Strips markdown headers/code fences AND list/table lines so only prose
    remains. List items rarely end with sentence punctuation, so keeping
    them used to jam bullets onto the tail of the last real sentence
    ("...rendered in a web UI. - **Languages**") and leave orphaned
    fragments like "1. **Inputs**" in the rendered CLAUDE.md.

    When *skip_preamble* is True (used for structure-only pages), all content
    prior to the first ``##`` section header is treated as template furniture
    and discarded. If the text has no ``##`` headings, it yields an empty string.
    """
    if skip_preamble:
        first_section = re.search(r"^##\s", text, flags=re.MULTILINE)
        if first_section is None:
            return ""
        text = text[first_section.start() :]
    # Remove markdown headers and code fences
    text = re.sub(r"^#{1,6}\s+.*$", "", text, flags=re.MULTILINE)
    text = re.sub(r"```.*?```", "", text, flags=re.DOTALL)
    # Drop list items, table rows, and blockquotes — prose only.
    # Both "1." and "1)" enumeration styles count as list items.
    text = re.sub(r"^[^\S\n]*(?:[-*+]\s|\d+[.)]\s|\||>).*$", "", text, flags=re.MULTILINE)
    # Drop colon-terminated list lead-ins ("Repowise consumes:") — their list
    # items were just stripped, so keeping them leaves dangling fragments in
    # the rendered CLAUDE.md.
    text = re.sub(r"^.*:\s*$", "", text, flags=re.MULTILINE)
    text = _without_citations(text)
    text = re.sub(r"`([^`]+)`", r"\1", text)  # strip backticks, keep text
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)  # links → text
    # Strips Markdown horizontal rules / divider lines (---, ***, ___)
    text = re.sub(r"^[ \t]*([-*_])(?:[ \t]*\1){2,}[ \t]*$", "", text, flags=re.MULTILINE)
    # Strip bold metadata rows; requiring '|' between 2+ segments ensures model prose
    # starting with '**Note:**' is preserved
    text = re.sub(
        r"^[ \t]*\*\*[^*\n]+:\*\*[^|\n]*(?:\|[ \t]*\*\*[^*\n]+:\*\*[^|\n]*)+$",
        "",
        text,
        flags=re.MULTILINE,
    )
    # Drop paragraphs wrapped entirely in one emphasis span
    # (the footer note on structure-only pages).
    text = "\n\n".join(p for p in re.split(r"\n\s*\n", text) if not _is_all_emphasis(p))
    # Collapse all remaining whitespace and newlines into a single flat line of prose
    text = re.sub(r"\s+", " ", text).strip()

    # Split on sentence boundaries
    sentences = re.split(r"(?<=[.!?])\s+", text)
    sentences = [s.strip() for s in sentences if s.strip() and len(s.strip()) > 10]
    return " ".join(sentences[:max_sentences])


def _truncate_at_word(text: str, limit: int) -> str:
    """Truncate *text* to at most *limit* chars without splitting a word.

    Hard ``[:80]`` slices cut mid-word ("classificat", "repowi") which reads
    as a rendering bug in every generated table. Cutting at the last word
    boundary and appending an ellipsis keeps the same budget honestly.
    """
    text = text.strip()
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0].rstrip(".,;:")
    return f"{cut}…"
