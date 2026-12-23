"""Symbol-id targets in get_blast_radius, and the enricher indexes behind them."""

from __future__ import annotations

import contextlib
import json
from pathlib import Path

import pytest

from repowise.core.workspace.contracts import Contract, ContractLink
from repowise.core.workspace.cross_repo import CrossRepoOverlay
from repowise.core.workspace.system_graph import build_system_graph
from repowise.server.mcp_server import _state
from repowise.server.mcp_server._enrichment import CrossRepoEnricher
from repowise.server.mcp_server.tool_blast_radius import (
    _SYMBOL_CONSUMER_LIMIT,
    get_blast_radius,
)


def _enricher(tmp_path: Path, contracts, links, boundaries=None) -> CrossRepoEnricher:
    graph = build_system_graph(
        contracts, links, CrossRepoOverlay(), boundaries or {}, generated_at="t"
    )
    (tmp_path / "system_graph.json").write_text(json.dumps(graph.to_dict()), encoding="utf-8")
    (tmp_path / "contracts.json").write_text(
        json.dumps(
            {
                "contracts": [c.to_dict() for c in contracts],
                "contract_links": [lk.to_dict() for lk in links],
            }
        ),
        encoding="utf-8",
    )
    return CrossRepoEnricher(
        tmp_path / "cross_repo_edges.json",
        contracts_path=tmp_path / "contracts.json",
        system_graph_path=tmp_path / "system_graph.json",
    )


@contextlib.contextmanager
def _in_workspace(enricher: CrossRepoEnricher):
    prev_registry = _state._registry
    prev_enricher = _state._cross_repo_enricher
    _state._registry = object()
    _state._cross_repo_enricher = enricher
    try:
        yield
    finally:
        _state._registry = prev_registry
        _state._cross_repo_enricher = prev_enricher


def _provider(
    *,
    repo: str = "backend",
    contract_id: str = "code::@acme/types::Order",
    file_path: str = "src/types.ts",
    name: str = "Order",
    service: str | None = None,
    symbol_id: str | None = None,
) -> Contract:
    return Contract(
        repo=repo,
        contract_id=contract_id,
        contract_type="code",
        role="provider",
        file_path=file_path,
        symbol_name=name,
        confidence=0.9,
        service=service,
        symbol_id=symbol_id or f"{file_path}::{name}",
    )


def _consumer(
    *,
    repo: str = "frontend",
    contract_id: str = "code::@acme/types::Order",
    file_path: str = "src/api.ts",
    service: str | None = None,
) -> Contract:
    return Contract(
        repo=repo,
        contract_id=contract_id,
        contract_type="code",
        role="consumer",
        file_path=file_path,
        symbol_name="@acme/types:Order",
        confidence=0.9,
        service=service,
    )


def _link(provider: Contract, consumer: Contract) -> ContractLink:
    return ContractLink(
        contract_id=provider.contract_id,
        contract_type="code",
        match_type="exact",
        confidence=0.9,
        provider_repo=provider.repo,
        provider_file=provider.file_path,
        provider_symbol=provider.symbol_name,
        provider_service=provider.service,
        consumer_repo=consumer.repo,
        consumer_file=consumer.file_path,
        consumer_symbol=consumer.symbol_name,
        consumer_service=consumer.service,
        provider_symbol_id=provider.symbol_id,
    )


@pytest.mark.asyncio
async def test_a_consumer_symbol_is_not_a_publisher(tmp_path: Path):
    """A call site names a contract it consumes; it publishes no downstream."""
    provider = _provider()
    consumer = _consumer()
    consumer.symbol_id = "src/api.ts::useOrder"
    with _in_workspace(_enricher(tmp_path, [provider, consumer], [])):
        result = await get_blast_radius(["src/api.ts::useOrder"])
    assert result["unresolved_targets"] == ["src/api.ts::useOrder"]
    assert result["targets"] == []
    assert "symbol_targets" not in result


@pytest.mark.asyncio
async def test_an_ambiguous_symbol_id_says_so(tmp_path: Path):
    """Symbol ids are repo-relative, so one id can name two published symbols."""
    contracts = [
        _provider(
            repo=repo,
            contract_id=f"code::@acme/{repo}::main",
            file_path="src/index.ts",
            name="main",
        )
        for repo in ("api", "worker")
    ]
    with _in_workspace(_enricher(tmp_path, contracts, [])):
        result = await get_blast_radius(["src/index.ts::main"])
    block = result["symbol_targets"][0]
    assert block["ambiguous_in_repos"] == ["api", "worker"]
    assert block["nodes"] == ["api", "worker"]
    assert result["targets"] == ["api", "worker"]


