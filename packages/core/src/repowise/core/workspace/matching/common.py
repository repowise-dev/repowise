"""The state every matching pass shares, and the helpers they all use."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from functools import cached_property
from itertools import chain
from typing import TYPE_CHECKING

from repowise.core.workspace.contracts import (
    Contract,
    ContractLink,
    normalize_contract_id,
    same_service,
)
from repowise.core.workspace.origins import LinkStrategy, link_confidence, match_type_for

from .schemas import SchemaScripts

if TYPE_CHECKING:
    from collections.abc import Mapping

#: ``meta`` key on a consumer two or more repos could serve, none of them
#: placed by its host or base: it links to none of them (see :meth:`MatchState.refuse`).
AMBIGUOUS_PROVIDER = "ambiguous_provider"


def internal(provider: Contract, consumer: Contract) -> bool:
    """One program calling itself, which no pass links."""
    return same_service(provider.repo, provider.service, consumer.repo, consumer.service)


def own_repo_first(servers: list[Contract], consumer: Contract) -> list[Contract]:
    """*servers* in the consumer's own repo when there are any, else all of them.

    Repos of one workspace may serve the same id and have nothing to do with
    each other, so a repo beside the caller's takes no call its own repo serves.
    A target the host or base settled is kept as it is.
    """
    if consumer.meta.get("target_repo"):
        return servers
    return [p for p in servers if p.repo == consumer.repo] or servers


def spans_repos(providers: list[Contract]) -> bool:
    """Whether *providers* sit in two or more repos, so the route alone cannot pick one."""
    return len({p.repo for p in providers}) > 1


@dataclass
class MatchState:
    """The provider index, the consumers to place, and the links placed so far.

    Built once per :func:`..match_contracts` call and threaded through every
    pass, so a later pass sees which consumers an earlier one already linked.
    """

    provider_index: dict[str, list[Contract]]
    consumers: list[Contract]
    links: list[ContractLink] = field(default_factory=list)
    seen: dict[tuple[str, ...], ContractLink] = field(default_factory=dict)
    matched: set[int] = field(default_factory=set)
    #: Service-level edges for consumers whose target repo is known but whose
    #: route is not (:func:`.http.service_pass`); never mixed into ``links``.
    service_links: list[ContractLink] = field(default_factory=list)
    #: Each repo's own part of ``provider_index``.
    own_index: dict[str, dict[str, list[Contract]]] = field(default_factory=dict)
    #: The index keys an id reaches, read once: a gRPC or wildcard id scans them all.
    keys_of: dict[str, list[str]] = field(default_factory=dict)
    #: HTTP providers by path without mount prefixes, built on first use by :mod:`.http`.
    http_mounts: dict[str, list[Contract]] | None = None
    #: What each repo's own protos call a gRPC service (:func:`declared_grpc_names`).
    grpc_names: Mapping[tuple[str, str], str] = field(default_factory=dict)

    @classmethod
    def build(cls, contracts: list[Contract]) -> MatchState:
        """Index providers by normalized id; consumers resolved to a third party are dropped.

        A vendored ``.proto`` copy (see :func:`shared_idl`) is not indexed.
        """
        state = cls({}, [], grpc_names=declared_grpc_names(contracts))
        provider_index: dict[str, list[Contract]] = defaultdict(list)
        own_index: dict[str, dict[str, list[Contract]]] = defaultdict(lambda: defaultdict(list))
        consumers: list[Contract] = []
        vendored = shared_idl(contracts)
        for c in contracts:
            if c.role == "provider":
                if id(c) not in vendored:
                    key = state.match_id(c)
                    provider_index[key].append(c)
                    own_index[c.repo][key].append(c)
            else:
                # Stamped by this run's passes, never carried from a stored row.
                c.meta.pop(AMBIGUOUS_PROVIDER, None)
                if not c.meta.get("external"):
                    consumers.append(c)
        state.provider_index, state.own_index = provider_index, dict(own_index)
        state.consumers = consumers
        return state

    def match_id(self, contract: Contract) -> str:
        return match_id(contract, self.grpc_names)

    def providers_of(self, consumer: Contract) -> list[Contract]:
        """Every provider the id of *consumer* reaches, wildcards included.

        An id another repo declares word for word hides a wildcard one (Go's
        ``HandleFunc("/cart")``), so the caller's own repo is also read alone.
        """
        own_id = self.match_id(consumer)
        keys = self.keys_of.get(own_id)
        if keys is None:
            keys = self.keys_of[own_id] = find_matching_keys(own_id, self.provider_index)
        found = [p for k in keys for p in self.provider_index[k]]
        if any(p.repo == consumer.repo for p in found):
            return found
        own = self.own_index.get(consumer.repo, {})
        return [*(p for k in find_matching_keys(own_id, own) for p in own[k]), *found]

    @cached_property
    def schema_scripts(self) -> SchemaScripts:
        return SchemaScripts(chain(self.consumers, *self.provider_index.values()))

    def unmatched(self, contract_type: str) -> list[Contract]:
        """Consumers of *contract_type* no pass has linked yet."""
        return [
            c
            for c in self.consumers
            if c.contract_type == contract_type and id(c) not in self.matched
        ]

    def is_matched(self, consumer: Contract) -> bool:
        """Whether a pass has already linked, served or refused *consumer*."""
        return id(consumer) in self.matched

    def mark_served(self, consumer: Contract) -> None:
        """Mark *consumer* as served internally so later matching passes skip it."""
        self.matched.add(id(consumer))

    def refuse(self, consumer: Contract) -> None:
        """Link *consumer* to nothing: its route is served by two or more repos and
        neither its host nor its base says which one it calls. Later passes skip
        it, and diagnostics count it as an ambiguous provider, also when its own
        service declares the route too (a relative ``fetch`` it serves is not
        refused: :attr:`..TypeMatcher.own_service_first`)."""
        consumer.meta[AMBIGUOUS_PROVIDER] = True
        self.matched.add(id(consumer))

    def add(
        self,
        consumer: Contract,
        provider: Contract,
        strategy: LinkStrategy,
        *,
        via: Contract | None = None,
        via_alias: bool = False,
    ) -> bool:
        """Record one link made by *strategy* unless an identical one exists; True when added.

        A call the file already has a link for adds its function to that link, unless it
        reaches another contract of the provider's file or was matched on weaker evidence (an
        exact link names no caller that is only a candidate).

        Its confidence is the weakest of the two ends (and *via*, the binding a
        queue was reached through) scaled by the strategy's, and its
        ``match_type`` is the strategy's (see :mod:`..origins`).

        A link's ``contract_id`` is the provider's id, and ``consumer_contract_id``
        the consumer's whenever it is spelled differently (another case, a
        wildcard method, a prefix the candidate pass collapsed), so each side
        finds its links under its own id. *via_alias* marks a consumer that
        reached the provider under another name (a queue bound to an exchange).
        One queue bound to two exchanges is two links, so an aliased key names
        the provider's id too.
        """
        mqtt = "mqtt" in (consumer.meta.get("broker"), provider.meta.get("broker"))
        dedup_key = (
            consumer.contract_id if mqtt else normalize_contract_id(consumer.contract_id),
            consumer.repo,
            consumer.file_path,
            provider.repo,
            provider.file_path,
            provider.contract_id
            if mqtt
            else normalize_contract_id(provider.contract_id)
            if via_alias
            else "",
        )
        confidence = link_confidence(
            strategy,
            provider.confidence,
            consumer.confidence,
            *((via.confidence,) if via is not None else ()),
        )
        calls = strategy != LinkStrategy.SHARED_TABLE  # a model declares the table, no more
        known = self.seen.get(dedup_key)
        if known is not None:
            # The same call written twice in one file: already linked, so later
            # passes must not place it again.
            same = (known.contract_id, known.match_type) == (
                provider.contract_id,
                match_type_for(strategy),
            )
            if calls and same and confidence >= known.confidence:
                known.add_callers(consumer)
            self.matched.add(id(consumer))
            return False
        link = ContractLink(
            contract_id=provider.contract_id,
            contract_type=consumer.contract_type,
            match_type=match_type_for(strategy),
            confidence=confidence,
            provider_repo=provider.repo,
            provider_file=provider.file_path,
            provider_symbol=provider.symbol_name,
            provider_service=provider.service,
            consumer_repo=consumer.repo,
            consumer_file=consumer.file_path,
            consumer_symbol=consumer.symbol_name,
            provider_symbol_id=provider.symbol_id,
            consumer_symbol_id=consumer.symbol_id,
            consumer_service=consumer.service,
            consumer_contract_id=(
                consumer.contract_id if consumer.contract_id != provider.contract_id else None
            ),
            strategy=strategy,
        )
        if calls:
            link.add_callers(consumer)
        self.seen[dedup_key] = link
        self.links.append(link)
        self.matched.add(id(consumer))
        return True


def find_matching_keys(consumer_id: str, provider_index: dict[str, list[Contract]]) -> list[str]:
    """Provider index keys that match *consumer_id*, wildcards included."""
    normalized = normalize_contract_id(consumer_id)

    if normalized in provider_index:
        service, _, method = normalized.partition("::")[2].rpartition("/")
        if not normalized.startswith("grpc::") or "." in service:
            return [normalized]
        # A bare gRPC name may mean any package's service, so none hides the others.
        return [k for k in _grpc_keys(normalized, provider_index) if k.endswith(f"/{method}")]

    # HTTP wildcard: consumer http::*::/path matches any method on that path
    if normalized.startswith("http::*::"):
        path_suffix = normalized[len("http::*::") :]
        return [
            k for k in provider_index if k.startswith("http::") and k.endswith(f"::{path_suffix}")
        ]

    # HTTP: check for wildcard providers (http::*::/path from Go HandleFunc)
    if normalized.startswith("http::"):
        parts = normalized.split("::", 2)
        if len(parts) == 3:
            wildcard_key = f"http::*::{parts[2]}"
            if wildcard_key in provider_index:
                return [wildcard_key]

    if normalized.startswith("grpc::"):
        return _grpc_keys(normalized, provider_index)

    # Any other wildcard: kind::name/* matches kind::name/Member
    if normalized.endswith("/*"):
        prefix = normalized[:-1]  # "grpc::service/"
        return [k for k in provider_index if k.startswith(prefix)]

    return []


def _same_grpc_service(provider: str, consumer: str) -> bool:
    """Whether two lower-cased service names are one service.

    A generated stub often names its service without the proto package
    (``CurrencyService``) while the ``.proto`` names it with one
    (``hipstershop.CurrencyService``): a bare name meets a qualified one on its
    last segment. Two different packages are two services.
    """
    if provider == consumer:
        return True
    if "." in provider and "." in consumer:
        return False
    return provider.rpartition(".")[2] == consumer.rpartition(".")[2]


def _grpc_keys(normalized: str, provider_index: dict[str, list[Contract]]) -> list[str]:
    """gRPC index keys *normalized* reaches: the same method, or any for ``/*``."""
    service, _, method = normalized[len("grpc::") :].rpartition("/")
    if not service:
        return []
    keys = []
    for k in provider_index:
        if not k.startswith("grpc::"):
            continue
        k_service, _, k_method = k[len("grpc::") :].rpartition("/")
        if (method == "*" or k_method == method) and _same_grpc_service(k_service, service):
            keys.append(k)
    return keys


def _grpc_service(contract: Contract) -> str:
    """The lower-cased service segment of a gRPC contract id."""
    return normalize_contract_id(contract.contract_id)[len("grpc::") :].rpartition("/")[0]


def _is_proto(contract: Contract) -> bool:
    """A service a ``.proto`` declares, as opposed to one that code registers."""
    return contract.role == "provider" and contract.meta.get("source") == "proto"


def declared_grpc_names(contracts: list[Contract]) -> dict[tuple[str, str], str]:
    """``{(repo, bare service): qualified service}`` where a repo's protos name just one."""
    names: dict[tuple[str, str], set[str]] = defaultdict(set)
    for c in contracts:
        if c.contract_type == "grpc" and _is_proto(c):
            service = _grpc_service(c)
            names[c.repo, service.rpartition(".")[2]].add(service)
    return {key: next(iter(found)) for key, found in names.items() if len(found) == 1}


def match_id(contract: Contract, grpc_names: Mapping[tuple[str, str], str]) -> str:
    """The normalized id *contract* is matched on.

    A generated stub names its service without the package. The protos of its
    own repo say which package that is (*grpc_names*), so two repos that each
    have a ``CartService`` of their own do not meet on the bare name.
    """
    own = normalize_contract_id(contract.contract_id)
    if contract.contract_type != "grpc":
        return own
    service, _, method = own[len("grpc::") :].rpartition("/")
    return f"grpc::{grpc_names.get((contract.repo, service), service)}/{method}"


def registered_first(servers: list[Contract]) -> list[Contract]:
    """*servers* less the repos that only hold the ``.proto`` when another registers the service.

    A caller often keeps the proto of a service that runs in another repo.
    """
    registering = {p.repo for p in servers if not _is_proto(p)}
    return [p for p in servers if p.repo in registering] or servers


def shared_idl(contracts: list[Contract]) -> set[int]:
    """The ``id()`` of each ``.proto`` provider row that is a vendored copy, not the server.

    Services keep a copy of the protos they call (often the whole estate's
    file), so a service declared in 2+ repos is served by whichever of them
    registers it in code. With no code server anywhere, the one copy outside
    the repos that call the service stands; when that is not exactly one,
    no copy is trusted. A service declared in one repo is untouched.
    """
    copies: dict[str, list[Contract]] = defaultdict(list)
    servers: dict[str, set[str]] = defaultdict(set)
    callers: dict[str, set[str]] = defaultdict(set)
    for c in contracts:
        if c.contract_type != "grpc":
            continue
        service = _grpc_service(c)
        bare = service.rpartition(".")[2]
        if _is_proto(c):
            copies[service].append(c)
        elif c.role == "provider":
            servers[bare].add(c.repo)
        elif c.role == "consumer":
            callers[bare].add(c.repo)
    vendored: set[int] = set()
    for service, rows in copies.items():
        repos = {c.repo for c in rows}
        if len(repos) < 2:
            continue
        bare = service.rpartition(".")[2]
        if servers.get(bare):
            keep = repos & servers[bare]
        else:
            keep = repos - callers.get(bare, set())
            if len(keep) != 1:
                keep = set()
        vendored.update(id(c) for c in rows if c.repo not in keep)
    return vendored


def prefer_target_repo(providers: list[Contract], consumer: Contract) -> list[Contract]:
    """Narrow *providers* to the consumer's resolved ``target_repo`` when set.

    Falls back to the full list if the target declares no matching provider, so
    a stale/typo'd ``service_bases`` entry never silently drops a real link. A
    target the service-name map placed (it carries ``target_evidence``) does
    not fall back: the file named that repo, so a same-path route elsewhere is
    not the call's destination.
    """
    target = consumer.meta.get("target_repo")
    if not target:
        return providers
    preferred = [p for p in providers if p.repo == target]
    if preferred or consumer.meta.get("target_evidence"):
        # A target the workspace's own config placed does not fall back to
        # another repo that happens to serve the path; the service pass draws
        # the dependency instead.
        return preferred
    return providers


__all__ = [
    "AMBIGUOUS_PROVIDER",
    "MatchState",
    "declared_grpc_names",
    "find_matching_keys",
    "internal",
    "match_id",
    "own_repo_first",
    "prefer_target_repo",
    "registered_first",
    "spans_repos",
]
