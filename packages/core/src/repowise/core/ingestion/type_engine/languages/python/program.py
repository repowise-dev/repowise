"""What a Python repo declares, asked by module, class and name.

Nothing here opens a body. A class or module name is an expression in the header of
its file, evaluated once, on the first question, and kept (:class:`~..answers.Answers`).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Iterator, Sequence
from typing import Any, NamedTuple

from ...definitions import join
from ...facts import Expr
from ...frontend import LIBRARY, Place
from ...index import Ancestor, Ancestors, Index, MemberInfo, TypeInfo
from ...types import NULL, Type, parameters_in, substitute
from .modules import Modules
from .values import A_MODULE, ANY_FORMS, BY_NAME, KINDS, MISSING, SOME_CLASS, builtin, known_union


class Signature(NamedTuple):
    #: Per parameter, its type; None where it is unknown.
    params: tuple[Type, ...]
    #: The written return type, :data:`MISSING` where none is written.
    ret: Any


def source_name(name: str) -> str:
    """The name in the source: a lowering keeps the function ``save`` as ``save()``, and as
    ``save#1()`` where the class defines it again."""
    return name.removesuffix("()").partition("#")[0]


def function_name(function: MemberInfo) -> str:
    return source_name(function.name)


def from_library(path: str) -> bool:
    return path.startswith(LIBRARY)


def is_method(function: MemberInfo) -> bool:
    """Whether its first parameter is filled by what it is read on."""
    return function.owner is not None and "staticmethod" not in function.decl.mods


def of_class(function: MemberInfo) -> bool:
    return "classmethod" in function.decl.mods or function_name(function) in _CLASS_METHODS


def self_type(info: TypeInfo) -> Type:
    """What ``self`` is in its methods: whatever class the object turns out to be."""
    return ("v", info.key, "Self")


def _strings(expr: Any, defs: Sequence[Expr] = ()) -> frozenset[str] | None:
    """The strings a list written out in full holds, None for any other expression."""
    form = expr[0] if expr else None
    if form == "slice":
        return _strings(expr[2], expr[1])
    if form == "lit":
        if expr[1] != "str" or len(expr) < 3:
            return None
        # A text that was left out is no name.
        return frozenset(expr[2:]) if expr[2] is not None else frozenset()
    if form == "binary" and expr[1] == "+":
        parts: Iterable[Expr] = expr[2:]
    elif form in ("any", "list", "tuple"):
        parts = expr[1]
    elif form == "use":
        parts = [defs[i] for i in expr[1]]
    else:
        return None
    read = [_strings(part, defs) for part in parts]
    return None if None in read else frozenset().union(*read)  # type: ignore[arg-type]


