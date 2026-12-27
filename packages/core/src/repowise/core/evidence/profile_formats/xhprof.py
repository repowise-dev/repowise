"""PHP XHProf JSON profiles (``xhprof_disable()`` / ``tideways_xhprof_disable()``).

XHProf is a deterministic tracing profiler: its JSON object maps
``"parent==>child"`` edges (and the root ``"main()"``) to call counts
(``ct``), wall time (``wt``) and CPU time (``cpu``) in microseconds.
Because tracing overhead scales with call counts, durations are distorted.
An XHProf run therefore gives an ordering of functions with exact call
counts, never a share of the run (``ordering_only=True``).

Names carry no file path (e.g. ``App\\Cart::total`` or a bare function).
Frames are emitted with ``path=""``, ``line=0`` and ``language="php"``;
placement on indexed PHP files happens during conversion via
:func:`repowise.core.frame_resolver.place_php_frames`, skipping anything
that does not match exactly one indexed symbol.
"""

from __future__ import annotations

import json
import re
from typing import Any

from repowise.core.frame_resolver import ProfileFrame

from ..format_v1 import EvidenceFormatError
from .model import ProfileRun, StackTally

#: Maximum allowed file size for XHProf JSON dumps (50 MB).
MAX_BYTES = 50 * 1024 * 1024

_HINT = "write the profile with json_encode(xhprof_disable())"
_EDGE_SEP = "==>"
_RECURSION_RE = re.compile(r"@\d+$")
_SNIFF_ENTRY_RE = re.compile(
    r'"(?:main\(\)|[^"\\]*(?:\\.[^"\\]*)*==>[^"\\]*(?:\\.[^"\\]*)*)"\s*:\s*\{[^{}]*"ct"\s*:\s*\d+'
)
_SNIFF_TIME_RE = re.compile(r'"(?:wt|cpu)"\s*:\s*\d+(?:\.\d+)?')
_SNIFF_ANY_KEY_RE = re.compile(r'"([^"\\]*(?:\\.[^"\\]*)*)"\s*:\s*')


def _is_nonneg_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool) and val >= 0


