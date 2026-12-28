"""Views of SwiftUI, and what repos add to the classes of Apple's frameworks."""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core.ingestion.lang_helpers.source_prep import prepare_swift_source
from tests.unit.ingestion.test_swift_type_engine import _ask, _parsed, _resolver


@pytest.fixture
def one(tmp_path: Path):
    return lambda text: _ask(tmp_path, {"M.swift": text})


def test_a_modifier_of_the_repo_belongs_to_what_is_a_view_wherever_the_code_is(one) -> None:
    found = one("""
import SwiftUI
extension View { func glow(_ a: Int) -> some View { self } }
extension Image { func full() -> some View { self } }
struct Card: View { var body: some View { Text("a").padding(2).«body»glow(1) } }
struct Bright: ViewModifier { func body(content: Content) -> some View { content.«content»glow(1) } }
struct Wide: ButtonStyle {
    func makeBody(configuration: Configuration) -> some View { configuration.label.«label»glow(1) }
}
class Model { func icon() -> some View { Image("a").resizable().«image»full().«of_repo»glow(1) } }
extension Shape { func drawn() -> some View { fill(.red).«shape»glow(1) } }
func free() -> some View { Card().«free»glow(1) }
""")
    assert found.pop("image") == "Image.full"
    assert set(found.values()) == {"View.glow"}


def test_an_unread_value_inside_a_view_is_no_view(one) -> None:
    assert one("""
import SwiftUI
extension View { func track(_ event: String) -> some View { self } }
struct Card: View {
    let handle: FileHandle
    func load() { handle.«stored»track("a"); Kit.main().«called»track("a") }
    func each() { withClient { c in c.«closure»track("a") } }
    var body: some View { Text("a") }
}
""") == {"stored": "?member", "called": "?member", "closure": "?receiver"}


def test_an_argument_of_a_view_is_not_the_one_repo_type_with_the_name(one) -> None:
    assert one("""
import SwiftUI
struct Motion { static func easeInOut(duration: Double) -> Motion { Motion() } }
extension UIImage { static func icon(named: Int) -> UIImage { UIImage() } }
struct Card: View { var body: some View { Text("a").animation(.«theirs»easeInOut(duration: 1), value: 1) } }
func show(l: UIImageView) { l.image = .«ours»icon(named: 1) }
""") == {"theirs": "?receiver", "ours": "UIImage.icon"}


def test_a_name_of_apple_is_theirs_only_with_their_labels(one) -> None:
    found = one("""
import SwiftUI
import UIKit
extension UIView { func animate(alpha: Double, duration: Double = 1) {} ; func show(animated: Bool = true) {} }
extension URLSession { func data(url: String, retries: Int = 3) {} }
extension View { func font(size: Int, weight: Int = 1) -> some View { self } }
extension UIViewController { func dismiss(animated: Bool, after: Double = 1) {} }
func go(v: UIView, s: URLSession, c: UIViewController) {
    v.«animate»animate(alpha: 1); v.«show»show(); s.«data»data(url: "a")
    _ = Text("a").«font»font(size: 3); c.«theirs»dismiss(animated: true)
}
""")
    assert found == {
        "animate": "UIView.animate", "show": "UIView.show", "data": "URLSession.data", "font": "View.font",
        "theirs": "?member",
    }


def test_the_parts_of_a_controller_have_their_own_classes(one) -> None:
    found = one("""
import UIKit
extension UIView { func glow() {} }
class Screen: UIViewController {
    func go() { view.«own»glow(); self.view.«selfs»glow(); view.superview?.«above»glow() }
}
""")
    assert set(found.values()) == {"UIView.glow"}


def test_a_type_with_a_name_of_apple_is_made_with_its_own_arguments(tmp_path: Path) -> None:
    targets = '.target(name: "App", dependencies: ["Models"]), .target(name: "Models")'
    found = _ask(tmp_path, {
        "Package.swift": f'let package = Package(name: "P", targets: [{targets}])\n',
        "Sources/Models/M.swift": """
public struct List { public init(id: String) {} }
public struct Label { let a: Int }
""",
        "Sources/App/A.swift": """
import SwiftUI
import Models
struct Path { init(a: Int) {} }
extension View { func env() -> some View { self } }
extension UIFont { func rounded() -> UIFont { self } }
struct Card: View {
    var body: some View { «theirs»List { Text("a") }.listStyle(.plain).«on_theirs»env() }
    func make() {
        «ours»List(id: "a"); «by_member»Label(a: 1); «own_module»Path(unread, more)
        UIFont.systemFont(ofSize: 1).«font»rounded()
    }
}
""",
    })
    assert found == {
        "theirs": "outside", "on_theirs": "View.env", "ours": "List", "by_member": "Label",
        "own_module": "Path", "font": "UIFont.rounded",
    }


