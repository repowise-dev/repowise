"""Extraction diagnostics — explain the cross-repo contract link count.

Derived purely from the contracts + matched links already produced by
:mod:`repowise.core.workspace.contracts`. Answers the question a workspace
owner actually asks: *"why are there so few links?"* — by reporting, per repo
and contract type, how many providers and consumers were found, which consumers
went unmatched and why, and which providers have no consumer at all.

This module performs no I/O and has no DB dependency. It consumes the same
:class:`Contract` / :class:`ContractLink` objects the matcher emits, so it is
cheap to compute alongside contract extraction and trivial to unit test.

The serialized :class:`ExtractionDiagnostics` is embedded in the system-graph
artifact (see :mod:`repowise.core.workspace.system_graph`) and surfaced through
``GET /api/workspace/diagnostics`` and ``repowise workspace diagnostics``.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field, replace
from typing import Any

from repowise.core.workspace.code_api import CODE_CONTRACT_TYPE
from repowise.core.workspace.contracts import (
    ROUTES_UNRESOLVED_STAT,
    TOPIC_KIND_BINDING,
    TOPIC_NAMES_UNRESOLVED_STAT,
    Contract,
    ContractLink,
    normalize_contract_id,
    same_service,
)
from repowise.core.workspace.extractors.http.paths import PREFIX_ADDS_PATH, UNREAD_PREFIX_KEY
from repowise.core.workspace.matching import MATCHERS
from repowise.core.workspace.matching.common import (
    AMBIGUOUS_PROVIDER,
    declared_grpc_names,
    match_id,
    shared_idl,
)
from repowise.core.workspace.matching.schemas import SchemaScripts
from repowise.core.workspace.network_probe import (
    UNRECOGNISED_CALL_FILES_STAT,
    UNRECOGNISED_MESSAGE_FILES_STAT,
    outside_runtime,
)
from repowise.core.workspace.origins import EXTRACTION_LAYER_KEY, LAYER_REGEX
from repowise.core.workspace.signature_schema import SCHEMA_SOURCE

# ---------------------------------------------------------------------------
# Constants (single source of truth)
# ---------------------------------------------------------------------------

#: Links at or below this confidence are reported as "weak" — a candidate match
#: or a low-confidence extraction a reviewer may want to eyeball. Kept here so
#: every consumer (core, server, CLI) reads one cutoff.
WEAK_LINK_CONFIDENCE_THRESHOLD = 0.4


class UnmatchedReason:
    """Why a consumer contract never formed a cross-repo link."""

    #: No provider anywhere declares a route/service/topic with this id.
    NO_PROVIDER = "no_provider"
    #: The only matching provider(s) live in the same repo + service, so the
    #: call is intra-service and intentionally not surfaced as a cross-repo link.
    #: Such a consumer is served, so it goes to ``in_service_consumers``, never
    #: to the unmatched list.
    INTERNAL_ONLY = "internal_only"
    #: A cross-service provider with a matching id exists, but no link was
    #: formed (e.g. an HTTP path that only the candidate pass could bridge and
    #: did not). Rare; flags a potential matcher gap worth inspecting.
    UNLINKED = "unlinked"
    #: The call targets a literal third-party host (Stripe, Formspree, …) that is
    #: not a workspace service, so it is intentionally excluded from matching.
    EXTERNAL_HOST = "external_host"
    #: Two or more repos serve the call's route and neither its host nor its
    #: base says which one it reaches, so it links to none of them.
    AMBIGUOUS_PROVIDER = "ambiguous_provider"
    #: The path starts with what a function returns and that was not read, so the call's
    #: full path is unknown. It says nothing about whether the route exists.
    UNKNOWN_PREFIX = "unknown_prefix"


#: The closed set, for the wire copies that have to agree with it.
UNMATCHED_REASON_VALUES = (
    UnmatchedReason.NO_PROVIDER,
    UnmatchedReason.INTERNAL_ONLY,
    UnmatchedReason.UNLINKED,
    UnmatchedReason.EXTERNAL_HOST,
    UnmatchedReason.AMBIGUOUS_PROVIDER,
    UnmatchedReason.UNKNOWN_PREFIX,
)


# ---------------------------------------------------------------------------
# Data models
# ---------------------------------------------------------------------------


@dataclass
class RepoDiagnostics:
    """Per-repo provider/consumer breakdown by contract type."""

    repo: str
    providers_by_type: dict[str, int] = field(default_factory=dict)
    consumers_by_type: dict[str, int] = field(default_factory=dict)
    provider_count: int = 0
    consumer_count: int = 0
    #: Contracts by the tier that produced them — ``index`` (the parsed symbol
    #: table) or ``regex`` (a text dialect). The regex share is where recall is
    #: least certain, so it is worth seeing per repo.
    providers_by_layer: dict[str, int] = field(default_factory=dict)
    consumers_by_layer: dict[str, int] = field(default_factory=dict)
    #: Calls that reached a confirmed HTTP wrapper but whose path could not be
    #: resolved statically. Real endpoint calls, located and then not named.
    http_consumers_unresolved: int = 0
    #: Broker calls located whose topic or queue name the file does not settle.
    topic_names_unresolved: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class RouteCallerUsage:
    """Who uses the function that makes a call with no route."""

    #: No caller in the workspace, nor any sign that a framework runs it.
    UNUSED = "unused"
    #: Called or referenced from code outside tests.
    USED = "used"
    TESTS_ONLY = "tests_only"
    #: None of these is proven, so nothing is said about its use.
    UNKNOWN = "unknown"


#: The closed set, for the wire copies that have to agree with it.
ROUTE_CALLER_USAGE_VALUES = (
    RouteCallerUsage.UNUSED,
    RouteCallerUsage.USED,
    RouteCallerUsage.TESTS_ONLY,
    RouteCallerUsage.UNKNOWN,
)


@dataclass
class MissingRoute:
    """What is known of an HTTP call that surely has no route (:mod:`.missing_routes`)."""

    #: The repo that should serve the call, and the commit its routes were read at.
    repo: str
    commit: str | None = None
    line: int | None = None
    #: The function that makes the call, when the index knows it.
    function: str | None = None
    usage: str = RouteCallerUsage.UNKNOWN
    #: Files outside tests that use the function.
    used_in: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> MissingRoute:
        return cls(
            repo=data["repo"],
            commit=data.get("commit"),
            line=data.get("line"),
            function=data.get("function"),
            usage=data.get("usage", RouteCallerUsage.UNKNOWN),
            used_in=list(data.get("used_in", [])),
        )


@dataclass
class UnmatchedConsumer:
    """A consumer contract that did not link to any provider, with the reason."""

    repo: str
    file_path: str
    contract_id: str
    contract_type: str
    reason: str  # one of UnmatchedReason
    #: Places in the file that make this same call. One row, however many.
    sites: int = 1
    #: Set only when the call surely has no route. Absent, the call is no more
    #: than unmatched, and no surface may say that its route is missing.
    missing_route: MissingRoute | None = None

    def to_dict(self) -> dict[str, Any]:
        row = asdict(self)
        if self.missing_route is None:
            del row["missing_route"]
        return row


@dataclass
class UnmatchedCounts:
    """How many consumers matched no provider, the one count every surface shows.

    A row is one contract id in one file for one reason. Calls to outside hosts are left out of
    ``total``: nothing in the workspace was meant to serve them.
    """

    #: Rows per contract type: ``http`` calls, ``data`` table reads and so on.
    by_type: dict[str, int] = field(default_factory=dict)
    outside_hosts: int = 0

    @property
    def total(self) -> int:
        return sum(self.by_type.values())

    def to_dict(self) -> dict[str, Any]:
        return {
            "total": self.total,
            "by_type": self.by_type,
            "outside_hosts": self.outside_hosts,
        }


@dataclass
class OrphanProvider:
    """A provider contract that no consumer (in any repo) calls."""

    repo: str
    file_path: str
    contract_id: str
    contract_type: str
    #: Other files of the same repo and service declaring the same id, such as
    #: a table's model and its migration. One orphan, not one per file.
    other_files: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class SymbolIdentity:
    """How many of one role's contracts bound to a symbol id, and out of what.

    Two denominators because they answer different questions. *total* is the
    honest workspace-wide share. *bound_ratio_indexed* excludes the files with
    no parsed symbols at all — ``.sql``, ``.proto``, anything in a repo without
    an index — which is what says whether the binding rule itself is working:
    no rule can reach a file the parser never saw.
    """

    total: int = 0
    bound: int = 0
    unindexed_file: int = 0

    def _ratio(self, denominator: int) -> float | None:
        return self.bound / denominator if denominator > 0 else None

    def to_dict(self) -> dict[str, Any]:
        return {
            "total": self.total,
            "bound": self.bound,
            "unindexed_file": self.unindexed_file,
            "bound_ratio": self._ratio(self.total),
            "bound_ratio_indexed": self._ratio(self.total - self.unindexed_file),
        }


@dataclass
class SchemaCoverage:
    """How many providers recovered a request schema, and out of what.

    Two denominators, for the same reason :class:`SymbolIdentity` carries two.
    *total* is the workspace-wide share. *recovered_ratio_eligible* excludes the
    providers no mapper could reach whatever it did — one bound to nothing, to a
    route-registration site, to a symbol with no parameter list, or to a language
    with no parameter grammar — and is what says whether the mapper is working.
    """

    total: int = 0
    bound: int = 0
    recovered: int = 0
    shared_symbol: int = 0
    unsupported_language: int = 0
    non_callable: int = 0

    @property
    def eligible(self) -> int:
        return (
            self.bound - self.shared_symbol - self.unsupported_language - self.non_callable
        )

    def _ratio(self, denominator: int) -> float | None:
        return self.recovered / denominator if denominator > 0 else None

    def to_dict(self) -> dict[str, Any]:
        return {
            "total": self.total,
            "bound": self.bound,
            "recovered": self.recovered,
            "shared_symbol": self.shared_symbol,
            "unsupported_language": self.unsupported_language,
            "non_callable": self.non_callable,
            "eligible": self.eligible,
            "recovered_ratio": self._ratio(self.total),
            "recovered_ratio_eligible": self._ratio(self.eligible),
        }


@dataclass
class CodeApiCoverage:
    """How much of the workspace's package surface became a ``code`` contract.

    Two denominators, as :class:`SchemaCoverage` carries two. *manifests* counts
    every manifest seen, so *published* against it says how much of the
    workspace declares a package at all; *linked_ratio* is over the providers
    actually emitted and says whether the consumer join is working.
    """

    manifests: int = 0
    published: int = 0
    unsupported_ecosystem: int = 0
    providers: int = 0
    consumers: int = 0
    linked_providers: int = 0

    def _ratio(self, numerator: int, denominator: int) -> float | None:
        return numerator / denominator if denominator > 0 else None

    def to_dict(self) -> dict[str, Any]:
        return {
            "manifests": self.manifests,
            "published": self.published,
            "unsupported_ecosystem": self.unsupported_ecosystem,
            "providers": self.providers,
            "consumers": self.consumers,
            "linked_providers": self.linked_providers,
            "published_ratio": self._ratio(self.published, self.manifests),
            "linked_ratio": self._ratio(self.linked_providers, self.providers),
        }


@dataclass
class OpenApiCoverage:
    """Bounded OpenAPI extraction coverage and explicit refusal reasons."""

    documents: int = 0
    parsed_documents: int = 0
    unresolved_documents: int = 0
    operations: int = 0
    providers: int = 0
    schemas_merged: int = 0
    spec_only_providers: int = 0
    request_states: dict[str, int] = field(default_factory=dict)
    response_states: dict[str, int] = field(default_factory=dict)
    refusal_reasons: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "documents": self.documents,
            "parsed_documents": self.parsed_documents,
            "unresolved_documents": self.unresolved_documents,
            "operations": self.operations,
            "providers": self.providers,
            "schemas_merged": self.schemas_merged,
            "spec_only_providers": self.spec_only_providers,
            "request_states": self.request_states,
            "response_states": self.response_states,
            "refusal_reasons": self.refusal_reasons,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> OpenApiCoverage:
        return cls(
            documents=data.get("documents", 0),
            parsed_documents=data.get("parsed_documents", 0),
            unresolved_documents=data.get("unresolved_documents", 0),
            operations=data.get("operations", 0),
            providers=data.get("providers", 0),
            schemas_merged=data.get("schemas_merged", 0),
            spec_only_providers=data.get("spec_only_providers", 0),
            request_states=data.get("request_states", {}),
            response_states=data.get("response_states", {}),
            refusal_reasons=data.get("refusal_reasons", {}),
        )

    @classmethod
    def from_stats(cls, stats_by_repo: dict[str, dict[str, int]]) -> OpenApiCoverage:
        totals: dict[str, int] = {}
        for repo_stats in stats_by_repo.values():
            for key, value in repo_stats.items():
                if key.startswith("openapi_"):
                    totals[key] = totals.get(key, 0) + value

        def states(side: str) -> dict[str, int]:
            prefix = f"openapi_{side}_"
            return {
                state: totals.get(f"{prefix}{state}", 0)
                for state in ("complete", "partial", "unsupported", "unresolved")
            }

        reason_prefix = "openapi_reason_"
        return cls(
            documents=totals.get("openapi_documents", 0),
            parsed_documents=totals.get("openapi_documents_parsed", 0),
            unresolved_documents=totals.get("openapi_documents_unresolved", 0),
            operations=totals.get("openapi_operations", 0),
            providers=totals.get("openapi_providers", 0),
            schemas_merged=totals.get("openapi_schemas_merged", 0),
            spec_only_providers=totals.get("openapi_spec_only_providers", 0),
            request_states=states("request"),
            response_states=states("response"),
            refusal_reasons={
                key.removeprefix(reason_prefix): value
                for key, value in sorted(totals.items())
                if key.startswith(reason_prefix)
            },
        )


@dataclass
class ExtractionDiagnostics:
    """Aggregate explanation of contract extraction + matching coverage."""

    total_providers: int = 0
    total_consumers: int = 0
    total_links: int = 0
    weak_link_count: int = 0
    repo_breakdown: list[RepoDiagnostics] = field(default_factory=list)
    unmatched_consumers: list[UnmatchedConsumer] = field(default_factory=list)
    unmatched_by_reason: dict[str, int] = field(default_factory=dict)
    orphan_providers: list[OrphanProvider] = field(default_factory=list)
    #: Consumers whose only provider is their own repo + service: served, not
    #: cross-repo, so kept out of ``unmatched_consumers``. Reason is always
    #: :attr:`UnmatchedReason.INTERNAL_ONLY`.
    in_service_consumers: list[UnmatchedConsumer] = field(default_factory=list)
    #: Workspace-wide rollups of the per-repo layer split.
    providers_by_layer: dict[str, int] = field(default_factory=dict)
    consumers_by_layer: dict[str, int] = field(default_factory=dict)
    #: HTTP client calls located but not resolvable to an endpoint, workspace
    #: wide. This is the only miss count extraction can actually observe.
    http_consumers_unresolved: int = 0
    #: Symbol-id binding coverage, keyed by role. Reported, never asserted: a
    #: contract with no symbol id still matches, it just cannot be traversed.
    symbol_identity: dict[str, SymbolIdentity] = field(default_factory=dict)
    #: Request-schema recovery over providers. Reported, never asserted: a
    #: provider without a schema keeps matching, it just cannot be field-diffed.
    schema_coverage: SchemaCoverage = field(default_factory=SchemaCoverage)
    #: Published-package surface coverage. Reported, never asserted.
    code_api: CodeApiCoverage = field(default_factory=CodeApiCoverage)
    #: OpenAPI document, operation, per-side fidelity, and refusal coverage.
    openapi: OpenApiCoverage = field(default_factory=OpenApiCoverage)
    #: Per repo, files with a network-call token that produced no consumer
    #: contract (:mod:`.network_probe`): calls no dialect recognised. None when
    #: no repo was probed (an artifact older than the probe).
    unrecognised_call_files: dict[str, int] | None = None
    #: HTTP consumers that formed a cross-repo link. None on an artifact
    #: written before this count, which only knew which calls were read.
    http_consumers_linked: int | None = None
    #: Broker calls located whose topic or queue name could not be settled.
    topic_names_unresolved: int = 0
    #: Per repo, files using a messaging SDK that produced no topic contract
    #: (:data:`.network_probe.MESSAGE_PROBE_ROWS`). None when no repo was probed.
    unrecognised_message_files: dict[str, int] | None = None
    #: Per repo, routes located whose full path the source does not settle (an
    #: app prefix read from the environment), so left out. Absent when none.
    http_routes_unresolved: dict[str, int] = field(default_factory=dict)

    @property
    def unmatched_counts(self) -> UnmatchedCounts:
        return count_unmatched(self.unmatched_consumers)

    @property
    def unrecognised_message_file_count(self) -> int | None:
        if self.unrecognised_message_files is None:
            return None
        return sum(self.unrecognised_message_files.values())

    @property
    def unrecognised_call_file_count(self) -> int | None:
        if self.unrecognised_call_files is None:
            return None
        return sum(self.unrecognised_call_files.values())

    @property
    def http_consumer_coverage(self) -> float | None:
        """Share of client calls that became an HTTP contract, misses included.

        The denominator is every call extraction resolved or located, plus one
        per file the network probe saw calling out with no contract read from
        it, so a client library no dialect knows lowers the figure instead of
        vanishing from it. Each such file counts once, a floor on its calls.
        ``None`` when nothing was seen, because 0/0 is not 100%, and when the
        artifact predates the probe, since a ratio over located calls alone
        reads 100% whatever was missed.
        """
        seen = self.http_calls_seen
        if seen is None:
            return None
        return self.http_consumers_read / seen

    @property
    def http_consumers_read(self) -> int:
        """HTTP consumer contracts read, linked or not."""
        return sum(r.consumers_by_type.get("http", 0) for r in self.repo_breakdown)

    @property
    def topic_contracts_read(self) -> int:
        """Topic contracts read, publishes and subscriptions both."""
        return sum(
            r.providers_by_type.get("topic", 0) + r.consumers_by_type.get("topic", 0)
            for r in self.repo_breakdown
        )

    @property
    def http_calls_seen(self) -> int | None:
        """The coverage denominator: calls read, calls located, unread files.

        None when it is zero or the artifact predates the network probe.
        """
        missed = self.unrecognised_call_file_count
        if missed is None:
            return None
        seen = self.http_consumers_read + self.http_consumers_unresolved + missed
        return seen or None

    def http_unlinked(self, repo: str | None = None) -> tuple[dict[str, int], int]:
        """Read HTTP calls that linked to no other service: per reason, and in-service.

        A call served inside its own repo and service is counted apart, never as
        unmatched. *repo* narrows both counts to one member.
        """
        by_reason: dict[str, int] = defaultdict(int)
        for u in self.unmatched_consumers:
            if u.contract_type == "http" and repo in (None, u.repo):
                by_reason[u.reason] += u.sites
        in_service = sum(
            1
            for u in self.in_service_consumers
            if u.contract_type == "http" and repo in (None, u.repo)
        )
        return dict(by_reason), in_service

    @property
    def http_link_coverage(self) -> float | None:
        """Share of the calls seen that linked to another service's provider.

        Same denominator as :attr:`http_consumer_coverage`, so a call that was
        read but matched nothing counts against it. None where that one is
        None, or when the artifact predates the linked count.
        """
        seen = self.http_calls_seen
        if seen is None or self.http_consumers_linked is None:
            return None
        return self.http_consumers_linked / seen

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_providers": self.total_providers,
            "total_consumers": self.total_consumers,
            "total_links": self.total_links,
            "weak_link_count": self.weak_link_count,
            "repo_breakdown": [r.to_dict() for r in self.repo_breakdown],
            "unmatched_consumers": [u.to_dict() for u in self.unmatched_consumers],
            "unmatched_by_reason": self.unmatched_by_reason,
            "unmatched_counts": self.unmatched_counts.to_dict(),
            "orphan_providers": [o.to_dict() for o in self.orphan_providers],
            "in_service_consumers": [u.to_dict() for u in self.in_service_consumers],
            "providers_by_layer": self.providers_by_layer,
            "consumers_by_layer": self.consumers_by_layer,
            "http_consumers_unresolved": self.http_consumers_unresolved,
            "http_consumer_coverage": self.http_consumer_coverage,
            "http_consumers_linked": self.http_consumers_linked,
            "http_link_coverage": self.http_link_coverage,
            "symbol_identity": {r: v.to_dict() for r, v in sorted(self.symbol_identity.items())},
            "schema_coverage": self.schema_coverage.to_dict(),
            "code_api": self.code_api.to_dict(),
            "openapi": self.openapi.to_dict(),
            "unrecognised_call_files": self.unrecognised_call_files,
            "unrecognised_call_file_count": self.unrecognised_call_file_count,
            "topic_names_unresolved": self.topic_names_unresolved,
            "unrecognised_message_files": self.unrecognised_message_files,
            "unrecognised_message_file_count": self.unrecognised_message_file_count,
            "http_routes_unresolved": self.http_routes_unresolved,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ExtractionDiagnostics:
        schema = data.get("schema_coverage") or {}
        code = data.get("code_api") or {}
        openapi = data.get("openapi") or {}
        unmatched = [_unmatched_from_dict(u) for u in data.get("unmatched_consumers", [])]
        in_service = [_unmatched_from_dict(u) for u in data.get("in_service_consumers", [])]
        # An artifact written before in-service consumers were split out lists
        # them as unmatched; move them so every reader sees one shape.
        in_service += [u for u in unmatched if u.reason == UnmatchedReason.INTERNAL_ONLY]
        unmatched = _fold_repeats(
            [u for u in unmatched if u.reason != UnmatchedReason.INTERNAL_ONLY]
        )
        return cls(
            total_providers=data.get("total_providers", 0),
            total_consumers=data.get("total_consumers", 0),
            total_links=data.get("total_links", 0),
            weak_link_count=data.get("weak_link_count", 0),
            repo_breakdown=[
                RepoDiagnostics(
                    repo=r.get("repo", ""),
                    providers_by_type=r.get("providers_by_type", {}),
                    consumers_by_type=r.get("consumers_by_type", {}),
                    provider_count=r.get("provider_count", 0),
                    consumer_count=r.get("consumer_count", 0),
                    providers_by_layer=r.get("providers_by_layer", {}),
                    consumers_by_layer=r.get("consumers_by_layer", {}),
                    http_consumers_unresolved=r.get("http_consumers_unresolved", 0),
                    topic_names_unresolved=r.get("topic_names_unresolved", 0),
                )
                for r in data.get("repo_breakdown", [])
            ],
            unmatched_consumers=unmatched,
            unmatched_by_reason=_count_by_reason(unmatched),
            orphan_providers=[
                OrphanProvider(
                    repo=o.get("repo", ""),
                    file_path=o.get("file_path", ""),
                    contract_id=o.get("contract_id", ""),
                    contract_type=o.get("contract_type", ""),
                    other_files=list(o.get("other_files", [])),
                )
                for o in data.get("orphan_providers", [])
            ],
            in_service_consumers=in_service,
            providers_by_layer=data.get("providers_by_layer", {}),
            consumers_by_layer=data.get("consumers_by_layer", {}),
            http_consumers_unresolved=data.get("http_consumers_unresolved", 0),
            symbol_identity={
                role: SymbolIdentity(
                    total=v.get("total", 0),
                    bound=v.get("bound", 0),
                    unindexed_file=v.get("unindexed_file", 0),
                )
                for role, v in (data.get("symbol_identity") or {}).items()
            },
            schema_coverage=SchemaCoverage(
                total=schema.get("total", 0),
                bound=schema.get("bound", 0),
                recovered=schema.get("recovered", 0),
                shared_symbol=schema.get("shared_symbol", 0),
                unsupported_language=schema.get("unsupported_language", 0),
                non_callable=schema.get("non_callable", 0),
            ),
            code_api=CodeApiCoverage(
                manifests=code.get("manifests", 0),
                published=code.get("published", 0),
                unsupported_ecosystem=code.get("unsupported_ecosystem", 0),
                providers=code.get("providers", 0),
                consumers=code.get("consumers", 0),
                linked_providers=code.get("linked_providers", 0),
            ),
            openapi=OpenApiCoverage.from_dict(openapi),
            unrecognised_call_files=data.get("unrecognised_call_files"),
            http_consumers_linked=data.get("http_consumers_linked"),
            topic_names_unresolved=data.get("topic_names_unresolved", 0),
            unrecognised_message_files=data.get("unrecognised_message_files"),
            http_routes_unresolved=data.get("http_routes_unresolved") or {},
        )


def _unmatched_from_dict(u: dict[str, Any]) -> UnmatchedConsumer:
    return UnmatchedConsumer(
        repo=u.get("repo", ""),
        file_path=u.get("file_path", ""),
        contract_id=u.get("contract_id", ""),
        contract_type=u.get("contract_type", ""),
        reason=u.get("reason", UnmatchedReason.NO_PROVIDER),
        sites=u.get("sites", 1),
        missing_route=MissingRoute.from_dict(missing)
        if (missing := u.get("missing_route"))
        else None,
    )


def _fold_repeats(rows: list[UnmatchedConsumer]) -> list[UnmatchedConsumer]:
    """*rows* with the same call of one file as one row that counts its sites."""
    folded: dict[tuple[str, str, str, str], UnmatchedConsumer] = {}
    for u in rows:
        key = (u.repo, u.file_path, u.contract_id, u.reason)
        first = folded.get(key)
        folded[key] = replace(first, sites=first.sites + u.sites) if first else u
    return list(folded.values())


def _count_by_reason(rows: list[UnmatchedConsumer]) -> dict[str, int]:
    return dict(sorted(Counter(u.reason for u in rows).items()))


def count_unmatched(rows: list[UnmatchedConsumer]) -> UnmatchedCounts:
    """The :class:`UnmatchedCounts` of *rows*, a whole workspace's or one repo's."""
    inside = [u for u in rows if u.reason != UnmatchedReason.EXTERNAL_HOST]
    return UnmatchedCounts(
        by_type=dict(sorted(Counter(u.contract_type for u in inside).items())),
        outside_hosts=len(rows) - len(inside),
    )


# ---------------------------------------------------------------------------
# Builder
# ---------------------------------------------------------------------------


def _contract_key(repo: str, file_path: str, contract_id: str) -> tuple[str, str, str]:
    """Stable identity for a contract endpoint, normalized for matching."""
    return (repo, file_path, normalize_contract_id(contract_id))


def _classify_unmatched(
    consumer: Contract,
    candidates: list[Contract],
    scripts: SchemaScripts,
) -> str:
    """The :class:`UnmatchedReason` of a *consumer* with no link; *candidates* serve its id."""
    if consumer.meta.get("external"):
        return UnmatchedReason.EXTERNAL_HOST
    if consumer.meta.get(AMBIGUOUS_PROVIDER):
        return UnmatchedReason.AMBIGUOUS_PROVIDER
    unread = consumer.meta.get(UNREAD_PREFIX_KEY)
    if unread == PREFIX_ADDS_PATH or (unread and not candidates):
        return UnmatchedReason.UNKNOWN_PREFIX
    if not candidates:
        return UnmatchedReason.NO_PROVIDER
    rules = MATCHERS.get(consumer.contract_type)
    if rules is not None and rules.narrow is not None:
        candidates = rules.narrow(candidates, consumer, scripts)
    # A matching provider exists. If every one shares this consumer's repo AND
    # service boundary, the call is intra-service and was filtered on purpose;
    # so is one its own service serves first (`TypeMatcher.own_service_first`).
    internal = [
        same_service(p.repo, p.service, consumer.repo, consumer.service) for p in candidates
    ]
    own_first = rules.own_service_first if rules is not None else None
    if all(internal) or (own_first is not None and any(internal) and own_first(consumer)):
        return UnmatchedReason.INTERNAL_ONLY
    return UnmatchedReason.UNLINKED


def build_diagnostics(
    contracts: list[Contract],
    links: list[ContractLink],
    extraction_stats: dict[str, dict[str, int]] | None = None,
) -> ExtractionDiagnostics:
    """Compute extraction diagnostics from contracts and matched links.

    Pure and O(contracts + links). The reported orphan/unmatched lists let a
    workspace owner see exactly which endpoints failed to connect and why,
    rather than just a bare link total.

    *extraction_stats* is :attr:`ContractStore.extraction_stats` — the counters
    the extractors recorded for work they located but could not turn into a
    contract. Omitting it costs the coverage figures, not the rest.
    """
    stats_by_repo = extraction_stats or {}
    matched_consumers, matched_providers, weak_links = _matched_endpoints(links)
    scripts = SchemaScripts(contracts)  # every row matching read, tooling included
    contracts = _runtime_contracts(contracts, matched_consumers)
    # A vendored proto copy is counted with its repo's rows, never as an orphan.
    vendored = shared_idl(contracts)
    providers = [c for c in contracts if c.role == "provider" and id(c) not in vendored]
    consumers = [c for c in contracts if c.role == "consumer"]

    # Per-repo breakdown ----------------------------------------------------
    repos = sorted({c.repo for c in contracts})
    breakdown: list[RepoDiagnostics] = []
    prov_by_layer_all: dict[str, int] = defaultdict(int)
    cons_by_layer_all: dict[str, int] = defaultdict(int)
    for repo in repos:
        prov_by_type: dict[str, int] = defaultdict(int)
        cons_by_type: dict[str, int] = defaultdict(int)
        prov_by_layer: dict[str, int] = defaultdict(int)
        cons_by_layer: dict[str, int] = defaultdict(int)
        for c in contracts:
            if c.repo != repo:
                continue
            layer = str(c.meta.get(EXTRACTION_LAYER_KEY, LAYER_REGEX))
            if c.role == "provider":
                prov_by_type[c.contract_type] += 1
                prov_by_layer[layer] += 1
                prov_by_layer_all[layer] += 1
            elif c.role == "consumer":
                cons_by_type[c.contract_type] += 1
                cons_by_layer[layer] += 1
                cons_by_layer_all[layer] += 1
        breakdown.append(
            RepoDiagnostics(
                repo=repo,
                providers_by_type=dict(sorted(prov_by_type.items())),
                consumers_by_type=dict(sorted(cons_by_type.items())),
                provider_count=sum(prov_by_type.values()),
                consumer_count=sum(cons_by_type.values()),
                providers_by_layer=dict(sorted(prov_by_layer.items())),
                consumers_by_layer=dict(sorted(cons_by_layer.items())),
                http_consumers_unresolved=stats_by_repo.get(repo, {}).get(
                    "http_consumer_unresolved", 0
                ),
                topic_names_unresolved=stats_by_repo.get(repo, {}).get(
                    TOPIC_NAMES_UNRESOLVED_STAT, 0
                ),
            )
        )

    unmatched, in_service = _unmatched_consumers(
        consumers, matched_consumers, providers, declared_grpc_names(contracts), scripts
    )
    unmatched = _fold_repeats(unmatched)
    orphans = _orphan_providers(providers, matched_providers)

    identity = {
        role: SymbolIdentity(
            total=len(rows),
            bound=sum(1 for c in rows if c.symbol_id is not None),
            unindexed_file=sum(
                s.get(f"identity_unindexed_{role}", 0) for s in stats_by_repo.values()
            ),
        )
        for role, rows in (("provider", providers), ("consumer", consumers))
    }

    schema = SchemaCoverage(
        total=len(providers),
        bound=sum(1 for c in providers if c.symbol_id is not None),
        recovered=sum(
            1 for c in providers if c.schema is not None and c.schema.source == SCHEMA_SOURCE
        ),
        shared_symbol=sum(
            s.get("schema_shared_symbol_provider", 0) for s in stats_by_repo.values()
        ),
        unsupported_language=sum(
            s.get("schema_unsupported_lang_provider", 0) for s in stats_by_repo.values()
        ),
        non_callable=sum(
            s.get("schema_non_callable_provider", 0) for s in stats_by_repo.values()
        ),
    )

    code_providers = [c for c in providers if c.contract_type == CODE_CONTRACT_TYPE]
    published = sum(s.get("code_published_packages", 0) for s in stats_by_repo.values())
    unsupported = sum(s.get("code_unsupported_ecosystem", 0) for s in stats_by_repo.values())
    code_api = CodeApiCoverage(
        manifests=published
        + unsupported
        + sum(s.get("code_unpublished_manifest", 0) for s in stats_by_repo.values()),
        published=published,
        unsupported_ecosystem=unsupported,
        providers=len(code_providers),
        consumers=sum(1 for c in consumers if c.contract_type == CODE_CONTRACT_TYPE),
        linked_providers=sum(
            1
            for p in code_providers
            if _contract_key(p.repo, p.file_path, p.contract_id) in matched_providers
        ),
    )

    return ExtractionDiagnostics(
        total_providers=len(providers),
        total_consumers=len(consumers),
        total_links=len(links),
        weak_link_count=weak_links,
        repo_breakdown=breakdown,
        unmatched_consumers=unmatched,
        unmatched_by_reason=_count_by_reason(unmatched),
        orphan_providers=orphans,
        in_service_consumers=in_service,
        providers_by_layer=dict(sorted(prov_by_layer_all.items())),
        consumers_by_layer=dict(sorted(cons_by_layer_all.items())),
        # Summed from the stats, not from the per-repo breakdown: a repo whose
        # every call went unresolved has no contracts and so no breakdown row,
        # and it is exactly the repo whose misses matter most.
        http_consumers_unresolved=sum(
            s.get("http_consumer_unresolved", 0) for s in stats_by_repo.values()
        ),
        symbol_identity=identity,
        schema_coverage=schema,
        code_api=code_api,
        openapi=OpenApiCoverage.from_stats(stats_by_repo),
        unrecognised_call_files=_probe_counts(stats_by_repo, UNRECOGNISED_CALL_FILES_STAT),
        http_consumers_linked=sum(
            1
            for c in consumers
            if c.contract_type == "http" and _is_linked(c, matched_consumers)
        ),
        topic_names_unresolved=sum(
            s.get(TOPIC_NAMES_UNRESOLVED_STAT, 0) for s in stats_by_repo.values()
        ),
        unrecognised_message_files=_probe_counts(stats_by_repo, UNRECOGNISED_MESSAGE_FILES_STAT),
        http_routes_unresolved=_probe_counts(stats_by_repo, ROUTES_UNRESOLVED_STAT) or {},
    )


def _matched_endpoints(
    links: list[ContractLink],
) -> tuple[set[tuple[str, str, str]], set[tuple[str, str, str]], int]:
    """Normalized (consumer, provider) endpoint keys the links reach, and the weak count."""
    consumers: set[tuple[str, str, str]] = set()
    providers: set[tuple[str, str, str]] = set()
    weak = 0
    for lk in links:
        consumer_id = lk.consumer_contract_id or lk.contract_id
        consumers.add(_contract_key(lk.consumer_repo, lk.consumer_file, consumer_id))
        providers.add(_contract_key(lk.provider_repo, lk.provider_file, lk.contract_id))
        if lk.confidence <= WEAK_LINK_CONFIDENCE_THRESHOLD:
            weak += 1
    return consumers, providers, weak


def _runtime_contracts(
    contracts: list[Contract], matched_consumers: set[tuple[str, str, str]]
) -> list[Contract]:
    """*contracts* less the unlinked consumers in tooling and build files.

    A script polling a dev server is not a call of the running system, so it is
    left out of every count here, as the network probe leaves those files out
    of its own. One that linked stays: the link shows it reaches a service.
    Ceiling: the origin is path-only, so a product folder named ``scripts/``
    reads as tooling too; a classifier that reads the package layout would
    narrow it, and it belongs in ``code_origin`` when it comes.
    """
    return [
        c
        for c in contracts
        if c.role != "consumer"
        or _contract_key(c.repo, c.file_path, c.contract_id) in matched_consumers
        or not outside_runtime(c.file_path)
    ]


def _is_linked(consumer: Contract, matched_consumers: set[tuple[str, str, str]]) -> bool:
    """Whether a link is *consumer*'s. A call with an unread prefix never links, so one under
    its key is another call's."""
    key = _contract_key(consumer.repo, consumer.file_path, consumer.contract_id)
    return key in matched_consumers and consumer.meta.get(UNREAD_PREFIX_KEY) != PREFIX_ADDS_PATH


