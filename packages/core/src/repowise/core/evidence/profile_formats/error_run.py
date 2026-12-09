"""What an error reader hands the converter: groups and raw frames, nothing joined.

The error twin of :class:`~.model.ProfileRun`. A reader (``sentry-event``,
``sentry-issues``, ``otlp-json``) only normalises what the provider wrote:
exception type, raw frames in order with their chain index, the release and
route candidates, counts and the window. Joining frames to code, deciding
whether a release names a commit and whether a transaction names a route are
the converter's (:mod:`..error_convert`), so there is one resolver.

Never carried: the exception message, URLs, query strings, users, locals,
request bodies, breadcrumbs.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any, Literal

from ..format_v1 import EvidenceFormatError

#: Raw frames a reader keeps per sample; the rest are counted (``frames_dropped``).
MAX_RAW_FRAMES = 256
#: Events a reader reads per file; the rest are counted (``events_dropped``).
MAX_EVENTS = 100_000

SeenScope = Literal["window", "lifetime", "events"]
#: Platforms of C and C++ frames (sentry-native, Crashpad and Breakpad minidumps).
NATIVE_PLATFORMS = frozenset({"native", "c", "cpp"})


@dataclass(frozen=True)
class RawFrame:
    """One frame as the SDK wrote it; strings are ``""`` when absent."""

    function: str = ""
    #: The file as written: Sentry ``filename``, a trace's printed file.
    path: str = ""
    #: Sentry ``abs_path`` (an absolute path or a URL such as ``app:///main.js``).
    abs_path: str = ""
    #: Sentry ``module``: a Python module, a JVM class, a Go package.
    module: str = ""
    line: int | None = None
    column: int | None = None
    #: The provider's in-app flag; None when it did not say.
    in_app: bool | None = None
    #: 0 is the exception reported (the outermost, raised last), 1 its cause, ...
    chain: int = 0
    #: The frame's platform, else the event's (``python``, ``node``, ``java``, ...).
    platform: str = ""
    #: Sentry ``package``: the native module the frame ran in (``/app/game``, ``libc.so.6``).
    package: str = ""
    #: Sentry ``trust``: how a native frame was unwound (``context``, ``cfi``, ``fp``, ``scan``).
    trust: str = ""


@dataclass(frozen=True)
class ErrorSample:
    """The one event a group's stack, release and route come from."""

    event: str | None
    at: datetime | None
    #: Leaf first within each chain, chain 0 first; no dedupe, no frame dropped
    #: but past :data:`MAX_RAW_FRAMES`. A frame's depth is its index in its chain.
    frames: tuple[RawFrame, ...] = ()
    #: The release string as the SDK set it (Sentry ``release``, OTel ``service.version``).
    release: str | None = None
    #: An explicit VCS revision (OTel ``vcs.ref.head.revision``).
    revision: str | None = None
    #: Sentry's ``transaction``: a route only when the converter can prove it.
    transaction: str | None = None
    #: OTel ``http.route``.
    route: str | None = None
    #: The HTTP method, uppercased.
    method: str | None = None
    frames_dropped: int = 0


@dataclass(frozen=True)
class ErrorGroup:
    """One error group: its counts over the window and one sample event."""

    #: Scoped provider group id (``sentry:<instance>/<org>/<project>:<id>``); None
    #: when the provider gave none, so the converter groups by fingerprint.
    provider_id: str | None
    #: ``sentry:<instance>/<org>/<project>`` or ``otel:<service.name>``; None when unknown.
    workload: str | None
    environment: str | None
    type: str | None
    handled: bool | None
    level: str | None
    status: str | None
    count: int
    users: int | None
    first_seen: datetime | None
    last_seen: datetime | None
    seen_scope: SeenScope
    sample: ErrorSample


@dataclass(frozen=True)
class ErrorRun:
    """An error file as its provider wrote it, before any frame is joined."""

    format: str
    groups: tuple[ErrorGroup, ...]
    #: The window the counts cover: the export's, else the events' first..last time.
    window: tuple[datetime, datetime] | None = None
    #: Records the reader could not use, by reason.
    skipped: dict[str, int] = field(default_factory=dict)
    #: Events past :data:`MAX_EVENTS`, not read.
    events_dropped: int = 0
    #: The tool the run names when its format does not (an ``errors-export``'s provider).
    tool: str | None = None
    #: The one workload and environment the whole file declares (an
    #: ``errors-export``'s), so a window with no error keeps them.
    workload: str | None = None
    environment: str | None = None


