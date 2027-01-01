"""Which declarations a Swift file sees: those of its modules, of the bodies around it, and
what other languages hand to it."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from repowise.core.ingestion.lang_helpers.source_prep import prepare_swift_source
from repowise.core.ingestion.type_engine.values import Hit
from tests.unit._timing import assert_linear_growth
from tests.unit.ingestion.test_swift_type_engine import _ask, _parsed, _resolver

_API = "@interface Api : NSObject\n- (void)fetch:(int)x then:(int)y;\n- (void)go;\n@end\n"
_API_BODY = "@implementation Api\n- (void)fetch:(int)x then:(int)y { }\n- (void)go { }\n@end\n"


@pytest.fixture
def one(tmp_path: Path):
    return lambda text: _ask(tmp_path, {"M.swift": text})


def _write(root: Path, path: str, text: str) -> None:
    (root / path).parent.mkdir(parents=True, exist_ok=True)
    (root / path).write_text(text, encoding="utf-8")


# -- Other languages ---------------------------------------------------------


def test_a_name_alone_reaches_no_other_language(tmp_path: Path) -> None:
    found = _ask(tmp_path, {
        "ios/App.swift": """
import SwiftUI
func run() { «c»sqrt(2); «kotlin»Text("a"); «kotlin_function»Divider(); «objc»Api(); «sleep»usleep(3) }
""",
        "vendor/math.c": "double sqrt(double a) { return a; }\nint usleep(int a) { return a; }\n",
        "vendor/math.h": "double sqrt(double a);\nint usleep(int a);\n",
        "android/src/main/java/x/Ui.kt": "package x\n\nclass Text(val a: String) {\n}\n\nfun Divider() {\n}\n",
        "other/Api.h": _API, "other/Api.m": _API_BODY,
    })
    assert found == dict.fromkeys(("c", "kotlin", "kotlin_function", "objc", "sleep"), "outside")


def test_a_target_of_c_shows_its_headers(tmp_path: Path) -> None:
    found = _ask(tmp_path, {
        "Package.swift": 'let package = Package(name: "P", targets: [.target(name: "CSum"), .target(name: "App")])\n',
        "Sources/App/Use.swift": """
import CSum
func size() -> Int { 0 }
func run() {
    var n = 1
    «c_function»checksum(&n, 2); «included»deep(); «swift_first»size(); «hidden»internal_only(); «not_shown»inside()
}
""",
        "Sources/App/None.swift": "func other() { «not_imported»checksum(1, 2) }\n",
        "Sources/CSum/include/sum.h": '#include "deep.h"\nint checksum(int *a, int b);\nint size(void);\n',
        "Sources/CSum/include/deep.h": "int deep(void);\n",
        "Sources/CSum/private.h": "int inside(void);\n",
        "Sources/CSum/sum.c": "int checksum(int *a, int b) { return 1; }\nint deep(void) { return 1; }\n"
        "int inside(void) { return 1; }\nstatic int internal_only(void) { return 1; }\n",
    })
    assert found == {
        "c_function": "checksum", "included": "deep", "swift_first": "size", "hidden": "outside",
        "not_shown": "outside", "not_imported": "?name",
    }


def test_a_function_of_c_is_that_of_the_imported_target(tmp_path: Path) -> None:
    files = {
        "Package.swift": 'let package = Package(name: "P", targets: [.target(name: "Kit"), .target(name: "App")])\n',
        "Sources/App/Use.swift": "import Kit\nfunc run() { «own»ping(); «two»pong(); «elsewhere»far() }\n",
        "Sources/Kit/include/Kit.h": "int ping(void);\nint pong(void);\nint far(void);\n",
        "Sources/Kit/a.c": "int ping(void) { return 1; }\nint pong(void) { return 1; }\n",
        "Sources/Kit/b.c": "int pong(void) { return 2; }\n",
        "Other/Other.h": "int ping(void);\n",
        "Other/b.c": "int ping(void) { return 2; }\nint pong(void) { return 3; }\nint far(void) { return 3; }\n",
    }
    assert _ask(tmp_path, files) == {"own": "ping", "two": "?overload", "elsewhere": "far"}
    ids = _resolver(tmp_path, _parsed(tmp_path, {p: re.sub("«.*?»", "", t) for p, t in files.items()}))
    held = {s for a in ids._engine_for("Sources/App/Use.swift").answers("Sources/App/Use.swift").values() for s in a.symbols}
    assert held == {"Sources/Kit/a.c::ping", "Other/b.c::far"}


def test_a_module_map_names_the_headers_of_a_module(tmp_path: Path) -> None:
    _write(tmp_path, "lib/module.modulemap", """
