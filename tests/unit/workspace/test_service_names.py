"""The service-name map: sources, precedence, and what the matcher does with it."""

from __future__ import annotations

import importlib
import pkgutil
import posixpath
import subprocess
from dataclasses import make_dataclass
from pathlib import Path, PurePosixPath

import pytest

import repowise.core.workspace.service_names as service_names
import repowise.core.workspace.service_names.base as service_names_base
from repowise.core.workspace.contracts import Contract, ContractStore
from repowise.core.workspace.cross_repo import CrossRepoOverlay
from repowise.core.workspace.matching import annotate_consumer_targets, run_matching
from repowise.core.workspace.origins import LinkStrategy, link_confidence
from repowise.core.workspace.service_names import (
    ENV,
    HOST,
    SOURCES,
    ServiceNameMap,
    build_service_name_map,
    k8s_workload,
    service_names_fingerprint,
)
from repowise.core.workspace.service_names.base import (
    Claim,
    ServiceNameSource,
    address_path,
    host_of,
    image_name,
    join_config_path,
    known_image_name,
)
from repowise.core.workspace.service_names.yaml_docs import load_yaml_docs
from repowise.core.workspace.system_graph import build_system_graph

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "service_names"


def _repos(root: Path, *names: str) -> dict[str, Path]:
    return {n.rsplit("/", 1)[-1]: root / n for n in names}


def _mapped(m: ServiceNameMap, kind: str = HOST) -> dict[str, tuple[str, str]]:
    return {n: (e.repo, e.source) for (k, n), e in m.entries.items() if k == kind}


# ---------------------------------------------------------------------------
# Registry contract
# ---------------------------------------------------------------------------


def test_registry_is_sorted_unique_and_every_source_module_is_registered() -> None:
    names = [s.name for s in SOURCES]
    assert names == sorted(names) and len(set(names)) == len(names)
    registered = {id(s) for s in SOURCES}
    for info in pkgutil.iter_modules(service_names.__path__):
        module = importlib.import_module(f"{service_names.__name__}.{info.name}")
        source = getattr(module, "SOURCE", None)
        if source is not None:
            assert id(source) in registered, f"{info.name}.SOURCE is not in SOURCES"


@pytest.mark.parametrize("source", SOURCES, ids=lambda s: s.name)
def test_every_source_declares_a_gate(source: ServiceNameSource) -> None:
    assert source.filenames and callable(source.read)
    # A glob that admits any file of a type must narrow by directory or marker,
    # so the walk reads a few config files, never every source file.
    for glob in source.filenames:
        if glob.startswith("*"):
            assert source.under or source.marker, (source.name, glob)
    assert source.marker or source.under or all("*" not in g for g in source.filenames)


def test_only_gated_files_are_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = tmp_path / "svc"
    (repo / "src").mkdir(parents=True)
    for i in range(50):
        (repo / "src" / f"m{i}.py").write_text("x = 1\n")
        (repo / "src" / f"c{i}.yaml").write_text("a: 1\n")
    (repo / "docker-compose.yml").write_text("services: {}\n")
    seen: list[str] = []
    real = service_names._read
    monkeypatch.setattr(service_names, "_read", lambda p: seen.append(p.name) or real(p))
    build_service_name_map({"svc": repo})
    assert seen == ["docker-compose.yml"]


# ---------------------------------------------------------------------------
# Sources, on real files
# ---------------------------------------------------------------------------


def test_compose_at_the_workspace_root_maps_build_contexts() -> None:
    root = FIXTURES / "robotshop"
    repos = _repos(root, "catalogue", "cart", "user", "mongo", "mysql", "shipping",
                   "ratings", "payment", "dispatch", "web")
    hosts = _mapped(build_service_name_map(repos, root))
    assert hosts["mongodb"] == ("mongo", "compose")
    assert hosts["catalogue"] == ("catalogue", "compose")
    assert "redis" not in hosts and "rabbitmq" not in hosts  # images, no repo


def test_compose_context_and_container_name() -> None:
    root = FIXTURES / "gva"
    m = build_service_name_map({"gva": root, "web": root / "web", "server": root / "server"})
    hosts = _mapped(m)
    assert hosts["server"] == ("server", "compose")
    assert hosts["gva-web"] == ("web", "compose")
    assert "mysql" not in hosts
    assert not _mapped(m, ENV)  # MYSQL_USER: 'gva' is not an address


def test_compose_dockerfile_narrows_a_shared_context() -> None:
    root = FIXTURES / "eshoponweb"
    m = build_service_name_map(
        {"web": root / "src" / "Web", "publicapi": root / "src" / "PublicApi"}, root
    )
    assert _mapped(m) == {
        "eshopwebmvc": ("web", "compose"),
        "eshoppublicapi": ("publicapi", "compose"),
    }


def test_compose_environment_addresses_become_token_entries(tmp_path: Path) -> None:
    for r in ("deploy", "catalogue", "cart"):
        (tmp_path / r).mkdir()
    (tmp_path / "deploy" / "docker-compose.yml").write_text(
        "services:\n"
        "  catalogue: {build: ../catalogue}\n"
        "  cart:\n"
        "    build: {context: ../cart}\n"
        "    environment:\n"
        "      CATALOGUE_URL: http://catalogue:8080\n"
        "      MYSQL_USER: cart\n"
        "  web:\n"
        "    image: nginx\n"
        "    environment: ['CART_HOST=cart', 'API=https://api.stripe.com']\n"
    )
    m = build_service_name_map(_repos(tmp_path, "deploy", "catalogue", "cart"))
    assert _mapped(m, ENV) == {
        "catalogue_url": ("catalogue", "compose"),
        "cart_host": ("cart", "compose"),
    }


