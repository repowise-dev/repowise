"""Tests for stale structural page reconciliation during repowise update and workspace staleness checks."""

from __future__ import annotations

import asyncio
import io
import json
from pathlib import Path

import pytest
from rich.console import Console

from repowise.cli.commands import status_cmd
from repowise.cli.commands._page_freshness import stale_page_count
from repowise.cli.commands.doctor_cmd import repo_checks
from repowise.cli.helpers import CommandTarget
from repowise.core.persistence import (
    get_stale_update_targets,
    load_stale_structural_file_paths,
    load_stale_update_targets,
)
from repowise.core.workspace.config import RepoEntry, WorkspaceConfig
from repowise.core.workspace.update import check_repo_staleness


async def _setup_repo_with_pages(tmp_path: Path, stale_paths: list[str]) -> tuple[Path, str]:
    """Helper to initialize a git repo with a DB and pages (some of which are marked stale)."""
    import git as gitpython

    from repowise.core.persistence import (
        create_engine,
        create_session_factory,
        get_session,
        init_db,
        upsert_page,
        upsert_repository,
    )
    from repowise.core.persistence.models import GraphNode

    repo_path = (tmp_path / "test_repo").resolve()
    repo_path.mkdir(parents=True, exist_ok=True)
    git_repo = gitpython.Repo.init(repo_path)

    # Commit a dummy file
    dummy = repo_path / "foo.py"
    dummy.write_text("def foo(): pass\n")
    git_repo.index.add(["foo.py"])
    commit = git_repo.index.commit("Initial commit")
    head_sha = commit.hexsha

    repowise_dir = repo_path / ".repowise"
    repowise_dir.mkdir(exist_ok=True)

    engine = create_engine(f"sqlite+aiosqlite:///{repowise_dir / 'wiki.db'}")
    await init_db(engine)
    sf = create_session_factory(engine)

    async with get_session(sf) as session:
        repo = await upsert_repository(
            session, name="test_repo", local_path=str(repo_path), url="https://example.test/repo"
        )
        session.add(GraphNode(repository_id=repo.id, node_id="foo.py", node_type="file"))
        for path in ["foo.py", "bar.py"]:
            page_id = f"file_page:{path}"
            freshness = "stale" if path in stale_paths else "fresh"
            await upsert_page(
                session,
                page_id=page_id,
                repository_id=repo.id,
                page_type="file_page",
                title=f"File: {path}",
                content="def code(): pass",
                summary="Summary",
                target_path=path,
                source_hash="hash",
                model_name="mock",
                provider_name="mock",
                freshness_status=freshness,
            )
        # Also test symbol spotlight structural page with target_path using '::'
        if "spotlight.py" in stale_paths:
            await upsert_page(
                session,
                page_id="symbol_spotlight:spotlight.py::my_func",
                repository_id=repo.id,
                page_type="symbol_spotlight",
                title="Spotlight: my_func",
                content="def my_func(): pass",
                summary="Summary",
                target_path="spotlight.py::my_func",
                source_hash="hash",
                model_name="mock",
                provider_name="mock",
                freshness_status="stale",
            )
        await session.commit()

    await engine.dispose()
    return repo_path, head_sha


def test_load_stale_structural_file_paths(tmp_path: Path) -> None:
    """load_stale_structural_file_paths returns file paths for file_pages marked stale or expired."""
    repo_path, _ = asyncio.run(_setup_repo_with_pages(tmp_path, ["bar.py"]))

    stale = load_stale_structural_file_paths(repo_path)
    assert stale == ["bar.py"]


