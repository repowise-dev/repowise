"""OpenTelemetry errors from OTLP/JSON traces and logs (``otlp-json``).

What the collector's ``file`` exporter writes: one ``ExportTraceServiceRequest``
(``resourceSpans``) or ``ExportLogsServiceRequest`` (``resourceLogs``) per line,
or one such object. Grafana Tempo's trace-by-id responses read the same: the
v1 ``/api/traces/<id>`` body names its ``resourceSpans`` ``batches``, and the v2
``/api/v2/traces/<id>`` body wraps the trace as ``{"trace": {...}, "status": ...}``
(its ``resourceSpans``, or ``batches`` as some versions write it). Several
traces are one response body per line (JSON Lines); a v2 body with no trace
(not found) adds nothing. An error is a span event named ``exception`` or a log
record with ``exception.type`` or ``exception.stacktrace``; each becomes one
raw group (exact duplicates merged), and the converter groups them by
fingerprint, since OpenTelemetry names no group.

Read: ``exception.type``, ``exception.stacktrace`` (frames through
:func:`repowise.core.stack_trace.parse_frames`), the resource's
``service.name`` (the workload, ``otel:<name>``), ``service.version`` (the
release), ``vcs.ref.head.revision``, ``deployment.environment.name`` and
``telemetry.sdk.language``; the route only from ``http.route`` with its method
(``http.request.method``, or ``http.method`` as semantic conventions before 1.21
named it) on the span, or on the nearest span above it in the same trace and
service. Never read: ``exception.message``, URLs, targets, query strings, user
or client attributes, log bodies.

The window is the first..last time of every span and record in the file, so a
file with no error still says when it found none.
"""

from __future__ import annotations

import base64
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from repowise.core.stack_trace import parse_frames

from ..format_v1 import EvidenceFormatError
from .error_run import (
    MAX_EVENTS,
    ErrorGroup,
    ErrorRun,
    ErrorSample,
    RawFrame,
    chained,
    json_records,
    merge_duplicates,
)
from .model import epoch_time

_HEAD = re.compile(rb'\{\s*(?:"trace"\s*:\s*\{\s*)?"(?:resourceSpans|resourceLogs|batches)"\s*:')
_HINT = (
    "export OTLP/JSON with the OpenTelemetry Collector's file exporter (traces or logs), "
    "or save Tempo trace-by-id responses (/api/traces/<id>), one per line"
)
#: ``telemetry.sdk.language`` -> the platform name error frames carry.
_PLATFORMS = {"nodejs": "node", "webjs": "javascript", "dotnet": "csharp"}
_SPAN_KIND_SERVER = (2, "SPAN_KIND_SERVER")
_STATUS_ERROR = (2, "STATUS_CODE_ERROR")


def sniff(head: bytes) -> bool:
    return _HEAD.match(head.lstrip(b"\xef\xbb\xbf").lstrip()) is not None


@dataclass
class _Read:
    groups: list[ErrorGroup]
    skipped: dict[str, int]
    times: list[datetime]
    dropped: int = 0
    #: Each error once: a collector retry or a rotated file can export it twice.
    keys: set[tuple[Any, ...]] = field(default_factory=set)
    #: Every span read, by service, trace and span id: an error's route may sit
    #: on a span another request object or line of the file holds.
    spans: dict[tuple[str | None, str, str], Mapping[str, Any]] = field(default_factory=dict)

    def add(self, group: ErrorGroup | None, key: tuple[Any, ...]) -> None:
        if group is None:
            self.skipped["no_exception"] = self.skipped.get("no_exception", 0) + 1
        elif key in self.keys:
            self.skipped["duplicate_event"] = self.skipped.get("duplicate_event", 0) + 1
        elif len(self.groups) >= MAX_EVENTS:
            self.dropped += 1
        else:
            self.keys.add(key)
            self.groups.append(group)

    def seen(self, *stamps: Any) -> None:
        self.times.extend(t for s in stamps if (t := _time(s)) is not None)


def read(data: bytes) -> ErrorRun:
    state = _Read([], {}, [])
    found = False
    traced: list[tuple[_Resource, Mapping[str, Any]]] = []
    for record in json_records(data, _HINT, state.skipped):
        if record.get("status") == "PARTIAL":
            # Tempo returned part of the trace: an error in the rest is not in the file.
            state.skipped["partial_trace"] = state.skipped.get("partial_trace", 0) + 1
        request = _request(record)
        # An empty list is an export of nothing (an empty window); odd elements
        # alone are not, and are refused, never read as "no errors".
        found = found or any(request.get(k) == [] for k in ("resourceSpans", "resourceLogs"))
        for resource in _mappings(request.get("resourceSpans")):
            found = True
            traced.extend(_index_spans(resource, state))
        for resource in _mappings(request.get("resourceLogs")):
            found = True
            _read_logs(resource, state)
    for resource, span in traced:
        _read_span(resource, span, state)
    if not found:
        raise EvidenceFormatError(
            "the file holds no OTLP resourceSpans or resourceLogs (or Tempo trace batches)", _HINT
        )
    window = (min(state.times), max(state.times)) if state.times else None
    return ErrorRun(
        "otlp-json", merge_duplicates(state.groups), window, state.skipped, state.dropped
    )