@pytest.mark.asyncio
async def test_symbol_consumers_are_capped_and_counted(tmp_path: Path):
    over = _SYMBOL_CONSUMER_LIMIT + 4
    provider = _provider()
    consumers = [_consumer(file_path=f"src/api{i}.ts") for i in range(over)]
    links = [_link(provider, c) for c in consumers]
    with _in_workspace(_enricher(tmp_path, [provider, *consumers], links)):
        result = await get_blast_radius(["src/types.ts::Order"])
    block = result["symbol_targets"][0]
    assert len(block["consumers"]) == _SYMBOL_CONSUMER_LIMIT
    assert block["consumer_count"] == over
    assert block["consumers_truncated"] == 4
    # The summary reports the true count, not the capped list's length.
    assert f"{over} consumer(s) across the contract links" in result["summary"]


@pytest.mark.asyncio
async def test_a_service_scoped_symbol_resolves_to_its_service_node(tmp_path: Path):
    """Graph nodes come from service boundaries, not from ``Contract.service``."""
    from repowise.core.workspace.extractors.service_boundary import ServiceBoundary

    provider = _provider(file_path="packages/types/src/types.ts", service="packages/types")
    consumer = _consumer(file_path="app/src/api.ts", service="app")
    boundaries = {
        "backend": [ServiceBoundary(service_path="packages/types", service_name="types")],
        "frontend": [ServiceBoundary(service_path="app", service_name="app")],
    }
    enricher = _enricher(tmp_path, [provider, consumer], [_link(provider, consumer)], boundaries)
    with _in_workspace(enricher):
        result = await get_blast_radius(["packages/types/src/types.ts::Order"])
    assert result["symbol_targets"][0]["nodes"] == ["backend::packages/types"]
    assert result["targets"] == ["backend::packages/types"]
    assert {n["id"] for n in result["impacted"]} == {"frontend::app"}


@pytest.mark.asyncio
async def test_a_stale_contract_service_does_not_invent_a_node(tmp_path: Path):
    """``Contract.service`` naming no node falls back to the repo node."""
    provider = _provider(file_path="src/types.ts", service="packages/gone")
    with _in_workspace(_enricher(tmp_path, [provider], [])):
        result = await get_blast_radius(["src/types.ts::Order"])
    assert result["symbol_targets"][0]["nodes"] == ["backend"]
    assert result["unresolved_targets"] == []


@pytest.mark.asyncio
async def test_a_symbol_target_alongside_a_node_target_keeps_both(tmp_path: Path):
    provider = _provider()
    consumer = _consumer()
    with _in_workspace(_enricher(tmp_path, [provider, consumer], [_link(provider, consumer)])):
        result = await get_blast_radius(["frontend", "src/types.ts::Order"])
    assert result["targets"] == ["backend", "frontend"]
    assert [b["symbol_id"] for b in result["symbol_targets"]] == ["src/types.ts::Order"]


@pytest.mark.asyncio
async def test_a_repeated_symbol_target_is_reported_once(tmp_path: Path):
    provider = _provider()
    consumer = _consumer()
    with _in_workspace(_enricher(tmp_path, [provider, consumer], [_link(provider, consumer)])):
        result = await get_blast_radius(["src/types.ts::Order", "src/types.ts::Order"])
    assert len(result["symbol_targets"]) == 1
    assert "1 symbol target(s) have 1 consumer(s)" in result["summary"]


@pytest.mark.asyncio
async def test_a_nested_symbol_id_resolves(tmp_path: Path):
    """The three-segment form the parser mints for a method on a class."""
    provider = _provider(
        contract_id="http::GET::/users",
        file_path="UsersController.cs",
        name="aspnet:GET /users",
        symbol_id="UsersController.cs::UsersController::GetUsers",
    )
    with _in_workspace(_enricher(tmp_path, [provider], [])):
        result = await get_blast_radius(["UsersController.cs::UsersController::GetUsers"])
    assert result["targets"] == ["backend"]
    assert result["symbol_targets"][0]["nodes"] == ["backend"]


def test_enricher_symbol_indexes_survive_a_reload(tmp_path: Path):
    """reload() runs in the job executor; a missed reset would double every row."""
    provider = _provider()
    consumer = _consumer()
    enricher = _enricher(tmp_path, [provider, consumer], [_link(provider, consumer)])
    assert len(enricher.get_contracts_for_symbol("src/types.ts::Order")) == 1
    enricher.reload()
    assert len(enricher.get_contracts_for_symbol("src/types.ts::Order")) == 1
    assert len(enricher.get_contract_links_by_provider_symbol("src/types.ts::Order")) == 1
    assert enricher.get_contracts_for_symbol("nope.ts::Nope") == []