def _unmatched_consumers(
    consumers: list[Contract],
    matched_consumers: set[tuple[str, str, str]],
    providers: list[Contract],
    grpc_names: dict[tuple[str, str], str],
    scripts: SchemaScripts,
) -> tuple[list[UnmatchedConsumer], list[UnmatchedConsumer]]:
    """Consumers that formed no link: (unmatched, served in their own service)."""
    # On the ids matching reads, or a service of another repo would count as its server.
    by_id: dict[str, list[Contract]] = defaultdict(list)
    for p in providers:
        by_id[match_id(p, grpc_names)].append(p)
    unmatched: list[UnmatchedConsumer] = []
    in_service: list[UnmatchedConsumer] = []
    for c in consumers:
        # A binding is wiring its queue's consumers are matched through, not a call.
        if _is_linked(c, matched_consumers) or c.meta.get("kind") == TOPIC_KIND_BINDING:
            continue
        reason = _classify_unmatched(c, by_id.get(match_id(c, grpc_names), []), scripts)
        row = UnmatchedConsumer(
            repo=c.repo,
            file_path=c.file_path,
            contract_id=c.contract_id,
            contract_type=c.contract_type,
            reason=reason,
        )
        (in_service if reason == UnmatchedReason.INTERNAL_ONLY else unmatched).append(row)
    return unmatched, in_service


