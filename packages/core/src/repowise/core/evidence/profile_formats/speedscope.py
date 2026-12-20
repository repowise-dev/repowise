"""Speedscope JSON (``speedscope.app/file-format-schema.json``): sampled and evented profiles.

pyinstrument (``-r speedscope``) writes one evented profile, dotnet-trace
(``--format Speedscope``) one evented profile per thread whose intervals are
runs of its 1 ms samples, so their counts follow from their lengths, and the recipe
``evidence setup`` prints writes one sampled profile from pyinstrument's own
samples; both carry the function's first line; py-spy (``--format speedscope``) writes
one sampled profile per thread whose frames carry the executing line. Every
profile in the file is merged into one run. Frame names are what the tool
wrote (a Python ``co_qualname`` or ``co_name``), and ``col``, when present,
is the 1-based column of a JavaScript function's start. ``testsFailed``,
a key outside the schema that repowise's own test-suite recipe writes, is
how many tests failed in the profiled run. pyinstrument's own renderer names
the file after the program it ran (:func:`_program_command`), the one format
here that keeps the command line.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Callable, Iterator
from json.decoder import scanstring
from typing import Any

from repowise.core.frame_resolver import ProfileFrame, parse_clr_frame

from ..format_v1 import EvidenceFormatError
from .model import ProfileRun, StackTally, frame_language

#: Speedscope ``unit`` -> the evidence unit. ``none`` means weights count samples.
_UNITS = {
    "none": "samples",
    "nanoseconds": "ns",
    "microseconds": "us",
    "milliseconds": "ms",
    "seconds": "s",
}
#: dotnet-trace's exporter: its EventPipe sampler stops every managed thread
#: once a millisecond, waiting ones included, and the evented export it writes
#: keeps each run of samples as an interval in milliseconds.
_TRACE_EVENT = "Microsoft.Diagnostics.Tracing.TraceEvent"
#: Exporters known to time wall-clock: pyinstrument samples the wall clock, and
#: dotnet-trace samples every managed thread, waiting ones included.
_WALL_CLOCK_TOOLS = frozenset({"pyinstrument", _TRACE_EVENT})
#: The ``$schema`` key every speedscope file carries.
_SCHEMA_RE = re.compile(
    rb'"\$schema"\s*:\s*"https?://(?:www\.)?speedscope\.app/file-format-schema\.json"'
)


def sniff(head: bytes) -> bool:
    # Anchored on the schema key, so another JSON format that only mentions
    # speedscope (a test id, a commit message) is not claimed, and the order
    # JSON formats are sniffed in does not decide between them.
    text = head.lstrip(b"\xef\xbb\xbf").lstrip()
    return text.startswith(b"{") and _SCHEMA_RE.search(text) is not None


#: The ``exporter`` key dotnet-trace (TraceEvent) writes first in its export:
#: anchored there, so an exporter named inside another object does not count.
_DOTNET_TRACE_RE = re.compile(
    rb'\{\s*"exporter"\s*:\s*"Microsoft\.Diagnostics\.Tracing\.TraceEvent[@"]'
)


def dotnet_trace(head: bytes) -> bool:
    """Whether *head* opens a dotnet-trace speedscope export."""
    text = head.lstrip(b"\xef\xbb\xbf").lstrip()
    return sniff(head) and _DOTNET_TRACE_RE.match(text) is not None


def read(data: bytes) -> ProfileRun:
    doc = _document(data)
    frames = tuple(_frame(raw) for raw in doc["shared"]["frames"])
    profiles = [p for p in doc["profiles"] if isinstance(p, dict)]
    units = {p.get("unit") for p in profiles}
    if len(units) != 1 or next(iter(units)) not in _UNITS:
        raise EvidenceFormatError(
            f"profiles measure {sorted(map(str, units))}, not one time or sample unit",
            "export a CPU or wall-clock profile; memory profiles (bytes) are not read",
        )
    unit = next(iter(units))
    tally = StackTally()
    skipped: dict[str, int] = {}
    tool, version = _exporter(doc.get("exporter"))
    # Ceiling: the sampler's default 1 ms period; one changed with the
    # provider's own setting would count its samples wrong by that factor.
    per_ms = tool == _TRACE_EVENT and unit == "milliseconds"
    count = 0
    spans = []
    for profile in profiles:
        if profile.get("type") == "sampled":
            _sampled(profile, len(frames), tally, skipped, timed=unit != "none")
        elif profile.get("type") == "evented":
            _evented(profile, len(frames), tally, skipped, per_ms=per_ms)
        else:
            skipped["unknown_profile_type"] = skipped.get("unknown_profile_type", 0) + 1
            continue
        count += 1
        if unit != "none" and (span := _span(profile)) is not None:
            spans.append(span)
    # merge_repeated_runs scales both weights and bounds to report an average.
    averaged = doc.get("repowiseAveraged") is True
    return ProfileRun(
        frames=frames,
        stacks=tally.stacks(),
        unit=_UNITS[unit],
        value_kind="wall" if tool in _WALL_CLOCK_TOOLS else None,
        tool_name=tool,
        tool_version=version,
        skipped=skipped,
        tests_failed=_count(doc.get("testsFailed")),
        command=_program_command(tool, doc.get("name")),
        processes=_processes(profiles),
        profile_count=None if averaged else count,
        longest_profile_span=max(spans, default=None) if not averaged and len(spans) == count else None,
    )


def _span(profile: dict[str, Any]) -> float | None:
    """Only explicit bounds describe the profile's span, even for evented data."""
    try:
        start = _weight(profile.get("startValue"))
        end = _weight(profile.get("endValue"))
    except OverflowError:  # JSON integers can exceed the range of a float.
        return None
    return end - start if start is not None and end is not None and end >= start else None


