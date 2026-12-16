"""LiteLLM embedding support: one adapter for the embedding APIs LiteLLM routes.

Covers the cloud embedding services a company already runs behind its own
account, through LiteLLM's ``<provider>/<model>`` strings:

    bedrock/amazon.titan-embed-text-v2:0
    bedrock/cohere.embed-english-v3
    azure/<deployment>
    vertex_ai/text-embedding-004
    litellm_proxy/<alias>          (a self-hosted LiteLLM gateway)

Credentials are LiteLLM's own environment variables (``AWS_ACCESS_KEY_ID``,
``AWS_SECRET_ACCESS_KEY``, ``AWS_REGION_NAME``; ``AZURE_API_KEY``,
``AZURE_API_BASE``, ``AZURE_API_VERSION``; ``VERTEXAI_PROJECT``,
``VERTEXAI_LOCATION``; and so on). A ``litellm_proxy/`` model goes to
``LITELLM_API_BASE`` (or ``LITELLM_BASE_URL``) with ``LITELLM_API_KEY``, the
same variables the ``litellm`` LLM provider reads. No other route gets them,
so a gateway key never reaches a cloud API as that cloud's credential.

Installation:
    pip install "repowise[litellm]"   # Bedrock also needs: pip install boto3

Dimensions:
    A model in ``_DIMS`` needs no setting. For any other model, such as an
    Azure deployment with its own name, set REPOWISE_EMBEDDING_DIMS (sent to
    the API as ``dimensions``) or REPOWISE_EMBEDDING_DECLARED_DIMS (never
    sent, for a model that rejects the parameter), as for the OpenAI embedder.

Batching:
    The vector stores send at most ``EMBED_BATCH_MAX_ITEMS`` (16) texts per
    call, under every routed service's limit (Cohere on Bedrock takes 96,
    Vertex 250, Azure 2048). LiteLLM splits a list for Titan, which takes one
    text per request.
"""

from __future__ import annotations

import asyncio
import os
from typing import Any, ClassVar

from repowise.core.extras import require
from repowise.core.providers.embedding.base import (
    resolve_embed_prefix,
    resolve_embedding_timeout,
)
from repowise.core.providers.embedding.openai import (
    _l2_normalize,
    _parse_dimensions_env,
    _validate_dimensions,
)

# At import, so `repowise doctor` names the install line. Finds the module
# without importing it: litellm itself loads on the first embed call.
require("litellm", "The litellm embedder")

#: Statuses worth another try: timeout, conflict, rate limit, server side.
_TRANSIENT_STATUS = frozenset({408, 409, 429})

#: Attempts for a document batch. A query gets one: it falls back to text
#: search rather than wait out a backoff (see ``client_for_kind``).
_DOCUMENT_ATTEMPTS = 3

#: The route that sends a call to a LiteLLM gateway rather than to a cloud.
_GATEWAY_PREFIX = "litellm_proxy/"


def _import_litellm() -> Any:
    """Import litellm with its bundled cost map, so the import makes no network call."""
    os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
    import litellm

    litellm.suppress_debug_info = True
    return litellm


def _required_model(model: str | None) -> str:
    model = (model or os.environ.get("LITELLM_EMBEDDING_MODEL") or "").strip()
    if not model:
        raise ValueError(
            "The litellm embedder needs a model, e.g. "
            "LITELLM_EMBEDDING_MODEL=bedrock/amazon.titan-embed-text-v2:0."
        )
    return model


def _gateway_url(model: str, explicit: str | None) -> str | None:
    """The gateway URL, required for a ``litellm_proxy/`` model."""
    url = (
        explicit or os.environ.get("LITELLM_API_BASE") or os.environ.get("LITELLM_BASE_URL") or None
    )
    if model.startswith(_GATEWAY_PREFIX) and not url:
        raise ValueError(
            f"{model!r} is a LiteLLM gateway route: set LITELLM_API_BASE to the gateway's URL."
        )
    return url


