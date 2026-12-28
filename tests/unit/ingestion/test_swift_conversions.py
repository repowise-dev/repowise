"""Swift arguments: what ``Double(x)`` gives, what goes where, and what stays open."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.unit.ingestion.test_swift_type_engine import _ask


@pytest.fixture
def one(tmp_path: Path):
    return lambda text: _ask(tmp_path, {"M.swift": text})


_LABEL = """
extension Label {
    func plain(_ d: Double) -> Label { self }
    func either(_ d: Double) -> Label { self }
    func either(_ d: Double?, last: Int = 0) -> Label { self }
}
"""


@pytest.mark.parametrize("made", [
    "Double(i)", "Double(3)", "Double(half)", "Double(size)", "TimeInterval(i)", "Double(i) * 2",
    "Double(text)!", "Double(text) ?? 0", "Double(count)", "1.5", "Double(unread)",
])
def test_a_number_made_of_another_goes_to_a_method_added_to_a_library_type(one, made: str) -> None:
    assert one(_LABEL + f"""
func run<N: BinaryInteger>(i: Int, half: Float, size: CGFloat, text: String, count: N, l: Label) {{
    l.«it»plain({made})
    let z = {made}
    l.«kept»plain(z)
}}
""") == {"it": "Label.plain", "kept": "Label.plain"}


def test_only_a_number_made_of_a_text_may_be_missing(one) -> None:
    assert one("""
class Plain {} ; class Missing {}
func pick(_ d: Double) -> Plain { Plain() }
func pick(_ d: Double?) -> Missing { Missing() }
extension Plain { func plain() {} }
extension Missing { func missing() {} }
func run<S: StringProtocol>(i: Int, text: String, part: Substring, any: S, size: CGFloat) {
    pick(Double(i)).«int»plain(); pick(Double(2)).«literal»plain(); pick(Double(size)).«real»plain()
    pick(Double(text)).«text»missing(); pick(Double(part)).«part»missing()
    pick(Double("1.5")).«written»missing(); pick(Double(any)).«generic»missing()
    pick(Double(exactly: i)).«exactly»missing()
}
""") == {
        "int": "Plain.plain", "literal": "Plain.plain", "real": "Plain.plain",
        "text": "Missing.missing", "part": "Missing.missing", "written": "Missing.missing",
        "generic": "Missing.missing", "exactly": "Missing.missing",
    }


def test_a_number_made_of_what_nobody_read_may_be_missing_or_not(one) -> None:
    assert one("""
func pick(_ d: Double) {}
func pick(_ d: Double?) {}
func named(_ s: String) {}
func named(_ s: String?) {}
extension Double { func own() {} }
extension Optional { func others() {} }
func run(x: Unread) {
    «call»pick(Double(x.v)); let z = Double(x.v); «kept»pick(z); «int»pick(Int(x.v))
    «text»named(String(x.v))
    if let sure = Double(x.v) { «bound»pick(sure) }
    «sum»pick(Double(x.v) + 1)
    Double(x.v).«own»own(); z?.«chain»own(); z.«others»others()
}
""") == {
        "call": "?overload", "kept": "?overload", "int": "?overload",
        "text": "named#1(_:String)", "bound": "pick#1(_:Double)", "sum": "pick#1(_:Double)",
        "own": "Double.own", "chain": "Double.own", "others": "Optional.others",
    }


def test_a_cgfloat_goes_for_a_double_behind_all_that_takes_it_as_it_is(one) -> None:
    assert one("""
class A {} ; class B {}
extension A { func a() {} }
extension B { func b() {} }
func number(_ d: Double) -> A { A() }
func number(_ d: String) -> B { B() }
func back(_ d: CGFloat?) -> A { A() }
func anything(_ d: Double) -> A { A() }
func anything(_ d: Any) -> B { B() }
func optional(_ d: CGFloat) -> A { A() }
func optional(_ d: Double?) -> B { B() }
extension Label { func all(_ d: [Double]) {} }
func run(d: Double, size: CGFloat, sizes: [CGFloat], l: Label) {
    number(size).«number»a(); back(d).«back»a(); anything(size).«any»b(); optional(d).«optional»b()
    l.«array»all(sizes)
}
""") == {
        "number": "A.a", "back": "A.a", "any": "B.b", "optional": "B.b", "array": "?member",
    }


def test_what_goes_by_reference_is_not_converted(one) -> None:
    assert one("""
