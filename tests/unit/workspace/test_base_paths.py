"""Server base paths (Spring context-path): read from config, placed by the
service-name map, applied to the routes they prefix before matching."""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core.build_units.services import RepoServices
from repowise.core.workspace.contracts import Contract
from repowise.core.workspace.matching import annotate_consumer_targets, run_matching
from repowise.core.workspace.matching.base_paths import apply_base_paths
from repowise.core.workspace.origins import LinkStrategy
from repowise.core.workspace.service_names import (
    BasePath,
    GatewayRoute,
    ServiceName,
    ServiceNameMap,
    build_service_name_map,
)
from repowise.core.workspace.service_names.base import ENV, HOST, SourceFile
from repowise.core.workspace.service_names.spring_base_path import read

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "service_names"


def _paths(m: ServiceNameMap) -> set[tuple[str, str, str]]:
    return {(b.repo, b.module, b.path) for b in m.base_paths}


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------


def test_a_config_servers_app_file_sets_that_services_base_path() -> None:
    # piggymetrics: the context-path lives in the config repo, not the service.
    root = FIXTURES / "spring_pm"
    m = build_service_name_map({a: root / a for a in ("account-service", "auth-service", "config")})
    assert _paths(m) == {("account-service", "", "/accounts"), ("auth-service", "", "/uaa")}
    [auth] = [b for b in m.base_paths if b.repo == "auth-service"]
    assert (auth.source, auth.file) == (
        "spring_base_path",
        "config/src/main/resources/shared/auth-service.yml",
    )


@pytest.mark.parametrize(
    ("name", "text", "path"),
    [
        ("application.yml", "server:\n  servlet:\n    context-path: /api/\n", "/api"),
        ("application.properties", "server.servlet.contextPath=/api\n", "/api"),
        ("application.yml", "server:\n  context_path: /legacy\n", "/legacy"),
        ("bootstrap.yml", "spring:\n  webflux:\n    base-path: /flux\n", "/flux"),
        ("application.yml", "server.servlet.context-path: /dotted\n", "/dotted"),
        # Naming the active profile does not scope the document.
        ("application.yml", "spring.profiles.active: dev\nserver.context-path: /act\n", "/act"),
    ],
)
def test_every_spelling_is_read(name: str, text: str, path: str) -> None:
    [claim] = read(SourceFile(Path("svc/src/main/resources") / name, text))
    assert (claim.base_path, claim.at) == (path, Path("svc"))


@pytest.mark.parametrize(
    ("rel", "text"),
    [
        # A placeholder, a root path, and a non-Spring key say nothing.
        ("svc/src/main/resources/application.yml", "server:\n  servlet:\n    context-path: ${CTX}\n"),
        ("svc/src/main/resources/application.yml", "server:\n  servlet:\n    context-path: /\n"),
        ("svc/src/main/resources/openapi.yml", "basePath: /v2\n"),
        # Two profiles disagreeing: no one value to trust.
        (
            "svc/src/main/resources/application.yml",
            "server.servlet.context-path: /a\n---\nserver.servlet.context-path: /b\n",
        ),
        # A config server's shared defaults would apply to every app at once.
        ("config/src/main/resources/shared/application.yml", "server.servlet.context-path: /x\n"),
        ("cfg/config/application.yml", "server.servlet.context-path: /x\n"),
        # A profile file holds only while that profile is active.
        ("svc/src/main/resources/application-dev.yml", "server.servlet.context-path: /x\n"),
        # So does a profile-scoped document in the default file, in any spelling.
        (
            "svc/src/main/resources/application.yml",
            "server.port: 80\n---\nspring.config.activate.on-profile: docker\n"
            "server.servlet.context-path: /x\n",
        ),
        (
            "svc/src/main/resources/application.yml",
            "server.port: 80\n---\nspring:\n  profiles: docker\n"
            "server:\n  servlet:\n    context-path: /x\n",
        ),
        (
            "svc/src/main/resources/application.properties",
            "server.port=80\n#---\nspring.config.activate.on-profile=docker\n"
            "server.servlet.context-path=/x\n",
        ),
    ],
)
def test_what_is_not_a_base_path(rel: str, text: str) -> None:
    assert list(read(SourceFile(Path(rel), text))) == []


