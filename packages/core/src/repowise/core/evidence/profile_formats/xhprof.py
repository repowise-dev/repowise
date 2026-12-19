"""XHProf profiles of PHP code (``tideways_xhprof_disable()``, PECL ``xhprof``).

XHProf is a deterministic tracer, like cProfile: it hooks every function
call, so its durations are distorted by the tracing itself and the run gives
an ordering of functions, never a share of the run (``ordering_only``). Call
counts (``ct``) are exact.

The output has edges, not stacks: a map of ``"parent==>child"`` to the
child's inclusive wall time under that parent (``wt``, microseconds), plus a
``main()`` root entry for the whole run. A function's self time is its
inclusive time (the sum of its incoming edges) less its outgoing edges,
apportioned over its callers by each edge's share of the inclusive time, the
way :mod:`.pstats` apportions a caller's share. Names carry no file
(``App\\Cart::total``); placement on an indexed file is
:func:`repowise.core.frame_resolver.place_php_frames`, and a name no indexed
class or function spells exactly stays unplaced and counted.

Both spellings of the map are read: the JSON of ``json_encode(...)`` and
PHP's ``serialize(...)`` array, the two ways the disabling call's return value
is usually written to a file.
"""

from __future__ import annotations

import json
from typing import Any

from repowise.core.frame_resolver import ProfileFrame

from ..format_v1 import EvidenceFormatError
from .model import ProfileRun, StackTally

#: Maximum allowed file size for an XHProf dump (50 MB, as pstats).
MAX_BYTES = 50 * 1024 * 1024
_ROOT = "main()"
_EDGE = "==>"
_HINT = "write the profile with json_encode(tideways_xhprof_disable()) or serialize(...)"


def sniff(head: bytes) -> bool:
    """Whether *head* begins an XHProf map: JSON or ``serialize()`` holding ``main()``."""
    text = head.lstrip(b"\xef\xbb\xbf \t\r\n")
    if text.startswith(b"{"):
        return b'"main()"' in head and b'"ct"' in head
    return text.startswith(b"a:") and b'"main()"' in head


def _refuse(reason: str) -> EvidenceFormatError:
    return EvidenceFormatError(reason, _HINT)


def _parse_serialized(data: bytes) -> Any:
    """The ``serialize()`` subset an XHProf map uses: arrays, strings, ints, doubles.

    Parsed, never evaluated: a profile is a file someone else's run wrote.
    Anything outside the subset (objects, references) refuses the file.
    """
    pos = 0

    def take(marker: bytes) -> None:
        nonlocal pos
        if data[pos : pos + len(marker)] != marker:
            raise _refuse("not a readable XHProf serialize() array")
        pos += len(marker)

    def number(end: bytes) -> bytes:
        nonlocal pos
        cut = data.find(end, pos)
        if cut < 0:
            raise _refuse("not a readable XHProf serialize() array")
        raw, pos = data[pos:cut], cut + len(end)
        return raw

    def value(depth: int) -> Any:
        nonlocal pos
        if depth > 8 or pos >= len(data):
            raise _refuse("not a readable XHProf serialize() array")
        tag = data[pos : pos + 1]
        if tag == b"a":
            take(b"a:")
            count = int(number(b":{"))
            out: dict[Any, Any] = {}
            for _ in range(count):
                key = value(depth + 1)
                out[key] = value(depth + 1)
            take(b"}")
            return out
        if tag == b"s":
            take(b"s:")
            length = int(number(b':"'))
            raw = data[pos : pos + length]
            if len(raw) != length:
                raise _refuse("not a readable XHProf serialize() array")
            pos += length
            take(b'";')
            return raw.decode("utf-8", "surrogateescape")
        if tag == b"i":
            take(b"i:")
            return int(number(b";"))
        if tag == b"d":
            take(b"d:")
            return float(number(b";"))
        raise _refuse("not a readable XHProf serialize() array")

    try:
        out = value(0)
    except (ValueError, OverflowError):
        raise _refuse("not a readable XHProf serialize() array") from None
    if data[pos:].strip():
        raise _refuse("not a readable XHProf serialize() array")
    return out


