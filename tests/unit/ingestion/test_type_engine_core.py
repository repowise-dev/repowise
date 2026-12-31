"""The parts of the type engine every language shares, on declarations made by hand."""

from __future__ import annotations

import sys
from typing import Any
from unittest.mock import patch

import pytest

from repowise.core.ingestion.type_engine.evaluate import Evaluator
from repowise.core.ingestion.type_engine.facts import (
    FlowFacts,
    Header,
    Member,
    Param,
    TRef,
    TypeDecl,
    pack,
    unpack_header,
)
from repowise.core.ingestion.type_engine.frontend import Place
from repowise.core.ingestion.type_engine.index import Index, TypeInfo
from repowise.core.ingestion.type_engine.languages.csharp import CSharp
from repowise.core.ingestion.type_engine.languages.kotlin.frontend import Kotlin
from repowise.core.ingestion.type_engine.languages.php.frontend import Php
from repowise.core.ingestion.type_engine.languages.python.frontend import Python
from repowise.core.ingestion.type_engine.reads import ReadLog
from repowise.core.ingestion.type_engine.relate import Relations
from repowise.core.ingestion.type_engine.types import NULL, Type, agrees, is_open, parts, union
from repowise.core.ingestion.type_engine.values import (
    Group,
    Hit,
    Several,
    TypeName,
    entered,
    leaving,
    several,
)


class _ByName(CSharp):
    """A name means the one type that has it, or an outside one."""

    def __init__(self) -> None:
        super().__init__(lambda _path: None, lambda _path: "", lambda _home: ())  # type: ignore[arg-type, return-value]

    def type_named(self, ref: tuple[Any, ...], at: Place, index: Index) -> Type:
        held = index.declared(ref[1], 0)
        return ("c", held[0].key, ()) if held else ("x", ref[1], ())


def _named(name: str) -> TRef:
    return ("n", name, (), None)


def _run(owner: str, gives: str | None = None) -> Member:
    ret = _named(gives) if gives else None
    return Member("Run", "method", ret=ret, symbol_id=f"a.x::{owner}.Run")


def _index(*types: TypeDecl, members: tuple[Member, ...] = ()) -> Index:
    index = Index(_ByName(), ReadLog())
    index.add_file("a.x", Header(types, members), "")
    return index


def _type(name: str, *members: Member, bases: tuple[str, ...] = ()) -> TypeDecl:
    return TypeDecl(name, "class", bases=tuple(map(_named, bases)), members=members)


def _info(index: Index, name: str) -> TypeInfo:
    return index.named.of((name, 0))[0]


def _of(index: Index, name: str) -> Type:
    return index.instance(_info(index, name))


class _Scope:
    at = Place("a.x")


class _Reader(Evaluator):
    """Knows the variables it is given."""

    def __init__(self, index: Index, **variables: Type) -> None:
        super().__init__(index, index.exported("a.x", "main")[0])
        self.variables = variables

    def variable(self, name: str, at: Any) -> tuple[bool, Any]:
        return name in self.variables, self.variables.get(name)


_CALL = ("call", ("member", ("name", "x", (), None), "Run", (), 0), ())
_MAIN = (Member("main", "function"),)


def test_a_call_on_a_union_runs_a_member_of_each_arm_and_not_of_null() -> None:
    index = _index(
        _type("A", _run("A", "A")), _type("B", _run("B", "B")), _type("C"), members=_MAIN
    )
    a, b = _of(index, "A"), _of(index, "B")
    reader = _Reader(index, x=union([a, b, NULL]))
    assert reader.value(_CALL, _Scope()) == union([a, b])
    assert reader.answers[0].unknown is None
    assert set(reader.answers[0].symbols) == {"a.x::A.Run", "a.x::B.Run"}


def test_an_arm_whose_member_is_not_known_leaves_the_call_open() -> None:
    index = _index(_type("A", _run("A")), _type("C", bases=("Outside",)), members=_MAIN)
    reader = _Reader(index, x=union([_of(index, "A"), _of(index, "C")]))
    assert reader.value(_CALL, _Scope()) is None
    assert reader.answers[0].symbols == ()
    assert reader.answers[0].unknown == "member"
    assert reader.answers[0].candidates == ("a.x::A.Run",)


