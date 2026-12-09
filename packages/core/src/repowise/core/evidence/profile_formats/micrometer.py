"""HTTP server timers in Prometheus text: production route latency.

A web framework's metrics time every request it serves, tagged with the route
template the framework matched, never the URL requested. One scrape is a file
``repowise evidence add`` reads::

    curl -s http://localhost:8080/actuator/prometheus > routes.prom

Two families are read (:data:`ROUTE_METRICS`, the first one the scrape holds):

- Micrometer (Spring Boot Actuator): ``http_server_requests_seconds`` with
  ``method``, ``uri`` and ``status``.
- OpenTelemetry's HTTP server duration, as its Prometheus exporter or the
  Collector writes it: ``http_server_request_duration_seconds`` (or with no
  unit suffix, as an exporter told to drop it writes it) with
  ``http_request_method``, ``http_route`` and ``http_response_status_code``
  (semantic conventions 1.21 and later), or ``http_server_duration``
  (milliseconds, ``_milliseconds`` or ``_ms`` as exporters suffix it) with
  ``http_method``, ``http_route`` and ``http_status_code`` before them. The
  dotted names Prometheus 3 keeps (``{"http.server.request.duration_seconds_count",
  "http.route"="/users/{id}"}``) read the same. Only ``http_route`` names the
  route: ``http_target`` and ``url_*`` carry the URL requested and are never read.

Each method and route becomes a ``route_latency`` entry: ``count`` and
``total_ms`` add up the ``_count`` and ``_sum`` series of every status and
other label, and ``errors`` counts the requests answered with a 5xx status. A
series is read only with both its ``_count`` and ``_sum`` and at least one
request. Every other metric in the scrape is not read, and a scrape whose
series name several services (``job`` or ``service_name``) is refused, since
their routes would add up into one.

What is not a route stays out (``skipped`` by reason): a series with no route
label (``no_route``), the tag values Spring writes for a request no handler
matched (``NOT_FOUND``, ``REDIRECTION``, ``UNKNOWN``, ``root``), and a ``**``
pattern, which is Spring's static resource handler (``/**``, ``/webjars/**``)
as often as a controller's. A route that reads as a URL is refused when the
document is parsed (``not_a_route_template``).

Ceilings: the counters are cumulative since the service started, so the
window is unknown and a scrape covers everything the process served (scrape
right after the load, or from a fresh process). With a histogram (Micrometer's
``percentiles-histogram``, OpenTelemetry's default), ``p50_ms`` and ``p95_ms``
are read from the cumulative ``_bucket`` series (the same window as ``_count``
and ``_sum``), interpolated as Prometheus' ``histogram_quantile``, and only
when a route's buckets are complete (``+Inf`` equal to the count) and
non-decreasing. Client-side percentile gauges (``quantile="0.95"``) cover a
decaying window that does not match the counts and are not read. ``_max`` is a
decaying gauge and is not read.
"""

from __future__ import annotations

import itertools
import math
import re
from collections import Counter
from dataclasses import dataclass
from typing import Any

from ..format_v1 import EVIDENCE_FORMAT, EvidenceFormatError


@dataclass(frozen=True)
class RouteMetric:
    """One HTTP server timer: its metric names (``_count``, ``_sum`` and
    ``_bucket`` follow them) and the labels that carry its method, route
    template and status, each first match wins."""

    tool: str
    names: tuple[str, ...]
    method: tuple[str, ...]
    route: tuple[str, ...]
    status: tuple[str, ...]
    #: Milliseconds in one unit of the metric's values and bucket bounds.
    ms_per_unit: float