def _is_transient(exc: BaseException) -> bool:
    status = getattr(exc, "status_code", None)
    if not isinstance(status, int):
        # No status: a dropped connection or a client-side timeout. Matched by
        # name so this check needs no litellm import of its own.
        return type(exc).__name__ in {"APIConnectionError", "Timeout"}
    return status in _TRANSIENT_STATUS or status >= 500


class LiteLLMEmbedder:
    """Embeddings through ``litellm.embedding``, implementing the Embedder protocol.

    Args:
        model: LiteLLM model string, e.g. ``bedrock/amazon.titan-embed-text-v2:0``.
            Required: there is no sensible default across clouds.
        api_key: The gateway's key, sent only for a ``litellm_proxy/`` model.
            Falls back to LITELLM_API_KEY. Cloud credentials come from
            LiteLLM's own env vars.
        api_base: The gateway's URL, used only for a ``litellm_proxy/`` model.
            Falls back to LITELLM_API_BASE, then LITELLM_BASE_URL.
        base_url: Alias for ``api_base``.
        dimensions: Output width, also sent as ``dimensions``. Falls back to
            REPOWISE_EMBEDDING_DIMS.
        declared_dimensions: Output width never sent to the API. Falls back
            to REPOWISE_EMBEDDING_DECLARED_DIMS.
    """

    #: Known widths, keyed by the model name after the provider prefix.
    _DIMS: ClassVar[dict[str, int]] = {
        "amazon.titan-embed-text-v2:0": 1024,
        "amazon.titan-embed-text-v1": 1536,
        "cohere.embed-english-v3": 1024,
        "cohere.embed-multilingual-v3": 1024,
        "text-embedding-3-small": 1536,
        "text-embedding-3-large": 3072,
        "text-embedding-ada-002": 1536,
        "text-embedding-004": 768,
        "text-embedding-005": 768,
        "text-multilingual-embedding-002": 768,
    }

    # Cloud embedding endpoints answer in well under a second; the query path
    # must not hang on one that does not.
    _DEFAULT_TIMEOUT: float = 10.0

    def __init__(
        self,
        model: str | None = None,
        api_key: str | None = None,
        api_base: str | None = None,
        base_url: str | None = None,
        timeout: float | None = None,
        dimensions: int | None = None,
        declared_dimensions: int | None = None,
    ) -> None:
        model = _required_model(model)
        self._model = model
        self._api_key = api_key or os.environ.get("LITELLM_API_KEY") or None
        self._api_base = _gateway_url(model, api_base or base_url)
        self._timeout = resolve_embedding_timeout(
            timeout, self._DEFAULT_TIMEOUT, provider_env="LITELLM_EMBEDDING_TIMEOUT"
        )
        self._dimensions, self._request_dimensions = self._resolve_dimensions(
            dimensions, declared_dimensions, model
        )

    @classmethod
    def _resolve_dimensions(
        cls, dimensions: int | None, declared_dimensions: int | None, model: str
    ) -> tuple[int, int | None]:
        """``(width, width_to_request)``, in the OpenAI embedder's precedence.

        ``dimensions=`` > REPOWISE_EMBEDDING_DIMS (both requested from the
        API) > ``declared_dimensions=`` > REPOWISE_EMBEDDING_DECLARED_DIMS >
        ``_DIMS``. An unknown model with none of them raises: a guessed width
        would size the store wrong and fail every write.
        """
        if dimensions is None and (env := os.environ.get("REPOWISE_EMBEDDING_DIMS")):
            dimensions = _parse_dimensions_env(env)
        if dimensions is not None:
            width = _validate_dimensions(dimensions)
            return width, width
        if declared_dimensions is None and (
            env := os.environ.get("REPOWISE_EMBEDDING_DECLARED_DIMS")
        ):
            declared_dimensions = _parse_dimensions_env(env)
        if declared_dimensions is not None:
            return _validate_dimensions(declared_dimensions), None
        known = cls._DIMS.get(model.rsplit("/", 1)[-1])
        if known is None:
            raise ValueError(
                f"Unknown width for litellm model {model!r}. Set REPOWISE_EMBEDDING_DIMS "
                "to the model's output width (or REPOWISE_EMBEDDING_DECLARED_DIMS if it "
                "rejects a 'dimensions' parameter)."
            )
        return known, None

    @property
    def dimensions(self) -> int:
        return self._dimensions

    async def embed(self, texts: list[str], *, kind: str = "document") -> list[list[float]]:
        """Embed *texts*, retrying a transient failure for a document batch.

        Runs the synchronous ``litellm.embedding`` in a thread, like the other
        SDK-backed embedders.
        """
        if not texts:
            return []
        prefix = resolve_embed_prefix(kind)
        if prefix:
            texts = [f"{prefix}{t}" for t in texts]
        call_kwargs: dict[str, Any] = {
            "model": self._model,
            "input": texts,
            "timeout": self._timeout,
        }
        if self._request_dimensions is not None:
            call_kwargs["dimensions"] = self._request_dimensions
        if "cohere" in self._model.lower():
            # Cohere v3 embeds a query and a document differently.
            call_kwargs["input_type"] = "search_query" if kind == "query" else "search_document"
        call_kwargs.update(self._route_kwargs())
        gateway = self._model.startswith(_GATEWAY_PREFIX)
        # Ceiling: on the gateway route LiteLLM reads max_retries=0 as unset and
        # the OpenAI SDK retries twice, queries included, so no retries of ours
        # are stacked on top. Owning that route's client is the upgrade path.
        attempts = 1 if kind == "query" or gateway else _DOCUMENT_ATTEMPTS
        return await asyncio.to_thread(self._embed_sync, call_kwargs, attempts)

    def _route_kwargs(self) -> dict[str, Any]:
        """The gateway's URL and key for a gateway model, else SDK retries off."""
        if not self._model.startswith(_GATEWAY_PREFIX):
            return {"max_retries": 0}
        kwargs: dict[str, Any] = {"api_base": self._api_base}
        if self._api_key:
            kwargs["api_key"] = self._api_key
        return kwargs

    def _embed_sync(self, call_kwargs: dict[str, Any], attempts: int) -> list[list[float]]:
        from tenacity import (
            Retrying,
            retry_if_exception,
            stop_after_attempt,
            wait_exponential,
        )

        litellm = _import_litellm()
        retrying = Retrying(
            stop=stop_after_attempt(attempts),
            wait=wait_exponential(multiplier=0.5, max=8),
            retry=retry_if_exception(_is_transient),
            reraise=True,
        )
        response = retrying(litellm.embedding, **call_kwargs)
        return self._vectors(response, expected=len(call_kwargs["input"]))

    def _vectors(self, response: Any, *, expected: int) -> list[list[float]]:
        data = sorted(response.data, key=lambda item: _field(item, "index") or 0)
        vectors = [list(_field(item, "embedding")) for item in data]
        if len(vectors) != expected:
            raise ValueError(
                f"LiteLLMEmbedder expected {expected} embeddings but got {len(vectors)} "
                f"(model={self._model!r})."
            )
        widths = {len(v) for v in vectors}
        if widths and widths != {self._dimensions}:
            actual = min(widths - {self._dimensions})
            raise ValueError(
                f"LiteLLMEmbedder declared {self._dimensions}-dimensional vectors but "
                f"{self._model!r} returned {actual}. Set REPOWISE_EMBEDDING_DIMS={actual}, "
                f"or REPOWISE_EMBEDDING_DECLARED_DIMS={actual} for a model that rejects "
                "a 'dimensions' parameter."
            )
        return [_l2_normalize(v) for v in vectors]


def _field(item: Any, name: str) -> Any:
    """*name* from a response item, which LiteLLM returns as a dict or an object."""
    return item.get(name) if isinstance(item, dict) else getattr(item, name, None)
