"""Where a Rust router, scope or handler is served: the prefix its routes are put under.

Axum nests a router (``.nest("/api", users::router())``), Actix gives a scope its
services (``web::scope("/api").service(list).configure(users::routes)``) and Rocket
mounts handlers (``.mount("/api", routes![users::list])``), each often in another file
than the routes. In all three what is put under a prefix is a function: one that builds
a router, or the handler a route macro stands on. So a mount is keyed by the function's
file and name, with the function doing the mounting as its parent, and prefixes add up
through any number of files (:func:`.mounts.declare_module_mount`).

Inside one function the prefix comes from what the route is written in: a nested call's
arguments, a scope's chain, and the variable the router is kept in.

A prefix this cannot read, and a router put under two different ones, leave its routes
unread rather than placed at a guessed path.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from dataclasses import dataclass, field
from functools import cached_property, lru_cache
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, TypeVar

from repowise.core.rust_test_code import rust_code, rust_item_end, rust_test_line_ranges

from ..base import line_at
from ..calls import file_strings
from .mounts import (
    add_mounts,
    compose_prefix,
    declare_module_mount,
    module_prefix,
    prefix_text,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from ..base import ScanContext

_NAMESPACE = "rust"
#: What a file holds when it can put something under a prefix, or go on with a router.
MOUNT_TOKENS = (
    ".route",
    ".nest",
    ".merge",
    ".mount",
    ".service",
    ".configure",
    "scope(",
    "routes!",
)

_FN_RE = re.compile(r"\bfn\s+(?P<name>\w+)")
# `let api = `, `let mut api: Scope = `, and `api = api.route(...)`.
_BINDING_RE = re.compile(
    r"\blet\s+(?:mut\s+)?(?P<let>\w+)\s*(?::[^=;{}]+)?=(?![=>])|[;{}]\s*(?P<set>\w+)\s*=(?![=>])"
)
# A call that takes a router, a scope, a handler or Rocket's list of them; the first three
# under a prefix.
_TAKES_RE = re.compile(
    r"\.\s*(?P<call>nest|nest_service|mount|merge|service|configure|append|extend)\s*(?P<paren>\()"
)
_PREFIXED = frozenset({"nest", "nest_service", "mount"})
_SCOPE_RE = re.compile(r"(?<![\w.:])(?:(?:actix_web\s*::\s*)?web\s*::\s*)?scope\s*(?P<paren>\()")
# `web::resource("/path")`, whose own `.route(web::get().to(h))` calls name no path.
_RESOURCE_RE = re.compile(
    r"(?<![\w.:])(?:(?:actix_web\s*::\s*)?web\s*::\s*)?resource\s*(?P<paren>\()"
)
_LINK_RE = re.compile(r"\s*(?:\?\s*)?\.\s*\w+\s*(?:::\s*<[^()]*>\s*)?(?=\()")
_ROUTES_RE = re.compile(r"\broutes!\s*(?P<open>[\[({])")
_PATH_RE = re.compile(r"\s*(?:&\s*(?:mut\s+)?)?(?P<path>(?:::)?\w+(?:\s*::\s*\w+)*)")
_NAME_RE = re.compile(r"\s*(?P<name>\w+)")
_HEAD_RE = re.compile(r"\s*(?P<name>\w+)\s*[.;]")
_OPEN_RE = re.compile(r"\s*\(")
_CALL_RE = re.compile(r"\s*(?:::)?\w+(?:\s*::\s*\w+)*\s*\(")
# `users::router().route("/me", get(me))`: another function's router, gone on with here.
_EXTENDS_RE = re.compile(r"[;{}=]\s*(?P<path>(?:::)?\w+(?:\s*::\s*\w+)*)\s*(?P<paren>\()")
_BUILDS_RE = re.compile(
    r"\s*\.\s*(?:routes?|nest|nest_service|merge|layer|route_layer|with_state|fallback|service)\s*\("
)
# `if base.is_empty() { app } else { Router::new().nest(base, app) }`: the plain branch.
_PLAIN_RE = re.compile(r"\{\s*(?P<then>\w+)\s*\}\s*else\b|\belse\s*\{\s*(?P<other>\w+)\s*\}")
_USE_RE = re.compile(r"\buse\s(?P<tree>[^;]+);")
# An `impl` block or a module written in place, whose functions are named after it.
_OWNER_RE = re.compile(
    r"(?:^|(?<=[;{}\]]))\s*(?:(?:pub(?:\s*\([^)]*\))?|unsafe)\s+)*"
    r"(?P<kind>impl|mod)\b(?P<head>[^;{}]*)(?=\{)"
)
_GENERICS_RE = re.compile(r"<[^<>]*>")
_TYPE_RE = re.compile(r"[\w:]+")
#: The types the three frameworks build routes in.
_ROUTER_RE = re.compile(
    r"->.*\b(?:(?:OpenApi)?Router|Scope|Resource|Route|Rocket|App)\b", re.DOTALL
)
_TAIL_RE = re.compile(r"\s*\}")
_HEADER_END_RE = re.compile(r"[{;]")
_BRACKET_RE = re.compile(r"[\[\](){}]")

_RELATIVE = frozenset({"crate", "self", "super"})

# A function reached through a chain of `use` is a few hops away; a longer one is a cycle.
_MAX_HOPS = 4
# Calls written inside each other's arguments. Nobody wraps a router this deep, and a
# generated file that nests thousands would end the read of the whole file.
_MAX_NESTED_CALLS = 100


@dataclass(frozen=True)
class _Span:
    start: int
    end: int


_Kind = TypeVar("_Kind", bound=_Span)


@dataclass(frozen=True)
class _Fn(_Span):
    #: As a path names it in its file: `router`, `Api::router` of an `impl` or module.
    name: str
    owner: str
    #: What stands between the name and the body, the parameters among it.
    header: str
    is_test: bool
    #: The name below every `impl` and module around it: `v1::api::router`.
    path: str


@dataclass(frozen=True)
class _Owner(_Span):
    """An ``impl`` block or a module written in place."""

    name: str
    is_module: bool


@dataclass(frozen=True)
class _Under(_Span):
    """What is written here is served under *prefix*, None when it cannot be read."""

    prefix: str | None


@dataclass(frozen=True)
class _Binding(_Span):
    """A variable's value: `let api = Router::new()...;`."""

    name: str
    #: Where the name stops meaning this value; `api = ...` lasts as the variable does.
    visible_to: int


