"""A semantic index on disk that cannot be opened must not pass for healthy.

A store that would not open (a partial install once, now an unreadable
manifest or a LanceDB store that cannot be converted) used to be caught and
served as an empty in-memory store while every response still said
``embedder_degraded: false``. Only an index that exists and fails counts: no
index at all is a keyless repo, not a failure.
"""

from __future__ import annotations

import asyncio
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from repowise.core.persistence.vector_store import InMemoryVectorStore, NumpyVectorStore
from repowise.core.persistence.vector_store.numpy_store import VectorStoreUnreadableError
from repowise.core.providers.embedding.base import MockEmbedder
from repowise.server.mcp_server import _server, _state
from repowise.server.mcp_server._meta import build_meta


@pytest.fixture(autouse=True)
def fresh_store_errors(monkeypatch):
    monkeypatch.setattr(_state, "_vector_store_errors", {}, raising=False)


@pytest.fixture
def healthy_openai(monkeypatch):
    monkeypatch.setattr(
        _state,
        "_embedder_status",
        {"active": "openai", "requested": "openai", "degraded": False},
        raising=False,
    )
    monkeypatch.setattr(_state, "_vector_store", None, raising=False)
    monkeypatch.setattr(_state, "_decision_store", None, raising=False)
    monkeypatch.setattr(_state, "_vector_store_ready", None, raising=False)
    monkeypatch.setattr(_server, "_query_embedder", MockEmbedder)


def _index_on_disk(repo: Path) -> None:
    """A store manifest, which is what makes an index count as present."""
    store = repo / ".repowise" / "vectors"
    store.mkdir(parents=True, exist_ok=True)
    (store / "manifest.json").write_text("{}", encoding="utf-8")


def _legacy_only(repo: Path) -> None:
    """A LanceDB table from an earlier version and no converted store yet."""
    (repo / ".repowise" / "lancedb" / "wiki_pages.lance").mkdir(parents=True)


@pytest.fixture
def broken_store(monkeypatch):
    async def _boom(self):
        raise VectorStoreUnreadableError("manifest.json is not valid JSON")

    monkeypatch.setattr(NumpyVectorStore, "open", _boom)


def test_an_unopenable_index_marks_the_embedder_degraded(
    tmp_path, healthy_openai, broken_store
):
    _index_on_disk(tmp_path)

    asyncio.run(_server._load_vector_stores(str(tmp_path)))

    assert isinstance(_state._vector_store, InMemoryVectorStore)
    meta = build_meta(timing_ms=1.0)
    assert meta["embedder_degraded"] is True
    assert meta["semantic_search"] is False
    assert "not valid JSON" in meta["embedder_warning"]
    assert "repowise reindex" in meta["embedder_warning"]


def test_the_mark_survives_resolving_the_embedder_again(
    tmp_path, healthy_openai, broken_store, monkeypatch
):
    """The workspace registry resolves the embedder on every repo (re)load,
    which rewrites ``_embedder_status``. The store failure must outlive that."""
    _index_on_disk(tmp_path)
    asyncio.run(_server._load_vector_stores(str(tmp_path)))

    monkeypatch.setattr(_server, "_configured_embedder_name", lambda: "mock")
    _server._resolve_embedder()

    meta = build_meta(timing_ms=1.0)
    assert meta["embedder_degraded"] is True
    assert "not valid JSON" in meta["embedder_warning"]


def test_an_unconvertible_lancedb_store_marks_the_embedder_degraded(
    tmp_path, healthy_openai, broken_store
):
    _legacy_only(tmp_path)

    asyncio.run(_server._load_vector_stores(str(tmp_path)))

    assert isinstance(_state._vector_store, InMemoryVectorStore)
    assert "repowise reindex" in build_meta(timing_ms=1.0)["embedder_warning"]


def test_a_busy_store_is_not_sent_to_reindex(tmp_path, healthy_openai, monkeypatch):
    async def _locked(self):
        raise OSError("database is locked")

    monkeypatch.setattr(NumpyVectorStore, "open", _locked)
    _index_on_disk(tmp_path)

    asyncio.run(_server._load_vector_stores(str(tmp_path)))

    warning = build_meta(timing_ms=1.0)["embedder_warning"]
    assert "database is locked" in warning
    assert "reindex" not in warning
    assert "retry" in warning


def test_no_index_on_disk_is_not_a_failure(tmp_path, healthy_openai, broken_store):
    asyncio.run(_server._load_vector_stores(str(tmp_path)))

    assert build_meta(timing_ms=1.0)["embedder_degraded"] is False


