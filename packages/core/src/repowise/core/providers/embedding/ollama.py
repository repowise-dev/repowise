"""Ollama embedding support for repowise semantic search.

Uses Ollama's native ``/api/embed`` endpoint, so local embedding models do not
need to be exposed through the OpenAI-compatible API.
"""

from __future__ import annotations

import math
import os
import re
from typing import Any

import httpx

from repowise.core.providers.embedding.base import resolve_embedding_timeout
from repowise.core.redaction import redact_secrets

_DEFAULT_BASE_URL = "http://localhost:11434"
_DEFAULT_MODEL = "embeddinggemma"
_DEFAULT_TIMEOUT = 30.0
# Extra seconds per input character when no timeout is configured. A CPU-only
# Ollama measured ~0.8 ms/char on a full 16-page chunk (171.6s for ~210k chars),
# so a flat 30s dropped every such chunk. 2 ms/char leaves room for slower boxes.
_SECONDS_PER_CHAR = 0.002
_TIMEOUT_ENV_VARS = ("OLLAMA_EMBEDDING_TIMEOUT", "REPOWISE_EMBEDDING_TIMEOUT")
# Ollama's own error text when the requested width is larger than the model's.
_DIMS_TOO_LARGE = re.compile(r"dimensions (\d+) exceeds embedding length (\d+)")
_MAX_DETAIL_CHARS = 500
# Ollama's 404 body when the model was never pulled: `model "x" not found, try pulling it first`.
_MODEL_NOT_FOUND = re.compile(r"model .*not found")
_QWEN3_TAGS = {
    "latest": "8b",
    "0.6b": "0.6b",
    "0.6b-q8_0": "0.6b",
    "0.6b-fp16": "0.6b",
    "4b": "4b",
    "4b-q4_k_m": "4b",
    "4b-q8_0": "4b",
    "4b-fp16": "4b",
    "8b": "8b",
    "8b-q4_k_m": "8b",
    "8b-q8_0": "8b",
    "8b-fp16": "8b",
}


class OllamaModelMissingError(RuntimeError):
    """Ollama is up but does not have the embedding model: a setup step, not a bad input."""


def _normalize_base_url(url: str) -> str:
    return url.rstrip("/")


def _timeout_env_is_set() -> bool:
    for name in _TIMEOUT_ENV_VARS:
        raw = os.environ.get(name)
        if not raw:
            continue
        try:
            value = float(raw)
        except ValueError:
            continue
        if math.isfinite(value) and value > 0:
            return True
    return False


def _infer_dimensions(model: str) -> int:
    """Best-effort dimension hint for common Ollama embedding models."""
    name = model.lower()
    if "qwen3-embedding" in name:
        if "4b" in name:
            return 2560
        if "8b" in name:
            return 4096
        return 1024
    if "all-minilm" in name or "minilm" in name:
        return 384
    if "mxbai-embed-large" in name or "bge-m3" in name:
        return 1024
    if "nomic-embed-text" in name or "embeddinggemma" in name:
        return 768
    return 768


def known_model_dimensions(model: str) -> int | None:
    """Native width of a recognized Ollama model, without the inference fallback."""
    name, _, tag = model.lower().removeprefix("library/").partition(":")
    if name == "qwen3-embedding":
        size = _QWEN3_TAGS.get(tag or "latest")
        return _infer_dimensions(f"{name}:{size}") if size else None
    if tag in ("", "latest") and name in {
        "all-minilm",
        "bge-m3",
        "embeddinggemma",
        "mxbai-embed-large",
        "nomic-embed-text",
    }:
        return _infer_dimensions(name)
    return None


