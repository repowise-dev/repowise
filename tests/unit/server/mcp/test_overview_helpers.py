"""Unit tests for get_overview's pure rendering helpers."""

from __future__ import annotations

import json

import pytest

from repowise.core.persistence.models import GraphNode, KnowledgeGraphProjectMeta, Repository
from repowise.server.mcp_server.tool_overview import (
    _compact_overview_content,
    _dedupe_tour_steps,
)


class TestCompactOverviewContent:
    def test_keeps_only_first_section(self):
        content = (
            "## Project Summary\n\n"
            "Repowise ingests a repo and produces documentation.\n\n"
            "## Technology Stack\n\n"
            "- Python\n- TypeScript\n\n"
            "## Architecture\n\nA four-stage pipeline."
        )
        out = _compact_overview_content(content)
        assert out.startswith("## Project Summary")
        assert "Repowise ingests a repo" in out
        assert "Technology Stack" not in out
        assert "Architecture" not in out

    def test_single_section_unchanged(self):
        content = "## Project Summary\n\nJust the one section here."
        assert _compact_overview_content(content) == content

    def test_empty_content(self):
        assert _compact_overview_content("") == ""

    def test_a_lead_of_title_and_stats_carries_the_summary_under_it(self):
        # The page built without a model: title and a stats line, then the summary.
        content = (
            "# Repository Overview: flask\n\n**Files:** 128 | **Lines:** 16030\n\n"
            "## Project Summary\n\n\n`flask` is a python codebase of 128 files. "
            "Execution starts at `src/flask/app.py`.\n\n\n\n"
            "## System map\n\n```mermaid\nflowchart TB\n```\n\n## Primary Execution Flows\n\n- x"
        )
        assert _compact_overview_content(content) == (
            "# Repository Overview: flask\n\n**Files:** 128 | **Lines:** 16030\n\n"
            "## Project Summary\n\n`flask` is a python codebase of 128 files. "
            "Execution starts at `src/flask/app.py`."
        )

    def test_a_lead_with_prose_is_not_extended(self):
        content = "# repowise: overview\n\nRepowise indexes code.\n\n## Getting Started\n\nRun it."
        assert _compact_overview_content(content) == "# repowise: overview\n\nRepowise indexes code."

    def test_a_bold_opening_sentence_is_prose(self):
        lead = "# x\n\n**Repowise** indexes code. **Usage:** run it."
        assert _compact_overview_content(f"{lead}\n\n## More\n\nText.") == lead


class TestDedupeTourSteps:
    def test_collapses_consecutive_identical_kind_and_reason(self):
        tour = [
            {"title": "a.ts", "kind": "code", "reason": "A re-export hub."},
            {"title": "b.ts", "kind": "code", "reason": "A re-export hub."},
            {"title": "c.ts", "kind": "code", "reason": "A re-export hub."},
            {"title": "d.py", "kind": "code", "reason": "An entry point."},
        ]
        out = _dedupe_tour_steps(tour)
        assert [s["title"] for s in out] == ["a.ts", "d.py"]

    def test_keeps_distinct_reasons(self):
        tour = [
            {"title": "a", "kind": "code", "reason": "The API layer's anchor."},
            {"title": "b", "kind": "code", "reason": "The UI layer's anchor."},
        ]
        assert len(_dedupe_tour_steps(tour)) == 2

    def test_non_consecutive_reoccurrence_survives(self):
        tour = [
            {"title": "a", "kind": "code", "reason": "hub"},
            {"title": "b", "kind": "overview", "reason": "start"},
            {"title": "c", "kind": "code", "reason": "hub"},
        ]
        assert len(_dedupe_tour_steps(tour)) == 3

    def test_empty(self):
        assert _dedupe_tour_steps([]) == []


class TestTourStepPageId:
    def test_a_folder_stop_without_a_module_page_carries_no_page_id(self):
        from repowise.server.mcp_server.tool_overview.tour import _tour_step

        stop = {"page_type": "module_page", "target_path": "tests", "kind": "code"}
        assert _tour_step(1, stop, {})["page_id"] is None
        assert _tour_step(1, stop, {"module_page:tests": "4"})["page_id"] == "module_page:tests"


