"""samply profiles: the Firefox Profiler format samply writes, plain or gzipped.

``samply record --save-only -o profile.json.gz <command>`` samples native code
(Rust, C, C++) on macOS and Linux. Without symbolication a frame carries only
its library address, which joins nothing; ``--unstable-presymbolicate`` makes
samply resolve the addresses itself and write the function name, source file
and line into the same file (``meta.symbolicated``), and that is the file this
reader joins. It never runs a symbolizer or reads a binary: a frame with no
file keeps its name for the existing by-name placement (C++), and an address
frame is skipped and counted by the resolver, never guessed.

Two table shapes are read: today's shared columnar tables under ``shared``
(stacks as ``prefixOffset`` into ``stackTable``, files through ``sources``)
and the older per-thread tables (``schema``/``data`` rows, or columnar with a
``prefix`` column and ``funcTable.fileName``). Every thread merges into one
run, like speedscope. The weight is the sample count (``weightType``
``samples``) or a duration in milliseconds (``tracing-ms``); an allocation
profile (``bytes``) is refused.
"""

from __future__ import annotations

import gzip
import json
import math
import re
import zlib
from datetime import datetime
from typing import Any

from repowise.core.frame_resolver import ProfileFrame

from ..format_v1 import EvidenceFormatError
from .model import SNIFF_BYTES, ProfileRun, StackTally, epoch_time, frame_language

_GZIP_MAGIC = b"\x1f\x8b"
#: The keys a Firefox Profiler document opens with: ``meta`` first, carrying
#: the format version. Anchored there, so another JSON file that only mentions
#: threads or frames is not claimed.
_META_RE = re.compile(rb'\{\s*"meta"\s*:\s*\{[^}]*"preprocessedProfileVersion"\s*:')

#: Frame-table flag bits (format version 71+): which columns are meaningful.
_FRAME_HAS_LINE = 1 << 4
_FRAME_HAS_COLUMN = 1 << 5
#: Func-table flag bits: which columns are meaningful.
_FUNC_HAS_SOURCE = 1 << 3
_FUNC_HAS_LINE = 1 << 4


def sniff(head: bytes) -> bool:
    if head[:2] == _GZIP_MAGIC:
        try:
            head = zlib.decompressobj(wbits=31).decompress(head, SNIFF_BYTES)
        except zlib.error:
            return False
    text = head.lstrip(b"\xef\xbb\xbf").lstrip()
    return _META_RE.match(text) is not None


def read(data: bytes) -> ProfileRun:
    if data[:2] == _GZIP_MAGIC:
        try:
            data = gzip.decompress(data)
        except (OSError, EOFError, zlib.error):
            raise EvidenceFormatError(
                "the gzipped samply profile is truncated or corrupt",
                "pass the file samply wrote, e.g. samply record --save-only "
                "--unstable-presymbolicate -o profile.json.gz <command>",
            ) from None
    try:
        doc = json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError):
        doc = None
    if not isinstance(doc, dict) or not isinstance(doc.get("threads"), list):
        raise EvidenceFormatError(
            "not a samply profile: no threads",
            "write the profile with samply record --save-only "
            "--unstable-presymbolicate -o profile.json.gz <command>, unedited",
        )
    return _Profile(doc).run()


