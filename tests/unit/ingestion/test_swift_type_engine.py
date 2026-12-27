"""Swift calls answered from types. A case marks the calls it asks about as ``«n»name(...)``
and says which declarations each one runs."""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

import pytest

from repowise.core.ingestion.call_resolver import CallResolver
from repowise.core.ingestion.graph import GraphBuilder
from repowise.core.ingestion.models import FileInfo, ParsedFile
from repowise.core.ingestion.parser import ASTParser
from repowise.core.ingestion.parser.flow import swift_body
from repowise.core.ingestion.type_engine import index

_MARK = re.compile("«(\\w+)»")
_LANGUAGES = {
    ".swift": "swift", ".c": "c", ".h": "objectivec", ".m": "objectivec", ".kt": "kotlin",
}


def _parsed(root: Path, files: dict[str, str]) -> dict[str, ParsedFile]:
    """*files* parsed, with their imports resolved."""
    builder = GraphBuilder(root)
    for path, text in files.items():
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        plain = _MARK.sub("", text)
        target.write_text(plain, encoding="utf-8")
        info = FileInfo(
            path=path, abs_path=str(target), language=_LANGUAGES[target.suffix], size_bytes=len(plain),
            git_hash="", last_modified=datetime.now(), is_test=False, is_config=False,
            is_api_contract=False, is_entry_point=False,
        )
        builder.add_file(ASTParser().parse_file(info, plain.encode()))
    builder.build()
    return dict(builder._parsed_files)


def _resolver(root: Path, parsed: dict[str, ParsedFile]) -> CallResolver:
    return CallResolver(parsed, {path: set() for path in parsed}, repo_path=root)


def _ask(root: Path, files: dict[str, str]) -> dict[str, str]:
    """What each marked call runs, as ``Class.method``; ``?reason`` where nobody can say."""
    parsed = _parsed(root, files)
    resolver = _resolver(root, parsed)
    found: dict[str, str] = {}
    for path, text in files.items():
        for mark in _MARK.finditer(text):
            at = len(_MARK.sub("", text[: mark.start()]).encode())
            answer = resolver._engine_for(path).answers(path).get(at)
            assert answer is not None, mark[1]
            names = sorted(s.partition("::")[2].replace("::", ".") for s in answer.symbols)
            unknown = f"?{answer.unknown}" if answer.unknown else "outside"
            found[mark[1]] = " ".join(names) or unknown
    return found


@pytest.fixture
def one(tmp_path: Path):
    return lambda text: _ask(tmp_path, {"M.swift": text})


_SHOP = """
import Foundation
struct Line { func size() -> Int { 0 } ; var next: Line? }
class Order {
    let first: Line
    var lines: [Line] = []
    var byName: [String: Order] = [:]
    var last: Line? { lines.last }
    var made = Line()
    init(first: Line) { self.first = first }
    func following() -> Order { self }
    static func blank() -> Order { Order(first: Line()) }
    class func make() -> Self { fatalError() }
    static let shared = Order(first: Line())
    subscript(name: String) -> Order { self }
    func size() -> Int { 0 }
}
class Special: Order { func only() {} ; override func size() -> Int { 1 } }
"""


