"""Production error groups: what makes two errors one group, and how a group's stack joins the code.

The one owner of error-group identity for the ``error_event`` kind
(:mod:`.kinds`). A v1 ``error_event`` entry is one error group over the run's
window: its counts, and the stack of **one sample event** with that event's
release, route and frames. Two claims, kept apart: ``count`` and ``users`` are
the group's totals in the window; the frames, release and route are the
sample's.

Identity, computed before any join so it never moves when the index does:

* :func:`provider_group_key`: a provider's group id scoped by instance and
  project (``sentry:sentry.io/acme/api:4211``);
* :func:`fingerprint`: sha256 of :data:`ERROR_FINGERPRINT_VERSION`, the
  exception type and the in-app frames (``path``, ``function``, leaf first,
  ``chain`` kept). Lines and the message are left out;
* :func:`group_key`: the provider's key, else ``fp:<fingerprint>``; a group
  with neither a provider key nor an in-app frame stays its sample event's own
  (``event:<id>``), never merged with another.

The ``stack`` join (:func:`join_stack`) places each frame with the exact
lookup every kind uses (``ingest.resolve_location``) and the route with
``route_join.match_route``. It resolves nothing itself: a reader's converter
places raw frames through ``frame_resolver`` before a v1 document exists.
Every frame is checked against the sample's own commit (:class:`SampleCode`,
built once per distinct commit by ``evidence.add``); a sample with no commit,
or one git cannot read here, joins no frame.

``raised_in`` (:func:`raised_frame`) is the innermost frame of the outermost
exception (``chain`` 0) that is under the root and not library, vendored or
generated code. When that frame does not join, the group names no function and
says why; the next frame up is never taken in its place.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import cache
from typing import Any, get_args

#: Hashed into every :func:`fingerprint`, so a bump starts new ``fp:`` groups;
#: stored runs keep theirs until a newer run of their workload replaces them.
ERROR_FINGERPRINT_VERSION = 1

#: Frames kept per sample stack, outermost exception first, leaf first.
MAX_FRAMES = 30
#: Error groups joined per run, most users then most events first; the rest
#: are counted as truncated before the join reads anything.
MAX_GROUPS_PER_RUN = 500

#: Why a sample's frames join nothing: no commit, a commit git cannot read
#: here, or an index with no commit to compare against.
RELEASE_UNKNOWN = "release_unknown"
RELEASE_UNREADABLE = "release_unreadable"
INDEX_COMMIT_UNKNOWN = "index_commit_unknown"
RELEASE_REASONS = frozenset({RELEASE_UNKNOWN, RELEASE_UNREADABLE, INDEX_COMMIT_UNKNOWN})

#: The ``reason`` a converter gives a frame it knows ran outside the
#: repository (a standard library path, an installed package): not repo code,
#: so ``raised_in`` looks past it. Any other unplaced frame stops the search.
OUTSIDE_REPO = "outside_repo"
_UNMAINTAINED = frozenset({"generated", "vendored"})
#: Reasons this module gives a frame itself.
_OWN_REASONS = (
    "library",
    OUTSIDE_REPO,
    "unplaced",
    "bad_frame",
    "no_function",
    "line_mismatch",
    "changed_since_release",
    "dirty_file",
    *RELEASE_REASONS,
    # The error converter's (evidence/error_convert.py): an in-app frame in an
    # installed copy, a module body, a template line, a Go frame that recovered a
    # panic or one above two panics.
    "installed_copy",
    "panic_handler",
    "nested_panic",
    "capture_site",
    "module_body",
    "template",
)


@cache
def frame_reasons() -> frozenset[str]:
    """Every reason a frame may carry: the frame resolver's skip reasons, the
    path refusals of a v1 location and this module's own. A converter's reason
    outside this set reads as ``unplaced``, so a stored tally stays bounded."""
    from repowise.core.frame_resolver import SkipReason

    paths = ("no_path", "bad_path", "absolute_path")
    return frozenset((*get_args(SkipReason), *paths, *_OWN_REASONS))


def provider_group_key(provider: str, instance: str, project: str, group_id: str) -> str:
    """A provider's group id scoped by its instance and project:
    ``<provider>:<instance>/<project>:<id>`` (``project`` may be ``org/project``)."""
    return f"{provider}:{instance}/{project}:{group_id}"


def fingerprint(exc_type: str, frames: Sequence[Mapping[str, Any]]) -> str:
    """sha256 hex of the exception type and the in-app frames (``path``,
    ``function``, ``chain``) in order: the group of an error no provider grouped.

    *frames* are the raw frames a reader normalised (or a v1 document's, which a
    converter wrote from them), leaf first. Lines are left out, so an edit that
    moves code keeps the group.
    """
    digest = hashlib.sha256(f"v{ERROR_FINGERPRINT_VERSION}\0{exc_type}\0".encode())
    for frame in frames:
        if not frame.get("in_app"):
            continue
        path = str(frame.get("path") or "").replace("\\", "/")
        part = f"{frame.get('chain') or 0}\0{path}\0{frame.get('function') or ''}\n"
        digest.update(part.encode("utf-8", "replace"))
    return digest.hexdigest()


def group_key(
    provider_key: str | None,
    fingerprint_hex: str,
    has_app_frame: bool,
    sample_event: str | None,
) -> str | None:
    """The group's key: the provider's, else the fingerprint's when an in-app
    frame makes it specific, else the sample event's own; None when none holds."""
    if provider_key:
        return provider_key
    if has_app_frame:
        return f"fp:{fingerprint_hex}"
    return f"event:{sample_event}" if sample_event else None