class _Tables:
    """One set of profile tables (the shared set, or one thread's own)."""

    def __init__(self, owner: dict[str, Any]) -> None:
        # Keep positions: a non-string entry reads as no string, so the
        # indices after it still name their own strings.
        raw_strings = owner.get("stringArray")
        self.strings = (
            [s if isinstance(s, str) else "" for s in raw_strings]
            if isinstance(raw_strings, list)
            else []
        )
        self.stacks = _columns(owner.get("stackTable"))
        self.frames = _columns(owner.get("frameTable"))
        self.funcs = _columns(owner.get("funcTable"))
        self.sources = _columns(owner.get("sources"))

    def string(self, value: Any) -> str:
        if isinstance(value, str):
            return value
        if _whole(value) and 0 <= value < len(self.strings):
            return self.strings[value]
        return ""

    def frame(self, index: int) -> ProfileFrame | None:
        funcs = self.funcs.get("name") or []
        func_at = _at(self.frames.get("func"), index)
        if not _whole(func_at) or not 0 <= func_at < len(funcs):
            return None
        function = self.string(funcs[func_at])
        path = self._path(func_at)
        line = _gated(self.frames, "line", index, _FRAME_HAS_LINE)
        column = _gated(self.frames, "column", index, _FRAME_HAS_COLUMN)
        start_line = _gated(self.funcs, "lineNumber", func_at, _FUNC_HAS_LINE)
        return ProfileFrame(
            path=path,
            line=line or 0,
            language=frame_language(path, function),
            function=function,
            column=column,
            start_line=start_line,
        )

    def _path(self, func_at: int) -> str:
        # Today's shape: func -> source -> sources.filename. The older one
        # names the file on the func itself.
        source = _at(self.funcs.get("source"), func_at)
        flags = _at(self.funcs.get("flags"), func_at)
        if _whole(source) and (not _whole(flags) or flags & _FUNC_HAS_SOURCE):
            path = self.string(_at(self.sources.get("filename"), source))
            if path:
                return path
        return self.string(_at(self.funcs.get("fileName"), func_at))

    def stack_frames(self, index: int) -> list[int] | None:
        """The frame indices of stack *index*, root first; None when malformed."""
        frame_col = self.stacks.get("frame") or []
        chain: list[int] = []
        seen: set[int] = set()
        at: Any = index
        while _whole(at) and 0 <= at < len(frame_col) and at not in seen:
            seen.add(at)
            frame = frame_col[at]
            if not _whole(frame):
                return None
            chain.append(frame)
            ok, at = self._prefix(at)
            if not ok:
                return None
        if at is not None:
            return None  # a cycle, or a prefix outside the table
        return chain[::-1]

    def _prefix(self, at: int) -> tuple[bool, Any]:
        """The stack above *at*; ``(False, None)`` when its prefix is malformed."""
        offsets = self.stacks.get("prefixOffset")
        if offsets is not None:
            offset = _at(offsets, at)
            if not _whole(offset) or offset < 0:
                return False, None
            return True, at - offset if offset else None
        prefixes = self.stacks.get("prefix")
        if prefixes is not None:
            return True, _at(prefixes, at)
        return True, None


class _Profile:
    def __init__(self, doc: dict[str, Any]) -> None:
        self.doc = doc
        shared = doc.get("shared")
        self.shared = _Tables(shared) if isinstance(shared, dict) else None

    def run(self) -> ProfileRun:
        frames: list[ProfileFrame] = []
        frame_ids: dict[ProfileFrame, int] = {}
        tally = StackTally()
        skipped: dict[str, int] = {}
        unit: str | None = None
        threads = [t for t in self.doc["threads"] if isinstance(t, dict)]
        for thread in threads:
            thread_unit = self._read_thread(thread, frames, frame_ids, tally, skipped)
            if unit is None:
                unit = thread_unit
            elif unit != thread_unit:
                raise EvidenceFormatError(
                    "the profile's threads measure different units",
                    "pass the file samply wrote, unedited",
                )
        measured_at, processes = self._metadata(threads)
        return ProfileRun(
            frames=tuple(frames),
            stacks=tally.stacks(),
            unit=unit or "samples",
            value_kind="cpu",
            tool_name="samply",
            skipped=skipped,
            measured_at=measured_at,
            processes=processes,
        )

    def _read_thread(
        self,
        thread: dict[str, Any],
        frames: list[ProfileFrame],
        frame_ids: dict[ProfileFrame, int],
        tally: StackTally,
        skipped: dict[str, int],
    ) -> str:
        """Tally one thread's samples into the run; returns its weight unit."""
        tables = self.shared if self.shared is not None else _Tables(thread)
        unit = _thread_unit(thread)
        samples = _columns(thread.get("samples"))
        weights = samples.get("weight")
        for i, stack_at in enumerate(samples.get("stack") or []):
            weight = _weight(_at(weights, i)) if weights is not None else 1.0
            if weight is None:
                skipped["bad_sample"] = skipped.get("bad_sample", 0) + 1
                continue
            if stack_at is None:
                # An empty stack is a sample all the same: it counts in the total.
                tally.add((), weight, _count(weight, unit))
                continue
            local = tables.stack_frames(stack_at) if _whole(stack_at) else None
            if local is None:
                skipped["bad_sample"] = skipped.get("bad_sample", 0) + 1
                continue
            tally.add(
                _intern_frames(tables, local, frames, frame_ids, skipped),
                weight,
                _count(weight, unit),
            )
        return unit

    def _metadata(self, threads: list[dict[str, Any]]) -> tuple[datetime | None, int | None]:
        """When the profile was measured, and how many processes it spans."""
        meta = self.doc.get("meta") if isinstance(self.doc.get("meta"), dict) else {}
        return _measured_at(meta), _process_count(threads)


