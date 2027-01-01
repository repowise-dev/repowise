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

from ...code_origin import path_origin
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
        #: By simple name, so a nested class answers for ``Outer.Inner`` too.
        self.classes: dict[str, list[ast.ClassDef]] = defaultdict(list)
        self.hooked: set[str] = set()
        #: ``{name here: dotted names it may stand for}``.
        self.imports: dict[str, list[str]] = defaultdict(list)
        self.stars: list[str] = []
        self.assigned: set[str] = set()
        for node in _outside_functions(tree):
            if isinstance(node, ast.ClassDef):
                self.classes[node.name].append(node)
                if _sets_hook(node):
                    self.hooked.add(node.name)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.partition(".")[0]
                    self.imports[alias.asname or root].append(alias.name if alias.asname else root)
            elif isinstance(node, ast.ImportFrom):
                self._from(node)
            elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                self.assigned.add(node.id)

    def _from(self, node: ast.ImportFrom) -> None:
        module = "." * node.level + (node.module or "")
        for alias in node.names:
            if alias.name == "*":
                self.stars.append(module)
            else:
                self.imports[alias.asname or alias.name].append(_join(module, alias.name))


#: The classes of this repository a name may stand for, as ``(file, name)``: empty
#: when it is inert by where it comes from, ``None`` when it cannot be followed.
_Classes = list[tuple[str, str]]


class _NotBoundError(LookupError):
    """The file binds no such name."""