def test_a_name_claimed_for_two_repos_is_left_unmapped(tmp_path: Path) -> None:
    for r in ("a", "b"):
        (tmp_path / r).mkdir()
        (tmp_path / r / "docker-compose.yml").write_text("services:\n  api: {build: .}\n")
    m = build_service_name_map(_repos(tmp_path, "a", "b"))
    assert m.lookup("api") is None
    assert m.ambiguous[(HOST, "api")] == ("a", "b")


def test_compose_defaults_and_an_empty_submodule_context_name_the_image(tmp_path: Path) -> None:
    # ReportPortal's stack: each service builds from a submodule that is empty
    # in the deploy checkout, and its image sits behind ${X_IMAGE-default}.
    for r in ("reportportal/service-api", "service-api", "service-jobs", "other"):
        (tmp_path / r).mkdir(parents=True)
    (tmp_path / "other" / "Dockerfile").write_text("FROM scratch\n")
    (tmp_path / "reportportal" / "docker-compose.yml").write_text(
        "services:\n"
        "  api:\n"
        "    image: ${API_IMAGE-reportportal/service-api:5.15.5}\n"
        "    build: ./service-api\n"
        "    environment:\n"
        "      RP_JOBS_BASEURL: ${JOBS_URL:-http://jobs:8686}\n"
        "      RP_AMQP_HOST: ${AMQP_HOST}\n"
        "  jobs: {image: '${JOBS_IMAGE:-reportportal/service-jobs}', build: ./service-jobs}\n"
        "  analyzer: {image: reportportal/service-auto-analyzer, build: ./service-auto-analyzer}\n"
        "  built: {image: org/service-jobs, build: ../other}\n"
        "  split: {image: org/split, build: {context: ../other, dockerfile: deploy/Dockerfile}}\n"
    )
    m = build_service_name_map(
        _repos(tmp_path, "reportportal", "service-api", "service-jobs", "other")
    )
    assert _mapped(m) == {
        "api": ("service-api", "compose"),
        "jobs": ("service-jobs", "compose"),
        "built": ("other", "compose"),  # a context with files wins over the image
        "split": ("other", "compose"),  # the context decides, not the Dockerfile's dir
    }
    assert _mapped(m, ENV) == {"rp_jobs_baseurl": ("service-jobs", "compose")}


def test_env_files_feed_token_entries_and_keep_only_addresses(tmp_path: Path) -> None:
    for r in ("web", "catalogue", "cart"):
        (tmp_path / r).mkdir()
    (tmp_path / "web" / ".env").write_text(
        "# local stack\n"
        "CATALOGUE_URL=http://catalogue:8080\n"
        "export\tCART_HOST='cart'\t# the cart service\r\n"
        "DB_PASSWORD=catalogue\n"
        "API_TOKEN=cart:8080\n"
        "STRIPE_URL=https://api.stripe.com\n"
    )
    (tmp_path / "web" / ".env.example").write_text("SEARCH_URL=http://localhost:9200\n")
    (tmp_path / "web" / "orders.env").write_text("ORDERS_URL=${ORDERS:-http://cart:80}\n")
    m = build_service_name_map(_repos(tmp_path, "web", "catalogue", "cart"))
    assert _mapped(m, ENV) == {
        "catalogue_url": ("catalogue", "env_file"),
        "cart_host": ("cart", "env_file"),
        "api_token": ("cart", "env_file"),  # host:port is an address under any key
        "orders_url": ("cart", "env_file"),
    }
    assert not _mapped(m)


@pytest.mark.parametrize(
    "rel",
    [
        "docs/reference/docker/docker-compose.yml",
        "e2e-tests/docker-compose.yml",
        "integration-tests/docker-compose.yml",
        "demo/docker-compose.yml",
        "tutorial-1/docker-compose.yml",
        "third_party/stack/docker-compose.yml",
    ],
)
def test_only_deployed_config_claims_a_name(tmp_path: Path, rel: str) -> None:
    # A docs, demo, test or vendored stack is not the deployed one: its sole
    # claim on a name must not map it, nor a second claim make a real name ambiguous.
    compose = "services:\n  api: {build: .}\n  es01: {build: ./es}\n"
    (tmp_path / "svc" / "deploy").mkdir(parents=True)  # a deploy/ tree is production
    (tmp_path / "svc" / "deploy" / "docker-compose.yml").write_text(
        "services:\n  api: {build: ..}\n"
    )
    (tmp_path / "other" / rel).parent.mkdir(parents=True)
    (tmp_path / "other" / rel).write_text(compose)
    m = build_service_name_map(_repos(tmp_path, "svc", "other"))
    assert _mapped(m) == {"api": ("svc", "compose")}
    assert not m.ambiguous


def test_a_docs_gateway_config_states_no_route(tmp_path: Path) -> None:
    conf = "server {\n  location /api/ { proxy_pass http://api:8080/; }\n}\n"
    for rel in ("nginx/default.conf", "docs/nginx/default.conf"):
        (tmp_path / "web" / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / "web" / rel).write_text(conf)
    m = build_service_name_map(_repos(tmp_path, "web"))
    assert {r.file for r in m.routes} == {"web/nginx/default.conf"}


