"""How the drawn links are graded against the labelled connections between services.

The unit is a pair of services plus a kind: ``(from, to, kind)``, one call being
enough. Nothing here extracts a contract or reads a repository. The rules:

- A link is placed on the labelled services by its two files, the longest labelled
  path winning. A library compiled into several services places it on each of them.
  An end with no file is placed by the service the link names. With no service either it
  is the whole repository, and counts only when that is one labelled service.
- A ``real`` pair is *found* when a link of its kind joins the two services, else
  *missed*. Pairs that need no answer are never counted as missed or wrong: ``either``
  (true, but a map may leave it out) and ``runtime`` (no source says who is called).
- A link is *wrong* when no pair of its kind, ``real`` or ``either``, joins its
  services. Both ends in one service, or an end no label places, is no wrong pair.
- An ``external`` service is *named* when a call of its caller carries its host.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

REAL, EITHER, RUNTIME, EXTERNAL = "real", "either", "runtime", "external"
STATUSES = (REAL, EITHER, RUNTIME, EXTERNAL)

#: The label's kind for each contract type that is graded.
KINDS = {"http": "http", "grpc": "grpc", "topic": "topic", "data": "table"}

#: What the two ends of a pair are called, by kind.
ENDS = {
    "http": ("call", "route"),
    "grpc": ("call", "method"),
    "topic": ("reader", "sender"),
    "table": ("use", "creator"),
}

#: How far a contract's line may be from the label's to be the end the label cites.
NEAR_LINES = 15

SETTINGS = (".conf", ".yml", ".yaml", ".properties")

#: The verdict of a pair a run has no row for.
GONE = "not shown"

NOT_JOINED = "both ends read, not joined"
ONE_SERVICE = "both ends read, as one service"

#: The two services, each as ``(system, name)``, and the kind.
PairId = tuple[tuple[str, str], tuple[str, str], str]


@dataclass(frozen=True, slots=True)
class Service:
    system: str
    name: str
    #: ``repo:path`` of all its code. The first one is where it lives.
    paths: tuple[str, ...]

    @property
    def home(self) -> str:
        return self.paths[0].partition(":")[0]


@dataclass(frozen=True, slots=True)
class Connection:
    system: str
    source: str
    target: str
    kind: str
    status: str
    #: ``repo:file:line`` of the call, then of what answers it.
    ends: tuple[str, ...]

    @property
    def key(self) -> str:
        return pair_key(self.system, self.source, self.target, self.kind)


@dataclass(slots=True)
class Result:
    """What one workspace shows of the connections labelled inside it."""

    real: list[Connection] = field(default_factory=list)
    found: set[str] = field(default_factory=set)
    #: Each missed pair, with the end that was not read.
    missed: dict[str, str] = field(default_factory=dict)
    #: Each pair shown that is not real, with one link that draws it.
    wrong: dict[str, str] = field(default_factory=dict)
    runtime: int = 0
    #: Each external service, and whether a call names it.
    external: dict[str, bool] = field(default_factory=dict)
    #: Links with an end in no labelled service.
    unplaced: int = 0


def pair_key(system: str, source: str, target: str, kind: str) -> str:
    return f"{system}: {source} -> {target} ({kind})"


def parse_connections(text: str) -> tuple[list[Service], list[Connection]]:
    services, connections = [], []
    for row in text.splitlines():
        if not row or row.startswith("#"):
            continue
        what, *cells = row.split(" | ")
        if what == "service":
            system, name, paths = cells
            services.append(Service(system, name, tuple(paths.split(", "))))
        else:
            *cells, ends = cells
            connections.append(Connection(*cells, tuple(ends.split(" -> "))))
    return services, connections


class Placer:
    """The labelled services a file belongs to."""

    def __init__(self, services: Iterable[Service]) -> None:
        self._by_path: dict[tuple[str, str], set[Service]] = {}
        for service in services:
            for path in service.paths:
                repo, _, folder = path.partition(":")
                self._by_path.setdefault((repo, folder), set()).add(service)

    def services(self, repo: str, file: str, service: str | None = None) -> set[Service]:
        """Those with the longest path over *file*, or over the folder *service* with no file.

        With neither, the end is the repository: a service when it holds only that one.
        """
        if not file and not service:
            whole = {s for (r, _), found in self._by_path.items() if r == repo for s in found}
            return whole if len(whole) == 1 else set()
        file = file or f"{service}/_"
        parts = file.split("/")
        for depth in range(len(parts), -1, -1):
            if found := self._by_path.get((repo, "/".join(parts[:depth]))):
                return found
        return set()


def grade_connections(
    services: Iterable[Service],
    connections: Iterable[Connection],
    contracts: Iterable[Any],
    links: Iterable[Any],
    repos: Iterable[str],
) -> Result:
    """What the *links* of a workspace of *repos* show of the *connections* inside it."""
    repos, contracts = set(repos), list(contracts)
    services = [s for s in services if s.home in repos]
    inside = {(s.system, s.name) for s in services}
    result, placer = Result(), Placer(services)
    allowed: dict[PairId, Connection] = {}
    for c in connections:
        if (c.system, c.source) not in inside:
            continue
        if c.status == RUNTIME:
            result.runtime += 1
        elif c.status == EXTERNAL:
            result.external[c.key] = _names_host(c, contracts, placer)
        elif (c.system, c.target) in inside:
            allowed[(c.system, c.source), (c.system, c.target), c.kind] = c
            if c.status == REAL:
                result.real.append(c)
    for link in links:
        if link.contract_type in KINDS:
            _place(link, placer, allowed, result)
    for c in result.real:
        if c.key not in result.found:
            result.missed[c.key] = _missing_end(c, contracts)
    return result


def _place(link: Any, placer: Placer, allowed: Mapping[PairId, Connection], result: Result) -> None:
    """Count the pairs *link* shows."""
    kind = KINDS[link.contract_type]
    sources = placer.services(link.consumer_repo, link.consumer_file, link.consumer_service)
    targets = placer.services(link.provider_repo, link.provider_file, link.provider_service)
    if not sources or not targets:
        result.unplaced += 1
        return
    true = [
        allowed[key]
        for s in sources
        for t in targets
        if (key := ((s.system, s.name), (t.system, t.name), kind)) in allowed
    ]
    result.found.update(c.key for c in true if c.status == REAL)
    # A library is on both sides when the caller and the server compile it.
    if not true and not sources & targets:
        source, target = (
            min(side, key=lambda s: (s.system, s.name)) for side in (sources, targets)
        )
        name = target.name if target.system == source.system else f"{target.system}/{target.name}"
        result.wrong.setdefault(
            pair_key(source.system, source.name, name, kind),
            f"{link.consumer_repo}:{link.consumer_file} -> "
            f"{link.provider_repo}:{link.provider_file} {link.contract_id}",
        )


def _names_host(c: Connection, contracts: Iterable[Any], placer: Placer) -> bool:
    return any(
        row.role == "consumer"
        and row.meta.get("host") == c.target
        and any(
            (s.system, s.name) == (c.system, c.source)
            for s in placer.services(row.repo, row.file_path)
        )
        for row in contracts
    )


def _missing_end(c: Connection, contracts: Iterable[Any]) -> str:
    """Which end the label cites has no contract of its kind and side near it."""
    read = [
        {
            (row.repo, row.service)
            for row in contracts
            if KINDS.get(row.contract_type) == c.kind and row.role == role and _near(row, end)
        }
        for role, end in zip(("consumer", "provider"), c.ends, strict=True)
    ]
    # A server cited by its settings (a port, a management path) shows no route to read there.
    judged = [True, not c.ends[1].rpartition(":")[0].endswith(SETTINGS)]
    ends = zip(ENDS[c.kind], read, judged, strict=True)
    absent = [name for name, rows, judge in ends if judge and not rows]
    if absent:
        return " and ".join(absent) + " not read"
    return ONE_SERVICE if read[0] == read[1] and len(read[0]) == 1 else NOT_JOINED


def _near(contract: Any, end: str) -> bool:
    where, _, line = end.rpartition(":")
    return where == f"{contract.repo}:{contract.file_path}" and (
        contract.line is None or abs(contract.line - int(line)) <= NEAR_LINES
    )


def interval(hits: int, total: int) -> tuple[float, float]:
    """The 95 % Wilson interval of *hits* in *total*."""
    if not total:
        return 0.0, 1.0
    z, share = 1.96, hits / total
    middle = share + z * z / (2 * total)
    spread = z * math.sqrt(share * (1 - share) / total + z * z / (4 * total * total))
    scale = 1 + z * z / total
    return max(0.0, (middle - spread) / scale), min(1.0, (middle + spread) / scale)


def connection_moves(
    before: Mapping[str, str], after: Mapping[str, str]
) -> tuple[list[str], list[str]]:
    """``(better, worse)`` between two runs' verdicts, by pair.

    ``found`` and ``missed`` are of a real pair. Any other verdict is a fault that has a
    row only while it is there: a new one is worse and a gone one better.
    """
    better, worse = [], []
    for key in before.keys() | after.keys():
        old, new = before.get(key, GONE), after.get(key, GONE)
        if old != new:
            side = better if new == "found" or (new == GONE and old != "found") else worse
            side.append(f"{key}: {old} -> {new}")
    return sorted(better), sorted(worse)
