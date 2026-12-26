"""Pages an update could not embed are embedded by a later one, also at the same commit."""

from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner

from repowise.cli.helpers import (
    load_state,
    release_update_lock,
    repo_index_session,
    save_state,
)
from repowise.cli.main import cli
from repowise.core.persistence.models import DecisionRecord
from repowise.core.persistence.vector_store import (
    DEBT_FILENAME,
    EmbeddingDebt,
    NumpyVectorStore,
    read_debt,
    write_debt,
)
from repowise.core.workspace.config import RepoEntry, WorkspaceConfig

PAGE = "file_page:alpha.py"


class Refused(Exception):
    status_code = 400


class FakeEmbedder:
    _model_name = "fake"
    dimensions = 4

    def __init__(self) -> None:
        self.requests = 0
        self.down = False

    async def embed(self, texts, *, kind="document"):
        self.requests += 1
        if self.down:
            raise ConnectionError("embedder unreachable")
        if any("POISON" in text for text in texts):
            raise Refused("invalid input")
        return [[float(len(text)), 1.0, 0.0, 0.0] for text in texts]


def _git(repo: Path, *args: str) -> None:
    identity = ("-c", "user.name=T", "-c", "user.email=t@t.test", "-c", "commit.gpgsign=false")
    subprocess.run(["git", *identity, *args], cwd=repo, check=True, capture_output=True)


@pytest.fixture
def indexed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    embedder = FakeEmbedder()
    monkeypatch.setattr("repowise.cli.providers.build_embedder", lambda *_a, **_k: embedder)
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "alpha.py").write_text("def alpha():\n    return 1\n", encoding="utf-8")
    (repo / "beta.py").write_text("def beta():\n    return 1\n", encoding="utf-8")
    _git(repo, "init", "-q")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "seed")
    result = CliRunner().invoke(
        cli,
        ["init", str(repo), "--index-only", "--embedder", "ollama", "--yes",
         "--no-workspace", "--no-hook", "--no-editor-setup"],
    )
    assert result.exit_code == 0, result.output
    try:
        yield repo, embedder
    finally:
        release_update_lock(repo)


def _update(repo: Path, embedder: FakeEmbedder):
    """The exit code, the output and the embed requests of one update."""
    release_update_lock(repo)
    embedder.requests = 0
    result = CliRunner().invoke(cli, ["update", str(repo), "--index-only", "--no-workspace"])
    return result.exit_code, " ".join(result.output.split()), embedder.requests


def _edit(repo: Path, doc: str) -> None:
    (repo / "alpha.py").write_text(
        f'"""{doc}"""\n\ndef alpha():\n    """{doc}"""\n    return 2\n\ndef added():\n    return 3\n',
        encoding="utf-8",
    )
    _git(repo, "commit", "-qam", doc)


def _snippet(repo: Path, embedder: FakeEmbedder) -> str | None:
    store = NumpyVectorStore(repo / ".repowise" / "vectors", embedder=embedder)
    stored = asyncio.run(store.stored_texts({PAGE}))
    return stored[PAGE][1] if PAGE in stored else None


def _semantic(repo: Path) -> str:
    return load_state(repo)["index_scope"]["search"]["semantic"]


def test_an_outage_is_repaired_by_the_next_update_at_the_same_commit(indexed) -> None:
    repo, embedder = indexed
    embedder.down = True
    _edit(repo, "A newer text")

    code, output, _ = _update(repo, embedder)
    assert code == 1 and "Embedding failed for" in output
    # The old vector would be quoted by search as what the page says now.
    assert _snippet(repo, embedder) is None
    assert _semantic(repo) == "unavailable"
    assert _update(repo, embedder)[0] == 1

    embedder.down = False
    code, _, requests = _update(repo, embedder)
    assert (code, requests > 0) == (0, True)
    assert "A newer text" in (_snippet(repo, embedder) or "")
    assert _semantic(repo) == "available"
    assert not (repo / ".repowise" / DEBT_FILENAME).exists()

    assert _update(repo, embedder)[::2] == (0, 0)


