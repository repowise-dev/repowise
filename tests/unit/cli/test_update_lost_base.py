"""An update whose base commit is gone rebuilds the index at no cost and keeps the wiki."""

from __future__ import annotations

import asyncio
import subprocess
import sys
from pathlib import Path

import pytest
from click.testing import CliRunner
from sqlalchemy import select

from repowise.cli.commands.update_cmd import command
from repowise.cli.helpers import (
    load_state,
    release_update_lock,
    repo_index_session,
    save_state,
)
from repowise.cli.main import cli
from repowise.core.persistence.models import DecisionRecord, Page, WikiSymbol
from repowise.core.persistence.vector_store import DEBT_FILENAME, NumpyVectorStore, read_debt
from repowise.core.providers.llm.mock import MockProvider

GONE = "0123456789" * 4
INIT = ("--yes", "--no-workspace", "--no-hook", "--no-editor-setup")


class FakeEmbedder:
    _model_name = "fake"
    dimensions = 4
    requests = 0

    async def embed(self, texts, *, kind="document"):
        self.requests += 1
        return [[float(len(text)), 1.0, 0.0, 0.0] for text in texts]


def _git(repo: Path, *args: str) -> str:
    identity = ("-c", "user.name=T", "-c", "user.email=t@t.test", "-c", "commit.gpgsign=false")
    done = subprocess.run(
        ["git", *identity, *args], cwd=repo, check=True, capture_output=True, text=True
    )
    return done.stdout.strip()


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A small committed repo, a counted embedder and a counted model."""
    embedder = FakeEmbedder()
    monkeypatch.setattr("repowise.cli.providers.build_embedder", lambda *_a, **_k: embedder)
    calls: list[str] = []
    generate = MockProvider.generate

    async def counted(self, *args, **kwargs):
        calls.append(sys._getframe(1).f_globals["__name__"].rpartition(".")[2])
        return await generate(self, *args, **kwargs)

    monkeypatch.setattr(MockProvider, "generate", counted)
    repo = tmp_path / "repo"
    (repo / "pkg").mkdir(parents=True)
    (repo / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    for name in ("alpha", "beta", "gamma"):
        (repo / "pkg" / f"{name}.py").write_text(
            f'"""The {name} part."""\n\n\ndef {name}():\n    return 1\n', encoding="utf-8"
        )
    _git(repo, "init", "-q")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "seed")
    try:
        yield repo, embedder, calls
    finally:
        release_update_lock(repo)


def _run(repo: Path, *args: str):
    release_update_lock(repo)
    return CliRunner().invoke(cli, [args[0], str(repo), *args[1:]])


def _update(repo: Path, *args: str) -> str:
    result = _run(repo, "update", "--no-workspace", *args)
    assert result.exit_code == 0, result.output
    return " ".join(result.output.split())


def _change(repo: Path) -> str:
    """Edit alpha, drop gamma, add delta."""
    (repo / "pkg" / "alpha.py").write_text(
        '"""A newer text."""\n\n\ndef alpha():\n    return 2\n\n\ndef added():\n    return 3\n',
        encoding="utf-8",
    )
    (repo / "pkg" / "gamma.py").unlink()
    (repo / "pkg" / "delta.py").write_text("def delta():\n    return 4\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "change")
    return _git(repo, "rev-parse", "HEAD")


def _lose(repo: Path, *keys: str) -> None:
    state = load_state(repo)
    state.update(dict.fromkeys(keys, GONE))
    save_state(repo, state)


def _rows(repo: Path, *columns):
    async def read():
        async with repo_index_session(repo) as (session, _):
            return [tuple(row) for row in await session.execute(select(*columns))]

    return asyncio.run(read())


def _symbols(repo: Path) -> set[str]:
    return {name for (name,) in _rows(repo, WikiSymbol.name)}


def _stale(repo: Path) -> set[str]:
    rows = _rows(repo, Page.id, Page.freshness_status)
    return {page_id for page_id, status in rows if status == "stale"}


def _vectors(repo: Path) -> dict[str, object]:
    store = NumpyVectorStore(repo / ".repowise" / "vectors", embedder=FakeEmbedder())
    ids = asyncio.run(store.list_page_ids())
    return asyncio.run(store.snapshot_vectors(ids))


def test_a_template_wiki_is_rebuilt_without_embedding(world) -> None:
    repo, embedder, calls = world
    assert _run(repo, "init", "--index-only", "--embedder", "ollama", *INIT).exit_code == 0

    async def add_decision() -> None:
        async with repo_index_session(repo) as (session, repository_id):
            session.add(DecisionRecord(repository_id=repository_id, title="Use one store"))
            await session.commit()

    asyncio.run(add_decision())
    head = _change(repo)
    _lose(repo, "last_sync_commit", "last_docs_commit")
    embedder.requests = 0

    output = _update(repo)
    assert "Rebuilding the index" in output
    assert (embedder.requests, calls) == (0, [])
    state = load_state(repo)
    assert (state["last_sync_commit"], state["last_docs_commit"]) == (head, head)
    assert _symbols(repo) == {"alpha", "added", "beta", "delta"}
    assert ("Use one store",) in _rows(repo, DecisionRecord.title)
    content = dict(_rows(repo, Page.id, Page.content))
    assert "A newer text" in content["file_page:pkg/alpha.py"]
    debt = read_debt(repo / ".repowise" / DEBT_FILENAME)
    assert debt is not None and "file_page:pkg/alpha.py" in debt.failed

    assert "Rebuilding" not in _update(repo)
    assert embedder.requests > 0
    assert not (repo / ".repowise" / DEBT_FILENAME).exists()


def test_a_failed_rebuild_is_tried_again(world, monkeypatch) -> None:
    repo, _embedder, _calls = world
    assert _run(repo, "init", "--index-only", *INIT).exit_code == 0
    head = _change(repo)
    _lose(repo, "last_sync_commit")

    def killed(*_a, **_k):
        raise KeyboardInterrupt

    with monkeypatch.context() as patched:
        patched.setattr(command, "_persist_index_only", killed)
        assert _run(repo, "update", "--no-workspace").exit_code != 0
    assert load_state(repo)["last_sync_commit"] == GONE
    assert "gamma" in _symbols(repo)

    _update(repo)
    assert load_state(repo)["last_sync_commit"] == head
    assert "gamma" not in _symbols(repo)


@pytest.mark.parametrize("lost", [("last_sync_commit", "last_docs_commit"), ("last_docs_commit",)])
def test_a_model_wiki_pays_only_for_what_changed(world, tmp_path, lost) -> None:
    """The docs update after the loss asks the model for what an unbroken one does."""
    import shutil

    repo, embedder, calls = world
    result = _run(repo, "init", "--provider", "mock", "--embedder", "ollama", *INIT)
    assert result.exit_code == 0, result.output
    written = {
        page_id: content
        for page_id, provider, content in _rows(repo, Page.id, Page.provider_name, Page.content)
        if provider == "mock"
    }
    assert written
    head = _change(repo)
    docs = ("--docs", "--provider", "mock", "--yes")

    # The same repo with its base, for the number of calls.
    twin = tmp_path / "twin" / "repo"
    shutil.copytree(repo, twin)
    calls.clear()
    _update(twin, *docs)
    unbroken = sorted(calls)

    _lose(repo, *lost)
    calls.clear()
    embedder.requests = 0
    if "last_sync_commit" in lost:
        before = _vectors(repo)
        assert "Rebuilding the index" in _update(repo, *docs)
        assert (calls, embedder.requests) == ([], 0)
        before.pop("file_page:pkg/gamma.py")
        assert _vectors(repo) == before
        state = load_state(repo)
        assert (state["last_sync_commit"], state["last_docs_commit"]) == (head, GONE)
        stale = _stale(repo)
        assert "file_page:pkg/alpha.py" in stale and "file_page:pkg/beta.py" not in stale
    _update(repo, *docs)

    # The rebuild refreshed the knowledge graph, so its layers are not named again.
    renamed = "last_sync_commit" in lost
    assert sorted(calls) == [c for c in unbroken if not (renamed and c == "knowledge_graph")]
    assert load_state(repo)["last_docs_commit"] == head
    content = dict(_rows(repo, Page.id, Page.content))
    assert "A newer text" in content["file_page:pkg/alpha.py"]
    assert not {page for page in _stale(repo) if page.startswith("file_page:")}
    kept = {page_id: text for page_id, text in content.items() if page_id in written}
    twin_kept = {p: t for p, t in _rows(twin, Page.id, Page.content) if p in written}
    assert kept == twin_kept
    # Nothing is left to pay for at this commit.
    calls.clear()
    assert "Already up to date" in _update(repo, *docs)
    assert calls == []


@pytest.mark.parametrize("model_wiki", [False, True])
def test_one_lost_base_does_not_stop_the_other_workspace_repos(world, tmp_path, model_wiki) -> None:
    import shutil

    from repowise.core.workspace import RepoEntry, WorkspaceConfig

    repo, _embedder, _calls = world
    mode = ("--provider", "mock") if model_wiki else ("--index-only",)
    assert _run(repo, "init", *mode, *INIT).exit_code == 0
    root = tmp_path / "ws"
    names = ("lost", "kept")
    for name in names:
        shutil.copytree(repo, root / name)
    WorkspaceConfig(
        version=1,
        repos=[RepoEntry(path=name, alias=name) for name in names],
        default_repo="lost",
    ).save(root)
    heads = {name: _change(root / name) for name in names}
    _lose(root / "lost", "last_sync_commit", "last_docs_commit")

    docs = ("--docs", "--provider", "mock", "--yes") if model_wiki else ()
    result = _run(root, "update", "--workspace", *docs)
    assert result.exit_code == 0, result.output
    assert "Rebuilding the index" in " ".join(result.output.split())
    if model_wiki:
        # No new commit since, but the wiki still has to catch up.
        assert load_state(root / "lost")["last_docs_commit"] == GONE
        assert _run(root, "update", "--workspace", *docs).exit_code == 0
        assert load_state(root / "lost")["last_docs_commit"] == heads["lost"]
    for name in names:
        assert load_state(root / name)["last_sync_commit"] == heads[name]
        assert _symbols(root / name) == {"alpha", "added", "beta", "delta"}


def test_docs_asked_for_on_a_code_built_wiki_are_still_owed(world) -> None:
    repo, _embedder, calls = world
    assert _run(repo, "init", "--index-only", *INIT).exit_code == 0
    head = _change(repo)
    _lose(repo, "last_sync_commit", "last_docs_commit")
    docs = ("--docs", "--provider", "mock", "--yes")
    _update(repo, *docs)
    assert (load_state(repo)["last_docs_commit"], calls) == (GONE, [])
    _update(repo, *docs)
    assert load_state(repo)["last_docs_commit"] == head


def test_a_rebuild_leaves_no_rendered_page_stale_and_reads_the_manifests(world) -> None:
    """More changed files than the cascade budget, and a manifest the walk does not index."""
    from repowise.core.persistence.models import ExternalSystem

    repo, _embedder, _calls = world
    (repo / "go.mod").write_text(
        "module x\n\ngo 1.22\n\nrequire github.com/a/b v1.0.0\n", encoding="utf-8"
    )
    (repo / "guide.md").write_text("# Setup\n\nInstall it, then run it.\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "manifest")
    assert _run(repo, "init", "--index-only", *INIT).exit_code == 0
    (repo / "go.mod").write_text(
        "module x\n\ngo 1.22\n\nrequire github.com/a/b v2.0.0\n", encoding="utf-8"
    )
    _change(repo)
    _lose(repo, "last_sync_commit", "last_docs_commit")
    _update(repo)
    assert _rows(repo, ExternalSystem.version) == [("v2.0.0",)]
    assert _stale(repo) == set()