def test_a_class_and_a_function_keep_what_they_are_as_values() -> None:
    index = _index(_type("A", _run("A")), _type("B", bases=("A",)))
    b = _of(index, "B")
    assert entered(leaving(TypeName(b)), index) == TypeName(b)
    group = Group("Run", index.members(b, "Run").hits, b)
    assert entered(leaving(group), index) == group
    assert several([TypeName(b), None]) is None
    assert several([b, b]) == b
    assert isinstance(several([TypeName(b), group]), Several)


def test_a_union_converts_arm_by_arm() -> None:
    index = _index(_type("A"), _type("B", bases=("A",)), _type("C"))
    a, b, c = (_of(index, name) for name in "ABC")
    relations = Relations(index, ())
    assert relations.converts(b, union([a, c])) is not None
    assert relations.converts(union([b, a]), a) is not None
    assert relations.converts(union([b, c]), a) is None
    bound: dict[Any, Type] = {}
    parameter = ("v", "f", "T")
    relations.unify(union([parameter, NULL]), union([b, NULL]), "f", bound)
    assert bound == {parameter: b}


def test_a_member_found_before_an_unread_ancestor_is_certain() -> None:
    index = _index(
        _type("Near", _run("Near")),
        _type("Far", _run("Far")),
        _type("Before", bases=("Near", "Outside")),
        _type("After", bases=("Outside", "Far")),
    )
    assert index.ancestors(_of(index, "Near")).gap is None
    assert index.members(_of(index, "Near"), "Run").sure == 1
    before, after = (index.members(_of(index, name), "Run") for name in ("Before", "After"))
    assert (len(before.hits), before.sure) == (1, 1)
    assert (len(after.hits), after.sure) == (1, 0)


def test_a_read_reaches_the_file_that_asked_even_where_nothing_was_found() -> None:
    index = _index(
        _type("A", _run("A")), members=(Member("f", "function"), Member("f", "function"))
    )
    assert [m.id for m in index.exported("a.x", "f")] == ["a.x::f#0", "a.x::f#1"]
    index.log.enter("b.x")
    assert not index.exported("a.x", "g")
    info = index.info(_of(index, "A"))
    assert info is not None and not index.own(info, "Stop")
    assert index.alias("c.x", "Gone") is None
    index.log.leave()
    asked = [("export", "a.x", "g"), ("type", "A"), ("member", info.key, "Stop")]
    for key in (*asked, ("scope", "c.x")):
        assert index.log.reach([key]) == {"b.x"}


def test_a_public_answer_carries_its_reads_to_whoever_is_served_from_it() -> None:
    index = _index(_type("A"))

    def compute() -> int:
        index.declared("Late", 0)
        return 3

    for path in ("b.x", "c.x"):
        index.log.enter(path)
        assert index.answer(("own", 1), compute, 0) == 3
        index.log.leave()
    assert index.log.reach([("type", "Late")]) == {"b.x", "c.x"}


def test_a_parameter_that_takes_the_rest_takes_any_number() -> None:
    takes = Member("f", "function", (Param("xs", ("arr", _named("A")), "rest"),))
    index = _index(_type("A"), members=(*_MAIN, takes))
    a = _of(index, "A")
    reader = _Reader(index, x=a, f=None)
    hits = tuple(
        h
        for h in entered(("b", "a.x::f#0", None, None), index).hits  # type: ignore[union-attr]
    )
    x = ("name", "x", (), None)
    for count in (0, 1, 3):
        args = reader._arguments([(None, None, x)] * count, _Scope())
        assert reader.choose(hits, args, Group("f", hits)) is not None


class _FromValues(_ByName):
    """The first parameter of a function is worked out from its own signature."""

    def parameter_type(self, member: Any, position: int, index: Index) -> Type:
        return index.parameter(member, 0) if position == 0 else ("x", "Known", ())


def test_a_parameter_that_needs_itself_leaves_the_others_known() -> None:
    index = Index(_FromValues(), ReadLog())
    takes = Member("f", "function", (Param("a"), Param("b")), ret=_named("Out"))
    index.add_file("a.x", Header(members=(takes,)), "")
    member = index.exported("a.x", "f")[0]
    assert index.parameter(member, 0) is None
    assert index.parameter(member, 1) == ("x", "Known", ())
    assert index.written_return(member) == ("x", "Out", ())