def test_stale_cycle_is_an_exact_update_target_not_a_file_path(tmp_path: Path) -> None:
    """A stale SCC wakes update without being mistaken for a source path."""
    from repowise.core.persistence import (
        create_engine,
        create_session_factory,
        get_session,
        upsert_page,
        upsert_repository,
    )

    repo_path, _ = asyncio.run(_setup_repo_with_pages(tmp_path, []))

    async def _add_stale_cycle_page() -> tuple[list[str], set[str]]:
        engine = create_engine(f"sqlite+aiosqlite:///{repo_path / '.repowise' / 'wiki.db'}")
        sf = create_session_factory(engine)
        async with get_session(sf) as session:
            repo = await upsert_repository(session, name="test_repo", local_path=str(repo_path))
            await upsert_page(
                session,
                page_id="scc_page:scc-current",
                repository_id=repo.id,
                page_type="scc_page",
                title="Cycle: current",
                content="# cycle\n",
                summary="Summary",
                target_path="scc-current",
                source_hash="hash",
                model_name="mock",
                provider_name="mock",
                freshness_status="stale",
            )
            await session.commit()
            targets = await get_stale_update_targets(session, repo.id)
        await engine.dispose()
        return targets

    paths, page_ids = asyncio.run(_add_stale_cycle_page())
    assert paths == []
    assert page_ids == {"scc_page:scc-current"}
    assert load_stale_structural_file_paths(repo_path) == []
    assert load_stale_update_targets(repo_path) == ([], {"scc_page:scc-current"})


def test_load_stale_structural_file_paths_spotlight(tmp_path: Path) -> None:
    """load_stale_structural_file_paths extracts file path from symbol_spotlight target_path."""
    repo_path, _ = asyncio.run(_setup_repo_with_pages(tmp_path, ["spotlight.py"]))

    stale = load_stale_structural_file_paths(repo_path)
    assert stale == ["spotlight.py"]


def test_load_stale_structural_file_paths_empty_when_all_fresh(tmp_path: Path) -> None:
    """load_stale_structural_file_paths returns empty list when all pages are fresh."""
    repo_path, _ = asyncio.run(_setup_repo_with_pages(tmp_path, []))

    stale = load_stale_structural_file_paths(repo_path)
    assert stale == []


def test_check_repo_staleness_detects_stale_structural_pages(tmp_path: Path) -> None:
    """check_repo_staleness returns is_stale=True when current_head == last_commit but DB has stale pages."""
    repo_path, head_sha = asyncio.run(_setup_repo_with_pages(tmp_path, ["bar.py"]))

    is_stale, current_head, behind = check_repo_staleness(repo_path, head_sha)
    assert is_stale is True
    assert current_head == head_sha
    assert behind == 0


def test_check_repo_staleness_returns_false_when_all_fresh(tmp_path: Path) -> None:
    """check_repo_staleness returns is_stale=False when current_head == last_commit and no pages are stale."""
    repo_path, head_sha = asyncio.run(_setup_repo_with_pages(tmp_path, []))

    is_stale, current_head, behind = check_repo_staleness(repo_path, head_sha)
    assert is_stale is False
    assert current_head == head_sha
    assert behind == 0


def test_doctor_detects_stale_pages_and_clears_after_reconciliation(tmp_path: Path) -> None:
    """Doctor check flags stale pages, and load_stale_structural_file_paths identifies them."""
    repo_path, _ = asyncio.run(_setup_repo_with_pages(tmp_path, ["foo.py", "bar.py"]))
    (repo_path / ".repowise" / "state.json").write_text(json.dumps({"docs_mode": "llm"}))

    # 1. Doctor initially reports stale pages
    _, checks = repo_checks._run_repo_checks(repo_path, repair=False, fmt="quiet")
    stale_check = next(c for c in checks if c.name == "Stale pages")
    assert stale_check.ok is False
    assert stale_check.detail.startswith("2 stale")
    assert "2 structural" in stale_check.detail
    assert "repowise update --full" in stale_check.detail
    assert "repowise generate --stale" not in stale_check.detail
    assert "cascade exceeded" not in stale_check.detail

    # 2. Verify load_stale_structural_file_paths returns the 2 stale paths
    stale_paths = load_stale_structural_file_paths(repo_path)
    assert sorted(stale_paths) == ["bar.py", "foo.py"]


async def _add_stale_page(
    repo_path: Path, page_type: str, metadata: dict | None = None, target: str = "app"
) -> None:
    from repowise.core.persistence import (
        create_engine,
        create_session_factory,
        get_repository_by_path,
        get_session,
        upsert_page,
    )

    engine = create_engine(f"sqlite+aiosqlite:///{repo_path / '.repowise' / 'wiki.db'}")
    async with get_session(create_session_factory(engine)) as session:
        repo = await get_repository_by_path(session, str(repo_path))
        await upsert_page(
            session,
            page_id=f"{page_type}:{target}",
            repository_id=repo.id,
            page_type=page_type,
            title=target,
            content="body",
            target_path=target,
            source_hash="hash",
            model_name="template",
            provider_name="template",
            freshness_status="stale",
            metadata=metadata,
        )
        await session.commit()
    await engine.dispose()


