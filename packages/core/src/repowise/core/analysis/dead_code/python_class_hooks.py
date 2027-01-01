"""Unused Python classes something can find through their base class.

``class CsvFormat(Exporter)`` is never named again, yet ``Exporter`` may have
put it in a registry when the class statement ran (``__init_subclass__``, a
metaclass) or may list it later (``__subclasses__()``). No reference search can
see that, so such a finding keeps its confidence but is never safe to delete.

A base is inert when the standard library defines it, or when it is followed to
a class of this repository that holds no such hook, nor do its own bases. Any
other base is code nobody read: a declarative model's base comes from a call, a
framework's from a package. What cannot be told apart is never called inert.
"""

from __future__ import annotations

import ast
import builtins
import warnings
from collections import defaultdict
from collections.abc import Iterator
from pathlib import Path, PurePosixPath
from typing import Any

from ...ingestion.languages.python_modules import STDLIB_NAMES
from .dynamic_markers import read_source_text
from .models import DeadCodeFindingData, DeadCodeKind

#: Packages whose bases keep no list of their subclasses a program reads back.
_INERT_PACKAGES = STDLIB_NAMES | {"typing_extensions", "pydantic", "pydantic_settings"}

_HOOK = "__init_subclass__"
_SCAN = "__subclasses__"

#: How many bases or re-exports are followed in a row before giving up.
_MAX_DEPTH = 40

_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)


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


class _Module:
    """What one file declares and imports outside its functions, read once."""

    def __init__(self, tree: ast.Module) -> None:
        self.classes: dict[str, list[ast.ClassDef]] = defaultdict(list)
        #: ``{name here: dotted names it may stand for}``.
        self.imports: dict[str, list[str]] = defaultdict(list)
        self.stars: list[str] = []
        for node in _outside_functions(tree):
            if isinstance(node, ast.ClassDef):
                self.classes[node.name].append(node)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.partition(".")[0]
                    self.imports[alias.asname or root].append(alias.name if alias.asname else root)
            elif isinstance(node, ast.ImportFrom):
                self._from(node)

    def _from(self, node: ast.ImportFrom) -> None:
        module = "." * node.level + (node.module or "")
        for alias in node.names:
            if alias.name == "*":
                self.stars.append(module)
            else:
                joint = "" if module.endswith(".") else "."
                self.imports[alias.asname or alias.name].append(f"{module}{joint}{alias.name}")