def test_a_library_may_be_kept_in_several_files() -> None:
    index = _index()
    index.add_file("~typing", Header((_type("Any"),)), "~typing")
    assert _info(index, "Any").library


def test_equal_declarations_load_as_one_object_and_keep_their_types() -> None:
    def made(name: str, constant: object) -> Member:
        return Member("field", name, value=("lit", None, constant))

    header = Header((), (made("a", 1), made("b", 1), made("c", True)))
    first, second, third = unpack_header(pack(FlowFacts(header, ())), {}).members
    assert first.value == ("lit", None, 1)
    assert first.value is second.value
    assert third.value[2] is True


def test_a_member_is_found_by_its_id() -> None:
    twice = _type("Order", _run("Order"), _run("Order"), Member("a::b#", "field"))
    index = _index(twice, members=(Member("tool", "function"),))
    order = _info(index, "Order")
    held = [*index.own(order, "Run"), *index.own(order, "a::b#"), *index.exported("a.x", "tool")]
    assert len({m.id for m in held}) == 4
    assert [index.member(m.id) for m in held] == held
    inside = index.member_at(f"{held[0].id}/f@0", Member("f", "local"), None, Place("a.x"), "")
    assert index.member(inside.id) is None
    assert index.member("a.x::tool#1") is None


def test_a_log_keeps_each_key_once_and_none_of_the_library() -> None:
    log = ReadLog()
    for path in ("a.x", "b.x"):
        log.enter(path)
        log.ask(("member", "~|str", "strip"))
        log.ask(("sig", "~|str::strip#0"))
        log.ask(("member", "|Order", "".join(("R", "un"))))
        log.leave()
    first, second = (sorted(log.reads[path]) for path in ("a.x", "b.x"))
    assert first == second == [("member", "|Order", "Run"), ("sig", "~|str::strip#0")]
    assert all(a is b for a, b in zip(first, second, strict=True))


def test_the_names_the_repo_can_call_include_those_outside_any_type() -> None:
    index = _index(_type("Order", _run("Order")), members=(Member("tool", "function"),))
    assert index.own_names() == {"Order", "Run", "tool"}


def test_an_alias_keeps_its_place_among_the_types_of_a_file() -> None:
    index = _index(
        TypeDecl("Short", "alias", bases=(_named("Outer"),)),
        TypeDecl("Outer", "class", line=3),
        TypeDecl("Inner", "class", outer=1, line=4),
    )
    inner = _info(index, "Inner")
    assert inner.outer is _info(index, "Outer")
    assert inner.fragments[0].line == 3


def test_what_extends_a_type_is_found_by_the_name_it_writes() -> None:
    index = _index(
        TypeDecl("Order", "class", bases=(_named("Base"), ("arr", _named("int")))),
        TypeDecl("impl Order", "impl", target=_named("Order"), bases=(_named("Show"),)),
        TypeDecl("impl T", "impl", tparams=("T",), target=_named("T")),
        TypeDecl("impl []", "impl", target=("arr", _named("Order"))),
    )
    assert [info.name for info in index.impls("Order")] == ["impl Order"]
    assert index.target(index.impls("Order")[0]) == _of(index, "Order")
    assert [info.name for info in index.impls("*")] == ["impl T"]
    assert [info.name for info in index.impls("[]")] == ["impl []"]
    assert not index.impls("Base")
    assert [info.name for info in index.derived("Base")] == ["Order"]
    assert [info.name for info in index.derived("Show")] == ["impl Order"]
    short = TypeDecl("Short", "type", bases=(_named("Base"),))
    assert [info.name for info in _index(short).derived("Base")] == ["Short"]


def test_the_names_the_repo_can_call_are_those_a_call_writes() -> None:
    index = _index(members=(Member("Save()", "function"),))
    index.lang.called = lambda names: {n.removesuffix("()").lower() for n in names}  # type: ignore[method-assign]
    assert index.own_names() == {"save"}


