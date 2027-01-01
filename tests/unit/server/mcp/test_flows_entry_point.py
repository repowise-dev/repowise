"""get_execution_flows(entry_point=...) resolves names the way get_symbol does."""

from __future__ import annotations

from datetime import UTC, datetime
from itertools import pairwise

import pytest

from repowise.core.persistence.models import (
    GraphEdge,
    GraphNode,
    StatementSiteRow,
    StatementSitesStamp,
)
from repowise.core.workspace.contracts import (
    INDEXED_KEY,
    Contract,
    ContractStore,
    write_contract_store,
)
from repowise.core.workspace.repo_contracts import repo_contracts_path
from repowise.server.mcp_server import _state, embed
from repowise.server.mcp_server._enrichment import CrossRepoEnricher

_SYMBOL_ID = "src/auth/service.py::AuthService"


@pytest.fixture
async def symbol_node(setup_mcp, session, repo_id):
    session.add(
        GraphNode(
            id="gn-sym",
            repository_id=repo_id,
            node_id=_SYMBOL_ID,
            node_type="symbol",
            name="AuthService",
            kind="class",
            file_path="src/auth/service.py",
            language="python",
            created_at=datetime.now(UTC),
        )
    )
    await session.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize("entry_point", [_SYMBOL_ID, "AuthService", "service.py::AuthService"])
async def test_entry_point_resolves_ids_and_names(symbol_node, entry_point):
    from repowise.server.mcp_server.tool_flows import get_execution_flows

    result = await get_execution_flows(entry_point=entry_point)

    assert "error" not in result
    assert result["flows"][0]["entry_point"] == _SYMBOL_ID


@pytest.mark.asyncio
async def test_unknown_entry_point_still_reports_not_found(symbol_node):
    from repowise.server.mcp_server.tool_flows import get_execution_flows

    result = await get_execution_flows(entry_point="NoSuchThing")

    assert result["error"] == "Symbol not found: 'NoSuchThing'"


@pytest.mark.asyncio
async def test_trace_follows_the_callee_that_calls_more_when_edges_are_equally_sure(
    symbol_node, session, repo_id
):
    from repowise.server.mcp_server.tool_flows import get_execution_flows

    receipt, to_pay = "src/shop/receipt.py::receipt", "src/shop/prices.py::to_pay"
    calls = [(_SYMBOL_ID, "src/shop/cart.py::Cart"), (_SYMBOL_ID, receipt), (receipt, to_pay)]
    session.add_all(
        GraphEdge(
            repository_id=repo_id,
            source_node_id=caller,
            target_node_id=callee,
            edge_type="calls",
            confidence=0.93,
            resolution_origin="type_engine",
            created_at=datetime.now(UTC),
        )
        for caller, callee in calls
    )
    await session.commit()

    result = await get_execution_flows(entry_point=_SYMBOL_ID)

    assert result["flows"][0]["trace"] == [_SYMBOL_ID, receipt, to_pay]


async def _effects(entry_point: str = _SYMBOL_ID) -> dict:
    from repowise.server.mcp_server.tool_flows import get_execution_flows

    result = await get_execution_flows(entry_point=entry_point)
    return result["flows"][0]["effects"]


def _store(repo: str, *, indexed: str = "1") -> ContractStore:
    call = Contract(
        repo=repo,
        contract_id="http::GET::/users",
        contract_type="http",
        role="consumer",
        file_path="src/auth/service.py",
        symbol_name="get",
        confidence=0.9,
        line=7,
        symbol_id=_SYMBOL_ID,
        origin="client_call",
    )
    return ContractStore(contracts=[call], repo_provenance={repo: {INDEXED_KEY: indexed}})


async def test_effects_without_a_contract_file_say_calls_were_not_read(
    symbol_node, session, repo_id
):
    session.add(StatementSitesStamp(repository_id=repo_id, fingerprint="f"))
    session.add(
        StatementSiteRow(
            repository_id=repo_id,
            ordinal=0,
            file_path="src/auth/service.py",
            line=9,
            channel="sql",
            target="table",
            name="users",
            verb="select",
            via="model",
            symbol_id=_SYMBOL_ID,
        )
    )
    await session.commit()

    block = await _effects()

    assert block["rows"] == [
        {"effect": "reads", "ref": "data::users", "line": 9, "read_from": "model"}
    ]
    assert "repowise update" in block["not_read"]["requests_and_messages"]
    assert "database" not in block["not_read"]


async def test_effects_leave_a_stored_file_unread_once_the_setting_is_off(symbol_node, tmp_path):
    path = repo_contracts_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_contract_store(_store("test-repo"), path)
    path.with_name("config.yaml").write_text("contracts:\n  in_repo: false\n")

    block = await _effects()

    assert not block["rows"]
    assert "contracts.in_repo is off" in block["not_read"]["requests_and_messages"]


