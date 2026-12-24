"""An update re-renders a changed file's neighbours from the same facts a full
index renders them from.

The run re-indexes git for the changed files only, so a neighbour page used to
render with no git facts and lose its history sections. The changed file's own
page could also be cut by the cascade budget and then marked stale by the
same run that rendered it.
"""

from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path
from types import SimpleNamespace

import networkx as nx
import pytest

from repowise.cli.commands.update_cmd.command import _drop_from_decay
from repowise.cli.commands.update_cmd.deterministic import (
    load_file_page_render_keys,
    load_prior_page_ids,
    load_spotlight_render_keys,
    with_stored_git_meta,
)
from repowise.core.generation.interlinking import stored_titles
from repowise.core.ingestion.change_detector import AffectedPages, ChangeDetector, FileDiff
from repowise.core.persistence import create_engine, create_session_factory, get_session
from repowise.core.persistence.crud import (
    upsert_git_metadata_bulk,
    upsert_page,
    upsert_repository,
)
from repowise.core.persistence.database import init_db, resolve_db_url


def _seed(
    repo_path: Path,
    *,
    git_rows: list[dict],
    pages: list[tuple[str, str]],
    other_pages: tuple[tuple[str, str], ...] = (),
) -> None:
    """Fill *repo_path*'s store; *other_pages* belong to a second repository in it."""

    async def _go() -> None:
        engine = create_engine(resolve_db_url(repo_path))
        try:
            await init_db(engine)
            async with get_session(create_session_factory(engine)) as session:
                repo = await upsert_repository(session, name="r", local_path=str(repo_path))
                await upsert_git_metadata_bulk(session, repo.id, git_rows)
                other = await upsert_repository(
                    session, name="other", local_path=str(repo_path / "other")
                )
                rows = [(repo.id, *p) for p in pages] + [(other.id, *p) for p in other_pages]
                for owner, page_id, target in rows:
                    await upsert_page(
                        session,
                        page_id=page_id,
                        repository_id=owner,
                        page_type=page_id.split(":", 1)[0],
                        title=target,
                        content=f"body of {target}",
                        target_path=target,
                        source_hash="h",
                        model_name="template",
                        provider_name="template",
                    )
        finally:
            await engine.dispose()

    (repo_path / ".repowise").mkdir(parents=True, exist_ok=True)
    asyncio.run(_go())


def test_neighbour_pages_get_their_stored_git_rows(tmp_path: Path) -> None:
    _seed(
        tmp_path,
        git_rows=[
            {"file_path": "a.py", "commit_count_total": 3},
            {"file_path": "b.py", "commit_count_total": 47},
        ],
        pages=[],
    )
    fresh = {"a.py": {"file_path": "a.py", "commit_count_total": 4}}

    merged = with_stored_git_meta(tmp_path, fresh, ["a.py", "b.py", "gone.py"])

    # The changed file keeps this run's row; the neighbour gets its stored one.
    assert merged["a.py"]["commit_count_total"] == 4
    assert merged["b.py"]["commit_count_total"] == 47
    assert "gone.py" not in merged
    # The persisted map is not widened: only the render sees stored rows.
    assert set(fresh) == {"a.py"}


def test_a_page_that_counts_history_gets_every_row_ranked_again(tmp_path: Path) -> None:
    """As a full index ranks them: a fresh row has no hotspot flag, a stored one may be out of date."""
    from repowise.cli.commands.update_cmd.deterministic import _with_repo_wide_git

    def row(path: str, score: float, *, hot: bool) -> dict:
        return {
            "file_path": path,
            "commit_count_90d": 9,
            "temporal_hotspot_score": score,
            "is_hotspot": hot,
        }

    names = [f"f{i}.py" for i in range(8)]
    # Neither is indexed any more, though both are still on disk.
    gone = ["excluded.py", "docs/excluded.md", "untracked.py"]
    (tmp_path / "docs").mkdir()
    for name in [*names, "README.md", *gone]:
        (tmp_path / name).touch()
    for args in (["init", "-q"], ["add", *names, "README.md", *gone[:2]]):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)
    stored = [row(name, float(i), hot=i >= 6) for i, name in enumerate(names)]
    stored += [{**row("README.md", 0.0, hot=False), "history_only": True}]
    _seed(
        tmp_path,
        git_rows=[*stored, *(row(n, 99.0, hot=True) for n in [*gone, "deleted.py"])],
        pages=[],
    )
    fresh = {"f0.py": row("f0.py", 50.0, hot=False)}

    # Its commits left the window since the row was stored.
    idle = {"f6.py": {"file_path": "f6.py", "commit_count_90d": 0, "temporal_hotspot_score": 0.1}}

    rows, ids = _with_repo_wide_git(
        tmp_path, fresh, idle, {"p"}, {"p"}, [], exclude_patterns=["excluded.*"]
    )

    assert ids == {"p"}
    assert set(rows) == {*names, "README.md"}
    assert rows["f6.py"]["commit_count_90d"] == 0
    assert {path for path, meta in rows.items() if meta["is_hotspot"]} == {"f0.py", "f7.py"}
    assert not fresh["f0.py"]["is_hotspot"]


def test_no_store_read_when_every_path_is_fresh(tmp_path: Path) -> None:
    fresh = {"a.py": {"commit_count_total": 4}}
    # No .repowise here: a read would fail; the map comes back as given.
    assert with_stored_git_meta(tmp_path, fresh, ["a.py"]) is fresh