class Program:
    """The questions of Python's front end, each put to the :class:`Index`."""

    def __init__(self, index: Index, modules: Modules, evaluate: Callable[..., Type]) -> None:
        self.index = index
        self.modules = modules
        modules.ask = index.log.ask
        #: ``(path, expression)`` to its value, in a frame of its own.
        self.evaluate = evaluate

    # -- Modules -----------------------------------------------------------

    def exported(self, path: str, name: str) -> Type:
        """What *name* is in the module *path*, :data:`MISSING` where it has none."""

        def compute() -> Type:
            for member in self.index.exported(path, name):
                return self.value(path, member.decl.value)
            for star in reversed(self.index.exported(path, "*")):
                found = self.starred(path, star.decl.value[1], name)  # type: ignore[index]
                if found != MISSING:
                    return found
            return MISSING

        return self.index.answer(("value", path, name), compute, None)

    def starred(self, path: str, module: str, name: str) -> Type:
        """What ``from module import *`` in *path* binds *name* to, :data:`MISSING` where
        it leaves the name alone."""
        self.index.log.ask(("import", path, module))
        source = self.modules.star(path, module)
        if source is None:
            return MISSING
        hidden = name.startswith("_")
        for listed in self.index.exported(source, "__all__"):
            names = _strings(listed.decl.value)
            if names is not None:
                hidden = name not in names
        return MISSING if hidden else self.exported(source, name)

    def global_name(self, path: str, name: str) -> Type:
        found = self.exported(path, name)
        if found == MISSING:
            found = self.exported(BUILTINS, name)
        if found == MISSING and path in self.modules.typing:
            return ("x", f"typing.{name}", ())
        return None if found == MISSING else found

    def imported(self, path: str, module: str, name: str | None) -> Type:
        """What an import written in *path* binds."""
        self.index.log.ask(("import", path, module))
        if name is None:
            return self.modules.whole(path, module)
        if not module.strip("."):  # ``from . import name`` may name the module ``.name``
            self.index.log.ask(("import", path, module + name))
        source, file = self.modules.named(path, module, name)
        if source is None:
            return None
        if source[0] == "x":
            return ("x", f"{source[1]}.{name}", BY_NAME)
        if file is None:  # the name is a module of the package
            return source
        if file != source[1]:
            if not module.strip(".") and not self.index.exported(file, name):
                return source  # A star there most often leads back to the file that asks.
            found = self.exported(file, name)
            return source if found == MISSING else found
        return self.of_module(file, name)

    def package(self, path: str, module: str) -> Type:
        """What ``import a.b`` binds in *path*."""
        self.index.log.ask(("import", path, module))
        return self.modules.package(path, module)

    def of_module(self, path: str, name: str) -> Type:
        """The attribute *name* of a module."""
        found = self.exported(path, name)
        if found != MISSING:
            return found
        inner = self.modules.inside(path, name)
        if inner is None and path.startswith(LIBRARY):
            return ("x", f"{path[1:]}.{name}", ())
        return inner

    def class_in(
        self, module: str, name: str, package: str | None, app: bool, alone: bool = False
    ) -> Type:
        """The one class of the repo that code loading by name finds as *name* in *module*.
        *package* is where a loader looks for modules by default. With *app*, *module* is
        a Django app. *alone*: only a whole module path will do."""
        if app:
            files = self.modules.ending(f"{module}.models")
        else:
            files = self.modules.ending(f"{package}.{module}", whole=True) if package else []
            files = files or self.modules.ending(module, whole=True)
            files = files or ([] if alone else self.modules.ending(module))
        found = {t for path in files if (t := self.exported(path, name)) != MISSING}
        one = found.pop() if len(found) == 1 else None
        ours = one is not None and one[0] == "y" and one[1] is not None and one[1][0] == "c"
        return one if ours and not from_library(one[1][1]) else None  # type: ignore[index]

    def value(self, path: str, held: Expr) -> Type:
        """What a header says a name holds: as annotated, or any of what it is given."""
        if held is None:
            return None
        if held[0] == "annotated":
            written = self.evaluate(path, held[1])
            if written in ANY_FORMS:
                return self.evaluate(path, held[2]) if len(held) > 2 else None
            return self.annotation(written)
        return join([self.evaluate(path, arm) for arm in held[1]])

    @staticmethod
    def annotation(value: Type) -> Type:
        """The type an expression names, given what it is as a value."""
        if value is None or value == NULL:
            return value
        if value[0] == "y":
            named: Type = value[1]
            return named
        if value[0] == "u":
            return join([Program.annotation(arm) for arm in value[1]])
        if value == ("x", "typing.Self", ()):
            return ("v", "", "Self")
        if value[0] == "x":
            if value[2] in KINDS:
                value = ("x", value[1], ())
            return None if value[1].startswith("typing.") and not value[2] else value
        return None

    # -- Classes -----------------------------------------------------------

    def bases(self, info: TypeInfo) -> tuple[Type, ...]:
        return self.index.bases(info)

    def params(self, info: TypeInfo) -> tuple[Type, ...]:
        """The class's own type parameters, in the order ``C[...]`` fills them."""
        decl = info.fragments[0].decl
        if decl.bounds:
            return tuple(("v", info.key, bound.param) for bound in decl.bounds)

        def compute() -> tuple[Type, ...]:
            found: dict[Type, None] = {}
            for base in self.bases(info):
                if base is None or base[0] != "c":
                    continue
                if base[2] and base[1] in _GENERIC:
                    return tuple(dict.fromkeys(parameters_in(base)))
                found.update(dict.fromkeys(parameters_in(base)))
            return tuple(found)

        return self.index.answer(("params", info.key), compute, ())

    def ancestors(self, t: Type) -> Ancestors | None:
        """*t* and its ancestors in the order Python looks through them. None stands
        where a base could not be followed."""
        info = self.index.info(t)
        if info is None or t is None:
            return None
        own = self.index.instance(info)
        if t != own:
            chain, unseen, unknown, gap = self.index.ancestors(own)
            fixed = self.fixed(info, t)
            if fixed:
                chain = tuple([a._replace(type=substitute(a.type, fixed)) for a in chain])
            return Ancestors(chain, unseen, unknown, gap)
        lines: list[list[Type]] = []
        bases = [b for b in self.bases(info) if b is None or b[1] not in _GENERIC]
        for base in bases:
            above = self.index.info(base)
            lines.append([base] if above is None else [a.type for a in self.index.ancestors(base).chain])
        lines.append(list(bases))
        types = [own, *_merged(lines)]
        root: Type = ("c", _OBJECT, ())
        if own != root:
            types = [a for a in types if a != root] + [root]
        chain = tuple([Ancestor(a, self.index.info(a), i) for i, a in enumerate(types)])
        gap = next((i for i, a in enumerate(chain) if a.info is None), None)
        return Ancestors(chain, gap is not None, None in types, gap)

    def fixed(self, info: TypeInfo, t: Type) -> dict[Any, Type]:
        """What *t*, an instance of *info*, fixes its type parameters to."""
        params = self.params(info)
        args = t[2] if t is not None else ()
        return {p: args[i] if i < len(args) else None for i, p in enumerate(params)}

    def as_ancestor(self, t: Type, key: str) -> Type:
        """*t* seen as the class *key* it is or derives from."""
        for above in self.index.ancestors(t).chain:
            if above.info is not None and above.info.key == key:
                return above.type
        return None

    def may_give(self, t: Any, name: str, after: str | None = None) -> bool:
        """Whether an object typed *t*, a class that is or derives from one nobody has
        read, can have *name* from the repo: code sets it on an object that is not
        ``self`` (for a module, on that one), or a class below *t* has it, declared
        there or beside *t*. With *after*, ``super()`` in that class asks, which goes on
        behind it in the line of the object."""

        def compute() -> bool:
            on = t[1].rpartition(".")[2] if t[2] == A_MODULE else ""
            if after is None and self.index.extensions(f"{on}.{name}", Place("")):
                return True
            return self.index.declared_below(t, re.split(r"[.|]", t[1])[-1], name, after)

        return self.index.answer(("may give", t, name, after), compute, False)

    def open_ended(self, t: Type) -> bool:
        """Whether *t* has an ancestor nobody has read."""
        return self.index.ancestors(t).gap is not None

    def is_enum(self, info: TypeInfo) -> bool:
        return self.as_ancestor(self.index.instance(info), _ENUM) is not None

    def metaclass(self, info: TypeInfo) -> Type:
        """The ``metaclass=`` written on the class itself."""
        written = next((e for name, e in info.fragments[0].decl.decorators if name == "metaclass"), None)
        if written is None:
            return None

        def compute() -> Type:
            return self.annotation(self.evaluate(info.home, written))

        return self.index.answer(("metaclass", info.key), compute, None)

    def bound(self, parameter: Any) -> Type:
        """What a type variable is declared to be at least."""
        _, owner, name = parameter
        if "|" in owner or "::" in owner:
            return next(iter(self.index.bounds(parameter)), None)

        def compute() -> Type:
            for member in self.index.exported(owner, name):
                written = _bound_in(member.decl.value, name)
                return self.annotation(self.evaluate(owner, written)) if written else None
            return None

        return self.index.answer(("bound", owner, name), compute, None)

    def own_member(self, info: TypeInfo, name: str) -> tuple[str, Type] | None:
        """``(kind, value)`` of what the class itself says *name* is, None for nothing."""
        held = self.index.own(info, name)
        if not held:
            return None
        member = held[0].decl

        def compute() -> tuple[str, Type]:
            t = self.value(info.home, member.value)
            t = substitute(t, {("v", "", "Self"): self_type(info)})
            plain = member.kind == "name" and (t is None or t[0] not in ("b", "d", "f", "y"))
            if plain and not name.startswith("__") and self.is_enum(info):
                t = ("c", info.key, ())
            return member.kind, t

        return self.index.answer(("held", info.key, name), compute, ("name", None))

    # -- Functions ---------------------------------------------------------

    def signature(self, info: MemberInfo) -> Signature:
        params = tuple(self.parameter_type(info, i) for i in range(len(info.decl.params)))
        return Signature(params, self.written_return(info))

    # Each part is an answer of its own: a parameter written with a name that this very
    # function defines (``X = wrap(X)``, ``def wrap(c, all: list[X])``) spoils only itself.

    def parameter_type(self, info: MemberInfo, i: int) -> Type:
        def compute() -> Type:
            return self._of_owner(info, self._parameter(info, i))

        return self.index.answer(("param", info.id, i), compute, None)

    def written_return(self, info: MemberInfo) -> Any:
        """The return type as written, :data:`MISSING` where none is."""
        written = info.decl.ret
        if written is None:
            return MISSING

        def compute() -> Type:
            ret = self.annotation(self.evaluate(info.place.path, written))
            return self._handed(info, self._of_owner(info, ret))

        return self.index.answer(("written", info.id), compute, None)

    @staticmethod
    def _of_owner(info: MemberInfo, t: Type) -> Type:
        """*t* with ``Self`` as the function's own class has it."""
        return t if info.owner is None else substitute(t, {("v", "", "Self"): self_type(info.owner)})

    def _parameter(self, info: MemberInfo, i: int) -> Type:
        param = info.decl.params[i]
        if param.type is not None:
            t = self.annotation(self.evaluate(info.place.path, param.type))
            return SOME_CLASS if t == _TYPE else t
        if i == 0 and is_method(info) and info.owner is not None:
            own = self_type(info.owner)
            return ("y", own) if of_class(info) else own
        inherited = self._inherited(info, i)
        if inherited is not None or param.default is None:
            return inherited
        return _default(self.evaluate(info.place.path, param.default))

    def _inherited(self, info: MemberInfo, i: int) -> Type:
        """What the method this one overrides says its parameter *i* is."""
        if info.owner is None or function_name(info).startswith("__init"):
            return None
        wanted = info.decl.params[i].name
        for above, base, _ in self.index.ancestors(self.index.instance(info.owner)).chain[1:]:
            if base is None:
                return None
            held = self.own_member(base, function_name(info))
            if held is None:
                continue
            function = self.function(held[1])
            if function is None or i >= len(function.decl.params):
                return None
            param = function.decl.params[i]
            if param.name != wanted or param.type is None:
                return None
            fixed = {**self.fixed(base, above), self_type(base): self_type(info.owner)}
            return substitute(self.parameter_type(function, i), fixed)
        return None

    def function(self, t: Type) -> MemberInfo | None:
        while t is not None and t[0] == "d":
            t = t[2]
        return self.member(t[1]) if t is not None and t[0] == "b" else None

    def member(self, id_: str) -> MemberInfo:
        """The function *id_* names."""
        found = self.index.member(id_)
        assert found is not None
        around = found.owner
        key = ("export", found.place.path) if around is None else ("member", around.key)
        self.index.log.ask((*key, found.name))
        return found

    def parameter(self, id_: str, i: int) -> Type:
        """Parameter *i* as the function's own body has it."""
        info = self.member(id_)
        t = self.parameter_type(info, i)
        param = info.decl.params[i]
        if param.mode in ("*", "**"):
            return rest_of(param.mode, t)
        if t is None and param.type is None and param.default is None:
            return self._fixture(info, param.name)
        return t

    def _fixture(self, info: MemberInfo, name: str) -> Type:
        """What pytest hands a test or fixture for a parameter of that name."""
        path = info.place.path
        file = path.rpartition("/")[2]
        if not (file.startswith("test_") or file.endswith("_test.py") or file == "conftest.py"):
            return None
        if not function_name(info).startswith("test") and "fixture" not in info.decl.mods:
            return None
        if info.owner is not None:
            for _, owner, _ in self.index.ancestors(self.index.instance(info.owner)).chain:
                held = self.own_member(owner, name) if owner is not None else None
                if held is not None:
                    return self._from_fixture(held[1], info)
        for at in _fixture_files(path):
            if (found := self._from_fixture(self.exported(at, name), info)) is not None:
                return found
        return None

    def _from_fixture(self, t: Type, asking: MemberInfo) -> Type:
        made = self.function(t)
        if made is None or made is asking or "fixture" not in made.decl.mods:
            return None
        given = self.returned(made)
        if given is not None and given[0] == "c" and "generator" in made.decl.mods:
            first: Type = given[2][0]
            return first
        return given

    def _handed(self, info: MemberInfo, written: Type) -> Type:
        """What a call gives, of a function written to return *written*."""
        if "async" in info.decl.mods and "generator" not in info.decl.mods:
            return builtin("typing.Coroutine", None, None, written)
        return written

    def returned_for(self, info: MemberInfo, given: dict[int, Type], level: int) -> Type:
        """What a call gives that hands the function's unannotated parameters the types
        in *given*. *level* counts the calls it was asked through."""
        named = tuple(sorted(given.items()))

        def compute() -> Type:
            held = (info.id, given)
            return produced(self.evaluate(info.place.path, info.decl.value, held, level), info.decl.mods)

        return self.index.answer(("called", info.id, named, level), compute, None)

    def returned(self, info: MemberInfo) -> Type:
        """What a call gives, worked out where it is not written."""
        written = self.written_return(info)
        if written != MISSING:
            return written

        def compute() -> Type:
            t = self.evaluate(info.place.path, info.decl.value)
            return produced(t, info.decl.mods)

        return self.index.answer(("ret", info.id), compute, None)


