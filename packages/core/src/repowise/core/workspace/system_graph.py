"""System graph — the one normalized cross-repo structure every view reads.

Workspace mode already detects contracts, package dependencies, and file-level
co-changes, but each is a flat list. This module folds them into a single
service-granular graph:

* **Nodes are services**, not repos. A monorepo whose contracts sit in three
  services yields three nodes; the repo is a grouping attribute on each node. A repo
  with no service below its root collapses to one repo-root node.
* **Edges are typed and honest.** Every edge carries its ``kind`` (http / grpc /
  event / package / co_change / db), ``match_type`` (exact / candidate / manual /
  inferred), the ``strategy`` that made its strongest link (see :mod:`.origins`;
  None on a co-change edge), a ``confidence``, a ``weight`` (how many underlying contracts /
  co-changes / deps it aggregates), and ``contract_refs`` back-pointers so any
  consumer can drill from an edge to its evidence. Structural edges (contracts,
  package deps) are flagged distinctly from behavioral co-change edges.

Edge direction is uniform: **source depends on / calls target.** A consumer
points to the provider it calls; a dependent repo points to the repo it imports.

The graph is built once during ``repowise update --workspace`` (where contracts,
the cross-repo overlay, and each repo's services are all in hand) and persisted to
``.repowise-workspace/system_graph.json``. The map (Phase 2), blast radius, the
DSM, and the MCP/CLI surfaces are all *views* over this one artifact — none of
them re-derives the graph. Each reads it through :meth:`SystemGraph.adjacency`,
the one place that decides which edges a dependency walk follows.

Pure and I/O-free except for the thin ``save_system_graph`` / ``load_system_graph``
helpers and the ``run_system_graph_build`` orchestrator at the bottom.
"""

from __future__ import annotations

import json
import logging
from collections import defaultdict
from collections.abc import Collection, Mapping
from dataclasses import asdict, dataclass, field, fields, replace
from datetime import UTC, datetime
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

from repowise.core.build_units.services import NO_SERVICES, RepoServices
from repowise.core.fsutils import atomic_write_text
from repowise.core.workspace.config import (
    WORKSPACE_DATA_DIR,
    WorkspaceConfig,
    ensure_workspace_data_dir,
)
from repowise.core.workspace.contracts import (
    Contract,
    ContractLink,
    ContractStore,
    _indexed_repo_paths,
)
from repowise.core.workspace.cross_repo import CrossRepoOverlay
from repowise.core.workspace.diagnostics import ExtractionDiagnostics, build_diagnostics
from repowise.core.workspace.grouping import ServiceGroup, group_services
from repowise.core.workspace.missing_route_evidence import mark_missing_routes
from repowise.core.workspace.origins import LinkStrategy, legacy_strategy
from repowise.core.workspace.repo_index import (
    load_package_dependencies_by_repo,
    load_services_by_repo,
    services_or_last,
)

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable

    from repowise.core.build_units.model import BuildUnit

_log = logging.getLogger("repowise.workspace.system_graph")

# ---------------------------------------------------------------------------
# Constants (single source of truth)
# ---------------------------------------------------------------------------

SYSTEM_GRAPH_FILENAME = "system_graph.json"
SYSTEM_GRAPH_VERSION = 3
#: The first version whose services have their packages' names, not their folders'.
_PACKAGE_NAMES = 3

#: Maps a contract's ``contract_type`` to the system-graph edge ``kind``. New
#: contract transports add one line here, never an ``if/elif`` branch downstream.
_CONTRACT_TYPE_TO_EDGE_KIND: dict[str, str] = {
    "http": "http",
    "grpc": "grpc",
    "socket": "socket",
    "topic": "event",
    "data": "db",
    # A package boundary is exactly what the existing "package" kind means,
    # so the graph, the conformance rules and the map need no new taxonomy.
    "code": "package",
    "package": "package",
}

#: Every edge kind the graph can carry, mapped to its family: ``runtime`` (a
#: call or message at run time), ``data`` (a shared store; ``db`` carries the
#: ``data`` contracts), ``build`` (a manifest or package reference) or
#: ``history`` (correlated change). The one owner of kind-to-family: views read
#: the ``family`` each edge carries, and grouping clusters on it.
EDGE_KIND_FAMILY: dict[str, str] = {
    "http": "runtime",
    "grpc": "runtime",
    "socket": "runtime",
    "event": "runtime",
    "db": "data",
    "package": "build",
    "co_change": "history",
}

#: All edge kinds the graph can carry; the taxonomy is fixed so views render consistently.
EDGE_KINDS: tuple[str, ...] = ("http", "grpc", "socket", "event", "package", "co_change", "db")

