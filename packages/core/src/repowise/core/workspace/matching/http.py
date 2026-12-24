"""HTTP matching: consumer target resolution, then the base-resolved and candidate passes.

The exact pass is shared by every contract type. HTTP adds two because its
consumers routinely name a path without the prefix the provider serves it
under: a base placeholder that was stripped (``${API_BASE}/users``), or a mount
or version segment one side carries and the other does not (``/api/v1``).

Ceilings of the base path put in front of a call: a client that joins it with no
slash (``orders/{id}``) or by ``new URL(path, base)`` requests another path; a
gateway or proxy that rewrites the path is not seen; where no file gives the value,
the target's base path is a guess, wrong where the value has no path or another one.
Where the value's path is put in front and the target's routes are read without it
(a Spring context path set in a profile file or by ``SERVER_SERVLET_CONTEXT_PATH``,
a proxy that strips the prefix), the call meets no route and links to the service
only, where the path the code writes would meet the route.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from repowise.core.workspace.contracts import ContractLink, normalize_contract_id
from repowise.core.workspace.extractors.http.paths import (
    DEFAULT_BASE_KEY,
    HOST_ONLY_KEY,
    LOCALHOST_HOSTS,
    normalize_http_path,
)
from repowise.core.workspace.extractors.strings import fallback_operands
from repowise.core.workspace.origins import (
    ORIGIN_CONFIDENCE,
    ContractOrigin,
    LinkStrategy,
    link_confidence,
    match_type_for,
)
from repowise.core.workspace.service_names import (
    ENV,
    HOST,
    GatewayRoute,
    ServiceName,
    ServiceNameMap,
    within,
)

from .base_paths import DECLARED_PATH, put_base_path
from .common import find_matching_keys, internal, own_repo_first, prefer_target_repo, spans_repos
from .setting_values import Place, SettingValues

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from repowise.core.build_units.services import RepoServices
    from repowise.core.workspace.contracts import Contract

    from .common import MatchState

# Common API mount / version path prefixes. When exact matching fails, the
# candidate pass strips these leading segments (plus unresolved base ``{param}``
# segments) from both provider and consumer paths so a consumer that hits
# ``/api/v1/users`` can still link to a provider mounted at ``/users`` (or vice
# versa). Such links are emitted as lower-confidence ``candidate`` matches
# (:attr:`LinkStrategy.PREFIX_STRIPPED`).
#
# Kept deliberately small: only segments that are almost never real resource
# names. Words like ``internal``/``public``/``gateway`` are excluded because
# they double as legitimate route segments and would conflate unrelated routes.
_MOUNT_PREFIX_SEGMENTS = frozenset({"api", "rest"})
_VERSION_SEGMENT_RE = re.compile(r"^v\d+$")

# What every parameter style (``:id``, ``{id}``, ``[id]``, ``${expr}``) normalizes to.
_PARAM = "{param}"

# Segments of the operational endpoints nearly every service serves (health,
# readiness, liveness, metrics, version, Spring's actuator). A path made only of
# these, after the mount prefixes above, names no service: two services both
# answer ``/health``, so a call to it links only where a host or base placed it,
# or with neither inside the caller's own repo (:func:`accepts`).
_GENERIC_SEGMENTS = frozenset(
    {
        "health",
        "healthz",
        "healthcheck",
        "health-check",
        "ready",
        "readyz",
        "readiness",
        "live",
        "livez",
        "liveness",
        "alive",
        "ping",
        "metrics",
        "status",
        "version",
        "info",
        "actuator",
    }
)

# Request paths ending in these suffixes are static assets, never API contracts.
# They are excluded from the candidate pass so a ``fetch('/static/app.js')``
# can't spuriously link to a provider route that shares a suffix. ``.json`` and
# ``.xml`` are intentionally absent — real APIs serve those.
_STATIC_ASSET_SUFFIXES = (
    ".js",
    ".mjs",
    ".cjs",
    ".css",
    ".map",
    ".html",
    ".htm",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".svg",
    ".ico",
    ".webp",
    ".avif",
    ".woff",
    ".woff2",
    ".ttf",
    ".eot",
    ".otf",
    ".pdf",
    ".txt",
    ".wasm",
)

# Internal-DNS suffixes whose leading label names a service (k8s / mesh / LAN).
# Only for these do we map ``<label>.<suffix>`` to a repo alias; a public host
# like ``backend.stripe.com`` must never be mistaken for the ``backend`` repo.
_INTERNAL_HOST_SUFFIXES = (".local", ".internal", ".svc.cluster.local")


# ---------------------------------------------------------------------------
# Consumer target resolution
# ---------------------------------------------------------------------------


#: ``meta["target_via"]`` for a target that came from config or a repo alias
#: rather than from a :mod:`..service_names` source.
VIA_SERVICE_BASES = "service_bases"
VIA_REPO_ALIAS = "repo_alias"
#: A public host placed in a workspace repo because its calls are that repo's routes.
VIA_ROUTE_OVERLAP = "route_overlap"
#: Distinct routes a public host's calls must share with one repo before it reads as that repo.
_HOST_ROUTE_EVIDENCE = 3


def _place_label(label: str, repo_aliases: set[str], names: ServiceNameMap) -> ServiceName | None:
    """The repo a host label names: a repo alias first, then the service-name map."""
    mapped = names.lookup(label, HOST)
    if label in repo_aliases and (mapped is None or mapped.repo != label):
        # A map entry agreeing with the alias is the evidence; the alias alone is a name match.
        return ServiceName(label, HOST, label, VIA_REPO_ALIAS, "")
    return mapped


def _host_label(host: str, repo_aliases: set[str]) -> str:
    """The name *host* has inside the deployment: ``orders.svc.cluster.local`` is ``orders``."""
    internal_dns = host not in repo_aliases and host.endswith(_INTERNAL_HOST_SUFFIXES)
    return host.split(".")[0] if internal_dns else host


def _place_host(
    host: str, repo_aliases: set[str], names: ServiceNameMap
) -> tuple[str | None, bool, ServiceName | None]:
    """The target of a call to *host*, as :func:`_resolve_consumer_target` gives it."""
    if host in LOCALHOST_HOSTS:
        # No service identity: resolved by path uniqueness, not excluded as third-party.
        return None, False, None
    label = _host_label(host, repo_aliases)
    placed = _place_label(label, repo_aliases, names)
    if placed is not None:
        return placed.repo, False, placed
    # An unmapped internal or bare hostname is not third-party, a public dotted one is.
    return None, label == host and "." in host, None


def _is_outside(host: str, repo_aliases: set[str], names: ServiceNameMap) -> bool:
    """Whether *host*, which names no repo, is surely not a machine of this deployment."""
    first = host.partition(".")[0]
    if first.isdigit() or host.endswith(".svc"):
        return False  # an IP address, or a service and its namespace
    if host.count(".") == 1 and _place_label(first, repo_aliases, names):
        return False  # `orders.shop` can be both; `orders.shop.com` cannot
    return _place_host(host, repo_aliases, names)[1]


def _resolve_consumer_target(
    consumer: Contract,
    repo_aliases: set[str],
    service_bases: dict[str, str],
    names: ServiceNameMap,
    values: SettingValues,
) -> tuple[str | None, bool, ServiceName | None]:
    """Resolve a consumer's target repo, whether it is a third-party call, and why.

    Returns ``(target_repo, is_external, via)``, *via* naming the entry that
    settled the target (its ``source``: ``service_bases``, ``repo_alias`` or a
    service-name source such as ``compose``):

    - ``service_bases`` (host or ``${BASE}`` token) wins first;
    - a host equal to a workspace repo alias, or an internal-DNS host whose
      leading label is a repo alias (``backend.svc.cluster.local``), is internal;
    - a host or internal-DNS label the service-name map places, and a base
      token it knows as an address key (``CATALOGUE_URL``), resolve to that repo;
    - a ``service_bases`` token entry carries the path of the map's entry for its repo;
    - a host known only by its first label (``user${domain}``) is placed by the same
      three when that exact name is known, and else by its base token;
    - localhost and bare unknown hostnames (a compose service nothing maps)
      return ``(None, False, None)`` so path matching still applies;
    - any other *public* dotted host is third-party (``is_external=True``).
    """
    meta = consumer.meta
    host = meta.get("host")
    if DEFAULT_BASE_KEY in meta and (via := _instead_of_default(consumer, service_bases, values)):
        return via.repo or None, not via.repo, via
    if host:
        if host in service_bases:
            return service_bases[host], False, ServiceName(host, HOST, service_bases[host], VIA_SERVICE_BASES, "")
        return _place_host(host, repo_aliases, names)
    prefix = meta.get("host_prefix")
    if prefix:
        if prefix in service_bases:
            repo = service_bases[prefix]
            return repo, False, ServiceName(prefix, HOST, repo, VIA_SERVICE_BASES, "")
        placed = _place_label(prefix, repo_aliases, names)
        if placed is not None:
            return placed.repo, False, placed
    return _token_target(consumer, service_bases, names) or (None, False, None)


def _instead_of_default(
    consumer: Contract, service_bases: dict[str, str], values: SettingValues
) -> ServiceName | None:
    """Where the setting of *consumer* leads when it is given a value: its host is the default's."""
    token = consumer.meta["base_token"].lower()
    given = values.of(consumer)
    if (repo := service_bases.get(token)) is not None:
        path = given.value_path if given is not None and given.repo == repo else None
        return ServiceName(token, ENV, repo, VIA_SERVICE_BASES, "", path)
    return given if consumer.meta.get("host") not in service_bases else None