@dataclass(frozen=True)
class _Taken:
    """A name put under what is around *offset*: a variable, a function or a handler."""

    path: str
    offset: int
    called: bool
    #: The branch of an `if` that puts the variable nowhere else.
    plain: bool = False


@dataclass(frozen=True)
class Place:
    """Where something in a function is served: *prefix* below that function's own."""

    prefix: str | None
    function: str | None


@dataclass
class RustMounts:
    """One file's routers: what is mounted in it, and under what."""

    ctx: ScanContext
    code: str = field(init=False)
    functions: tuple[_Fn, ...] = field(init=False)
    unders: list[_Under] = field(init=False, default_factory=list)
    resources: list[_Under] = field(init=False, default_factory=list)
    bindings: list[_Binding] = field(init=False)
    taken: list[_Taken] = field(init=False, default_factory=list)

    def __post_init__(self) -> None:
        self.code = rust_code(self.ctx.content)
        self._strings = file_strings(self.ctx)
        self.functions = _functions(self.ctx.content)
        self.bindings = self._read_bindings()
        self._read_calls()
        self._read_chains()
        self._read_lists()
        self._read_names()
        self.unders.sort(key=lambda u: u.start)
        self.taken.sort(key=lambda t: t.offset)
        self._puts: dict[tuple[_Binding, int], str | None] = {}
        self._bases: dict[tuple[_Binding, int], str | None] = {}
        self._settled: set[int] = set()
        self._named: dict[str, list[_Binding]] = {}
        self._continued: dict[str, list[_Binding]] = {}
        for binding in self.bindings:
            self._named.setdefault(binding.name, []).append(binding)
            if head := self._head(binding):
                self._continued.setdefault(head, []).append(binding)
        self._uses_of: dict[str, list[_Taken]] = {}
        for taken in self.taken:
            if not taken.called:
                self._uses_of.setdefault(taken.path, []).append(taken)

    def _read_bindings(self) -> list[_Binding]:
        found = list(_BINDING_RE.finditer(self.code))
        block_end: dict[int, int] = {}
        opened: list[list[int]] = [[]]
        brackets = _BRACKET_RE.finditer(self.code)
        bracket = next(brackets, None)
        for m in found:
            while bracket is not None and bracket.start() < m.end():
                _step(opened, bracket, block_end)
                bracket = next(brackets, None)
            opened[-1].append(m.end())
        while bracket is not None:
            _step(opened, bracket, block_end)
            bracket = next(brackets, None)
        end = len(self.code)
        return [
            _Binding(
                m.end(),
                _statement_end(self.code, m.end()),
                m["let"] or m["set"],
                block_end.get(m.end(), end) if m["let"] else end,
            )
            for m in found
        ]

    def _read_calls(self) -> None:
        """What `.nest(...)`, `.service(...)` and their like take."""
        for m in _TAKES_RE.finditer(self.code):
            close = _close(self.code, m.start("paren"))
            start = m.end()
            if m["call"] in _PREFIXED:
                comma = _comma(self.code, start, close)
                if comma < 0:
                    continue  # another library's call of that name
                self.unders.append(_Under(comma + 1, close, self._text(start, comma)))
                start = comma + 1
            self._take(start)

    def _read_chains(self) -> None:
        """What a scope or a resource goes on to hold."""
        for word, head, chains in (
            ("scope", _SCOPE_RE, self.unders),
            ("resource", _RESOURCE_RE, self.resources),
        ):
            for m in head.finditer(self.code) if word in self.code else ():
                close = _close(self.code, m.start("paren"))
                text = self._text(m.end(), close)
                chains.append(_Under(close, _chain_end(self.code, close), text))

    def _read_lists(self) -> None:
        """The handlers of each `routes![...]`."""
        for m in _ROUTES_RE.finditer(self.code) if "routes!" in self.code else ():
            close = _close(self.code, m.start("open"))
            pos = m.end()
            while 0 <= pos < close:
                self._take(pos)
                comma = _comma(self.code, pos, close)
                pos = comma + 1 if comma >= 0 else close

    def _read_names(self) -> None:
        """Routers and variables that no call takes, but that the code goes on with."""
        for m in _EXTENDS_RE.finditer(self.code):
            after = _close(self.code, m.start("paren")) + 1
            if _BUILDS_RE.match(self.code, after) or (
                _TAIL_RE.match(self.code, after) and self._makes_routes(m.start("path"))
            ):
                self._take(m.start("path"))
        kept = {b.name for b in self.bindings}
        for m in _PLAIN_RE.finditer(self.code):
            if (name := m["then"] or m["other"]) in kept:
                at = m.start("then" if m["then"] else "other")
                self.taken.append(_Taken(name, at, called=False, plain=True))
        # `let api = v1::routes();`, put under something or gone on with by its name.
        names = {t.path for t in self.taken} | {
            first["name"]
            for b in self.bindings
            if (first := _NAME_RE.match(self.code, b.start))
            and _BUILDS_RE.match(self.code, first.end())
        }
        for binding in self.bindings:
            if binding.name in names and _CALL_RE.match(self.code, binding.start):
                self._take(binding.start)

    def _makes_routes(self, offset: int) -> bool:
        """Whether a block's value at *offset* can be a router: a function's that returns
        one, or a mount's argument."""
        around = self.function(offset)
        return (around is not None and _ROUTER_RE.search(around.header) is not None) or any(
            u.start <= offset < u.end for u in self.unders
        )

    def _take(self, offset: int, depth: int = 0) -> None:
        """Take what is named at *offset*; of a call, also what it is given:
        `with_auth(users::router())`."""
        m = _PATH_RE.match(self.code, offset)
        if m is None:
            return
        call = _OPEN_RE.match(self.code, m.end())
        path = "".join(m["path"].split())
        self.taken.append(_Taken(path, m.start("path"), called=call is not None))
        if call is None or depth >= _MAX_NESTED_CALLS:
            return
        close = _close(self.code, call.end() - 1)
        pos = call.end()
        while 0 <= pos < close:
            self._take(pos, depth + 1)
            comma = _comma(self.code, pos, close)
            pos = comma + 1 if comma >= 0 else close

    def _text(self, start: int, end: int) -> str | None:
        code = self.ctx.uncommented
        expr = code[start:end].strip().removesuffix(",")
        if expr.isidentifier():
            constant = re.search(rf"\b(?:const|static)\s+{expr}\s*:[^=;]*=([^;]*);", code)
            expr = constant[1] if constant else expr
        return prefix_text(self._strings, expr)

    def resource(self, offset: int) -> str | None:
        """The path of the resource whose chain holds *offset*; None when it is not read."""
        around = _innermost(self.resources, offset)
        return around.prefix if around is not None else None

    def function(self, offset: int) -> _Fn | None:
        """The function *offset* is written in."""
        return _innermost(self.functions, offset)

    def place(self, offset: int) -> Place:
        """Where what is written at *offset* is served, from this file alone."""
        around = self.function(offset)
        lo = around.start if around is not None else 0
        if lo not in self._settled:
            # In the order they rest on each other, so a long chain needs no deep call.
            self._settled.add(lo)
            end = around.end if around is not None else len(self.code)
            own = [b for b in self.bindings if lo <= b.start < end]
            for binding in own:
                self._base(binding, lo)
            for binding in reversed(own):
                self._put(binding, lo)
        return Place(self._prefix(offset, lo), around.name if around is not None else None)

    def names_a_variable(self, taken: _Taken) -> bool:
        """Whether *taken* is a variable or a parameter, not the function of that name."""
        if taken.called or "::" in taken.path:
            return False
        around = self.function(taken.offset)
        if around is None:
            return False
        if self._binding_of(taken.path, taken.offset, around.start) is not None:
            return True
        name = taken.path
        return bool(
            re.search(rf"\b{name}\s*:(?!:)", around.header)
            # `if let Some(admin) = extra` and `|admin| ...`.
            or re.search(
                rf"\b(?:Some|Ok)\s*\(\s*(?:mut\s+)?{name}\s*\)|\|[^|;{{}}]*\b{name}\b[^|;{{}}]*\|",
                self.code[around.start : taken.offset],
            )
        )

    def _prefix(self, offset: int, lo: int) -> str | None:
        """The prefix at *offset* below the function that starts at *lo*."""
        kept = _innermost(self.bindings, offset, lo)
        start = kept.start if kept is not None else lo
        prefix: str | None = ""
        for under in self.unders:
            if start <= under.start <= offset < under.end:
                prefix = _join(prefix, under.prefix)
        if kept is None:
            return prefix
        # The value may continue another variable's: `api = api.service(...)`.
        return _join(self._put(kept, lo), _join(self._base(kept, lo), prefix))

    def _put(self, binding: _Binding, lo: int) -> str | None:
        """The prefix *binding*'s value is put under: by a call that takes it, by the
        variable that continues it, else where it is written."""
        key = (binding, lo)
        if key in self._puts:
            return self._puts[key]
        self._puts[key] = None  # a value put under itself has no prefix to read
        uses = [
            t
            for t in self._uses_of.get(binding.name, ())
            if self._binding_of(t.path, t.offset, lo) is binding
        ]
        found = {self._prefix(t.offset, lo) for t in uses}
        found |= {
            self._put(later, lo)
            for later in self._continued.get(binding.name, ())
            if self._binding_of(binding.name, later.start, lo) is binding
        }
        if any(t.plain for t in uses):  # `if base.is_empty() { app }`: also served without
            found.discard(None)
        if not found:
            found = {self._prefix(binding.start - 1, lo)}
        self._puts[key] = found.pop() if len(found) == 1 else None
        return self._puts[key]

    def _head(self, binding: _Binding) -> str | None:
        """The variable *binding*'s value starts from."""
        m = _HEAD_RE.match(self.code, binding.start)
        return m["name"] if m is not None else None

    def _binding_of(self, name: str, offset: int, lo: int) -> _Binding | None:
        """The binding *name* means at *offset*: the last one that ends before it and
        whose block is still open."""
        named = self._named.get(name, [])
        for i in range(bisect_right(named, offset, key=lambda b: b.start) - 1, -1, -1):
            if named[i].start < lo:
                return None
            if named[i].end <= offset < named[i].visible_to:
                return named[i]
        return None

    def _base(self, binding: _Binding, lo: int) -> str | None:
        """The scope prefix *binding*'s value brings from the variable it starts from."""
        key = (binding, lo)
        if key in self._bases:
            return self._bases[key]
        self._bases[key] = ""
        head = self._head(binding)
        source = self._binding_of(head, binding.start, lo) if head else None
        if source is not None:
            start = source.start
            while self.code[start : start + 1].isspace():
                start += 1
            scope = _SCOPE_RE.match(self.code, start)
            self._bases[key] = (
                self._base(source, lo)
                if scope is None
                else self._text(scope.end(), _close(self.code, scope.start("paren")))
            )
        return self._bases[key]


