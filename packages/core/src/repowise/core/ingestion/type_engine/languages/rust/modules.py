"""What a Rust name or path means where it is written: modules, ``use``, the prelude.

A *scope* is ``(file, key)``: the file's own module, or the inline module or block that
*key* names. A name means an *item*::

    ("module", file, key)      ("type", key)            a struct, enum or trait
    ("alias", id)              ("function", id)         ("const", id)
    ("variant", id)            ("macro", id)            ("outside", path)
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from typing import Any, Protocol

from ....symbol_identity import file_of_symbol, id_segment_name
from ...frontend import LIBRARY, Place
from ...index import Index, MemberInfo

Scope = tuple[str, str | None]
Item = tuple[Any, ...] | None
#: The names of the inline modules around something in a file, the outermost first.
Inside = tuple[str, ...]

TYPES, VALUES, MACROS = "types", "values", "macros"
#: What the members of each kind are called in, beside ``use``.
_SPACES = {
    "type": (TYPES, VALUES),
    "alias": (TYPES,),
    "mod": (TYPES,),
    "module": (TYPES,),
    "function": (VALUES,),
    "const": (VALUES,),
    "macro": (MACROS,),
}
PRIMITIVES = frozenset(
    ["str", "bool", "char", "f32", "f64"]
    + [sign + size for sign in "ui" for size in ("8", "16", "32", "64", "128", "size")]
)
_KEYWORDS = frozenset({"crate", "$crate", "self", "super", "::"})
_STANDARD = frozenset({"std", "core", "alloc"})


class Crates(Protocol):
    """How files make up crates, as the build's import resolver decided."""

    def child(self, path: str, inside: Inside, name: str) -> str | None:
        """The file of the module *name* that the file *path* declares *inside* a module."""

    def children(self, path: str, name: str) -> tuple[str, ...]:
        """Every file that a ``mod name;`` anywhere in the file *path* stands for."""

    def name_in(self, above: str, path: str) -> str | None:
        """What the file *above* calls the module that *path* is."""

    def has_symbol(self, path: str, symbol_id: str) -> bool:
        """Whether the file *path* declares *symbol_id*."""

    def parents(self, path: str) -> Iterable[tuple[str, Inside]]:
        """Where the module *path* is may be declared, the likeliest first. Nothing for the
        root of a crate."""

    def crate(self, name: str, path: str) -> str | None:
        """The root file of the crate of the repo that the file *path* calls *name*."""

    def files(self, root: str) -> Iterable[str]:
        """Every file of the crate *root* is the root of."""