def _token_target(
    consumer: Contract, service_bases: dict[str, str], names: ServiceNameMap
) -> tuple[str, bool, ServiceName] | None:
    """Where *consumer*'s base token leads, None when nothing places it."""
    token = consumer.meta.get("base_token")
    if token:
        mapped = names.lookup(token, ENV)
        if token.lower() in service_bases:
            repo = service_bases[token.lower()]
            path = None  # no file places the key at *repo*: a base path may be guessed
            if mapped is not None and mapped.repo == repo:
                path = mapped.value_path or ""
            elif repo in names.ambiguous.get((ENV, token.lower()), ()):
                path = ""
            return repo, False, ServiceName(token.lower(), ENV, repo, VIA_SERVICE_BASES, "", path)
        if mapped is not None:
            return mapped.repo, False, mapped
    return None


def annotate_consumer_targets(
    contracts: list[Contract],
    service_bases: dict[str, str] | None = None,
    names: ServiceNameMap | None = None,
    services_by_repo: Mapping[str, RepoServices] | None = None,
) -> None:
    """Stamp each HTTP consumer's ``meta`` with its resolved target / external bit.

    Mutates the contracts in place so both :func:`..match_contracts` and the
    diagnostics builder read one resolution. ``service_bases`` maps a base token
    or host (case-insensitive) to a repo alias and always wins; *names* is the
    workspace's :class:`..service_names.ServiceNameMap`, read after the repo
    aliases. A target that is a workspace repo also gets ``target_via`` (the
    source that placed it) and, from a service-name source, ``target_evidence``
    (the file), which is what lets :func:`service_pass` draw a service-level edge.

    The keys this owns are cleared before being recomputed, so the result is
    a function of *contracts*, *service_bases* and *names* alone and not of
    whatever a previous run stamped. That matters now that incremental
    extraction carries contracts forward: a consumer resolved to ``gamma`` keeps
    that ``meta`` when it is reused, and if ``gamma`` has since left the
    workspace the resolution no longer fires — so without the clear, the stale
    target survives and the contract claims to call a repo that is not in the
    workspace any more. A call's base path is computed again, from the path its
    code writes, for the same reason.
    """
    names = names or ServiceNameMap()
    repo_aliases = {c.repo for c in contracts} | names.repos
    sb = {k.lower(): v for k, v in (service_bases or {}).items()}
    bases: dict[str, set[str]] = defaultdict(set)
    for b in names.base_paths:
        bases[b.repo].add(normalize_http_path(b.path))
    tails = _route_tails(contracts, bases)

    def place(host: str) -> Place:
        if given := sb.get(host):
            return Place(given)
        repo, _, via = _place_host(host, repo_aliases, names)
        outside = repo is None and _is_outside(host, repo_aliases, names)
        return Place(repo, via.service if via is not None else None, outside)

    values = SettingValues(names, place, services_by_repo or {})
    for c in contracts:
        if c.role != "consumer" or c.contract_type != "http":
            continue
        for key in _TARGET_KEYS:
            c.meta.pop(key, None)
        target, external, via = _resolve_consumer_target(c, repo_aliases, sb, names, values)
        if target and c.meta.get("host_prefix"):
            c.meta[PREFIX_PLACED] = True
        base = _call_base_path(c, via, bases, tails)
        default = _replaced_default(c, via)
        if base or default or DECLARED_PATH in c.meta:
            put_base_path(c, base, default)
        if not external and names.routes:
            target, via = _apply_gateway_route(c, target, via, names)
        if external:
            c.meta["external"] = True
        elif target:
            _stamp_target(c, target, via if target in repo_aliases else None)
    _place_public_hosts(contracts)


