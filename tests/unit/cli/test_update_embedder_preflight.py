"""What ``repowise update`` does with stored vectors the run's embedder cannot refresh."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from repowise.cli.commands.update_cmd.incremental import (
    _replace_changed_model,
    _vector_refresh_required,
    _waits_for_another_model,
)


def _real_store(repo, width: int = 16) -> None:
    from repowise.core.persistence.vector_store import NumpyVectorStore

    store = NumpyVectorStore(repo / ".repowise" / "vectors", embedder=object())
    asyncio.run(store.upsert_vectors([("page", [1.0] * width, {"title": "Page"})]))


def _run(repo, *, traversal=False, generation=True, rebuild=True, index_only=False, **kw):
    config = SimpleNamespace(
        traversal_changed=traversal,
        generation_changed=generation,
        rebuild_required=rebuild,
        health_changed=False,
    )
    return SimpleNamespace(
        repo_path=repo,
        cfg={"embedder": "mock"},
        config=config,
        index_only=index_only,
        defer_docs=kw.get("defer_docs", False),
        state=kw.get("state", {}),
        emitter=None,
    )


def test_required_matches_the_two_vector_store_builds(tmp_path):
    # Docs path: any traversal or generation change.
    assert _vector_refresh_required(_run(tmp_path, rebuild=False))
    # Index-only: only a config rebuild of a template wiki.
    template = {"docs_mode": "deterministic"}
    assert _vector_refresh_required(_run(tmp_path, index_only=True, state=template))
    assert not _vector_refresh_required(
        _run(tmp_path, index_only=True, rebuild=False, state=template)
    )


def _openai_store(repo, model: str) -> None:
    from repowise.core.persistence.vector_store import NumpyVectorStore

    class OpenAIEmbedder:
        dimensions = 16
        _model_name = model

    store = NumpyVectorStore(repo / ".repowise" / "vectors", embedder=OpenAIEmbedder())
    asyncio.run(store.upsert_vectors([("page", [1.0] * 16, {"title": "Page"})]))


@pytest.mark.parametrize(
    ("built_with", "configured", "run_kwargs", "waits"),
    [
        # The key is gone, the model is the same: its changed pages are owed.
        ("text-embedding-3-small", "openai", {}, False),
        # A refresh for another model has to embed every page.
        ("some-other-model", "openai", {}, True),
        ("some-other-model", "openai", {"generation": False}, False),
        ("some-other-model", "openai", {"index_only": True, "state": {"docs_mode": "llm"}}, False),
        # Mock by choice asks for no other vectors.
        ("some-other-model", "mock", {}, False),
    ],
)
def test_only_another_models_refresh_waits(
    tmp_path, monkeypatch, built_with, configured, run_kwargs, waits
):
    monkeypatch.delenv("REPOWISE_EMBEDDER", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    _openai_store(tmp_path, built_with)
    run = _run(tmp_path, **run_kwargs)
    run.cfg = {"embedder": configured}

    assert _waits_for_another_model(run) is waits


def test_an_unconfirmed_address_leaves_the_model_the_same(tmp_path, monkeypatch):
    """It is asked about later in the run, so comparing the models must not refuse it."""
    monkeypatch.delenv("REPOWISE_EMBEDDER", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "unused")
    _openai_store(tmp_path, "text-embedding-3-small")
    (tmp_path / ".repowise" / "config.yaml").write_text(
        "embedder: openai\nopenai:\n  base_url: https://gateway.example.invalid/v1\n",
        encoding="utf-8",
    )
    run = _run(tmp_path)
    run.cfg = {"embedder": "openai"}

    assert _waits_for_another_model(run) is False


@pytest.mark.parametrize(("index_only", "waits"), [(True, True), (False, False)])
def test_a_mock_pin_waits_only_where_the_run_obeys_it(tmp_path, monkeypatch, index_only, waits):
    """A docs run embeds with the config's embedder; an index-only run lets the variable win."""
    monkeypatch.setenv("REPOWISE_EMBEDDER", "mock")
    monkeypatch.setenv("OPENAI_API_KEY", "unused")
    _openai_store(tmp_path, "some-other-model")
    run = _run(tmp_path, index_only=index_only, state={"docs_mode": "deterministic"})
    run.cfg = {"embedder": "openai"}

    assert _waits_for_another_model(run) is waits


def test_nothing_waits_without_a_real_embedders_vectors(tmp_path):
    from repowise.core.providers.embedding.base import MockEmbedder

    run = _run(tmp_path)
    run.cfg = {"embedder": "openai"}
    assert not _waits_for_another_model(run)
    _real_store(tmp_path, width=MockEmbedder.dimensions)
    assert not _waits_for_another_model(run)


@pytest.mark.parametrize(("generation", "models"), [(True, "new"), (False, "mixed")])
def test_a_model_of_the_same_width_replaces_the_store_only_in_a_full_refresh(
    tmp_path, monkeypatch, generation, models
):
    said: list[str] = []
    monkeypatch.setattr("repowise.cli.helpers.warn", said.append)
    from repowise.core.persistence.vector_store import NumpyVectorStore
    from repowise.core.persistence.vector_store.numpy_store import read_vector_manifest

    def store(model):
        embedder = SimpleNamespace(dimensions=2, _model_name=model)
        return NumpyVectorStore(tmp_path / "vectors", embedder=embedder)

    asyncio.run(store("old").upsert_vectors([("decision:a", [1.0, 0.0], {"title": "A"})]))
    changed = store("new")
    run = _run(tmp_path, traversal=True, generation=generation)
    _replace_changed_model(run, changed)
    asyncio.run(changed.upsert_vectors([("b", [0.0, 1.0], {"title": "B"})]))

    recorded = read_vector_manifest(tmp_path / "vectors")["embedder"]
    assert models in recorded
    kept = {"b"} if generation else {"decision:a", "b"}
    assert asyncio.run(changed.list_page_ids()) == kept
    # Only the changed decisions are embedded by an update.
    assert ["repowise reindex" in message for message in said] == [True] * generation


def test_a_store_that_names_no_model_is_not_replaced(tmp_path):
    from repowise.core.persistence.vector_store import NumpyVectorStore

    unnamed = NumpyVectorStore(tmp_path / "vectors", embedder=object())
    asyncio.run(unnamed.upsert_vectors([("a", [1.0, 0.0], {"title": "A"})]))
    embedder = SimpleNamespace(dimensions=2, _model_name="new")
    store = NumpyVectorStore(tmp_path / "vectors", embedder=embedder)
    run = _run(tmp_path)
    _replace_changed_model(run, store)
    asyncio.run(store.upsert_vectors([("b", [0.0, 1.0], {"title": "B"})]))

    assert asyncio.run(store.list_page_ids()) == {"a", "b"}
