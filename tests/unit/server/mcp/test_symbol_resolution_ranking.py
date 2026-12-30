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
    body_kinds,
    match_note,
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
    # The pairing of the declaration, as an index run stores it.
    session.add(
        GraphNode(
            repository_id=repo.id, node_id="core/Gate.h::Gate::Admit", node_type="symbol",
            name="Admit", kind="method", file_path="core/Gate.h", language="cpp",
            community_meta_json='{"defined_by": "core/Gate.cpp::Gate::Admit"}',
        )
    )  # fmt: skip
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


@pytest.mark.parametrize(
    ("language", "paths"),
    [
        ("python", ("pkg/a.py", "pkg/b.py")),
        ("go", ("a/a.go", "b/b.go")),
        ("cpp", ("a/a.cpp", "b/b.cpp")),
        # A header that the other file does not include declares another function.
        ("cpp", ("a/a.h", "b/b.cpp")),
    ],
)
async def test_two_unrelated_functions_of_one_name_stay_two(session, repository, language, paths) -> None:
    for path in paths:
        for name in ("launch", f"use_{path[0]}"):
            session.add(
                WikiSymbol(
                    repository_id=repository.id, file_path=path, symbol_id=f"{path}::{name}", name=name,
                    qualified_name=name, kind="function", signature=f"{name}()", start_line=1,
                    end_line=2, language=language,
                )
            )  # fmt: skip
            session.add(
                GraphNode(
                    repository_id=repository.id, node_id=f"{path}::{name}", node_type="symbol",
                    name=name, kind="function", file_path=path, language=language,
                )
            )  # fmt: skip
        session.add(
            GraphEdge(
                repository_id=repository.id, source_node_id=f"{path}::use_{path[0]}",
                target_node_id=f"{path}::launch", edge_type="calls", confidence=0.93,
            )
        )  # fmt: skip
    await session.flush()

    rows = list(await session.scalars(select(WikiSymbol).where(WikiSymbol.name == "launch")))
    assert len(rows) == 2
    assert await body_kinds(session, repository.id, rows) == {}
    card = await _resolve_one_target(
        session, repository, "launch", {"docs", "callers"}, True, exclude_spec=None
    )
    served = card["docs"]["file_path"]
    assert [row["symbol_id"] for row in card["callers"]] == [f"{served}::use_{served[0]}"]
    (other,) = set(paths) - {served}
    assert other in str(card["docs"]["candidates"])
    for path in paths:
        card = await _resolve_one_target(
            session, repository, f"{path}::launch", {"callers"}, True, exclude_spec=None
        )
        assert [row["symbol_id"] for row in card["callers"]] == [f"{path}::use_{path[0]}"]