def _replaced_default(consumer: Contract, via: ServiceName | None) -> str:
    """The path of the code's own default, once the setting's value, and so its path, is known."""
    given = via is not None and via.kind == ENV and via.value_path is not None
    return str(consumer.meta.get(DEFAULT_BASE_KEY, "")) if given else ""


def _stamp_target(consumer: Contract, target: str, via: ServiceName | None) -> None:
    consumer.meta["target_repo"] = target
    if via is not None:
        consumer.meta["target_via"] = via.source
        if via.file:
            consumer.meta["target_evidence"] = via.file


def _place_public_hosts(contracts: list[Contract]) -> None:
    """Read an unmapped public host as the one workspace repo serving its calls' routes.

    A frontend often names its backend by a public host (``https://api.acme.com``)
    no config maps, which reads as third-party. When the host's calls hit at
    least :data:`_HOST_ROUTE_EVIDENCE` distinct routes of one other repo, and
    at least half of its distinct calls, and no other repo serves as many,
    the host is that repo. A real third-party API (Stripe, GitHub) shares a
    route or two with a workspace by chance, not most of its calls.
    """
    by_host: dict[str, list[Contract]] = defaultdict(list)
    for c in contracts:
        host = _public_host(c)
        if host:
            by_host[host].append(c)
    if not by_host:
        return
    routes = _routes_by_repo(contracts)
    for calls in by_host.values():
        repo = _serving_repo(calls, routes)
        if repo is None:
            continue
        for c in calls:
            c.meta.pop("external", None)
            c.meta["target_repo"] = repo
            c.meta["target_via"] = VIA_ROUTE_OVERLAP


def _public_host(c: Contract) -> str | None:
    """The public host an HTTP call marked third-party names, ``None`` for any other contract."""
    if c.role != "consumer" or c.contract_type != "http" or not c.meta.get("external"):
        return None
    host = c.meta.get("host") if not c.meta.get("base_token") else None
    return str(host) if host else None


_Route = tuple[str, tuple[str, ...]]
_RouteIndex = dict[str, dict[int, list[_Route]]]


def _route_key(contract: Contract) -> _Route | None:
    """``(method, segments)`` of *contract*'s path with mount and version prefixes off.

    The same reduction the candidate pass matches on, so ``/api/v1/users``
    meets ``/users``.
    """
    split = _split_http_id(normalize_contract_id(contract.contract_id))
    if split is None:
        return None
    return split[0], tuple(_segments(_candidate_http_path(split[1])))