def test_every_form_of_a_receiver_is_typed(one) -> None:
    found = one(_SHOP + """
class Shop {
    let order: Order
    var spare = Special.make()
    lazy var late: Order = { Order.blank() }()
    init(order: Order) { self.order = order }
    func load() async throws -> Order { order }
    func run(given: Order?, rest: Line..., named: [String: Line], thing: Any) async throws {
        order.«attribute»following().«returned»following()
        self.order.last?.«chained»size()
        order.last!.«forced»size()
        order.lines[0].«indexed»size()
        order["a"].«own_subscript»following()
        order.byName["a"]?.«looked_up»following()
        for line in order.lines { line.«looped»size() }
        for (name, held) in order.byName { held.«unpacked»following() }
        try await «own»load().«awaited»following()
        if let given { given.«bound»following() }
        guard let there = given, let deep = there.last?.next else { return }
        there.«guarded»following(); deep.«deep»size()
        rest[0].«rest»size(); named["x"]?.«named»size()
        let (a, (b, c)) = (1, (Line(), order))
        b.«nested»size(); c.«nested_too»following()
        if let s = thing as? Special { s.«cast»only() }
        (thing as! Special).«forced_cast»only()
        order.lines.map { $0.«closure»size() }
        order.lines.map { line in line.next }.first??.«mapped»size()
        order.lines.filter { $0.size() > 1 }.first?.«filtered»size()
        order.lines.sorted { $0.«pair»size() < $1.size() }
        Order.shared.«static_let»following()
        Order.«static»blank().«static_result»following()
        spare.«as_the_subclass»only()
        late.«late»following()
        order.made.«inferred»size()
        (given ?? order).«either»following()
        (a > 1 ? order : given!).«choice»following()
        «builtin»print(order.lines.«counted»count(where: { _ in true }))
        switch given { case .some(let x): x.«pattern»following(); case .none: break }
    }
}
""")
    line, following = "Line.size", "Order.following"
    assert found == {
        "attribute": following, "returned": following, "chained": line, "forced": line,
        "indexed": line, "own_subscript": following, "looked_up": following, "looped": line,
        "unpacked": following, "own": "Shop.load", "awaited": following, "bound": following,
        "guarded": following, "deep": line, "rest": line, "named": line, "nested": line,
        "nested_too": following, "cast": "Special.only", "forced_cast": "Special.only",
        "closure": line, "mapped": line, "filtered": line, "pair": line,
        "static_let": following, "static": "Order.blank", "static_result": following,
        "as_the_subclass": "Special.only", "late": following, "inferred": line,
        "either": following, "choice": following, "builtin": "outside", "counted": "outside",
        "pattern": following,
    }


def test_a_call_runs_the_overload_that_takes_its_arguments(one) -> None:
    found = one(_SHOP + """
enum Token { case word(String), space }
enum Kind { case word, other }
struct Writer {
    func put(_ n: Int) {}
    func put(_ s: String) {}
    func put(_ o: Order) {}
    func put(_ s: Special) {}
    func put(_ t: Token) {}
    func put(_ k: Kind) {}
    func put(_ a: [Int]) {}
    func put(_ a: ArraySlice<Int>) {}
    func put(at n: Int) {}
    func put(_ n: Int, to other: Int = 0) {}
    func visit(_ body: (Int) -> Void) {}
    func visit(_ body: (Int, String) -> Void) {}
    func got() -> Int { 0 }
    func got() -> String { "" }
    func swap(_ n: inout Int) {}
    func swap(_ n: Int) {}
    func run(given: Double, mystery: Unseen, order: Order) {
        var n = 1
        «whole»put(1); «text»put("a"); «base»put(order); «nearer»put(Special.make())
        «with_payload»put(.word("a")); «without»put(.other)
        «array»put([1, 2]); «slice»put([1, 2][0...])
        «label»put(at: 1); «second»put(1, to: 2)
        «one_name»visit { a in print(a) }; «two_names»visit { a, b in print(a, b) }; «positions»visit { _ = $1 }
        «by_reference»swap(&n); «by_value»swap(n)
        let s: String = «wanted»got()
        «unseen»put(mystery)
        «nobody»got()
    }
}
""")
    assert found == {
        "whole": "Writer.put#1(_:Int)", "text": "Writer.put#1(_:String)",
        "base": "Writer.put#1(_:Order)", "nearer": "Writer.put#1(_:Special)",
        "with_payload": "Writer.put#1(_:Token)", "without": "Writer.put#1(_:Kind)",
        "array": "Writer.put#1(_:[Int])", "slice": "Writer.put#1(_:ArraySlice<Int>)",
        "label": "Writer.put#1(at:Int)", "second": "Writer.put#2",
        "one_name": "Writer.visit#1(_:Function1)", "two_names": "Writer.visit#1(_:Function2)",
        "positions": "Writer.visit#1(_:Function2)",
        "by_reference": "Writer.swap#1", "by_value": "Writer.swap#1~2",
        "wanted": "Writer.got#0~2", "unseen": "?overload", "nobody": "?overload",
    }


