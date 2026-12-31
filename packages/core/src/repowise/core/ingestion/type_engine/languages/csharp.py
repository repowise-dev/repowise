"""C#: its scoping order, its conversions and what its standard types are for."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from functools import cache
from typing import TYPE_CHECKING, Any

from ...resolvers.dotnet.global_usings import is_implicit_using
from ...resolvers.dotnet.type_catalog import type_catalog, with_enclosing
from ...resolvers.dotnet.type_scope import AliasName, FileScope, Found, FoundInRepo, NamespaceName
from ..facts import Expr, TRef
from ..frontend import LIBRARY, UNDECIDED, Place
from ..index import Ancestors, Index, MemberInfo, TypeInfo
from ..neighbours import NEIGHBOUR
from ..types import NULL, Type, bounded, substitute
from ..values import Held, Namespace, TypeName, Value
from ..walk import Env, Walker

if TYPE_CHECKING:
    from ..evaluate import Evaluator
    from ..relate import Relations

_STUBS = f"{LIBRARY}|"


def _system(name: str) -> tuple[Any, ...]:
    return ("c", f"{_STUBS}System.{name}", ())


_ROOT, _VOID, _BOOL, _INT, _CHAR, _STRING, _VALUE = map(
    _system, ("Object", "Void", "Boolean", "Int32", "Char", "String", "ValueType")
)
_NULLABLE = f"{_STUBS}System.Nullable`1"
_EXPRESSION = f"{_STUBS}System.Linq.Expressions.Expression`1"
_GENERIC = f"{_STUBS}System.Collections.Generic."
_SEQUENCES = (f"{_GENERIC}IEnumerable`1", f"{_GENERIC}IAsyncEnumerable`1")
#: The interfaces a collection expression can be.
_LIST_INTERFACES = frozenset(
    f"{_GENERIC}{name}`1"
    for name in ("IEnumerable", "IReadOnlyCollection", "IReadOnlyList", "ICollection", "IList")
)
_QUERYABLE = f"{_STUBS}System.Linq.IQueryable`1"
_SPANS = (f"{_STUBS}System.Span`1", f"{_STUBS}System.ReadOnlySpan`1")
_TASKS = f"{_STUBS}System.Threading.Tasks."
_PLAIN_TASKS = (f"{_TASKS}Task", f"{_TASKS}ValueTask")
_TASK, _VALUE_TASK = f"{_TASKS}Task`1", f"{_TASKS}ValueTask`1"

#: The number types an implicit conversion reaches from each, nearest first.
_WIDER = {
    "SByte": "Int16 Int32 Int64 Single Double Decimal",
    "Byte": "Int16 UInt16 Int32 UInt32 Int64 UInt64 Single Double Decimal",
    "Int16": "Int32 Int64 Single Double Decimal",
    "UInt16": "Int32 UInt32 Int64 UInt64 Single Double Decimal",
    "Char": "UInt16 Int32 UInt32 Int64 UInt64 Single Double Decimal",
    "Int32": "Int64 Single Double Decimal",
    "UInt32": "Int64 UInt64 Single Double Decimal",
    "Int64": "Single Double Decimal",
    "UInt64": "Single Double Decimal",
    "Single": "Double",
    "Double": "",
    "Decimal": "",
}
_WIDENINGS: dict[Type, tuple[Type, ...]] = {
    _system(name): tuple(map(_system, wider.split())) for name, wider in _WIDER.items()
}
#: The first number each type holds, and the first it is too small for.
_INTEGER_RANGES: dict[Type, tuple[int, int]] = {
    _system(name): (-(1 << bits - 1), 1 << bits - 1) if signed else (0, 1 << bits)
    for name, bits, signed in (
        ("SByte", 8, True),
        ("Byte", 8, False),
        ("Int16", 16, True),
        ("UInt16", 16, False),
        ("UInt32", 32, False),
        ("UInt64", 64, False),
    )
}
_COMPARISONS = frozenset({"==", "!=", "<", ">", "<=", ">=", "&&", "||"})
_ANY_FUNCTION = frozenset({"System.Delegate", "System.MulticastDelegate"})
#: What every value has, with how many arguments it takes.
_UNIVERSAL = {"ToString": 0, "Equals": 1, "GetHashCode": 0, "GetType": 0}
#: What a nullable value has itself; every other member is its value's.
_OF_NULLABLE = frozenset({"Value", "HasValue", "GetValueOrDefault"})
#: Expressions C# lets stand as a statement, so a lambda without a value may be one.
_STATEMENTS = frozenset({"call", "new", "assign", "await", "exit", "seq", "member", "choice"})
#: Where a stub looks a name up besides its own namespaces.
_STUB_USINGS = ("System", "System.Collections.Generic", "System.Linq")


class CSharp:
    root: Type = _ROOT
    void: Type = _VOID
    truth: Type = _BOOL
    indexer = "this[]"
    adder = "Add"

    def __init__(
        self,
        scope_of: Callable[[str], FileScope],
        home_of: Callable[[str], str],
        homes_seen_from: Callable[[str], Iterable[str]],
    ) -> None:
        self._scope_of = scope_of
        #: One answer per file, asked for most names.
        self._home_of = cache(home_of)
        self._homes_seen_from = homes_seen_from
        self._heads: dict[tuple[str, int, str], Any] = {}
        self._namespaces: dict[tuple[str, int], frozenset[str]] = {}
        self._stub_spaces: frozenset[str] | None = None
        self._neighbour_spaces: frozenset[str] | None = None

    def reader(self, index: Index, member: MemberInfo) -> Walker:
        return Walker(index, member)

    # -- Names -------------------------------------------------------------

    def called(self, names: set[str]) -> Iterable[str]:
        return names

    def spelled(self, info: TypeInfo) -> str:
        return info.name

    def type_of(self, ref: TRef, at: Place, index: Index) -> Type:
        return None

    def aliased(self, ref: tuple[Any, ...], at: Place, index: Index) -> Value:
        if ref[0] == "n":
            return self._meaning(ref, at, index)
        t = index.resolve(ref, at)
        return TypeName(t) if t is not None else None

    def type_named(self, ref: tuple[Any, ...], at: Place, index: Index) -> Type:
        name = ref[1]
        targs = self._arguments(ref, at, index)
        meaning = self._meant(ref, targs, at, index)
        if isinstance(meaning, TypeName):
            return meaning.type
        if meaning is not None or any(not t.library for t in index.declared(name, len(targs))):
            return None
        # Nobody in the repo declares it: a type of some package, by its written name.
        return ("x", name, targs)

    def _meaning(self, ref: tuple[Any, ...], at: Place, index: Index) -> Value:
        return self._meant(ref, self._arguments(ref, at, index), at, index)

    @staticmethod
    def _arguments(ref: tuple[Any, ...], at: Place, index: Index) -> tuple[Type, ...]:
        return tuple([index.resolve(arg, at) for arg in ref[2]]) if ref[2] else ()

    def _meant(
        self, ref: tuple[Any, ...], targs: tuple[Type, ...], at: Place, index: Index
    ) -> Value:
        """What *ref* means with the type arguments *targs*."""
        _, name, _, qualifier = ref
        if qualifier is None:
            return self.lookup(name, targs, at, index)
        around = self._meaning(qualifier, at, index) if qualifier[0] == "n" else None
        if isinstance(around, Namespace):
            return self.within(around.path, name, targs, at, index)
        if isinstance(around, TypeName):
            nested = index.nested(around.type, name, len(targs))
            if nested is not None:
                info, outer = nested
                return TypeName(("c", info.key, outer + targs))
        return None

    def lookup(self, name: str, targs: tuple[Type, ...], at: Place, index: Index) -> Value:
        if not targs and name in at.params:
            return TypeName(at.params[name])
        # A keyword type (``int``) is lowered to its full name.
        if name.startswith("System.") and _STUBS + name in index.types:
            return TypeName(("c", _STUBS + name, targs))
        found = self._around(name, targs, at, index)
        if found is not None:
            return TypeName(found)
        index.log.ask(("type", name))
        arity = _arity(targs)
        if at.path == LIBRARY:
            return self._in_stubs(name + arity, targs, at, index)
        key = (at.path, at.line, name + arity)
        if key not in self._heads:
            self._heads[key] = self._scope_of(at.path).head(name + arity, at.line)
        index.log.ask(("scope", at.path))
        placed = self._placed(self._heads[key], targs, at, index)
        if placed is None and self._heads[key] is None:
            # The imports keep no alias of a type inside a generic one, the facts do.
            alias: Value = index.alias(at.path, name) if not targs else None
            return (
                alias
                or self._only_one(index.declared(name, len(targs)), targs, at, index)
                or self._neighbour(name, targs, self._spaces_at(at), at, index)
                or self._neighbour_space(name, index)
            )
        return placed

    def _only_one(
        self, same: Sequence[TypeInfo], targs: tuple[Type, ...], at: Place, index: Index
    ) -> Value:
        """The type a name nothing imports still means where a single one has it: a
        build file nobody could follow may import its namespace. Beside an unread
        import, which may have the name itself, only a library type in scope."""
        if len(same) != 1 or same[0].outer is not None:
            return None
        scope = self._scope_of(at.path)
        if NEIGHBOUR in same[0].mods:
            return None
        if scope.imports_unread(at.line) and not (
            same[0].library and self._is_library_space(same[0].space, at)
        ):
            return None
        if not same[0].library and index.library_has(same[0].name):
            return None
        home = self._home_of(at.path)
        seen = same[0].library or same[0].home == home
        if seen or same[0].home in self._projects_of(home, index):
            return TypeName(("c", same[0].key, targs))
        return None

    def within(
        self, space: str, name: str, targs: tuple[Type, ...], at: Place, index: Index
    ) -> Value:
        key = f"{_STUBS}{space}.{name}{_arity(targs)}"
        if at.path == LIBRARY:
            if key in index.types:
                return TypeName(("c", key, targs))
            full = f"{space}.{name}"
            return Namespace(full) if self._is_stub_space(full, index) else None
        index.log.ask(("type", name))
        index.log.ask(("ns", f"{space}.{name}"))
        scope = self._scope_of(at.path)
        placed = self._placed(scope.within(space, name + _arity(targs)), targs, at, index)
        if placed is not None and not (
            isinstance(placed, TypeName) and index.info(placed.type) is None
        ):
            return placed
        # A namespace of another language looks like a package's.
        return (
            self._neighbour(name, targs, frozenset((space,)), at, index)
            or self._neighbour_space(f"{space}.{name}", index)
            or placed
        )

    def _around(self, name: str, targs: tuple[Type, ...], at: Place, index: Index) -> Type:
        """The type *name* that is one of those around *at*, or is nested in one."""
        owner = at.owner
        while owner is not None:
            if owner.name == name and len(owner.params) == len(targs):
                return ("c", owner.key, self._outer_args(owner, at) + targs)
            nested = index.nested(index.instance(owner), name, len(targs))
            if nested is not None:
                info, outer = nested
                return ("c", info.key, outer + targs)
            owner = owner.outer
        return None

    @staticmethod
    def _outer_args(info: TypeInfo, at: Place) -> tuple[Type, ...]:
        """The arguments of the types around *info*: their own parameters, seen from inside."""
        outer = info.all_params[: len(info.all_params) - len(info.params)]
        return tuple(p if p is not None and at.params.get(p[2]) == p else None for p in outer)

    def _in_stubs(self, name: str, targs: tuple[Type, ...], at: Place, index: Index) -> Value:
        around = [at.space[: len(at.space) - cut] for cut in _tails(at.space)]
        for inside in (*around, *_STUB_USINGS):
            key = f"{_STUBS}{inside}.{name}"
            if key in index.types:
                return TypeName(("c", key, targs))
            if self._is_stub_space(f"{inside}.{name}", index):
                return Namespace(f"{inside}.{name}")
        return Namespace(name) if self._is_stub_space(name, index) else None

    def _is_stub_space(self, name: str, index: Index) -> bool:
        if self._stub_spaces is None:
            self._stub_spaces = with_enclosing(t.space for t in index.types.values() if t.library)
        return name in self._stub_spaces

    def _placed(self, found: Any, targs: tuple[Type, ...], at: Place, index: Index) -> Value:
        """What :class:`FileScope` found, as one of the index's types."""
        if isinstance(found, AliasName):
            meant: Value = index.alias(at.path, found.name)
            return meant or self._placed(found.found, targs, at, index)
        if isinstance(found, NamespaceName):
            return Namespace(found.name)
        if isinstance(found, Found):
            name = found.type.fqn
            known = _STUBS + name in index.types
            return TypeName(("c", _STUBS + name, targs) if known else ("x", name, targs))
        if isinstance(found, FoundInRepo):
            space, owner, name = found.type
            name = name.partition("`")[0]
            same = index.declared(name, len(targs))
            if space is None:
                held = self._neighbour(name, targs, self._spaces_at(at), at, index)
                return held or TypeName(("x", name, targs))
            else:
                info = self._chosen(
                    [
                        t
                        for t in same
                        if t.space == space
                        and (t.outer.name if t.outer is not None else None) == owner
                    ],
                    at,
                    index,
                )
            if info is not None:
                if owner is None and self._gives_way(info, at, index):
                    return Namespace(f"{space}.{name}" if space else name)
                return TypeName(("c", info.key, self._outer_args(info, at) + targs))
        return None

    def _gives_way(self, info: TypeInfo, at: Place, index: Index) -> bool:
        """Whether a namespace has the full name of the type *info* and the project at
        *at* does not see the type. One project never sees both, so the namespace is meant.
        A file of no project may see either, and keeps the type."""
        full = f"{info.space}.{info.name}" if info.space else info.name
        index.log.ask(("ns", full))
        if not self._scope_of(at.path).is_repo_namespace(full):
            return False
        home = self._home_of(at.path)
        if not home:
            return False
        return info.home != home and info.home not in self._projects_of(home, index)

    def _projects_of(self, home: str, index: Index) -> Iterable[str]:
        """The projects the one at *home* references."""
        index.log.ask(("project", home))
        return self._homes_seen_from(home)

    def _neighbour_space(self, name: str, index: Index) -> Value:
        if self._neighbour_spaces is None:
            held = (t.space for t in index.types.values() if NEIGHBOUR in t.mods and t.space)
            self._neighbour_spaces = with_enclosing(held)
        return Namespace(name) if name in self._neighbour_spaces else None

    def _neighbour(
        self, name: str, targs: tuple[Type, ...], spaces: frozenset[str], at: Place, index: Index
    ) -> Value:
        """The type *name* another language declares in one of *spaces*. Its symbols do
        not always say how many type parameters it has."""
        same = index.declared(name, len(targs)) or index.declared(name, 0)
        home = self._home_of(at.path)
        # No project file says which F# project a file is of.
        seen = {home, "", *self._projects_of(home, index)}
        held = [t for t in same if NEIGHBOUR in t.mods and _is_imported(t, spaces)]
        info = self._chosen([t for t in held if not home or t.home in seen], at, index)
        return TypeName(("c", info.key, targs)) if info is not None else None

    def _chosen(self, types: list[TypeInfo], at: Place, index: Index) -> TypeInfo | None:
        """The one of several projects' types of one name that the file at *at* sees."""
        if len(types) < 2:
            return types[0] if types else None
        home = self._home_of(at.path)
        own = [t for t in types if t.home == home]
        seen = own or [t for t in types if t.home in self._projects_of(home, index)]
        return seen[0] if len(seen) == 1 else None

    def member_imports(self, at: Place, index: Index) -> tuple[Type, ...]:
        if at.path == LIBRARY:
            return ()
        index.log.ask(("scope", at.path))
        found = []
        for full in self._scope_of(at.path).statics_at(at.line):
            space, _, name = full.rpartition(".")
            meaning = self.within(space, name, (), at, index)
            if meaning is None:
                # Written inside a namespace, it may name a type an outer ``using`` imports.
                meaning = self.lookup(name, (), Place(at.path, at.line), index)
            if isinstance(meaning, TypeName):
                found.append(meaning.type)
        return tuple(found)

    def visible(self, extension: MemberInfo, at: Place, index: Index) -> bool:
        owner = extension.owner
        if owner is None or at.path == LIBRARY:
            return True
        index.log.ask(("scope", at.path))
        if extension.library:
            return self._is_library_space(owner.space, at)
        full = f"{owner.space}.{owner.name}" if owner.space else owner.name
        return not self._spaces_at(at).isdisjoint((owner.space, full))

    def _is_library_space(self, space: str, at: Place) -> bool:
        """Whether the library's namespace *space* is in scope at *at*. The project may
        import the ones every SDK does in a build file nobody could follow; a file that
        has to name ``System`` itself says that it does not."""
        spaces = self._spaces_at(at)
        return space in spaces or (is_implicit_using(space) and "System" not in spaces)

    def _spaces_at(self, at: Place) -> frozenset[str]:
        """The namespaces, and the types of a ``using static``, in scope at *at*."""
        key = (at.path, at.line)
        if key not in self._namespaces:
            scope = self._scope_of(at.path)
            self._namespaces[key] = scope.namespaces_at(at.line) | set(scope.statics_at(at.line))
        return self._namespaces[key]

    # -- What a type declares ----------------------------------------------

    def type_parameters(self, info: TypeInfo, index: Index) -> tuple[Type, ...]:
        return info.all_params

    def parameter_type(self, member: MemberInfo, position: int, index: Index) -> Type:
        return None

    def ancestors(self, t: Type, index: Index) -> Ancestors | None:
        return None

    def constructors(self, info: TypeInfo, index: Index) -> Sequence[MemberInfo]:
        return index.own(info, ".ctor")

    def conversions(self, info: TypeInfo, index: Index) -> Sequence[MemberInfo]:
        return index.own(info, "implicit")

    def undeclared(self, t: Type, name: str, index: Index) -> Value:
        if t is None or t[0] != "t":
            called = name == "Invoke" and index.function_type(t) is not None
            return Held(t, None) if called else None
        _, elems, names = t
        number = name.removeprefix("Item")
        found: Type = None
        if names and name in names:
            found = elems[names.index(name)]
        elif number.isdigit() and 0 < int(number) <= len(elems):
            found = elems[int(number) - 1]
        return found

    def taken_apart(self, t: Type, count: int, index: Index) -> tuple[Type, ...] | None:
        for hit in index.members(t, "Deconstruct").hits:
            params = index.signature(hit.member).params
            if len(params) == count:
                return tuple(substitute(p, hit.bindings) for p in params)
        info = index.info(t)
        if info is None or t is None or info.kind != "record":
            return None
        for made in index.own(info, ".ctor"):
            params = index.signature(made).params
            if "primary" in made.decl.mods and len(params) == count:
                fixed = index.bindings(info, t)
                return tuple(substitute(p, fixed) for p in params)
        return None

    def captured(self, member: MemberInfo, index: Index) -> Mapping[str, Type]:
        """The parameters of the type's own header, which every member may read."""
        owner = member.owner
        if owner is None:
            return {}
        return {
            param.name: t
            for made in index.own(owner, ".ctor")
            if "primary" in made.decl.mods and made is not member
            for param, t in zip(made.decl.params, index.signature(made).params, strict=True)
            if not index.own(owner, param.name)
        }

    def distinct(self, members: Sequence[MemberInfo]) -> Sequence[MemberInfo]:
        if not all("partial" in m.decl.mods for m in members):
            return members
        return [m for m in members if m.decl.body is not None] or members[:1]

    # -- What its types are for --------------------------------------------

    def optional(self, t: Type, index: Index) -> Type:
        return ("c", _NULLABLE, (t,)) if self._is_value(t, index) else t

    def _is_value(self, t: Type, index: Index) -> bool:
        if t is not None and t[0] == "v":
            return _VALUE in index.bounds(t)
        return self.is_value_type(t, index)

    def is_value_type(self, t: Type, index: Index) -> bool:
        info = index.info(t)
        if info is None:
            return t is not None and t[0] == "t"
        return info.kind in ("struct", "enum") or "struct" in info.mods

    def array_bases(self, elem: Type) -> tuple[Type, ...]:
        return (
            ("c", f"{_GENERIC}IList`1", (elem,)),
            ("c", f"{_GENERIC}IReadOnlyList`1", (elem,)),
            _system("Array"),
        )

    def callable_member(self, info: TypeInfo, index: Index) -> MemberInfo | None:
        return index.own(info, "Invoke")[0] if info.kind == "delegate" else None

    def unwrapped(self, t: Type) -> Type:
        if t is not None and t[0] == "c" and t[1] == _EXPRESSION:
            inside: Type = t[2][0]
            return inside
        return t

    def awaited(self, t: Type) -> Type:
        if t is None or t[0] != "c":
            return None
        if t[1] in (_TASK, _VALUE_TASK):
            inside: Type = t[2][0]
            return inside
        return _VOID if t[1] in _PLAIN_TASKS else None

    def element(self, t: Type, index: Index) -> Type:
        if t is None:
            return None
        if t[0] == "a":
            inside: Type = t[1]
            return inside
        if t == _STRING:
            return _CHAR
        for sequence in _SEQUENCES:
            seen = index.as_ancestor(t, sequence)
            if seen is not None and seen[0] is not None:
                elem: Type = seen[0][2][0]
                return elem
        for hit in index.members(t, "GetEnumerator").hits:
            for current in index.members(index.value_of(hit), "Current").hits:
                return index.value_of(current)
        return None

    def receiver(self, t: Type, name: str) -> Type:
        if t is not None and t[0] == "c" and t[1] == _NULLABLE and name not in _OF_NULLABLE:
            inside: Type = t[2][0]
            return inside
        return t

    def may_have(
        self, t: Type, name: str, arguments: int | None, index: Index, *, static: bool = False
    ) -> bool:
        pending, seen = [t], {t}
        while pending:
            at = pending.pop()
            if at is None:
                return True
            info = index.info(at)
            above: Iterable[Type] = ()
            if at[0] == "v":
                above = index.bounds(at)
            elif info is not None and not info.library:
                above = self._giving(info, index)
            elif at[0] in ("a", "c", "x"):
                full = "System.Array" if at[0] == "a" else at[1].removeprefix(_STUBS)
                if type_catalog().may_have(full, name, arguments, static=static) is not False:
                    return True
            pending += [base for base in above if base not in seen]
            seen.update(above)
        return False

    @staticmethod
    def _giving(info: TypeInfo, index: Index) -> tuple[Type, ...]:
        """The bases whose members a value of *info* has. An interface gives a class
        none, and only the first base written can be a class."""
        bases = index.bases(info)
        if info.kind == "interface":
            return bases
        if len(info.fragments) == 1:
            bases = bases[:1]
        read = ((base, index.info(base)) for base in bases)
        return tuple(base for base, held in read if held is None or held.kind != "interface")

    def may_be_function(self, t: Type) -> bool:
        if t is None:
            return True
        name = t[1].removeprefix(_STUBS) if t[0] in ("c", "x") else ""
        outside = t[0] == "x" and type_catalog().may_have(name, "Invoke", None) is not False
        return outside or name in _ANY_FUNCTION

    def is_universal(self, name: str, arguments: int | None = None) -> bool:
        return name in _UNIVERSAL and arguments in (None, _UNIVERSAL[name])

    # -- Conversions -------------------------------------------------------

    def converts(self, a: Type, p: Type, relations: Relations) -> int | None:
        if a is None or p is None:
            return UNDECIDED
        index = relations.index
        if _is_nullable(p):
            return self._to_nullable(a, p[2][0], relations)
        if _is_nullable(a):
            return self._from_nullable(a[2][0], p, relations)
        if a == NULL:
            return None if self._is_value(p, index) else UNDECIDED
        return self._built_in(a, p, index)

    def _built_in(self, a: tuple[Any, ...], p: tuple[Any, ...], index: Index) -> int | None:
        if p == _VALUE:
            if self._is_value(a, index):
                return 1
            return UNDECIDED if a[0] in ("v", "x") else None
        if a in _WIDENINGS and p in _WIDENINGS:
            wider = _WIDENINGS[a]
            return 1 + wider.index(p) if p in wider else None
        if p[0] == "c" and p[1] in _SPANS and (a[0] == "a" or a == _STRING):
            return 3
        return UNDECIDED

    def _to_nullable(self, a: tuple[Any, ...], inside: Type, relations: Relations) -> int | None:
        if a == NULL:
            return 1
        if _is_nullable(a):
            return relations.converts(a[2][0], inside)
        score = relations.converts(a, inside)
        return None if score is None else score + 1

    def _from_nullable(self, inside: Type, p: tuple[Any, ...], relations: Relations) -> int | None:
        info = relations.index.info(p)
        if p == _ROOT or p[0] != "c" or info is None:
            return UNDECIDED
        return relations.converts(inside, p) if info.kind == "interface" else None

    def fits_constant(self, value: int, p: Type, index: Index) -> int | None:
        if p is not None and _is_nullable(p):
            p = p[2][0]
        low, high = _INTEGER_RANGES.get(p, (0, 0))
        info = index.info(p)
        zero = value == 0 and info is not None and info.kind == "enum"
        return 1 if low <= value < high or zero else None

    # -- Expressions -------------------------------------------------------

    def fits_lambda(self, expr: tuple[Any, ...], wanted: Type) -> bool:
        _, _, body, block, waits, ends = expr
        if wanted is None:
            return True
        void = wanted == _VOID
        if not block:
            return not void or (body is not None and body[0] in _STATEMENTS)
        if not waits:
            return ends == "never" or (ends == "value") != void
        if wanted[0] == "c" and not void:
            gives = wanted[1] in (_TASK, _VALUE_TASK)
            if not gives and wanted[1] not in _PLAIN_TASKS:
                return False
            return ends == "never" or gives == (ends == "value")
        return ends != "value" or not void

    def fits_list(self, t: Type, index: Index) -> bool:
        info = index.info(t)
        if info is not None and t is not None and info.kind == "interface":
            return t[1] in _LIST_INTERFACES
        return self.element(t, index) is not None

    def lambda_result(
        self, expr: tuple[Any, ...], result: Type, has_value: bool, wanted: Type
    ) -> Type:
        if not expr[4]:
            return result
        plain = wanted is not None and wanted[0] == "c" and wanted[1] in _PLAIN_TASKS
        if plain or not has_value:
            return wanted if plain else ("c", _PLAIN_TASKS[0], ())
        if result is None:
            return None
        asked = wanted[1] if wanted is not None and wanted[0] == "c" else None
        return bounded(("c", asked if asked == _VALUE_TASK else _TASK, (result,)))

    def binary(self, op: str, left: Type, right: Type, evaluator: Evaluator) -> Type:
        if op in _COMPARISONS:
            return _BOOL
        a, b = self.receiver(left, ""), self.receiver(right, "")
        if op == "+" and _STRING in (a, b):
            return _STRING
        declared = self._operator(op, a, b, evaluator)
        if declared is not None:
            return declared
        if a in _WIDENINGS and b in _WIDENINGS:
            wider = a if b == a or a in _WIDENINGS[b] else b
            # Nothing is computed in a type narrower than ``int``.
            return _INT if _INT in _WIDENINGS[wider] else wider
        return a if a == b else None

    @staticmethod
    def _operator(op: str, a: Type, b: Type, evaluator: Evaluator) -> Type:
        """What the operator *op* one of the operands declares gives."""
        index, relations = evaluator.index, evaluator.relations
        given: set[Type] = set()
        for t in (a, b):
            if t is None or t[0] != "c":
                continue
            for hit in index.members(t, f"op{op}").hits:
                params = index.signature(hit.member).params
                if len(params) == 2 and all(
                    relations.converts(x, p) is not None
                    for x, p in zip((a, b), params, strict=True)
                ):
                    given.add(index.value_of(hit))
        return given.pop() if len(given) == 1 else None

    def read(self, expr: Expr, env: Env, walker: Walker) -> Value:
        if expr is None or expr[0] != "query":
            return None
        inner = env.inner()
        kind, elem = _SEQUENCES[0], None
        for keyword, name, written, exprs in expr[1]:
            first = walker.value(exprs[0], inner) if exprs else None
            walker.read_all(exprs[1:], inner)
            if keyword == "from":
                if elem is None and walker.index.as_ancestor(first, _QUERYABLE) is not None:
                    kind = _QUERYABLE
                declared = walker.index.resolve(written, env.at)
                inner.names[name] = (
                    declared if written is not None else self.element(first, walker.index)
                )
            elif keyword == "let":
                inner.names[name] = first
            elif keyword == "join":
                inner.names[name] = self.element(first, walker.index)
            elif keyword == "into":
                inner.names[name] = elem
            elif keyword == "select":
                elem = first
            elif keyword == "group":
                elem = None
        return bounded(("c", kind, (elem,)))


def _arity(targs: tuple[Type, ...]) -> str:
    return f"`{len(targs)}" if targs else ""


def _is_imported(neighbour: TypeInfo, spaces: Iterable[str]) -> bool:
    """Whether one of *spaces*, namespaces and the types of a ``using static``, holds
    *neighbour*. Its namespace is known without the one its project puts in front."""
    around, outer = neighbour.space, neighbour.outer
    if outer is not None:
        inside = outer.key.partition("|")[2]
        return any(f".{held}".endswith(f".{inside}") for held in spaces)
    return not around or any(f".{held}".endswith(f".{around}") for held in spaces)


def _tails(path: str) -> list[int]:
    """The lengths to cut from *path* for it and each path around it."""
    cuts, at = [0], len(path)
    while (at := path.rfind(".", 0, at)) > 0:
        cuts.append(len(path) - at)
    return cuts


def _is_nullable(t: tuple[Any, ...]) -> bool:
    return bool(t[0] == "c" and t[1] == _NULLABLE)
