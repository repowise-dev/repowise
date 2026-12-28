"""A repo keeps the links inside it when a repo that serves the same ids sits beside it."""

from __future__ import annotations

import pytest

from repowise.core.workspace.contracts import Contract
from repowise.core.workspace.diagnostics import UnmatchedReason, build_diagnostics
from repowise.core.workspace.matching import annotate_consumer_targets, run_matching
from repowise.core.workspace.matching.common import AMBIGUOUS_PROVIDER
from repowise.core.workspace.origins import LinkStrategy


def _c(repo: str, service: str, role: str, contract_id: str, **meta) -> Contract:
    kind = contract_id.partition("::")[0]
    return Contract(
        repo=repo,
        contract_id=contract_id,
        contract_type=kind,
        role=role,
        file_path=f"{service}/{role}{'.proto' if meta.get('source') == 'proto' else '.go'}",
        symbol_name="x",
        confidence=0.9,
        meta=meta,
        service=service,
    )


def _links(contracts: list[Contract], bases: dict[str, str] | None = None) -> set[tuple[str, str]]:
    """Each link as ``(consumer repo/file, provider repo/file)``."""
    annotate_consumer_targets(contracts, bases)
    return {
        (f"{lk.consumer_repo}/{lk.consumer_file}", f"{lk.provider_repo}/{lk.provider_file}")
        for lk in run_matching(contracts).links
    }


def _shop(repo: str, package: str, *, coded: bool = True) -> list[Contract]:
    """A checkout that calls a cart, both in *repo*, with the proto in ``pb``."""
    server = [_c(repo, "cart", "provider", "grpc::CartService/*")] if coded else []
    return [
        *server,
        _c(repo, "pb", "provider", f"grpc::{package}.CartService/AddItem", source="proto"),
        _c(repo, "checkout", "consumer", "grpc::CartService/*"),
    ]


@pytest.mark.parametrize(
    ("called", "served", "meta"),
    [
        ("/cart", "/cart", {}),
        ("/cart", "/cart", {"base_stripped": True, "base_token": "CART_URL"}),
        ("/api/v1/cart", "/v1/cart", {}),
        ("/cart/items/{param}", "/cart/{param}/{param}", {}),
    ],
    ids=["exact", "unresolved base", "prefix stripped", "param segment"],
)
def test_a_route_of_the_own_repo_wins(called: str, served: str, meta: dict) -> None:
    contracts = [
        _c("a", "cart", "provider", f"http::GET::{served}"),
        _c("b", "cart", "provider", f"http::GET::{served}"),
        _c("a", "web", "consumer", f"http::GET::{called}", **meta),
    ]
    assert _links(contracts) == {("a/web/consumer.go", "a/cart/provider.go")}
    assert AMBIGUOUS_PROVIDER not in contracts[2].meta


_OTHER = ("a/web/consumer.go", "b/orders/provider.go")


def _orders(*own: tuple[str, str], **meta) -> list[Contract]:
    """``web`` in *a* calls ``/orders``: *b* serves it word for word, *a* serves *own*."""
    return [
        _c("b", "orders", "provider", "http::GET::/orders"),
        *(_c("a", service, "provider", f"http::GET::{path}") for service, path in own),
        _c("a", "web", "consumer", "http::GET::/orders", **meta),
    ]


def test_the_own_repo_wins_with_a_mount_prefix_the_call_does_not_show() -> None:
    """Pins the known risk: a call meant for *b*'s ``/orders`` would read the same."""
    contracts = _orders(("orders", "/api/orders"))
    assert _links(contracts) == {("a/web/consumer.go", "a/orders/provider.go")}
    (link,) = run_matching(contracts).links
    assert link.strategy is LinkStrategy.PREFIX_STRIPPED


@pytest.mark.parametrize(
    "own",
    [
        [("orders", "/api/v1/orders"), ("billing", "/api/v1/orders")],
        [("orders", "/api/v1/orders"), ("web", "/api/v1/orders")],
        [("web", "/api/v1/orders")],
        [("orders", "/shop/orders")],
        [("orders", "/{param}/orders")],
    ],
    ids=[
        "two services",
        "another service and its own",
        "its own service",
        "not a mount prefix",
        "a parameter in front",
    ],
)
def test_the_exact_route_wins_without_one_prefixed_route_elsewhere_in_the_repo(own: list) -> None:
    assert _links(_orders(*own)) == {_OTHER}


@pytest.mark.parametrize(
    ("meta", "bases"),
    [
        ({"client": "fetch"}, None),
        ({"base_token": "API_URL"}, None),
        ({"host_prefix": "orders-"}, None),
        ({"host": "orders-api"}, {"orders-api": "b"}),
    ],
    ids=["native fetch", "unread base", "part of a host", "mapped host"],
)
def test_a_call_that_says_where_it_goes_keeps_the_exact_route(meta: dict, bases) -> None:
    assert _links(_orders(("orders", "/api/orders"), **meta), bases) == {_OTHER}