def test_type_parameters_are_read_off_the_arguments(one) -> None:
    found = one(_SHOP + """
struct Box<Value> {
    let value: Value
    init(_ value: Value) { self.value = value }
    func map<Other>(_ change: (Value) -> Other) -> Box<Other> { fatalError() }
    func with<R>(_ body: (inout Value) throws -> R) rethrows -> R { fatalError() }
}
extension Box where Value == Order { func ordered() { value.«constrained»following() } }
extension Box where Value: Collection { func sized() {} ; func run() { «same_extension»sized() } }
func pick<T>(_ a: T, _ b: T) -> T { a }
func build<T: Order>(_ type: T.Type) -> T { fatalError() }
func bounded<T: Order>(_ t: T) { t.«bound»following() }
func clause<T>(_ t: T) where T: Order { t.«where_clause»following() }
func some(_ t: some Order, _ u: any Hashable) { t.«opaque»following() }
func run(order: Order, orders: [Order]) {
    Box(order).value.«constructed»following()
    Box(order).map { $0.first }.value.«through_a_closure»size()
    Box(order).with { $0.«inout_closure»following(); return Line() }.«given_back»size()
    Box(order).«meets»ordered()
    pick(order, order).«same»following()
    build(Special.self).«metatype»only()
    Box<Line>.init(Line()).value.«written»size()
    orders.reduce(into: [:]) { $0[$1.size()] = $1 }
    orders.reduce(Line()) { line, order in line.«reduced»size(); return line }.«reduced_too»size()
    let sizes = orders.compactMap(\\.last); sizes[0].«key_path»size()
    zip(orders, orders).map { $0.«zipped»following(); $1.«zipped_too»following() }
    for (i, o) in orders.enumerated() { o.«numbered»following() }
    Dictionary(grouping: orders, by: { $0.«grouped»size() })[1]?.first?.«group»following()
}
""")
    line, following = "Line.size", "Order.following"
    assert found == {
        "constrained": following, "same_extension": "Box.sized", "bound": following,
        "where_clause": following, "opaque": following, "constructed": following,
        "through_a_closure": line, "inout_closure": following, "given_back": line,
        "meets": "Box.ordered", "same": following, "metatype": "Special.only",
        "written": line, "reduced": line, "reduced_too": line, "key_path": line,
        "zipped": following, "zipped_too": following, "numbered": following,
        "grouped": "Order.size", "group": following,
    }


def test_protocols_and_extensions(one) -> None:
    found = one(_SHOP + """
protocol Store {
    associatedtype Item
    associatedtype Failure: Error = Never
    var items: [Item] { get }
    func find(_ name: String) -> Item?
    func required()
}
extension Store {
    func helper() { «requirement»required(); items.first.map { «in_closure»use($0) } }
    func use(_ item: Item) {}
    func shared() {}
}
extension Store where Item == Line {
    func lines() { items[0].«fixed»size(); «of_the_same»more(); self.«of_the_protocol»shared() }
    func more() {}
}
struct Shelf: Store {
    var items: [Line]
    func find(_ name: String) -> Line? { nil }
    func required() {}
    func shared() {}
}
struct Plain: Store { var items: [Order]; func find(_ name: String) -> Order? { nil }; func required() {} }
extension Sequence where Element == UInt8 {
    var hex: String { self.«on_the_library»encoded() }
    func encoded(upper: Bool = false) -> String { "" }
}
extension Array where Element: Order { func total() { first?.«element»following() } }
extension String { func trimmed() -> String { self } }
extension Optional where Wrapped == String { func orEmpty() -> String { "" } }
func generic<S: Store>(_ s: S) where S.Item == Order {
    s.«through_a_bound»required(); s.find("a")?.«associated»following(); s.«default»shared()
}
func run(shelf: Shelf, plain: Plain, any: any Store, bytes: [UInt8], text: String?, both: Store & Hashable) {
    shelf.«implementation»required(); shelf.«own»shared(); plain.«inherited»shared()
    shelf.find("a")?.«witness»size(); plain.items[0].«stored»following()
    shelf.«constrained»lines(); any.«existential»required(); both.«composed»required()
    bytes.«array_as_sequence»encoded(); "a".«literal»trimmed().«chain»trimmed()
    text.«on_optional»orEmpty(); text?.«through_optional»trimmed(); [Special]().«covariant»total()
}
""")
    assert found == {
        "requirement": "Store.required", "in_closure": "Store.use", "fixed": "Line.size",
        "of_the_same": "Store.more", "of_the_protocol": "Store.shared",
        "on_the_library": "Sequence.encoded", "element": "Order.following",
        "through_a_bound": "Store.required", "associated": "Order.following",
        "default": "Store.shared", "implementation": "Shelf.required", "own": "Shelf.shared",
        "inherited": "Store.shared", "witness": "Line.size", "stored": "Order.following",
        "constrained": "Store.lines", "existential": "Store.required",
        "composed": "Store.required", "array_as_sequence": "Sequence.encoded",
        "literal": "String.trimmed", "chain": "String.trimmed",
        "on_optional": "Optional.orEmpty", "through_optional": "String.trimmed",
        "covariant": "Array.total",
    }