#: A file at least this large has its events read one at a time; a smaller one
#: is read whole, which is about 3 times faster and peaks at 5 to 7 times the file.
STREAM_FROM_BYTES = 32 * 1024 * 1024


#: py-spy's name for a thread's profile: ``Process <pid> Thread <tid> "<name>"``.
_SPY_THREAD = re.compile(r"Process (\d+) Thread \d+")


def _processes(profiles: list[dict[str, Any]]) -> int | None:
    """How many processes the profiles sampled, when every one names its process
    (py-spy's :data:`_SPY_THREAD`); None otherwise."""
    pids = [_SPY_THREAD.match(str(p.get("name") or "")) for p in profiles]
    if not pids or any(m is None for m in pids):
        return None
    return len({m.group(1) for m in pids if m is not None})


def _document(data: bytes) -> dict[str, Any]:
    try:
        text = data.decode("utf-8-sig")
        doc = _parse(text) if len(data) >= STREAM_FROM_BYTES else json.loads(text)
    except (UnicodeDecodeError, ValueError, IndexError):
        doc = None
    shared = doc.get("shared") if isinstance(doc, dict) else None
    if (
        not isinstance(shared, dict)
        or not isinstance(shared.get("frames"), list)
        or not isinstance(doc.get("profiles"), list)
    ):
        raise EvidenceFormatError(
            "not a speedscope file: no shared.frames and profiles",
            "write the profile with the tool's speedscope output, unedited",
        )
    return doc


_DECODER = json.JSONDecoder()
_WS = re.compile(r"[ \t\n\r]*")


class _Events:
    """A profile's ``events`` array, decoded one event at a time as it is iterated.

    A dotnet-trace export of a busy server holds millions of events (174 MB
    for two minutes); decoding them all at once takes about 7 times the file
    in memory, one at a time the text alone. Ceiling: the text is one ``str``,
    so a file with a character outside Latin-1 takes 2 or 4 bytes a character.
    """

    def __init__(self, text: str, start: int) -> None:
        self.text, self.start = text, start

    def __iter__(self) -> Iterator[Any]:
        return _array(self.text, self.start, _DECODER.raw_decode, [0])