@pytest.mark.asyncio
async def test_a_consumer_row_names_the_tests_that_guard_it(tmp_path: Path):
    """Without an open consumer index the link is reported, never dropped."""
    provider = _provider()
    consumer = _consumer()
    with _in_workspace(_enricher(tmp_path, [provider, consumer], [_link(provider, consumer)])):
        result = await get_blast_radius(["src/types.ts::Order"])
    block = result["symbol_targets"][0]
    tests = block["consumers"][0]["tests"]
    assert tests["state"] == "unresolved"
    assert tests["unresolved_reason"] == "no_index"
    assert tests["tests_to_run"] == []
    assert block["tests_summary"] == "tests to run: 0 across 1 consumer(s), 1 unresolved"


@pytest.mark.asyncio
async def test_no_tests_block_when_the_symbol_has_no_consumers(tmp_path: Path):
    """No link means no join to run, so the row carries no empty promise."""
    provider = _provider(file_path="src/types.ts", service="packages/gone")
    with _in_workspace(_enricher(tmp_path, [provider], [])):
        result = await get_blast_radius(["src/types.ts::Order"])
    block = result["symbol_targets"][0]
    assert block["consumers"] == []
    assert "tests_summary" not in block


@pytest.mark.asyncio
async def test_a_caller_supplies_the_test_join(tmp_path: Path):
    """The payload builder runs over any enricher and any join, outside the tool."""
    from repowise.core.workspace.test_impact import WorkspaceTestImpactResult
    from repowise.server.mcp_server.tool_blast_radius import blast_radius_payload

    provider = _provider()
    consumer = _consumer()
    enricher = _enricher(tmp_path, [provider, consumer], [_link(provider, consumer)])
    asked: list[dict] = []

    async def join(changed_by_repo):
        asked.append(dict(changed_by_repo))
        return WorkspaceTestImpactResult(summary={"reason": "no_matching_links"})

    payload = await blast_radius_payload(
        enricher, enricher.get_system_graph(), ["src/types.ts::Order"], tests_for=join
    )
    assert asked == [{"backend": ["src/types.ts"]}]
    assert payload["symbol_targets"][0]["consumers"][0]["tests"]["state"] == "none"
    assert "_meta" not in payload
    with _in_workspace(enricher):
        tool = await get_blast_radius(["src/types.ts::Order"])
    assert set(tool) - set(payload) == {"_meta"}


@pytest.mark.asyncio
@pytest.mark.parametrize("bound", [True, False])
async def test_a_registering_function_keeps_its_routes_and_consumers(
    tmp_path: Path, bound: bool
) -> None:
    """The same answer whether the routes are bound to it or only name it as registering them."""
    target = "api/transport.go::MakeHTTPHandler"
    providers = [
        _provider(contract_id=f"code::{n}", file_path="api/transport.go", name=n, symbol_id=target)
        for n in ("list", "create")
    ]
    consumers = [_consumer(contract_id=p.contract_id) for p in providers]
    if not bound:
        for provider in providers:
            provider.symbol_id, provider.meta = None, {"registered_in": target}
    links = [_link(p, c) for p, c in zip(providers, consumers, strict=True)]
    with _in_workspace(_enricher(tmp_path, [*providers, *consumers], links)):
        result = await get_blast_radius([target])
    [block] = result["symbol_targets"]
    assert block["contract_ids"] == ["code::create", "code::list"]
    assert [c["contract_id"] for c in block["consumers"]] == ["code::list", "code::create"]
    assert block.get("relation") == (None if bound else "registers")
    assert not result.get("unresolved_targets")


def test_a_handler_id_wins_over_the_function_that_registers_it(tmp_path: Path) -> None:
    provider, consumer = _provider(symbol_id="src/types.ts::handler"), _consumer()
    provider.meta = {"registered_in": "src/types.ts::setup"}
    enricher = _enricher(tmp_path, [provider, consumer], [_link(provider, consumer)])
    assert enricher.get_contracts_for_symbol("src/types.ts::setup") == []
    assert enricher.get_contract_links_by_provider_symbol("src/types.ts::setup") == []
    assert len(enricher.get_contract_links_by_provider_symbol("src/types.ts::handler")) == 1


def test_a_malformed_registrar_is_skipped(tmp_path: Path) -> None:
    provider = _provider()
    link = _link(provider, _consumer()).to_dict() | {"provider_symbol_id": None}
    row = provider.to_dict() | {"symbol_id": None}
    metas = ("x", [1], {"registered_in": ["a"]}, {"registered_in": "src/types.ts::setup"})
    path = tmp_path / "contracts.json"
    path.write_text(
        json.dumps({"contracts": [row | {"meta": m} for m in metas], "contract_links": [link]}),
        encoding="utf-8",
    )
    enricher = CrossRepoEnricher(None, contracts_path=path)
    assert len(enricher.get_contract_links_by_provider_symbol("src/types.ts::setup")) == 1
