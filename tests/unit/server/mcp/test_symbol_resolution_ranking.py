"""Which symbol a name serves, and saying so when it is not an exact, unique match.

``Class.method`` names the class's member, not another symbol sharing the
method name; an exact-case hit wins over a case-folded one; production code
leads same-named test helpers; a C/C++ definition leads its header
declaration and the declaration links to it.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from repowise.core.persistence.models import GraphEdge, GraphNode, Repository, WikiSymbol
from repowise.server.mcp_server._symbol_lookup import (
    match_note,
    namespace_functions,
    resolve_symbol_rows,
    symbol_rank_key,
)
from repowise.server.mcp_server.tool_context.targets import _resolve_one_target

ROWS = [
    # path, id tail, name, qualified_name, kind, language, parent
    ("pkg/routes.py", "get", "get", "pkg.routes.get", "function", "python", None),
    (
        "pkg/metrics.py",
        "Exporter::get",
        "get",
        "pkg.metrics.Exporter.get",
        "method",
        "python",
        "Exporter",
    ),
    (
        "tests/support/solver.py",
        "solve",
        "solve",
        "tests.support.solver.solve",
        "function",
        "python",
        None,
    ),
    (
        "src/opt/solver.py",
        "Solver::solve",
        "solve",
        "src.opt.solver.Solver.solve",
        "method",
        "python",
        "Solver",
    ),
    ("svc/service.go", "Store", "Store", "svc.service.Store", "interface", "go", None),
    ("svc/service.go", "Store::Find", "Find", "svc.service.Store.Find", "method", "go", "Store"),
    ("svc/service.go", "store::Find", "Find", "svc.service.store.Find", "method", "go", "store"),
    ("svc/other.go", "streamer", "streamer", "svc.other.streamer", "variable", "go", None),
    ("core/Gate.h", "Gate::Admit", "Admit", "core.Gate.Gate.Admit", "method", "cpp", "Gate"),
    ("core/Gate.cpp", "Gate::Admit", "Admit", "core.Gate.Gate.Admit", "method", "cpp", "Gate"),
    ("q.py", "make::Queue", "Queue", "q.make.Queue", "class", "python", "make"),
    ("q.py", "make::Queue::put", "put", "q.make.Queue.put", "method", "python", "make::Queue"),
    ("pkg/queue.py", "Queue", "Queue", "pkg.queue.Queue", "class", "python", None),
    ("pkg/queue.py", "Queue::put", "put", "pkg.queue.Queue.put", "method", "python", "Queue"),
]


@pytest.fixture
async def repository(session, populated_db) -> Repository:
    repo = await session.get(Repository, populated_db)
    for line, (path, tail, name, qualified, kind, language, parent) in enumerate(ROWS, 1):
        session.add(
            WikiSymbol(
                repository_id=repo.id,
                file_path=path,
                symbol_id=f"{path}::{tail}",
                name=name,
                qualified_name=qualified,
                kind=kind,
                signature=name,
                start_line=line,
                end_line=line + 1,
                language=language,
                parent_name=parent,
            )
        )
    await session.flush()
    return repo


async def _ids(session, repository, target) -> list[str]:
    return [r.symbol_id for r in await resolve_symbol_rows(session, repository.id, target)]


async def test_class_dot_method_names_the_member(session, repository) -> None:
    assert await _ids(session, repository, "Exporter.get") == ["pkg/metrics.py::Exporter::get"]
    assert await _ids(session, repository, "Solver.solve") == ["src/opt/solver.py::Solver::solve"]


async def test_exact_case_wins_over_a_case_folded_match(session, repository) -> None:
    assert await _ids(session, repository, "Store.Find") == ["svc/service.go::Store::Find"]
    assert await _ids(session, repository, "store.Find") == ["svc/service.go::store::Find"]


async def test_a_definition_leads_its_header_declaration(session, repository) -> None:
    ids = await _ids(session, repository, "Gate.Admit")
    assert ids[0] == "core/Gate.cpp::Gate::Admit"
    assert set(ids) == {"core/Gate.cpp::Gate::Admit", "core/Gate.h::Gate::Admit"}


async def test_a_class_of_a_file_leads_one_that_a_function_defines(session, repository) -> None:
    assert (await _ids(session, repository, "Queue.put"))[0] == "pkg/queue.py::Queue::put"
    assert (await _card(session, repository, "Queue"))["docs"]["file_path"] == "pkg/queue.py"


def test_rank_key_reads_a_class_qualifier_against_the_qualified_name() -> None:
    def key(name, qualified, kind, path):
        return symbol_rank_key(
            "Exporter.get", name=name, qualified_name=qualified, kind=kind, path=path
        )

    member = key("get", "pkg.metrics.Exporter.get", "method", "pkg/metrics.py")
    other = key("get", "pkg.routes.get", "function", "pkg/routes.py")
    assert member < other


def test_match_note_is_silent_for_an_exact_unique_match() -> None:
    class Row:
        name = "Find"
        qualified_name = "svc.service.Store.Find"

    assert match_note("Store.Find", Row, 1) is None
    assert "case" in match_note("STORE.find", Row, 1)
    assert "3 symbols match" in match_note("Store.Find", Row, 3)
    assert "closest name" in match_note("Fnd", Row, 1)


async def _card(session, repository, target) -> dict:
    return await _resolve_one_target(session, repository, target, None, True, exclude_spec=None)


async def test_get_context_names_an_ambiguous_bare_name(session, repository) -> None:
    card = await _card(session, repository, "solve")
    assert card["docs"]["file_path"] == "src/opt/solver.py"
    assert "2 symbols match" in card["docs"]["match_note"]


async def test_get_context_says_a_partial_name_is_not_the_one_asked_for(
    session, repository
) -> None:
    card = await _card(session, repository, "stream")
    assert card["docs"]["name"] == "streamer"
    assert "closest name" in card["docs"]["match_note"]


async def test_get_context_exact_unique_match_carries_no_note(session, repository) -> None:
    card = await _card(session, repository, "Exporter.get")
    assert "match_note" not in card["docs"]


async def test_a_header_declaration_links_its_definition(session, repository) -> None:
    card = await _card(session, repository, "core/Gate.h::Gate::Admit")
    assert card["docs"]["definition"] == "core/Gate.cpp::Gate::Admit"


def test_match_note_is_silent_for_the_served_symbols_own_id() -> None:
    """An overload or typed id names its row exactly, whatever its display name."""

    class Row:
        symbol_id = "src/V.java::V::put#1(String)"
        name = "put"
        qualified_name = "src.V.V.put"

    for target in ("src/V.java::V::put#1(String)", "src/V.java::V::put#1", "src/V.java::V.put"):
        assert match_note(target, Row, 1) is None


def test_match_note_reads_a_pathless_type_head_as_part_of_the_name() -> None:
    class Row:
        symbol_id = "svc/service.go::Store::Find"
        name = "Find"
        qualified_name = "svc.service.Store.Find"

    assert "case" in match_note("store::Find", Row, 1)
    assert match_note("Store::Find", Row, 1) is None


async def test_a_definition_link_skips_a_body_of_another_kind(session, repository) -> None:
    session.add(
        WikiSymbol(
            repository_id=repository.id,
            file_path="core/Gate_impl.h",
            symbol_id="core/Gate_impl.h::Gate::Admit",
            name="Admit",
            qualified_name="core.Gate_impl.Gate.Admit",
            kind="variable",
            signature="Admit",
            start_line=1,
            end_line=2,
            language="cpp",
            parent_name="Gate",
        )
    )
    await session.flush()
    card = await _card(session, repository, "core/Gate.h::Gate::Admit")
    assert card["docs"]["definition"] == "core/Gate.cpp::Gate::Admit"


@pytest.mark.parametrize(
    ("target", "expected"),
    [
        ("pkg.metrics.Exporter::get", "pkg/metrics.py::Exporter::get"),
        ("metrics.Exporter::get", "pkg/metrics.py::Exporter::get"),
        ("svc.service.Store::Find", "svc/service.go::Store::Find"),
        ("pkg/metrics.py::get", "pkg/metrics.py::Exporter::get"),
    ],
)
async def test_a_dotted_type_head_resolves_and_a_file_head_stays_a_file(
    session, repository, target, expected
) -> None:
    """A dotted head is a qualified type unless it ends in a file extension."""
    assert await _ids(session, repository, target) == [expected]


async def test_a_case_only_mismatch_under_a_dotted_type_head_is_noted(session, repository) -> None:
    rows = await resolve_symbol_rows(session, repository.id, "metrics.EXPORTER::get")
    assert [r.symbol_id for r in rows] == ["pkg/metrics.py::Exporter::get"]
    assert "case" in match_note("metrics.EXPORTER::get", rows[0], 1)
    assert match_note("metrics.Exporter::get", rows[0], 1) is None


async def _add_namespace_function(session, repository) -> None:
    """``int net::Send(int)``, declared in a header and defined outside its namespace, with
    one caller."""
    rows = [
        ("net/send.h", "Send", "function", None, "Send(int n)"),
        ("net/send.cpp", "net::Send", "method", "net", "Send(int n) -> int"),
        ("net/other.cpp", "Relay::Send", "method", "Relay", "Send(int n) -> int"),
        ("net/other.cpp", "Relay", "class", None, "class Relay"),
        ("app/main.cpp", "run", "function", None, "run() -> int"),
    ]
    for path, tail, kind, parent, signature in rows:
        name = tail.rpartition("::")[2]
        session.add(
            WikiSymbol(
                repository_id=repository.id, file_path=path, symbol_id=f"{path}::{tail}", name=name,
                qualified_name=name, kind=kind, signature=signature, start_line=1, end_line=2,
                language="cpp", parent_name=parent,
            )
        )  # fmt: skip
        session.add(
            GraphNode(
                repository_id=repository.id, node_id=f"{path}::{tail}", node_type="symbol",
                name=name, kind=kind, file_path=path, language="cpp",
            )
        )  # fmt: skip
    for source, target, kind in (
        ("net/send.cpp", "net/send.h", "imports"),
        ("app/main.cpp::run", "net/send.cpp::net::Send", "calls"),
    ):
        session.add(
            GraphEdge(
                repository_id=repository.id, source_node_id=source, target_node_id=target,
                edge_type=kind, confidence=0.93,
            )
        )  # fmt: skip
    await session.flush()


@pytest.mark.parametrize("target", ["Send", "net/send.h::Send", "net/send.cpp::net::Send"])
async def test_a_namespace_function_answers_as_one_with_its_declaration(
    session, repository, target
) -> None:
    await _add_namespace_function(session, repository)
    card = await _resolve_one_target(
        session, repository, target, {"docs", "callers"}, True, exclude_spec=None
    )
    assert [row["symbol_id"] for row in card["callers"]] == ["app/main.cpp::run"]
    if target == "Send":
        assert card["docs"]["file_path"] == "net/send.cpp"
    if target.startswith("net/send.h"):
        assert card["docs"]["definition"] == "net/send.cpp::net::Send"


async def test_a_member_of_a_type_does_not_lead_a_function_of_its_name(session, repository) -> None:
    await _add_namespace_function(session, repository)
    rows = await resolve_symbol_rows(session, repository.id, "send.h::Send")
    assert [r.symbol_id for r in rows] == ["net/send.h::Send"]
    everything = (await session.execute(select(WikiSymbol).where(WikiSymbol.name == "Send"))).scalars()
    kinds = await namespace_functions(session, repository.id, list(everything))
    assert kinds == {"net/send.cpp::net::Send": "function"}


async def test_an_inline_body_in_a_header_keeps_its_own_callers(session, repository) -> None:
    await _add_namespace_function(session, repository)
    session.add(
        GraphEdge(
            repository_id=repository.id, source_node_id="net/other.cpp::Relay::Send",
            target_node_id="net/send.h::Send", edge_type="calls", confidence=0.93,
        )
    )  # fmt: skip
    await session.flush()
    card = await _resolve_one_target(
        session, repository, "net/send.h::Send", {"callers"}, True, exclude_spec=None
    )
    assert [row["symbol_id"] for row in card["callers"]] == ["net/other.cpp::Relay::Send"]