def test_a_refused_text_warns_and_is_not_sent_again(indexed) -> None:
    repo, embedder = indexed
    _edit(repo, "POISON text")

    code, output, _ = _update(repo, embedder)
    assert code == 0 and "The embedder refuses the text of" in output
    assert _semantic(repo) == "available"

    code, output, requests = _update(repo, embedder)
    assert (code, requests) == (0, 0)
    assert "The embedder refuses the text of" in output

    _edit(repo, "Fine again")
    assert _update(repo, embedder)[0] == 0
    assert "Fine again" in (_snippet(repo, embedder) or "")
    assert not (repo / ".repowise" / DEBT_FILENAME).exists()


def test_an_index_an_older_version_left_stale_is_repaired(indexed) -> None:
    """It recorded only that semantic search is unavailable, and kept the old vector."""
    repo, embedder = indexed
    store = NumpyVectorStore(repo / ".repowise" / "vectors", embedder=embedder)
    before = asyncio.run(store.snapshot_vectors({PAGE}))
    _edit(repo, "A newer text")
    assert _update(repo, embedder)[0] == 0
    asyncio.run(store.restore_vectors(before))
    state = load_state(repo)
    state["index_scope"]["search"]["semantic"] = "unavailable"
    save_state(repo, state)

    assert _update(repo, embedder)[0] == 0
    assert "A newer text" in (_snippet(repo, embedder) or "")
    assert _semantic(repo) == "available"


def test_a_workspace_update_repairs_a_member_that_is_up_to_date(indexed, monkeypatch) -> None:
    repo, embedder = indexed
    embedder.down = True
    _edit(repo, "A newer text")
    assert _update(repo, embedder)[0] == 1
    head = load_state(repo)["last_sync_commit"]
    WorkspaceConfig(
        version=1, repos=[RepoEntry(alias="repo", path="repo", last_commit_at_index=head)]
    ).save(repo.parent)
    monkeypatch.chdir(repo.parent)

    def update_workspace():
        release_update_lock(repo)
        return CliRunner().invoke(cli, ["update", "--workspace"])

    result = update_workspace()
    assert result.exit_code != 0 and "Embedding failed for" in result.output

    embedder.down = False
    result = update_workspace()
    assert result.exit_code == 0, result.output
    assert "A newer text" in (_snippet(repo, embedder) or "")
    assert _semantic(repo) == "available"


def test_a_stopped_reindex_keeps_the_pages_a_run_named(indexed, monkeypatch) -> None:
    repo, _embedder = indexed
    path = repo / ".repowise" / DEBT_FILENAME
    write_debt(path, EmbeddingDebt({"file_page:beta.py": "seen"}, frozenset({PAGE})))

    async def stopped(*_a: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(
        "repowise.core.persistence.vector_store.embed_with_recovery", stopped
    )
    CliRunner().invoke(cli, ["reindex", str(repo), "--embedder", "ollama"])

    debt = read_debt(path)
    assert debt is not None and debt.failed == {PAGE, "file_page:beta.py"}


def test_a_decision_a_reindex_could_not_embed_is_repaired(indexed) -> None:
    repo, embedder = indexed

    async def add_decision() -> str:
        async with repo_index_session(repo) as (session, repository_id):
            record = DecisionRecord(repository_id=repository_id, title="Use one store")
            session.add(record)
            await session.commit()
            return f"decision:{record.id}"

    page_id = asyncio.run(add_decision())
    write_debt(repo / ".repowise" / DEBT_FILENAME, EmbeddingDebt(failed=frozenset({page_id})))

    assert _update(repo, embedder)[0] == 0
    store = NumpyVectorStore(repo / ".repowise" / "vectors", embedder=embedder)
    assert page_id in asyncio.run(store.list_page_ids())
    assert not (repo / ".repowise" / DEBT_FILENAME).exists()
