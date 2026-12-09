"""Sentry error events and the ``repowise-sentry`` export, read as raw error groups.

Two formats share one event reader:

- ``sentry-event``: one event's JSON, an array of them, or JSON Lines. Either
  shape Sentry serves: the stored event (the event page's JSON link:
  ``event_id``, ``exception.values``, ``lineno``/``abs_path``) or the REST
  API's (``GET .../issues/{id}/events/latest/``: ``eventID``, ``entries`` with
  an ``exception`` entry, ``lineNo``/``absPath``/``inApp``). An event names
  no organisation or instance, so its group is left to the converter's
  fingerprint and its workload to the caller.
- ``sentry-issues``: what the ``repowise-sentry`` plugin writes (contract C2 in
  the design): issues with their window counts and one sample event each,
  marked by a leading ``"repowise_sentry_export": 1``.

Only what the converter reads is kept (:mod:`.error_run`): the exception
type, ``mechanism.handled``, the level, raw frames, the release, the
transaction and the request method. The message, URL, query, user, tags
other than release/environment/transaction, contexts, locals and
breadcrumbs are never read.

Sentry lists chained exceptions oldest first and each stack's frames caller
first; both are reversed here, so chain 0 is the exception reported and its
frames run leaf first. An exception group (``mechanism.is_exception_group`` or
a ``parent_id``) is a tree, not a chain: only the exception reported is kept.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime
from typing import Any

from ..error_groups import provider_group_key
from ..format_v1 import EvidenceFormatError
from .error_run import (
    MAX_EVENTS,
    NATIVE_PLATFORMS,
    ErrorGroup,
    ErrorRun,
    ErrorSample,
    RawFrame,
    chained,
    decoded,
    events_window,
    json_records,
    merge_duplicates,
)
from .model import epoch_time, wall_time

_EXPORT_MARK = re.compile(rb'"repowise_sentry_export"\s*:')
_EVENT_ID = re.compile(rb'"(?:event_id|eventID)"\s*:\s*"[0-9a-fA-F-]{32,36}"')
# What every event names early (its SDK, platform) or its exception itself: a
# stored event writes breadcrumbs before ``exception``, past the sniffed bytes.
_EVENT_FIELD = re.compile(rb'"(?:exception|entries|platform|sdk)"\s*:')
# Sentry's exception interface itself: an SDK's own payload writes it before
# ``event_id``, and its frames can run past the sniffed bytes.
_EXCEPTION_VALUES = re.compile(
    rb'"exception"\s*:\s*(?:\{\s*"values"\s*:\s*)?\[\s*\{\s*"(?:type|value|module|mechanism|stacktrace)"'
)
_EXPORT_VERSION = 1
#: Event platforms whose ``raw_stacktrace`` holds minified positions.
_JS_PLATFORMS = frozenset({"javascript", "node"})
#: A crash's type as Sentry writes it: a POSIX signal, a Mach exception or a
#: Windows exception code, then `` / `` and its details.
_CRASH_TYPE = re.compile(r"\s*((?:SIG[A-Z0-9]+|EXC_[A-Z_]+|EXCEPTION_[A-Z_]+))\s+/\s")
_HINT_EVENT = (
    "pass one Sentry event's JSON (the event page's JSON link, or "
    "GET /api/0/organizations/{org}/issues/{id}/events/latest/), an array of them, or JSON Lines"
)
_HINT_EXPORT = (
    "write the file with the repowise-sentry plugin (repowise sources sync --source sentry)"
)


def sniff_event(head: bytes) -> bool:
    """A Sentry event: an event id and a field every event has, or the
    exception interface, in the first bytes. An event with no exception is
    refused when read, not here."""
    head = head.lstrip(b"\xef\xbb\xbf").lstrip()
    if head[:1] not in (b"{", b"["):
        return False
    named = bool(_EVENT_ID.search(head)) and bool(_EVENT_FIELD.search(head))
    return named or bool(_EXCEPTION_VALUES.search(head))


def sniff_export(head: bytes) -> bool:
    """The plugin writes its marker first; a re-serialised file may move it."""
    head = head.lstrip(b"\xef\xbb\xbf").lstrip()
    return head[:1] == b"{" and _EXPORT_MARK.search(head) is not None


# --- sentry-event -----------------------------------------------------------


def read_events(data: bytes) -> ErrorRun:
    """One event, an array of events or JSON Lines, one raw group per distinct event."""
    groups: list[ErrorGroup] = []
    skipped: dict[str, int] = {}
    dropped = 0
    seen: set[str] = set()
    for raw in json_records(data, _HINT_EVENT, skipped):
        if len(groups) >= MAX_EVENTS:
            dropped += 1
            continue
        group = _event_group(raw)
        if group is None:
            skipped["no_exception"] = skipped.get("no_exception", 0) + 1
        elif group.sample.event is not None and group.sample.event in seen:
            skipped["duplicate_event"] = skipped.get("duplicate_event", 0) + 1  # one event twice
        else:
            seen.add(group.sample.event or "")
            groups.append(group)
    if not groups:
        # Not an empty run: the file says nothing about the errors it does not hold.
        raise EvidenceFormatError("the file holds no Sentry event with an exception", _HINT_EVENT)
    merged = merge_duplicates(groups)
    return ErrorRun("sentry-event", merged, events_window(merged), skipped, dropped)


def _event_group(event: Mapping[str, Any]) -> ErrorGroup | None:
    sample = event_sample(event)
    if sample is None:
        return None
    at = sample.at
    reported = _reported(event)
    return ErrorGroup(
        provider_id=None,
        workload=None,
        environment=_str(event.get("environment")) or _tag(event, "environment"),
        type=_exception_type(_str(reported.get("type"))),
        handled=_handled(reported),
        level=_str(event.get("level")) or _tag(event, "level"),
        status=None,
        count=1,
        users=None,
        first_seen=at,
        last_seen=at,
        seen_scope="events",
        sample=sample,
    )


def event_sample(event: Mapping[str, Any]) -> ErrorSample | None:
    """The event's stack, release, transaction and method; None without an exception."""
    values = _exception_values(event)
    if not values:
        return None
    if any(_in_group(v) for v in values):
        values = values[-1:]  # a tree: keep the exception reported, not its siblings
    platform = _str(event.get("platform"))
    frames, dropped = chained(_frames(v, platform) for v in reversed(values))
    frames = _native_flags(frames, platform)
    return ErrorSample(
        event=_str(event.get("event_id")) or _str(event.get("eventID")) or None,
        at=_event_time(event),
        frames=frames,
        release=_release(event),
        transaction=_str(event.get("transaction")) or _tag(event, "transaction"),
        method=_method(event),
        frames_dropped=dropped,
    )


