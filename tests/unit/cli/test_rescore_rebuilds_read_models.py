"""What the update command's full health re-score must leave behind.

The re-score deletes and re-inserts every finding in the repository. The
performance and refactoring queues are materialized *from* those findings, so
a re-score that does not rebuild them leaves them serving rows derived from a
finding set that no longer exists. This drives the real re-score entry point
and pins that it reconciles them.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

import networkx as nx
import pytest
from sqlalchemy import select

from repowise.cli.commands.update_cmd.persistence import _rescore_health_from_db
from repowise.cli.helpers import get_db_url_for_repo
from repowise.core.persistence import (
    create_engine,
    create_session_factory,
    get_session,
    init_db,
    upsert_repository,
)
from repowise.core.persistence.models import (
    GitMetadata,
    HealthFileMetric,
    HealthFinding,
    PerformanceOpportunity,
    PerformanceSummary,
)
from repowise.core.pipeline import PhaseTimings


class _EmptyGraphBuilder:
    """The re-score reuses the update's builder; none of this run needs one."""

    def graph(self):
        return nx.DiGraph()

    def pagerank(self):
        return {}

    betweenness_centrality = pagerank
    symbol_pagerank = pagerank
    symbol_betweenness_centrality = pagerank
    community_detection = pagerank
    symbol_communities = pagerank

    def community_info(self):
        return {}


_SCORED = "src/app.py"
# Nested three deep so a replayed function_hotspot on `run` still clears the
# complexity floor the re-score checks it against.
_SOURCE = (
    "def run(items):\n"
    "    for i in items:\n"
    "        if i:\n"
    "            while i:\n"
    "                i -= 1\n"
    "    return items\n"
)


def _parsed_file(repo_path: Path) -> SimpleNamespace:
    """The re-score scores the caller's parsed files; one real one is enough."""
    return SimpleNamespace(
        file_info=SimpleNamespace(
            path=_SCORED,
            language="python",
            abs_path=str(repo_path / _SCORED),
            is_test=False,
        ),
        symbols=[],
    )


@pytest.fixture
def git_repo(tmp_path: Path) -> Path:
    (tmp_path / "README.md").write_text("parity\n", encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / _SCORED).write_text(_SOURCE, encoding="utf-8")
    for args in (
        ["init", "-q"],
        ["config", "user.email", "t@example.com"],
        ["config", "user.name", "t"],
        ["add", "."],
        ["commit", "-q", "-m", "init"],
    ):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)
    return tmp_path


async def _seed_orphan_opportunity(repo_path: Path) -> tuple[str, str]:
    """An open queue row with no finding behind it, as a re-score would leave."""
    engine = create_engine(get_db_url_for_repo(repo_path))
    await init_db(engine)
    factory = create_session_factory(engine)
    async with get_session(factory) as session:
        repo = await upsert_repository(
            session, name=repo_path.name, local_path=str(repo_path)
        )
        session.add(
            PerformanceOpportunity(
                id="orphan-row",
                repository_id=repo.id,
                opportunity_id="perf2_orphaned_cause",
                performance_model_version=2,
                status="open",
                rank_position=0,
                rank_score=1.0,
                file_path="src/app.py",
                observations_total=1,
                affected_call_sites_total=1,
                affected_files_total=1,
                analyzed_commit="0" * 40,
            )
        )
        await session.commit()
        repo_id = repo.id
    await engine.dispose()
    return repo_id, "perf2_orphaned_cause"


async def _read_back(repo_path: Path, repo_id: str):
    engine = create_engine(get_db_url_for_repo(repo_path))
    factory = create_session_factory(engine)
    async with get_session(factory) as session:
        rows = (
            (
                await session.execute(
                    select(PerformanceOpportunity).where(
                        PerformanceOpportunity.repository_id == repo_id
                    )
                )
            )
            .scalars()
            .all()
        )
        statuses = {row.opportunity_id: row.status for row in rows}
        summary = await session.get(PerformanceSummary, repo_id)
        summary_commit = summary.analyzed_commit if summary else None
        metrics = {
            row.file_path: row.analyzed_commit
            for row in (
                (
                    await session.execute(
                        select(HealthFileMetric).where(
                            HealthFileMetric.repository_id == repo_id
                        )
                    )
                )
                .scalars()
                .all()
            )
        }
    await engine.dispose()
    return statuses, summary_commit, metrics


class TestRescoreRebuildsTheReadModels:
    async def test_a_cause_with_no_surviving_finding_is_resolved(self, git_repo: Path):
        repo_id, opportunity_id = await _seed_orphan_opportunity(git_repo)

        await _rescore_health_from_db(
            git_repo, _EmptyGraphBuilder(), [_parsed_file(git_repo)], []
        )

        statuses, _, _ = await _read_back(git_repo, repo_id)
        assert statuses[opportunity_id] == "resolved"

    async def test_it_stamps_the_commit_it_scored_against(self, git_repo: Path):
        repo_id, _ = await _seed_orphan_opportunity(git_repo)
        head = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=git_repo,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

        await _rescore_health_from_db(
            git_repo, _EmptyGraphBuilder(), [_parsed_file(git_repo)], []
        )

        _, summary_commit, metrics = await _read_back(git_repo, repo_id)
        assert summary_commit == head
        # The column the index-freshness signal is read from.
        assert metrics[_SCORED] == head

    async def test_a_file_it_could_not_read_leaves_a_re_score_owed(
        self, git_repo: Path, monkeypatch: pytest.MonkeyPatch
    ):
        from repowise.core.analysis.health import HEALTH_ANALYZER_VERSION, engine

        await _seed_orphan_opportunity(git_repo)
        args = (git_repo, _EmptyGraphBuilder(), [_parsed_file(git_repo)], [])

        def in_use(*_a, **_k):
            raise OSError("in use")

        with monkeypatch.context() as patched:
            patched.setattr(engine, "_walk_request", in_use)
            assert await _rescore_health_from_db(*args) == 0
        assert await _rescore_health_from_db(*args) == HEALTH_ANALYZER_VERSION


