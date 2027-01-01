"""An update follows the flow selection in both directions (#5677).

A repository with more flow candidates than the budget: when the ranking
shifts, one update renders the newly selected entry's page and retires the
template page of the entry that dropped out. The real pipeline, renderer and
sweep run against a real ``wiki.db``; only git is absent.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from collections.abc import Iterable
from pathlib import Path
from types import SimpleNamespace

import pytest
from structlog.testing import capture_logs

from repowise.cli.commands.update_cmd.deterministic import (
    regenerate_deterministic_page_ids,
    regenerate_deterministic_pages,
)
from repowise.cli.commands.update_cmd.page_generation import (
    _load_prior_pages,
    render_stale_structure,
)
from repowise.cli.commands.update_cmd.stale_targets import stale_flow_pages, structure_ids_to_render
from repowise.core.generation.flow_pages import plans_for_index
from repowise.core.generation.selection.selector import structure_ids_for_incremental_run

# Helper files per package: five undeclared roots, three undeclared slots.
_SIZES = {"alpha": 9, "bravo": 8, "charlie": 7, "delta": 6, "echo": 5}
_HOW = "onboarding:onboarding/how_it_works"


def _flow_id(pkg: str) -> str:
    return f"flow_page:{pkg}/entry.py::run_{pkg}"


def _write_package(
    root: Path, pkg: str, helpers: int, *, route: str | None = None
) -> None:
    """One root ``run_<pkg>`` whose reach grows with *helpers*."""
    folder = root / pkg
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "__init__.py").write_text("")
    for i in range(helpers):
        (folder / f"part{i}.py").write_text(
            f"def h_{pkg}_{i}():\n    return {i}\n\n\n"
            f"def g_{pkg}_{i}():\n    return h_{pkg}_{i}() + 1\n\n\n"
            f"def f_{pkg}_{i}():\n    return g_{pkg}_{i}() + h_{pkg}_{i}()\n"
        )
    imports = "\n".join(f"from {pkg}.part{i} import f_{pkg}_{i}" for i in range(helpers))
    body = "\n".join(f"    total += f_{pkg}_{i}()" for i in range(helpers))
    decorator = ""
    if route is not None:
        prefix = f'prefix="/{pkg}"' if route else ""
        imports = f"from fastapi import APIRouter\n{imports}\nrouter = APIRouter({prefix})"
        decorator = f'@router.get("{route}")\n'
    (folder / "entry.py").write_text(
        f"{imports}\n\n\n{decorator}def run_{pkg}():\n    total = 0\n{body}\n    return total\n"
    )


def _index(repo: Path, **options):
    from repowise.core.pipeline.orchestrator import run_pipeline

    return asyncio.run(run_pipeline(repo, generate_docs=False, **options))


def _render(
    repo: Path, index, page_ids: set[str], degraded: list[str], prior: dict | None = None
) -> list:
    return regenerate_deterministic_page_ids(
        repo_path=repo,
        parsed_files=index.parsed_files,
        source_map=index.source_map,
        graph_builder=index.graph_builder,
        repo_structure=index.repo_structure,
        git_meta_map={},
        page_ids=page_ids,
        cfg={},
        concurrency=1,
        degraded=degraded,
        prior_page_ids=prior,
    )


async def _store_entries(repo: Path, index) -> None:
    from repowise.core.entries.collect import entries_of_run
    from repowise.core.entries.store import save_entries
    from repowise.core.persistence import create_engine, create_session_factory, get_session
    from repowise.core.persistence.crud import get_repository_by_path

    engine = create_engine(f"sqlite+aiosqlite:///{repo / '.repowise' / 'wiki.db'}")
    try:
        async with get_session(create_session_factory(engine)) as session:
            row = await get_repository_by_path(session, str(repo))
            listed = entries_of_run(index.graph_builder, index.parsed_files)
            await save_entries(session, row.id, listed)
    finally:
        await engine.dispose()


async def _store(
    repo: Path, index, pages: list, stale: Iterable[str] = (), model_written: Iterable[str] = ()
) -> set[str]:
    """Persist *pages*, mark *stale* and *model_written*, run the update's
    retired-page sweep; return the flow ids."""
    from sqlalchemy import select, update

    from repowise.core.persistence import (
        create_engine,
        create_session_factory,
        get_session,
        init_db,
        upsert_pages_from_generated,
        upsert_repository,
    )
    from repowise.core.persistence.models import Page
    from repowise.core.pipeline.incremental.persist_index import IncrementalPersist, sweep_retired
    from repowise.core.pipeline.persist import mark_page_ids_stale

    (repo / ".repowise").mkdir(exist_ok=True)
    engine = create_engine(f"sqlite+aiosqlite:///{repo / '.repowise' / 'wiki.db'}")
    await init_db(engine)
    try:
        async with get_session(create_session_factory(engine)) as session:
            row = await upsert_repository(session, name="r", local_path=str(repo))
            await upsert_pages_from_generated(session, pages, row.id)
            await mark_page_ids_stale(session, row.id, sorted(stale))
            await session.execute(
                update(Page).where(Page.id.in_(list(model_written))).values(provider_name="mock")
            )
            await sweep_retired(
                IncrementalPersist(
                    repo_path=repo,
                    graph_builder=index.graph_builder,
                    git_meta_map={},
                    parsed_files=index.parsed_files,
                    session=session,
                    repo_id=row.id,
                )
            )
            found = await session.execute(select(Page.id).where(Page.page_type == "flow_page"))
            return set(found.scalars())
    finally:
        await engine.dispose()


async def _freshness(repo: Path, page_id: str) -> str:
    from sqlalchemy import select

    from repowise.core.persistence import create_engine, create_session_factory, get_session
    from repowise.core.persistence.models import Page

    engine = create_engine(f"sqlite+aiosqlite:///{repo / '.repowise' / 'wiki.db'}")
    try:
        async with get_session(create_session_factory(engine)) as session:
            query = select(Page.freshness_status).where(Page.id == page_id)
            return (await session.execute(query)).scalar_one()
    finally:
        await engine.dispose()


async def _edit_page(repo: Path, page_id: str, **values: str) -> None:
    from sqlalchemy import update

    from repowise.core.persistence import create_engine, create_session_factory, get_session
    from repowise.core.persistence.models import Page

    engine = create_engine(f"sqlite+aiosqlite:///{repo / '.repowise' / 'wiki.db'}")
    try:
        async with get_session(create_session_factory(engine)) as session:
            await session.execute(update(Page).where(Page.id == page_id).values(**values))
    finally:
        await engine.dispose()


def _run(repo: Path, index, stale: Iterable[str] = ()) -> SimpleNamespace:
    """What a rendering update holds once its graph is rebuilt."""
    return SimpleNamespace(
        repo_path=repo,
        affected=None,
        full_generation=False,
        stale_deterministic_ids=set(stale),
        parsed_files=index.parsed_files,
        source_map=index.source_map,
        graph_builder=index.graph_builder,
        repo_structure=index.repo_structure,
        render_git_meta={},
        cfg={},
        timings=None,
        degraded=[],
        dead_code_report=None,
    )


def _model_update_renders(run: SimpleNamespace) -> list[str]:
    """The structure pages a model-wiki update writes with the template renderer."""
    docs = SimpleNamespace(
        prior_pages=_load_prior_pages(run),
        generated_pages=[],
        decision_vector_store=None,
        full_stats={},
    )
    render_stale_structure(SimpleNamespace(concurrency=1), run, docs)
    return [page.page_id for page in docs.generated_pages]


def _flow_ids(index) -> set[str]:
    return {plan.page_id for plan in plans_for_index(index.graph_builder, index.parsed_files)}


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The first index: ``alpha``, ``bravo`` and ``charlie`` have a template flow page."""
    for var in ("REPOWISE_DB_URL", "REPOWISE_DATABASE_URL", "REPOWISE_EMBEDDER"):
        monkeypatch.delenv(var, raising=False)
    root = (tmp_path / "repo").resolve()
    for pkg, helpers in _SIZES.items():
        _write_package(root, pkg, helpers)
    index = _index(root)
    selected = {_flow_id(pkg) for pkg in ("alpha", "bravo", "charlie")}
    assert _flow_ids(index) == selected
    degraded: list[str] = []
    pages = _render(root, index, selected | {_HOW}, degraded)
    assert degraded == []
    assert asyncio.run(_store(root, index, pages)) == selected
    return root


