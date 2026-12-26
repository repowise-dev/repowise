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


def _vector_files(repo: Path) -> dict[str, bytes]:
    folder = repo / ".repowise" / "vectors"
    return {p.name: p.read_bytes() for p in folder.rglob("*") if p.is_file()}


@pytest.fixture
def key(indexed, monkeypatch):
    """Takes the embedder's key away and gives it back."""
    from repowise.core.providers.embedding.base import KeylessEmbedder

    repo, embedder = indexed

    def set_key(present: bool) -> None:
        built = embedder if present else KeylessEmbedder()
        monkeypatch.setattr("repowise.cli.providers.build_embedder", lambda *_a, **_k: built)

    return repo, embedder, set_key


@pytest.mark.parametrize("config_edit", [False, True])
def test_a_missing_key_leaves_the_vectors_and_owes_the_changed_pages(key, config_edit) -> None:
    repo, embedder, set_key = key
    before = _vector_files(repo)
    set_key(False)
    _edit(repo, "A newer text")
    if config_edit:
        with (repo / ".repowise" / "config.yaml").open("a", encoding="utf-8") as config:
            config.write("wiki_style: concise\n")

    code, output, _ = _update(repo, embedder)
    assert code == 0 and output.count("Search vectors left unchanged") == 1, output
    assert "repowise config set embedder" in output
    assert _vector_files(repo) == before
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True, check=True
    ).stdout.strip()
    assert load_state(repo)["last_sync_commit"] == head
    debt = read_debt(repo / ".repowise" / DEBT_FILENAME)
    assert debt is not None and PAGE in debt.failed
    if not config_edit:
        assert "file_page:beta.py" not in debt.failed
    doctor = " ".join(CliRunner().invoke(cli, ["doctor", str(repo)]).output.split())
    assert "not embedded yet" in doctor

    set_key(True)
    assert _update(repo, embedder)[0] == 0
    assert "A newer text" in (_snippet(repo, embedder) or "")
    assert not (repo / ".repowise" / DEBT_FILENAME).exists()
    assert _update(repo, embedder)[::2] == (0, 0)


@pytest.mark.parametrize("new_commit", [False, True])
def test_another_working_model_adds_nothing_to_the_stored_vectors(
    key, monkeypatch, new_commit
) -> None:
    from repowise.cli.providers.vector_store import _KEPT_NOTICE_SHOWN

    repo, embedder, set_key = key
    before = _vector_files(repo)
    set_key(False)
    _edit(repo, "A newer text")
    assert _update(repo, embedder)[0] == 0
    _KEPT_NOTICE_SHOWN.clear()  # the next update is another process

    other = FakeEmbedder()
    other._model_name = "other"  # same width
    monkeypatch.setattr("repowise.cli.providers.build_embedder", lambda *_a, **_k: other)
    if new_commit:
        _edit(repo, "The newest text")
    code, output, requests = _update(repo, other)
    assert (code, requests) == (0, 0), output
    assert output.count("another embedding model wrote them") == 1
    assert _vector_files(repo) == before
    debt = read_debt(repo / ".repowise" / DEBT_FILENAME)
    assert debt is not None and PAGE in debt.failed

    set_key(True)
    assert _update(repo, embedder)[0] == 0
    newest = "The newest text" if new_commit else "A newer text"
    assert newest in (_snippet(repo, embedder) or "")
    assert not (repo / ".repowise" / DEBT_FILENAME).exists()


def test_a_docs_update_without_a_key_owes_the_pages_it_wrote(key) -> None:
    repo, embedder, set_key = key
    before = _vector_files(repo)
    set_key(False)
    section = "document_section:guide.md#setup"
    (repo / "guide.md").write_text(f"# Setup\n\n{'Install it, then run it. ' * 20}\n", "utf-8")
    _git(repo, "add", "guide.md")
    _edit(repo, "A newer text")
    release_update_lock(repo)
    result = CliRunner().invoke(
        cli, ["update", str(repo), "--docs", "--provider", "mock", "--no-workspace", "--yes"]
    )
    assert result.exit_code == 0, result.output
    assert _vector_files(repo) == before
    debt = read_debt(repo / ".repowise" / DEBT_FILENAME)
    assert debt is not None and {PAGE, section} <= debt.failed

    set_key(True)
    assert _update(repo, embedder)[0] == 0
    assert "A newer text" in (_snippet(repo, embedder) or "")
    store = NumpyVectorStore(repo / ".repowise" / "vectors", embedder=embedder)
    assert section in asyncio.run(store.list_page_ids())
    assert not (repo / ".repowise" / DEBT_FILENAME).exists()