def test_k8s_service_by_selector_label_and_never_a_sibling_by_location() -> None:
    m = build_service_name_map({"petclinic": FIXTURES / "petclinic"})
    # demo-db sits in the same repo beside another Service: not its own.
    assert _mapped(m) == {"petclinic": ("petclinic", "k8s_service")}


def test_k8s_service_alone_in_its_repo_and_helm_templates(tmp_path: Path) -> None:
    (tmp_path / "orders" / "k8s").mkdir(parents=True)
    (tmp_path / "orders" / "k8s" / "svc.yaml").write_text(
        "apiVersion: v1\nkind: Service\nmetadata:\n  name: orders-api\nspec:\n  ports: [{port: 80}]\n"
    )
    (tmp_path / "chart" / "deploy").mkdir(parents=True)
    (tmp_path / "chart" / "deploy" / "svc.yaml").write_text(
        "kind: Service\nmetadata:\n  name: {{ .Values.name }}\n"
    )
    hosts = _mapped(build_service_name_map(_repos(tmp_path, "orders", "chart")))
    assert hosts == {"orders-api": ("orders", "k8s_service")}


def test_an_empty_spring_application_name_names_nothing(tmp_path: Path) -> None:
    from repowise.core.workspace.service_names.base import SourceFile
    from repowise.core.workspace.service_names.spring import read

    text = "spring.application.name=\nserver.port=80\n"
    assert list(read(SourceFile(tmp_path / "application.properties", text))) == []


def test_spring_application_name_from_main_resources_only(tmp_path: Path) -> None:
    root = FIXTURES / "spring_pm"
    hosts = _mapped(
        build_service_name_map(_repos(root, "account-service", "auth-service", "config"))
    )
    assert hosts == {
        "account-service": ("account-service", "spring_application_name"),
        "auth-service": ("auth-service", "spring_application_name"),
    }


def test_spring_properties_and_test_resources(tmp_path: Path) -> None:
    res = tmp_path / "shipping" / "src" / "main" / "resources"
    res.mkdir(parents=True)
    (res / "application.properties").write_text("spring.application.name=shipping-svc\n")
    test_res = tmp_path / "shipping" / "src" / "test" / "resources"
    test_res.mkdir(parents=True)
    (test_res / "application.properties").write_text("spring.application.name=other\n")
    hosts = _mapped(build_service_name_map(_repos(tmp_path, "shipping")))
    assert hosts == {"shipping-svc": ("shipping", "spring_application_name")}


def test_aspire_add_project_with_a_path() -> None:
    root = FIXTURES / "eshop"
    aliases = ["eshop.apphost", "catalog.api", "basket.api", "ordering.api", "identity.api",
               "orderprocessor", "paymentprocessor", "webhooks.api", "webhookclient", "webapp"]
    hosts = _mapped(build_service_name_map(_repos(root, *aliases)))
    assert hosts["catalog-api"] == ("catalog.api", "aspire_apphost")
    assert hosts["webhooksclient"] == ("webhookclient", "aspire_apphost")
    assert len(hosts) == 9
    assert "eventbus" not in hosts and "redis" not in hosts  # infrastructure, not projects


def test_aspire_add_project_by_generated_type() -> None:
    root = FIXTURES / "clean"
    m = build_service_name_map(
        _repos(root, "Clean.Architecture.AspireHost", "Clean.Architecture.Web")
    )
    assert _mapped(m) == {"web": ("Clean.Architecture.Web", "aspire_apphost")}


@pytest.mark.parametrize(
    ("key", "value", "host"),
    [
        ("CATALOGUE_URL", "http://catalogue:8080/api", "catalogue"),
        ("ANY", "cart:8080", "cart"),
        ("CART_HOST", "cart", "cart"),
        ("MYSQL_USER", "cart", None),
        ("CART_URL", "${CART}", None),
        ("ASPNETCORE_URLS", "http://+:8080", None),
    ],
)
def test_host_of(key: str, value: str, host: str | None) -> None:
    assert host_of(key, value) == host


@pytest.mark.parametrize(
    ("address", "path"),
    [
        ("http://orders:8080/Orders-API/", "/orders-api"),
        ("orders:8080", ""),
        ('"http://orders:8080/orders-api"', "/orders-api"),
        ("http://orders/x?y=1", None),
        ("http://orders/x#f", None),
        ("http://orders/x/../y", None),
        ("http://orders/./y", None),
        ("http://orders/v1:beta/x", None),
        ("http://orders/orders%2dapi", None),
        ("//orders/x", "/x"),
    ],
)
def test_address_path(address: str, path: str | None) -> None:
    assert address_path(address) == path