def _request(record: Mapping[str, Any]) -> Mapping[str, Any]:
    """*record* as an OTLP export request: Tempo's v2 ``trace`` wrapper taken off,
    and its legacy ``batches`` read as ``resourceSpans``."""
    trace = record.get("trace")
    if isinstance(trace, Mapping) and not {"resourceSpans", "resourceLogs"} & record.keys():
        record = trace
    if "resourceSpans" not in record and isinstance(record.get("batches"), list):
        return {"resourceSpans": record["batches"]}
    return record


@dataclass(frozen=True)
class _Resource:
    workload: str | None
    environment: str | None
    release: str | None
    revision: str | None
    platform: str


def _resource(raw: Any) -> _Resource:
    attrs = _attributes(raw.get("resource") if isinstance(raw, Mapping) else None)
    name = _str(attrs.get("service.name"))
    language = _str(attrs.get("telemetry.sdk.language"))
    return _Resource(
        workload=f"otel:{name}" if name else None,
        environment=_str(attrs.get("deployment.environment.name"))
        or _str(attrs.get("deployment.environment"))
        or None,
        release=_str(attrs.get("service.version")) or None,
        revision=_str(attrs.get("vcs.ref.head.revision")) or None,
        platform=_PLATFORMS.get(language, language),
    )


def _index_spans(raw: Mapping[str, Any], state: _Read) -> list[tuple[_Resource, Mapping[str, Any]]]:
    """*raw*'s spans with their resource, each indexed for the route walk."""
    resource = _resource(raw)
    out = []
    for scope in _scopes(raw, "Spans"):
        for span in _list(scope.get("spans")):
            if isinstance(span, Mapping):
                key = (resource.workload, _id(span.get("traceId")), _id(span.get("spanId")))
                state.spans.setdefault(key, span)
                out.append((resource, span))
    return out


def _read_span(resource: _Resource, span: Mapping[str, Any], state: _Read) -> None:
    state.seen(span.get("startTimeUnixNano"), span.get("endTimeUnixNano"))
    events = [
        e
        for e in _list(span.get("events"))
        if isinstance(e, Mapping) and e.get("name") == "exception"
    ]
    if not events:
        return
    route, method = _span_route(resource.workload, span, state.spans)
    level = "error" if _status_code(span) in _STATUS_ERROR else None
    ids = (_id(span.get("traceId")), _id(span.get("spanId")))
    for i, event in enumerate(events):
        at = _time(event.get("timeUnixNano"))
        group = _group(_attributes(event), resource, at, level, route, method)
        state.add(group, ("span", resource.workload, *ids, event.get("timeUnixNano"), i))


def _read_logs(raw: Mapping[str, Any], state: _Read) -> None:
    resource = _resource(raw)
    for scope in _scopes(raw, "Logs"):
        for record in _list(scope.get("logRecords")):
            if not isinstance(record, Mapping):
                continue
            state.seen(record.get("timeUnixNano"), record.get("observedTimeUnixNano"))
            attrs = _attributes(record)
            if "exception.type" not in attrs and "exception.stacktrace" not in attrs:
                continue  # a log line, not an error
            at = _time(record.get("timeUnixNano")) or _time(record.get("observedTimeUnixNano"))
            route = _str(attrs.get("http.route")) or None
            method = _method(attrs) if route else None
            key = (
                "log",
                resource.workload,
                _id(record.get("traceId")),
                _id(record.get("spanId")),
                record.get("timeUnixNano"),
                record.get("observedTimeUnixNano"),
                attrs.get("exception.type"),
                attrs.get("exception.stacktrace"),
            )
            state.add(_group(attrs, resource, at, _log_level(record), route, method), key)


