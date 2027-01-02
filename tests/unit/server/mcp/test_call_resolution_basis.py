"""Every empty call-graph list carries what it rests on.

An empty ``callers``/``callees``/``used_by`` list reads identically whether the
resolver bound almost every call site in that language or guessed most of them.
``_basis`` attaches the language's call-edge count and the share of those edges
the resolution vocabulary ranks at or below 0.75 confidence, plus a note saying
that call sites the resolver never bound are not counted anywhere.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from repowise.core.analysis.execution_graph import UNRELIABLE_EXECUTION_ORIGINS
from repowise.core.ingestion.resolution_basis import guessed_share
from repowise.core.persistence.models import GraphEdge, GraphNode
from repowise.server.mcp_server._basis import (
    NO_EDGES_NOTE,
    RESOLVED_NOTE,
    call_resolution_bases,
    call_resolution_basis,
    reset_cache,
)

_NOW = datetime(2026, 3, 19, 12, 0, 0, tzinfo=UTC)

_LONELY = "src/auth/service.py::lonely"
_CALLED = "src/auth/service.py::called"
_CALLER = "src/auth/middleware.py::caller"

# Two guesses (0.50 and 0.75), one certainty, one NULL origin. The NULL row
# predates the vocabulary, so it belongs in the denominator and not the numerator:
# 2 of 4 edges are guesses.
_ORIGINS = ["global_unique", "receiver_global", "same_file", None]


def _sym(node_id: str, sid: str, repo_id: str, language: str = "python") -> GraphNode:
    file_path, name = node_id.split("::", 1)
    return GraphNode(
        id=sid,
        repository_id=repo_id,
        node_id=node_id,
        node_type="symbol",
        language=language,
        name=name,
        file_path=file_path,
        kind="function",
        start_line=10,
        end_line=20,
        created_at=_NOW,
    )


async def _seed(session, repo_id: str) -> None:
    """One symbol nothing calls, one with four inbound calls of mixed origin."""
    rows: list[object] = [
        _sym(_LONELY, "b_lonely", repo_id),
        _sym(_CALLED, "b_called", repo_id),
        _sym(_CALLER, "b_caller", repo_id),
        # A typescript symbol with no call edges at all.
        _sym("web/dashboard.ts::render", "b_ts", repo_id, language="typescript"),
    ]
    for i, origin in enumerate(_ORIGINS):
        source = _sym(f"src/callers/c{i}.py::c{i}", f"b_src_{i}", repo_id)
        rows.append(source)
        rows.append(
            GraphEdge(
                id=f"b_edge_{i}",
                repository_id=repo_id,
                source_node_id=source.node_id,
                target_node_id=_CALLED,
                edge_type="calls",
                confidence=0.95,
                resolution_origin=origin,
                created_at=_NOW,
            )
        )
    session.add_all(rows)
    await session.flush()
    reset_cache()


@pytest.mark.asyncio
async def test_basis_shape_and_guessed_share(setup_mcp, session):
    """Two guesses of four edges, with the NULL origin counted only below the line."""
    repo_id = setup_mcp
    await _seed(session, repo_id)

    basis = await call_resolution_basis(session, repo_id, "python", cache_key="k1")
    assert basis == {
        "language": "python",
        "resolved_call_edges": 4,
        "guessed_share": 0.5,
        "unresolved_call_sites": None,
        "note": RESOLVED_NOTE,
    }
    # The count the index cannot produce is named as absent, not guessed at.
    assert "not counted" in RESOLVED_NOTE


@pytest.mark.asyncio
async def test_language_with_no_call_edges_says_so(setup_mcp, session):
    """A language the graph never resolved a call in gets the other note."""
    repo_id = setup_mcp
    await _seed(session, repo_id)

    basis = await call_resolution_basis(session, repo_id, "typescript", cache_key="k1")
    assert basis["resolved_call_edges"] == 0
    assert basis["guessed_share"] is None
    assert basis["note"] == NO_EDGES_NOTE


@pytest.mark.asyncio
async def test_cache_holds_per_key_and_requeries_on_a_new_one(setup_mcp, session):
    """One aggregate query per repo per index commit, and a new key re-reads."""
    repo_id = setup_mcp
    await _seed(session, repo_id)

    first = await call_resolution_basis(session, repo_id, "python", cache_key="k1")
    assert first["resolved_call_edges"] == 4

    # A fifth edge lands. The old key still serves the cached grouping.
    session.add(
        GraphEdge(
            id="b_edge_extra",
            repository_id=repo_id,
            source_node_id=_CALLER,
            target_node_id=_CALLED,
            edge_type="calls",
            confidence=0.95,
            resolution_origin="same_file",
            created_at=_NOW,
        )
    )
    await session.flush()

    assert (await call_resolution_basis(session, repo_id, "python", cache_key="k1")) == first
    fresh = await call_resolution_basis(session, repo_id, "python", cache_key="k2")
    assert fresh["resolved_call_edges"] == 5
    assert fresh["guessed_share"] == 0.4


@pytest.mark.asyncio
async def test_bases_cover_every_language_with_edges(setup_mcp, session):
    """The repo-wide list names only languages that actually have call edges."""
    repo_id = setup_mcp
    await _seed(session, repo_id)

    bases = await call_resolution_bases(session, repo_id, cache_key="k1")
    assert [b["language"] for b in bases] == ["python"]


@pytest.mark.asyncio
async def test_get_context_empty_callers_carry_a_basis(setup_mcp, session):
    """The zero gets its basis; a populated list does not."""
    from repowise.server.mcp_server import get_context

    await _seed(session, setup_mcp)

    lonely = (await get_context([_LONELY], include=["callers"], compact=False))["targets"][_LONELY]
    assert lonely["callers"] == []
    assert lonely["callers_basis"]["language"] == "python"
    assert lonely["callers_basis"]["resolved_call_edges"] == 4

    called = (await get_context([_CALLED], include=["callers"], compact=False))["targets"][_CALLED]
    assert called["callers"]
    assert "callers_basis" not in called


async def _callers_basis_of_lonely() -> dict:
    from repowise.server.mcp_server import get_context
    from repowise.server.mcp_server._graph_files import reset_cache

    reset_cache()
    card = (await get_context([_LONELY], include=["callers"], compact=False))["targets"][_LONELY]
    assert card["callers"] == []
    return card["callers_basis"]


@pytest.mark.asyncio
async def test_an_empty_callers_list_counts_the_undecided_calls_of_its_name(setup_mcp, session):
    import networkx as nx

    from repowise.core.ingestion.open_calls import OpenCall, stamp_open_calls
    from repowise.core.persistence.crud import replace_open_calls

    await _seed(session, setup_mcp)
    # An index that recorded no undecided call knows of none, which is not zero.
    assert (await _callers_basis_of_lonely())["unresolved_call_sites"] is None

    path, name = "src/other.py", _LONELY.rpartition("::")[2]
    session.add(
        GraphNode(
            id="b_other", repository_id=setup_mcp, node_id=path, node_type="file",
            language="python", created_at=_NOW,
        )
    )  # fmt: skip
    graph = nx.DiGraph()
    files = select(GraphNode.node_id).where(GraphNode.node_type == "file")
    for file in {path, *(await session.scalars(files))}:
        graph.add_node(file)
        stamp_open_calls(graph, file, ())
    await replace_open_calls(session, setup_mcp, graph)
    await session.commit()
    basis = await _callers_basis_of_lonely()
    assert basis["unresolved_call_sites"] == 0
    assert "No undecided call could run this symbol" in basis["note"]

    # Two reasons in one function are one place that may call it.
    rows = [
        OpenCall(name, f"{path}::a", 3, "receiver"),
        OpenCall(name, f"{path}::a", 5, "limit"),
        OpenCall(name, f"{path}::b", 9, "receiver"),
        OpenCall("unrelated", f"{path}::c", 12, "receiver"),
        # Runs one of two other symbols of that name, and nothing else.
        OpenCall(name, f"{path}::d", 15, "overload", (f"{path}::X", f"{path}::Y"), True),
    ]
    stamp_open_calls(graph, path, rows)
    await replace_open_calls(session, setup_mcp, graph)
    await session.commit()
    basis = await _callers_basis_of_lonely()
    assert basis["unresolved_call_sites"] == 2
    assert "Could not decide the calls to this name in 2 places" in basis["note"]

    # With a file whose calls were never read there is no zero to state.
    session.add(
        GraphNode(
            id="b_unread", repository_id=setup_mcp, node_id="src/unread.py", node_type="file",
            language="python", created_at=_NOW,
        )
    )  # fmt: skip
    stamp_open_calls(graph, path, ())
    await replace_open_calls(session, setup_mcp, graph)
    await session.commit()
    basis = await _callers_basis_of_lonely()
    assert basis["unresolved_call_sites"] is None
    assert basis["note"].startswith("Calls in 1 file were not read in full")
    assert "No undecided call" not in basis["note"]


@pytest.mark.asyncio
async def test_a_short_callers_list_says_which_calls_it_may_lack(setup_mcp, session):
    import networkx as nx

    from repowise.core.ingestion.open_calls import OpenCall, stamp_open_calls
    from repowise.core.persistence.crud import replace_open_calls
    from repowise.server.mcp_server import get_context
    from repowise.server.mcp_server._graph_files import reset_cache as reset_graph

    async def card(target: str) -> dict:
        reset_graph()
        found = await get_context([target], include=["callers", "docs"], compact=False)
        return found["targets"][target]

    await _seed(session, setup_mcp)
    path, name = _CALLED.split("::", 1)
    own = _sym(f"{path}::beside", "b_beside", setup_mcp)
    helper = _sym(f"{path}::helper", "b_helper", setup_mcp)
    session.add_all([own, helper, GraphEdge(
        id="b_own", repository_id=setup_mcp, source_node_id=own.node_id,
        target_node_id=helper.node_id, edge_type="calls", confidence=0.95, created_at=_NOW,
    )])
    session.add_all(
        GraphNode(
            id=f"b_file_{i}", repository_id=setup_mcp, node_id=file, node_type="file",
            language="python", created_at=_NOW,
        )
        for i, file in enumerate(("src/x.py", "src/callers/c0.py"))
    )  # fmt: skip
    await session.commit()
    assert "callers_basis" not in await card(_CALLED)
    assert "1 use, all in this file" in (await card(helper.node_id))["docs"]["used_by_basis"]["note"]

    graph = nx.DiGraph()
    undecided = {
        "src/x.py": [
            OpenCall(name, "src/x.py::a", 3, "receiver"),
            OpenCall(name, "src/x.py::b", 9, "receiver"),
            OpenCall("helper", "src/x.py::a", 5, "receiver"),
        ],
        # Already a listed caller, so it adds no place.
        "src/callers/c0.py": [OpenCall(name, "src/callers/c0.py::c0", 4, "receiver")],
    }
    for file, calls in undecided.items():
        graph.add_node(file)
        stamp_open_calls(graph, file, calls)
    await replace_open_calls(session, setup_mcp, graph)
    await session.commit()

    called = await card(_CALLED)
    assert called["callers"]
    assert called["callers_basis"] == {
        "unresolved_call_sites": 2,
        "note": "Could not decide the calls to this name in 2 places, so this list may be short.",
    }
    note = (await card(helper.node_id))["docs"]["used_by_basis"]["note"]
    assert note.startswith("1 use found, in this file;")
    assert note.endswith("Could not decide the calls to this name in 1 place.")


async def _read_every_call(session, repo_id: str) -> None:
    """Record every file's calls as read, with none left undecided."""
    import networkx as nx

    from repowise.core.ingestion.open_calls import stamp_open_calls
    from repowise.core.persistence.crud import replace_open_calls

    graph = nx.DiGraph()
    for file in await session.scalars(
        select(GraphNode.node_id).where(GraphNode.node_type == "file")
    ):
        graph.add_node(file)
        stamp_open_calls(graph, file, ())
    await replace_open_calls(session, repo_id, graph)
    await session.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "caller_language", "said"),
    [
        ("method", "python", "were bound to src/ports.py::Port::lonely"),
        # A function is nobody's stand-in, and TypeScript cannot call Python.
        ("function", "python", "No undecided call could run this symbol"),
        ("method", "typescript", "No undecided call could run this symbol"),
    ],
)
async def test_the_calls_of_a_namesake_method_take_back_the_sure_note(
    setup_mcp, session, kind, caller_language, said
):
    """An implementation whose interface link is missing has its callers on the interface."""
    await _seed(session, setup_mcp)
    port = _sym("src/ports.py::Port::lonely", "b_port", setup_mcp)
    port.name, port.kind = "lonely", kind
    caller = _sym("src/use.py::use", "b_use", setup_mcp, language=caller_language)
    lonely = await session.scalar(select(GraphNode).where(GraphNode.node_id == _LONELY))
    lonely.kind = kind
    session.add_all([port, caller])
    session.add(
        GraphEdge(
            id="b_edge_port", repository_id=setup_mcp, source_node_id=caller.node_id,
            target_node_id=port.node_id, edge_type="calls", confidence=0.93, created_at=_NOW,
        )
    )  # fmt: skip
    await _read_every_call(session, setup_mcp)

    basis = await _callers_basis_of_lonely()
    assert basis["unresolved_call_sites"] == 0
    assert said in basis["note"]
    assert ("not proof" in basis["note"]) == ("bound to" in said)