def test_a_wrapper_gives_the_type_or_the_value_it_names(one) -> None:
    assert one("""
import SwiftUI
enum Kit { final class Theme { func use() {} } }
final class Router { func go() {} }
struct Holder { let router: Router }
extension EnvironmentValues { @Entry var holder = Holder(router: Router()) }
extension DependencyValues { var pool: Router { get { self[Key.self] } } }
struct Card: View {
    @Environment(Kit.Theme.self) private var theme
    @Environment(Kit.Theme.self) private var maybe: Kit.Theme?
    @Environment(\\.holder.router) private var router
    @Environment(\\.dismiss) var dismiss
    @Dependency(\\.pool) var pool
    func go() { theme.«type»use(); maybe?.«written»use(); router.«path»go(); pool.«other»go(); dismiss.«unread»go() }
}
""") == {
        "type": "Theme.use", "written": "Theme.use", "path": "Router.go", "other": "Router.go",
        "unread": "?receiver",
    }


def test_directives_in_the_middle_of_a_value_do_not_end_it(one) -> None:
    found = one("""
import SwiftUI
extension View { func glow() -> some View { self } ; func dim(_ a: Int) -> some View { self } }
struct Shade { static func make() -> Shade { Shade() } ; func deep() {} }
struct Card: View {
    var body: some View {
        Text("a")
            .padding()
            #if canImport(Kit)
                .«arm»glow()
            #endif
            .«behind»dim(1)
    }
    var both: some View {
        VStack { Text("b") }
        #if os(iOS)
            // for the phone
            .«first»glow()
            #if DEBUG
            .«inner»glow()
            #endif
        #else
            .«second»glow()
        #endif
    }
    func plain() {
        let a = Shade.make()
        #if os(iOS)
        a.«statement»deep()
        #endif
    }
}
""")
    assert found.pop("behind") == "View.dim"
    assert found.pop("statement") == "Shade.deep"
    assert set(found.values()) == {"View.glow"}


# -- Blocks behind any condition ----------------------------------------------


@pytest.mark.parametrize("condition", [
    "await act == true", "await store.count > 0", "await act?.isEmpty == true", "await a.b == b.c, await d.e < f",
    "await get(1) == limit", "try load(1) != old.value", "ready && await store.isOpen", "await store.isOpen && ready",
    "await !store.isOpen", "await store.state == .open", "await store.user != nil, ready", "await store.users[0].ok",
    "let x = try await store.x, x > 1", "let x = await store.x as? Foo", "case .a = await store.x", "await (a.b)",
    "await a.b ?? c", "await a.b == [1]", "await A<B>.c == 1", "(await store.ok)", "await a.b == .open(1)",
    'u.has("https://a.b"), await store.ok', 'u.has("}"), await store.ok', "xs.contains(where: { $0 > 1 }), await a.b",
    "await xs.first { $0 > 1 } != nil", "ready, // is it { open\n await a.b == c",
])
def test_a_block_belongs_to_its_condition_whatever_that_is(one, condition: str) -> None:
    found = one(
        "class A {\n func work() {}\n func a() async throws {\n"
        f"  if {condition} {{ self.«then»work() }} else {{ self.«other»work() }}\n"
        f"  while {condition} {{\n   self.«loop»work()\n  }}\n"
        "  repeat { self.«again»work() } while await store.more\n  self.«behind»work()\n }\n}\n"
    )
    assert set(found.values()) == {"A.work"}
    assert len(found) == 5


def test_a_loop_and_a_switch_over_what_waits(one) -> None:
    found = one("""
class A {
 func work() {}
 func a() async throws {
  for x in try await store.items { self.«each»work() }
  for try await x in store.items { self.«stream»work() }
  switch await a.x ?? b {
  case 1: self.«first»work()
  default:
   let q = 1
   @MainActor func inner() { self.«inner»work() }
   self.«last»work()
  }
 }
 func b() { self.«next»work() }
}
""")
    assert found == dict.fromkeys(("each", "stream", "first", "inner", "last", "next"), "A.work")


def test_a_function_that_starts_a_case_keeps_the_line_of_its_attribute() -> None:
    source = b"switch q {\ncase 1:\n @discardableResult\n func h() {}\n h()\n}\n"
    assert prepare_swift_source(source) == source


