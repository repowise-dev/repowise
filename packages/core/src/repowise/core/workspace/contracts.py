"""Contract extraction: HTTP routes, gRPC services, sockets, message topics, database tables.

Write path: runs during ``repowise update --workspace``.
Results read by ``CrossRepoEnricher`` in the MCP server (read path).

Contracts are persisted as ``.repowise-workspace/contracts.json`` — separate
from ``cross_repo_edges.json`` so extraction and cross-repo edges fail independently.
Provider-to-consumer matching lives in :mod:`.matching`.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from repowise.core.build_units.services import NO_SERVICES, RepoServices
from repowise.core.code_origin import NON_SERVING_ORIGINS
from repowise.core.fsutils import atomic_write_text
from repowise.core.workspace.config import (
    CONTRACTS_FILENAME,
    WORKSPACE_DATA_DIR,
    WorkspaceConfig,
    ensure_workspace_data_dir,
)
from repowise.core.workspace.contract_places import bind_places, place_lines, place_symbols
from repowise.core.workspace.contract_schema import ContractSchema
from repowise.core.workspace.origins import (
    EXTRACTION_LAYER_KEY,
    LAYER_REGEX,
    LinkStrategy,
    legacy_strategy,
)
from repowise.core.workspace.route_handlers import RouteHandlers
from repowise.core.workspace.signature_schema import attach_signature_schemas

if TYPE_CHECKING:
    from collections.abc import Callable, Collection

    from repowise.core.workspace.code_api import CodeSurface
    from repowise.core.workspace.extractors.base import SourceFile
    from repowise.core.workspace.extractors.http.file_reads import CallReads, RouteReads
    from repowise.core.workspace.extractors.masstransit import MessageTypeIndex
    from repowise.core.workspace.matching.common import MatchState
    from repowise.core.workspace.network_probe import ProbeHits
    from repowise.core.workspace.repo_index import IndexedSymbol, RepoIndex, WorkspaceIndex
    from repowise.core.workspace.service_names import ServiceNameMap

_log = logging.getLogger("repowise.workspace.contracts")

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

#: ``repo_provenance`` key: "1" when the rows were read with wiki.db open.
INDEXED_KEY = "indexed"
#: ``repo_provenance`` key: which services the rows' files were placed in.
SERVICES_FP_KEY = "services_fp"
#: ``repo_provenance`` key: "1" when the rows replace those of another format and
#: the working tree held changes HEAD does not show.
EDITED_KEY = "edited"

#: Artifact schema version. Bumped to 2 when contracts gained ``symbol_id``,
#: to 3 when providers gained a signature-derived ``schema``, to 4 when a
#: package surface became a ``code`` contract, and to 5 when ASP.NET minimal
#: APIs gained ``MapGroup`` prefixes and a handler-bound ``symbol_id``, and to 6
#: when a multi-line axum route became readable and go/axum providers gained a
#: handler-bound ``symbol_id``, and to 7 when HTTP consumers gained Go, Ruby,
#: Java, Kotlin and PHP client calls resolved from URL expressions.
#: A store written under an older version is readable but not reusable: its
#: rows carry no identity, and nothing short of re-extraction can give them one.
# Version 8 adds bounded OpenAPI 3.x schemas and their extraction diagnostics.
# Version 9 gives topic contracts a kind and routing key, and adds RabbitMQ
# queue bindings.
# Version 10 serves Laravel routes under their group and route-file prefixes
# with resources expanded, and adds Laravel migration, model-convention and
# query-builder table contracts.
# Version 11 adds Laravel queues, BullMQ, SQS/SNS, Redis pub/sub, NestJS
# microservices, php-amqplib, pattern subscriptions, and socket.io, ws and
# Laravel broadcasting sockets; JS/TS constants fold.
# Version 12 adds NestJS controllers, axios/ky/got/ofetch instances with their
# base, and Prisma, TypeORM, Sequelize, Drizzle and Knex tables.
# Version 13 adds Angular HttpClient calls, with bases folded from environment
# files and class fields.
# Version 14 adds MassTransit message-type topic contracts (C# and VB.NET).
# Version 15 stamps each contract with its origin and each link with its
# strategy (see :mod:`.origins`), and stops linking a Laravel job class to a
# publisher that is not Laravel; HTTP consumers resolve hosts through the
# service-name map (:mod:`.service_names`), and ``service_links`` holds the
# service-level edges for calls whose host is known but whose route is not;
# each repo also counts the files whose network calls produced no contract
# (see :mod:`.network_probe`). Gateway routes (Spring Cloud Gateway, Zuul)
# rewrite the calls they forward and add gateway-to-service service links.
# Go routes from chi, fiber, gorilla/mux and Go 1.22 method patterns are read.
# Next.js route handlers exported from a brace list are read, and the probe
# skips tooling and build files.
# A data contract in a file that opens SQLite, or in a repo that names SQLite
# and no server database, carries ``meta['embedded']`` and links only within
# its repo, on either side.
# An HTTP or gRPC consumer whose id two or more repos serve, with nothing
# placing it in one, carries ``meta['ambiguous_provider']`` and links to none.
# Version 16 adds Temporal task queues (workers and clients).
# Version 17 scopes a FastAPI include_router prefix to the router it mounts and
# keys Express mounts by module; reads a client call's method from its options
# and a typed wrapper; composes a base left to a class field or a wrapper, drops
# the prefix a wrapper's own inner call yields, and reads a static field through
# ``this`` or its class name; keeps a class's name when a comment above its
# header says class, and strips a base built from a scheme and a host
# placeholder; and leaves contract ends in test, docs, tooling, generated and
# vendored code out (#6005, #6012, #6014, #6015, #6089, #6104, #6113, #6119).
# Version 18 serves Go routes under the group prefix a register function is
# handed (#6347), and Express routes on a router handed to a module's exported
# function under that router's mount (#6362), puts the base a JS client
# factory's call sites pass before the requests it builds (#6415), follows a Go
# group taken from ``Use``, and drops the routes of a Go register function only
# another copy's callers name. ``routes_fingerprint`` includes this version, so
# stored HTTP routes and ``contracts.json`` refresh with it.
# Version 19 stores Django REST framework routes under their include prefix
# (#7014), Django generic and verb-decorated views per verb (#7039), unprefixed
# Django roots (#7077) and URLconf-imported function routes (#7061); reads
# Flask class-based views per verb (#6932), Flask-RESTX namespaces and FastAPI
# router subclasses (#6990), ASP.NET base-class routes (#7005) and named-argument
# templates (#6652); Express path-less mounts and chained routers (#7047) and
# route latency joined to the handler (#7037); drops a route parameter's inline
# regex (#6813) and adds the slash to routes starting with "http" (#6807); reads
# axios factory clients (#6476) and nested wrapper calls (#6466), and skips a C#
# wrapper call with no URL (#7008); links qualified data consumers to a unique
# bare table (#6793), reads a WITH name as no table (#6552) and refuses a JS
# local a loop or catch binds again (#6556).
# Version 20 publishes Maven modules as code contracts (#7536), detects sibling
# CMake dependencies (#7392) and reads manual package dependencies (#7377);
# serves OpenAPI 3 routes under the servers URL path (#7542), reads allOf
# objects and ignores value bounds (#7544) and binds an operation to the method
# its operationId names (#7547); reads calls through thin JS wrappers (#7548),
# ``base + '/' + id`` and a URL in parentheses (#7551) and
# ``'/profiles/' + username`` (#7559) as route segments, and a public host as
# the workspace repo whose routes its calls hit (#7549); ignores Python client
# names inside other receivers (#7363) and reads explicit methods on aiohttp
# route decorators (#7366).
# Version 21 keeps a ``.proto`` service whose options hold ``/*`` in a string,
# reads a Go ``NewXClient(`` as gRPC only for an ``XService`` or in a file that
# imports gRPC or a generated package, names the queue of a two-argument Spring
# ``convertAndSend``, and refuses a topic named by a Spring ``#{...}`` expression or a
# Functions ``%Setting%``. An HTTP route is bound to the function that serves it
# (:mod:`.route_handlers`), not to the one registering it. A ``CREATE TABLE`` sqlglot
# cannot parse (ClickHouse, T-SQL) is named by its header, and the tables EF Core
# migrations leave are read.
# A string is a SQL consumer only when it has a statement's form. A table's row also
# lists the other functions of its file that use the table (:mod:`.contract_places`).
# A Compose service's settings are filled from the ``.env`` beside its file.
# In JS and TS, a NestJS prefix is followed through a path alias, a parameter hides the
# file's constant of its name, and a comment does not hide a call's verb.
# A MyBatis XML statement is its own row, tied to the mapper method its ``namespace``
# and ``id`` name; SQL only in a ``<sql>`` fragment it includes is a row with no method.
CONTRACTS_VERSION = 21

#: ``meta["kind"]`` of a topic contract: the destination a broker call names.
#: A queue is read by one consumer group; a topic, subject or channel fans
#: out; an exchange routes to the queues bound to it; a binding is a queue
#: subscribing to an exchange, recorded as a consumer of that exchange.
TOPIC_PREFIX = "topic::"
TOPIC_KIND_TOPIC = "topic"
TOPIC_KIND_QUEUE = "queue"
TOPIC_KIND_EXCHANGE = "exchange"
TOPIC_KIND_SUBJECT = "subject"
TOPIC_KIND_CHANNEL = "channel"
TOPIC_KIND_BINDING = "binding"
#: Set on a publish or binding whose routing key the file does not settle; the
#: topic matcher refuses to route through it rather than read it as match-all.
TOPIC_ROUTING_KEY_UNRESOLVED = "routing_key_unresolved"
#: ``extraction_stats`` key: broker calls located whose destination name the
#: file does not settle (an env var, a constant in another file), so no contract.
TOPIC_NAMES_UNRESOLVED_STAT = "topic_names_unresolved"
#: ``extraction_stats`` key: routes located whose full path the source does not
#: settle (an app prefix read from the environment), so left out, not guessed.
ROUTES_UNRESOLVED_STAT = "http_provider_unresolved"
#: ``meta`` key of a consumer subscribed by pattern (``orders.*``); its value
#: names the pattern syntax.
TOPIC_PATTERN = "pattern"
TOPIC_PATTERN_NATS = "nats"
TOPIC_PATTERN_MQTT = "mqtt"
TOPIC_PATTERN_GLOB = "glob"
TOPIC_PATTERN_REGEX = "regex"


# ---------------------------------------------------------------------------
# Data models
# ---------------------------------------------------------------------------


@dataclass
class Contract:
    """A single API contract extracted from source code."""

    repo: str  # repo alias
    contract_id: str  # e.g. "http::GET::/api/users/{param}", "data::orders"
    contract_type: str  # "http" | "grpc" | "socket" | "topic" | "data" | "code"
    role: str  # "provider" | "consumer"
    file_path: str  # relative to repo root
    symbol_name: str  # handler name, service.method, etc. — display only
    confidence: float  # the origin's confidence, see :data:`.origins.ORIGIN_CONFIDENCE`
    service: str | None = None  # path of its service, None for the repo itself
    #: 1-indexed line of the declaration or call this contract was read from.
    #: The key :func:`bind_symbol_ids` binds against, and what says *where* a
    #: contract that failed to bind actually is.
    line: int | None = None
    #: The ingestion symbol id (``"<rel_path>::<name>"``) this contract belongs
    #: to. None when the repo has no index, the file has no parsed symbols, or
    #: nothing is declared at ``line`` — such a contract still matches, it just
    #: cannot be traversed into the call graph.
    symbol_id: str | None = None
    meta: dict = field(default_factory=dict)
    # Optional request/response shape — populated by dialects that can recover
    # it (proto message fields today). Drives schema-level breaking-change diffs.
    schema: ContractSchema | None = None
    #: What established this contract, a :class:`.origins.ContractOrigin`. None
    #: on a row stored before origins existed.
    origin: str | None = None

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        if d["service"] is None:
            del d["service"]
        for optional in ("line", "symbol_id", "origin"):
            if d[optional] is None:
                del d[optional]
        if not d["meta"]:
            del d["meta"]
        if self.schema is None or self.schema.is_empty:
            d.pop("schema", None)
        else:
            d["schema"] = self.schema.to_dict()
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Contract:
        raw_schema = data.get("schema")
        return cls(
            repo=data["repo"],
            contract_id=data["contract_id"],
            contract_type=data["contract_type"],
            role=data["role"],
            file_path=data["file_path"],
            symbol_name=data["symbol_name"],
            confidence=data["confidence"],
            service=data.get("service"),
            # Absent on a v1 artifact: the row predates contract identity.
            line=data.get("line"),
            symbol_id=data.get("symbol_id"),
            meta=data.get("meta", {}),
            schema=ContractSchema.from_dict(raw_schema) if raw_schema else None,
            origin=data.get("origin"),
        )


@dataclass
class ContractLink:
    """A matched provider↔consumer pair across repos."""

    contract_id: str
    contract_type: str  # "http" | "grpc" | "socket" | "topic" | "data" | "code"
    match_type: str  # "exact" | "candidate" | "manual", derived from ``strategy``
    confidence: float
    provider_repo: str
    provider_file: str
    provider_symbol: str
    provider_service: str | None
    consumer_repo: str
    consumer_file: str
    consumer_symbol: str
    consumer_service: str | None
    #: The linked contracts' symbol ids, carried through so a consumer of this
    #: link (``ImpactedConsumer``, ``get_risk``) can name the code rather than
    #: a display label. None when the contract never bound to one.
    provider_symbol_id: str | None = None
    consumer_symbol_id: str | None = None
    #: The consumer's own contract id when it is not spelled like the
    #: provider's ``contract_id``: a queue bound to the exchange that id names,
    #: or a path matched across case, a wildcard method or a mount prefix.
    #: None when both ends share ``contract_id``.
    consumer_contract_id: str | None = None
    #: The matching rule that made this link, a :class:`.origins.LinkStrategy`.
    strategy: str | None = None
    #: The other functions of ``consumer_file`` that make the same call, or use the same
    #: table, each with a verb of its own (``consumer_symbol`` has the first). A file has one
    #: link per contract, and ``consumer_symbol_id`` names the first function only.
    more_consumer_symbol_ids: list[str] = field(default_factory=list)
    #: The lines of those calls, for a table the first use of each function and verb. Another line of the file may hold the same path on a
    #: host this link does not reach.
    consumer_lines: list[int] = field(default_factory=list)

    def add_callers(self, consumer: Contract) -> None:
        """Name the functions of *consumer*, its further places included, as making this call."""
        for line in (consumer.line, *place_lines(consumer)):
            if line and line not in self.consumer_lines:
                self.consumer_lines.append(line)
        known = self.more_consumer_symbol_ids
        for symbol_id in (consumer.symbol_id, *place_symbols(consumer)):
            if symbol_id and symbol_id != self.consumer_symbol_id and symbol_id not in known:
                known.append(symbol_id)

    def per_caller(self) -> list[ContractLink]:
        """This link once for each function that makes the call, each naming its own."""
        callers = [self.consumer_symbol_id, *self.more_consumer_symbol_ids]
        return [replace(self, consumer_symbol_id=c, more_consumer_symbol_ids=[]) for c in callers]

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        for key in ("more_consumer_symbol_ids", "consumer_lines"):
            if not d[key]:
                del d[key]
        if d["provider_service"] is None:
            del d["provider_service"]
        if d["consumer_service"] is None:
            del d["consumer_service"]
        for optional in (
            "provider_symbol_id",
            "consumer_symbol_id",
            "consumer_contract_id",
            "strategy",
        ):
            if d[optional] is None:
                del d[optional]
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ContractLink:
        match_type = data.get("match_type", "exact")
        return cls(
            contract_id=data["contract_id"],
            contract_type=data["contract_type"],
            match_type=match_type,
            confidence=data.get("confidence", 1.0),
            provider_repo=data["provider_repo"],
            provider_file=data["provider_file"],
            provider_symbol=data.get("provider_symbol", ""),
            provider_service=data.get("provider_service"),
            consumer_repo=data["consumer_repo"],
            consumer_file=data["consumer_file"],
            consumer_symbol=data.get("consumer_symbol", ""),
            consumer_service=data.get("consumer_service"),
            provider_symbol_id=data.get("provider_symbol_id"),
            consumer_symbol_id=data.get("consumer_symbol_id"),
            consumer_contract_id=data.get("consumer_contract_id"),
            # A store written before strategies existed: read its match_type.
            strategy=data.get("strategy") or legacy_strategy(match_type),
            more_consumer_symbol_ids=list(data.get("more_consumer_symbol_ids") or ()),
            consumer_lines=list(data.get("consumer_lines") or ()),
        )


@dataclass
class ContractStore:
    """Top-level container for contract data, serialized to JSON."""

    version: int = CONTRACTS_VERSION
    generated_at: str = ""
    contracts: list[Contract] = field(default_factory=list)
    contract_links: list[ContractLink] = field(default_factory=list)
    #: Per-repo-alias counters the extractors filled in as they ran — what was
    #: located but could not be turned into a contract. Without these the
    #: contract count has no denominator, and 26 consumers looks like 26
    #: consumers rather than 26 out of 130.
    extraction_stats: dict[str, dict[str, int]] = field(default_factory=dict)
    #: Per-repo-alias provenance: ``{"head": <sha>, "extracted_at": <iso>}``,
    #: plus :data:`INDEXED_KEY`.
    #: What makes an incremental run auditable — ``generated_at`` says when the
    #: artifact was written, this says which commit each repo's rows describe.
    #: A repo absent from here has never been extracted by a provenance-aware
    #: run and must be re-extracted rather than trusted.
    repo_provenance: dict[str, dict[str, str]] = field(default_factory=dict)
    #: Service-level edges (:attr:`.origins.LinkStrategy.HOST_ONLY`): a consumer
    #: whose host names a workspace repo while no route there serves its path;
    #: and a gateway's edge to each service it routes to
    #: (:attr:`.origins.LinkStrategy.GATEWAY_ROUTE`, no consumer contract). Kept
    #: out of ``contract_links``, which pairs two contracts; a call linked
    #: through a gateway on its forwarded path is a ``gateway_route`` link there.
    service_links: list[ContractLink] = field(default_factory=list)
    #: The service-name map matching used (:mod:`.service_names`): each name, its
    #: repo, and the source and file that placed it, plus the fingerprint that
    #: lets a run re-reading no repo reuse it.
    service_names: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "generated_at": self.generated_at,
            "contracts": [c.to_dict() for c in self.contracts],
            "contract_links": [lk.to_dict() for lk in self.contract_links],
            "service_links": [lk.to_dict() for lk in self.service_links],
            "service_names": self.service_names,
            "extraction_stats": self.extraction_stats,
            "repo_provenance": self.repo_provenance,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ContractStore:
        return cls(
            version=data.get("version", 1),
            generated_at=data.get("generated_at", ""),
            contracts=[Contract.from_dict(c) for c in data.get("contracts", [])],
            contract_links=[ContractLink.from_dict(lk) for lk in data.get("contract_links", [])],
            extraction_stats=data.get("extraction_stats", {}),
            # Absent on any artifact written before incremental extraction
            # existed. Defaulting to empty means "no repo can prove its
            # freshness", so the next run re-extracts everything — the safe
            # direction for a one-off cost.
            repo_provenance=data.get("repo_provenance", {}),
            service_links=[ContractLink.from_dict(lk) for lk in data.get("service_links", [])],
            service_names=data.get("service_names", {}),
        )

    def rows_for_repo(self, alias: str) -> list[Contract]:
        """Every contract this store holds for *alias*.

        The unit of incremental reuse. Contracts carry their repo inline rather
        than being grouped by it, so selecting one repo's rows is a filter.
        """
        return [c for c in self.contracts if c.repo == alias]


# ---------------------------------------------------------------------------
# Symbol identity
# ---------------------------------------------------------------------------


# Contract types whose *provider* declaration sits above the symbol it names: a
# route decorator, an annotation. A data provider is the other shape — a table
# name is a member inside its owning class — and every consumer is a call inside
# a body, so for those the symbol containing the line is already the answer and
# looking below it would take the first method instead.
_DECLARED_ABOVE = frozenset({"grpc", "socket", "topic"})


_CALLABLE_KINDS = frozenset({"method", "function"})


def _operation_handler(
    index: RepoIndex, handler: str, meta: dict[str, Any], importers: dict[str, set[str]]
) -> IndexedSymbol | None:
    """The method an OpenAPI ``operationId`` names, else None.

    Only a method or function can serve the operation. When several share the
    name (``getOwner`` on ``Pet`` and on the controller), the one in a file
    importing the generated interface ``meta`` names (``OwnersApi``) is it.
    *importers* caches ``{interface: files importing it}`` across one binding pass.

    Ceiling: only imports of a name outside the repo are read, which is where
    the generators write the interface (``target/``, ``build/``). An interface
    checked into the repo is imported over an internal edge the index does not
    load here; the upgrade is to load internal ``imports`` edges by name too.
    """
    found = [s for s in index.symbols_named(handler) if s.kind in _CALLABLE_KINDS]
    interface = meta.get("handler_interface")
    if len(found) > 1 and interface:
        if interface not in importers:
            importers[interface] = {
                edge.source_file
                for edge in index.external_import_edges()
                if interface in edge.imported_names
                or edge.external_name.rsplit(".", 1)[-1] == interface
            }
        found = [s for s in found if s.file_path in importers[interface]]
    return found[0] if len(found) == 1 else None


def _bind_routes(routes: list[Contract], index: RepoIndex, handlers: RouteHandlers) -> None:
    """Bind HTTP providers to the functions that serve them, or note the ones that register them."""
    importers: dict[str, set[str]] = {}
    bound: list[tuple[Contract, IndexedSymbol]] = []
    for route in routes:
        meta = route.meta or {}
        if meta.get(EXTRACTION_LAYER_KEY) == "openapi" and meta.get("handler"):
            symbol = _operation_handler(index, meta["handler"], meta, importers)
        else:
            symbol = handlers.of(route)
        if symbol is not None:
            route.symbol_id = symbol.symbol_id
            bound.append((route, symbol))
    for route in handlers.shared(bound):
        route.symbol_id = None
    for route in routes:
        if route.symbol_id is None and route.line is not None:
            registrar = index.symbol_at(route.file_path, route.line)
            if registrar is not None:
                route.meta["registered_in"] = registrar.symbol_id


def _bind_by_line(contracts: list[Contract], index: RepoIndex) -> None:
    """Bind every contract but an HTTP route to the symbol at its line."""
    for contract in contracts:
        provider = contract.role == "provider"
        if contract.line is None or (provider and contract.contract_type == "http"):
            continue
        declares = provider and contract.contract_type in _DECLARED_ABOVE
        lookup = index.declared_symbol_at if declares else index.symbol_at
        symbol = lookup(contract.file_path, contract.line)
        if symbol is not None:
            contract.symbol_id = symbol.symbol_id


_JVM_SOURCE_LANGUAGES = frozenset({"java", "kotlin", "scala", "groovy"})


def _jvm_package(file_path: str) -> str:
    """The package a JVM source file's directories name, source root excluded."""
    dirs = file_path.split("/")[:-1]
    for i in range(len(dirs) - 2):
        if dirs[i] == "src" and dirs[i + 2].lower() in _JVM_SOURCE_LANGUAGES:
            dirs = dirs[i + 3 :]
            break
    return ".".join(dirs)