def test_an_empty_property_does_not_take_the_next_line() -> None:
    text = "spring.datasource.password=\nserver.servlet.context-path=/x\n"
    [claim] = read(SourceFile(Path("svc/src/main/resources/application.properties"), text))
    assert claim.base_path == "/x"


def test_a_config_server_file_names_the_app_it_is_called() -> None:
    [claim] = read(SourceFile(Path("shared/orders.yml"), "server.servlet.context-path: /orders\n"))
    assert (claim.name, claim.base_path, claim.at) == ("orders", "/orders", None)


def test_a_name_only_a_deploy_file_places_says_no_module(tmp_path: Path) -> None:
    # compose places auth-service in `backend`, but not which of its modules.
    _write(tmp_path, "infra/docker-compose.yml",
           "services:\n  auth-service:\n    build: ../backend/auth\n")
    _write(tmp_path, "backend/auth/pom.xml", "<project/>\n")
    _write(tmp_path, "backend/orders/pom.xml", "<project/>\n")
    _write(tmp_path, "cfg/shared/auth-service.yml", "server.servlet.context-path: /uaa\n")
    m = build_service_name_map({a: tmp_path / a for a in ("infra", "backend", "cfg")})
    assert m.lookup("auth-service") is not None
    assert m.base_paths == ()


def test_each_module_of_a_monorepo_keeps_its_own_base_path(tmp_path: Path) -> None:
    _write(tmp_path, "mono/orders/src/main/resources/application.yml",
           "spring.application.name: orders\nserver.servlet.context-path: /orders\n")
    _write(tmp_path, "mono/billing/src/main/resources/application.yml",
           "spring.application.name: billing\n")
    _write(tmp_path, "cfg/config/billing.yml", "server.servlet.context-path: /bill\n")
    # Two values for one module: neither is applied.
    _write(tmp_path, "mono/stock/src/main/resources/application.yml",
           "spring.application.name: stock\nserver.servlet.context-path: /stock\n")
    _write(tmp_path, "cfg/config/stock.yml", "server.servlet.context-path: /inventory\n")
    m = build_service_name_map({"mono": tmp_path / "mono", "cfg": tmp_path / "cfg"})
    assert _paths(m) == {("mono", "orders", "/orders"), ("mono", "billing", "/bill")}


def test_base_paths_survive_the_stored_map() -> None:
    m = ServiceNameMap(base_paths=(BasePath("auth", "", "/uaa", "spring_base_path", "cfg/a.yml"),))
    assert ServiceNameMap.from_dict(m.to_dict("fp")).base_paths == m.base_paths


# ---------------------------------------------------------------------------
# Applying and matching
# ---------------------------------------------------------------------------


def _http(repo: str, role: str, path: str, method: str = "GET", file: str = "A.java", **meta: object) -> Contract:
    return Contract(
        repo=repo,
        contract_id=f"http::{method}::{path}",
        contract_type="http",
        role=role,
        file_path=file,
        symbol_name=path,
        confidence=0.9,
        meta={"method": method, "path": path, **meta},
    )


def _spring(repo: str, path: str, method: str = "GET", file: str = "A.java") -> Contract:
    return _http(repo, "provider", path, method, file, framework="spring")


def test_a_base_path_prefixes_spring_routes_and_is_recomputed_not_stacked() -> None:
    account = [_spring("account", "/{param}"), _spring("account", "/", "POST")]
    express = _http("account", "provider", "/health", framework="express")
    contracts = [*account, express]
    base = (BasePath("account", "", "/accounts", "spring_base_path", "config/x.yml"),)
    apply_base_paths(contracts, base)
    apply_base_paths(contracts, base)
    assert [c.contract_id for c in contracts] == [
        "http::GET::/accounts/{param}",
        "http::POST::/accounts",
        "http::GET::/health",  # not Spring: the context-path is Spring's
    ]
    apply_base_paths(contracts, ())  # the config line went away
    assert [c.contract_id for c in account] == ["http::GET::/{param}", "http::POST::/"]
    assert all("declared_path" not in c.meta for c in account)


def test_a_module_base_path_stays_in_its_module() -> None:
    orders = _spring("mono", "/{param}", file="orders/src/O.java")
    billing = _spring("mono", "/{param}", file="billing/src/B.java")
    apply_base_paths([orders, billing], (BasePath("mono", "orders", "/orders", "s", "f"),))
    assert (orders.contract_id, billing.contract_id) == (
        "http::GET::/orders/{param}",
        "http::GET::/{param}",
    )


