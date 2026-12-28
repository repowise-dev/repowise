"""Tests for repowise.core.workspace.registry — RepoRegistry and RepoContext."""

from __future__ import annotations

import contextlib
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from repowise.core.persistence.database import init_db
from repowise.core.persistence.models import Page, Repository
from repowise.core.persistence.search import FullTextSearch, opens_unchanged
from repowise.core.registry.storage_migrations import storage_migrations
from repowise.core.workspace.config import RepoEntry, WorkspaceConfig
from repowise.core.workspace.registry import RepoContext, RepoRegistry, open_repo_db

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_NOW = datetime(2026, 4, 12, 10, 0, 0, tzinfo=UTC)


def _make_workspace(tmp_path: Path, repo_names: list[str], default: str | None = None) -> WorkspaceConfig:
    """Create repo dirs with .repowise/wiki.db and return a WorkspaceConfig."""
    entries = []
    for name in repo_names:
        repo_dir = tmp_path / name
        repo_dir.mkdir(parents=True, exist_ok=True)
        repowise_dir = repo_dir / ".repowise"
        repowise_dir.mkdir(exist_ok=True)
        # Create an empty wiki.db — init_db will create tables on first access
        (repowise_dir / "wiki.db").write_bytes(b"")
        entries.append(RepoEntry(path=name, alias=name))

    if entries and not default:
        default = entries[0].alias
        entries[0].is_primary = True

    config = WorkspaceConfig(
        version=1,
        repos=entries,
        default_repo=default,
    )
    config.save(tmp_path)
    return config


