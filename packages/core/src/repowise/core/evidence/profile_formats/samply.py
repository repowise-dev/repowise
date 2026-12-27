"""samply (Firefox Profiler processed JSON, plain or ``.json.gz``).

``samply record --save-only -o profile.json.gz`` writes the Firefox Profiler
format: top-level ``meta`` and ``threads``, each thread carrying columnar
``samples``, ``stackTable``, ``frameTable`` and ``funcTable`` indexed into
``stringArray`` (or ``stringTable``). Every thread's weighted stacks merge into
one :class:`ProfileRun`, root first.

Frames with a file and line resolve directly; frames with no file whose name
carries ``::`` read as ``cpp`` and go through by-name placement; Rust frames
with a file and no line go through ``_rust_by_name``.
"""

from __future__ import annotations

import gzip
import json
import math
import re
import zlib
from typing import Any

from repowise.core.frame_resolver import ProfileFrame

from ..format_v1 import EvidenceFormatError
from .model import MAX_SNIFF_BYTES, ProfileRun, StackTally, epoch_time, frame_language

_GZIP_MAGIC = b"\x1f\x8b"
#: Firefox Profiler ``samples.weightType`` -> evidence unit.
_WEIGHT_UNITS = {"samples": "samples", "tracing-ms": "ms"}

_META_RE = re.compile(rb'"meta"\s*:\s*\{')
_THREADS_RE = re.compile(rb'"threads"\s*:\s*\[')
_FF_KEY_RE = re.compile(
    rb'"(?:preprocessedProfileVersion|stackTable|frameTable|funcTable|stringArray)"\s*:'
)


def sniff(head: bytes) -> bool:
    if head[:2] == _GZIP_MAGIC:
        try:
            head = zlib.decompressobj(wbits=31).decompress(head, MAX_SNIFF_BYTES)
        except zlib.error:
            return False
    text = head.lstrip(b"\xef\xbb\xbf").lstrip()
    return (
        text.startswith(b"{")
        and _META_RE.search(text) is not None
        and _THREADS_RE.search(text) is not None
        and _FF_KEY_RE.search(text) is not None
    )


def read(data: bytes) -> ProfileRun:
    if data[:2] == _GZIP_MAGIC:
        try:
            data = gzip.decompress(data)
        except (OSError, EOFError, zlib.error):
            raise EvidenceFormatError(
                "the gzipped samply profile is truncated or corrupt",
                "pass the file samply wrote, e.g. samply record --save-only -o profile.json.gz",
            ) from None
    doc = _document(data)
    meta = doc["meta"]
    threads = [t for t in doc["threads"] if isinstance(t, dict)]

    frames: list[ProfileFrame] = []
    frame_index: dict[tuple[str, int, str, str, int | None, int | None], int] = {}
    tally = StackTally()
    skipped: dict[str, int] = {}
    units: set[str] = set()

    for thread in threads:
        unit = _thread_unit(thread)
        units.add(unit)
        _read_thread(thread, frames, frame_index, tally, skipped, unit=unit)

    if len(units) > 1:
        raise EvidenceFormatError(
            f"threads measure {sorted(units)}, not one time or sample unit",
            "pass a single CPU or wall-clock samply profile",
        )
    unit = next(iter(units), "samples")
    return ProfileRun(
        frames=tuple(frames),
        stacks=tally.stacks(),
        unit=unit,
        tool_name=_tool_name(meta),
        skipped=skipped,
        measured_at=_start_time(meta.get("startTime")),
        processes=_processes(threads),
    )


def _document(data: bytes) -> dict[str, Any]:
    try:
        doc = json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError):
        doc = None
    if (
        not isinstance(doc, dict)
        or not isinstance(doc.get("meta"), dict)
        or not isinstance(doc.get("threads"), list)
    ):
        raise EvidenceFormatError(
            "not a samply/Firefox Profiler file: no meta object and threads array",
            "write the profile with samply record --save-only -o profile.json.gz",
        )
    return doc


def _thread_unit(thread: dict[str, Any]) -> str:
    samples = thread.get("samples") if isinstance(thread.get("samples"), dict) else {}
    raw_type = samples.get("weightType")
    weight_type = "samples" if raw_type is None else str(raw_type)
    unit = _WEIGHT_UNITS.get(weight_type)
    if unit is None:
        raise EvidenceFormatError(
            f"the profile measures {weight_type!r}, not samples or tracing-ms",
            "export a CPU or wall-clock profile; memory profiles (bytes) are not read",
        )
    return unit


