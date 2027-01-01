"""Unused Python classes something can find through their base class.

``class CsvFormat(Exporter)`` is never named again, yet ``Exporter`` may have
put it in a registry when the class statement ran (``__init_subclass__``, a
metaclass) or may list it later (``__subclasses__()``). No reference search can
see that, so such a finding keeps its confidence but is never safe to delete.

A base is inert when the standard library defines it, or when this repository
does and it and its own bases hold no such hook. Any other base is code nobody
read: a declarative model's base comes from a call, a framework's from a
package.
"""

from __future__ import annotations

import ast
import builtins
import warnings
from collections import defaultdict
from collections.abc import Iterator
from pathlib import Path, PurePosixPath
from typing import Any, NamedTuple

from ...ingestion.languages.python_modules import STDLIB_NAMES
from .dynamic_markers import read_source_text
from .models import DeadCodeFindingData, DeadCodeKind

#: Packages whose bases keep no list of their subclasses a program reads back.
_INERT_PACKAGES = STDLIB_NAMES | {"typing_extensions", "pydantic", "pydantic_settings"}

_HOOK = "__init_subclass__"
_SCAN = "__subclasses__"


def withhold_hooked_classes(
    findings: list[DeadCodeFindingData],
    graph: Any,
    source_map: dict[str, bytes],
    repo_root: Path | str | None = None,
) -> list[DeadCodeFindingData]:
    """Clear ``safe_to_delete`` on the unused classes a base may know, and say why.

    Mutates in place and returns the same list.
    """
    classes = [
        f
        for f in findings
        if f.safe_to_delete
        and f.kind is DeadCodeKind.UNUSED_EXPORT
        and f.symbol_kind == "class"
        and f.file_path.endswith(".py")
    ]
    if classes:
        hooks = _BaseHooks(graph, source_map, repo_root)
        for finding in classes:
            if reason := hooks.reason(finding.file_path, finding.symbol_name or ""):
                finding.safe_to_delete = False
                finding.evidence.append(reason)
    return findings


class _Base(NamedTuple):
    """A base as written, the module it was imported from and its name there."""

    written: str
    module: str | None
    name: str


class _BaseHooks:
    def __init__(
        self, graph: Any, source_map: dict[str, bytes], repo_root: Path | str | None
    ) -> None:
        self._source_map = source_map
        self._repo_root = repo_root
        self._modules: dict[str, ast.Module | None] = {}
        self._declared: dict[str, list[str]] = defaultdict(list)
        for _, data in graph.nodes(data=True):
            if data.get("kind") == "class" and data.get("language") == "python":
                self._declared[data.get("name") or ""].append(data.get("file_path") or "")
        scan = _SCAN.encode()
        self._scanned_in = min(
            (p for p, blob in source_map.items() if p.endswith(".py") and scan in blob), default=None
        )

    def reason(self, path: str, name: str, seen: frozenset = frozenset()) -> str | None:
        """Why something may find class *name* of *path* without naming it, or None."""
        declared = self._class(path, name)
        if declared is None:
            return "Its base classes could not be read, so one may register it"
        for keyword in declared.keywords:
            if keyword.arg == "metaclass" and not self._is_inert(path, keyword.value):
                return f"Its metaclass `{ast.unparse(keyword.value)}` may register it"
        for node in declared.bases:
            if reason := self._base_reason(path, node, seen | {(path, name)}):
                return reason
        return None

    def _base_reason(self, path: str, node: ast.expr, seen: frozenset) -> str | None:
        if self._is_inert(path, node):
            return None
        base = self._base(path, node)
        for where in self._declared_in(path, base):
            if (where, base.name) in seen:
                continue
            declared = self._class(where, base.name)
            if declared is not None and _defines_hook(declared):
                return f"Its base class `{base.name}` runs `{_HOOK}` for it, which may register it"
            if reason := self.reason(where, base.name, seen):
                return reason
        if not self._declared_in(path, base):
            return f"Its base class `{base.written}` is not defined as a class here and may register it"
        if self._scanned_in is not None:
            return f"`{self._scanned_in}` finds classes with `{_SCAN}`, and this one has a base class"
        return None

    def _declared_in(self, path: str, base: _Base) -> list[str]:
        """The files of this repository that may declare *base*."""
        files = self._declared.get(base.name, [])
        if base.module is None:
            return [path] if path in files else []
        root = base.module.partition(".")[0]
        if not root:  # a relative import
            return files
        return [f for f in files if root in PurePosixPath(f).with_suffix("").parts]

    def _is_inert(self, path: str, node: ast.expr) -> bool:
        base = self._base(path, node)
        if base.module is None:
            return base.written == base.name and hasattr(builtins, base.name) and (
                path not in self._declared.get(base.name, ())
            )
        return base.module.partition(".")[0] in _INERT_PACKAGES

    def _base(self, path: str, node: ast.expr) -> _Base:
        while isinstance(node, ast.Subscript):  # Generic[T]
            node = node.value
        written = ast.unparse(node)
        first, _, rest = written.partition(".")
        module, name = self._imported(path).get(first, (None, first))
        if rest and name == first and module is None:
            return _Base(written, None, written)
        if rest:
            # ``import shop.base``/``from shop import base``: the name is the last part.
            return _Base(written, module, rest.rpartition(".")[2])
        return _Base(written, module, name)

    def _imported(self, path: str) -> dict[str, tuple[str, str]]:
        """``{name in the file: (module, name there)}`` of every import of *path*."""
        names: dict[str, tuple[str, str]] = {}
        for node in ast.walk(self._module(path) or ast.Module(body=[], type_ignores=[])):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    local = alias.asname or alias.name.partition(".")[0]
                    names[local] = (alias.name, local)
            elif isinstance(node, ast.ImportFrom):
                module = "." * node.level + (node.module or "")
                for alias in node.names:
                    names[alias.asname or alias.name] = (module, alias.name)
        return names

    def _class(self, path: str, name: str) -> ast.ClassDef | None:
        return next((c for c in _classes(self._module(path)) if c.name == name), None)

    def _module(self, path: str) -> ast.Module | None:
        if path not in self._modules:
            self._modules[path] = self._parse(path)
        return self._modules[path]

    def _parse(self, path: str) -> ast.Module | None:
        abs_path = str(Path(self._repo_root) / path) if self._repo_root is not None else ""
        try:
            source = read_source_text(path, abs_path, self._source_map)
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")  # the file's own, such as a bad escape
                return ast.parse(source)
        except (OSError, SyntaxError, ValueError, RecursionError):
            return None


def _classes(module: ast.Module | None) -> Iterator[ast.ClassDef]:
    for node in ast.walk(module) if module is not None else ():
        if isinstance(node, ast.ClassDef):
            yield node


def _defines_hook(declared: ast.ClassDef) -> bool:
    return any(isinstance(n, ast.FunctionDef) and n.name == _HOOK for n in declared.body)


__all__ = ["withhold_hooked_classes"]