def test_a_call_naming_the_context_path_links_to_the_route() -> None:
    # piggymetrics: AuthServiceClient posts /uaa/users; UserController maps /users.
    contracts = [
        _spring("auth", "/users", "POST"),
        _spring("account", "/{param}"),
        _spring("statistics", "/{param}"),
        _http("account", "consumer", "/uaa/users", "POST", host="auth-service"),
        _http("notification", "consumer", "/accounts/{param}", host="account-service"),
    ]
    names = ServiceNameMap(
        entries={
            (HOST, n): ServiceName(n, HOST, r, "spring_application_name", f"{r}/bootstrap.yml")
            for n, r in (("auth-service", "auth"), ("account-service", "account"))
        },
        repos=frozenset({"auth", "account", "statistics", "notification"}),
        base_paths=(
            BasePath("auth", "", "/uaa", "spring_base_path", "config/auth-service.yml"),
            BasePath("account", "", "/accounts", "spring_base_path", "config/account-service.yml"),
            BasePath("statistics", "", "/statistics", "spring_base_path", "config/s.yml"),
        ),
    )
    apply_base_paths(contracts, names.base_paths)
    annotate_consumer_targets(contracts, {}, names)
    state = run_matching(contracts)
    assert sorted((lk.consumer_repo, lk.provider_repo, lk.contract_id, lk.strategy) for lk in state.links) == [
        ("account", "auth", "http::POST::/uaa/users", LinkStrategy.SERVICE_MAPPED),
        ("notification", "account", "http::GET::/accounts/{param}", LinkStrategy.SERVICE_MAPPED),
    ]
    assert state.service_links == []


def test_a_star_segment_matches_a_parameter() -> None:
    # petclinic: @RequestMapping("/owners/*/pets") on PetResource.
    from repowise.core.workspace.extractors.http.paths import normalize_http_path

    assert normalize_http_path("/owners/*/pets/{petId}") == "/owners/{param}/pets/{param}"
    assert normalize_http_path("/**") == "/**"  # a catch-all is not one segment
    provider = _spring("customers", normalize_http_path("/owners/*/pets/{petId}"), "PUT")
    consumer = _http("web", "consumer", "/owners/{param}/pets/{param}", "PUT")
    [link] = run_matching([provider, consumer]).links
    assert link.provider_repo == "customers"


_O = "/orders/{param}"
_ORDERS = BasePath("orders", "", "/orders-api", "spring_base_path", "orders/application.yml")
_A, _B = (BasePath("orders", m, f"/{m}", "spring_base_path", "f") for m in "ab")
_SB = {"ORDERS_URL": "orders"}


def _env(path: str | None, repo: str = "orders") -> dict[tuple[str, str], ServiceName]:
    return {(ENV, "orders_url"): ServiceName("orders_url", ENV, repo, "compose", "d.yml", path)}


def _run(contracts: list[Contract], service_bases: dict[str, str] | None = None, **names: object):
    m = ServiceNameMap(repos=frozenset({"orders", "web"}), **{"base_paths": (_ORDERS,), **names})
    apply_base_paths(contracts, m.base_paths)
    annotate_consumer_targets(contracts, service_bases or {}, m)
    return run_matching(contracts, m.routes).links


def _call(path: str, **meta: object) -> Contract:
    meta = meta or {"base_stripped": True, "base_token": "ORDERS_URL"}
    return _http("web", "consumer", path, **meta)


@pytest.mark.parametrize(
    ("value_path", "call_path", "base_paths", "path"),
    [
        # No path in the value: the request goes outside the target's base path.
        ("", _O, (_ORDERS,), _O),
        # The client joins the value and the path as text, whatever the path names.
        ("/orders-api", f"/orders-api{_O}", (_ORDERS,), f"/orders-api/orders-api{_O}"),
        # The value's path goes in front also where no base path of the target is read.
        ("/edge", _O, (), f"/edge{_O}"),
        (None, _O, (_ORDERS,), _O),  # two files give the key two paths
    ],
)
def test_a_call_takes_the_path_its_settings_value_carries(
    value_path: str | None, call_path: str, base_paths: tuple[BasePath, ...], path: str
) -> None:
    call = _call(call_path)
    _run([_spring("orders", _O), call], entries=_env(value_path), base_paths=base_paths)
    assert call.contract_id == f"http::GET::{path}"