async def _seed_repo_db(repo_path: Path, repo_name: str) -> None:
    """Seed a repo's wiki.db with minimal data for testing."""
    db_path = repo_path / ".repowise" / "wiki.db"
    url = f"sqlite+aiosqlite:///{db_path.as_posix()}"
    engine = create_async_engine(
        url,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    await init_db(engine)

    factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    async with factory() as session:
        repo = Repository(
            id=f"repo-{repo_name}",
            name=repo_name,
            url=f"https://example.com/{repo_name}",
            local_path=str(repo_path),
            default_branch="main",
            settings_json="{}",
            created_at=_NOW,
            updated_at=_NOW,
        )
        session.add(repo)
        session.add(Page(
            id=f"repo_overview:{repo_name}",
            repository_id=repo.id,
            page_type="repo_overview",
            title=f"{repo_name} Overview",
            content=f"# {repo_name}\n\nOverview of {repo_name}.",
            target_path=repo_name,
            source_hash="abc",
            model_name="mock",
            provider_name="mock",
            generation_level=6,
            confidence=1.0,
            freshness_status="fresh",
            metadata_json="{}",
            created_at=_NOW,
            updated_at=_NOW,
        ))
        await session.commit()
    await engine.dispose()


# ---------------------------------------------------------------------------
# resolve_repo_param
# ---------------------------------------------------------------------------


class TestResolveRepoParam:
    def test_none_returns_default(self, tmp_path: Path) -> None:
        config = _make_workspace(tmp_path, ["backend", "frontend"], default="backend")
        registry = RepoRegistry(tmp_path, config)
        assert registry.resolve_repo_param(None) == "backend"

    def test_all_returns_all_aliases(self, tmp_path: Path) -> None:
        config = _make_workspace(tmp_path, ["backend", "frontend", "shared"])
        registry = RepoRegistry(tmp_path, config)
        result = registry.resolve_repo_param("all")
        assert isinstance(result, list)
        assert set(result) == {"backend", "frontend", "shared"}

    def test_valid_alias(self, tmp_path: Path) -> None:
        config = _make_workspace(tmp_path, ["backend", "frontend"])
        registry = RepoRegistry(tmp_path, config)
        assert registry.resolve_repo_param("frontend") == "frontend"

    def test_list_repos_path_identities_round_trip(self, tmp_path: Path) -> None:
        config = _make_workspace(tmp_path, ["backend", "frontend"])
        registry = RepoRegistry(tmp_path, config)

        assert registry.resolve_repo_param("frontend") == "frontend"
        assert registry.resolve_repo_param("frontend/") == "frontend"
        assert registry.resolve_repo_param(str((tmp_path / "frontend").resolve())) == "frontend"

    def test_caller_alias_overrides_the_configured_default(self, tmp_path: Path) -> None:
        from repowise.core.workspace.registry import caller_alias

        config = _make_workspace(tmp_path, ["backend", "frontend"], default="backend")
        registry = RepoRegistry(tmp_path, config)
        token = caller_alias.set("frontend")
        try:
            assert registry.get_default_alias() == "frontend"
            assert registry.resolve_repo_param(None) == "frontend"
        finally:
            caller_alias.reset(token)
        token = caller_alias.set("gone")  # not a member: the configured default
        try:
            assert registry.get_default_alias() == "backend"
        finally:
            caller_alias.reset(token)

    def test_dot_names_the_default_repo(self, tmp_path: Path) -> None:
        config = _make_workspace(tmp_path, ["backend", "frontend"], default="frontend")
        registry = RepoRegistry(tmp_path, config)

        assert registry.resolve_repo_param(".") == "frontend"
        assert registry.resolve_repo_param("./") == "frontend"

    def test_dot_names_a_repo_at_the_workspace_root(self, tmp_path: Path) -> None:
        config = _make_workspace(tmp_path, ["backend"])
        config.repos.append(RepoEntry(path=".", alias="root"))
        registry = RepoRegistry(tmp_path, config)

        assert registry.resolve_repo_param(".") == "root"

    def test_mixed_case_alias_keeps_emitted_identity(self, tmp_path: Path) -> None:
        config = _make_workspace(tmp_path, ["backend"])
        config.repos[0].alias = "BackendAPI"
        config.default_repo = "BackendAPI"
        registry = RepoRegistry(tmp_path, config)

        assert registry.resolve_repo_param("BackendAPI") == "BackendAPI"
        assert registry.resolve_repo_param("backendapi") == "BackendAPI"

    def test_cross_repo_identity_collision_is_rejected(self, tmp_path: Path) -> None:
        for name in ("services", "backend"):
            (tmp_path / name).mkdir()
        config = WorkspaceConfig(
            repos=[
                RepoEntry(path="services", alias="backend"),
                RepoEntry(path="backend", alias="api"),
            ]
        )

        with pytest.raises(ValueError, match="identities collide"):
            RepoRegistry(tmp_path, config)

    def test_alias_cannot_shadow_another_repo_path_by_case(
        self, tmp_path: Path
    ) -> None:
        config = WorkspaceConfig(
            repos=[
                RepoEntry(path="services/api", alias="foo"),
                RepoEntry(path="FOO", alias="service"),
            ]
        )

        with pytest.raises(ValueError, match="shadows path"):
            RepoRegistry(tmp_path, config)

    @pytest.mark.parametrize(
        ("path", "alias"),
        [("service", "all"), ("all", "service")],
    )
    def test_workspace_all_identity_is_reserved(
        self, tmp_path: Path, path: str, alias: str
    ) -> None:
        config = WorkspaceConfig(repos=[RepoEntry(path=path, alias=alias)])

        with pytest.raises(ValueError, match="reserved"):
            RepoRegistry(tmp_path, config)

    def test_invalid_alias_raises(self, tmp_path: Path) -> None:
        config = _make_workspace(tmp_path, ["backend", "frontend"])
        registry = RepoRegistry(tmp_path, config)
        with pytest.raises(ValueError, match="Unknown repo"):
            registry.resolve_repo_param("nonexistent")


# ---------------------------------------------------------------------------
# Lazy loading
# ---------------------------------------------------------------------------


class TestLazyLoading:
    @pytest.mark.asyncio
    async def test_get_loads_context(self, tmp_path: Path) -> None:
        config = _make_workspace(tmp_path, ["backend"])
        await _seed_repo_db(tmp_path / "backend", "backend")
        registry = RepoRegistry(tmp_path, config)

        ctx = await registry.get("backend")
        assert isinstance(ctx, RepoContext)
        assert ctx.alias == "backend"
        assert ctx.session_factory is not None
        assert ctx.fts is not None

        await registry.close()

    @pytest.mark.asyncio
    async def test_get_default(self, tmp_path: Path) -> None:
        config = _make_workspace(tmp_path, ["backend", "frontend"], default="frontend")
        await _seed_repo_db(tmp_path / "frontend", "frontend")
        registry = RepoRegistry(tmp_path, config)

        ctx = await registry.get_default()
        assert ctx.alias == "frontend"

        await registry.close()

    @pytest.mark.asyncio
    async def test_same_alias_returns_cached(self, tmp_path: Path) -> None:
        config = _make_workspace(tmp_path, ["backend"])
        await _seed_repo_db(tmp_path / "backend", "backend")
        registry = RepoRegistry(tmp_path, config)

        ctx1 = await registry.get("backend")
        ctx2 = await registry.get("backend")
        assert ctx1 is ctx2

        await registry.close()


# ---------------------------------------------------------------------------
# LRU eviction
# ---------------------------------------------------------------------------


class TestLRUEviction:
    @pytest.mark.asyncio
    async def test_evicts_at_capacity(self, tmp_path: Path) -> None:
        # MAX_LOADED caps non-default repos; default is always kept.
        # With MAX_LOADED=2: at most 2 non-default + 1 default = 3 total.
        names = ["repo1", "repo2", "repo3", "repo4"]
        config = _make_workspace(tmp_path, names, default="repo1")
        for name in names:
            await _seed_repo_db(tmp_path / name, name)

        registry = RepoRegistry(tmp_path, config)
        registry.MAX_LOADED = 2

        # Load default + 2 non-default — at capacity (2 non-default)
        await registry.get("repo1")
        await registry.get("repo2")
        await registry.get("repo3")
        assert len(registry._contexts) == 3
        non_default = [a for a in registry._contexts if a != "repo1"]
        assert len(non_default) == 2

        # repo2 is LRU non-default; loading repo4 must evict repo2
        await registry.get("repo4")
        assert len(registry._contexts) == 3
        assert "repo2" not in registry._contexts
        assert "repo4" in registry._contexts

        await registry.close()

    @pytest.mark.asyncio
    async def test_cap_not_bypassed_when_default_loaded(self, tmp_path: Path) -> None:
        """Non-default context count must not exceed MAX_LOADED even when the
        default repo occupies one of the loaded slots."""
        names = ["default_repo", "r1", "r2", "r3", "r4"]
        config = _make_workspace(tmp_path, names, default="default_repo")
        for name in names:
            await _seed_repo_db(tmp_path / name, name)

        registry = RepoRegistry(tmp_path, config)
        registry.MAX_LOADED = 3

        # Load default + MAX_LOADED non-default repos — fills the cap
        await registry.get("default_repo")
        await registry.get("r1")
        await registry.get("r2")
        await registry.get("r3")
        # 4 total loaded: default + 3 non-default (exactly at cap)
        assert len(registry._contexts) == 4

        # Loading one more non-default must evict an existing non-default,
        # keeping the total non-default count at MAX_LOADED (3).
        await registry.get("r4")
        non_default = [a for a in registry._contexts if a != "default_repo"]
        assert len(non_default) == registry.MAX_LOADED
        assert "r4" in registry._contexts
        assert "default_repo" in registry._contexts

        await registry.close()

    @pytest.mark.asyncio
    async def test_default_never_evicted(self, tmp_path: Path) -> None:
        # MAX_LOADED=1 caps non-default repos at 1; default is always kept.
        names = ["default_repo", "other1", "other2", "other3"]
        config = _make_workspace(tmp_path, names, default="default_repo")
        for name in names:
            await _seed_repo_db(tmp_path / name, name)

        registry = RepoRegistry(tmp_path, config)
        registry.MAX_LOADED = 1

        # Load default + other1 — at capacity (1 non-default)
        await registry.get("default_repo")
        await registry.get("other1")
        assert len(registry._contexts) == 2

        # Load other2 — should evict other1, not default_repo
        await registry.get("other2")
        assert "default_repo" in registry._contexts
        assert "other1" not in registry._contexts

        await registry.close()

    @pytest.mark.asyncio
    async def test_configured_default_kept_while_a_caller_alias_is_bound(
        self, tmp_path: Path
    ) -> None:
        from repowise.core.workspace.registry import caller_alias

        names = ["default_repo", "other1", "other2"]
        config = _make_workspace(tmp_path, names, default="default_repo")
        for name in names:
            await _seed_repo_db(tmp_path / name, name)
        registry = RepoRegistry(tmp_path, config)
        registry.MAX_LOADED = 1

        await registry.get("default_repo")
        token = caller_alias.set("other1")  # a session working in other1
        try:
            await registry.get("other1")
            await registry.get("other2")
        finally:
            caller_alias.reset(token)
        assert "default_repo" in registry._contexts
        assert "other1" not in registry._contexts

        await registry.close()


# ---------------------------------------------------------------------------
# Reopening a member with nothing to repair
# ---------------------------------------------------------------------------


def _sql(repo_path: Path, *statements: str) -> list:
    """Run *statements* on a member's index; the rows of the last one."""
    with contextlib.closing(sqlite3.connect(repo_path / ".repowise" / "wiki.db")) as conn:
        for statement in statements:
            rows = conn.execute(statement).fetchall()
        conn.commit()
    return rows


class TestReopen:
    @pytest.fixture
    async def member(self, tmp_path: Path) -> Path:
        """An indexed member, opened once in full, with one searchable page."""
        config = _make_workspace(tmp_path, ["backend"])
        await _seed_repo_db(tmp_path / "backend", "backend")
        registry = RepoRegistry(tmp_path, config)
        ctx = await registry.get("backend")
        await ctx.fts.for_repository("repo-backend").index(
            "repo_overview:backend", "backend Overview", "Overview of backend", "", "backend"
        )
        await registry.close()
        return tmp_path / "backend"

    @pytest.fixture
    def repairs(self, monkeypatch: pytest.MonkeyPatch) -> list[str]:
        """Which of the two opening passes ran."""
        ran: list[str] = []

        async def counted_init(engine):
            ran.append("init_db")
            await init_db(engine)

        ensure_index = FullTextSearch.ensure_index

        async def counted_index(self):
            ran.append("ensure_index")
            await ensure_index(self)

        monkeypatch.setattr("repowise.core.persistence.database.init_db", counted_init)
        monkeypatch.setattr(FullTextSearch, "ensure_index", counted_index)
        return ran

    async def _hits(self, member: Path) -> list[str]:
        registry = RepoRegistry(member.parent, WorkspaceConfig.load(member.parent))
        try:
            ctx = await registry.get("backend")
            return [hit.page_id for hit in await ctx.fts.search("overview")]
        finally:
            await registry.close()

    async def test_a_current_store_skips_both_passes(self, member, repairs) -> None:
        assert await self._hits(member) == ["repo_overview:backend"]
        assert repairs == []

    @pytest.mark.parametrize(
        "damage",
        [
            "PRAGMA user_version = 0",
            "DROP TABLE page_fts",
            "DROP TABLE wiki_symbols",
            "ALTER TABLE repositories DROP COLUMN head_commit",
        ],
    )
    async def test_a_store_off_the_current_schema_is_repaired(self, member, repairs, damage):
        _sql(member, damage)
        await self._hits(member)
        assert repairs == ["init_db", "ensure_index"]
        assert opens_unchanged(member / ".repowise" / "wiki.db")

    async def test_a_page_that_went_without_its_index_row_is_pruned(self, member, repairs):
        _sql(member, "DELETE FROM wiki_pages")
        assert await self._hits(member) == []
        assert repairs == ["init_db", "ensure_index"]
        assert _sql(member, "SELECT count(*) FROM page_fts") == [(0,)]

    async def test_a_pending_plugin_revision_opens_in_full(self, member, repairs, monkeypatch):
        engine, _ = await open_repo_db(member, init=False)
        store = engine.url.render_as_string(hide_password=True)
        await engine.dispose()
        monkeypatch.setitem(storage_migrations._pending, ("another store", "acme"), "pending")
        await self._hits(member)
        assert repairs == []
        monkeypatch.setitem(storage_migrations._pending, (store, "acme"), "pending")
        await self._hits(member)
        assert repairs == ["init_db", "ensure_index"]

    def test_a_store_that_cannot_be_read_is_not_unchanged(self, tmp_path: Path) -> None:
        damaged = tmp_path / "damaged.db"
        damaged.write_text("not a database, only text " * 50)
        assert not opens_unchanged(damaged)
        assert not opens_unchanged(tmp_path / "absent.db")
        assert not (tmp_path / "absent.db").exists()


# ---------------------------------------------------------------------------
# Close
# ---------------------------------------------------------------------------


class TestClose:
    @pytest.mark.asyncio
    async def test_close_disposes_all(self, tmp_path: Path) -> None:
        config = _make_workspace(tmp_path, ["backend", "frontend"])
        await _seed_repo_db(tmp_path / "backend", "backend")
        await _seed_repo_db(tmp_path / "frontend", "frontend")
        registry = RepoRegistry(tmp_path, config)

        await registry.get("backend")
        await registry.get("frontend")
        assert len(registry._contexts) == 2

        await registry.close()
        assert len(registry._contexts) == 0


# ---------------------------------------------------------------------------
# get_all_aliases
# ---------------------------------------------------------------------------


class TestGetAllAliases:
    def test_returns_all(self, tmp_path: Path) -> None:
        config = _make_workspace(tmp_path, ["a", "b", "c"])
        registry = RepoRegistry(tmp_path, config)
        assert registry.get_all_aliases() == ["a", "b", "c"]