def _shift_ranking(repo: Path):
    """``echo`` outgrows the selected flows, so ``charlie`` no longer has a slot."""
    _write_package(repo, "echo", 12)
    index = _index(repo)
    assert _flow_ids(index) == {_flow_id(pkg) for pkg in ("alpha", "bravo", "echo")}
    return index


def test_one_update_renders_the_new_entry_and_retires_the_dropped_one(repo: Path) -> None:
    index = _shift_ranking(repo)
    stored = {_flow_id(pkg) for pkg in ("alpha", "bravo", "charlie")}
    # The dropped page went stale with its step file, so the update asks for it.
    wanted = structure_ids_to_render(_run(repo, index, stale={_flow_id("charlie")}), stored)
    # The server sync renders these ids with a model client: no flow id there.
    shared = structure_ids_for_incremental_run(index.parsed_files, stored, [])
    assert _flow_id("echo") in wanted
    assert _flow_id("echo") not in shared
    degraded: list[str] = []
    pages = _render(repo, index, wanted, degraded)

    assert degraded == []
    assert [page.page_id for page in pages] == [_flow_id("echo")]
    left = asyncio.run(_store(repo, index, pages, stale={_flow_id("charlie")}))
    assert left == {_flow_id(pkg) for pkg in ("alpha", "bravo", "echo")}


