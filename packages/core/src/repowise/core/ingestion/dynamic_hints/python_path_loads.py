from __future__ import annotations

import ast
from collections import Counter
from collections.abc import Callable, Container, Iterable

from repowise.core.pyparse import parse_python

PATH_LOAD_GATE = (b"__file__", b"files(")

_PATH = "path"
_STR = "str"
_PATH_CLASSES = frozenset({"pathlib.Path"})
_FILES_FUNCS = frozenset({"importlib.resources.files"})
_OWN_PACKAGE_NAMES = frozenset({"__package__", "__name__"})
_READ_METHODS = frozenset({"read_text", "read_bytes", "open"})
_NORMALIZING_METHODS = frozenset({"resolve", "absolute"})

_Loc = tuple[str, tuple[str, ...]]
PackageDir = Callable[[str], str | None]


def _no_package(_: str) -> str | None:
    return None


def _parts(path: str) -> tuple[str, ...]:
    return tuple(p for p in path.split("/") if p not in ("", "."))


def _normalize(parts: Iterable[str]) -> tuple[str, ...] | None:
    out: list[str] = []
    for part in parts:
        if part == "..":
            if not out:
                return None
            out.pop()
        else:
            out.append(part)
    return tuple(out)


def _join(parts: tuple[str, ...], segments: list[ast.expr]) -> tuple[str, ...] | None:
    joined = list(parts)
    for seg in segments:
        if not isinstance(seg, ast.Constant) or not isinstance(seg.value, str):
            return None
        if seg.value.startswith("/") or "\\" in seg.value:
            return None
        joined.extend(_parts(seg.value))
    return tuple(joined)


def _canonical(qualified: str) -> str:
    if qualified.startswith("importlib_resources."):
        return "importlib.resources." + qualified[len("importlib_resources.") :]
    return qualified


def _bindings(tree: ast.Module) -> tuple[Counter[str], dict[str, set[str]], Counter[str], bool]:
    counts: Counter[str] = Counter()
    imported: dict[str, set[str]] = {}
    import_counts: Counter[str] = Counter()
    star = False
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            counts[node.id] += 1
        elif isinstance(node, ast.arg):
            counts[node.arg] += 1
        elif (
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            or (isinstance(node, ast.ExceptHandler) and node.name)
            or (isinstance(node, (ast.MatchAs, ast.MatchStar)) and node.name)
        ):
            counts[node.name] += 1
        elif isinstance(node, ast.MatchMapping) and node.rest:
            counts[node.rest] += 1
        elif isinstance(node, ast.Import):
            for alias in node.names:
                local = alias.asname or alias.name.split(".")[0]
                counts[local] += 1
                import_counts[local] += 1
                imported.setdefault(local, set()).add(
                    _canonical(alias.name if alias.asname else local)
                )
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name == "*":
                    star = True
                    continue
                local = alias.asname or alias.name
                counts[local] += 1
                import_counts[local] += 1
                qualified = f"{node.module}.{alias.name}" if node.level == 0 and node.module else ""
                imported.setdefault(local, set()).add(_canonical(qualified))
    return counts, imported, import_counts, star


