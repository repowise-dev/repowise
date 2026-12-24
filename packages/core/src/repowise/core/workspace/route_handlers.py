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
from typing import TYPE_CHECKING, Any, NamedTuple

from repowise.core.ingestion.framework_routes_js import (
    JS_EXTS,
    binding_pairs,
    module_key,
    resolve_module,
)
from repowise.core.ingestion.js_exports import DEFAULT, JsExports, JsScopes, Ref, js_exports
from repowise.core.ingestion.source_mask import mask_source
from repowise.core.workspace.origins import HANDLER_WRAPS_KEY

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
        "apex-rest", "rocket", "rust-attr", "poem", "next-app", "next-pages",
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
#: What is a function whatever it holds, unlike a constant.
_CALLABLE_KINDS = frozenset({"function", "method"})
#: ``const users = require('./users').create(db)`` or ``const { list } = require('./users')(db)``:
#: not the module, nor its member.
_MADE_FROM_REQUIRE_RE = re.compile(
    r"\b(?:const|let|var)\s+(?:([\w$]+)\s*=\s*require\s*\([^()\n]*\)\s*(?:\(|\.\s*[\w$]+\s*[.(])"
    r"|\{([^{}]*)\}\s*=\s*require\s*\([^()\n]*\)\s*[.(])"
)
#: What a Go handler takes, in any of the routers read, and what one returns. A
#: plain ``context.Context`` is not a request: every service method takes one.
_GO_REQUEST = r"(?:(?<![^*\w]context\.)\b\w*Context|\b(?:\w*Ctx|ResponseWriter|Request))\b"
_GO_REQUEST_RE = re.compile(_GO_REQUEST)
#: ``import gocontext "context"``, beside a router's own ``context`` package.
_GO_CONTEXT_ALIAS_RE = re.compile(r'^\s*(?:import\s+)?([A-Za-z]\w*)\s+"context"', re.M)
_GO_ANSWER_RE = re.compile(r"$|.*[Ee]rror\b")
#: What a Go function making a handler returns.
_GO_HANDLER_RE = re.compile(
    r"(?:\w+\.)?Handler(?:Func)?$"
    rf"|func\([^()]*{_GO_REQUEST}[^()]*\)\s*(?:$|.*[Ee]rror\b)"
)
#: The declaration a Go package name stands in, alone or in a block.
_GO_DECLARES_RE = re.compile(r"(const|var|func|type)\b")
_GO_LITERAL_RE = re.compile(r"\s*(?:var\s+)?\w+[^=\n]*=\s*(?:[\"`\d-]|(?:true|false)\b)")
_GO_RECEIVER_RE = re.compile(r"^func \([^()]*\) ")
#: A Node handler's parameters: a request and more, or the one context Koa and Hono pass.
#: One that takes an error first answers only for a failed request.
_NODE_REQUEST_RE = re.compile(
    r"(?:(?!=>)[^(])*?(?:\((?!\s*(?:_?err(?:or)?|e)\b)(?:[^(),]+,[^()]*|\s*(?:ctx|context|c)\b[^(),]*)\)"
    r"|\b(?:ctx|context|c)\s*=>)"
)
#: ``next()``, with no error, is Node middleware: what answers comes after it.
_PASSES_ON_RE = re.compile(r"\bnext\s*\(\s*\)")
#: ``return (req, res) => ...``, ``() => async function ...``
_RETURNS_RE = re.compile(
    r"(?:\breturn\b|=>)\s*(?:async\s+)?"
    r"(?:function\b|[\w$]+\s*=>|\([^()]*\)\s*(?::[^=(){};]{1,200})?=>)"
)
#: ``(file, object or class in it)``; None for the module itself.
_JsValue = tuple[str, str | None]
#: A barrel that imports a name and exports it takes two; a longer chain is a cycle.
_MAX_MODULE_HOPS = 12
#: Likewise for the parents and traits of a PHP class.
_MAX_PARENTS = 12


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
        self._php = _PhpClasses(index, root, self._text)

    def of(self, route: Contract) -> IndexedSymbol | None:
        """The function serving *route*, an HTTP provider, or None rather than a guess."""
        meta = route.meta or {}
        framework, expr = meta.get("framework"), meta.get("handler")
        if expr and (found := self.named(route, expr)) is not None:
            return found
        if wraps := meta.get(HANDLER_WRAPS_KEY):
            return self._wrapped(route, wraps)
        if route.line is None:
            return None
        at_line = self._index.declared_symbol_at(route.file_path, route.line)
        if at_line is None:
            return None
        if expr and not names(at_line, expr):
            return None  # several have the name, and the one the route sits on is none of them
        return at_line if self._sits_on(route, framework, at_line) else None

    def _wrapped(self, route: Contract, wraps: list[str]) -> IndexedSymbol | None:
        """The one function among the names a wrapped handler is given.

        Every other name must be settled as something else (a permission constant):
        with two functions, or a name this cannot place, which one answers is not said.
        The name found becomes the route's handler.
        """
        node = (route.meta or {}).get("framework") in NODE_ROUTERS
        if node and len(wraps) > 1:
            return None  # a JavaScript constant may hold a function (``const list = wrap(...)``)
        found = {name: self.named(route, name.removesuffix("()")) for name in wraps}
        functions = [n for n, s in found.items() if s is not None and s.kind in _CALLABLE_KINDS]
        if len(functions) != 1 or not all(
            s is not None and (name in functions or self._is_literal(s))
            for name, s in found.items()
        ):
            return None  # a Go variable may hold a handler (``var Users = http.HandlerFunc(...)``)
        (name,) = functions
        symbol = found[name]
        if symbol is None or not self._answers(symbol, made=name.endswith("()"), node=node):
            return None
        del route.meta[HANDLER_WRAPS_KEY]
        route.meta["handler"] = name.removesuffix("()")
        return symbol

    def _is_literal(self, symbol: IndexedSymbol) -> bool:
        """Whether *symbol*, a Go package name, can hold no function: a constant, or a
        variable set to a string, number or flag."""
        lines = (self._text(symbol.file_path) or "").split("\n")[: symbol.start_line]
        opened = next((m for line in reversed(lines) if (m := _GO_DECLARES_RE.match(line))), None)
        if opened is None:
            return False
        return opened[1] == "const" or bool(_GO_LITERAL_RE.match(lines[-1]))

    def _answers(self, symbol: IndexedSymbol, *, made: bool, node: bool) -> bool:
        """Whether *symbol* looks like a handler, or with *made* like what returns one.

        A wrapper is also given what is neither: a service, a converter, a check that
        passes the request on.
        """
        if not node:
            signature = _GO_RECEIVER_RE.sub("", symbol.signature)
            if alias := _GO_CONTEXT_ALIAS_RE.search(self._text(symbol.file_path) or ""):
                signature = re.sub(rf"\b{alias[1]}\.Context\b", "context.Context", signature)
            takes, _, returns = signature.partition(" -> ")
            if made:
                return bool(_GO_HANDLER_RE.match(returns.strip()))
            taken = takes[takes.find("(") :]  # not the function's own name (``withCtx``)
            return bool(_GO_REQUEST_RE.search(taken) and _GO_ANSWER_RE.match(returns))
        body = self._js.body(symbol)
        looks = _RETURNS_RE.search(body) if made else _NODE_REQUEST_RE.match(body)
        return bool(looks) and not _PASSES_ON_RE.search(body)

    def _sits_on(self, route: Contract, framework: str | None, symbol: IndexedSymbol) -> bool:
        """Whether *symbol*, the one at *route*'s line, is what the registration is written on."""
        line = route.line or 0
        if framework in _PYTHON_DECORATORS or (
            framework == "aiohttp" and self._is_decorator(route.file_path, line)
        ):
            return symbol.start_line >= line
        if framework == "actix":
            # A macro is written on its handler, `.route("/x", web::get().to(h))` in the
            # function that registers it.
            return self._is_decorator(route.file_path, line)
        if framework == "next-app":
            # The route line is the handler's own `export`; a function below an
            # export list (`export { GET } from "./x"`) is not the one it exports.
            return symbol.start_line == line
        # An annotation stack is inside the span on the JVM and .NET, so the
        # symbol holding the line is the annotated one.
        return framework in _DECLARATIVE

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
        """Whether *line* opens a decorator or an attribute, not a call
        (``router.add_get("/x", h)``) that the function below has nothing to do with."""
        lines = (self._text(file_path) or "").split("\n", line)
        return len(lines) >= line and lines[line - 1].lstrip().startswith(("@", "#["))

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
        if framework == "laravel":
            return self._php.handler(contract.file_path, *parts) if len(parts) == 2 else None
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
        self._exports: dict[str, JsExports] = {}
        self._exported: dict[tuple[str, str], tuple[str, Ref] | None] = {}
        self._scopes: dict[str, JsScopes] = {}

    def handler(self, file_path: str, line: int | None, parts: list[str]) -> IndexedSymbol | None:
        """``list`` or ``users.list`` as *file_path* means it, through any number of modules."""
        head, *members = parts
        if head == "this":
            owner = self._class_around(file_path, line)
            return self._path((file_path, owner), members) if owner is not None else None
        local: list[int] = []
        if line is not None:
            scopes = self._scopes_of(file_path)
            if scopes.is_parameter(line, head):
                return None
            local = scopes.local_lines(line, head)
        if members:
            if local and head in self._imports(file_path):
                return None  # hides the import
            return self._path(self._value(file_path, head), members)
        if local:
            own = self._index.symbols_for_file(file_path)
            return _only((s for s in own if s.kind == "function" and s.start_line in local), head)
        return self._function(file_path, head)

    def declared(
        self, file_path: str, name: str, kinds: frozenset[str] = _JS_FUNCTION_KINDS
    ) -> IndexedSymbol | None:
        """The function declared as *name* (``list``, ``users::list``) at the top of the file."""
        found = [
            s
            for s in self._index.symbols_for_file(file_path)
            if s.symbol_id == f"{file_path}::{name}"
            and s.kind in kinds
            # An unnamed function adds nothing to the id of one declared inside it.
            and not self._scopes_of(file_path).in_block(s.start_line, name)
        ]
        return found[0] if len(found) == 1 else None

    def _function(self, file_path: str, name: str, depth: int = 0) -> IndexedSymbol | None:
        """The function *name* is in *file_path*: declared there, or imported by its name."""
        found = self.declared(file_path, name)
        if found is not None or depth > _MAX_MODULE_HOPS:
            return found
        imported = self._imported(file_path, name)
        return None if imported is None else self._exported_function(*imported, depth + 1)

    def _exported_function(self, file_path: str, name: str, depth: int = 0) -> IndexedSymbol | None:
        """The function *file_path* exports as *name*."""
        exported = self._export(file_path, name)
        if exported is None or depth > _MAX_MODULE_HOPS:
            return None
        file_path, ref = exported
        if ref == Ref():  # `exports.list = require('./list')`
            return self._exported_function(file_path, DEFAULT, depth + 1)
        written = [
            s
            for s in self._index.symbols_for_file(file_path)
            if s.name == name and s.start_line == ref.line and s.kind in _JS_MEMBER_KINDS
        ]
        if written:
            return written[0] if len(written) == 1 else None
        return self._stands_for(file_path, ref, depth) if ref.name else None

    def _stands_for(self, file_path: str, ref: Ref, depth: int) -> IndexedSymbol | None:
        """The function of *file_path* that *ref* names."""
        if len(ref.name) == 1:
            found = self._function(file_path, ref.name[0], depth + 1)
        else:
            value = self._value(file_path, ref.name[0], depth + 1)
            found = self._path(value, list(ref.name[1:]), depth + 1)
        # ``exports.Tour = factory.list(Tour)``: a call given a model or a schema makes
        # the handler. Only one given a function wraps it.
        made = ref.line is not None and found is not None
        return None if made and found.kind not in _CALLABLE_KINDS else found

    def _export(self, file_path: str, name: str) -> tuple[str, Ref] | None:
        """What *file_path* exports as *name*, and the file that says so, past re-exports."""
        asked = file_path, name
        if asked not in self._exported:
            self._exported[asked] = None  # one that leads back to itself exports nothing
            said = {self._said(f, name) for f in self._exporting(file_path, name)}
            self._exported[asked] = said.pop() if len(said) == 1 else None
        return self._exported[asked]

    def _exporting(self, file_path: str, name: str) -> list[str]:
        """The files that name the export *name* of *file_path*: itself, else those its
        ``export *`` reach first."""
        found, asked, seen = [], [file_path], {file_path}
        while asked:
            path = asked.pop()
            exports = self._exports_of(path)
            if name in exports.names:
                found.append(path)
            elif name != DEFAULT:
                targets = {self._module(path, spec) for spec in exports.stars}
                new = {t for t in targets if t is not None} - seen
                seen |= new
                asked.extend(new)
        return found

    def _said(self, file_path: str, name: str) -> tuple[str, Ref] | None:
        """What *file_path* itself says *name* is, followed through any re-export."""
        refs = self._exports_of(file_path).names[name]
        if len(refs) != 1:
            return None  # said twice: which one is not settled
        (ref,) = refs
        if ref.spec is None:
            return file_path, ref
        target = self._module(file_path, ref.spec)
        if target is None:
            return None
        return self._export(target, ref.name[0]) if ref.name else (target, Ref())

    def _exports_of(self, file_path: str) -> JsExports:
        if file_path not in self._exports:
            self._exports[file_path] = js_exports(self._source(file_path))
        return self._exports[file_path]

    def _scopes_of(self, file_path: str) -> JsScopes:
        if file_path not in self._scopes:
            self._scopes[file_path] = JsScopes(self._text(file_path) or "")
        return self._scopes[file_path]

    def _value(self, file_path: str, name: str, depth: int = 0) -> _JsValue | None:
        """What *name* holds in *file_path*: a module, or an object or class declared
        there or in the module it is imported from."""
        if depth > _MAX_MODULE_HOPS:
            return None
        imported = self._imported(file_path, name)
        if imported is not None:
            target, exported = imported
            if exported == DEFAULT:
                return target, None
            return self._exported_value(target, exported, depth + 1)
        if name in self._imports(file_path):
            return None
        made = re.findall(
            rf"(?<![\w$.]){re.escape(name)}\s*(?::[^=;\n]{{1,200}})?=(?![=>])\s*(?:new\s+([\w$]+)\s*\()?",
            self._source(file_path),
        )
        if len(made) > 1:
            return None  # assigned again: which one a route sees is not settled
        if made and made[0]:
            return self._value(file_path, made[0], depth + 1)
        return file_path, name

    def _exported_value(self, file_path: str, name: str, depth: int = 0) -> _JsValue | None:
        found = self._export(file_path, name)
        if found is None:
            return None
        target, ref = found
        if ref == Ref():
            return target, None
        if len(ref.name) != 1 or ref.line is not None:
            return None
        return self._value(target, ref.name[0], depth + 1)

    def _path(
        self, value: _JsValue | None, members: list[str], depth: int = 0
    ) -> IndexedSymbol | None:
        """The function *members* lead to from *value* (``controllers`` + ``users.list``)."""
        for member in members[:-1]:
            if value is None or value[1] is not None:
                return None
            value = self._exported_value(value[0], member, depth)
        return None if value is None or not members else self._method(value, members[-1], depth)

    def _method(self, value: _JsValue, name: str, depth: int = 0) -> IndexedSymbol | None:
        """The function *name* is on a module, object or class."""
        file_path, owner = value
        if owner is not None:
            return self.declared(file_path, f"{owner}::{name}", _JS_MEMBER_KINDS)
        if depth > _MAX_MODULE_HOPS:
            return None
        whole = self._exported_value(file_path, DEFAULT, depth)
        member = None if whole in (None, value) else self._method(whole, name, depth + 1)
        if self._export(file_path, name) is None:
            return None if self._exporting(file_path, name) else member
        # An import of the module and one of its default read alike here, so a function
        # exported by the name and another on the default are two candidates.
        found = self._exported_function(file_path, name, depth)
        return found if member is None or member == found else None

    def _imports(self, file_path: str) -> dict[str, tuple[str, str]]:
        if file_path not in self._bindings:
            source = self._source(file_path)
            said: dict[str, set[tuple[str, str]]] = {}
            for name, imported in binding_pairs(source):
                said.setdefault(name, set()).add(imported)
            # Two functions may each require another module by one name.
            bindings = {name: of.pop() for name, of in said.items() if len(of) == 1}
            for made in _MADE_FROM_REQUIRE_RE.finditer(source):
                for name in [made[1]] if made[1] else made[2].split(","):
                    bindings.pop(name.split(":")[-1].strip(), None)
            self._bindings[file_path] = bindings
        return self._bindings[file_path]

    def _imported(self, file_path: str, name: str) -> tuple[str, str] | None:
        """``(file, exported name)`` *name* is imported as in *file_path*."""
        found = self._imports(file_path).get(name)
        target = None if found is None else self._module(file_path, found[0])
        return None if found is None or target is None else (target, found[1])

    def _module(self, file_path: str, spec: str) -> str | None:
        """The one file a relative *spec* names; a barrel holds no symbol, so it is
        looked for on disk."""
        module = resolve_module(file_path, spec)
        if module is None:
            return None
        if self._files is None:
            self._files = {}
            for path in self._index.files():
                self._files.setdefault(module_key(path), []).append(path)
        if module not in self._files:
            barrels = [f"{module}{sep}{ext}" for sep in ("", "/index") for ext in JS_EXTS]
            self._files[module] = [p for p in barrels if self._text(p) is not None]
        files = self._files[module]
        return files[0] if len(files) == 1 else None

    def _class_around(self, file_path: str, line: int | None) -> str | None:
        for s in self._index.symbols_for_file(file_path) if line is not None else ():
            if s.kind == "class" and s.start_line <= line <= s.end_line:
                return s.name
        return None

    def body(self, symbol: IndexedSymbol) -> str:
        """The lines of *symbol*, comments blanked."""
        lines = self._source(symbol.file_path).split("\n")
        return "\n".join(lines[symbol.start_line - 1 : symbol.end_line])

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
        files = self._dirs.get(package, ())
        if not file_path.endswith("_test.go"):
            files = [f for f in files if not f.endswith("_test.go")]
        declared = (s for f in files for s in self._index.symbols_for_file(f))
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