@pytest.mark.parametrize(
    ("routes", "base_paths", "call_path", "path"),
    [
        # A concrete segment of the call fills a parameter of the route.
        ([("", _O)], (_ORDERS,), "/orders/5", "/orders-api/orders/5"),
        # Only another method is served.
        ([("", _O, "POST")], (_ORDERS,), _O, _O),
        # A parameter of the call fills no literal segment of a route.
        ([("", "/orders/active")], (_ORDERS,), _O, _O),
        # Of the modules' base paths, the one under which a route serves the call.
        ([("a", "/items"), ("b", _O)], (_A, _B), _O, f"/b{_O}"),
        # Two of them serve it.
        ([("a", _O), ("b", _O)], (_A, _B), _O, _O),
        # A module with no base path serves it as the code writes it.
        ([("a", _O), ("c", _O)], (_A,), _O, _O),
        # The call names the base path already, or is the base path.
        ([("", f"/orders-api{_O}")], (_ORDERS,), f"/orders-api{_O}", f"/orders-api{_O}"),
        ([("", "/orders-api")], (_ORDERS,), "/orders-api", "/orders-api"),
        # A catch-all route under the base path says nothing of the call.
        ([("", "/{param}")], (_ORDERS,), "/foo", "/foo"),
    ],
)
def test_a_call_the_workspace_places_takes_the_one_base_path_its_target_serves_it_under(
    routes: list[tuple[str, ...]], base_paths: tuple[BasePath, ...], call_path: str, path: str
) -> None:
    call = _call(call_path)
    providers = [_spring("orders", p, *verb, file=f"{m}/O.java") for m, p, *verb in routes]
    _run([*providers, call], _SB, base_paths=base_paths)
    assert call.contract_id == f"http::GET::{path}"


@pytest.mark.parametrize(
    ("entries", "ambiguous", "path"),
    [
        # Two files give the key two paths: no path.
        (_env(None), {}, _O),
        (_env("/edge"), {}, f"/edge{_O}"),
        # A file places the key elsewhere: the target's base path, as with no file.
        (_env("/edge", "web"), {}, f"/orders-api{_O}"),
        # Files place the key at the target and elsewhere: the map keeps no value.
        ({}, {(ENV, "orders_url"): ("orders", "web")}, _O),
    ],
)
def test_a_value_a_file_gives_decides_for_a_setting_the_workspace_places(
    entries: dict, ambiguous: dict, path: str
) -> None:
    call = _call(_O)
    _run([_spring("orders", _O), call], _SB, entries=entries, ambiguous=ambiguous)
    assert call.contract_id == f"http::GET::{path}"


def test_a_gateway_route_reads_the_call_with_the_values_path_in_front() -> None:
    gateway = GatewayRoute("orders", "/api/customer", "", "customers", "c", "gateway", "gw.yml")
    providers = [_spring("customers", "/owners/{param}"), _call("/customer/owners/{param}")]
    links = _run(providers, entries=_env("/api"), routes=(gateway,))
    assert [link.provider_repo for link in links] == ["customers"]


def test_a_generic_call_stays_generic_with_the_values_path_in_front() -> None:
    assert _run([_spring("billing", "/svc/health"), _call("/health")], entries=_env("/svc")) == []


def test_a_call_placed_by_its_host_keeps_its_path() -> None:
    call = _call(_O, host="orders")
    _run([_spring("orders", _O), call], {"orders": "orders"})
    assert call.contract_id == f"http::GET::{_O}"


def test_a_calls_base_path_is_recomputed_not_stacked() -> None:
    route, call = _spring("orders", _O), _call(_O)
    for _ in range(2):
        _run([route, call], _SB)
    assert (call.contract_id, call.meta["declared_path"]) == (f"http::GET::/orders-api{_O}", _O)
    _run([route, call])  # nothing places the call any more
    assert (call.contract_id, "declared_path" in call.meta) == (f"http::GET::{_O}", False)


def _compose(program: str, url: str) -> str:
    return f"services:\n  app:\n    {program}\n    environment:\n      API_URL: {url}\n"


_WEB = _compose("build: .", "http://orders:80/v2")
_BILLING = _compose("build: .", "http://users:80/v3")


