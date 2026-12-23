"""What a TypeScript or JavaScript repo declares, asked by module, type and name.

Nothing here opens a body. A name means two things in TypeScript, a value and a type,
and each is asked for on its own.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

from ...definitions import NEVER, join
from ...facts import Expr
from ...frontend import LIBRARY, Place
from ...index import Ancestor, Ancestors, Index, MemberInfo, TypeInfo
from ...types import NULL, Type, parameters_in, substitute
from .modules import Modules
from .values import A_MODULE, GLOBALS, MISSING, THIS, builtin, merged, promise

if TYPE_CHECKING:
    from .operations import Operations

_FUNCTIONS = ("function", "signature")
#: The kinds of a type that is a value too.
_CLASSES = ("class", "enum")
#: Re-exports are followed through this many files.
_MAX_HOPS = 20


def from_library(path: str) -> bool:
    return path.startswith(LIBRARY)


def is_static(member: MemberInfo) -> bool:
    return "static" in member.decl.mods


class Program:
    """The questions of the front end, each put to the :class:`Index`."""

    def __init__(
        self,
        index: Index,
        modules: Modules,
        evaluate: Callable[[str, Expr], Type],
        written: Callable[[str, Expr], Type],
    ) -> None:
        self.index = index
        self.modules = modules
        #: ``(path, expression)`` to its value, and ``(path, type as written)`` to it.
        self.evaluate = evaluate
        self.written = written

    # -- Values by name ----------------------------------------------------

    def _held(self, path: str, name: str, *, exported: bool) -> Sequence[MemberInfo]:
        """What the module declares as *name*, for itself or for others."""
        found = self.index.exported(path, name)
        if exported:
            under = [m for m in found if m.decl.kind == "export" and "type" not in m.decl.mods]
            return under or [m for m in found if "export" in m.decl.mods]
        return [m for m in found if m.decl.kind != "export"]

    def _stars(self, path: str) -> list[MemberInfo]:
        """The modules whose values *path* exports with its own."""
        return [m for m in self.index.exported(path, "*") if "type" not in m.decl.mods]

    def _value(self, path: str, held: Sequence[MemberInfo]) -> Type:
        function = next((m for m in held if m.decl.kind in _FUNCTIONS), None)
        if function is not None and all(m.decl.kind in _FUNCTIONS for m in held):
            return ("b", function.id, None, None)
        named = [m for m in held if m.decl.kind not in _FUNCTIONS]
        given = join([self.evaluate(path, m.decl.value) for m in named])
        if function is None:
            return given
        own: Type = ("b", function.id, None, None)
        if any(m.decl.value is not None and _merges(m.decl.value) for m in named):
            return merged((own, given))
        return join([own, given])

    def own_value(self, path: str, name: str) -> Type:
        """What the module *path* itself calls *name*."""

        def compute() -> Type:
            held = self._held(path, name, exported=False)
            if held:
                return self._value(path, held)
            # A class that nothing exports has only its type declared.
            info = self.declared(path, name)
            return ("y", ("c", info.key, ())) if info is not None and info.kind in _CLASSES else MISSING

        return self.index.answer(("value", path, name), compute, None)

    def global_value(self, path: str, name: str) -> Type:
        found = self.own_value(path, name)
        if found != MISSING:
            return found
        # A file that imports and exports nothing shares its names with every other.
        shared = self.index.extensions(name, Place(""))
        scripts = {m.place.path for m in shared if not m.library} - {path}
        if scripts:
            return self.own_value(next(iter(scripts)), name) if len(scripts) == 1 else None
        found = self.own_value(GLOBALS, name)
        if found != MISSING:
            return found
        # A framework may load the repo's own functions as globals.
        return None if self.index.runs_own(name) else ("x", name, ())

    def exported_value(self, path: str, name: str) -> Type:
        def compute() -> Type:
            held = self._held(path, name, exported=True)
            if held:
                return self._value(path, held)
            info = self.declared(path, name)
            if info is not None and "export" in info.mods and info.kind in _CLASSES:
                return ("y", ("c", info.key, ()))
            if name != "export=" and (whole := self._held(path, "export=", exported=True)):
                value = self._value(path, whole)
                return value if name == "default" else self.operations.attribute(value, name)
            for star in self._stars(path) if name != "default" else ():
                found = self.imported_value(path, star.decl.value[1], name)
                if found != MISSING:
                    return found
            return MISSING

        return self.index.answer(("exported", path, name), compute, None)

    #: What can be done with a value. Set once both are made, for they need each other.
    operations: Operations

    def imported_value(self, path: str, module: str, name: str | None) -> Type:
        """What an import written in *path* binds."""
        self.index.log.ask(("import", path, module))
        source = self.modules.target(path, module)
        if source is None:
            return None
        if source[0] == "x":
            return source if name in (None, "export=") else ("x", f"{source[1]}.{name}", ())
        if name is None:
            return source
        found = self.exported_value(source[1], name)
        if found != MISSING:
            return found
        if name == "export=" or (name == "default" and self._is_plain(source[1])):
            return source
        return ("x", f"{source[1][1:]}.{name}", ()) if from_library(source[1]) else MISSING

    def _is_plain(self, path: str) -> bool:
        """Whether the module exports by ``exports.a = x``, so that all of it is what a
        default import gives."""
        return path.endswith((".js", ".cjs")) and not self.index.exported(path, "default")

    def of_module(self, path: str, name: str) -> Type:
        found = self.exported_value(path, name)
        return None if found == MISSING else found

    def holder(self, path: str, name: str, *, exported: bool = False, hops: int = 0) -> str | None:
        """The symbol of the constant *name* holds a value by, followed through imports."""
        for member in self._held(path, name, exported=exported):
            if member.decl.kind in _FUNCTIONS:
                member = self.run(member)
            if member.decl.symbol_id is not None:
                return member.decl.symbol_id
            if member.decl.kind == "export" and member.decl.value is not None:
                return self.holder_of(path, _first(member.decl.value), hops + 1)
        if exported and name != "default":
            for star in self._stars(path):
                if (found := self.holder_of(path, ("import", star.decl.value[1], name), hops + 1)) is not None:
                    return found
        return None

    def holder_of(self, path: str, expr: Any, hops: int = 0) -> str | None:
        """:meth:`holder` of what *expr* names."""
        if expr is None or hops > _MAX_HOPS:
            return None
        if expr[0] == "attr" and expr[1] is not None and expr[1][0] == "import" and expr[1][2] is None:
            expr = ("import", expr[1][1], expr[2])
        if expr[0] == "global":
            return self.holder(path, expr[1], hops=hops)
        if expr[0] == "import" and expr[2] is not None:
            self.index.log.ask(("import", path, expr[1]))
            source = self.modules.target(path, expr[1])
            if source is None:
                return self.modules.foreign(path, expr[1], expr[2])
            if source[0] == "m":
                return self.holder(source[1], expr[2], exported=True, hops=hops)
        return None

    # -- Types by name -----------------------------------------------------

    def declared(self, path: str, place: str) -> TypeInfo | None:
        """The type the file *path* declares at *place*."""
        self.index.log.ask(("type", place))
        return self.index.types.get(f"{path}|{place}")

    def own_type(self, path: str, name: str, args: tuple[Type, ...] = ()) -> Type:
        info = self.declared(path, name)
        if info is not None:
            return self.of(info, args)
        value = self.own_value(path, name)  # ``const A = class { ... }``
        if value == MISSING:
            return MISSING
        return value[1] if value is not None and value[0] == "y" else None

    def global_type(self, path: str, name: str, args: tuple[Type, ...]) -> Type:
        found = self.own_type(path, name, args)
        if found != MISSING:
            return found
        shared = [i for i in self.index.declared(name, 0) if "script" in i.mods and not i.library]
        if shared:
            return self.of(shared[0], args) if len(shared) == 1 else None
        info = self.index.types.get(f"{GLOBALS}|{name}")
        return self.of(info, args) if info is not None else ("x", name, args)

    def exported_type(self, path: str, name: str, args: tuple[Type, ...]) -> Type:
        def compute() -> Type:
            for member in self.index.exported(path, name):
                if member.decl.kind == "export" and member.decl.value is not None:
                    return self._renamed(path, _first(member.decl.value))
            info = self.declared(path, name)
            if info is not None and "export" in info.mods:
                return self.of(info, ())
            if (whole := self.index.exported(path, "export=")) and whole[0].decl.value is not None:
                held = self._renamed(path, _first(whole[0].decl.value))
                if name in ("default", "export="):
                    return held
            for star in self.index.exported(path, "*"):
                found = self.imported_type(path, star.decl.value[1], name)
                if found != MISSING:
                    return found
            value = self.exported_value(path, name)
            if value == MISSING:
                return MISSING
            return value[1] if value is not None and value[0] == "y" else None

        found = self.index.answer(("exported type", path, name), compute, None)
        return self.applied(found, args)

    def _renamed(self, path: str, expr: Any) -> Type:
        """The type an ``export { a as b }`` shows."""
        if expr is None:
            return None
        if expr[0] == "global":
            return self.own_type(path, expr[1])
        if expr[0] == "import" and expr[2] is not None:
            return self.imported_type(path, expr[1], expr[2])
        value = self.evaluate(path, expr)
        return value[1] if value is not None and value[0] == "y" else None

    def imported_type(self, path: str, module: str, name: str | None, args: tuple[Type, ...] = ()) -> Type:
        self.index.log.ask(("import", path, module))
        source = self.modules.target(path, module)
        if source is None:
            return None
        if source[0] == "x":
            return ("x", f"{source[1]}.{name}", args) if name is not None else source
        if name is None:
            return source
        found = self.exported_type(source[1], name, args)
        if found == MISSING and from_library(source[1]):
            return ("x", f"{source[1][1:]}.{name}", args)
        return found

    def of(self, info: TypeInfo, args: tuple[Type, ...]) -> Type:
        """The type *info* declares, with *args*: what an alias stands for."""
        self.index.log.ask(info.asked)
        if info.kind != "alias of":
            return ("c", info.key, args)
        decl = info.fragments[0].decl

        def compute() -> Type:
            return self.written(info.home, decl.target)

        t = self.index.answer(("alias of", info.key), compute, None)
        return substitute(t, self.filled(info, args)) if args else t

    def applied(self, t: Type, args: tuple[Type, ...]) -> Type:
        """The generic type *t* with *args*."""
        if not args or t is None or t == MISSING:
            return t
        if t[0] in ("c", "x") and not t[2]:
            return (*t[:2], args)
        owners = {p[1] for p in _open(t)}
        info = self.index.types.get(next(iter(owners))) if len(owners) == 1 else None
        return substitute(t, self.filled(info, args)) if info is not None else t

    # -- Types -------------------------------------------------------------

    def params(self, info: TypeInfo) -> tuple[Type, ...]:
        return tuple(("v", info.key, b.param) for b in info.fragments[0].decl.bounds)

    def filled(self, info: TypeInfo, args: tuple[Type, ...]) -> dict[Any, Type]:
        """What *args* fix the type parameters of *info* to, a default where one ends."""
        fixed: dict[Any, Type] = {}
        for i, bound in enumerate(info.fragments[0].decl.bounds):
            given = args[i] if i < len(args) else None
            if i >= len(args) and bound.assoc:
                given = substitute(self.written(info.home, bound.assoc[0][1]), fixed)
            fixed["v", info.key, bound.param] = given
        return fixed

    def bases(self, info: TypeInfo) -> tuple[Type, ...]:
        """What the type extends."""
        return self.index.bases(info)[: self.extended(info)]

    def extended(self, info: TypeInfo) -> int:
        return next((int(m.partition(" ")[2]) for m in info.mods if m.startswith("extends ")), 0)

    def ancestors(self, t: Type) -> Ancestors | None:
        """*t* and what it extends, then what it only promises to have."""
        info = self.index.info(t)
        if info is None or t is None:
            return None
        own = self.index.instance(info)
        if t != own:
            chain, unseen, unknown, gap = self.index.ancestors(own)
            fixed = self.filled(info, t[2])
            if fixed:
                chain = tuple([a._replace(type=substitute(a.type, fixed)) for a in chain])
            return Ancestors(chain, unseen, unknown, gap)
        return self._own_ancestors(info, own)

    def _own_ancestors(self, info: TypeInfo, own: Any) -> Ancestors:
        chain: list[Ancestor] = [Ancestor(own, info, 0)]
        seen, gap = {own[1]}, None
        extended = self.extended(info)
        for i, base in enumerate(self.index.bases(info)):
            line = self.index.ancestors(base)
            known = self._is_read(base)
            if not known and i >= extended:
                continue
            if not known or (line.gap is not None and i < extended):
                gap = len(chain) + (line.gap or 0) if gap is None else gap
            above = line.chain if known else (Ancestor(base, None, 1),)
            new = [a for a in above if a.type is None or a.type[1] not in seen]
            seen.update(a.type[1] for a in new if a.type is not None)
            chain += [a._replace(depth=a.depth + 1) for a in new]
        return Ancestors(tuple(chain), gap is not None, any(a.type is None for a in chain), gap)

    def _is_read(self, base: Any) -> bool:
        return base is not None and base[0] == "c" and self.index.info(base) is not None

    def as_ancestor(self, t: Type, key: str) -> Type:
        for above in self.index.ancestors(t).chain:
            if above.type is not None and above.type[0] == "c" and above.type[1] == key:
                return above.type
        return None

    def bound(self, parameter: Any) -> Type:
        if parameter[2] == THIS:
            info = self.index.info(("c", parameter[1], ()))
            return self.index.instance(info) if info is not None else None
        return next(iter(self.index.bounds(parameter)), None)

    def base_class(self, key: str) -> Type:
        """What the class *key* extends, None where it extends nothing it can name."""
        info = self.index.info(("c", key, ()))
        return next(iter(self.bases(info)), None) if info is not None else None

    def below(self, info: TypeInfo, name: str) -> bool:
        """Whether a type of the repo derives from *info* and has a member *name*."""

        def compute() -> bool:
            holding = {i.key for i in self.index.declaring(name)}
            pending, seen = [info], {info.key}
            while pending and holding:
                at = pending.pop()
                for spelled in (at.name.rpartition(".")[2], "default"):
                    for one in self.index.derived(spelled):
                        if one.key in seen or all(b is None or b[1] != at.key for b in self.index.bases(one)):
                            continue
                        if one.key in holding:
                            return True
                        seen.add(one.key)
                        pending.append(one)
            return False

        return self.index.answer(("below", info.key, name), compute, False)

    # -- Objects -----------------------------------------------------------

    def literal(self, path: str, place: str) -> Type:
        """The type of the object literal a header names *place*: one with functions is
        declared as a type, any other is ``("r", path, place)``."""
        held = self.index.exported(path, place)
        return ("r", path, place) if held else ("c", f"{path}|{place}", ())

    def properties(self, literal: Any) -> Sequence[tuple[str, str, Expr]]:
        """``(name, kind, value)`` of all that :meth:`literal` holds."""
        return self.index.exported(literal[1], literal[2])[0].decl.value or ()

    # -- Functions ---------------------------------------------------------

    def member(self, id_: str) -> MemberInfo:
        found = self.index.member(id_)
        assert found is not None
        key = ("export", found.place.path) if found.owner is None else ("member", found.owner.key)
        self.index.log.ask((*key, found.name))
        return found

    def siblings(self, info: MemberInfo) -> list[MemberInfo]:
        """The declarations of the function *info* is one of."""
        if info.owner is None:
            held = self.index.exported(info.place.path, info.name)
        else:
            held = self.index.own(info.owner, info.name)
        return [m for m in held if m.decl.kind in _FUNCTIONS and is_static(m) == is_static(info)]

    def run(self, info: MemberInfo) -> MemberInfo:
        """The declaration with a body, *info* itself where there is none."""
        held = self.siblings(info)
        return next((m for m in held if m.decl.kind == "function"), info)

    def signatures(self, info: MemberInfo) -> list[MemberInfo]:
        """What a caller of the function sees."""
        held = self.siblings(info)
        return [m for m in held if m.decl.kind == "signature"] or held

    def parameter(self, id_: str, i: int) -> Type:
        info = self.member(id_)

        def compute() -> Type:
            param = info.decl.params[i]
            if param.type is not None:
                return self.written(info.place.path, param.type)
            return self.evaluate(info.place.path, param.default) if param.default is not None else None

        return self.index.answer(("param", id_, i), compute, None)

    def returned(self, info: MemberInfo) -> Type:
        """What a call gives, worked out where it is not written."""

        def compute() -> Type:
            if info.decl.ret is not None:
                return self.written(info.place.path, info.decl.ret)
            if info.decl.value is None:
                return None
            return produced(self.evaluate(info.place.path, info.decl.value), info.decl.mods, self.awaited)

        return self.index.answer(("ret", info.id), compute, None)

    def awaited(self, t: Type) -> Type:
        """What waiting for a *t* gives."""
        if t is None or t == NULL:
            return t
        if t[0] == "u":
            return join([self.awaited(arm) for arm in t[1]])
        if t[0] == "x":
            return None
        if t[0] == "c":
            for name in ("Promise", "PromiseLike"):
                held = self.as_ancestor(t, builtin(name)[1])
                if held is not None:
                    return self.awaited(held[2][0]) if held[2] else None
        return t

    def field(self, member: MemberInfo) -> Type:
        def compute() -> Type:
            return self.evaluate(member.place.path, member.decl.value)

        return self.index.answer(("field", member.id), compute, None)


def produced(t: Type, mods: Sequence[str], awaited: Callable[[Type], Type]) -> Type:
    """What calling a function gives whose body hands back *t*, ``("t", (returned,
    yielded), ())``."""
    if t is None:
        return None
    returned, yielded = t[1]
    if "generator" in mods:
        return builtin("AsyncGenerator" if "async" in mods else "Generator", yielded, returned)
    if returned == NEVER:
        returned = None
    return promise(awaited(returned)) if "async" in mods else returned


def _first(held: Any) -> Expr:
    """The first value a header says a name has."""
    if held[0] == "slice":
        return ("slice", held[1], _first(held[2]))
    return held[1][0] if held[0] in ("any", "first", "merged") else None


def _merges(held: Any) -> bool:
    return bool(held[0] == "merged" or (held[0] == "slice" and held[2][0] == "merged"))


def _open(t: Type) -> list[Any]:
    return [p for p in parameters_in(t) if p[2] != THIS]


__all__ = ["A_MODULE", "Program", "from_library", "is_static", "produced"]
