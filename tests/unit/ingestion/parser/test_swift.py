"""Unit tests for the unified ASTParser.

Tests parse inline byte strings so no filesystem I/O is needed.
Covers Python, TypeScript, Go, Rust, Java, C++ — one test class per language.
"""

from __future__ import annotations

import time

import pytest

from repowise.core.ingestion.lang_helpers.swift import parameters, seen_by_callers
from repowise.core.ingestion.parser import ASTParser
from tests.unit.ingestion.parser._helpers import _make_file_info

SWIFT_SOURCE = b"""\
import Foundation

/// Calculator for basic arithmetic.
class Calculator: Computable {
    func add(x: Double, y: Double) -> Double {
        return x + y
    }

    private func helper() {}
}

protocol Computable {
    func compute() -> Double
}

enum Operation {
    case add
    case subtract
}

struct Point {
    var x: Double
    var y: Double
}
"""


class TestSwiftParser:
    def test_finds_class(self, parser: ASTParser) -> None:
        fi = _make_file_info("swift_pkg/Calculator.swift", "swift")
        result = parser.parse_file(fi, SWIFT_SOURCE)
        classes = [s for s in result.symbols if s.kind == "class"]
        assert any(s.name == "Calculator" for s in classes)

    def test_finds_protocol(self, parser: ASTParser) -> None:
        fi = _make_file_info("swift_pkg/Calculator.swift", "swift")
        result = parser.parse_file(fi, SWIFT_SOURCE)
        interfaces = [s for s in result.symbols if s.kind == "interface"]
        assert any(s.name == "Computable" for s in interfaces)

    def test_finds_functions(self, parser: ASTParser) -> None:
        fi = _make_file_info("swift_pkg/Calculator.swift", "swift")
        result = parser.parse_file(fi, SWIFT_SOURCE)
        # Functions inside a class are upgraded to "method"
        fns = [s for s in result.symbols if s.kind in ("function", "method")]
        assert any(s.name == "add" for s in fns)

    def test_parses_imports(self, parser: ASTParser) -> None:
        fi = _make_file_info("swift_pkg/Calculator.swift", "swift")
        result = parser.parse_file(fi, SWIFT_SOURCE)
        assert len(result.imports) >= 1
        modules = {imp.module_path for imp in result.imports}
        assert any("Foundation" in m for m in modules)

    def test_private_visibility(self, parser: ASTParser) -> None:
        fi = _make_file_info("swift_pkg/Calculator.swift", "swift")
        result = parser.parse_file(fi, SWIFT_SOURCE)
        helper = next((s for s in result.symbols if s.name == "helper"), None)
        assert helper is not None
        assert helper.visibility == "private"

    def test_no_parse_errors(self, parser: ASTParser) -> None:
        fi = _make_file_info("swift_pkg/Calculator.swift", "swift")
        result = parser.parse_file(fi, SWIFT_SOURCE)
        assert result.parse_errors == []

    def test_subscript_read_is_not_a_call(self, parser: ASTParser) -> None:
        # `items[0]` parses as a call_expression whose arguments open with "[".
        src = b"func use() {\n    let a = items[0]\n    let b = self.rows[1]\n    f(1)\n    g.h(2)\n}\n"
        fi = _make_file_info("swift_pkg/Use.swift", "swift")
        result = parser.parse_file(fi, src)
        assert {c.target_name for c in result.calls} == {"f", "h"}

    def test_member_call_on_keyword_named_variable(self, parser: ASTParser) -> None:
        # The grammar reads `copy.remove(at: 0)` as the `copy` operator on `.remove(...)`.
        src = (
            b"func use() {\n    var copy = xs\n    copy.remove(at: 0)\n    unsafe.run(1)\n"
            b"    consume.drain(2)\n    copy.insert(3).foo(4)\n}\n"
        )
        fi = _make_file_info("swift_pkg/Use.swift", "swift")
        result = parser.parse_file(fi, src)
        assert sorted((c.receiver_name or "", c.target_name) for c in result.calls) == [
            ("", "foo"),
            ("consume", "drain"),
            ("copy", "insert"),
            ("copy", "remove"),
            ("unsafe", "run"),
        ]

    def test_copy_and_consume_operators_are_not_calls(self, parser: ASTParser) -> None:
        src = b"func use() {\n    let y = copy x\n    let z = consume x\n    consume w.foo(1)\n}\n"
        fi = _make_file_info("swift_pkg/Use.swift", "swift")
        result = parser.parse_file(fi, src)
        assert [(c.receiver_name, c.target_name) for c in result.calls] == [("w", "foo")]

    def test_conditional_compilation_in_type_body(self, parser: ASTParser) -> None:
        src = (
            b"class Haptics {\n  #if !os(visionOS)\n    private let gen = Gen()\n  #endif\n"
            b"  func fire() {}\n}\n"
        )
        fi = _make_file_info("swift_pkg/Haptics.swift", "swift")
        result = parser.parse_file(fi, src)
        assert result.parse_errors == []
        assert "fire" in {s.name for s in result.symbols if s.parent_name == "Haptics"}

    def test_initialisers_deinitialiser_and_typealias_are_symbols(self, parser: ASTParser) -> None:
        src = (
            b"class S {\n"
            b"    init() {}\n"
            b"    private init?(x: Int = 0) { return nil }\n"
            b"    init(_ y: Int, label z: [String: Int]) { setup() }\n"
            b"    deinit {}\n"
            b"    func setup() {}\n"
            b"}\n"
            b"public typealias Id = Int\n"
        )
        fi = _make_file_info("swift_pkg/S.swift", "swift")
        result = parser.parse_file(fi, src)
        assert result.parse_errors == []
        members = {(s.name, s.start_line): s for s in result.symbols if s.parent_name == "S"}
        inits = [members[("init", line)] for line in (2, 3, 4)]
        assert all(s.kind == "method" for s in inits)
        assert [s.id for s in inits] == [
            "swift_pkg/S.swift::S::init#0",
            "swift_pkg/S.swift::S::init#1",
            "swift_pkg/S.swift::S::init#2",
        ]
        assert inits[1].signature == "init?(x: Int = 0)"
        assert inits[1].visibility == "private"
        assert members[("deinit", 5)].kind == "method"
        alias = next(s for s in result.symbols if s.name == "Id")
        assert (alias.kind, alias.visibility) == ("type_alias", "public")
        # The call in an initialiser's body has that initialiser as its caller.
        call = next(c for c in result.calls if c.target_name == "setup")
        assert call.caller_symbol_id == inits[2].id

    def test_an_implicitly_unwrapped_initialiser_keeps_its_mark(self, parser: ASTParser) -> None:
        src = b"class R {\n    init!(raw: String) {}\n}\n"
        fi = _make_file_info("swift_pkg/R.swift", "swift")
        result = parser.parse_file(fi, src)
        init = next(s for s in result.symbols if s.name == "init")
        assert init.signature == "init!(raw: String)"

    def test_a_single_initialiser_keeps_the_plain_id(self, parser: ASTParser) -> None:
        src = b"class One {\n    init(a: Int) {}\n}\n"
        fi = _make_file_info("swift_pkg/One.swift", "swift")
        result = parser.parse_file(fi, src)
        init = next(s for s in result.symbols if s.name == "init")
        assert init.id == "swift_pkg/One.swift::One::init"

    def test_initialisers_with_as_many_parameters_are_split_by_label_and_type(
        self, parser: ASTParser
    ) -> None:
        src = (
            b"struct Money {\n"
            b"    init(_ v: Int) {}\n"
            b"    init(_ v: Double = 0) {}\n"
            b"    init(_ v: [String: Int]) {}\n"
            b"    init(cents: Int) {}\n"
            b"}\n"
        )
        fi = _make_file_info("swift_pkg/M.swift", "swift")
        result = parser.parse_file(fi, src)
        assert [s.id for s in result.symbols if s.name == "init"] == [
            "swift_pkg/M.swift::Money::init#1(_:Int)",
            "swift_pkg/M.swift::Money::init#1(_:Double)",
            "swift_pkg/M.swift::Money::init#1(_:[String:Int])",
            "swift_pkg/M.swift::Money::init#1(cents:Int)",
        ]

    @pytest.mark.parametrize(
        "default",
        [
            '")"',
            '", "',
            '"a: b"',
            r'"\")"',
            '#"a")b"#',
            '"""\n  a, "b")\n  """',
            r'"\(xs.map { "a" }.joined(separator: ", "))"',
            r'"\(f("\(g(", "))"))"',
            r'#"\(x, "\#(f(", "))"#',
        ],
    )
    def test_a_string_default_does_not_change_the_count(
        self, parser: ASTParser, default: str
    ) -> None:
        src = (
            f"struct S {{\n    init(s: String = {default}, n: Int) {{}}\n    init(s: String) {{}}\n}}\n"
        ).encode()
        fi = _make_file_info("swift_pkg/D.swift", "swift")
        result = parser.parse_file(fi, src)
        assert [s.id for s in result.symbols if s.name == "init"] == [
            "swift_pkg/D.swift::S::init#2",
            "swift_pkg/D.swift::S::init#1",
        ]

    def test_initialiser_after_non_ascii_text_keeps_its_parameters(self, parser: ASTParser) -> None:
        # Two initialisers, so each id carries its parameter count.
        src = "// héllo\nstruct S {\n    init?(x: Int) {}\n    init() {}\n}\n".encode()
        fi = _make_file_info("swift_pkg/U.swift", "swift")
        result = parser.parse_file(fi, src)
        init = next(s for s in result.symbols if s.name == "init" and s.start_line == 3)
        assert init.signature == "init?(x: Int)"
        assert init.id == "swift_pkg/U.swift::S::init#1"

    @staticmethod
    def _ids(parser: ASTParser, src: str) -> list[str]:
        result = parser.parse_file(_make_file_info("a.swift", "swift"), src.encode())
        return [s.id.removeprefix("a.swift::") for s in result.symbols]

    @pytest.mark.parametrize(
        "default",
        ["1 < 2", "a > b", "x<y", "Dictionary<String, Int>().isEmpty", "{ $0 < 1 }(2)", "a << 2 != 0"],
    )
    def test_a_default_that_compares_does_not_change_the_count(
        self, parser: ASTParser, default: str
    ) -> None:
        src = f"struct S {{\n init(flag: Bool = {default}, n: Int = 1) {{}}\n init(value: Int) {{}}\n}}\n"
        assert self._ids(parser, src) == ["S", "S::init#2", "S::init#1"]
        same = f"struct S {{\n init(flag: Bool = {default}) {{}}\n init(value: Int) {{}}\n}}\n"
        assert self._ids(parser, same) == ["S", "S::init#1(flag:Bool)", "S::init#1(value:Int)"]

    def test_ids_of_closure_overloads_do_not_depend_on_their_order(self, parser: ASTParser) -> None:
        one, two = "init(_ f: (Int) -> Bool) {}", "init(_ f: (String, A.B) throws -> Bool) {}"
        three = "init(_ f: (Int) async -> Bool) {}"
        ids = [
            self._ids(parser, "struct S {\n" + "\n".join(order) + "\n}\n")
            for order in ((one, two, three), (three, two, one))
        ]
        assert ids[0][1:] == [
            "S::init#1(_:<Int>->Bool)",
            "S::init#1(_:Function2)",
            "S::init#1(_:<Int>async->Bool)",
        ]
        assert ids[0][1:] == ids[1][:0:-1]

    def test_what_each_arm_declares_has_an_id(self, parser: ASTParser) -> None:
        src = (
            "class A {\n#if DEBUG\n deinit { a() }\n#else\n deinit { b() }\n#endif\n}\n"
            "#if os(iOS)\ntypealias Color = UIColor\n#else\ntypealias Color = NSColor\n#endif\n"
        )
        assert self._ids(parser, src) == ["A", "A::deinit#0", "A::deinit#0~2", "Color", "Color#alias~2"]

    def test_an_alias_leaves_the_extension_of_what_it_names(self, parser: ASTParser) -> None:
        src = b"typealias Color = UIColor\nextension Color { convenience init(hex: Int) {} }\n"
        result = parser.parse_file(_make_file_info("a.swift", "swift"), src)
        assert [(s.id, s.kind) for s in result.symbols] == [
            ("a.swift::Color#alias", "type_alias"),
            ("a.swift::Color", "impl"),
            ("a.swift::Color::init", "method"),
        ]
        assert result.symbols[0].signature == "typealias Color = UIColor"

    def test_strings_that_do_not_end_are_read_once(self) -> None:
        for text in ('"\\(' * 40_000, "(" + '"\\(' + "#" * 100_000, '"""' * 40_001, "#" * 100_000):
            started = time.perf_counter()
            assert parameters(text) is None
            assert time.perf_counter() - started < 5

    def test_a_default_is_no_part_of_what_callers_see(self) -> None:
        seen = {seen_by_callers(f'init(s: String = ")", n: Int = {n} < 3)') for n in range(3)}
        assert len(seen) == 1
