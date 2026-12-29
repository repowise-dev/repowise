"""The capability table reaches the overview, and is mined once per run.

The helpers can be right while the page has no table -- that already happened
once with the package table -- so this goes through ``build_level6_coros`` and
asserts what the generator was actually handed.

The two things worth pinning are the corroboration corpus and the cost. Each
module group contributes its title and its summary -- from this run when
level 4 wrote the page, from the store when it did not, so a scoped run
corroborates against as much as a full one and the front-page section does not
vanish from a `repowise update`. And the miner walks the whole repository, so
levels 6 and 8 must share one pass rather than paying for two.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import networkx as nx
from structlog.testing import capture_logs

from repowise.core.generation.kg_context import KnowledgeGraphContext
from repowise.core.generation.page_generator.levels import (
    build_level6_coros,
)
from repowise.core.generation.report import reset_house_terms
from repowise.core.ingestion.models import FileInfo, ParsedFile, RepoStructure, Symbol

_README = """\
# Ledger

## Blast radius

Blast radius is the set of files a change can reach through the import graph.

## Change risk

Change risk scores a diff against the history of the files it touches.
"""

_MODULE = '''\
"""Compute the blast radius of a change, and its change risk.

Blast radius is measured over the resolved import graph.
"""


class BlastRadius:
    """One change's blast radius."""
