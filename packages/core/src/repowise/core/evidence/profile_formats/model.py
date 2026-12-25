"""What a profile reader hands the converter: frames and weighted stacks, nothing joined."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, cast

from repowise.core.ingestion.languages.registry import REGISTRY

if TYPE_CHECKING:
    from repowise.core.frame_resolver import FrameLanguage, ProfileFrame

#: How much of the file a sniffer sees.
SNIFF_BYTES = 4096
MAX_SNIFF_BYTES = 64 * 1024
#: A recorded time before this is no wall-clock time (a zero, a clock counting from boot).
_EARLIEST = datetime(2000, 1, 1, tzinfo=UTC)
#: How far past now a recorded time may lie (another machine's clock skew); later is no run's.
_SKEW = timedelta(days=1)


def _plausible(at: datetime) -> datetime | None:
    return at if _EARLIEST <= at <= datetime.now(UTC) + _SKEW else None


def wall_time(value: Any, *, naive_is_utc: bool = False) -> datetime | None:
    """*value*, an ISO 8601 time a tool wrote into its file, in UTC; None unless it names an instant.

    A time without its UTC offset names none (pytest before 8 and Ant write
    local time, jest-junit and Gradle UTC, all without one), so it is None
    unless *naive_is_utc* says this tool always writes UTC.
    """
    if not isinstance(value, str):
        return None
    try:
        at = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    if at.tzinfo is None:
        if not naive_is_utc:
            return None
        at = at.replace(tzinfo=UTC)
    try:
        return _plausible(at.astimezone(UTC))
    except OverflowError:  # 9999-12-31T23:59:59-01:00 lies past datetime.max in UTC
        return None


def epoch_time(nanoseconds: int) -> datetime | None:
    """Unix-epoch *nanoseconds* as a UTC time; None for a zero or a clock that is not the wall's."""
    seconds, nanos = divmod(nanoseconds, 1_000_000_000)
    try:
        at = datetime.fromtimestamp(seconds, UTC).replace(microsecond=nanos // 1000)
    except (OverflowError, OSError, ValueError):
        return None
    return _plausible(at)


@dataclass(frozen=True)
class Stack:
    """One distinct call stack and what the run spent on it."""

    #: Indices into :attr:`ProfileRun.frames`, root first, leaf last.
    frames: tuple[int, ...]
    #: Time or samples on this stack, in the run's unit.
    weight: float
    #: Samples taken on this stack; None when the format records durations only.
    samples: int | None
    #: Sampled while another profile of the same run was busy (merged V8
    #: profiles, :func:`~repowise.core.evidence.profile_convert.merge_runs`): a
    #: wait on this stack is on work the run holds elsewhere.
    handed: bool = False


@dataclass(frozen=True)
class ProfileRun:
    """A profile as its tool wrote it, before any frame is joined to the code."""

    frames: tuple[ProfileFrame, ...]
    stacks: tuple[Stack, ...]
    #: ``samples`` when weights count samples, else a time unit (``s``, ``ms``, ``us``, ``ns``).
    unit: str
    #: ``cpu`` or ``wall`` when the tool says; None leaves it to the caller.
    value_kind: str | None = None
    tool_name: str | None = None
    tool_version: str | None = None
    #: Records the reader could not use, by reason (a malformed line).
    skipped: dict[str, int] = field(default_factory=dict)
    #: Tests that failed in a profiled test suite, when the profile says.
    tests_failed: int | None = None
    #: The command line that ran, when the profile says (pyinstrument's own speedscope file).
    command: str | None = None
    ordering_only: bool = False
    #: When the run started, when the file records it as a wall-clock time (pprof ``time_nanos``).
    measured_at: datetime | None = None
    #: How many processes the file sampled, when it names them (py-spy's speedscope
    #: ``Process <pid> Thread <tid>``); None when it does not say.
    processes: int | None = None
    #: Each sample's stack, start and weight, in microseconds on the runtime's
    #: monotonic clock: V8 profiles only, whose processes and worker threads on
    #: one machine share that clock. Empty for other formats and after a merge.
    timeline: tuple[tuple[tuple[int, ...], float, float], ...] = ()
    #: Speedscope profiles (several may share a process) and the longest
    #: declared span in this run's unit, known only if every profile is timed.
    profile_count: int | None = None
    longest_profile_span: float | None = None


class StackTally:
    """Weights per distinct stack, merged as a reader walks its samples."""

    def __init__(self) -> None:
        # Keyed by the frames and :attr:`Stack.handed`.
        self._weights: dict[tuple[tuple[int, ...], bool], float] = {}
        self._samples: Counter[tuple[tuple[int, ...], bool]] = Counter()
        #: Stacks some weight reached without a sample count (an evented profile).
        self._uncounted: set[tuple[tuple[int, ...], bool]] = set()

    def add(
        self, frames: tuple[int, ...], weight: float, samples: int | None = 1, *, handed: bool = False
    ) -> None:
        key = (frames, handed)
        self._weights[key] = self._weights.get(key, 0.0) + weight
        if samples is None:
            self._uncounted.add(key)
        else:
            self._samples[key] += samples

    def stacks(self) -> tuple[Stack, ...]:
        """The merged stacks; a stack's sample count is None once any of its weight had none."""
        return tuple(
            Stack(key[0], weight, None if key in self._uncounted else self._samples[key], key[1])
            for key, weight in self._weights.items()
        )


def frame_language(path: str, function: str = "") -> FrameLanguage:
    """The language a frame's file is written in, from its extension.

    Answered by the language registry; ``unknown`` for a file with no
    extension (a runtime frame such as ``<built-in>``). A frame with no such
    file whose *function* reads as a JVM ``class.method``
    (:func:`~repowise.core.frame_resolver.parse_jvm_frame`) is ``java``: a JVM
    profile names classes, not files. One that reads as a .NET
    ``Module!Namespace.Type.Method(args)``
    (:func:`~repowise.core.frame_resolver.parse_clr_frame`), as ``dotnet-trace``
    writes it, is ``csharp``. One with a ``::`` scope (``ns::Class::method``, a
    collapsed C++ stack) is ``cpp``, placed by name at conversion
    (:func:`~repowise.core.frame_resolver.place_cpp_frames`). Any language but the ten
    :func:`~repowise.core.frame_resolver.resolve_frames` checks (Go, Python,
    JavaScript, Java, Kotlin, Rust, Pascal, C#, C and C++) is skipped there as
    ``unsupported_language``.
    """
    from repowise.core.frame_resolver import parse_clr_frame, parse_jvm_frame

    name = path.replace("\\", "/").rsplit("/", 1)[-1]
    dot = name.rfind(".")
    tag = REGISTRY.from_extension(name[dot:].lower()) if dot > 0 else "unknown"
    # Only a frame with no file of its own (empty, or a bare ``Cache.java``): an
    # extensionless script's ``App.run`` keeps its own language.
    if tag == "unknown" and function and "/" not in path.replace("\\", "/"):
        if parse_clr_frame(function):
            tag = "csharp"
        elif "::" in function:
            tag = "cpp"  # ``ns::Class::method``; a JVM name never holds ``::``
        elif parse_jvm_frame(function):
            tag = "java"
    return cast("FrameLanguage", tag)


__all__ = [
    "SNIFF_BYTES",
    "ProfileRun",
    "Stack",
    "StackTally",
    "epoch_time",
    "frame_language",
    "wall_time",
]
