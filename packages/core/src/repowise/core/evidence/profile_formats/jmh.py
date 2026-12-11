from __future__ import annotations

import hashlib
import json
import math
import re
from pathlib import Path
from typing import Any

from repowise.core.test_paths import dotted_name_file

from ..format_v1 import EVIDENCE_FORMAT, EvidenceFormatError

_OPENING = re.compile(rb"\[\s*\{")
_VERSION_KEY = re.compile(rb'"jmhVersion"\s*:')
_BENCHMARK_KEY = re.compile(rb'"benchmark"\s*:')
_HINT = "write it with java -jar benchmarks.jar -rf json -rff results.json"

_NANOS_PER = {
    "ns": 1.0,
    "us": 1e3,
    "ms": 1e6,
    "s": 1e9,
    "min": 6e10,
    "hr": 3.6e12,
    "day": 8.64e13,
}
_LOWER_IS_BETTER = {"thrpt": False, "avgt": True, "sample": True, "ss": True}
_PERCENTILES = {"min": "0.0", "median": "50.0", "max": "100.0"}
_ALLOC_NORM = "gc.alloc.rate.norm"
_MAX_NAME = 512
_SOURCE_SUFFIXES = (".java", ".kt")


def sniff(head: bytes) -> bool:
    text = head.removeprefix(b"\xef\xbb\xbf").lstrip()
    return (
        _OPENING.match(text) is not None
        and _VERSION_KEY.search(text) is not None
        and _BENCHMARK_KEY.search(text) is not None
    )


def to_v1(data: bytes, root: Path | None = None) -> dict[str, Any]:
    try:
        doc = json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        doc = None
    if not isinstance(doc, list):
        raise EvidenceFormatError("the file is not JMH JSON: not a list of results", _HINT)
    results = [item for item in doc if isinstance(item, dict)]
    if not results:
        raise EvidenceFormatError("the file holds no JMH benchmark results", _HINT)
    locate = _Locator(root, results)
    tool: dict[str, Any] = {"name": "jmh"}
    version = results[0].get("jmhVersion")
    if isinstance(version, str) and version:
        tool["version"] = version
    return {
        "format": EVIDENCE_FORMAT,
        "kind": "benchmark",
        "tool": tool,
        "benchmarks": [_entry(item, locate) for item in results],
    }


def _entry(item: dict[str, Any], locate: _Locator) -> dict[str, Any]:
    benchmark = item.get("benchmark")
    mode = item.get("mode")
    metric = item.get("primaryMetric") if isinstance(item.get("primaryMetric"), dict) else {}
    unit, scale = _unit(metric.get("scoreUnit"))
    percentiles = metric.get("scorePercentiles")
    percentiles = percentiles if isinstance(percentiles, dict) else {}
    entry: dict[str, Any] = {
        "name": _name(benchmark, mode, item.get("params")),
        "unit": unit,
        "lower_is_better": _LOWER_IS_BETTER.get(mode) if isinstance(mode, str) else None,
        "mean": _scaled(metric.get("score"), scale),
        **{stat: _scaled(percentiles.get(key), scale) for stat, key in _PERCENTILES.items()},
        "rounds": _rounds(item),
        "bytes_per_op": _allocated_bytes(item.get("secondaryMetrics")),
    }
    where = locate(benchmark)
    if where is not None:
        entry.update(path=where[0], function=where[1], exact=True)
    return entry


def _name(benchmark: Any, mode: Any, params: Any) -> str | None:
    if not isinstance(benchmark, str) or not benchmark.strip():
        return None
    name = benchmark.strip()
    if isinstance(mode, str) and mode:
        name += f" ({mode})"
    if isinstance(params, dict) and params:
        name += " [" + ", ".join(f"{key}={params[key]}" for key in sorted(params)) + "]"
    if len(name) > _MAX_NAME:
        digest = hashlib.sha256(name.encode("utf-8")).hexdigest()[:8]
        name = f"{name[: _MAX_NAME - 10]} #{digest}"
    return name


def _unit(raw: Any) -> tuple[Any, float]:
    if not isinstance(raw, str):
        return None, 1.0
    head, _, tail = raw.partition("/")
    if tail == "op" and head in _NANOS_PER:
        return "ns", _NANOS_PER[head]
    if head == "ops" and tail in _NANOS_PER:
        return "ops/s", 1e9 / _NANOS_PER[tail]
    return raw, 1.0


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _scaled(value: Any, scale: float) -> float | None:
    number = _number(value)
    return number * scale if number is not None else None


def _rounds(item: dict[str, Any]) -> int | None:
    iterations, forks = item.get("measurementIterations"), item.get("forks")
    if isinstance(iterations, bool) or not isinstance(iterations, int) or iterations < 1:
        return None
    if isinstance(forks, bool) or not isinstance(forks, int) or forks < 0:
        return None
    return iterations * max(forks, 1)


def _allocated_bytes(secondary: Any) -> float | None:
    if not isinstance(secondary, dict):
        return None
    for key, metric in secondary.items():
        if (
            isinstance(key, str)
            and key.lstrip("·Â") == _ALLOC_NORM
            and isinstance(metric, dict)
            and metric.get("scoreUnit") == "B/op"
        ):
            return _number(metric.get("score"))
    return None


class _Locator:
    def __init__(self, root: Path | None, results: list[dict[str, Any]]) -> None:
        self._root = root
        self._stems = {
            stem
            for item in results
            if (split := _split(item.get("benchmark"))) is not None
            for stem in split[0].split(".")
        }
        self._by_stem: dict[str, list[str]] | None = None
        self._found: dict[str, tuple[str, str] | None] = {}

    def __call__(self, benchmark: Any) -> tuple[str, str] | None:
        split = _split(benchmark)
        if self._root is None or split is None:
            return None
        if benchmark not in self._found:
            self._found[benchmark] = self._locate(*split)
        return self._found[benchmark]

    def _locate(self, lookup: str, innermost: str, method: str) -> tuple[str, str] | None:
        found = dotted_name_file(lookup, self._files())
        if found is None or not found[0].endswith(_SOURCE_SUFFIXES):
            return None
        return found[0], f"{innermost}::{method}"

    def _files(self) -> dict[str, list[str]]:
        if self._by_stem is None:
            self._by_stem = self._scan()
        return self._by_stem

    def _scan(self) -> dict[str, list[str]]:
        from repowise.core.fs_walk import walk_repo
        from repowise.core.fsutils import repo_relative
        from repowise.core.ingestion.traverser import is_output_dir

        assert self._root is not None
        out: dict[str, list[str]] = {}
        for dirpath, _dirs, filenames in walk_repo(self._root, prune=is_output_dir):
            for filename in filenames:
                stem, dot, suffix = filename.rpartition(".")
                if not dot or f".{suffix}" not in _SOURCE_SUFFIXES or stem not in self._stems:
                    continue
                rel = repo_relative(dirpath / filename, self._root)
                if rel is not None:
                    out.setdefault(stem, []).append(rel)
        return out


def _split(benchmark: Any) -> tuple[str, str, str] | None:
    if not isinstance(benchmark, str):
        return None
    class_name, _, method = benchmark.strip().rpartition(".")
    lookup, *nested = class_name.split("$")
    if not lookup or not method or "" in lookup.split(".") or "" in nested:
        return None
    return lookup, nested[-1] if nested else lookup.rpartition(".")[2], method


__all__ = ["sniff", "to_v1"]