@lru_cache(maxsize=16)
def _functions(source: str) -> tuple[_Fn, ...]:
    """The functions of Rust *source*, in the order they start."""
    code = rust_code(source)
    owners = _owners(code)
    tests = rust_test_line_ranges(source)
    out: list[_Fn] = []
    for m in _FN_RE.finditer(code):
        around = [o.name for o in owners if o.start <= m.start() < o.end]
        owner = around[-1] if around else ""
        body = _HEADER_END_RE.search(code, m.end())
        line = line_at(source, m.start()) if tests else 0
        out.append(
            _Fn(
                m.start(),
                rust_item_end(code, m.end()),
                f"{owner}::{m['name']}" if owner else m["name"],
                owner,
                code[m.end() : body.start() if body is not None else len(code)],
                any(first <= line <= last for first, last in tests),
                "::".join([*around, m["name"]]),
            )
        )
    return tuple(out)


@lru_cache(maxsize=16)
def _owners(code: str) -> tuple[_Owner, ...]:
    """The ``impl`` blocks and the modules written in *code*, in the order they start."""
    return tuple(
        _Owner(
            m.start("kind"),
            _close(code, m.end()),
            _owner(m["kind"], m["head"]),
            m["kind"] == "mod",
        )
        for m in _OWNER_RE.finditer(code)
    )