def _default(given: Type) -> Type:
    """What a parameter without a type is, by its default. Callers may hand in anything:
    a number or a text says what is meant, while code of the repo is one of several."""
    return given if given is not None and given[0] == "c" and from_library(given[1]) else None


def rest_of(mode: str, t: Type) -> Type:
    """What ``*args`` or ``**kwargs`` of *t* is inside the function."""
    if mode == "*":
        return builtin("builtins.tuple", t)
    return builtin("builtins.dict", builtin("builtins.str"), t)


def _fixture_files(path: str) -> Iterator[str]:
    yield path
    at = path
    while at:
        at = at.rpartition("/")[0]
        yield f"{at}/conftest.py" if at else "conftest.py"


def _bound_in(expr: Any, name: str) -> Expr:
    """The ``bound=`` of the ``TypeVar`` called *name* that *expr* creates."""
    if not isinstance(expr, tuple) or not expr:
        return None
    if expr[0] == "typevar" and expr[2] == name:
        call = expr[3]
        written = call[2] if call is not None and call[0] == "call" else ()
        return next((e for label, e in written if label == "bound"), None)
    found = next((held for part in expr if (held := _bound_in(part, name))), None)
    # What it is written with stands in the table around it.
    return ("slice", expr[1], found) if found is not None and expr[0] == "slice" else found


