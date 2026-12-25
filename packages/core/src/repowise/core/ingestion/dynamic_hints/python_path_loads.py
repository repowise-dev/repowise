from __future__ import annotations

import ast
from collections import Counter
from collections.abc import Callable, Container, Iterable

from repowise.core.pyparse import parse_python

_PATH = "path"
_STR = "str"
_PATH_CLASSES = frozenset({"pathlib.Path"})
_FILES_FUNCS = frozenset({"importlib.resources.files"})
_OWN_PACKAGE_NAMES = frozenset({"__package__", "__name__"})
_READ_METHODS = frozenset({"read_text", "read_bytes", "open"})
_READ_MARKERS = tuple(method.encode("ascii") for method in sorted(_READ_METHODS))
_PATH_METHODS = frozenset({"joinpath", "resolve", "absolute"})
_NORMALIZING_OS_FUNCS = frozenset({"os.path.abspath", "os.path.realpath", "os.path.normpath"})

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


_SCOPE_NODES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)
_NAMED_BINDERS = (
    ast.FunctionDef,
    ast.AsyncFunctionDef,
    ast.ClassDef,
    ast.ExceptHandler,
    ast.MatchAs,
    ast.MatchStar,
)


def _bound_name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id if isinstance(node.ctx, (ast.Store, ast.Del)) else None
    if isinstance(node, ast.arg):
        return node.arg
    if isinstance(node, _NAMED_BINDERS):
        return node.name
    if isinstance(node, ast.MatchMapping):
        return node.rest
    return None


def _plain_import_bindings(node: ast.Import) -> list[tuple[str, str]]:
    bound = []
    for alias in node.names:
        local = alias.asname or alias.name.split(".")[0]
        bound.append((local, _canonical(alias.name if alias.asname else local)))
    return bound


def _from_import_bindings(node: ast.ImportFrom) -> list[tuple[str, str]]:
    module = node.module if node.level == 0 and node.module else ""
    return [
        (alias.asname or alias.name, _canonical(f"{module}.{alias.name}") if module else "")
        for alias in node.names
        if alias.name != "*"
    ]


def _import_bindings(node: ast.AST) -> list[tuple[str, str]]:
    if isinstance(node, ast.Import):
        return _plain_import_bindings(node)
    if isinstance(node, ast.ImportFrom):
        return _from_import_bindings(node)
    return []