#: Families in display order.
EDGE_FAMILIES: tuple[str, ...] = ("runtime", "data", "build", "history")

#: ``match_type`` precedence when several links collapse onto one edge — the most
#: authoritative wins for display. Higher is stronger.
_MATCH_TYPE_RANK: dict[str, int] = {
    "exact": 3,
    "manual": 2,
    "candidate": 1,
    "inferred": 0,
}

#: Cap on the number of evidence back-pointers stored per edge. ``weight`` always
#: reflects the true contributor count; this only bounds the drill-down list so a
#: pathological co-change fan-out can't bloat the artifact.
MAX_EDGE_REFS = 50

#: Structural edges assert a real dependency; behavioral (co-change) edges only
#: assert correlated change. Kept distinct so reachability and the map never
#: conflate "call each other" with "change together".
_STRUCTURAL_KINDS: frozenset[str] = frozenset(
    kind for kind, family in EDGE_KIND_FAMILY.items() if family != "history"
)

#: Structural kinds whose dependency is asynchronous: the subscriber depends on
#: the message shape, not on the publisher answering. Still a dependency (a
#: cycle through one couples schemas and deploy order), so every view walks it;
#: this set is what lets a view say which legs of a path are async.
ASYNC_EDGE_KINDS: frozenset[str] = frozenset({"event"})


def edge_family(kind: str) -> str:
    """The family of an edge *kind*.

    A kind missing from :data:`EDGE_KIND_FAMILY` is ``history``: the builder
    already treats a kind outside :data:`_STRUCTURAL_KINDS` as non-structural
    (undirected, never walked), so it is never drawn or grouped as a dependency.
    """
    return EDGE_KIND_FAMILY.get(kind, "history")


def edge_kind_for_contract_type(contract_type: str) -> str:
    """Map a contract type to its edge kind, falling back to the type itself."""
    return _CONTRACT_TYPE_TO_EDGE_KIND.get(contract_type, contract_type)


# ---------------------------------------------------------------------------
# Data models
# ---------------------------------------------------------------------------


@dataclass
class SystemNode:
    """A service in the workspace (or a repo-root node when undivided)."""

    id: str  # "repo" or "repo::service/path"
    repo: str  # repo alias — the grouping attribute
    service_path: str | None  # None for a whole-repo node
    name: str  # RepoServices.name_of, or repo alias
    kind: str = "service"  # one of part_kinds.PART_KINDS
    provider_count: int = 0
    consumer_count: int = 0
    contract_types: list[str] = field(default_factory=list)
    is_orphan_provider: bool = False  # exposes providers nobody consumes
    is_orphan_consumer: bool = False  # consumes contracts that never matched
    is_isolated: bool = False  # participates in no edges
    #: What it provides, by contract type, each contract once (:func:`provided_id`).
    provides: dict[str, int] = field(default_factory=dict)
    #: Id of the :class:`.grouping.ServiceGroup` this service belongs to; None
    #: when ungrouped, which every node is on an estate too small to group.
    group: str | None = None
    #: Earlier names, oldest first, for the rules written with them. None when no
    #: earlier graph says, as in a new workspace.
    former: list[str] | None = None

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "id": self.id,
            "repo": self.repo,
            "service_path": self.service_path,
            "name": self.name,
            "kind": self.kind,
            "provider_count": self.provider_count,
            "consumer_count": self.consumer_count,
            "contract_types": self.contract_types,
            "is_orphan_provider": self.is_orphan_provider,
            "is_orphan_consumer": self.is_orphan_consumer,
            "is_isolated": self.is_isolated,
            "provides": self.provides,
        }
        if self.group is not None:
            data["group"] = self.group
        if self.former is not None:
            data["former"] = self.former
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SystemNode:
        return cls(
            id=data["id"],
            repo=data["repo"],
            service_path=data.get("service_path"),
            name=data.get("name", data["id"]),
            kind=data.get("kind", "service"),
            provider_count=data.get("provider_count", 0),
            consumer_count=data.get("consumer_count", 0),
            contract_types=data.get("contract_types", []),
            is_orphan_provider=data.get("is_orphan_provider", False),
            is_orphan_consumer=data.get("is_orphan_consumer", False),
            is_isolated=data.get("is_isolated", False),
            provides=data.get("provides", {}),
            group=data.get("group"),
            former=_names(data.get("former"), f"former of {data['id']}"),
        )