def test_construction_reaches_the_type(one) -> None:
    found = one("""
class Base { init(a: Int) {} ; convenience init() { self.«own»init(a: 1) } }
class Sub: Base { override init(a: Int) { super.«above»init(a: a) } }
struct Plain { var a: Int; var b: Text = Text("x") }
struct Text {
    let s: String
    init(_ s: String) { self.s = s }
    init?(n: Int) { nil }
    func show() {}
}
enum Shape { case dot, line(Int) ; static func big() -> Shape { .dot } ; func draw() {} }
extension String { init(shape: Shape) { self.init() } }
struct Outer { struct Inner { func go() {} } ; func make() { «nested»Inner().«nested_result»go() } }
typealias Alias = Text
func use(_ t: Text, _ s: Shape = .dot) {}
func run() {
    «written»Base(a: 1); «inherited»Sub(a: 1); «memberwise»Plain(a: 1); Outer.«through_dot»Inner()
    Text.«explicit»init("a").«result»show(); «failable»Text(n: 1)?.«unwrapped»show()
    «aliased»Alias("a").«through_alias»show()
    use(.«implicit»init("a")); let t: Text = .«declared»init("b"); let u: [Text] = [.«listed»init("c")]
    let s: Shape = .«member»big(); Shape.«payload»line(1).«case_result»draw()
    «extension_of_outside»String(shape: s); «library»String(1); «unknown»Mystery(1)
    let maker = Text.init; Shape.dot.«case_value»draw()
}
""")
    assert found == {
        "own": "Base", "above": "Base", "nested": "Outer.Inner", "nested_result": "Inner.go",
        "written": "Base", "inherited": "Sub", "memberwise": "Plain", "through_dot": "Outer.Inner",
        "explicit": "Text", "result": "Text.show", "failable": "Text", "unwrapped": "Text.show",
        "aliased": "Text", "through_alias": "Text.show", "implicit": "Text", "declared": "Text",
        "listed": "Text", "member": "Shape.big", "payload": "outside",
        "case_result": "Shape.draw", "extension_of_outside": "String", "library": "outside",
        "unknown": "outside", "case_value": "Shape.draw",
    }