def chained(chains: Iterable[Sequence[RawFrame]]) -> tuple[tuple[RawFrame, ...], int]:
    """Per-exception frame lists (outermost first, each leaf first) as one
    sample's frames with their chain index, capped at :data:`MAX_RAW_FRAMES`,
    and how many frames the cap dropped."""
    frames = [replace(f, chain=i) for i, chain in enumerate(chains) for f in chain]
    return tuple(frames[:MAX_RAW_FRAMES]), max(0, len(frames) - MAX_RAW_FRAMES)


def _event_key(group: ErrorGroup) -> tuple[object, ...]:
    s = group.sample
    return (
        group.provider_id,
        group.workload,
        group.environment,
        group.type,
        group.handled,
        group.level,
        s.frames,
        s.release,
        s.revision,
        s.transaction,
        s.route,
        s.method,
        # Unsymbolicated native frames name nothing, so two crashes read alike:
        # each event stays its own.
        s.event if _nameless_native(s.frames) else None,
    )


def _nameless_native(frames: Sequence[RawFrame]) -> bool:
    return bool(frames) and all(
        f.platform in NATIVE_PLATFORMS and not (f.function or f.path or f.abs_path or f.module)
        for f in frames
    )


def merge_duplicates(groups: Iterable[ErrorGroup]) -> tuple[ErrorGroup, ...]:
    """*groups* (one per event) with exact duplicates merged: counts summed,
    seen times widened, the newest event kept as the sample. Two events that
    differ in anything the converter reads stay apart; grouping beyond that is
    the converter's (by fingerprint)."""
    merged: dict[tuple[object, ...], ErrorGroup] = {}
    for group in groups:
        key = _event_key(group)
        kept = merged.get(key)
        if kept is None:
            merged[key] = group
            continue
        newer = group if _later(group.sample.at, kept.sample.at) else kept
        merged[key] = replace(
            newer,
            count=kept.count + group.count,
            first_seen=_earliest(kept.first_seen, group.first_seen),
            last_seen=_latest(kept.last_seen, group.last_seen),
        )
    return tuple(merged.values())


def _later(a: datetime | None, b: datetime | None) -> bool:
    return a is not None and (b is None or a > b)


def _earliest(a: datetime | None, b: datetime | None) -> datetime | None:
    return min((t for t in (a, b) if t is not None), default=None)


def _latest(a: datetime | None, b: datetime | None) -> datetime | None:
    return max((t for t in (a, b) if t is not None), default=None)


def events_window(groups: Iterable[ErrorGroup]) -> tuple[datetime, datetime] | None:
    """The first..last time any event in *groups* was seen; None with no time."""
    times = [t for g in groups for t in (g.first_seen, g.last_seen) if t is not None]
    return (min(times), max(times)) if times else None


def decoded(data: bytes, hint: str) -> str:
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise EvidenceFormatError("the file is not UTF-8 JSON", hint) from None


def _line(line: str) -> Any:
    try:
        return json.loads(line)
    except (ValueError, RecursionError):
        return None


def json_records(data: bytes, hint: str, skipped: dict[str, int]) -> Iterator[Mapping[str, Any]]:
    """The objects in *data*: one JSON value (an object or an array of them) or
    JSON Lines. Anything else is counted under ``malformed``."""
    text = decoded(data, hint)
    try:
        whole: Any = json.loads(text)
        items = whole if isinstance(whole, list) else [whole]
    except RecursionError:
        raise EvidenceFormatError("the file nests JSON too deeply to read", hint) from None
    except ValueError:
        items = [_line(line) for line in text.splitlines() if line.strip()]
    for item in items:
        if isinstance(item, Mapping):
            yield item
        else:
            skipped["malformed"] = skipped.get("malformed", 0) + 1


__all__ = [
    "MAX_EVENTS",
    "MAX_RAW_FRAMES",
    "ErrorGroup",
    "ErrorRun",
    "ErrorSample",
    "RawFrame",
    "SeenScope",
    "chained",
    "decoded",
    "events_window",
    "json_records",
    "merge_duplicates",
]