@dataclass
class SystemEdge:
    """A typed, directed relationship between two services (source → target)."""

    id: str
    source: str  # node id that depends on / calls the target
    target: str  # node id that is depended on / called
    kind: str  # one of EDGE_KINDS
    match_type: str  # exact | candidate | manual | inferred
    confidence: float
    weight: int  # number of underlying contracts / co-changes / deps
    structural: bool  # True for contract/package, False for co-change
    contract_refs: list[str] = field(default_factory=list)
    #: The :class:`.origins.LinkStrategy` of the link that gave the edge its
    #: confidence. None on a co-change edge, which no link made.
    strategy: str | None = None

    @property
    def family(self) -> str:
        """``runtime`` | ``data`` | ``build`` | ``history``; see :func:`edge_family`."""
        return edge_family(self.kind)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "source": self.source,
            "target": self.target,
            "kind": self.kind,
            "family": self.family,
            "match_type": self.match_type,
            "confidence": self.confidence,
            "weight": self.weight,
            "structural": self.structural,
            "contract_refs": self.contract_refs,
            "strategy": self.strategy,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SystemEdge:
        match_type = data.get("match_type", "exact")
        strategy = data.get("strategy")
        if strategy is None and data.get("kind") == "package":
            strategy = LinkStrategy.MANIFEST  # a graph written before strategies existed
        elif strategy is None and data.get("kind") != "co_change":
            strategy = legacy_strategy(match_type)
        return cls(
            id=data["id"],
            source=data["source"],
            target=data["target"],
            kind=data["kind"],
            match_type=match_type,
            confidence=data.get("confidence", 0.0),
            weight=data.get("weight", 1),
            structural=data.get("structural", True),
            contract_refs=data.get("contract_refs", []),
            strategy=strategy,
        )


@dataclass(frozen=True)
class PackageDeclaration:
    """A package whose manifest declares a dependency on another package of its repo.

    Declared, not seen in use: for npm, shipped code also imports it. ``*_service``
    is the service id, which a run view part has as its ``service_id``; ``source``
    and ``target`` are the same id when it is one of :attr:`SystemGraph.nodes`, else None.
    """

    repo: str
    source: str | None
    source_service: str
    source_package: str
    source_folder: str  # "" for the repo root
    target: str | None
    target_service: str
    target_package: str
    target_folder: str
    manifest: str  # the file that declares it

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PackageDeclaration:
        return cls(**{f.name: data[f.name] for f in fields(cls)})


def _names(value: Any, field_name: str) -> list[str] | None:
    """A stored list of names; None, which is "not known", when it cannot be read.

    One that raised later would fail every build, and the file would never be replaced.
    """
    if value is None or (isinstance(value, list) and all(isinstance(v, str) for v in value)):
        return value
    _warn_unread(field_name)
    return None


@cache
def _warn_unread(field_name: str) -> None:
    """Once per process: one update loads the graph several times."""
    _log.warning("The stored system graph has a value that cannot be read: %s", field_name)