def test_how_it_works_after_an_update_reads_as_a_full_run_writes_it(repo: Path) -> None:
    from repowise.cli.commands.update_cmd.stale_targets import stale_flow_pages

    before = _index(repo)
    degraded: list[str] = []
    first = _render(repo, before, {_HOW}, degraded)
    asyncio.run(_store(repo, before, first))

    def queued(index, path: str) -> set[str]:
        run = _run(repo, index)
        run.file_diffs = [SimpleNamespace(path=path, old_path=None)]
        stale_flow_pages(run)
        assert run.degraded == []
        return run.stale_deterministic_ids & {_HOW}

    # A file changed, and nothing the page says did.
    assert queued(before, "delta/part0.py") == set()

    after = _shift_ranking(repo)
    assert queued(after, "echo/entry.py") == {_HOW}
    (page,) = _render(repo, after, {_HOW}, degraded)
    assert degraded == []
    assert "run_echo" in page.content and "run_charlie" not in page.content
    assert page.content != first[0].content

    # A page a model wrote is marked and waits for its next generation.
    asyncio.run(_edit_page(repo, _HOW, provider_name="mock", freshness_status="fresh"))
    assert queued(after, "echo/entry.py") == set()
    assert asyncio.run(_freshness(repo, _HOW)) == "stale"


