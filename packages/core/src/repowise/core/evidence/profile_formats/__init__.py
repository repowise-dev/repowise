"""Input format registry: the tool outputs ``repowise evidence add`` converts.

:data:`profile_formats` is the one list of input formats, profiles and
benchmark results and test reports alike: detection, the CLI ``--input-format`` choice and
user-facing format lists all read it, the way the coverage ``PARSERS`` list
works for coverage reports. A format is a :class:`ProfileFormat`: a
``sniff`` over the file's first bytes and one reader. A profile's ``read``
turns the whole file into a :class:`ProfileRun` (frames and weighted
stacks, nothing joined); joining frames to code and writing the
``repowise-evidence-v1`` document is shared (:mod:`..profile_convert`). Any
other kind (benchmark results, test reports, a pg_stat_statements export, a
Micrometer Prometheus scrape) has ``to_v1`` instead, which writes the v1
document directly: its entries name their functions, and ingest joins
them. A format whose tool names a package rather than a file (Go) sets
``needs_checkout`` and gets the checkout the run used as a second argument;
every other ``to_v1`` takes the bytes alone. When the run was measured is
read from the file only where the tool records an instant: a profile's
``read`` puts it on the run (pprof ``time_nanos``), any other format's
``run_time`` returns it (a JUnit suite's ``timestamp`` with its offset). An
error format (Sentry events, OTLP traces and logs, any tracker's
``errors-export``) has ``read_errors``: the
whole file as an :class:`~.error_run.ErrorRun` (groups and raw frames,
nothing joined), joined by :mod:`..error_convert`. A new format is one module plus one
``register`` call below. A plugin adds one the same way from its
``register()``::

    from repowise.core.evidence.profile_formats import ProfileFormat, profile_formats

    profile_formats.register("myprof", ProfileFormat(sniff=my_sniff, read=my_read))

Sniffing reads content, never the file name, and takes the first format
that claims the file, built-in formats first. Readers take bytes, so a
binary format (a gzipped protobuf) needs no text decoding first.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from repowise.core.registry.plugins import SeamRegistry

from . import (
    benchmarkdotnet,
    collapsed,
    cpuprofile,
    criterion,
    errors_export,
    go_bench,
    go_test_json,
    google_benchmark,
    hyperfine,
    jest_json,
    jfr,
    junit,
    micrometer,
    otlp_json,
    pg_stat_statements,
    pprof,
    pstats,
    pytest_benchmark,
    samply,
    sentry,
    speedscope,
    vitest_bench,
)
from .error_run import ErrorRun
from .model import (
    MAX_SNIFF_BYTES,
    SNIFF_BYTES,
    ProfileRun,
    Stack,
    StackTally,
    frame_language,
)


@dataclass(frozen=True)
class ProfileFormat:
    """A format's sniffer and exactly one of its three readers.

    Readers raise ``EvidenceFormatError`` when the file cannot be read.
    """

    #: Whether a file starting with these bytes (BOM included) is this format.
    sniff: Callable[[bytes], bool]
    #: A profile: the whole file as a run, converted by :mod:`..profile_convert`.
    read: Callable[[bytes], ProfileRun] | None = None
    #: Any other kind: the whole file as a ``repowise-evidence-v1`` object.
    #: Called ``to_v1(data)``, or ``to_v1(data, checkout_root)`` with *needs_checkout*.
    to_v1: Callable[..., dict[str, Any]] | None = None
    #: ``to_v1`` also reads the checkout the run used (Go output names packages, not files).
    needs_checkout: bool = False
    #: Optional v1 reader with a local path, for formats with sibling metadata.
    to_v1_from_path: Callable[[bytes, Path], dict[str, Any]] | None = None
    #: A ``to_v1`` format's run time, in UTC, when the file records it as an
    #: instant (never a time without its zone, never the file's mtime); None otherwise.
    run_time: Callable[[bytes], datetime | None] | None = None
    #: An error format: the whole file as groups and raw frames, joined by :mod:`..error_convert`.
    read_errors: Callable[[bytes], ErrorRun] | None = None

    #: Maximum bytes supplied to this format's sniffer.
    max_sniff_bytes: int = SNIFF_BYTES

    def __post_init__(self) -> None:
        if sum(r is not None for r in (self.read, self.to_v1, self.read_errors)) != 1:
            raise ValueError("a format has exactly one of read, to_v1 and read_errors")
        if self.to_v1_from_path is not None and self.to_v1 is None:
            raise ValueError("a format with to_v1_from_path also needs to_v1")
        if self.run_time is not None and self.to_v1 is None:
            raise ValueError("a profile's time rides on its run (ProfileRun.measured_at)")

    def convert_to_v1(
        self, data: bytes, name: str | Path, checkout_root: Path | None = None
    ) -> dict[str, Any]:
        """Convert to v1, using the source path only for local files and the
        checkout only for a format that sets *needs_checkout*."""
        if self.to_v1_from_path is not None and isinstance(name, Path):
            return self.to_v1_from_path(data, name)
        assert self.to_v1 is not None
        if self.needs_checkout:
            return self.to_v1(data, checkout_root)
        return self.to_v1(data)


#: Format name -> format, in the order formats are sniffed and listed.
profile_formats: SeamRegistry[ProfileFormat] = SeamRegistry("profile-format")
profile_formats.register("speedscope", ProfileFormat(speedscope.sniff, speedscope.read))
profile_formats.register("pprof", ProfileFormat(pprof.sniff, pprof.read))
profile_formats.register("cpuprofile", ProfileFormat(cpuprofile.sniff, cpuprofile.read))
profile_formats.register(
    "samply",
    ProfileFormat(samply.sniff, read=samply.read, max_sniff_bytes=MAX_SNIFF_BYTES),
)
profile_formats.register(
    "pytest-benchmark",
    ProfileFormat(
        pytest_benchmark.sniff, to_v1=pytest_benchmark.to_v1, run_time=pytest_benchmark.run_time
    ),
)
# Before go-bench, which claims every test2json head: go-test-json declines a head that
# shows a benchmark run, and hands go-bench a file whose results come later.
profile_formats.register(
    "go-test-json",
    ProfileFormat(
        go_test_json.sniff, to_v1=go_test_json.to_v1, needs_checkout=True, run_time=go_bench.run_time
    ),
)
profile_formats.register(
    "go-bench",
    ProfileFormat(
        go_bench.sniff, to_v1=go_bench.to_v1, needs_checkout=True, run_time=go_bench.run_time
    ),
)
profile_formats.register("hyperfine", ProfileFormat(hyperfine.sniff, to_v1=hyperfine.to_v1))
profile_formats.register(
    "vitest-bench", ProfileFormat(vitest_bench.sniff, to_v1=vitest_bench.to_v1),
)
profile_formats.register(
    "junit", ProfileFormat(junit.sniff, to_v1=junit.to_v1, run_time=junit.run_time)
)
profile_formats.register(
    "jest-json",
    ProfileFormat(jest_json.sniff, to_v1=jest_json.to_v1, needs_checkout=True),
)
profile_formats.register(
    "pg-stat-statements",
    ProfileFormat(pg_stat_statements.sniff, to_v1=pg_stat_statements.to_v1),
)
profile_formats.register(
    "micrometer-prometheus", ProfileFormat(micrometer.sniff, to_v1=micrometer.to_v1)
)
profile_formats.register("jfr", ProfileFormat(jfr.sniff, jfr.read))
profile_formats.register(
    "collapsed",
    ProfileFormat(
        collapsed.sniff,
        read=collapsed.read,
        max_sniff_bytes=MAX_SNIFF_BYTES,
    ),
)
profile_formats.register(
    "google-benchmark",
    ProfileFormat(
        google_benchmark.sniff, to_v1=google_benchmark.to_v1, run_time=google_benchmark.run_time
    ),
)
profile_formats.register(
    "criterion",
    ProfileFormat(criterion.sniff, to_v1=criterion.to_v1, to_v1_from_path=criterion.to_v1),
)
profile_formats.register(
    "benchmarkdotnet",
    ProfileFormat(benchmarkdotnet.sniff, to_v1=benchmarkdotnet.to_v1, needs_checkout=True),
)
profile_formats.register("pstats", ProfileFormat(pstats.sniff, pstats.read))
# The exports before the event: each of their issues carries a sample event.
profile_formats.register(
    "errors-export", ProfileFormat(errors_export.sniff, read_errors=errors_export.read)
)
profile_formats.register(
    "sentry-issues", ProfileFormat(sentry.sniff_export, read_errors=sentry.read_export)
)
profile_formats.register(
    "sentry-event", ProfileFormat(sentry.sniff_event, read_errors=sentry.read_events)
)
profile_formats.register("otlp-json", ProfileFormat(otlp_json.sniff, read_errors=otlp_json.read))


def detect_profile_format(head: bytes) -> str | None:
    """The name of the first registered format that claims *head*, else None."""
    return next(
        (name for name, fmt in profile_formats.all() if fmt.sniff(head[: fmt.max_sniff_bytes])),
        None,
    )


__all__ = [
    "MAX_SNIFF_BYTES",
    "SNIFF_BYTES",
    "ErrorRun",
    "ProfileFormat",
    "ProfileRun",
    "Stack",
    "StackTally",
    "detect_profile_format",
    "frame_language",
    "profile_formats",
]