def _routes_by_repo(contracts: list[Contract]) -> _RouteIndex:
    """``{repo: {segment count: [route]}}`` of every HTTP provider naming a resource.

    A catch-all (``/{param}``, ``/api/{param}``) meets any call and so is no
    evidence of which repo a host is.
    """
    out: _RouteIndex = defaultdict(lambda: defaultdict(list))
    for p in contracts:
        if p.role == "provider" and p.contract_type == "http":
            key = _route_key(p)
            if key is not None and _names_a_resource(list(key[1])):
                out[p.repo][len(key[1])].append(key)
    return out


def _evidence_keys(calls: list[Contract]) -> set[_Route]:
    """The distinct routes of *calls* that could tell one backend from another.

    An operational path (``/health``, ``/status``) is served by nearly every
    service, so it says nothing about which one a host is.
    """
    out: set[_Route] = set()
    for c in calls:
        key = _route_key(c)
        if key is not None and _tells_backends_apart(key):
            out.add(key)
    return out


def _tells_backends_apart(key: _Route) -> bool:
    segments = list(key[1])
    return not _is_generic_path("/" + "/".join(segments)) and _names_a_resource(segments)


def _served_routes(keys: set[_Route], by_length: dict[int, list[_Route]]) -> tuple[int, int]:
    """``(calls served, distinct provider routes they reach)`` for one repo."""
    calls = 0
    reached: set[_Route] = set()
    for method, path in keys:
        hits = [
            route
            for route in by_length.get(len(path), ())
            if _methods_compatible(method, route[0]) and _param_hits(list(path), list(route[1])) is not None
        ]
        if hits:
            calls += 1
            reached.update(hits)
    return calls, len(reached)


@dataclass(slots=True)
class _Tails:
    children: defaultdict[str, _Tails] = field(default_factory=lambda: defaultdict(_Tails))
    ends: set[tuple[str, str]] = field(default_factory=set)  # (base path, method)


def _call_base_path(
    consumer: Contract, via: ServiceName | None, bases: dict[str, set[str]], tails: dict[str, _Tails]
) -> str:
    if via is None or via.kind != ENV or HOST_ONLY_KEY in consumer.meta:
        return ""
    if via.value_path is None and via.source == VIA_SERVICE_BASES and via.repo in bases:
        # No file gives the value: the base path of the target is the guess.
        return _served_base_path(consumer, bases[via.repo], tails.get(via.repo))
    return via.value_path or ""


def _served_base_path(consumer: Contract, bases: set[str], tails: _Tails | None) -> str:
    method, path = consumer.meta["method"], consumer.meta.get(DECLARED_PATH, consumer.meta["path"])
    nodes = [tails] if tails else []
    for s in _segments(path):
        steps = (s,) if s == _PARAM else (s, _PARAM)
        nodes = [n.children[t] for n in nodes for t in steps if t in n.children]
    under = {b for n in nodes for b, m in n.ends if _methods_compatible(method, m)}
    if any(path == b or path.startswith(b + "/") for b in bases):
        return ""
    return under.pop() if len(under) == 1 else ""


def _route_tails(contracts: list[Contract], bases: dict[str, set[str]]) -> dict[str, _Tails]:
    tails: dict[str, _Tails] = defaultdict(_Tails)
    for p in contracts:
        split = _split_http_id(normalize_contract_id(p.contract_id)) if p.repo in bases else None
        if p.role != "provider" or split is None:
            continue
        route = _segments(split[1])
        for b in ("", *bases[p.repo]):
            head = _segments(b)
            if route[: len(head)] != head or not _names_a_resource(route[len(head) :]):
                continue
            node = tails[p.repo]
            for s in route[len(head) :]:
                node = node.children[s]
            node.ends.add((b, split[0]))
    return tails


def _serving_repo(calls: list[Contract], routes: _RouteIndex) -> str | None:
    """The one repo other than the callers' own serving most of *calls*' distinct routes.

    It must reach :data:`_HOST_ROUTE_EVIDENCE` distinct routes of its own and
    serve at least half of the host's distinct calls, operational ones counted.
    """
    keys = _evidence_keys(calls)
    every_call = {normalize_contract_id(c.contract_id) for c in calls}
    own = {c.repo for c in calls}
    scored = sorted(
        ((repo, *_served_routes(keys, by_length)) for repo, by_length in routes.items() if repo not in own),
        key=lambda row: -row[1],
    )
    if not scored:
        return None
    repo, served, reached = scored[0]
    if reached < _HOST_ROUTE_EVIDENCE or served * 2 < len(every_call):
        return None
    if len(scored) > 1 and scored[1][1] == served:
        return None
    return repo


#: Stamped when the start of a host is a known name. An unknown one leaves the
#: call matched by its path, as if it named no host.
PREFIX_PLACED = "host_prefix_placed"

_TARGET_KEYS = (
    "target_repo",
    "external",
    "target_via",
    "target_evidence",
    "route_path",
    "route_service",
    PREFIX_PLACED,
)