// module Wrong { header "zip.h" }
module CZip [system] {
    header "zip.h"
    module Inner { header "more.h" }
    export *
}
""")
    found = _ask(tmp_path, {
        "App/Use.swift": "import CZip\nfunc run() { «shown»zip_open(); «inner»zip_more(); «other»zip_hidden() }\n",
        "App/Wrong.swift": "import Wrong\nfunc go() { «commented»zip_open() }\n",
        "lib/zip.h": "int zip_open(void);\n", "lib/more.h": "int zip_more(void);\n",
        "lib/hidden.h": "int zip_hidden(void);\n",
    })
    assert found == {"shown": "zip_open", "inner": "zip_more", "other": "outside", "commented": "?name"}


@pytest.mark.parametrize("named", [True, False])
def test_a_bridging_header_shows_what_it_includes(tmp_path: Path, named: bool) -> None:
    header = "App/Support/Shown.h" if named else "App/App-Bridging-Header.h"
    if named:
        _write(tmp_path, "App.xcodeproj/project.pbxproj", f'SWIFT_OBJC_BRIDGING_HEADER = "$(SRCROOT)/{header}";\n')
    found = _ask(tmp_path, {
        "App/Use.swift": """
func run() {
    let api = Api(); api.«objc»go(); api.«selector»fetch(1, then: 2); «objc_class»Api(); «not_included»Other()
}
""",
        header: '#import <UIKit/UIKit.h>\n#import "Api.h"\n',
        "App/Net/Api.h": _API, "App/Net/Api.m": _API_BODY,
        "App/Net/Other.h": "@interface Other : NSObject\n@end\n",
    })
    assert found == {
        "objc": "Api.go", "selector": "Api.fetch:then:", "objc_class": "Api", "not_included": "outside",
    }


def test_a_framework_shows_what_its_own_header_lists(tmp_path: Path) -> None:
    found = _ask(tmp_path, {
        "Kit/Kit.h": "#import <Kit/Api.h>\n", "Kit/Net/Api.h": _API, "Kit/Net/Api.m": _API_BODY,
        "Kit/More.swift": "func more() { «own»Api() }\n",
        "App/Use.swift": "import Kit\nfunc run() { «imported»Api() }\n",
        "App/None.swift": "func other() { «not_imported»Api() }\n",
    })
    assert found == {"own": "Api", "imported": "Api", "not_imported": "outside"}


def test_a_kotlin_framework_is_seen_where_it_is_imported(tmp_path: Path) -> None:
    _write(tmp_path, "shared/build.gradle", 'kotlin { ios { binaries.framework { baseName = "Shared" } } }\n')
    clock = "package b\n\nclass Clock {\n    fun tick(): Int = 1\n}\n\nfun now(): Int = 1\n"
    found = _ask(tmp_path, {
        "ios/Use.swift": "import Shared\nfunc run() { let c = Clock(); c.«kotlin»tick(); ClockKt.«of_file»now(); «bare»now() }\n",
        "ios/None.swift": "func other() { «not_imported»Clock() }\n",
        "shared/src/commonMain/kotlin/b/Clock.kt": clock,
    })
    assert found["kotlin"].endswith("tick")
    assert found["of_file"] == "now"
    assert {found["bare"], found["not_imported"]} <= {"outside", "?name"}


@pytest.mark.parametrize(
    ("script", "seen"),
    [
        ('plugins { id "java" }', False),
        ('jar { baseName = "Shared" }', False),
        ("kotlin { iosArm64 { binaries { framework { } } } }", True),
        ("kotlin { cocoapods { summary = 'x' } }", True),
        ("kotlin { iosArm64 { binaries.framework { baseName = nameOf(project) } } }", False),
    ],
)
def test_only_a_declared_framework_shows_its_kotlin(tmp_path: Path, script: str, seen: bool) -> None:
    _write(tmp_path, "Shared/build.gradle", f"{script}\n")
    found = _ask(tmp_path, {
        "ios/Use.swift": "import Shared\nfunc run() { «main»Clock(); «test»Fake() }\n",
        "Shared/src/commonMain/kotlin/Clock.kt": "class Clock {\n}\n",
        "Shared/src/commonTest/kotlin/Fake.kt": "class Fake {\n}\n",
        "Shared/src/iosTest/kotlin/Fake.kt": "class Fake {\n}\n",
    })
    assert (found["main"] == "Clock") is seen
    assert found["test"] == "outside"


# -- Modules -----------------------------------------------------------------


def _two_packages() -> dict[str, str]:
    files: dict[str, str] = {}
    for p in ("one", "two"):
        files |= {
            f"{p}/Package.swift": 'let package = Package(name: "P", targets: [.target(name: "Core"), .target(name: "App")])\n',
            f"{p}/Sources/Core/Core.swift": "public struct T { public init() {}\n public func f() {} }\npublic func help() {}\n",
            f"{p}/Sources/App/main.swift": "import Core\nfunc go(t: T) { t.f(); help(); T() }\n",
        }
    return files


def test_a_target_is_that_of_its_own_manifest_in_any_order(tmp_path: Path) -> None:
    files = _two_packages()
    parsed = _parsed(tmp_path, files)
    for order in (list(parsed), list(reversed(parsed))):
        resolver = _resolver(tmp_path, {path: parsed[path] for path in order})
        for p in ("one", "two"):
            path = f"{p}/Sources/App/main.swift"
            symbols = [s for a in resolver._engine_for(path).answers(path).values() for s in a.symbols]
            assert len(symbols) == 3
            assert all(s.startswith(f"{p}/Sources/Core/") for s in symbols), (order, symbols)


def test_a_package_takes_a_module_from_one_it_depends_on(tmp_path: Path) -> None:
    files = {k: v for k, v in _two_packages().items() if k != "two/Sources/Core/Core.swift"}
    files["two/Package.swift"] = (
        'let package = Package(name: "Two", dependencies: [.package(path: "../far/three")], '
        'targets: [.target(name: "App")])\n'
    )
    files["far/three/Package.swift"] = 'let package = Package(name: "Three", targets: [.target(name: "Core")])\n'
    files["far/three/Sources/Core/Core.swift"] = files["one/Sources/Core/Core.swift"]
    parsed = _parsed(tmp_path, files)
    path = "two/Sources/App/main.swift"
    answers = _resolver(tmp_path, parsed)._engine_for(path).answers(path).values()
    assert {s.partition("::")[0] for a in answers for s in a.symbols} == {"far/three/Sources/Core/Core.swift"}


def test_another_module_sees_what_is_public(tmp_path: Path) -> None:
    lines = "import Core\nfunc go(k: K) {{ k.«{0}»hid(); k.«{0}_open»open() }}\n"
    found = _ask(tmp_path, {
        "Package.swift": 'let package = Package(name: "P", targets: [.target(name: "Core"), .target(name: "App"), '
        '.testTarget(name: "CoreTests")])\n',
        "Sources/Core/K.swift": "public struct K {\n func hid() {}\n public func hid(_ a: Int = 0) {}\n}\n"
        "public extension K { func open() {} }\n",
        "Sources/App/Use.swift": lines.format("other"),
        "Tests/CoreTests/Use.swift": "@testable " + lines.format("test"),
    })
    assert found == {
        "other": "K.hid#1", "other_open": "K.open", "test": "K.hid#0", "test_open": "K.open",
    }


# -- Types inside bodies -----------------------------------------------------


def test_a_type_of_a_body_is_seen_in_that_body_alone(tmp_path: Path) -> None:
    found = _ask(tmp_path, {
        "A.swift": """
