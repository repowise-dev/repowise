"""Swift overloads, local functions and the call each argument label picks."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder
from repowise.core.ingestion.lang_helpers import swift
from repowise.core.ingestion.models import FileInfo, ParsedFile

_PARSER = ASTParser()


def _parse(source: str) -> ParsedFile:
    info = FileInfo(
        path="F.swift",
        abs_path="F.swift",
        language="swift",
        size_bytes=len(source),
        git_hash="",
        last_modified=datetime(2026, 1, 1),
        is_test=False,
        is_config=False,
        is_api_contract=False,
        is_entry_point=False,
    )
    return _PARSER.parse_file(info, source.encode())


def _ids(source: str) -> list[str]:
    return [s.id.removeprefix("F.swift::") for s in _parse(source).symbols if s.kind != "module"]


def _calls(root: Path, files: dict[str, str]) -> set[tuple[str, str]]:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    builder = GraphBuilder(repo_path=root)
    for info in FileTraverser(root).traverse():
        builder.add_file(_PARSER.parse_file(info, Path(info.abs_path).read_bytes()))
    return {
        (a.removeprefix("F.swift::"), b.removeprefix("F.swift::"))
        for a, b, d in builder.build().edges(data=True)
        if d.get("edge_type") == "calls"
    }


# --- ids ---------------------------------------------------------------------


def test_overloads_of_one_count_are_told_apart_by_label_then_type() -> None:
    assert _ids(
        "class C {\n func at(row: Int) {}\n func at(column: Int) {}\n func at(row: String) {}\n"
        " func at() {}\n func once(row: Int) {}\n}\n"
    ) == [
        "C",
        "C::at#1(row:Int)",
        "C::at#1(column:Int)",
        "C::at#1(row:String)",
        "C::at#0",
        "C::once",
    ]


def test_functions_equal_in_labels_and_types_are_numbered() -> None:
    ids = _ids('func read(_ a: Int) -> Int { a }\nfunc read(_ a: Int) -> String { "" }\n')
    assert ids == ["read#1", "read#1~2"]


@pytest.mark.parametrize(
    ("written", "spelled"),
    [
        ("Int", "Int"),
        ("[String: Int]?", "[String:Int]?"),
        ("inout Set<A>", "Set<A>"),
        ("@escaping (Int, Int) throws -> Bool", "Function2"),
        ("((Int) -> Void)?", "Function1"),
        ("Swift.Array<Int>", "Swift_Array<Int>"),
        ("(Int, String)", "Tuple2"),
        ("some Sequence<Int>", "Sequence<Int>"),
    ],
)
def test_a_type_in_an_id_holds_nothing_ids_are_split_on(written: str, spelled: str) -> None:
    assert swift.erased_type(written) == spelled


def test_a_comment_or_a_new_default_does_not_move_an_id() -> None:
    plain = "func f(a: Int) {}\nfunc f(b: Int) {}\n"
    noisy = "func f(\n  a: Int /* rows */ = 1 // one\n) {}\nfunc f(b: Int) {}\n"
    assert _ids(plain) == _ids(noisy)


# --- local functions and variables -------------------------------------------


def test_a_local_function_is_a_private_symbol_of_its_function() -> None:
    parsed = _parse(
        "class C {\n func run() {\n  func step() { work() }\n  step()\n }\n"
        " init() {\n  func setUp() {}\n  setUp()\n }\n func work() {}\n}\n"
    )
    step = next(s for s in parsed.symbols if s.name == "step")
    assert (step.id, step.kind, step.visibility) == (
        "F.swift::C::run::step",
        "function",
        "private",
    )
    assert "F.swift::C::init::setUp" in {s.id for s in parsed.symbols}
    assert {(c.target_name, c.caller_symbol_id) for c in parsed.calls} >= {
        ("work", step.id),
        ("step", "F.swift::C::run"),
    }


def test_a_member_after_a_body_the_grammar_left_open_is_not_local() -> None:
    parsed = _parse("class C {\n  func a() {\n    if x {\n  }\n  func b() {}\n}\n")
    b = next(s for s in parsed.symbols if s.name == "b")
    assert (b.id, b.kind) == ("F.swift::C::b", "method")


def test_a_variable_inside_a_body_is_no_symbol() -> None:
    assert _ids(
        "class C {\n let kept = 1\n init() { let a = 1 }\n"
        " var size: Int { let b = 2; return b }\n lazy var make = { let c = 3 }\n}\n"
    ) == ["C", "C::kept", "C::init", "C::size", "C::make"]


def test_a_local_function_handed_on_as_a_value_is_used() -> None:
    parsed = _parse(
        "func outer(xs: [Int]) {\n func used(_ x: Int) {}\n func idle() {}\n xs.forEach(used)\n}\n"
    )
    assert len(parsed.local_refs) == 1


def test_local_functions_are_called_in_their_own_scope(tmp_path: Path) -> None:
    source = (
        "func first() {\n func help() {}\n help()\n}\n"
        "func second() {\n func help() {}\n [1].forEach { _ in help() }\n}\n"
        "func help() {}\nfunc third() { help() }\n"
    )
    assert _calls(tmp_path, {"F.swift": source}) == {
        ("first", "first::help"),
        ("second", "second::help"),
        ("third", "help"),
    }


# --- call forms --------------------------------------------------------------


@pytest.mark.parametrize(
    ("call", "target", "receiver"),
    [
        ("if !list.has(1) {}", "has", "list"),
        ("if !has(1) {}", "has", None),
        ("if !self.has(1) {}", "has", "self"),
        ("take(-list.sum(1))", "sum", "list"),
        ("return .make(1)", "make", None),
        ("let b = Box<Int>(1)", "Box", None),
        ("let b = Box<Int>(1) { 1 }", "Box", None),
    ],
)
def test_the_form_is_captured(call: str, target: str, receiver: str | None) -> None:
    calls = [c for c in _parse(f"func f() {{\n {call}\n}}\n").calls if c.target_name == target]
    assert [c.receiver_name for c in calls] == [receiver]


def test_an_implicit_member_is_not_a_function_of_the_file(tmp_path: Path) -> None:
    source = "func make(_ a: Int) {}\nfunc f() { take(.make(1)) }\nfunc take(_ k: Kind) {}\n"
    assert _calls(tmp_path, {"F.swift": source}) == {("f", "take")}


# --- the overload a call's labels pick ---------------------------------------

_SET = (
    "class C {\n"
    " func at(row: Int) {}\n"
    " func at(column: Int, wide: Bool = false) {}\n"
    " func at(_ all: Int...) {}\n"
    " func at(row: Int, then done: () -> Void) {}\n"
    " func use() { %s }\n}\n"
)


@pytest.mark.parametrize(
    ("call", "target"),
    [
        ("at(row: 1)", "C::at#1(row:Int)"),
        ("self.at(column: 1)", "C::at#2(column:Int,wide:Bool)"),
        ("at(column: 1, wide: true)", "C::at#2(column:Int,wide:Bool)"),
        ("at(1, 2, 3)", "C::at#1(_:Int[])"),
        ("at(row: 1) { }", "C::at#2(row:Int,then:Function0)"),
        ("at(row: 1, then: { })", "C::at#2(row:Int,then:Function0)"),
    ],
)
def test_labels_pick_the_overload(tmp_path: Path, call: str, target: str) -> None:
    assert _calls(tmp_path, {"F.swift": _SET % call}) == {("C::use", target)}


def test_overloads_that_differ_in_types_alone_are_told_apart(tmp_path: Path) -> None:
    source = "class C {\n func put(_ a: Int) {}\n func put(_ a: String) {}\n func use(x: Int) { put(x) }\n}\n"
    assert _calls(tmp_path, {"F.swift": source}) == {("C::use", "C::put#1(_:Int)")}


def test_an_overload_may_call_itself(tmp_path: Path) -> None:
    source = "class C {\n func put(_ a: Node) { put(a.next) }\n func put(_ a: String) {}\n}\n"
    assert _calls(tmp_path, {"F.swift": source}) == set()


def test_an_overload_of_another_file_counts(tmp_path: Path) -> None:
    files = {
        "F.swift": "struct S {\n func send(_ a: String) {}\n func go() { send(1) }\n}\n",
        "G.swift": "extension S {\n func send(_ a: Int) {}\n}\n",
    }
    assert _calls(tmp_path, files) == {("S::go", "G.swift::S::send")}


def test_an_extension_is_of_one_of_several_types_of_its_name(tmp_path: Path) -> None:
    files = {
        "C.swift": "protocol Cache {\n func delete(_ key: String) -> Later\n}\n",
        "App.swift": "struct App {\n struct Cache {}\n}\n",
        "F.swift": "extension Cache {\n func delete(_ key: String) async { self.delete(key).get() }\n}\n",
    }
    assert ("Cache::delete", "C.swift::Cache::delete") in _calls(tmp_path, files)


@pytest.mark.parametrize(
    "source",
    [
        "func use<T: P>(_ x: T) {}\nfunc use<T: Q>(_ x: T) {}\nfunc go() { use(1) }\n",
        "class C {\n#if DEBUG\n func f() {}\n#else\n func f() {}\n#endif\n func go() { f() }\n}\n",
    ],
)
def test_overloads_equal_in_signature_are_left_open(tmp_path: Path, source: str) -> None:
    assert _calls(tmp_path, {"F.swift": source}) == set()


def test_a_requirement_is_called_before_its_default(tmp_path: Path) -> None:
    source = (
        "protocol P {\n func go(_ a: Int)\n}\n"
        "extension P {\n func go(_ a: Int) {}\n func twice() { go(1) }\n}\n"
    )
    assert _calls(tmp_path, {"F.swift": source}) == {("P::twice", "P::go#1")}


def test_a_member_of_an_extension_in_another_file_is_reached(tmp_path: Path) -> None:
    package = '// swift-tools-version:5.9\nimport PackageDescription\nlet package = Package(name: "A", targets: [.target(name: "A")])\n'
    calls = _calls(
        tmp_path,
        {
            "Package.swift": package,
            "Sources/A/C.swift": "class C {\n func at(row: Int) {}\n}\n",
            "Sources/A/C+More.swift": "extension C {\n func use() { at(row: 1) }\n}\n",
        },
    )
    assert ("Sources/A/C+More.swift::C::use", "Sources/A/C.swift::C::at") in calls


def test_a_new_default_or_attribute_is_not_seen_by_callers() -> None:
    was = "f(a: Int = 1, done: @escaping (Int) -> Void) -> Int"
    assert swift.seen_by_callers(was) == swift.seen_by_callers(
        "f(a: Int = g(2), done: @escaping @Sendable (Int) -> Void) -> Int"
    )
    assert swift.seen_by_callers(was) != swift.seen_by_callers(was.replace("Int = 1", "Int"))
    assert swift.seen_by_callers(was) != swift.seen_by_callers(was[:-3] + "Bool")


def test_a_closure_kept_in_a_property_is_no_callee(tmp_path: Path) -> None:
    source = "class C {\n var done: ((Int) -> Void)?\n func run() { done?(1) }\n}\n"
    assert _calls(tmp_path, {"F.swift": source}) == set()


def test_a_closure_that_may_be_missing_is_not_the_function_of_its_name(tmp_path: Path) -> None:
    source = "class C {\n var f: ((Int) -> Void)?\n func f(_ x: Int) { f?(x)\n self.f?(x) }\n}\n"
    assert _calls(tmp_path, {"F.swift": source}) == set()


def test_an_autoclosure_takes_no_trailing_closure(tmp_path: Path) -> None:
    source = (
        'func check(_ a: Int, _ note: @autoclosure () -> String = "") {}\n'
        'func check(_ a: Int, _ note: @autoclosure () -> String = "", _ then: (Int) -> Void = { _ in }) {}\n'
        "func go() { check(1) { _ in } }\n"
    )
    assert _calls(tmp_path, {"F.swift": source}) == {("go", "check#3")}


def test_a_type_inside_another_is_named_in_its_scope_alone(tmp_path: Path) -> None:
    source = (
        "class Monitor {\n class Outcome {}\n func own() { Outcome() }\n}\n"
        "class Child: Monitor {\n func inherited() { Outcome() }\n}\n"
        "func outside() { Outcome()\n Outcome<Int> { 1 } }\n"
    )
    assert _calls(tmp_path, {"F.swift": source}) == {
        ("Monitor::own", "Monitor::Outcome"),
        ("Child::inherited", "Monitor::Outcome"),
    }


def test_a_local_function_is_called_by_its_bare_name_where_it_stands(tmp_path: Path) -> None:
    source = (
        "class C {\n init() {\n  func set() {}\n  set()\n }\n func set() {}\n"
        " func use() { set() }\n func own() {\n  func set() {}\n  self.set()\n }\n}\n"
    )
    assert _calls(tmp_path, {"F.swift": source}) == {
        ("C::init", "C::init::set"),
        ("C::use", "C::set"),
        ("C::own", "C::set"),
    }


@pytest.mark.parametrize(
    "body",
    [
        "\n  func a() { work() }; func b() { work() }\n  a(); b()\n",
        "\n  func a() { func b() { work() }; b() }\n  a()\n",
        " func a() { func b() { work() }; b() }; a() ",
    ],
)
def test_local_functions_on_one_line_are_not_inside_each_other(tmp_path: Path, body: str) -> None:
    """Each as the body around the other was a circle that never ended."""
    source = f"func work() {{}}\nfunc top() {{{body}}}\n"
    assert any(target == "work" for _, target in _calls(tmp_path, {"F.swift": source}))


def test_a_function_inside_another_on_one_line_is_not_seen_outside(tmp_path: Path) -> None:
    source = "func b() {}\nfunc top() {\n  func a() { func b() {}; b() }\n  a(); b()\n}\n"
    calls = _calls(tmp_path, {"F.swift": source})
    assert ("top", "b") in calls
    assert ("top", "top::a::b") not in calls


def test_an_implicit_member_is_static(tmp_path: Path) -> None:
    source = "class C {\n func load(_ i: Int) {}\n}\nfunc go() { take(.load(1)) }\nfunc take(_ s: S) {}\n"
    assert _calls(tmp_path, {"F.swift": source}) == {("go", "take")}


def test_a_subtype_answers_with_the_same_labels_alone(tmp_path: Path) -> None:
    (tmp_path / "F.swift").write_text(
        "protocol P {\n func put(_ a: Int)\n}\n"
        "class C: P {\n func put(_ a: Int) {}\n func put(pretty: Int) {}\n}\n"
    )
    builder = GraphBuilder(repo_path=tmp_path)
    for info in FileTraverser(tmp_path).traverse():
        builder.add_file(_PARSER.parse_file(info, Path(info.abs_path).read_bytes()))
    edges = builder.build().edges(data=True)
    assert [b for _, b, d in edges if d.get("edge_type") == "dispatches_to"] == [
        "F.swift::C::put#1(_:Int)"
    ]


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("bound", ["", ": Decodable"])
def test_protocol_extension_needs_the_callers_generic_bound(tmp_path, reverse, bound):
    extensions = [
        "extension Wrapper { func decode() -> Int { 1 } }",
        "extension Wrapper where Value: Decodable { func decode() -> Int { 2 } }",
    ]
    if reverse:
        extensions.reverse()
    source = "\n".join(
        [
            "protocol Wrapper { associatedtype Value }",
            *extensions,
            f"struct Box<T{bound}>: Wrapper {{",
            "    typealias Value = T",
            "    func run() -> Int { decode() }",
            "}",
        ]
    )
    chosen = "Wrapper::decode#0" + ("~2" if bool(bound) != reverse else "")
    assert {b for a, b in _calls(tmp_path, {"F.swift": source}) if a == "Box::run"} == {chosen}


@pytest.mark.parametrize("reverse", [False, True])
def test_method_bound_does_not_leak_between_sibling_calls(tmp_path, reverse):
    methods = [
        "func plain() -> Int { decode() }",
        "func bounded() -> Int where T: Decodable { decode() }",
    ]
    if reverse:
        methods.reverse()
    source = """
protocol Wrapper { associatedtype Value }
extension Wrapper { func decode() -> Int { 1 } }
extension Wrapper where Value: Decodable { func decode() -> Int { 2 } }
struct Box<T>: Wrapper {
    typealias Value = T
""" + "\n".join(methods) + "\n}"
    assert _calls(tmp_path, {"F.swift": source}) == {
        ("Box::plain", "Wrapper::decode#0"),
        ("Box::bounded", "Wrapper::decode#0~2"),
    }


@pytest.mark.parametrize(
    "value, expected", [("Accepted", "Box::decode#0~2"), ("Other", "Box::decode#0")]
)
def test_concrete_argument_selects_matching_extension(tmp_path, value, expected):
    source = """
protocol Marker {}
struct Accepted: Marker {}
struct Other {}
struct Box<T> {}
extension Box { func decode() -> Int { 1 } }
extension Box where T: Marker { func decode() -> Int { 2 } }
""" + f"func run(_ box: Box<{value}>) -> Int {{ box.decode() }}"
    assert _calls(tmp_path, {"F.swift": source}) == {("run", expected)}
