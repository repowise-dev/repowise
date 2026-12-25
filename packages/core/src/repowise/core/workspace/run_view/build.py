"""Make a run view from the stored contracts and the deployed programs. No file is read.

Where each part comes from:

- **Programs**: :func:`..deployed.deployed_units`. A service with contracts that
  no deploy file and no Dockerfile accounts for is listed as able to run.
- **Calls, topics**: the matched contracts. A contract in a library belongs to
  the program that ships the library, and to none when several do.
- **Stores, brokers, outside systems**: the hosts the deploy files configure,
  and the public hosts the code calls.
"""

from __future__ import annotations

import hashlib
import ipaddress
import re
from collections import Counter, defaultdict
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from repowise.core.build_units.services import NO_SERVICES, RepoServices

from ..contracts import Contract, ContractLink, ContractStore, normalize_contract_id
from ..deployed import APP, DeployedUnit, Deployment, deployed_units
from ..extractors.masstransit import names_itself
from ..extractors.socket.dialect import is_event
from ..matching.base_paths import DECLARED_PATH
from ..origins import LinkStrategy, match_type_for
from ..part_kinds import (
    EXTERNAL,
    GATEWAY,
    JOB,
    MIN_ROUTED,
    SERVICE,
    WORKER,
    store_kind,
)
from ..service_names import DeployedWorkload, ServiceNameMap
from ..service_names.base import image_name, known_image_name
from ..service_names.images import BROKER, IMAGE_KINDS, QUEUE, STORE
from ..system_graph import names_whole_services, node_id, provided_id
from .access import services_first

RUN_VIEW_VERSION = 1
#: Evidence rows kept on a node or an edge for each repo: a cap over all repos
#: would tell a reader of one how many rows the others have.
MAX_EVIDENCE = 20

_LEVEL = {"exact": "unmeasured", "candidate": "guess", "manual": "proven"}
_LEVEL_RANK = ("guess", "unmeasured", "proven")
_CALLS = frozenset({"http", "grpc", "socket"})
_WORKER_WORD_RE = re.compile(
    r"(?:^|[^a-z])(?:worker|consumer|scheduler|celery|rq|sidekiq)s?(?:$|[^a-z])"
)
#: Options set to a variable, and those for the workers a web server starts. Not
#: ``sh -c``, whose value is the command.
_NOT_A_WORKER_RE = re.compile(
    r"(?<!\S)(?:(?!-c\b)--?[\w-]+[= ]?[\"']?(?:\$\{[^}]*\}|\$\S+)|(?:-k|--worker-class)[= ]\S+"
    r"|--?(?:[a-z]+-)*workers\b|--worker-\w+)"
)
#: Keys that hold an address the program is reached at, or lets in: not one it calls.
_OWN_ADDRESS_KEY_RE = re.compile(
    r"CORS|ORIGIN|ALLOWED|PUBLIC|ADVERTISED|LISTEN|BIND|SELF|DOMAIN", re.I
)
#: Keys that name a store a job queue uses, for its jobs or for their results.
_JOBS_KEY_RE = re.compile(r"BROKER|QUEUE|CELERY", re.I)
#: Node kinds that are a part kind too.
_PROGRAM_KINDS = frozenset({WORKER, JOB, GATEWAY})
_NAMED_KINDS = {"topic": QUEUE, "outside": EXTERNAL}
_CLUSTER_SUFFIXES = (".local", ".internal", ".svc")
_PRIVATE_SUFFIXES = (".local", ".internal", ".localhost", ".test", ".example", ".invalid", ".svc")
_COMMON_TLDS = frozenset(["ai", "app", "cloud", "co", "com", "dev", "io", "net", "org", "sh"])
_EXAMPLE_HOST_RE = re.compile(r"(?:^|\.)example\.(?:com|org|net)$")
_PUBLIC_HOST_RE = re.compile(r"(?:[a-z0-9_-]+\.)+[a-z]{2,}")


#: ``(repo, file, line, what it says)``.
_Row = tuple[str | None, str, int | None, str]
#: A row, and what it says to a reader who does not see every repo, when not the same.
_Made = _Row | tuple[str | None, str, int | None, str, str | None]


@dataclass
class _Evidence:
    #: The rows of each :data:`_Made`, with the last of its parts.
    rows: dict[_Row, str | None] = field(default_factory=dict)

    def add(
        self, repo: str | None, file: str, line: int | None, says: str, own: str | None = None
    ) -> None:
        self.rows.setdefault((repo, file, line or None, says), own)

    @property
    def root_file(self) -> bool:
        """Whether a file at the workspace root, above its repos, says any of it."""
        return any(repo is None for repo, *_ in self.rows)

    def to_dict(self) -> dict[str, Any]:
        shown = []
        kept: Counter[str | None] = Counter()
        for row in self.rows:
            if kept[row[0]] < MAX_EVIDENCE:
                kept[row[0]] += 1
                shown.append(row)
        more = Counter(row[0] for row in self.rows) - kept
        keys = ("repo", "file", "line", "says")
        return {
            "evidence": [
                # The key is on every row: one without it was stored before there was one.
                {**dict(zip(keys, row, strict=True)), "says_own": self.rows[row]}
                for row in shown
            ],
            "evidence_total": len(self.rows),
            "root_file": self.root_file,
            # A root file's rows are only for a reader of all, who has the total.
            **(
                {"evidence_more": hidden}
                if (hidden := {r: n for r, n in more.items() if r})
                else {}
            ),
        }