@dataclass
class SystemGraph:
    """The versioned cross-repo structure: nodes, typed edges, diagnostics."""

    version: int = SYSTEM_GRAPH_VERSION
    generated_at: str = ""
    nodes: list[SystemNode] = field(default_factory=list)
    edges: list[SystemEdge] = field(default_factory=list)
    diagnostics: ExtractionDiagnostics = field(default_factory=ExtractionDiagnostics)
    repo_provenance: dict[str, dict[str, str]] = field(default_factory=dict)
    #: Service groups (see :mod:`.grouping`); empty on an estate too small to group.
    groups: list[ServiceGroup] = field(default_factory=list)
    #: Services no link reaches now that an earlier graph had, for their earlier names.
    unlinked: list[SystemNode] = field(default_factory=list)
    #: Services that are not there now, kept for the day they are again.
    gone: list[SystemNode] = field(default_factory=list)
    #: The services of each repo that may be older than the first graph with package
    #: names, so what they were called before is not known. Any other service is newer.
    #: None for a repo that could not be read yet.
    undated: dict[str, list[str] | None] = field(default_factory=dict)
    #: Dependencies between the packages inside each repo. Not edges: they do not feed
    #: the score, cycles, dependency rules or blast radius. Empty in an older graph.
    declared_packages: list[PackageDeclaration] = field(default_factory=list)

    @property
    def known_nodes(self) -> list[SystemNode]:
        """Every service this graph has a name for, linked or not."""
        return [*self.nodes, *self.unlinked]

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "version": self.version,
            "generated_at": self.generated_at,
            "repo_provenance": self.repo_provenance,
            "nodes": [n.to_dict() for n in self.nodes],
            "edges": [e.to_dict() for e in self.edges],
            "diagnostics": self.diagnostics.to_dict(),
            "declared_packages": [asdict(d) for d in self.declared_packages],
        }
        if self.groups:
            data["groups"] = [g.to_dict() for g in self.groups]
        if self.unlinked:
            data["unlinked"] = [n.to_dict() for n in self.unlinked]
        if self.gone:
            data["gone"] = [n.to_dict() for n in self.gone]
        if self.undated:
            data["undated"] = self.undated
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SystemGraph:
        undated = data.get("undated", {})
        if not isinstance(undated, dict):
            _warn_unread("undated")
            undated = {}
        return cls(
            version=data.get("version", 1),
            generated_at=data.get("generated_at", ""),
            repo_provenance=data.get("repo_provenance", {}),
            nodes=[SystemNode.from_dict(n) for n in data.get("nodes", [])],
            edges=[SystemEdge.from_dict(e) for e in data.get("edges", [])],
            diagnostics=ExtractionDiagnostics.from_dict(data.get("diagnostics", {})),
            groups=[ServiceGroup.from_dict(g) for g in data.get("groups", [])],
            unlinked=[SystemNode.from_dict(n) for n in data.get("unlinked", [])],
            gone=[SystemNode.from_dict(n) for n in data.get("gone", [])],
            undated={r: _names(paths, f"undated of {r}") for r, paths in undated.items()},
            declared_packages=[
                PackageDeclaration.from_dict(d) for d in data.get("declared_packages", [])
            ],
        )

    def adjacency(
        self, *, behavioral: bool = False, impact: bool = False
    ) -> dict[str, dict[str, list[SystemEdge]]]:
        """The graph as ``node -> {neighbour: [edges]}``: the one view every walk reads.

        Default: dependency direction (``source`` depends on ``target``) over
        structural edges, which is what cycles, the architecture metrics and
        reachability walk. *impact* flips it to "a change to the key reaches
        the neighbour" (``target -> source``), the blast-radius direction.
        *behavioral* adds co-change edges, both ways, since they are symmetric.

        Parallel edges between one pair (an http and an event edge, say) stay
        separate in the list, in graph order, so a caller can tell a sync leg
        from an async one by each edge's ``kind`` (:data:`ASYNC_EDGE_KINDS`).
        """
        adj: dict[str, dict[str, list[SystemEdge]]] = {}

        def link(a: str, b: str, edge: SystemEdge) -> None:
            adj.setdefault(a, {}).setdefault(b, []).append(edge)

        for edge in self.edges:
            if edge.structural:
                if impact:
                    link(edge.target, edge.source, edge)
                else:
                    link(edge.source, edge.target, edge)
            elif behavioral:
                link(edge.source, edge.target, edge)
                link(edge.target, edge.source, edge)
        return adj


# ---------------------------------------------------------------------------
# Graph assembly (pure)
# ---------------------------------------------------------------------------


def node_id(repo: str, service_path: str | None) -> str:
    return repo if service_path is None else f"{repo}::{service_path}"


def resolve_service_id(
    repo: str,
    file_path: str | None,
    services_by_repo: dict[str, RepoServices],
    known: str | None = None,
) -> str:
    """The node id *file_path* in *repo* belongs to: its deepest service, else the repo root.

    With no file it is the node of the service *known* (an end a gateway route
    names, see :func:`gateway_file`), else the repo-root node (repo-level facts like a package dependency
    on a whole repo). The builder and every read
    that maps a file to a service call this, so they cannot disagree.
    """
    return node_id(repo, _service_path(repo, file_path, services_by_repo, known))


def gateway_file(
    strategy: str, provider_file: str, consumer_file: str, consumer_service: str | None
) -> str | None:
    """The file that places the consumer of a link: None for a gateway's own edge that
    names the gateway's service.

    The file of such an edge is where the routes are written, which may be a config
    server's folder.
    """
    routes = strategy == LinkStrategy.GATEWAY_ROUTE and not provider_file
    return None if routes and consumer_service else consumer_file


def _service_path(
    repo: str,
    file_path: str | None,
    services_by_repo: dict[str, RepoServices],
    known: str | None = None,
) -> str | None:
    services = services_by_repo.get(repo)
    if services is None:
        return None
    return services.service_of(file_path) if file_path else known


def services_from_nodes(nodes: Iterable[dict[str, Any]]) -> dict[str, RepoServices]:
    """The services a stored graph's nodes stand for, by repo.

    The graph does not persist the full list, but it does not need to: every
    link end the builder resolved became a node, so the service holding that
    end is among the nodes, and a service's path is all it takes to place a
    file. That holds for nodes and links written by the same build, which a
    workspace update always does.
    """
    names: dict[str, dict[str, str]] = {}
    for node in nodes:
        if path := node.get("service_path"):
            names.setdefault(node["repo"], {})[path] = node.get("name") or ""
    return {
        repo: RepoServices(tuple(found), {p: n for p, n in found.items() if n})
        for repo, found in names.items()
    }