def _parse(text: str) -> Any:
    """*text* as JSON, with each profile's ``events`` array left as :class:`_Events`.

    Raises ``ValueError`` or ``IndexError`` where ``json.loads`` raises.
    """

    def profile_member(key: str, pos: int) -> tuple[Any, int]:
        if key == "events" and text[pos] == "[":
            end = [0]
            for _ in _array(text, pos, _DECODER.raw_decode, end):
                pass  # checked and passed over now, decoded again as it is read
            return _Events(text, pos), end[0]
        return _DECODER.raw_decode(text, pos)

    def profile(text: str, pos: int) -> tuple[Any, int]:
        if text[pos] == "{":
            return _object(text, pos, profile_member)
        return _DECODER.raw_decode(text, pos)

    def top_member(key: str, pos: int) -> tuple[Any, int]:
        if key == "profiles" and text[pos] == "[":
            end = [0]
            return list(_array(text, pos, profile, end)), end[0]
        return _DECODER.raw_decode(text, pos)

    pos = _skip(text, 0)
    if text[pos] == "{":
        doc, pos = _object(text, pos, top_member)
    else:
        doc, pos = _DECODER.raw_decode(text, pos)
    if _skip(text, pos) != len(text):
        raise ValueError("extra data after the document")
    return doc


def _skip(text: str, pos: int) -> int:
    found = _WS.match(text, pos)
    return found.end() if found else pos


def _object(
    text: str, pos: int, member: Callable[[str, int], tuple[Any, int]]
) -> tuple[dict[str, Any], int]:
    """The object opening at *pos* and the index past it, each value read by *member*."""
    out: dict[str, Any] = {}
    pos = _skip(text, pos + 1)
    if text[pos] == "}":
        return out, pos + 1
    while True:
        if text[pos] != '"':
            raise ValueError(f"expected a key at {pos}")
        key, pos = scanstring(text, pos + 1)
        pos = _skip(text, pos)
        if text[pos] != ":":
            raise ValueError(f"expected ':' at {pos}")
        out[key], pos = member(key, _skip(text, pos + 1))
        pos = _skip(text, pos)
        if text[pos] == "}":
            return out, pos + 1
        if text[pos] != ",":
            raise ValueError(f"expected ',' or '}}' at {pos}")
        pos = _skip(text, pos + 1)


def _array(
    text: str, pos: int, element: Callable[[str, int], tuple[Any, int]], end: list[int]
) -> Iterator[Any]:
    """Each value of the array opening at *pos*, read by *element*; ``end[0]`` is set past it."""
    pos = _skip(text, pos + 1)
    if text[pos] == "]":
        end[0] = pos + 1
        return
    while True:
        value, pos = element(text, _skip(text, pos))
        yield value
        pos = _skip(text, pos)
        if text[pos] == "]":
            end[0] = pos + 1
            return
        if text[pos] != ",":
            raise ValueError(f"expected ',' or ']' at {pos}")
        pos += 1


def _frame(raw: Any) -> ProfileFrame:
    raw = raw if isinstance(raw, dict) else {}
    path = raw.get("file") if isinstance(raw.get("file"), str) else ""
    line, col = raw.get("line"), raw.get("col")
    function = raw.get("name") if isinstance(raw.get("name"), str) else ""
    language = frame_language(path)
    if language == "unknown" and parse_clr_frame(function):
        # dotnet-trace writes no file: ``Calc!Shop.Billing.Cart.Total(int32)``.
        language = "csharp"
    return ProfileFrame(
        path=path,
        line=line if _whole(line) else 0,
        language=language,
        function=function,
        column=col if _whole(col) else None,
    )