def _modules_around(code: str, offset: int) -> tuple[str, ...]:
    """The modules of the file that *offset* is written in, the outermost first."""
    return tuple(o.name for o in _owners(code) if o.is_module and o.start <= offset < o.end)


def _owner(kind: str, head: str) -> str:
    """The module's name, or the type an ``impl`` is of: `Api` for `impl<T> Show for v1::Api<T>`."""
    while (plain := _GENERICS_RE.sub("", head)) != head:
        head = plain
    if kind == "impl":
        head = re.split(r"\bfor\b", head)[-1]
    named = _TYPE_RE.search(head)
    return named.group().rpartition("::")[2] if named is not None else ""


def _step(opened: list[list[int]], bracket: re.Match[str], block_end: dict[int, int]) -> None:
    """Follow *bracket*; the bindings of a block it closes end there."""
    if bracket.group() in "[({":
        opened.append([])
    elif len(opened) > 1:
        for start in opened.pop():
            block_end[start] = bracket.start()


class _Definitions:
    """Finds the function a path names, through the file's ``use`` and the ones it reaches."""

    def __init__(self, ctx: ScanContext) -> None:
        self._ctx = ctx
        self._texts: dict[str, str] = {ctx.rel_path: ctx.content}
        self._found: dict[tuple[str, str, int], str | None] = {}

    def find(self, path: str, within: str) -> str | None:
        """The key of the function *path* names in this file, for code in a function of
        the type or module *within*; None when it is not found."""
        path = path.removeprefix("::")
        if within:
            own = path.removeprefix("Self::").removeprefix("self::")
            if own != path or "::" not in path:
                if _defines(self._ctx.content, f"{within}::{own}"):
                    return _key(self._ctx.rel_path, f"{within}::{own}")
                if own != path:
                    return None
        return self._find(self._ctx.rel_path, path, 0)

    def _find(self, rel_path: str, path: str, hops: int) -> str | None:
        key = (rel_path, path, hops)
        if key not in self._found:
            self._found[key] = self._look(rel_path, path, hops)
        return self._found[key]

    def _look(self, rel_path: str, path: str, hops: int) -> str | None:
        text = self._text(rel_path)
        if _defines(text, path):
            return _key(rel_path, path)
        if hops >= _MAX_HOPS or self._ctx.imports is None:
            return None
        first, *rest = path.split("::")
        named, globs = _uses(rust_code(text))
        if first in named:
            tried = ["::".join([named[first], *rest])]
        else:
            tried = [path] if rest else []
            tried += [f"{module}::{path}" for module in globs]
        found = {key for full in tried if (key := self._defined_at(rel_path, full, hops))}
        return found.pop() if len(found) == 1 else None

    def _defined_at(self, rel_path: str, full: str, hops: int) -> str | None:
        """The key of the function *full*, a path with its module, names in *rel_path*."""
        target = self._ctx.imports(rel_path, full) if self._ctx.imports is not None else None
        if target is None or not target.endswith(".rs"):
            return None
        *modules, name = full.split("::")
        module = modules[-1] if modules else ""
        # What is asked answers with the nearest module above one it does not have, so a
        # module that is not the file is a type, or a module written or re-exported there.
        is_file = module in _RELATIVE or _module_name(target) in (module, name, "")
        if is_file and (key := self._find(target, name, hops + 1)):
            return key
        return self._find(target, f"{module}::{name}", hops + 1) if module else None

    def _text(self, rel_path: str) -> str:
        if rel_path not in self._texts:
            text = ""
            if self._ctx.repo_root is not None:
                try:
                    path = self._ctx.repo_root / rel_path
                    text = path.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    text = ""
            self._texts[rel_path] = text
        return self._texts[rel_path]


