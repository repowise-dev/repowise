"""The litellm embedder: widths, the call it makes, retries, and its wiring."""

from __future__ import annotations

import asyncio
import math
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("litellm")

from repowise.core.providers.embedding import litellm as lite
from repowise.core.providers.embedding import resolve
from repowise.core.providers.embedding.litellm import LiteLLMEmbedder

_VARS = (
    "LITELLM_EMBEDDING_MODEL",
    "LITELLM_API_KEY",
    "LITELLM_API_BASE",
    "LITELLM_BASE_URL",
    "REPOWISE_EMBEDDER",
    "REPOWISE_EMBEDDING_MODEL",
    "REPOWISE_EMBEDDING_DIMS",
    "REPOWISE_EMBEDDING_DECLARED_DIMS",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "OPENAI_API_KEY",
    "OPENROUTER_API_KEY",
    "OLLAMA_EMBEDDING_MODEL",
    "EDENAI_API_KEY",
)


@pytest.fixture(autouse=True)
def _clean(monkeypatch, tmp_path):
    for var in _VARS:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "home"))


class _Calls:
    """Stands in for ``litellm.embedding``: records calls, replays outcomes."""

    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.kwargs: list[dict] = []

    def __call__(self, **kwargs):
        self.kwargs.append(kwargs)
        outcome = self.outcomes.pop(0) if self.outcomes else None
        if isinstance(outcome, BaseException):
            raise outcome
        width = outcome or 1024
        data = [
            {"index": i, "embedding": [float(i)] + [1.0] * (width - 1)}
            for i in range(len(kwargs["input"]))
        ]
        return SimpleNamespace(data=list(reversed(data)))


@pytest.fixture
def calls(monkeypatch):
    import litellm

    recorder = _Calls()
    monkeypatch.setattr(litellm, "embedding", recorder)
    return recorder


class _ApiError(Exception):
    def __init__(self, status_code: int) -> None:
        super().__init__(f"status {status_code}")
        self.status_code = status_code


# -- widths ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("model", "width"),
    [
        ("bedrock/amazon.titan-embed-text-v2:0", 1024),
        ("bedrock/cohere.embed-english-v3", 1024),
        ("vertex_ai/text-embedding-004", 768),
        ("azure/text-embedding-3-large", 3072),
    ],
)
def test_known_models_need_no_width(model, width):
    assert LiteLLMEmbedder(model=model).dimensions == width


def test_unknown_deployment_asks_for_a_width(monkeypatch):
    with pytest.raises(ValueError, match="REPOWISE_EMBEDDING_DIMS"):
        LiteLLMEmbedder(model="azure/our-embeddings")
    monkeypatch.setenv("REPOWISE_EMBEDDING_DIMS", "512")
    assert LiteLLMEmbedder(model="azure/our-embeddings").dimensions == 512


def test_a_model_is_required(monkeypatch):
    with pytest.raises(ValueError, match="LITELLM_EMBEDDING_MODEL"):
        LiteLLMEmbedder()
    monkeypatch.setenv("LITELLM_EMBEDDING_MODEL", "vertex_ai/text-embedding-004")
    assert LiteLLMEmbedder().dimensions == 768


# -- the call --------------------------------------------------------------


def test_embed_sends_the_model_and_returns_unit_vectors_in_input_order(calls):
    embedder = LiteLLMEmbedder(model="bedrock/amazon.titan-embed-text-v2:0")
    vectors = asyncio.run(embedder.embed(["a", "b"]))

    sent = calls.kwargs[0]
    assert sent["model"] == "bedrock/amazon.titan-embed-text-v2:0"
    assert sent["input"] == ["a", "b"]
    assert sent["max_retries"] == 0  # the retries are ours, not the SDK's
    assert not {"dimensions", "api_key", "api_base", "input_type"} & set(sent)
    # The fake returns rows in reverse with the first component marking the
    # input index, so order is only right if the rows are sorted by index.
    assert [v[0] > 0 for v in vectors] == [False, True]
    assert all(math.isclose(sum(x * x for x in v), 1.0) for v in vectors)


def test_cohere_gets_the_input_type_for_each_side(calls):
    embedder = LiteLLMEmbedder(model="bedrock/cohere.embed-english-v3")
    asyncio.run(embedder.embed(["a"]))
    asyncio.run(embedder.embed(["a"], kind="query"))
    assert [c["input_type"] for c in calls.kwargs] == ["search_document", "search_query"]


def test_dims_setting_is_requested_and_declared_dims_is_not(calls, monkeypatch):
    monkeypatch.setenv("REPOWISE_EMBEDDING_DIMS", "256")
    calls.outcomes = [256]
    asyncio.run(LiteLLMEmbedder(model="bedrock/amazon.titan-embed-text-v2:0").embed(["a"]))
    assert calls.kwargs[-1]["dimensions"] == 256

    monkeypatch.delenv("REPOWISE_EMBEDDING_DIMS")
    monkeypatch.setenv("REPOWISE_EMBEDDING_DECLARED_DIMS", "384")
    calls.outcomes = [384]
    asyncio.run(LiteLLMEmbedder(model="azure/our-embeddings").embed(["a"]))
    assert "dimensions" not in calls.kwargs[-1]