def provided_id(contract: Contract) -> str | None:
    """What a provider counts as in :attr:`SystemNode.provides`, None for nothing.

    A gRPC service counts once, where a server registers it (``Service/*``). The
    methods of a ``.proto`` do not count: every program that calls the service
    keeps a copy of the file too.
    """
    if contract.contract_type == "grpc" and not contract.contract_id.endswith("/*"):
        return None
    return contract.contract_id


def names_whole_services(contract_ids: Collection[str]) -> bool:
    """Whether every id is a gRPC service as a whole (``Service/*``): what a client is
    known to call when no method is named."""
    return bool(contract_ids) and all(
        cid.startswith("grpc::") and cid.endswith("/*") for cid in contract_ids
    )


class _GraphBuilder:
    """Accumulates nodes and aggregated edges as contracts/edges are walked.

    Edges that share ``(source, target, kind)`` collapse into one weighted edge:
    weight counts contributors, confidence keeps the max, match_type keeps the
    most authoritative, and refs accumulate (bounded by :data:`MAX_EDGE_REFS`).
    """

    def __init__(self, services_by_repo: dict[str, RepoServices]) -> None:
        self._services = services_by_repo
        self._nodes: dict[str, SystemNode] = {}
        self._edges: dict[tuple[str, str, str], SystemEdge] = {}
        self._provided: dict[str, dict[str, set[str]]] = {}

    # -- nodes ----------------------------------------------------------------

    def resolve_node(self, repo: str, file_path: str | None, known: str | None = None) -> str:
        """Return the node id for *file_path* in *repo*, creating it if needed.

        *known* is the service a link names for an end with no file
        (:func:`resolve_service_id`).
        """
        service = _service_path(repo, file_path, self._services, known)
        nid = node_id(repo, service)
        if nid not in self._nodes:
            self._nodes[nid] = SystemNode(
                id=nid,
                repo=repo,
                service_path=service,
                name=self._services.get(repo, NO_SERVICES).name_of(service, repo),
            )
        return nid

    def count_contract(self, contract: Contract) -> None:
        nid = self.resolve_node(contract.repo, contract.file_path)
        node = self._nodes[nid]
        if contract.role == "provider":
            node.provider_count += 1
            if provided := provided_id(contract):
                by_type = self._provided.setdefault(nid, {})
                by_type.setdefault(contract.contract_type, set()).add(provided)
        elif contract.role == "consumer":
            node.consumer_count += 1
        if contract.contract_type not in node.contract_types:
            node.contract_types.append(contract.contract_type)

    # -- edges ----------------------------------------------------------------

    def add_edge(
        self,
        source: str,
        target: str,
        kind: str,
        match_type: str,
        confidence: float,
        ref: str,
        strategy: str | None,
    ) -> None:
        if source == target:
            return  # intra-node calls aren't system-level edges
        structural = kind in _STRUCTURAL_KINDS
        if not structural:
            # Co-change is symmetric — canonicalize direction so A~B and B~A
            # collapse to a single undirected edge.
            source, target = sorted((source, target))
        key = (source, target, kind)
        existing = self._edges.get(key)
        if existing is None:
            self._edges[key] = SystemEdge(
                id=f"{source}->{target}:{kind}",
                source=source,
                target=target,
                kind=kind,
                match_type=match_type,
                confidence=round(confidence, 3),
                weight=1,
                structural=structural,
                contract_refs=[ref] if ref else [],
                strategy=strategy,
            )
            return
        existing.weight += 1
        if round(confidence, 3) > existing.confidence:
            existing.strategy = strategy
        existing.confidence = round(max(existing.confidence, confidence), 3)
        if _MATCH_TYPE_RANK.get(match_type, 0) > _MATCH_TYPE_RANK.get(existing.match_type, 0):
            existing.match_type = match_type
        if ref and len(existing.contract_refs) < MAX_EDGE_REFS:
            existing.contract_refs.append(ref)

    # -- finalize -------------------------------------------------------------

    def finalize(
        self, diagnostics: ExtractionDiagnostics
    ) -> tuple[list[SystemNode], list[SystemEdge]]:
        edges = list(self._edges.values())

        endpoints: set[str] = set()
        contract_targets: set[str] = set()  # nodes consumed as a provider
        contract_sources: set[str] = set()  # nodes that call out as a consumer
        for e in edges:
            endpoints.add(e.source)
            endpoints.add(e.target)
            # A `package` edge is a manifest dependency, which says nothing
            # about whether a contract was consumed — unless a `code` contract
            # link built it, which `contract_refs` is what distinguishes.
            if e.structural and (e.kind != "package" or e.contract_refs):
                contract_targets.add(e.target)
                contract_sources.add(e.source)

        for node in self._nodes.values():
            node.contract_types = sorted(node.contract_types)
            by_type = self._provided.get(node.id, {})
            node.provides = {kind: len(ids) for kind, ids in sorted(by_type.items())}
            node.is_isolated = node.id not in endpoints
            node.is_orphan_provider = node.provider_count > 0 and node.id not in contract_targets
            node.is_orphan_consumer = node.consumer_count > 0 and node.id not in contract_sources

        nodes = sorted(self._nodes.values(), key=lambda n: n.id)
        edges.sort(key=lambda e: e.id)
        return nodes, edges