def test_the_nearest_scope_answers(one) -> None:
    found = one("""
func save() {}
func only() {}
class Base { func above() {} ; func hidden(_ n: Int) {} ; func save(_ n: Int) {} }
class Sub: Base {
    override func hidden(_ n: Int) {}
    var action: () -> Void = {}
    func run(callback: (Int) -> Line, given: [() -> Void]) {
        func inner() { «from_inner»other() }
        func other() {}
        «local»inner(); «by_labels»save(1); «free»only(); «above»above()
        «overriding»hidden(1); super.«base»hidden(1)
        «parameter»callback(1).«from_callback»size(); «stored»action(); given[0]()
        let made = { (a: Line) in a.«typed_closure»size() }
        «closure»made(Line())
        DispatchQueue.main.async { [weak self] in
            guard let self else { return }
            self.«captured»above()
        }
        let held = Holder(name: "a") { line in line.«behind_the_list»size() }
    }
}
struct Holder { init(name: String, _ body: (Line) -> Void) {} }
struct Line { func size() -> Int { 0 } }
""")
    assert found == {
        "from_inner": "Sub.run.other", "local": "Sub.run.inner", "by_labels": "Base.save",
        "free": "only", "above": "Base.above", "overriding": "Sub.hidden", "base": "Base.hidden",
        "parameter": "outside", "from_callback": "Line.size", "stored": "outside",
        "typed_closure": "Line.size", "closure": "outside", "captured": "Base.above",
        "behind_the_list": "Line.size",
    }


def test_statements_and_language_forms(one) -> None:
    found = one(_SHOP + """
class Node<Item> { var held: Item; init(_ held: Item) { self.held = held }; func take() -> Item { held } }
class Orders: Node<Order> { func run() { «from_a_generic_base»take().«base_argument»following() } }
typealias Pair<T> = (left: T, right: Line)
typealias Done = (Order) -> Void
enum Event { case opened(Order), closed(name: String, line: Line), none
    func handle() {
        switch self {
        case .opened(let o): o.«payload»following()
        case let .closed(name: _, line: l) where l.«in_a_test»size() > 0: l.«labelled_payload»size()
        case .none, .closed: break
        }
        if case .opened(let o) = self { o.«if_case»following() }
    }
}
struct Caller { func callAsFunction(_ n: Int) -> Order { fatalError() } }
@propertyWrapper struct Kept<V> { var wrappedValue: V }
actor Bank {
    @Kept var order: Order
    var pair: Pair<Order>
    static func open() -> Bank { fatalError() }
    func change() {
        order.«wrapped»following();
        pair.left.«alias_part»following(); pair.1.«by_position»size()
        Self.«own_type»open(); type(of: self).«type_of»open()
    }
    func fetch() async -> [Order] { [] }
}
func run(bank: Bank, event: Event, call: Caller, done: Done, maybe: Order?, stream: AsyncStream<Order>) async throws {
    async let later = bank.fetch()
    await later.first?.«async_let»following()
    for await o in stream { o.«streamed»following() }
    let picked = if maybe != nil { maybe! } else { Order.blank() }
    picked.«if_expression»following()
    let other = switch event { case .none: Line(); default: Line() }
    other.«switch_expression»size()
    (try? await bank.fetch())?.first?.«tried»following()
    call(1).«called_value»following()
    let twice: (Int) -> (Order) -> Line = { _ in { $0.last! } }
    twice(1)(maybe!).«curried»size()
    defer { maybe?.«deferred»following() }
    do { try print("\\(maybe!.«interpolated»size())") } catch { maybe?.«caught»following() }
    var made: Order { maybe! }
    made.«local_getter»following()
    let list = [maybe!, Order.blank()]; list.last?.«literal_list»following()
    let table = ["a": Line()]; table["a"]?.«literal_table»size()
    list.forEach { order in order.lines.forEach { $0.«nested_closure»size() } }
    repeat { maybe?.«repeated»following() } while maybe!.«condition»size() > 0
    withUnsafePointer(to: list[0]) { $0.pointee.«pointee»following() }
    let sum = maybe!.«left»size() + list[0].«right»size() * 2
    list.map(\\.lines).flatMap { $0 }.first?.«flat»size()
    let (first, _) = list.lazy.map { ($0, 1) }.first!; first.«lazy»following()
    [list, list].joined().first?.«joined»following()
    list.max(by: { $0.size() < $1.size() })?.«greatest»following()
    list[0...].first?.«sliced»following(); list.indices.forEach { list[$0].«by_index»following() }
    list.reversed().dropFirst().prefix(2).first?.«chained»following()
    if let o = maybe, o.«same_condition»size() > 0, case let n = o.first { n.«case_let»size() }
}
""")
    wrong = {k: v for k, v in found.items() if v not in ("Order.following", "Line.size")}
    assert wrong == {
        "from_a_generic_base": "Node.take", "own_type": "Bank.open",
        "type_of": "Bank.open", "interpolated": "Order.size", "condition": "Order.size",
        "left": "Order.size", "right": "Order.size", "same_condition": "Order.size",
    }