func update(_ x: inout CGFloat, _ tag: Any) {}
func update(_ x: inout Double, _ tag: Int) {}
func run() {
    var size: CGFloat = 0; «size»update(&size, 1); var d: Double = 0; «double»update(&d, 1)
}
""") == {"size": "update#2(_:CGFloat,_:Any)", "double": "update#2(_:Double,_:Int)"}


def test_a_number_is_no_text(one) -> None:
    assert one("""
class A {} ; class B {}
extension A { func a() {} }
extension B { func b() {} }
func put<T: BinaryInteger>(_ t: T) -> A { A() }
func put<T: StringProtocol>(_ t: T) -> B { B() }
func real<T: BinaryFloatingPoint>(_ t: T) {}
func run(i: Int, s: String) {
    put(i).«int»a(); put(1).«literal»a(); put(s).«text»b(); put("a").«written»b(); «whole»real(1)
}
""") == {"int": "A.a", "literal": "A.a", "text": "B.b", "written": "B.b", "whole": "real"}


def test_a_step_is_an_int_but_for_a_number_with_a_fraction(one) -> None:
    assert one("""
class A {} ; class B {}
extension A { func a() {} }
extension B { func b() {} }
func pick(_ x: Int) -> A { A() }
func pick(_ x: Double) -> B { B() }
extension Strideable { func up(_ s: Stride) {} ; func slide(by s: inout Stride) {} }
func run(i: Int, small: UInt8, d: Double, p: UnsafePointer<Int>) {
    pick(i.distance(to: 3)).«int»a(); pick(small.distance(to: 3)).«small»a()
    pick(d.distance(to: 3)).«real»b(); pick(p.distance(to: p)).«pointer»a()
    var n = 1; i.«up»up(n); i.«slide»slide(by: &n); var e = 0.5; d.«fraction»slide(by: &e)
}
""") == {
        "int": "A.a", "small": "A.a", "real": "B.b", "pointer": "A.a",
        "up": "Strideable.up", "slide": "Strideable.slide", "fraction": "Strideable.slide",
    }


def test_a_cgfloat_leaves_open_what_the_library_may_have_for_it(one) -> None:
    # SwiftUI and UIKit take a CGFloat for most of these, and nothing says so here.
    assert one("""
extension View {
    func cornerRadius(_ v: Double) -> some View { self }
    func offset(x: Double, y: Double) -> some View { self }
}
extension UIColor { convenience init(white: Double, alpha: Double) { self.init() } }
extension Double { func up(_ d: Double) {} }
class Own { func take(_ d: Double) {} }
func free(_ d: Double) {}
func run(t: Text, c: CGFloat, d: Double, o: Own) {
    t.«radius»cornerRadius(c); t.«offset»offset(x: c, y: c); _ = «color»UIColor(white: c, alpha: c)
    t.«exact»cornerRadius(d); d.«number»up(c); o.«ours»take(c); «free»free(c)
}
""") == {
        "radius": "?member", "offset": "?member", "color": "?member",
        "exact": "View.cornerRadius", "number": "?member", "ours": "Own.take", "free": "free",
    }


def test_a_function_that_converts_nothing_goes_first(one) -> None:
    assert one("""
class A { func a() {} } ; class B { func b() {} }
func mix(_ a: CGFloat, _ b: CGFloat, _ t: CGFloat) -> A { A() }
func mix(_ a: Double, _ b: Double, _ t: Double) -> B { B() }
func mix(_ a: Float, _ b: Float, _ t: Float) -> B { B() }
func name(_ a: Double, _ s: String) -> B { B() }
func name(_ a: CGFloat, _ s: String?) -> A { A() }
func + (l: Double, r: Int) -> Double { l }
func pick(_ d: Double) -> B { B() }
func pick(_ d: CGFloat) -> A { A() }
func run(c: CGFloat, d: Double) {
    mix(c, c, 0.5).«mix»a(); mix(d, d, 0.5).«double»b(); name(c, "a").«name»a()
    pick(c + 1).«sum»a(); pick(d + 1).«own»b()
}
""") == {"mix": "A.a", "double": "B.b", "name": "A.a", "sum": "A.a", "own": "B.b"}


@pytest.mark.parametrize("where", [
    "func run<T: Numeric & Comparable>(_ t: T) { CALL }",
    "typealias Both = Numeric & Comparable\nfunc run<T: Both>(_ t: T) { CALL }",
    "struct Held<T> { let t: T }\nextension Held where T: Numeric & Comparable { func run() { CALL } }",
])
def test_a_type_parameter_is_all_that_its_limits_name(one, where: str) -> None:
    assert one("""