def build_system_graph(
    contracts: list[Contract],
    links: list[ContractLink],
    overlay: CrossRepoOverlay,
    services_by_repo: dict[str, RepoServices],
    diagnostics: ExtractionDiagnostics | None = None,
    *,
    version: int = SYSTEM_GRAPH_VERSION,
    generated_at: str = "",
    repo_provenance: dict[str, dict[str, str]] | None = None,
    service_links: list[ContractLink] | None = None,
    repo_tags: dict[str, list[str]] | None = None,
) -> SystemGraph:
    """Assemble the service-granular system graph (pure, no I/O).

    Nodes are the services holding a contract or an edge's end; edges come from matched
    contract links (consumer→provider), service-level links (a consumer to the
    repo its host names, no route known; :attr:`.origins.LinkStrategy.HOST_ONLY`),
    package dependencies (dependent→dependency), and cross-repo co-changes
    (undirected, behavioral). Services are then grouped (:mod:`.grouping`),
    reading declared groups from *repo_tags* (repo alias to its tags).
    """
    if diagnostics is None:
        diagnostics = build_diagnostics(contracts, links)

    builder = _GraphBuilder(services_by_repo)

    # 1. Nodes + provider/consumer counts from every contract.
    for c in contracts:
        builder.count_contract(c)

    # 2. Contract edges — the consumer calls the provider (or, for a service
    # link, the provider's repo: no provider file, so its repo-root node).
    for lk in [*links, *(service_links or ())]:
        source = builder.resolve_node(
            lk.consumer_repo,
            gateway_file(
                lk.strategy, lk.provider_file, lk.consumer_file, lk.consumer_service
            ),
            lk.consumer_service,
        )
        target = builder.resolve_node(
            lk.provider_repo, lk.provider_file or None, lk.provider_service
        )
        builder.add_edge(
            source=source,
            target=target,
            kind=edge_kind_for_contract_type(lk.contract_type),
            match_type=lk.match_type,
            confidence=lk.confidence,
            ref=lk.contract_id,
            strategy=lk.strategy,
        )

    # 3. Package-dependency edges — the dependent repo imports the dependency.
    for dep in overlay.package_deps:
        source = builder.resolve_node(dep.source_repo, dep.source_manifest)
        target = builder.resolve_node(dep.target_repo, dep.target_manifest or None)
        reference = ":".join(
            part for part in (dep.kind, dep.target_package, dep.source_manifest) if part
        )
        builder.add_edge(
            source=source,
            target=target,
            kind="package",
            match_type="exact",
            confidence=1.0,
            ref=reference,
            strategy=LinkStrategy.MANIFEST,
        )

    # 4. Co-change edges — behavioral, undirected, lower trust.
    for cc in overlay.co_changes:
        source = builder.resolve_node(cc.source_repo, cc.source_file)
        target = builder.resolve_node(cc.target_repo, cc.target_file)
        builder.add_edge(
            source=source,
            target=target,
            kind="co_change",
            match_type="inferred",
            confidence=cc.strength,
            ref=f"{cc.source_file}~{cc.target_file}",
            strategy=None,
        )

    nodes, edges = builder.finalize(diagnostics)
    assignment, groups = group_services(nodes, edges, repo_tags)
    for node in nodes:
        node.group = assignment.get(node.id)
    return SystemGraph(
        version=version,
        generated_at=generated_at,
        repo_provenance=repo_provenance or {},
        nodes=nodes,
        edges=edges,
        diagnostics=diagnostics,
        groups=groups,
    )


# ---------------------------------------------------------------------------
# Persistence
# ---------------------------------------------------------------------------


