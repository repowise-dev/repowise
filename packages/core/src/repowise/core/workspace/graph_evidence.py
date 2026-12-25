"""How much evidence the system graph rests on, stated once for every view.

A graph with no cross-service edges scores as perfectly decoupled, has no
cycles and no blast radius, which reads as a clean result when it means
nothing was linked. :func:`graph_evidence` names that state once, from the
graph alone, so the metrics, ``workspace check``, blast radius, test impact,
diagnostics, MCP and REST all say the same thing about the same artifact:

* ``insufficient``: fewer than two services carry a contract, or no structural
  edge joins any two. Scores, cycle verdicts and impact sets are not determined.
* ``partial``: edges exist, but part of the estate is out of sight (only build
  references, services with no link to another service, repos that yielded no
  contracts). Figures are computed and carry the reasons beside them, and a
  score is shown with its :attr:`~GraphEvidence.coverage`.
* ``measured``: every service takes part in a runtime dependency.

Pure and I/O-free. Each rule is one entry in :data:`_RULES`, so a new kind of
missing evidence is one function and one registry line.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from repowise.core.workspace.system_graph import SystemGraph

EVIDENCE_MEASURED = "measured"
EVIDENCE_PARTIAL = "partial"
EVIDENCE_INSUFFICIENT = "insufficient"

#: Cap on the names a reason lists; its count is always the true one.
_MAX_NAMED = 8


@dataclass(frozen=True)
class EvidenceReason:
    """One reason the evidence is short of measured, with the subjects it names."""

    code: str
    state: str  # the state this reason alone implies: partial | insufficient
    message: str
    subjects: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "state": self.state,
            "message": self.message,
            "subjects": self.subjects,
        }


@dataclass(frozen=True)
class GraphEvidence:
    """The evidence state of one system graph, plus the counts behind it."""

    state: str
    reasons: list[EvidenceReason]
    services: int
    services_covered: int  # those a runtime edge reaches
    repos: int
    runtime_edges: int
    build_edges: int
    providers: int
    consumers: int

    @property
    def determined(self) -> bool:
        """False when a score, cycle verdict or impact set would be vacuous."""
        return self.state != EVIDENCE_INSUFFICIENT

    @property
    def summary(self) -> str:
        """The reasons as one sentence, empty when measured."""
        return "; ".join(r.message for r in self.reasons)

    @property
    def coverage(self) -> str:
        """How much of the workspace a score rests on, in words. Every view prints this one."""
        if self.services < 2:
            return "too few services to score"
        covered = (
            f"all {self.services}"
            if self.services_covered == self.services
            else f"{self.services_covered} of {self.services}"
        )
        text = f"calls, events or shared data link {covered} services"
        unread = sum(len(r.subjects) for r in self.reasons if r.code == "repos_without_contracts")
        if unread:
            text += f"; nothing to link found in {unread} of {self.repos} repositories"
        return text

    def to_dict(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "determined": self.determined,
            "coverage": self.coverage,
            "summary": self.summary,
            "reasons": [r.to_dict() for r in self.reasons],
            "services": self.services,
            "services_covered": self.services_covered,
            "runtime_edges": self.runtime_edges,
            "build_edges": self.build_edges,
            "providers": self.providers,
            "consumers": self.consumers,
        }


@dataclass(frozen=True)
class _Facts:
    """What every rule reads, computed once per graph."""

    services: list[str]
    runtime_edges: int
    build_edges: int
    providers: int
    consumers: int
    connected: set[str]
    called: set[str]  # the part of ``connected`` a runtime edge reaches
    walked_repos: list[str]
    node_repos: set[str]
    routes_left_out: dict[str, int]


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


def _named(subjects: list[str]) -> str:
    shown = ", ".join(subjects[:_MAX_NAMED])
    extra = len(subjects) - _MAX_NAMED
    return f"{shown}, +{extra} more" if extra > 0 else shown


def _too_few_services(facts: _Facts) -> EvidenceReason | None:
    if len(facts.services) >= 2:
        return None
    count = len(facts.services)
    return EvidenceReason(
        code="too_few_services",
        state=EVIDENCE_INSUFFICIENT,
        message=(
            "no service carries a contract"
            if count == 0
            else "only one service carries a contract, so there is nothing to relate it to"
        ),
        subjects=list(facts.services),
    )


def _no_cross_service_edges(facts: _Facts) -> EvidenceReason | None:
    if len(facts.services) < 2 or facts.runtime_edges or facts.build_edges:
        return None
    return EvidenceReason(
        code="no_cross_service_edges",
        state=EVIDENCE_INSUFFICIENT,
        message=(
            f"no dependency between services was detected ({_count(facts.providers, 'provider')} "
            f"and {_count(facts.consumers, 'consumer')} located, none linked across services)"
        ),
    )


def _build_edges_only(facts: _Facts) -> EvidenceReason | None:
    if facts.runtime_edges or not facts.build_edges:
        return None
    return EvidenceReason(
        code="build_edges_only",
        state=EVIDENCE_PARTIAL,
        message=(
            "every detected dependency is a build reference "
            f"({_count(facts.build_edges, 'package or project edge')}); no runtime call, event or shared table was linked"
        ),
    )


def _services_without_runtime_edge(facts: _Facts) -> EvidenceReason | None:
    if not facts.runtime_edges:
        return None  # no runtime edge at all: _build_edges_only owns that case
    unread = [s for s in facts.services if s in facts.connected - facts.called]
    if not unread:
        return None
    return EvidenceReason(
        code="services_without_runtime_edge",
        state=EVIDENCE_PARTIAL,
        message=(
            f"{len(unread)} of {len(facts.services)} services {'is' if len(unread) == 1 else 'are'} linked only by a package "
            f"or project reference: {_named(unread)}"
        ),
        subjects=unread,
    )


def _isolated_services(facts: _Facts) -> EvidenceReason | None:
    if not facts.connected:
        return None  # nothing is connected: the edge rules above own that case
    isolated = [s for s in facts.services if s not in facts.connected]
    if not isolated:
        return None
    return EvidenceReason(
        code="isolated_services",
        state=EVIDENCE_PARTIAL,
        message=(
            f"{len(isolated)} of {_count(len(facts.services), 'service')} {'has' if len(isolated) == 1 else 'have'} no dependency "
            f"on another service in either direction: {_named(isolated)}"
        ),
        subjects=isolated,
    )


def _repos_without_contracts(facts: _Facts) -> EvidenceReason | None:
    missing = [r for r in facts.walked_repos if r not in facts.node_repos]
    if not missing:
        return None
    return EvidenceReason(
        code="repos_without_contracts",
        state=EVIDENCE_PARTIAL,
        message=(
            f"{_count(len(missing), 'repo')} read but with no contracts found, so not in the graph: "
            f"{_named(missing)}"
        ),
        subjects=missing,
    )


def _routes_left_out(facts: _Facts) -> EvidenceReason | None:
    if not facts.routes_left_out:
        return None
    by_repo = [f"{repo} {n}" for repo, n in sorted(facts.routes_left_out.items())]
    return EvidenceReason(
        code="routes_left_out",
        state=EVIDENCE_PARTIAL,
        message=(
            f"{sum(facts.routes_left_out.values())} route(s) were found but left out, because "
            f"the code does not settle the path they are served at: {_named(by_repo)}"
        ),
        subjects=sorted(facts.routes_left_out),
    )


#: Every rule, in reporting order. A rule returns a reason or None.
_RULES: tuple[Callable[[_Facts], EvidenceReason | None], ...] = (
    _too_few_services,
    _no_cross_service_edges,
    _build_edges_only,
    _services_without_runtime_edge,
    _isolated_services,
    _repos_without_contracts,
    _routes_left_out,
)


def _facts(graph: SystemGraph) -> _Facts:
    services = sorted(n.id for n in graph.nodes)
    known = set(services)
    runtime = build = 0
    connected: set[str] = set()
    called: set[str] = set()
    for edge in graph.edges:
        if not edge.structural or edge.source not in known or edge.target not in known:
            continue
        if edge.family == "build":  # a manifest or package reference, not a call
            build += 1
        else:
            runtime += 1
            called.update((edge.source, edge.target))
        connected.update((edge.source, edge.target))
    diagnostics = graph.diagnostics
    return _Facts(
        services=services,
        runtime_edges=runtime,
        build_edges=build,
        providers=diagnostics.total_providers,
        consumers=diagnostics.total_consumers,
        connected=connected,
        called=called,
        walked_repos=sorted(graph.repo_provenance),
        node_repos={n.repo for n in graph.nodes},
        routes_left_out=diagnostics.http_routes_unresolved,
    )


def graph_evidence(graph: SystemGraph) -> GraphEvidence:
    """The evidence state of *graph*: measured, partial or insufficient, with reasons.

    The state is the worst any rule implies. Pure; linear in nodes and edges.
    """
    facts = _facts(graph)
    reasons = [r for rule in _RULES if (r := rule(facts)) is not None]
    if any(r.state == EVIDENCE_INSUFFICIENT for r in reasons):
        state = EVIDENCE_INSUFFICIENT
    elif reasons:
        state = EVIDENCE_PARTIAL
    else:
        state = EVIDENCE_MEASURED
    return GraphEvidence(
        state=state,
        reasons=reasons,
        services=len(facts.services),
        services_covered=len(facts.called),
        repos=len(facts.walked_repos),
        runtime_edges=facts.runtime_edges,
        build_edges=facts.build_edges,
        providers=facts.providers,
        consumers=facts.consumers,
    )
