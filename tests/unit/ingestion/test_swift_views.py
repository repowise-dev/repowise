"""Views of SwiftUI, and what repos add to the classes of Apple's frameworks."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.unit.ingestion.test_swift_type_engine import _ask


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
