"""GDScript on the type engine: how a name is looked up, and what a value of it is.

A script is a class whose key is its file's path and a bar. A name is a local, a member
of the script or of what it extends, a constant of the class around it, a ``class_name``
or an autoload of its Godot project, or the engine's own. The engine's classes are not
bundled: where a chain of bases ends in one, a member no script declares is the engine's.
Types and functions are values here (``y``, ``b``).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol

from ..definitions import NEVER, Definitions, Frame, arms, join, kept
from ..engine import TypeEngine
from ..evaluate import OUTSIDE, Answer, LimitError
from ..facts import Body, Expr, Header, TRef
from ..frontend import Place
from ..index import Index, MemberInfo, TypeInfo
from ..types import NULL, Type

#: More functions than this and a call may run anything.
_MAX_TARGETS = 4
#: Scripts looked at for the functions a call on something unknown may run; past it the list costs too much.
_MAX_CANDIDATES = 200
_SCENE = "PackedScene"
#: What reads an element of a list, and what gives a value like the one it is asked of.
_ELEMENTS = frozenset(
    {"front", "back", "pick_random", "pop_back", "pop_front", "pop_at", "get", "min", "max"}
)
_COPIES = frozenset({"duplicate", "slice", "filter"})
#: Values no script can extend: a member of theirs is never a function of the repo.
_CLOSED = frozenset(
    {"Signal", "Callable", "Dictionary", "String", "StringName", "int", "float", "bool"}
)


class Project(Protocol):
    """What the Godot projects of a repo say, asked for the file at *path*."""

    def class_named(self, path: str, name: str) -> tuple[bool, str | None]:
        """Whether a script declares ``class_name`` *name*, and the one *path* sees."""

    def autoload(self, path: str, name: str) -> tuple[bool, str | None]:
        """Whether *name* is an autoload, and the script its object runs."""

    def resource(self, path: str, written: str) -> tuple[str, str | None]:
        """What ``preload(written)`` gives: "script" or "scene", and the script. "" for
        neither."""


def _engine(name: str, *args: Type) -> Type:
    return ("x", name, args)


def _script(path: str) -> Type:
    return ("c", f"{path}|", ())


class GDScript:
    root = _engine("Object")

    def __init__(self, project: Project) -> None:
        self.project = project

    def reader(self, index: Index, member: MemberInfo) -> GDScriptReader:
        return GDScriptReader(index, member, self)

    def read(self, _expr: Expr, _env: Any, _evaluator: Any) -> Type:
        return None

    def visible(self, _extension: MemberInfo, _at: Place, _index: Index) -> bool:
        return True

    def called(self, name: str) -> str:
        return name

    def spelled(self, info: TypeInfo) -> str:
        return info.name

    def ancestors(self, _t: Type, _index: Index) -> None:
        return None

    def type_parameters(self, _info: TypeInfo, _index: Index) -> tuple[Type, ...]:
        return ()

    def parameter_type(self, _member: MemberInfo, _position: int, _index: Index) -> Type:
        return None

    # -- Types -------------------------------------------------------------

    def type_named(self, ref: tuple[Any, ...], at: Place, index: Index) -> Type:
        first, *rest = ref[1].split(".")
        if first == "Dictionary" and not rest:
            return _engine(first, *(index.resolve(arg, at) for arg in ref[2]))
        held = self.free(first, at, index)
        for name in rest:
            held = self.attribute(held, name, index)
        if held is None or held[0] == "x":
            return held
        return held[1] if held[0] == "y" else None

    def type_of(self, ref: TRef, at: Place, _index: Index) -> Type:
        if ref is None or ref[0] != "script":
            return None
        kind, script = self.project.resource(at.path, ref[1])
        return _script(script) if kind == "script" and script is not None else None

    # -- Names -------------------------------------------------------------

    def free(self, name: str, at: Place, index: Index) -> Type:
        """What a bare *name* that is no local means."""
        certain = True
        owner = at.owner
        while owner is not None:
            t = index.instance(owner)
            found = self.declared(t, name, index, inside=owner is at.owner)
            if found is not None:
                return found[0]
            certain = certain and not index.ancestors(t).unknown
            owner = owner.outer
        known, script = self.project.class_named(at.path, name)
        if known:
            return ("y", _script(script)) if script is not None else None
        known, script = self.project.autoload(at.path, name)
        if known:
            return _script(script) if script is not None else None
        return _engine(name) if certain else None

    def declared(self, t: Type, name: str, index: Index, inside: bool = True) -> tuple[Type] | None:
        """What the scripts *t* is made of declare as *name*, None for nothing. Without
        *inside*, only what needs no object."""
        nested = index.nested(t, name, 0)
        if nested is not None:
            return (("y", index.instance(nested[0])),)
        for hit in index.members(t, name).hits:
            if inside or hit.member.static:
                return (self.held_by(hit.member, t, index),)
        return None

    def held_by(self, member: MemberInfo, receiver: Type, index: Index) -> Type:
        """What reading *member* gives."""
        kind = member.decl.kind
        if kind == "function":
            return ("b", member.id, receiver, None)
        if kind == "signal":
            return _engine("Signal")
        if kind == "enum":
            return _engine("int")
        return index.answer(("value", member.id), lambda: self._value(member, index), None)

    def _value(self, member: MemberInfo, index: Index) -> Type:
        decl = member.decl
        written = index.written_return(member) if decl.ret is not None else None
        if decl.kind == "field" and decl.ret is not None:
            return written
        reader = self.reader(index, member)
        try:
            held = reader.read(decl.value, Frame(member.place))
        except (LimitError, RecursionError):
            return None
        if decl.kind == "constant":
            return says_more(held, written, index) if decl.ret is not None else held
        # Any object that holds this one can give it another value.
        given_elsewhere = bool(index.extensions(f".{member.name}", member.place))
        if "inferred" in decl.mods:
            return _any_scene(held) if given_elsewhere or "export" in decl.mods else held
        return None if given_elsewhere else held

    # -- Members -----------------------------------------------------------

    def attribute(self, t: Type, name: str, index: Index) -> Type:
        """What ``.name`` of a value of *t* is, a name nobody declares as ``.name`` of the
        engine: ``("x", ".name", (t,))``."""
        if t is None or t == NULL:
            return None
        if t[0] == "y":
            if name == "new":
                return ("new", t[1])
            found = self.declared(t[1], name, index, inside=False)
            return found[0] if found is not None else None
        if t[0] == "c":
            found = self.declared(t, name, index)
            if found is not None:
                return found[0]
            if index.ancestors(t).unknown:
                return None
        return _engine(f".{name}", t)

    def above(self, info: TypeInfo, name: str, index: Index) -> Type:
        """What ``super.name`` is in the class *info*."""
        own = index.instance(info)
        for base in index.bases(info):
            if base is None or base[0] != "c":
                break
            found = self.declared(base, name, index)
            if found is not None:
                return found[0]
            break
        # No script above declares it, so what runs is known to be the engine's.
        return None if index.ancestors(own).unknown else _engine(name)


class GDScriptReader(Definitions):
    """The expressions of one body, or of one variable."""

    def __init__(self, index: Index, member: MemberInfo, lang: GDScript) -> None:
        super().__init__(index, member)
        self._gd = lang

    # -- Sites -------------------------------------------------------------

    def walk(self, body: Body) -> dict[int, Answer]:
        if body.root is None:
            return {}
        defs, sites = body.root
        env = Frame(self.member.place, defs)
        return {site: self._site(expr, env) for site, expr in enumerate(sites)}

    def _site(self, expr: Any, env: Frame) -> Answer:
        handed = expr is not None and expr[0] == "handed"
        try:
            t = self.value(expr[1] if handed else expr, env)
        except (LimitError, RecursionError):
            return Answer(unknown="limit")
        run = [arm for arm in arms(t) if arm != NULL]
        each = [self._runs(arm, handed) for arm in run]
        if not run or None in each:
            return Answer(unknown="receiver", candidates=self._may_run(expr))
        targets = tuple(dict.fromkeys(symbol for one in each for symbol in one or ()))
        if len(targets) > _MAX_TARGETS:
            return Answer(unknown="dynamic")
        return Answer(targets) if targets else OUTSIDE

    def _may_run(self, expr: Any) -> tuple[str, ...]:
        """The functions a call on something unknown may run: those of its name."""
        if expr is None or expr[0] != "attr":
            return ()
        owners = self.index.declaring(expr[2])
        if len(owners) > _MAX_CANDIDATES:
            return ()
        functions = (m.decl.symbol_id for info in owners for m in self.index.own(info, expr[2]))
        return tuple(symbol for symbol in functions if symbol is not None)

    def _runs(self, t: Any, handed: bool) -> tuple[str, ...] | None:
        """The symbols a call of *t* runs, () for the engine's own; None for unknown."""
        if t is None:
            return None
        if t[0] == "b":
            member = self.index.member(t[1])
            symbol = member.decl.symbol_id if member is not None else None
            return (symbol,) if symbol is not None else None
        if t[0] == "new" and not handed:
            return self._constructs(t[1])
        if t[0] == "x" and t[1].startswith("."):
            # An object may be of a script that derives from what is known of it.
            on, name = t[2][0], t[1][1:]
            closed = on is not None and (on[0] in ("a", "b") or on[1] in _CLOSED)
            return () if closed or not self.index.runs_own(name) else None
        return ()

    def _constructs(self, t: Type) -> tuple[str, ...] | None:
        info = self.index.info(t)
        if info is None:
            return () if t is not None and t[0] == "x" else None
        for hit in self.index.members(t, "_init").hits:
            symbol = hit.member.decl.symbol_id
            return (symbol,) if symbol is not None else None
        return (info.symbol_id,) if info.symbol_id is not None else None

    # -- Classes -----------------------------------------------------------

    def subclass(self, t: Type, of: Type) -> bool | None:
        if t is None or of is None:
            return None
        if t == of:
            return True
        if t[0] != "c":
            return False if of[0] == "c" else None
        chain, _, unknown, _ = self.index.ancestors(t)
        if any(a.type is not None and a.type[:2] == of[:2] for a in chain):
            return True
        return None if unknown or of[0] == "x" else False

    def narrowed(self, held: Type, test: Any, truth: bool, env: Frame) -> Type:
        wanted = self.index.resolve(test[1], env.at)
        return self.tested(held, None if wanted is None else (wanted,), truth)

    # -- Forms -------------------------------------------------------------

    def _read_self(self, _expr: Any, env: Frame, _wanted: Type) -> Type:
        return self.index.instance(env.at.owner) if env.at.owner is not None else None

    def _read_free(self, expr: Any, env: Frame, _wanted: Type) -> Type:
        return self._gd.free(expr[1], env.at, self.index)

    @kept
    def _read_attr(self, expr: Any, env: Frame, _wanted: Type) -> Type:
        if expr[1] == ("super",):
            owner = env.at.owner
            return self._gd.above(owner, expr[2], self.index) if owner is not None else None
        held = [arm for arm in arms(self.value(expr[1], env)) if arm != NULL]
        return _known(join([self._gd.attribute(arm, expr[2], self.index) for arm in held]))

    @kept
    def _read_call(self, expr: Any, env: Frame, _wanted: Type) -> Type:
        return _known(join([self._gives(arm) for arm in arms(self.value(expr[1], env))]))

    def _gives(self, t: Any) -> Type:
        """What a call of *t* gives."""
        if t is None:
            return None
        if t[0] == "new":
            return t[1]  # type: ignore[no-any-return]
        if t[0] == "b":
            member = self.index.member(t[1])
            return self.index.written_return(member) if member is not None else None
        if t[0] != "x":
            return None
        if not t[1].startswith("."):
            # ``Vector2(1, 2)``. What another function of the engine gives is not kept.
            return t if t[1][:1].isupper() else None
        return _member_gives(t[2][0], t[1][1:])

    def _read_resource(self, expr: Any, env: Frame, _wanted: Type) -> Type:
        kind, script = self._gd.project.resource(env.at.path, expr[1])
        if kind == "script" and script is not None:
            return ("y", _script(script))
        return (
            _engine(_SCENE, _script(script) if script is not None else None)
            if kind == "scene"
            else None
        )

    def _read_type(self, expr: Any, env: Frame, _wanted: Type) -> Type:
        return self.index.resolve(expr[1], env.at)

    def _read_held(self, expr: Any, env: Frame, _wanted: Type) -> Type:
        """A value where its variable says what it may be."""
        return says_more(self.value(expr[2], env), self.value(expr[1], env), self.index)

    def _read_any(self, expr: Any, env: Frame, _wanted: Type) -> Type:
        """Any of the values the code gives a variable that writes no type."""
        given = [self.value(one, env) for one in expr[1]]
        return _known(join([arm for t in given for arm in arms(t) if arm != NULL]))

    def _read_either(self, expr: Any, env: Frame, _wanted: Type) -> Type:
        return join([self.value(one, env) for one in expr[1]])

    def _read_list(self, expr: Any, env: Frame, _wanted: Type) -> Type:
        return ("a", _known(join([self.value(one, env) for one in expr[1]])))

    def _read_dict(self, expr: Any, env: Frame, _wanted: Type) -> Type:
        return _engine(
            "Dictionary",
            *(_known(join([self.value(one, env) for one in part])) for part in expr[1:]),
        )

    def _read_item(self, expr: Any, env: Frame, _wanted: Type) -> Type:
        """``x[i]``."""
        t = self.value(expr[1], env)
        if t is not None and t[0] == "a":
            return t[1]  # type: ignore[no-any-return]
        return t[2][1] if _is_dictionary(t) else None  # type: ignore[index]

    def _read_each(self, expr: Any, env: Frame, _wanted: Type) -> Type:
        """What a loop over a value gives."""
        t = self.value(expr[1], env)
        if t is not None and t[0] == "a":
            return t[1]  # type: ignore[no-any-return]
        return t[2][0] if _is_dictionary(t) else None  # type: ignore[index]