def test_the_workspace_registry_reports_an_unopenable_index(tmp_path, broken_store):
    from repowise.core.workspace.registry import RepoRegistry

    _index_on_disk(tmp_path)
    reported: list[tuple[str, BaseException]] = []

    async def _go():
        ctx = SimpleNamespace(alias="api", vector_store_ready=asyncio.Event())
        registry = SimpleNamespace(
            _on_vector_store_error=lambda alias, exc: reported.append((alias, exc)),
            _contexts={"api": ctx},
            _vs_tasks={},
        )
        await RepoRegistry._load_vector_stores(registry, ctx, tmp_path, MockEmbedder())
        return ctx

    ctx = asyncio.run(_go())

    assert [alias for alias, _ in reported] == ["api"]
    assert "not valid JSON" in str(reported[0][1])
    assert ctx.vector_store_ready.is_set()


@pytest.fixture
def no_store_open(monkeypatch):
    """Fails the test if lancedb is imported or the vector store opened."""
    real_to_thread = asyncio.to_thread

    async def _to_thread(fn, *args, **kwargs):
        assert args != ("lancedb",), "lancedb imported"
        return await real_to_thread(fn, *args, **kwargs)

    async def _open(self):
        raise AssertionError("vector store opened")

    monkeypatch.setattr(asyncio, "to_thread", _to_thread)
    monkeypatch.setattr(NumpyVectorStore, "open", _open)


def test_a_keyless_server_never_imports_lancedb_or_opens_the_store(
    tmp_path, no_store_open, monkeypatch
):
    """A keyless store is never searched, so its first tool call waits on nothing."""
    from repowise.core.providers.embedding.base import KeylessEmbedder

    _legacy_only(tmp_path)
    monkeypatch.setattr(_state, "_repo_path", str(tmp_path))
    for name in ("_vector_store", "_decision_store", "_vector_store_ready", "_embedder_status"):
        monkeypatch.setattr(_state, name, None, raising=False)
    monkeypatch.setattr(_server, "_configured_embedder_name", lambda: "mock")

    async def _go():
        _state._converter_import_ready = asyncio.Event()
        try:
            await _server._warm_store_converter([str(tmp_path)])
            assert _state._converter_import_ready.is_set()
        finally:
            _state._converter_import_ready = None
        await _server._load_vector_stores(str(tmp_path))

    asyncio.run(_go())

    assert isinstance(_state._vector_store, InMemoryVectorStore)
    assert isinstance(_state._vector_store._embedder, KeylessEmbedder)
    assert build_meta(timing_ms=1.0)["embedder_degraded"] is False


def test_a_keyed_embedder_with_no_key_never_imports_lancedb_or_opens_the_store(
    tmp_path, no_store_open, monkeypatch
):
    """With its key missing the configured embedder serves as keyless, so the
    first tool call does not wait on an import nothing will read."""
    from repowise.core.providers.embedding import resolve
    from repowise.core.providers.embedding.base import KeylessEmbedder

    _legacy_only(tmp_path)
    monkeypatch.setattr(_state, "_repo_path", str(tmp_path))
    for name in ("_vector_store", "_decision_store", "_vector_store_ready", "_embedder_status"):
        monkeypatch.setattr(_state, name, None, raising=False)
    monkeypatch.setattr(_server, "_configured_embedder_name", lambda: "openai")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(resolve, "_global_key", lambda name: None)

    async def _go():
        _state._converter_import_ready = asyncio.Event()
        try:
            await _server._warm_store_converter([str(tmp_path)])
            assert _state._converter_import_ready.is_set()
        finally:
            _state._converter_import_ready = None
        await _server._load_vector_stores(str(tmp_path))

    asyncio.run(_go())

    assert isinstance(_state._vector_store._embedder, KeylessEmbedder)
    assert build_meta(timing_ms=1.0)["embedder_degraded"] is True


@pytest.mark.parametrize(
    ("layout", "expected"), [("legacy", ["lancedb"]), ("converted", []), ("none", [])]
)
def test_a_keyed_embedder_warms_lancedb_only_for_a_store_still_to_convert(
    tmp_path, monkeypatch, layout, expected
):
    """The one-time conversion is the only reader of lancedb, so a converted
    (or absent) store gates no tool call on importing it."""
    imported: list[str] = []

    async def _to_thread(fn, *args, **kwargs):
        imported.extend(args)

    monkeypatch.setattr(asyncio, "to_thread", _to_thread)
    monkeypatch.setattr(_server, "_configured_embedder_name", lambda: "openai")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    if layout in ("legacy", "converted"):
        _legacy_only(tmp_path)
    if layout == "converted":
        _index_on_disk(tmp_path)

    async def _go():
        _state._converter_import_ready = asyncio.Event()
        try:
            await _server._warm_store_converter([str(tmp_path)])
            assert _state._converter_import_ready.is_set()
        finally:
            _state._converter_import_ready = None

    asyncio.run(_go())

    assert imported == expected