def test_the_names_the_repo_can_call_are_read_without_a_python_call_for_each() -> None:
    """Such a call costs a system call at some stack depths, for every member of the repo."""

    def python_calls(members: int) -> int:
        functions = tuple(Member(f"tool{i}", "function") for i in range(members))
        index = _index(_type("Order", *functions), _type("Bill", *functions), members=functions)
        calls = 0

        def count(_frame: Any, event: str, _arg: Any) -> None:
            nonlocal calls
            calls += event == "call"

        before = sys.getprofile()
        sys.setprofile(count)
        try:
            names = index.own_names()
        finally:
            sys.setprofile(before)
        assert len(names) == members + 2
        return calls

    assert python_calls(300) == python_calls(3)


@pytest.mark.parametrize(
    ("frontend", "names"),
    [
        (Python, {"save()": "save", "save#1()": "save", "Order": "Order"}),
        (Php, {"Save()": "save", "Order": "order"}),
        (Kotlin, {"`is ok`": "is ok", "Order": "Order"}),
    ],
)
def test_a_language_gives_the_names_as_a_call_writes_them(frontend: Any, names: dict[str, str]) -> None:
    lang = frontend.__new__(frontend)
    assert set(lang.called(set(names))) == set(names.values())


def test_a_function_whose_parameters_are_not_known_goes_by_what_it_gives() -> None:
    index = _index(_type("A"), _type("B", bases=("A",)), _type("C"))
    a, b, c = (_of(index, name) for name in "ABC")
    relations = Relations(index, ())

    def function(params: tuple[Type, ...] | None, gives: Type) -> Type:
        return ("f", params, gives, False, None)

    for one, other in ((None, (a,)), ((a,), None), (None, None), (None, ())):
        assert relations.converts(function(one, b), function(other, a)) == 1
        assert relations.converts(function(one, c), function(other, a)) is None
        bound: dict[Any, Type] = {}
        parameter = ("v", "f", "T")
        relations.unify(function(one, parameter), function(other, b), "f", bound)
        assert bound == {parameter: b}
    assert relations.converts(function((a,), a), function((a, a), a)) is None


class _AnyCall(_ByName):
    """``("call_giving", name)`` is a function type that says only what it gives."""

    def type_of(self, ref: Any, at: Place, index: Index) -> Type:
        return ("f", None, self.type_named(("n", ref[1], (), None), at, index), False, None)


class _LambdaReader(_Reader):
    def lambda_result(self, lambda_: Any, params: Any, returns: Type) -> tuple[Type, bool]:
        return _of(self.index, "A"), True


def test_a_function_and_a_lambda_are_passed_where_the_parameters_are_not_known() -> None:
    def take(gives: str) -> Member:
        return Member("take", "function", (Param("f", ("call_giving", gives)),))

    index = Index(_AnyCall(), ReadLog())
    two = (Param("x", _named("A")), Param("y", _named("A")))
    members = (*_MAIN, take("A"), take("C"), Member("two", "function", two, ret=_named("A")))
    index.add_file("a.x", Header((_type("A"), _type("C")), members), "")
    takers = tuple(Hit(m, {}, 0) for m in index.exported("a.x", "take"))
    passed = Group("two", tuple(Hit(m, {}, 0) for m in index.exported("a.x", "two")))
    reader = _LambdaReader(index, f=passed)
    lambda_ = ("lambda", (("p", None),), None, False, False, "value")
    for value in (("name", "f", (), None), lambda_):
        args = reader._arguments([(None, None, value)], _Scope())
        choice = reader.choose(takers, args, Group("take", takers))
        assert choice is not None
        assert [m.id for m in choice.members] == ["a.x::take#0"]


def test_a_lambda_is_read_where_the_parameters_of_what_is_called_are_not_known() -> None:
    index = Index(_AnyCall(), ReadLog())
    index.add_file("a.x", Header((_type("A", _run("A")),), _MAIN), "")
    a = _of(index, "A")
    reader = _LambdaReader(index, f=("f", None, a, False, None))
    lambda_ = ("lambda", (("p", None),), None, False, False, "value")
    call = ("call", ("name", "f", (), 0), ((None, None, lambda_),))
    with patch.object(reader, "lambda_result", wraps=reader.lambda_result) as read:
        assert reader.value(call, _Scope()) == a
    assert read.call_count == 1


