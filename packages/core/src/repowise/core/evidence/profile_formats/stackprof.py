"""StackProf.run(raw: true) exported by JSON.generate, with root-first stack runs."""

from __future__ import annotations

import json
import re
from typing import Any

from repowise.core.frame_resolver import ProfileFrame

from ..format_v1 import EvidenceFormatError
from .model import ProfileRun, StackTally, frame_language

# Require the profiler's counters at the top level. A large frame table
# can push raw beyond the sniff window, even in an unmodified export.
_COUNTERS = {"samples", "gc_samples", "missed_samples"}
_MEMBER = re.compile(r'\s*"([^"]+)"\s*:\s*')
_HINT = "export JSON.generate(StackProf.run(mode: :cpu, raw: true) { ... }) or use :wall"


def sniff(head: bytes) -> bool:
    """Recognize StackProf counters in any order before the first incomplete value."""
    text = head.decode("utf-8-sig", errors="replace").lstrip()
    if not text.startswith("{"):
        return False
    decoder = json.JSONDecoder()
    header = {}
    pos = 1
    while match := _MEMBER.match(text, pos):
        try:
            value, end = decoder.raw_decode(text, match.end())
        except (ValueError, RecursionError):
            return False
        header[match[1]] = value
        if header.keys() >= _COUNTERS | {"mode", "interval"}:
            return header["mode"] in ("cpu", "wall", "object", "custom") and all(
                type(header[k]) is int for k in _COUNTERS
            )
        pos = end
        while pos < len(text) and text[pos].isspace():
            pos += 1
        if text[pos : pos + 1] != ",":
            break
        pos += 1
    return False


def _positive(value: Any) -> bool:
    return type(value) is int and value > 0


def _frame(record: Any) -> ProfileFrame:
    if not isinstance(record, dict):
        raise EvidenceFormatError("invalid StackProf frame", _HINT)
    path, line, name = record.get("file"), record.get("line"), record.get("name")
    path = path if isinstance(path, str) else ""
    return ProfileFrame(
        path=path,
        line=line if _positive(line) else 0,
        language="ruby" if frame_language(path) == "ruby" else "unknown",
        function=name if isinstance(name, str) else "",
        ruby_definition=True,
    )


def _raw_stacks(
    raw: list[Any], indices: dict[str, int], interval: int, skipped: dict[str, int]
) -> StackTally:
    tally = StackTally()
    pos = samples = 0
    while pos < len(raw):
        depth = raw[pos]
        if not _positive(depth) or depth > len(raw) - pos - 2:
            # There is no delimiter to resynchronise at after a bad length.
            raise EvidenceFormatError("invalid depth or truncated StackProf stack", _HINT)
        start = pos + 1
        pos = start + depth + 1
        count = raw[pos - 1]
        ids = raw[start : pos - 1]
        if not _positive(count):
            skipped["bad_sample"] = skipped.get("bad_sample", 0) + 1
            continue
        if (samples + count) * interval > 2**53:
            raise EvidenceFormatError("StackProf duration exceeds the exact integer range", _HINT)
        if any(type(i) is not int or str(i) not in indices for i in ids):
            # Dropping just the unknown leaf would charge its caller instead.
            skipped["bad_sample"] = skipped.get("bad_sample", 0) + count
            continue
        samples += count
        tally.add(tuple(indices[str(i)] for i in ids), count * interval, count)
    if not samples:
        raise EvidenceFormatError("no usable StackProf stacks", _HINT)
    return tally


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    # A repeated frame ID or location would let the last value silently win.
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate StackProf JSON key")
    return obj


def read(data: bytes) -> ProfileRun:
    """Decode timed raw runs, preserving frame IDs as exact integers."""
    try:
        doc = json.loads(data.decode("utf-8-sig"), object_pairs_hook=_unique_keys)
    except (ValueError, RecursionError):
        raise EvidenceFormatError("invalid StackProf JSON", _HINT) from None
    if not isinstance(doc, dict):
        raise EvidenceFormatError("expected a StackProf JSON object", _HINT)
    mode, interval = doc.get("mode"), doc.get("interval")
    if mode == "object":
        raise EvidenceFormatError("StackProf object mode measures allocations, not time", _HINT)
    if mode not in ("cpu", "wall"):
        raise EvidenceFormatError("expected StackProf cpu or wall mode", _HINT)
    if not _positive(interval):
        raise EvidenceFormatError("expected a positive StackProf interval in microseconds", _HINT)
    raw, frames = doc.get("raw"), doc.get("frames")
    if not isinstance(raw, list) or not raw:
        raise EvidenceFormatError(
            "no raw StackProf stacks", _HINT + " and sample a longer workload"
        )
    if not isinstance(frames, dict) or not frames:
        raise EvidenceFormatError("expected a StackProf frame table", _HINT)
    indices = {key: i for i, key in enumerate(frames)}
    skipped: dict[str, int] = {}
    tally = _raw_stacks(raw, indices, interval, skipped)
    return ProfileRun(
        frames=tuple(_frame(record) for record in frames.values()),
        stacks=tally.stacks(),
        unit="us",
        value_kind=mode,
        tool_name="stackprof",
        skipped=skipped,
    )