#: The timers read, in the order tried: a scrape is read by the first it holds.
#: A metric or label not named here is never read as a route.
ROUTE_METRICS: tuple[RouteMetric, ...] = (
    RouteMetric(
        "micrometer", ("http_server_requests_seconds",), ("method",), ("uri",), ("status",), 1000.0
    ),
    RouteMetric(
        "opentelemetry",
        (
            "http_server_request_duration_seconds",
            "http_server_request_duration",
            "http.server.request.duration_seconds",
            "http.server.request.duration",
        ),
        ("http_request_method", "http.request.method"),
        ("http_route", "http.route"),
        ("http_response_status_code", "http.response.status_code"),
        1000.0,
    ),
    RouteMetric(
        "opentelemetry",
        (
            "http_server_duration_milliseconds",
            "http_server_duration_ms",
            "http_server_duration",
            "http.server.duration_milliseconds",
            "http.server.duration",
        ),
        ("http_method", "http.method"),
        ("http_route", "http.route"),
        ("http_status_code", "http.status_code"),
        1.0,
    ),
)
#: Labels that name the service a series came from.
_SERVICE_LABELS = ("job", "service_name", "service.name")
_HINT = (
    "scrape a service's HTTP server metrics (Micrometer's Prometheus registry, or "
    "OpenTelemetry's Prometheus exporter): "
    "curl -s http://localhost:8080/actuator/prometheus > routes.prom"
)
_QUOTED = r'"(?:[^"\\]|\\.)*"'
_LABEL_BODY = rf'(?:[^"}}]|{_QUOTED})*'
#: ``name{labels} value [timestamp] [# exemplar]``, or ``{"dotted.name", labels} value`` as
#: Prometheus 3 writes a name outside the legacy charset; label names may be
#: quoted the same way, and values are quoted with ``\\``, ``\"`` and ``\n`` escapes.
_SAMPLE_RE = re.compile(
    rf"^(?:(?P<name>[A-Za-z_:][\w:]*)(?:\{{(?P<labels>{_LABEL_BODY})\}})?"
    rf"|\{{\s*(?P<quoted>{_QUOTED})\s*(?:,(?P<more>{_LABEL_BODY}))?\}})"
    r"\s+(?P<value>\S+)(?:\s+-?\d+(?:\.\d+)?)?(?:\s+#.*)?\s*$"
)
_LABEL_RE = re.compile(rf"\s*([A-Za-z_]\w*|{_QUOTED})\s*=\s*({_QUOTED})\s*,?")
_ESCAPES = {"\\\\": "\\", '\\"': '"', "\\n": "\n"}


#: The first line of a Prometheus text exposition: a metric's ``# HELP`` or ``# TYPE``.
_FIRST_LINE_RE = re.compile(
    rb'# (?:HELP (?:[A-Za-z_:][\w:]*|"[^"\r\n]+")[ \r\n]'
    rb'|TYPE (?:[A-Za-z_:][\w:]*|"[^"\r\n]+") (?:counter|gauge|summary|histogram|untyped)\r?\n)'
)


def sniff(head: bytes) -> bool:
    """A Prometheus text exposition: it opens with a metric's ``# HELP`` or ``# TYPE`` line."""
    return _FIRST_LINE_RE.match(head.lstrip(b"\xef\xbb\xbf").lstrip()) is not None


def _unquote(text: str) -> str:
    if not text.startswith('"'):
        return text
    return re.sub(r'\\[\\"n]', lambda m: _ESCAPES[m.group(0)], text[1:-1])


def _labels(raw: str | None) -> dict[str, str] | None:
    out: dict[str, str] = {}
    pos = 0
    text = raw or ""
    while pos < len(text):
        match = _LABEL_RE.match(text, pos)
        if match is None:
            return None if text[pos:].strip(" ,") else out
        out[_unquote(match.group(1))] = _unquote(match.group(2))
        pos = match.end()
    return out


def _value(text: str) -> float | None:
    try:
        number = float(text)
    except ValueError:
        return None
    return number if math.isfinite(number) and number >= 0 else None


def _samples(text: str) -> list[tuple[str, dict[str, str], str]]:
    """``(name, labels, value)`` of every HTTP sample line that parses."""
    out = []
    for line in text.splitlines():
        if line.startswith("#") or "http" not in line:
            continue
        match = _SAMPLE_RE.match(line)
        if match is None:
            continue
        if match.group("quoted") is not None:
            name, labels = _unquote(match.group("quoted")), _labels(match.group("more"))
        else:
            name, labels = match.group("name"), _labels(match.group("labels"))
        if labels is not None:
            out.append((name, labels, match.group("value")))
    return out