class Modules:
    def __init__(self, index: Index, crates: Crates) -> None:
        self._index = index
        self._crates = crates
        # Kept without who asked: an update after an edit that moves a module reads all
        # Rust files again (``rust_module_reason``).
        self._parents: dict[str, Scope | None] = {}
        self._twins: dict[str, tuple[str, ...]] = {}

    # -- Scopes ------------------------------------------------------------

    @staticmethod
    def scope_of(at: Place) -> Scope:
        """The scope of what is written at *at*: ``space`` holds a block's inside a body."""
        if at.space:
            return at.path, at.space
        around = at.owner
        while around is not None and around.kind != "module":
            around = around.outer
        return at.path, around.key if around is not None else None

    def _is_block(self, scope: Scope) -> bool:
        return scope[1] is not None and self._index.types[scope[1]].name.startswith("{")

    def _around(self, scope: Scope) -> Scope | None:
        """The scope *scope* stands in, inside its file."""
        if scope[1] is None:
            return None
        outer = self._index.types[scope[1]].outer
        return scope[0], outer.key if outer is not None else None

    def _module(self, scope: Scope) -> Scope:
        """The module a block stands in, or *scope* itself."""
        while self._is_block(scope):
            scope = self._around(scope) or (scope[0], None)
        return scope

    def _parent(self, scope: Scope) -> Scope | None:
        scope = self._module(scope)
        around = self._around(scope)
        if around is not None:
            return self._module(around)
        path = scope[0]
        if path not in self._parents:
            self._parents[path] = self._declaring(path) if path != LIBRARY else None
        return self._parents[path]

    def _outward(self, scope: Scope) -> Iterator[Scope]:
        """*scope* and every block and module around it, the nearest first. The one walk up:
        it ends where files that ``include!`` each other are each other's parent."""
        seen: set[Scope] = set()
        at: Scope | None = scope
        while at is not None and at not in seen:
            seen.add(at)
            yield at
            at = self._around(at) or self._parent(at)

    def _declaring(self, path: str) -> Scope | None:
        """The module that declares the one *path* is."""
        *_, folder, file = ("", *path.split("/"))
        name = folder if file == "mod.rs" else file.removesuffix(".rs")
        for above, inside in self._crates.parents(path):
            if not inside:
                return above, None
            key = f"{above}|{'.'.join(inside)}"
            around = self._index.types.get(key)
            if around and any(m.decl.kind == "mod" for m in self._index.own(around, name)):
                return above, key
        return None

    # -- One module, a file per build --------------------------------------

    def twins(self, path: str) -> tuple[str, ...]:
        """The files that other builds read for the module *path* is: ``mod imp;`` stands
        twice in one module, with a ``#[path]`` each, or a module around it does."""
        if path not in self._twins:
            self._twins[path] = ()  # Two files that declare each other end here.
            self._twins[path] = self._find_twins(path)
        return self._twins[path]

    def _find_twins(self, path: str) -> tuple[str, ...]:
        above = self._parent((path, None))
        if above is None:
            return ()
        name = self._crates.name_in(above[0], path)
        if name is None:
            return ()
        files = self._crates.children(above[0], name)
        written = sum(m.decl.kind == "mod" for m in self._members(above, name))
        # Modules of one name in two inline modules of the file are not the same one.
        found = [f for f in files if f != path] if len(files) <= written else []
        for twin in self.twins(above[0]) if above[1] is None else ():
            child = self._crates.child(twin, (), name)
            if child is not None and child != path:
                found.append(child)
        return tuple(dict.fromkeys(found))

    def in_every_build(self, symbols: tuple[str, ...], at: Scope) -> tuple[str, ...]:
        """*symbols*, called at *at*, with those of their names in the :meth:`twins` of
        their files. Code of one build stays in it."""
        found = dict.fromkeys(symbols)
        for symbol in symbols:
            path = file_of_symbol(symbol)
            twins = self.twins(path) if path != at[0] else ()
            if twins and all(path != around[0] for around in self._ancestors(at)):
                named = [(twin, twin + symbol[len(path) :]) for twin in twins]
                name = id_segment_name(symbol.rpartition("::")[2])
                # A type or function, what a file holds, what a type or module holds.
                for kind in ("callable", "exporting", "declaring"):
                    self._index.log.ask((kind, name))
                found |= dict.fromkeys(s for twin, s in named if self._crates.has_symbol(twin, s))
        return tuple(found)

    @staticmethod
    def _inside(scope: Scope) -> Inside:
        return tuple(scope[1].removeprefix(f"{scope[0]}|").split(".")) if scope[1] else ()

    def _root(self, path: str) -> Scope:
        """The root module of the crate *path* belongs to."""
        *_, (root, _) = self._outward((path, None))
        return root, None

    # -- Names -------------------------------------------------------------

    def _members(self, scope: Scope, name: str) -> Any:
        if scope[1] is None:
            return self._index.exported(scope[0], name)
        return self._index.own(self._index.types[scope[1]], name)

    def named(self, scope: Scope, name: str, space: str) -> Item:
        """What a bare *name* means in *scope*."""
        key = ("named", *scope, name, space)
        return self._index.answer(key, lambda: self._find(scope, name, space), None)

    def _find(self, scope: Scope, name: str, space: str) -> Item:
        found = self._declared(scope, name, space) or self._through_globs(scope, name, space)
        if found is None and scope[1] is not None:
            if scope[0] == LIBRARY:
                return self.named((LIBRARY, None), name, space)
            if self._is_block(scope):
                around = self._around(scope)
                return self.named(around, name, space) if around is not None else None
        return found

    def _declared(self, scope: Scope, name: str, space: str, public: bool = False) -> Item:
        """What *scope* itself declares or brings in as *name*. *public*: seen from
        elsewhere, where only a ``pub use`` counts."""
        members = self._members(scope, name)
        for member in members:
            if space in _SPACES.get(member.decl.kind, ()):
                found = self._item(scope, member, space)
                if found is not None:
                    return found
        for member in members:
            decl = member.decl
            if decl.kind != "use" or (public and "pub" not in decl.mods):
                continue
            if "module" in decl.mods and space != TYPES:
                continue
            found = self._used(scope, name, decl.value, space)
            if found is not None:
                return found
        return None

    def _item(self, scope: Scope, member: MemberInfo, space: str) -> Item:
        decl = member.decl
        if decl.kind in ("type", "module"):
            assert decl.value is not None
            name, arity = decl.value
            around = f"{scope[1]}." if scope[1] is not None else f"{scope[0]}|"
            key = f"{around}{name}" + (f"`{arity}" if arity else "")
            if decl.kind == "module":
                return ("module", scope[0], key)
            # A struct with named fields and an enum are no value.
            built = space == TYPES or not {"tuple", "unit"}.isdisjoint(decl.mods)
            return ("type", key) if built else None
        if decl.kind == "mod":
            return self._file_module(scope, decl.name)
        return (decl.kind, member.id)

    def _file_module(self, scope: Scope, name: str) -> Item:
        """The module *name* in a file of its own, under the module *scope*."""
        path = scope[0]
        self._index.log.ask(("scope", path))
        found = self._crates.child(path, self._inside(scope), name) if path != LIBRARY else None
        return ("module", found, None) if found is not None else None

    def _used(self, scope: Scope, name: str, path: Any, space: str) -> Item:
        """What a ``use`` of *path* as *name* brings in."""
        if path[0] != name:
            return self.path(path, scope, space, use=True)
        # ``use a::a``: the first ``a`` is a crate or a module declared here, not this.
        first = next(
            (
                found
                for member in self._members(scope, name)
                if member.decl.kind in ("mod", "module")
                and (found := self._item(scope, member, TYPES)) is not None
            ),
            None,
        )
        if first is None:
            return self.path(("::", *path), scope, space, use=True)
        return self._walk(first, path[1:], space)

    def _globs(self, scope: Scope) -> tuple[tuple[Item, bool], ...]:
        """What each ``use a::*`` of *scope* names, and whether it is public."""

        def compute() -> tuple[tuple[Item, bool], ...]:
            found: list[tuple[Item, bool]] = []
            later = []
            for member in self._members(scope, "*"):
                path, public = member.decl.value or ("",), "pub" in member.decl.mods
                if path[0] in _KEYWORDS or self._declared(scope, path[0], TYPES) is not None:
                    found.append((self.path(path, scope, TYPES, use=True), public))
                else:
                    later.append((path, public))
            # ``use {super::*, Kind::*}``: one glob may bring in what another starts with.
            for path, public in later:
                first = self._through(tuple(found), scope, path[0], TYPES)
                if first is None and self._is_block(scope):
                    around = self._around(scope)
                    first = self.named(around, path[0], TYPES) if around is not None else None
                if first is not None:
                    found.append((self._walk(first, path[1:], TYPES), public))
                else:
                    found.append((self._from_crate(path, TYPES, scope[0]), public))
            # A name of a standard module that is not known to have it comes last.
            opened = [(("module", LIBRARY, None), p) for item, p in found if self._is_unread(item)]
            return (*(f for f in found if not self._is_unread(f[0])), *opened)

        return self._index.answer(("globs", *scope), compute, ())

    @staticmethod
    def _is_unread(item: Item) -> bool:
        """Whether *item* is a standard module the bundled signatures leave out. They have
        its names among those at the top."""
        outside = item is not None and item[0] == "outside"
        return outside and item is not None and item[1].partition("::")[0] in _STANDARD

    def _through_globs(self, scope: Scope, name: str, space: str) -> Item:
        return self._through(self._globs(scope), scope, name, space)

    def _through(
        self, globs: tuple[tuple[Item, bool], ...], scope: Scope, name: str, space: str
    ) -> Item:
        """*name* as *globs* bring it into *scope*."""
        above = set(self._ancestors(scope))
        seen: set[Item] = {("module", *scope)}
        pending = [target for target, _ in globs]
        while pending:
            target = pending.pop(0)
            if target is None or target in seen:
                continue
            seen.add(target)
            if target[0] == "type":
                found = self._variant(target[1], name)
                if found is not None and space != MACROS:
                    return found
            elif target[0] == "module":
                inside: Scope = target[1:]  # type: ignore[assignment]
                private = inside in above
                found = self._declared(inside, name, space, public=not private)
                if found is None and space == MACROS and inside == self._root(inside[0]):
                    found = self._exported_macro(inside, name)
                if found is not None:
                    return found
                pending += self._opened(inside, private)
        return None

    def _opened(self, scope: Scope, private: bool) -> list[Item]:
        """Where a name that the module *scope* does not declare may come from."""
        found = [target for target, public in self._globs(scope) if public or private]
        if scope[1] is None and not private:
            found += [("module", twin, None) for twin in self.twins(scope[0])]
        return found

    def _ancestors(self, scope: Scope) -> Iterator[Scope]:
        """The modules around *scope*, whose private names it sees."""
        return (at for at in self._outward(scope) if not self._is_block(at))

    def _variant(self, key: str, name: str) -> Item:
        info = self._index.types.get(key)
        if info is None or info.kind != "enum":
            return None
        held = next((m for m in self._index.own(info, name) if m.decl.kind == "variant"), None)
        return ("variant", held.id) if held is not None else None

    # -- Paths -------------------------------------------------------------

    def path(self, path: tuple[str, ...], scope: Scope, space: str, use: bool = False) -> Item:
        """What *path* names. *use*: written in a ``use``, where a crate comes before the
        prelude and what is not found is outside."""
        if not path:
            return None
        first, rest = path[0], path[1:]
        inside = TYPES if rest else space
        found: Item
        if first in ("crate", "$crate"):
            found = ("module", *self._root(scope[0]))
        elif first == "self":
            found = ("module", *self._module(scope))
        elif first == "super":
            above = self._parent(scope)
            found = ("module", *above) if above is not None else None
        elif first == "::":
            return self._from_crate(rest, space, scope[0])
        else:
            found = self.named(scope, first, inside)
            if found is None and (rest or use):
                found = self._crate(first, scope[0])
                if found is None and (use or first in _STANDARD):
                    return self._from_crate(path, space, scope[0])
            if found is None and not rest:
                return self._prelude(first, space)
            if found is None:
                found = self._prelude(first, TYPES)
            if found is None and first.islower():
                return ("outside", "::".join(path))
        return self._walk(found, rest, space)

    def _crate(self, name: str, path: str) -> Item:
        """The crate that the file *path* calls *name*."""
        self._index.log.ask(("crate", name))
        root = self._crates.crate(name, path)
        return ("module", root, None) if root is not None else None

    def _from_crate(self, path: tuple[str, ...], space: str, at: str) -> Item:
        """What the *path* that the file *at* writes names, its first part a crate."""
        if not path:
            return None
        if path[0] in _STANDARD:
            return self._standard(path[1:], space) or ("outside", "::".join(path))
        root = self._crate(path[0], at)
        if root is None:
            return ("outside", "::".join(path))
        return self._walk(root, path[1:], space)

    def _walk(self, found: Item, rest: tuple[str, ...], space: str) -> Item:
        for at, name in enumerate(rest):
            if found is None:
                return None
            inside = TYPES if at < len(rest) - 1 else space
            if found[0] == "module":
                found = self._in_module(found[1:], name, inside)  # type: ignore[arg-type]
            elif found[0] == "type":
                found = self._variant(found[1], name) if inside == space else None
            elif found[0] == "outside":
                # ``use std::ops;`` and then ``ops::Deref``, which the signatures may have.
                full = (*found[1].split("::"), *rest[at:])
                known = self._standard(full[1:], space) if full[0] in _STANDARD else None
                return known or ("outside", "::".join(full))
            else:
                return None
        return found

    def _in_module(self, scope: Scope, name: str, space: str) -> Item:
        """What *name* means behind the module *scope* in a path."""
        if name == "self":
            return ("module", *scope)
        if name == "super":
            above = self._parent(scope)
            return ("module", *above) if above is not None else None
        found = self.named(scope, name, space)
        if found is None and scope[1] is None:
            others = (self.named((f, None), name, space) for f in self.twins(scope[0]))
            found = next((item for item in others if item is not None), None)
        if found is None and space == MACROS and scope == self._root(scope[0]):
            found = self._exported_macro(scope, name)
        if found is None and space == TYPES and scope[1] is None:
            # A module that only a macro declares.
            found = self._file_module(scope, name)
        return found

    def _prelude(self, name: str, space: str) -> Item:
        return (
            self._declared((LIBRARY, None), name, space, public=True)
            if self.in_prelude(name)
            else None
        )

    def in_prelude(self, name: str) -> bool:
        """Whether the standard library puts *name* in scope everywhere."""
        return any("pub" in m.decl.mods for m in self._index.exported(LIBRARY, name))

    def _standard(self, path: tuple[str, ...], space: str) -> Item:
        """An item of the bundled signatures. They leave out the modules that no two items
        of one name need."""
        scope: Scope = (LIBRARY, None)
        for name in path[:-1]:
            found = self._declared(scope, name, TYPES) if name != "prelude" else None
            if found is not None and found[0] == "module":
                scope = found[1:]  # type: ignore[assignment]
            elif found is not None and found[0] == "type":
                return self._variant(found[1], path[-1])
        if not path:
            return ("module", LIBRARY, None)
        if path[-1] == "*":
            return ("module", *scope)
        return self.named(scope, path[-1], space)

    # -- Macros ------------------------------------------------------------

    def macro(self, path: tuple[str, ...], scope: Scope) -> Item:
        """The macro *path* calls: ``("macro", id)``, or one outside."""
        name = path[-1]
        if len(path) > 1:
            root = path[0] if path[0] not in ("crate", "$crate") else None
            if root is None:
                return self._exported_macro(self._root(scope[0]), name)
            held = self._crate(root, scope[0])
            if held is None:
                return self.path(path, scope, MACROS)
            return self._exported_macro(held[1:], name)  # type: ignore[arg-type]
        for at in self._outward(scope):
            found = self._declared(at, name, MACROS)
            if found is not None:
                return found
        return self._exported_macro(self._root(scope[0]), name)

    def _exported_macro(self, root: Scope, name: str) -> Item:
        """The one macro *name* of a crate: ``#[macro_use]`` and ``#[macro_export]`` lift
        it out of the file it is written in. One in an inline module is not looked for."""

        def compute() -> Item:
            self._index.log.ask(("crate_files", root[0]))
            found = {
                m.id
                for path in self._crates.files(root[0])
                for m in self._index.exported(path, name)
                if m.decl.kind == "macro"
            }
            return ("macro", found.pop()) if len(found) == 1 else None

        return self._index.answer(("macro", root[0], name), compute, None)