def test_prior_bodies_only_for_rerendered_files(tmp_path: Path) -> None:
    _seed(
        tmp_path,
        git_rows=[],
        pages=[
            ("file_page:a.py", "a.py"),
            ("symbol_spotlight:a.py::f", "a.py::f"),
            ("file_page:b.py", "b.py"),
        ],
    )

    prior = load_prior_page_ids(tmp_path, content_paths=["a.py"])

    assert set(prior) == {"file_page:a.py", "symbol_spotlight:a.py::f", "file_page:b.py"}
    assert prior["file_page:a.py"].content == "body of a.py"
    assert prior["symbol_spotlight:a.py::f"].content == "body of a.py::f"
    # The rest carry what a link to them needs: their name and state, no body.
    assert prior["file_page:b.py"].content == ""
    assert prior["file_page:b.py"].title == "b.py"


def test_an_update_links_to_the_stored_pages_it_does_not_render(tmp_path: Path) -> None:
    _seed(
        tmp_path,
        git_rows=[],
        pages=[
            ("file_page:a.py", "a.py"),
            ("file_page:b.py", "b.py"),
            ("module_page:Core", "Core"),
        ],
    )
    prior = load_prior_page_ids(tmp_path, content_paths=["a.py"])

    live = stored_titles(prior)

    assert live == {"file_page:a.py": "a.py", "file_page:b.py": "b.py", "module_page:Core": "Core"}


def test_stored_pages_of_another_repository_are_left_out(tmp_path: Path) -> None:
    own = [("file_page:a.py", "a.py"), ("symbol_spotlight:a.py::f", "a.py::f")]
    _seed(
        tmp_path,
        git_rows=[],
        pages=own,
        other_pages=(("file_page:b.py", "b.py"), ("symbol_spotlight:b.py::g", "b.py::g")),
    )

    assert set(load_prior_page_ids(tmp_path)) == {page_id for page_id, _ in own}
    assert set(load_file_page_render_keys(tmp_path)) == {"file_page:a.py"}
    assert set(load_spotlight_render_keys(tmp_path)) == {"a.py"}


def test_rerendered_page_is_not_decayed() -> None:
    affected = AffectedPages(
        regenerate=["imp1.py"],
        rename_patch=[],
        decay_only=["changed.py", "imp2.py", "partner.py"],
        stale_due_to_budget=2,
    )

    _drop_from_decay(affected, {"changed.py"})

    assert affected.decay_only == ["imp2.py", "partner.py"]
    # The budget overflow still heads decay_only, and its count follows it.
    assert affected.stale_due_to_budget == 1


def test_changed_file_outranks_more_central_importers(tmp_path: Path) -> None:
    graph = nx.DiGraph()
    for i in range(1, 6):
        graph.add_edge(f"imp{i}.py", "utils.py")
    pagerank = {f"imp{i}.py": 0.5 + i / 10 for i in range(1, 6)}
    pagerank["utils.py"] = 0.01
    diff = FileDiff(
        path="utils.py",
        status="modified",
        old_path=None,
        old_parsed=None,
        new_parsed=SimpleNamespace(file_info=SimpleNamespace(path="utils.py")),
        symbol_diff=None,
    )

    result = ChangeDetector(tmp_path).get_affected_pages(
        [diff], graph, cascade_budget=2, pagerank=pagerank
    )

    assert result.regenerate == ["utils.py", "imp5.py"]
    assert "utils.py" not in result.decay_only


def test_an_unreadable_store_is_not_read_as_no_history(tmp_path: Path) -> None:
    # A wiki.db that is not a database: the read fails rather than coming back empty.
    (tmp_path / ".repowise").mkdir()
    (tmp_path / ".repowise" / "wiki.db").write_bytes(b"not a database" * 100)

    assert with_stored_git_meta(tmp_path, {"a.py": {}}, ["a.py", "b.py"]) is None


def test_neighbours_keep_their_pages_when_git_rows_are_unreadable() -> None:
    from repowise.cli.commands.update_cmd import command

    run = SimpleNamespace(
        repo_path=Path("."),
        git_meta_map={"changed.py": {"commit_count_total": 1}},
        file_diffs=[SimpleNamespace(path="changed.py"), SimpleNamespace(path="new.py")],
        affected=AffectedPages(
            regenerate=["changed.py", "new.py", "neighbour.py"], rename_patch=[], decay_only=[]
        ),
        degraded=[],
        render_git_meta=None,
    )

    command._keep_pages_without_git(run)

    assert run.affected.regenerate == ["changed.py", "new.py"]
    assert run.render_git_meta == run.git_meta_map
    assert run.degraded and "1 page(s) kept" in run.degraded[0]


@pytest.mark.parametrize("scope", ["full_generation", "renderer_changed", ""])
def test_a_full_render_ranks_hotspots_over_every_stored_row(tmp_path, monkeypatch, scope) -> None:
    from repowise.cli.commands.update_cmd import deterministic
    from repowise.cli.commands.update_cmd.command import _analyze_changes

    monkeypatch.setattr(deterministic, "hydrate_symbol_complexity", lambda *a: None)
    monkeypatch.setattr(deterministic, "repo_wide_git_meta", lambda *a: {"every": {}})
    monkeypatch.setattr(deterministic, "with_stored_git_meta", lambda *a: {"some": {}})
    run = SimpleNamespace(
        repo_path=tmp_path,
        parsed_files=[],
        affected=SimpleNamespace(regenerate=[]),
        file_diffs=[],
        working_tree_only=True,
        git_meta_map={},
        git_decay_map={},
        exclude_patterns=[],
        full_generation=scope == "full_generation",
        renderer_changed=scope == "renderer_changed",
    )

    _analyze_changes(run)

    assert run.render_git_meta == ({"every": {}} if scope else {"some": {}})
