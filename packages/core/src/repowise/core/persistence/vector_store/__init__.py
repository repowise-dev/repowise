"""Vector store abstraction and implementations for repowise semantic search.

Three implementations are provided:

InMemoryVectorStore
    Pure Python, no external dependencies.  Cosine similarity search over
    an in-memory dict.  Suitable for tests and development.

NumpyVectorStore
    The local store: float32 matrices in ``.repowise/vectors``, exact cosine
    search with numpy.

PgVectorStore
    Stores embeddings in the ``wiki_pages.embedding`` pgvector column.
    Requires the ``repowise-core[pgvector]`` extra and a running PostgreSQL
    with the ``vector`` extension enabled.

All stores accept an :class:`Embedder` at construction time and handle
embedding internally — callers pass raw text, not pre-computed vectors.

Every store implements :meth:`VectorStore.embed_batch`, which embeds a whole
list of pages in a single model call. Large-repo indexing uses the batch path
to avoid one embedding round-trip per page; the single-item
:meth:`VectorStore.embed_and_upsert` path is preserved for incremental updates.
"""

from __future__ import annotations

from ._base import (
    EMBED_TEXT_MAX_CHARS,
    FILE_VOCABULARY_KEY,
    STORED_SNIPPET_CHARS,
    BatchChunkFailure,
    BatchEmbeddingError,
    VectorStore,
    cap_embed_text,
    consume_truncated_embed_count,
    cosine_similarity,
    embed_item,
    embed_text_max_chars,
    reset_truncated_embed_count,
    truncated_embed_count,
)
from .in_memory import InMemoryVectorStore
from .numpy_store import NumpyVectorStore
from .pgvector_store import PgVectorStore
from .recovery import (
    DEBT_FILENAME,
    EmbeddingDebt,
    EmbedOutcome,
    debt_of,
    debt_path,
    embed_owed,
    embed_pages,
    embed_with_recovery,
    owe_pages,
    owed_page_ids,
    read_debt,
    write_debt,
)

__all__ = [
    "DEBT_FILENAME",
    "EMBED_TEXT_MAX_CHARS",
    "FILE_VOCABULARY_KEY",
    "STORED_SNIPPET_CHARS",
    "BatchChunkFailure",
    "BatchEmbeddingError",
    "EmbedOutcome",
    "EmbeddingDebt",
    "InMemoryVectorStore",
    "NumpyVectorStore",
    "PgVectorStore",
    "VectorStore",
    "cap_embed_text",
    "consume_truncated_embed_count",
    "cosine_similarity",
    "debt_of",
    "debt_path",
    "embed_item",
    "embed_owed",
    "embed_pages",
    "embed_text_max_chars",
    "embed_with_recovery",
    "owe_pages",
    "owed_page_ids",
    "read_debt",
    "reset_truncated_embed_count",
    "truncated_embed_count",
    "write_debt",
]