class _BaseHooks:
    def __init__(
        self, graph: Any, source_map: dict[str, bytes], repo_root: Path | str | None
    ) -> None:
        self._source_map = source_map
        self._repo_root = repo_root
        self._modules: dict[str, _Module | None] = {}
        self._reasons: dict[tuple[str, str], tuple[str, str] | None] = {}
        self._followed: dict[tuple[str, str], _Classes | _NotBoundError | None] = {}
        #: ``{last part of a module's dotted name: [(dotted name from the root, path)]}``.
        self._files: dict[str, list[tuple[str, str]]] = defaultdict(list)
        for path, data in graph.nodes(data=True):
            if data.get("node_type") == "file" and str(path).endswith(".py"):
                dotted = _dotted(str(path))
                self._files[dotted.rpartition(".")[2]].append((dotted, str(path)))
        #: ``{class whose subclasses are listed: a file that does}``; the key is ``""``
        #: for a scan of a class held in a variable, which may be any.
        self._scans = self._read_scans()

    def _read_scans(self) -> dict[str, str]:
        scans: dict[str, str] = {}
        for path in sorted(
            p for p, blob in self._source_map.items() if p.endswith(".py") and _SCAN.encode() in blob
        ):
            tree = self._parse(path)
            for node in ast.walk(tree) if tree is not None else ():
                if isinstance(node, ast.Attribute) and node.attr == _SCAN:
                    last = ast.unparse(node.value).rpartition(".")[2]
                    scans.setdefault(last if last[:1].isupper() and last.isidentifier() else "", path)
                elif isinstance(node, ast.Constant) and node.value == _SCAN:
                    scans.setdefault("", path)
            if tree is None:
                scans.setdefault("", path)
        return scans

    def reason(self, path: str, name: str) -> str | None:
        """Why something may find class *name* of *path* without naming it, or None."""
        found = self._hook(path, name, 0)
        if found is None:
            return None
        owner, what = found
        return f"It {what}" if owner == name else f"Its base class `{owner}` {what}"

    def _hook(self, path: str, name: str, depth: int) -> tuple[str, str] | None:
        """``(the class that has it, what it has)`` for *name* and all its bases."""
        key = (path, name)
        if key not in self._reasons:
            self._reasons[key] = None  # a cycle adds nothing
            self._reasons[key] = self._read_hook(path, name, depth)
        return self._reasons[key]

    def _read_hook(self, path: str, name: str, depth: int) -> tuple[str, str] | None:
        module = self._module(path)
        declared = module.classes.get(name) if module is not None else None
        if not declared or depth > _MAX_DEPTH:
            return name, "could not be read with all its base classes, so one may register it"
        for node in declared:  # one name may be declared in both arms of a condition
            for keyword in node.keywords:
                if keyword.arg == "metaclass" and self._targets(path, keyword.value) != []:
                    return name, (
                        f"has the metaclass `{ast.unparse(keyword.value)}`, which may register it"
                    )
            for base in node.bases:
                if found := self._base_hook(path, name, base, depth):
                    return found
        return None

    def _base_hook(
        self, path: str, name: str, node: ast.expr, depth: int
    ) -> tuple[str, str] | None:
        targets = self._targets(path, node)
        written = ast.unparse(node)
        if targets is None:
            return name, (
                f"inherits `{written}`, which was not followed to a class in this "
                "repository and may register it"
            )
        for where, base in targets:
            module = self._module(where)
            if module is not None and base in module.hooked:
                return base, f"sets `{_HOOK}`, which may register it"
            if found := self._hook(where, base, depth + 1):
                return found
        for scanned in (_last_name(node), *(base for _, base in targets), ""):
            if scanned in self._scans and written != "object":
                return name, (
                    f"inherits `{written}`, and `{self._scans[scanned]}` finds classes "
                    f"with `{_SCAN}`"
                )
        return None

    def _targets(self, path: str, node: ast.expr) -> _Classes | None:
        while isinstance(node, ast.Subscript):  # Generic[T]
            node = node.value
        if not isinstance(node, (ast.Name, ast.Attribute)):
            return None
        try:
            return self._follow(path, ast.unparse(node), 0)
        except _NotBoundError:
            return None

    def _follow(self, path: str, written: str, depth: int) -> _Classes | None:
        """What *written* stands for in *path*; raises :class:`_NotBoundError`."""
        key = (path, written)
        if key not in self._followed:
            self._followed[key] = None  # a cycle of imports cannot be followed
            try:
                self._followed[key] = self._read_name(path, written, depth)
            except _NotBoundError as unbound:
                self._followed[key] = unbound
        found = self._followed[key]
        if isinstance(found, _NotBoundError):
            raise found.with_traceback(None)
        return found

    def _read_name(self, path: str, written: str, depth: int) -> _Classes | None:
        module = self._module(path)
        first, _, rest = written.partition(".")
        if module is None or depth > _MAX_DEPTH or first in module.assigned:
            return None
        found: _Classes = []
        if first in module.classes:
            last = written.rpartition(".")[2]
            if last not in module.classes:
                return None
            found.append((path, last))
        for target in module.imports.get(first, ()):
            more = self._imported(path, _join(target, rest) if rest else target, depth)
            if more is None:
                return None
            found += more
        if first in module.classes or first in module.imports:
            return found
        return self._from_stars(path, module, written, depth)

    def _from_stars(
        self, path: str, module: _Module, written: str, depth: int
    ) -> _Classes | None:
        """A name the file itself does not bind: from a star import, or built in."""
        unknown = inert = False
        for star in module.stars:
            try:
                more = self._imported(path, _join(star, written), depth, star=True)
            except _NotBoundError:
                continue
            if more:
                return more
            unknown |= more is None
            inert |= more == []
        if hasattr(builtins, written):
            return []
        if unknown:
            return None
        if inert:
            return []
        raise _NotBoundError

    def _imported(
        self, path: str, dotted: str, depth: int, *, star: bool = False
    ) -> _Classes | None:
        """What an import of *path* names as *dotted*. A name its module does not bind
        cannot be followed, unless it came from a *star*."""
        inert = dotted.partition(".")[0] in _INERT_PACKAGES
        files, name = self._holders(path, dotted)
        found: _Classes = []
        bound = False
        # Several files may fit the name, each of them the one meant.
        for where in files:
            try:
                more = self._follow(where, name, depth + 1)
            except _NotBoundError:
                continue
            if more is None and not inert:
                return None
            bound = True
            found += more or []
        if found or inert:
            return found
        if star and files and not bound:
            raise _NotBoundError
        return found if bound else None

    def _holders(self, path: str, dotted: str) -> tuple[list[str], str]:
        """The files *dotted* may point into, and the name it has there:
        ``shop.base.Outer.Base`` is ``Outer.Base`` of ``shop/base.py``."""
        module, name = _absolute(path, dotted), ""
        files: list[str] = []
        while not files and "." in module:
            module, _, last = module.rpartition(".")
            name = f"{last}.{name}" if name else last
            files = self._files_of(module, path)
        return files, name

    def _files_of(self, module: str, importer: str) -> list[str]:
        """The files an import of *module* in *importer* may mean (``src.shop.base``
        for ``shop.base``). A test's stand-in for a package is not production's."""
        files = [
            path
            for dotted, path in self._files.get(module.rpartition(".")[2], ())
            if dotted == module or dotted.endswith(f".{module}")
        ]
        if path_origin(importer) != "production":
            return files
        return [path for path in files if path_origin(path) == "production"]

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


def _join(module: str, name: str) -> str:
    return f"{module}{name}" if module.endswith(".") else f"{module}.{name}"


def _last_name(node: ast.expr) -> str:
    while isinstance(node, ast.Subscript):
        node = node.value
    return ast.unparse(node).rpartition(".")[2]


def _sets_hook(declared: ast.ClassDef) -> bool:
    return any(
        (isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == _HOOK)
        or (isinstance(n, ast.Name) and n.id == _HOOK)
        for n in ast.walk(declared)
    )


__all__ = ["withhold_hooked_classes"]
