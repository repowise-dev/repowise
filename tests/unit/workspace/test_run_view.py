"""The run view: what runs, what it talks to, and what a reader of some repos sees of it."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from repowise.core.build_units.services import RepoServices
from repowise.core.workspace.config import (
    WORKSPACE_DATA_DIR,
    ManualContractLink,
    RepoEntry,
    WorkspaceConfig,
)
from repowise.core.workspace.contracts import Contract, ContractLink, ContractStore
from repowise.core.workspace.extractors.masstransit import NAMED_HERE
from repowise.core.workspace.repo_contracts import run_repo_contract_extraction
from repowise.core.workspace.repo_index import load_libraries_by_repo, load_services_by_repo
from repowise.core.workspace.run_view import (
    RUN_VIEW_FILENAME,
    RUN_VIEW_VERSION,
    build_run_view,
    load_run_view,
    readable_run_view,
    services_first,
    visible_run_view,
    write_run_view,
)
from repowise.core.workspace.run_view.build import MAX_EVIDENCE, is_public_host
from repowise.core.workspace.service_names import (
    BasePath,
    ServiceNameMap,
    build_service_name_map,
)
from repowise.core.workspace.update import analysis_config_changed, run_cross_repo_hooks
from repowise.core.workspace.update.phases import ANALYSIS_CONFIG_FILENAME

from ._repo_index import make_repo_index, store_units

View = dict[str, Any]


def _write(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")


def _contract(repo: str, service: str | None, cid: str, role: str, **meta: Any) -> Contract:
    kind = cid.split("::", 1)[0]
    file = f"{service}/main.go" if service else "main.go"
    return Contract(repo, cid, kind, role, file, "f", 0.85, service=service, line=7, meta=meta)


def _link(
    cid: str, caller: tuple[str, str | None], server: tuple[str, str | None], **over: Any
) -> ContractLink:
    row: dict[str, Any] = {
        "contract_id": cid,
        "contract_type": cid.split("::", 1)[0],
        "match_type": "exact",
        "confidence": 0.8,
        "provider_repo": server[0],
        "provider_file": f"{server[1]}/main.go" if server[1] else "main.go",
        "provider_symbol": "f",
        "provider_service": server[1],
        "consumer_repo": caller[0],
        "consumer_file": f"{caller[1]}/main.go" if caller[1] else "main.go",
        "consumer_symbol": "f",
        "consumer_service": caller[1],
        "strategy": "exact_id",
    }
    return ContractLink(**{**row, **over})


def _view(
    root: Path,
    files: dict[str, str],
    services: dict[str, RepoServices],
    contracts: list[Contract] | None = None,
    links: list[ContractLink] | None = None,
) -> View:
    """The run view of a workspace holding *files* (``<repo>/<path>``, or a file at its root)."""
    _write(root, files)
    names = build_service_name_map({r: root / r for r in services}, root, services)
    store = ContractStore(
        contracts=contracts or [], contract_links=links or [], service_names=names.to_dict()
    )
    return build_run_view(store, services, LIBRARIES, services)


def _nodes(view: View) -> dict[str, View]:
    return {n["name"]: n for n in view["nodes"]}


def _edges(view: View) -> dict[tuple[str, str, str], View]:
    name = {n["id"]: n["name"] for n in view["nodes"]}
    return {(name[e["source"]], e["kind"], name[e["target"]]): e for e in view["edges"]}


CODE = {"shop/web/main.go": "package main\n", "shop/orders/main.go": "package main\n"}
SHOP = {"shop": RepoServices(("libs/db", "orders", "web"))}
LIBRARIES = {"shop": {"orders": ("libs/db",)}}
COMPOSE = """services:
  web:
    build: web
    ports: ["80:80"]
    environment:
      ORDERS_URL: http://orders:8080
      PAY_URL: https://api.stripe.com/v1
  orders:
    build: orders
    command: serve
    ports: ["8080:8080"]
    environment:
      DATABASE_URL: postgres://u:p@db:5432/x
      CACHE_HOST: cache
      CORS_ORIGIN: http://web:80
  mailer: {build: orders, command: run mail-worker}
  db: {image: 'postgres:16'}
  cache: {image: 'redis:7'}
  migrate: {image: 'flyway/flyway'}
