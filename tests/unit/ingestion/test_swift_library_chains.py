"""Swift: methods a repository adds to Combine, to layout constraints and to a URL's text."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.unit.ingestion.test_swift_type_engine import _ask


@pytest.fixture
def one(tmp_path: Path):
    return lambda text: _ask(tmp_path, {"M.swift": text})


_COMBINE = """
class Page { func turn() {} }
extension Publisher { func single() async throws -> Output { fatalError() } }
extension AnyCancellable { func keep() {} }
func get() -> AnyPublisher<Page, Error> { fatalError() }
"""


@pytest.mark.parametrize("chain", [
    "get()",
    "get().map { $0 }.receive(on: queue)",
    "get().map { [$0] }.compactMap { $0.first }.removeDuplicates()",
    "get().flatMap { _ in get() }.debounce(for: 1, scheduler: queue).eraseToAnyPublisher()",
    "get().mapError { $0 }.catch { _ in get() }",
    "CurrentValueSubject<Page, Never>(Page()).filter { _ in true }",
])
def test_a_method_added_to_every_publisher_is_found_behind_its_operators(one, chain: str) -> None:
    assert one(_COMBINE + f"""
func run() async throws {{
    try await {chain}.«added»single().«value»turn()
    {chain}.sink(receiveCompletion: {{ _ in }}, receiveValue: {{ $0.«sunk»turn() }}).«held»keep()
}}
""") == {
        "added": "Publisher.single", "value": "Page.turn", "sunk": "Page.turn",
        "held": "AnyCancellable.keep",
    }


def test_two_publishers_give_the_values_of_both(one) -> None:
    assert one(_COMBINE + """
class Book { func open() {} }
func run(books: PassthroughSubject<Book, Error>, last: CurrentValueSubject<Page, Never>) {
    get().combineLatest(books).sink { page, book in page.«page»turn(); book.«book»open() }
    last.value.«now»turn()
}
""") == {"page": "Page.turn", "book": "Book.open", "now": "Page.turn"}


_JOINED = """
class Page { func turn() {} }
class Slip: Error { func tell() {} }
class Own { func hit() {} }
func get() -> AnyPublisher<Page, Slip> { fatalError() }
func sure() -> AnyPublisher<Page, Never> { fatalError() }
func other() -> PassthroughSubject<Page, Slip> { fatalError() }
"""


@pytest.mark.parametrize(("kind", "chain"), [
    ("Map", "get().map { $0 }.map { $0 }"),
    ("TryMap", "get().map { $0 }.tryMap { $0 }.map { $0 }"),
    ("CompactMap", "get().compactMap { $0 }.map { $0 }.compactMap { $0 }"),
    ("Filter", "get().filter { _ in true }.filter { _ in true }"),
    ("SetFailureType", "sure().setFailureType(to: Slip.self).setFailureType(to: Slip.self)"),
    ("MergeMany", "get().merge(with: get()).merge(with: get())"),
    ("SwitchToLatest", "get().map { _ in get() }.switchToLatest()"),
    ("Merge", "get().merge(with: other())"),
    ("Merge4", "get().merge(with: other()).merge(with: other()).merge(with: get())"),
])
def test_an_operator_joins_with_the_same_one_before_it(one, kind: str, chain: str) -> None:
    joined = "" if kind in ("SwitchToLatest", "Merge", "Merge4") else f"{chain}.up().only().«up»turn()"
    found = one(_JOINED + f"""
extension AnyPublisher {{ func only() -> Output {{ fatalError() }} }}
extension Publishers.{kind} {{
    func own() -> Own {{ Own() }}
    func up() -> Upstream {{ fatalError() }}
}}
func run() {{
    {chain}.«kind»own().«it»hit()
    {joined}
}}
""")
    assert found == {"kind": f"Publishers.{kind}.own", "it": "Own.hit"} | ({"up": "Page.turn"} if joined else {})


@pytest.mark.parametrize("chain", [
    "sure().flatMap { _ in get() }", "sure().map { _ in get() }.switchToLatest()",
    "get().flatMap { _ in get() }", "get().map { _ in get() }.switchToLatest()",
])
def test_a_publisher_that_never_fails_takes_the_failure_of_the_inner_one(one, chain: str) -> None:
    assert one(_JOINED + f"""