def _module_name(rel_path: str) -> str:
    """What `mod` calls the file; empty for a crate's root."""
    path = PurePosixPath(rel_path)
    name = path.parent.name if path.name == "mod.rs" else path.stem
    return "" if name in ("lib", "main") else name


def _defines(source: str, name: str) -> bool:
    """Whether *source* has a function called *name* that ships. Two of one name are the
    same function for two builds."""
    return name in _shipped(source)


@lru_cache(maxsize=16)
def _shipped(source: str) -> frozenset[str]:
    return frozenset(f.name for f in _functions(source) if not f.is_test)


@lru_cache(maxsize=16)
def _uses(code: str, module: tuple[str, ...] | None = None) -> tuple[dict[str, str], list[str]]:
    """What the file's ``use`` items bring in: ``name -> full path``, and the globbed modules.
    With *module*, only the items written in that module of the file."""
    named: dict[str, str] = {}
    globs: list[str] = []
    for m in _USE_RE.finditer(code):
        if module is not None and _modules_around(code, m.start()) != module:
            continue
        for path, _, alias in (leaf.partition(" as ") for leaf in _leaves(m["tree"])):
            full = "".join(path.split()).removeprefix("::").removesuffix("::self")
            head, _, name = full.rpartition("::")
            if name == "*":
                globs.append(head)
            elif name:
                named[alias.strip() or name] = full
    return named, globs