class _Reader:
    def __init__(self, tree: ast.Module, rel: str, package_dir: PackageDir) -> None:
        self._file = _parts(rel)
        self._package_dir = package_dir
        self._counts, self._imported, self._import_counts, self._star = _bindings(tree)
        self._env: dict[str, _Loc] = {}
        for stmt in tree.body:
            target, value = self._module_assignment(stmt)
            if target is None or value is None or self._counts[target] != 1:
                continue
            loc = self.eval(value)
            if loc is not None:
                self._env[target] = loc

    @staticmethod
    def _module_assignment(stmt: ast.stmt) -> tuple[str | None, ast.expr | None]:
        if (
            isinstance(stmt, ast.Assign)
            and len(stmt.targets) == 1
            and isinstance(stmt.targets[0], ast.Name)
        ):
            return stmt.targets[0].id, stmt.value
        if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            return stmt.target.id, stmt.value
        return None, None

    def _unbound(self, name: str) -> bool:
        return self._counts[name] == 0 and name not in self._imported and not self._star

    def _qualified(self, node: ast.expr) -> str | None:
        attrs: list[str] = []
        while isinstance(node, ast.Attribute):
            attrs.append(node.attr)
            node = node.value
        if not isinstance(node, ast.Name):
            return None
        heads = self._imported.get(node.id, set())
        if len(heads) != 1 or self._counts[node.id] != self._import_counts[node.id]:
            return None
        head = next(iter(heads))
        if not head:
            return None
        return _canonical(".".join([head, *reversed(attrs)]))

    def _files_root(self, arg: ast.expr) -> tuple[str, ...] | None:
        if isinstance(arg, ast.Name) and arg.id in _OWN_PACKAGE_NAMES and self._unbound(arg.id):
            return self._file[:-1]
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            directory = self._package_dir(arg.value)
            return None if directory is None else _parts(directory)
        return None

    def _call(self, node: ast.Call) -> _Loc | None:
        func = node.func
        if isinstance(func, ast.Attribute) and func.attr in ("joinpath", *_NORMALIZING_METHODS):
            base = self.eval(func.value)
            if base is None or base[0] != _PATH or node.keywords:
                return None
            if func.attr == "joinpath":
                joined = _join(base[1], node.args)
                return None if joined is None else (_PATH, joined)
            normal = None if node.args else _normalize(base[1])
            return None if normal is None else (_PATH, normal)
        name = self._qualified(func)
        if name is None or node.keywords or not node.args:
            return None
        if name in _FILES_FUNCS:
            root = self._files_root(node.args[0]) if len(node.args) == 1 else None
            return None if root is None else (_PATH, root)
        inner = self.eval(node.args[0])
        if inner is None:
            return None
        if name in _PATH_CLASSES:
            return (_PATH, inner[1]) if len(node.args) == 1 else None
        if name == "os.path.join":
            joined = _join(inner[1], node.args[1:])
            return None if joined is None else (_STR, joined)
        if len(node.args) != 1:
            return None
        if name == "os.path.dirname":
            return (_STR, inner[1][:-1]) if inner[1] else None
        if name in ("os.path.abspath", "os.path.realpath", "os.path.normpath"):
            normal = _normalize(inner[1])
            return None if normal is None else (_STR, normal)
        return None

    def eval(self, node: ast.expr) -> _Loc | None:
        if isinstance(node, ast.Name):
            if node.id == "__file__" and self._unbound("__file__"):
                return _STR, self._file
            return self._env.get(node.id)
        if isinstance(node, ast.Call):
            return self._call(node)
        if isinstance(node, ast.Attribute) and node.attr == "parent":
            base = self.eval(node.value)
            if base is None or base[0] != _PATH or not base[1]:
                return None
            return _PATH, base[1][:-1]
        if (
            isinstance(node, ast.Subscript)
            and isinstance(node.value, ast.Attribute)
            and node.value.attr == "parents"
            and isinstance(node.slice, ast.Constant)
            and type(node.slice.value) is int
        ):
            base = self.eval(node.value.value)
            up = node.slice.value + 1
            if base is None or base[0] != _PATH or up < 1 or up > len(base[1]):
                return None
            return _PATH, base[1][:-up]
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            base = self.eval(node.left)
            if base is None or base[0] != _PATH:
                return None
            joined = _join(base[1], [node.right])
            return None if joined is None else (_PATH, joined)
        return None

    def loaded(self, tree: ast.Module) -> list[str]:
        found: set[str] = set()
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            loc: _Loc | None = None
            if isinstance(func, ast.Attribute) and func.attr in _READ_METHODS:
                loc = self.eval(func.value)
                if loc is not None and loc[0] != _PATH:
                    loc = None
            elif isinstance(func, ast.Name) and func.id == "open" and node.args:
                if self._unbound("open"):
                    loc = self.eval(node.args[0])
            if loc is None:
                continue
            normal = _normalize(loc[1])
            if normal:
                found.add("/".join(normal))
        return sorted(found)


def path_load_candidates(blob: bytes, rel: str, package_dir: PackageDir = _no_package) -> list[str]:
    if not any(marker in blob for marker in PATH_LOAD_GATE):
        return []
    try:
        tree = parse_python(blob)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return []
    return _Reader(tree, rel, package_dir).loaded(tree)


def loaded_files(
    blob: bytes,
    rel: str,
    indexed: Container[str],
    package_dir: PackageDir = _no_package,
) -> list[str]:
    return [
        path
        for path in path_load_candidates(blob, rel, package_dir)
        if path != rel and path in indexed
    ]
