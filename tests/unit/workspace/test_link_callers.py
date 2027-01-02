"""A link names every function of its file that makes the call."""

from __future__ import annotations

from dataclasses import replace

from repowise.core.workspace.breaking_change import _resolve_impacted
from repowise.core.workspace.contract_places import PLACES_KEY
from repowise.core.workspace.contracts import Contract, ContractLink
from repowise.core.workspace.matching import annotate_consumer_targets, match_contracts
from repowise.core.workspace.matching.common import MatchState
from repowise.core.workspace.origins import LinkStrategy
from repowise.server.mcp_server._enrichment import CrossRepoEnricher

ROUTE = "http::PATCH::/settings"


def _contract(role: str, symbol: str | None, route: str = ROUTE, **meta: object) -> Contract:
    repo, file = ("api", "routes.py") if role == "provider" else ("web", "client.ts")
    return Contract(
        repo=repo,
        contract_id=route,
        contract_type="http",
        role=role,
        file_path=file,
        symbol_name="x",
        confidence=0.9,
        symbol_id=f"{file}::{symbol}" if symbol else None,
        meta=dict(meta),
    )


def _link(*consumers: Contract) -> ContractLink:
    contracts = [_contract("provider", "patch"), *consumers]
    annotate_consumer_targets(contracts, None)
    (link,) = match_contracts(contracts)
    return link


def test_a_file_has_one_link_that_names_each_caller_once() -> None:
    calls = [_contract("consumer", name) for name in ("save", "reset", "save", None, "reset")]
    link = _link(*calls)
    assert link.consumer_symbol_id == "client.ts::save"
    assert link.more_consumer_symbol_ids == ["client.ts::reset"]
    assert ContractLink.from_dict(link.to_dict()) == link


def test_a_link_keeps_the_lines_of_the_calls_it_reaches() -> None:
    calls = [replace(_contract("consumer", "save"), line=line) for line in (4, 9)]
    other = replace(_contract("consumer", "save", host="vendor.example.com"), line=12)
    assert _link(*calls, other).consumer_lines == [4, 9]


def test_a_link_with_one_caller_stores_no_list() -> None:
    assert "more_consumer_symbol_ids" not in _link(_contract("consumer", "save")).to_dict()


def test_the_further_places_of_a_row_are_callers() -> None:
    places = [{"line": 9, "verb": "read", "symbol_id": "client.ts::reset"}]
    link = _link(replace(_contract("consumer", "save", **{PLACES_KEY: places}), line=4))
    assert link.consumer_lines == [4, 9]
    assert link.more_consumer_symbol_ids == ["client.ts::reset"]


def test_a_broken_route_names_each_caller() -> None:
    link = _link(_contract("consumer", "save"), _contract("consumer", "reset"))
    (consumer,) = _resolve_impacted(ROUTE, {ROUTE: [link]}, {})
    assert consumer.to_dict()["symbol_id"] == "client.ts::save"
    assert consumer.to_dict()["more_symbol_ids"] == ["client.ts::reset"]


def test_a_broken_route_names_the_callers_of_each_link() -> None:
    links = [_link(_contract("consumer", name)) for name in ("save", "reset", "save")]
    (consumer,) = _resolve_impacted(ROUTE, {ROUTE: links}, {})
    assert (consumer.symbol_id, consumer.more_symbol_ids) == (
        "client.ts::save",
        ["client.ts::reset"],
    )


def test_a_call_that_reaches_another_route_of_the_file_is_no_caller() -> None:
    state = MatchState.build([])
    for name, route in (("save", "http::GET::/v1/orders"), ("reset", "http::GET::/v2/orders")):
        state.add(
            _contract("consumer", name),
            _contract("provider", "x", route),
            LinkStrategy.GATEWAY_ROUTE,
        )
    (link,) = state.links
    assert link.more_consumer_symbol_ids == []


def test_two_spellings_of_a_route_keep_their_own_functions() -> None:
    save = replace(_contract("consumer", "save"), line=4)
    reset = replace(_contract("consumer", "reset", "http::PATCH::/Settings/"), line=9)
    contracts = [_contract("provider", "patch"), save, reset]
    annotate_consumer_targets(contracts, None)
    (link,) = (lk.to_dict() for lk in match_contracts(contracts))
    stored = {"contracts": [c.to_dict() for c in contracts], "contract_links": [link]}
    sites = CrossRepoEnricher.from_data(contracts=stored).link_sites(link, "consumer")
    assert sites == {4: "client.ts::save", 9: "client.ts::reset"}


def test_a_call_read_with_less_confidence_is_no_caller_of_a_surer_link() -> None:
    weaker = replace(_contract("consumer", "reset"), confidence=0.6)
    assert _link(_contract("consumer", "save"), weaker).more_consumer_symbol_ids == []


def test_a_lone_model_gives_its_link_no_call_line() -> None:
    state = MatchState.build([])
    model = replace(_contract("consumer", "Order"), line=3)
    state.add(model, _contract("provider", "x"), LinkStrategy.SHARED_TABLE)
    assert state.links[0].consumer_lines == []


def test_a_model_that_declares_the_table_is_no_caller() -> None:
    state = MatchState.build([])
    for name, strategy in (("save", LinkStrategy.EXACT_ID), ("Order", LinkStrategy.SHARED_TABLE)):
        state.add(_contract("consumer", name), _contract("provider", "x"), strategy)
    (link,) = state.links
    assert link.more_consumer_symbol_ids == []


def test_a_caller_on_weaker_evidence_is_not_joined_to_an_exact_one() -> None:
    exact, candidate = (_link(_contract("consumer", name)) for name in ("save", "reset"))
    candidate.match_type = "candidate"
    weaker = replace(exact, consumer_symbol_id="client.ts::undo", confidence=exact.confidence - 0.1)
    (consumer,) = _resolve_impacted(ROUTE, {ROUTE: [exact, candidate, weaker]}, {})
    assert consumer.more_symbol_ids == []
