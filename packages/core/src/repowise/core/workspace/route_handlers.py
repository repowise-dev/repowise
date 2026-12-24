"""Which function handles a route: the one rule contracts and the route table share.

A registration either names its handler (``app.get('/x', users.list)``) or sits on
it (a decorator, an annotation, an exported ``GET``). A name is followed the way its
language would: the file itself, then what the file imports or the package it is in.
More than one candidate, or a step the source does not settle, is no answer: a wrong
handler is worse than none.

Asked after extraction, over every route of the repository, so nothing here is kept
from one read to the next.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from repowise.core.ingestion.framework_routes_js import js_bindings, module_key, resolve_module
from repowise.core.ingestion.source_mask import mask_source

if TYPE_CHECKING:
    from repowise.core.workspace.contracts import Contract
    from repowise.core.workspace.repo_index import IndexedSymbol, RepoIndex

#: Node routers, whose route is a call that takes the handler (``app.get('/x', h)``).
NODE_ROUTERS = frozenset({"express", "hono", "koa", "elysia"})
#: Frameworks whose route is an annotation, attribute or decorator on its
#: handler, or a file route's exported function. Only these may bind the symbol
#: at the route's line; anywhere else that symbol is the function registering the
#: route (``main``). A framework missing here loses a handler, never gains a
#: wrong one.
_DECLARATIVE = frozenset(
    {
        "spring", "jaxrs", "micronaut", "aspnet", "azure-functions", "nestjs",
        "apex-rest", "rust-attr", "next-app", "next-pages",
    }
)  # fmt: skip
#: Python decorators sit outside the function's span, so there the handler
#: opens below the route line; a symbol holding the line registers the route.
_PYTHON_DECORATORS = frozenset({"fastapi", "flask"})

#: One function that ends the Node routes of this many files is the last step of
#: every chain (``readUsers, respond``), not what serves them. A handler belongs to
#: one or two files, so no sampled repository comes near it otherwise.
_SHARED_FILES = 5

_QUALIFIER_RE = re.compile(r"::|\.")
#: What a bare name can call; a class, a type or a method that shares it is not that.
_JS_FUNCTION_KINDS = frozenset({"function", "variable", "constant"})
#: What a member of a module or object can be.
_JS_MEMBER_KINDS = _JS_FUNCTION_KINDS | {"method"}
#: The exported name :func:`js_bindings` gives a default import or a whole module.
_WHOLE = "default"
_JS_EXPORTED_OBJECT_RE = re.compile(r"(?:\bmodule\.exports\s*=|\bexport\s+default\b)\s*\{")
#: ``(file, object or class in it)``; None for the module itself.
_JsValue = tuple[str, str | None]
#: Barrels re-export a few levels deep; a longer chain is a cycle.
_MAX_MODULE_HOPS = 8
#: What a module is as a whole: ``export default users``, ``module.exports = new Users()``,
#: ``const users = module.exports``.
_JS_DEFAULT_RE = re.compile(
    r"(?:\bmodule\.exports\s*=|\bexport\s+default\b)\s*(?:new\s+)?(?:async\s+)?(?:(?:class|function)\s+)?"
    r"(?!(?:new|async|class|function|require)\b)([A-Za-z_$][\w$]*)\s*(?:[;({\n]|=\s*\{|$)"
    r"|\b([\w$]+)\s*=\s*(?:module\.exports|exports)\b(?!\s*\.)"
)


class RouteHandlers:
    """Finds handlers in one repository's *index*.

    *texts* are the files already read, by path. Any other file is read below
    *root*, and with no *root* a handler that needs one is not found.
    """

    def __init__(
        self, index: RepoIndex, root: Path | None = None, texts: Mapping[str, str] | None = None
    ) -> None:
        self._index = index
        self._root = root
        self._texts = texts or {}
        self._go = _GoPackages(index, root, self._text)
        self._js = _JsModules(index, self._text)

    def of(self, route: Contract) -> IndexedSymbol | None:
        """The function serving *route*, an HTTP provider, or None rather than a guess."""
        meta = route.meta or {}
        framework, expr = meta.get("framework"), meta.get("handler")
        if expr and (found := self.named(route, expr)) is not None:
            return found
        if route.line is None:
            return None
        at_line = self._index.declared_symbol_at(route.file_path, route.line)
        if at_line is None:
            return None
        if expr:
            # Several controllers have a ``findAll``; the one the route sits on is it.
            return at_line if framework in _DECLARATIVE and names(at_line, expr) else None
        if framework in _PYTHON_DECORATORS or (
            framework == "aiohttp" and self._is_decorator(route.file_path, route.line)
        ):
            return at_line if at_line.start_line >= route.line else None
        if framework == "next-app":
            # The route line is the handler's own `export`; a function below an
            # export list (`export { GET } from "./x"`) is not the one it exports.
            return at_line if at_line.start_line == route.line else None
        # An annotation stack is inside the span on the JVM and .NET, so the
        # symbol holding the line is the annotated one.
        return at_line if framework in _DECLARATIVE else None

    @staticmethod
    def shared(bound: Iterable[tuple[Contract, IndexedSymbol]]) -> list[Contract]:
        """The routes in *bound* whose function only ends them (``_SHARED_FILES``)."""
        by_symbol: dict[str, list[Contract]] = {}
        for route, symbol in bound:
            meta = route.meta or {}
            if meta.get("framework") in NODE_ROUTERS and meta.get("handler"):
                by_symbol.setdefault(symbol.symbol_id, []).append(route)
        return [
            route
            for routes in by_symbol.values()
            if len({r.file_path for r in routes}) >= _SHARED_FILES
            for route in routes
        ]

    def _is_decorator(self, file_path: str, line: int) -> bool:
        """Whether *line* opens a decorator, not a call (``router.add_get("/x", h)``)
        that the function below has nothing to do with."""
        lines = (self._text(file_path) or "").split("\n", line)
        return len(lines) >= line and lines[line - 1].lstrip().startswith("@")

    def named(self, contract: Contract, expr: str) -> IndexedSymbol | None:
        """The one function *expr*, the handler *contract*'s registration names, stands for."""
        framework = (contract.meta or {}).get("framework")
        parts = _QUALIFIER_RE.split(expr)
        if framework in NODE_ROUTERS:
            return self._js.handler(contract.file_path, contract.line, parts)
        if framework == "go":
            return self._go.handler(contract.file_path, contract.line, parts)
        if framework == "next-app":
            return self._js.declared(contract.file_path, expr)
        if len(parts) == 1:
            local = _only(self._index.symbols_for_file(contract.file_path), expr)
            if local is not None:
                return local
        found = self._index.symbol_named(expr)
        # ``symbol_named`` returns a lone candidate whatever its qualifier says.
        return found if found is not None and names(found, expr) else None

    def _text(self, rel_path: str) -> str | None:
        if rel_path in self._texts:
            return self._texts[rel_path]
        if self._root is None:
            return None
        try:
            return (self._root / rel_path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None


class _JsModules:
    """Node handlers, followed through the relative imports that name them.

    A package or an aliased spec (``@/users``) depends on settings this does not
    read, so a handler imported through one is not found.
    """

    def __init__(self, index: RepoIndex, text: Callable[[str], str | None]) -> None:
        self._index = index
        self._text = text
        self._code: dict[str, str] = {}
        self._files: dict[str, list[str]] | None = None
        self._bindings: dict[str, dict[str, tuple[str, str]]] = {}

    def handler(self, file_path: str, line: int | None, parts: list[str]) -> IndexedSymbol | None:
        """``list`` or ``users.list`` as *file_path* means it, through any number of modules."""
        head, *members = parts
        if head == "this":
            owner = self._class_around(file_path, line)
            value = None if owner is None else (file_path, owner)
        elif members:
            value = self._value(file_path, head)
        else:
            nested = (s for s in self._index.symbols_for_file(file_path) if s.kind == "function")
            return _only(nested, head) or self._function(file_path, head)
        for member in members[:-1]:
            value = None if value is None else self._member(value, member)
        return None if value is None else self._method(value, members[-1])

    def declared(
        self, file_path: str, name: str, kinds: frozenset[str] = _JS_FUNCTION_KINDS
    ) -> IndexedSymbol | None:
        """The function declared as *name* (``list``, ``users::list``) at the top of the file."""
        found = [
            s
            for s in self._index.symbols_for_file(file_path)
            if s.symbol_id == f"{file_path}::{name}" and s.kind in kinds
        ]
        return found[0] if len(found) == 1 else None

    def _function(self, file_path: str, name: str, depth: int = 0) -> IndexedSymbol | None:
        """The function *name* is in *file_path*: declared there, or imported by its name."""
        found = self.declared(file_path, name)
        if found is not None or depth > _MAX_MODULE_HOPS:
            return found
        imported = self._imported(file_path, name)
        if imported is None:
            return None
        target, exported = imported
        if exported == _WHOLE:
            default = self._default(target)
            return None if default is None else self.declared(target, default)
        return self._function(target, exported, depth + 1)

    def _value(self, file_path: str, name: str, depth: int = 0) -> _JsValue | None:
        """What *name* holds in *file_path*: a module, or an object or class declared
        there or in the module it is imported from."""
        if depth > _MAX_MODULE_HOPS:
            return None
        imported = self._imported(file_path, name)
        if imported is not None:
            target, exported = imported
            return (
                (target, None) if exported == _WHOLE else self._value(target, exported, depth + 1)
            )
        made = re.findall(
            rf"\b{re.escape(name)}\s*(?::[^=;\n]+)?=(?![=>])\s*(?:new\s+([\w$]+)\s*\()?",
            self._source(file_path),
        )
        if len(made) > 1:
            return None  # assigned again: which one a route sees is not settled
        if made and made[0]:
            return self._value(file_path, made[0], depth + 1)
        return file_path, name

    def _member(self, value: _JsValue, member: str) -> _JsValue | None:
        """The module or object *member* of a module names (``controllers.users``)."""
        file_path, owner = value
        if owner is not None:
            return None
        found = set(
            re.findall(
                rf"(?<![\w$]){re.escape(member)}\s*[:=]\s*require\s*\(\s*['\"]([^'\"]+)['\"]\s*\)"
                rf"\s*(?:[,;}}\n]|$)"
                rf"|\bexport\s*\*\s*as\s+{re.escape(member)}\s+from\s*['\"]([^'\"]+)['\"]"
                rf"|\bexport\s*\{{[^}}]*\bdefault\s+as\s+{re.escape(member)}\b[^}}]*\}}\s*from\s*"
                rf"['\"]([^'\"]+)['\"]",
                self._source(file_path),
            )
        )
        if not found:
            return self._value(file_path, member)
        if len(found) > 1:
            return None
        target = self._module(file_path, "".join(found.pop()))
        return None if target is None else (target, None)

    def _method(self, value: _JsValue, name: str) -> IndexedSymbol | None:
        """The function *name* is on a module, object or class."""
        file_path, owner = value
        if owner is not None:
            return self.declared(file_path, f"{owner}::{name}", _JS_MEMBER_KINDS)
        found = self.declared(file_path, name, _JS_MEMBER_KINDS)
        if found is not None:
            return found
        default = self._default(file_path)
        if default is None:
            # ``export default { list: wrapped(Users.list) }``: the one function so named.
            if not _JS_EXPORTED_OBJECT_RE.search(self._source(file_path)):
                return None
            own = self._index.symbols_for_file(file_path)
            return _only((s for s in own if s.kind in ("function", "method")), name)
        value = self._value(file_path, default)
        return self._method(value, name) if value is not None and value[1] is not None else None

    def _default(self, file_path: str) -> str | None:
        """The name of what a module exports as its default or whole value."""
        found = {a or b for a, b in _JS_DEFAULT_RE.findall(self._source(file_path))}
        return found.pop() if len(found) == 1 else None

    def _imported(self, file_path: str, name: str) -> tuple[str, str] | None:
        """``(file, exported name)`` *name* is imported as in *file_path*."""
        if file_path not in self._bindings:
            self._bindings[file_path] = js_bindings(self._source(file_path))
        found = self._bindings[file_path].get(name)
        target = None if found is None else self._module(file_path, found[0])
        return None if found is None or target is None else (target, found[1])

    def _module(self, file_path: str, spec: str) -> str | None:
        """The one indexed file a relative *spec* names."""
        module = resolve_module(file_path, spec)
        if module is None:
            return None
        if self._files is None:
            self._files = {}
            for path in self._index.files():
                self._files.setdefault(module_key(path), []).append(path)
        files = self._files.get(module, ())
        return files[0] if len(files) == 1 else None

    def _class_around(self, file_path: str, line: int | None) -> str | None:
        for s in self._index.symbols_for_file(file_path) if line is not None else ():
            if s.kind == "class" and s.start_line <= line <= s.end_line:
                return s.name
        return None

    def _source(self, file_path: str) -> str:
        """*file_path*'s text, its comments blanked."""
        if file_path not in self._code:
            self._code[file_path] = mask_source(self._text(file_path) or "", ".js")
        return self._code[file_path]


class _GoPackages:
    """Go handlers, read through :class:`GoSelectorTypes` over the stored symbols.

    Built on the first Go route that asks. An import is followed into the
    repository through its ``go.mod`` modules, so an aliased import
    (``api "…/server/api/v1"``) reaches its directory.
    """

    def __init__(
        self, index: RepoIndex, root: Path | None, text: Callable[[str], str | None]
    ) -> None:
        self._index = index
        self._root = root
        self._text = text
        self._types: Any = None
        self._modules: tuple[tuple[str, str], ...] | None = None
        self._dirs: dict[str, list[str]] = {}

    def handler(self, file_path: str, line: int | None, parts: list[str]) -> IndexedSymbol | None:
        """``List`` in the file's package, ``users.List`` in an imported one, or a
        method off a value (``a.users.List``) whose type the declarations spell."""
        types = self._walk()
        if line is not None:
            # Asked first: a local named like a type (``EmailApi := api.Group.EmailTest``)
            # is the method it holds, not the type its name matches.
            method = types.method_at(file_path, line, parts)
            if method is not None or types.is_local(file_path, line, parts[0]):
                return method
        if len(parts) == 1:
            package = posixpath.dirname(file_path)
        elif len(parts) == 2:
            package = types.imported_package(file_path, parts[0])
        else:
            package = None
        if package is None:
            return None
        declared = (s for f in self._dirs.get(package, ()) for s in self._index.symbols_for_file(f))
        return _only((s for s in declared if s.kind != "method"), parts[-1])

    def _walk(self) -> Any:
        if self._types is None:
            from repowise.core.ingestion.languages.go_selector_types import GoSelectorTypes

            for f in self._index.files():
                if f.endswith(".go"):
                    self._dirs.setdefault(posixpath.dirname(f), []).append(f)
            self._types = GoSelectorTypes(
                # A package variable or type is a stored symbol, so its file is listed.
                lambda package: self._dirs.get(package, []),
                lambda path: self._text(path) or "",
                self._imported_dir,
                self._method_of,
                declared=True,
            )
        return self._types

    def _imported_dir(self, file_path: str, local: str) -> str | None:
        imported = self._types.facts(file_path).imports.get(local)
        if imported is None:
            return None
        if self._modules is None:
            from repowise.core.ingestion.resolvers.go import read_go_modules

            self._modules = read_go_modules(self._root)
        for module_dir, module in self._modules:  # longest module path first
            if imported == module or imported.startswith(module + "/"):
                rest = imported[len(module) :].strip("/")
                package = posixpath.join(module_dir, rest) if module_dir else rest
                return package if package in self._dirs else None
        return None

    def _method_of(self, package: str, type_name: str, method: str) -> IndexedSymbol | None:
        found = [
            sym
            for f in self._dirs.get(package, ())
            for sym in self._index.symbols_for_file(f)
            if sym.name == method
            and sym.kind == "method"
            and _QUALIFIER_RE.split(sym.qualified_name)[-2:] == [type_name, method]
        ]
        return found[0] if len(found) == 1 else None


def names(symbol: IndexedSymbol, expr: str) -> bool:
    """Whether *symbol* is what *expr* spells: its name, and a qualifier its own."""
    parts = _QUALIFIER_RE.split(expr)
    if symbol.name != parts[-1]:
        return False
    return len(parts) == 1 or _QUALIFIER_RE.split(symbol.qualified_name)[-2:] == parts[-2:]


def _only(symbols: Iterable[IndexedSymbol], name: str) -> IndexedSymbol | None:
    found = [s for s in symbols if s.name == name]
    return found[0] if len(found) == 1 else None
