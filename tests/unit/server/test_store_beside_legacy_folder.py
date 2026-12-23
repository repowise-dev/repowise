"""A keyed MCP server and ``serve`` read ``.repowise/vectors`` beside an old LanceDB folder.

The ``lancedb`` directory repowise before 0.63 wrote is never read: once the
new store exists, both read paths answer from it.

Run in a fresh interpreter, as a server process starts.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

_SCRIPT = r"""
import asyncio, sys
from pathlib import Path

from repowise.core.persistence.vector_store import NumpyVectorStore
from repowise.core.persistence.vector_store.numpy_store import vectors_dir
from repowise.core.providers.embedding.base import MockEmbedder

repo = Path(sys.argv[1])
# Replaced: the old table is still on disk, and the new store is written.
(repo / ".repowise" / "lancedb" / "wiki_pages.lance").mkdir(parents=True)


async def main():
    writer = NumpyVectorStore(vectors_dir(repo), embedder=MockEmbedder(), refuse_legacy=False)
    await writer.embed_and_upsert("p1", "alpha", {"title": "P1"})

    from repowise.server.mcp_server import _server, _state

    _server._configured_embedder_name = lambda: "openai"
    _server._query_embedder = MockEmbedder
    await _server._load_vector_stores(str(repo))
    mcp_hits = await _state._vector_store.search("alpha", limit=1)

    from repowise.server.search_helpers import _build_repo_vector_store

    serve_store = _build_repo_vector_store(repo, MockEmbedder(), create=False)
    serve_hits = await serve_store.search("alpha", limit=1)

    print(type(_state._vector_store).__name__, mcp_hits[0].page_id, serve_hits[0].page_id)


asyncio.run(main())
"""


def test_a_store_beside_an_old_lancedb_folder_is_read(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    env = dict(os.environ)
    env["OPENAI_API_KEY"] = "sk-test"
    env["HOME"] = env["USERPROFILE"] = str(tmp_path)
    out = subprocess.run(
        [sys.executable, "-c", _SCRIPT, str(repo)],
        capture_output=True,
        text=True,
        cwd=repo,
        env=env,
        timeout=180,
    )
    assert out.returncode == 0, out.stderr[-3000:]
    lines = out.stdout.strip().splitlines()
    assert lines[-1] == "NumpyVectorStore p1 p1", out.stderr[-3000:]