def _mapper_method(index: RepoIndex, namespace: str, statement_id: str) -> IndexedSymbol | None:
    """The method a MyBatis XML statement runs, or None.

    The mapper file's ``namespace`` names the interface by its full name,
    package included, and the statement's ``id`` the method on it. Ingestion
    qualifies a JVM symbol by its file's path, whose directories are the
    package, so the method's file sits in that exact package and its qualified
    name ends with ``<namespace>.<interface>.<id>``. A name that resolves to
    more than one — an overload, or two interfaces with the same full name — is
    no answer: a wrong method is worse than none.
    """
    package, _, interface = namespace.rpartition(".")
    tail = f"{namespace}.{interface}.{statement_id}"
    found = [
        s
        for s in index.symbols_named(statement_id)
        if s.kind in _CALLABLE_KINDS
        and _jvm_package(s.file_path) == package
        and (s.qualified_name == tail or (package and s.qualified_name.endswith(f".{tail}")))
    ]
    return found[0] if len(found) == 1 else None


def _bind_mybatis_statements(contracts: list[Contract], index: RepoIndex) -> None:
    """Bind a MyBatis XML statement's rows to the mapper method that runs them.

    An XML file has no parsed symbols, so line binding finds nothing there;
    the statement names its method instead — the mapper element's
    ``namespace`` and the statement's ``id``, carried from the dialect in
    ``meta``. A row whose SQL came from a ``<sql>`` fragment names no method
    and stays unbound.
    """
    for contract in contracts:
        if contract.symbol_id is not None or contract.contract_type != "data":
            continue
        meta = contract.meta or {}
        namespace, statement = meta.get("namespace"), meta.get("id")
        if not namespace or not statement:
            continue
        symbol = _mapper_method(index, namespace, statement)
        if symbol is not None:
            contract.symbol_id = symbol.symbol_id


