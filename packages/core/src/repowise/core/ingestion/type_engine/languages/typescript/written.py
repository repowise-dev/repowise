"""The types that code writes, and those its place gives a value that writes none."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ...definitions import Frame, arms, join
from ...facts import REST, Expr
from ...library_values import LibraryValues
from ...types import NO_IMPORT, NULL, Type
from .operations import Argument, Operations
from .program import Program
from .values import (
    BOOLEAN,
    GLOBALS,
    IS,
    MISSING,
    PRIMITIVES,
    REST_OF,
    STRING,
    THIS,
    array,
    builtin,
    merged,
)

#: Library types that are the type they are given, or say one thing about it.
_SAME = frozenset(
    {"Partial", "Required", "Readonly", "Pick", "Omit", "Exclude", "Extract", "NoInfer", "ThisType"}
)
_BASES = {"string": STRING, "number": PRIMITIVES["number"], "boolean": BOOLEAN}


class WrittenTypes(LibraryValues):
    """Evaluates the forms of :mod:`~.....parser.flow.typescript_types`."""

    _program: Program
    _ops: Operations
    _path: str

    def written(self, ref: Expr, env: Frame) -> Type:
        """The type *ref* writes, None for one nobody can tell."""
        if ref is None:
            return None
        self.spend(1)
        reader: Callable[[Any, Frame], Type] | None = getattr(self, f"_type_{ref[0]}", None)
        found = reader(ref, env) if reader is not None else None
        return None if found == MISSING else found

    def _all_written(self, refs: Any, env: Frame) -> tuple[Type, ...]:
        return tuple([self.written(ref, env) for ref in refs])

    def _type_slice(self, ref: Any, env: Frame) -> Type:
        return self.written(ref[2], Frame(env.at, ref[1], env.given))

    def _type_n(self, ref: Any, env: Frame) -> Type:
        _, name, given, qualifier = ref
        args = self._all_written(given, env)
        if qualifier is not None:
            return self._qualified(qualifier, name, args, env)
        found = self._program.global_type(self._path, name, args)
        library = found is not None and found[0] == "c" and found[1] == f"{GLOBALS}|{name}"
        return self._utility(name, found, args) if library else found

    def _qualified(self, qualifier: Any, name: str, args: tuple[Type, ...], env: Frame) -> Type:
        """``ns.Name``: a type of a module, or of a namespace."""
        names, head = [name], qualifier
        while head[0] == "n" and head[3] is not None:
            names, head = [head[1], *names], head[3]
        if head[0] in ("import", "timport"):
            exported = head[2] if head[0] == "import" else None
            source = self._program.imported_type(self._path, head[1], exported)
            if source is None or source[0] == "x":
                return ("x", ".".join([source[1], *names]), args) if source else None
            if source[0] == "m":
                return self._program.exported_type(source[1], ".".join(names), args)
            return None
        if head[0] != "n":
            return None
        place = ".".join([head[1], *names])
        info = self._program.declared(self._path, place)
        if info is not None:
            return self._program.of(info, args)
        held = self._program.global_value(self._path, head[1])
        return ("x", f"{NO_IMPORT}{place}", args) if held is not None and held[0] == "x" else None

    def _utility(self, name: str, found: Type, args: tuple[Type, ...]) -> Type:
        first = args[0] if args else None
        if name in _SAME:
            return first
        if name == "NonNullable":
            return join([a for a in arms(first) if a != NULL]) if first is not None else None
        if name == "Awaited":
            return self._program.awaited(first)
        if name == "ReturnType":
            return self._ops.call(first, None)
        if name == "InstanceType":
            return self._ops.construct(first, None)
        if name == "Parameters":
            shapes = self._ops.shapes(first)
            return ("t", tuple(map(shapes[0].at, range(len(shapes[0].params)))), ()) if len(shapes) == 1 else None
        return found

    def _type_import(self, ref: Any, _env: Frame) -> Type:
        args = self._all_written(ref[3], _env) if len(ref) > 3 else ()
        return self._program.imported_type(self._path, ref[1], ref[2], args)

    def _type_timport(self, _ref: Any, _env: Frame) -> Type:
        return None

    def _type_type(self, ref: Any, env: Frame) -> Type:
        info = self._program.declared(self._path, ref[1])
        return self._program.of(info, ()) if info is not None else None

    def _type_tapp(self, ref: Any, env: Frame) -> Type:
        return self._program.applied(self.written(ref[1], env), self._all_written(ref[2], env))

    def _type_instance(self, ref: Any, env: Frame) -> Type:
        """What ``extends f(x)`` names: the instances of the class that is its value."""
        value = self.read(ref[1], env)
        made = join([self._instances(arm) for arm in arms(value)])
        if value is not None and value[0] == "x":
            return value
        return self._program.applied(made, self._all_written(ref[2], env))

    def _instances(self, value: Any) -> Type:
        if value is not None and value[0] == "i":  # a function that is a class too
            value = next((part for part in value[1] if part is not None and part[0] == "y"), None)
        return value[1] if value is not None and value[0] == "y" else None

    def _type_tvar(self, ref: Any, env: Frame) -> Type:
        return ("v", self.owner(ref[1], env), ref[2])

    def owner(self, owner: str | int, env: Frame) -> str:
        raise NotImplementedError

    def _type_tthis(self, ref: Any, _env: Frame) -> Type:
        return ("v", f"{self._path}|{ref[1]}", THIS)

    def _type_tprim(self, ref: Any, _env: Frame) -> Type:
        return PRIMITIVES.get(ref[1])

    def _type_null(self, _ref: Any, _env: Frame) -> Type:
        return NULL

    def _type_tlit(self, ref: Any, _env: Frame) -> Type:
        return ("l", _BASES[ref[1]], (ref[2],))

    def _type_tunion(self, ref: Any, env: Frame) -> Type:
        held: dict[Type, list[str]] = {}
        rest: list[Type] = []
        for t in self._all_written(ref[1], env):
            for arm in arms(t):
                if arm is None:
                    return None
                if arm[0] == "l":
                    held.setdefault(arm[1], []).extend(arm[2])
                else:
                    rest.append(arm)
        # The texts a value may be are one type, however many there are.
        literals = (("l", base, tuple(dict.fromkeys(texts))) for base, texts in held.items())
        return self._ops.joined([*rest, *literals])

    def _type_tinter(self, ref: Any, env: Frame) -> Type:
        return merged(self._all_written(ref[1], env))

    def _type_tarray(self, ref: Any, env: Frame) -> Type:
        return array(self.written(ref[1], env))

    def _type_ttuple(self, ref: Any, env: Frame) -> Type:
        return ("t", self._all_written(ref[1], env), ())

    def _type_tfn(self, ref: Any, env: Frame) -> Type:
        params = self._all_written([p[2] for p in ref[1]], env)
        if ref[1] and ref[1][-1][1] == REST:
            params = (*params[:-1], ("c", REST_OF, (params[-1],)))
        return ("f", params, self.written(ref[2], env), False, None)

    def _type_tnew(self, ref: Any, env: Frame) -> Type:
        return ("y", self.written(ref[2], env))

    def _type_tpred(self, ref: Any, env: Frame) -> Type:
        return ("c", IS, (self.written(ref[2], env),))

    def _type_typeof(self, ref: Any, env: Frame) -> Type:
        return self.read(ref[1], env)

    def _type_tmapped(self, ref: Any, env: Frame) -> Type:
        return builtin("Record", STRING, self.written(ref[1], env))

    def _type_tindex(self, ref: Any, env: Frame) -> Type:
        held = self.written(ref[1], env)
        if held is not None and ref[2] is not None and ref[2][0] == "tkeyof":
            return self._ops.values(held)
        key = self.written(ref[2], env)
        if held is None or key is None:
            return None
        if key[0] == "l" and key[1] == STRING:
            return join([self._ops.attribute(held, name) for name in key[2]])
        return self._ops.element(held) if key == PRIMITIVES["number"] else None

    # -- What a place asks for ---------------------------------------------

    def _type_ctx(self, ref: Any, env: Frame) -> Type:
        """Parameter *i* of a function that is taken for the type around it."""
        wanted = self.written(ref[1], env)
        held = [self._ops.shapes(arm) for arm in arms(wanted) if arm is not None and arm != NULL]
        given = [shape.at(ref[2]) for shapes in held for shape in shapes[-1:]]
        return join(given) if given else None

    def _type_argof(self, ref: Any, env: Frame) -> Type:
        """What a call takes in place *i*, by what else it is handed."""
        call = env.defs[ref[1][1][0]]
        return self.taken(call, ref[2], env) if call is not None else None

    def taken(self, call: Any, i: int, env: Frame) -> Type:
        form, target, given, targs = call
        value, args = self.read(target, env), self.arguments(given, env)
        fixed = self._all_written(targs, env)
        wanted = []
        for arm in arms(value):
            if arm is None or arm == NULL or arm[0] == "x":
                continue
            shapes = self._ops.shapes(arm, construct=form == "new")
            if len(shapes) > 1:
                shapes = [s for s in shapes if s.takes(len(given)) and s.at(i) is not None]
            for shape in shapes[:1]:
                solved = self._ops.solve(shape, args, fixed, skip=i)
                wanted.append(self._ops.close(shape.at(i), shape, solved))
        return join(wanted) if wanted else None

    def arguments(self, given: Any, env: Frame) -> list[Argument]:
        raise NotImplementedError

    def _type_elemof(self, ref: Any, env: Frame) -> Type:
        wanted = self.written(ref[1], env)
        return self._ops.element(wanted) if wanted is not None else None

    def _type_propof(self, ref: Any, env: Frame) -> Type:
        wanted = self.written(ref[1], env)
        return self._ops.attribute(wanted, ref[2]) if wanted is not None else None

    def _type_retof(self, ref: Any, env: Frame) -> Type:
        wanted = self.written(ref[1], env)
        held = [self._ops.shapes(arm) for arm in arms(wanted) if arm is not None and arm != NULL]
        given = [shape.ret() for shapes in held for shape in shapes[-1:]]
        return join(given) if given else None

    def _type_awaited(self, ref: Any, env: Frame) -> Type:
        return self._program.awaited(self.written(ref[1], env))

    def _type_propsof(self, ref: Any, env: Frame) -> Type:
        """What a JSX element takes: the first parameter of its function."""
        value: Any = self.read(ref[1], env)
        if value is None or value[0] == "x":
            return None
        if value[0] == "y":
            return self._ops.attribute(value[1], "props")
        shapes = self._ops.shapes(value) if value[0] != "u" else []
        return shapes[0].at(0) if len(shapes) == 1 else None

    def _type_outer(self, ref: Any, env: Frame) -> Type:
        return self.written(env.given.outer[ref[1]], Frame(env.at)) if env.given is not None else None


__all__ = ["WrittenTypes"]