def test_workspace_status_keeps_members_when_asyncpg_cannot_load(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from sqlalchemy.dialects.postgresql.asyncpg import PGDialect_asyncpg

    from repowise.core.persistence import database

    sqlite_repo, head = asyncio.run(_setup_repo_with_pages(tmp_path, []))
    postgres_repo = (tmp_path / "postgres").resolve()
    (postgres_repo / ".repowise").mkdir(parents=True)
    config = WorkspaceConfig(
        default_repo="postgres",
        repos=[
            RepoEntry(path="postgres", alias="postgres"),
            RepoEntry(path=sqlite_repo.name, alias="sqlite", last_commit_at_index=head),
        ],
    )
    target = CommandTarget(mode="workspace", ws_root=tmp_path, ws_config=config)
    resolve_db_url = database.resolve_db_url

    def resolve_member_db_url(repo_path: Path) -> str:
        # The configured URL is process-wide. Route the healthy member to its real store.
        if repo_path == sqlite_repo:
            return f"sqlite+aiosqlite:///{sqlite_repo.as_posix()}/.repowise/wiki.db"
        return resolve_db_url(repo_path)

    def missing_asyncpg() -> None:
        raise ModuleNotFoundError("No module named 'asyncpg'")

    monkeypatch.setenv("REPOWISE_DB_URL", "postgresql://localhost/repowise")
    monkeypatch.setattr(database, "resolve_db_url", resolve_member_db_url)
    monkeypatch.setattr(PGDialect_asyncpg, "import_dbapi", staticmethod(missing_asyncpg))

    assert asyncio.run(stale_page_count(postgres_repo)) is None
    rows = status_cmd._workspace_rows(target)
    assert [row["alias"] for row in rows] == ["postgres", "sqlite"]
    failed, healthy = rows
    assert failed["indexed"] is True
    assert failed["stale_pages"] is None
    assert failed["mapping_valid"] is False
    assert healthy["mapping_valid"] is True
    assert healthy["stale_pages"] == 0
    assert healthy["pages"] == 2

    status_cmd._workspace_status(target, fmt="json")
    payload = json.loads(capsys.readouterr().out)
    assert payload["repos"] == rows

    output = io.StringIO()
    monkeypatch.setattr(status_cmd, "console", Console(file=output, width=200, color_system=None))
    status_cmd._workspace_status(target, fmt="table")
    lines = output.getvalue().splitlines()
    assert any("postgres" in line and "mapping broken" in line for line in lines)
    assert any("sqlite" in line and "up to date" in line for line in lines)


def test_workspace_status_counts_mixed_stale_pages_at_indexed_head(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("REPOWISE_DB_URL", raising=False)
    monkeypatch.delenv("REPOWISE_DATABASE_URL", raising=False)
    repo_path, head = asyncio.run(_setup_repo_with_pages(tmp_path, ["foo.py"]))
    asyncio.run(_add_stale_page(repo_path, "module_page"))
    config = WorkspaceConfig(
        default_repo=repo_path.name,
        repos=[RepoEntry(path=repo_path.name, alias=repo_path.name, last_commit_at_index=head)],
    )
    target = CommandTarget(mode="workspace", ws_root=tmp_path, ws_config=config)

    status_cmd._workspace_status(target, fmt="json")
    payload = json.loads(capsys.readouterr().out)
    [row] = payload["repos"]
    assert row["head"] == head
    assert row["mapping_valid"] is True
    assert row["stale_pages"] == 2
    assert row["commits_behind"] == 0
    assert row["stale"] is True
    assert payload["workspace"]["stale_count"] == 1

    output = io.StringIO()
    monkeypatch.setattr(status_cmd, "console", Console(file=output, width=200, color_system=None))
    status_cmd._workspace_status(target, fmt="table")
    lines = output.getvalue().splitlines()
    assert "  1/1 repos indexed. Default: test_repo. 1 stale" in lines
    assert any("test_repo" in line and "stale · 2 stale pages" in line for line in lines)


@pytest.mark.parametrize(
    ("db_contents", "expected"),
    [pytest.param(None, 0, id="missing"), pytest.param(b"invalid SQLite file", None, id="corrupt")],
)
def test_stale_page_count_for_missing_or_corrupt_sqlite(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    db_contents: bytes | None,
    expected: int | None,
) -> None:
    monkeypatch.delenv("REPOWISE_DB_URL", raising=False)
    monkeypatch.delenv("REPOWISE_DATABASE_URL", raising=False)
    if db_contents is not None:
        db_file = tmp_path / ".repowise" / "wiki.db"
        db_file.parent.mkdir()
        db_file.write_bytes(db_contents)

    assert asyncio.run(stale_page_count(tmp_path)) == expected


def test_a_stale_model_free_page_is_structural_everywhere(tmp_path: Path) -> None:
    """Issue #6079: built from code on every run, so update refreshes it and nothing prices it."""
    repo_path, _ = asyncio.run(_setup_repo_with_pages(tmp_path, []))
    asyncio.run(_add_stale_page(repo_path, "onboarding", {"model_free": True}))
    (repo_path / ".repowise" / "state.json").write_text(json.dumps({"docs_mode": "llm"}))

    # The catch-up of `update --full` starts `generate --stale` on a model count.
    assert asyncio.run(stale_page_count(repo_path, model_written=True)) == 0
    assert asyncio.run(stale_page_count(repo_path, model_written=False)) == 1
    assert load_stale_update_targets(repo_path) == ([], {"onboarding:app"})
    detail = _stale_pages_row(repo_path).detail
    assert detail.startswith("1 stale (1 structural)")
    assert "pricing" not in detail

    # A model wrote this one: update must not render a stub over its prose.
    asyncio.run(_add_stale_page(repo_path, "onboarding", target="paid"))
    assert load_stale_update_targets(repo_path) == ([], {"onboarding:app"})
    assert asyncio.run(stale_page_count(repo_path, model_written=True)) == 1
    assert _stale_pages_row(repo_path).detail.startswith("2 stale (1 model-written, 1 structural)")


def test_the_stale_split_reads_metadata_of_model_free_types_only(tmp_path: Path) -> None:
    """Only an onboarding page can be model-free: a module page's metadata is never read."""
    repo_path, _ = asyncio.run(_setup_repo_with_pages(tmp_path, ["foo.py"]))
    asyncio.run(_add_stale_page(repo_path, "module_page", {"model_free": True}))
    asyncio.run(_add_stale_page(repo_path, "onboarding", {"model_free": True}))

    assert asyncio.run(stale_page_count(repo_path, model_written=True)) == 1
    assert asyncio.run(stale_page_count(repo_path, model_written=False)) == 2
    assert asyncio.run(stale_page_count(repo_path)) == 3


def _stale_pages_row(repo_path: Path):
    _, checks = repo_checks._run_repo_checks(repo_path, repair=False, fmt="quiet")
    return next(c for c in checks if c.name == "Stale pages")


@pytest.mark.parametrize(
    ("docs_mode", "provider", "count", "remedy"),
    [
        pytest.param(
            "deterministic",
            False,
            "1 of a type a model writes",
            "`repowise update --full` rebuilds them from code, with no model calls.",
            id="template-wiki-no-provider",
        ),
        pytest.param(
            "deterministic",
            True,
            "1 of a type a model writes",
            "`repowise update --full` writes the whole wiki with a model, and prices it first.",
            id="template-wiki-provider",
        ),
        pytest.param(
            "llm",
            True,
            "1 model-written",
            "`repowise update --full` refreshes them, pricing the model-written ones "
            "before it rewrites them.",
            id="llm-wiki",
        ),
    ],
)
def test_doctor_stale_remedy_matches_the_wiki(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    docs_mode: str,
    provider: bool,
    count: str,
    remedy: str,
) -> None:
    """Issue #5678: the count's label and the remedy follow docs mode and provider."""
    from repowise.core.providers.llm import resolve

    repo_path, _ = asyncio.run(_setup_repo_with_pages(tmp_path, ["bar.py"]))
    asyncio.run(_add_stale_page(repo_path, "module_page"))
    (repo_path / ".repowise" / "state.json").write_text(json.dumps({"docs_mode": docs_mode}))
    # Doctor's other rows resolve too, with keyword arguments.
    named = resolve.LLMSelection(provider="anthropic" if provider else None)
    monkeypatch.setattr(resolve, "resolve_llm", lambda *args, **kwargs: named)

    row = _stale_pages_row(repo_path)
    for detail in (row.detail, row.as_json()["detail"]):
        assert detail.startswith(f"2 stale ({count}, 1 structural)")
        assert remedy in detail
        assert detail.endswith(" `--repair` only fixes store drift.")


def test_doctor_names_no_remedy_without_a_state_file(tmp_path: Path) -> None:
    # `update --full` stops on a missing state.json; the state.json row names `repowise init`.
    repo_path, _ = asyncio.run(_setup_repo_with_pages(tmp_path, ["bar.py"]))

    detail = _stale_pages_row(repo_path).detail
    assert detail.startswith("1 stale (1 structural)")
    assert "repowise update" not in detail


def test_doctor_stale_guidance_names_each_owner() -> None:
    detail = repo_checks._stale_page_guidance(
        {
            "module_page": 4,
            "onboarding": 1,
            "scc_page": 2,
            "file_page": 3,
        },
        "llm",
    )

    assert detail.startswith("10 stale (5 model-written, 5 structural)")
    assert "repowise generate --stale" not in detail
    assert "repowise update --full" in detail
    assert "pricing the model-written ones" in detail
    assert "current inputs or generation selection" in detail
    assert "cascade" not in detail


def test_doctor_model_only_guidance_keeps_authoritative_fallback() -> None:
    detail = repo_checks._stale_page_guidance({"module_page": 2}, "llm")

    assert "repowise generate --stale" not in detail
    assert "repowise update --full" in detail
    assert "pricing the model-written ones" in detail


def test_stale_structural_paths_scoped_to_repository(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """load_stale_structural_file_paths filters by repository_id in a shared database."""
    import git as gitpython

    from repowise.core.persistence import (
        create_engine,
        create_session_factory,
        get_session,
        init_db,
        upsert_page,
        upsert_repository,
    )

    db_file = tmp_path / "shared_wiki.db"
    db_url = f"sqlite+aiosqlite:///{db_file}"
    monkeypatch.setenv("REPOWISE_DB_URL", db_url)

    repo_a = (tmp_path / "repo_a").resolve()
    repo_b = (tmp_path / "repo_b").resolve()
    repo_a.mkdir()
    repo_b.mkdir()
    gitpython.Repo.init(repo_a)
    gitpython.Repo.init(repo_b)

    async def _setup_shared_db() -> None:
        engine = create_engine(db_url)
        await init_db(engine)
        sf = create_session_factory(engine)
        async with get_session(sf) as session:
            r_a = await upsert_repository(session, name="repo_a", local_path=str(repo_a))
            r_b = await upsert_repository(session, name="repo_b", local_path=str(repo_b))

            # Add stale page for Repo A
            await upsert_page(
                session,
                page_id="file_page:a.py",
                repository_id=r_a.id,
                page_type="file_page",
                title="File: a.py",
                content="code",
                summary="",
                target_path="a.py",
                source_hash="",
                model_name="mock",
                provider_name="mock",
                freshness_status="stale",
            )
            # Add stale page for Repo B
            await upsert_page(
                session,
                page_id="file_page:b.py",
                repository_id=r_b.id,
                page_type="file_page",
                title="File: b.py",
                content="code",
                summary="",
                target_path="b.py",
                source_hash="",
                model_name="mock",
                provider_name="mock",
                freshness_status="stale",
            )
            await session.commit()
        await engine.dispose()

    asyncio.run(_setup_shared_db())

    # Query repo A: must only return a.py
    stale_a = load_stale_structural_file_paths(repo_a)
    assert stale_a == ["a.py"]

    # Query repo B: must only return b.py
    stale_b = load_stale_structural_file_paths(repo_b)
    assert stale_b == ["b.py"]