def _first(labels: dict[str, str], names: tuple[str, ...]) -> str | None:
    return next((labels[n] for n in names if n in labels), None)


def _series(
    base: str, samples: list[tuple[str, dict[str, str], str]]
) -> list[tuple[dict[str, str], float, float]]:
    """``(labels, count, total)`` of every *base* timer series with both its
    ``_count`` and ``_sum`` and at least one request: a series missing either
    (a cut or filtered scrape) would read as requests taking no time, or time
    with none."""
    halves: dict[frozenset[tuple[str, str]], dict[str, float]] = {}
    for name, labels, raw in samples:
        suffix = name[len(base) :] if name.startswith(base) else None
        value = _value(raw)
        if suffix in ("_count", "_sum") and value is not None:
            halves.setdefault(frozenset(labels.items()), {})[suffix] = value
    return [
        (dict(key), got["_count"], got["_sum"])
        for key, got in halves.items()
        if got.keys() == {"_count", "_sum"} and got["_count"] >= 1
    ]


def _not_a_route(metric: RouteMetric, route: str | None) -> str | None:
    """Why the route label names no route the code declares, or None."""
    if not route:
        return "no_route"
    if metric.tool != "micrometer":
        return None
    if not route.startswith("/"):
        return "unmatched_request"
    if "**" in route:
        return "static_resource_pattern"
    return None


def _fold(
    metric: RouteMetric, series: list[tuple[dict[str, str], float, float]]
) -> tuple[dict[tuple[str, str], dict[str, Any]], dict[str, int]]:
    """One entry per ``(method, route)``, and the skipped ones counted once each by reason."""
    routes: dict[tuple[str, str], dict[str, Any]] = {}
    skipped: dict[tuple[str, str], str] = {}
    for labels, count, total in series:
        method, route = _first(labels, metric.method), _first(labels, metric.route)
        if not method:
            continue
        why = _not_a_route(metric, route)
        if why is not None or route is None:
            skipped[(method, route or "")] = why or "no_route"
            continue
        entry = routes.setdefault(
            (method, route),
            {"method": method, "route": route, "count": 0, "total_ms": 0.0, "errors": 0},
        )
        entry["count"] += int(count)
        entry["total_ms"] += total * metric.ms_per_unit
        status = _first(labels, metric.status) or ""
        entry["errors"] += int(count) if status.startswith("5") else 0
    return routes, dict(Counter(skipped.values()))


def _bound(le: str | None) -> float | None:
    """A bucket's ``le`` as a non-negative bound (``+Inf`` included), else None."""
    try:
        bound = float(le) if le is not None else None
    except ValueError:
        return None
    if bound is None or not (bound >= 0 and (math.isfinite(bound) or bound == math.inf)):
        return None
    return bound


def _bucket_rows(
    metric: RouteMetric, base: str, samples: list[tuple[str, dict[str, str], str]]
) -> dict[tuple[str, str], dict[float, float]]:
    """``le``-bounded cumulative counts per ``(method, route)``, summed over the
    series that fold into one entry exactly as ``_fold`` sums counts. A
    client-side percentile gauge (a ``quantile`` label) covers a decaying
    window that does not match the counts and is left out, and so is a route
    whose series do not all share one set of bounds: a bound only some of them
    have would count only their requests."""
    rows: dict[tuple[str, str], dict[float, float]] = {}
    bounds: dict[tuple[str, str], dict[frozenset[tuple[str, str]], set[float]]] = {}
    for name, labels, raw in samples:
        if name != f"{base}_bucket" or "quantile" in labels:
            continue
        method, route = _first(labels, metric.method), _first(labels, metric.route)
        bound, value = _bound(labels.get("le")), _value(raw)
        if not method or route is None or bound is None or value is None:
            continue
        row = rows.setdefault((method, route), {})
        row[bound] = row.get(bound, 0.0) + value
        series = frozenset((k, v) for k, v in labels.items() if k != "le")
        bounds.setdefault((method, route), {}).setdefault(series, set()).add(bound)
    mixed = [k for k, by in bounds.items() if len({frozenset(b) for b in by.values()}) > 1]
    for key in mixed:
        del rows[key]
    return rows