@pytest.mark.parametrize(
    ("files", "placed"),
    [
        # Set on a program of the call's own repo, in its own file or in a deploy repo's.
        ({"web/compose.yml": _WEB}, {"web": ("orders", "/v2/x")}),
        ({"web/.env": "API_URL=http://orders:80/v2\n"}, {"web": ("orders", "/v2/x")}),
        (
            {"deploy/compose.yml": _compose("image: org/web:1", "http://orders:80")},
            {"web": ("orders", "/x")},
        ),
        # Two repos read the same name, each gets its own. The map keeps no path for it then.
        (
            {"web/compose.yml": _WEB, "billing/compose.yml": _BILLING},
            {"web": ("orders", "/v1/x"), "billing": ("users", "/v1/x")},
        ),
        # Another repo's value, or a program that is not known here, says nothing.
        ({"billing/compose.yml": _BILLING}, {"billing": ("users", "/v3/x")}),
        ({"billing/.env": "API_URL=http://users/v3\n"}, {"billing": ("users", "/v3/x")}),
        ({"deploy/compose.yml": _compose("image: org/proxy:1", "http://orders/v2")}, {}),
        # The address is outside the workspace: which system it is stays the default's to say.
        ({"web/compose.yml": _compose("build: .", "http://elsewhere/v2")}, {}),
    ],
)
def test_a_default_gives_way_to_the_address_set_on_the_calls_own_program(
    tmp_path: Path, files: dict[str, str], placed: dict[str, tuple[str, str]]
) -> None:
    repos = ("web", "billing", "orders", "users", "deploy")
    for repo in repos:
        _write(tmp_path, f"{repo}/main.py", "")
    for rel, text in files.items():
        _write(tmp_path, rel, text)
    names = build_service_name_map({r: tmp_path / r for r in repos})
    meta = {"host": "api.example.com", "base_token": "API_URL", "default_base": "/v1"}
    calls = [_http(repo, "consumer", "/v1/x", file="main.py", **meta) for repo in repos[:2]]
    for _ in range(2):  # recomputed, not stacked
        annotate_consumer_targets(calls, {}, names)
        for call in calls:
            repo, path = placed.get(call.repo, (None, "/v1/x"))
            assert (call.meta.get("target_repo"), call.meta["path"]) == (repo, path)
            assert bool(call.meta.get("external")) == (repo is None)
    annotate_consumer_targets(calls)  # the deploy files are gone
    assert {call.meta["path"] for call in calls} == {"/v1/x"}


@pytest.mark.parametrize(
    "files",
    [
        {
            "web/compose.yml": "services:\n  a:\n    build: ./a\n    environment:\n"
            "      API_URL: http://orders/v2\n  b:\n    build: ./b\n"
        },
        {"web/a/.env": "API_URL=http://orders/v2\n"},
    ],
)
def test_the_address_of_one_program_is_not_its_neighbours(
    tmp_path: Path, files: dict[str, str]
) -> None:
    for rel in ("web/a/main.py", "web/b/main.py", "orders/main.py"):
        _write(tmp_path, rel, "")
    for rel, text in files.items():
        _write(tmp_path, rel, text)
    names = build_service_name_map({r: tmp_path / r for r in ("web", "orders")})
    meta = {"host": "localhost", "base_token": "API_URL", "default_base": "/v1"}
    own, other = (_http("web", "consumer", "/v1/x", file=f"{p}/main.py", **meta) for p in "ab")
    annotate_consumer_targets([own, other], {}, names)
    assert (own.meta.get("target_repo"), own.meta["path"]) == ("orders", "/v2/x")
    assert (other.meta.get("target_repo"), other.meta["path"]) == (None, "/v1/x")


