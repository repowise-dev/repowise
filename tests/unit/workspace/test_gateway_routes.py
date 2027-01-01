"""Gateway routes: read from config, settled in the service-name map, applied by the matcher."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from repowise.core.build_units.services import RepoServices
from repowise.core.workspace.contracts import Contract, ContractStore
from repowise.core.workspace.cross_repo import CrossRepoOverlay
from repowise.core.workspace.links_between import build_links_index, links_between
from repowise.core.workspace.matching import annotate_consumer_targets, run_matching
from repowise.core.workspace.origins import LinkStrategy
from repowise.core.workspace.service_names import (
    GatewayRoute,
    ServiceName,
    ServiceNameMap,
    _settle_routes,
    build_service_name_map,
    service_names_fingerprint,
)
from repowise.core.workspace.service_names.base import (
    EXACT,
    PARTIAL,
    PREFIX,
    Route,
    SourceFile,
    literal_prefix,
)
from repowise.core.workspace.service_names.spring_gateway import read
from repowise.core.workspace.system_graph import build_system_graph
from tests.unit._build_units import services_at

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "service_names"


def _routes(m: ServiceNameMap) -> set[tuple[str, str, str | None, str]]:
    return {(r.gateway, r.prefix, r.upstream, r.repo) for r in m.routes}


def _read(name: str, text: str) -> list[tuple[str, Route]]:
    return [(c.name, c.route) for c in read(SourceFile(Path(name), text)) if c.route is not None]


# ---------------------------------------------------------------------------
# Sources, on real files
# ---------------------------------------------------------------------------


def test_spring_cloud_gateway_routes_strip_their_prefix() -> None:
    root = FIXTURES / "spring_pc"
    gateway, customers, vets = (
        "spring-petclinic-api-gateway",
        "spring-petclinic-customers-service",
        "spring-petclinic-vets-service",
    )
    m = build_service_name_map({a: root / a for a in (gateway, customers, vets)})
    # visits-service and genai-service are routed outside this workspace: blockers only.
    assert _routes(m) == {
        (gateway, "/api/customer", "", customers),
        (gateway, "/api/vet", "", vets),
        (gateway, "/api/visit", "", ""),
        (gateway, "/api/genai", "", ""),
    }
    [route] = [r for r in m.routes if r.repo == vets]
    assert (route.name, route.source) == ("vets-service", "spring_gateway")
    assert route.file == f"{gateway}/src/main/resources/application.yml"


def test_zuul_routes_in_a_config_server_file_belong_to_the_app_it_names() -> None:
    root = FIXTURES / "spring_pm"
    repos = ("account-service", "auth-service", "config", "gateway")
    m = build_service_name_map({a: root / a for a in repos})
    # stripPrefix: false keeps the prefix; the file sits in config, the gateway is `gateway`.
    assert _routes(m) == {
        ("gateway", "/accounts", "/accounts", "account-service"),
        ("gateway", "/uaa", "/uaa", "auth-service"),
        ("gateway", "/notifications", "/notifications", ""),
        ("gateway", "/statistics", "/statistics", ""),
    }
    # Without the gateway's own module the owner is unknown: no route, not the config repo.
    assert build_service_name_map({a: root / a for a in repos[:3]}).routes == ()


# ---------------------------------------------------------------------------
# The reader's shapes
# ---------------------------------------------------------------------------


def test_an_empty_property_does_not_take_the_next_line() -> None:
    text = (
        "spring.cloud.gateway.routes[0].id=\n"
        "spring.cloud.gateway.routes[0].uri=lb://billing\n"
        "spring.cloud.gateway.routes[0].predicates[0]=Path=/bill/**\n"
    )
    assert _read("src/main/resources/application.properties", text) == [
        ("billing", Route("/bill", "/bill"))
    ]


def test_properties_long_form_and_path_filters() -> None:
    text = "\n".join(
        [
            "spring.cloud.gateway.routes[0].uri=lb://orders",
            "spring.cloud.gateway.routes[0].predicates[0]=Path=/api/orders/**,/v2/orders/**",
            "spring.cloud.gateway.routes[0].filters[0]=StripPrefix=1",
            "spring.cloud.gateway.routes[0].filters[1]=PrefixPath=/internal",
            "spring.cloud.gateway.routes[1].uri=http://billing:8080",
            "spring.cloud.gateway.routes[1].predicates[0]=Path=/bill/**",
            r"spring.cloud.gateway.routes[1].filters[0]=RewritePath=/bill/?(?<seg>.*), /v1/$\{seg}",
        ]
    )
    assert _read("src/main/resources/application.properties", text) == [
        ("orders", Route("/api/orders", "/internal/orders")),
        ("orders", Route("/v2/orders", "/internal/orders")),
        ("billing", Route("/bill", "/v1")),
    ]


def test_rewrite_path_with_the_backslash_properties_doubles() -> None:
    text = "\n".join(
        [
            "spring.cloud.gateway.routes[0].uri=lb://billing",
            "spring.cloud.gateway.routes[0].predicates[0]=Path=/bill/**",
            r"spring.cloud.gateway.routes[0].filters[0]=RewritePath=/bill/?(?<seg>.*), /v1/$\\{seg}",
        ]
    )
    assert _read("src/main/resources/application.properties", text) == [
        ("billing", Route("/bill", "/v1"))
    ]


def test_yaml_long_form_and_routes_it_can_only_block() -> None:
    text = """
