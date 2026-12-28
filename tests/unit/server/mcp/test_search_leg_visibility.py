"""The legs search_codebase ran without must be visible in _meta.retrieval_degraded.

Covers the two legs that could end silently: a missing vector store (the
semantic leg never ran at all) and a failed curated entry-point lookup (the
rows are gone, but nothing said why). get_answer reports both cases already,
so search_codebase should name them the same way. A keyless index is
configuration, not breakage, and stays unreported.
"""

from __future__ import annotations

import pytest


@pytest.mark.asyncio
async def test_a_missing_vector_store_is_reported(setup_mcp):
    import repowise.server.mcp_server as mcp_mod
    from repowise.server.mcp_server import search_codebase

    mcp_mod._vector_store = None
    result = await search_codebase("AuthService login")
    assert result["_meta"].get("retrieval_degraded") == ["vector"]


@pytest.mark.asyncio
async def test_a_failed_entry_point_lookup_is_reported(setup_mcp, monkeypatch):
    from repowise.server.mcp_server import search_codebase
    from repowise.server.mcp_server.tool_overview import pages

    async def boom(*args):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(pages, "_resolve_entry_point_ids", boom)
    result = await search_codebase("main entry point")
    assert "entry_points" in result["_meta"]["retrieval_degraded"]


@pytest.mark.asyncio
async def test_a_keyless_index_stays_clean(setup_mcp):
    import repowise.server.mcp_server as mcp_mod
    from repowise.core.persistence.vector_store import InMemoryVectorStore
    from repowise.core.providers.embedding.base import KeylessEmbedder
    from repowise.server.mcp_server import search_codebase

    mcp_mod._vector_store = InMemoryVectorStore(embedder=KeylessEmbedder())
    result = await search_codebase("AuthService login")
    assert "retrieval_degraded" not in result["_meta"]