class A { func a() {} } ; class B { func b() {} }
func add<T: Numeric>(_ t: T) -> A { A() }
func add(_ t: Any) -> B { B() }
""" + where.replace("CALL", "add(t).«it»a()")) == {"it": "A.a"}


@pytest.mark.parametrize("value", [
    "f ? Double(x.v) : 0.5", "f ? 0 : Double(x.v)", "if f { Double(x.v) } else { 1.0 }",
    "[1.0, Double(x.v)][0]", "[Double(x.v), 1.0][0]",
])
def test_a_number_of_what_nobody_read_beside_a_literal_is_that_number(one, value: str) -> None:
    assert one(f"""
extension Double {{ func own() {{}} }}
func run(x: Unread, f: Bool) {{ let n = {value}; n.«it»own() }}
""") == {"it": "Double.own"}


def test_a_call_that_no_function_of_ours_takes_is_open_unless_that_is_certain(one) -> None:
    assert one("""
struct Style {}
extension Label {
    func paint(_ s: Style) {} ; func plain(_ d: Double) {}
    convenience init(style: Style) { self.init() }
}
extension Text { init(_ s: Style) { fatalError() } }
extension DispatchQueue { func async(_ s: Style) {} }
extension UITableView { func cellForRow(at s: Style) {} }
extension String { func hasPrefix(_ s: Style?) -> Bool { true } }
func run(l: Label, s: String, i: Int, d: Double?, q: DispatchQueue, t: UITableView, at: IndexPath) {
    l.«maybe»plain(d); l.«number»paint(i); «made»Label(style: i); _ = «text»Text("a")
    _ = «sum»Text("a \\(i)"); q.«closure»async { }; t.«outside»cellForRow(at: at)
    s.«library»hasPrefix("a"); l.«labels»paint(with: i)
}
""") == {"maybe": "?member"} | dict.fromkeys(
        ("number", "made", "text", "sum", "closure", "outside", "library", "labels"), "outside"
    )


# -- The initializer of a struct that writes none ------------------------------

_MODEL = "class Model { func run() async {} ; func stop() {} }\n"


@pytest.mark.parametrize("stored", [
    "let name: String; let confirm: (Model) async throws -> Void",
    "let name: String; let confirm: @Sendable (Model) async -> Void",
    "let name: String; var confirm: ((Model) async -> Void)?",
    "let name: String; let confirm: (Model) async -> Void; init(name: String, confirm: @escaping (Model) async -> Void) {}",
])
def test_a_closure_that_waits_goes_to_the_initializer_nobody_writes(one, stored: str) -> None:
    assert one(_MODEL + f"struct Step {{ {stored} }}\n" + """
func run() {
    _ = Step(name: "a") { model in await model.«behind»run(); model.«next»stop() }
    _ = Step(name: "a", confirm: { await $0.«inside»run() })
}
""") == {"behind": "Model.run", "next": "Model.stop", "inside": "Model.run"}


@pytest.mark.parametrize("stored", [
    "var count: Int?", "var count = 1", "let count = 1", "static let count: Int = 1",
    "var count: Int { 1 }", "@Environment(\\.count) private var count", "@FocusState private var count: Bool",
])
def test_that_initializer_asks_for_no_property_that_has_a_value(one, stored: str) -> None:
    # Inside the type, as a private property makes the initializer private.
    assert one(_MODEL + f"struct Step {{ {stored}; let act: (Model) -> Void\n" + """
    static func run() { _ = Step { model in model.«it»stop() } }
}
""") == {"it": "Model.stop"}


def test_a_closure_that_waits_goes_to_no_property_of_a_plain_function(one) -> None:
    assert one(_MODEL + """
struct Other { func run() async {} }
struct Step { var plain: ((Other) -> Void)? ; let waits: (Model) async -> Void }
func run() { _ = Step(waits: { await $0.«it»run() }) }
""") == {"it": "Model.run"}