class Base { func save() {} }
func demo() {
    struct User { func own() { User().«inside_itself»save() } }
    User().«shadowed»save()
}
func twice() {
    do { class Mock: Base {} }
    class Mock: Base {}
    class Held { func go() { Mock().«around»save() } }
}
class Mock { func save() {} }
func later(m: Mock) { m.«after»save() }
""",
        "User.swift": "class User { func save() {} }\n",
        "Svc.swift": "\n" * 20 + "class Svc { func go(u: User) { u.«elsewhere»save() } }\n",
    })
    assert found["elsewhere"] == "User.save"
    assert found["after"] == "Mock.save"
    # The one of the body has no such function, and there the other one is not meant.
    assert "User.save" not in (found["shadowed"], found["inside_itself"])
    assert found["around"] != "Mock.save"


# -- What operators, defaults and literals give ------------------------------


def test_an_operator_gives_what_the_repo_declares(one) -> None:
    found = one("""
struct Span { func f() {} }
struct Text { func f() {} }
struct Time {
    func f() {}
    static func now() -> Time { Time() }
    static func - (a: Time, b: Time) -> Span { Span() }
    static func == (a: Time, b: Int) -> Text { Text() }
    static prefix func ! (a: Time) -> Span { Span() }
}
func ~> (a: Time, b: Time) -> Text { Text() }
func && (a: Text, b: Text) -> Span { Span() }
func take(_ s: Span) {}
func take(_ t: Time) {}
func take(_ b: Bool) {}
func go(start: Time, n: Int, who: Unknown) {
    (Time.now() - start).«minus»f(); (start == 1).«equal»f(); (!start).«prefix»f(); (start ~> start).«own»f()
    «argument»take(start - start); «library»take(n == 1); «mixed»take(n - 1 == 2 && n < 3)
    (start == 1 && start == 2).«joined»f(); (who - who).«unknown»f()
}
""")
    assert found == {
        "minus": "Span.f", "equal": "Text.f", "prefix": "Span.f", "own": "Text.f",
        "argument": "take#1(_:Span)", "library": "take#1(_:Bool)", "mixed": "take#1(_:Bool)",
        "joined": "Span.f", "unknown": "outside",
    }


def test_a_range_operator_of_the_repo_gives_what_it_declares(one) -> None:
    assert one("""