def _leaves(tree: str) -> list[str]:
    """Each path of a ``use`` tree written out: ``a::{b, c::d}`` is ``a::b`` and ``a::c::d``."""
    opened = tree.find("{")
    if opened < 0:
        return [tree]
    head = tree[:opened].strip()
    inner = tree[opened + 1 : tree.rfind("}")]
    parts: list[str] = []
    start = 0
    while start <= len(inner):
        comma = _comma(inner, start, len(inner))
        stop = comma if comma >= 0 else len(inner)
        parts.append(inner[start:stop])
        start = stop + 1
    return [head + leaf.strip() for part in parts if part.strip() for leaf in _leaves(part)]


def _innermost(spans: Sequence[_Kind], offset: int, lo: int = 0) -> _Kind | None:
    """The span starting last among those from *lo* on that hold *offset*."""
    around = [s for s in spans if lo <= s.start <= offset < s.end]
    return around[-1] if around else None


def _close(code: str, opened: int) -> int:
    """Offset of the bracket closing the one at *opened*, or the end of the text."""
    depth = 0
    for m in _BRACKET_RE.finditer(code, opened):
        depth += 1 if m.group() in "[({" else -1
        if depth == 0:
            return m.start()
    return len(code)


def _comma(code: str, start: int, end: int) -> int:
    """Offset of the first comma outside brackets in ``code[start:end]``, or -1."""
    depth = 0
    for i in range(start, end):
        c = code[i]
        if c == "," and depth == 0:
            return i
        depth += (c in "[({") - (c in "])}")
    return -1