class _PhpClasses:
    """Laravel handlers, a method of a class the route file's ``use`` clauses name.

    The class is found by its full name, as the import graph finds it, so controllers
    that share a short name stay apart. A class the repository declares twice, or not
    at all, settles nothing.
    """

    def __init__(
        self, index: RepoIndex, root: Path | None, text: Callable[[str], str | None]
    ) -> None:
        self._index = index
        self._root = root
        self._text = text
        self._context: Any = None
        self._qualifiers: dict[str, Callable[[str], str]] = {}
        self._namespaces: dict[str, str | None] = {}
        self._shapes: dict[str, _PhpClass] = {}

    def handler(self, file_path: str, cls: str, method: str) -> IndexedSymbol | None:
        """The function ``cls::method`` is, as *file_path* means the class."""
        try:
            return self._method(self._full_name(file_path, cls), method)
        except LookupError:
            return None

    def _method(self, fqn: str, name: str, depth: int = 0) -> IndexedSymbol | None:
        """The method *name* of class *fqn*: its own, else a trait's, else its parent's.

        Raises LookupError where the answer rests on a class that is not settled: a
        trait or parent in ``vendor/`` may declare the method too.
        """
        if depth > _MAX_PARENTS:
            raise LookupError(fqn)
        cls = self._class(fqn)
        path = cls.file_path
        own = f"{cls.symbol_id}::{name}".lower()  # PHP method names ignore case
        found = [
            s
            for s in self._index.symbols_for_file(path)
            if s.kind == "method" and s.symbol_id.lower() == own
        ]
        # A trait may only ask for the method (``abstract function show();``).
        if found and (cls.kind == "class" or name.lower() not in self._shape(cls).abstract):
            return found[0]
        shape = self._shape(cls)
        if re.search(rf"\b{name}\b", shape.renames, re.I):
            raise LookupError(name)
        used = (self._method(self._full_name(path, t), name, depth + 1) for t in shape.traits)
        from_traits = [method for method in used if method is not None]
        if len(from_traits) > 1:
            raise LookupError(name)
        if from_traits or shape.parent is None:
            return from_traits[0] if from_traits else None
        return self._method(self._full_name(path, shape.parent), name, depth + 1)

    def _class(self, fqn: str) -> IndexedSymbol:
        """The one class or trait *fqn* names."""
        from repowise.core.ingestion.resolvers import ResolverContext
        from repowise.core.ingestion.resolvers.php import resolve_php_class

        namespace, _, short = fqn.rpartition("\\")
        declared = [
            s
            for s in self._index.symbols_named(short)
            if s.kind in ("class", "trait")
            and s.file_path.endswith(".php")
            and (self._namespace(s.file_path) or "").lower() == namespace.lower()
        ]
        if len(declared) != 1:
            raise LookupError(fqn)
        if self._context is None:
            self._context = ResolverContext(
                path_set=set(self._index.files()), stem_map={}, graph=None, repo_path=self._root
            )
        if resolve_php_class(fqn, self._context) != declared[0].file_path:
            raise LookupError(fqn)
        return declared[0]

    def _full_name(self, file_path: str, cls: str) -> str:
        """*cls*, as written in *file_path*, with its namespace."""
        if file_path not in self._qualifiers:
            from repowise.core.ingestion.languages.php_same_namespace import php_name_qualifier

            self._qualifiers[file_path] = php_name_qualifier(file_path, self._text(file_path) or "")
        return self._qualifiers[file_path](cls)

    def _namespace(self, file_path: str) -> str | None:
        if file_path not in self._namespaces:
            from repowise.core.ingestion.languages.php_same_namespace import file_namespace

            self._namespaces[file_path] = file_namespace(self._text(file_path) or "")
        return self._namespaces[file_path]

    def _shape(self, cls: IndexedSymbol) -> _PhpClass:
        if cls.symbol_id not in self._shapes:
            self._shapes[cls.symbol_id] = _php_class(self._text(cls.file_path) or "", cls.name)
        return self._shapes[cls.symbol_id]