def _through_gateway(
    consumer: Contract, target: str | None, via: ServiceName | None, names: ServiceNameMap
) -> tuple[GatewayRoute, str] | None:
    """The gateway route *consumer* travels, and the path it forwards, when one applies.

    A call reaches a gateway when its host or base resolved to the gateway's
    repo, or when it names no host or base at all and sits in the gateway's
    repo (pages the gateway serves itself). To travel a route to a service of the
    gateway's own repo, it must reach or sit in the gateway's service. Ceiling: a
    relative call from a separate frontend repo is not routed; it would need the
    frontend's own proxy or base config to say which gateway it talks to. One from
    another service of the gateway's repo travels routes to other repos only.
    """
    if target is not None:
        gateway, service = target, via.service if via is not None else None
    elif is_relative(consumer):
        gateway = consumer.repo
        own = consumer.service or ""
        routed = any(r.gateway == gateway and r.gateway_service == own for r in names.routes)
        service = own if routed else None
    else:
        return None
    split = _split_http_id(normalize_contract_id(consumer.contract_id))
    return names.route_for(gateway, split[1], service) if split is not None else None


def _apply_gateway_route(
    consumer: Contract, target: str | None, via: ServiceName | None, names: ServiceNameMap
) -> tuple[str | None, ServiceName | None]:
    """Retarget *consumer* to the service its gateway route forwards to, stamping the
    forwarded path; unchanged when no route applies."""
    routed = _through_gateway(consumer, target, via, names)
    if routed is None:
        return target, via
    route, consumer.meta["route_path"] = routed
    if route.repo == route.gateway:
        # The repo alone does not say which of its services the route reaches.
        consumer.meta["route_service"] = route.service or ""
    return route.repo, ServiceName(route.name, HOST, route.repo, route.source, route.file)


# ---------------------------------------------------------------------------
# Passes
# ---------------------------------------------------------------------------


def _split_http_id(normalized_id: str) -> tuple[str, str] | None:
    """Return ``(method, path)`` for a normalized ``http::`` id, else ``None``."""
    parts = normalized_id.split("::", 2)
    if len(parts) != 3 or parts[0] != "http":
        return None
    return parts[1], parts[2]


def _candidate_http_path(path: str) -> str:
    """Reduce an HTTP path to its mount-agnostic core for candidate matching.

    Strips leading unresolved base ``{param}`` segments and known mount/version
    prefixes so routes that differ only by an API mount or version prefix
    collapse to the same key:

    - ``/api/v1/users`` → ``/users``
    - ``/{param}/resource`` → ``/resource``
    - ``/v1/resource`` → ``/resource``
    """
    segments = [s for s in path.split("/") if s]
    while segments and (
        segments[0] == "{param}"
        or segments[0] in _MOUNT_PREFIX_SEGMENTS
        or _VERSION_SEGMENT_RE.match(segments[0])
    ):
        segments.pop(0)
    return "/" + "/".join(segments)


def _is_static_asset_path(path: str) -> bool:
    """True when *path*'s final segment looks like a static asset file."""
    last = path.rsplit("/", 1)[-1].split("?")[0].lower()
    return last.endswith(_STATIC_ASSET_SUFFIXES)


def _is_generic_path(path: str) -> bool:
    """True when *path* is the root or only operational segments (``/health``, ``/api/v1/metrics``).

    Leading mount and version prefixes and leading unresolved ``{param}``
    segments are stripped first, so ``/{param}/status`` is generic: the
    unresolved segment cannot place the call, and the rest names no service.
    """
    segments = [s for s in _candidate_http_path(path).split("/") if s]
    if not segments:
        return not path.strip("/")  # the root; a bare ``/{param}`` or ``/api/v1`` is not generic
    return all(s in _GENERIC_SEGMENTS for s in segments)


def is_relative(consumer: Contract) -> bool:
    """Whether *consumer* names neither a host nor a base, so it calls its own origin."""
    return not any(consumer.meta.get(k) for k in ("host", PREFIX_PLACED, "base_token"))


def reaches_own_origin(consumer: Contract) -> bool:
    """Whether *consumer* is a relative native ``fetch``, which the page's own server receives.

    A wrapper (``apiRequest('/api/x')``) is left out: it may prepend a backend
    origin the extractor did not read. Ceiling: an axios or HttpClient call
    with no configured base reaches its origin too; reading that needs the
    instance's config.
    """
    return is_relative(consumer) and consumer.meta.get("client") == "fetch"


# A base that is the page's own origin (``${window.location.origin}/x``), as the
# dialects record it: the whole expression or its last name.
_PAGE_ORIGIN_RE = re.compile(r"(?:^|\.)location\.(?:origin|host)$|^origin$")


def aims_elsewhere(consumer: Contract) -> bool:
    """Whether *consumer*'s base or host points at a service nothing in the workspace places.

    An unresolved env var or SDK ``baseURL`` (``${RAG_API_URL}/health``) or an
    unmapped hostname may name another program entirely. The local machine and
    the page's own origin are no such evidence, and a target the host or base
    resolved settles it.
    """
    meta = consumer.meta
    if meta.get("target_repo"):
        return False
    host = meta.get("host")
    # ``${env.API_URL || location.origin}``: the configured name comes first.
    token = fallback_operands(meta.get("base_token") or "")[0].lower()
    if token and not _PAGE_ORIGIN_RE.search(token):
        return True
    return bool(host) and host not in LOCALHOST_HOSTS