@dataclass
class _Node:
    id: str
    kind: str
    name: str
    basis: str
    #: One of :data:`..part_kinds.PART_KINDS`, set once every link is known.
    part_kind: str = SERVICE
    repo: str | None = None
    repos: set[str] = field(default_factory=set)
    service_id: str | None = None
    path: str | None = None
    detail: dict[str, Any] = field(default_factory=dict)
    libraries: tuple[str, ...] = ()
    provides: dict[str, int] = field(default_factory=dict)
    evidence: _Evidence = field(default_factory=_Evidence)
    #: Keys only some nodes have.
    marks: dict[str, Any] = field(default_factory=dict)
    #: The repos that write or declare a topic's name themselves.
    named_by: set[str] = field(default_factory=set)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "part_kind": self.part_kind,
            "name": self.name,
            "repo": self.repo,
            "repos": sorted(self.repos),
            "service_id": self.service_id,
            "path": self.path,
            "basis": self.basis,
            "detail": {k: v for k, v in self.detail.items() if v},
            "libraries": list(self.libraries),
            "provides": self.provides,
            **self.evidence.to_dict(),
            **self.marks,
        }


@dataclass
class _Edge:
    source: str
    target: str
    kind: str
    protocol: str | None
    basis: str
    level: str | None = None
    contracts: set[str] = field(default_factory=set)
    evidence: _Evidence = field(default_factory=_Evidence)

    def add_contract(self, contract_id: str, level: str, made: _Made) -> None:
        """Count a contract behind the edge, which is as sure as the best of them."""
        self.contracts.add(contract_id)
        self.evidence.add(*made)
        if self.level is None or _LEVEL_RANK.index(level) > _LEVEL_RANK.index(self.level):
            self.level = level


@dataclass(frozen=True)
class _Program:
    """The program a contract is given to; not *sure* when another could be the one."""

    node: _Node
    sure: bool = True


def build_run_view(
    store: ContractStore,
    services_by_repo: Mapping[str, RepoServices],
    libraries_by_repo: Mapping[str, Mapping[str, tuple[str, ...]]],
    repos: Iterable[str],
    kinds: Mapping[tuple[str, str | None], str] | None = None,
) -> dict[str, Any]:
    """The run view of *repos*, from what *store* holds and each service of a repo ships.

    *kinds* says what a service's code is (:func:`..part_kinds.code_kinds`).
    """
    names = ServiceNameMap.from_dict(store.service_names)
    builder = _Builder(
        names,
        deployed_units(names, services_by_repo),
        services_by_repo,
        libraries_by_repo,
        kinds or {},
    )
    builder.add_programs()
    builder.add_configured_hosts()
    builder.add_contracts(store)
    return builder.view(sorted(repos), store.generated_at)


def _id(kind: str, *parts: str | None) -> str:
    # Opaque: a store's id may be made from a repo its reader cannot see.
    return f"{kind}:{hashlib.sha256(repr(parts).encode()).hexdigest()[:12]}"


def _own_path(workload: DeployedWorkload) -> str:
    """The deploy file relative to its repo (the stored path starts with the repo's alias)."""
    prefix = f"{workload.repo}/"
    return workload.file[len(prefix) :] if workload.repo else workload.file


def is_public_host(host: str) -> bool:
    """Whether *host* names a system on the internet, not a machine of the deployment."""
    if not _PUBLIC_HOST_RE.fullmatch(host) or host.endswith(_PRIVATE_SUFFIXES):
        return False
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return not _EXAMPLE_HOST_RE.search(host) and ".svc." not in host
    return False


