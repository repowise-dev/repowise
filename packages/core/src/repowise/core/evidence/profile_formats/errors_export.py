"""Any error tracker's grouped errors, in one provider-neutral export (``errors-export``).

The contract a plugin for an error tracker other than Sentry or OpenTelemetry
writes (Datadog Error Tracking, Rollbar, New Relic, Honeybadger, Bugsnag,
Application Insights, Google Cloud Error Reporting, ...): it fetches the
tracker's grouped errors and maps fields, nothing more. Paths stay as the
runtime wrote them, stack text stays text; reading and joining are core's.

One document is one tracker scope, environment and window, marked by a leading
``"repowise_errors_export": 1``::

    {"repowise_errors_export": 1, "provider": "rollbar", "instance": "api.rollbar.com",
     "scope": "acme-api", "environment": "production",
     "window": {"start": "2026-12-05T00:00:00Z", "end": "2026-12-06T00:00:00Z"},
     "issues": [{"id": "4211", "type": "KeyError", "count": 812, "users": 97, ...,
                 "sample": {"release": "<sha>", "method": "GET", "route": "/users/{id}",
                            "frames_order": "caller_first", "frames": [...]}}]}

A sample's stack is either structured ``frames`` in Sentry's frame shape
(``filename``, ``abs_path``, ``module``, ``function``, ``lineno``, ``colno``,
``in_app``, optional ``chain``) with ``frames_order`` saying which end is the
leaf, or the runtime's printed ``stacktrace`` with its ``platform``, parsed by
:func:`repowise.core.stack_trace.parse_frames` as an OpenTelemetry trace is.
The full field list is in docs/architecture/runtime-evidence.md.

Never read: messages, user ids or emails, request data, URLs, tags, locals.
Unknown fields are ignored, so a newer plugin's extra field never breaks an
older repowise; a missing or malformed required field refuses the file with
what to fix.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from datetime import datetime
from typing import Any, NoReturn

from repowise.core.stack_trace import parse_frames

from ..error_groups import provider_group_key
from ..format_v1 import _EVENT_ID_RE, _MAX_INT, _TYPE_RE, EvidenceFormatError
from .error_run import (
    MAX_EVENTS,
    ErrorGroup,
    ErrorRun,
    ErrorSample,
    RawFrame,
    SeenScope,
    chained,
    decoded,
)
from .model import wall_time
from .sentry import _frame as _sentry_frame

FORMAT = "errors-export"
#: The marker, written as the document's first key: a nested one (a Sentry
#: event's ``extra``) never claims a file.
_MARK = re.compile(rb'\{\s*"repowise_errors_export"\s*:')
_EXPORT_VERSION = 1
_HINT = "write the file as docs/architecture/runtime-evidence.md describes the errors-export format"
#: The tracker's name: the workload's and group key's first part, and the run's tool.
_PROVIDER_RE = re.compile(r"[a-z][a-z0-9_-]{0,63}")
#: A host (a port allowed) or an account id: one path segment. No ``@``: a
#: group key holding one is refused by the store, as an email could pass for it.
_INSTANCE_RE = re.compile(r"[A-Za-z0-9._~-]{1,128}(?::[0-9]{1,5})?")
#: A project, service or app, one or two segments (``acme/api``): no space, no colon.
_SCOPE_RE = re.compile(r"[A-Za-z0-9._~-]{1,100}(?:/[A-Za-z0-9._~-]{1,100})?")
#: A group id: one token. With the parts above, a group key stays under the store's 512.
_ID_RE = re.compile(r"[A-Za-z0-9._:~-]{1,128}")
#: A route as a tracker names it, after an optional method: path characters and
#: parameter brackets only, so a query, fragment, space or email is never kept.
_ROUTE_RE = re.compile(r"(?:[A-Z]{3,7} )?/[A-Za-z0-9._~/{}:<>*\[\]-]*")
#: Names the built-in readers' keys start with: an export under one would share
#: a Sentry export's group keys and workload history.
_RESERVED_PROVIDERS = frozenset({"sentry", "otel", "opentelemetry", "fp", "event"})
#: Exceptions kept per chain: a cause nested deeper is a bad file, not a stack.
_MAX_CHAIN = 64
_ORDERS = ("leaf_first", "caller_first")
_SCOPES = ("window", "lifetime")


def sniff(head: bytes) -> bool:
    """The marker is the first key, as the format requires."""
    head = head.lstrip(b"\xef\xbb\xbf").lstrip()
    return _MARK.match(head) is not None


def read(data: bytes) -> ErrorRun:
    """The export: one group per issue, scoped by provider, instance and scope."""
    try:
        doc = json.loads(decoded(data, _HINT))
    except (ValueError, RecursionError):
        doc = None
    if not isinstance(doc, Mapping):
        _refuse("the file is not a repowise errors export")
    version = doc.get("repowise_errors_export")
    if type(version) is not int or version != _EXPORT_VERSION:
        raise EvidenceFormatError(
            f"repowise errors export version {version!r} is not one this repowise reads",
            "upgrade repowise, or write version 1",
        )
    provider = _token(doc, "provider", _PROVIDER_RE, "a lowercase name such as rollbar")
    if provider in _RESERVED_PROVIDERS:
        _refuse(
            f"the export's provider {provider!r} is a built-in reader's: write that format instead"
        )
    instance = _token(doc, "instance", _INSTANCE_RE, "the tracker's host or account").lower()
    scope = _token(doc, "scope", _SCOPE_RE, "the project, service or app, with no space or colon")
    environment = _optional_str(doc, "environment")
    window = _window(doc.get("window"))
    issues = doc.get("issues")
    if not isinstance(issues, list):
        _refuse("the export has no issues list (write [] for a window with no errors)")
    workload = f"{provider}:{instance}/{scope}"
    groups: list[ErrorGroup] = []
    seen: set[str] = set()
    for i, issue in enumerate(issues[:MAX_EVENTS]):
        where = f"issues[{i}]"
        if not isinstance(issue, Mapping):
            _refuse(f"{where} is not an object")
        group = _issue(issue, where, (provider, instance, scope), workload, environment)
        if group.provider_id in seen:
            _refuse(f"{where} repeats the issue id of an earlier issue")
        seen.add(group.provider_id or "")
        groups.append(group)
    return ErrorRun(
        FORMAT,
        tuple(groups),
        window,
        {},
        max(0, len(issues) - MAX_EVENTS),
        tool=provider,
        workload=workload,
        environment=environment,
    )


def _issue(
    issue: Mapping[str, Any],
    where: str,
    scoped: tuple[str, str, str],
    workload: str,
    environment: str | None,
) -> ErrorGroup:
    raw_id = _issue_id(issue.get("id"), where)
    exc_type = _optional_str(issue, "type")
    if exc_type is None or not _TYPE_RE.fullmatch(exc_type):
        _refuse(f"{where} has no type: the error class, one token with no space or @")
    count = issue.get("count")
    if not _is_count(count):
        _refuse(f"{where} has no count: the group's events in the window, a whole number")
    first_seen, last_seen, seen_scope = _seen(issue, where)
    raw_sample = issue.get("sample")
    if raw_sample is not None and not isinstance(raw_sample, Mapping):
        _refuse(f"{where}.sample is not an object")
    sample = _sample(raw_sample, f"{where}.sample") if raw_sample else ErrorSample(None, None)
    handled = issue.get("handled")
    users = issue.get("users")
    provider, instance, scope = scoped
    return ErrorGroup(
        provider_id=provider_group_key(provider, instance, scope, raw_id),
        workload=workload,
        environment=environment,
        type=exc_type,
        handled=handled if isinstance(handled, bool) else None,
        level=_optional_str(issue, "level"),
        status=_optional_str(issue, "status"),
        count=count,
        users=users if _is_count(users) else None,
        first_seen=first_seen,
        last_seen=last_seen,
        seen_scope=seen_scope,
        sample=sample,
    )


def _issue_id(raw: Any, where: str) -> str:
    if isinstance(raw, int) and not isinstance(raw, bool):
        raw = str(raw)
    if not isinstance(raw, str) or not _ID_RE.fullmatch(raw):
        _refuse(f"{where} has no id: one token of letters, digits and ._:~-")
    return raw


def _seen(
    issue: Mapping[str, Any], where: str
) -> tuple[datetime | None, datetime | None, SeenScope]:
    """``first_seen``, ``last_seen`` and what they cover, which must be said when either is."""
    first_seen = _time(issue, "first_seen", where)
    last_seen = _time(issue, "last_seen", where)
    scope = issue.get("seen_scope")
    if (first_seen or last_seen) and scope not in _SCOPES:
        _refuse(f"{where} has first_seen or last_seen with no seen_scope (window or lifetime)")
    return first_seen, last_seen, "lifetime" if scope == "lifetime" else "window"


def _sample(raw: Mapping[str, Any], where: str) -> ErrorSample:
    platform = _optional_str(raw, "platform") or ""
    frames = raw.get("frames")
    text = raw.get("stacktrace")
    if frames is not None and text is not None:
        _refuse(f"{where} has both frames and stacktrace: write one")
    if text is not None:
        if not isinstance(text, str) or not platform:
            _refuse(f"{where}.stacktrace needs to be the printed trace text, with its platform")
        chains = _text_chains(text, platform)
    elif frames is not None:
        chains = _frame_chains(frames, raw.get("frames_order"), platform, where)
    else:
        chains = []
    out, dropped = chained(chains)
    event = raw.get("event")
    method = _optional_str(raw, "method")
    route = _optional_str(raw, "route")
    return ErrorSample(
        event=event if isinstance(event, str) and _EVENT_ID_RE.fullmatch(event) else None,
        at=wall_time(raw.get("at")),
        frames=out,
        release=_optional_str(raw, "release"),
        revision=_optional_str(raw, "commit"),
        # A tracker's route may be a declared template or a transaction name:
        # the converter keeps it only when it proves to be a stored route.
        transaction=route if route and _ROUTE_RE.fullmatch(route) else None,
        method=method.upper() if method and method.isalpha() else None,
        frames_dropped=dropped,
    )


def _frame_chains(frames: Any, order: Any, platform: str, where: str) -> list[list[RawFrame]]:
    """Sentry-shaped frames as leaf-first lists per chain, the reported exception first."""
    if not isinstance(frames, list) or not all(isinstance(f, Mapping) for f in frames):
        _refuse(f"{where}.frames is not a list of frame objects")
    if (frames or order is not None) and order not in _ORDERS:
        _refuse(f"{where} has frames with no frames_order (leaf_first or caller_first)")
    by_chain: dict[int, list[RawFrame]] = {}
    for f in frames:
        chain = f.get("chain", 0)
        if not _is_count(chain) or chain >= _MAX_CHAIN:
            _refuse(f"{where}.frames has a chain that is not a whole number below {_MAX_CHAIN}")
        by_chain.setdefault(chain, []).append(
            _sentry_frame(f, _optional_str(f, "platform") or platform)
        )
    if order == "caller_first":
        for chain_frames in by_chain.values():
            chain_frames.reverse()
    return [by_chain.get(c, []) for c in range(max(by_chain, default=-1) + 1)]


def _text_chains(text: str, platform: str) -> list[list[RawFrame]]:
    """The printed trace's frames per chain, leaf first, as ``otlp-json`` reads one."""
    by_chain: dict[int, list[RawFrame]] = {}
    for f in parse_frames(text):
        by_chain.setdefault(f.chain, []).append(
            RawFrame(
                function=f.function or "",
                path=f.path,
                line=f.line,
                column=f.column,
                platform=platform,
            )
        )
    return [by_chain.get(c, []) for c in range(max(by_chain, default=-1) + 1)]