'''

#: What the structural side independently arrived at. "Blast radius" is named
#: by both; "Change risk" is in the documents only.
MODULE_GROUPS = [
    SimpleNamespace(
        display="Blast Radius Evaluation",
        label="",
        key="src",
        file_paths=("src/blast_radius.py",),
        context_paths=(),
    )
]


class _Store:
    """A vector store holding one module summary from a previous run."""

    def __init__(self, summaries: dict[str, str] | None = None, fail: bool = False) -> None:
        self.summaries = summaries or {}
        self.fail = fail
        self.asked: list[str] = []

    async def get_page_summaries_by_paths(self, paths: list[str]) -> dict[str, dict]:
        self.asked.extend(paths)
        if self.fail:
            raise RuntimeError("store unavailable")
        return {p: {"summary": s} for p, s in self.summaries.items() if p in paths}


def _repo(tmp_path: Path) -> Path:
    root = tmp_path / "ledger"
    (root / "src").mkdir(parents=True)
    (root / "src" / "blast_radius.py").write_text(_MODULE, encoding="utf-8")
    (root / "README.md").write_text(_README, encoding="utf-8")
    return root


def _parsed_file(path: str) -> ParsedFile:
    info = FileInfo(
        path=path,
        abs_path=f"/repo/{path}",
        language="python",
        size_bytes=256,
        git_hash="abc",
        last_modified=datetime(2026, 1, 1, tzinfo=UTC),
        is_test=False,
        is_config=False,
        is_api_contract=False,
        is_entry_point=False,
    )
    return ParsedFile(
        file_info=info,
        symbols=[
            Symbol(
                id=f"{path}::BlastRadius",
                name="BlastRadius",
                qualified_name=f"{path}::BlastRadius",
                kind="class",
                signature="class BlastRadius:",
                start_line=1,
                end_line=8,
                docstring="One change's blast radius.",
                decorators=[],
                visibility="public",
                is_async=False,
                complexity_estimate=1,
                language="python",
                parent_name=None,
            )
        ],
        imports=[],
        exports=["BlastRadius"],
        docstring=None,
        parse_errors=[],
        content_hash="abc",
    )


class _Gen:
    """Keeps what the level builder handed it, and returns no coroutine."""

    def __init__(self) -> None:
        self.overview_kwargs: dict[str, Any] = {}

    def generate_repo_overview(self, *args: Any, **kwargs: Any) -> object:
        self.overview_kwargs = kwargs
        return object()


def _run(
    tmp_path: Path,
    *,
    module_groups: list[Any] | None = None,
    written: dict[str, str] | None = None,
    store: Any = None,
) -> SimpleNamespace:
    reset_house_terms()
    return SimpleNamespace(
        gen=_Gen(),
        config=SimpleNamespace(enable_onboarding=True, source_evidence_files={}),
        repo_path=_repo(tmp_path),
        repo_name="ledger",
        repo_structure=RepoStructure(
            is_monorepo=False,
            packages=[],
            root_language_distribution={"python": 1.0},
            total_files=1,
            total_loc=10,
            entry_points=[],
        ),
        parsed_files=[_parsed_file("src/blast_radius.py")],
        source_map={},
        graph_builder=SimpleNamespace(
            community_info=lambda: {},
            execution_flows=lambda: SimpleNamespace(flows=[]),
            graph=nx.DiGraph,
            build_units=None,  # as for an index stored without them
        ),
        pagerank={},
        betweenness={},
        community={},
        sccs=(),
        git_meta_map=None,
        dead_code_by_file={},
        decisions_all=(),
        external_systems=(),
        completed_page_summaries=dict(written or {}),
        sel_module_groups=MODULE_GROUPS if module_groups is None else module_groups,
        vector_store=store,
        tour_stops=(),
        kg_ctx=KnowledgeGraphContext(None),
        on_subphase=None,
        titled_flow_plans=lambda: [],
        kept_titles=lambda: [],
        _emit=lambda page_id: True,
    )


async def test_the_overview_is_handed_the_corroborated_terms(tmp_path):
    run = _run(tmp_path)
    assert await build_level6_coros(run), "level 6 produced no overview"

    picked = [c.term for c in run.gen.overview_kwargs["capabilities"]]
    assert picked == ["Blast radius"]


async def test_a_term_no_module_page_names_does_not_reach_the_overview(tmp_path):
    """ "Change risk" is in the README and in a docstring, so it is a mined
    term. No module page mentions it, so the front page does not claim it."""
    run = _run(tmp_path)
    await build_level6_coros(run)

    picked = [c.term for c in run.gen.overview_kwargs["capabilities"]]
    assert "Change risk" not in picked


async def test_a_community_label_does_not_corroborate(tmp_path):
    """The corpus is a group's title and summary. Its label is not in it.

    A community label is a broad phrase covering a whole layer, so it
    corroborates almost any common word that appears in it. Including labels
    put "Architecture" and "Workspace" on the front page of a real render. A
    title and a summary describe one part of the system, which is the claim
    the corroboration is supposed to be making.
    """
    run = _run(
        tmp_path,
        module_groups=[
            SimpleNamespace(
                display="Ledger Postings",
                label="Change Risk and Ingestion Engine",
                key="src/change_risk",
                file_paths=(),
                context_paths=(),
            )
        ],
    )
    await build_level6_coros(run)

    assert [c.term for c in run.gen.overview_kwargs["capabilities"]] == []


async def test_a_summary_written_this_run_corroborates(tmp_path):
    """Titles are ~90 short strings and too thin a net on their own. The
    summaries are what make the corroboration mean something."""
    run = _run(
        tmp_path, written={"src": "Scores a diff by the change risk of the files it touches."}
    )
    await build_level6_coros(run)

    assert "Change risk" in [c.term for c in run.gen.overview_kwargs["capabilities"]]


async def test_a_summary_from_the_store_corroborates_when_this_run_wrote_none(tmp_path):
    """The case that made the first version wrong.

    A scoped run -- every `repowise update` -- writes no module pages, so the
    corpus was empty and the front-page section disappeared. The summaries
    are still in the store from the last full run.
    """
    store = _Store({"src": "Scores a diff by the change risk of the files it touches."})
    run = _run(tmp_path, store=store)
    await build_level6_coros(run)

    assert store.asked == ["src"]
    assert "Change risk" in [c.term for c in run.gen.overview_kwargs["capabilities"]]


async def test_a_keyless_template_index_still_corroborates_a_scoped_overview(tmp_path):
    """Keyless ``init`` builds docs from code and embeds nothing, so a later
    scoped model run (``generate --page repo_overview``) opens an empty store.
    The module summaries are still in the database, loaded as prior pages."""
    from repowise.core.generation.page_generator import PriorPage

    store = _Store()
    run = _run(tmp_path, store=store)
    run.gen._prior_pages = {
        "module_page:src": PriorPage(
            source_hash="h",
            model_name="template",
            provider_name="template",
            # A template module page opens with its directory, not prose; the
            # persisted summary is what carries the description.
            content="# src\n\nsrc\n\n## Files\n",
            summary="Scores a diff by the change risk of the files it touches.",
        )
    }
    await build_level6_coros(run)

    assert store.asked == ["src"]
    assert "Change risk" in [c.term for c in run.gen.overview_kwargs["capabilities"]]


async def test_a_store_that_cannot_answer_still_leaves_the_database(tmp_path):
    from repowise.core.generation.page_generator import PriorPage

    run = _run(tmp_path, store=_Store(fail=True))
    run.gen._prior_pages = {
        "module_page:src": PriorPage(
            source_hash="h",
            model_name="template",
            content="",
            summary="Scores a diff by the change risk of the files it touches.",
        )
    }
    with capture_logs() as logs:
        await build_level6_coros(run)

    assert any(e["event"] == "generation.overview_corroboration_store_read_failed" for e in logs)
    assert "Change risk" in [c.term for c in run.gen.overview_kwargs["capabilities"]]


async def test_a_dependency_summary_comes_from_the_database_when_the_store_has_none(tmp_path):
    """The same gap for a regenerated file's dependencies."""
    from repowise.core.generation.page_generator import PriorPage
    from repowise.core.generation.page_generator.levels import _prefetch_dependency_summaries

    graph = nx.DiGraph()
    graph.add_edge("src/blast_radius.py", "src/graph.py")
    run = _run(tmp_path, store=_Store())
    run.graph = graph
    run.code_files = run.parsed_files
    run.gen._prior_pages = {
        "file_page:src/graph.py": PriorPage(
            source_hash="h",
            model_name="template",
            content="# graph.py\n\nResolves imports into a directed graph.\n",
        ),
    }
    await _prefetch_dependency_summaries(run)

    assert "directed graph" in run.completed_page_summaries["src/graph.py"]


async def test_this_run_wins_over_the_store(tmp_path):
    """A page written a moment ago is fresher than the one in the store, and
    asking for it again would be a round-trip for a worse answer."""
    store = _Store({"src": "stale text naming nothing"})
    run = _run(
        tmp_path,
        written={"src": "Scores a diff by the change risk of the files it touches."},
        store=store,
    )
    await build_level6_coros(run)

    assert store.asked == []
    assert "Change risk" in [c.term for c in run.gen.overview_kwargs["capabilities"]]


async def test_a_store_that_cannot_answer_costs_reach_not_the_page(tmp_path):
    """Corroboration is best-effort. A store failure must not lose the
    overview, and must not pass silently either."""
    run = _run(tmp_path, store=_Store(fail=True))
    with capture_logs() as logs:
        assert await build_level6_coros(run), "the overview was lost to a store error"

    assert any(e["event"] == "generation.overview_corroboration_store_read_failed" for e in logs)
    # The titles still corroborate on their own.
    assert [c.term for c in run.gen.overview_kwargs["capabilities"]] == ["Blast radius"]


async def test_no_module_groups_means_no_table_and_a_log(tmp_path):
    """A repository the grouper produced nothing for has nothing to
    corroborate against. The section going missing is correct, not silent."""
    run = _run(tmp_path, module_groups=[])
    with capture_logs() as logs:
        await build_level6_coros(run)

    assert run.gen.overview_kwargs["capabilities"] == []
    assert any(e["event"] == "generation.overview_capability_table_absent" for e in logs)


async def test_the_overview_is_handed_the_repositorys_own_prose(tmp_path):
    """The README reaches the front page in cited sections, wired at the level."""
    run = _run(tmp_path)
    await build_level6_coros(run)

    readme = run.gen.overview_kwargs["material"].readme
    text = "\n".join(s.text for s in readme)
    assert "## Blast radius" in text
    assert "Blast radius is the set of files a change can reach" in text
    assert all(s.path == "README.md" and s.start <= s.end for s in readme)


async def test_a_repository_with_no_path_still_generates_an_overview(tmp_path):
    """``repo_path`` is optional on the run, and an absent one is not a crash."""
    run = _run(tmp_path)
    run.repo_path = None
    assert await build_level6_coros(run)
    assert run.gen.overview_kwargs["material"].readme == []


async def test_material_that_fails_keeps_the_written_front_page(tmp_path, monkeypatch):
    """A failed material build is not an empty repository: no overview is
    rewritten this run, so the stored page stands and the next run retries."""
    from repowise.core.generation.page_generator import front_page

    def _boom(*_a, **_k):
        raise RuntimeError("docs unreadable")

    monkeypatch.setattr(front_page, "overview_material", _boom)
    run = _run(tmp_path)
    run.gen._config = SimpleNamespace(deterministic=False)
    run.gen._prior_pages = {
        "repo_overview:ledger": SimpleNamespace(provider_name="openai", metadata={})
    }
    assert await build_level6_coros(run) == []


async def test_material_that_fails_with_nothing_written_renders_structurally(tmp_path, monkeypatch):
    from repowise.core.generation.page_generator import front_page

    def _boom(*_a, **_k):
        raise RuntimeError("docs unreadable")

    monkeypatch.setattr(front_page, "overview_material", _boom)
    run = _run(tmp_path)
    run.gen._config = SimpleNamespace(deterministic=False)
    assert await build_level6_coros(run)
    assert run.gen.overview_kwargs["structural_only"] is True
    assert run.gen.overview_kwargs["material"] is None
