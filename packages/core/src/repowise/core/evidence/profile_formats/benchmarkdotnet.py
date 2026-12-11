from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from repowise.core.fs_walk import PRUNED_DIRS, walk_repo

from ..format_v1 import EVIDENCE_FORMAT, EvidenceFormatError

_HOST = re.compile(rb'"HostEnvironmentInfo"\s*:\s*\{')
_HOST_MARK = re.compile(rb'"BenchmarkDotNet(?:Caption|Version)"\s*:|"Benchmarks"\s*:\s*\[')
_HINT = "write it with BenchmarkDotNet's JsonExporter.Full (the *-report-full.json file)"
_STATS = (
    ("median", "Median"),
    ("mean", "Mean"),
    ("min", "Min"),
    ("max", "Max"),
    ("stddev", "StandardDeviation"),
)
_SKIPPED_DIRS = frozenset({"bin", "obj", ".git", ".vs", "node_modules"})
_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_NAMESPACE = re.compile(r"(?m)^[ \t]*namespace[ \t]+([A-Za-z_][\w.]*)[ \t]*[;{\r\n]")
_NOT_A_TYPE = (
    "return|await|new|throw|else|case|yield|in|is|as|not|and|or|nameof|typeof|when|goto|using"
)


def sniff(head: bytes) -> bool:
    text = head.removeprefix(b"\xef\xbb\xbf").lstrip()
    if not text.startswith(b"{"):
        return False
    host = _HOST.search(text)
    return host is not None and _HOST_MARK.search(text, host.end()) is not None


def to_v1(data: bytes, root: Path | None = None) -> dict[str, Any]:
    try:
        doc = json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError):
        doc = None
    benchmarks = doc.get("Benchmarks") if isinstance(doc, dict) else None
    if not isinstance(benchmarks, list):
        raise EvidenceFormatError(
            'the file is not BenchmarkDotNet full JSON: no "Benchmarks" list', _HINT
        )
    locate = _Locator(root)
    entries: list[dict[str, Any]] = []
    failed = 0
    for raw in benchmarks:
        if not isinstance(raw, dict):
            raise EvidenceFormatError(
                'the file is not BenchmarkDotNet full JSON: a "Benchmarks" item is not an object',
                _HINT,
            )
        if not isinstance(raw.get("Statistics"), dict):
            failed += 1
            continue
        entries.append(_entry(raw, locate))
    host = doc.get("HostEnvironmentInfo") if isinstance(doc.get("HostEnvironmentInfo"), dict) else {}
    version = host.get("BenchmarkDotNetVersion")
    out: dict[str, Any] = {
        "format": EVIDENCE_FORMAT,
        "kind": "benchmark",
        "tool": {"name": "benchmarkdotnet", "version": version if isinstance(version, str) else None},
        "benchmarks": entries,
    }
    if failed:
        out["skipped"] = {"failed": failed}
    return out


def _entry(raw: dict[str, Any], locate: _Locator) -> dict[str, Any]:
    stats = raw["Statistics"]
    memory = raw.get("Memory") if isinstance(raw.get("Memory"), dict) else {}
    entry: dict[str, Any] = {
        "name": raw.get("FullName"),
        "unit": "ns",
        "lower_is_better": True,
        **{field: _number(stats.get(key)) for field, key in _STATS},
        "rounds": _number(stats.get("N")),
        "bytes_per_op": _number(memory.get("BytesAllocatedPerOperation")),
    }
    where = locate(raw)
    if where is not None:
        entry.update(path=where[0], function=where[1], exact=True)
    return entry


def _number(value: Any) -> float | int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value


def _type_chain(raw: dict[str, Any]) -> list[str] | None:
    full_name, namespace, type_name, method = (
        raw.get(k) for k in ("FullName", "Namespace", "Type", "Method")
    )
    if not all(isinstance(v, str) for v in (full_name, type_name, method)):
        return None
    if namespace is not None and not isinstance(namespace, str):
        return None
    prefix = f"{namespace}." if namespace else ""
    if not full_name.startswith(prefix):
        return None
    qualified = full_name[len(prefix) :].split("(", 1)[0]
    if not qualified.endswith(f".{method}"):
        return None
    chain = [part.split("<", 1)[0] for part in qualified[: -len(method) - 1].split("+")]
    if chain[-1] != type_name.split("<", 1)[0]:
        return None
    if not all(_IDENTIFIER.match(part) for part in (*chain, method)):
        return None
    return chain


class _Locator:
    def __init__(self, root: Path | None) -> None:
        self._root = root
        self._sources: list[tuple[str, str]] | None = None

    def __call__(self, raw: dict[str, Any]) -> tuple[str, str] | None:
        if self._root is None:
            return None
        chain = _type_chain(raw)
        if chain is None:
            return None
        namespace = raw.get("Namespace") or None
        method = raw["Method"]
        declares_types = [
            re.compile(rf"\b(?:class|struct|record)\s+{re.escape(name)}\b") for name in chain
        ]
        declares_method = re.compile(
            rf"(?<![\w.])(?!(?:{_NOT_A_TYPE})\b)[A-Za-z_][\w.]*"
            rf"(?:<[^<>();{{}}]*(?:<[^<>();{{}}]*>[^<>();{{}}]*)*>)?[?\[\],\s]*?"
            rf"\s{re.escape(method)}\s*(?:<[^<>();{{}}]*>)?\s*\("
        )
        found: list[str] = []
        for path, source in self._scan():
            if not all(p.search(source) for p in declares_types):
                continue
            declared = set(_NAMESPACE.findall(source))
            if (namespace not in declared) if namespace else declared:
                continue
            count = len(declares_method.findall(source))
            if count > 1:
                return None
            if count == 1:
                found.append(path)
        if len(found) != 1:
            return None
        return found[0], f"{chain[-1]}::{method}"

    def _scan(self) -> list[tuple[str, str]]:
        if self._sources is not None:
            return self._sources
        assert self._root is not None
        sources: list[tuple[str, str]] = []
        for directory, dirs, files in walk_repo(self._root, prune_dirs=PRUNED_DIRS | _SKIPPED_DIRS):
            dirs.sort()
            for name in sorted(files):
                if not name.endswith(".cs"):
                    continue
                file = Path(directory, name)
                try:
                    source = file.read_text(encoding="utf-8-sig", errors="replace")
                except OSError:
                    continue
                sources.append((file.relative_to(self._root).as_posix(), source))
        self._sources = sources
        return sources


__all__ = ["sniff", "to_v1"]