def test_files_and_modules_are_kept_apart(tmp_path: Path) -> None:
    files = {
        "Package.swift": """
import PackageDescription
let package = Package(name: "P", targets: [
    .target(name: "Core"), .target(name: "Other"),
    .target(name: "App", dependencies: ["Core"]),
])
""",
        "Sources/Core/Item.swift": """
public struct Item { public init() {} ; public func size() -> Int { 0 } ; func hidden() {} }
private func helper() {}
fileprivate extension Item { func quiet() {} }
public func shared() -> Item { «own_private»helper(); return Item() }
""",
        "Sources/Core/More.swift": """
private func helper() {}
extension Item { public func more() { «private_of_the_file»helper(); self.«private_elsewhere»quiet() } }
""",
        "Sources/Other/Item.swift": """
struct Item { func size() -> Int { 1 } }
func use(_ i: Item) { i.«own_module»size() }
func shared() {}
""",
        "Sources/App/Main.swift": """
import Core
func run() {
    Item().«imported»size(); «imported_function»shared().«its_result»more()
    Core.«qualified»shared(); Core.Item().«qualified_type»size()
}
""",
    }
    parsed = _parsed(tmp_path, files)
    resolver = _resolver(tmp_path, parsed)
    found = {}
    for path, text in files.items():
        for mark in _MARK.finditer(text):
            at = len(_MARK.sub("", text[: mark.start()]).encode())
            answer = resolver._engine_for(path).answers(path)[at]
            found[mark[1]] = answer.symbols[0].removeprefix("Sources/") if answer.symbols else None
    assert found == {
        "own_private": "Core/Item.swift::helper",
        "private_of_the_file": "Core/More.swift::helper", "private_elsewhere": None,
        "own_module": "Other/Item.swift::Item::size", "imported": "Core/Item.swift::Item::size",
        "imported_function": "Core/Item.swift::shared", "its_result": "Core/More.swift::Item::more",
        "qualified": "Core/Item.swift::shared", "qualified_type": "Core/Item.swift::Item::size",
    }


def test_an_alias_inside_a_type_hides_nothing_outside_it(tmp_path: Path) -> None:
    found = _ask(tmp_path, {
        "A.swift": "class View { init() {} ; func draw() {} }\n"
        "class Config { init(q: Int) {} ; func load() {} }\n",
        "B.swift": "struct Other { typealias View = Int\n typealias Config = String }\n",
        "C.swift": """
class Sub: Config {
    init() { super.«above»init(q: 1) }
    func go() { «inherited»load(); «made»View().«on_made»draw() }
    func again() { let x = type(of: self).«of_self»init(); x.«on_again»load() }
}
struct Plain {
    init(a: Int) {}
    init() { self.«delegates»init(a: 1) }
    static func make() -> Plain { .«dot»init(a: 1) }
    static func bare() -> Plain { «bare»init(a: 1) }
}
class Orphan: UIView { init(z: Int) { super.«outside»init(frame: z) } }
""",
    })
    assert found == {
        "above": "Config", "inherited": "Config.load", "made": "View", "on_made": "View.draw",
        "of_self": "Sub", "on_again": "Config.load", "delegates": "Plain", "dot": "Plain",
        "bare": "?no_symbol", "outside": "outside",
    }


def test_static_and_instance_functions_and_bounded_extensions(one) -> None:
    found = one("""
enum Size: String { case small }
extension Array where Element: Equatable {
    func text(or other: Element? = nil) -> Int where Element: RawRepresentable { 1 }
    func text(or: Element? = nil) -> String { "" }
}
struct Table {
    func same<T: Collection>(_ a: String, _ b: T) -> Bool { false }
    static func same(_ a: String, _ b: String) -> Bool { true }
    func held(_ a: String) -> Bool { «instance»same(a, a) }
    static func shared(_ a: String) -> Bool { «static»same(a, a) }
}
func go(names: [String], sizes: [Size]) {
    names.«plain»text(or: "a")
    sizes.«raw»text(or: .small)
}
""")
    assert found == {
        "instance": "Table.same#2(_:String,_:T)", "static": "Table.same#2(_:String,_:String)",
        "plain": "Array.text#1~2", "raw": "Array.text#1",
    }