def test_a_new_command_is_listed_and_a_run_without_routes_keeps_the_list(repo: Path) -> None:
    from repowise.cli.commands.update_cmd.deterministic import load_prior_page_ids
    from repowise.cli.commands.update_cmd.stale_targets import stale_flow_pages

    commands = repo / "tools.py"
    commands.write_text("import click\n\n\n@click.command()\ndef sync():\n    return 1\n")
    index = _index(repo)

    def queued(index) -> set[str]:
        run = _run(repo, index)
        run.file_diffs = [SimpleNamespace(path="tools.py", old_path=None)]
        stale_flow_pages(run)
        assert run.degraded == []
        return run.stale_deterministic_ids & {_HOW}

    assert queued(index) == {_HOW}
    (page,) = _render(repo, index, {_HOW}, [], load_prior_page_ids(repo))
    assert "## What starts this code" in page.content and "sync` in `tools.py`" in page.content
    asyncio.run(_store(repo, index, [page]))
    assert queued(index) == set()

    index.graph_builder.held_routes = None
    assert queued(index) == set()
    (kept,) = _render(repo, index, {_HOW}, [], load_prior_page_ids(repo))
    assert kept.content == page.content


@pytest.mark.parametrize("routes_held", [True, False])
def test_an_excluded_file_starts_nothing_after_the_update(
    repo: Path, monkeypatch, routes_held: bool
) -> None:
    from repowise.cli.commands.update_cmd.deterministic import load_prior_page_ids
    from repowise.cli.commands.update_cmd.stale_targets import stale_flow_pages

    command = "import click\n\n\n@click.command()\ndef {}():\n    return 1\n"
    (repo / "tools.py").write_text(command.format("sync"))
    (repo / "secret.py").write_text(command.format("secret"))
    index = _index(repo)
    (page,) = _render(repo, index, {_HOW}, [], load_prior_page_ids(repo))
    assert "secret.py" in page.content and "tools.py" in page.content
    asyncio.run(_store(repo, index, [page]))
    asyncio.run(_store_entries(repo, index))

    after = _index(repo, exclude_patterns=["secret.py"])
    run = _run(repo, after)
    run.file_diffs = [SimpleNamespace(path="secret.py", old_path=None)]
    if not routes_held:
        from repowise.core.pipeline import held_routes

        async def broken(*_args, **_kwargs):
            raise RuntimeError("no read")

        after.graph_builder.held_routes = None
        monkeypatch.setattr(held_routes, "_read", broken)
        asyncio.run(
            held_routes.hold_routes_of_update(
                repo, run.file_diffs, after.graph_builder, after.parsed_files, {}
            )
        )
        assert after.graph_builder.held_routes is None
    stale_flow_pages(run)
    assert run.degraded == [] and _HOW in run.stale_deterministic_ids
    (page,) = _render(repo, after, {_HOW}, [], load_prior_page_ids(repo))
    assert "secret.py" not in page.content and "tools.py" in page.content


def test_a_graph_read_back_from_the_store_lists_the_same_starts(repo: Path) -> None:
    """``restyle`` and ``update --full`` write the page without parsing into a new graph."""
    from repowise.cli.commands.init_cmd.persistence import persist_result
    from repowise.cli.commands.upgrade_flow import _reparse
    from repowise.core.persistence import create_engine, create_session_factory, get_session
    from repowise.core.persistence.crud import get_repository_by_path
    from repowise.core.pipeline import rehydrate_graph_builder

    command = "import click\n\n\n@click.command()\ndef {}():\n    return 1\n"
    (repo / "tools.py").write_text(command.format("sync"))
    # Below a license the banner does not keep the file out of the index.
    banner = "# Copyright 2024 X\n# License: MIT\n# AUTO-GENERATED FILE. DO NOT EDIT.\n\n"
    (repo / "client.py").write_text(banner + command.format("gen"))
    (repo / "external" / "zed").mkdir(parents=True)
    (repo / "external" / "zed" / "LICENSE").write_text("MIT License\n\nCopyright (c) 2020 Zed\n")
    (repo / "external" / "zed" / "main.c").write_text("int main(void) {\n  return 0;\n}\n")
    index = _index(repo)
    assert "client.py" in {f.file_info.path for f in index.parsed_files}
    (page,) = _render(repo, index, {_HOW}, [])
    assert "sync` in `tools.py`" in page.content
    assert "client.py" not in page.content and "main.c" not in page.content

    async def read_back():
        await persist_result(index, repo)
        engine = create_engine(f"sqlite+aiosqlite:///{repo / '.repowise' / 'wiki.db'}")
        try:
            async with get_session(create_session_factory(engine)) as session:
                row = await get_repository_by_path(session, str(repo))
                return await rehydrate_graph_builder(session, row.id, repo)
        finally:
            await engine.dispose()

    builder = asyncio.run(read_back())
    parsed_files, source_map, structure = _reparse(repo, [])
    again = SimpleNamespace(
        graph_builder=builder,
        parsed_files=parsed_files,
        source_map=source_map,
        repo_structure=structure,
        git_meta_map=index.git_meta_map,
    )
    (restyled,) = _render(repo, again, {_HOW}, [])
    assert restyled.content == page.content


