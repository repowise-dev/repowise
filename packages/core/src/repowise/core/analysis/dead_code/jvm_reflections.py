"""Recognize JVM types selected by org.reflections class-literal queries."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from .models import DeadCodeFindingData, DeadCodeKind

_NON_CODE = re.compile(r'//[^\n]*|/\*.*?\*/|""".*?"""|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'', re.S)
_PACKAGE = re.compile(r"\bpackage\s+([\w.]+)")
_IMPORT = re.compile(r"\bimport\s+([\w.]+(?:\*)?)(?:[ \t]+as[ \t]+(\w+))?")
_DECL = re.compile(r"\b(?:class|interface|record|enum|object)\s+(\w+)")
_QUERY = re.compile(
    r"\.\s*(getTypesAnnotatedWith|getSubTypesOf)\s*\(\s*"
    r"([\w.]+?)(?:\.class|::class\.java)\s*\)"
)
_ANNOTATION = re.compile(r"@([\w.]+)")


@dataclass
class _Scope:
    package: str
    imports: list[tuple[str, str]]

    def qualify(self, name: str) -> str:
        return f"{self.package}.{name}" if self.package else name

    def resolve(self, name: str, declarations: Counter[str]) -> str | None:
        candidates = self._candidates(name, declarations)
        if len(candidates) != 1:
            return None
        candidate = next(iter(candidates))
        return candidate if declarations[candidate] == 1 else None

    def _candidates(self, name: str, declarations: Counter[str]) -> set[str]:
        if "." in name:
            return {name}
        explicit = {
            path for path, alias in self.imports if (alias or path.rsplit(".", 1)[-1]) == name
        }
        local = self.qualify(name)
        if explicit:
            return explicit
        if declarations[local]:
            return {local}
        return {
            path[:-1] + name
            for path, _ in self.imports
            if path.endswith(".*") and declarations[path[:-1] + name]
        }


@dataclass
class _Queries:
    scopes: dict[str, _Scope] = field(default_factory=dict)
    declarations: Counter[str] = field(default_factory=Counter)
    annotations: set[str] = field(default_factory=set)
    bases: set[str] = field(default_factory=set)


def _read_queries(jvm: dict[str, bytes]) -> _Queries:
    index = _Queries()
    queries = []
    for path, raw in jvm.items():
        code = _NON_CODE.sub(" ", raw.decode("utf-8", "replace"))
        package = _PACKAGE.search(code)
        scope = _Scope(package[1] if package else "", _IMPORT.findall(code))
        index.scopes[path] = scope
        index.declarations.update(scope.qualify(name) for name in _DECL.findall(code))
        if any(target.startswith("org.reflections.") for target, _ in scope.imports):
            queries.extend((scope, method, name) for method, name in _QUERY.findall(code))
    for scope, method, name in queries:
        resolved = scope.resolve(name, index.declarations)
        if resolved:
            targets = index.annotations if method == "getTypesAnnotatedWith" else index.bases
            targets.add(resolved)
    return index


def _has_annotation(data: dict, scope: _Scope, index: _Queries) -> bool:
    return any(
        scope.resolve(tag, index.declarations) in index.annotations
        for decorator in data.get("decorators") or ()
        for tag in _ANNOTATION.findall(decorator)
    )


def _live_types(graph: Any, index: _Queries) -> set[tuple[str, str]]:
    live = set()
    pending = []
    for node, data in graph.nodes(data=True):
        path, name = data.get("file_path"), data.get("name")
        if path not in index.scopes or data.get("kind") not in {
            "class",
            "interface",
            "enum",
            "record",
            "object",
        }:
            continue
        scope = index.scopes[path]
        if scope.qualify(name) in index.bases:
            pending.append(node)
        if _has_annotation(data, scope, index):
            live.add((path, name))
    live.update(_subtypes(graph, pending, index))
    return live


def _subtypes(graph: Any, pending: list, index: _Queries):
    """Walk resolved heritage edges, visiting each ancestor at most once."""
    visited = set()
    while pending:
        parent = pending.pop()
        if parent in visited:
            continue
        visited.add(parent)
        for child, _, edge in graph.in_edges(parent, data=True):
            if edge.get("edge_type") not in {"extends", "implements"}:
                continue
            data = graph.nodes[child]
            if data.get("file_path") in index.scopes:
                yield data["file_path"], data["name"]
                pending.append(child)


def drop_reflections_findings(
    findings: list[DeadCodeFindingData], graph: Any, sources: dict[str, bytes]
) -> list[DeadCodeFindingData]:
    """Discard unreachable-file and unused-class findings for discovered types."""
    jvm = {p: s for p, s in sources.items() if p.endswith((".java", ".kt"))}
    if not any(b"org.reflections" in s for s in jvm.values()):
        return findings
    index = _read_queries(jvm)
    if not index.annotations and not index.bases:
        return findings
    live = _live_types(graph, index)
    live_files = {path for path, _ in live}
    return [f for f in findings if not _is_discovered_finding(f, live_files, live)]


def _is_discovered_finding(
    finding: DeadCodeFindingData, live_files: set[str], live_types: set[tuple[str, str]]
) -> bool:
    if finding.kind is DeadCodeKind.UNREACHABLE_FILE:
        return finding.file_path in live_files
    if finding.kind is DeadCodeKind.UNUSED_EXPORT:
        return (finding.file_path, finding.symbol_name) in live_types
    return False