def test_an_env_entry_keeps_the_path_its_value_carries(tmp_path: Path) -> None:
    (tmp_path / "orders").mkdir()
    deploy = tmp_path / "deploy"
    deploy.mkdir()
    (deploy / "docker-compose.yml").write_text(
        "services:\n  orders: {build: ../orders}\n  web:\n    environment:\n"
        "      A_URL: http://orders/a/\n      D_URL: http://orders/d\n"
    )
    (deploy / ".env").write_text("B_URL=http://orders\nD_URL=http://orders/other\n")
    (deploy / "Dockerfile").write_text("FROM scratch\nENV C_URL=http://orders/c\n")
    (deploy / "main.tf").write_text(
        'resource "aws_lambda_function" "w" {\n  environment {\n    variables = {\n'
        '      E_URL = "http://orders/e"\n    }\n  }\n}\n'
        'resource "google_cloud_run_service" "r" {\n'
        '  env {\n    name = "F_URL"\n    value = "http://orders/f"\n  }\n}\n'
    )
    m = build_service_name_map(_repos(tmp_path, "deploy", "orders"))
    assert {n: e.value_path for (k, n), e in m.entries.items() if k == ENV} == {
        "a_url": "/a",
        "b_url": "",
        "c_url": "/c",
        "e_url": "/e",
        "f_url": "/f",
        "d_url": None,  # two files, two paths
    }


# ---------------------------------------------------------------------------
# Matching
# ---------------------------------------------------------------------------


def _http(repo: str, role: str, path: str, method: str = "GET", **meta) -> Contract:
    return Contract(
        repo=repo,
        contract_id=f"http::{method}::{path}",
        contract_type="http",
        role=role,
        file_path=f"{repo}/{role}.java",
        symbol_name=path,
        confidence=0.85 if role == "provider" else 0.75,
        meta={"method": method, "path": path, **meta},
    )


def _names(**entries: str) -> ServiceNameMap:
    from repowise.core.workspace.service_names import ServiceName

    m = ServiceNameMap(repos=frozenset(entries.values()) | {"web"})
    for name, repo in entries.items():
        kind, _, name = name.rpartition("__")
        kind = kind or HOST
        m.entries[(kind, name)] = ServiceName(name, kind, repo, "compose", "deploy/compose.yml")
    return m


def test_a_mapped_host_narrows_a_shared_path_and_names_the_rule() -> None:
    contracts = [
        _http("account", "provider", "/{param}"),
        _http("statistics", "provider", "/{param}"),
        _http("web", "consumer", "/{param}", host="statistics-service"),
    ]
    annotate_consumer_targets(contracts, {}, _names(**{"statistics-service": "statistics"}))
    consumer = contracts[-1]
    assert consumer.meta["target_via"] == "compose"
    assert consumer.meta["target_evidence"] == "deploy/compose.yml"
    state = run_matching(contracts)
    assert [(lk.provider_repo, lk.strategy) for lk in state.links] == [
        ("statistics", LinkStrategy.SERVICE_MAPPED)
    ]
    assert state.service_links == []


def test_the_known_start_of_a_host_places_the_call() -> None:
    """``http://user${domain}``: the exact name is known, its DNS suffix is not."""
    contracts = [
        _http("user", "provider", "/cards"),
        _http("shop", "provider", "/cards"),
        _http("web", "consumer", "/cards", host_prefix="user"),
        _http("web", "consumer", "/cards/{param}", "DELETE", host_prefix="user"),
    ]
    annotate_consumer_targets(contracts, {}, _names(user="user"))
    state = run_matching(contracts)
    assert [(lk.provider_repo, lk.strategy) for lk in state.links] == [
        ("user", LinkStrategy.SERVICE_MAPPED)
    ]
    [svc] = state.service_links
    assert (svc.provider_repo, svc.strategy) == ("user", LinkStrategy.HOST_ONLY)
    assert svc.provider_symbol == "user (compose)"


def test_an_unknown_start_of_a_host_places_nothing() -> None:
    contracts = [
        _http("users", "provider", "/cards"),
        _http("web", "consumer", "/cards", host_prefix="user"),
        _http("web", "consumer", "/nowhere", host_prefix="user"),
    ]
    annotate_consumer_targets(contracts, {}, _names(users="users"))
    assert not {"target_repo", "external"} & contracts[1].meta.keys()
    state = run_matching(contracts)
    assert [(lk.provider_repo, lk.strategy) for lk in state.links] == [
        ("users", LinkStrategy.EXACT_ID)
    ]
    assert state.service_links == []


@pytest.mark.parametrize("known", [False, True])
def test_only_a_known_start_of_a_host_leaves_the_pages_own_origin(known: bool) -> None:
    """An unknown name changes nothing: the own service serves the ``fetch``, as before."""
    contracts = [
        _http("web", "provider", "/cards"),
        _http("user", "provider", "/cards"),
        _http("web", "consumer", "/cards", host_prefix="user" if known else "nope", client="fetch"),
    ]
    annotate_consumer_targets(contracts, {}, _names(user="user"))
    links = [lk.provider_repo for lk in run_matching(contracts).links]
    assert links == (["user"] if known else [])


def test_service_bases_place_the_start_of_a_host() -> None:
    contracts = [
        _http("a", "provider", "/x"),
        _http("b", "provider", "/x"),
        _http("web", "consumer", "/x", host_prefix="api"),
    ]
    annotate_consumer_targets(contracts, {"api": "b"}, _names(api="a"))
    [link] = run_matching(contracts).links
    assert link.provider_repo == "b"


def test_an_unknown_start_of_a_host_leaves_the_call_to_its_base_token() -> None:
    contracts = [
        _http("a", "provider", "/x"),
        _http("b", "provider", "/x"),
        _http("web", "consumer", "/x", host_prefix="nope", base_token="API_BASE"),
    ]
    annotate_consumer_targets(contracts, {"api_base": "b"}, _names(api="a"))
    [link] = run_matching(contracts).links
    assert link.provider_repo == "b"


