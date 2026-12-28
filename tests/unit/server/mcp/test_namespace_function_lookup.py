"""A C++ function declared in a header and defined as ``int net::Send(int) { }`` is one
function to the tools, paired as the index paired it and by no rule of their own."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder
from repowise.core.ingestion.open_calls import stamp_open_calls
from repowise.core.persistence import (
    batch_upsert_graph_edges,
    batch_upsert_symbols,
)
from repowise.core.persistence.crud import replace_open_calls
from repowise.core.persistence.models import GraphNode, Repository
from repowise.core.pipeline.persist.graph import _edge_row, persist_graph_nodes
from repowise.server.mcp_server import _prose_symbols, tool_search_symbols
from repowise.server.mcp_server._symbol_lookup import resolve_symbol_rows
from repowise.server.mcp_server.tool_context.targets import _resolve_one_target

FILES = {
    "net/send.h": "namespace net { int Send(int n); }\n",
    "net/send.cpp": '#include "send.h"\nint net::Send(int n) { return n; }\n',
    "net/relay.cpp": "class Relay { int Send(int n); };\nint Relay::Send(int n) { return n; }\n",
    "app/main.cpp": '#include "../net/send.h"\nint run() { return net::Send(1); }\n',
    "plain.h": "int plain();\n",
    "plain.cpp": '#include "plain.h"\nint plain() { return 1; }\n',
    # Two functions of one name, one of them only declared.
    "a.h": "namespace a { int Probe(); }\n",
    "b.h": "namespace b { int Probe(); }\n",
    # Two functions that share an id.
    "drv.h": "namespace gpio { int init(int n); }\nnamespace uart { int init(int n); }\n",
    "uart.cpp": '#include "drv.h"\nint uart::init(int n) { return n; }\nint use_uart() { return uart::init(1); }\n',
    "b.cpp": '#include "a.h"\n#include "b.h"\nint b::Probe() { return 2; }\nint use_b() { return b::Probe(); }\n',
}


@pytest.fixture
async def repository(session, populated_db, tmp_path: Path) -> Repository:
    for path, text in FILES.items():
        (tmp_path / path).parent.mkdir(exist_ok=True)
        (tmp_path / path).write_text(text)
    parser, builder = ASTParser(), GraphBuilder(repo_path=tmp_path)
    symbols = []
    for info in FileTraverser(tmp_path).traverse():
        parsed = parser.parse_file(info, Path(info.abs_path).read_bytes())
        for symbol in parsed.symbols:
            symbol.file_path = info.path
        symbols += parsed.symbols
        builder.add_file(parsed)
    graph = builder.build()
    await persist_graph_nodes(session, populated_db, builder)
    await batch_upsert_symbols(session, populated_db, symbols)
    rows = [_edge_row(u, v, data) for u, v, data in graph.edges(data=True)]
    await batch_upsert_graph_edges(session, populated_db, rows)
    # The files that the shared fixture stored have no undecided calls.
    stored = select(GraphNode.node_id).where(GraphNode.node_type == "file")
    for path in set(await session.scalars(stored)) - set(graph):
        graph.add_node(path)
        stamp_open_calls(graph, path, ())
    await replace_open_calls(session, populated_db, graph)
    await session.flush()
    return await session.get(Repository, populated_db)


async def _card(session, repository, target: str) -> dict:
    return await _resolve_one_target(
        session, repository, target, {"docs", "callers"}, True, exclude_spec=None
    )


@pytest.mark.parametrize("target", ["Send", "net/send.h::Send", "net/send.cpp::net::Send"])
async def test_it_answers_as_one_with_its_declaration(session, repository, target) -> None:
    card = await _card(session, repository, target)
    assert [row["symbol_id"] for row in card["callers"]] == ["app/main.cpp::run"]
    if target == "Send":
        assert card["docs"]["file_path"] == "net/send.cpp"
    if target.startswith("net/send.h"):
        assert card["docs"]["definition"] == "net/send.cpp::net::Send"


async def test_a_declaration_without_a_body_has_no_other_functions_callers(session, repository) -> None:
    card = await _card(session, repository, "a.h::Probe")
    assert "definition" not in card["docs"]
    assert not card["callers"]
    card = await _card(session, repository, "b.h::Probe")
    assert card["docs"]["definition"] == "b.cpp::b::Probe"
    assert [row["symbol_id"] for row in card["callers"]] == ["b.cpp::use_b"]


async def test_an_index_from_before_the_pairing_links_a_lone_body_by_name(session, repository) -> None:
    for node in await session.scalars(select(GraphNode)):
        node.community_meta_json = "{}"
    await session.flush()
    # Of one parent, as ever; the body outside its namespace waits for the next update.
    card = await _card(session, repository, "plain.h::plain")
    assert card["docs"]["definition"] == "plain.cpp::plain"
    card = await _card(session, repository, "net/send.h::Send")
    assert "definition" not in card["docs"]
    assert not card["callers"]
    assert (await _card(session, repository, "Send"))["docs"]["file_path"] == "net/send.h"


async def test_a_declaration_of_two_functions_says_that_it_is_open(session, repository) -> None:
    card = await _card(session, repository, "drv.h::init")
    assert "definition" not in card["docs"]
    assert not card["callers"]
    assert "bound to uart.cpp::uart::init" in card["callers_basis"]["note"]
    card = await _card(session, repository, "uart.cpp::uart::init")
    assert [row["symbol_id"] for row in card["callers"]] == ["uart.cpp::use_uart"]


async def test_a_path_still_names_the_declaration(session, repository) -> None:
    rows = await resolve_symbol_rows(session, repository.id, "send.h::Send")
    assert [r.symbol_id for r in rows] == ["net/send.h::Send"]


@pytest.fixture
def search(session, repository, monkeypatch):
    """A symbol search of the indexed files."""

    class Held:
        async def __aenter__(self):
            return session

        async def __aexit__(self, *_exc) -> None:
            return None

    async def held(_session) -> Repository:
        return repository

    monkeypatch.setattr(tool_search_symbols, "get_session", lambda _factory: Held())
    monkeypatch.setattr(tool_search_symbols, "_get_repo", held)
    monkeypatch.setattr(_prose_symbols, "get_session", lambda _factory: Held())
    monkeypatch.setattr(_prose_symbols, "_get_repo", held)
    ctx = SimpleNamespace(session_factory=None, path=None)

    async def run(symbol_kind: str | None = None, words: list[str] | None = None) -> list[tuple[str, str]]:
        if words:
            found = await _prose_symbols.search_symbols_by_terms(ctx, words, 5)
        else:
            found = await tool_search_symbols.search_symbols_single(
                ctx, "Send", 5, symbol_kind=symbol_kind
            )
        return [(r["symbol_id"], r["kind"]) for r in found]

    return run


@pytest.mark.parametrize("symbol_kind", [None, "function"])
async def test_a_search_leads_with_the_body(search, symbol_kind) -> None:
    found = await search(symbol_kind)
    assert found[0] == ("net/send.cpp::net::Send", "function")
    others = {symbol_id for symbol_id, _ in found[1:]}
    assert "net/send.h::Send" in others
    assert ("net/relay.cpp::Relay::Send" in others) is (symbol_kind is None)


async def test_a_search_by_words_gives_the_same_kinds(search) -> None:
    found = dict(await search(words=["net", "send"]))
    assert found["net/send.cpp::net::Send"] == "function"
    assert found["net/relay.cpp::Relay::Send"] == "method"


async def test_a_search_for_methods_leaves_the_body_out(search) -> None:
    found = await search("method")
    assert {kind for _, kind in found} == {"method"}
    assert "net/relay.cpp::Relay::Send" in {symbol_id for symbol_id, _ in found}
    assert "net/send.cpp::net::Send" not in {symbol_id for symbol_id, _ in found}
