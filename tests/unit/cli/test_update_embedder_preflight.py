"""``repowise update`` refuses a vector refresh it cannot make before doing any work.

The refusal used to fire in the decision pass, after the index rebuild and
analysis: a keyless run over an index a real embedder built worked for
minutes and then failed on a fact it had at the start (F-L3-7).
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import click
import pytest

from repowise.cli.commands.update_cmd import command
from repowise.cli.commands.update_cmd.incremental import (
    _refuse_unsafe_vector_refresh,
    _replace_changed_model,
    _vector_refresh_required,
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


def test_a_mock_run_over_a_real_store_stops_with_the_fix(tmp_path):
    _real_store(tmp_path)

    with pytest.raises(click.ClickException) as raised:
        _refuse_unsafe_vector_refresh(_run(tmp_path), can_prompt=False)

    message = raised.value.message
    assert "repowise config set embedder <name>" in message
    assert "cannot safely refresh the existing vector index" in message
    assert "16-wide" in message
    assert raised.value.reason == "embedder_cannot_refresh"


@pytest.mark.parametrize(
    "run_kwargs",
    [
        # Nothing in the config asks for a vector refresh.
        {"traversal": False, "generation": False},
        # Index-only over a model wiki writes no vectors.
        {"index_only": True, "state": {"docs_mode": "llm"}},
        # Index-only with --defer-docs renders nothing.
        {"index_only": True, "defer_docs": True, "state": {"docs_mode": "deterministic"}},
    ],
)
def test_no_refusal_when_the_run_writes_no_vectors(tmp_path, run_kwargs):
    _real_store(tmp_path)
    _refuse_unsafe_vector_refresh(_run(tmp_path, **run_kwargs), can_prompt=False)


def test_no_refusal_without_stored_vectors(tmp_path):
    _refuse_unsafe_vector_refresh(_run(tmp_path), can_prompt=False)


def test_no_refusal_over_a_mock_width_store(tmp_path):
    from repowise.core.providers.embedding.base import MockEmbedder

    _real_store(tmp_path, width=MockEmbedder.dimensions)
    _refuse_unsafe_vector_refresh(_run(tmp_path), can_prompt=False)


def _keyless_openai(tmp_path, monkeypatch):
    import repowise.cli.providers as providers
    from repowise.core.providers.embedding.base import KeylessEmbedder

    _real_store(tmp_path)
    monkeypatch.delenv("REPOWISE_EMBEDDER", raising=False)
    monkeypatch.setattr(providers, "build_embedder", lambda *_a, **_k: KeylessEmbedder())
    run = _run(tmp_path)
    run.cfg = {"embedder": "openai"}
    return run


def test_a_missing_key_is_refused_when_nothing_can_ask_for_it(tmp_path, monkeypatch):
    run = _keyless_openai(tmp_path, monkeypatch)

    with pytest.raises(click.ClickException, match="Set the API key"):
        _refuse_unsafe_vector_refresh(run, can_prompt=False)


def test_a_run_that_can_ask_for_the_key_is_left_to_the_late_check(tmp_path, monkeypatch):
    # The docs pass may prompt for the provider key, which the embedder then finds.
    _refuse_unsafe_vector_refresh(_keyless_openai(tmp_path, monkeypatch), can_prompt=True)


def test_a_mock_pin_is_refused_even_when_a_prompt_could_follow(tmp_path, monkeypatch):
    _real_store(tmp_path)
    monkeypatch.delenv("REPOWISE_EMBEDDER", raising=False)

    with pytest.raises(click.ClickException, match="cannot safely refresh"):
        _refuse_unsafe_vector_refresh(_run(tmp_path), can_prompt=True)


def test_no_refusal_for_a_real_embedder(tmp_path, monkeypatch):
    import repowise.cli.providers as providers

    _real_store(tmp_path)
    monkeypatch.setattr(providers, "build_embedder", lambda *_a, **_k: object())
    _refuse_unsafe_vector_refresh(_run(tmp_path), can_prompt=False)


def test_required_matches_the_two_vector_store_builds(tmp_path):
    # Docs path: any traversal or generation change.
    assert _vector_refresh_required(_run(tmp_path, rebuild=False))
    # Index-only: only a config rebuild of a template wiki.
    template = {"docs_mode": "deterministic"}
    assert _vector_refresh_required(_run(tmp_path, index_only=True, state=template))
    assert not _vector_refresh_required(
        _run(tmp_path, index_only=True, rebuild=False, state=template)
    )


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


def _stub_update_steps(monkeypatch):
    for name in ("_prepare_locked_run", "_stage", "_detect_changes", "sweep_orphan_temps"):
        monkeypatch.setattr(command, name, lambda *_a, **_k: None)
    monkeypatch.setattr(command, "_acquire_update_lock", lambda _run: None)
    monkeypatch.setattr(command, "_nothing_to_do", lambda _run: False)
    monkeypatch.setattr(command, "_config_change_only", lambda _run: False)


def test_a_dry_run_is_not_refused(tmp_path, monkeypatch):
    _real_store(tmp_path)
    run = _run(tmp_path)
    run.file_diffs = []
    _stub_update_steps(monkeypatch)

    class _Reached(Exception):
        pass

    def _rebuild(*_a, **_k):
        raise _Reached

    monkeypatch.setattr(command, "render_changed_files", lambda *_a, **_k: None)
    monkeypatch.setattr(command, "_rebuild_index", _rebuild)

    with pytest.raises(_Reached):
        command._update_changed_files(SimpleNamespace(dry_run=True, verbose=False), run)


def test_update_stops_before_rebuilding_the_index(tmp_path, monkeypatch):
    _real_store(tmp_path)
    run = _run(tmp_path)
    run.file_diffs = []
    _stub_update_steps(monkeypatch)

    def _no_work(*_a, **_k):
        raise AssertionError("the index rebuild ran before the embedder check")

    monkeypatch.setattr(command, "render_changed_files", _no_work)
    monkeypatch.setattr(command, "_rebuild_index", _no_work)
    opts = SimpleNamespace(dry_run=False, verbose=False, since=None)

    with pytest.raises(click.ClickException, match="cannot safely refresh"):
        command._update_changed_files(opts, run)