class OllamaEmbedder:
    """Ollama embedding adapter implementing the repowise Embedder protocol.

    Args:
        model: Ollama embedding model name. Defaults to ``embeddinggemma``.
        base_url: Ollama server URL. Defaults to ``http://localhost:11434``.
        dimensions: Optional output dimension hint. Also sent to Ollama as
            ``dimensions`` when provided.
        timeout: Per-request timeout in seconds. Falls back to the
            ``OLLAMA_EMBEDDING_TIMEOUT`` / ``REPOWISE_EMBEDDING_TIMEOUT`` env
            vars. With neither set, each request gets ``30.0`` seconds plus time
            for the size of the batch, so a full chunk of long pages on a
            CPU-only model is not cancelled and dropped.
    """

    def __init__(
        self,
        model: str | None = None,
        base_url: str | None = None,
        dimensions: int | None = None,
        timeout: float | None = None,
    ) -> None:
        self._model = (
            model
            or os.environ.get("OLLAMA_EMBEDDING_MODEL")
            or os.environ.get("REPOWISE_EMBEDDING_MODEL")
            or _DEFAULT_MODEL
        )
        self._base_url = _normalize_base_url(
            base_url or os.environ.get("OLLAMA_BASE_URL") or _DEFAULT_BASE_URL
        )
        env_dimensions = os.environ.get("OLLAMA_EMBEDDING_DIMS") or os.environ.get(
            "REPOWISE_EMBEDDING_DIMS"
        )
        resolved_dims: int | None = None
        if dimensions is not None:
            if dimensions <= 0:
                raise ValueError("dimensions must be a positive integer")
            resolved_dims = dimensions
        elif env_dimensions:
            try:
                parsed = int(env_dimensions)
            except (ValueError, OverflowError):
                parsed = 0
            if parsed > 0:
                resolved_dims = parsed
            # else: silently fall through to model inference, matching timeout behaviour
        self._requested_dimensions = resolved_dims
        self._dimensions = self._requested_dimensions or _infer_dimensions(self._model)
        self._timeout = resolve_embedding_timeout(
            timeout, _DEFAULT_TIMEOUT, provider_env="OLLAMA_EMBEDDING_TIMEOUT"
        )
        self._scale_timeout = timeout is None and not _timeout_env_is_set()

    @property
    def dimensions(self) -> int:
        return self._dimensions

    def _request_timeout(self, texts: list[str]) -> float:
        if not self._scale_timeout:
            return self._timeout
        return self._timeout + sum(len(text) for text in texts) * _SECONDS_PER_CHAR

    async def embed(self, texts: list[str], *, kind: str = "document") -> list[list[float]]:
        """Embed a batch of texts using Ollama's native API.

        Args:
            texts: Non-empty list of strings to embed.
            kind: Accepted for Embedder-protocol parity; unused. Ollama
                embedding models exposed here have no configured directional
                prefix, so nothing is applied.
        """
        del kind
        if not texts:
            return []

        payload: dict[str, Any] = {
            "model": self._model,
            "input": texts,
        }
        if self._requested_dimensions is not None:
            payload["dimensions"] = self._requested_dimensions

        data = await self._post_embed(payload, texts)

        raw_vectors = data.get("embeddings")
        if raw_vectors is None and "embedding" in data:
            raw_vectors = [data["embedding"]]
        if not isinstance(raw_vectors, list):
            raise ValueError("Ollama embedding response did not include embeddings.")
        if len(raw_vectors) != len(texts):
            raise ValueError(
                f"Ollama returned {len(raw_vectors)} embeddings for {len(texts)} inputs."
            )
        widths = {len(v) for v in raw_vectors}
        if widths and widths != {self._dimensions}:
            actual = min(widths - {self._dimensions})
            if self._requested_dimensions is not None:
                hint = (
                    f"Set OLLAMA_EMBEDDING_DIMS={actual} (or REPOWISE_EMBEDDING_DIMS={actual})"
                    f" to match the server's native output."
                )
            else:
                hint = (
                    f"The dimension was inferred from the model name ({self._model!r})."
                    f" Set OLLAMA_EMBEDDING_DIMS={actual} to override the inferred value."
                )
            raise ValueError(
                f"OllamaEmbedder declared {self._dimensions}-dimensional vectors but the "
                f"server returned {actual} (model={self._model!r}). "
                f"The server likely ignored the 'dimensions' parameter. {hint}"
            )

        return [_l2_normalize([float(value) for value in vector]) for vector in raw_vectors]

    async def _post_embed(self, payload: dict[str, Any], texts: list[str]) -> dict[str, Any]:
        """POST one batch to ``/api/embed``; a refusal raises with Ollama's reason."""
        async with httpx.AsyncClient(timeout=self._request_timeout(texts)) as client:
            response = await client.post(f"{self._base_url}/api/embed", json=payload)
            try:
                response.raise_for_status()
            except httpx.HTTPStatusError as exc:
                raise self._explain_refusal(exc) from exc
            return response.json()

    def _explain_refusal(self, exc: httpx.HTTPStatusError) -> Exception:
        """The error to raise for a refused embed, carrying Ollama's own reason.

        httpx's message names only the status line, while Ollama says why in
        the body's ``error`` field. A width larger than the model's is a
        configuration error, not a bad input: it becomes a ``ValueError`` that
        names the setting to change.
        """
        detail = _refusal_detail(exc.response)
        if exc.response.status_code == 404 and _MODEL_NOT_FOUND.search(detail):
            return OllamaModelMissingError(
                f"Ollama has no model {self._model!r}. Run `ollama pull {self._model}`, "
                "then re-run this command."
            )
        match = _DIMS_TOO_LARGE.search(detail)
        if match:
            native = match.group(2)
            return ValueError(
                f"Ollama refused dimensions={match.group(1)} for model {self._model!r}, "
                f"which returns {native}-dimensional vectors. Set OLLAMA_EMBEDDING_DIMS="
                f"{native} (or REPOWISE_EMBEDDING_DIMS={native}), or unset both so the "
                "width is inferred from the model."
            )
        if not detail:
            return exc
        return httpx.HTTPStatusError(
            f"Ollama answered {exc.response.status_code} to /api/embed: {detail}",
            request=exc.request,
            response=exc.response,
        )


def _refusal_detail(response: httpx.Response) -> str:
    """Ollama's reason for a refused request: its JSON ``error``, else the body text."""
    try:
        body = response.json()
    except ValueError:
        body = None
    if isinstance(body, dict) and isinstance(body.get("error"), str):
        return redact_secrets(body["error"]).strip()[:_MAX_DETAIL_CHARS]
    return redact_secrets(response.text or "").strip()[:_MAX_DETAIL_CHARS]


def _l2_normalize(vec: list[float]) -> list[float]:
    """L2-normalize a vector to unit length."""
    norm = math.sqrt(sum(x * x for x in vec))
    if norm == 0.0:
        norm = 1.0
    return [x / norm for x in vec]