def test_service_bases_win_over_the_map() -> None:
    contracts = [
        _http("a", "provider", "/x"),
        _http("b", "provider", "/x"),
        _http("web", "consumer", "/x", host="api"),
    ]
    annotate_consumer_targets(contracts, {"api": "b"}, _names(api="a"))
    assert contracts[-1].meta["target_via"] == "service_bases"
    [link] = run_matching(contracts).links
    assert link.provider_repo == "b"


# A call whose code gives its setting a default is placed by another branch of the matcher.
@pytest.mark.parametrize("default", [{}, {"default_base": "/v1", "host": "localhost"}])
@pytest.mark.parametrize(
    ("bases", "targets"),
    [
        ({"web:API_URL": "b"}, ["b", None]),
        ({"API_URL": "a", "web:API_URL": "b"}, ["b", "a"]),
        ({"API_URL": "a"}, ["a", "a"]),
    ],
)
def test_a_service_bases_key_of_one_repo_places_that_repos_calls_alone(
    default: dict[str, str], bases: dict[str, str], targets: list[str | None]
) -> None:
    calls = [_http(r, "consumer", "/x", base_token="API_URL", **default) for r in ("web", "admin")]
    annotate_consumer_targets(calls, bases, _names())
    assert [c.meta.get("target_repo") for c in calls] == targets


def test_a_token_resolves_through_an_env_entry() -> None:
    contracts = [
        _http("a", "provider", "/x"),
        _http("b", "provider", "/x"),
        _http("web", "consumer", "/x", base_stripped=True, base_token="CATALOGUE_URL"),
    ]
    annotate_consumer_targets(contracts, {}, _names(env__catalogue_url="b"))
    [link] = run_matching(contracts).links
    assert (link.provider_repo, link.strategy) == ("b", LinkStrategy.SERVICE_MAPPED)


def test_a_known_host_with_an_unread_route_is_a_service_level_edge() -> None:
    contracts = [
        _http("auth", "provider", "/users", "POST"),
        _http("web", "consumer", "/uaa/users", "POST", host="auth-service"),
        _http("web", "consumer", "/nowhere", host="unmapped"),
    ]
    annotate_consumer_targets(contracts, {}, _names(**{"auth-service": "auth"}))
    state = run_matching(contracts)
    assert state.links == []
    [svc] = state.service_links
    assert (svc.consumer_repo, svc.provider_repo, svc.provider_file) == ("web", "auth", "")
    assert (svc.strategy, svc.match_type) == (LinkStrategy.HOST_ONLY, "candidate")
    assert svc.confidence == link_confidence(LinkStrategy.HOST_ONLY, 0.75)

    store = ContractStore(contracts=contracts, service_links=state.service_links)
    assert ContractStore.from_dict(store.to_dict()).service_links == state.service_links

    graph = build_system_graph(contracts, [], CrossRepoOverlay(), {}, service_links=state.service_links)
    [edge] = graph.edges
    assert (edge.source, edge.target, edge.kind, edge.strategy) == (
        "web",
        "auth",
        "http",
        LinkStrategy.HOST_ONLY,
    )
    assert edge.structural


def test_no_service_edge_to_a_repo_outside_the_workspace() -> None:
    contracts = [
        _http("a", "provider", "/x"),
        _http("web", "consumer", "/y", base_stripped=True, base_token="API_BASE"),
    ]
    annotate_consumer_targets(contracts, {"API_BASE": "typo_repo"})
    assert "target_via" not in contracts[-1].meta
    assert run_matching(contracts).service_links == []


def test_a_mapped_public_looking_host_is_internal_and_others_stay_external() -> None:
    contracts = [
        _http("a", "provider", "/x"),
        _http("web", "consumer", "/x", host="api.stripe.com"),
        _http("web", "consumer", "/x", host="orders.svc.cluster.local"),
    ]
    annotate_consumer_targets(contracts, {}, _names(orders="a"))
    assert contracts[1].meta.get("external") is True
    assert contracts[2].meta["target_repo"] == "a"


def test_an_absent_map_changes_nothing() -> None:
    contracts = [_http("a", "provider", "/x"), _http("web", "consumer", "/x", host="svc")]
    annotate_consumer_targets(contracts)
    assert "target_repo" not in contracts[-1].meta
    [link] = run_matching(contracts).links
    assert link.strategy == LinkStrategy.EXACT_ID


def test_aspire_launch_profile_is_not_a_path(tmp_path: Path) -> None:
    host = tmp_path / "host"
    host.mkdir()
    (tmp_path / "catalog").mkdir()
    (host / "host.csproj").write_text(
        r'<Project><ItemGroup><ProjectReference Include="..\catalog\Catalog.API.csproj" />'
        "</ItemGroup></Project>"
    )
    (host / "AppHost.cs").write_text(
        "var b = DistributedApplication.CreateBuilder(args);\n"
        'b.AddProject<Projects.Catalog_API>("catalog-api", "https");\n'
    )
    m = build_service_name_map(_repos(tmp_path, "host", "catalog"))
    assert _mapped(m) == {"catalog-api": ("catalog", "aspire_apphost")}