def accepts(provider: Contract, consumer: Contract) -> bool:
    """Whether *provider* may serve *consumer* when the path alone joins them.

    A generic path (:func:`_is_generic_path`) links only to the consumer's
    resolved target repo, or, with no target, to a provider in the consumer's
    own repo (a script probing the server it ships beside) when nothing in the
    call points elsewhere (:func:`aims_elsewhere`): every service answers
    ``/health``, so an unplaced base says nothing about which one. Any other
    path is accepted. A path is judged as the code writes it and as a gateway
    forwards it. A call a gateway forwards inside its own repo is served by the
    one service the route names, or by one built with it (:func:`.within`).
    """
    named = consumer.meta.get("route_service")
    if named is not None and not within(provider.service or "", named):
        return False
    split = _split_http_id(normalize_contract_id(consumer.contract_id))
    if split is None:
        return True
    paths = (consumer.meta.get("route_path", split[1]), consumer.meta.get(DECLARED_PATH))
    if not any(p and _is_generic_path(p.lower()) for p in paths):
        return True
    if aims_elsewhere(consumer):
        return False
    return provider.repo == (consumer.meta.get("target_repo") or consumer.repo)


def _methods_compatible(consumer_method: str, provider_method: str) -> bool:
    """HTTP methods match if equal or either side is the ``*`` wildcard."""
    return consumer_method == provider_method or consumer_method == "*" or provider_method == "*"


def _method_fits(method: str, provider: Contract) -> bool:
    """Whether *provider*'s method serves a call made with *method*."""
    split = _split_http_id(normalize_contract_id(provider.contract_id))
    return split is not None and _methods_compatible(method, split[0])


def is_deferred(consumer: Contract) -> bool:
    """A base-stripped or gateway-routed consumer skips the exact pass; its own pass owns it."""
    return bool(consumer.meta.get("base_stripped") or "route_path" in consumer.meta)


def gateway_pass(state: MatchState) -> None:
    """Link each gateway-routed consumer on the path its route forwards, in the route's target.

    A routed consumer no provider there serves is left to :func:`service_pass`,
    which draws the service-level edge the route itself establishes. A relative
    ``fetch`` its own service serves is served there, as in the exact pass.
    """
    for consumer in state.unmatched("http"):
        upstream = consumer.meta.get("route_path")
        split = _split_http_id(normalize_contract_id(consumer.contract_id))
        if upstream is None or split is None:
            continue
        if reaches_own_origin(consumer) and any(
            internal(p, consumer) for p in state.providers_of(consumer)
        ):
            state.mark_served(consumer)
            continue
        target = consumer.meta.get("target_repo")
        keys = find_matching_keys(f"http::{split[0]}::{upstream}", state.provider_index)
        providers = [p for k in keys for p in state.provider_index[k] if p.repo == target]
        for provider in providers:
            if not internal(provider, consumer) and accepts(provider, consumer):
                state.add(consumer, provider, LinkStrategy.GATEWAY_ROUTE)


def gateway_route_links(routes: Iterable[GatewayRoute]) -> list[ContractLink]:
    """One service-level edge per route, from the gateway to the service it forwards to.

    The route is declared config, so the edge carries a route registration's
    confidence; its consumer file is the config file when that sits in the
    gateway's own repo, else the repo root (a config server's file).
    """
    confidence = link_confidence(
        LinkStrategy.GATEWAY_ROUTE, ORIGIN_CONFIDENCE[ContractOrigin.ROUTE_REGISTRATION]
    )
    links: list[ContractLink] = []
    for r in routes:
        if not r.repo:
            continue  # a blocker: the target is outside the workspace or disputed
        own = r.file.startswith(f"{r.gateway}/")
        forwarded = "?" if r.upstream is None else r.upstream or "/"
        links.append(
            ContractLink(
                contract_id=f"http::*::{r.prefix}/**",
                contract_type="http",
                match_type=match_type_for(LinkStrategy.GATEWAY_ROUTE),
                confidence=confidence,
                provider_repo=r.repo,
                provider_file="",
                provider_symbol=f"{r.name} ({r.source})",
                provider_service=r.service or None,
                consumer_repo=r.gateway,
                consumer_file=r.file[len(r.gateway) + 1 :] if own else "",
                consumer_symbol=f"{r.prefix}/** -> {forwarded}",
                consumer_service=r.gateway_service or None,
                strategy=LinkStrategy.GATEWAY_ROUTE,
            )
        )
    return links


def base_resolved_pass(state: MatchState) -> None:
    """Match consumers whose unresolved base was stripped, on their host-relative path.

    The strategy names how the target service was settled: a host or
    ``service_bases`` target that narrows to a provider (``service_mapped``),
    the only service serving the path (``unique_path``), or neither, linking
    every service that serves it (``ambiguous_path``, a candidate) when they
    share one repo. Services in two or more repos link to none
    (:meth:`.common.MatchState.refuse`).
    """
    for consumer in state.unmatched("http"):
        if not consumer.meta.get("base_stripped") or "route_path" in consumer.meta:
            continue
        providers = [
            p
            for p in state.providers_of(consumer)
            if not internal(p, consumer) and accepts(p, consumer)
        ]
        if not providers:
            continue
        # A config target only resolves the link when it actually narrows to a
        # provider; a stale/typo'd target falls back to all providers and must
        # not be treated as resolved (else an ambiguous link emits as exact).
        providers = own_repo_first(providers, consumer)
        target = consumer.meta.get("target_repo")
        narrowed = [p for p in providers if p.repo == target] if target else []
        if narrowed:
            providers, strategy = narrowed, LinkStrategy.SERVICE_MAPPED
        elif spans_repos(providers):
            # A target the workspace's own config placed stays unmatched, so
            # the service pass draws its edge to that repo.
            if not consumer.meta.get("target_evidence"):
                state.refuse(consumer)
            continue
        else:
            strategy = _one_repo_strategy(providers)
        for provider in providers:
            state.add(consumer, provider, strategy)


