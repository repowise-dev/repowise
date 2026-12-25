"""What kind of part each box of the system map is: the one list of kinds, and the rules.

The system graph's ``kind`` and the run view's ``part_kind`` both hold one of
:data:`PART_KINDS`. A kind is set when its evidence stands alone. Where evidence is
missing, or says two things, the part is a ``service``, and a store is a ``store``.
A folder's name is never evidence.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

from repowise.core.build_units.model import path_language
from repowise.core.build_units.services import NO_SERVICES, RepoServices
from repowise.core.entries.by_service import ServiceStarts
from repowise.core.entries.model import API, CLI, CONSUMER, PROGRAM, ROUTE, UI_PAGE
from repowise.core.ingestion.models import TS_JS_LANGUAGES

from .deployed import APP, deployed_units
from .extractors.masstransit import names_itself
from .service_names import ServiceNameMap
from .service_names.images import CACHE, DATABASE, HOLDS, QUEUE, SEARCH

if TYPE_CHECKING:
    from .contracts import Contract, ContractStore

SERVICE = "service"
FRONTEND = "frontend"
COMMAND = "cli"
GATEWAY = "gateway"
WORKER = "worker"
JOB = "job"
LIBRARY = "library"
PLUGIN = "plugin"
STORE = "store"
EXTERNAL = "external"

PART_KINDS = (
    SERVICE, FRONTEND, COMMAND, GATEWAY, WORKER, JOB, LIBRARY, PLUGIN,
    DATABASE, CACHE, SEARCH, QUEUE, STORE, EXTERNAL,
)  # fmt: skip

#: How many programs a gateway forwards to. One forwarded path is a program with a proxy in it.
MIN_ROUTED = 2
#: The entries a program a person runs by name can have.
_OF_A_COMMAND = frozenset({PROGRAM, CLI, API})
_ANSWERS = frozenset({"http", "grpc", "socket"})


@dataclass
class _Evidence:
    """What the contracts and the deploy files say of one service."""

    #: The languages of the files that answer calls.
    answers_in: set[str]
    reads_topics: bool = False
    #: A deploy file or a Dockerfile runs it.
    deployed: bool = False
    #: For each program of it that a deploy file keeps, whether it runs on a schedule.
    scheduled: list[bool] = field(default_factory=list)
    has_port: bool = False
    #: Another service of its repo ships it.
    shipped: bool = False
    #: The services its configuration forwards paths to.
    routes_to: set[tuple[str, str]] = field(default_factory=set)


def code_kinds(
    store: ContractStore,
    services_by_repo: Mapping[str, RepoServices],
    shipped_by_repo: Mapping[str, Collection[str]],
    starts_by_repo: Mapping[str, Mapping[str, ServiceStarts]],
) -> dict[tuple[str, str | None], str]:
    """The kind of the code of each ``(repo, service)``; one with nothing to say is left out.

    *shipped_by_repo* has the services of each repo that another service of it ships.
    """
    found = _evidence(store, services_by_repo)
    for repo, shipped in shipped_by_repo.items():
        for path in shipped:
            found[repo, path].shipped = True
    starts = {
        (repo, path or None): starts
        for repo, by_path in starts_by_repo.items()
        for path, starts in by_path.items()
    }
    kinds = {
        service: _code_kind(starts.get(service), found[service]) for service in {*starts, *found}
    }
    return {service: kind for service, kind in kinds.items() if kind != SERVICE}


def own_code_kinds(
    store: ContractStore,
    services_by_repo: Mapping[str, RepoServices],
    shipped_by_repo: Mapping[str, Collection[str]],
    starts_by_repo: Mapping[str, Mapping[str, ServiceStarts]],
) -> dict[tuple[str, str | None], str]:
    """:func:`code_kinds` that each repo says on its own, and no other repo speaks against.

    For rows a reader may see without the other repos: no kind is known from one of them.
    """
    known = code_kinds(store, services_by_repo, shipped_by_repo, starts_by_repo)
    names = ServiceNameMap.from_dict(store.service_names)
    own: dict[tuple[str, str | None], str] = {}
    for repo in {repo for repo, _ in known}:
        alone = replace(
            store,
            contracts=store.rows_for_repo(repo),
            service_names=names.for_repo(repo).to_dict(),
        )
        own |= code_kinds(
            alone,
            {repo: services_by_repo.get(repo, NO_SERVICES)},
            {repo: shipped_by_repo.get(repo, ())},
            {repo: starts_by_repo.get(repo, {})},
        )
    return {service: kind for service, kind in own.items() if known.get(service) == kind}


def _evidence(
    store: ContractStore, services_by_repo: Mapping[str, RepoServices]
) -> defaultdict[tuple[str, str | None], _Evidence]:
    found: defaultdict[tuple[str, str | None], _Evidence] = defaultdict(lambda: _Evidence(set()))
    for contract in store.contracts:
        _read_contract(found[contract.repo, contract.service], contract)
    names = ServiceNameMap.from_dict(store.service_names)
    for unit in deployed_units(names, services_by_repo).units:
        if unit.kind == APP and not unit.once:
            row = found[unit.repo, unit.service]
            row.deployed = True
            row.has_port |= bool(unit.ports)
            row.scheduled.append(any(w.schedule for w in unit.workloads))
    # A Dockerfile no deploy file starts is no unit, and says the same.
    for image in names.images:
        services = services_by_repo.get(image.repo, NO_SERVICES)
        for file in (image.file, f"{image.folder}/_".lstrip("/")):
            row = found[image.repo, services.service_of(file)]
            row.deployed = True
            row.has_port |= bool(image.ports)
    for route in names.routes:
        if route.gateway_service is not None and route.repo:
            row = found[route.gateway, route.gateway_service or None]
            row.routes_to.add((route.repo, route.service or route.name))
    return found


def _read_contract(row: _Evidence, contract: Contract) -> None:
    if contract.role == "provider" and contract.contract_type in _ANSWERS:
        row.answers_in.add(path_language(contract.file_path))
    elif contract.role == "consumer" and contract.contract_type == "topic":
        # Where another repo names the topic, that repo may be hidden from the reader.
        row.reads_topics |= names_itself(contract)


def _code_kind(starts: ServiceStarts | None, found: _Evidence) -> str:
    """The kind *starts* and *found* agree on. None is a service whose starts are not known."""
    if starts is None:
        return SERVICE
    answers = bool(found.answers_in) or ROUTE in starts.kinds
    if (kind := _kind_by_deploy(starts, found, answers)) is not None:
        return kind
    if starts.is_plugin or found.shipped:
        return _package_kind(starts, found, answers)
    if UI_PAGE in starts.kinds:
        # A page framework serves routes beside its pages. A server in another language is one.
        return FRONTEND if found.answers_in <= TS_JS_LANGUAGES else SERVICE
    return SERVICE if answers else _program_kind(starts, found)


def _kind_by_deploy(starts: ServiceStarts, found: _Evidence, answers: bool) -> str | None:
    """What the deploy files and the configuration say, None when they leave it open."""
    if found.scheduled and all(found.scheduled):
        return SERVICE if answers else JOB
    if len(found.scheduled) > 1:  # several programs, and no kind is all of them
        return SERVICE
    # A web app forwards calls to its servers too.
    in_page = starts.in_browser or UI_PAGE in starts.kinds
    forwards = len(found.routes_to) >= MIN_ROUTED and not found.shipped
    return GATEWAY if forwards and not in_page else None


def _package_kind(starts: ServiceStarts, found: _Evidence, answers: bool) -> str:
    """A plugin or a library, unless it runs by itself too."""
    if starts.is_plugin:
        return SERVICE if answers or found.deployed or found.shipped else PLUGIN
    runs = answers or found.deployed or found.reads_topics or starts.kinds - {API}
    return SERVICE if runs else LIBRARY


def _program_kind(starts: ServiceStarts, found: _Evidence) -> str:
    """The kind of code that answers no calls."""
    if starts.in_browser:
        return FRONTEND
    if found.deployed:
        reads = found.reads_topics or CONSUMER in starts.kinds
        return WORKER if reads and not found.has_port else SERVICE
    only_commands = starts.is_command and CLI in starts.kinds and not found.reads_topics
    return COMMAND if only_commands and starts.kinds <= _OF_A_COMMAND else SERVICE


def store_kind(product: str, *, carries_jobs: bool = False) -> str:
    """What a store or broker running *product* holds. A cache a job queue uses is more than one."""
    kind = HOLDS.get(product, STORE)
    return STORE if kind == CACHE and carries_jobs else kind


__all__ = ["PART_KINDS", "code_kinds", "own_code_kinds", "store_kind"]
