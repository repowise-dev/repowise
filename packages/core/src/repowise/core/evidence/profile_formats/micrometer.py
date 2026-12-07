"""Micrometer's HTTP server timer in Prometheus text: production route latency.

A Spring Boot service with Actuator and the Prometheus registry times every
request it serves under
``http_server_requests_seconds``, tagged with the route template the framework
matched (``uri="/owners/{ownerId}"``), never the URL requested. One scrape is
a file ``repowise evidence add`` reads::

    curl -s http://localhost:8080/actuator/prometheus > routes.prom

Each ``method`` and ``uri`` becomes a ``route_latency`` entry: ``count`` and
``total_ms`` add up the ``_count`` and ``_sum`` series of every ``status``,
``outcome`` and other tag, and ``errors`` counts the requests answered with a
5xx status. A series is read only with both its ``_count`` and ``_sum`` and
at least one request. Every other metric in the scrape is not read.

What is not a route stays out (``skipped`` by reason): the tag values Spring
writes for a request no handler matched (``NOT_FOUND``, ``REDIRECTION``,
``UNKNOWN``, ``root``), and a ``**`` pattern, which is Spring's static
resource handler (``/**``, ``/webjars/**``) as often as a controller's.

Ceilings: the counters are cumulative since the service started, so the
window is unknown and a scrape covers everything the process served (scrape
right after the load, or from a fresh process). With
``percentiles-histogram`` on, ``p50_ms`` and ``p95_ms`` are read from the
cumulative ``_bucket`` series (the same window as ``_count`` and ``_sum``),
interpolated as Prometheus' ``histogram_quantile``, and only when a route's
buckets are complete (``+Inf`` equal to the count) and non-decreasing.
Client-side percentile gauges (``quantile="0.95"``) cover a decaying window
that does not match the counts and are not read. ``_max`` is a decaying gauge
and is not read.
"""

from __future__ import annotations

import itertools
import math
import re
from collections import Counter
from typing import Any

from ..format_v1 import EVIDENCE_FORMAT, EvidenceFormatError

_METRIC = "http_server_requests_seconds"
_HINT = (
    "scrape a service with Micrometer's Prometheus registry: "
    "curl -s http://localhost:8080/actuator/prometheus > routes.prom"
)
#: ``name{labels} value [timestamp]``; label values are quoted with ``\\``, ``\"`` and ``\n`` escapes.
_SAMPLE_RE = re.compile(
    r"^(?P<name>[A-Za-z_:][\w:]*)(?:\{(?P<labels>(?:[^\"}]|\"(?:[^\"\\]|\\.)*\")*)\})?"
    r"\s+(?P<value>\S+)(?:\s+-?\d+)?\s*$"
)
_LABEL_RE = re.compile(r'\s*([A-Za-z_]\w*)\s*=\s*"((?:[^"\\]|\\.)*)"\s*,?')
_ESCAPES = {"\\\\": "\\", '\\"': '"', "\\n": "\n"}


#: The first line of a Prometheus text exposition: a metric's ``# HELP`` or ``# TYPE``.
_FIRST_LINE_RE = re.compile(
    rb"# (?:HELP [A-Za-z_:][\w:]*[ \r\n]"
    rb"|TYPE [A-Za-z_:][\w:]* (?:counter|gauge|summary|histogram|untyped)\r?\n)"
)


def sniff(head: bytes) -> bool:
    """A Prometheus text exposition: it opens with a metric's ``# HELP`` or ``# TYPE`` line."""
    return _FIRST_LINE_RE.match(head.lstrip(b"\xef\xbb\xbf").lstrip()) is not None


def _labels(raw: str | None) -> dict[str, str] | None:
    out: dict[str, str] = {}
    pos = 0
    text = raw or ""
    while pos < len(text):
        match = _LABEL_RE.match(text, pos)
        if match is None:
            return None
        out[match.group(1)] = re.sub(r"\\[\\\"n]", lambda m: _ESCAPES[m.group(0)], match.group(2))
        pos = match.end()
    return out


def _value(text: str) -> float | None:
    try:
        number = float(text)
    except ValueError:
        return None
    return number if math.isfinite(number) and number >= 0 else None


def _not_a_route(uri: str) -> str | None:
    """Why the ``uri`` tag names no route the code declares, or None."""
    if not uri.startswith("/"):
        return "unmatched_request"
    if "**" in uri:
        return "static_resource_pattern"
    return None


