"""A keyed MCP server and ``serve`` on a converted repo never load lancedb or pyarrow.

lancedb stays installed only so the one-time conversion can read an old
store. Once ``.repowise/vectors`` exists (the old ``lancedb`` directory still
beside it), nothing on the read path may import it.

Run in a fresh interpreter: the test process has usually imported both already.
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
# Converted: the old table is still on disk, and the new store is written.
(repo / ".repowise" / "lancedb" / "wiki_pages.lance").mkdir(parents=True)


async def main():
    writer = NumpyVectorStore(vectors_dir(repo), embedder=MockEmbedder(), convert_legacy=False)
    await writer.embed_and_upsert("p1", "alpha", {"title": "P1"})

    from repowise.server.mcp_server import _server, _state

    _server._configured_embedder_name = lambda: "openai"
    _server._query_embedder = MockEmbedder
    _state._converter_import_ready = asyncio.Event()
    await _server._warm_store_converter([str(repo)])
    await _server._load_vector_stores(str(repo))
    mcp_hits = await _state._vector_store.search("alpha", limit=1)

    from repowise.server.search_helpers import _build_repo_vector_store

    serve_store = _build_repo_vector_store(repo, MockEmbedder(), create=False)
    serve_hits = await serve_store.search("alpha", limit=1)

    print(type(_state._vector_store).__name__, mcp_hits[0].page_id, serve_hits[0].page_id)
    print(sorted(m for m in ("lancedb", "pyarrow") if m in sys.modules))


asyncio.run(main())
"""


def test_reading_a_converted_store_never_imports_lancedb(tmp_path: Path) -> None:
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
    assert lines[-2] == "NumpyVectorStore p1 p1"
    assert lines[-1] == "[]", out.stderr[-3000:]
