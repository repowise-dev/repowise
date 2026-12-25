"""Tests for the service-granular system graph — node derivation, typed edges, persistence."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from pathlib import Path

import pytest

from repowise.core.build_units.services import NO_SERVICES, RepoServices
from repowise.core.workspace.config import (
    ConformanceRule,
    ContractConfig,
    RepoEntry,
    WorkspaceConfig,
)
from repowise.core.workspace.conformance import check_conformance
from repowise.core.workspace.contracts import (
    Contract,
    ContractLink,
    ContractStore,
    _build_manual_links,
)
from repowise.core.workspace.cross_repo import (
    CrossRepoCoChange,
    CrossRepoOverlay,
    CrossRepoPackageDep,
)
from repowise.core.workspace.system_graph import (
    SYSTEM_GRAPH_FILENAME,
    WORKSPACE_DATA_DIR,
    SystemGraph,
    SystemNode,
    _warn_unread,
    build_system_graph,
    edge_kind_for_contract_type,
    load_system_graph,
    run_system_graph_build,
    save_system_graph,
)


def _provider(repo, cid, ctype="http", file="src/handler.py") -> Contract:
    return Contract(
        repo=repo,
        contract_id=cid,
        contract_type=ctype,
        role="provider",
        file_path=file,
        symbol_name="handler",
        confidence=0.9,
    )


def _consumer(repo, cid, ctype="http", file="src/client.py") -> Contract:
    return Contract(
        repo=repo,
        contract_id=cid,
        contract_type=ctype,
        role="consumer",
        file_path=file,
        symbol_name="call",
        confidence=0.8,
    )


def _link(
    cid, p_repo, p_file, c_repo, c_file, ctype="http", match="exact", conf=0.72, strategy=None
) -> ContractLink:
    return ContractLink(
        contract_id=cid,
        contract_type=ctype,
        match_type=match,
        confidence=conf,
        provider_repo=p_repo,
        provider_file=p_file,
        provider_symbol="handler",
        provider_service=None,
        consumer_repo=c_repo,
        consumer_file=c_file,
        consumer_symbol="call",
        consumer_service=None,
        strategy=strategy,
    )


def _nodes_by_id(graph: SystemGraph):
    return {n.id: n for n in graph.nodes}


def _edges_by_key(graph: SystemGraph):
    return {(e.source, e.target, e.kind): e for e in graph.edges}


# ---------------------------------------------------------------------------
# Node derivation (service granularity — D3)
# ---------------------------------------------------------------------------


def test_empty_graph():
    graph = build_system_graph([], [], CrossRepoOverlay(), {})
    assert graph.nodes == []
    assert graph.edges == []
    assert graph.diagnostics.total_providers == 0


def test_repo_without_boundary_collapses_to_one_node():
    contracts = [_provider("api", "http::GET::/users", file="app/routes.py")]
    graph = build_system_graph(contracts, [], CrossRepoOverlay(), {"api": NO_SERVICES})
    nodes = _nodes_by_id(graph)
    assert set(nodes) == {"api"}
    assert nodes["api"].service_path is None
    assert nodes["api"].provider_count == 1
    assert nodes["api"].name == "api"


def test_provides_counts_each_contract_once_and_grpc_by_the_services_registered():
    contracts = [
        _provider("pay", "http::GET::/health", file="a.py"),
        _provider("pay", "http::GET::/health", file="b.py"),
        _provider("pay", "http::POST::/pay"),
        _provider("pay", "topic::paid", ctype="topic"),
        _provider("pay", "grpc::Payment/*", ctype="grpc"),
        # The shared .proto, copied into the service: it serves none of this.
        _provider("pay", "grpc::shop.Cart/Add", ctype="grpc", file="shop.proto"),
        _provider("pay", "grpc::shop.Payment/Charge", ctype="grpc", file="shop.proto"),
        _consumer("pay", "http::GET::/orders"),
    ]
    node = build_system_graph(contracts, [], CrossRepoOverlay(), {}).nodes[0]
    assert node.provides == {"grpc": 1, "http": 2, "topic": 1}
    assert SystemNode.from_dict(node.to_dict()).provides == node.provides


def test_monorepo_yields_multiple_service_nodes():
    services = {
        "mono": RepoServices.from_paths(["services/auth", "services/billing"])
    }
    contracts = [
        _provider("mono", "http::GET::/login", file="services/auth/handler.py"),
        _provider("mono", "http::POST::/charge", file="services/billing/handler.py"),
    ]
    graph = build_system_graph(contracts, [], CrossRepoOverlay(), services)
    nodes = _nodes_by_id(graph)
    assert set(nodes) == {"mono::services/auth", "mono::services/billing"}
    assert nodes["mono::services/auth"].name == "auth"
    assert nodes["mono::services/auth"].service_path == "services/auth"
    assert nodes["mono::services/billing"].name == "billing"


# ---------------------------------------------------------------------------
# Edge kind + direction + match_type
# ---------------------------------------------------------------------------


def test_contract_type_to_edge_kind():
    assert edge_kind_for_contract_type("http") == "http"
    assert edge_kind_for_contract_type("grpc") == "grpc"
    assert edge_kind_for_contract_type("socket") == "socket"
    assert edge_kind_for_contract_type("topic") == "event"
    assert edge_kind_for_contract_type("unknown") == "unknown"


def test_contract_edge_direction_is_consumer_to_provider():
    contracts = [
        _provider("api", "http::GET::/users", file="api/h.py"),
        _consumer("web", "http::GET::/users", file="web/c.py"),
    ]
    links = [_link("http::GET::/users", "api", "api/h.py", "web", "web/c.py")]
    graph = build_system_graph(contracts, links, CrossRepoOverlay(), {})
    assert len(graph.edges) == 1
    edge = graph.edges[0]
    assert edge.source == "web"  # consumer depends on / calls...
    assert edge.target == "api"  # ...the provider
    assert edge.kind == "http"
    assert edge.match_type == "exact"
    assert edge.structural is True
    assert edge.contract_refs == ["http::GET::/users"]


def test_topic_contract_becomes_event_edge():
    contracts = [
        _provider("a", "topic::orders", ctype="topic", file="a/pub.py"),
        _consumer("b", "topic::orders", ctype="topic", file="b/sub.py"),
    ]
    links = [_link("topic::orders", "a", "a/pub.py", "b", "b/sub.py", ctype="topic")]
    graph = build_system_graph(contracts, links, CrossRepoOverlay(), {})
    assert graph.edges[0].kind == "event"


def test_socket_contract_becomes_socket_edge():
    contracts = [
        _provider("api", "socket::/hubs/game", ctype="socket", file="api/hub.cs"),
        _consumer("unity", "socket::/hubs/game", ctype="socket", file="unity/net.cs"),
    ]
    links = [
        _link("socket::/hubs/game", "api", "api/hub.cs", "unity", "unity/net.cs", ctype="socket")
    ]
    graph = build_system_graph(contracts, links, CrossRepoOverlay(), {})
    assert graph.edges[0].kind == "socket"


def test_parallel_links_aggregate_into_one_weighted_edge():
    contracts = [
        _provider("api", "http::GET::/a", file="api/h.py"),
        _provider("api", "http::GET::/b", file="api/h.py"),
        _consumer("web", "http::GET::/a", file="web/c.py"),
        _consumer("web", "http::GET::/b", file="web/c.py"),
    ]
    links = [
        _link("http::GET::/b", "api", "api/h.py", "web", "web/c.py", match="candidate", conf=0.5,
              strategy="prefix_stripped"),
        _link("http::GET::/a", "api", "api/h.py", "web", "web/c.py", match="exact", conf=0.9,
              strategy="exact_id"),
    ]
    graph = build_system_graph(contracts, links, CrossRepoOverlay(), {})
    edges = _edges_by_key(graph)
    edge = edges[("web", "api", "http")]
    assert edge.weight == 2
    assert edge.confidence == 0.9  # max of contributors
    assert edge.match_type == "exact"  # most authoritative wins
    assert edge.strategy == "exact_id"  # the strategy behind the edge's confidence
    assert set(edge.contract_refs) == {"http::GET::/a", "http::GET::/b"}


# ---------------------------------------------------------------------------
# Package + co-change edges
# ---------------------------------------------------------------------------


def test_manual_package_link_is_a_conformance_dependency():
    config = WorkspaceConfig.from_dict({"contracts": {"manual_links": [{
        "from_repo": "server",
        "to_repo": "shared",
        "contract_type": "package",
        "contract_id": "package::shared",
    }]}})
    graph = build_system_graph(
        [], _build_manual_links(config.contracts.manual_links), CrossRepoOverlay(), {}
    )
    [edge] = graph.edges
    assert (edge.source, edge.target, edge.kind) == ("server", "shared", "package")
    assert (edge.structural, edge.match_type, edge.family, edge.strategy) == (
        True, "manual", "build", "manual"
    )
    [violation] = check_conformance(graph, [ConformanceRule(source="server", target="shared")])
    assert (violation.source, violation.target, violation.edge_kind) == (
        "server", "shared", "package"
    )


def test_manual_socket_link_keeps_its_edge_kind():
    config = ContractConfig.from_dict({"manual_links": [{
        "from_repo": "client",
        "to_repo": "server",
        "contract_type": "socket",
        "contract_id": "socket::/game",
    }]})
    graph = build_system_graph([], _build_manual_links(config.manual_links), CrossRepoOverlay(), {})
    [edge] = graph.edges
    assert (edge.source, edge.target, edge.kind, edge.match_type) == (
        "client", "server", "socket", "manual"
    )


def test_manual_provider_link_reverses_direction():
    config = ContractConfig.from_dict({"manual_links": [{
        "from_repo": "shared",
        "to_repo": "server",
        "contract_type": "package",
        "contract_id": "package::shared",
        "from_role": "provider",
    }]})
    graph = build_system_graph([], _build_manual_links(config.manual_links), CrossRepoOverlay(), {})
    [edge] = graph.edges
    assert (edge.source, edge.target, edge.kind) == ("server", "shared", "package")


def test_manual_code_link_maps_to_package():
    config = ContractConfig.from_dict({"manual_links": [{
        "from_repo": "server",
        "to_repo": "shared",
        "contract_type": "code",
        "contract_id": "code::shared::Thing",
    }]})
    graph = build_system_graph([], _build_manual_links(config.manual_links), CrossRepoOverlay(), {})
    [edge] = graph.edges
    assert (edge.source, edge.target, edge.kind) == ("server", "shared", "package")


def test_manual_and_manifest_package_evidence_aggregate():
    config = ContractConfig.from_dict({"manual_links": [{
        "from_repo": "server",
        "to_repo": "shared",
        "contract_type": "package",
        "contract_id": "package::shared",
    }]})
    overlay = CrossRepoOverlay(package_deps=[CrossRepoPackageDep(
        source_repo="server", target_repo="shared", source_manifest="package.json",
        kind="npm_local_path",
    )])
    graph = build_system_graph([], _build_manual_links(config.manual_links), overlay, {})
    [edge] = graph.edges
    assert (edge.weight, edge.match_type, edge.strategy) == (2, "exact", "manual")
    assert set(edge.contract_refs) == {"package::shared", "npm_local_path:package.json"}


def test_package_dep_edge_points_dependent_to_dependency():
    overlay = CrossRepoOverlay(
        package_deps=[
            CrossRepoPackageDep(
                source_repo="web",
                target_repo="shared",
                source_manifest="package.json",
                kind="npm_local_path",
            )
        ]
    )
    graph = build_system_graph([], [], overlay, {})
    edges = _edges_by_key(graph)
    edge = edges[("web", "shared", "package")]
    assert edge.structural is True
    assert edge.match_type == "exact"
    assert edge.confidence == 1.0


def test_maven_package_edge_keeps_coordinate_evidence():
    overlay = CrossRepoOverlay(
        package_deps=[
            CrossRepoPackageDep(
                source_repo="consumer",
                target_repo="producer",
                source_manifest="app/pom.xml",
                target_manifest="shared/pom.xml",
                target_package="com.acme:shared",
                requested_version="1.2.0",
                scope="compile",
                resolution_basis="unique_workspace_coordinate",
                kind="maven_coordinate",
            )
        ]
    )

    graph = build_system_graph([], [], overlay, {})
    edge = _edges_by_key(graph)[("consumer", "producer", "package")]

    assert edge.contract_refs == ["maven_coordinate:com.acme:shared:app/pom.xml"]


def test_cochange_edge_is_behavioral_and_undirected():
    overlay = CrossRepoOverlay(
        co_changes=[
            CrossRepoCoChange(
                source_repo="z",
                source_file="z/a.py",
                target_repo="a",
                target_file="a/b.py",
                strength=0.6,
                frequency=4,
                last_date="2026-06-01",
            )
        ]
    )
    graph = build_system_graph([], [], overlay, {})
    assert len(graph.edges) == 1
    edge = graph.edges[0]
    assert edge.kind == "co_change"
    assert edge.structural is False
    # Direction canonicalized to (min, max) of node ids.
    assert edge.source == "a"
    assert edge.target == "z"


# ---------------------------------------------------------------------------
# Orphan + isolation flags
# ---------------------------------------------------------------------------


def test_orphan_provider_and_isolation_flags():
    contracts = [_provider("api", "http::GET::/unused", file="api/h.py")]
    graph = build_system_graph(contracts, [], CrossRepoOverlay(), {})
    node = _nodes_by_id(graph)["api"]
    assert node.is_orphan_provider is True
    assert node.is_isolated is True


def test_connected_provider_is_not_orphan():
    contracts = [
        _provider("api", "http::GET::/users", file="api/h.py"),
        _consumer("web", "http::GET::/users", file="web/c.py"),
    ]
    links = [_link("http::GET::/users", "api", "api/h.py", "web", "web/c.py")]
    graph = build_system_graph(contracts, links, CrossRepoOverlay(), {})
    nodes = _nodes_by_id(graph)
    assert nodes["api"].is_orphan_provider is False
    assert nodes["api"].is_isolated is False
    assert nodes["web"].is_orphan_consumer is False


# ---------------------------------------------------------------------------
# Schema shape + persistence (snapshot guard)
# ---------------------------------------------------------------------------


def test_system_graph_json_shape_is_locked():
    contracts = [
        _provider("api", "http::GET::/users", file="api/h.py"),
        _consumer("web", "http::GET::/users", file="web/c.py"),
    ]
    links = [_link("http::GET::/users", "api", "api/h.py", "web", "web/c.py")]
    graph = build_system_graph(
        contracts, links, CrossRepoOverlay(), {}, version=1, generated_at="t"
    )
    data = graph.to_dict()

    assert set(data) == {
        "version",
        "generated_at",
        "repo_provenance",
        "nodes",
        "edges",
        "diagnostics",
        "declared_packages",
    }
    assert set(data["nodes"][0]) == {
        "id",
        "repo",
        "service_path",
        "name",
        "kind",
        "provider_count",
        "consumer_count",
        "contract_types",
        "is_orphan_provider",
        "is_orphan_consumer",
        "is_isolated",
        "provides",
    }
    assert set(data["edges"][0]) == {
        "id",
        "source",
        "target",
        "kind",
        "match_type",
        "confidence",
        "weight",
        "structural",
        "contract_refs",
        "strategy",
        "family",
    }
    assert set(data["diagnostics"]) == {
        "total_providers",
        "total_consumers",
        "total_links",
        "weak_link_count",
        "repo_breakdown",
        "unmatched_consumers",
        "unmatched_by_reason",
        "unmatched_counts",
        "orphan_providers",
        "in_service_consumers",
        "providers_by_layer",
        "consumers_by_layer",
        "http_consumers_unresolved",
        "http_consumer_coverage",
        "http_consumers_linked",
        "http_link_coverage",
        "symbol_identity",
        "schema_coverage",
        "openapi",
        "code_api",
        "unrecognised_call_files",
        "unrecognised_call_file_count",
        "topic_names_unresolved",
        "unrecognised_message_files",
        "unrecognised_message_file_count",
        "http_routes_unresolved",
    }


def test_every_edge_kind_has_one_family():
    from repowise.core.workspace.system_graph import (
        EDGE_FAMILIES,
        EDGE_KIND_FAMILY,
        EDGE_KINDS,
        edge_family,
    )

    assert set(EDGE_KIND_FAMILY) == set(EDGE_KINDS)
    assert set(EDGE_KIND_FAMILY.values()) == set(EDGE_FAMILIES)
    assert [edge_family(k) for k in ("http", "db", "package", "co_change")] == [
        "runtime",
        "data",
        "build",
        "history",
    ]
    # An unmapped kind is non-structural in the builder, so it is history here.
    assert edge_family("carrier_pigeon") == "history"


def test_edges_serialize_their_family():
    contracts = [
        _provider("api", "http::GET::/users", file="api/h.py"),
        _consumer("web", "http::GET::/users", file="web/c.py"),
    ]
    links = [_link("http::GET::/users", "api", "api/h.py", "web", "web/c.py")]
    graph = build_system_graph(contracts, links, CrossRepoOverlay(), {})
    assert [e.to_dict()["family"] for e in graph.edges] == ["runtime"]


def test_round_trip_serialization():
    contracts = [_provider("api", "http::GET::/users", file="api/h.py")]
    graph = build_system_graph(contracts, [], CrossRepoOverlay(), {}, generated_at="t")
    restored = SystemGraph.from_dict(graph.to_dict())
    assert restored.to_dict() == graph.to_dict()


def test_save_and_load(tmp_path: Path):
    contracts = [_provider("api", "http::GET::/users", file="api/h.py")]
    graph = build_system_graph(contracts, [], CrossRepoOverlay(), {}, generated_at="t")
    out = save_system_graph(graph, tmp_path)
    assert out.name == SYSTEM_GRAPH_FILENAME

    loaded = load_system_graph(tmp_path)
    assert loaded is not None
    assert loaded.to_dict() == graph.to_dict()


def test_load_missing_returns_none(tmp_path: Path):
    assert load_system_graph(tmp_path) is None


def test_adjacency_is_the_one_view_every_walk_reads():
    from repowise.core.workspace.system_graph import SystemEdge

    def edge(src, tgt, kind, structural=True):
        return SystemEdge(
            id=f"{src}->{tgt}:{kind}", source=src, target=tgt, kind=kind,
            match_type="exact", confidence=1.0, weight=1, structural=structural,
        )

    http, event, co = edge("a", "b", "http"), edge("a", "b", "event"), edge("b", "c", "co_change", False)
    graph = SystemGraph(edges=[http, event, co])
    assert graph.adjacency() == {"a": {"b": [http, event]}}
    assert graph.adjacency(impact=True) == {"b": {"a": [http, event]}}
    assert graph.adjacency(behavioral=True, impact=True) == {
        "b": {"a": [http, event], "c": [co]},
        "c": {"b": [co]},
    }


def test_a_repo_whose_services_are_not_known_keeps_their_names(tmp_path: Path) -> None:
    config = WorkspaceConfig(repos=[RepoEntry(path="shop", alias="shop")])
    services = RepoServices(("pyproject.toml", "web"), {"pyproject.toml": "shop-api"})
    store = ContractStore(
        contracts=[
            replace(_provider("shop", "http::GET::/a", file="app.py"), service="pyproject.toml"),
            replace(_consumer("shop", "http::GET::/a", file="web/a.ts"), service="web"),
        ]
    )

    def names(loaded: dict[str, RepoServices]) -> dict[str, str]:
        run = run_system_graph_build(config, tmp_path, store, CrossRepoOverlay(), loaded)
        return {n.id: n.name for n in asyncio.run(run).nodes}

    before = names({"shop": services})
    assert before == {"shop::pyproject.toml": "shop-api", "shop::web": "web"}
    assert names({}) == before
    assert names({}) == before  # the kept names are stored again


@pytest.mark.parametrize("version", [None, "x"])
def test_a_graph_whose_version_cannot_be_read_is_no_earlier_graph(tmp_path: Path, version) -> None:
    data = {**SystemGraph().to_dict(), "version": version}
    path = tmp_path / WORKSPACE_DATA_DIR / SYSTEM_GRAPH_FILENAME
    path.parent.mkdir()
    path.write_text(json.dumps(data), encoding="utf-8")
    assert load_system_graph(tmp_path) is None
    assert SystemGraph.from_dict(data).nodes == []  # a reader of the map still gets it


@pytest.mark.parametrize(
    "damage",
    [
        lambda data: data["nodes"][1].update(former=5),
        lambda data: data["nodes"][1].update(former=[1]),
        lambda data: data.update(undated=5),
        lambda data: data.update(undated=None),
        lambda data: data.update(undated={"shop": 5}),
    ],
)
def test_the_next_build_replaces_a_graph_with_a_value_nothing_can_read(
    tmp_path: Path, damage, caplog: pytest.LogCaptureFixture
) -> None:
    _warn_unread.cache_clear()
    config = WorkspaceConfig(repos=[RepoEntry(path="shop", alias="shop")])
    services = {"shop": RepoServices(("api", "web"), {"api": "shop-api", "web": "shop-web"})}
    store = ContractStore(
        contracts=[
            replace(_provider("shop", "http::GET::/a", file="api/a.py"), service="api"),
            replace(_consumer("shop", "http::GET::/a", file="web/a.ts"), service="web"),
        ]
    )

    def build() -> None:
        run = run_system_graph_build(config, tmp_path, store, CrossRepoOverlay(), services)
        asyncio.run(run)

    build()
    path = tmp_path / WORKSPACE_DATA_DIR / SYSTEM_GRAPH_FILENAME
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["nodes"][1]["id"] == "shop::web"
    data["nodes"][0]["former"] = ["api"]
    data["nodes"][1]["former"] = []  # it never had another name
    damage(data)
    path.write_text(json.dumps(data), encoding="utf-8")

    build()
    build()
    good = json.loads(path.read_text(encoding="utf-8"))
    assert good["nodes"][0]["former"] == ["api"]  # what can be read is kept
    assert good["undated"] == {"shop": ["api", "web"]}
    # Damage to `undated` alone leaves what each service was called as it was.
    known = data["nodes"][1]["former"] == []
    assert good["nodes"][1].get("former") == ([] if known else None)
    assert caplog.text.count("cannot be read") == 1