def _exception_type(text: str) -> str | None:
    """The exception's type; a crash's signal. Sentry writes a minidump's (and an
    Apple crash report's) as ``SIGSEGV / SEGV_MAPERR / 0x4``: the signal, its
    code and the faulting address, which differs per run; only the signal is
    kept. Any other type is kept as written."""
    crash = _CRASH_TYPE.match(text)
    return crash[1] if crash else text.strip() or None


def _native_flags(frames: tuple[RawFrame, ...], platform: str) -> tuple[RawFrame, ...]:
    """*frames* with the native ones' in-app flags unsaid when none is set.

    Sentry marks a native frame in-app only by the project's stack trace rules
    (``stack.package:/app/game +app``); with none, every frame reads not in-app,
    the application's own too. So a stack whose native frames are all not
    in-app says nothing, and the converter judges each by where it is. One
    in-app frame shows the rules are set: every flag is kept as given. Only a
    native event's: an Android or Unity event's in-app Java or C# frames show
    its rules too, and its native frames keep their flags.
    """
    if platform not in NATIVE_PLATFORMS or any(f.in_app for f in frames):
        return frames
    native = [f.platform in NATIVE_PLATFORMS for f in frames]
    return tuple(replace(f, in_app=None) if n else f for f, n in zip(frames, native, strict=True))