def _whole(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _count(value: Any) -> int | None:
    """A whole count of zero or more, else None."""
    return value if _whole(value) and value >= 0 else None


def _weight(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) and value >= 0 else None


def _stack(raw: Any, n_frames: int) -> tuple[int, ...] | None:
    if not isinstance(raw, list) or not all(_whole(i) and 0 <= i < n_frames for i in raw):
        return None
    return tuple(raw)


def _sampled(
    profile: dict[str, Any],
    n_frames: int,
    tally: StackTally,
    skipped: dict[str, int],
    *,
    timed: bool,
) -> None:
    samples = profile.get("samples") if isinstance(profile.get("samples"), list) else []
    weights = profile.get("weights")
    if not isinstance(weights, list) or len(weights) != len(samples):
        if timed:
            # Without a weight per sample a time unit says nothing about any sample.
            raise EvidenceFormatError(
                "a sampled profile in a time unit has no weight for every sample",
                "write the profile with the tool's speedscope output, unedited",
            )
        weights = [1] * len(samples)
    for raw, raw_weight in zip(samples, weights, strict=True):
        stack, weight = _stack(raw, n_frames), _weight(raw_weight)
        if stack is None or weight is None:
            skipped["bad_sample"] = skipped.get("bad_sample", 0) + 1
            continue
        # An empty stack is a sample all the same: it counts in the run's total.
        # Unit "none" weights are sample counts already.
        tally.add(stack, weight, 1 if timed else round(weight))


def _evented(
    profile: dict[str, Any],
    n_frames: int,
    tally: StackTally,
    skipped: dict[str, int],
    *,
    per_ms: bool = False,
) -> None:
    """Each interval between two events is time spent on the stack open during it.

    *per_ms*: a sampler that took one sample a millisecond made the intervals,
    so the thread's intervals hold one sample per millisecond between them:
    each gets the samples its end adds to the thread's rounded running total,
    so a short interval between samples counts none and the thread's count
    is its time in whole milliseconds. Otherwise an evented profile counts none.
    """
    events = profile.get("events") if isinstance(profile.get("events"), (list, _Events)) else []
    open_frames: list[int] = []
    last: float | None = None
    counted = 0.0
    for raw in events:
        event = _event(raw, n_frames)
        if event is None:
            skipped["bad_event"] = skipped.get("bad_event", 0) + 1
            continue
        kind, at, frame = event
        if last is not None and at > last and open_frames:
            span = at - last
            samples = round(counted + span) - round(counted) if per_ms else None
            counted += span
            tally.add(tuple(open_frames), span, samples=samples)
        last = at if last is None else max(last, at)
        if not _apply(open_frames, kind, frame):
            skipped["bad_event"] = skipped.get("bad_event", 0) + 1


def _event(raw: Any, n_frames: int) -> tuple[str, float, int] | None:
    """``(type, at, frame)`` of a well-formed event, else None."""
    if not isinstance(raw, dict):
        return None
    at, frame = _weight(raw.get("at")), raw.get("frame")
    if at is None or not (_whole(frame) and 0 <= frame < n_frames):
        return None
    return str(raw.get("type")), at, frame


def _apply(open_frames: list[int], kind: str, frame: int) -> bool:
    """Open or close *frame*; False when the event is neither a valid open nor close."""
    if kind == "O":
        open_frames.append(frame)
        return True
    if kind == "C" and frame in open_frames:
        # Close the frame and anything left open above it.
        del open_frames[len(open_frames) - 1 - open_frames[::-1].index(frame) :]
        return True
    return False


#: pyinstrument's file name for a run of its command line (``--target-description``
#: left at ``Program: {args}``): ``CPU profile for 'Program: app.py --fast' at 2026-12-05T10-00-00``.
_PYINSTRUMENT_PROGRAM = re.compile(
    r"CPU profile for 'Program: (.+)' at \d{4}-\d\d-\d\dT\d\d-\d\d-\d\d"
)
#: An argument every shell reads as written; pyinstrument joins the arguments
#: with spaces, so any quoting they had is lost.
_PLAIN_ARG = re.compile(r"[\w./\\:=,+-]+")


def _program_command(tool: str | None, name: Any) -> str | None:
    """The command line pyinstrument ran, from the file's name: ``python
    <script> <args>`` for a script it ran by path.

    ``pyinstrument -m pkg``, ``-c`` and ``--from-path prog`` all write
    ``Program: <name> <args>`` without saying which ran, so only a first word
    naming a ``.py`` file gives a command. The arguments are joined with
    spaces, so ``a "b c"`` and ``a b c`` read alike: only a script with at most
    one argument is unambiguous. None for any other tool, a custom
    description, more arguments, or an argument a shell would read
    differently. Ceiling: the interpreter is ``python``.
    """
    if tool != "pyinstrument" or not isinstance(name, str):
        return None
    found = _PYINSTRUMENT_PROGRAM.fullmatch(name)
    words = found.group(1).split(" ") if found else []
    if not 1 <= len(words) <= 2 or not words[0].lower().endswith(".py"):
        return None
    return "python " + " ".join(words) if all(_PLAIN_ARG.fullmatch(w) for w in words) else None


def _exporter(raw: Any) -> tuple[str | None, str | None]:
    """``py-spy@0.4.3`` -> ``("py-spy", "0.4.3")``; a bare name has no version."""
    if not isinstance(raw, str) or not raw.strip():
        return None, None
    name, _, version = raw.strip().partition("@")
    return name or None, version or None


__all__ = ["dotnet_trace", "read", "sniff"]