def bind_symbol_ids(
    contracts: list[Contract],
    index: RepoIndex | None,
    *,
    root: Path | None = None,
    texts: Mapping[str, str] | None = None,
) -> dict[str, int]:
    """Give each contract in *contracts* the id of the symbol it belongs to.

    One pass over every contract type, so identity does not depend on how the
    dialect found the route. Dialects that already know their symbol (the
    index-backed ones) bind at extraction and are left alone here. An HTTP route
    binds to the function that serves it (:mod:`.route_handlers`); when that is
    not settled it stays unbound, and ``meta["registered_in"]`` names the symbol
    around the registration. Any other contract binds by line, and which of the
    two lookups applies is the one thing its own shape decides: see
    :data:`_DECLARED_ABOVE`. A MyBatis XML statement binds to the mapper method
    its ``namespace`` and ``id`` name (:func:`_bind_mybatis_statements`).

    *root* and *texts* are where a handler named through an import is read: the
    checkout, and the files of it already read. Without them only the index answers.

    Mutates *contracts* in place and returns the one counter the artifact
    cannot recover on its own: ``identity_unindexed_<role>``, contracts whose
    file has no parsed symbols at all — a ``.sql`` file, or a repo with no
    index. That is the part of the denominator no binding rule can reach, and
    reporting a ratio without it would blame the rule for it. How many *did*
    bind is countable from the contracts themselves.
    """
    counts: dict[str, int] = {}
    if index is not None:
        unbound = [c for c in contracts if c.symbol_id is None]
        routes = [c for c in unbound if c.role == "provider" and c.contract_type == "http"]
        _bind_routes(routes, index, RouteHandlers(index, root, texts))
        _bind_by_line(unbound, index)
        _bind_mybatis_statements(unbound, index)
    for contract in contracts:
        bind_places(contract, index)
        if contract.symbol_id is None and (
            index is None or not index.symbols_for_file(contract.file_path)
        ):
            key = f"identity_unindexed_{contract.role}"
            counts[key] = counts.get(key, 0) + 1
    return counts