def _read_thread(
    thread: dict[str, Any],
    frames: list[ProfileFrame],
    frame_index: dict[tuple[str, int, str, str, int | None, int | None], int],
    tally: StackTally,
    skipped: dict[str, int],
    *,
    unit: str,
) -> None:
    strings = _strings(thread)
    func_table = _table(thread, "funcTable")
    frame_table = _table(thread, "frameTable")
    stack_table = _table(thread, "stackTable")
    samples = _table(thread, "samples")

    n_funcs = _length(func_table, ("name",))
    n_frames = _length(frame_table, ("func",))
    n_stacks = _length(stack_table, ("frame",))
    n_samples = _length(samples, ("stack",))

    func_names = _col(func_table, "name")
    func_files = _col(func_table, "fileName")
    func_lines = _col(func_table, "lineNumber")

    frame_funcs = _col(frame_table, "func")
    frame_lines = _col(frame_table, "line")
    frame_cols = _col(frame_table, "column")

    stack_prefixes = _col(stack_table, "prefix")
    stack_frames = _col(stack_table, "frame")

    sample_stacks = _col(samples, "stack")
    raw_weights = samples.get("weight")
    timed = unit != "samples"
    if not isinstance(raw_weights, list) or len(raw_weights) < n_samples:
        if timed:
            raise EvidenceFormatError(
                "a tracing-ms samply profile has no weight for every sample",
                "write the profile with samply record --save-only -o profile.json.gz",
            )
        raw_weights = [1] * n_samples

    frame_map: dict[int, int] = {}
    stack_cache: dict[int, tuple[int, ...] | None] = {}

    def resolve_frame(fi: int) -> int | None:
        if fi in frame_map:
            return frame_map[fi]
        if not (0 <= fi < n_frames) or fi >= len(frame_funcs):
            return None
        fn = frame_funcs[fi]
        if not _whole(fn) or not (0 <= fn < n_funcs) or fn >= len(func_names):
            return None
        name = _str(strings, func_names[fn])
        path = _str(strings, func_files[fn] if fn < len(func_files) else None)
        f_line = _pos_int(frame_lines[fi] if fi < len(frame_lines) else None)
        fn_line = _pos_int(func_lines[fn] if fn < len(func_lines) else None)
        line = f_line if f_line is not None else (fn_line if fn_line is not None else 0)
        col = _pos_int(frame_cols[fi] if fi < len(frame_cols) else None)
        lang = frame_language(path, name)
        key = (path, line, lang, name, fn_line, col)
        idx = frame_index.get(key)
        if idx is None:
            idx = len(frames)
            frame_index[key] = idx
            frames.append(
                ProfileFrame(
                    path=path,
                    line=line,
                    language=lang,
                    function=name,
                    column=col,
                    start_line=fn_line,
                )
            )
        frame_map[fi] = idx
        return idx

    def resolve_stack(si: int) -> tuple[int, ...] | None:
        if si in stack_cache:
            return stack_cache[si]
        chain: list[int] = []
        seen: set[int] = set()
        cur: Any = si
        while cur is not None and cur != -1:
            if not _whole(cur) or not (0 <= cur < n_stacks) or cur in seen:
                stack_cache[si] = None
                return None
            seen.add(cur)
            if cur in stack_cache:
                cached = stack_cache[cur]
                if cached is None:
                    stack_cache[si] = None
                    return None
                chain.reverse()
                resolved = cached + tuple(chain)
                stack_cache[si] = resolved
                return resolved
            fi = stack_frames[cur] if cur < len(stack_frames) else None
            if not _whole(fi):
                stack_cache[si] = None
                return None
            mapped = resolve_frame(fi)
            if mapped is None:
                stack_cache[si] = None
                return None
            chain.append(mapped)
            cur = stack_prefixes[cur] if cur < len(stack_prefixes) else None
        chain.reverse()
        resolved = tuple(chain)
        stack_cache[si] = resolved
        return resolved

    for i in range(n_samples):
        weight = _weight(raw_weights[i])
        if weight is None:
            skipped["bad_sample"] = skipped.get("bad_sample", 0) + 1
            continue
        si = sample_stacks[i] if i < len(sample_stacks) else None
        if si is None or si == -1:
            tally.add((), weight, None if timed else round(weight))
            continue
        if not _whole(si):
            skipped["bad_sample"] = skipped.get("bad_sample", 0) + 1
            continue
        stack = resolve_stack(si)
        if stack is None:
            skipped["bad_sample"] = skipped.get("bad_sample", 0) + 1
            continue
        tally.add(stack, weight, None if timed else round(weight))


def _strings(thread: dict[str, Any]) -> list[Any]:
    for key in ("stringArray", "stringTable"):
        val = thread.get(key)
        if isinstance(val, list):
            return val
    return []


def _table(thread: dict[str, Any], key: str) -> dict[str, Any]:
    val = thread.get(key)
    return val if isinstance(val, dict) else {}


def _col(table: dict[str, Any], key: str) -> list[Any]:
    val = table.get(key)
    return val if isinstance(val, list) else []


def _length(table: dict[str, Any], fallback_keys: tuple[str, ...]) -> int:
    raw = table.get("length")
    if _whole(raw) and raw >= 0:
        return raw
    for key in fallback_keys:
        val = table.get(key)
        if isinstance(val, list):
            return len(val)
    return 0


def _str(strings: list[Any], idx: Any) -> str:
    if _whole(idx) and 0 <= idx < len(strings) and isinstance(strings[idx], str):
        return strings[idx]
    return ""


def _whole(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _pos_int(value: Any) -> int | None:
    return value if _whole(value) and value >= 1 else None


def _weight(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) and value >= 0 else None


def _tool_name(meta: dict[str, Any]) -> str:
    imported = meta.get("importedFrom")
    if isinstance(imported, str) and imported.strip():
        return imported.strip()
    return "samply"


def _start_time(raw: Any) -> Any:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    if not math.isfinite(raw) or raw <= 0:
        return None
    return epoch_time(round(raw * 1_000_000))


def _processes(threads: list[dict[str, Any]]) -> int | None:
    if not threads:
        return None
    pids: set[str] = set()
    for t in threads:
        pid = t.get("pid")
        if pid is None or pid == "":
            return None
        pids.add(str(pid))
    return len(pids)


__all__ = ["read", "sniff"]