def test_k8s_external_name_service_is_not_a_repo(tmp_path: Path) -> None:
    (tmp_path / "pay" / "k8s").mkdir(parents=True)
    (tmp_path / "pay" / "k8s" / "svc.yaml").write_text(
        "kind: Service\nmetadata: {name: stripe-api}\n"
        "spec: {type: ExternalName, externalName: api.stripe.com}\n"
    )
    assert _mapped(build_service_name_map(_repos(tmp_path, "pay"))) == {}


def test_a_host_equal_to_a_repo_name_alone_draws_no_service_edge() -> None:
    contracts = [_http("api", "provider", "/x"), _http("web", "consumer", "/y", host="api")]
    annotate_consumer_targets(contracts)
    assert contracts[-1].meta["target_via"] == "repo_alias"
    assert run_matching(contracts).service_links == []
    # The same name placed by config is evidence.
    annotate_consumer_targets(contracts, {}, _names(api="api"))
    assert contracts[-1].meta["target_via"] == "compose"
    assert len(run_matching(contracts).service_links) == 1


def test_a_mapped_target_does_not_fall_back_to_another_repo() -> None:
    contracts = [
        _http("other", "provider", "/health"),
        _http("catalogue", "provider", "/products"),
        _http("web", "consumer", "/health", host="catalogue-svc"),
    ]
    annotate_consumer_targets(contracts, {}, _names(**{"catalogue-svc": "catalogue"}))
    state = run_matching(contracts)
    assert state.links == []
    assert [lk.provider_repo for lk in state.service_links] == ["catalogue"]


def test_the_stored_map_round_trips_and_its_fingerprint_tracks_its_inputs(tmp_path: Path) -> None:
    root = FIXTURES / "robotshop"
    repos = _repos(root, "catalogue", "mongo")
    m = build_service_name_map(repos, root)
    again = ServiceNameMap.from_dict(m.to_dict("fp"))
    assert again.entries == m.entries and again.repos == m.repos
    stored = ServiceNameMap(ambiguous={(ENV, "cart_url"): ("cart", "web")})
    assert ServiceNameMap.from_dict(stored.to_dict()).ambiguous == stored.ambiguous

    heads = {"a": "1", "b": "2"}
    (tmp_path / "README.md").write_text("x")
    fp = service_names_fingerprint(heads, tmp_path)
    assert service_names_fingerprint(heads, tmp_path) == fp
    (tmp_path / "notes.txt").write_text("not a gated file")
    assert service_names_fingerprint(heads, tmp_path) == fp
    assert service_names_fingerprint({**heads, "b": "3"}, tmp_path) != fp
    (tmp_path / "docker-compose.yml").write_text("services: {}\n")
    assert service_names_fingerprint(heads, tmp_path) != fp


def test_the_fingerprint_changes_with_the_fields_of_an_entry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fingerprint = service_names_fingerprint({"a": "1"}, None)
    monkeypatch.setattr(service_names, "ServiceName", make_dataclass("Entry", ["name"]))
    assert service_names_fingerprint({"a": "1"}, None) != fingerprint

    fingerprint = service_names_fingerprint({"a": "1"}, None)
    monkeypatch.setattr(service_names, "_FOLDERS_READ", "another rule")
    assert service_names_fingerprint({"a": "1"}, None) != fingerprint


@pytest.mark.parametrize(
    ("ref", "expected"),
    [
        (r"..\Catalog.API\Catalog.API.csproj", "/w/Catalog.API/Catalog.API.csproj"),
        ("../cart", "/w/cart"),
        (r".\src\Web", "/w/host/src/Web"),
    ],
)
def test_config_paths_written_on_windows_resolve_on_any_os(ref: str, expected: str) -> None:
    # PurePosixPath keeps a backslash as a literal character on every OS.
    joined = join_config_path(PurePosixPath("/w/host"), ref)
    assert posixpath.normpath(str(joined)) == expected


def test_a_backslash_path_with_other_case_finds_its_repo(tmp_path: Path) -> None:
    host = tmp_path / "eshop.apphost"
    host.mkdir()
    (tmp_path / "catalog.api").mkdir()
    (host / "AppHost.cs").write_text(
        "var b = DistributedApplication.CreateBuilder(args);\n"
        r'b.AddProject("catalog-api", @"..\Catalog.API\Catalog.API.csproj");' "\n"
    )
    m = build_service_name_map(_repos(tmp_path, "eshop.apphost", "catalog.api"))
    assert _mapped(m) == {"catalog-api": ("catalog.api", "aspire_apphost")}


# Terraform deploy config provides the same ENV and HOST evidence as Compose/K8s.
def test_terraform_literal_addresses_and_services_link_without_host_guessing(
    tmp_path: Path,
) -> None:
    import shutil

    for name in ("deploy", "orders", "stock", "cart", "web"):
        (tmp_path / name).mkdir()
    shutil.copyfile(FIXTURES / "terraform/deploy/services.tf", tmp_path / "deploy/services.tf")
    spring = tmp_path / "orders/src/main/resources"
    spring.mkdir(parents=True)
    (spring / "application.yml").write_text("spring:\n  application:\n    name: orders.internal\n")
    names = build_service_name_map(_repos(tmp_path, "deploy", "orders", "stock", "cart", "web"))
    env = _mapped(names, ENV)
    assert env == {
        "orders_url": ("orders", "terraform"),
        "stock_host": ("stock", "terraform"),
        "cart_endpoint": ("cart", "terraform"),
    }
    assert _mapped(names)["orders-api"] == ("orders", "terraform")
    contracts = [
        _http("orders", "provider", "/items"),
        _http("stock", "provider", "/items"),
        _http("web", "consumer", "/items", base_stripped=True, base_token="ORDERS_URL"),
    ]
    annotate_consumer_targets(contracts, {}, names)
    [link] = run_matching(contracts).links
    assert link.provider_repo == "orders"
    assert link.strategy == LinkStrategy.SERVICE_MAPPED