class _Builder:
    def __init__(
        self,
        names: ServiceNameMap,
        deployment: Deployment,
        services: Mapping[str, RepoServices],
        libraries: Mapping[str, Mapping[str, tuple[str, ...]]],
        kinds: Mapping[tuple[str, str | None], str],
    ) -> None:
        self._code_kinds = {node_id(*service): kind for service, kind in kinds.items()}
        #: The stores a job queue is told to use, and the repos that say so.
        self._job_stores: dict[str, set[str]] = defaultdict(set)
        self._names = names
        self._deployment = deployment
        self._services = services
        self._shipped = libraries
        self._programs = Counter((u.repo, u.service) for u in deployment.units if not u.once)
        self.nodes: dict[str, _Node] = {}
        self.edges: dict[tuple[str, str, str, str], _Edge] = {}
        self._units: dict[str, list[tuple[DeployedUnit, _Node]]] = defaultdict(list)
        #: ``(file, workload name)`` to its node, None for one that is not drawn.
        self._by_workload: dict[tuple[str, str], _Node | None] = {}
        #: The first contract of each service, one it serves or reads if there is any.
        self._first_contract: dict[tuple[str, str | None], Contract] = {}
        #: The ids of the socket messages. Any other socket contract is an endpoint.
        self._messages: set[str] = set()
        #: The repos with a base path that a file outside them gives, such as a config server's.
        self._given_a_base = {
            b.repo for b in names.base_paths if not b.file.startswith(f"{b.repo}/")
        }
        #: What each service provides by contract type, by its system-graph id.
        self._provided: dict[str, dict[str, dict[str, bool]]] = defaultdict(
            lambda: defaultdict(dict)
        )
        self._written: set[str] = set()
        self._read: set[str] = set()

    # -- programs ---------------------------------------------------------

    def add_programs(self) -> None:
        for unit in self._deployment.units:
            if unit.kind == APP and not unit.once:
                self._add_unit(unit)
            elif unit.kind in (STORE, BROKER):
                product = next((image_name(i.base) for i in unit.images), unit.name)
                self._add_stores(unit.workloads, unit.kind, product, unit)
            else:
                self._not_drawn(unit.workloads)
        for image in self._deployment.outside:
            if image.kind in (STORE, BROKER):
                self._add_stores(image.workloads, image.kind, image.name)
            else:
                self._not_drawn(image.workloads)
        for workload in self._deployment.not_placed:
            name = image_name(workload.image) or workload.name
            node = self._node(
                _Node(_id("unplaced", workload.repo, name), "unplaced", name, "deploy_file")
            )
            node.detail.setdefault("image", workload.image)
            self._started_by(node, workload)
            self._by_workload[(workload.file, workload.name)] = None

    def _add_unit(self, unit: DeployedUnit) -> None:
        workloads = unit.workloads
        command = next((w.command for w in workloads if w.command), "")
        schedule = next((w.schedule for w in workloads if w.schedule), "")
        started = command or next((i.command for i in unit.images if i.command), "")
        kind = "app"
        if schedule:
            kind = "job"
        elif not _listens(unit) and _WORKER_WORD_RE.search(
            _NOT_A_WORKER_RE.sub("", f"{unit.name} {started}".lower())
        ):
            kind = "worker"
        service = unit.service
        # The one program of a service goes by the service's name; what the deploy
        # file calls it is in the evidence.
        only = self._programs[(unit.repo, service)] == 1 and unit.folder == (service or "")
        node = _Node(
            _id("run", unit.repo, unit.folder, unit.name),
            kind,
            self._service_name(unit.repo, service) if only else unit.name,
            "deploy_file" if workloads else "runnable_code",
            repo=unit.repo,
            service_id=node_id(unit.repo, service),
            path=unit.folder,
            detail={"command": started, "schedule": schedule},
            libraries=self._libraries(unit.repo, service),
        )
        self._node(node)
        self._units[unit.repo].append((unit, node))
        for workload in workloads:
            self._started_by(node, workload)
            self._by_workload[(workload.file, workload.name)] = node
        self._built_from(node, unit)

    def _built_from(self, node: _Node, unit: DeployedUnit) -> None:
        """Say which repos and Dockerfiles *node* was read from beside its deploy files."""
        node.repos.add(unit.repo)
        for image in unit.images:
            node.repos.add(image.repo)
            says = f"starts {image.command}" if image.command else f"builds on {image.base}"
            node.evidence.add(image.repo, image.file, None, says)

    def _add_stores(
        self,
        workloads: Collection[DeployedWorkload],
        kind: str,
        product: str,
        unit: DeployedUnit | None = None,
    ) -> None:
        for workload in workloads:
            if workload.once:  # a job that fills the store, with the store's image
                self._not_drawn([workload])
                continue
            self._add_store_read(workload, workloads, kind, product, unit)

    def _add_store_read(
        self,
        workload: DeployedWorkload,
        workloads: Collection[DeployedWorkload],
        kind: str,
        product: str,
        unit: DeployedUnit | None,
    ) -> None:
        """Add the store *workload* starts, with no repo that its product is not known from."""
        lent = self._lent(workload, workloads, product)
        if unit is not None and unit.repo != workload.repo:
            own = _own_entries(workload, workloads)
            image = next(filter(None, map(_store_image, [lent] if lent else own)), "")
            if image:
                kind, product = IMAGE_KINDS[image], image
            named = workload.name == product and not own
            if image or named or self._runs(workload, product):  # the Dockerfile says no more
                unit = None
        node = self._add_store(workload, kind, product)
        if lent is not None:
            self._started_by(node, lent)
        if unit is not None:
            self._built_from(node, unit)

    def _lent(
        self, workload: DeployedWorkload, workloads: Collection[DeployedWorkload], product: str
    ) -> DeployedWorkload | None:
        """The entry of another repo that says what *workload* runs, None when its own does."""
        if (
            workload.name == product
            or _own_entries(workload, workloads)
            or self._runs(workload, product)
        ):
            return None
        said = (w for w in workloads if w.name == workload.name and _says_image(w))
        # One is enough: a store's image, else what leads to the Dockerfile that says it.
        return min(said, key=lambda w: (not _store_image(w), w.repo is None, w.file), default=None)

    def _runs(self, workload: DeployedWorkload, product: str) -> bool:
        """Whether any deploy file of the repo of *workload* runs *product* by that name."""
        return any(
            (w.repo, w.name) == (workload.repo, workload.name) and _store_image(w) == product
            for w in self._names.workloads
        )

    def _add_store(self, workload: DeployedWorkload, kind: str, product: str) -> _Node:
        key = "product" if kind == STORE else "broker"
        node = self._node(
            _Node(
                _id("store", workload.repo, workload.name, product),
                "store",
                workload.name,
                "deploy_file",
                detail={key: product},
            )
        )
        self._started_by(node, workload)
        self._by_workload[(workload.file, workload.name)] = node
        return node

    def _not_drawn(self, workloads: Iterable[DeployedWorkload]) -> None:
        for workload in workloads:
            self._by_workload[(workload.file, workload.name)] = None

    def _started_by(self, node: _Node, workload: DeployedWorkload) -> None:
        if workload.repo:
            node.repos.add(workload.repo)
        what = f"{workload.name} runs {workload.image}" if workload.image else workload.name
        if workload.folder is not None:
            what = f"{workload.name} builds {workload.folder or 'the repository'}"
        node.evidence.add(workload.repo, _own_path(workload), None, what)

    def _service_name(self, repo: str, service: str | None) -> str:
        return self._services.get(repo, NO_SERVICES).name_of(service, repo)

    def _libraries(self, repo: str, service: str | None) -> tuple[str, ...]:
        shipped = self._shipped.get(repo, {}).get(service or "", ())
        return tuple(node_id(repo, path) for path in shipped)

    # -- configuration ----------------------------------------------------

    def add_configured_hosts(self) -> None:
        for unit, node in [pair for pairs in self._units.values() for pair in pairs]:
            for workload in unit.workloads:
                for key, host in workload.hosts:
                    if not _OWN_ADDRESS_KEY_RE.search(key):
                        self._configured(node, workload, key, host.lower())
        for route in self._names.routes:
            self._gateway_route(route)
        self._mark_gateways()

    def _configured(self, node: _Node, workload: DeployedWorkload, key: str, host: str) -> None:
        target = self._host_node(workload, host)
        if target is None or target is node:
            return
        made = (workload.repo, _own_path(workload), None, f"{workload.name} sets {key} to {host}")
        if target.kind == "store" and _JOBS_KEY_RE.search(key):
            self._job_stores[target.id].add(workload.repo)
        if target.basis == "config":
            if workload.repo:
                target.repos.add(workload.repo)
            target.evidence.add(*made)
        kind = "uses" if target.kind == "store" else "calls"
        self._edge(node, target, kind, None, "config").evidence.add(*made)

    def _host_node(self, workload: DeployedWorkload, host: str) -> _Node | None:
        name, _, domain = host.partition(".")
        # ``orders``, ``orders.svc.cluster.local`` and ``orders.<namespace>`` name a
        # workload. ``api.openai.com`` does not, whatever else is called ``api``.
        inside = not domain or host.endswith(_CLUSTER_SUFFIXES) or ".svc." in host
        if inside or ("." not in domain and domain not in _COMMON_TLDS):
            found = self._workload_named(workload, name)
            if found is not None:
                return found[0]
            if not inside:  # ``postgres.prod``: a namespace, as likely as a domain
                return None
        if is_public_host(host):
            return self._outside(host)
        if not domain and (kind := IMAGE_KINDS.get(host)) in (STORE, BROKER):
            key = "product" if kind == STORE else "broker"
            node = _Node(_id("store", workload.repo, host, host), "store", host, "config")
            node.detail[key] = host
            return self._node(node)
        return None

    def _workload_named(self, near: DeployedWorkload, name: str) -> tuple[_Node | None] | None:
        """The one node *name* starts: in the same file, else the same repo, else anywhere."""
        if (near.file, name) in self._by_workload:
            return (self._by_workload[(near.file, name)],)
        prefix = f"{near.repo}/" if near.repo else ""
        for scope in (prefix, "") if prefix else ("",):
            found = {
                node.id if node else None: node
                for (file, workload), node in self._by_workload.items()
                if workload == name and file.startswith(scope)
            }
            if found:
                return (next(iter(found.values())),) if len(found) == 1 else (None,)
        return None

    def _gateway_route(self, route: Any) -> None:
        own = route.file.startswith(f"{route.gateway}/")
        file = route.file[len(route.gateway) + 1 :] if own else route.file
        gateways = [n for _, n in _around(self._units.get(route.gateway, []), file)] if own else []
        units = self._units.get(route.repo or route.gateway, ())
        targets = [
            node
            for unit, node in units
            if route.name in {unit.name, *(w.name for w in unit.workloads)}
        ]
        if not targets and route.service:  # named by a port or a folder, not by a program
            targets = [node for unit, node in units if unit.service == route.service]
        if len(gateways) != 1 or len(targets) != 1 or gateways[0] is targets[0]:
            return
        edge = self._edge(gateways[0], targets[0], "routes", "http", "config")
        edge.evidence.add(route.gateway, file, None, f"sends {route.prefix or '/'} to {route.name}")

    def _mark_gateways(self) -> None:
        routed = Counter(e.source for e in self.edges.values() if e.kind == "routes")
        for source, targets in routed.items():
            if targets >= MIN_ROUTED:
                self.nodes[source].kind = "gateway"

    # -- contracts --------------------------------------------------------

    def add_contracts(self, store: ContractStore) -> None:
        ends = {(c.repo, c.file_path, c.contract_id, c.role): c for c in store.contracts}
        spoken = [c for c in store.contracts if c.contract_type in {*_CALLS, "topic"}]
        for contract in sorted(spoken, key=lambda c: not _runs(c)):
            self._first_contract.setdefault((contract.repo, contract.service), contract)
            if _is_message(contract):
                self._messages.add(normalize_contract_id(contract.contract_id))
        self._collect_provided(store)
        for link in store.contract_links:
            if link.contract_type in _CALLS:
                self._call(link, ends)
        for link in store.service_links:
            if link.strategy == LinkStrategy.HOST_ONLY:
                self._call(link, ends)
        self._topics(store)
        for contract in store.contracts:
            host = str(contract.meta.get("host") or "").lower()
            calls_out = contract.role == "consumer" and contract.meta.get("external")
            if calls_out and is_public_host(host):
                self._outside_call(contract, host)

    def _collect_provided(self, store: ContractStore) -> None:
        for contract in store.contracts:
            if contract.role == "provider" and (provided := provided_id(contract)):
                service = node_id(contract.repo, contract.service)
                ids = self._provided[service][contract.contract_type]
                ids[provided] = ids.get(provided, False) or names_itself(contract)

    def _set_part_kinds(self, programs: Counter[str]) -> None:
        for node in self.nodes.values():
            alone = node.service_id is not None and programs[node.service_id] == 1
            code = self._code_kinds.get(node.service_id or "", SERVICE) if alone else SERVICE
            if node.kind in _PROGRAM_KINDS:
                # A web app forwards paths too, so the code has to say gateway as well.
                node.part_kind = code if node.kind == GATEWAY else node.kind
            elif node.kind == "store":
                product = node.detail.get("product") or node.detail["broker"]
                told = self._job_stores.get(node.id, set())
                node.part_kind = store_kind(product, carries_jobs=bool(told))
                # For a reader who may not see every repo: the store's own ones alone.
                own = store_kind(product, carries_jobs=bool(told & node.repos))
                if own != node.part_kind:
                    node.marks["part_kind_own"] = own
            elif node.kind in _NAMED_KINDS:
                node.part_kind = _NAMED_KINDS[node.kind]
            else:
                node.part_kind = code

    def _set_provides(self, programs: Counter[str]) -> None:
        """Count on each program what its service provides, once all programs are known."""
        for node in self.nodes.values():
            # Which of several programs on one service provides it is not known.
            if node.service_id and programs[node.service_id] == 1:
                by_type = self._provided.get(node.service_id, {})
                node.provides = {kind: len(ids) for kind, ids in sorted(by_type.items())}
                own = {kind: n for kind, ids in sorted(by_type.items()) if (n := sum(ids.values()))}
                if own != node.provides:
                    node.marks["provides_own"] = own

    def _call(self, link: ContractLink, ends: Mapping[tuple[str, str, str, str], Contract]) -> None:
        contract_id, consumer_file = link.contract_id, link.consumer_file
        caller = self._program(link.consumer_repo, link.consumer_service, consumer_file, "calls")
        server = self._program(
            link.provider_repo, link.provider_service, link.provider_file, "serves"
        )
        if caller is None or server is None or caller.node is server.node:
            return
        consumer_id = link.consumer_contract_id or contract_id
        end = ends.get((link.consumer_repo, consumer_file, consumer_id, "consumer"))
        served = ends.get((link.provider_repo, link.provider_file, contract_id, "provider"))
        spoken = _spoken(contract_id)
        # A message goes from its provider, whichever end opened the socket. The system graph
        # says who depends on whom, so there the receiver stays the source.
        message = normalize_contract_id(contract_id) in self._messages
        uses, provides = ("receives", "sends") if message else ("calls", "serves")
        used_own, given_own = self._call_says_own(end, served)
        read = (link.consumer_repo, consumer_file, end.line if end else None)
        used = (*read, f"{uses} {spoken}", used_own)
        line = served.line if served else None
        given = (link.provider_repo, link.provider_file, line, f"{provides} {spoken}", given_own)
        source, target = (server.node, caller.node) if message else (caller.node, server.node)
        made, other = (given, used) if message else (used, given)
        level = _LEVEL[match_type_for(link.strategy) if link.strategy else link.match_type]
        edge = self._edge(source, target, "calls", link.contract_type, "contract")
        edge.add_contract(contract_id, level if caller.sure and server.sure else "guess", made)
        # A link made from the host alone, or by hand, names no code at the other end.
        if other[1]:
            edge.evidence.add(*other)

    def _call_says_own(
        self, end: Contract | None, served: Contract | None
    ) -> tuple[str | None, str | None]:
        """The rows of a call's two ends for a reader who may not see where its path came from."""
        if served is None:
            # Placed by its host alone: no code at the other end writes the path.
            return (self._says_own(end) if end else None), None
        given = self._says_own(served)
        if given is None:
            return None, None
        used = self._says_own(end) or _says(end) if end else f"calls {given.partition(' ')[2]}"
        return used, given

    def _outside_call(self, contract: Contract, host: str) -> None:
        caller = self._program(
            contract.repo, contract.service, contract.file_path, "calls", create=False
        )
        if caller is None:
            return
        says = f"calls {host}{contract.meta.get('path', '')}"
        made = (contract.repo, contract.file_path, contract.line, says)
        target = self._outside(host)
        target.repos.add(contract.repo)
        target.evidence.add(*made)
        edge = self._edge(caller.node, target, "calls", contract.contract_type, "contract")
        edge.add_contract(contract.contract_id, "unmeasured" if caller.sure else "guess", made)

    def _topics(self, store: ContractStore) -> None:
        # A queue or a pattern is delivered what the topic it is bound to gets.
        bound: dict[tuple[str, str, str], set[str]] = defaultdict(set)
        for link in store.contract_links:
            if link.contract_type == "topic" and link.consumer_contract_id:
                key = (link.consumer_repo, link.consumer_file, link.consumer_contract_id)
                bound[key].add(link.contract_id)
        rows = [c for c in store.contracts if c.contract_type == "topic"]
        titles = {c.contract_id: str(c.meta.get("topic") or "") for c in rows}
        for contract in rows:
            if contract.role == "provider":
                self._topic_end(contract, contract.contract_id, titles, sends=True)
                continue
            key = (contract.repo, contract.file_path, contract.contract_id)
            for topic in sorted(bound.get(key, ())) or [contract.contract_id]:
                self._topic_end(contract, topic, titles, sends=False)

    def _topic_end(
        self, contract: Contract, topic_contract: str, titles: Mapping[str, str], *, sends: bool
    ) -> None:
        name = titles.get(topic_contract) or _spoken(topic_contract)
        own_name = titles.get(contract.contract_id) or _spoken(contract.contract_id)
        detail = {"broker": contract.meta.get("broker"), "topic_kind": contract.meta.get("kind")}
        own_id = _id("topic", normalize_contract_id(contract.contract_id))
        topic_id = _id("topic", normalize_contract_id(topic_contract))
        topic = self._node(_Node(topic_id, "topic", name, "contract", detail=detail))
        says = f"{'sends to' if sends else 'reads'} {own_name}"
        made = (contract.repo, contract.file_path, contract.line, says)
        if own_id == topic_id:
            # The reader of a queue or a pattern does not write the topic's name.
            topic.repos.add(contract.repo)
            topic.evidence.add(*made)
            if names_itself(contract):
                topic.named_by.add(contract.repo)
        (self._written if sends else self._read).add(topic_id)
        program = self._program(
            contract.repo, contract.service, contract.file_path, "calls" if sends else "reads"
        )
        if program is None:
            return
        ends = (program.node, topic, "publishes") if sends else (topic, program.node, "delivers")
        level = "unmeasured" if program.sure else "guess"
        # The topic it is joined to is only shown to a reader who may see its name.
        own = None if own_id == topic_id else self._says_own(contract)
        self._edge(*ends, "topic", "contract").add_contract(topic_contract, level, (*made, own))

    def _program(
        self, repo: str, service: str | None, file: str, does: str, *, create: bool = True
    ) -> _Program | None:
        """The program that runs the code of *file* in *service*, which *does* what a contract says.

        None when programs of several folders ship the code, or none is known to:
        nothing says which of them it is.
        """
        units = self._units.get(repo, [])
        if own := [(u, n) for u, n in units if u.service == service]:
            return _own_program(own, service, file, does)
        if service is None:
            if units:
                return None
        else:
            library = node_id(repo, service)
            if shipping := [(u, n) for u, n in units if library in n.libraries]:
                one_folder = len({u.folder for u, _ in shipping}) == 1
                return _likeliest(shipping, does) if one_folder else None
            if around := _around(units, f"{service}/_"):
                # Inside the folder an image is built from, and no manifest says it is used.
                return _Program(_likeliest(around, does).node, sure=False)
        node = self._undeployed(repo, service, does, create)
        return _Program(node) if node else None

    def _undeployed(self, repo: str, service: str | None, does: str, create: bool) -> _Node | None:
        """A service nothing deploys: able to run when it serves or reads, else a client.

        Read from its own contracts and not from the link that led here, whose
        other end can be in a repo the reader may not see.
        """
        key = _id("run", repo, service, None)
        contract = self._first_contract.get((repo, service))
        if not create or key in self.nodes or contract is None:
            return self.nodes.get(key)
        runs = _runs(contract)
        if does != "calls" and not runs:
            return None
        node = self._node(
            _Node(
                key,
                "app" if runs else "client",
                self._service_name(repo, service),
                "runnable_code" if runs else "contract",
                repo=repo,
                repos={repo},
                service_id=node_id(repo, service),
                path=service or "",
                libraries=self._libraries(repo, service),
            )
        )
        own = self._says_own(contract)
        node.evidence.add(repo, contract.file_path, contract.line, _says(contract), own)
        return node

    def _says_own(self, contract: Contract) -> str | None:
        """What *contract* says without another repo's help; None when its id needs none.

        A message type can be known from the repo that declares it, and the base
        path of a call from the service it reaches.
        """
        if not names_itself(contract):
            return "sends a message" if contract.role == "provider" else "reads messages"
        path = contract.meta.get(DECLARED_PATH)
        if path and (contract.role == "consumer" or contract.repo in self._given_a_base):
            return f"{_verb(contract)} {contract.meta['method']} {path}"
        return None

    # -- rows -------------------------------------------------------------

    def _outside(self, host: str) -> _Node:
        return self._node(
            _Node(_id("outside", host), "outside", host, "config", detail={"host": host})
        )

    def _node(self, node: _Node) -> _Node:
        return self.nodes.setdefault(node.id, node)

    def _edge(
        self, source: _Node, target: _Node, kind: str, protocol: str | None, basis: str
    ) -> _Edge:
        ends = (source.id, target.id, kind)
        if basis == "contract":
            # The code says more than the configuration that agrees with it.
            self.edges.pop((*ends, ""), None)
        key = (*ends, protocol or "")
        return self.edges.setdefault(key, _Edge(*ends, protocol, basis))

    def view(self, repos: list[str], generated_at: str) -> dict[str, Any]:
        used = {end for edge in self.edges.values() for end in (edge.source, edge.target)}
        for node in self.nodes.values():
            if node.kind == "topic":
                node.marks = {
                    "named_by": sorted(node.named_by),
                    **({} if node.id in self._read else {"unread": True}),
                    **({} if node.id in self._written else {"unwritten": True}),
                }
        programs = Counter(n.service_id for n in self.nodes.values() if n.service_id)
        self._set_provides(programs)
        self._set_part_kinds(programs)
        nodes = [
            n.to_dict()
            for n in sorted(self.nodes.values(), key=lambda n: (n.kind, n.repo or "", n.name, n.id))
            # A topic whose programs are not known goes, like one no file names.
            if n.evidence.rows and (n.kind not in ("client", "topic") or n.id in used)
        ]
        shown = {n["id"] for n in nodes}
        edges = [
            self._edge_row(e)
            for _, e in sorted(self.edges.items())
            if e.source in shown and e.target in shown
        ]
        return {
            "version": RUN_VIEW_VERSION,
            "generated_at": generated_at,
            "repos": repos,
            "services_first": services_first(nodes, edges),
            "nodes": nodes,
            "edges": edges,
            "notes": self._notes(repos),
        }

    def _edge_row(self, edge: _Edge) -> dict[str, Any]:
        ends = (self.nodes[edge.source], self.nodes[edge.target])
        repos = {n.repo for n in ends if n.repo} | {row[0] for row in edge.evidence.rows if row[0]}
        return {
            "id": _id("edge", edge.source, edge.target, edge.kind, edge.protocol),
            "source": edge.source,
            "target": edge.target,
            "kind": edge.kind,
            "protocol": edge.protocol,
            "basis": edge.basis,
            "count": len(edge.contracts),
            "whole_services": names_whole_services(edge.contracts),
            "level": edge.level,
            "repos": sorted(repos),
            **edge.evidence.to_dict(),
        }

    def _notes(self, repos: Iterable[str]) -> list[dict[str, str | None]]:
        """What the view leaves out. Without a repo, it is about files of any of them."""
        shown = {n.repo for n in self.nodes.values() if n.repo}
        deployed = {n.repo for n in self.nodes.values() if n.basis == "deploy_file"}
        notes: list[dict[str, str | None]] = [
            {"repo": r, "code": "no_deploy_files", "text": f"No deploy file found in {r}"}
            for r in sorted(shown - deployed)
        ]
        named = {repo for n in self.nodes.values() for repo in n.repos}
        notes += [
            {"repo": r, "code": "nothing_found", "text": f"Nothing that runs was found in {r}"}
            for r in sorted(set(repos) - named)
        ]
        notes += [
            {
                "repo": repo,
                "code": "libraries_not_read",
                "text": f"What the services of {repo} ship could not be read,"
                " so calls in its shared code may be missing",
            }
            for repo in sorted(self._services)
            if self._services[repo].paths and repo not in self._shipped
        ]
        if unread := len(self._names.unread):
            files = (
                "1 deploy or settings file" if unread == 1 else f"{unread} deploy or settings files"
            )
            text = f"{files} could not be read"
            notes.append({"repo": None, "code": "unread_files", "text": text})
        left_out = (
            ("unread_images", self._deployment.unread, "no image name in the file"),
            ("unmatched", len(self._deployment.unmatched), "several programs run the same code"),
        )
        for code, count, why in left_out:
            if count:
                entries = (
                    "1 entry in the deploy files is"
                    if count == 1
                    else f"{count} entries in the deploy files are"
                )
                # It may be a second entry of a program that is listed.
                text = f"{entries} not matched to a program ({why})."
                notes.append({"repo": None, "code": code, "text": text})
        return notes