def _is_nonneg_num(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and val >= 0


def _is_valid_edge_key(key: Any) -> bool:
    if not isinstance(key, str) or not key:
        return False
    if key == "main()":
        return True
    parts = key.split(_EDGE_SEP)
    return len(parts) == 2 and bool(parts[0]) and bool(parts[1])


def _is_valid_stats(val: Any) -> bool:
    if not isinstance(val, dict):
        return False
    if not _is_nonneg_int(val.get("ct")):
        return False
    has_wt = "wt" in val and _is_nonneg_num(val["wt"])
    has_cpu = "cpu" in val and _is_nonneg_num(val["cpu"])
    return has_wt or has_cpu


def _decode_head(head: bytes) -> str | None:
    if head.startswith(b"\xef\xbb\xbf"):
        head = head[3:]
    text = head.lstrip().decode("utf-8", errors="ignore")
    if not text.startswith("{"):
        return None
    return text


def sniff(head: bytes) -> bool:
    """Whether *head* begins with an XHProf JSON object mapping edges to ``ct``/``wt``/``cpu``."""
    text = _decode_head(head)
    if text is None:
        return False
    try:
        raw = json.loads(text)
    except json.JSONDecodeError:
        # Possibly truncated at SNIFF_BYTES: check that the leading key is an XHProf edge
        # and the object carries ``ct`` plus ``wt`` or ``cpu``.
        first_key = _SNIFF_ANY_KEY_RE.match(text[1:].lstrip())
        if first_key is None:
            return False
        key = first_key.group(1).replace("\\\\", "\\")
        if not _is_valid_edge_key(key):
            return False
        entry = _SNIFF_ENTRY_RE.search(text)
        return entry is not None and _SNIFF_TIME_RE.search(text[entry.start() :]) is not None
    if not isinstance(raw, dict) or not raw:
        return False
    return all(_is_valid_edge_key(k) and _is_valid_stats(v) for k, v in raw.items())


def _parse_xhprof(data: bytes) -> dict[str, dict[str, Any]]:
    if len(data) > MAX_BYTES:
        mb = len(data) / (1024 * 1024)
        cap = MAX_BYTES // (1024 * 1024)
        raise EvidenceFormatError(
            f"xhprof file is {mb:.1f} MB, over the cap ({cap} MB)",
            "pass a smaller profile or raise the limit",
        )
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    try:
        raw = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise EvidenceFormatError(f"not a readable xhprof JSON file ({exc})", _HINT) from None
    if not isinstance(raw, dict):
        raise EvidenceFormatError(
            "the JSON file is not xhprof data: expected an object mapping edges to stats",
            _HINT,
        )
    for key, val in raw.items():
        if not _is_valid_edge_key(key) or not _is_valid_stats(val):
            raise EvidenceFormatError(
                f"the JSON file is not xhprof data: invalid entry {key!r}",
                _HINT,
            )
    return raw


def _base_name(name: str) -> str:
    return _RECURSION_RE.sub("", name)


def _heaviest_caller_chain(
    func: str,
    callers: dict[str, dict[str, float]],
    frame_indices: dict[str, int],
) -> tuple[int, ...]:
    """Trace the heaviest caller chain back to root up to 64 frames."""
    chain = [frame_indices[func]]
    seen = {func}
    curr = func
    while len(chain) < 64:
        c_map = callers.get(curr)
        if not c_map:
            break
        candidates = [(c, w) for c, w in c_map.items() if c in frame_indices and c not in seen]
        if not candidates:
            break
        best = max(candidates, key=lambda kv: kv[1])[0]
        seen.add(best)
        chain.append(frame_indices[best])
        curr = best
    chain.reverse()
    return tuple(chain)


def read(data: bytes) -> ProfileRun:
    """Read bytes of an XHProf JSON dump into an ordering-only :class:`ProfileRun`."""
    raw = _parse_xhprof(data)
    if not raw:
        return ProfileRun(
            frames=(),
            stacks=(),
            unit="us",
            value_kind="wall",
            tool_name="xhprof",
            ordering_only=True,
        )

    use_wt = any("wt" in v and _is_nonneg_num(v["wt"]) for v in raw.values())
    metric = "wt" if use_wt else "cpu"

    calls: dict[str, int] = {}
    inclusive: dict[str, float] = {}
    outgoing: dict[str, float] = {}
    callers: dict[str, dict[str, float]] = {}
    order: list[str] = []
    seen_funcs: set[str] = set()

    def _touch(fn: str) -> None:
        if fn not in seen_funcs:
            seen_funcs.add(fn)
            order.append(fn)

    for key, stats in raw.items():
        ct = int(stats["ct"])
        weight = float(stats[metric]) if metric in stats and _is_nonneg_num(stats[metric]) else 0.0
        if key == "main()":
            fn = "main()"
            _touch(fn)
            calls[fn] = calls.get(fn, 0) + ct
            inclusive[fn] = inclusive.get(fn, 0.0) + weight
            continue
        raw_parent, raw_child = key.split(_EDGE_SEP)
        parent = _base_name(raw_parent)
        child = _base_name(raw_child)
        _touch(parent)
        _touch(child)
        calls[child] = calls.get(child, 0) + ct
        inclusive[child] = inclusive.get(child, 0.0) + weight
        outgoing[parent] = outgoing.get(parent, 0.0) + weight
        c_map = callers.setdefault(child, {})
        c_map[parent] = c_map.get(parent, 0.0) + weight

    frames = tuple(
        ProfileFrame(
            path="",
            line=0,
            language="php",
            function=fn,
            calls=calls.get(fn),
        )
        for fn in order
    )
    frame_indices = {fn: i for i, fn in enumerate(order)}

    tally = StackTally()
    for fn in order:
        self_time = max(0.0, inclusive.get(fn, 0.0) - outgoing.get(fn, 0.0))
        if self_time <= 0.0:
            continue
        f_idx = frame_indices[fn]
        c_map = callers.get(fn)
        if not c_map:
            tally.add((f_idx,), self_time, samples=None)
            continue
        total_w = sum(c_map.values())
        if total_w <= 0.0:
            tally.add((f_idx,), self_time, samples=None)
            continue
        for parent, w in c_map.items():
            if parent not in frame_indices or parent == fn:
                continue
            share = self_time * (w / total_w)
            chain = (*_heaviest_caller_chain(parent, callers, frame_indices), f_idx)
            tally.add(chain, share, samples=None)

    return ProfileRun(
        frames=frames,
        stacks=tally.stacks(),
        unit="us",
        value_kind="wall" if use_wt else "cpu",
        tool_name="xhprof",
        ordering_only=True,
    )


__all__ = ["MAX_BYTES", "read", "sniff"]