@pytest.mark.parametrize("own", ["/api/v1/orders", "/rest/orders", "/orders"])
def test_a_route_that_is_not_the_whole_call_behind_a_prefix_does_not_win(own: str) -> None:
    contracts = [
        _c("b", "orders", "provider", "http::GET::/api/v2/orders"),
        _c("a", "orders", "provider", f"http::GET::{own}"),
        _c("a", "web", "consumer", "http::GET::/api/v2/orders"),
    ]
    assert _links(contracts) == {_OTHER}


def test_a_call_its_own_service_serves_is_not_moved_to_a_prefixed_route() -> None:
    contracts = _orders(("web", "/orders"), ("orders", "/api/orders"))
    before = _links([c for c in contracts if c.contract_id != "http::GET::/api/orders"])
    assert _links(contracts) == before


def test_a_mapped_target_beats_the_own_repo() -> None:
    contracts = [
        _c("a", "cart", "provider", "http::GET::/cart"),
        _c("b", "cart", "provider", "http::GET::/cart"),
        _c("a", "web", "consumer", "http::GET::/cart", host="cart-api"),
    ]
    assert _links(contracts, {"cart-api": "b"}) == {("a/web/consumer.go", "b/cart/provider.go")}


@pytest.mark.parametrize("coded", [True, False], ids=["server read", "server not read"])
def test_two_shops_with_one_service_name_stay_apart(coded: bool) -> None:
    a, b = _shop("a", "hipster"), _shop("b", "demo", coded=coded)
    alone = _links(a) | _links(b)
    assert len(alone) == 2
    assert _links(a + b) == alone


def test_a_service_of_another_package_does_not_serve_a_call_of_its_own_service() -> None:
    own = [
        _c("a", "ad", "provider", "grpc::AdService/*"),
        _c("a", "pb", "provider", "grpc::hipster.AdService/GetAds", source="proto"),
        _c("a", "ad", "consumer", "grpc::AdService/*"),
    ]
    other = [
        _c("b", "ad", "provider", "grpc::AdService/*"),
        _c("b", "pb", "provider", "grpc::demo.AdService/GetAds", source="proto"),
    ]
    assert _links(own + other) == set()
    diagnostics = build_diagnostics(own + other, [])
    assert diagnostics.unmatched_consumers == []
    assert [c.reason for c in diagnostics.in_service_consumers] == [UnmatchedReason.INTERNAL_ONLY]


@pytest.mark.parametrize("server_has_proto", [True, False])
def test_a_proto_the_caller_keeps_does_not_hide_the_server(server_has_proto: bool) -> None:
    contracts = [
        _c("web", "pb", "provider", "grpc::shop.Payments/Charge", source="proto"),
        _c("web", "app", "consumer", "grpc::Payments/*"),
        _c("pay", "api", "provider", "grpc::Payments/*"),
    ]
    if server_has_proto:
        contracts.append(_c("pay", "pb", "provider", "grpc::shop.Payments/Charge", source="proto"))
    assert _links(contracts) == {("web/app/consumer.go", "pay/api/provider.go")}


def test_two_packages_of_one_repo_leave_the_stub_name_open() -> None:
    contracts = [
        _c("a", "v1", "provider", "grpc::shop.v1.Cart/Add", source="proto"),
        _c("a", "v2", "provider", "grpc::shop.v2.Cart/Add", source="proto"),
        _c("a", "web", "consumer", "grpc::Cart/*"),
    ]
    assert {provider for _, provider in _links(contracts)} == {
        "a/v1/provider.proto",
        "a/v2/provider.proto",
    }


def test_a_wildcard_route_of_the_own_repo_beats_the_same_route_elsewhere() -> None:
    contracts = [
        _c("a", "cart", "provider", "http::*::/cart"),
        _c("b", "cart", "provider", "http::GET::/cart"),
        _c("a", "web", "consumer", "http::GET::/cart"),
    ]
    assert _links(contracts) == {("a/web/consumer.go", "a/cart/provider.go")}


def test_a_more_literal_route_elsewhere_does_not_take_the_call() -> None:
    contracts = [
        _c("a", "cart", "provider", "http::GET::/cart/{param}/{param}"),
        _c("b", "cart", "provider", "http::GET::/cart/items/{param}"),
        _c("a", "web", "consumer", "http::GET::/cart/items/7"),
    ]
    assert _links(contracts) == {("a/web/consumer.go", "a/cart/provider.go")}


def test_a_stub_of_no_known_package_links_to_neither_of_two_servers() -> None:
    contracts = [
        _c("web", "app", "consumer", "grpc::Pay/*"),
        _c("pay", "api", "provider", "grpc::Pay/*"),
        _c("pay", "pb", "provider", "grpc::shop.Pay/Charge", source="proto"),
        _c("other", "api", "provider", "grpc::Pay/*"),
    ]
    assert _links(contracts) == set()
    assert contracts[0].meta[AMBIGUOUS_PROVIDER] is True


def test_a_repo_that_registers_a_service_keeps_the_links_to_its_proto() -> None:
    contracts = [
        _c("auth", "pb", "provider", "grpc::auth.Auth/Logout", source="proto"),
        _c("auth", "api", "provider", "grpc::Auth/Login"),
        _c("web", "app", "consumer", "grpc::Auth/*"),
    ]
    assert {provider for _, provider in _links(contracts)} == {
        "auth/pb/provider.proto",
        "auth/api/provider.go",
    }
