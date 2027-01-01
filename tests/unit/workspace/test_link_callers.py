"""A link names every function of its file that makes the call."""

from __future__ import annotations

from repowise.core.workspace.breaking_change import _resolve_impacted
from repowise.core.workspace.contract_places import PLACES_KEY
from repowise.core.workspace.contracts import Contract, ContractLink
from repowise.core.workspace.matching import annotate_consumer_targets, match_contracts

ROUTE = "http::PATCH::/settings"


def _contract(role: str, symbol: str | None, **meta: object) -> Contract:
    repo, file = ("api", "routes.py") if role == "provider" else ("web", "client.ts")
    return Contract(
        repo=repo,
        contract_id=ROUTE,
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


def test_a_link_with_one_caller_stores_no_list() -> None:
    assert "more_consumer_symbol_ids" not in _link(_contract("consumer", "save")).to_dict()


def test_the_further_places_of_a_row_are_callers() -> None:
    places = [{"line": 9, "verb": "read", "symbol_id": "client.ts::reset"}]
    link = _link(_contract("consumer", "save", **{PLACES_KEY: places}))
    assert link.more_consumer_symbol_ids == ["client.ts::reset"]


def test_a_broken_route_names_each_caller() -> None:
    link = _link(_contract("consumer", "save"), _contract("consumer", "reset"))
    (consumer,) = _resolve_impacted(ROUTE, {ROUTE: [link]}, {})
    assert consumer.to_dict()["symbol_id"] == "client.ts::save"
    assert consumer.to_dict()["more_symbol_ids"] == ["client.ts::reset"]