@pytest.mark.parametrize(
    "value",
    [
        '"${var.endpoint}"',
        '"%{if true}http://orders%{endif}"',
        "var.endpoint",
        'local.urls["ORDERS_URL"]',
        '"http://orders" + var.suffix',
    ],
)
def test_terraform_does_not_evaluate_environment_expressions(tmp_path: Path, value: str) -> None:
    from repowise.core.workspace.service_names.base import SourceFile
    from repowise.core.workspace.service_names.terraform import read

    text = (
        'resource "aws_lambda_function" "a" {\n environment {\n variables = {\n ORDERS_URL = '
        + value
        + "\n }\n }\n }"
    )
    assert list(read(SourceFile(tmp_path / "main.tf", text))) == []


@pytest.mark.parametrize(
    "text",
    [
        '# resource "google_cloud_run_service" "x" { env { name = "URL", value = "http://orders" } }',
        '/* resource "google_cloud_run_service" "x" { env { name = "URL", value = "http://orders" } } */',
        'locals { value = "resource \\"google_cloud_run_service\\" \\"x\\" {}" }',
        'locals { text = <<EOF\nresource "google_cloud_run_service" "x" { env { name = "URL", value = "http://orders" } }\nEOF\n}',
        'locals { text = <<EOF\nresource "google_cloud_run_service" "x" { env { name = "URL", value = "http://orders" } }',
        'resource "unrelated_resource" "x" { env { name = "URL", value = "http://orders" } }',
        'resource "aws_lambda_function" "x" { environment { variables = { URL = "http://orders" }',
    ],
)
def test_terraform_ignores_noncode_unsupported_and_unbalanced_input(
    tmp_path: Path, text: str
) -> None:
    from repowise.core.workspace.service_names.base import SourceFile
    from repowise.core.workspace.service_names.terraform import read

    assert list(read(SourceFile(tmp_path / "main.tf", text))) == []


def test_terraform_external_services_and_ambiguous_ownership_are_not_guessed(
    tmp_path: Path,
) -> None:
    from repowise.core.workspace.service_names.base import SourceFile
    from repowise.core.workspace.service_names.terraform import read

    text = 'resource "kubernetes_service" "x" {\n metadata { name = "external" }\n spec { type = "ExternalName" }\n}'
    assert list(read(SourceFile(tmp_path / "main.tf", text))) == []
    repo = tmp_path / "deploy"
    repo.mkdir()
    (repo / "main.tf").write_text(
        'resource "kubernetes_service" "x" {\n metadata { name = "one" }\n}\nresource "kubernetes_service" "y" {\n metadata { name = "two" }\n}'
    )
    assert not _mapped(build_service_name_map({"deploy": repo}))

@pytest.mark.parametrize("text", [
    '/* resource "google_cloud_run_service" "x" { env { name = "URL", value = "http://orders" } }',
    'locals { text = "unfinished\nresource "google_cloud_run_service" "x" { env { name = "URL", value = "http://orders" } }',
    'resource "google_cloud_run_service" "x" { env { name = "URL", value = "http://orders", value = var.url } }',
    'resource "aws_ecs_task_definition" "x" { container_definitions = jsonencode([{ environment = [{ name = "URL", value = "http://orders" }] }]) + var.extra }',
])
def test_terraform_refuses_unfinished_literals_and_nonliteral_containers(tmp_path: Path, text: str) -> None:
    from repowise.core.workspace.service_names.base import SourceFile
    from repowise.core.workspace.service_names.terraform import read

    assert list(read(SourceFile(tmp_path / "main.tf", text))) == []


# ---------------------------------------------------------------------------
# Odd files
# ---------------------------------------------------------------------------


def test_a_number_too_long_for_a_port_leaves_the_rest_of_the_file(tmp_path: Path) -> None:
    compose = "services:\n  {}:\n    image: org/shop\n    ports: ['{}:80']\n"
    (tmp_path / "shop" / "good").mkdir(parents=True)
    (tmp_path / "shop" / "compose.yml").write_text(compose.format("odd", "1" * 5000))
    (tmp_path / "shop" / "good" / "compose.yml").write_text(compose.format("cart", "008080"))
    found = build_service_name_map(_repos(tmp_path, "shop"))
    ports = {w.name: (w.ports, w.host_ports) for w in found.workloads}
    assert ports == {"odd": ((80,), ()), "cart": ((80,), (8080,))}
    assert found.unread == ()