async def test_effects_read_the_contracts_a_host_passed(symbol_node, tmp_path):
    # The host's rows win over a file in the checkout, for the block only.
    path = repo_contracts_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_contract_store(ContractStore(repo_provenance={"r": {INDEXED_KEY: "1"}}), path)

    with embed.serving(None, contracts=_store("test-repo").to_dict()):
        block = await _effects()

    assert [row["ref"] for row in block["rows"]] == ["http::GET::/users"]
    assert "requests_and_messages" not in block["not_read"]
    assert not (await _effects())["rows"]


async def test_a_host_without_contracts_is_not_told_the_setting_is_off(symbol_node):
    with embed.serving(None, contracts={}):
        block = await _effects()

    assert "given no contracts" in block["not_read"]["requests_and_messages"]


async def test_effects_read_the_repos_own_contracts(symbol_node, tmp_path):
    path = repo_contracts_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_contract_store(_store("test-repo"), path)

    block = await _effects()

    assert block["rows"] == [
        {
            "effect": "requests",
            "ref": "http::GET::/users",
            "line": 7,
            "read_from": "client_call",
        }
    ]
    assert "requests_and_messages" not in block["not_read"]
    # Never read for this index, so an empty list of tables is not "no tables".
    assert "repowise update" in block["not_read"]["database"]

    write_contract_store(_store("test-repo", indexed=""), path)
    block = await _effects()
    assert block["rows"] == []
    assert "before this repo had an index" in block["not_read"]["requests_and_messages"]


async def test_effects_name_a_table_another_function_of_the_file_used_first(symbol_node, tmp_path):
    path = repo_contracts_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    store = _store("test-repo")
    store.contracts[0] = Contract(
        repo="test-repo",
        contract_id="data::users",
        contract_type="data",
        role="consumer",
        file_path="src/auth/service.py",
        symbol_name="sql-strings:select users",
        confidence=0.9,
        line=2,
        symbol_id="src/auth/service.py::first",
        meta={
            "verb": "select",
            "places": [{"line": 9, "verb": "delete", "symbol_id": _SYMBOL_ID}],
        },
        origin="sql_string",
    )
    write_contract_store(store, path)

    (row,) = (await _effects())["rows"]

    assert (row["effect"], row["ref"], row["line"]) == ("writes", "data::users", 9)


async def test_effects_take_only_this_repos_workspace_rows(symbol_node, monkeypatch):
    """Symbol ids are repo-relative, so a namesake in another repo must not answer."""
    from repowise.server.mcp_server._helpers import _resolve_repo_context

    alias = (await _resolve_repo_context(None)).alias
    mine, other = _store(alias), _store("other")
    other.contracts[0].contract_id = "http::GET::/not-mine"
    store = ContractStore(
        contracts=[*other.contracts, *mine.contracts],
        repo_provenance={**mine.repo_provenance, **other.repo_provenance},
    )
    monkeypatch.setattr(
        _state, "_cross_repo_enricher", CrossRepoEnricher.from_data(contracts=store.to_dict())
    )

    assert [row["ref"] for row in (await _effects())["rows"]] == ["http::GET::/users"]


async def test_the_default_answer_has_no_effects(symbol_node, session, repo_id):
    from repowise.server.mcp_server.tool_flows import get_execution_flows

    result = await get_execution_flows()

    assert all("effects" not in flow for flow in result["flows"])


@pytest.mark.asyncio
async def test_a_trace_names_its_guessed_hops(symbol_node, session, repo_id):
    from repowise.server.mcp_server.tool_flows import get_execution_flows

    steps = [_SYMBOL_ID, "src/auth/store.py::load", "src/auth/db.py::read"]
    for i, (source, target) in enumerate(pairwise(steps)):
        session.add(
            GraphNode(
                id=f"gn-step-{i}",
                repository_id=repo_id,
                node_id=target,
                node_type="symbol",
                name=target.split("::")[1],
                kind="function",
                file_path=target.split("::")[0],
                language="python",
                created_at=datetime.now(UTC),
            )
        )
        session.add(
            GraphEdge(
                id=f"ge-step-{i}",
                repository_id=repo_id,
                source_node_id=source,
                target_node_id=target,
                edge_type="calls",
                confidence=0.9,
                resolution_origin=("import_scoped", "receiver_global")[i],
                created_at=datetime.now(UTC),
            )
        )
    await session.commit()

    [flow] = (await get_execution_flows(entry_point=_SYMBOL_ID))["flows"]
    assert flow["trace"] == steps
    assert [flow["trace_via"][i] for i in flow["guessed_hops"]] == ["receiver_global"]