@pytest.mark.asyncio
async def test_dead_code_summary_carries_the_basis(setup_mcp, session):
    """Reachability findings say how much of the graph they rest on."""
    from repowise.server.mcp_server import get_dead_code

    await _seed(session, setup_mcp)

    result = await get_dead_code()
    assert result["summary"]["call_resolution_basis"] == [
        {"language": "python", "resolved_call_edges": 4, "guessed_share": 0.5}
    ]
    assert "call_resolution_note" not in result["summary"]


@pytest.mark.asyncio
async def test_symbol_card_empty_used_by_carries_a_basis(setup_mcp, session):
    """Nobody uses this symbol's file, and the card says what that rests on."""
    from repowise.server.mcp_server import get_context

    repo_id = setup_mcp
    await _seed(session, repo_id)
    session.add(_sym("src/orphan/util.py::orphaned", "b_orphan", repo_id))
    await session.flush()

    docs = (await get_context(["src/orphan/util.py::orphaned"], compact=False))["targets"][
        "src/orphan/util.py::orphaned"
    ]["docs"]
    assert docs["used_by"] == []
    assert docs["used_by_basis"]["language"] == "python"
    assert docs["used_by_basis"]["note"] == RESOLVED_NOTE


@pytest.mark.asyncio
async def test_go_build_variant_with_no_callers_says_why(setup_mcp, session, tmp_path):
    """A Go copy no caller builds with names its sibling copies and its own constraint."""
    from repowise.server.mcp_server._basis import go_variant_basis

    repo_id = setup_mcp
    linux, windows = "mon/mon_linux.go::start", "mon/mon_windows.go::start"
    caller = "mon/use_linux.go::run"
    session.add_all(
        [
            _sym(linux, "g_linux", repo_id, language="go"),
            _sym(windows, "g_windows", repo_id, language="go"),
            _sym(caller, "g_caller", repo_id, language="go"),
            # Same name in another package is no copy.
            _sym("other/mon_darwin.go::start", "g_other", repo_id, language="go"),
            GraphEdge(
                id="g_edge",
                repository_id=repo_id,
                source_node_id=caller,
                target_node_id=linux,
                edge_type="calls",
                confidence=0.9,
                resolution_origin="same_package",
                created_at=_NOW,
            ),
        ]
    )
    await session.flush()
    (tmp_path / "mon").mkdir()
    (tmp_path / "mon/mon_windows.go").write_text("//go:build !arm64\n\npackage mon\n")

    basis = await go_variant_basis(session, repo_id, windows, tmp_path)
    assert basis is not None
    assert basis["other_copies"] == [{"file": "mon/mon_linux.go", "callers": 1}]
    assert basis["constraint"] == "windows && !arm64"
    assert "no resolved caller builds together with this copy" in basis["note"]

    assert await go_variant_basis(session, repo_id, caller, tmp_path) is None
    assert await go_variant_basis(session, repo_id, _LONELY, tmp_path) is None