def _window(raw: Any) -> tuple[datetime, datetime]:
    start = wall_time(raw.get("start")) if isinstance(raw, Mapping) else None
    end = wall_time(raw.get("end")) if isinstance(raw, Mapping) else None
    if start is None or end is None or end < start:
        _refuse("the export has no window start and end with their UTC offsets")
    return start, end


def _time(raw: Mapping[str, Any], key: str, where: str) -> datetime | None:
    value = raw.get(key)
    if value is None:
        return None
    at = wall_time(value)
    if at is None:
        _refuse(f"{where}.{key} is not an ISO 8601 time with its UTC offset")
    return at


def _token(doc: Mapping[str, Any], key: str, pattern: re.Pattern[str], what: str) -> str:
    value = doc.get(key)
    if not isinstance(value, str) or not pattern.fullmatch(value.strip()):
        _refuse(f"the export's {key} is missing or not one token: {what}")
    return value.strip()


def _optional_str(raw: Mapping[str, Any], key: str) -> str | None:
    value = raw.get(key)
    return value.strip() or None if isinstance(value, str) else None


def _is_count(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= _MAX_INT


def _refuse(reason: str) -> NoReturn:
    raise EvidenceFormatError(reason, _HINT)


__all__ = ["FORMAT", "read", "sniff"]