"""


def test_deploy_files_give_programs_stores_and_outside_systems(tmp_path: Path) -> None:
    view = _view(tmp_path, {**CODE, "shop/compose.yml": COMPOSE}, SHOP)
    nodes = _nodes(view)
    assert {n: (r["kind"], r["repo"], r["path"]) for n, r in nodes.items()} == {
        "web": ("app", "shop", "web"),
        "orders": ("app", "shop", "orders"),
        "mailer": ("worker", "shop", "orders"),
        "db": ("store", None, None),
        "cache": ("store", None, None),
        "api.stripe.com": ("outside", None, None),
        "flyway": ("unplaced", None, None),
    }
    assert nodes["db"]["detail"] == {"product": "postgres"}
    assert nodes["orders"]["service_id"] == "shop::orders"
    assert nodes["orders"]["libraries"] == ["shop::libs/db"]
    assert nodes["orders"]["evidence"][0] == {
        "repo": "shop",
        "file": "compose.yml",
        "line": None,
        "says": "orders builds orders",
        "says_own": None,
    }
    # An address in a CORS list is one that may call in, so orders calls no web.
    edges = _edges(view)
    assert set(edges) == {
        ("web", "calls", "orders"),
        ("web", "calls", "api.stripe.com"),
        ("orders", "uses", "db"),
        ("orders", "uses", "cache"),
    }
    call = edges[("web", "calls", "orders")]
    assert (call["basis"], call["count"], call["level"]) == ("config", 0, None)
    assert [e["says"] for e in call["evidence"]] == ["web sets ORDERS_URL to orders"]
    assert view["services_first"] == {
        "show": True,
        "offer": True,
        "why": "3 units in the deploy files, 1 known connection",
        "running": 3,
        "connections": 1,
    }


def test_a_matched_contract_says_more_than_the_configuration(tmp_path: Path) -> None:
    route = "http::GET::/orders"
    view = _view(
        tmp_path,
        {**CODE, "shop/compose.yml": COMPOSE},
        SHOP,
        [
            _contract("shop", "web", route, "consumer"),
            _contract("shop", "orders", route, "provider"),
        ],
        [
            _link(route, ("shop", "web"), ("shop", "orders"), strategy="prefix_stripped"),
            _link(route, ("shop", "web"), ("shop", "orders")),
        ],
    )
    call = _edges(view)[("web", "calls", "orders")]
    assert (call["basis"], call["protocol"], call["count"]) == ("contract", "http", 1)
    assert call["level"] == "unmeasured"  # the best of its links
    assert call["evidence"] == [
        {"repo": "shop", "file": file, "line": 7, "says": says, "says_own": None}
        for file, says in (
            ("web/main.go", "calls GET /orders"),
            ("orders/main.go", "serves GET /orders"),
        )
    ]


def test_a_program_says_what_its_service_provides_when_it_alone_runs_it(tmp_path: Path) -> None:
    contracts = [
        _contract("shop", "web", "grpc::shop.Web/*", "provider"),
        # A copy of the .proto: not what the program serves.
        _contract("shop", "web", "grpc::shop.Web/Get", "provider"),
        _contract("shop", "web", "http::GET::/orders", "consumer"),
        _contract("shop", "orders", "http::GET::/orders", "provider"),
    ]
    compose = {**CODE, "shop/compose.yml": COMPOSE}
    nodes = _nodes(_view(tmp_path, compose, SHOP, contracts))
    assert nodes["web"]["provides"] == {"grpc": 1}
    # The mailer runs the same code, and which of the two serves it is not known.
    assert nodes["orders"]["provides"] == nodes["mailer"]["provides"] == {}


def test_a_link_from_the_host_alone_does_not_say_the_route_is_served(tmp_path: Path) -> None:
    link = _link("http::GET::/x", ("shop", "web"), ("shop", "orders"), provider_file="")
    view = _view(tmp_path, {**CODE, "shop/compose.yml": COMPOSE}, SHOP, [], [link])
    call = _edges(view)[("web", "calls", "orders")]
    assert [e["says"] for e in call["evidence"]] == ["calls GET /x"]


def test_a_whole_grpc_service_is_named_without_its_wildcard(tmp_path: Path) -> None:
    link = _link("grpc::shop.Orders/*", ("shop", "web"), ("shop", "orders"))
    view = _view(tmp_path, {**CODE, "shop/compose.yml": COMPOSE}, SHOP, [], [link])
    call = _edges(view)[("web", "calls", "orders")]
    says = [e["says"] for e in call["evidence"]]
    assert says == ["calls shop.Orders", "serves shop.Orders"]
    assert call["whole_services"]


def test_topics_join_the_programs_of_their_code(tmp_path: Path) -> None:
    view = _view(
        tmp_path,
        {**CODE, "shop/compose.yml": COMPOSE},
        SHOP,
        [
            _contract("shop", "web", "topic::paid", "provider", topic="Paid", broker="kafka"),
            _contract("shop", "libs/db", "topic::paid-queue", "consumer", topic="paid-queue"),
            _contract("shop", "web", "topic::audit", "provider", topic="audit"),
        ],
        [
            _link(
                "topic::paid",
                ("shop", "libs/db"),
                ("shop", "web"),
                consumer_contract_id="topic::paid-queue",
            )
        ],
    )
    nodes, edges = _nodes(view), _edges(view)
    # The queue is delivered what the topic it is bound to gets, by the worker
    # that ships the library reading it.
    assert ("web", "publishes", "Paid") in edges
    assert ("Paid", "delivers", "mailer") in edges
    assert "paid-queue" not in nodes
    assert "unread" not in nodes["Paid"] and "unwritten" not in nodes["Paid"]
    assert nodes["audit"]["unread"] is True


def test_a_gateway_routes_to_the_programs_it_names(tmp_path: Path) -> None:
    gateway = (
        "spring:\n  cloud:\n    gateway:\n      routes:\n"
        "        - {id: a, uri: 'lb://orders', predicates: ['Path=/api/orders/**']}\n"
        "        - {id: b, uri: 'lb://stock', predicates: ['Path=/api/stock/**']}\n"
    )
    files = {
        **CODE,
        "shop/stock/main.go": "package main\n",
        "shop/web/src/main/resources/application.yml": gateway,
        "shop/compose.yml": (
            "services:\n  web: {build: web}\n  orders: {build: orders}\n  stock: {build: stock}\n"
        ),
    }
    view = _view(tmp_path, files, {"shop": RepoServices(("orders", "stock", "web"))})
    assert _nodes(view)["web"]["kind"] == "gateway"
    assert {k for k in _edges(view) if k[1] == "routes"} == {
        ("web", "routes", "orders"),
        ("web", "routes", "stock"),
    }


def test_a_gateway_routes_to_the_program_of_the_service_on_a_localhost_port(tmp_path: Path) -> None:
    clusters = {"o": {"Destinations": {"d": {"Address": "http://localhost:5001"}}}}
    routes = {"o": {"ClusterId": "o", "Match": {"Path": "/orders/{**rest}"}}}
    launch = {"profiles": {"http": {"applicationUrl": "http://localhost:5001"}}}
    files = {
        "shop/Proxy/Proxy.csproj": "<Project/>",
        "shop/Proxy/appsettings.json": json.dumps(
            {"ReverseProxy": {"Routes": routes, "Clusters": clusters}}
        ),
        "shop/Orders/Orders.csproj": "<Project/>",
        "shop/Orders/Properties/launchSettings.json": json.dumps(launch),
        "shop/compose.yml": "services:\n  edge: {build: Proxy}\n  orders-api: {build: Orders}\n",
    }
    view = _view(tmp_path, files, {"shop": RepoServices(("Orders", "Proxy"))})
    assert {k for k in _edges(view) if k[1] == "routes"} == {("Proxy", "routes", "Orders")}


def test_code_nothing_deploys_can_run_when_it_serves(tmp_path: Path) -> None:
    route = "http::GET::/orders"
    view = _view(
        tmp_path,
        {"api/main.go": "package main\n", "app/main.go": "package main\n"},
        {"api": RepoServices(), "app": RepoServices()},
        [_contract("app", None, route, "consumer"), _contract("api", None, route, "provider")],
        [_link(route, ("app", None), ("api", None))],
    )
    nodes = _nodes(view)
    assert (nodes["api"]["kind"], nodes["api"]["basis"]) == ("app", "runnable_code")
    assert (nodes["app"]["kind"], nodes["app"]["basis"]) == ("client", "contract")
    assert all(n["evidence"] for n in view["nodes"])
    assert view["services_first"]["show"] is False
    assert [n["code"] for n in view["notes"]] == ["no_deploy_files", "no_deploy_files"]


def test_a_repo_with_nothing_in_the_view_is_named(tmp_path: Path) -> None:
    files = {"shop/compose.yml": "services:\n  db: {image: 'postgres:16'}\n", "docs/a.md": ""}
    view = _view(tmp_path, files, {"shop": RepoServices(), "docs": RepoServices()})
    assert [(n["repo"], n["code"]) for n in view["notes"]] == [("docs", "nothing_found")]
    assert visible_run_view(view, ["shop"])["notes"] == []


def test_workloads_with_an_unreadable_image_are_counted_and_not_listed(tmp_path: Path) -> None:
    chart = (
        "apiVersion: apps/v1\nkind: Deployment\nmetadata: {{name: {name}}}\n"
        "spec:\n  template:\n    spec:\n      containers:\n"
        "        - name: main\n          image: '{{{{ .Values.image }}}}'\n"
    )
    files = {
        **CODE,
        "shop/compose.yml": COMPOSE,
        "shop/chart/Chart.yaml": "name: shop\n",
        "shop/chart/templates/a.yaml": chart.format(name="ledger"),
        "shop/chart/templates/b.yaml": chart.format(name="billing"),
        "shop/chart/templates/c.yaml": chart.format(name="orders"),
    }
    view = _view(tmp_path, files, SHOP)
    assert {"main", "ledger", "billing"}.isdisjoint(_nodes(view))
    assert any("c.yaml" in e["file"] for e in _nodes(view)["orders"]["evidence"])
    text = "2 entries in the deploy files are not matched to a program (no image name in the file)."
    assert view["notes"] == [{"repo": None, "code": "unread_images", "text": text}]
    assert visible_run_view({**view, "repos": ["shop", "x"]}, ["shop"])["notes"] == []


def test_deploy_files_that_fail_are_counted(tmp_path: Path) -> None:
    deep = "services:\n  odd:\n    image: org/odd\n    x: " + "[" * 5000 + "]" * 5000
    files = {**CODE, "shop/compose.yml": COMPOSE, "shop/deploy/compose.yml": deep}
    view = _view(tmp_path, files, SHOP)
    assert "orders" in _nodes(view)
    text = "1 deploy or settings file could not be read"
    assert view["notes"] == [{"repo": None, "code": "unread_files", "text": text}]


def test_two_programs_on_one_store_are_connected(tmp_path: Path) -> None:
    files = {
        **CODE,
        "shop/compose.yml": (
            "services:\n"
            "  web: {build: web, environment: {DB_HOST: db}}\n"
            "  orders: {build: orders, environment: {DB_HOST: db}}\n"
            "  db: {image: 'postgres:16'}\n"
        ),
    }
    view = _view(tmp_path, files, {"shop": RepoServices(("orders", "web"))})
    assert view["services_first"]["connections"] == 1


@pytest.mark.parametrize(
    ("host", "target"),
    [
        ("api", "api"),
        ("api.prod", "api"),
        ("api.prod.svc.cluster.local", "api"),
        ("api.openai.com", "api.openai.com"),
        ("api.io", None),
    ],
)
def test_a_public_host_is_not_the_program_of_its_first_label(
    tmp_path: Path, host: str, target: str | None
) -> None:
    files = {
        "shop/web/main.go": "package main\n",
        "shop/api/main.go": "package main\n",
        "shop/compose.yml": (
            f"services:\n  api: {{build: api}}\n"
            f"  web: {{build: web, environment: {{UPSTREAM_URL: 'http://{host}'}}}}\n"
        ),
    }
    view = _view(tmp_path, files, {"shop": RepoServices(("api", "web"))})
    called = {to for _, kind, to in _edges(view) if kind == "calls"}
    assert called == {target or host}


@pytest.mark.parametrize(
    ("host", "outside"), [("cache.default", set()), ("api.stripe.com", {"api.stripe.com"})]
)
def test_a_host_in_another_namespace_is_not_an_outside_system(
    tmp_path: Path, host: str, outside: set[str]
) -> None:
    files = {
        "shop/web/main.go": "package main\n",
        "shop/compose.yml": f"services:\n  web: {{build: web, environment: {{A_URL: 'http://{host}'}}}}\n",
    }
    view = _view(tmp_path, files, {"shop": RepoServices(("web",))})
    assert {n["name"] for n in view["nodes"] if n["kind"] == "outside"} == outside


def test_programs_of_one_service_are_told_apart_by_folder(tmp_path: Path) -> None:
    sub = _contract("shop", "svc", "topic::jobs", "consumer", topic="jobs")
    sub.file_path = "svc/worker/sub.go"
    shared = _contract("shop", "svc", "topic::out", "provider", topic="out")
    shared.file_path = "svc/common/pub.go"
    files = {
        "shop/svc/api/Dockerfile": 'FROM golang\nCMD ["api"]\n',
        "shop/svc/api/main.go": "package main\n",
        "shop/svc/worker/Dockerfile": 'FROM golang\nCMD ["work"]\n',
        "shop/svc/worker/main.go": "package main\n",
        "shop/compose.yml": (
            "services:\n  api: {build: svc/api, ports: ['80:80']}\n  billing: {build: svc/worker}\n"
        ),
    }
    view = _view(tmp_path, files, {"shop": RepoServices(("svc",))}, [sub, shared])
    # Nothing says which of the two runs the code they share, so its topic is left out,
    # and a topic read there is not called unread.
    assert set(_edges(view)) == {("jobs", "delivers", "billing")}
    assert _edges(view)[("jobs", "delivers", "billing")]["level"] == "unmeasured"


def test_a_topic_sent_by_a_program_not_known_is_not_called_unwritten(tmp_path: Path) -> None:
    files = {
        "a/x/main.go": "package main\n",
        "a/y/main.go": "package main\n",
        "a/compose.yml": "services:\n  x: {build: x}\n  y: {build: y}\n",
        "b/main.go": "package main\n",
    }
    view = _view(
        tmp_path,
        files,
        {"a": RepoServices(("x", "y")), "b": RepoServices()},
        [
            _contract("a", None, "topic::orders.created", "provider", topic="orders.created"),
            _contract("b", None, "topic::orders.*", "consumer", topic="orders.*"),
        ],
        [
            _link(
                "topic::orders.created",
                ("b", None),
                ("a", None),
                consumer_contract_id="topic::orders.*",
            )
        ],
    )
    assert set(_edges(view)) == {("orders.created", "delivers", "b")}
    topic = _nodes(view)["orders.created"]
    assert "unwritten" not in topic and "unread" not in topic


def test_a_file_beside_the_one_deployed_folder_is_a_guess(tmp_path: Path) -> None:
    jobs = _contract("shop", "svc", "topic::jobs", "provider", topic="jobs")
    jobs.file_path = "svc/api/pub.go"
    host = "http::GET::/pay"
    pay = _contract("shop", "svc", host, "consumer", external=True, host="pay.io", path="/pay")
    pay.file_path = "svc/api/pay.go"
    files = {
        "shop/svc/worker/main.go": "package main\n",
        "shop/svc/api/pub.go": "package api\n",
        "shop/compose.yml": "services:\n  billing: {build: svc/worker}\n",
    }
    view = _view(tmp_path, files, {"shop": RepoServices(("svc",))}, [jobs, pay])
    assert {k: e["level"] for k, e in _edges(view).items()} == {
        ("billing", "publishes", "jobs"): "guess",
        ("billing", "calls", "pay.io"): "guess",
    }


def test_a_library_of_programs_in_several_folders_is_given_to_none(tmp_path: Path) -> None:
    files = {
        "shop/web/main.go": "package main\n",
        "shop/pay/main.go": "package main\n",
        "shop/libs/db/main.go": "package db\n",
        "shop/compose.yml": "services:\n  web: {build: web}\n  pay: {build: pay}\n",
    }
    services = {"shop": RepoServices(("libs/db", "pay", "web"))}
    _write(tmp_path, files)
    names = build_service_name_map({"shop": tmp_path / "shop"}, tmp_path)
    sent = _contract("shop", "libs/db", "topic::jobs", "provider", topic="jobs")
    store = ContractStore(contracts=[sent], service_names=names.to_dict())
    shipped = {"shop": {"web": ("libs/db",), "pay": ("libs/db",)}}
    view = build_run_view(store, services, shipped, services)
    assert set(_nodes(view)) == {"pay", "web"} and view["edges"] == []


def test_code_in_the_folder_of_an_image_is_given_to_it_as_a_guess(tmp_path: Path) -> None:
    files = {
        "shop/main.go": "package main\n",
        "shop/tools/main.go": "package main\n",
        "shop/compose.yml": "services:\n  web: {build: .}\n",
    }
    sent = _contract("shop", "tools", "topic::jobs", "provider", topic="jobs")
    view = _view(tmp_path, files, {"shop": RepoServices(("tools",))}, [sent])
    assert _edges(view)[("shop", "publishes", "jobs")]["level"] == "guess"


def test_the_one_program_of_a_service_has_the_name_of_the_service(tmp_path: Path) -> None:
    """The system map calls it that. Two programs of one service keep their deploy names."""
    files = {
        "shop/cart/src/main.go": "package main\n",
        "shop/pay/main.go": "package main\n",
        "shop/compose.yml": (
            "services:\n  basket: {build: cart/src}\n"
            "  pay-api: {build: pay, command: serve}\n  pay-jobs: {build: pay, command: work}\n"
        ),
    }
    services = RepoServices(("cart/src", "pay"), packages={"cart/src": "github.com/acme/cart"})
    view = _view(tmp_path, files, {"shop": services})
    nodes = {n["name"]: n for n in view["nodes"]}
    assert set(nodes) == {"cart", "pay-api", "pay-jobs"}
    assert [e["says"] for e in nodes["cart"]["evidence"]] == ["basket builds cart/src"]


def test_a_program_picked_from_several_on_one_folder_is_a_guess(tmp_path: Path) -> None:
    route = "http::GET::/pay"
    view = _view(
        tmp_path,
        {
            "shop/orders/main.go": "package main\n",
            "shop/pay/main.go": "package main\n",
            "shop/compose.yml": (
                "services:\n  orders: {build: orders, ports: ['80:80']}\n"
                "  mailer: {build: orders, command: run mail-worker}\n  pay: {build: pay}\n"
            ),
        },
        {"shop": RepoServices(("orders", "pay"))},
        [],
        [_link(route, ("shop", "orders"), ("shop", "pay"))],
    )
    assert _edges(view)[("orders", "calls", "pay")]["level"] == "guess"


def test_a_link_with_one_end_left_out_leaves_no_program_behind(tmp_path: Path) -> None:
    route = "http::GET::/x"
    files = {
        "shop/svc/a/Dockerfile": 'FROM golang\nCMD ["a"]\n',
        "shop/svc/a/main.go": "package main\n",
        "shop/svc/b/Dockerfile": 'FROM golang\nCMD ["b"]\n',
        "shop/svc/b/main.go": "package main\n",
        "shop/compose.yml": "services:\n  a: {build: svc/a}\n  b: {build: svc/b}\n",
        "app/main.go": "package main\n",
    }
    services = {"shop": RepoServices(("svc",)), "app": RepoServices()}
    view = _view(tmp_path, files, services, [], [_link(route, ("shop", "svc"), ("app", None))])
    assert set(_nodes(view)) == {"a", "b"}


@pytest.mark.parametrize("beside", ["", "  worker: {build: ., command: work, environment: *db}\n"])
def test_a_migration_is_no_program_of_the_system(tmp_path: Path, beside: str) -> None:
    files = {
        "shop/app.py": "x = 1\n",
        "shop/Dockerfile": "FROM python\nCMD serve\n",
        "shop/compose.yml": (
            "services:\n"
            "  migrate: {build: ., command: migrate, environment: &db {DB_HOST: db}}\n"
            "  api:\n"
            "    build: .\n"
            "    environment: *db\n"
            "    depends_on: {migrate: {condition: service_completed_successfully}}\n"
            "  db: {image: postgres}\n" + beside
        ),
    }
    view = _view(tmp_path, files, {"shop": RepoServices()})
    names = {n["name"] for n in view["nodes"] if n["kind"] != "store"}
    if beside:
        assert names == {"api", "worker"}
        assert view["services_first"]["show"] is True
    else:
        # The one program left goes by its service's name, and one program is no system.
        assert names == {"shop"}
        assert view["services_first"]["show"] is False


@pytest.mark.parametrize(("command", "running"), [("serve", 1), ("", 2)])
def test_copies_of_one_command_count_once(command: str, running: int) -> None:
    nodes = [
        {
            "id": name,
            "name": name,
            "kind": "app",
            "basis": "deploy_file",
            "repo": "shop",
            "path": "",
            "detail": {"command": command} if command else {},
        }
        for name in ("a", "b")
    ]
    assert services_first(nodes, [])["running"] == running


@pytest.mark.parametrize(
    ("ends", "offer"),
    [
        (("app", "app"), True),
        (("client", "app"), True),
        (("app", "outside"), False),
        (("app", "store"), False),
        (("app", "unplaced"), False),
    ],
)
def test_a_link_between_two_parts_of_the_code_offers_the_view(
    ends: tuple[str, str], offer: bool
) -> None:
    """No deploy file starts them, so the view does not open first."""
    nodes = [
        {"id": str(i), "name": kind, "kind": kind, "basis": "runnable_code", "repo": "shop"}
        for i, kind in enumerate(ends)
    ]
    nodes = [{**n, "path": n["id"], "detail": {}} for n in nodes]
    kind = "uses" if ends[1] == "store" else "calls"
    first = services_first(iter(nodes), [{"source": "0", "target": "1", "kind": kind}])
    assert (first["show"], first["offer"]) == (False, offer)


# -- a reader who may see some of the repos --------------------------------


@pytest.fixture
def two_repos(tmp_path: Path) -> View:
    """``orders`` and ``billing``, joined by a topic and a store, one compose file above both."""
    files = {
        "orders/main.go": "package main\n",
        "orders/Dockerfile": "FROM scratch\nCOPY main.go /\nCMD orders\n",
        "billing/main.go": "package main\n",
        "billing/Dockerfile": "FROM scratch\nCOPY main.go /\nCMD billing\n",
        "compose.yml": (
            "services:\n"
            "  orders:\n"
            "    build: orders\n"
            "    environment: {BILLING_URL: 'http://billing:80', DB_HOST: db}\n"
            "  billing: {build: billing, environment: {DB_HOST: db}}\n"
            "  db: {image: 'postgres:16'}\n"
        ),
    }
    return _view(
        tmp_path,
        files,
        {"orders": RepoServices(), "billing": RepoServices()},
        [
            _contract("orders", None, "topic::placed", "provider", topic="placed"),
            _contract("billing", None, "topic::placed", "consumer", topic="placed"),
            _contract("orders", None, "topic::quiet", "provider", topic="quiet"),
        ],
    )


def test_a_reader_of_every_repo_sees_the_whole_view(two_repos: View) -> None:
    assert visible_run_view(two_repos, ["billing", "orders", "other"]) is two_repos
    assert ("orders", "calls", "billing") in _edges(two_repos)
    assert {e["repo"] for e in _nodes(two_repos)["db"]["evidence"]} == {None}


def test_a_hidden_repo_leaves_no_trace(two_repos: View) -> None:
    before = repr(two_repos)
    view = visible_run_view(two_repos, ["orders"])
    assert "billing" not in repr(view)
    assert view["repos"] == ["orders"]
    # The compose file above the repos can name any of them, so no program or
    # store read from it is left, nor what is only listed for a link to one.
    assert view["nodes"] == [] and view["edges"] == []
    assert two_repos["services_first"]["offer"] is True
    assert (view["services_first"]["running"], view["services_first"]["offer"]) == (0, False)
    assert repr(two_repos) == before


def test_a_shared_topic_says_only_what_the_visible_repo_wrote(tmp_path: Path) -> None:
    sent = [
        _contract("a", None, "topic::placed", "provider", topic="placed", broker="kafka"),
        _contract("b", None, "topic::Placed", "consumer", topic="Placed"),
        _contract("b", None, "topic::quiet", "consumer", topic="quiet"),
    ]
    rows = [
        _contract("a", None, "topic::placed", "provider", topic="placed", broker="kafka")
        for _ in range(MAX_EVIDENCE + 5)
    ]
    for line, row in enumerate(rows, 100):
        row.line = line
    code = {"a/main.go": "package main\n", "b/main.go": "package main\n"}
    link = _link("topic::placed", ("b", None), ("a", None), consumer_contract_id="topic::Placed")
    services = {"a": RepoServices(), "b": RepoServices()}
    view = _view(tmp_path, code, services, [*rows, *sent], [link])
    whole = _nodes(view)["placed"]
    # The cap is for each repo, so many rows of one do not push out the other's.
    assert whole["evidence_total"] == MAX_EVIDENCE + 7
    assert [e["repo"] for e in whole["evidence"]].count("a") == MAX_EVIDENCE
    # A reader of ``a`` is told of its own rows over the cap, and of no other.
    assert whole["evidence_more"] == {"a": 6}
    of_a = _nodes(visible_run_view(view, ["a"]))["placed"]
    assert (len(of_a["evidence"]), of_a["evidence_total"]) == (MAX_EVIDENCE, MAX_EVIDENCE + 6)
    seen = _nodes(visible_run_view(view, ["b"]))
    assert "evidence_more" not in seen["placed"]
    assert set(seen) == {"b", "placed", "quiet"}
    assert [e["says"] for e in seen["placed"]["evidence"]] == ["reads Placed"]
    assert seen["placed"]["evidence_total"] == 1
    # "No sender found" is true for one topic, and saying so for it alone would
    # tell that the other has a hidden one.
    assert _nodes(view)["quiet"]["unwritten"] is True
    assert whole["detail"] == {"broker": "kafka"}
    assert not any("unwritten" in n or n["detail"] for n in seen.values())


def _event(repo: str, role: str, *, named: bool, name: str = "Zz.My:OrderPlaced") -> Contract:
    """A MassTransit end; *named* when *repo* writes or declares the full type name itself."""
    mark = {NAMED_HERE: True} if named else {}
    cid = f"topic::{name.lower()}"
    return _contract(repo, None, cid, role, topic=name, broker="masstransit", **mark)


def _view_of_events(root: Path, contracts: list[Contract]) -> View:
    repos = {c.repo for c in contracts} | {"b"}
    code = {f"{r}/main.go": "package main\n" for r in repos}
    # It also calls out, so ``a`` is linked to more than the topic.
    out = _contract("a", None, "http::GET::/x", "consumer", host="api.stripe.com", external=True)
    return _view(root, code, {r: RepoServices() for r in sorted(repos)}, [*contracts, out])


@pytest.mark.parametrize("role", ["provider", "consumer"])
@pytest.mark.parametrize("both_ends", [False, True])
def test_a_type_only_a_hidden_repo_declares_is_not_named(
    tmp_path: Path, role: str, both_ends: bool
) -> None:
    other = "consumer" if role == "provider" else "provider"
    rows = [_event("a", role, named=False)]
    if both_ends:
        rows.append(_event("b", other, named=True))
    view = _view_of_events(tmp_path, rows)
    assert "Zz.My:OrderPlaced" in _nodes(view)
    seen = visible_run_view(view, ["a"])
    assert set(_nodes(seen)) == {"a", "api.stripe.com"}
    assert "orderplaced" not in repr(seen).lower()
    # Its own code is still what lists the program, and what it provides is what it names.
    program = _nodes(seen)["a"]
    says = "sends a message" if role == "provider" else "reads messages"
    assert [e["says"] for e in program["evidence"]] == [says]
    assert program["provides"] == {}
    assert visible_run_view(view, ["a", "b"]) is view


def test_a_type_a_visible_repo_names_is_shown(tmp_path: Path) -> None:
    view = _view_of_events(
        tmp_path, [_event("a", "provider", named=False), _event("c", "consumer", named=True)]
    )
    seen = visible_run_view(view, ["a", "c"])
    assert ("a", "publishes", "Zz.My:OrderPlaced") in _edges(seen)
    assert ("Zz.My:OrderPlaced", "delivers", "c") in _edges(seen)
    assert set(_nodes(visible_run_view(view, ["c"]))) == {"c", "Zz.My:OrderPlaced"}


def test_a_view_stored_without_the_marks_names_nothing_of_a_hidden_repo(tmp_path: Path) -> None:
    call = _contract(
        "a", None, "http::GET::/ledger/x", "consumer", method="GET", declared_path="/x"
    )
    view = _view_of_events(
        tmp_path, [_event("a", "provider", named=False), _event("c", "consumer", named=True), call]
    )
    for row in (*view["nodes"], *view["edges"]):
        for key in ("named_by", "provides_own"):
            row.pop(key, None)
        for evidence in row["evidence"]:
            del evidence["says_own"]
    assert "Zz.My:OrderPlaced" in _nodes(visible_run_view(view, ["a", "b", "c"]))
    seen = visible_run_view(view, ["a"])
    assert set(_nodes(seen)) == {"a", "api.stripe.com"}
    assert {e["says"] for e in _nodes(seen)["a"]["evidence"]} == {""}
    assert not any(word in repr(seen).lower() for word in ("orderplaced", "ledger"))


def test_a_view_that_was_cut_down_can_be_cut_down_again(tmp_path: Path) -> None:
    view = _view_of_events(
        tmp_path, [_event("a", "provider", named=False), _event("c", "consumer", named=True)]
    )
    assert visible_run_view(visible_run_view(view, ["a", "c"]), ["a"]) == visible_run_view(
        view, ["a"]
    )


def test_the_base_path_of_a_hidden_server_is_not_told(tmp_path: Path) -> None:
    placed = _contract(
        "a", None, "http::GET::/ledger/x", "consumer", method="GET", declared_path="/x"
    )
    view = _view_of_events(tmp_path, [placed, _event("a", "provider", named=True)])
    assert [e["says"] for e in _nodes(view)["a"]["evidence"]] == ["calls GET /ledger/x"]
    seen = visible_run_view(view, ["a"])
    assert [e["says"] for e in _nodes(seen)["a"]["evidence"]] == ["calls GET /x"]
    assert "ledger" not in repr(seen)


@pytest.mark.parametrize("hidden", [True, False])
def test_a_base_path_is_told_when_a_visible_repo_gives_it(hidden: bool) -> None:
    file = "cfg/auth.yml" if hidden else "a/svc/application.yml"
    names = ServiceNameMap(
        repos=frozenset({"a", "cfg"}),
        base_paths=(BasePath("a", "", "/ledger", "spring_base_path", file),),
    )
    base = {"method": "GET", "path": "/ledger/x", "declared_path": "/x"}
    contracts = [
        _contract("a", "svc", "http::GET::/ledger/x", "provider", **base),
        _contract("a", "web", "http::GET::/ledger/x", "consumer", **base),
    ]
    link = _link("http::GET::/ledger/x", ("a", "web"), ("a", "svc"))
    store = ContractStore(contracts=contracts, contract_links=[link], service_names=names.to_dict())
    services = {"a": RepoServices(("svc", "web")), "cfg": RepoServices()}
    view = build_run_view(store, services, {}, services)
    seen = visible_run_view(view, ["a"])
    (edge,) = seen["edges"]
    (whole,) = view["edges"]
    assert {e["says"] for e in whole["evidence"]} == {"calls GET /ledger/x", "serves GET /ledger/x"}
    if hidden:
        assert "ledger" not in repr(seen)
        assert {e["says"] for e in edge["evidence"]} == {"calls GET /x", "serves GET /x"}
    else:
        assert edge["evidence"] == whole["evidence"]


def test_the_base_path_of_a_call_placed_by_its_host_is_not_told(tmp_path: Path) -> None:
    code = {"a/main.go": "package main\n", "b/main.go": "package main\n"}
    cid = "http::GET::/ledger/x"
    contracts = [
        _contract("a", None, cid, "consumer", method="GET", declared_path="/x"),
        _contract("b", None, "http::GET::/other", "provider", method="GET"),
    ]
    link = _link(cid, ("a", None), ("b", None), provider_file="", strategy="host_only")
    services = {"a": RepoServices(), "b": RepoServices(), "cfg": RepoServices()}
    view = _view(tmp_path, code, services, contracts, [link])
    (whole,) = view["edges"]
    assert [e["says"] for e in whole["evidence"]] == ["calls GET /ledger/x"]
    seen = visible_run_view(view, ["a", "b"])
    (edge,) = seen["edges"]
    assert [e["says"] for e in edge["evidence"]] == ["calls GET /x"]
    assert "ledger" not in repr(seen)


def test_a_hidden_caller_is_not_told_by_the_code_it_calls(tmp_path: Path) -> None:
    code = {"a/main.go": "package main\n", "b/main.go": "package main\n"}
    contracts = [
        _contract("a", None, "http::GET::/admin", "consumer"),
        _contract("b", None, "http::GET::/health", "provider"),
        _contract("b", None, "http::GET::/admin", "provider"),
    ]
    link = _link("http::GET::/admin", ("a", None), ("b", None))
    view = _view(tmp_path, code, {"a": RepoServices(), "b": RepoServices()}, contracts, [link])
    # Which of its routes is called is said on the edge, not on the program.
    assert [e["says"] for e in _nodes(view)["b"]["evidence"]] == ["serves GET /health"]
    assert visible_run_view(view, ["b"])["nodes"] == []


def test_a_file_above_the_repos_is_for_a_reader_of_all() -> None:
    def row(root_file: bool, **more: Any) -> View:
        evidence = [{"repo": "a", "file": "f", "line": None, "says": ""}]
        return {**more, "repos": ["a"], "evidence": evidence, "root_file": root_file}

    def program(name: str, root_file: bool) -> View:
        of = {"name": name, "kind": "app", "basis": "deploy_file", "repo": "a", "path": name}
        return row(root_file, id=name, detail={}, **of)

    edges = [
        row(False, source="x", target="y", kind="calls"),
        row(True, source="y", target="x", kind="calls"),
    ]
    nodes = [program("x", False), program("y", False), program("z", True)]
    view = {"repos": ["a", "b"], "nodes": nodes, "edges": edges, "notes": []}
    seen = visible_run_view(view, ["a"])
    assert set(_nodes(seen)) == {"x", "y"}
    assert set(_edges(seen)) == {("x", "calls", "y")}


def test_what_a_hidden_repo_deploys_is_not_shown_by_name(tmp_path: Path) -> None:
    files = {
        "a/compose.yml": (
            "services:\n  ledger: {image: 'postgres:16'}\n  acme: {image: 'corp/tool:secret'}\n"
        ),
        "b/main.go": "package main\n",
        "b/compose.yml": (
            "services:\n"
            "  web: {build: ., environment: {DB_URL: 'postgres://ledger:5432/x'}}\n"
            "  tool: {image: 'corp/tool:1'}\n"
        ),
    }
    view = _view(tmp_path, files, {"a": RepoServices(), "b": RepoServices()})
    assert ("b", "uses", "ledger") in _edges(view)
    seen = visible_run_view(view, ["b"])
    assert {(n["kind"], n["repo"] or n["repos"][0]) for n in seen["nodes"]} == {
        ("app", "b"),
        ("unplaced", "b"),
    }
    assert seen["edges"] == []
    assert not any(word in repr(seen) for word in ("ledger", "secret", "postgres"))


def test_a_queue_reader_does_not_see_the_hidden_topic_it_is_bound_to(tmp_path: Path) -> None:
    view = _view(
        tmp_path,
        {"a/main.go": "package main\n", "b/main.go": "package main\n"},
        {"a": RepoServices(), "b": RepoServices()},
        [
            _contract("a", None, "topic::acme", "provider", topic="acme", broker="kafka"),
            _contract("b", None, "topic::queue", "consumer", topic="queue"),
        ],
        [_link("topic::acme", ("b", None), ("a", None), consumer_contract_id="topic::queue")],
    )
    assert ("acme", "delivers", "b") in _edges(view)
    seen = visible_run_view(view, ["b"])
    assert seen["nodes"] == [] and seen["edges"] == []
    assert "acme" not in repr(seen) and "kafka" not in repr(seen)


def test_a_gateway_to_hidden_programs_is_shown_as_a_program() -> None:
    def program(name: str, kind: str) -> View:
        evidence = [{"repo": name, "file": "f", "line": None, "says": ""}]
        row = {"id": name, "name": name, "kind": kind, "basis": "deploy_file", "repo": name}
        rest = {"path": "", "detail": {}, "root_file": False, "evidence_total": 1}
        return {**row, **rest, "repos": [name], "evidence": evidence}

    def route(target: str) -> View:
        evidence = [{"repo": "edge", "file": "f", "line": None, "says": ""}]
        row = {"source": "edge", "target": target, "kind": "routes", "repos": ["edge", target]}
        return {**row, "root_file": False, "evidence": evidence, "evidence_total": 1}

    view = {
        "repos": ["a", "b", "edge"],
        "nodes": [program("a", "app"), program("b", "app"), program("edge", "gateway")],
        "edges": [route("a"), route("b")],
        "notes": [],
    }
    assert _nodes(visible_run_view(view, ["a", "edge"]))["edge"]["kind"] == "app"
    assert view["nodes"][2]["kind"] == "gateway"


def test_a_program_needs_every_repo_it_was_read_from(tmp_path: Path) -> None:
    files = {
        "cart/main.go": "package main\n",
        "infra/k8s/compose.yml": "services:\n  cart: {build: ../../cart}\n",
    }
    view = _view(tmp_path, files, {"cart": RepoServices(), "infra": RepoServices()})
    assert _nodes(view)["cart"]["repos"] == ["cart", "infra"]
    assert visible_run_view(view, ["cart"])["nodes"] == []


@pytest.mark.parametrize(
    ("db", "infra", "why"),
    [
        ("build: ../infra", {"Dockerfile": "FROM postgres:16\n"}, "builds on postgres:16"),
        ("image: 'corp/infra:1'", {"Dockerfile": "FROM postgres:16\n"}, "builds on postgres:16"),
        (
            "image: '${DB_IMAGE}'",
            {"compose.yml": "services:\n  db: {image: 'postgres:16'}\n"},
            "db runs postgres:16",
        ),
    ],
)
def test_a_store_needs_every_repo_it_was_read_from(
    tmp_path: Path, db: str, infra: dict[str, str], why: str
) -> None:
    files = {
        "shop/main.go": "package main\n",
        "shop/compose.yml": (
            "services:\n"
            "  web: {build: ., environment: {DB_HOST: db, CACHE_HOST: cache}}\n"
            f"  db: {{{db}}}\n"
            "  cache: {image: 'redis:7'}\n"
        ),
        **{f"infra/{name}": text for name, text in infra.items()},
    }
    view = _view(tmp_path, files, {"shop": RepoServices(), "infra": RepoServices()})
    [store] = [n for n in view["nodes"] if n["name"] == "db" and "shop" in n["repos"]]
    assert store["repos"] == ["infra", "shop"] and store["detail"] == {"product": "postgres"}
    assert ("infra", why) in {(e["repo"], e["says"]) for e in store["evidence"]}
    seen = visible_run_view(view, ["shop"])
    assert set(_nodes(seen)) == {"shop", "cache"}
    assert set(_edges(seen)) == {("shop", "uses", "cache")}
    assert "postgres" not in repr(seen) and "infra" not in repr(seen)


@pytest.mark.parametrize("built", ["./postgres", "../infra/postgres"])
def test_a_store_two_files_of_a_repo_start_is_one_store(tmp_path: Path, built: str) -> None:
    folder = {"./postgres": "shop", "../infra/postgres": "infra"}[built]
    files = {
        "shop/compose.yml": f"services:\n  db: {{build: {built}}}\n",
        "shop/compose.prod.yml": "services:\n  db: {image: 'postgres:16'}\n",
        f"{folder}/postgres/Dockerfile": "FROM bitnami/postgresql:16\n",
    }
    view = _view(tmp_path, files, {"shop": RepoServices(), "infra": RepoServices()})
    assert [n["repos"] for n in view["nodes"]] == [["shop"]]


def test_a_store_known_from_several_repos_needs_one_of_them(tmp_path: Path) -> None:
    says = "services:\n  db: {image: 'postgres:16'}\n"
    files = {
        "shop/compose.yml": "services:\n  db: {image: '${DB_IMAGE}'}\n",
        "infra/compose.yml": says,
        "ops/compose.yml": says,
        "images/postgres/Dockerfile": "FROM postgres:16\n",
    }
    repos = ("shop", "infra", "ops", "images")
    view = _view(tmp_path, files, {r: RepoServices() for r in repos})
    [store] = [n for n in view["nodes"] if "shop" in n["repos"]]
    assert store["repos"] == ["infra", "shop"]


@pytest.mark.parametrize(
    ("shop", "infra"),
    [
        (
            {"compose.yml": "services:\n  postgres: {image: '${DB_IMAGE}'}\n"},
            {"compose.yml": "services:\n  postgres: {image: 'postgres:16'}\n"},
        ),
        (
            {"compose.yml": "services:\n  postgres: {image: '${DB_IMAGE}'}\n"},
            {"postgres/Dockerfile": "FROM postgres:16\nCMD postgres\n"},
        ),
        (
            {
                "compose.yml": "services:\n  db: {image: 'postgres:16'}\n",
                "compose.prod.yml": "services:\n  db: {image: '${DB_IMAGE}'}\n",
            },
            {"compose.yml": "services:\n  db: {image: 'postgres:16'}\n"},
        ),
        (
            {
                "compose.yml": "services:\n  db: {image: 'postgres:16'}\n",
                "compose.prod.yml": "services:\n  db: {image: '${DB_IMAGE}'}\n",
            },
            {"postgres/Dockerfile": "FROM postgres:16\n"},
        ),
        (
            {
                "compose.yml": "services:\n  db: {image: 'postgres:16'}\n",
                "compose.prod.yml": "services:\n  db: {build: ../infra}\n",
            },
            {"Dockerfile": "FROM postgres:16\n"},
        ),
    ],
)
def test_a_store_its_own_repo_names_needs_no_other(
    tmp_path: Path, shop: dict[str, str], infra: dict[str, str]
) -> None:
    files = {f"shop/{name}": text for name, text in shop.items()}
    files |= {f"infra/{name}": text for name, text in infra.items()}
    view = _view(tmp_path, files, {"shop": RepoServices(), "infra": RepoServices()})
    [store] = visible_run_view(view, ["shop"])["nodes"]
    assert store["repos"] == ["shop"] and store["detail"] == {"product": "postgres"}


def test_a_repo_that_could_not_be_read_keeps_the_last_names_of_its_services(tmp_path: Path) -> None:
    files = {
        "shop/cart/src/main.go": "package main\n",
        "shop/cart/src/Dockerfile": "FROM scratch\nCOPY main.go /\nCMD cart\n",
        "shop/compose.yml": "services:\n  cart: {build: cart/src}\n",
    }
    _write(tmp_path, files)
    contract = _contract("shop", "cart/src", "http::GET::/cart", "provider")
    last = {"shop": RepoServices(("cart/src",), {"cart/src": "cartservice"})}
    repos = {"shop": tmp_path / "shop"}
    names = build_service_name_map(repos, tmp_path)
    store = ContractStore(contracts=[contract], service_names=names.to_dict())
    view = asyncio.run(write_run_view(store, {}, repos, tmp_path, last))
    assert view is not None and set(_nodes(view)) == {"cartservice"}


def test_a_view_is_stored_and_a_failed_build_removes_the_old_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    services = {"shop": RepoServices()}
    repos = {"shop": tmp_path / "shop"}
    view = asyncio.run(write_run_view(ContractStore(), services, repos, tmp_path))
    assert view is not None and load_run_view(tmp_path) == view
    # A caller that stores the view itself gets the same check without a folder.
    assert readable_run_view(view) == view
    assert readable_run_view({**view, "version": RUN_VIEW_VERSION + 1}) is None

    def fail(*_: object) -> None:
        raise RuntimeError

    monkeypatch.setattr("repowise.core.workspace.run_view.member.build_run_view", fail)
    assert asyncio.run(write_run_view(ContractStore(), services, repos, tmp_path)) is None
    assert load_run_view(tmp_path) is None


@pytest.mark.parametrize(
    ("host", "public"),
    [
        ("api.stripe.com", True),
        ("db.shop.svc.cluster.local", False),
        ("metadata.google.internal", False),
        ("api.example.com", False),
        ("10.0.0.1", False),
        ("orders", False),
    ],
)
def test_public_hosts(host: str, public: bool) -> None:
    assert is_public_host(host) is public


# -- stored beside the contracts -------------------------------------------


def test_an_npm_package_ships_what_its_code_imports(tmp_path: Path) -> None:
    files = {
        "package.json": '{"name": "root", "workspaces": ["web", "ui", "lint", "icons"]}',
        "web/package.json": (
            '{"name": "web", "dependencies": {"ui": "*"}, "devDependencies": {"lint": "*"}}'
        ),
        "web/app.ts": "",
        "web/app.test.ts": "",
        "ui/package.json": '{"name": "ui", "devDependencies": {"icons": "*"}}',
        "ui/index.ts": "",
        "icons/package.json": '{"name": "icons"}',
        "icons/index.ts": "",
        "lint/package.json": '{"name": "lint"}',
        "lint/index.ts": "",
    }
    _write(tmp_path, files)
    imports = [
        ("web/app.ts", "ui/index.ts"),
        ("ui/index.ts", "icons/index.ts"),
        ("web/app.test.ts", "lint/index.ts"),
    ]

    async def libraries() -> dict[str, dict[str, tuple[str, ...]]]:
        index = await make_repo_index(
            tmp_path, {}, graph_edges=[(a, b, "imports") for a, b in imports]
        )
        await index.close()
        await store_units(tmp_path)
        repos = {"shop": tmp_path}
        return await load_libraries_by_repo(repos, await load_services_by_repo(repos))

    assert asyncio.run(libraries()) == {"shop": {"ui": ("icons",), "web": ("icons", "ui")}}


def test_a_repo_s_own_view_is_kept_beside_its_contracts(tmp_path: Path) -> None:
    repo = tmp_path / "shop"
    compose = "services:\n  web: {build: web}\n  orders: {build: orders}\n"
    _write(repo, {"web/main.go": "", "orders/main.go": "", "compose.yml": compose})
    asyncio.run(run_repo_contract_extraction(repo))
    view = load_run_view(repo / ".repowise")
    assert view is not None and set(_nodes(view)) == {"orders", "web"}


def test_a_socket_message_goes_from_its_sender_to_its_receiver(tmp_path: Path) -> None:
    server = """import { Server } from 'socket.io';
