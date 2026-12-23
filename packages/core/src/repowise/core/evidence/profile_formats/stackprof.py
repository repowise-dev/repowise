"""StackProf.run(raw: true) exported by JSON.generate, with root-first stack runs."""

from __future__ import annotations

import json
import re
from typing import Any

from repowise.core.frame_resolver import ProfileFrame

from ..format_v1 import EvidenceFormatError
from .model import ProfileRun, StackTally, frame_language

# StackProf writes these counters before metadata and the (possibly huge)
# frame table. Anchor at the opening brace so nested reports cannot claim a file.
_HEADER = re.compile(
    rb'\{\s*"version"\s*:\s*\d+(?:\.\d+)?\s*,\s*"mode"\s*:\s*"\w+"\s*,'
    rb'\s*"interval"\s*:\s*(?:\d+|null)\s*,\s*"samples"\s*:\s*\d+\s*,'
    rb'\s*"gc_samples"\s*:\s*\d+\s*,\s*"missed_samples"\s*:\s*\d+\s*[,}]'
)
_HINT = "export JSON.generate(StackProf.run(mode: :cpu, raw: true) { ... }) or use :wall"


def sniff(head: bytes) -> bool:
    return _HEADER.match(head.removeprefix(b"\xef\xbb\xbf").lstrip()) is not None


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
        language=frame_language(path),
        function=name if isinstance(name, str) else "",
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
        if not _positive(count) or any(type(i) is not int or str(i) not in indices for i in ids):
            # Dropping just the unknown leaf would charge its caller instead.
            skipped["bad_sample"] = skipped.get("bad_sample", 0) + 1
            continue
        samples += count
        if samples * interval > 2**53:
            raise EvidenceFormatError("StackProf duration exceeds the exact integer range", _HINT)
        tally.add(tuple(indices[str(i)] for i in ids), count * interval, count)
    if not samples:
        raise EvidenceFormatError("no usable StackProf stacks", _HINT)
    return tally


def read(data: bytes) -> ProfileRun:
    try:
        doc = json.loads(data.decode("utf-8-sig"))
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
        raise EvidenceFormatError("no raw StackProf stacks", _HINT + " and sample a longer workload")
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