def save_system_graph(graph: SystemGraph, workspace_root: Path) -> Path:
    """Write the system graph to ``.repowise-workspace/system_graph.json``."""
    data_dir = ensure_workspace_data_dir(workspace_root)
    out_path = data_dir / SYSTEM_GRAPH_FILENAME
    # Atomic: the MCP enricher reads these artifacts from a separate
    # process and must never observe a half-written file.
    atomic_write_text(out_path, json.dumps(graph.to_dict(), indent=2, ensure_ascii=False))
    return out_path


def load_system_graph(workspace_root: Path) -> SystemGraph | None:
    """Load the system graph, or ``None`` if missing/unparseable."""
    path = workspace_root / WORKSPACE_DATA_DIR / SYSTEM_GRAPH_FILENAME
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        graph = SystemGraph.from_dict(data)
        # Without it nothing says what kind of names these are, so it is no earlier graph.
        graph.version = int(graph.version)
        return graph
    except Exception:
        _log.warning("Failed to load system graph from %s", path, exc_info=True)
        return None


# ---------------------------------------------------------------------------
# Orchestrator
# ---------------------------------------------------------------------------


def _keep_former_names(
    graph: SystemGraph,
    last: SystemGraph | None,
    repos: Collection[str],
    loaded: Mapping[str, RepoServices],
) -> None:
    """Note on each service what *last* called it, for the rules written with that name.

    One of *repos* that is not in *loaded* could not be read, and keeps its services.
    """
    graph.undated = _undated(last.undated if last else {}, repos, loaded)
    if last is None:
        return
    linked = {n.id for n in graph.nodes}
    for was in [*last.known_nodes, *last.gone]:
        if was.id in linked or not was.service_path:
            continue
        # One that was gone is back only when its repo was read and has it.
        there = was.repo in (loaded if was in last.gone else repos)
        now = _unlinked(was, loaded.get(was.repo)) if there else None
        (graph.unlinked if now else graph.gone).append(now or was)
    _name_formers(graph, last)


def _name_formers(graph: SystemGraph, last: SystemGraph) -> None:
    before = {n.id: n for n in [*last.known_nodes, *last.gone]}
    for node in graph.known_nodes:
        if was := before.get(node.id):
            node.former = _former(node, was, last.version)
        elif node.service_path and node.service_path not in _older(graph, node):
            node.former = []  # it never had another name


def _undated(
    dated: Mapping[str, list[str] | None],
    repos: Collection[str],
    loaded: Mapping[str, RepoServices],
) -> dict[str, list[str] | None]:
    """:attr:`SystemGraph.undated` after a build: set when a repo is first read, then kept."""
    out = dict(dated)
    for repo in repos:
        if dated and repo not in dated:
            out[repo] = []  # it joined the workspace later, so all of it is new
        elif out.get(repo) is None:
            out[repo] = [*loaded[repo].paths] if repo in loaded else None
    return out


def _older(graph: SystemGraph, node: SystemNode) -> Collection[str | None]:
    paths = graph.undated.get(node.repo)
    return (node.service_path,) if paths is None else paths


def _former(node: SystemNode, was: SystemNode, version: int) -> list[str] | None:
    """The earlier names of *node*, which a graph of *version* has as *was*."""
    # A graph from before the package names says what each folder was called.
    if was.former is None and was.name == node.name and version >= _PACKAGE_NAMES:
        return None
    return [n for n in dict.fromkeys([*(was.former or ()), was.name]) if n != node.name]


def _unlinked(was: SystemNode, services: RepoServices | None) -> SystemNode | None:
    """*was* as a node with no links, None when its folder is no service any more."""
    name = was.name
    if services is not None:
        if was.service_path not in services.paths:
            return None
        name = services.name_of(was.service_path, was.repo)
    return SystemNode(was.id, was.repo, was.service_path, name)


def _declared_packages(
    graph: SystemGraph,
    last: SystemGraph | None,
    repos: Collection[str],
    loaded: Mapping[str, RepoServices],
    found: Mapping[str, Mapping[tuple[str, str], BuildUnit]],
) -> list[PackageDeclaration]:
    """*found* as rows; one of *repos* that could not be read keeps its *last* ones."""
    nodes = {n.id for n in graph.nodes}

    def shown(service: str) -> str | None:
        return service if service in nodes else None

    rows = []
    for repo, pairs in found.items():
        services = loaded[repo]
        for (source, target), unit in pairs.items():
            ids = [node_id(repo, path or None) for path in (source, target)]
            names = [services.name_of(path or None, repo) for path in (source, target)]
            folders = [_folder(path, services) for path in (source, target)]
            rows.append(
                PackageDeclaration(
                    repo=repo,
                    source=shown(ids[0]),
                    source_service=ids[0],
                    source_package=names[0],
                    source_folder=folders[0],
                    target=shown(ids[1]),
                    target_service=ids[1],
                    target_package=names[1],
                    target_folder=folders[1],
                    manifest=unit.manifest,
                )
            )
    rows += [
        replace(row, source=shown(row.source_service), target=shown(row.target_service))
        for row in (last.declared_packages if last else ())
        if row.repo in repos and row.repo not in found
    ]
    return sorted(rows, key=lambda r: (r.source_service, r.target_service))