def test_an_unknown_list_of_parameters_makes_no_choice_certain() -> None:
    a = ("c", "|A", ())
    anything: Type = ("f", None, a, False, None)
    one, none = (("f", params, a, False, None) for params in ((a,), ()))
    assert is_open(anything)
    assert not is_open(none)
    assert agrees(anything, one)
    assert agrees(none, anything)
    assert not agrees(one, none)
    assert not agrees(anything, ("f", None, ("c", "|B", ()), False, None))


def test_a_passed_function_with_several_fitting_overloads_binds_nothing() -> None:
    index = Index(_AnyCall(), ReadLog())
    a, c = _named("A"), _named("C")
    take = Member("take", "function", (Param("f", ("call_giving", "A")),), ret=a)
    first = Member("g", "function", (Param("x", a),), ret=a)
    second = Member("g", "function", (Param("x", a), Param("y", c)), ret=c)
    same = Member("h", "function", (Param("x", a), Param("y", c)), ret=a)
    members = (*_MAIN, take, first, second, first._replace(name="h"), same)
    index.add_file("a.x", Header((_type("A"), _type("C")), members), "")
    parameter = ("v", "f", "T")
    wanted = ("f", None, parameter, False, None)
    overloads = _Reader(index)._overloads

    def passed(name: str) -> tuple[Any, Any]:
        bound: dict[Any, Type] = {}
        group = Group(name, tuple(Hit(m, {}, 0) for m in index.exported("a.x", name)))
        return overloads._group_fits(group, wanted, "f", bound, True), bound

    score, bound = passed("g")
    assert (score.open, score.gives, bound) == (True, None, {})
    score, bound = passed("h")
    assert (score.open, bound) == (False, {parameter: _of(index, "A")})


class _AnyFunction(_AnyCall):
    """``("fn", params, ret)`` too, and None is a type nobody read."""

    def type_of(self, ref: Any, at: Place, index: Index) -> Type:
        if ref[0] == "call_giving":
            return super().type_of(ref, at, index)
        taken = tuple(index.resolve(p, at) for p in ref[1])
        return ("f", taken, index.resolve(ref[2], at), False, None)

    def type_named(self, ref: tuple[Any, ...], at: Place, index: Index) -> Type:
        return at.params.get(ref[1]) or super().type_named(ref, at, index)


def test_no_overload_wins_over_one_whose_parameter_is_not_read() -> None:
    a, b = _named("A"), _named("B")
    default = ("name", "x", (), None)

    def chosen(first: TRef, second: Param, *more: Param, tparams: tuple[str, ...] = ()) -> int:
        takers = (
            Member("take", "function", (Param("f", first),)),
            Member("take", "function", (second, *more), tparams=tparams),
        )
        g = Member("g", "function", (Param("x", a),), ret=b)
        index = Index(_AnyFunction(), ReadLog())
        types = (_type("A"), _type("B", bases=("A",)))
        index.add_file("a.x", Header(types, (*_MAIN, *takers, g)), "")
        reader = _Reader(index, f=Group("g", (Hit(index.exported("a.x", "g")[0], {}, 0),)))
        hits = tuple(Hit(m, {}, 0) for m in index.exported("a.x", "take"))
        args = reader._arguments([(None, None, ("name", "f", (), None))], _Scope())
        choice = reader.choose(hits, args, Group("take", hits))
        assert choice is not None
        return len(choice.members)

    gives_a = Param("f", ("fn", (a,), a))
    for unread in (("call_giving", "B"), ("call_giving", "A"), None):
        assert chosen(unread, gives_a) == 2
        assert chosen(unread, gives_a, Param("o", a, default=default)) == 2
        generic = Param("f", ("fn", (_named("T"),), a))
        assert chosen(unread, generic, tparams=("T",)) == 2
    assert chosen(("fn", (a,), b), gives_a) == 1


def test_a_form_that_one_language_keeps_to_itself_has_no_parts() -> None:
    # TypeScript's object literal of a body, by its number.
    assert list(parts(("r", 3))) == []