def test_literals_and_outside_protocols(one) -> None:
    found = one("""
import Foundation
protocol Hasher {
    func hash<P>(_ p: P) -> [UInt8] where P: DataProtocol
}
extension Hasher {
    func hash(_ p: String) -> String { _ = self.«bytes»hash([UInt8](p.utf8)); return "" }
}
struct Head { static func named(_ a: String) -> Head { Head() } }
struct Heads: ExpressibleByDictionaryLiteral, ExpressibleByArrayLiteral {
    init(arrayLiteral elements: Head...) {}
    init(dictionaryLiteral elements: (String, Head)...) {}
    subscript(n: String) -> String? { nil }
    func go() {
        let a: Heads = [.«item»named("x")]
        let b: Heads = ["a": .«value»named("x")]
        a.«of_items»go(); b.«of_pairs»go()
    }
}
""")
    assert found == {
        "bytes": "Hasher.hash#1(_:P)", "item": "Head.named", "value": "Head.named",
        "of_items": "Heads.go", "of_pairs": "Heads.go",
    }


def test_the_stub_of_the_library_is_read_in_full() -> None:
    from repowise.core.ingestion.type_engine.languages.swift import frontend

    stub = Path(frontend.__file__).parents[2] / "stubs" / "swift.swift"
    info = FileInfo(
        path="swift.swift", abs_path=str(stub), language="swift", size_bytes=1, git_hash="",
        last_modified=datetime.now(), is_test=False, is_config=False, is_api_contract=False,
        is_entry_point=False,
    )
    assert not ASTParser().parse_file(info, stub.read_bytes()).parse_errors


def test_an_outside_type_is_what_the_repo_extends_it_to(one) -> None:
    found = one("""
import Foundation
protocol Located { func place() -> URL }
extension Located { func open() {} }
extension URL: Located { func place() -> URL { self } }
struct Session {
    func get(_ at: any Located, tries: Int? = nil) {}
    func get(_ text: String) {}
    func go(at: URL) { «converted»get(at); at.«of_protocol»open(); at.«own»place().«chained»open() }
}
""")
    assert found == {
        "converted": "Session.get#2", "of_protocol": "Located.open", "own": "URL.place",
        "chained": "Located.open",
    }


def test_what_test_libraries_hand_back(one) -> None:
    found = one("""
import Testing
import XCTest
struct Line: Equatable { func size() -> Int { 0 } ; static func made() -> Line { Line() } }
func check(line: Line?, other: Line) throws {
    try XCTUnwrap(line).«unwrapped»size()
    XCTAssertEqual(other, .«expected»made())
    let there = try #require(line)
    there.«required»size()
    #expect(other.«in_macro»size() == 1)
}
""")
    assert found == {
        "unwrapped": "Line.size", "expected": "Line.made", "required": "Line.size",
        "in_macro": "Line.size",
    }


def test_words_the_grammar_cannot_read_stay_in_a_signature(tmp_path: Path) -> None:
    parsed = _parsed(tmp_path, {"M.swift": """
struct A {
    @_lifetime(borrow a)
    func run(_ a: @escaping @Sendable (Int) -> Void, b: __owned String) -> Int { 1 }
}
"""})
    run = next(s for s in parsed["M.swift"].symbols if s.name == "run")
    assert run.signature == (
        "function run(_ a: @escaping @Sendable (Int) -> Void, b: __owned String) -> Int"
    )
    assert run.decorators == ["@_lifetime(borrow a)"]