def test_how_it_works_calls_a_page_by_the_title_it_still_has(repo: Path) -> None:
    """A page a model wrote is not renamed by an update, and links go by title."""
    from repowise.cli.commands.update_cmd.deterministic import load_prior_page_ids

    alpha = _flow_id("alpha")
    asyncio.run(_edit_page(repo, alpha, provider_name="mock", title="Alpha, as a model told it"))
    index = _index(repo)
    (page,) = _render(repo, index, {_HOW}, [], load_prior_page_ids(repo))
    assert "**Alpha, as a model told it**" in page.content
    assert alpha in {link["target_page_id"] for link in page.metadata["wiki_links"]}


def test_a_method_registered_in_another_file_renames_the_page(repo: Path) -> None:
    """The page's own files say nothing of the file that registers its route."""
    from repowise.cli.commands.update_cmd.stale_targets import stale_flow_pages

    register = "\napp.add_url_rule('/orders', view_func=run_alpha, methods=['{}'])\n"
    routes = repo / "routes.py"
    routes.write_text(
        "from flask import Flask\n\nfrom alpha.entry import run_alpha\n\napp = Flask(__name__)\n"
        + register.format("GET")
    )
    before, alpha = _index(repo), _flow_id("alpha")
    (page,) = _render(repo, before, {alpha}, [])
    assert "GET /orders" in page.title and "POST" not in page.title
    asyncio.run(_store(repo, before, [page]))

    routes.write_text(routes.read_text() + register.format("POST"))
    after = _index(repo)
    run = _run(repo, after)
    run.file_diffs = [SimpleNamespace(path="routes.py", old_path=None)]
    stale_flow_pages(run)
    assert run.degraded == [] and alpha in run.stale_deterministic_ids
    (page,) = _render(repo, after, {alpha}, [])
    assert "GET or POST /orders" in page.title


def test_how_it_works_after_an_update_knows_the_declared_dependencies(repo: Path) -> None:
    (repo / "requirements.txt").write_text("fastapi\n")
    index = _index(repo)
    (scoped,) = _render(repo, index, {_HOW}, [])
    whole = regenerate_deterministic_pages(
        repo_path=repo,
        parsed_files=index.parsed_files,
        source_map=index.source_map,
        graph_builder=index.graph_builder,
        repo_structure=index.repo_structure,
        git_meta_map={},
        regenerate_paths=[],
        cfg={},
        concurrency=1,
        degraded=[],
        full_scope=True,
    )
    for page in (scoped, next(p for p in whole if p.page_id == _HOW)):
        assert "service framework(s) detected: fastapi" in page.content


def test_the_first_walkthrough_brings_the_page_that_lists_it(repo: Path) -> None:
    index = _index(repo)
    assert _HOW not in structure_ids_to_render(_run(repo, index), ())
    asyncio.run(_edit_page(repo, _HOW, freshness_status="tombstone"))
    assert _HOW in structure_ids_to_render(_run(repo, index), ())

    (repo / ".repowise" / "config.yaml").write_text("enable_onboarding: false\n")
    assert _HOW not in structure_ids_to_render(_run(repo, index), ())