def same_service(repo_a: str, service_a: str | None, repo_b: str, service_b: str | None) -> bool:
    """True when two ends sit in one repo and one service boundary (or neither has one).

    Such a pair is one program calling itself, not a cross-repo contract.
    """
    return repo_a == repo_b and service_a == service_b


# ---------------------------------------------------------------------------
# Contract ID normalization
# ---------------------------------------------------------------------------


def normalize_contract_id(contract_id: str) -> str:
    """Normalize a contract ID for matching.

    - ``http::GET::/Api/Users/`` → ``http::GET::/api/users``
    - ``grpc::PKG.Service/Method`` → ``grpc::pkg.service/Method``
    - ``socket::/Game/State/`` → ``socket::/game/state``
    - ``topic::Orders`` → ``topic::orders``
    - ``data::Orders`` → ``data::orders`` (via the lowercase fallback; table
      quoting/schema rules are applied at extraction time in
      ``extractors.data.names``)
    """
    parts = contract_id.split("::", 2)
    if len(parts) < 2:
        return contract_id.lower()

    ctype = parts[0].lower()

    if ctype == "http" and len(parts) == 3:
        method = parts[1].upper()
        path = parts[2].lower().rstrip("/")
        if not path:
            path = "/"
        return f"http::{method}::{path}"

    if ctype == "grpc" and len(parts) == 2:
        value = parts[1]
        # Split package.Service/Method — lowercase package+service, keep method case
        slash_idx = value.rfind("/")
        if slash_idx >= 0:
            prefix = value[:slash_idx].lower()
            method = value[slash_idx:]  # includes the /
            return f"grpc::{prefix}{method}"
        return f"grpc::{value.lower()}"

    if ctype == "socket" and len(parts) == 2:
        path = parts[1].lower().rstrip("/")
        if not path:
            path = "/"
        return f"socket::{path}"

    if ctype == "topic" and len(parts) == 2:
        return f"topic::{parts[1].lower()}"

    # Package name is case-insensitive, the symbol is not: the lowercase
    # fallback would conflate `Order` with `order`.
    if ctype == "code" and len(parts) == 3:
        return f"code::{parts[1].lower()}::{parts[2]}"

    return contract_id.lower()


# ---------------------------------------------------------------------------
# Manual links
# ---------------------------------------------------------------------------