spring:
  cloud:
    gateway:
      mvc:
        routes:
          - id: users
            uri: lb:ws://users
            predicates:
              - name: Path
                args:
                  patterns: /users/**
            filters:
              - name: StripPrefix
                args:
                  parts: 1
          - {id: exact, uri: lb://a, predicates: [Path=/health]}
          - {id: all, uri: lb://b, predicates: [Path=/**]}
          - {id: deep, uri: lb://c, predicates: ["Path=/x/{y}/**"], filters: [StripPrefix=2]}
          - {id: setpath, uri: lb://d, predicates: [Path=/d/**], filters: [SetPath=/z]}
          - {id: partial, uri: lb://e, predicates: ["Path=/api/orders*"]}
          - {id: method, uri: lb://f, predicates: [Path=/f/**, Method=GET]}
          - {id: local, uri: forward:/local, predicates: [Path=/local/**]}
"""
    g = ("gateway-dev", "gateway")
    assert _read("gateway-dev.yml", text) == [
        ("users", Route("/users", "", g)),
        ("a", Route("/health", None, g)),
        ("c", Route("/x", None, g)),
        ("d", Route("/d", None, g)),
        ("e", Route("/api", None, g)),
        ("f", Route("/f", None, g)),
        ("", Route("/local", "/local", g)),  # no target: settles as a blocker
    ]


def test_zuul_defaults_and_global_prefix() -> None:
    text = """
zuul:
  prefix: /api
  strip_prefix: true
  routes:
    users: /myusers/**
    orders:
      path: /orders/**
      url: http://orders-svc:8080
      stripPrefix: false
    local:
      path: /local/**
      url: forward:/here
"""
    assert _read("src/main/resources/application.yml", text) == [
        ("users", Route("/api/myusers", "")),
        ("orders-svc", Route("/api/orders", "/orders")),
        ("", Route("/api/local", "")),
    ]


def test_which_files_name_a_gateway() -> None:
    text = "zuul:\n  routes:\n    users: /users/**\n"
    # A profile suffix is dropped; any other last word is part of the name.
    assert [r.gateway for _, r in _read("api-gateway-docker.yml", text)] == [
        ("api-gateway-docker", "api-gateway")
    ]
    assert [r.gateway for _, r in _read("api-gateway.yml", text)] == [("api-gateway",)]
    # An application file outside a module's own resources configures every app.
    assert _read("config/src/main/resources/shared/application.yml", text) == []
    assert [r.gateway for _, r in _read("gw/src/main/resources/config/application.yml", text)] == [()]


@pytest.mark.parametrize(
    ("pattern", "expected"),
    [
        ("/api/vet/**", ("/api/vet", PREFIX)),
        ("/Orders/{id}", ("/orders", PREFIX)),
        ("/health", ("/health", EXACT)),
        ("/api/orders*", ("/api", PARTIAL)),
        ("/api/v{n}/x/**", ("/api", PARTIAL)),
        ("/**", ("", PREFIX)),
    ],
)
def test_literal_prefix(pattern: str, expected: tuple[str, str]) -> None:
    assert literal_prefix(pattern) == expected


def test_a_disputed_or_unknown_route_blocks_shorter_prefixes(tmp_path: Path) -> None:
    for name, svc in (("gw", None), ("a", "svc-a"), ("b", "svc-b")):
        res = tmp_path / name / "src" / "main" / "resources"
        res.mkdir(parents=True)
        if svc:
            (res / "application.yml").write_text(f"spring:\n  application:\n    name: {svc}\n")
    gw_res = tmp_path / "gw" / "src" / "main" / "resources"
    rows = [
        ("lb://svc-a", "/api/**"),
        ("lb://svc-a", "/api/vet/**"),
        ("lb://svc-b", "/api/vet/**"),  # the same prefix, another service
        ("lb://elsewhere", "/api/pay/**"),  # a service outside the workspace
        ("lb://svc-b", "/api/visit/**"),
    ]
    (gw_res / "application.properties").write_text(
        "".join(
            f"spring.cloud.gateway.routes[{i}].uri={uri}\n"
            f"spring.cloud.gateway.routes[{i}].predicates[0]=Path={path}\n"
            for i, (uri, path) in enumerate(rows)
        )
    )
    m = build_service_name_map({n: tmp_path / n for n in ("gw", "a", "b")})
    assert _routes(m) == {
        ("gw", "/api", "/api", "a"),
        ("gw", "/api/vet", None, ""),
        ("gw", "/api/pay", "/api/pay", ""),
        ("gw", "/api/visit", "/api/visit", "b"),
    }
    assert m.route_for("gw", "/api/vet/x") is None
    assert m.route_for("gw", "/api/pay/x") is None
    assert m.route_for("gw", "/api/visit/x")[0].repo == "b"  # type: ignore[index]
    assert m.route_for("gw", "/api/other")[0].repo == "a"  # type: ignore[index]
    # Blockers draw no edge.
    edges = {lk.provider_repo for lk in run_matching([], m.routes).service_links}
    assert edges == {"a", "b"}


# ---------------------------------------------------------------------------
# What the matcher does with them
# ---------------------------------------------------------------------------


def _http(repo: str, role: str, path: str, method: str = "GET", file: str = "", **meta) -> Contract:
    return Contract(
        repo=repo,
        contract_id=f"http::{method}::{path}",
        contract_type="http",
        role=role,
        file_path=file or f"{role}.js",
        symbol_name=path,
        confidence=0.85 if role == "provider" else 0.75,
        meta={"method": method, "path": path, **meta},
    )


def _gateway_map() -> ServiceNameMap:
    m = ServiceNameMap(repos=frozenset({"gw", "customers", "vets", "web"}))
    m.entries[("host", "gateway")] = ServiceName("gateway", "host", "gw", "spring_application_name", "gw/app.yml")
    m.routes = (
        GatewayRoute("gw", "/api/customer", "", "customers", "customers-service", "spring_gateway", "gw/app.yml"),
        GatewayRoute("gw", "/api/vet", "", "vets", "vets-service", "spring_gateway", "cfg/gw.yml"),
    )
    return m


def test_calls_through_a_gateway_link_on_the_forwarded_path() -> None:
    contracts = [
        _http("customers", "provider", "/owners/{param}"),
        _http("vets", "provider", "/vets"),
        _http("vets", "provider", "/owners/{param}"),  # same path, wrong service
        # The gateway's own page, relative; written twice in one file.
        _http("gw", "consumer", "/api/customer/owners/{param}", file="Owner.js"),
        _http("gw", "consumer", "/api/customer/owners/{param}", file="Owner.js"),
        # Another repo calling the gateway by its host.
        _http("web", "consumer", "/api/vet/vets", host="gateway"),
        # Routed, but nothing there serves the path: a service-level edge.
        _http("gw", "consumer", "/api/vet/specialties", file="Vets.js"),
        # A relative call from another repo is not routed.
        _http("web", "consumer", "/api/customer/pets", file="Pets.js"),
    ]
    m = _gateway_map()
    annotate_consumer_targets(contracts, {}, m)
    assert contracts[3].meta["route_path"] == "/owners/{param}"
    assert contracts[3].meta["target_repo"] == "customers"
    assert contracts[3].meta["target_via"] == "spring_gateway"
    assert "route_path" not in contracts[-1].meta

    state = run_matching(contracts, m.routes)
    assert [(lk.consumer_repo, lk.provider_repo, lk.contract_id, lk.strategy) for lk in state.links] == [
        ("gw", "customers", "http::GET::/owners/{param}", LinkStrategy.GATEWAY_ROUTE),
        ("web", "vets", "http::GET::/vets", LinkStrategy.GATEWAY_ROUTE),
    ]
    assert state.links[0].consumer_contract_id == "http::GET::/api/customer/owners/{param}"
    assert state.links[0].match_type == "exact"

    by_strategy = {(lk.strategy, lk.consumer_repo, lk.provider_repo, lk.consumer_file) for lk in state.service_links}
    assert by_strategy == {
        (LinkStrategy.HOST_ONLY, "gw", "vets", "Vets.js"),
        (LinkStrategy.GATEWAY_ROUTE, "gw", "customers", "app.yml"),
        # The route file sits in a config repo: the gateway's repo root.
        (LinkStrategy.GATEWAY_ROUTE, "gw", "vets", ""),
    }

    graph = build_system_graph(contracts, state.links, CrossRepoOverlay(), {}, service_links=state.service_links)
    edges = {(e.source, e.target, e.kind) for e in graph.edges}
    assert edges == {("gw", "customers", "http"), ("gw", "vets", "http"), ("web", "vets", "http")}


def test_routes_round_trip_and_stale_route_meta_is_cleared() -> None:
    m = _gateway_map()
    again = ServiceNameMap.from_dict(m.to_dict("fp"))
    assert again.routes == m.routes

    consumer = _http("gw", "consumer", "/api/vet/vets")
    annotate_consumer_targets([consumer], {}, m)
    assert consumer.meta["route_path"] == "/vets"
    annotate_consumer_targets([consumer], {}, ServiceNameMap())
    assert "route_path" not in consumer.meta and "target_repo" not in consumer.meta

    store = ContractStore(service_links=run_matching([], m.routes).service_links)
    assert len(ContractStore.from_dict(store.to_dict()).service_links) == 2


def test_a_relative_fetch_the_gateway_serves_itself_is_not_routed_on() -> None:
    contracts = [
        _http("customers", "provider", "/owners/{param}"),
        _http("gw", "provider", "/api/customer/owners/{param}"),
        _http("gw", "consumer", "/api/customer/owners/{param}", file="Owner.js", client="fetch"),
    ]
    m = _gateway_map()
    annotate_consumer_targets(contracts, {}, m)
    state = run_matching(contracts, m.routes)
    assert state.links == []
    assert not [lk for lk in state.service_links if lk.strategy == LinkStrategy.HOST_ONLY]


# ---------------------------------------------------------------------------
# A gateway beside its services in one repo
# ---------------------------------------------------------------------------

_SPRING_GATEWAY = """
spring:
  application: {name: edge}
  cloud:
    gateway:
      routes:
        - {id: orders, uri: lb://orders-svc, predicates: [Path=/api/orders/**], filters: [StripPrefix=1]}
        - {id: users, uri: "http://users:8080", predicates: [Path=/api/users/**], filters: [StripPrefix=1]}
        - {id: self, uri: lb://edge, predicates: [Path=/api/self/**]}
        - {id: gone, uri: lb://elsewhere, predicates: [Path=/api/gone/**]}
"""


def _spring_app(root: Path, folder: str, name: str = "", text: str = "") -> None:
    """A Maven module at *folder*, with its own ``application.yml`` when it says something."""
    resources = root / folder / "src" / "main" / "resources"
    resources.mkdir(parents=True)
    (root / folder / "pom.xml").write_text("<project/>")
    if text or name:
        text = text or f"spring:\n  application:\n    name: {name}\n"
        (resources / "application.yml").write_text(text)


def _monorepo(tmp_path: Path) -> tuple[Path, dict[str, RepoServices]]:
    shop = tmp_path / "shop"
    _spring_app(shop, "gateway", text=_SPRING_GATEWAY)
    _spring_app(shop, "services/orders", name="orders-svc")
    _spring_app(shop, "services/users")  # known only by its folder
    folders = ("gateway", "services/orders", "services/users")
    return shop, {"shop": services_at(f"{f}/pom.xml" for f in folders)}


def _ends(m: ServiceNameMap) -> set[tuple[str | None, str, str, str | None]]:
    """``(gateway's service, prefix, target repo, target service)`` of each route."""
    return {(r.gateway_service, r.prefix, r.repo, r.service) for r in m.routes}


def test_routes_inside_one_repo_name_the_services_at_both_ends(tmp_path: Path) -> None:
    shop, services = _monorepo(tmp_path)
    m = build_service_name_map({"shop": shop}, None, services)
    assert _ends(m) == {
        ("gateway", "/api/orders", "shop", "services/orders"),
        ("gateway", "/api/users", "shop", "services/users"),
        ("gateway", "/api/self", "", None),
        ("gateway", "/api/gone", "", None),
    }
    assert ServiceNameMap.from_dict(m.to_dict()).routes == m.routes

    links = run_matching([], m.routes).service_links
    ends = {(lk.consumer_file, lk.consumer_service, lk.provider_file, lk.provider_service) for lk in links}
    config = "gateway/src/main/resources/application.yml"
    assert ends == {
        (config, "gateway", "", "services/orders"),
        (config, "gateway", "", "services/users"),
    }
    graph = build_system_graph([], [], CrossRepoOverlay(), services, service_links=links)
    assert {(e.source, e.target) for e in graph.edges} == {
        ("shop::gateway", "shop::services/orders"),
        ("shop::gateway", "shop::services/users"),
    }


def test_a_repo_that_is_one_service_has_no_route_to_itself(tmp_path: Path) -> None:
    shop, _ = _monorepo(tmp_path)
    m = build_service_name_map({"shop": shop})
    assert {r.repo for r in m.routes} == {""}
    assert run_matching([], m.routes).service_links == []


def test_a_target_two_services_could_be_stays_unplaced(tmp_path: Path) -> None:
    shop, _ = _monorepo(tmp_path)
    _spring_app(shop, "legacy/orders", name="orders-svc")
    _spring_app(shop, "legacy/users")
    folders = ("gateway", "services/orders", "services/users", "legacy/orders", "legacy/users")
    services = {"shop": services_at(f"{f}/pom.xml" for f in folders)}
    m = build_service_name_map({"shop": shop}, None, services)
    assert {(r.prefix, r.repo) for r in m.routes} == {
        (f"/api/{name}", "") for name in ("orders", "users", "self", "gone")
    }


def test_a_target_two_packages_declare_stays_unplaced(tmp_path: Path) -> None:
    shop, _ = _monorepo(tmp_path)
    folders = ("gateway", "services/alpha")

    def placed(alpha: str, beta: str, at: str = "services/beta") -> str | None:
        packages = {"services/alpha": alpha, at: beta}
        services = {"shop": RepoServices((*folders, *packages), packages=packages)}
        [users] = [r for r in build_service_name_map({"shop": shop}, None, services).routes if r.prefix == "/api/users"]
        return users.service

    assert placed("@one/users", "@one/billing") == "services/alpha"
    assert placed("@one/users", "@two/users") is None
    assert placed("@two/users", "@one/users") is None
    # One program, in a service around it.
    assert placed("@one/users", "@one/users", at="services/alpha/app") == "services/alpha"


def test_two_gateways_of_one_repo_keep_their_own_routes(tmp_path: Path) -> None:
    shop, _ = _monorepo(tmp_path)
    _spring_app(shop, "mobile", text=_SPRING_GATEWAY.replace("lb://orders-svc", "lb://users"))
    folders = ("gateway", "mobile", "services/orders", "services/users")
    services = {"shop": services_at(f"{f}/pom.xml" for f in folders)}
    # Both files name their app `edge`, so a call to that host could reach either.
    m = build_service_name_map({"shop": shop}, None, services)
    orders = {(g, repo, svc) for g, prefix, repo, svc in _ends(m) if prefix == "/api/orders"}
    assert orders == {
        ("gateway", "shop", "services/orders"),
        ("mobile", "shop", "services/users"),
    }
    assert m.route_for("shop", "/api/orders/1", "mobile")[0].service == "services/users"  # type: ignore[index]
    assert m.route_for("shop", "/api/orders/1") is None


def test_an_image_built_at_the_repo_root_does_not_say_which_service_it_is(tmp_path: Path) -> None:
    shop, services = _monorepo(tmp_path)
    (shop / "docker-compose.yml").write_text(
        "services:\n"
        "  edge: {build: {context: ., dockerfile: gateway/Dockerfile}}\n"
        "  users: {build: {context: ., dockerfile: services/users/Dockerfile}}\n"
    )
    m = build_service_name_map({"shop": shop}, None, services)
    assert ("gateway", "/api/users", "shop", "services/users") in _ends(m)

    # From another repo, a call to that image still travels the gateway's routes.
    web, orders = tmp_path / "web", tmp_path / "orders"
    web.mkdir()
    orders.mkdir()
    (shop / "gateway/src/main/resources/application.yml").write_text(
        _SPRING_GATEWAY.replace("lb://orders-svc", "lb://orders")
    )
    (shop / "docker-compose.yml").write_text("services:\n  door: {build: .}\n")
    m = build_service_name_map({"shop": shop, "web": web, "orders": orders}, None, services)
    contracts = [
        _http("web", "consumer", "/api/orders/{param}", host="door"),
        _http("orders", "provider", "/orders/{param}"),
    ]
    annotate_consumer_targets(contracts, {}, m)
    links = run_matching(contracts, m.routes).links
    assert [(lk.consumer_repo, lk.provider_repo) for lk in links] == [("web", "orders")]


def test_two_gateways_that_name_one_repo_two_ways_agree(tmp_path: Path) -> None:
    shop = tmp_path / "shop"
    _spring_app(shop, "mobile", text=_SPRING_GATEWAY.replace("lb://orders-svc", "lb://billing"))
    _spring_app(shop, "edge", text=_SPRING_GATEWAY.replace("lb://orders-svc", "lb://billing-svc"))
    (tmp_path / "billing").mkdir()
    (tmp_path / "billing" / "app.py").write_text("")
    (tmp_path / "docker-compose.yml").write_text("services: {billing-svc: {build: ./billing}}\n")
    m = build_service_name_map(
        {"shop": shop, "billing": tmp_path / "billing"},
        tmp_path,
        {"shop": services_at(f"{f}/pom.xml" for f in ("mobile", "edge"))},
    )
    route = m.route_for("shop", "/api/orders/1")
    assert route is not None and route[0].repo == "billing"


def test_a_name_also_given_to_a_folder_that_is_no_service_stays_unplaced(tmp_path: Path) -> None:
    shop, services = _monorepo(tmp_path)
    for at in ("services", "legacy"):
        (shop / at / "users").mkdir(parents=True, exist_ok=True)
        (shop / at / "users" / "app.py").write_text("")
        (shop / at / "docker-compose.yml").write_text("services: {users: {build: ./users}}\n")
    m = build_service_name_map({"shop": shop}, None, services)
    assert ("gateway", "/api/users", "", None) in _ends(m)


def test_a_config_servers_copy_of_the_gateways_routes_adds_none(tmp_path: Path) -> None:
    shop, services = _monorepo(tmp_path)
    before = build_service_name_map({"shop": shop}, None, services)
    (shop / "config-repo").mkdir()
    (shop / "config-repo" / "gateway.yml").write_text(_SPRING_GATEWAY)
    m = build_service_name_map({"shop": shop}, None, services)
    assert _ends(m) == _ends(before)


_NGINX = "server { location /api/orders/ { proxy_pass http://%s:8080/orders/; } }\n"


def _linked(m: ServiceNameMap, *contracts: Contract) -> set[tuple[str, str, str | None]]:
    annotate_consumer_targets(list(contracts), {}, m)
    links = run_matching(list(contracts), m.routes).links
    return {(lk.consumer_repo, lk.provider_repo, lk.provider_service) for lk in links}


@pytest.mark.parametrize("settings", ["deploy/nginx.conf", "web/app/nginx.conf"])
def test_a_call_from_another_repo_travels_a_gateway_placed_in_two_spots(
    tmp_path: Path, settings: str
) -> None:
    """The image is built in one folder and its settings are kept in another."""
    front, orders = tmp_path / "front", tmp_path / "orders"
    orders.mkdir()
    for folder in ("web", "web/app", "admin", "deploy"):
        (front / folder).mkdir(parents=True)
        (front / folder / "index.js").write_text("")
    (front / settings).write_text(_NGINX % "orders")
    (front / "docker-compose.yml").write_text("services: {web: {build: ./web}}\n")
    services = {"front": RepoServices(("web", "web/app", "admin"))}
    m = build_service_name_map({"front": front, "orders": orders}, None, services)
    call = _http("mobile", "consumer", "/api/orders/{param}", host="web")
    assert _linked(m, call, _http("orders", "provider", "/orders/{param}")) == {
        ("mobile", "orders", None)
    }


def test_a_call_placed_at_a_service_beside_the_gateway_goes_there(tmp_path: Path) -> None:
    shop, orders = tmp_path / "shop", tmp_path / "orders"
    orders.mkdir()
    _spring_app(shop, "gateway", text=_SPRING_GATEWAY.replace("lb://orders-svc", "lb://orders"))
    _spring_app(shop, "users", name="users-svc")
    stock = _SPRING_GATEWAY.replace("edge", "admin").replace("/api/orders", "/api/stock")
    _spring_app(shop, "admin", text=stock)
    services = {"shop": services_at(f"{f}/pom.xml" for f in ("gateway", "users", "admin"))}
    m = build_service_name_map({"shop": shop, "orders": orders}, None, services)
    elsewhere = _http("orders", "provider", "/orders/{param}")
    for host, service in (("users-svc", "users"), ("admin", "admin")):
        call = _http("mobile", "consumer", "/api/orders/{param}", host=host)
        served = _in(service, _http("shop", "provider", "/api/orders/{param}"))
        assert _linked(m, call, elsewhere, served) == {("mobile", "shop", service)}


def test_a_route_reaches_a_service_nested_in_the_folder_it_is_placed_at(tmp_path: Path) -> None:
    shop, _ = _monorepo(tmp_path)
    _spring_app(shop, "services/orders/app")
    folders = ("gateway", "services/orders", "services/orders/app", "services/users")
    services = {"shop": services_at(f"{f}/pom.xml" for f in folders)}
    m = build_service_name_map({"shop": shop}, None, services)
    call = _http("web", "consumer", "/api/orders/{param}", host="edge")
    nested = _in("services/orders/app", _http("shop", "provider", "/orders/{param}"))
    beside = _in("services/users", _http("shop", "provider", "/orders/{param}"))
    assert _linked(m, call, nested, beside) == {("web", "shop", "services/orders/app")}


def test_routes_a_config_server_keeps_start_at_the_gateway(tmp_path: Path) -> None:
    shop = tmp_path / "shop"
    _spring_app(shop, "config")
    _spring_app(shop, "gateway", name="gateway")
    _spring_app(shop, "orders", name="orders-svc")
    shared = shop / "config/src/main/resources/shared"
    shared.mkdir()
    (shared / "gateway.yml").write_text(_SPRING_GATEWAY)
    services = {"shop": services_at(f"{f}/pom.xml" for f in ("config", "gateway", "orders"))}
    m = build_service_name_map({"shop": shop}, None, services)
    links = run_matching([], m.routes).service_links
    graph = build_system_graph([], [], CrossRepoOverlay(), services, service_links=links)
    assert [(e.source, e.target) for e in graph.edges] == [("shop::gateway", "shop::orders")]
    index = build_links_index(graph.to_dict(), {"service_links": [lk.to_dict() for lk in links]})
    assert links_between(index, a="shop::gateway", b="shop::orders")["total"] == 1


def test_a_variable_target_is_placed_in_a_service_too(tmp_path: Path) -> None:
    shop = tmp_path / "shop"
    for folder in ("web", "services/orders"):
        (shop / folder).mkdir(parents=True)
        (shop / folder / "index.js").write_text("")
    (shop / "web" / "nginx.conf.template").write_text(_NGINX % "${ORDERS_HOST}")
    (shop / "docker-compose.yml").write_text(
        "services:\n"
        "  web: {build: ./web, environment: {ORDERS_HOST: 'http://orders:8080'}}\n"
        "  orders: {build: ./services/orders}\n"
    )
    services = {"shop": RepoServices(("web", "services/orders"))}
    m = build_service_name_map({"shop": shop}, None, services)
    assert _ends(m) == {("web", "/api/orders", "shop", "services/orders")}


def test_a_disputed_route_names_no_service_of_the_other_repo() -> None:
    def row(service: str, upstream: str) -> GatewayRoute:
        return GatewayRoute(
            "gw", "/api/x", upstream, "back", service, "s", "gw/f", gateway_service="", service=service
        )

    rows = [row("a", "/x"), row("b", "")]
    for order in (rows, rows[::-1]):
        [settled] = _settle_routes(order)
        assert (settled.repo, settled.service, settled.upstream) == ("back", None, None)


def _in(service: str | None, contract: Contract) -> Contract:
    contract.service = service
    return contract


def test_one_repos_part_of_the_map_names_no_service_of_another_repo() -> None:
    there = GatewayRoute("shop", "/a", "", "users", "users", "ocelot", "shop/o.json", "", "app")
    here = replace(there, prefix="/b", repo="shop", service="orders", name="orders")
    orders = ServiceName("orders", "host", "shop", "compose", "deploy/compose.yml", service="orders")
    m = ServiceNameMap(entries={("host", "orders"): orders}, routes=(there, here)).for_repo("shop")
    assert m.routes == (replace(there, repo="", service=None), here)
    assert m.lookup("orders") == replace(orders, file="")


def test_calls_travel_a_route_inside_a_repo_only_from_or_to_the_gateway(tmp_path: Path) -> None:
    shop, services = _monorepo(tmp_path)
    names = build_service_name_map({"shop": shop, "web": tmp_path / "web"}, None, services)
    orders = _in("services/orders", _http("shop", "provider", "/orders/{param}"))
    users = _in("services/users", _http("shop", "provider", "/orders/{param}", file="u.js"))
    to_gateway = _http("web", "consumer", "/api/orders/{param}", host="edge")
    page = _in("gateway", _http("shop", "consumer", "/api/orders/{param}", file="page.js"))
    # Placed at `orders` itself, in the gateway's repo: it does not pass the gateway.
    direct = _http("web", "consumer", "/api/orders/{param}", file="d.js", host="orders-svc")
    # Placed in the repo by its alias alone: it may reach any of its services.
    unsaid = _http("web", "consumer", "/api/orders/{param}", file="s.js", host="shop")
    beside = _in("services/users", _http("shop", "consumer", "/api/orders/{param}", file="b.js"))
    contracts = [orders, users, to_gateway, page, direct, unsaid, beside]
    annotate_consumer_targets(contracts, {}, names)
    assert [c.meta.get("route_service") for c in contracts[2:]] == [
        "services/orders",
        "services/orders",
        None,
        None,
        None,
    ]
    links = run_matching(contracts, names.routes).links
    routed = {
        (lk.consumer_file, lk.provider_service)
        for lk in links
        if lk.strategy == LinkStrategy.GATEWAY_ROUTE
    }
    assert routed == {("consumer.js", "services/orders"), ("page.js", "services/orders")}


def test_a_routed_call_its_service_does_not_serve_links_to_no_neighbour(tmp_path: Path) -> None:
    shop, services = _monorepo(tmp_path)
    names = build_service_name_map({"shop": shop, "web": tmp_path / "web"}, None, services)
    contracts = [
        _in("services/users", _http("shop", "provider", "/orders/{param}")),
        _http("web", "consumer", "/api/orders/{param}", host="edge"),
    ]
    annotate_consumer_targets(contracts, {}, names)
    state = run_matching(contracts, names.routes)
    assert state.links == []
    [edge] = [lk for lk in state.service_links if lk.strategy == LinkStrategy.HOST_ONLY]
    assert (edge.provider_repo, edge.provider_service) == ("shop", "services/orders")


def test_the_stored_map_is_built_again_when_a_repo_has_other_services() -> None:
    one, two = services_at(["a/pom.xml"]), services_at(["a/pom.xml", "b/pom.xml"])
    prints = {
        service_names_fingerprint({"shop": "abc"}, None, services)
        for services in ({"shop": one}, {"shop": two}, None)
    }
    assert len(prints) == 3


def test_a_call_placed_by_a_settings_value_reaches_the_service_the_value_names(tmp_path: Path) -> None:
    shop, services = _monorepo(tmp_path)
    (shop / "docker-compose.yml").write_text(
        "services:\n"
        "  gateway: {build: ./gateway}\n"
        "  orders: {build: ./services/orders}\n"
        "  users:\n"
        "    build: ./services/users\n"
        "    environment: {GATEWAY_URL: 'http://gateway/api', ORDERS_URL: 'http://orders/api'}\n"
    )
    for folder in ("gateway", "services/orders", "services/users"):
        (shop / folder / "Dockerfile").write_text("FROM scratch\nCMD run\n")
    names = build_service_name_map({"shop": shop}, None, services)

    def call(file: str, token: str) -> Contract:
        meta = {"host": "localhost", "default_base": "/api", "base_token": token}
        path = f"services/users/{file}"
        return _in("services/users", _http("shop", "consumer", "/api/orders/{param}", file=path, **meta))

    contracts = [
        _in("services/orders", _http("shop", "provider", "/orders/{param}")),
        _in("services/users", _http("shop", "provider", "/orders/{param}", file="u.js")),
        call("through.py", "GATEWAY_URL"),
        call("direct.py", "ORDERS_URL"),
    ]
    annotate_consumer_targets(contracts, {}, names, services)
    assert [c.meta.get("target_repo") for c in contracts[2:]] == ["shop", "shop"]
    links = run_matching(contracts, names.routes).links
    routed = [lk for lk in links if lk.strategy == LinkStrategy.GATEWAY_ROUTE]
    assert [(lk.consumer_file, lk.provider_service) for lk in routed] == [
        ("services/users/through.py", "services/orders")
    ]


def _launch(root: Path, folder: str, *urls: str) -> None:
    """A .NET project at *folder* whose launch profiles listen at *urls*."""
    (root / folder / "Properties").mkdir(parents=True)
    (root / folder / f"{Path(folder).name}.csproj").write_text("<Project/>")
    profiles = {f"p{i}": {"applicationUrl": url} for i, url in enumerate(urls)}
    text = json.dumps({"profiles": profiles})
    (root / folder / "Properties" / "launchSettings.json").write_text(text)


def _yarp(**targets: str) -> str:
    routes = {n: {"ClusterId": n, "Match": {"Path": f"/{n}/{{**rest}}"}} for n in targets}
    clusters = {n: {"Destinations": {"d": {"Address": a}}} for n, a in targets.items()}
    return json.dumps({"ReverseProxy": {"Routes": routes, "Clusters": clusters}})


def _services(*folders: str) -> dict[str, RepoServices]:
    return {"shop": services_at(f"{f}/{Path(f).name}.csproj" for f in folders)}


def _targets(m: ServiceNameMap) -> dict[str, str | None]:
    return {r.prefix: r.service if r.repo else None for r in m.routes}


def test_a_localhost_target_is_the_one_service_listening_on_that_port(tmp_path: Path) -> None:
    shop, other = tmp_path / "shop", tmp_path / "other"
    _launch(shop, "Proxy", "http://localhost:5000")
    _launch(shop, "Orders", "https://localhost:7001;http://localhost:5001")
    _launch(shop, "Users", "http://localhost:5002")
    _launch(shop, "Legacy", "http://localhost:5002")
    _launch(other, "Billing", "http://localhost:5003")
    (shop / "Proxy" / "appsettings.json").write_text(
        _yarp(
            orders="http://localhost:5001/",
            secure="https://127.0.0.1:7001",
            users="http://localhost:5002",  # two services
            billing="http://localhost:5003",  # another repo's
            db="http://localhost:5432",  # nobody's
        )
    )
    services = _services("Proxy", "Orders", "Users", "Legacy") | {
        "other": services_at(["Billing/Billing.csproj"])
    }
    m = build_service_name_map({"shop": shop, "other": other}, None, services)
    assert _targets(m) == {
        "/orders": "Orders", "/secure": "Orders", "/users": None, "/billing": None, "/db": None,
    }  # fmt: skip
    assert not any("localhost" in name for _, name in m.entries)
    assert next(r for r in m.routes if r.prefix == "/orders").name == "localhost:5001"


def test_two_services_on_one_port_are_two_also_when_one_is_inside_the_other(tmp_path: Path) -> None:
    shop = tmp_path / "shop"
    _launch(shop, "Proxy", "http://localhost:5000")
    _launch(shop, "Web", "http://localhost:5101")
    _launch(shop, "Web/Api", "http://localhost:5101")
    (shop / "Proxy" / "appsettings.json").write_text(_yarp(web="http://localhost:5101"))
    m = build_service_name_map({"shop": shop}, None, _services("Proxy", "Web", "Web/Api"))
    assert _targets(m) == {"/web": None}


@pytest.mark.parametrize(
    "text",
    [
        '{"applicationUrl": ' + "[" * 100_000,
        '{"applicationUrl": "' + '\\"' * 100_000,
        '{"profiles": {"a": {"applicationUrl": "http://localhost:' + "9" * 5000 + '"}}}',
        '{"profiles": {"a": {"applicationUrl": ["http://localhost:5001"]}, "b": 1}}',
        '{"profiles": [], "iisSettings": "applicationUrl"}',
    ],
    ids=["nested", "quotes", "digits", "list", "shapes"],
)
@pytest.mark.timeout(20)
def test_a_hostile_launch_settings_file_costs_only_itself(tmp_path: Path, text: str) -> None:
    shop = tmp_path / "shop"
    for folder, port in (("Proxy", 5000), ("Orders", 5001), ("Users", 5002)):
        _launch(shop, folder, f"http://localhost:{port}")
    (shop / "Users" / "Properties" / "launchSettings.json").write_text(text)
    (shop / "Proxy" / "appsettings.json").write_text(
        _yarp(orders="http://localhost:5001", users="http://localhost:5002")
    )
    m = build_service_name_map({"shop": shop}, None, _services("Proxy", "Orders", "Users"))
    assert _targets(m) == {"/orders": "Orders", "/users": None}


def test_a_name_maven_fills_in_leaves_the_rest_of_the_file_readable(tmp_path: Path) -> None:
    shop, services = _monorepo(tmp_path)
    (shop / "gateway/src/main/resources/application.yml").write_text(
        _SPRING_GATEWAY.replace("{name: edge}", "\n    name: @project.artifactId@")
    )
    m = build_service_name_map({"shop": shop}, None, services)
    assert _targets(m)["/api/orders"] == "services/orders"
    assert "@" not in json.dumps(m.to_dict())


@pytest.mark.parametrize(
    "zuul",
    [
        "zuul.routes.orders:\n  path: /o/**\n  serviceId: @other.service@\n",
        "zuul.routes.orders:\n  path: /o/**\n  url: @other.url@\n",
        "zuul.prefix: @p@\nzuul.routes.orders:\n  path: /o/**\n  serviceId: orders\n",
        "spring.cloud.gateway.routes:\n  - uri: @other.url@\n    predicates: [Path=/o/**]\n",
    ],
)
def test_a_route_with_a_value_maven_fills_in_links_nothing(tmp_path: Path, zuul: str) -> None:
    shop, services = _monorepo(tmp_path)
    (shop / "gateway/src/main/resources/application.yml").write_text(zuul)
    m = build_service_name_map({"shop": shop}, None, services)
    assert set(_targets(m).values()) <= {None}


def test_iis_expresss_https_port_counts_as_a_listener(tmp_path: Path) -> None:
    shop = tmp_path / "shop"
    _launch(shop, "Proxy", "http://localhost:5000")
    _launch(shop, "Orders", "https://localhost:44300")
    _launch(shop, "Users")
    iis = {"iisSettings": {"iisExpress": {"applicationUrl": "http://localhost:80", "sslPort": 44300}}}
    # .NET reads its settings' keys in any case.
    text = json.dumps(iis).replace("applicationUrl", "ApplicationUrl")
    (shop / "Users" / "Properties" / "launchSettings.json").write_text(text)
    (shop / "Proxy" / "appsettings.json").write_text(_yarp(orders="https://localhost:44300"))
    m = build_service_name_map({"shop": shop}, None, _services("Proxy", "Orders", "Users"))
    assert _targets(m) == {"/orders": None}


@pytest.mark.parametrize(
    ("uri", "to"),
    [
        ("lb://orders-svc/${BASE:}", "services/orders"),
        ("lb://${X:orders-svc}", None),
        ("lb://@project.artifactId@", None),
    ],
)
def test_only_a_placeholder_in_the_host_hides_a_target(
    tmp_path: Path, uri: str, to: str | None
) -> None:
    shop, services = _monorepo(tmp_path)
    route = {"uri": uri, "predicates": ["Path=/a/**"]}
    (shop / "gateway/src/main/resources/application.yml").write_text(
        json.dumps({"spring.cloud.gateway.routes": [route]})
    )
    m = build_service_name_map({"shop": shop}, None, services)
    assert _targets(m) == {"/a": to}
    assert to or m.routes[0].name == ""