struct B { func f() {} }
struct C { func f() {} }
struct T {
    static func ... (a: T, b: T) -> B { B() }
    static func ..<(a: T, b: T) -> C { C() }
    static prefix func ...(a: T) -> C { C() }
}
// func ... (
func go(t: T, a: [B]) {
    (t ... t).«closed»f(); (t ..< t).«open»f(); (...t).«prefix»f()
    for x in 0 ..< 3 { x.«library»f() }
    a[1...].first?.«from»f(); let s = "func ... ("; s.«text»f()
}
""") == {
        "closed": "B.f", "open": "C.f", "prefix": "C.f", "library": "outside", "from": "B.f", "text": "outside",
    }


def test_a_type_of_a_block_hides_nothing_behind_it(one) -> None:
    found = one("""
struct A { func f() {} }
struct Z { func f() {} }
func go() {
    do { struct A { }; struct Own { func f() {} }; Own().«own»f() }
    A().«behind»f()
    struct Z { func g() {} }
    if true { Z().«hidden»f() }
}
func other() { A().«elsewhere»f() }
""")
    assert found["elsewhere"] == "A.f"
    assert found["behind"].startswith("?")
    assert found["own"] == "?no_symbol"
    assert found["hidden"] in ("outside", "?member")


def test_a_default_runs_where_a_type_has_no_own(tmp_path: Path) -> None:
    found = _ask(tmp_path, {
        "P.swift": "protocol P { func r(); func q() }\n",
        "E.swift": "extension P { func r() {} }\n",
        "B.swift": """
struct B: P { func q() {} }
func go(b: B, any: P) { b.«default»r(); b.«own»q(); any.«required»q() }
""",
    })
    assert found == {"default": "P.r", "own": "B.q", "required": "P.q"}
    parsed = _parsed(tmp_path, {
        "P.swift": "protocol P { func r() }\n", "E.swift": "extension P { func r() {} }\n",
        "B.swift": "struct B: P {}\nfunc go(b: B) { b.r() }\n",
    })
    answers = _resolver(tmp_path, parsed)._engine_for("B.swift").answers("B.swift").values()
    assert [s.partition("::")[0] for a in answers for s in a.symbols] == ["E.swift"]


def test_the_written_result_of_a_closure_counts(one) -> None:
    found = one("""
class S { func f() {} }
class X: S { override func f() {} ; func only() {} }
func go() {
    let one = { () -> S in X() }
    let more = { (n: Int) -> S in print(n); return X() }
    one().«single»f(); more(1).«several»f()
}
""")
    assert found == {"single": "S.f", "several": "S.f"}


def test_the_library_types_are_what_they_are_known_to_be(one) -> None:
    found = one("""
extension Encodable { func toJSON() {} }
extension SetAlgebra { func toggled() {} }
extension Hashable { func hashed() {} }
struct Mine: Codable {}
func go(d: [String: Int], s: Set<Int>, o: Int?, when: Date) {
    d.«dictionary»toJSON(); [1].«array»toJSON(); "".«string»toJSON(); Mine().«own»toJSON()
    s.«set»toggled(); [1].«hashed»hashed(); when.«not_read»toJSON(); when.«nobody»timeInterval()
}
""")
    json = dict.fromkeys(("dictionary", "array", "string", "own"), "Encodable.toJSON")
    assert {k: v.rpartition(".")[2] for k, v in found.items() if k in json} == dict.fromkeys(json, "toJSON")
    assert found["set"].endswith("toggled") and found["hashed"].endswith("hashed")
    assert found["not_read"] == "?member"
    assert found["nobody"] == "outside"


def test_every_item_of_a_property_says_what_it_holds(one) -> None:
    found = one("""