class _BaseHooks:
    def __init__(
        self, graph: Any, source_map: dict[str, bytes], repo_root: Path | str | None
    ) -> None:
        self._source_map = source_map
        self._repo_root = repo_root
        self._modules: dict[str, _Module | None] = {}
        self._reasons: dict[tuple[str, str], str | None] = {}
        #: ``{last part of a module's dotted name: [(dotted name from the root, path)]}``.
        self._files: dict[str, list[tuple[str, str]]] = defaultdict(list)
        for path, data in graph.nodes(data=True):
            if data.get("node_type") == "file" and str(path).endswith(".py"):
                dotted = _dotted(str(path))
                self._files[dotted.rpartition(".")[2]].append((dotted, str(path)))
        self._scanned_in = self._scan_file()

    def _scan_file(self) -> str | None:
        """A file that lists subclasses in its code, not in a comment or a text."""
        named = sorted(
            p for p, blob in self._source_map.items() if p.endswith(".py") and _SCAN.encode() in blob
        )
        for path in named:
            tree = self._parse(path)
            if tree is None or any(
                (isinstance(n, ast.Attribute) and n.attr == _SCAN)
                or (isinstance(n, ast.Constant) and n.value == _SCAN)
                for n in ast.walk(tree)
            ):
                return path
        return None

    def reason(self, path: str, name: str, depth: int = 0) -> str | None:
        """Why something may find class *name* of *path* without naming it, or None."""
        key = (path, name)
        if key not in self._reasons:
            self._reasons[key] = None  # a cycle adds nothing
            self._reasons[key] = self._read_reason(path, name, depth)
        return self._reasons[key]

    def _read_reason(self, path: str, name: str, depth: int) -> str | None:
        module = self._module(path)
        declared = module.classes.get(name) if module is not None else None
        if not declared or depth > _MAX_DEPTH:
            return "Its base classes could not be read, so one may register it"
        for node in declared:  # one name may be declared in both arms of a condition
            for keyword in node.keywords:
                if keyword.arg != "metaclass" or self._targets(path, keyword.value) == []:
                    continue
                return f"Its metaclass `{ast.unparse(keyword.value)}` may register it"
            for base in node.bases:
                if reason := self._base_reason(path, base, depth):
                    return reason
        return None

    def _base_reason(self, path: str, node: ast.expr, depth: int) -> str | None:
        targets = self._targets(path, node)
        if targets is None:
            return (
                f"Its base class `{ast.unparse(node)}` was not found as a class in this "
                "repository, and may register it"
            )
        for where, name in targets:
            module = self._module(where)
            if module is not None and any(_sets_hook(c) for c in module.classes[name]):
                return f"Its base class `{name}` may register it with `{_HOOK}`"
            if reason := self.reason(where, name, depth + 1):
                return reason
        if targets and self._scanned_in is not None:
            return f"It has a base class, and `{self._scanned_in}` finds classes with `{_SCAN}`"
        return None

    def _targets(self, path: str, node: ast.expr) -> list[tuple[str, str]] | None:
        """The classes of this repository *node* may name, as ``(file, name)``: none
        when it is inert by where it comes from, ``None`` when it cannot be followed."""
        while isinstance(node, ast.Subscript):  # Generic[T]
            node = node.value
        if not isinstance(node, (ast.Name, ast.Attribute)):
            return None
        return self._follow(path, ast.unparse(node), 0)

    def _follow(self, path: str, written: str, depth: int) -> list[tuple[str, str]] | None:
        module = self._module(path)
        if module is None or depth > _MAX_DEPTH:
            return None
        first, _, rest = written.partition(".")
        found = [(path, written)] if written in module.classes else []
        for target in module.imports.get(first, ()):
            more = self._imported(path, f"{target}.{rest}" if rest else target, depth)
            if more is None:
                return None
            found += more
        if found or first in module.imports:
            return found
        for star in module.stars:
            joint = "" if star.endswith(".") else "."
            more = self._imported(path, f"{star}{joint}{written}", depth)
            if more:
                return more
        # A star import could hide a built-in name, so it is only inert without one.
        return [] if hasattr(builtins, written) and not module.stars else None

    def _imported(self, path: str, dotted: str, depth: int) -> list[tuple[str, str]] | None:
        """:meth:`_follow` for the class an import of *path* names as *dotted*."""
        if dotted.partition(".")[0] in _INERT_PACKAGES:
            return []
        module, _, name = _absolute(path, dotted).rpartition(".")
        files = [p for d, p in self._files[module.rpartition(".")[2]] if _names(module, d)]
        found: list[tuple[str, str]] = []
        for where in files:
            more = self._follow(where, name, depth + 1)
            if more is None:
                return None
            found += more
        return found if files else None

    def _module(self, path: str) -> _Module | None:
        if path not in self._modules:
            tree = self._parse(path)
            self._modules[path] = None if tree is None else _Module(tree)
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


def _outside_functions(tree: ast.Module) -> Iterator[ast.AST]:
    stack: list[ast.AST] = [tree]
    while stack:
        node = stack.pop()
        yield node
        stack.extend(c for c in ast.iter_child_nodes(node) if not isinstance(c, _FUNCTIONS))


def _dotted(path: str) -> str:
    parts = PurePosixPath(path).with_suffix("").parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" and len(parts) > 1 else parts)


def _absolute(path: str, dotted: str) -> str:
    """*dotted* as written in *path*, a leading ``.`` spelled out from the root."""
    name = dotted.lstrip(".")
    level = len(dotted) - len(name)
    if not level:
        return dotted
    folder = PurePosixPath(path).parts[:-1]
    return ".".join([*folder[: len(folder) - (level - 1)], name])


def _names(module: str, dotted: str) -> bool:
    """Whether an import of *module* may mean the file at *dotted* (``src.shop.base``)."""
    return bool(module) and (dotted == module or dotted.endswith(f".{module}"))


def _sets_hook(declared: ast.ClassDef) -> bool:
    return any(
        (isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == _HOOK)
        or (isinstance(n, ast.Name) and n.id == _HOOK)
        for n in ast.walk(declared)
    )


__all__ = ["withhold_hooked_classes"]
