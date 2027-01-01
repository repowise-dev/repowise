"""JMH JSON (``java -jar benchmarks.jar -rf json``): benchmark results, not a profile.

Each item in the JSON array becomes one series value named by its ``benchmark``
FQN and ``mode`` (plus sorted ``params`` when present). ``thrpt`` is higher-is-better
normalized to ``ops/s``; ``avgt``, ``sample``, and ``ss`` are lower-is-better
normalized to ``ns``. ``function`` carries the benchmark method's FQN.
"""

from __future__ import annotations

import json
import math
import re
from typing import Any

from ..format_v1 import EVIDENCE_FORMAT, EvidenceFormatError

_HINT = "write it with JMH -rf json"
_ARRAY_OBJECT_START = re.compile(rb"\[\s*\{")
_REQUIRED_KEYS = (re.compile(rb'"jmhVersion"\s*:'), re.compile(rb'"benchmark"\s*:'))

_TIME_TO_SECONDS: dict[str, float] = {
    "ns": 1e-9,
    "us": 1e-6,
    "ms": 1e-3,
    "s": 1.0,
    "min": 60.0,
    "m": 60.0,
    "h": 3600.0,
    "hr": 3600.0,
    "d": 86400.0,
}

_MODE_LOWER_IS_BETTER: dict[str, bool] = {
    "thrpt": False,
    "avgt": True,
    "sample": True,
    "ss": True,
}


def _first_object_slice(text: bytes) -> bytes | None:
    """Return the bytes of the first JSON object in an array prefix (truncated-safe)."""
    match = _ARRAY_OBJECT_START.match(text)
    if match is None:
        return None
    start = match.end() - 1
    depth = 0
    in_string = False
    escaped = False
    for idx in range(start, len(text)):
        byte = text[idx]
        if in_string:
            if escaped:
                escaped = False
            elif byte == ord("\\"):
                escaped = True
            elif byte == ord('"'):
                in_string = False
            continue
        if byte == ord('"'):
            in_string = True
        elif byte == ord("{"):
            depth += 1
        elif byte == ord("}"):
            depth -= 1
            if depth == 0:
                return text[start : idx + 1]
    return text[start:]


def sniff(head: bytes) -> bool:
    """Recognize a JMH JSON array whose first object has ``jmhVersion`` and ``benchmark``."""
    first = _first_object_slice(head.removeprefix(b"\xef\xbb\xbf").lstrip())
    if first is None:
        return False
    return all(pattern.search(first) is not None for pattern in _REQUIRED_KEYS)


def to_v1(data: bytes) -> dict[str, Any]:
    """Convert JMH ``-rf json`` output to a v1 ``benchmark`` document."""
    try:
        doc = json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError):
        doc = None
    if not isinstance(doc, list):
        raise EvidenceFormatError("the file is not JMH JSON: expected a JSON array", _HINT)
    version = next(
        (
            item["jmhVersion"]
            for item in doc
            if isinstance(item, dict) and isinstance(item.get("jmhVersion"), str)
        ),
        None,
    )
    return {
        "format": EVIDENCE_FORMAT,
        "kind": "benchmark",
        "tool": {"name": "jmh", "version": version},
        "benchmarks": [_entry(item) if isinstance(item, dict) else item for item in doc],
    }


def _finite_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    result = float(value)
    return result if math.isfinite(result) else None


def _normalize_unit(score_unit: Any, mode: str | None) -> tuple[str | None, float]:
    """Map JMH ``scoreUnit`` to the series unit and multiplicative scale factor."""
    if not isinstance(score_unit, str) or not score_unit.strip():
        return ("ops/s", 1.0) if mode == "thrpt" else ("ns", 1.0)
    raw = score_unit.strip().replace("\u00b5", "u").replace("\u03bc", "u")
    if mode == "thrpt":
        if raw.startswith("ops/"):
            denom = raw[4:]
            seconds = _TIME_TO_SECONDS.get(denom)
            if seconds is not None:
                return "ops/s", 1.0 / seconds
        return raw, 1.0
    if mode in ("avgt", "sample", "ss"):
        time_part = raw[:-3] if raw.endswith("/op") else raw
        seconds = _TIME_TO_SECONDS.get(time_part)
        if seconds is not None:
            return "ns", seconds / 1e-9
        return raw, 1.0
    return raw, 1.0


def _series_name(benchmark: Any, mode: str | None, params: Any) -> str | None:
    if not isinstance(benchmark, str) or not benchmark.strip():
        return None
    name = f"{benchmark.strip()} ({mode})" if mode else benchmark.strip()
    if isinstance(params, dict) and params:
        suffix = ", ".join(f"{k}={v}" for k, v in sorted(params.items()))
        name = f"{name} [{suffix}]"
    return name


def _rounds(raw: dict[str, Any]) -> int | None:
    iters = raw.get("measurementIterations")
    if isinstance(iters, bool) or not isinstance(iters, int):
        return None
    forks = raw.get("forks")
    if not isinstance(forks, bool) and isinstance(forks, int) and forks > 0:
        return iters * forks
    return iters


def _scaled(value: Any, scale: float) -> float | None:
    num = _finite_number(value)
    return num * scale if num is not None else None


def _entry(raw: dict[str, Any]) -> dict[str, Any]:
    benchmark = raw.get("benchmark")
    mode = raw.get("mode").strip() if isinstance(raw.get("mode"), str) else None
    metric = raw.get("primaryMetric") if isinstance(raw.get("primaryMetric"), dict) else {}
    percentiles = (
        metric.get("scorePercentiles") if isinstance(metric.get("scorePercentiles"), dict) else {}
    )
    unit, scale = _normalize_unit(metric.get("scoreUnit"), mode)
    entry: dict[str, Any] = {
        "name": _series_name(benchmark, mode, raw.get("params")),
        "unit": unit,
        "lower_is_better": _MODE_LOWER_IS_BETTER.get(mode) if mode else None,
        "mean": _scaled(metric.get("score"), scale),
        "median": _scaled(percentiles.get("50.0"), scale),
        "min": _scaled(percentiles.get("0.0"), scale),
        "max": _scaled(percentiles.get("100.0"), scale),
        "stddev": _scaled(metric.get("scoreError"), scale),
        "rounds": _rounds(raw),
    }
    if isinstance(benchmark, str) and benchmark.strip():
        entry["function"] = benchmark.strip()
    return entry


__all__ = ["sniff", "to_v1"]