def _around(units: list[tuple[DeployedUnit, _Node]], file: str) -> list[tuple[DeployedUnit, _Node]]:
    """Those of *units* on the innermost folder that holds *file*."""
    holding = [(u, n) for u, n in units if not u.folder or file.startswith(f"{u.folder}/")]
    innermost = max((u.folder for u, _ in holding), key=len, default="")
    return [(u, n) for u, n in holding if u.folder == innermost]


def _says_image(workload: DeployedWorkload) -> bool:
    """Whether its own deploy file says what it runs: not for ``image: ${DB_IMAGE}``."""
    return workload.folder is not None or bool(known_image_name(workload.image))


def _own_entries(
    workload: DeployedWorkload, workloads: Iterable[DeployedWorkload]
) -> list[DeployedWorkload]:
    """Those of *workloads* that say the image of *workload* in its own repo."""
    own = (workload.repo, workload.name)
    return [w for w in workloads if (w.repo, w.name) == own and _says_image(w)]


def _store_image(workload: DeployedWorkload) -> str:
    """The known store or broker its deploy file runs as it is, else ``""``."""
    image = known_image_name(workload.image) if workload.folder is None else ""
    return image if IMAGE_KINDS.get(image) in (STORE, BROKER) else ""


def _listens(unit: DeployedUnit) -> bool:
    """Whether it has a port. Programs of one image share what the image exposes."""
    return any(w.ports for w in unit.workloads) if unit.workloads else bool(unit.ports)