class TestBuildGuidedTourOrder:
    def test_order_is_contiguous_after_dedupe(self):
        from types import SimpleNamespace

        from repowise.server.mcp_server.tool_overview import _build_guided_tour

        tour = [
            {"order": 1, "title": "a.py", "kind": "code", "reason": "entry"},
            {"order": 2, "title": "b.py", "kind": "code", "reason": "hub"},
            {"order": 3, "title": "c.py", "kind": "code", "reason": "hub"},
            {"order": 4, "title": "d.py", "kind": "code", "reason": "infra"},
        ]
        page = SimpleNamespace(metadata_json=json.dumps({"guided_tour": tour}))
        result: dict = {}
        _build_guided_tour(page, result, {}, want_tour=True)

        orders = [step["order"] for step in result["guided_tour"]]
        assert orders == list(range(1, len(orders) + 1))

    def test_step_count_is_the_steps_served(self):
        """The count names the folded tour include=["tour"] serves, asked for or not."""
        from types import SimpleNamespace

        from repowise.server.mcp_server.tool_overview import _build_guided_tour

        tour = [
            {"title": "a.py", "kind": "code", "reason": "entry"},
            {"title": "b.py", "kind": "code", "reason": "hub"},
            {"title": "c.py", "kind": "code", "reason": "hub"},
        ]
        page = SimpleNamespace(metadata_json=json.dumps({"guided_tour": tour}))
        for want_tour in (False, True):
            result: dict = {"architecture": {"layers": [], "tour_step_count": 3}}
            _build_guided_tour(page, result, {}, want_tour=want_tour)
            assert result["architecture"]["tour_step_count"] == 2
        assert len(result["guided_tour"]) == 2


def test_git_health_without_riskiest_files_sends_no_empty_list():
    from types import SimpleNamespace

    from repowise.server.mcp_server.tool_overview.history import _build_git_health

    quiet = SimpleNamespace(
        file_path="a.py", is_hotspot=False, commit_count_30d=0, commit_count_90d=0
    )  # fmt: skip

    block = _build_git_health([quiet])

    assert block == {"hotspot_count": 0, "churn_trend": "stable"}


class TestEntryPointFixturePaths:
    """A fixture directory hides an entry point; a file name that says fixture does not."""

    KEPT = ("app/fixture_service.py", "app/testdata_loader.py", "app/main.py")
    DROPPED = (
        "fixtures/app.py",
        "tests/fixtures/main.py",
        "pkg/testdata/main.go",
        "pkg/test_data/main.py",
        "tests/sample_repo/app.py",
        "Tests/Fixtures/main.py",
    )
    EXCLUDED = "generated/main.py"

    @staticmethod
    async def _resolve(session, repo_id, paths, curated):
        import pathspec

        from repowise.server.mcp_server.tool_overview.pages import _resolve_entry_point_ids

        if curated:
            session.add(
                KnowledgeGraphProjectMeta(repository_id=repo_id, entry_points_json=json.dumps(paths))
            )
        else:
            session.add_all(
                GraphNode(repository_id=repo_id, node_id=p, node_type="file", is_entry_point=True)
                for p in paths
            )
        await session.flush()
        repository = await session.get(Repository, repo_id)
        exclude_spec = pathspec.PathSpec.from_lines("gitwildmatch", ["generated/"])
        return await _resolve_entry_point_ids(session, repository, exclude_spec)

    @pytest.mark.parametrize("curated", [True, False], ids=["curated", "flag-fallback"])
    async def test_a_file_name_is_kept(self, session, repo_id, curated):
        paths = [*self.KEPT, *self.DROPPED, self.EXCLUDED]
        ids = await self._resolve(session, repo_id, paths, curated)
        assert sorted(ids) == sorted(self.KEPT)

    @pytest.mark.parametrize("curated", [True, False], ids=["curated", "flag-fallback"])
    async def test_a_directory_is_dropped(self, session, repo_id, curated):
        # Nothing else is left, so the orientation view, which has its own
        # origin filter, would hand back whatever got through.
        paths = [*self.DROPPED, self.EXCLUDED]
        assert await self._resolve(session, repo_id, paths, curated) == []