def _member_gives(on: Type, name: str) -> Type:
    """What the engine's function *name* gives when it is called on a value of *on*."""
    if on is None:
        return None
    if on[0] == "a":
        return on[1] if name in _ELEMENTS else on if name in _COPIES else None
    if on[0] == "c":
        return on if name == "duplicate" else None
    if on[0] == "b" or on[1] == "Callable":
        return _engine("Callable") if name in ("bind", "unbind") else None
    if on[1] == _SCENE and name in ("instantiate", "instance") and on[2]:
        return on[2][0]  # type: ignore[no-any-return]
    return _entry(on, name) if _is_dictionary(on) else None


def _entry(on: Any, name: str) -> Type:
    """What the function *name* of a typed dictionary gives."""
    key, value = on[2]
    gives = {
        "get": value,
        "get_or_add": value,
        "keys": ("a", key),
        "values": ("a", value),
        "duplicate": on,
    }
    return gives.get(name)


def _known(t: Type) -> Type:
    """*t*, unknown where it is no value at all."""
    return None if t == NEVER else t


def _is_dictionary(t: Type) -> bool:
    return t is not None and t[:2] == ("x", "Dictionary") and len(t[2]) == 2


def _any_scene(t: Type) -> Type:
    """*t*, and for a scene any other one."""
    return _engine(_SCENE) if t is not None and t[:2] == ("x", _SCENE) else t


def says_more(given: Type, written: Type, index: Index) -> Type:
    """What a variable declared a *written* holds once it was given a *given*."""
    if written is None:
        return given
    if given is None:
        return _any_scene(written)
    if given[:2] == written[:2] == ("x", _SCENE):
        return given
    held = [arm for arm in arms(given) if arm != NULL]
    if held and all(arm is not None and arm[0] == "c" for arm in held):
        keys = {arm[:2] for arm in held if arm is not None}
        if written[0] == "x" and written[1] not in _CLOSED:
            return given
        if written[0] == "c" and all(
            any(
                a.type is not None and a.type[:2] == written[:2]
                for a in index.ancestors((*key, ())).chain
            )
            for key in keys
        ):
            return given
    return _any_scene(written)


def gdscript_engine(files: Mapping[str, bytes], project: Project) -> TypeEngine:
    """The engine of the GDScript files of a repo."""
    return TypeEngine(GDScript(project), Header(), files.items(), lambda path: path)  # type: ignore[arg-type]