def _one_repo_strategy(providers: list[Contract]) -> LinkStrategy:
    """``unique_path`` for one service of one repo, ``ambiguous_path`` for several."""
    if len({p.service for p in providers}) == 1:
        return LinkStrategy.UNIQUE_PATH
    return LinkStrategy.AMBIGUOUS_PATH


def own_repo_mounts(state: MatchState, consumer: Contract) -> bool:
    """Whether one route of *consumer*'s own repo is its path behind a mount or version prefix.

    A call through a client wrapper names neither host nor base, so its path may lack the
    prefix the wrapper adds (``/auth/login`` for ``/api/v1/auth/login``). Another repo that
    declares the shorter path word for word is then weaker evidence, and the call is left to
    :func:`candidate_pass`. A wrapper only adds: a route under another version, or one with
    a parameter in front, is not the call's. Nor is one of two routes that pass links. A
    native ``fetch`` writes the whole path, so it is not asked, and neither is a call its own
    service already serves.
    """
    says_where = consumer.meta.get("target_repo") or consumer.meta.get("host_prefix")
    if says_where or not is_relative(consumer) or reaches_own_origin(consumer):
        return False
    split = _split_http_id(normalize_contract_id(consumer.contract_id))
    if state.is_matched(consumer) or split is None or _is_static_asset_path(split[1]):
        return False
    own = [
        p
        for p in _mount_index(state).get(_candidate_http_path(split[1]), ())
        if p.repo == consumer.repo and _method_fits(split[0], p)
    ]
    if len(own) != 1 or internal(own[0], consumer):
        return False
    return _adds_a_prefix(own[0], split[1]) and accepts(own[0], consumer)


def _adds_a_prefix(provider: Contract, path: str) -> bool:
    """Whether *provider* serves *path* behind a prefix that holds no parameter."""
    split = _split_http_id(normalize_contract_id(provider.contract_id))
    if split is None or not split[1].endswith(path):
        return False
    prefix = split[1].removesuffix(path)
    return bool(prefix) and "{" not in prefix


def _mount_index(state: MatchState) -> dict[str, list[Contract]]:
    """The HTTP providers by path, mount and version prefixes off, read once per run."""
    if state.http_mounts is None:
        state.http_mounts = defaultdict(list)
        for key, providers in state.provider_index.items():
            split = _split_http_id(key)
            core = _candidate_http_path(split[1]) if split is not None else "/"
            if core != "/":  # else nothing concrete left to match on
                state.http_mounts[core].extend(providers)
    return state.http_mounts


def candidate_pass(state: MatchState) -> None:
    """Retry unmatched consumers after collapsing mount/version/base prefixes on both sides.

    A collapsed path two or more repos serve links to none of them. A consumer
    whose base or host points elsewhere (:func:`aims_elsewhere`) is not
    retried: with the host open, a path that only meets a route once rewritten
    is no evidence (an SDK's ``${baseURL}/files`` is not ``/{id}/files``).
    """
    candidate_index = _mount_index(state)
    for consumer in state.unmatched("http"):
        split = _split_http_id(normalize_contract_id(consumer.contract_id))
        if split is None or aims_elsewhere(consumer):
            continue
        method, path = split
        path = consumer.meta.get("route_path", path)
        if _is_static_asset_path(path):
            continue
        core = _candidate_http_path(path)
        if core in ("", "/"):
            continue

        servers = [
            p
            for p in prefer_target_repo(candidate_index.get(core, []), consumer)
            if not internal(p, consumer) and accepts(p, consumer) and _method_fits(method, p)
        ]
        servers = own_repo_first(servers, consumer)
        if spans_repos(servers):
            state.refuse(consumer)
            continue
        for provider in servers:
            state.add(consumer, provider, LinkStrategy.PREFIX_STRIPPED)


def _segments(path: str) -> list[str]:
    return [s for s in path.split("/") if s]


def _names_a_resource(segments: list[str]) -> bool:
    """Whether *segments* hold a literal that is no mount, version or operational word.

    A provider path with none (``/{param}``, ``/api/{param}``, ``/{param}/status``) is a
    catch-all: a concrete call segment meeting it says nothing about the route.
    """
    return any(
        s != _PARAM
        and s not in _MOUNT_PREFIX_SEGMENTS
        and s not in _GENERIC_SEGMENTS
        and not _VERSION_SEGMENT_RE.match(s)
        for s in segments
    )


def _param_hits(call: list[str], route: list[str]) -> int | None:
    """How many of *route*'s ``{param}`` segments a concrete segment of *call* fills.

    ``None`` when the paths differ in length or any segment differs where *route*
    holds a literal. ``0`` means the two paths are the same text.
    """
    if len(call) != len(route):
        return None
    hits = 0
    for seen, declared in zip(call, route, strict=True):
        if seen == declared:
            continue
        if declared != _PARAM:
            return None
        hits += 1
    return hits