def _series(text: str) -> list[tuple[dict[str, str], float, float]]:
    """``(labels, count, seconds)`` of every timer series with both its ``_count``
    and ``_sum`` and at least one request: a series missing either (a cut or
    filtered scrape) would read as requests taking no time, or time with none."""
    halves: dict[frozenset[tuple[str, str]], dict[str, float]] = {}
    for line in text.splitlines():
        if not line.startswith(_METRIC):
            continue
        match = _SAMPLE_RE.match(line)
        if match is None:
            continue
        suffix = match.group("name")[len(_METRIC) :]
        labels = _labels(match.group("labels"))
        value = _value(match.group("value"))
        if suffix in ("_count", "_sum") and labels is not None and value is not None:
            halves.setdefault(frozenset(labels.items()), {})[suffix] = value
    return [
        (dict(key), got["_count"], got["_sum"])
        for key, got in halves.items()
        if got.keys() == {"_count", "_sum"} and got["_count"] >= 1
    ]


def _fold(
    series: list[tuple[dict[str, str], float, float]],
) -> tuple[dict[tuple[str, str], dict[str, Any]], dict[str, int]]:
    """One entry per ``(method, uri)``, and the skipped ones counted once each by reason."""
    routes: dict[tuple[str, str], dict[str, Any]] = {}
    skipped: dict[tuple[str, str], str] = {}
    for labels, count, seconds in series:
        method, uri = labels.get("method"), labels.get("uri")
        if not method or uri is None:
            continue
        why = _not_a_route(uri)
        if why is not None:
            skipped[(method, uri)] = why
            continue
        entry = routes.setdefault(
            (method, uri),
            {"method": method, "route": uri, "count": 0, "total_ms": 0.0, "errors": 0},
        )
        entry["count"] += int(count)
        entry["total_ms"] += seconds * 1000.0
        entry["errors"] += int(count) if labels.get("status", "").startswith("5") else 0
    return routes, dict(Counter(skipped.values()))


def _bucket_sample(match: re.Match[str]) -> tuple[tuple[str, str], float, float] | None:
    """``((method, uri), le, count)`` of one ``_bucket`` sample, or None when
    the sample names no bound or no route: a client-side percentile gauge (a
    ``quantile`` label) covers a decaying window that does not match the
    counts and is left out."""
    labels = _labels(match.group("labels"))
    value = _value(match.group("value"))
    if labels is None or value is None or "quantile" in labels:
        return None
    method, uri, le = labels.get("method"), labels.get("uri"), labels.get("le")
    if not method or uri is None or le is None:
        return None
    try:
        bound = float(le)
    except ValueError:
        return None
    if not (math.isfinite(bound) and bound >= 0) and bound != math.inf:
        return None
    return (method, uri), bound, value


def _bucket_rows(text: str) -> dict[tuple[str, str], dict[float, float]]:
    """``le``-bounded cumulative counts per ``(method, uri)``, summed over the
    series that fold into one entry exactly as ``_fold`` sums counts."""
    rows: dict[tuple[str, str], dict[float, float]] = {}
    for line in text.splitlines():
        if not line.startswith(_METRIC):
            continue
        match = _SAMPLE_RE.match(line)
        if match is None or match.group("name") != f"{_METRIC}_bucket":
            continue
        sample = _bucket_sample(match)
        if sample is None:
            continue
        (method, uri), bound, value = sample
        row = rows.setdefault((method, uri), {})
        row[bound] = row.get(bound, 0.0) + value
    return rows


def _quantile(buckets: dict[float, float], count: int, q: float) -> float | None:
    """``q``'s latency in seconds, interpolated linearly inside the bucket that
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


def to_v1(data: bytes) -> dict[str, Any]:
    """The scrape's HTTP server timer as a v1 ``route_latency`` document."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise EvidenceFormatError("the Prometheus scrape is not UTF-8 text", _HINT) from None
    series = _series(text)
    if not series:
        raise EvidenceFormatError(f"the Prometheus scrape holds no {_METRIC}_count series", _HINT)
    routes, skipped = _fold(series)
    rows = _bucket_rows(text)
    for key, entry in routes.items():
        buckets = rows.get(key)
        if not buckets:
            continue
        for field, q in (("p50_ms", 0.5), ("p95_ms", 0.95)):
            seconds = _quantile(buckets, entry["count"], q)
            if seconds is not None:
                entry[field] = seconds * 1000.0
    document: dict[str, Any] = {
        "format": EVIDENCE_FORMAT,
        "kind": "route_latency",
        "tool": {"name": "micrometer"},
        "routes": [routes[key] for key in sorted(routes)],
    }
    if skipped:
        document["skipped"] = skipped
    return document


__all__ = ["sniff", "to_v1"]