const io = new Server(3000);
io.of('/orders').emit('shipped', order);
"""
    client = """import { io } from 'socket.io-client';
const socket = io('https://h/orders');
socket.on('shipped', show);
const updates = new WebSocket(`wss://${host}/ws/updates`);
"""
    endpoint = '@app.websocket("/ws/updates")\nasync def updates(): ...\n'
    names = ("api", "live", "web")
    _write(tmp_path, {"api/s.ts": server, "live/ws.py": endpoint, "web/c.ts": client})
    for name in names:
        _write(tmp_path / name, {".git/HEAD": ""})
        asyncio.run(store_units(tmp_path / name))
    programs = "".join(f"  {n}: {{build: {n}}}\n" for n in names)
    _write(tmp_path, {"compose.yml": f"services:\n{programs}"})
    config = WorkspaceConfig(repos=[RepoEntry(path=n, alias=n) for n in names])
    asyncio.run(run_cross_repo_hooks(config, tmp_path, list(names)))
    view = load_run_view(tmp_path / WORKSPACE_DATA_DIR)
    assert view is not None
    edges = _edges(view)
    # The client opens the socket at an endpoint, and is sent the message.
    assert set(edges) == {("api", "calls", "web"), ("web", "calls", "live")}
    message = edges["api", "calls", "web"]
    sent_by, sent_to = message["source"], message["target"]

    def said(edge: dict[str, Any]) -> list[tuple[str, str, int, str]]:
        return [(r["repo"], r["file"], r["line"], r["says"]) for r in edge["evidence"]]

    assert said(message) == [
        ("api", "s.ts", 3, "sends /orders#shipped"),
        ("web", "c.ts", 3, "receives /orders#shipped"),
    ]
    assert said(edges["web", "calls", "live"]) == [
        ("web", "c.ts", 4, "calls /ws/updates"),
        ("live", "ws.py", 1, "serves /ws/updates"),
    ]
    assert view["services_first"]["connections"] == 2

    # A request between the same two programs is an edge of its own.
    _write(tmp_path, {"web/r.py": '@app.get("/ping")\ndef ping(): ...\n'})
    _write(tmp_path, {"api/r.js": "await fetch('http://web:80/ping');\n"})
    asyncio.run(run_cross_repo_hooks(config, tmp_path, list(names)))
    view = load_run_view(tmp_path / WORKSPACE_DATA_DIR)
    assert view is not None
    both = [e for e in view["edges"] if (e["source"], e["target"]) == (sent_by, sent_to)]
    assert {e["protocol"]: [(r["repo"], r["says"]) for r in e["evidence"]] for e in both} == {
        "http": [("api", "calls GET /ping"), ("web", "serves GET /ping")],
        "socket": [("api", "sends /orders#shipped"), ("web", "receives /orders#shipped")],
    }
    assert len({e["id"] for e in both}) == 2
    assert view["services_first"]["connections"] == 2

    # A link written by hand names no file, and the message still goes the same way.
    config.contracts.manual_links = [
        ManualContractLink("web", "api", "socket", "socket::/Orders#Shipped", "consumer")
    ]
    asyncio.run(run_cross_repo_hooks(config, tmp_path, list(names)))
    view = load_run_view(tmp_path / WORKSPACE_DATA_DIR)
    assert view is not None and set(_edges(view)) == set(edges)


def test_a_workspace_update_stores_the_view(tmp_path: Path) -> None:
    for name in ("api", "web"):
        _write(tmp_path / name, {"main.go": "package main\n", ".git/HEAD": ""})
        asyncio.run(store_units(tmp_path / name))
    _write(tmp_path, {"compose.yml": "services:\n  api: {build: api}\n  web: {build: web}\n"})
    config = WorkspaceConfig(repos=[RepoEntry(path=n, alias=n) for n in ("api", "web")])
    asyncio.run(run_cross_repo_hooks(config, tmp_path, ["api", "web"]))
    view = load_run_view(tmp_path / WORKSPACE_DATA_DIR)
    assert view is not None and view["repos"] == ["api", "web"]
    assert view["services_first"]["running"] == 2


def test_a_repo_whose_libraries_cannot_be_read_is_noted_and_tried_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("api", "web"):
        files = {"svc/main.go": "package main\n", "svc/Dockerfile": "FROM go\n", ".git/HEAD": ""}
        _write(tmp_path / name, files)
        asyncio.run(store_units(tmp_path / name))
    config = WorkspaceConfig(repos=[RepoEntry(path=n, alias=n) for n in ("api", "web")])

    def notes() -> list[tuple[str | None, str]]:
        asyncio.run(run_cross_repo_hooks(config, tmp_path, []))
        view = load_run_view(tmp_path / WORKSPACE_DATA_DIR)
        assert view is not None
        return [(n["repo"], n["code"]) for n in view["notes"] if n["code"] == "libraries_not_read"]

    with monkeypatch.context() as broken:
        broken.setattr("repowise.core.build_units.services.load_libraries", None)
        assert notes() == [("api", "libraries_not_read"), ("web", "libraries_not_read")]
    assert analysis_config_changed(config, tmp_path)
    assert notes() == []
    assert not analysis_config_changed(config, tmp_path)


def test_a_repo_without_an_index_has_no_known_libraries(tmp_path: Path) -> None:
    read = load_libraries_by_repo({"shop": tmp_path}, {"shop": RepoServices(("web",))})
    assert asyncio.run(read) == {}


@pytest.mark.parametrize("left", ["nothing", "an older version", "a failed build"])
def test_an_up_to_date_workspace_without_the_view_is_given_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, left: str
) -> None:
    for name in ("api", "web"):
        _write(tmp_path / name, {"main.go": "package main\n", ".git/HEAD": ""})
        asyncio.run(store_units(tmp_path / name))
    config = WorkspaceConfig(repos=[RepoEntry(path=n, alias=n) for n in ("api", "web")])
    stored = tmp_path / WORKSPACE_DATA_DIR / RUN_VIEW_FILENAME

    def update() -> None:
        asyncio.run(run_cross_repo_hooks(config, tmp_path, []))

    if left == "a failed build":
        update()
        with monkeypatch.context() as broken:
            broken.setattr("repowise.core.workspace.run_view.member.build_run_view", None)
            update()
        assert not stored.exists()
    elif left == "an older version":
        with monkeypatch.context() as older:
            older.setattr("repowise.core.workspace.run_view.RUN_VIEW_VERSION", RUN_VIEW_VERSION - 1)
            update()
    else:
        # What a release without the view leaves.
        update()
        stored.unlink()
        stamp = stored.parent / ANALYSIS_CONFIG_FILENAME
        kept = json.loads(stamp.read_text(encoding="utf-8"))
        del kept["formats"]["run_view"]
        stamp.write_text(json.dumps(kept), encoding="utf-8")
    assert analysis_config_changed(config, tmp_path)
    update()
    assert load_run_view(stored.parent) is not None
    assert not analysis_config_changed(config, tmp_path)