def test_a_deployed_address_and_what_the_call_keeps_of_it(tmp_path: Path) -> None:
    _write(tmp_path, "web/main.py", "")
    _write(tmp_path, "web/compose.yml", _compose("build: .", "http://orders"))
    names = build_service_name_map({"web": tmp_path / "web", "orders": tmp_path / "orders"})
    token = {"base_token": "API_URL"}
    root = _http("web", "consumer", "/v1", file="main.py", default_base="/v1", **token)
    annotate_consumer_targets([root], {}, names)
    assert root.contract_id == "http::GET::/"

    # A public address is a third party, whatever the default is.
    _write(tmp_path, "web/compose.yml", _compose("build: .", "https://api.partner.example/v1"))
    names = build_service_name_map({"web": tmp_path / "web", "orders": tmp_path / "orders"})
    local = {"host": "localhost", "default_base": "/api"}
    call = _http("web", "consumer", "/api/users", file="main.py", **local, **token)
    annotate_consumer_targets([call], {}, names)
    assert call.meta["external"] and "target_repo" not in call.meta
    annotate_consumer_targets([call], {"API_URL": "orders"}, names)
    assert (call.meta.get("external"), call.meta["target_repo"]) == (None, "orders")

    # `urljoin(API_URL, "/x")` keeps the host of the address, not its path.
    _write(tmp_path, "web/compose.yml", _WEB)
    names = build_service_name_map({"web": tmp_path / "web", "orders": tmp_path / "orders"})
    call = _http("web", "consumer", "/x", file="main.py", base_host_only=True, **token)
    annotate_consumer_targets([call], {}, names)
    assert (call.meta["target_repo"], call.meta["path"]) == ("orders", "/x")


@pytest.mark.parametrize(
    ("address", "bases", "target"),
    [
        ("https://api.partner.example/v1", {}, None),
        ("https://api.partner.example/v1", {"api.partner.example": "orders"}, "orders"),
        # The path read is the default's, so it does not say whose route it is.
        ("https://api.acme.com/v1", {}, None),
        ("https://orders.stripe.com/v1", {}, None),
        # A machine of the deployment that no file maps: the path still says whose route it is.
        ("http://10.0.0.5:8000", {}, ""),
        ("http://orders.shop:80", {}, ""),
        ("http://orders.shop.svc:80", {}, ""),
    ],
)
def test_a_deployed_address_is_outside_only_when_it_surely_is(
    tmp_path: Path, address: str, bases: dict[str, str], target: str | None
) -> None:
    for rel in ("web/main.py", "orders/main.py"):
        _write(tmp_path, rel, "")
    _write(tmp_path, "web/compose.yml", _compose("build: .", address))
    names = build_service_name_map({r: tmp_path / r for r in ("web", "orders")})
    routes = [_http("orders", "provider", f"/api/{p}") for p in "abcd"]
    meta = {"host": "localhost", "base_token": "API_URL", "default_base": "/api"}
    call = _http("web", "consumer", "/api/d", file="main.py", **meta)
    others = [
        _http("web", "consumer", f"/api/{p}", file="b.py", host="api.acme.com") for p in "abc"
    ]
    annotate_consumer_targets([*routes, call, *others], bases, names)
    assert bool(call.meta.get("external")) == (target is None)
    assert call.meta.get("target_repo", "") == (target or "")


def test_a_program_found_by_the_name_of_a_services_folder_gets_its_settings(tmp_path: Path) -> None:
    for rel in ("shop/apps/cart/main.py", "shop/apps/pay/main.py", "orders/main.py"):
        _write(tmp_path, rel, "")
    _write(tmp_path, "shop/compose.yml", _compose("image: acme/cart:1", "http://orders/v2"))
    names = build_service_name_map({r: tmp_path / r for r in ("shop", "orders")})
    services = {"shop": RepoServices(paths=("apps/cart", "apps/pay"))}
    meta = {"host": "localhost", "base_token": "API_URL", "default_base": "/v1"}
    for known, repo in (({}, None), (services, "orders")):
        call = _http("shop", "consumer", "/v1/x", file="apps/cart/main.py", **meta)
        annotate_consumer_targets([call], {}, names, known)
        assert call.meta.get("target_repo") == repo


@pytest.mark.parametrize("bases", [{"API_URL": "users"}, {"api.example.com": "users"}])
def test_service_bases_place_a_call_with_a_default_address(
    tmp_path: Path, bases: dict[str, str]
) -> None:
    _write(tmp_path, "web/main.py", "")
    _write(tmp_path, "web/compose.yml", _WEB)
    names = build_service_name_map({"web": tmp_path / "web", "orders": tmp_path / "orders"})
    meta = {"host": "api.example.com", "base_token": "API_URL", "default_base": "/v1"}
    call = _http("web", "consumer", "/v1/x", file="main.py", **meta)
    annotate_consumer_targets([call], bases, names)
    assert (call.meta["target_repo"], call.meta["path"]) == ("users", "/v1/x")