@pytest.mark.asyncio
async def test_get_context_serves_the_build_variant_basis(setup_mcp, session):
    from repowise.server.mcp_server import get_context

    repo_id = setup_mcp
    await _seed(session, repo_id)
    linux, windows = "mon/mon_linux.go::start", "mon/mon_windows.go::start"
    session.add_all(
        [
            _sym(linux, "h_linux", repo_id, language="go"),
            _sym(windows, "h_windows", repo_id, language="go"),
        ]
    )
    await session.flush()

    card = (await get_context([windows], include=["callers"], compact=False))["targets"][windows]
    assert card["callers"] == []
    variant = card["callers_basis"]["build_variant"]
    assert variant["other_copies"] == [{"file": "mon/mon_linux.go", "callers": 0}]
    assert "no copy has a resolved caller" in variant["note"]

    # ``init`` repeats per file by design: no variant basis.
    session.add_all(
        [
            _sym("mon/a.go::init", "h_init_a", repo_id, language="go"),
            _sym("mon/b.go::init", "h_init_b", repo_id, language="go"),
        ]
    )
    await session.flush()
    card = (await get_context(["mon/a.go::init"], include=["callers"], compact=False))["targets"][
        "mon/a.go::init"
    ]
    assert "build_variant" not in card.get("callers_basis", {})


@pytest.mark.parametrize("origin", ["import_elsewhere", "receiver_framework_global"])
def test_a_guess_stored_by_an_older_version_still_counts_as_one(origin: str) -> None:
    assert guessed_share({origin: 1, "same_file": 1}) == 0.5
    assert origin in UNRELIABLE_EXECUTION_ORIGINS