def _parse(data: bytes) -> dict[str, Any]:
    if len(data) > MAX_BYTES:
        mb = len(data) / (1024 * 1024)
        cap = MAX_BYTES // (1024 * 1024)
        raise EvidenceFormatError(
            f"XHProf file is {mb:.1f} MB, over the cap ({cap} MB)",
            "pass a smaller profile or raise the limit",
        )
    text = data.lstrip(b"\xef\xbb\xbf \t\r\n")
    if text.startswith(b"a:"):
        raw = _parse_serialized(text)
    else:
        try:
            raw = json.loads(data)
        except (ValueError, UnicodeDecodeError):
            raise _refuse("not a readable XHProf profile") from None
    if not isinstance(raw, dict) or _ROOT not in raw:
        raise _refuse("the file is not XHProf data: no main() entry")
    return raw


def _counters(entry: Any) -> tuple[int, float] | None:
    """An entry's ``(ct, wt)``, or None when it does not spell them."""
    if not isinstance(entry, dict):
        return None
    ct, wt = entry.get("ct"), entry.get("wt")
    if isinstance(ct, bool) or isinstance(wt, bool):
        return None
    if not isinstance(ct, (int, float)) or not isinstance(wt, (int, float)):
        return None
    if ct < 0 or wt < 0:
        return None
    return int(ct), float(wt)


def read(data: bytes) -> ProfileRun:
    """Read bytes of an XHProf map into a :class:`ProfileRun`."""
    raw = _parse(data)
    # name -> (calls, inclusive wt); edges parent -> [(child, ct, wt)].
    calls: dict[str, int] = {}
    inclusive: dict[str, float] = {}
    outgoing: dict[str, float] = {}
    parents: dict[str, list[tuple[str, float]]] = {}
    order: list[str] = []
    skipped: dict[str, int] = {}

    def note(name: str) -> None:
        if name not in calls:
            calls[name] = 0
            inclusive[name] = 0.0
            outgoing[name] = 0.0
            parents[name] = []
            order.append(name)

    for key, entry in raw.items():
        counters = _counters(entry)
        if not isinstance(key, str) or counters is None:
            skipped["malformed_entry"] = skipped.get("malformed_entry", 0) + 1
            continue
        ct, wt = counters
        if _EDGE in key:
            parent, _, child = key.partition(_EDGE)
            if not parent or not child:
                skipped["malformed_entry"] = skipped.get("malformed_entry", 0) + 1
                continue
            note(parent)
            note(child)
            calls[child] += ct
            inclusive[child] += wt
            outgoing[parent] += wt
            parents[child].append((parent, wt))
        else:
            # The root entry (main()) carries the run's own inclusive time;
            # a bare function entry, which some forks also write, its total.
            note(key)
            calls[key] = max(calls[key], ct)
            inclusive[key] = max(inclusive[key], wt)
    if _ROOT not in calls:
        raise _refuse("the file is not XHProf data: no main() entry")

    frames = tuple(
        ProfileFrame(path="", line=0, language="php", function=name, calls=calls[name])
        for name in order
    )
    index = {name: i for i, name in enumerate(order)}

    def chain(name: str) -> tuple[int, ...]:
        """The heaviest caller chain to *name*, root first, cycle-safe."""
        path = [name]
        seen = {name}
        while len(path) < 64:
            cands = [(wt, p) for p, wt in parents[path[-1]] if p not in seen]
            if not cands:
                break
            heaviest = max(cands)[1]
            seen.add(heaviest)
            path.append(heaviest)
        path.reverse()
        return tuple(index[n] for n in path)

    tally = StackTally()
    for name in order:
        self_time = max(0.0, inclusive[name] - outgoing[name])
        if self_time <= 0:
            continue
        edges = parents[name]
        total_edge = sum(wt for _, wt in edges)
        if not edges or total_edge <= 0:
            tally.add(chain(name), self_time, samples=None)
            continue
        for parent, wt in edges:
            share = self_time * wt / total_edge
            if share <= 0:
                continue
            stack = chain(parent)
            if not stack or stack[-1] != index[name]:
                stack = (*stack, index[name])
            tally.add(stack, share, samples=None)

    return ProfileRun(
        frames=frames,
        stacks=tally.stacks(),
        unit="us",
        value_kind="wall",
        tool_name="XHProf",
        ordering_only=True,
        skipped=skipped,
    )


__all__ = ["MAX_BYTES", "read", "sniff"]