def _is_read_call(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if isinstance(func, ast.Attribute):
        return func.attr in _READ_METHODS
    return isinstance(func, ast.Name) and func.id == "open"


def _tagged(kind: str, parts: tuple[str, ...] | None) -> _Loc | None:
    return None if parts is None else (kind, parts)


def _os_path_unary(name: str, parts: tuple[str, ...]) -> _Loc | None:
    if name == "os.path.dirname":
        return (_STR, parts[:-1]) if parts else None
    if name in _NORMALIZING_OS_FUNCS:
        return _tagged(_STR, _normalize(parts))
    return None


class _Scope:
    __slots__ = ("counts", "declared", "import_counts", "imported", "is_class")

    def __init__(self, is_class: bool = False) -> None:
        self.counts: Counter[str] = Counter()
        self.imported: dict[str, set[str]] = {}
        self.import_counts: Counter[str] = Counter()
        self.declared: set[str] = set()
        self.is_class = is_class


_Chain = tuple[_Scope, ...]


class _Bindings:
    def __init__(self, tree: ast.Module) -> None:
        self.module = _Scope()
        self.total: Counter[str] = Counter()
        self.star = False
        self.read_calls: list[tuple[ast.Call, _Chain]] = []
        self._views: dict[tuple[int, ...], _Scope] = {}
        stack: list[tuple[ast.AST, _Chain]] = [(tree, (self.module,))]
        while stack:
            node, chain = stack.pop()
            inner = self._record(node, chain)
            stack.extend((child, inner) for child in reversed(list(ast.iter_child_nodes(node))))

    def _note(self, node: ast.AST, chain: _Chain) -> None:
        if _is_read_call(node):
            self.read_calls.append((node, chain))
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            chain[-1].declared.update(node.names)
        elif isinstance(node, ast.ImportFrom) and any(a.name == "*" for a in node.names):
            self.star = True

    def _record(self, node: ast.AST, chain: _Chain) -> _Chain:
        self._note(node, chain)
        for local, qualified in _import_bindings(node):
            self._bind(chain, local, qualified)
        name = _bound_name(node)
        if name:
            self._bind(chain, name)
        if isinstance(node, _SCOPE_NODES):
            enclosing = tuple(scope for scope in chain if not scope.is_class)
            return (*enclosing, _Scope(isinstance(node, ast.ClassDef)))
        return chain

    def _bind(self, chain: _Chain, name: str, qualified: str | None = None) -> None:
        self.total[name] += 1
        targets = chain if name in chain[-1].declared else chain[-1:]
        for scope in targets:
            scope.counts[name] += 1
            if qualified is not None:
                scope.import_counts[name] += 1
                scope.imported.setdefault(name, set()).add(qualified)

    def view(self, chain: _Chain) -> _Scope:
        key = tuple(id(scope) for scope in chain)
        merged = self._views.get(key)
        if merged is None:
            merged = _Scope()
            for scope in chain:
                merged.counts.update(scope.counts)
                merged.import_counts.update(scope.import_counts)
                for name, heads in scope.imported.items():
                    merged.imported.setdefault(name, set()).update(heads)
            self._views[key] = merged
        return merged


class _Reader:
    def __init__(self, tree: ast.Module, rel: str, package_dir: PackageDir) -> None:
        self._file = _parts(rel)
        self._package_dir = package_dir
        self._bindings = _Bindings(tree)
        self._scope = self._bindings.module
        self._env: dict[str, _Loc] = {}
        for stmt in tree.body:
            target, value = self._module_assignment(stmt)
            if target is None or value is None or self._bindings.total[target] != 1:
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
        return (
            self._scope.counts[name] == 0
            and name not in self._scope.imported
            and not self._bindings.star
        )

    def _qualified(self, node: ast.expr) -> str | None:
        attrs: list[str] = []
        while isinstance(node, ast.Attribute):
            attrs.append(node.attr)
            node = node.value
        if not isinstance(node, ast.Name):
            return None
        heads = self._scope.imported.get(node.id, set())
        if len(heads) != 1 or self._scope.counts[node.id] != self._scope.import_counts[node.id]:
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
        if isinstance(func, ast.Attribute) and func.attr in _PATH_METHODS:
            return self._path_method(func, node)
        name = self._qualified(func)
        if name is None or node.keywords or not node.args:
            return None
        if name in _FILES_FUNCS:
            return _tagged(_PATH, self._files_root(node.args[0]) if len(node.args) == 1 else None)
        return self._wrapping_call(name, node.args)

    def _path_method(self, func: ast.Attribute, node: ast.Call) -> _Loc | None:
        base = self._path_eval(func.value)
        if base is None or node.keywords:
            return None
        if func.attr == "joinpath":
            return _tagged(_PATH, _join(base, node.args))
        return None if node.args else _tagged(_PATH, _normalize(base))

    def _wrapping_call(self, name: str, args: list[ast.expr]) -> _Loc | None:
        inner = self.eval(args[0])
        if inner is None:
            return None
        if name in _PATH_CLASSES:
            return (_PATH, inner[1]) if len(args) == 1 else None
        if name == "os.path.join":
            return _tagged(_STR, _join(inner[1], args[1:]))
        return _os_path_unary(name, inner[1]) if len(args) == 1 else None

    def _path_eval(self, node: ast.expr) -> tuple[str, ...] | None:
        loc = self.eval(node)
        return loc[1] if loc is not None and loc[0] == _PATH else None

    def _name(self, node: ast.Name) -> _Loc | None:
        if node.id == "__file__" and self._unbound("__file__"):
            return _STR, self._file
        return self._env.get(node.id)

    def _parent(self, node: ast.Attribute) -> _Loc | None:
        base = self._path_eval(node.value)
        return (_PATH, base[:-1]) if base else None

    def _parents_index(self, node: ast.Subscript) -> _Loc | None:
        if not (
            isinstance(node.value, ast.Attribute)
            and node.value.attr == "parents"
            and isinstance(node.slice, ast.Constant)
            and type(node.slice.value) is int
        ):
            return None
        base = self._path_eval(node.value.value)
        up = node.slice.value + 1
        if base is None or up < 1 or up > len(base):
            return None
        return _PATH, base[:-up]

    def _divide(self, node: ast.BinOp) -> _Loc | None:
        base = self._path_eval(node.left) if isinstance(node.op, ast.Div) else None
        return None if base is None else _tagged(_PATH, _join(base, [node.right]))

    def eval(self, node: ast.expr) -> _Loc | None:
        if isinstance(node, ast.Name):
            return self._name(node)
        if isinstance(node, ast.Call):
            return self._call(node)
        if isinstance(node, ast.Attribute):
            return self._parent(node) if node.attr == "parent" else None
        if isinstance(node, ast.Subscript):
            return self._parents_index(node)
        if isinstance(node, ast.BinOp):
            return self._divide(node)
        return None

    def _read_target(self, node: ast.Call) -> _Loc | None:
        func = node.func
        if isinstance(func, ast.Attribute):
            loc = self.eval(func.value)
            return loc if loc is not None and loc[0] == _PATH else None
        if node.args and self._unbound("open"):
            return self.eval(node.args[0])
        return None

    def loaded(self) -> list[str]:
        found: set[str] = set()
        for node, chain in self._bindings.read_calls:
            self._scope = self._bindings.view(chain)
            loc = self._read_target(node)
            normal = None if loc is None else _normalize(loc[1])
            if normal:
                found.add("/".join(normal))
        return sorted(found)


def may_load_by_path(blob: bytes) -> bool:
    """Whether the text names a place to load from and a way to read it.

    Parsing costs far more than these searches. ``files`` counts only when it was
    imported from ``importlib``. Shortcut: ``files ("pkg")`` with a space and
    ``files`` imported under another name are not seen.
    """
    rooted = b"__file__" in blob or (b"files(" in blob and b"importlib" in blob)
    return rooted and any(marker in blob for marker in _READ_MARKERS)


def path_load_candidates(blob: bytes, rel: str, package_dir: PackageDir = _no_package) -> list[str]:
    if not may_load_by_path(blob):
        return []
    try:
        tree = parse_python(blob)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return []
    return _Reader(tree, rel, package_dir).loaded()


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