def _orphan_providers(
    providers: list[Contract], matched_providers: set[tuple[str, str, str]]
) -> list[OrphanProvider]:
    """Providers no consumer reaches, one row per repo, service and id.

    A table declared in a model and again in its migration is one endpoint, so
    the copies fold into ``other_files``. A group any consumer reached is not
    an orphan, whichever copy the link landed on.
    """
    groups: dict[tuple[str, str | None, str], list[Contract]] = {}
    for p in providers:
        key = (p.repo, p.service, normalize_contract_id(p.contract_id))
        groups.setdefault(key, []).append(p)
    orphans: list[OrphanProvider] = []
    for members in groups.values():
        if any(
            _contract_key(p.repo, p.file_path, p.contract_id) in matched_providers
            for p in members
        ):
            continue
        first = members[0]
        orphans.append(
            OrphanProvider(
                repo=first.repo,
                file_path=first.file_path,
                contract_id=first.contract_id,
                contract_type=first.contract_type,
                other_files=sorted({p.file_path for p in members} - {first.file_path}),
            )
        )
    return orphans


def _probe_counts(stats_by_repo: dict[str, dict[str, int]], key: str) -> dict[str, int] | None:
    """The per-repo counts under *key*, or None when no repo carries one."""
    counts = {
        repo: stats[key] for repo, stats in sorted(stats_by_repo.items()) if key in stats
    }
    return counts or None