def _build_manual_links(
    manual_links: list,  # list[ManualContractLink]
) -> list[ContractLink]:
    """Convert manual links from workspace config to ContractLink objects."""
    result: list[ContractLink] = []
    for ml in manual_links:
        if ml.from_role == "consumer":
            result.append(
                ContractLink(
                    contract_id=ml.contract_id,
                    contract_type=ml.contract_type,
                    match_type="manual",
                    confidence=1.0,
                    strategy=LinkStrategy.MANUAL,
                    provider_repo=ml.to_repo,
                    provider_file="",
                    provider_symbol="",
                    provider_service=None,
                    consumer_repo=ml.from_repo,
                    consumer_file="",
                    consumer_symbol="",
                    consumer_service=None,
                )
            )
        else:
            result.append(
                ContractLink(
                    contract_id=ml.contract_id,
                    contract_type=ml.contract_type,
                    match_type="manual",
                    confidence=1.0,
                    strategy=LinkStrategy.MANUAL,
                    provider_repo=ml.from_repo,
                    provider_file="",
                    provider_symbol="",
                    provider_service=None,
                    consumer_repo=ml.to_repo,
                    consumer_file="",
                    consumer_symbol="",
                    consumer_service=None,
                )
            )
    return result


# ---------------------------------------------------------------------------
# Persistence
# ---------------------------------------------------------------------------


def save_contract_store(store: ContractStore, workspace_root: Path) -> Path:
    """Write contract store to ``.repowise-workspace/contracts.json``."""
    return write_contract_store(
        store, ensure_workspace_data_dir(workspace_root) / CONTRACTS_FILENAME
    )


def write_contract_store(store: ContractStore, out_path: Path) -> Path:
    """Write *store* to *out_path* atomically and return the path."""
    # Atomic: the MCP enricher reads these artifacts from a separate
    # process and must never observe a half-written file.
    atomic_write_text(out_path, json.dumps(store.to_dict(), indent=2, ensure_ascii=False))
    return out_path


def contract_store_path(workspace_root: Path) -> Path:
    return workspace_root / WORKSPACE_DATA_DIR / CONTRACTS_FILENAME


def load_contract_store(workspace_root: Path) -> ContractStore | None:
    """Load contract store from ``.repowise-workspace/contracts.json``.

    Returns ``None`` if the file is missing or unparseable.
    """
    return read_contract_store(contract_store_path(workspace_root))


def read_contract_store(path: Path) -> ContractStore | None:
    """The store at *path*, or ``None`` if it is missing or unparseable."""
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return ContractStore.from_dict(data)
    except Exception:
        _log.warning("Failed to load contract store from %s", path, exc_info=True)
        return None


# ---------------------------------------------------------------------------
# Orchestrator
# ---------------------------------------------------------------------------


async def run_contract_extraction(
    ws_config: WorkspaceConfig,
    workspace_root: Path,
    changed_repos: list[str],
    services_by_repo: dict[str, RepoServices] | None = None,
    previous_store: ContractStore | None = None,
    workspace_index: WorkspaceIndex | None = None,
) -> ContractStore:
    """Full contract extraction pipeline.

    Called from :func:`run_cross_repo_hooks` during ``repowise update --workspace``.

    1. Decide which repos need re-extraction; carry the rest forward verbatim
    2. For each re-extracted repo: walk once, then run every extractor over it
    3. Give each of its contracts the service its file belongs to
    4. Run matching engine over the merged set
    5. Merge manual links from ``WorkspaceConfig``
    6. Save ``contracts.json``

    *services_by_repo* is the workspace-wide service map loaded once by
    :func:`run_cross_repo_hooks` and shared with the system-graph build, which
    needs the same answer. When None (a direct call), it is loaded here from
    each repo's stored build units.

    *workspace_index* is the open read side of each repo's ``wiki.db``, held by
    :func:`run_cross_repo_hooks` across every phase. When None, or when a repo
    has no entry in it, that repo is extracted from text alone.

    *previous_store* is the artifact as it stands on disk, the source of any
    carried-forward rows. When None nothing is reused and every repo is
    extracted — the behaviour before incremental extraction existed, and what a
    caller gets by default.

    Incremental reuse, and why it is shaped this way
    ------------------------------------------------
    The unit of reuse is the **repo alias**, and a repo's contracts, its
    ``extraction_stats`` row and its ``repo_provenance`` row move together or
    not at all. That atomicity is what keeps the coverage figure honest: the
    numerator (HTTP consumers, counted from ``contracts``) and the denominator's
    other half (``http_consumer_unresolved``, counted from ``extraction_stats``)
    always describe the same extraction of the same commit. The workspace-wide
    ratio is a sum over repos, each term internally consistent — an aggregate
    over repos that may sit at different commits, which is what a workspace
    artifact honestly is. ``repo_provenance`` records which commit each term
    came from so that is auditable rather than implied.

    Reuse is **validated, never trusted**. A repo is carried forward only when
    all five hold: its alias is absent from *changed_repos*; the provenance we
    persisted names the same HEAD it is at now; that provenance was written
    under the same contract config; its services, when known, are the ones its
    rows were placed in; and its working tree is clean.
    ``changed_repos`` is computed upstream and can be wrong (a crashed run, a
    branch switch, a hook that fired on a partial set), so it is treated as a
    hint and each of the other four is checked here against live state. HEAD
    alone would not be enough: extraction reads the working tree, so uncommitted
    edits change the answer without moving the commit the stamp names. Every way
    of disagreeing resolves toward re-extraction, so the failure mode is a
    slower run rather than a stale artifact.

    Deletion is by construction. The merged set is assembled by iterating the
    *current* ``repo_paths``, never the persisted store, so a repo dropped from
    the workspace config or one that lost its ``.repowise/`` index contributes
    nothing to contracts, stats or provenance. There is no prune step to forget,
    and a removed repo cannot leave a phantom provider behind.

    Links are always recomputed over the whole merged set, never merged.
    :func:`annotate_consumer_targets` derives its set of internal repos from the
    full contract list, and :func:`match_contracts` decides ``exact`` vs
    ``candidate`` by counting providers workspace-wide — a subset pass would
    mislabel both. Matching is dict-indexed and costs milliseconds against
    seconds of extraction, so scoping it would buy nothing and risk everything.
    """
    from .code_api import CodeSurface, build_code_surface, find_workspace_packages
    from .extractors import build_message_type_index
    from .extractors.base import make_exclude_predicate
    from .extractors.masstransit import MessageTypeIndex
    from .repo_index import load_services_by_repo, services_or_last
    from .service_names import ServiceNameMap, build_service_name_map, service_names_fingerprint

    contract_config = ws_config.contracts
    exclude = make_exclude_predicate(tuple(contract_config.exclude_globs))

    # Only indexed repos (with a .repowise/ directory) take part.
    repo_paths = _indexed_repo_paths(ws_config, workspace_root)
    if len(repo_paths) < 2:
        return ContractStore()

    # Workspace-wide: a code consumer only exists when some *other* repo
    # publishes the package it imports. Manifests alone name the packages; the
    # symbol indexes behind them are opened below, only when a repo is extracted.
    packages = (
        await asyncio.to_thread(find_workspace_packages, repo_paths)
        if contract_config.detect_code_api and workspace_index is not None
        else ([], {})
    )

    # A MassTransit consumer resolves its message type against every repo's
    # contract projects, so the type index is workspace-wide too.
    message_types = (
        await asyncio.to_thread(
            build_message_type_index, repo_paths, exclude, contract_config.contract_project_pattern
        )
        if contract_config.detect_topics
        else MessageTypeIndex()
    )

    prior = previous_store or ContractStore()
    config_fp = _extraction_config_fingerprint(
        contract_config, {p.name for p in packages[0]}, message_types, repo_paths
    )
    if services_by_repo is None:
        services_by_repo = await load_services_by_repo(repo_paths)
    services_fps = {alias: s.fingerprint() for alias, s in services_by_repo.items()}
    services_by_repo = services_or_last(services_by_repo, repo_paths, prior.contracts)
    heads: dict[str, str | None] = {}
    reusable = await _reusable_repos(
        repo_paths, previous_store, prior, set(changed_repos), config_fp, heads, services_fps
    )
    to_extract = {alias: path for alias, path in repo_paths.items() if alias not in reusable}
    await _probe_missing_heads(to_extract, heads)

    # A reused repo keeps its stored rows, so only the extracted repos, and the
    # packages they may import, need their symbols loaded.
    code_surface = CodeSurface()
    if to_extract and workspace_index is not None:
        await workspace_index.ensure({*to_extract, *(p.repo for p in packages[0])})
        if contract_config.detect_code_api:
            code_surface = await asyncio.to_thread(
                build_code_surface,
                repo_paths,
                workspace_index,
                exclude,
                packages=packages,
                consumers=to_extract,
            )

    extraction = _RepoExtraction(
        contract_config=contract_config,
        exclude=exclude,
        code_surface=code_surface,
        message_types=message_types,
        services_by_repo=services_by_repo,
        workspace_index=workspace_index,
    )
    results = await asyncio.gather(
        *[_extract_one_repo(extraction, alias, path) for alias, path in to_extract.items()]
    )
    fresh = dict(zip(to_extract, results, strict=True))

    now_iso = datetime.now(UTC).isoformat()
    all_contracts, extraction_stats, provenance = _merge_repo_results(
        repo_paths, fresh, prior, heads, config_fp, now_iso, workspace_index, services_fps
    )

    # Resolve each consumer's target service / third-party host, then match.
    # The name map is read from repo files, so a run that re-reads no repo (a
    # settings-only change) reuses the stored map when its fingerprint holds.
    names_fp = service_names_fingerprint(heads, workspace_root, services_by_repo)
    if not to_extract and prior.service_names.get("fingerprint") == names_fp:
        names = ServiceNameMap.from_dict(prior.service_names)
    else:
        names = await asyncio.to_thread(
            build_service_name_map, repo_paths, workspace_root, services_by_repo
        )
    matched = link_contracts(
        all_contracts, contract_config.service_bases, names, services_by_repo
    )
    links = matched.links

    # Merge manual links
    if contract_config.manual_links:
        links.extend(_build_manual_links(contract_config.manual_links))

    store = ContractStore(
        version=CONTRACTS_VERSION,
        generated_at=now_iso,
        contracts=all_contracts,
        contract_links=links,
        extraction_stats=extraction_stats,
        repo_provenance=provenance,
        service_links=matched.service_links,
        service_names=names.to_dict(names_fp),
    )

    out_path = save_contract_store(store, workspace_root)
    # files_walked sums the repos extracted THIS RUN: extraction_stats also
    # holds the counters carried forward for skipped repos, so summing it would
    # make an incremental run look exactly like a full rescan.
    _log.info(
        "Contract extraction complete: %d contracts, %d links, "
        "%d repo(s) extracted, %d reused, %d file(s) walked this run → %s",
        len(all_contracts),
        len(links),
        len(to_extract),
        len(reusable),
        sum(stats.get("files_walked", 0) for _, stats in fresh.values()),
        out_path,
    )

    return store