def _quantile(buckets: dict[float, float], count: int, q: float) -> float | None:
    """``q``'s latency in the metric's unit, interpolated linearly inside the bucket that
    holds the rank, as Prometheus' ``histogram_quantile``. None when the
    buckets are incomplete (``+Inf`` not equal to the count), not
    non-decreasing, or the rank lands past the last finite bucket."""
    if buckets.get(math.inf) != float(count):
        return None
    bounds = sorted(buckets)
    cumulative = [buckets[bound] for bound in bounds]
    if any(hi < lo for lo, hi in itertools.pairwise(cumulative)):
        return None
    rank = q * count
    previous_bound = 0.0
    previous_count = 0.0
    for bound, hit in zip(bounds, cumulative, strict=False):
        if hit < rank:
            previous_bound, previous_count = bound, hit
            continue
        if bound == math.inf:
            return None
        return previous_bound + (bound - previous_bound) * (rank - previous_count) / (
            hit - previous_count
        )
    return None


def _services(found: list[tuple[dict[str, str], float, float]]) -> set[str]:
    """The services the series name, by the service label that tells most apart."""
    return max(
        ({labels[k] for labels, _, _ in found if labels.get(k)} for k in _SERVICE_LABELS),
        key=len,
    )


def _timer(
    samples: list[tuple[str, dict[str, str], str]],
) -> tuple[RouteMetric, str, list[tuple[dict[str, str], float, float]]] | None:
    """The first timer of :data:`ROUTE_METRICS` the scrape holds, by the first of
    its names that has series: names never mix, so a ``_count`` and a ``_sum``
    pair only under one name. A scrape whose timers name more than one service
    is refused, whichever timer each is under."""
    found = [
        (metric, base, series)
        for metric in ROUTE_METRICS
        for base in metric.names
        if (series := _series(base, samples))
    ]
    services = _services([row for _, _, series in found for row in series])
    if len(services) > 1:
        raise EvidenceFormatError(
            f"the Prometheus scrape holds {len(services)} services "
            f"({', '.join(sorted(services)[:5])}): their routes would add up into one",
            "scrape one service, or add one file per service with its own --workload",
        )
    return found[0] if found else None


def to_v1(data: bytes) -> dict[str, Any]:
    """The scrape's HTTP server timer as a v1 ``route_latency`` document."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise EvidenceFormatError("the Prometheus scrape is not UTF-8 text", _HINT) from None
    samples = _samples(text)
    found = _timer(samples)
    if found is None:
        names = ", ".join(m.names[0] for m in ROUTE_METRICS)
        raise EvidenceFormatError(
            f"the Prometheus scrape holds no HTTP server timer _count series ({names})", _HINT
        )
    metric, base, series = found
    routes, skipped = _fold(metric, series)
    rows = _bucket_rows(metric, base, samples)
    for key, entry in routes.items():
        buckets = rows.get(key)
        if not buckets:
            continue
        for field, q in (("p50_ms", 0.5), ("p95_ms", 0.95)):
            value = _quantile(buckets, entry["count"], q)
            if value is not None:
                entry[field] = value * metric.ms_per_unit
    document: dict[str, Any] = {
        "format": EVIDENCE_FORMAT,
        "kind": "route_latency",
        "tool": {"name": metric.tool},
        "routes": [routes[key] for key in sorted(routes)],
    }
    if skipped:
        document["skipped"] = skipped
    return document


__all__ = ["ROUTE_METRICS", "RouteMetric", "sniff", "to_v1"]