def _group(
    attrs: Mapping[str, Any],
    resource: _Resource,
    at: datetime | None,
    level: str | None,
    route: str | None,
    method: str | None,
) -> ErrorGroup | None:
    kind = _str(attrs.get("exception.type")) or None
    trace = _str(attrs.get("exception.stacktrace"))
    if kind is None and not trace:
        return None
    by_chain: dict[int, list[RawFrame]] = {}
    for f in parse_frames(trace):
        by_chain.setdefault(f.chain, []).append(
            RawFrame(
                function=f.function or "",
                path=f.path,
                line=f.line,
                column=f.column,
                platform=resource.platform,
            )
        )
    # Gaps kept: a reported exception that printed no frame stays chain 0, empty.
    frames, dropped = chained(by_chain.get(c, []) for c in range(max(by_chain, default=-1) + 1))
    sample = ErrorSample(
        event=None,
        at=at,
        frames=frames,
        release=resource.release,
        revision=resource.revision,
        route=route if route and method else None,
        method=method if route and method else None,
        frames_dropped=dropped,
    )
    return ErrorGroup(
        provider_id=None,
        workload=resource.workload,
        environment=resource.environment,
        type=kind,
        handled=None,
        level=level,
        status=None,
        count=1,
        users=None,
        first_seen=at,
        last_seen=at,
        seen_scope="events",
        sample=sample,
    )


def _span_route(
    workload: str | None,
    span: Mapping[str, Any],
    spans: Mapping[tuple[str | None, str, str], Mapping[str, Any]],
) -> tuple[str | None, str | None]:
    """``http.route`` and its method from *span*, else from the nearest span above it
    in the same trace that has one (the server span an inner span's error ran under)."""
    seen: set[tuple[str | None, str, str]] = set()
    current: Mapping[str, Any] | None = span
    while current is not None:
        attrs = _attributes(current)
        route = _str(attrs.get("http.route"))
        if route:
            return route, _method(attrs)
        if current.get("kind") in _SPAN_KIND_SERVER:
            # The request's own span names no route: none above it is this request's.
            return None, None
        key = (workload, _id(current.get("traceId")), _id(current.get("parentSpanId")))
        if not key[2] or key in seen:
            return None, None
        seen.add(key)
        current = spans.get(key)
    return None, None


def _method(attrs: Mapping[str, Any]) -> str | None:
    method = _str(attrs.get("http.request.method")) or _str(attrs.get("http.method"))
    return method.upper() if method.isalpha() else None


def _status_code(span: Mapping[str, Any]) -> Any:
    status = span.get("status")
    return status.get("code") if isinstance(status, Mapping) else None


def _log_level(record: Mapping[str, Any]) -> str | None:
    number = record.get("severityNumber")
    if isinstance(number, str):
        number = {
            "SEVERITY_NUMBER_ERROR": 17,
            "SEVERITY_NUMBER_FATAL": 21,
            "SEVERITY_NUMBER_WARN": 13,
        }.get(number)
    if isinstance(number, int) and not isinstance(number, bool) and number >= 13:
        return "fatal" if number >= 21 else "error" if number >= 17 else "warning"
    text = _str(record.get("severityText")).lower()
    return {
        "error": "error",
        "fatal": "fatal",
        "critical": "fatal",
        "warn": "warning",
        "warning": "warning",
    }.get(text)


def _scopes(raw: Mapping[str, Any], what: str) -> Iterator[Mapping[str, Any]]:
    # ``instrumentationLibrary*`` is the name before OTLP 0.15.
    for key in (f"scope{what}", f"instrumentationLibrary{what}"):
        yield from (s for s in _list(raw.get(key)) if isinstance(s, Mapping))


def _attributes(raw: Any) -> dict[str, Any]:
    """An OTLP ``attributes`` list as plain values (strings, ints, bools)."""
    out: dict[str, Any] = {}
    items = raw.get("attributes") if isinstance(raw, Mapping) else None
    for item in _list(items):
        if isinstance(item, Mapping) and isinstance(item.get("key"), str):
            out[item["key"]] = _value(item.get("value"))
    return out


def _value(raw: Any) -> Any:
    if not isinstance(raw, Mapping):
        return None
    for key in ("stringValue", "boolValue", "intValue", "doubleValue"):
        if key in raw:
            return raw[key]
    return None


def _time(raw: Any) -> datetime | None:
    if isinstance(raw, str) and raw.isdigit():
        raw = int(raw)
    if isinstance(raw, int) and not isinstance(raw, bool) and raw > 0:
        return epoch_time(raw)
    return None


def _str(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _mappings(value: Any) -> list[Mapping[str, Any]]:
    return [v for v in _list(value) if isinstance(v, Mapping)]


_HEX_ID = re.compile(r"[0-9a-fA-F]{16}(?:[0-9a-fA-F]{16})?")


def _id(value: Any) -> str:
    """A trace or span id as lowercase hex: the Collector writes hex, Tempo
    base64, and the same span read from both is one span."""
    text = _str(value)
    if _HEX_ID.fullmatch(text):
        return text.lower()
    if len(text) in (12, 24):
        try:
            raw = base64.b64decode(text, validate=True)
        except ValueError:
            return text
        if len(raw) in (8, 16):
            return raw.hex()
    return text


__all__ = ["read", "sniff"]