class A { func f() {} }
class B: A { override func f() {} }
class C: A { override func f() {} }
let few = [B(), B(), B(), B(), B(), C()]
let alike = [B(), B(), B(), B(), B(), B()]
func go() { few[0].«mixed»f(); alike[0].«alike»f() }
""")
    assert found["alike"] == "B.f"
    assert found["mixed"] != "B.f"


# -- Size --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("one", "around"),
    [
        (" func put(_ a: T{i}) {{ put(a) }}\n", "struct S {{\n{all}}}\n"),
        (" static func put(_ a: T{i}) {{ S.put(a) }}\n", "struct S {{\n{all}}}\n"),
        (" init(_ a: T{i}) {{ S(a) }}\n", "struct S {{\n{all}}}\n"),
        ("func put(_ a: T{i}) {{ put(a) }}\n", "{all}"),
    ],
    ids=["method", "static", "init", "free"],
)
def test_a_large_overload_set_is_not_looked_through_for_every_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, one: str, around: str
) -> None:
    size = 200
    seen = []
    monkeypatch.setattr(Hit, "member", property(lambda hit: seen.append(1) or hit[0]))
    types = "".join(f"struct T{i} {{}}\n" for i in range(size))
    functions = around.format(all="".join(one.format(i=i) for i in range(size)))
    parsed = _parsed(tmp_path, {"M.swift": f"{types}{functions}"})
    answers = _resolver(tmp_path, parsed)._engine_for("M.swift").answers("M.swift")
    assert sum(len(a.symbols) == 1 for a in answers.values()) == size
    assert len(seen) <= 40 * size


def test_many_extensions_of_one_type_are_not_walked_for_every_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from repowise.core.ingestion.type_engine.index import Index

    size = 400
    asked = []
    own = Index.own
    monkeypatch.setattr(Index, "own", lambda self, info, name: asked.append(1) or own(self, info, name))
    text = "".join(f"extension S {{ func e{i}() {{ e{max(i - 1, 0)}() }} }}\n" for i in range(size))
    parsed = _parsed(tmp_path, {"M.swift": f"struct S {{}}\n{text}"})
    answers = _resolver(tmp_path, parsed)._engine_for("M.swift").answers("M.swift")
    assert sum(len(a.symbols) == 1 for a in answers.values()) == size
    assert len(asked) <= 20 * size


def test_an_open_comment_is_read_once() -> None:
    small, large = (b"// @Sendable\n" + b"/* a " * count for count in (10_000, 40_000))
    assert prepare_swift_source(large) == large
    assert_linear_growth(prepare_swift_source, small, large)


def test_a_shown_result_keeps_the_words_the_grammar_does_not_know(tmp_path: Path) -> None:
    parsed = _parsed(tmp_path, {"M.swift": "func make() -> @Sendable (Int) -> Void { { _ in } }\n"})
    assert parsed["M.swift"].symbols[0].signature == "function make() -> @Sendable (Int) -> Void"


def test_module_maps_gives_each_module_its_links_and_exposed_headers(tmp_path: Path) -> None:
    from repowise.core.ingestion.call_receiver_typing.swift_abroad import module_maps

    _write(tmp_path, "lib/module.modulemap", """
// module Wrong { link "commented" }
module CZip [system] {
    header "zip.h"
    link "zip_ffi"
    link framework "Security"
    module Inner {
        header "more.h"
        link "inner_ffi"
    }
    private header "hidden.h"
    export *
}
module Bare {
    header "bare.h"
}
""")
    parsed = _parsed(tmp_path, {
        "lib/zip.h": '#include "deep.h"\nint zip_open(void);\n',
        "lib/deep.h": "int zip_deep(void);\n",
        "lib/more.h": "int zip_more(void);\n",
        "lib/hidden.h": "int zip_hidden(void);\n",
        "lib/bare.h": "int bare(void);\n",
    })
    found = {m.name: m for m in module_maps(str(tmp_path), parsed)}
    assert set(found) == {"CZip", "Bare"}
    assert found["CZip"].path == "lib/module.modulemap"
    assert found["CZip"].links == ("zip_ffi", "inner_ffi")
    assert set(found["CZip"].headers) == {"lib/zip.h", "lib/deep.h", "lib/more.h"}
    assert found["Bare"].links == ()
    assert found["Bare"].headers == ("lib/bare.h",)