def test_a_stopped_docs_update_still_owes_the_pages_it_stored(key, monkeypatch) -> None:
    from repowise.cli.commands.update_cmd import command

    repo, embedder, set_key = key
    set_key(False)
    _edit(repo, "A newer text")
    docs = ["update", str(repo), "--docs", "--provider", "mock", "--no-workspace", "--yes"]

    def stopped(*_a, **_k):
        raise KeyboardInterrupt

    with monkeypatch.context() as patched:
        patched.setattr(command, "render_stale_structure", stopped)
        release_update_lock(repo)
        assert CliRunner().invoke(cli, docs).exit_code != 0
    debt = read_debt(repo / ".repowise" / DEBT_FILENAME)
    assert debt is not None and PAGE in debt.failed

    set_key(True)
    release_update_lock(repo)
    assert CliRunner().invoke(cli, docs).exit_code == 0
    assert "A newer text" in (_snippet(repo, embedder) or "")


def test_a_decision_changed_without_a_key_is_embedded_later(key) -> None:
    from repowise.cli.commands.update_cmd.owed_vectors import embed_owed_pages, owe_ids

    repo, embedder, _set_key = key

    async def add_decision() -> str:
        async with repo_index_session(repo) as (session, repository_id):
            record = DecisionRecord(
                repository_id=repository_id, title="Use one store", decision="Keep one."
            )
            session.add(record)
            await session.commit()
            return f"decision:{record.id}"

    decision = asyncio.run(add_decision())
    store = NumpyVectorStore(repo / ".repowise" / "vectors", embedder=embedder)
    asyncio.run(store.embed_and_upsert(decision, "an earlier text", {}))
    asyncio.run(store.close())
    owe_ids(repo, [decision])
    release_update_lock(repo)
    outcome = embed_owed_pages(repo, "ollama")
    assert outcome is not None and outcome.embedded == 1
    assert not (repo / ".repowise" / DEBT_FILENAME).exists()


@pytest.mark.parametrize("model_wiki", [False, True])
def test_another_models_refresh_waits_for_its_key(key, model_wiki) -> None:
    """The index moves on; the config edit and a model wiki's pages stay owed."""
    repo, embedder, set_key = key
    docs = ("--docs", "--provider", "mock", "--yes") if model_wiki else ("--index-only",)

    def update():
        release_update_lock(repo)
        return CliRunner().invoke(cli, ["update", str(repo), *docs, "--no-workspace"])

    if model_wiki:
        _edit(repo, "A first text")
        assert update().exit_code == 0
    written = load_state(repo).get("last_docs_commit")
    set_key(False)
    _edit(repo, "A newer text")
    config = repo / ".repowise" / "config.yaml"
    text = config.read_text(encoding="utf-8")
    config.write_text(text.replace("ollama", "openai"), encoding="utf-8")
    before = _vector_files(repo)

    result = update()
    assert result.exit_code == 0, result.output
    assert ("The wiki waits for the embedding model" in result.output) is model_wiki
    assert _vector_files(repo) == before
    if model_wiki:
        assert load_state(repo)["last_docs_commit"] == written

    set_key(True)
    embedder._model_name = "another"
    result = update()
    assert result.exit_code == 0, result.output
    assert load_state(repo).get("last_docs_commit") != written or not model_wiki
    store = NumpyVectorStore(repo / ".repowise" / "vectors", embedder=embedder)
    assert asyncio.run(store.holds_current_vectors())
    assert "A newer text" in (_snippet(repo, embedder) or "")
    assert not (repo / ".repowise" / DEBT_FILENAME).exists()