async def _seed_history(repo_path: Path) -> str:
    """Stored git metadata that clears every percentile gate, plus a stored
    blame-marker finding the re-score has no blame index to recompute."""
    engine = create_engine(get_db_url_for_repo(repo_path))
    await init_db(engine)
    factory = create_session_factory(engine)
    async with get_session(factory) as session:
        repo = await upsert_repository(session, name=repo_path.name, local_path=str(repo_path))
        session.add(
            GitMetadata(
                repository_id=repo.id,
                file_path=_SCORED,
                commit_count_total=40,
                commit_count_90d=30,
                is_hotspot=True,
                prior_defect_count=6,
                prior_defect_pct=0.99,
                co_change_partner_count=60,
                co_change_mass=9.0,
                co_change_scatter_pct=0.99,
            )
        )
        session.add(
            HealthFinding(
                repository_id=repo.id,
                file_path=_SCORED,
                biomarker_type="function_hotspot",
                severity="high",
                function_name="run",
                line_start=1,
                line_end=2,
                details_json='{"modification_count": 12, "repo_p80": 4}',
                reason="run has been modified across 12 commits",
            )
        )
        await session.commit()
        repo_id = repo.id
    await engine.dispose()
    return repo_id


async def _finding_types(repo_path: Path, repo_id: str) -> set[str]:
    engine = create_engine(get_db_url_for_repo(repo_path))
    async with get_session(create_session_factory(engine)) as session:
        rows = await session.execute(
            select(HealthFinding.biomarker_type).where(
                HealthFinding.repository_id == repo_id, HealthFinding.file_path == _SCORED
            )
        )
        types = set(rows.scalars())
    await engine.dispose()
    return types


class TestRescoreKeepsHistoryMarkers:
    async def test_stored_history_reaches_every_history_marker(self, git_repo: Path):
        repo_id = await _seed_history(git_repo)

        await _rescore_health_from_db(git_repo, _EmptyGraphBuilder(), [_parsed_file(git_repo)], [])

        types = await _finding_types(git_repo, repo_id)
        # Percentile-gated markers read columns a hand-kept projection dropped.
        assert {"prior_defect", "co_change_scatter"} <= types
        # No blame index is persisted, so the stored finding is kept, not deleted.
        assert "function_hotspot" in types


class TestRescoreKeepsGovernanceFindings:
    async def test_an_ungoverned_hotspot_survives_the_rescore(self, git_repo: Path):
        # A hotspot no decision names: the governance pass, not the analyzer,
        # writes its finding, and the re-score replaces every open finding.
        repo_id = await _seed_history(git_repo)

        await _rescore_health_from_db(git_repo, _EmptyGraphBuilder(), [_parsed_file(git_repo)], [])

        assert "ungoverned_hotspot" in await _finding_types(git_repo, repo_id)

    async def test_the_refactoring_queue_is_folded_once(self, git_repo: Path, monkeypatch):
        # Governance rows are rebuilt inside the health writer, before the
        # queue is composed, rather than recomposing it a second time after.
        from repowise.core.persistence import crud

        await _seed_history(git_repo)
        calls = []
        real = crud.finalize_refactoring_opportunities

        async def _count(*args, **kwargs):
            calls.append(1)
            return await real(*args, **kwargs)

        monkeypatch.setattr(crud, "finalize_refactoring_opportunities", _count)

        await _rescore_health_from_db(git_repo, _EmptyGraphBuilder(), [_parsed_file(git_repo)], [])

        assert len(calls) == 1

    async def test_a_failed_governance_rebuild_keeps_the_health_rows(
        self, git_repo: Path, monkeypatch
    ):
        from repowise.core.pipeline import persist

        repo_id = await _seed_history(git_repo)

        async def _boom(*_args, **_kwargs):
            raise RuntimeError("governance down")

        monkeypatch.setattr(persist, "refresh_governance_findings", _boom)

        await _rescore_health_from_db(git_repo, _EmptyGraphBuilder(), [_parsed_file(git_repo)], [])

        types = await _finding_types(git_repo, repo_id)
        assert {"prior_defect", "co_change_scatter"} <= types
        assert "ungoverned_hotspot" not in types


class TestRescoreTimings:
    async def test_stages_record_under_the_rescore_prefix(self, git_repo: Path):
        await _seed_history(git_repo)
        timings = PhaseTimings()

        await _rescore_health_from_db(
            git_repo, _EmptyGraphBuilder(), [_parsed_file(git_repo)], [], timings=timings
        )

        names = set(timings.totals)
        assert {
            "rescore.inputs",
            "rescore.analysis.health.walk",
            "rescore.persist.graph_nodes",
            "rescore.persist.health",
        } <= names
        # Kept apart from the update's own changed-files health pass.
        assert not any(name.startswith("analysis.") for name in names)