def _own_program(
    own: list[tuple[DeployedUnit, _Node]], service: str | None, file: str, does: str
) -> _Program | None:
    """The one of a service's *own* programs that runs *file*."""
    if nearest := _around(own, file or f"{service or ''}/_"):
        return _likeliest(nearest, does)
    if service is None or len({u.folder for u, _ in own}) > 1:
        return None
    # The service's one deployed folder, and the file is beside it.
    return _Program(_likeliest(own, does).node, sure=False)


def _likeliest(group: list[tuple[DeployedUnit, _Node]], does: str) -> _Program:
    """Which program of one folder does it: a worker reads topics, the one with a port the rest.

    Sure when there is no other, or when it serves and only one has a port.
    """
    listening = [node for unit, node in group if _listens(unit)]
    workers = [node for _, node in group if node.kind == "worker"]
    first = (workers if does == "reads" else listening) or [group[0][1]]
    return _Program(first[0], len(group) == 1 or (does == "serves" and len(listening) == 1))


def _runs(contract: Contract) -> bool:
    """Whether code with *contract* has to be running: it serves calls or reads a topic."""
    return contract.role == ("consumer" if contract.contract_type == "topic" else "provider")


def _is_message(contract: Contract) -> bool:
    return contract.contract_type == "socket" and is_event(contract.meta)


def _verb(contract: Contract) -> str:
    provides = contract.role == "provider"
    if contract.contract_type == "topic":
        return "sends to" if provides else "reads"
    if _is_message(contract):
        return "sends" if provides else "receives"
    return "serves" if provides else "calls"


def _says(contract: Contract) -> str:
    return f"{_verb(contract)} {_spoken(contract.contract_id)}"


def _spoken(contract_id: str) -> str:
    """``http::GET::/orders`` as ``GET /orders``, a whole gRPC service by its name."""
    spoken = " ".join(part for part in contract_id.split("::")[1:] if part != "*") or contract_id
    return spoken.removesuffix("/*") if contract_id.startswith("grpc::") else spoken


__all__ = ["MAX_EVIDENCE", "RUN_VIEW_VERSION", "build_run_view", "is_public_host"]