@dataclass(frozen=True)
class SampleCode:
    """How the code a sample ran at its commit compares with the indexed code.

    *changed* holds the files whose text differs between the two, which join
    no frame (*changed_reason* says why: ``changed_since_release``, or
    ``dirty_file`` for an uncommitted edit at the indexed commit). *refused*
    (one of :data:`RELEASE_REASONS`) joins no frame at all.
    """

    changed: frozenset[str] = frozenset()
    changed_reason: str = "changed_since_release"
    refused: str | None = None


def raised_frame(
    frames: Sequence[Mapping[str, Any]], origins: Mapping[str, str]
) -> Mapping[str, Any] | None:
    """The frame ``raised_in`` names: the innermost frame of the outermost
    exception (``chain`` 0) that is under the root and not library, vendored or
    generated code; None when that exception has none."""
    for frame in frames:
        if frame["chain"] != 0 or not frame["in_app"]:
            continue
        path = frame["path"]
        if path is None and frame["reason"] == OUTSIDE_REPO:
            continue
        if path is not None and origins.get(path) in _UNMAINTAINED:
            continue
        return frame
    return None


def _place(
    frame: Mapping[str, Any],
    by_file: Mapping[str, Any],
    origins: Mapping[str, str],
    code: SampleCode,
) -> tuple[str | None, str | None]:
    """``(symbol_id, None)`` for a frame that joins, else ``(None, reason)``."""
    from .ingest import resolve_location

    path = frame["path"]
    if code.refused is not None:
        return None, code.refused
    if not frame["in_app"]:
        return None, "library"
    if path is None:
        return None, frame["reason"] or "unplaced"
    origin = origins.get(path)
    if origin in _UNMAINTAINED:
        return None, origin
    if path in code.changed:
        return None, code.changed_reason
    if not frame["function"]:
        return None, "no_function"
    # ``line`` is the line that ran; ``start_line`` is where its function
    # starts, the one the exact lookup narrows by.
    start = frame["start_line"]
    symbol_id, reason = resolve_location(
        {"path": path, "function": frame["function"], "line": start}, by_file
    )
    known = _start_line(by_file, path, symbol_id) if symbol_id and start else None
    if known is not None and known != start:
        # The name joins one function and the frame's start line says another.
        return None, "line_mismatch"
    return symbol_id, reason


def _start_line(by_file: Mapping[str, Any], path: str, symbol_id: str) -> int | None:
    """Where the indexed *symbol_id* of *path* starts; None when not known."""
    for symbols in by_file.get(path, {}).values():
        for sym in symbols:
            if sym.symbol_id == symbol_id:
                return sym.start_line
    return None


def _route_handler(entry: Mapping[str, Any], code: SampleCode, routes: Any) -> str | None:
    """The handler of the sample's route, like a ``route_latency`` row's, only
    at a sample commit the index can vouch for and when its file did not change."""
    from repowise.core.ingestion.symbol_identity import file_of_symbol

    from .route_join import match_route

    if entry["method"] is None or entry["route"] is None or code.refused is not None:
        return None
    handler = match_route(entry["method"], entry["route"], routes or {}).symbol_id
    return None if handler is None or file_of_symbol(handler) in code.changed else handler


def join_stack(
    entry: Mapping[str, Any],
    by_file: Mapping[str, Any],
    origins: Mapping[str, str],
    samples: Mapping[str | None, SampleCode],
    routes: Any,
) -> tuple[dict[str, Any], str | None, str | None]:
    """*entry* with its frames placed and its route's handler, the symbol
    ``raised_in`` names, and why it names none (None when it does).

    *samples* holds the :class:`SampleCode` of each distinct sample commit;
    *routes* is the route index (``route_join.route_index``).
    """
    code = samples.get(entry["sample_commit"]) or SampleCode(refused=RELEASE_UNKNOWN)
    placed = [(_place(f, by_file, origins, code), f) for f in entry["frames"]]
    raised = raised_frame(entry["frames"], origins)
    if raised is None:
        raised_id, raised_reason, raised_line = None, "no_app_frame", None
    else:
        (raised_id, raised_reason), _ = next(p for p in placed if p[1] is raised)
        raised_line = raised["line"] if raised_id is not None else None
    handler = _route_handler(entry, code, routes)
    frames_json = json.dumps(
        [
            {"symbol_id": sid, "reason": why, "depth": f["depth"], "chain": f["chain"]}
            for (sid, why), f in placed
        ],
        separators=(",", ":"),
    )
    joined = {
        **entry,
        "handler_symbol_id": handler,
        "raised_line": raised_line,
        "raised_reason": raised_reason,
        "frames_json": frames_json,
    }
    return joined, raised_id, raised_reason


__all__ = [
    "ERROR_FINGERPRINT_VERSION",
    "INDEX_COMMIT_UNKNOWN",
    "MAX_FRAMES",
    "MAX_GROUPS_PER_RUN",
    "OUTSIDE_REPO",
    "RELEASE_REASONS",
    "RELEASE_UNKNOWN",
    "RELEASE_UNREADABLE",
    "SampleCode",
    "fingerprint",
    "frame_reasons",
    "group_key",
    "join_stack",
    "provider_group_key",
    "raised_frame",
]