def _matching_param_routes(
    call: list[str],
    method: str,
    routes: list[tuple[str, list[str], Contract]],
) -> list[tuple[int, Contract]]:
    """Return compatible provider routes ranked by the number of parameter hits."""
    fits = []
    for route_method, segments, provider in routes:
        hits = _param_hits(call, segments)
        if hits and _methods_compatible(method, route_method):
            fits.append((hits, provider))
    return fits


def _link_param_candidates(
    state: MatchState,
    consumer: Contract,
    fits: list[tuple[int, Contract]],
) -> None:
    """Link the most-literal candidates or refuse an ambiguous cross-repo match."""
    servers: list[Contract] = []
    own = [fit for fit in fits if fit[1].repo == consumer.repo]
    for group in (fits,) if consumer.meta.get("target_repo") else (own, fits):
        fewest = min((hits for hits, _ in group), default=0)
        servers = [
            p
            for p in prefer_target_repo([p for hits, p in group if hits == fewest], consumer)
            if not internal(p, consumer) and accepts(p, consumer)
        ]
        servers = own_repo_first(servers, consumer)
        if servers:
            break

    if spans_repos(servers):
        state.refuse(consumer)
        return

    for provider in servers:
        state.add(consumer, provider, LinkStrategy.PARAM_SEGMENT)


def segment_pass(state: MatchState) -> None:
    """Link a call with a concrete value in a parameter position to the route declaring a ``{param}`` there.

    ``GET /api/render/1`` meets ``GET /api/render/{param}``: same segment count, every
    segment equal or a provider ``{param}``, at least one of the latter. Runs last among
    the path passes, so only consumers an exact, base-resolved or prefix-stripped match
    left alone get here; links are :attr:`LinkStrategy.PARAM_SEGMENT` candidates.

    Of the routes a call fits, only the most literal stand: ``/users/me`` leaves
    ``/users/{param}`` out when both are declared. A provider with no literal naming a
    resource (:func:`_names_a_resource`) is never a target. Routes in two or more repos
    link to none of them, and a consumer whose base or host points elsewhere is not
    tried, as in :func:`candidate_pass`.
    """
    routes: dict[int, list[tuple[str, list[str], Contract]]] = defaultdict(list)
    for key, providers in state.provider_index.items():
        split = _split_http_id(key)
        if split is None:
            continue
        segments = _segments(split[1])
        if _PARAM not in segments or not _names_a_resource(segments):
            continue
        routes[len(segments)].extend((split[0], segments, p) for p in providers)

    for consumer in state.unmatched("http"):
        split = _split_http_id(normalize_contract_id(consumer.contract_id))
        if split is None or aims_elsewhere(consumer):
            continue
        method, path = split
        path = consumer.meta.get("route_path", path)
        if _is_static_asset_path(path):
            continue
        call = _segments(path)
        if not call:
            continue

        fits = _matching_param_routes(
            call,
            method,
            routes.get(len(call), []),
        )
        _link_param_candidates(state, consumer, fits)


def service_pass(state: MatchState) -> None:
    """Draw a service-level edge for each consumer whose target is known but whose route is not.

    The host (or base token) places the call in a workspace repo, yet no
    provider there, or anywhere, serves its path: the dependency is real, the
    route is unread. Each such consumer gets one :attr:`LinkStrategy.HOST_ONLY`
    link to the target repo with no provider file, kept apart from route links
    in :attr:`.common.MatchState.service_links`.
    """
    seen: set[tuple[str, ...]] = set()
    for consumer in state.unmatched("http"):
        meta = consumer.meta
        target = meta.get("target_repo")
        via = meta.get("target_via")
        # A host that only equals a repo name is not evidence enough for an edge.
        if not target or not via or via == VIA_REPO_ALIAS or target == consumer.repo:
            continue
        key = (consumer.repo, consumer.file_path, normalize_contract_id(consumer.contract_id), target)
        if key in seen:
            continue
        seen.add(key)
        name = meta.get("host") or meta.get("host_prefix") or meta.get("base_token") or target
        state.service_links.append(
            ContractLink(
                contract_id=consumer.contract_id,
                contract_type=consumer.contract_type,
                match_type=match_type_for(LinkStrategy.HOST_ONLY),
                confidence=link_confidence(LinkStrategy.HOST_ONLY, consumer.confidence),
                provider_repo=target,
                provider_file="",
                provider_symbol=f"{name} ({meta['target_via']})",
                provider_service=meta.get("route_service") or None,
                consumer_repo=consumer.repo,
                consumer_file=consumer.file_path,
                consumer_symbol=consumer.symbol_name,
                consumer_service=consumer.service,
                consumer_symbol_id=consumer.symbol_id,
                strategy=LinkStrategy.HOST_ONLY,
            )
        )


__all__ = [
    "accepts",
    "annotate_consumer_targets",
    "base_resolved_pass",
    "candidate_pass",
    "gateway_pass",
    "gateway_route_links",
    "is_deferred",
    "is_relative",
    "own_repo_mounts",
    "reaches_own_origin",
    "segment_pass",
    "service_pass",
]