def _statement_end(code: str, start: int) -> int:
    """Offset of the ``;`` ending the statement at *start*, or of the block's end."""
    depth = 0
    for i in range(start, len(code)):
        c = code[i]
        if c == ";" and depth == 0:
            return i
        depth += (c in "[({") - (c in "])}")
        if depth < 0:
            return i
    return len(code)


def _chain_end(code: str, close: int) -> int:
    """Offset past the calls chained onto the one whose ``)`` is at *close*."""
    while link := _LINK_RE.match(code, close + 1):
        close = _close(code, link.end())
    return close + 1


def _join(outer: str | None, inner: str | None) -> str | None:
    return None if outer is None or inner is None else compose_prefix(outer, inner)


def _key(rel_path: str, function: str) -> str:
    return f"{rel_path}:{function}"


def collect(ctx: ScanContext) -> dict[str, str]:
    """The mounts *ctx*'s file declares, each keyed by the mounted function."""
    out: dict[str, str] = {}
    file = RustMounts(ctx)
    definitions = _Definitions(ctx)
    for taken in file.taken:
        around = file.function(taken.offset)
        if (around is not None and around.is_test) or file.names_a_variable(taken):
            continue
        target = definitions.find(taken.path, around.owner if around is not None else "")
        if target is None:
            continue
        parent = _key(ctx.rel_path, around.name) if around is not None else ""
        if target != parent:
            prefix = file.place(taken.offset).prefix
            add_mounts(out, declare_module_mount(_NAMESPACE, target, prefix, parent))
    return out


class Routers:
    """The full path of each route in one file; the file is read when one is asked for."""

    def __init__(self, ctx: ScanContext) -> None:
        self._ctx = ctx

    @cached_property
    def _file(self) -> RustMounts:
        return RustMounts(self._ctx)

    def functions(self, path: str, offset: int) -> list[int]:
        """Where each function of this file that *path*, written at *offset*, names starts.
        One written twice for two builds is there twice."""
        return self._named(path, _modules_around(self._file.code, offset), 0)

    def _named(self, path: str, module: tuple[str, ...], hops: int) -> list[int]:
        """:meth:`functions` for a *path* in *module*: its own function, else what its
        ``use`` brings in. A module does not see the names of the one around it."""
        first, _, rest = path.partition("::")
        if first == "self":
            return self._named(rest, module, hops)
        if first == "super":
            return self._named(rest, module[:-1], hops) if module else []
        if first == "crate":
            return self._named(rest, (), hops) if not _module_name(self._ctx.rel_path) else []
        full = "::".join([*module, path])
        found = [f.start for f in self._file.functions if f.path == full]
        if found or hops >= _MAX_HOPS:
            return found
        named, globs = _uses(self._file.code, module)
        if first in named:
            brought = [f"{named[first]}::{rest}" if rest else named[first]]
        else:
            brought = [f"{glob}::{path}" for glob in globs]
        return sorted({start for full in brought for start in self._named(full, module, hops + 1)})

    def served(self, offset: int, path: str | None) -> str | None:
        """*path*, registered at *offset*, below everything around it; None when that
        cannot be told. A route without a path of its own has its resource's."""
        if path is None:
            path = self._file.resource(offset)
        if path is None:
            return None
        place = self._file.place(offset)
        prefix = _join(self._under(place.function), place.prefix)
        return None if prefix is None else compose_prefix(prefix, path)

    def served_macro(self, offset: int, path: str) -> str | None:
        """*path* of the route macro at *offset*, below where its handler is mounted."""
        handler = next((f for f in self._file.functions if f.start >= offset), None)
        prefix = self._under(handler.name if handler is not None else None)
        return None if prefix is None else compose_prefix(prefix, path)

    def _under(self, function: str | None) -> str | None:
        if function is None:
            return ""
        return module_prefix(self._ctx.mounts, _NAMESPACE, _key(self._ctx.rel_path, function))[1]