@pytest.mark.parametrize(
    ("value", "other"),
    [
        ("d.values", "[Int]"),
        ("d.keys", "Set<String>"),
        ("aa.joined()", "[Int]"),
        ("sq.dropFirst()", "[Int]"),
        ("sq.prefix(2)", "[Int]"),
        ("u.utf16", "[UInt16]"),
        ("sub.utf16", "String.UTF16View"),
        ("stride(from: 0, through: 3, by: 1)", "StrideTo<Int>"),
        ("s.indices", "[String.Index]"),
    ],
)
def test_a_view_is_a_type_of_its_own(one, value: str, other: str) -> None:
    found = one(f"""
struct Log {{
    func record(_ x: {other}) {{}}
    func record(_ x: Any) {{}}
    func run(_ d: [String: Int], _ aa: [[Int]], _ sq: AnySequence<Int>, _ u: Unicode.Scalar,
             _ s: String, _ sub: Substring, _ same: {other}) {{
        «view»record({value})
        «same»record(same)
    }}
}}
""")
    assert found["view"].endswith("(_:Any)")
    assert not found["same"].endswith("(_:Any)")


def test_a_chain_goes_on_through_a_view(one) -> None:
    found = one("""
struct Item: Hashable { func size() -> Int { 0 } }
func run(_ d: [Item: Item], _ nested: [[Item]], _ sq: AnySequence<Item>, _ s: String) {
    d.values.first!.«value»size()
    d.keys.first!.«key»size()
    d.values.filter { $0.«inside»size() > 1 }.first!.«filtered»size()
    Array(d.keys)[0].«listed»size()
    for item in nested.joined() { item.«joined»size() }
    for item in sq.dropFirst() { item.«dropped»size() }
    d.mapValues { [$0] }.values.first![0].«mapped»size()
    for item in Set(d.keys).union(d.values) { item.«united»size() }
}
""")
    assert set(found.values()) == {"Item.size"}, found


def test_each_link_of_a_chain_is_looked_at_a_few_times(monkeypatch: pytest.MonkeyPatch) -> None:
    class Counted(frozenset):
        asked = 0

        def __contains__(self, kind: object) -> bool:
            Counted.asked += 1
            return super().__contains__(kind)

    monkeypatch.setattr(swift_body, "_LINKS", Counted(swift_body._LINKS))

    def asked(calls: int) -> int:
        text = "func run(_ b: B) { _ = b" + ".step()" * calls + " }\n"
        info = FileInfo(
            path="a.swift", abs_path="a.swift", language="swift", size_bytes=len(text), git_hash="",
            last_modified=datetime.now(), is_test=False, is_config=False, is_api_contract=False,
            is_entry_point=False,
        )
        Counted.asked = 0
        ASTParser().parse_file(info, text.encode())
        return Counted.asked

    assert 0 < asked(160) < 5 * asked(40)


def test_letting_ancestors_go_changes_no_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = {
        "A.swift": "protocol P { associatedtype T; func top() -> T }\n"
        "extension P { func more() -> T { «top»top() } }\n"
        "class Base<T>: P { func top() -> T { fatalError() } }\n"
        "class Mid<T>: Base<[T]> {}\nclass Leaf: Mid<Item> {}\nstruct Item { func end() {} }\n"
        "class Ring: Ring2 {}\nclass Ring2: Ring { func around() {} }\n",
        "B.swift": "func b(l: Leaf, r: Ring) { l.«b1»more()[0].«b2»end(); r.«b3»around() }\n",
        "C.swift": "func c(l: Leaf, r: Ring) { l.«c1»top()[0].«c2»end(); r.«c3»around() }\n",
    }
    kept = _ask(tmp_path, files)
    monkeypatch.setattr(index, "_KEPT_ANCESTORS", 0)
    assert _ask(tmp_path, files) == kept
    assert (kept["b2"], kept["c2"]) == ("Item.end", "Item.end")
    parsed = _parsed(tmp_path, files)
    engine = _resolver(tmp_path, parsed)._engine_for("B.swift")
    for path in files:
        engine.answers(path)
        assert not engine.index._lines
    cyclic = engine.index._answers._cyclic
    assert {key for key in engine.index._answers.settled if key[0] == "supers"} <= cyclic