def link_contracts(
    contracts: list[Contract],
    service_bases: dict[str, str],
    names: ServiceNameMap,
    services_by_repo: Mapping[str, RepoServices] | None = None,
) -> MatchState:
    """Resolve each consumer's target service or third-party host, then match.

    Shared by the workspace run and the single-repo run, so both link alike.
    """
    from .matching import annotate_consumer_targets, run_matching
    from .matching.base_paths import apply_base_paths
    from .matching.third_party import mark_third_party_calls

    apply_base_paths(contracts, names.base_paths)
    annotate_consumer_targets(contracts, service_bases, names, services_by_repo)
    mark_third_party_calls(contracts)
    return run_matching(contracts, names.routes)


def _indexed_repo_paths(ws_config: WorkspaceConfig, workspace_root: Path) -> dict[str, Path]:
    """Resolved paths of the workspace repos that have a ``.repowise/`` index."""
    repo_paths: dict[str, Path] = {}
    for entry in ws_config.repos:
        resolved = (workspace_root / entry.path).resolve()
        if resolved.is_dir() and (resolved / ".repowise").is_dir():
            repo_paths[entry.alias] = resolved
    return repo_paths


def _extraction_config_fingerprint(
    contract_config: Any,
    package_names: set[str],
    message_types: MessageTypeIndex,
    repo_paths: dict[str, Path] | None = None,
) -> str:
    """Fingerprint of everything that decides what extraction looks for.

    The contract settings that feed extraction, plus the published-package and
    message-type sets: both depend on *other* repos, so a change there moves no
    HEAD here. Matching settings stay out: they re-link the stored rows, which
    every run does anyway, so editing one re-extracts nothing. A repo's
    ``sql_dialect`` counts only when one is set, so stores without one keep
    their fingerprint.
    """
    from .config import STAGE_EXTRACTION, sql_dialects

    payload: list[Any] = [
        contract_config.stage_dict(STAGE_EXTRACTION),
        sorted(package_names),
        sorted((fqn, sorted(repos)) for fqn, repos in message_types.repos.items()),
    ]
    dialects = sql_dialects(repo_paths or {})
    if any(dialects.values()):
        payload.append(dialects)
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:16]


async def _reusable_repos(
    repo_paths: dict[str, Path],
    previous_store: ContractStore | None,
    prior: ContractStore,
    changed: set[str],
    config_fp: str,
    heads: dict[str, str | None],
    services_fps: dict[str, str],
) -> set[str]:
    """Aliases whose persisted rows can be carried forward; records each probed HEAD.

    A store older than :data:`CONTRACTS_VERSION` holds rows without identity,
    so nothing is reused and every repo is extracted once.
    """
    if previous_store is None or prior.version < CONTRACTS_VERSION:
        return set()
    from ..ingestion.change_detector import has_working_tree_changes
    from .update import get_head_commit

    aliases = list(repo_paths)
    probes = await asyncio.gather(
        *[
            asyncio.gather(
                asyncio.to_thread(get_head_commit, repo_paths[a]),
                asyncio.to_thread(has_working_tree_changes, repo_paths[a]),
            )
            for a in aliases
        ]
    )
    reusable: set[str] = set()
    for alias, (head, dirty) in zip(aliases, probes, strict=True):
        heads[alias] = head
        stamped = prior.repo_provenance.get(alias, {})
        # Upstream said it changed, HEAD is unreadable or moved, the config
        # or the repo's services differ, or the tree is dirty (which HEAD cannot
        # show): re-extract.
        if (
            alias not in changed
            and head is not None
            and head == stamped.get("head")
            and stamped.get("config_fp") == config_fp
            and services_fps.get(alias) in (None, stamped.get(SERVICES_FP_KEY))
            and not dirty
        ):
            reusable.add(alias)
    return reusable


async def _probe_missing_heads(to_extract: dict[str, Path], heads: dict[str, str | None]) -> None:
    """Stamp HEAD for each repo being extracted that the reuse probe did not reach."""
    from .update import get_head_commit

    for alias in to_extract:
        if alias not in heads:
            heads[alias] = await asyncio.to_thread(get_head_commit, to_extract[alias])