def test_an_update_that_renders_nothing_still_retires_the_dropped_page(repo: Path) -> None:
    index = _shift_ranking(repo)
    left = asyncio.run(_store(repo, index, []))
    assert left == {_flow_id("alpha"), _flow_id("bravo")}


def test_a_model_written_page_survives_its_entry_being_dropped(repo: Path) -> None:
    index = _shift_ranking(repo)
    left = asyncio.run(_store(repo, index, [], model_written={_flow_id("charlie")}))
    assert left == {_flow_id(pkg) for pkg in ("alpha", "bravo", "charlie")}


def test_a_model_wiki_update_leaves_the_flow_pages_it_already_has(repo: Path) -> None:
    from repowise.core.generation.models import STUB_FALLBACK_ERROR

    # One a model wrote, one whose model call failed: the reuse cache skips the stub.
    asyncio.run(_edit_page(repo, _flow_id("alpha"), provider_name="mock"))
    stub = json.dumps({STUB_FALLBACK_ERROR: "overloaded"})
    asyncio.run(_edit_page(repo, _flow_id("bravo"), metadata_json=stub))
    run = _run(repo, _index(repo))

    assert _model_update_renders(run) == []
    assert run.degraded == []


def test_a_failed_reuse_cache_read_overwrites_no_flow_page(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from repowise.core import persistence

    async def _raise(*_args, **_kwargs):
        raise RuntimeError("database is locked")

    asyncio.run(_edit_page(repo, _flow_id("alpha"), provider_name="mock"))
    monkeypatch.setattr(persistence, "load_prior_pages", _raise)
    run = _run(repo, _index(repo))

    assert _model_update_renders(run) == []
    assert run.degraded == ["Prior-page reuse: database is locked"]


def test_an_unreadable_store_adds_no_flow_page(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from repowise.cli.commands.update_cmd import stale_targets

    async def _raise(_repo_path):
        raise RuntimeError("database is locked")

    index = _shift_ranking(repo)
    monkeypatch.setattr(stale_targets, "_visible_flow_page_ids", _raise)
    run = _run(repo, index)

    assert structure_ids_to_render(run, {}) == set()
    assert run.degraded == ["New flow pages: database is locked"]


def test_an_entry_selected_again_gets_a_page_over_its_tombstone(repo: Path) -> None:
    from repowise.core.pipeline.persist import tombstone_pages_outside_generation

    async def _tombstone_charlie() -> None:
        from repowise.core.persistence import (
            create_engine,
            create_session_factory,
            get_repository_by_path,
            get_session,
        )

        engine = create_engine(f"sqlite+aiosqlite:///{repo / '.repowise' / 'wiki.db'}")
        try:
            async with get_session(create_session_factory(engine)) as session:
                row = await get_repository_by_path(session, str(repo))
                kept = {_flow_id("alpha"), _flow_id("bravo"), _HOW}
                assert await tombstone_pages_outside_generation(session, row.id, kept) == [
                    _flow_id("charlie")
                ]
        finally:
            await engine.dispose()

    # A full generation that had dropped ``charlie`` hid its page; it is selected again.
    asyncio.run(_tombstone_charlie())
    index = _index(repo)
    run = _run(repo, index)

    wanted = structure_ids_to_render(run, {})
    assert wanted == {_flow_id("charlie")}
    asyncio.run(_store(repo, index, _render(repo, index, wanted, run.degraded)))
    assert structure_ids_to_render(run, {}) == set()
    assert run.degraded == []


def test_a_sweep_given_no_parsed_files_retires_nothing(repo: Path) -> None:
    index = _shift_ranking(repo)
    index.parsed_files = []
    left = asyncio.run(_store(repo, index, []))
    assert left == {_flow_id(pkg) for pkg in ("alpha", "bravo", "charlie")}


def test_a_selection_that_raises_warns_and_retires_nothing(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from repowise.core.generation import flow_pages

    def _raise(*_args, **_kwargs):
        raise RuntimeError("selection broke")

    index = _shift_ranking(repo)
    monkeypatch.setattr(flow_pages, "plans_for_index", _raise)
    with capture_logs() as logs:
        left = asyncio.run(_store(repo, index, []))

    assert left == {_flow_id(pkg) for pkg in ("alpha", "bravo", "charlie")}
    assert ("flow_selection_failed", "selection broke") in [
        (entry["event"], entry.get("error")) for entry in logs
    ]


def test_a_failed_render_keeps_the_page_that_is_still_selected(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from repowise.core.generation import PageGenerator

    async def _raise(*_args, **_kwargs):
        raise RuntimeError("render failed")

    index = _shift_ranking(repo)
    monkeypatch.setattr(PageGenerator, "generate_flow_page", _raise)
    pages = _render(repo, index, {_flow_id("alpha"), _flow_id("charlie")}, [])

    assert pages == []
    left = asyncio.run(_store(repo, index, pages, stale={_flow_id("alpha"), _flow_id("charlie")}))
    # Requested and not produced, both: only the one the selection dropped goes.
    assert left == {_flow_id("alpha"), _flow_id("bravo")}


def test_one_run_reuses_its_flow_selection_until_the_files_or_graph_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from repowise.core.generation import flow_pages

    for var in ("REPOWISE_DB_URL", "REPOWISE_DATABASE_URL", "REPOWISE_EMBEDDER"):
        monkeypatch.delenv(var, raising=False)
    root = (tmp_path / "repo").resolve()
    _write_package(root, "alpha", 3)
    index = _index(root)
    calls: list[int] = []
    real = flow_pages._select_for_index
    monkeypatch.setattr(
        flow_pages,
        "_select_for_index",
        lambda builder, files: calls.append(len(files)) or real(builder, files),
    )
    files = index.parsed_files

    plans_for_index(index.graph_builder, files[1:])
    full = plans_for_index(index.graph_builder, files)
    assert plans_for_index(index.graph_builder, list(files)) == full  # same files, a new list
    assert calls == [len(files) - 1, len(files)]
    plans_for_index(index.graph_builder, files[1:])  # a changed file set selects again
    index.graph_builder.graph().add_node("alpha/new.py")  # so does a changed graph
    plans_for_index(index.graph_builder, files)
    assert calls == [len(files) - 1, len(files), len(files) - 1, len(files)]


def _mounted_routes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sizes: dict[str, int], mounted: str,
    *, route: str = "/list",
) -> tuple[Path, Path]:
    for var in ("REPOWISE_DB_URL", "REPOWISE_DATABASE_URL", "REPOWISE_EMBEDDER"):
        monkeypatch.delenv(var, raising=False)
    repo = tmp_path.resolve()
    for pkg, helpers in sizes.items():
        _write_package(repo, pkg, helpers, route=route if pkg == mounted else "/list")
    mount = repo / "main.py"
    mount.write_text(
        f'from fastapi import FastAPI\nfrom {mounted}.entry import router\n'
        'app = FastAPI()\napp.include_router(router, prefix="/v1")\n'
    )
    return repo, mount


@pytest.mark.parametrize("remove_mount", [False, True], ids=["changed-mount", "deleted-mount-file"])
def test_mount_only_edits_decay_the_affected_route(tmp_path, monkeypatch, remove_mount):
    repo, mount = _mounted_routes(tmp_path, monkeypatch, {"alpha": 5, "bravo": 5}, "alpha")
    index = _index(repo)
    affected, unaffected = _flow_id("alpha"), _flow_id("bravo")
    pages = _render(repo, index, {affected, unaffected}, [])
    assert {p.page_id: p.title for p in pages} == {
        affected: "How a request to GET /v1/alpha/list is handled",
        unaffected: "How a request to GET /bravo/list is handled",
    }
    # Model pages decay for an opt-in rewrite; an existing template gets a free render.
    asyncio.run(_store(repo, index, pages, model_written={affected} if remove_mount else ()))
    if remove_mount:
        mount.unlink()
    else:
        mount.write_text(mount.read_text().replace("/v1", "/v2"))
    run = _run(repo, _index(repo))
    run.file_diffs = [SimpleNamespace(path="main.py", old_path=None)]

    queued = set() if remove_mount else {affected}
    with sqlite3.connect(repo / ".repowise" / "wiki.db") as db:
        query = "SELECT id, freshness_status FROM wiki_pages WHERE page_type = 'flow_page'"
        assert stale_flow_pages(run, dry_run=True) == 1
        assert dict(db.execute(query)) == {affected: "fresh", unaffected: "fresh"}
        assert run.stale_deterministic_ids == queued
        run.stale_deterministic_ids.clear()
        assert stale_flow_pages(run) == 1
        assert dict(db.execute(query)) == {affected: "stale", unaffected: "fresh"}
        assert run.stale_deterministic_ids == queued
    assert run.degraded == []


def test_a_mount_edit_decays_a_model_page_even_when_the_route_loses_its_slot(tmp_path, monkeypatch):
    repo, mount = _mounted_routes(tmp_path, monkeypatch, _SIZES, "echo")
    # The README lifts the smallest of five routes into the four selected slots.
    (repo / "README.md").write_text("# Docs\nTry `/v1/echo/list` today.\n")
    before = _index(repo)
    page_id = _flow_id("echo")
    assert page_id in _flow_ids(before)
    pages = _render(repo, before, {page_id}, [])
    asyncio.run(_store(repo, before, pages, model_written={page_id}))

    mount.write_text(mount.read_text().replace("/v1", "/v2"))
    after = _index(repo)
    assert page_id not in _flow_ids(after)
    run = _run(repo, after)
    run.file_diffs = [SimpleNamespace(path="main.py", old_path=None)]

    assert stale_flow_pages(run) == 1
    assert not run.stale_deterministic_ids
    # The retirement sweep keeps paid prose even when its entry drops out.
    assert asyncio.run(_store(repo, after, [])) == {page_id}
    with sqlite3.connect(repo / ".repowise" / "wiki.db") as db:
        query = "SELECT freshness_status FROM wiki_pages WHERE id = ?"
        assert db.execute(query, (page_id,)).fetchone() == ("stale",)


@pytest.mark.parametrize("remove", [True, False], ids=["unmounted", "ambiguous"])
def test_an_empty_route_losing_its_only_public_path_decays_old_prose(tmp_path, monkeypatch, remove):
    repo, mount = _mounted_routes(tmp_path, monkeypatch, {"alpha": 5, "bravo": 5}, "alpha", route="")
    before = _index(repo)
    affected, unaffected = _flow_id("alpha"), _flow_id("bravo")
    pages = _render(repo, before, {affected, unaffected}, [])
    assert {p.page_id: p.title for p in pages} == {
        affected: "How a request to GET /v1 is handled",
        unaffected: "How a request to GET /bravo/list is handled",
    }
    asyncio.run(_store(repo, before, pages, model_written={affected, unaffected}))

    if remove:
        mount.unlink()
    else:
        mount.write_text(mount.read_text() + 'app.include_router(router, prefix="/v2")\n')
    run = _run(repo, _index(repo))
    run.file_diffs = [SimpleNamespace(path="main.py", old_path=None)]
    assert stale_flow_pages(run) == 1
    with sqlite3.connect(repo / ".repowise" / "wiki.db") as db:
        query = "SELECT id, freshness_status FROM wiki_pages WHERE page_type = 'flow_page'"
        assert dict(db.execute(query)) == {affected: "stale", unaffected: "fresh"}
    assert not run.stale_deterministic_ids