def _folder(service_path: str, services: RepoServices) -> str:
    """The folder of a service, which can be named by its manifest."""
    if services.manifests.get(service_path) == service_path:
        return service_path.rpartition("/")[0]
    return service_path


def earlier_service_names(graph: SystemGraph, repo: str) -> dict[str, str]:
    """Each earlier name, lower case, that only one service of *repo* had, to its folder."""
    had: dict[str, set[str]] = defaultdict(set)
    for node in graph.known_nodes:
        if node.repo == repo and node.service_path:
            folder_name = [node.name] if graph.version < _PACKAGE_NAMES else []
            for name in (*(node.former or ()), *folder_name):
                had[name.lower()].add(node.service_path)
    return {name: next(iter(paths)) for name, paths in had.items() if len(paths) == 1}


async def _part_kinds(
    store: ContractStore,
    services_by_repo: dict[str, RepoServices],
    repos: dict[str, Path],
    packages: Mapping[str, Mapping[tuple[str, str], BuildUnit]],
) -> dict[str, str]:
    """The kind of each service that is known to be more than one, by node id."""
    from .part_kinds import own_code_kinds
    from .repo_index import load_starts_by_repo

    try:
        shipped = {repo: {target for _, target in pairs} for repo, pairs in packages.items()}
        starts = await load_starts_by_repo(repos, services_by_repo)
        kinds = own_code_kinds(store, services_by_repo, shipped, starts)
        return {node_id(*service): kind for service, kind in kinds.items()}
    except Exception:  # a kind only says how a part is drawn
        _log.warning("The kinds of the services are not known", exc_info=True)
        return {}


async def run_system_graph_build(
    ws_config: WorkspaceConfig,
    workspace_root: Path,
    store: ContractStore,
    overlay: CrossRepoOverlay,
    services_by_repo: dict[str, RepoServices] | None = None,
) -> SystemGraph:
    """Build and persist the system graph from the latest contracts + overlay.

    Called from ``run_cross_repo_hooks`` after contract extraction and
    cross-repo analysis.

    *services_by_repo* is the map ``run_cross_repo_hooks`` already loaded for
    contract extraction; None loads it from each repo's stored build units.
    """
    repo_paths = _indexed_repo_paths(ws_config, workspace_root)
    if services_by_repo is None:
        services_by_repo = await load_services_by_repo(repo_paths)
    aliases = [r.alias for r in ws_config.repos]
    last = load_system_graph(workspace_root)
    loaded = services_by_repo
    services_by_repo = services_or_last(
        services_by_repo,
        aliases,
        store.contracts,
        services_from_nodes(n.to_dict() for n in last.known_nodes) if last else None,
    )

    diagnostics = build_diagnostics(store.contracts, store.contract_links, store.extraction_stats)
    await mark_missing_routes(diagnostics, store, _indexed_repo_paths(ws_config, workspace_root))
    graph = build_system_graph(
        store.contracts,
        store.contract_links,
        overlay,
        services_by_repo,
        diagnostics,
        generated_at=datetime.now(UTC).isoformat(),
        repo_provenance=store.repo_provenance,
        service_links=store.service_links,
        repo_tags={entry.alias: entry.tags for entry in ws_config.repos},
    )

    packages = await load_package_dependencies_by_repo(repo_paths, loaded)
    kinds = await _part_kinds(store, services_by_repo, repo_paths, packages)
    for node in graph.nodes:
        node.kind = kinds.get(node.id, node.kind)
    _keep_former_names(graph, last, aliases, loaded)
    graph.declared_packages = _declared_packages(graph, last, aliases, loaded, packages)
    out_path = save_system_graph(graph, workspace_root)
    _log.info(
        "System graph built: %d nodes, %d edges, %d unmatched consumers → %s",
        len(graph.nodes),
        len(graph.edges),
        len(diagnostics.unmatched_consumers),
        out_path,
    )
    return graph