def test_a_file_a_source_fails_on_is_counted_and_the_others_are_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def read(file):
        yield Claim(name=file.text, aliases=("shop",))
        if file.text == "odd":
            raise RecursionError

    source = ServiceNameSource(name="odd", filenames=("*.odd",), read=read)
    monkeypatch.setattr(service_names, "SOURCES", (source,))
    (tmp_path / "shop" / "tests").mkdir(parents=True)
    (tmp_path / "shop" / "demo").mkdir()
    for rel, text in {
        "a.odd": "odd",
        "shop/a.odd": "odd",
        "shop/b.odd": "cart",
        "shop/c.odd": "x" * 512_001,
        "shop/demo/a.odd": "odd",
    }.items():
        (tmp_path / rel).write_text(text)
    found = build_service_name_map(_repos(tmp_path, "shop"), tmp_path)
    assert _mapped(found) == {"cart": ("shop", "odd")}
    assert found.unread == ("shop/a.odd", "shop/c.odd", "a.odd")
    assert ServiceNameMap.from_dict(found.to_dict()) == found


@pytest.mark.parametrize(("opening", "closing"), [("[", "]"), ("{a: ", "}"), ("- ", "")])
def test_yaml_nested_too_deeply_is_refused_before_it_is_built(opening: str, closing: str) -> None:
    assert len(load_yaml_docs(opening * 100 + "x" + closing * 100)) == 1
    with pytest.raises(RecursionError, match="nested deeper than 100"):
        load_yaml_docs(opening * 100_000 + "x" + closing * 100_000)


@pytest.mark.parametrize("opening", ["${", "{{"])
def test_a_placeholder_never_closed_is_read_once(opening: str) -> None:
    """The first opening takes the rest of the name, so no later one is scanned from again."""
    name = opening * 20_000
    assert service_names_base._PLACEHOLDER_RE.findall(name) == [name]
    assert (image_name(f"org/{name}"), known_image_name(f"org/{name}")) == ("", "")
    assert known_image_name("org/cart:" + opening) == "cart"


def test_a_chart_expression_not_closed_on_its_line_stays_as_written() -> None:
    line = "{{" * 20_000
    assert k8s_workload._EXPRESSION_RE.findall(f"{line}\nx") == [line]
    text = f"a: '{{{{ .Values.a }}}}-b'\nc: '{line}'"
    assert list(k8s_workload._docs(text)) == [{"a": "$value-b", "c": line}]


def test_a_manifest_name_maven_fills_in_names_nothing(tmp_path: Path) -> None:
    (tmp_path / "shop" / "k8s").mkdir(parents=True)
    for kind in ("Service", "Deployment"):
        (tmp_path / "shop" / "k8s" / f"{kind}.yml").write_text(
            f"kind: {kind}\nmetadata:\n  name: @project.artifactId@\n"
            "spec: {template: {spec: {containers: [{name: main}]}}}\n"
        )
    m = build_service_name_map({"shop": tmp_path / "shop"})
    assert not m.entries and not m.workloads


def test_a_module_maven_names_keeps_its_base_path_and_takes_no_profiles_name(tmp_path: Path) -> None:
    resources = tmp_path / "shop" / "src" / "main" / "resources"
    resources.mkdir(parents=True)
    (resources / "application.yml").write_text(
        "spring:\n  application:\n    name: @project.artifactId@\n"
        "server.servlet.context-path: /ord\n"
        "---\nspring.config.activate.on-profile: k8s\nspring.application.name: orders-k8s\n"
    )
    m = build_service_name_map({"shop": tmp_path / "shop"})
    assert not m.entries
    assert [b.path for b in m.base_paths] == ["/ord"]


def test_a_plain_at_sign_in_a_name_or_a_base_path_is_read(tmp_path: Path) -> None:
    resources = tmp_path / "shop" / "src" / "main" / "resources"
    resources.mkdir(parents=True)
    (resources / "application.properties").write_text(
        "spring.application.name=svc@1\nserver.servlet.context-path=/@team\n"
    )
    m = build_service_name_map({"shop": tmp_path / "shop"})
    assert [name for _, name in m.entries] == ["svc@1"]
    assert [b.path for b in m.base_paths] == ["/@team"]


def test_a_base_path_maven_fills_in_is_not_read(tmp_path: Path) -> None:
    resources = tmp_path / "shop" / "src" / "main" / "resources"
    resources.mkdir(parents=True)
    (resources / "application.yml").write_text(
        "info.version: @project.version@  # filled in\n"
        "spring.application.name: orders\n"
        "server.servlet.context-path: /@project.artifactId@\n"
    )
    m = build_service_name_map({"shop": tmp_path / "shop"})
    assert [name for _, name in m.entries] == ["orders"]
    assert not m.base_paths


@pytest.mark.parametrize("in_git", [True, False])
def test_a_folder_git_ignores_holds_no_config_of_the_system(tmp_path: Path, in_git: bool) -> None:
    root, url = tmp_path / "shop", "ORDERS_URL=http://orders:8080\n"
    for rel, text in {
        ".gitignore": ".env\nscratch/\nkept/\n",
        "app.env": url,
        "deploy/.env": url,  # ignored itself, in a folder that is not
        "scratch/old/app.env": url,
        "kept/app.env": url,  # tracked in an ignored folder
        "new/app.env": url,  # not added yet
    }.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
    if in_git:
        for args in (["init", "-q"], ["add", "-f", "kept", "app.env", ".gitignore"]):
            subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)

    found = service_names._Reading()
    service_names._walk("shop", root, found)

    files = {f.evidence for f in found.names}
    assert {f"shop/{d}app.env" for d in ("", "kept/", "new/")} <= files
    assert "shop/deploy/.env" in files
    assert ("shop/scratch/old/app.env" in files) == (not in_git)
    assert service_names._ignored_folders(root) == ({"scratch"} if in_git else set())
