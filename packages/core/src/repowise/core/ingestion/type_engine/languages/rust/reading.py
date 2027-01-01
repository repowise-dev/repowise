"""One body, read once in the order the compiler checks it.

What a place asks for goes down (*wanted*), what an expression is comes up, and both fix
the variables of :mod:`.inference`. The closures among the arguments of a call are read
after the others, which often say what a closure is given.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from itertools import islice
from typing import Any, TypeVar

from ...evaluate import MAX_DEPTH, MAX_STEPS, OUTSIDE, Answer, LimitError
from ...facts import Body, Expr
from ...frontend import Place
from ...index import Index, MemberInfo, TypeInfo
from ...reads import PAIRED
from ...types import NULL, Type, substitute
from .inference import Inference
from .modules import PRIMITIVES, TYPES, VALUES, Item, Modules, Scope
from .traits import NUMBER, Pick, Traits, is_variable
from .written import OPEN

T = TypeVar("T")

#: Runs a known declaration that the graph has no node for.
_NO_SYMBOL = Answer(unknown="no_symbol", closed=True)

UNIT: Type = ("t", (), ())
BOOL: Type = ("x", "bool", ())
STR: Type = ("x", "str", ())

_TRUTH = frozenset({"==", "!=", "<", ">", "<=", ">=", "&&", "||"})
_OPERATORS = {
    "+": "Add", "-": "Sub", "*": "Mul", "/": "Div", "%": "Rem",
    "&": "BitAnd", "|": "BitOr", "^": "BitXor", "<<": "Shl", ">>": "Shr",
}  # fmt: skip
#: What the macros of the standard library give, those that leave the function apart.
_MACROS: dict[str, tuple[str, tuple[Type, ...]]] = {
    "format": ("String", ()),
    "write": ("Result", (UNIT, None)),
    "writeln": ("Result", (UNIT, None)),
}
_LEAVES = frozenset({"panic", "todo", "unimplemented", "unreachable", "bail", "compile_error"})
_TEXT = frozenset({"concat", "stringify", "env", "include_str", "file", "module_path"})
_STANDARD_MACROS = frozenset(_MACROS) | _LEAVES | _TEXT | {
    "addr_of", "assert", "assert_eq", "assert_ne", "cfg", "column", "dbg", "debug_assert",
    "debug_assert_eq", "debug_assert_ne", "eprint", "eprintln", "format_args", "include",
    "include_bytes", "line", "matches", "option_env", "pin", "print", "println", "ready",
    "thread_local", "try", "vec",
}  # fmt: skip
#: Library types that hold what ``?`` gives as their first argument.
_TRIED = ("Option", "Result")


@dataclass(slots=True)
class _Env:
    """The names in scope at one point."""

    at: Place
    outer: _Env | None = None
    names: dict[str, Type] = field(default_factory=dict)
    #: Of each name whether it holds a reference, see :meth:`RustReader._form`.
    forms: dict[str, str | None] = field(default_factory=dict)

    def inner(self) -> _Env:
        return _Env(self.at, self)

    def find(self, name: str) -> tuple[bool, Type]:
        env: _Env | None = self
        while env is not None:
            if name in env.names:
                return True, env.names[name]
            env = env.outer
        return False, None

    def form(self, name: str) -> str | None:
        env: _Env | None = self
        while env is not None:
            if name in env.names:
                return env.forms.get(name)
            env = env.outer
        return VALUE


#: The form of what is no reference. The others are ``&``, ``&mut`` and ``*``, a pointer.
VALUE, POINTER = "", "*"
#: Where a method is looked for next, by the form of what it is called on.
_NEXT_FORMS = {
    VALUE: (VALUE, "&", "&mut"),
    "&": ("&", VALUE, "&mut"),
    "&mut": ("&mut", VALUE, "&"),
    POINTER: (POINTER,),
}


@dataclass(slots=True)
class _Callee:
    """Something to call: its function type, and what to answer once that is settled."""

    params: tuple[Type, ...]
    ret: Type
    #: What it may run, several where arguments decide.
    picks: tuple[Pick, ...] = ()
    #: What ``Self`` is of a call that names only the trait.
    implementor: Type = None
    #: Whether that is a reference, see :meth:`RustReader._form`.
    form: str | None = None


class RustReader:
    def __init__(
        self,
        index: Index,
        modules: Modules,
        traits: Traits,
        member: MemberInfo,
        asked: dict[Any, Any],
    ) -> None:
        self._index = index
        self._modules = modules
        self._traits = traits
        self._member = member
        self._asked = asked
        self._infer = Inference(traits)
        self._answers: dict[int, Answer] = {}
        #: Those that wait for the type a trait is meant of.
        self._open: list[tuple[int, _Callee]] = []
        #: The function each call runs and the field each access reads, by ``id()``.
        self._ran: dict[int, MemberInfo] = {}
        self._returns: list[Type] = []
        #: What the loops around give, None for one whose ``break`` holds no value.
        self._loops: list[list[Type]] = []
        self._steps = self._depth = 0
        #: What the part before gave, of a chain read in parts, and its form.
        self._last: tuple[Type, str | None] = (None, None)

    def walk(self, body: Body) -> dict[int, Answer]:
        if body.root is not None:
            try:
                self._function(body.root)
                self._infer.settle()
                for site, callee in self._open:
                    self._answer(site, self._implementors(callee))
            except LimitError:
                pass
        missing = Answer(unknown="limit" if self._steps > MAX_STEPS else "not_read")
        return {site: self._answers.get(site, missing) for site in range(len(body.sites))}

    def _function(self, root: Any) -> None:
        _, patterns, value = root
        env = _Env(self._member.place)
        params, ret = self._index.signature(self._member)
        for pattern, t in zip(patterns, params, strict=True):
            self._bind(pattern, t, env)
        for pattern, param in zip(patterns, self._member.decl.params, strict=False):
            if pattern is not None and pattern[0] == "bind":
                env.forms[pattern[1]] = param.mode or VALUE
        around = self._member.owner
        if env.forms.get("self") == VALUE and around is not None:
            env.forms["self"] = _form_of(around.mods)
        if "async" in self._member.decl.mods and ret is not None:
            ret = ret[2][0]
        self._returns.append(ret)
        self._check(value, env, ret)

    # -- Reading -----------------------------------------------------------

    def _read(self, expr: Expr, env: _Env, wanted: Type = None) -> Type:
        """What *expr* is. *wanted* is a hint, :meth:`_check` makes it so."""
        if expr is None:
            return None
        self._steps += 1
        if self._steps > MAX_STEPS:
            raise LimitError
        if self._depth >= MAX_DEPTH:
            return None
        self._depth += 1
        try:
            read = getattr(self, f"_read_{expr[0]}", None)
            return read(expr, env, wanted) if read is not None else None
        finally:
            self._depth -= 1

    def _check(self, expr: Expr, env: _Env, wanted: Type) -> Type:
        """What *expr* is where a *wanted* is asked for."""
        t = self._read(expr, env, wanted)
        self._infer.coerce(t, wanted)
        return t

    def _once(self, question: Any, find: Callable[[], T]) -> T:
        """What *find* gives, kept for the file: its bodies ask most names several times.
        Only for what rests on nothing but the *question* and the index."""
        if question not in self._asked:
            self._asked[question] = find()
        found: T = self._asked[question]
        return found

    def _methods(self, on: Type, name: str, scope: Scope) -> tuple[tuple[Pick, ...], bool]:
        return self._once((on, name, scope), lambda: self._traits.methods(on, name, scope))

    def _each(self, exprs: Iterable[Expr], env: _Env) -> None:
        for expr in exprs:
            self._read(expr, env)

    def _std(self, name: str, *args: Type) -> Type:
        return ("c", self._traits.std(name), args)

    def _is_std(self, t: Type, *names: str) -> bool:
        return t is not None and t[0] == "c" and any(t[1] == self._traits.std(n) for n in names)

    # -- Values ------------------------------------------------------------

    def _read_lit(self, expr: Any, env: _Env, _wanted: Type) -> Type:
        return self._index.resolve(expr[1], env.at)

    def _read_number(self, _expr: Any, _env: _Env, wanted: Type) -> Type:
        wanted = self._infer.full(wanted)
        return wanted if wanted is not None and wanted[0] == "x" else None

    def _read_steps(self, expr: Any, env: _Env, wanted: Type) -> Type:
        around = self._last
        *before, end = expr[1]
        for part in before:
            t = self._read(part, env)
            self._last = t, self._form(part, env)
        t = self._read(end, env, wanted)
        self._last = around
        return t

    def _read_last(self, _expr: Any, _env: _Env, _wanted: Type) -> Type:
        return self._last[0]

    def _read_seq(self, expr: Any, env: _Env, _wanted: Type) -> Type:
        self._each(expr[1], env)
        return None

    def _read_cast(self, expr: Any, env: _Env, _wanted: Type) -> Type:
        self._read(expr[2], env)
        return self._infer.filled(self._index.resolve(expr[1], env.at))

    def _read_tuple(self, expr: Any, env: _Env, wanted: Type) -> Type:
        wanted = self._infer.full(wanted)
        given: tuple[Type, ...] = (None,) * len(expr[1])
        if wanted is not None and wanted[0] == "t" and len(wanted[1]) == len(given):
            given = wanted[1]
        read = tuple(self._check(e, env, w) for e, w in zip(expr[1], given, strict=True))
        return ("t", tuple(self._taken(t, w) for t, w in zip(read, given, strict=True)), expr[2])

    @staticmethod
    def _taken(t: Type, wanted: Type) -> Type:
        """What holds a *t* that was asked to be a *wanted*: a trait object stays one."""
        return wanted if wanted is not None and not is_variable(wanted) else t

    def _read_array(self, expr: Any, env: _Env, wanted: Type) -> Type:
        wanted = self._infer.full(wanted)
        elem = wanted[1] if wanted is not None and wanted[0] == "a" else self._infer.fresh()
        for value in expr[2]:
            self._check(value, env, elem)
        return ("a", elem)

    def _read_range(self, expr: Any, env: _Env, _wanted: Type) -> Type:
        ends = [t for t in (self._read(e, env) for e in expr[1:3]) if t is not None]
        _, first, last, inclusive = expr
        if first is None and last is None:
            return self._std("RangeFull")
        kind = "RangeTo" if first is None else "RangeFrom" if last is None else "Range"
        kind = "RangeInclusive" if inclusive and first is not None else kind
        return self._std(kind, ends[0] if ends else ("x", "usize", ()))

    def _read_unary(self, expr: Any, env: _Env, wanted: Type) -> Type:
        _, op, value = expr
        if op == "*":
            t = self._read(value, env)
            # What a reference points to is its type already.
            return self._behind(self._infer.known(t)) if self._form(value, env) == VALUE else t
        if op not in ("-", "!"):
            return self._read(value, env, wanted)
        t = self._infer.known(self._read(value, env, wanted))
        if t is None or t[0] != "c":
            return t
        has = self._traits.implements(t, self._traits.std("Neg" if op == "-" else "Not"))
        return self._traits.project(t, has, "Output") if has is not None else None

    def _behind(self, t: Type) -> Type:
        """What a smart pointer *t* holds, *t* itself where it is none."""
        return next(islice(self._traits.steps(t), 1, None), t)

    def _read_operator(self, expr: Any, env: _Env, _wanted: Type) -> Type:
        op = expr[1]
        left = self._infer.known(self._read(expr[2], env))
        right = self._read(expr[3], env, left if op in _TRUTH else None)
        if op in _TRUTH:
            return BOOL
        right = self._infer.known(right)
        simple = right is None or is_variable(right) or _is_primitive(right)
        if simple and (left is None or is_variable(left) or _is_primitive(left)):
            # ``2.0 * x`` is what ``x`` is. Of anything else on the left nothing is known.
            return right if left is None and expr[2] and expr[2][0] == "number" else left
        trait = self._traits.std(_OPERATORS.get(op, ""))
        has = self._traits.implements(left, trait, _operand(expr[3], right))
        return self._traits.project(left, has, "Output") if has is not None else None

    def _read_item(self, expr: Any, env: _Env, _wanted: Type) -> Type:
        held = self._infer.known(self._read(expr[1], env))
        at = self._infer.known(self._read(expr[2], env))
        index = self._traits.std("Index")
        for t in self._traits.steps(held):
            if t is None or t == STR:
                return t
            if t[0] == "a":
                return t if expr[3] else t[1]
            if expr[3] and self._is_std(t, "Vec", "String"):
                continue
            has = self._traits.implements(t, index, _operand(expr[2], at))
            if has is not None:
                return self._traits.project(t, has, "Output")
        return None

    def _read_try(self, expr: Any, env: _Env, wanted: Type) -> Type:
        t = self._infer.known(self._read(expr[1], env))
        if self._is_std(t, *_TRIED):
            assert t is not None
            return t[2][0]
        return None

    def _read_await(self, expr: Any, env: _Env, _wanted: Type) -> Type:
        t = self._infer.known(self._read(expr[1], env))
        for trait in ("Future", "IntoFuture"):
            key = self._traits.std(trait)
            if key and (has := self._traits.implements(t, key)) is not None:
                return self._traits.project(t, has, "Output")
        return None

    def _read_async(self, expr: Any, env: _Env, _wanted: Type) -> Type:
        output = self._infer.fresh()
        self._returns.append(output)
        t = self._check(expr[1], env, output)
        self._returns.pop()
        return self._std("Future", output if t != NULL else UNIT)

    # -- Blocks and branches -----------------------------------------------

    def _read_block(self, expr: Any, env: _Env, wanted: Type) -> Type:
        _, statements, value, scope = expr
        env = env.inner()
        if scope is not None:
            path, around = self._modules.scope_of(env.at)
            key = f"{around}.{scope}" if around is not None else f"{path}|{scope}"
            env.at = replace(env.at, space=key)
        left = False
        for statement in statements:
            left = self._read(statement, env) == NULL or left
        if value is None:
            return NULL if left else UNIT
        t = self._check(value, env, wanted)
        return NULL if left else t

    def _read_let(self, expr: Any, env: _Env, _wanted: Type) -> Type:
        _, pattern, ref, value, other = expr
        written = self._infer.filled(self._index.resolve(ref, env.at)) if ref else None
        # ``let x;`` holds what is assigned later.
        t = self._check(value, env, written) if value is not None else self._infer.fresh()
        self._read(other, env)
        self._bind(pattern, written if written is not None else t, env)
        if pattern is not None and pattern[0] == "bind":
            env.forms[pattern[1]] = self._form(value, env)
        return t if t == NULL else None

    def _read_assign(self, expr: Any, env: _Env, _wanted: Type) -> Type:
        self._check(expr[2], env, self._read(expr[1], env))
        return UNIT

    def _read_test(self, expr: Any, env: _Env, _wanted: Type) -> Type:
        self._bind(expr[1], self._read(expr[2], env), env)
        return BOOL

    def _read_all(self, expr: Any, env: _Env, _wanted: Type) -> Type:
        self._each(expr[1], env)
        return BOOL

    def _read_if(self, expr: Any, env: _Env, wanted: Type) -> Type:
        _, test, then, other = expr
        inside = env.inner()
        self._read(test, inside)
        first = self._check(then, inside, wanted)
        if other is None:
            return UNIT
        return self._joined([first, self._check(other, env, wanted)], wanted)

    def _joined(self, arms: list[Type], wanted: Type) -> Type:
        """What a branch gives whose *arms* give these."""
        known = [t for t in arms if t is not None and t != NULL]
        if not known:
            return NULL if arms and all(t == NULL for t in arms) else None
        for t in known[1:]:
            self._infer.unify(known[0], t)
        return self._taken(known[0], self._infer.full(wanted))

    def _read_match(self, expr: Any, env: _Env, wanted: Type) -> Type:
        held = self._read(expr[1], env)
        arms: list[Type] = []
        for pattern, guard, value in expr[2]:
            inside = env.inner()
            self._bind(pattern, held, inside)
            self._read(guard, inside)
            arms.append(self._check(value, inside, wanted))
        return self._joined(arms, wanted)

    def _read_while(self, expr: Any, env: _Env, _wanted: Type) -> Type:
        inside = env.inner()
        self._read(expr[1], inside)
        self._in_loop(expr[2], inside)
        return UNIT

    def _read_for(self, expr: Any, env: _Env, _wanted: Type) -> Type:
        over = self._infer.known(self._read(expr[2], env))
        inside = env.inner()
        self._bind(expr[1], self._element(over), inside)
        self._in_loop(expr[3], inside)
        return UNIT

    def _element(self, over: Type) -> Type:
        """What a loop over *over* gives."""
        if over is None or is_variable(over):
            return None
        for t in self._traits.steps(over):
            for trait in ("Iterator", "IntoIterator"):
                has = self._traits.implements(t, self._traits.std(trait))
                if has is not None:
                    return self._traits.project(t, has, "Item")
        return None

    def _in_loop(self, body: Expr, env: _Env) -> list[Type]:
        self._loops.append([])
        self._read(body, env)
        return self._loops.pop()

    def _read_loop(self, expr: Any, env: _Env, wanted: Type) -> Type:
        given = self._in_loop(expr[1], env)
        return self._joined(given, wanted) if given else NULL

    def _read_break(self, expr: Any, env: _Env, _wanted: Type) -> Type:
        # ``continue`` reads the same: a loop that has only that one gives nothing either.
        t = self._read(expr[1], env) if expr[1] is not None else UNIT
        if self._loops:
            self._loops[-1].append(t)
        return NULL

    def _read_return(self, expr: Any, env: _Env, _wanted: Type) -> Type:
        self._check(expr[1], env, self._returns[-1])
        return NULL

    # -- Patterns ----------------------------------------------------------

    def _bind(self, pattern: Any, t: Type, env: _Env) -> None:
        """Give the names in *pattern* what a *t* taken apart by it holds."""
        if pattern is None:
            return
        match pattern[0]:
            case "bind":
                _, name, inner = pattern
                if inner is not None:
                    self._bind(inner, t, env)
                elif name[:1].isupper() and self._value_item((name,), env) is not None:
                    return
                env.names[name] = t
            case "or":
                for part in pattern[1]:
                    self._bind(part, t, env)
            case "slice":
                parts = [s for s in self._traits.steps(self._infer.known(t)) if s and s[0] == "a"]
                whole = parts[0] if parts else None
                for part in pattern[1]:
                    if part is not None and part[0] == "rest":
                        env.names[part[1]] = whole
                    else:
                        self._bind(part, whole[1] if whole is not None else None, env)
            case "row":
                self._bind_row(pattern, t, env)
            case "fields":
                held = self._fields_of(pattern[1], t, env)
                for name, part in pattern[2]:
                    self._bind(part, held.get(name), env)

    def _bind_row(self, pattern: Any, t: Type, env: _Env) -> None:
        _, path, inside, rest = pattern
        if path is None:
            t = self._infer.known(t)
            types = list(t[1]) if t is not None and t[0] == "t" else []
        else:
            types = list(self._fields_of(path, t, env).values())
        if rest is not None:
            gap = len(types) - (len(inside) - 1)
            types[rest : rest + max(gap, 0)] = [None]
        types += [None] * (len(inside) - len(types))
        for part, held in zip(inside, types, strict=False):
            self._bind(part, held, env)

    def _fields_of(self, path: Any, t: Type, env: _Env) -> dict[str, Type]:
        """The fields of the struct or variant *path* that a *t* is matched with."""
        found = self._shape(path, env)
        if found is None:
            return {}
        whole, fields = found
        self._infer.coerce(self._infer.known(t), whole)
        return fields

    def _shape(self, path: Any, env: _Env) -> tuple[Type, dict[str, Type]] | None:
        """The type a struct or variant *path* builds, and that of each field."""
        names = tuple(name for name, _ in path)
        item = self._value_item(names, env)
        if item is not None and item[0] == "variant":
            member = self._index.member(item[1])
            assert member is not None and member.owner is not None
            whole = self._infer.filled(self._instance(member.owner, path, env))
            fixed = self._index.bindings(member.owner, whole or ())
            types = self._index.signature(member).params
            fields = zip((p.name for p in member.decl.params), types, strict=True)
            return whole, {name: substitute(t, fixed) for name, t in fields}
        t = self._infer.filled(self._type_at(path, env))
        info = self._index.info(t)
        if t is None or info is None or info.kind != "struct":
            return self._variant_of_type(path, env)
        fixed = self._index.bindings(info, t)
        found: dict[str, Type] = {}
        for name in self._index.names(info):
            held = self._index.own(info, name)
            if held[0].decl.kind == "field":
                found[name] = substitute(self._index.written_return(held[0]), fixed)
        return t, found

    def _variant_of_type(self, path: Any, env: _Env) -> tuple[Type, dict[str, Type]] | None:
        """``Self::Name`` and ``Alias::Name``, which are a variant through a type."""
        if len(path) < 2:
            return None
        whole = self._infer.filled(self._type_at(path[:-1], env))
        info = self._index.info(whole)
        held = self._index.own(info, path[-1][0]) if info is not None else ()
        if info is None or not held or held[0].decl.kind != "variant":
            return None
        fixed = self._index.bindings(info, whole or ())
        types = self._index.signature(held[0]).params
        fields = zip((p.name for p in held[0].decl.params), types, strict=True)
        return whole, {name: substitute(t, fixed) for name, t in fields}

    def _instance(self, info: TypeInfo, path: Any, env: _Env) -> Type:
        """*info* with the arguments *path* writes for it, on itself or on its variant."""
        given = next((g for _, g in reversed(path) if g), ())
        read = [self._index.resolve(a, env.at) for a in given]
        count = len(info.params)
        return ("c", info.key, tuple((read + [None] * count)[:count]))

    # -- Names -------------------------------------------------------------

    def _value_item(self, names: tuple[str, ...], env: _Env) -> Item:
        scope = self._modules.scope_of(env.at)
        return self._once((names, scope), lambda: self._modules.path(names, scope, VALUES))

    def _type_at(self, path: Any, env: _Env) -> Type:
        """The type *path* writes."""
        ref: Any = None
        for name, given in path:
            ref = ("as", *given[:2]) if name == "<>" else ("n", name, (*(given or ()), OPEN), ref)
        return self._index.resolve(ref, env.at)

    def _read_name(self, expr: Any, env: _Env, wanted: Type) -> Type:
        _, name, targs, site = expr
        held, t = env.find(name)
        if held:
            if site is not None:
                self._answers[site] = OUTSIDE
            return t
        return self._value(self._callee(((name, targs or None),), env), site, wanted)

    def _read_path(self, expr: Any, env: _Env, wanted: Type) -> Type:
        return self._value(self._callee(expr[1], env), expr[2], wanted)

    def _value(self, callee: _Callee | Type, site: int | None, wanted: Type) -> Type:
        """What *callee* is where it is not called: a function is handed over."""
        if not isinstance(callee, _Callee):
            if site is not None and callee is not None:
                self._answers[site] = OUTSIDE
            return callee
        t: Type = ("f", callee.params, callee.ret, False, None)
        function = self._infer.function(wanted)
        if function is not None:
            self._infer.unify(t, function)
        self._decide(site, callee)
        return t

    def _callee(self, path: Any, env: _Env) -> _Callee | Type:
        """What a *path* in a value's place means: something to call, or its type."""
        names = tuple(name for name, _ in path)
        if not path:
            return None
        item = self._value_item(names, env) if names[0] not in ("Self", "<>") else None
        if item is not None and names[0] in env.at.params:
            item = None
        targs = path[-1][1] or ()
        if item is not None:
            if item[0] == "outside":
                # The repo may have an impl for it: ``i32::from(code)``.
                return self._associated(path, targs, env) if len(path) > 1 else None
            if item[0] == "type":
                return self._built(path, env)
            member = self._index.member(item[1])
            if member is None:
                return None
            if item[0] == "const":
                return self._index.written_return(member)
            if item[0] == "variant":
                return self._built(path, env, member)
            twins = self._twins(member)
            return self._called(tuple(Pick(m, {}, None, None) for m in twins), targs, env)
        if len(path) == 1:
            return self._built(path, env) if names[0] == "Self" else None
        return self._associated(path, targs, env)

    def _twins(self, member: MemberInfo) -> tuple[MemberInfo, ...]:
        """*member* with those that other build settings put in its place."""
        around = member.owner
        if around is not None:
            held = self._index.own(around, member.name)
        else:
            held = self._index.exported(member.place.path, member.name)
        return tuple(m for m in held if m.decl.kind == member.decl.kind)

    def _built(self, path: Any, env: _Env, variant: MemberInfo | None = None) -> _Callee | Type:
        """A tuple struct or a variant as the function that builds it, or as a value."""
        found = self._shape(path, env)
        if found is None:
            return None
        whole, fields = found
        if variant is None:
            info = self._index.info(whole)
            assert info is not None
            if info.kind == "enum":
                variant = self._index.own(info, path[-1][0])[0]
            elif "unit" in info.mods:
                return whole
        if variant is not None and "tuple" not in variant.decl.mods:
            return whole
        # A struct's own name builds it, so its declaration is what is called.
        pick = () if variant is None else (Pick(variant, {}, None, None),)
        return _Callee(tuple(fields.values()), whole, pick, whole if variant is None else None)

    def _associated(self, path: Any, targs: Any, env: _Env) -> _Callee | Type:
        """``Type::name``, ``T::name`` and ``Trait::name``."""
        name = path[-1][0]
        base = self._type_at(path[:-1], env)
        if path[-2][0] == "<>" and len(path) == 2 and path[-2][1][1] is not None:
            return self._qualified(path, base, targs, env)
        info = self._index.info(base)
        if info is not None and info.kind == "enum":
            held = [m for m in self._index.own(info, name) if m.decl.kind == "variant"]
            if held:
                return self._built(path, env, held[0])
        if info is not None and info.kind == "trait" and path[-2][0] != "Self":
            return self._of_trait(base, None, name, targs, env)
        return self._item_of(base, path, targs, env)

    def _qualified(self, path: Any, on: Type, targs: Any, env: _Env) -> _Callee | Type:
        """``<Type as Trait>::name``."""
        trait = self._index.resolve(path[-2][1][1], env.at)
        found = self._of_trait(trait, on, path[-1][0], targs, env)
        if isinstance(found, _Callee):
            found.form = self._written_form(path[-2])
        return found

    def _item_of(self, base: Type, path: Any, targs: Any, env: _Env) -> _Callee | Type:
        """What the impls of the type *base* give *path* its last name."""
        name = path[-1][0]
        base = self._infer.filled(base) if base is not None else None
        picks = self._traits.items(base, name)
        if not picks:
            return None
        if picks[0].member.decl.kind == "const":
            pick = picks[0]
            return self._traits.settled(
                substitute(self._index.written_return(pick.member), pick.bindings)
            )
        picks = _of_form(picks, self._written_form(path[-2]))
        return self._called(
            self._traits.in_scope(picks, self._modules.scope_of(env.at)), targs, env
        )

    def _of_trait(self, trait: Type, on: Type, name: str, targs: Any, env: _Env) -> _Callee | Type:
        """An item a call names by its trait. The type it is meant of may come later."""
        info = self._index.info(trait)
        if info is None:
            # A trait from outside: what the repo implements it with.
            known = self._traits.of_trait(self._infer.known(on), trait, name)
            return self._called(known, targs, env) if known else None
        held = self._index.own(info, name)
        if trait is None or not held or not held[0].is_function:
            return None
        on = self._infer.filled(on)
        given = self._infer.filled(trait)
        assert given is not None
        fixed = {**dict(zip(info.params, given[2], strict=True)), ("v", info.key, "Self"): on}
        for param, arg in zip(info.params, trait[2], strict=True):
            if arg is None and param is not None:
                fixed[param] = ("p", on, trait, param[2])
        callee = self._called((Pick(held[0], fixed, trait, None),), targs, env)
        if isinstance(callee, _Callee):
            callee.implementor = on
        return callee

    # -- Calls -------------------------------------------------------------

    def _called(self, picks: tuple[Pick, ...], targs: Any, env: _Env) -> _Callee:
        """*picks* as one thing to call. Several that differ have only what they share."""
        pick = picks[0]
        params, ret = self._index.signature(pick.member)
        fixed: dict[Type, Type] = {k: v for k, v in pick.bindings.items() if v is not None}
        if len(picks) > 1 and len({p.member.owner for p in picks}) > 1:
            return _Callee((None,) * len(params), None, picks)
        own = pick.member.params
        written = [self._index.resolve(a, env.at) for a in targs]
        for at, param in enumerate(own):
            given = written[at] if at < len(written) else None
            fixed[param] = self._infer.filled(given)
        around = pick.member.owner
        if around is not None:
            for param in around.params:
                fixed.setdefault(param, self._infer.fresh())
        if not fixed:
            plain = [self._traits.settled(t) for t in (*params, ret)]
            return _Callee(tuple(plain[:-1]), plain[-1], picks)
        for param in (*own, *(around.params if around is not None else ())):
            for bound in self._index.bounds(param or ()):
                self._infer.needs(fixed[param], self._put(bound, fixed))
        return _Callee(tuple(self._put(p, fixed) for p in params), self._put(ret, fixed), picks)

    def _put(self, t: Type, fixed: Mapping[Any, Type]) -> Type:
        return self._traits.settled(substitute(t, fixed))

    def _what_runs(self, callee: Any, env: _Env) -> tuple[_Callee | Type, Any]:
        """What a call that is no method call runs, and its site where it has a name."""
        if callee[0] == "name" and not env.find(callee[1])[0]:
            return self._callee(((callee[1], callee[2] or None),), env), callee[3]
        if callee[0] == "path":
            return self._callee(callee[1], env), callee[2]
        t = self._infer.known(self._read(callee, env))
        # ``Box<dyn Fn()>`` is called as what it holds.
        held = (s for s in self._traits.steps(t) if s is not None and s[0] == "f")
        return next(held, None) or self._infer.function(t), None

    def _read_call(self, expr: Any, env: _Env, wanted: Type) -> Type:
        _, callee, args = expr
        if callee is None:
            self._each(args, env)
            return None
        if callee[0] == "member" and callee[4] is not None:
            return self._method_call(callee, args, env, wanted)
        found, site = self._what_runs(callee, env)
        if isinstance(found, _Callee):
            if found.picks:
                self._ran[id(callee)] = found.picks[0].member
            return self._run(found, args, env, wanted, site)
        if site is not None:
            self._answers[site] = self._unresolved(callee, env)
        if found is not None and found[0] == "f":
            return self._run(_Callee(found[1] or (), found[2]), args, env, wanted, None)
        self._each(args, env)
        return None

    def _unresolved(self, callee: Any, env: _Env) -> Answer:
        """The answer of a call to a name nothing in the repo is found for."""
        path = ((callee[1], None),) if callee[0] == "name" else callee[1]
        names = tuple(name for name, _ in path)
        if not names:
            return Answer(unknown="unread")
        if names[0] == "<>" or len(names) > 1:
            base = self._type_at(path[:-1], env)
            if base is not None:
                lacks = self._traits.lacks(base, names[-1])
                return OUTSIDE if lacks else Answer(unknown="receiver")
            item = self._modules.path(names[:-1], self._modules.scope_of(env.at), TYPES)
            outside = item is not None and item[0] == "outside"
            return OUTSIDE if outside or names[0] in PRIMITIVES else Answer(unknown="no_type")
        item = self._value_item(names, env)
        return OUTSIDE if item is not None and item[0] == "outside" else Answer(unknown="no_name")

    def _receiver_methods(
        self, value: tuple[Any, ...], env: _Env, on: Type, name: str, scope: Scope
    ) -> tuple[tuple[Pick, ...], bool]:
        """Narrow candidate methods by dereferencing and receiver form."""
        picks, outside = self._methods(on, name, scope)
        if picks and value[:2] == ("unary", "*") and self._form(value[2], env) is None:
            # ``*x`` is what ``x`` refers to, or what a smart pointer holds.
            held, _ = self._methods(self._behind(on), name, scope)
            picks, outside = (picks, outside) if held == picks else ((), False)
        if len({_owner_form(p) for p in picks} | {VALUE}) > 1:
            picks = _of_form(picks, self._form(value, env))
        return picks, outside

    def _method_call(self, callee: Any, args: Any, env: _Env, wanted: Type) -> Type:
        _, value, name, targs, site = callee
        on = self._infer.known(self._read(value, env))
        scope = self._modules.scope_of(env.at)
        picks, outside = self._receiver_methods(value, env, on, name, scope)
        if not picks:
            self._answers[site] = OUTSIDE if outside else Answer(unknown="receiver")
            self._each(args, env)
            return None
        picks = self._traits.in_scope(picks, scope)
        if name == "into":
            picks = self._via_from(picks, value, args, env, on, wanted)
        found = self._called(picks, targs, env)
        found.params = found.params[1:]
        self._ran[id(callee)] = picks[0].member
        return self._run(found, args, env, wanted, site)

    def _via_from(
        self, picks: tuple[Pick, ...], value: Expr, args: Any, env: _Env, source: Type, wanted: Type
    ) -> tuple[Pick, ...]:
        """Only the standard blanket Into delegates to the destination's From<Self>."""
        if len(picks) != 1 or args or self._form(value, env) != VALUE:
            return picks
        pick = picks[0]
        if not pick.member.library or pick.on != source or not self._is_std(pick.trait, "Into"):
            return picks
        return self._local_from(source, self._infer.known(wanted)) or picks

    def _local_from(self, source: Type, target: Type) -> tuple[Pick, ...]:
        """Require an exact by-value match even if of_trait falls back to namesakes."""
        if not _plain_conversion(source, target):
            return ()
        trait = self._std("From", source)
        found = self._traits.of_trait(target, trait, "from")
        if len(found) != 1 or found[0].trait != trait or found[0].member.library:
            return ()
        params = found[0].member.decl.params
        if len(params) != 1 or params[0].mode or _owner_form(found[0]) != VALUE:
            return ()
        return found

    def _run(self, callee: _Callee, args: Any, env: _Env, wanted: Type, site: int | None) -> Type:
        """Read the arguments of a call and give what it returns."""
        if callee.ret is not None and wanted is not None:
            self._infer.unify(callee.ret, wanted)
        params = list(callee.params) + [None] * (len(args) - len(callee.params))
        read: list[Type] = [None] * len(args)
        later = []
        for at, arg in enumerate(args):
            if arg is not None and arg[0] == "closure":
                later.append(at)
            else:
                read[at] = self._check(arg, env, params[at])
        for at in later:
            read[at] = self._check(args[at], env, params[at])
        if callee.implementor is not None and callee.form is None and args:
            callee.form = self._form(args[0], env)
        if len(callee.picks) > 1 and callee.ret is None:
            callee = self._chosen(callee, read, env, wanted)
        self._decide(site, callee)
        return self._infer.full(callee.ret)

    def _chosen(self, callee: _Callee, read: list[Type], env: _Env, wanted: Type) -> _Callee:
        """The one of several impls that takes what was *read* and gives the *wanted*."""
        given = [self._infer.full(t) for t in read]
        wanted = self._infer.full(wanted)
        fitting = [pick for pick in callee.picks if self._fits(pick, given, wanted)]
        exact = [p for p in fitting if not self._is_general(p)]
        if exact and all(t is not None and not is_variable(t) for t in given):
            fitting = exact
        if len({p.member.owner for p in fitting}) != 1:
            return replace(callee, ret=self._shared_return(fitting or callee.picks))
        found = self._called(tuple(fitting), (), env)
        if len(found.params) == len(given) + 1:
            found.params = found.params[1:]
        for t, param in zip(given, found.params, strict=False):
            self._infer.coerce(t, param)
        if wanted is not None:
            self._infer.unify(found.ret, wanted)
        return found

    def _fits(self, pick: Pick, given: list[Type], wanted: Type) -> bool:
        """Whether *pick* takes the arguments *given* and may return the *wanted*."""
        params, ret = self._index.signature(pick.member)
        fixed = {**dict.fromkeys(self._own_params(pick)), **pick.bindings}
        if "self" in pick.member.decl.mods and len(params) == len(given) + 1:
            params = params[1:]
        return len(params) == len(given) and all(
            self._takes(self._put(param, fixed), t)
            for param, t in zip((*params, ret), (*given, wanted), strict=True)
        )

    @staticmethod
    def _own_params(pick: Pick) -> tuple[Any, ...]:
        """The type parameters of the function of *pick* and of its impl."""
        around = pick.member.owner
        return (*pick.member.params, *(around.params if around is not None else ()))

    def _shared_return(self, picks: Sequence[Pick]) -> Type:
        """What every one of *picks* returns, None where they differ: each
        ``Line::from(..)`` gives a ``Line``."""
        found = set()
        for pick in picks:
            fixed = {**dict.fromkeys(self._own_params(pick)), **pick.bindings}
            found.add(self._put(self._index.signature(pick.member)[1], fixed))
        return found.pop() if len(found) == 1 else None

    def _is_general(self, pick: Pick) -> bool:
        """Whether *pick* is of an impl for any type."""
        owner = pick.member.owner
        target = self._index.target(owner) if owner is not None and owner.kind == "impl" else None
        return owner is not None and (owner.kind == "trait" or bool(target and target[0] == "v"))

    def _takes(self, param: Type, t: Type) -> bool:
        """Whether a *t* may go where a *param* is, type parameters fitting anything."""
        if param is None or t is None or param[0] in ("v", "p") or is_variable(t):
            return True
        return self._traits.match(param, t, "", {})

    # -- Forms -------------------------------------------------------------

    def _form(self, expr: Any, env: _Env) -> str | None:
        """Whether *expr*, read already, is a reference or a pointer, which its type leaves
        out: a key of :data:`_NEXT_FORMS`. None where it is not known."""
        if expr is None:
            return None
        match expr[0]:
            case "unary":
                if expr[1] == "*":
                    return None if self._form(expr[2], env) in (None, VALUE) else VALUE
                return expr[1] if expr[1] in ("&", "&mut") else VALUE
            case "name":
                return env.form(expr[1])
            case "call" | "member":
                member = self._ran.get(id(expr[1] if expr[0] == "call" else expr))
                return self._given(member) if member is not None else None
            case "steps":
                return self._form(expr[1][-1], env)
            case "last":
                return self._last[1]
            case "struct" | "path" | "array" | "tuple" | "range" | "number":
                return VALUE
        return None

    def _written_form(self, segment: Any) -> str:
        """That of the type a segment of a path names."""
        name, given = segment
        if name == "<>":
            return given[2] or VALUE
        around = self._member.owner
        return _form_of(around.mods) if name == "Self" and around is not None else VALUE

    def _given(self, member: MemberInfo) -> str | None:
        """Whether *member* gives a reference. What a type parameter stands for may be one."""
        form = _form_of(member.decl.mods)
        ret = self._index.written_return(member) if member.decl.kind != "variant" else UNIT
        open_ = ret is None or (ret[0] in ("v", "p") and ret[-1] != "Self")
        return None if open_ and form == VALUE else form

    # -- Answers -----------------------------------------------------------

    def _decide(self, site: int | None, callee: _Callee) -> None:
        if site is None:
            return
        if callee.implementor is not None and callee.picks:
            self._open.append((site, callee))
        else:
            self._answer(site, callee)

    def _implementors(self, callee: _Callee) -> _Callee:
        """*callee* with the impl of the type its trait is meant of."""
        on = self._infer.known(callee.implementor)
        pick = callee.picks[0]
        found = self._traits.of_trait(on, self._infer.full(pick.trait), pick.member.name)
        return replace(callee, picks=_of_form(found, callee.form) or callee.picks)

    def _answer(self, site: int, callee: _Callee) -> None:
        if not callee.picks:
            info = self._index.info(callee.ret)
            if info is None or info.library:
                self._answers[site] = OUTSIDE
            else:
                self._answers[site] = self._runs((info.symbol_id,))
            return
        members = [p.member for p in callee.picks]
        if all(m.library for m in members):
            self._answers[site] = OUTSIDE
            return
        for member in members:
            if member.decl.body is None and (member.owner is None or member.owner.kind == "module"):
                # ``extern "C"``: its call goes on to the one definition of the name.
                self._index.log.ask(PAIRED)
        symbols = tuple(dict.fromkeys(m.decl.symbol_id for m in members))
        named = tuple(s for s in symbols if s is not None)
        impls = {m.owner.key if m.owner is not None else None for m in members}
        if len(impls) > 1 and len(symbols) > 1 and not self._same_impl(members):
            self._answers[site] = Answer(unknown="overload", candidates=named, closed=True)
        else:
            self._answers[site] = self._runs(named)

    def _runs(self, symbols: tuple[str | None, ...]) -> Answer:
        """The answer of a call that runs *symbols*, or their like in another build."""
        named = tuple(s for s in symbols if s is not None)
        if not named:
            return _NO_SYMBOL
        return Answer(
            self._modules.in_every_build(named, self._modules.scope_of(self._member.place))
        )

    def _same_impl(self, members: list[MemberInfo]) -> bool:
        """Whether *members* are of one impl, written once per build setting."""
        written = {
            (self._index.target(m.owner), self._traits.trait_of(m.owner), _form_of(m.owner.mods))
            for m in members
            if m.owner is not None and m.owner.kind == "impl"
        }
        return len(written) == 1 and all(m.owner and m.owner.kind == "impl" for m in members)

    # -- Closures, structs, members, macros --------------------------------

    def _read_closure(self, expr: Any, env: _Env, wanted: Type) -> Type:
        _, params, written, body = expr
        asked = self._infer.function(wanted)
        given = list(asked[1] or ()) if asked is not None else []
        given += [None] * (len(params) - len(given))
        inside = env.inner()
        types: list[Type] = []
        for (pattern, ref), hint in zip(params, given, strict=False):
            t = self._infer.filled(self._index.resolve(ref, env.at)) if ref else hint
            t = t if t is not None else self._infer.fresh()
            self._infer.coerce(hint, t)
            types.append(t)
            self._bind(pattern, self._infer.known(t), inside)
        ret = self._index.resolve(written, env.at) if written else None
        ret = ret or (asked[2] if asked is not None else None) or self._infer.fresh()
        self._returns.append(ret)
        self._check(body, inside, ret)
        self._returns.pop()
        return ("f", tuple(types), ret, False, None)

    def _read_struct(self, expr: Any, env: _Env, wanted: Type) -> Type:
        _, path, fields, rest = expr
        whole, types = self._shape(path, env) or (None, {})
        if wanted is not None and whole is not None:
            self._infer.unify(whole, wanted)
        for name, value in fields:
            self._check(value, env, types.get(name))
        self._check(rest, env, whole)
        return whole

    def _read_member(self, expr: Any, env: _Env, _wanted: Type) -> Type:
        """A field. A call of a method is read with its call."""
        _, value, name, _, _ = expr
        for t in self._traits.steps(self._infer.known(self._read(value, env))):
            if t is None:
                break
            if t[0] == "t" and name.isdigit():
                return t[1][int(name)] if int(name) < len(t[1]) else None
            info = self._index.info(t)
            held = self._index.own(info, name) if info is not None else ()
            if info is not None and held and held[0].decl.kind == "field":
                self._ran[id(expr)] = held[0]
                fixed = self._index.bindings(info, t)
                return self._put(self._index.written_return(held[0]), fixed)
        return None

    def _read_macro(self, expr: Any, env: _Env, wanted: Type) -> Type:
        _, path, site, args = expr
        names = tuple(name for name, _ in path)
        found = self._modules.macro(names, self._modules.scope_of(env.at)) if names else None
        member = self._index.member(found[1]) if found and found[0] == "macro" else None
        if member is not None:
            self._answers[site] = self._runs((member.decl.symbol_id,))
            self._each(args, env)
            return None
        name = names[-1] if names else ""
        known = found is not None or name in _STANDARD_MACROS
        self._answers[site] = OUTSIDE if known else Answer(unknown="no_name")
        return self._library_macro(name, args, env, wanted)

    def _library_macro(self, name: str, args: Any, env: _Env, wanted: Type) -> Type:
        """What the macro *name* of the standard library gives."""
        if name == "vec":
            elem = self._infer.fresh()
            whole = self._std("Vec", elem)
            if wanted is not None:
                self._infer.unify(whole, wanted)
            for arg in args:
                self._check(arg, env, elem)
            return whole
        if name in ("matches", "dbg") and args:
            t = self._read(args[0], env.inner())
            return BOOL if name == "matches" else t
        self._each(args, env)
        if name in _LEAVES:
            return NULL
        if name in _TEXT:
            return STR
        if name in _MACROS:
            kind, given = _MACROS[name]
            return self._std(kind, *given)
        return None


