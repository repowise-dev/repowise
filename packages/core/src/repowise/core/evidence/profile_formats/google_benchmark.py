"""Google Benchmark JSON (``--benchmark_format=json``): benchmark results, not a profile.

Each benchmark row becomes one series value named by its ``name``
(``BM_Sort/1024``), timed by the row's own ``time_unit``. A plain run
carries ``mean`` and ``median`` from its one ``real_time`` and its
``iterations``; a run with ``--benchmark_repetitions`` repeats the rows
under the same name and adds ``median`` and ``stddev`` aggregate rows,
which are folded into the entry so no series is duplicated. A row
marked ``error_occurred`` or ``skipped`` ran no timing (its ``real_time``
is 0): it is counted under ``skipped``, never stored as a zero. The file
carries no source path, so no entry claims a function: the row names the
benchmark and never a production symbol. ``context`` holds host details
the v1 document does not read.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any

from ..format_v1 import EVIDENCE_FORMAT, EvidenceFormatError
from .model import wall_time

# Google Benchmark writes ``context`` as the first key of its object.
_FIRST_KEY = re.compile(rb'\{\s*"context"\s*:')

#: The aggregate rows a repetition run writes, and the field each fills.
_AGGREGATES = {"mean": "mean", "median": "median", "stddev": "stddev"}


def sniff(head: bytes) -> bool:
    return _FIRST_KEY.match(head.lstrip(b"\xef\xbb\xbf").lstrip()) is not None


def to_v1(data: bytes) -> dict[str, Any]:
    """The whole file as a v1 ``benchmark`` document; entries are checked by the v1 parser."""
    try:
        doc = json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError):
        doc = None
    benchmarks = doc.get("benchmarks") if isinstance(doc, dict) else None
    if not isinstance(benchmarks, list):
        raise EvidenceFormatError(
            'the file is not Google Benchmark JSON: no "benchmarks" list',
            "write it with --benchmark_format=json",
        )
    entries: dict[str, dict[str, Any]] = {}
    not_run: dict[str, set[str]] = {}
    for raw in benchmarks:
        if not isinstance(raw, dict):
            raise EvidenceFormatError(
                'the file is not Google Benchmark JSON: a "benchmarks" row is not an object',
                "write it with --benchmark_format=json",
            )
        if reason := _not_run(raw):
            # A repetition run repeats the row, so each benchmark counts once.
            not_run.setdefault(reason, set()).add(_name(raw))
            continue
        _row(entries, raw)
    out: dict[str, Any] = {
        "format": EVIDENCE_FORMAT,
        "kind": "benchmark",
        "tool": {"name": "google-benchmark"},
        "benchmarks": list(entries.values()),
    }
    # A benchmark with some timed repetitions is stored, so it is not also
    # counted as one that did not run.
    skipped = {reason: len(names - entries.keys()) for reason, names in not_run.items()}
    if skipped := {reason: count for reason, count in skipped.items() if count}:
        out["skipped"] = skipped
    return out


def _not_run(raw: dict[str, Any]) -> str | None:
    """Why a row ran no timing (``SkipWithError``, ``SkipWithMessage``), else ``None``."""
    if raw.get("error_occurred") is True:
        return "failed"
    if raw.get("skipped") is True:
        return "skipped"
    return None


def _name(raw: dict[str, Any]) -> str:
    name = raw.get("name")
    if not isinstance(name, str) or not name:
        raise EvidenceFormatError(
            'the file is not Google Benchmark JSON: a benchmark row has no "name"',
            "write it with --benchmark_format=json",
        )
    return name


def _row(entries: dict[str, dict[str, Any]], raw: dict[str, Any]) -> None:
    name = _name(raw)
    if raw.get("run_type") == "aggregate":
        # The aggregates the v1 entry carries; ``cv`` adds nothing the
        # stddev does not. An aggregate row's name is the benchmark's
        # with the aggregate appended (``BM_Sort/1024_median``), so the
        # suffix names the series to fill. The ``mean`` aggregate is the
        # run's own summary: it wins over any iteration row, and its
        # ``iterations`` is the repetition count.
        aggregate = str(raw.get("aggregate_name"))
        field = _AGGREGATES.get(aggregate)
        value = raw.get("real_time")
        base = name[: len(name) - len(aggregate) - 1] if name.endswith("_" + aggregate) else name
        if field is not None and isinstance(value, (int, float)):
            entry = entries.setdefault(
                base,
                _entry(base, raw),
            )
            entry[field] = value
            if isinstance(raw.get("iterations"), (int, float)):
                entry["iterations"] = raw["iterations"]
        return
    entry = entries.setdefault(name, _entry(name, raw))
    # A plain run carries one timing per name, so its row fills ``mean`` and
    # ``median`` (the time per operation the readers use, as for go test
    # -bench); a repetition run's iteration rows never overwrite what an
    # earlier row stored, and its aggregate rows below them replace both.
    if isinstance(raw.get("real_time"), (int, float)):
        entry.setdefault("mean", raw["real_time"])
        entry.setdefault("median", raw["real_time"])
    if isinstance(raw.get("iterations"), (int, float)) and "iterations" not in entry:
        entry["iterations"] = raw["iterations"]
    if isinstance(raw.get("time_unit"), str):
        entry["unit"] = raw["time_unit"]


def _entry(name: str, raw: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": name,
        "unit": raw.get("time_unit") if isinstance(raw.get("time_unit"), str) else "ns",
        "lower_is_better": True,
    }


def run_time(data: bytes) -> datetime | None:
    """When the run started: ``context.date``, read only with its UTC offset
    (Google Benchmark 1.6 on writes one; older releases wrote local time without it)."""
    try:
        doc = json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError):
        return None
    context = doc.get("context") if isinstance(doc, dict) else None
    return wall_time(context.get("date")) if isinstance(context, dict) else None


__all__ = ["run_time", "sniff", "to_v1"]
