"""stackprof JSON profiles (``StackProf.run(mode: :cpu, raw: true)`` written as JSON).

``frames`` maps each frame id to ``name``, ``file`` and ``line`` (the method's
first line). ``raw`` holds runs of ``[depth, frame_id..., count]`` with frames
ordered from root to leaf, matching :attr:`~.model.Stack.frames`. ``interval``
gives microseconds per sample in ``cpu`` and ``wall`` modes. ``object`` mode
measures allocations rather than time and is refused, as is any profile without
``raw`` (per-frame totals alone cannot separate self from inclusive time per
caller).
"""

from __future__ import annotations

import json
import math
import re
from typing import Any

from repowise.core.frame_resolver import ProfileFrame

from ..format_v1 import EvidenceFormatError
from .model import ProfileRun, StackTally, frame_language

_MODES = frozenset({"cpu", "wall"})
_MODE_RE = re.compile(rb'"mode"\s*:\s*"(?:cpu|wall|object|custom)"')
_MARKER_RE = re.compile(
    rb'"(?:frames"\s*:\s*\{|missed_samples"\s*:\s*\d|version"\s*:\s*\d+\.\d+)'
)
_HINT = "run StackProf.run(mode: :cpu, raw: true) (or mode: :wall) and write the result as JSON"


def sniff(head: bytes) -> bool:
    """Whether *head* looks like a stackprof JSON profile."""
    text = head.lstrip(b"\xef\xbb\xbf").lstrip()
    return (
        text.startswith(b"{")
        and _MODE_RE.search(text) is not None
        and _MARKER_RE.search(text) is not None
    )


def read(data: bytes) -> ProfileRun:
    doc = _document(data)
    mode = doc["mode"]
    interval = doc.get("interval")
    if _positive_number(interval):
        unit = "us"
        factor = float(interval)
    else:
        unit = "samples"
        factor = 1.0

    frames: list[ProfileFrame] = []
    frame_index: dict[str, int] = {}
    for raw_id, info in doc["frames"].items():
        frame_index[str(raw_id)] = len(frames)
        frames.append(_frame(info))

    tally = StackTally()
    skipped: dict[str, int] = {}
    _walk_raw(doc["raw"], frame_index, factor, tally, skipped)

    version = doc.get("version")
    tool_version = (
        str(version)
        if isinstance(version, (int, float)) and not isinstance(version, bool)
        else None
    )
    return ProfileRun(
        frames=tuple(frames),
        stacks=tally.stacks(),
        unit=unit,
        value_kind=mode,
        tool_name="stackprof",
        tool_version=tool_version,
        skipped=skipped,
    )


def _document(data: bytes) -> dict[str, Any]:
    try:
        doc = json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError):
        doc = None
    if not isinstance(doc, dict):
        raise EvidenceFormatError("not a stackprof JSON profile: expected an object", _HINT)

    mode = doc.get("mode")
    if mode == "object":
        raise EvidenceFormatError(
            "stackprof object mode measures allocations, not time",
            "re-run StackProf with mode: :cpu or mode: :wall and raw: true",
        )
    if not isinstance(mode, str) or mode not in _MODES:
        raise EvidenceFormatError(
            f"unsupported stackprof mode {mode!r}: expected 'cpu' or 'wall'",
            _HINT,
        )

    raw = doc.get("raw")
    if not isinstance(raw, list):
        raise EvidenceFormatError(
            "stackprof profile has no raw stacks; per-frame totals alone cannot give "
            "self versus inclusive time per caller",
            "re-run StackProf with raw: true",
        )

    if not isinstance(doc.get("frames"), dict):
        raise EvidenceFormatError("not a stackprof JSON profile: no frames object", _HINT)

    return doc


def _frame(raw: Any) -> ProfileFrame:
    raw = raw if isinstance(raw, dict) else {}
    path = raw.get("file") if isinstance(raw.get("file"), str) else ""
    function = raw.get("name") if isinstance(raw.get("name"), str) else ""
    line = raw.get("line")
    return ProfileFrame(
        path=path,
        line=line if _whole(line) and line >= 0 else 0,
        language=frame_language(path, function),
        function=function,
    )


def _walk_raw(
    raw: list[Any],
    frame_index: dict[str, int],
    factor: float,
    tally: StackTally,
    skipped: dict[str, int],
) -> None:
    i = 0
    total = len(raw)
    while i < total:
        depth = raw[i]
        if not _whole(depth) or depth < 0:
            skipped["bad_sample"] = skipped.get("bad_sample", 0) + 1
            break
        if i + 1 + depth >= total:
            skipped["bad_sample"] = skipped.get("bad_sample", 0) + 1
            break
        raw_ids = raw[i + 1 : i + 1 + depth]
        count = raw[i + 1 + depth]
        i += depth + 2
        if not _whole(count) or count < 0:
            skipped["bad_sample"] = skipped.get("bad_sample", 0) + 1
            continue
        stack = _resolve_ids(raw_ids, frame_index)
        if stack is None:
            skipped["bad_sample"] = skipped.get("bad_sample", 0) + 1
            continue
        if count == 0:
            continue
        tally.add(stack, count * factor, samples=count)


def _resolve_ids(raw_ids: list[Any], frame_index: dict[str, int]) -> tuple[int, ...] | None:
    out: list[int] = []
    for fid in raw_ids:
        if isinstance(fid, bool) or not isinstance(fid, (int, str)):
            return None
        idx = frame_index.get(str(fid))
        if idx is None:
            return None
        out.append(idx)
    return tuple(out)


def _whole(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _positive_number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
        and value > 0
    )


__all__ = ["read", "sniff"]