def produced(t: Type, mods: Iterable[str]) -> Type:
    """What calling a function gives, whose body hands back *t* as ``("t", (returned,
    yielded), ())``."""
    if t is None:
        return None
    returned, yielded = t[1]
    if "generator" in mods:
        if "async" in mods:
            return builtin("typing.AsyncGenerator", yielded, None)
        return builtin("typing.Generator", yielded, None, returned)
    if "async" in mods:
        return builtin("typing.Coroutine", None, None, returned)
    return known_union(returned)


BUILTINS = "~builtins"
_OBJECT = builtin("builtins.object")[1]
_ENUM = builtin("enum.Enum")[1]
_TYPE = builtin("builtins.type")
_GENERIC = frozenset({builtin("typing.Generic")[1], builtin("typing.Protocol")[1]})
_CLASS_METHODS = frozenset({"__new__", "__init_subclass__", "__class_getitem__"})


def _merged(lines: list[list[Type]]) -> list[Type]:
    """The C3 merge of *lines*; what it cannot order follows as written."""
    lines = [list(line) for line in lines if line]
    chain: list[Type] = []
    while lines:
        for line in lines:
            head = line[0]
            if not any(_same(head, t) for other in lines for t in other[1:]):
                break
        else:
            head = lines[0][0]
        chain.append(head)
        lines = [rest for line in lines if (rest := [t for t in line if not _same(head, t)])]
    return chain


def _same(a: Type, b: Type) -> bool:
    return a is b if a is None or b is None else a[:2] == b[:2]