def _thread_unit(thread: dict[str, Any]) -> str:
    weight_type = _weight_type(thread)
    if weight_type == "bytes":
        raise EvidenceFormatError(
            "this samply profile weighs allocations in bytes, not time",
            "record a CPU profile: samply record --save-only "
            "--unstable-presymbolicate -o profile.json.gz <command>",
        )
    return "ms" if weight_type == "tracing-ms" else "samples"


def _intern_frames(
    tables: _Tables,
    local: list[int],
    frames: list[ProfileFrame],
    frame_ids: dict[ProfileFrame, int],
    skipped: dict[str, int],
) -> tuple[int, ...]:
    """One stack's frames as run-wide frame ids, interning new frames."""
    global_frames = []
    for frame_at in local:
        frame = tables.frame(frame_at)
        if frame is None:
            skipped["bad_frame"] = skipped.get("bad_frame", 0) + 1
            frame = ProfileFrame(path="", line=0, language="unknown")
        if frame not in frame_ids:
            frame_ids[frame] = len(frames)
            frames.append(frame)
        global_frames.append(frame_ids[frame])
    return tuple(global_frames)


def _measured_at(meta: dict[str, Any]) -> datetime | None:
    start = meta.get("startTime")
    return epoch_time(int(start * 1_000_000)) if _number(start) else None


def _process_count(threads: list[dict[str, Any]]) -> int | None:
    pids = [_pid(t.get("pid")) for t in threads]
    if not threads or any(pid is None for pid in pids):
        return None
    return len(set(pids))


def _pid(value: Any) -> str | None:
    """A thread's pid, written as a JSON integer or a string."""
    if _whole(value):
        return str(value)
    return value if isinstance(value, str) and value else None


def _columns(table: Any) -> dict[str, list[Any]]:
    """A table as columns, from either the columnar or the schema/data shape."""
    if not isinstance(table, dict):
        return {}
    schema, data = table.get("schema"), table.get("data")
    if isinstance(schema, dict) and isinstance(data, list):
        return {
            name: [
                row[at] if isinstance(row, list) and _whole(at) and at < len(row) else None
                for row in data
            ]
            for name, at in schema.items()
        }
    return {name: value for name, value in table.items() if isinstance(value, list)}


def _weight_type(thread: dict[str, Any]) -> str:
    samples = thread.get("samples")
    kind = samples.get("weightType") if isinstance(samples, dict) else None
    return kind if isinstance(kind, str) else "samples"


def _count(weight: float, unit: str) -> int:
    # A sample-count weight is the count; a timed entry is one sample.
    return round(weight) if unit == "samples" else 1


def _gated(columns: dict[str, list[Any]], name: str, index: int, flag: int) -> int | None:
    """A positive column value, honouring the flags column when one is written."""
    flags = _at(columns.get("flags"), index)
    if _whole(flags) and not flags & flag:
        return None
    value = _at(columns.get(name), index)
    return value if _whole(value) and value > 0 else None


def _at(column: list[Any] | None, index: int) -> Any:
    return column[index] if column is not None and 0 <= index < len(column) else None


def _whole(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _number(value: Any) -> bool:
    """A finite number; JSON's NaN and Infinity are not."""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _weight(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) and value >= 0 else None


__all__ = ["read", "sniff"]