func run() {{ {chain}.catch {{ slip in slip.«slip»tell(); return get() }}.sink {{ $0.«page»turn() }} }}
""") == {"slip": "Slip.tell", "page": "Page.turn"}


def test_what_combine_says_its_classes_are(one) -> None:
    assert one("""
class A { func a() {} } ; class B { func b() {} }
extension Subject { func push() {} }
extension Cancellable { func drop() {} }
func add(_ c: Cancellable) -> A { A() }
func add(_ c: any Subject) -> A { A() }
func add(_ c: Any) -> B { B() }
func run(c: AnyCancellable, p: PassthroughSubject<Int, Never>, v: CurrentValueSubject<Int, Never>) {
    add(c).«held»a(); add(p).«passes»a(); add(v).«keeps»a(); p.«push»push(); c.«drop»drop()
}
""") == {
        "held": "A.a", "passes": "A.a", "keeps": "A.a",
        "push": "Subject.push", "drop": "Cancellable.drop",
    }


def test_a_type_of_the_repository_goes_before_the_one_of_combine(one) -> None:
    assert one("""
class Page { func turn() {} }
class Book { func turn() {} }
class AnyCancellable { func keep() {} }
struct AnyPublisher<Output, Failure> {
    func map(_ f: (Output) -> Output) -> Book { Book() }
    func sink(receiveValue: (Output) -> Void) -> Page { Page() }
}
func run(own: AnyPublisher<Page, Error>) {
    own.map { $0 }.«map»turn()
    own.sink { $0.«value»turn() }.«sink»turn()
}
""") == {"map": "Book.turn", "value": "Page.turn", "sink": "Page.turn"}


_LAYOUT = """
extension NSLayoutConstraint { func ranked(_ p: Float) -> Self { self } }
class Card: UIView { let title = UILabel() ; let list = UIScrollView() }
"""


@pytest.mark.parametrize("made", [
    "card.widthAnchor.constraint(equalToConstant: 3)",
    "card.title.topAnchor.constraint(equalTo: card.bottomAnchor, constant: 3)",
    "card.safeAreaLayoutGuide.leadingAnchor.constraint(equalTo: card.leadingAnchor)",
    "card.list.contentLayoutGuide.heightAnchor.constraint(greaterThanOrEqualToConstant: 1)",
    "card.title.firstBaselineAnchor.constraint(equalTo: card.topAnchor)",
])
def test_an_anchor_gives_a_constraint(one, made: str) -> None:
    assert one(_LAYOUT + f"func run(card: Card) {{ {made}.«it»ranked(1).«again»ranked(2) }}") == {
        "it": "NSLayoutConstraint.ranked", "again": "NSLayoutConstraint.ranked",
    }


def test_only_an_anchor_of_a_view_gives_a_constraint(one) -> None:
    found = one(_LAYOUT + """
class Rope { func pull() {} }
class Boat { let topAnchor = Rope() ; func constraint(equalToConstant: Int) -> Rope { Rope() } }
func run(boat: Boat) {
    boat.topAnchor.«own»pull(); boat.constraint(equalToConstant: 1).«same»pull()
}
""")
    assert found == {"own": "Rope.pull", "same": "Rope.pull"}


@pytest.mark.parametrize("text", [
    "url.path", "url.path(percentEncoded: false)", "url.path()", "url.absoluteString",
    "url.lastPathComponent", "url.deletingLastPathComponent().path(percentEncoded: false)",
])
def test_the_parts_of_a_url_are_texts(one, text: str) -> None:
    assert one(f"""
extension String {{ func quoted() -> String {{ self }} }}
func run(url: URL) {{ {text}.«it»quoted() }}
""") == {"it": "String.quoted"}


def test_a_url_of_the_repository_has_its_own_parts(one) -> None:
    assert one("""
class Route { func quoted() {} }
extension String { func quoted() -> String { self } }
struct URL { let path: Route ; func path(percentEncoded: Bool) -> Route { path } }
func run(url: URL) { url.path.«part»quoted(); url.path(percentEncoded: false).«method»quoted() }
""") == {"part": "Route.quoted", "method": "Route.quoted"}