class _PhpClass(NamedTuple):
    """What a PHP class or trait takes from others, each as written."""

    parent: str | None
    traits: list[str]
    #: The ``{ index as show; }`` of its ``use`` clauses.
    renames: str
    #: Its abstract methods, lower case.
    abstract: set[str]


def _php_class(text: str, name: str) -> _PhpClass:
    """The class or trait *name* of a PHP file. Raises LookupError when it cannot be read."""
    from tree_sitter import Parser

    from repowise.core.ingestion.parser.grammars import _get_language

    language = _get_language("php")
    nodes = [Parser(language).parse(text.encode()).root_node] if language is not None else []
    while nodes:
        node = nodes.pop()
        named = node.child_by_field_name("name")
        if node.type not in ("class_declaration", "trait_declaration") or (
            named is None or named.text != name.encode()
        ):
            nodes.extend(node.named_children)
            continue
        parent, traits, renames, abstract = None, [], "", set()
        body = node.child_by_field_name("body")
        for child in [*node.named_children, *(body.named_children if body else ())]:
            written = [
                c.text.decode()
                for c in child.named_children
                if c.type in ("name", "qualified_name")
            ]
            if child.type == "base_clause":
                parent = written[0]
            elif child.type == "use_declaration":
                traits += written
                renames += "".join(
                    c.text.decode() for c in child.named_children if c.type == "use_list"
                )
            elif child.type == "method_declaration" and any(
                c.type == "abstract_modifier" for c in child.named_children
            ):
                abstract.add(written[0].lower())
        return _PhpClass(parent, traits, renames, abstract)
    raise LookupError(name)


def names(symbol: IndexedSymbol, expr: str) -> bool:
    """Whether *symbol* is what *expr* spells: its name, and a qualifier its own."""
    parts = _QUALIFIER_RE.split(expr)
    if symbol.name != parts[-1]:
        return False
    return len(parts) == 1 or _QUALIFIER_RE.split(symbol.qualified_name)[-2:] == parts[-2:]


def _only(symbols: Iterable[IndexedSymbol], name: str) -> IndexedSymbol | None:
    found = [s for s in symbols if s.name == name]
    return found[0] if len(found) == 1 else None