def test_stdio_loads_numpy_before_the_transport_reads_stdin(monkeypatch):
    """On Windows numpy's first load never returns while a stdin read is
    pending, and the transport keeps one pending all session, so a tool that
    first imported numpy mid-call hung. It is loaded before the transport runs.
    """
    from repowise.server.mcp_server import _stdio_logging, _watchdog

    order = []
    monkeypatch.setattr(_stdio_logging, "route_logging_to_stderr", lambda: None)
    monkeypatch.setattr(_watchdog, "start_parent_watchdog", lambda: None)
    monkeypatch.setattr(_server, "_load_native_libraries", lambda: order.append("numpy"))
    monkeypatch.setattr(_server.mcp, "run", lambda transport: order.append(transport))
    _server._run_stdio_transport()
    assert order == ["numpy", "stdio"]


def test_the_workspace_registry_skips_a_keyless_store(tmp_path, no_store_open):
    from repowise.core.providers.embedding.base import KeylessEmbedder
    from repowise.core.workspace.registry import RepoRegistry

    _index_on_disk(tmp_path)
    placeholder = InMemoryVectorStore(embedder=KeylessEmbedder())

    async def _go():
        ctx = SimpleNamespace(
            alias="api", vector_store=placeholder, vector_store_ready=asyncio.Event()
        )
        registry = SimpleNamespace(
            _on_vector_store_error=lambda alias, exc: None,
            _contexts={"api": ctx},
            _vs_tasks={},
        )
        await RepoRegistry._load_vector_stores(registry, ctx, tmp_path, KeylessEmbedder())
        return ctx

    ctx = asyncio.run(_go())

    assert ctx.vector_store is placeholder
    assert ctx.vector_store_ready.is_set()


@pytest.fixture
def bridge_repo(tmp_path, monkeypatch):
    monkeypatch.setattr(_state, "_embedder_status", None, raising=False)
    monkeypatch.setattr(
        "repowise.cli.providers.embedders.resolve_embedder_for_repo", lambda p: "openai"
    )
    monkeypatch.setattr(
        "repowise.cli.providers.embedders.build_embedder", lambda name, _p=None: MockEmbedder()
    )
    _index_on_disk(tmp_path)
    return tmp_path


def test_the_cli_bridge_reports_an_unopenable_index(bridge_repo, broken_store):
    from repowise.cli import tool_bridge

    async def _go():
        return await tool_bridge._connect_or_degrade(
            await tool_bridge._open_vector_store(bridge_repo)
        )

    store = asyncio.run(_go())

    assert isinstance(store, InMemoryVectorStore)
    assert build_meta(timing_ms=1.0)["embedder_degraded"] is True
    assert "not valid JSON" in build_meta(timing_ms=1.0)["embedder_warning"]


def test_the_cli_bridge_does_not_open_the_store_for_other_tools(bridge_repo, monkeypatch):
    """Loading the store reads the whole matrix; tools that never read vectors
    must not pay it."""
    from repowise.cli import tool_bridge

    connected: list[bool] = []

    async def _spy(self):
        connected.append(True)

    monkeypatch.setattr(NumpyVectorStore, "open", _spy)

    assert "get_context" not in tool_bridge._VECTOR_TOOLS
    store = asyncio.run(tool_bridge._open_vector_store(bridge_repo))

    assert isinstance(store, NumpyVectorStore)
    assert connected == []
    assert {"search_codebase", "get_answer"} <= tool_bridge._VECTOR_TOOLS


@pytest.mark.parametrize(("mode", "opens"), [("symbol", False), ("path", False), ("concept", True)])
def test_cli_search_opens_the_store_only_for_a_mode_that_reads_it(monkeypatch, mode, opens):
    """Symbol and path search are SQL lookups; opening the store costs ~2 s."""
    from repowise.cli.commands import search_cmd

    seen: dict = {}

    def _run(repo_path, factory, tool_name, **kwargs):
        seen.update(kwargs, tool_name=tool_name)
        return {}

    monkeypatch.setattr(search_cmd._ta, "run", _run)
    search_cmd._run_search(Path("."), "q", 5, mode)

    assert seen == {
        "tool_name": "search_codebase",
        "reads_vectors": opens,
        "arguments": {"query": "q", "limit": 5, "mode": mode},
    }


def test_the_cli_bridge_skips_the_store_when_told_the_call_reads_no_vectors(
    bridge_repo, monkeypatch
):
    from repowise.cli import tool_bridge

    connected: list[bool] = []

    async def _spy(store):
        connected.append(True)
        return store

    monkeypatch.setattr(tool_bridge, "_connect_or_degrade", _spy)

    async def _tool():
        return {"ok": True}

    tool_bridge.call_tool(bridge_repo, _tool, "search_codebase", reads_vectors=False)
    assert connected == []
    tool_bridge.call_tool(bridge_repo, _tool, "search_codebase")
    assert connected == [True]


def test_the_native_preload_imports_numpy():
    """The server does not import numpy before the transport by itself."""
    code = (
        "import sys; from repowise.server.mcp_server import _server; "
        "before = 'numpy' in sys.modules; _server._load_native_libraries(); "
        "print(before, 'numpy' in sys.modules)"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.split() == ["False", "True"]