def test_a_closure_that_names_its_parameter_self(one) -> None:
    found = one("""
class V {
 func upd() {}
 func a() {
  watch([X.self]) { (self: Self, _) in self.«typed»upd() }
  watch([X.self]) { [weak x] (_, self: V) in self.«second»upd() }
  watch([X.self]) { (self: Other, _) in self.«other»upd() }
  self.«behind»upd()
 }
}
class Other { func upd() {} }
""")
    assert found == {"typed": "V.upd", "second": "V.upd", "other": "Other.upd", "behind": "V.upd"}


# -- Protocols of a library and of the repo -----------------------------------


def test_extensions_of_what_builds_scenes_toolbars_and_gestures(one) -> None:
    found = one("""
import SwiftUI
extension ToolbarContent { func pref() -> some ToolbarContent { self } }
extension Scene { func sized() -> some Scene { self } }
extension Gesture { func held() -> some Gesture { self } }
struct Big: ButtonStyle { let n: Int }
extension ButtonStyle where Self == Big { static func big(_ n: Int) -> Big { Big(n: n) } }
struct V: View { var body: some View {
 Text("a").toolbar { ToolbarItem(placement: .principal) { Text("b") }.«bar»pref() }
 Text("a").buttonStyle(.«style»big(1)).gesture(TapGesture().onEnded { }.«gesture»held())
} }
struct A: App { var body: some Scene { WindowGroup { V() }.windowStyle(.hidden).«scene»sized() } }
""")
    assert found == {
        "bar": "ToolbarContent.pref", "style": "ButtonStyle.big", "gesture": "Gesture.held", "scene": "Scene.sized",
    }


def test_a_class_of_a_library_runs_its_own_methods_behind_a_protocol_of_the_repo(one) -> None:
    found = one("""
import Foundation
protocol Session { func data(for r: URLRequest) -> Reply; func again(_ n: Int); func wipe() }
extension Session { func again(_ n: Int) {}; func data(for r: URLRequest) -> Reply { Reply() } }
struct Reply { func end() {} }
extension URLSession: Session { func wipe() {} }
func go(p: any Session, r: URLRequest) {
 URLSession.shared.«its_own»data(for: r)
 URLSession.shared.«default»again(1)
 URLSession.shared.«witness»wipe()
 p.«asked»data(for: r).«reply»end()
}
""")
    assert found["its_own"] == "outside"
    # The second one of the name is the body that the extension gives.
    assert (found["default"], found["witness"]) == ("Session.again#1~2", "URLSession.wipe")
    assert (found["asked"], found["reply"]) == ("Session.data#1", "Reply.end")


# -- One class for each target ------------------------------------------------


def _calls(root: Path, files: dict[str, str]) -> set[tuple[str, str]]:
    parsed = _parsed(root, files)
    resolver = _resolver(root, parsed)
    return {
        (c.caller_id, c.callee_id) for path in files for c in resolver.resolve_file(path, parsed[path].calls)
    }


def test_an_extension_in_a_file_that_several_targets_share(tmp_path: Path) -> None:
    found = _calls(tmp_path, {
        "Mac/D.swift": "class D { func a() { vac() }\n func same() {}\n var held: One = One() }\nclass One { func run() {} }\n",
        "iOS/D.swift": "class D { func b() { vac() }\n func same() {}\n var held: Two = Two() }\nclass Two { func run() {} }\n",
        "Shared/D+Shared.swift": "extension D {\n func vac() { work() ; same() ; held.run() }\n private func work() {}\n}\n",
    })
    shared = "Shared/D+Shared.swift::D::"
    assert {c for c in found if "::One" not in c[1] and "::Two" not in c[1]} == {
        ("Mac/D.swift::D::a", f"{shared}vac"), ("iOS/D.swift::D::b", f"{shared}vac"), (f"{shared}vac", f"{shared}work"),
    }
    assert not {c for c in found if c[1].endswith("::run")}


def test_each_of_two_demos_means_its_own_class(tmp_path: Path) -> None:
    files = {}
    for demo in ("A", "B"):
        files[f"{demo}/Model.swift"] = "class Model { func a() { help() } }\n"
        files[f"{demo}/Model+More.swift"] = "extension Model { func help() { inner() }\n func inner() {} }\n"
        files[f"{demo}/Use.swift"] = "func use(m: Model) { m.help() }\n"
    found = _calls(tmp_path, files)
    assert len(found) == 6
    assert all(caller[0] == callee[0] for caller, callee in found)
