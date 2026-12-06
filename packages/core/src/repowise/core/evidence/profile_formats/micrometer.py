"""Micrometer's HTTP server timer in Prometheus text: production route latency.

A Spring Boot service with Actuator and the Prometheus registry (Quarkus and
Micronaut name the timer the same way) times every request it serves under
``http_server_requests_seconds``, tagged with the route template the framework
matched (``uri="/owners/{ownerId}"``), never the URL requested. One scrape is
a file ``repowise evidence add`` reads::

    curl -s http://localhost:8080/actuator/prometheus > routes.prom

Each ``method`` and ``uri`` becomes a ``route_latency`` entry: ``count`` and
``total_ms`` add up the ``_count`` and ``_sum`` series of every ``status``,
``outcome`` and other tag, and ``errors`` counts the requests answered with a
5xx status. Every other metric in the scrape is not read.

What is not a route stays out (``skipped`` by reason): the tag values Spring
writes for a request no handler matched (``NOT_FOUND``, ``REDIRECTION``,
``UNKNOWN``, ``root``), and a ``**`` pattern, which is Spring's static
resource handler (``/**``, ``/webjars/**``) as often as a controller's.

Ceilings: the counters are cumulative since the service started, so the
window is unknown and a scrape covers everything the process served (scrape
right after the load, or from a fresh process). p50 and p95 are not read: a
histogram's buckets and a client-side percentile both need a choice of
interval the scrape does not make. ``_max`` is a decaying gauge and is not read.
"""

from __future__ import annotations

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


def sniff(head: bytes) -> bool:
    """A Prometheus text exposition: it opens with a ``# HELP`` or ``# TYPE`` line."""
    return head.lstrip(b"\xef\xbb\xbf").lstrip().startswith((b"# HELP ", b"# TYPE "))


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


def _samples(text: str) -> list[tuple[str, dict[str, str], float]]:
    """``(suffix, labels, value)`` of every ``_count`` and ``_sum`` sample of the timer."""
    out = []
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
            out.append((suffix, labels, value))
    return out


def _fold(
    samples: list[tuple[str, dict[str, str], float]],
) -> tuple[dict[tuple[str, str], dict[str, Any]], dict[str, int]]:
    """One entry per ``(method, uri)``, and the skipped ones counted once each by reason."""
    routes: dict[tuple[str, str], dict[str, Any]] = {}
    skipped: dict[tuple[str, str], str] = {}
    for suffix, labels, value in samples:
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
        if suffix == "_sum":
            entry["total_ms"] += value * 1000.0
        else:
            entry["count"] += int(value)
            entry["errors"] += int(value) if labels.get("status", "").startswith("5") else 0
    return routes, dict(Counter(skipped.values()))


def to_v1(data: bytes) -> dict[str, Any]:
    """The scrape's HTTP server timer as a v1 ``route_latency`` document."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise EvidenceFormatError("the Prometheus scrape is not UTF-8 text", _HINT) from None
    samples = _samples(text)
    if not samples:
        raise EvidenceFormatError(f"the Prometheus scrape holds no {_METRIC}_count series", _HINT)
    routes, skipped = _fold(samples)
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
