"""Recognize JVM types selected by org.reflections class-literal queries."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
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
        if "." in name:
            return name if declarations[name] == 1 else None
        explicit = {
            path for path, alias in self.imports if (alias or path.rsplit(".", 1)[-1]) == name
        }
        local = self.qualify(name)
        if explicit:
            candidates = explicit
        elif declarations[local]:
            candidates = {local}
        else:
            candidates = {
                path[:-1] + name
                for path, _ in self.imports
                if path.endswith(".*") and declarations[path[:-1] + name]
            }
        if len(candidates) == 1:
            candidate = next(iter(candidates))
            if declarations[candidate] == 1:
                return candidate
        return None


def drop_reflections_findings(
    findings: list[DeadCodeFindingData], graph: Any, sources: dict[str, bytes]
) -> list[DeadCodeFindingData]:
    """Discard unreachable-file and unused-class findings for discovered types."""
    jvm = {p: s for p, s in sources.items() if p.endswith((".java", ".kt"))}
    if not any(b"org.reflections" in s for s in jvm.values()):
        return findings
    scopes = {}
    queries = []
    declarations: Counter[str] = Counter()
    for path, raw in jvm.items():
        code = _NON_CODE.sub(" ", raw.decode("utf-8", "replace"))
        package = _PACKAGE.search(code)
        scope = _Scope(package[1] if package else "", _IMPORT.findall(code))
        scopes[path] = scope
        declarations.update(scope.qualify(name) for name in _DECL.findall(code))
        if any(target.startswith("org.reflections.") for target, _ in scope.imports):
            queries.extend((scope, method, name) for method, name in _QUERY.findall(code))
    annotations = set()
    bases = set()
    for scope, method, name in queries:
        resolved = scope.resolve(name, declarations)
        if resolved:
            targets = annotations if method == "getTypesAnnotatedWith" else bases
            targets.add(resolved)
    if not annotations and not bases:
        return findings
    live = set()
    pending = []
    for node, data in graph.nodes(data=True):
        path, name = data.get("file_path"), data.get("name")
        if path not in scopes or data.get("kind") not in {
            "class",
            "interface",
            "enum",
            "record",
            "object",
        }:
            continue
        scope = scopes[path]
        if scope.qualify(name) in bases:
            pending.append(node)
        for decorator in data.get("decorators") or ():
            if any(
                scope.resolve(tag, declarations) in annotations
                for tag in _ANNOTATION.findall(decorator)
            ):
                live.add((path, name))
    visited = set()
    while pending:
        parent = pending.pop()
        if parent in visited:
            continue
        visited.add(parent)
        for child, _, edge in graph.in_edges(parent, data=True):
            if edge.get("edge_type") in {"extends", "implements"}:
                data = graph.nodes[child]
                if data.get("file_path") in scopes:
                    live.add((data["file_path"], data["name"]))
                    pending.append(child)
    live_files = {path for path, _ in live}
    return [
        f
        for f in findings
        if not (f.kind is DeadCodeKind.UNREACHABLE_FILE and f.file_path in live_files)
        and not (f.kind is DeadCodeKind.UNUSED_EXPORT and (f.file_path, f.symbol_name) in live)
    ]