def _operand(expr: Any, t: Type) -> Type:
    """What an operator is given by *expr*, which is read as a *t*."""
    return NUMBER if t is None and expr is not None and expr[0] == "number" else t


def _is_primitive(t: Type) -> bool:
    return t is not None and t[0] == "x" and t[1] in PRIMITIVES


def _form_of(mods: Iterable[str]) -> str:
    """The form of a type written with *mods*."""
    return next((m for m in ("&mut", "&", POINTER) if m in mods), VALUE)


def _plain_conversion(source: Type, target: Type) -> bool:
    """Two distinct nominal types, neither with unresolved or generic arguments."""
    return source != target and all(
        t is not None and t[0] == "c" and not t[2] for t in (source, target)
    )


def _owner_form(pick: Pick) -> str:
    """The form of the type the impl of *pick* is written for."""
    return _form_of(pick.member.owner.mods if pick.member.owner is not None else ())


def _of_form(picks: tuple[Pick, ...], form: str | None) -> tuple[Pick, ...]:
    """Those of *picks* a call on a value of this *form* finds first, where a type and a
    reference to it each have an impl. Where the *form* is not known, all but those for a
    pointer, which nothing turns into by itself."""
    if form is None:
        return tuple(p for p in picks if _owner_form(p) != POINTER)
    held = {_owner_form(p) for p in picks}
    first = next((f for f in _NEXT_FORMS[form] if f in held), None)
    return tuple(p for p in picks if _owner_form(p) == first)
