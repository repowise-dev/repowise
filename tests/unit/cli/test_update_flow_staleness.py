"""An update touching a flow page's step file refreshes or decays that page.

Store-backed: the pages, their stored ``file_paths`` and their freshness live in
a real ``wiki.db``, so the query that picks the pages is what is tested.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import networkx as nx
import pytest

from repowise.cli.commands.update_cmd import stale_targets

_HOW_IT_WORKS = "repowise.core.generation.onboarding.subkinds.how_it_works"
# Stored flow pages: id -> (provider, files its steps live in). The second one's
# entry function was renamed away, so only its stored files can still find it.
_STORED = {
    "flow_page:a.py::run": ("template", ["a.py", "b.py"]),
    "flow_page:old.py::gone": ("openai", ["b.py", "c.py"]),
    "flow_page:d.py::serve": ("template", ["d.py"]),
}


def _db_url(repo_path: Path) -> str:
    return f"sqlite+aiosqlite:///{repo_path / '.repowise' / 'wiki.db'}"


async def _seed(
    repo_path: Path,
    stored: dict = _STORED,
    meta: dict | None = None,
    content: str = "body",
) -> None:
    from repowise.core.persistence import (
        create_engine,
        create_session_factory,
        get_session,
        init_db,
        upsert_page,
        upsert_repository,
    )

    (repo_path / ".repowise").mkdir(parents=True, exist_ok=True)
    engine = create_engine(_db_url(repo_path))
    await init_db(engine)
    async with get_session(create_session_factory(engine)) as session:
        repo = await upsert_repository(session, name="r", local_path=str(repo_path))
        for page_id, (provider, files) in stored.items():
            await upsert_page(
                session,
                page_id=page_id,
                repository_id=repo.id,
                page_type=page_id.partition(":")[0],
                title=page_id,
                content=content,
                target_path=page_id.split(":", 1)[1],
                source_hash="h",
                model_name="m",
                provider_name=provider,
                metadata={"file_paths": files, **(meta or {})},
            )
        await session.commit()
    await engine.dispose()


async def _freshness(repo_path: Path) -> dict[str, str]:
    from sqlalchemy import select

    from repowise.core.persistence import create_engine, create_session_factory, get_session
    from repowise.core.persistence.models import Page

    engine = create_engine(_db_url(repo_path))
    try:
        async with get_session(create_session_factory(engine)) as session:
            rows = await session.execute(select(Page.id, Page.freshness_status))
            return dict(rows.all())
    finally:
        await engine.dispose()


@pytest.fixture
def run(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("REPOWISE_DB_URL", raising=False)
    monkeypatch.delenv("REPOWISE_DATABASE_URL", raising=False)
    repo_path = (tmp_path / "repo").resolve()
    asyncio.run(_seed(repo_path))
    return SimpleNamespace(
        repo_path=repo_path,
        file_diffs=[SimpleNamespace(path="b.py", old_path=None)],
        stale_deterministic_ids=set(),
        degraded=[],
        parsed_files=[],
        repo_structure=SimpleNamespace(entry_points=[]),
        graph_builder=SimpleNamespace(graph=nx.DiGraph, held_routes=None),
    )


def test_a_changed_step_file_decays_every_flow_page_walking_through_it(run):
    assert stale_targets.stale_flow_pages(run) == 2
    assert asyncio.run(_freshness(run.repo_path)) == {
        "flow_page:a.py::run": "stale",
        # Its entry no longer exists; the stored files still find it.
        "flow_page:old.py::gone": "stale",
        "flow_page:d.py::serve": "fresh",
    }
    assert run.degraded == []


def test_only_keyless_pages_are_queued_for_a_free_re_render(run):
    stale_targets.stale_flow_pages(run)
    assert run.stale_deterministic_ids == {"flow_page:a.py::run"}


def test_a_page_another_operation_renamed_is_rendered_again(run, monkeypatch):
    # Titles are told apart among all flow pages, so one can change with no file of its own.
    titles = {"flow_page:d.py::serve": "Serve (serve in d.py)", "flow_page:old.py::gone": "New"}
    monkeypatch.setattr(stale_targets, "_graph_operations", lambda *_: (set(), titles, ""))
    run.file_diffs = [SimpleNamespace(path="z.py", old_path=None)]
    assert stale_targets.stale_flow_pages(run) == 1
    assert run.stale_deterministic_ids == {"flow_page:d.py::serve"}


def test_a_dry_run_plans_the_pages_and_marks_none(run):
    assert stale_targets.stale_flow_pages(run, dry_run=True) == 2
    assert run.stale_deterministic_ids == {"flow_page:a.py::run"}
    assert set(asyncio.run(_freshness(run.repo_path)).values()) == {"fresh"}


def test_a_rename_matches_on_the_old_path(run):
    run.file_diffs = [SimpleNamespace(path="e.py", old_path="d.py")]
    assert stale_targets.stale_flow_pages(run) == 1
    assert asyncio.run(_freshness(run.repo_path))["flow_page:d.py::serve"] == "stale"
    assert run.stale_deterministic_ids == {"flow_page:d.py::serve"}


def test_a_new_file_the_flow_now_reaches_decays_its_page(run, monkeypatch):
    # The page was written before new.py held a second implementation.
    monkeypatch.setattr(
        "repowise.core.generation.flow_pages.plans_for_index",
        lambda graph, parsed: [
            SimpleNamespace(page_id="flow_page:d.py::serve", files=("d.py", "new.py"), title="Serve"),
            SimpleNamespace(page_id="flow_page:x.py::unstored", files=("new.py",), title="X"),
        ],
    )
    monkeypatch.setattr("repowise.core.generation.flow_titles.titled", lambda plans, kept: plans)
    monkeypatch.setattr(_HOW_IT_WORKS + ".walkthroughs", lambda plans, graph: [])
    monkeypatch.setattr("repowise.core.generation.onboarding.starts.run_starts", lambda *_: [])
    run.file_diffs = [SimpleNamespace(path="new.py", old_path=None)]
    assert stale_targets.stale_flow_pages(run) == 1
    assert run.stale_deterministic_ids == {"flow_page:d.py::serve"}


def test_a_failed_selection_still_decays_the_stored_pages(run, monkeypatch):
    def broken(graph, parsed):
        raise KeyError("no graph")

    monkeypatch.setattr("repowise.core.generation.flow_pages.plans_for_index", broken)
    assert stale_targets.stale_flow_pages(run) == 2
    assert run.degraded == ["Flow page selection: 'no graph'"]


def test_a_change_no_flow_walks_through_touches_nothing(run):
    run.file_diffs = [SimpleNamespace(path="z.py", old_path=None)]
    assert stale_targets.stale_flow_pages(run) == 0
    assert set(asyncio.run(_freshness(run.repo_path)).values()) == {"fresh"}
    assert run.stale_deterministic_ids == set()


_FRONTS = ("repo_overview:r", "onboarding:onboarding/getting_started")


def _front_freshness(run, *, provider="template", meta=None, **diff) -> tuple[str, str]:
    asyncio.run(_seed(run.repo_path, {page_id: (provider, []) for page_id in _FRONTS}, meta))
    run.file_diffs = [SimpleNamespace(**{"old_path": None, "status": "modified", **diff})]
    stale_targets.stale_front_pages(run)
    assert run.degraded == []
    assert run.stale_deterministic_ids == set()
    freshness = asyncio.run(_freshness(run.repo_path))
    return freshness[_FRONTS[0]], freshness[_FRONTS[1]]


@pytest.mark.parametrize(
    ("path", "status", "overview", "started"),
    [
        ("src/a.py", "modified", "fresh", "fresh"),
        ("src/a.py", "added", "stale", "fresh"),
        ("requirements.txt", "modified", "stale", "stale"),
        ("README.md", "modified", "stale", "stale"),
        ("CONTRIBUTING.md", "modified", "fresh", "stale"),
        ("Makefile", "modified", "fresh", "stale"),
    ],
)
def test_a_front_page_goes_stale_when_a_file_it_quotes_changes(
    run, path, status, overview, started
):
    assert _front_freshness(run, path=path, status=status) == (overview, started)


def test_a_new_entry_point_in_an_existing_file_marks_both_front_pages(run):
    run.repo_structure.entry_points = ["src/a.py"]
    assert _front_freshness(run, path="src/a.py") == ("stale", "stale")


def test_each_front_page_is_held_against_the_entry_points_it_lists(run):
    def store(page_id: str, *entries: str) -> None:
        names = [f"`{entry}`" for entry in entries]
        content = (
            f"# Getting Started\n\n## Entry points\n- {chr(10).join(names)}\n"
            if page_id == _FRONTS[1]
            else f"`r` is a python codebase of 2 files. Execution starts at {', '.join(names)}."
        )
        asyncio.run(_seed(run.repo_path, {page_id: ("template", [])}, content=content))

    def update(path: str) -> tuple[str, str]:
        run.file_diffs = [SimpleNamespace(path=path, old_path=None, status="modified")]
        stale_targets.stale_front_pages(run)
        freshness = asyncio.run(_freshness(run.repo_path))
        return freshness[_FRONTS[0]], freshness[_FRONTS[1]]

    for page_id in _FRONTS:
        store(page_id, "src/main.py")
    run.repo_structure.entry_points = ["src/main.py"]
    assert update("src/a.py") == ("fresh", "fresh")
    assert update("CONTRIBUTING.md") == ("fresh", "stale")
    # Getting Started is stale already; the overview still has to follow the new list.
    run.repo_structure.entry_points = ["src/a.py", "src/main.py"]
    assert update("src/a.py") == ("stale", "stale")
    # The overview rendered alone stays fresh beside the old Getting Started.
    store(_FRONTS[0], "src/main.py", "src/a.py")
    assert update("src/a.py") == ("fresh", "stale")


@pytest.mark.parametrize(
    ("provider", "meta"), [("openai", {}), ("template", {"stub_fallback_error": "401"})]
)
def test_a_front_page_of_a_model_is_left_alone(run, provider, meta):
    marked = _front_freshness(run, provider=provider, meta=meta, path="README.md")
    assert marked == ("fresh", "fresh")


def test_a_selection_that_raises_still_decays_by_file(run):
    run.graph_builder = SimpleNamespace(graph=None, held_routes=None)
    assert stale_targets.stale_flow_pages(run) == 2
    assert run.stale_deterministic_ids == {"flow_page:a.py::run"}
    assert [entry.split(":")[0] for entry in run.degraded] == ["Flow page selection"]


@pytest.mark.parametrize("renders", [True, False])
@pytest.mark.parametrize(
    "diff",
    [
        SimpleNamespace(path="pkg/new.py", old_path="pkg/old.py", status="renamed"),
        SimpleNamespace(path="pkg/old.py", old_path=None, status="deleted"),
    ],
    ids=["renamed", "deleted"],
)
def test_a_page_that_names_a_file_that_is_gone_is_not_fresh(run, monkeypatch, diff, renders):
    monkeypatch.setattr(stale_targets, "can_regenerate_pages", lambda *_: renders)
    run.stale_db_paths = ["z.py"]
    texts = {
        "file_page:used.py": "Used by `pkg/old.py`.",
        "module_page:pkg": "- `pkg/old.py`: loads.",
        "file_page:other.py": "Used by `src/pkg/old.py` and `pkg/old.pyi`.",
        "file_page:pkg/old.py": "# pkg/old.py",
    }
    for page_id, text in texts.items():
        asyncio.run(_seed(run.repo_path, {page_id: ("template", [])}, content=text))
    opts = SimpleNamespace(dry_run=False)

    stale_targets.stale_pages_naming_gone_files(run, [diff], opts)

    freshness = asyncio.run(_freshness(run.repo_path))
    assert {page_id for page_id in texts if freshness[page_id] == "stale"} == {
        "file_page:used.py",
        "module_page:pkg",
    }
    assert run.stale_db_paths == (["z.py", "used.py"] if renders else ["z.py"])
    assert run.degraded == []


@pytest.mark.parametrize(("gone", "marked"), [("run", False), ("run.py", True), ("bin/run", True)])
def test_only_what_is_certainly_a_path_marks_a_page(run, monkeypatch, gone, marked):
    monkeypatch.setattr(stale_targets, "can_regenerate_pages", lambda *_: False)
    asyncio.run(
        _seed(run.repo_path, {"module_page:pkg": ("template", [])}, content=f"Calls `{gone}`.")
    )
    diff = SimpleNamespace(status="deleted", path=gone, old_path=None)

    stale_targets.stale_pages_naming_gone_files(run, [diff], SimpleNamespace(dry_run=False))

    stale = asyncio.run(_freshness(run.repo_path))["module_page:pkg"] == "stale"
    assert stale is marked
    assert run.degraded == []