def _exception_values(event: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    exc = event.get("exception")
    if isinstance(exc, list):
        exc = {"values": exc}  # the protocol's older list form, as sentry-go sends it
    if not isinstance(exc, Mapping):
        exc = next(
            (
                e.get("data")
                for e in _list(event.get("entries"))
                if isinstance(e, Mapping) and e.get("type") == "exception"
            ),
            None,
        )
    values = exc.get("values") if isinstance(exc, Mapping) else None
    return [v for v in _list(values) if isinstance(v, Mapping)]


def _reported(event: Mapping[str, Any]) -> Mapping[str, Any]:
    values = _exception_values(event)
    return values[-1] if values else {}


def _in_group(value: Mapping[str, Any]) -> bool:
    """An exception group, or one of its members (``source`` ``exceptions[i]``).
    A ``__cause__``/``__context__`` link also carries a ``parent_id``: a chain."""
    mechanism = value.get("mechanism")
    if not isinstance(mechanism, Mapping):
        return False
    return bool(mechanism.get("is_exception_group")) or _str(mechanism.get("source")).startswith(
        "exceptions["
    )


def _handled(value: Mapping[str, Any]) -> bool | None:
    mechanism = value.get("mechanism")
    handled = mechanism.get("handled") if isinstance(mechanism, Mapping) else None
    return handled if isinstance(handled, bool) else None


def _frames(value: Mapping[str, Any], platform: str) -> list[RawFrame]:
    """The exception's frames, leaf first. When Sentry symbolicated a JavaScript
    stack (``webpack://`` paths a checkout cannot place), the positions are the
    minified ones of ``raw_stacktrace``, which the converter maps through the
    checkout's own source map, and the name the processed frame's."""
    processed = _stack_frames(value.get("stacktrace"))
    raw = _stack_frames(_first(value, "raw_stacktrace", "rawStacktrace"))
    if platform in _JS_PLATFORMS and raw and len(raw) == len(processed):
        out = [
            _paired(_frame(r, platform), _frame(p, platform))
            for r, p in zip(raw, processed, strict=True)
        ]
    else:
        out = [_frame(f, platform) for f in processed]
    out.reverse()  # Sentry writes caller first
    return out


def _paired(raw: RawFrame, processed: RawFrame) -> RawFrame:
    """The minified frame with the processed frame's name; in-app only when
    neither says it is not (a library on either side stays one)."""
    in_app = False if False in (raw.in_app, processed.in_app) else processed.in_app
    return replace(raw, function=processed.function or raw.function, in_app=in_app)


def _stack_frames(stack: Any) -> list[Mapping[str, Any]]:
    frames = stack.get("frames") if isinstance(stack, Mapping) else None
    return [f for f in _list(frames) if isinstance(f, Mapping)]


def _frame(raw: Mapping[str, Any], platform: str) -> RawFrame:
    in_app = _first(raw, "in_app", "inApp")
    return RawFrame(
        function=_str(raw.get("function")),
        path=_str(raw.get("filename")),
        abs_path=_str(_first(raw, "abs_path", "absPath")),
        module=_str(raw.get("module")),
        line=_positive(_first(raw, "lineno", "lineNo")),
        column=_positive(_first(raw, "colno", "colNo")),
        in_app=in_app if isinstance(in_app, bool) else None,
        platform=_str(raw.get("platform")) or platform,
        package=_str(raw.get("package")),
        trust=_str(raw.get("trust")),
    )


def _event_time(event: Mapping[str, Any]) -> datetime | None:
    stamp = event.get("timestamp")
    if isinstance(stamp, (int, float)) and not isinstance(stamp, bool):
        return epoch_time(int(stamp * 1_000_000_000)) if math.isfinite(stamp) else None
    return (
        wall_time(stamp) or wall_time(event.get("dateCreated")) or wall_time(event.get("datetime"))
    )


def _release(event: Mapping[str, Any]) -> str | None:
    release = event.get("release")
    if isinstance(release, Mapping):
        release = release.get("version")
    return _str(release) or _tag(event, "release")


def _method(event: Mapping[str, Any]) -> str | None:
    request = event.get("request")
    if not isinstance(request, Mapping):
        request = next(
            (
                e.get("data")
                for e in _list(event.get("entries"))
                if isinstance(e, Mapping) and e.get("type") == "request"
            ),
            None,
        )
    method = _str(request.get("method")) if isinstance(request, Mapping) else ""
    return method.upper() if method.isalpha() else None


def _tag(event: Mapping[str, Any], key: str) -> str | None:
    """A tag's value from either shape: ``[[k, v]]``, ``[{"key", "value"}]`` or a mapping."""
    tags = event.get("tags")
    if isinstance(tags, Mapping):
        return _str(tags.get(key)) or None
    return next((value for tag in _list(tags) if (value := _tag_value(tag, key))), None)


def _tag_value(tag: Any, key: str) -> str | None:
    """*tag*'s value when it is *key*'s: ``{"key", "value"}`` or ``[k, v]``."""
    if isinstance(tag, Mapping) and tag.get("key") == key:
        return _str(tag.get("value")) or None
    if isinstance(tag, list) and len(tag) == 2 and tag[0] == key:
        return _str(tag[1]) or None
    return None


# --- sentry-issues ----------------------------------------------------------


def read_export(data: bytes) -> ErrorRun:
    """A ``repowise-sentry`` export: one group per issue, scoped by instance and project."""
    try:
        doc = json.loads(decoded(data, _HINT_EXPORT))
    except (ValueError, RecursionError):
        doc = None
    if not isinstance(doc, Mapping):
        raise EvidenceFormatError("the file is not a repowise-sentry export", _HINT_EXPORT)
    version = doc.get("repowise_sentry_export")
    if version != _EXPORT_VERSION:
        raise EvidenceFormatError(
            f"repowise-sentry export version {version!r} is not one this repowise reads",
            "upgrade repowise, or write the file with a matching repowise-sentry",
        )
    scope = _scope(doc)
    window = _window(doc.get("window"))
    environment = _str(doc.get("environment")) or None
    groups: list[ErrorGroup] = []
    skipped: dict[str, int] = {}
    issues = _list(doc.get("issues"))
    for issue in issues[:MAX_EVENTS]:
        group = _issue_group(issue, scope, environment) if isinstance(issue, Mapping) else None
        if group is None:
            skipped["malformed"] = skipped.get("malformed", 0) + 1
        else:
            groups.append(group)
    return ErrorRun(
        "sentry-issues", tuple(groups), window, skipped, max(0, len(issues) - MAX_EVENTS)
    )


def _scope(doc: Mapping[str, Any]) -> tuple[str, str]:
    """The export's instance and ``org/project``."""
    parts = [_str(doc.get(k)).strip() for k in ("instance", "org", "project")]
    # A self-hosted instance may name its port (``sentry.acme.internal:9000``).
    if not all(parts) or any("/" in p for p in parts) or any(":" in p for p in parts[1:]):
        raise EvidenceFormatError(
            "the repowise-sentry export does not name its Sentry instance, organisation and project",
            _HINT_EXPORT,
        )
    instance, org, project = parts
    return instance.lower(), f"{org}/{project}"


def _window(raw: Any) -> tuple[datetime, datetime]:
    start = wall_time(raw.get("start")) if isinstance(raw, Mapping) else None
    end = wall_time(raw.get("end")) if isinstance(raw, Mapping) else None
    if start is None or end is None or end < start:
        raise EvidenceFormatError(
            "the repowise-sentry export has no window start and end with their UTC offsets",
            _HINT_EXPORT,
        )
    return start, end


def _issue_group(
    issue: Mapping[str, Any], scope: tuple[str, str], environment: str | None
) -> ErrorGroup | None:
    issue_id = _str(issue.get("id")).strip()
    count = _count(issue.get("count"))
    if not issue_id or count is None:
        return None
    raw = issue.get("sample")
    event = raw if isinstance(raw, Mapping) else {}
    reported = _reported(event)
    seen_scope = issue.get("seen_scope")
    return ErrorGroup(
        provider_id=provider_group_key("sentry", *scope, issue_id),
        workload=f"sentry:{scope[0]}/{scope[1]}",
        environment=environment,
        type=_exception_type(_either(reported, issue, "type") or ""),
        handled=_handled(reported),
        level=_either(issue, event, "level"),
        status=_str(issue.get("status")) or None,
        count=count,
        users=_count(issue.get("users")),
        first_seen=wall_time(issue.get("first_seen")),
        last_seen=wall_time(issue.get("last_seen")),
        seen_scope="lifetime" if seen_scope == "lifetime" else "window",
        sample=event_sample(event) or ErrorSample(event=None, at=None),
    )


def _either(first: Mapping[str, Any], second: Mapping[str, Any], key: str) -> str | None:
    """*key* from *first*, else *second*: the sample's type, else the issue's own
    (``metadata.type``) when its sample could not be fetched; the issue's level,
    else the sample's."""
    return _str(first.get(key)) or _str(second.get(key)) or None


# --- values -----------------------------------------------------------------


def _str(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _first(raw: Mapping[str, Any], *keys: str) -> Any:
    return next((raw[k] for k in keys if raw.get(k) is not None), None)


def _count(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _positive(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


__all__ = ["event_sample", "read_events", "read_export", "sniff_event", "sniff_export"]