@dataclass(frozen=True)
class _RepoExtraction:
    """Workspace-wide inputs every per-repo extraction reads."""

    contract_config: Any
    exclude: Any
    code_surface: CodeSurface
    message_types: MessageTypeIndex
    services_by_repo: Mapping[str, RepoServices]
    workspace_index: WorkspaceIndex | None
    # The caller keeps the HTTP routes alone: no client call is read or counted.
    routes_only: bool = False
    # Every file an index of the repo just walked, with its bytes: read instead of a walk.
    held: Mapping[str, bytes | None] | None = None
    # Each file's HTTP routes and calls from the last read of this one repo,
    # reused while they stand.
    route_reads: RouteReads | None = None
    call_reads: CallReads | None = None
    probe_hits: ProbeHits | None = None


def _enabled_extractors(contract_config: Any, routes_only: bool = False) -> list[Any]:
    """The extractors the contract config turns on, in run order."""
    from .extractors import (
        DataExtractor,
        GrpcExtractor,
        HttpExtractor,
        HttpRouteExtractor,
        MassTransitExtractor,
        OpenApiExtractor,
        SocketExtractor,
        TopicExtractor,
    )

    extractors: list[Any] = []
    if contract_config.detect_http:
        extractors.append(HttpRouteExtractor() if routes_only else HttpExtractor())
        extractors.append(OpenApiExtractor())
    if contract_config.detect_grpc:
        extractors.append(GrpcExtractor())
    if contract_config.detect_socket:
        extractors.append(SocketExtractor())
    if contract_config.detect_topics:
        extractors.append(TopicExtractor())
        extractors.append(MassTransitExtractor(contract_config.contract_project_pattern))
    if contract_config.detect_data:
        extractors.append(DataExtractor())
    return extractors


def _extractor_kwargs(
    extractor: Any,
    repo_index: RepoIndex | None,
    stats: dict[str, int],
    extraction: _RepoExtraction,
) -> dict[str, Any]:
    """Extra keyword arguments an extractor's ``extract`` takes."""
    from .extractors import HttpExtractor, MassTransitExtractor, OpenApiExtractor, TopicExtractor

    if isinstance(extractor, HttpExtractor):
        return {
            "repo_index": repo_index,
            "stats": stats,
            "route_reads": extraction.route_reads,
            "call_reads": extraction.call_reads,
        }
    if isinstance(extractor, (OpenApiExtractor, TopicExtractor)):
        return {"stats": stats}
    if isinstance(extractor, MassTransitExtractor):
        return {"message_types": extraction.message_types, "stats": stats}
    return {}


def _run_extractor(
    extractor: Any,
    repo_path: Path,
    alias: str,
    exclude: Callable[[str], bool] | None,
    files: list[SourceFile],
    kwargs: dict[str, Any],
) -> list[Contract]:
    """What *extractor* reads in *files*, without the files it raises on.

    The dialects skip such a file themselves. This holds for an extractor that reads
    without them, which would else end the scan of every repo.
    """

    def read(some: list[SourceFile], **changed: Any) -> list[Contract]:
        counts: dict[str, int] = {}
        if "stats" in kwargs:
            changed["stats"] = counts
        found = extractor.extract(repo_path, alias, exclude, some, **{**kwargs, **changed})
        for key, count in counts.items():
            stats[key] = stats.get(key, 0) + count
        return found

    def readable(file: SourceFile) -> bool:
        try:
            extractor.extract(repo_path, alias, exclude, [file], **alone)
        except Exception:
            _log.warning("%s failed on %s; skipped that file", name, file[0], exc_info=True)
            return False
        return True

    name = type(extractor).__name__
    stats = kwargs.get("stats", {})
    try:
        return read(files)
    except Exception:
        _log.warning("%s failed on %s; looking for the file", name, alias, exc_info=True)
    # Read alone, a file gives other answers: none are counted or kept.
    unkept = {key: None for key in ("route_reads", "call_reads") if key in kwargs}
    alone = {**kwargs, **unkept, **({"stats": {}} if "stats" in kwargs else {})}
    try:
        return read([file for file in files if readable(file)])
    except Exception:
        _log.warning("%s failed on %s; skipped that repo", name, alias, exc_info=True)
        return []


#: The ``extraction_stats`` key counting contract ends left out for their origin.
NON_PRODUCTION_ENDS_STAT = "contract_ends_not_production"
#: Code origins whose calls and routes are not the system's own contract ends: a
#: test, an e2e or smoke script, a docs example or a tooling script calls real
#: routes. Generated code is the output of a contract and vendored code a copy
#: of someone else's library, neither a party to one; a data folder's code is
#: material the product reads by path.
_NOT_CONTRACT_ORIGINS = NON_SERVING_ORIGINS


async def stored_origins(paths: Collection[str], repo_index: RepoIndex | None) -> dict[str, str]:
    """``code_origin`` of each of *paths*: the stored one when the repo's index
    has it (handed to :meth:`RepoIndex.from_symbols`, else read through its
    session), else :func:`~repowise.core.code_origin.path_origin`."""
    from sqlalchemy.exc import SQLAlchemyError

    from repowise.core.code_origin import path_origin
    from repowise.core.evidence.ingest import load_origins

    origins: dict[str, str] = {}
    session = repo_index.session if repo_index is not None else None
    held = getattr(repo_index, "origins", None)
    if isinstance(held, Mapping):
        # Handed in by a caller with no health rows to read (load_origins' rule).
        origins = {p: held.get(p) or path_origin(p) for p in paths}
    elif session is not None:
        try:
            origins = await load_origins(session, repo_index.repo_id, paths)
        except (SQLAlchemyError, AttributeError, TypeError):
            # An index without health rows, or a stand-in session: the path decides.
            origins = {}
    return origins or {p: path_origin(p) for p in paths}


def _inline_test_lines(
    paths: Collection[str], texts: Mapping[str, str]
) -> dict[str, list[tuple[int, int]]]:
    """The lines of test code in each of *paths* that holds its own tests."""
    from repowise.core.rust_test_code import rust_test_line_ranges

    from .extractors.langs import RUST

    return {
        p: rust_test_line_ranges(texts[p])
        for p in paths
        if p in texts and Path(p).suffix.lower() in RUST
    }


async def _production_ends(
    contracts: list[Contract],
    repo_index: RepoIndex | None,
    texts: Mapping[str, str] | None = None,
) -> tuple[list[Contract], int]:
    """*contracts* without the ends in non-production code, and how many were left out.

    Test code inside a production file (Rust's ``#[cfg(test)]``), read from *texts*,
    is left out as a test file is.

    The origin is the stored ``code_origin`` when the repo's index has one
    (handed to :meth:`RepoIndex.from_symbols`, else read through its session),
    else :func:`~repowise.core.code_origin.path_origin`. Only source code is
    judged: a schema document (an OpenAPI spec under ``docs/``, a ``.proto``,
    SQL) and a schema migration describe the contract wherever they sit.
    """
    from repowise.core.code_origin import is_migration_path
    from repowise.core.ingestion.languages.registry import REGISTRY

    code = REGISTRY.all_code_extensions()
    judged = {
        c.file_path
        for c in contracts
        if Path(c.file_path).suffix.lower() in code and not is_migration_path(c.file_path)
    }
    if not judged:
        return contracts, 0
    origins = await stored_origins(judged, repo_index)
    left_out = {p for p in judged if origins.get(p) in _NOT_CONTRACT_ORIGINS}
    in_test = _inline_test_lines(judged - left_out, texts or {})
    kept = [
        c
        for c in contracts
        if c.file_path not in left_out
        and not any(first <= (c.line or 0) <= last for first, last in in_test.get(c.file_path, ()))
    ]
    return kept, len(contracts) - len(kept)


