"""Repository scope over real stores: a workspace of two, and a linked worktree."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from repowise.core.persistence.database import create_engine, create_session_factory, init_db
from repowise.core.persistence.models import GitMetadata, GraphNode, Repository
from repowise.core.workspace.config import RepoEntry, WorkspaceConfig
from repowise.core.workspace.registry import RepoRegistry
from repowise.server import auth
from repowise.server.auth import Principal
from repowise.server.chat_tools import LocalToolBackend
from repowise.server.mcp_server import _state, ensure_full_surface
from repowise.server.mcp_server._enrichment import CrossRepoEnricher
from repowise.server.mcp_server._http_auth import call_denial

SCOPED = Principal("token:ci", "token", repo_scope=frozenset({"id-alpha"}))


async def _index(root: Path, repo_id: str) -> None:
    """A repo-local store with one file, named after the directory it is in."""
    (root / ".repowise").mkdir(parents=True, exist_ok=True)
    path = f"src/{root.name}_only.py"
    (root / "src").mkdir(exist_ok=True)
    (root / path).write_text("x = 1\n")
    engine = create_engine(f"sqlite+aiosqlite:///{(root / '.repowise/wiki.db').as_posix()}")
    await init_db(engine)
    async with create_session_factory(engine)() as session:
        session.add(Repository(id=repo_id, name=root.name, local_path=str(root)))
        await session.flush()
        session.add(GraphNode(repository_id=repo_id, node_id=path, node_type="file", name=path))
        session.add(GitMetadata(repository_id=repo_id, file_path=path))
        await session.commit()
    await engine.dispose()


@pytest.fixture
async def workspace(tmp_path, monkeypatch):
    """alpha and beta, beta the default, with a co-change between them."""
    monkeypatch.delenv("REPOWISE_DB_URL", raising=False)
    monkeypatch.delenv("REPOWISE_DATABASE_URL", raising=False)
    for name in ("alpha", "beta"):
        await _index(tmp_path / name, f"id-{name}")
    config = WorkspaceConfig(
        version=1,
        repos=[RepoEntry(path=n, alias=n) for n in ("alpha", "beta")],
        default_repo="beta",
    )
    registry = RepoRegistry(tmp_path, config)
    edges = tmp_path / "edges.json"
    edges.write_text(
        json.dumps(
            {
                "version": 2,
                "co_changes": [
                    {
                        "source_repo": "alpha",
                        "source_file": "src/alpha_only.py",
                        "target_repo": "beta",
                        "target_file": "src/beta_only.py",
                        "strength": 0.9,
                        "frequency": 5,
                        "last_date": "2026-04-10",
                    }
                ],
                "package_deps": [],
            }
        )
    )
    monkeypatch.setattr(_state, "_registry", registry)
    monkeypatch.setattr(_state, "_workspace_root", str(tmp_path))
    monkeypatch.setattr(_state, "_cross_repo_enricher", CrossRepoEnricher(edges))
    ensure_full_surface()
    yield registry
    await registry.close()


async def _chat(alias: str | None, tool: str, **arguments) -> str:
    tools = LocalToolBackend(None, repo_alias=alias, repo_id="id-alpha", principal=SCOPED)
    return json.dumps(await tools.execute(tool, arguments))


async def test_chat_keeps_to_its_repository_whatever_alias_it_was_given(workspace) -> None:
    card = {"targets": ["src/alpha_only.py"]}
    assert "alpha_only" in await _chat("alpha", "get_context", **card)
    # An alias that belongs to another repository, or none at all.
    for alias in ("beta", None):
        answer = await _chat(alias, "get_overview")
        assert "error" in json.loads(answer) and "beta_only" not in answer


async def test_a_repositorys_own_answer_names_no_member_out_of_scope(workspace) -> None:
    from repowise.server.mcp_server.tool_context import get_context
    from repowise.server.mcp_server.tool_risk import get_risk

    target = ["src/alpha_only.py"]
    everyone = json.dumps(
        [await get_context(target, repo="alpha"), await get_risk(target, repo="alpha")]
    )
    assert "beta" in everyone  # the link is there to be left out
    with auth.acting_as(SCOPED):
        mine = json.dumps(
            [await get_context(target, repo="alpha"), await get_risk(target, repo="alpha")]
        )
    assert "alpha_only" in mine
    assert "beta" not in mine


async def test_a_worktrees_own_index_is_checked_by_its_own_id(tmp_path, monkeypatch) -> None:
    from repowise.server.mcp_server._helpers import _get_repo, _resolve_repo_context

    monkeypatch.delenv("REPOWISE_DB_URL", raising=False)
    monkeypatch.delenv("REPOWISE_DATABASE_URL", raising=False)
    main, linked = tmp_path / "alpha", tmp_path / "linked"
    main.mkdir()
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(main)]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "c"], check=True)
    subprocess.run([*git, "worktree", "add", "-q", str(linked)], check=True, capture_output=True)
    await _index(main, "id-alpha")
    await _index(linked, "id-linked")
    engine = create_engine(f"sqlite+aiosqlite:///{(main / '.repowise/wiki.db').as_posix()}")
    monkeypatch.setattr(_state, "_registry", None)
    monkeypatch.setattr(_state, "_repo_path", str(main))
    monkeypatch.setattr(_state, "_session_factory", create_session_factory(engine))
    monkeypatch.setattr(_state, "_served_repo_id", "id-alpha")
    try:
        other = await _resolve_repo_context(str(linked))
        async with other.session_factory() as session:
            assert (await _get_repo(session)).id == "id-linked"
        # The call check reads the argument, which names a worktree of alpha.
        assert call_denial(SCOPED, "get_context", {"repo": str(linked)}) is None
        with auth.acting_as(SCOPED), pytest.raises(LookupError, match="scope"):
            await _resolve_repo_context(str(linked))
        with auth.acting_as(SCOPED):
            assert await _resolve_repo_context(str(main))
    finally:
        await engine.dispose()


async def test_an_alias_does_not_cover_a_worktree_indexed_on_its_own(workspace) -> None:
    from repowise.server.mcp_server._helpers import _resolve_repo_context, authorize_context

    by_alias = Principal("token:ci", "token", repo_scope=frozenset({"alpha"}))
    own = await _resolve_repo_context("alpha")
    other = await _resolve_repo_context("beta")
    other.alias = "alpha"  # as a worktree's own index is opened
    with auth.acting_as(by_alias):
        await authorize_context(own)
        with pytest.raises(LookupError, match="scope"):
            await authorize_context(other)


def test_kept_output_of_the_whole_machine_needs_a_full_credential(tmp_path, monkeypatch) -> None:
    from repowise.core.distill.store import OmissionStore, default_store_path
    from repowise.server.mcp_server.tool_symbol.omission import _resolve_omission_ref

    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    path = default_store_path(tmp_path / "home")
    path.parent.mkdir(parents=True)
    store = OmissionStore(path)
    ref = store.put("kept beta output", source="x", original_tokens=9, kept_tokens=1)
    store.close()
    ref = ref.removeprefix("repowise#")
    found = _resolve_omission_ref(ref, ref, None, None, 0.0)
    assert found["content"] == "kept beta output"
    with auth.acting_as(SCOPED):
        assert "content" not in _resolve_omission_ref(ref, ref, None, None, 0.0)
