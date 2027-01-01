"""Generation, its plan and the file-page scope agree on which files get a page.

A fresh index used to report ``partial`` because the scope counted files
selection drops by design (symbol-less barrels, near-clones) as missing pages.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from repowise.core.cost_estimator import build_generation_plan
from repowise.core.generation.context_assembler import ContextAssembler
from repowise.core.generation.models import GenerationConfig
from repowise.core.generation.page_generator import PageGenerator, PriorPage
from repowise.core.generation.selection.selector import eligible_file_page_paths
from repowise.core.ingestion.graph import GraphBuilder
from repowise.core.ingestion.models import ParsedFile, RepoStructure
from repowise.core.pipeline.phases.generation import (
    _fill_file_page_scope,
    _selected_file_pages_written,
)
from repowise.core.providers.llm.mock import MockProvider

from .conftest import _make_file_info, _make_symbol


def _parsed(path: str, symbols: list[str]) -> ParsedFile:
    return ParsedFile(
        file_info=_make_file_info(path),
        symbols=[_make_symbol(name=name, file_path=path) for name in symbols],
        imports=[],
        exports=[],
        docstring=None,
        parse_errors=[],
    )


def _repo_files() -> list[ParsedFile]:
    return [
        _parsed("pkg/main.py", ["main", "helper"]),
        # Three files of the same shape in one folder: one keeps a page.
        _parsed("pkg/adapters/a.py", ["handle"]),
        _parsed("pkg/adapters/b.py", ["handle"]),
        _parsed("pkg/adapters/c.py", ["handle"]),
        # No symbols or entry signal: selected only when marked as a hotspot.
        _parsed("pkg/barrel.py", []),
    ]


@pytest.mark.parametrize("hotspot", [False, True])
async def test_generation_plan_and_scope_count_the_same_file_pages(hotspot: bool) -> None:
    parsed = _repo_files()
    builder = GraphBuilder()
    for p in parsed:
        builder.add_file(p)
    builder.build()
    config = GenerationConfig(max_tokens=256, token_budget=500, max_concurrency=2)
    gen = PageGenerator(MockProvider(), ContextAssembler(config), config)
    repo = RepoStructure(
        is_monorepo=False,
        packages=[],
        root_language_distribution={"python": 1.0},
        total_files=len(parsed),
        total_loc=50,
        entry_points=[],
    )

    git_meta_map = {"pkg/barrel.py": {"is_hotspot": True}} if hotspot else None
    pages = await gen.generate_all(
        parsed,
        {p.file_info.path: b"def f(): pass" for p in parsed},
        builder,
        repo,
        "r",
        git_meta_map=git_meta_map,
    )

    hotspots = {"pkg/barrel.py"} if hotspot else set()
    eligible = eligible_file_page_paths(parsed, builder.pagerank(), hotspots=hotspots)
    written = {p.target_path for p in pages if p.page_type == "file_page"}
    default_plans = build_generation_plan(parsed, builder, config)
    plans = build_generation_plan(parsed, builder, config, git_meta_map=git_meta_map)
    planned = {plan.page_type: plan.count for plan in plans}
    assert [plan.page_type for plan in plans] == [plan.page_type for plan in default_plans]
    if not hotspot:
        assert plans == default_plans
    assert len(eligible) == (3 if hotspot else 2)
    assert ("pkg/barrel.py" in written) == hotspot
    assert len(written & {"pkg/adapters/a.py", "pkg/adapters/b.py", "pkg/adapters/c.py"}) == 1
    assert written == eligible
    assert gen.selection.eligible_file_pages == len(eligible)
    assert planned["file_page"] == len(eligible)
    assert _selected_file_pages_written(gen.selection, pages, None) == len(eligible)


@pytest.mark.parametrize(
    ("stored", "written"),
    [
        ({"a.py"}, set()),
        # A page that is there is kept current.
        ({"a.py", "b.py"}, {"b.py"}),
        # The file kept for the group has no page: the group must not be left without.
        (set(), {"b.py", "c.py"}),
    ],
)
async def test_an_update_gives_a_near_copy_no_new_page(
    stored: set[str], written: set[str]
) -> None:
    parsed = _repo_files()
    builder = GraphBuilder()
    for p in parsed:
        builder.add_file(p)
    builder.build()
    config = GenerationConfig(max_tokens=256, token_budget=500, max_concurrency=2)
    names = ("a.py", "b.py", "c.py")
    kept = eligible_file_page_paths(parsed, builder.pagerank(), hotspots=set())
    assert kept & {f"pkg/adapters/{name}" for name in names} == {"pkg/adapters/a.py"}
    prior = {f"file_page:pkg/adapters/{name}": PriorPage("", "", "") for name in stored}
    gen = PageGenerator(
        MockProvider(), ContextAssembler(config), config, prior_pages=prior
    )

    # The slice an update renders: two of the group, not the one that keeps the page.
    changed = [p for p in parsed if p.file_info.path in ("pkg/adapters/b.py", "pkg/adapters/c.py")]
    pages = await gen.generate_all(
        changed,
        {p.file_info.path: b"def f(): pass" for p in changed},
        builder,
        RepoStructure(
            is_monorepo=False,
            packages=[],
            root_language_distribution={"python": 1.0},
            total_files=len(parsed),
            total_loc=50,
            entry_points=[],
        ),
        "r",
    )

    paths = {p.target_path for p in pages if p.page_type == "file_page"}
    assert paths == {f"pkg/adapters/{name}" for name in written}


def test_a_selected_file_without_a_page_is_still_a_gap() -> None:
    selection = SimpleNamespace(
        file_page_paths=["a.py", "b.py", "c.py"],
        eligible_file_pages=3,
        effective_file_page_cap=None,
    )
    pages = [SimpleNamespace(page_type="file_page", target_path="a.py")]
    scope: dict = {}

    # A resumed run keeps the page an earlier run wrote; c.py has none.
    _fill_file_page_scope(scope, selection, pages, {"file_page:b.py"})

    assert scope == {"eligible": 3, "effective_cap": None, "generated": 2, "omitted": 1}


def test_no_selection_leaves_the_scope_to_the_caller() -> None:
    scope: dict = {}
    _fill_file_page_scope(scope, None, [], None)
    assert scope == {}