def test_a_width_mismatch_names_the_setting(calls):
    calls.outcomes = [512]
    embedder = LiteLLMEmbedder(model="bedrock/amazon.titan-embed-text-v2:0")
    with pytest.raises(ValueError, match="REPOWISE_EMBEDDING_DIMS=512"):
        asyncio.run(embedder.embed(["a"]))


def test_gateway_url_and_key_go_only_to_a_gateway_model(calls, monkeypatch):
    monkeypatch.setenv("LITELLM_API_BASE", "https://llm-gateway.internal")
    monkeypatch.setenv("LITELLM_API_KEY", "sk-gateway")
    asyncio.run(LiteLLMEmbedder(model="bedrock/cohere.embed-english-v3").embed(["a"]))
    assert not {"api_key", "api_base"} & set(calls.kwargs[-1])

    gateway = LiteLLMEmbedder(model="litellm_proxy/embeddings", declared_dimensions=1024)
    asyncio.run(gateway.embed(["a"]))
    assert calls.kwargs[-1]["api_base"] == "https://llm-gateway.internal"
    assert calls.kwargs[-1]["api_key"] == "sk-gateway"
    assert "max_retries" not in calls.kwargs[-1]


def test_a_gateway_model_needs_the_gateway_url():
    with pytest.raises(ValueError, match="LITELLM_API_BASE"):
        LiteLLMEmbedder(model="litellm_proxy/embeddings", declared_dimensions=1024)


def test_litellm_mock_response_runs_through_the_real_call():
    """No monkeypatch: litellm's own mock path, so the real call shape is accepted."""
    embedder = LiteLLMEmbedder(model="vertex_ai/text-embedding-004")
    kwargs = {"model": embedder._model, "input": ["a"], "mock_response": [0.5] * 768}
    vectors = embedder._embed_sync(kwargs, attempts=1)
    assert len(vectors) == 1 and len(vectors[0]) == 768


def test_importing_sets_the_local_cost_map(monkeypatch):
    monkeypatch.delenv("LITELLM_LOCAL_MODEL_COST_MAP", raising=False)
    lite._import_litellm()
    assert os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] == "True"


# -- retries ---------------------------------------------------------------


def test_a_document_batch_retries_a_rate_limit(calls):
    calls.outcomes = [_ApiError(429)]
    embedder = LiteLLMEmbedder(model="bedrock/amazon.titan-embed-text-v2:0")
    assert len(asyncio.run(embedder.embed(["a"]))) == 1
    assert len(calls.kwargs) == 2


def test_a_gateway_batch_is_left_to_the_sdk_retries(calls, monkeypatch):
    monkeypatch.setenv("LITELLM_API_BASE", "https://llm-gateway.internal")
    calls.outcomes = [_ApiError(429)]
    gateway = LiteLLMEmbedder(model="litellm_proxy/embeddings", declared_dimensions=1024)
    with pytest.raises(_ApiError):
        asyncio.run(gateway.embed(["a"]))
    assert len(calls.kwargs) == 1


def test_a_query_and_a_bad_request_are_not_retried(calls):
    embedder = LiteLLMEmbedder(model="bedrock/amazon.titan-embed-text-v2:0")
    calls.outcomes = [_ApiError(429)]
    with pytest.raises(_ApiError):
        asyncio.run(embedder.embed(["a"], kind="query"))
    calls.outcomes = [_ApiError(400)]
    with pytest.raises(_ApiError):
        asyncio.run(embedder.embed(["a"]))
    assert len(calls.kwargs) == 2


# -- wiring ----------------------------------------------------------------


def test_registry_builds_it():
    from repowise.core.providers.embedding import get_embedder, list_embedders

    assert "litellm" in list_embedders()
    embedder = get_embedder("litellm", model="bedrock/amazon.titan-embed-text-v2:0")
    assert isinstance(embedder, LiteLLMEmbedder)


def test_the_embedding_model_variable_selects_it(monkeypatch):
    monkeypatch.setenv("LITELLM_EMBEDDING_MODEL", "azure/text-embedding-3-small")
    assert resolve.resolve_embedder_name() == ("litellm", "autodetect")
    assert resolve.embedder_reason("litellm", "autodetect") == "LITELLM_EMBEDDING_MODEL is set"
    # Its key is optional, so it is not one the resolver demands.
    assert "litellm" not in resolve.EMBEDDER_KEY_ENVS


def test_kwargs_come_from_the_repo_env(tmp_path):
    rw = tmp_path / "repo" / ".repowise"
    rw.mkdir(parents=True)
    (rw / ".env").write_text(
        "LITELLM_EMBEDDING_MODEL=azure/our-embeddings\n"
        "REPOWISE_EMBEDDING_DIMS=1536\n"
        "LITELLM_API_BASE=https://llm-gateway.internal\n"
        "LITELLM_API_KEY=sk-gateway\n",
        encoding="utf-8",
    )
    kwargs = resolve.embedder_kwargs("litellm", rw.parent)
    assert kwargs == {
        "model": "azure/our-embeddings",
        "dimensions": 1536,
        "api_base": "https://llm-gateway.internal",
        "api_key": "sk-gateway",
    }
    assert LiteLLMEmbedder(**kwargs).dimensions == 1536