async def _extract_one_repo(
    extraction: _RepoExtraction, alias: str, repo_path: Path
) -> tuple[list[Contract], dict[str, int]]:
    """One repo's contracts plus the counters its extractors filled in.

    The counters are the denominator half of any coverage figure, so they
    travel with the contracts.
    """
    from .extractors import merge_openapi_providers
    from .extractors.base import held_source_files, iter_source_files
    from .extractors.library_calls import (
        LIBRARY_CALLS_CUT_STAT,
        resolve_library_calls,
        with_resolved_calls,
    )
    from .unmounted_routes import UNMOUNTED_PROVIDERS_STAT, drop_unmounted_providers

    code_surface = extraction.code_surface
    contracts: list[Contract] = []

    extractors = _enabled_extractors(extraction.contract_config, extraction.routes_only)
    code_rows = code_surface.for_repo(alias)
    if not extractors and not code_rows:
        return contracts, dict(code_surface.stats.get(alias, {}))

    # One walk per repo over the union of the extractors' extensions, shared by all.
    wanted: frozenset[str] = frozenset()
    for extractor in extractors:
        wanted |= extractor.source_extensions()
    exclude = extraction.exclude
    # Table contracts read files no index holds: larger SQL dumps, and includes of any language.
    held = None if extraction.contract_config.detect_data else extraction.held
    files = await asyncio.to_thread(
        lambda: list(
            iter_source_files(repo_path, wanted, exclude, sql_contracts=True)
            if held is None
            else held_source_files(repo_path, held, wanted, exclude)
        )
    )

    # The symbols ingestion persisted for this repo; None leaves the regex
    # dialects as the only path. Read again by bind_symbol_ids below.
    workspace_index = extraction.workspace_index
    repo_index = workspace_index.get(alias) if workspace_index is not None else None

    # The HTTP extractor counts located-but-unresolved client calls here, the
    # honest half of any recall figure. files_walked / walks keep the
    # one-walk-per-repo invariant assertable.
    stats: dict[str, int] = {}
    stats["files_walked"] = len(files)
    stats["walks"] = 1

    for extractor in extractors:
        kwargs = _extractor_kwargs(extractor, repo_index, stats, extraction)
        found = await asyncio.to_thread(
            _run_extractor, extractor, repo_path, alias, exclude, files, kwargs
        )
        for c in found:
            c.meta.setdefault(EXTRACTION_LAYER_KEY, LAYER_REGEX)
        contracts.extend(found)

    # Python calls whose URL is built away from the call, read through the stored graph.
    if extraction.contract_config.detect_http and not extraction.routes_only:
        sources = {path: content for path, _suffix, content in files}
        resolved = await resolve_library_calls(alias, repo_index, sources)
        contracts = with_resolved_calls(contracts, resolved)
        if cut := sum(call.cut_short for call in resolved):
            stats[LIBRARY_CALLS_CUT_STAT] = cut

    # Before binding, so a code provider's pre-set symbol id flows into
    # attach_signature_schemas and its parameter list becomes the schema.
    contracts.extend(code_rows)
    stats.update(code_surface.stats.get(alias, {}))

    # The probe still sees every end a dialect read: a call left out for its
    # origin was recognised, not missed.
    read = contracts
    texts = {path: text for path, _suffix, text in files}
    contracts, dropped = await _production_ends(contracts, repo_index, texts)
    if dropped:
        stats[NON_PRODUCTION_ENDS_STAT] = dropped
    # A route only a never-mounted copy of a register function declares is not served.
    contracts, unmounted = await drop_unmounted_providers(contracts, repo_index, files)
    if unmounted:
        stats[UNMOUNTED_PROVIDERS_STAT] = unmounted

    services = extraction.services_by_repo.get(alias, NO_SERVICES)
    for c in contracts:
        c.service = services.service_of(c.file_path)

    # The OpenAPI document and a framework route describe one provider: keep the
    # code-backed identity, enriched with the spec's wire shape.
    contracts = merge_openapi_providers(contracts, stats)

    stats.update(bind_symbol_ids(contracts, repo_index, root=repo_path, texts=texts))
    stats.update(attach_signature_schemas(contracts, repo_index))

    # The calls no dialect read, the miss half of any coverage figure.
    if not extraction.routes_only:
        stats.update(
            await asyncio.to_thread(
                _probe_misses,
                files,
                read,
                extraction.contract_config.detect_topics,
                extraction.probe_hits,
            )
        )

    unresolved = stats.get("http_consumer_unresolved", 0)
    if unresolved:
        _log.info(
            "%s: %d HTTP client call(s) located but their path could not be "
            "resolved statically; counted, not extracted",
            alias,
            unresolved,
        )
    return contracts, stats


def _probe_misses(
    files: list[Any],
    contracts: list[Contract],
    detect_topics: bool,
    hits: ProbeHits | None = None,
) -> dict[str, int]:
    """The network probe's counts: HTTP calls, then messaging SDK calls, no dialect read."""
    from .network_probe import (
        MESSAGE_PROBE_ROWS,
        UNRECOGNISED_CALL_FILES_STAT,
        UNRECOGNISED_MESSAGE_FILES_STAT,
        count_unrecognised_call_files,
    )

    consumer_files = {c.file_path for c in contracts if c.role == "consumer"}
    out = {
        UNRECOGNISED_CALL_FILES_STAT: count_unrecognised_call_files(
            files, consumer_files, hits=hits
        )
    }
    if detect_topics:
        # A publish is a provider, so any topic contract excuses a messaging file.
        topic_files = {c.file_path for c in contracts if c.contract_type == "topic"}
        out[UNRECOGNISED_MESSAGE_FILES_STAT] = count_unrecognised_call_files(
            files, topic_files, MESSAGE_PROBE_ROWS, hits
        )
    return out


def _merge_repo_results(
    repo_paths: dict[str, Path],
    fresh: dict[str, tuple[list[Contract], dict[str, int]]],
    prior: ContractStore,
    heads: dict[str, str | None],
    config_fp: str,
    now_iso: str,
    workspace_index: WorkspaceIndex | None,
    services_fps: dict[str, str],
) -> tuple[list[Contract], dict[str, dict[str, int]], dict[str, dict[str, str]]]:
    """Merge fresh and carried-forward repos into ``(contracts, stats, provenance)``.

    Walks the CURRENT repo set, so a repo that left the workspace or lost its
    index is never visited: that is the deletion, with no prune step to forget.
    """
    from ..ingestion.change_detector import has_working_tree_changes

    reformatted = prior.version != CONTRACTS_VERSION
    all_contracts: list[Contract] = []
    extraction_stats: dict[str, dict[str, int]] = {}
    provenance: dict[str, dict[str, str]] = {}
    for alias in repo_paths:
        if alias in fresh:
            repo_contracts, repo_stats = fresh[alias]
            head = heads[alias]
            provenance[alias] = {
                "head": head or "",
                "extracted_at": now_iso,
                "config_fp": config_fp,
                SERVICES_FP_KEY: services_fps.get(alias, ""),
                INDEXED_KEY: "1" if workspace_index and workspace_index.get(alias) else "",
                EDITED_KEY: (
                    "1" if reformatted and has_working_tree_changes(repo_paths[alias]) else ""
                ),
            }
        else:
            # Rows, counters and stamp move as one unit, so the coverage ratio
            # never mixes a numerator and denominator from different commits.
            repo_contracts = prior.rows_for_repo(alias)
            repo_stats = prior.extraction_stats.get(alias, {})
            provenance[alias] = dict(prior.repo_provenance.get(alias, {}))
        all_contracts.extend(repo_contracts)
        if repo_stats:
            extraction_stats[alias] = repo_stats
    return all_contracts, extraction_stats, provenance
