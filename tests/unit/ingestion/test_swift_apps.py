"""Apps of Swift and Objective-C: Xcode targets, bridging headers and the types of Apple."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from tests.unit.ingestion.test_swift_type_engine import _ask, _parsed, _resolver

_NOTE = "@interface Note : NSObject\n- (void)save;\n+ (Note *)sharedNote;\n@end\n"
_NOTE_BODY = '#import "Note.h"\n@implementation Note\n- (void)save { }\n+ (Note *)sharedNote { return nil; }\n@end\n'


def _write(root: Path, path: str, text: str) -> None:
    (root / path).parent.mkdir(parents=True, exist_ok=True)
    (root / path).write_text(text, encoding="utf-8")


@pytest.fixture
def one(tmp_path: Path):
    return lambda text: _ask(tmp_path, {"M.swift": text})


def _project(*targets: tuple[str, list[str], str]) -> str:
    """An Xcode project of *targets*: the name of each, its files and its bridging header."""
    objects, listed, files = [], [], {}
    for n, (name, paths, header) in enumerate(targets):
        for path in paths:
            files.setdefault(path, f"F{len(files)}")
        builds = [f"B{n}{files[path]}" for path in paths]
        objects += [
            f"{build} = {{isa = PBXBuildFile; fileRef = {files[path]}; }};"
            for build, path in zip(builds, paths, strict=True)
        ]
        objects += [
            f"T{n} = {{isa = PBXNativeTarget; name = {name}; buildConfigurationList = L{n}; buildPhases = (P{n}, ); }};",
            f"P{n} = {{isa = PBXSourcesBuildPhase; files = ({', '.join(builds)}, ); }};",
            f"L{n} = {{isa = XCConfigurationList; buildConfigurations = (C{n}, ); }};",
            f'C{n} = {{isa = XCBuildConfiguration; name = Debug; buildSettings = {{ SWIFT_OBJC_BRIDGING_HEADER = "{header}"; }}; }};',
        ]
        listed.append(f"T{n}")
    objects += [f'{id_} = {{isa = PBXFileReference; path = "{path}"; sourceTree = "<group>"; }};' for path, id_ in files.items()]
    objects.append(f'G = {{isa = PBXGroup; children = ({", ".join(files.values())}, ); sourceTree = "<group>"; }};')
    objects.append(f"R = {{isa = PBXProject; mainGroup = G; targets = ({', '.join(listed)}, ); }};")
    return "// !$*UTF8*$!\n{ objects = {\n" + "\n".join(objects) + "\n}; rootObject = R; }\n"


# -- Bridging headers and targets --------------------------------------------


def test_two_targets_that_bridge_one_header_see_one_class(tmp_path: Path) -> None:
    found = _ask(tmp_path, {
        "App/App-Bridging-Header.h": '#import "../Shared/Note.h"\n',
        "Widget/Widget-Bridging-Header.h": '#import "../Shared/Note.h"\n',
        "Shared/Note.h": _NOTE, "Shared/Note.m": _NOTE_BODY,
        "App/A.swift": "func a(n: Note) { n.«app»save() }\n",
        "Widget/W.swift": "func w(n: Note) { n.«widget»save() }\n",
    })
    assert found == {"app": "Note.save", "widget": "Note.save"}


@pytest.mark.parametrize("header", ["$(SRCROOT)/App/$(TARGET_NAME).h", "App/App.h", "${PROJECT_DIR}/App/App.h"])
def test_a_header_belongs_to_the_target_that_names_it(tmp_path: Path, header: str) -> None:
    _write(tmp_path, "All.xcodeproj/project.pbxproj", _project(
        ("App", ["App/A.swift", "App/Note.m"], header), ("Widget", ["App/W.swift", "Widget/Note.swift"], ""),
    ))
    found = _ask(tmp_path, {
        "App/App.h": '#import "Note.h"\n', "App/Note.h": _NOTE, "App/Note.m": _NOTE_BODY,
        "App/A.swift": "func a(n: Note) { n.«app»save(); n.«not_of_app»draw() }\n",
        "App/W.swift": "func w(n: Note) { n.«not_of_widget»save(); n.«widget»draw() }\n",
        "Widget/Note.swift": "class Note { func draw() {} }\n",
    })
    assert found["app"] == "Note.save"
    assert found["widget"] == "Note.draw"
    assert not {found["not_of_app"], found["not_of_widget"]} & {"Note.save", "Note.draw"}


def test_a_settings_file_names_a_header_outside_the_project_folder(tmp_path: Path) -> None:
    _write(tmp_path, "Proj/App.xcodeproj/project.pbxproj", "{ broken")
    _write(tmp_path, "Proj/Config/App.xcconfig", "SWIFT_OBJC_BRIDGING_HEADER = $(SRCROOT)/../Code/Shown.h // here\n")
    found = _ask(tmp_path, {
        "Code/Shown.h": '#import "Note.h"\n', "Code/Note.h": _NOTE, "Code/Note.m": _NOTE_BODY,
        "Code/A.swift": "func a(n: Note) { n.«shown»save() }\n",
    })
    assert found == {"shown": "Note.save"}


def test_without_a_project_the_nearer_of_two_classes_is_meant(tmp_path: Path) -> None:
    found = _ask(tmp_path, {
        "App/App-Bridging-Header.h": '#import "Note.h"\n',
        "App/Note.h": _NOTE, "App/Note.m": _NOTE_BODY,
        "App/A.swift": "func a(n: Note) { n.«app»save() }\n",
        "Widget/Note.swift": "class Note { func draw() {} }\nfunc w(n: Note) { n.«widget»draw() }\n",
    })
    assert found == {"app": "Note.save", "widget": "Note.draw"}


def test_what_ships_reaches_nothing_that_only_tests_declare(tmp_path: Path) -> None:
    found = _ask(tmp_path, {
        "App/V.swift": "func a() { «shipped»Row(); «own»Cell() }\nstruct Cell {}\n",
        "AppTests/F.swift": "struct Row {}\nfunc t() { «test»Row(); «tested»Cell() }\n",
    })
    assert found == {"shipped": "outside", "own": "Cell", "test": "Row", "tested": "Cell"}


def _package(name: str, targets: str, more: str = "") -> str:
    return f'let package = Package(name: "{name}", {more}targets: [{targets}])\n'


def test_a_package_in_use_beats_a_folder_left_over(tmp_path: Path) -> None:
    uses = 'dependencies: [.package(path: "../Tool")], '
    parsed = _parsed(tmp_path, {
        "Core/Package.swift": _package(
            "Core", '.target(name: "App", dependencies: [.product(name: "Obs", package: "Tool")])', uses
        ),
        "Core/Sources/Obs/Obs.swift": "public class Obs { public init() {} }\n",
        "Core/Sources/App/U.swift": "import Obs\nfunc go(e: Element) { Obs(); e.copy(key: 1) }\n",
        "Tool/Package.swift": _package("Tool", '.target(name: "Obs", dependencies: ["Ax"]), .target(name: "Ax")'),
        "Tool/Sources/Obs/Obs.swift": "public class Obs { public init() {} }\n",
        # A member is seen without an import of its own module.
        "Tool/Sources/Ax/A.swift": "public extension Element { func copy(key: Int) {} }\n",
    })
    path = "Core/Sources/App/U.swift"
    calls = _resolver(tmp_path, parsed).resolve_file(path, parsed[path].calls)
    assert {c.callee_id for c in calls if "__module__" not in c.callee_id} == {
        "Tool/Sources/Obs/Obs.swift::Obs", "Tool/Sources/Ax/A.swift::Element::copy",
    }


def test_a_body_in_a_test_stands_for_no_declaration_that_ships(tmp_path: Path) -> None:
    found = _ask(tmp_path, {
        "App-Bridging-Header.h": '#import "Lib/Note.h"\n#import "Lib/ping.h"\n',
        "Lib/Note.h": _NOTE, "Lib/Tests/Note.m": _NOTE_BODY.replace("Note.h", "../Note.h"),
        "Impl/Note.m": _NOTE_BODY.replace("Note.h", "../Lib/Note.h"),
        "Lib/ping.h": "int ping(void);\n", "Lib/Tests/fake.c": "int ping(void) { return 1; }\n",
        "M.swift": "func go(n: Note) { n.«method»save(); «function»ping() }\n",
    })
    assert found == {"method": "Note.save", "function": "ping"}
    parsed = _parsed(tmp_path, {
        "Lib/ping.h": "int ping(void);\n", "Lib/Tests/fake.c": "int ping(void) { return 1; }\n",
        "ping-Bridging-Header.h": '#import "Lib/ping.h"\n', "M.swift": "func go() { ping() }\n",
    })
    calls = _resolver(tmp_path, parsed).resolve_file("M.swift", parsed["M.swift"].calls)
    assert [c.callee_id for c in calls] == ["Lib/ping.h::ping"]


@pytest.mark.parametrize("module_map", [False, True])
def test_a_framework_is_where_its_own_header_is(tmp_path: Path, module_map: bool) -> None:
    files = {
        "KitFramework/Source/Kit.h": "#import <Kit/Note.h>\n",
        "KitFramework/Source/Note.h": _NOTE + "@protocol Keeper <NSObject>\n- (void)keep;\n@end\n",
        "KitFramework/Source/Note.m": _NOTE_BODY,
        "KitFramework/Source/K.swift": "class K { func a(k: Keeper) { k.«inside»keep() } }\n",
        "App/App-Bridging-Header.h": "#import <Kit/Note.h>\n",
        "App/A.swift": "func a(n: Note) { n.«bridged»save() }\n",
        "Other/B.swift": "import Kit\nfunc b(n: Note) { n.«imported»save() }\n",
    }
    if module_map:
        _write(tmp_path, "KitFramework/Source/Kit.modulemap", 'framework module Kit { umbrella header "Kit.h" }\n')
    assert _ask(tmp_path, files) == {"inside": "Keeper.keep", "bridged": "Note.save", "imported": "Note.save"}


def test_a_name_of_objective_c_keeps_what_is_not_the_class_itself(tmp_path: Path) -> None:
    found = _ask(tmp_path, {
        "App-Bridging-Header.h": '#import "Doc.h"\n',
        "Doc.h": "@interface Doc : NSObject\n- (NSString *)data;\n- (NSView *)dataView;\n@end\n",
        "Doc.m": '#import "Doc.h"\n@implementation Doc\n- (NSString *)data { return nil; }\n- (NSView *)dataView { return nil; }\n@end\n',
        "M.swift": "func go(d: Doc) { d.«short»data(); d.«long»dataView() }\n",
    })
    assert found == {"short": "Doc.data", "long": "Doc.dataView"}


def test_a_target_is_imported_by_the_name_of_its_product(tmp_path: Path) -> None:
    project = _project(("App", ["App/A.swift"], ""), ("Kit iOS", ["KitA/F.swift"], ""), ("Old", ["Old/F.swift"], ""))
    project = project.replace("name = \"Kit iOS\"", "name = Kit").replace("name = Kit iOS;", 'name = "Kit iOS";')
    project = project.replace(
        'C1 = {isa = XCBuildConfiguration; name = Debug; buildSettings = { ',
        'C1 = {isa = XCBuildConfiguration; name = Debug; buildSettings = { PRODUCT_NAME = Kit; ',
    )
    _write(tmp_path, "All.xcodeproj/project.pbxproj", project)
    parsed = _parsed(tmp_path, {
        "App/A.swift": "import Kit\nfunc go() { Banner() }\n",
        "KitA/F.swift": "public class Banner { public init() {} }\n",
        "Old/F.swift": "public class Banner { public init() {} }\n",
    })
    calls = _resolver(tmp_path, parsed).resolve_file("App/A.swift", parsed["App/A.swift"].calls)
    assert [c.callee_id for c in calls] == ["KitA/F.swift::Banner"]


_BOX = """public class Box {
 func save(_ n: Int) {}
 public func save(_ n: Any) {}
}
public protocol Shape { func draw() }
public extension Shape {
 func glow() {}
 internal func dim() {}
}
extension Box { func hide() {}; package func pack() {} }
"""


@pytest.mark.parametrize(
    ("imported", "kit", "saves", "hides"),
    [
        ("import Kit", ["Kit/K.swift"], 3, True),
        ("@testable import Kit", ["Kit/K.swift"], 2, False),
        # In both targets, or in one nobody knows, everything is seen.
        ("import Kit", ["Kit/K.swift", "App/A.swift"], 2, False),
        ("import Kit", ["Kit/Other.swift"], 2, False),
    ],
)
def test_a_target_shows_another_one_what_is_public(
    tmp_path: Path, imported: str, kit: list[str], saves: int, hides: bool
) -> None:
    _write(tmp_path, "All.xcodeproj/project.pbxproj", _project(
        ("App", ["App/A.swift"], ""), ("Kit", kit, ""),
    ))
    parsed = _parsed(tmp_path, {
        "Kit/K.swift": _BOX,
        "App/A.swift": f"{imported}\nfunc run(b: Box, s: any Shape) {{\n b.save(1)\n b.hide()\n b.pack()\n"
        " s.draw()\n s.glow()\n s.dim()\n}\n",
    })
    lines = {s.id: s.start_line for s in parsed["Kit/K.swift"].symbols}
    calls = _resolver(tmp_path, parsed).resolve_file("App/A.swift", parsed["App/A.swift"].calls)
    found = {c.line: c.callee_id for c in calls}
    assert lines[found[3]] == saves
    assert {found[line].rpartition("::")[2] for line in (6, 7)} == {"draw", "glow"}
    assert {4, 5, 8}.isdisjoint(found) if hides else {4, 5, 8} <= found.keys()


def test_who_tests_an_app_sees_what_its_bridging_header_shows(tmp_path: Path) -> None:
    _write(tmp_path, "All.xcodeproj/project.pbxproj", _project(
        ("App", ["App/A.swift", "App/Note.m"], "App/App.h"), ("AppTests", ["AppTests/T.swift"], ""),
    ))
    found = _ask(tmp_path, {
        "App/App.h": '#import "Note.h"\n', "App/Note.h": _NOTE, "App/Note.m": _NOTE_BODY,
        "App/A.swift": "func a() {}\n",
        "AppTests/T.swift": "@testable import App\nfunc t(n: Note) { n.«tested»save() }\n",
    })
    assert found == {"tested": "Note.save"}


# -- Objective-C as Swift reads it -------------------------------------------


def test_a_method_of_objective_c_gives_what_its_header_says(tmp_path: Path) -> None:
    found = _ask(tmp_path, {
        "App-Bridging-Header.h": '#import "Manager.h"\n',
        "Note.h": _NOTE, "Note.m": _NOTE_BODY,
        "Manager.h": """
#import "Note.h"
@interface Manager : NSObject
@property (nonatomic, strong, nullable) Note *last;
+ (Manager *)sharedManager;
- (nullable Note *)noteWithKey:(NSString *)key;
@end
@interface Manager (More)
- (void)more;
@end
""",
        "Manager.m": """
#import "Manager.h"
@implementation Manager
+ (Manager *)sharedManager { return nil; }
- (Note *)noteWithKey:(NSString *)key { return nil; }
@end
@implementation Manager (More)
- (void)more { }
@end
""",
        "M.swift": """
func run() {
    let m = Manager.«shared»shared()
    m.last?.«property»save()
    m.note(withKey: "a")?.«returned»save()
    m.«category»more()
}
extension Manager { func swifty() { «extension»more(); last?.«inside»save() } }
""",
    })
    assert found == {
        "shared": "Manager.sharedManager", "property": "Note.save", "returned": "Note.save",
        "category": "Manager(More).more", "extension": "Manager(More).more", "inside": "Note.save",
    }


def test_a_header_says_what_swift_calls_it(tmp_path: Path) -> None:
    found = _ask(tmp_path, {
        "App-Bridging-Header.h": '#import "Player.h"\n',
        "Player.h": """
NS_ASSUME_NONNULL_BEGIN
NS_SWIFT_NAME(Player)
@interface XYPlayer : NSObject
@property (nonatomic, nullable) XYPlayer *next API_UNAVAILABLE(watchos);
+ (XYPlayer *)sharedInstance;
- (void)setPip:(BOOL)on
    NS_SWIFT_NAME(picture(enabled:));
@end
@protocol XYDelegate
- (void)prepareForPlayer:(XYPlayer *)player;
@end
""",
        "Player.m": """
#import "Player.h"
@implementation XYPlayer
+ (XYPlayer *)sharedInstance { return nil; }
- (void)setPip:(BOOL)on { }
@end
""",
        "M.swift": """
class Mini: XYDelegate { func prepare(for player: Player) {} }
func run(m: Mini) {
    let player = Player.«shared»sharedInstance()
    player.«renamed»picture(enabled: true); player.next?.«property»picture(enabled: true)
    m.«own_first»prepare(for: player)
}
""",
    })
    assert found == {
        "shared": "XYPlayer.sharedInstance", "renamed": "XYPlayer.setPip:", "property": "XYPlayer.setPip:",
        "own_first": "Mini.prepare",
    }


def test_a_method_of_objective_c_without_arguments_takes_none(tmp_path: Path) -> None:
    found = _ask(tmp_path, {
        "App-Bridging-Header.h": '#import "Player.h"\n',
        "Player.h": "@interface Player : NSObject\n- (void)play;\n- (void)playItem:(Item *)item;\n@end\n",
        "Player.m": '#import "Player.h"\n@implementation Player\n- (void)play { }\n- (void)playItem:(Item *)item { }\n@end\n',
        "M.swift": "func run(p: Player, i: Item) { p.«none»play(); p.«another»play(i); p.«by_name»playItem(i) }\n",
    })
    assert found["none"] == "Player.play"
    assert found["another"].startswith("?")
    assert found["by_name"] == "Player.playItem:"


def test_class_func_is_called_on_the_type(one) -> None:
    assert one("""
class Base {
    class func make(_ a: Int) -> Base { Base() }
    func make(_ a: Int) {}
    func go() {}
}
func run() { Base.make(1).«made»go(); Base.«on_type»make(1); Base().«on_value»make(1) }
""") == {"made": "Base.go", "on_type": "Base.make#1", "on_value": "Base.make#1~2"}


def test_a_selector_names_a_function_by_its_labels(one) -> None:
    assert one("""
class View {
    func tap() {}
    func tap(_ a: Int, with b: Int) {}
    func wire() { add(#selector(«labels»tap(_:with:))); add(#selector(View.«on_type»tap(_:with:))) }
    func more() {
        add(#selector(«as_type»tap(_:with:) as (View) -> (Int, Int) -> Void))
        add(#selector(«bare»hit)); add(#selector(Other.«of_other»far)); add(#selector(getter: Other.far))
    }
    func hit() {}
    func add(_ s: Selector) {}
}
class Other { func far() {} }
""") == {
        "labels": "View.tap#2", "on_type": "View.tap#2", "as_type": "View.tap#2",
        "bare": "View.hit", "of_other": "Other.far",
    }


def test_calls_in_previews_and_attributes_are_read(one) -> None:
    assert one("""
struct Card { init(a: Int) {} }
struct Source { init() {} ; static func all() -> [Int] { [] } }
#Preview("one", traits: .fixed(«trait»Source())) { «preview»Card(a: 1) }
struct Intent {
    @Parameter(title: "x", from: «attribute»Source()) var name: String
    @Test(arguments: Source.«static»all()) func check() {}
}
""") == {"trait": "Source", "preview": "Card", "attribute": "Source", "static": "Source.all"}


# -- Extensions of outside types ---------------------------------------------


def test_a_candidate_without_a_default_wins(one) -> None:
    assert one("""
struct A {
    func show(_ a: Int, loud: Bool = false) {}
    func show<T>(_ a: T) {}
}
extension String { func hasPrefix(_ v: String, loose: Bool = false) -> Bool { true } }
extension UIViewController {
    func present(_ other: UIViewController, animated: Bool = true, quietly: Bool = true) {}
    func attach(_ other: UIViewController, quietly: Bool = true) {}
}
func run(a: A, c: UIViewController) {
    "a".«library»hasPrefix("b"); a.«exact»show("x"); c.«may_be_theirs»present(c, animated: true); c.«given»present(c, quietly: false); c.«not_theirs»present(c); c.«only_ours»attach(c)
}
""") == {
        "library": "outside", "exact": "A.show#1", "may_be_theirs": "?member", "given": "UIViewController.present",
        "not_theirs": "UIViewController.present", "only_ours": "UIViewController.attach",
    }


def test_a_second_form_of_an_outside_function_needs_its_own_type(one) -> None:
    assert one("""
extension Defaults {
    enum Key: String { case one }
    func bool(forKey key: Key) -> Bool { bool(forKey: key.rawValue) }
    func named(forKey key: Key) {}
}
func run(d: Defaults) {
    d.«key»bool(forKey: .one); d.«unread»bool(forKey: someConstant); d.«text»bool(forKey: "a"); d.«ours»named(forKey: someConstant)
}
""") == {
        "key": "Defaults.bool", "unread": "?member", "text": "outside", "ours": "Defaults.named",
    }


def test_an_initializer_that_leaves_a_default_out_is_ours_unless_theirs_takes_it(one) -> None:
    assert one("""
struct Shade {}
extension Queue {
    convenience init(level: Int = 0, limit: Int = 1, name: String? = nil) { self.init() }
}
extension Command {
    convenience init(input: String, action: Selector, title: String? = nil) {
        self.init(input: input, action: action)
    }
}
extension Paint {
    convenience init(_ value: UInt32, _ alpha: Double = 1) { self.init(red: value, alpha: alpha) }
    convenience init(shade: Shade, alpha: Double = 1) { self.init(shade: shade, alpha: alpha) }
}
func run() {
    «ours»Queue(limit: 1, name: "a"); «bare»Queue()
    «theirs»Command(input: "a", action: s); «titled»Command(input: "a", action: s, title: "b")
    «unread»Paint(.accent); «number»Paint(7); «own_type»Paint(shade: Shade())
}
""") == {
        "ours": "Queue", "bare": "?member", "theirs": "?member", "titled": "Command",
        "unread": "?member", "number": "Paint", "own_type": "Paint",
    }


def test_an_argument_of_a_type_of_the_repo_goes_to_no_function_of_others(one) -> None:
    assert one("""
extension Headers {
    struct Name { static let host = Name(); let text: String }
    func add(name: Name, value: String) { self.add(name: name.text, value: value) }
}
func run(h: Headers) { h.«own_name»add(name: .host, value: unread); h.«unread»add(name: unread, value: "a") }
""") == {"own_name": "Headers.add", "unread": "?member"}


def test_a_type_s_own_function_wins_over_one_of_its_protocol(one) -> None:
    assert one("""
protocol Query { func text(trim: Bool) -> String }
extension Query { func text() -> String { text(trim: true) } }
class Element: Query { func text(trim: Bool = true) -> String { "" } }
func run(e: Element, q: Query) { e.«own»text(); q.«of_protocol»text() }
""") == {"own": "Element.text", "of_protocol": "Query.text#0"}


def test_an_extension_of_a_class_of_apple_holds_for_its_subclasses(one) -> None:
    assert one("""
extension NSObject { func note(_ a: NSInteger) {} }
extension UIView { func pin() {} ; class func load() -> Int { 0 } }
extension UIColor { func image(size: Int) {} ; func dark() { resolvedColor(with: 1).«same_type»image(size: 1) } }
class Cell: UITableViewCell { func go() { «inherited»pin(); «root»note(1) } }
extension Index { func drop() {} }
func run(l: UILabel, m: MKPlace) {
    l.«label»pin(); Cell.«on_type»load(); m.«no_view»pin(); Index.default().«one_of_itself»drop()
}
""") == {
        "same_type": "UIColor.image", "inherited": "UIView.pin", "root": "NSObject.note",
        "label": "UIView.pin", "on_type": "UIView.load",
        "no_view": "?member", "one_of_itself": "Index.drop",
    }


def test_an_implicit_member_is_that_of_the_only_type_that_has_it(one) -> None:
    assert one("""
struct Style { static func bold(_ a: Int) -> Style { Style() } ; static func both() -> Style { Style() } }
struct Other { static func both() -> Other { Other() } }
enum Choice { case picked(Int) }
struct Third { static func picked(_ a: Int) -> Third { Third() } }
func run(x: Unknown) { x.apply(.«only»bold(1)); x.apply(.«two»both()); x.apply(.«a_case»picked(1)) }
""") == {"only": "Style.bold", "two": "?receiver", "a_case": "?receiver"}


def test_a_method_of_text_gives_text(one) -> None:
    assert one("""
extension String { func folded(by a: Int) -> String { self } }
func run(s: String) { s.appending("a").«joined»folded(by: 1); s.lowercased(with: nil).«lower»folded(by: 1) }
""") == {"joined": "String.folded", "lower": "String.folded"}


def test_a_literal_goes_where_its_first_item_is_known(one) -> None:
    assert one("""
struct Chunk {}
class Api {
    init(chunks: [Result<Chunk, Error>]) {}
    init(chunks: [[Result<Chunk, Error>]]) {}
}
extension Result<Chunk, Error> { static func part(_ t: Int) -> Result<Chunk, Error> { .success(Chunk()) } }
func run() { Api(chunks: [.«flat»part(1)]); Api(chunks: [[.«nested»part(1)]]) }
""") == {"flat": "Result<Chunk, Error>.part", "nested": "Result<Chunk, Error>.part"}


def test_closures_go_where_what_is_left_out_allows_it(one) -> None:
    assert one("""
class Server { typealias Policy = (Int) -> Bool ; typealias Handler = (Int) -> String }
class Task {
    func start(policy: @escaping Server.Policy = { _ in true }, handler: @escaping Server.Handler) {}
    func run() { «one»start { r in return "a" }; «both»start(policy: { _ in false }) { _ in "x" } }
}
extension NSView {
    func walk(depth: Int, _ f: (NSView) -> Void) {}
    func walk(_ f: (NSView) -> Void) { «inner»walk(depth: 0) { f($0) } }
}
func go(v: NSView) { v.«outer»walk { _ in } }
""") == {"one": "Task.start", "both": "Task.start", "inner": "NSView.walk#2", "outer": "NSView.walk#1"}


# -- What the grammar misreads -----------------------------------------------


def test_a_wait_in_a_condition_leaves_its_block_alone(one) -> None:
    found = one("""
class A {
    func set() {}
    func go(act: Int?) async {
        if let q = await act { «one_wait»set() }
        while await ok { self.«loop»set() }
        if let q = try? await act { let a = A(); a.«two_words»set() }
    }
}
""")
    assert found == dict.fromkeys(("one_wait", "loop", "two_words"), "A.set")


@pytest.mark.parametrize("end", ["\\\n", "\\  \n", "\\\r\n"], ids=["bare", "blanks", "carriage return"])
def test_joined_lines_of_a_string_do_not_end_the_type(one, end: str) -> None:
    text = 'class A {\n    func log() { print("""\n    one ' + end + '    two\n    """) }\n'
    assert one(text + "    func go() { «call»log() }\n}\n") == {"call": "A.log"}


def test_two_functions_on_one_line_each_have_their_calls(tmp_path: Path) -> None:
    text = "func target() {}\nfunc a() {} ; func b() { target() }\n"
    parsed = _parsed(tmp_path, {"M.swift": text})
    calls = _resolver(tmp_path, parsed).resolve_file("M.swift", parsed["M.swift"].calls)
    assert [(c.caller_id, c.callee_id) for c in calls] == [("M.swift::b", "M.swift::target")]


# -- Limits ------------------------------------------------------------------


def _chain(line: str, links: int) -> str:
    text = "struct A { func f(_ x: A) -> A { self } }\n"
    text += "".join(line.format(i, i + 1, i + 2) for i in range(links))
    return text


@pytest.mark.parametrize(
    "line",
    ["let g{0} = g{1}.f(g{2})\n", "protocol P{0}: P{1} {{}}\nextension P{0} {{ func q{0}() {{ q{1}() }} }}\n"],
    ids=["values", "protocols"],
)
def test_a_long_chain_is_not_followed_to_its_end_for_every_link(one, line: str) -> None:
    def steps(links: int) -> int:
        """How many functions run for a chain of *links*."""
        taken = 0

        def count(_frame, event: str, _arg) -> None:
            nonlocal taken
            taken += event == "call"

        before = sys.getprofile()
        sys.setprofile(count)
        try:
            one(_chain(line, links))
        finally:
            sys.setprofile(before)
        return taken

    one(_chain(line, 5))
    assert steps(800) < 2.6 * steps(400)


# -- Entry points ------------------------------------------------------------


def _swift_entry_graph(tmp_path: Path, files: dict[str, str]):
    import networkx as nx

    from repowise.core.ingestion.graph_warmups import _warmup_swift

    parsed = _parsed(tmp_path, files)
    graph = nx.DiGraph()
    source_map = {}
    for path, pf in parsed.items():
        by_pattern = Path(path).name in ("main.swift", "App.swift")
        pf.file_info.is_entry_point = pf.file_info.is_entry_point or by_pattern
        graph.add_node(
            path,
            node_type="file",
            is_entry_point=pf.file_info.is_entry_point,
            is_application_main=pf.file_info.is_application_main,
        )
        source_map[path] = (tmp_path / path).read_bytes()
    ctx = type("Ctx", (), {"graph": graph, "parsed_files": parsed, "source_map": source_map})()
    _warmup_swift(ctx)
    return graph, parsed


def test_swift_attributed_entry_beats_plain_app_swift(tmp_path: Path) -> None:
    graph, _ = _swift_entry_graph(
        tmp_path,
        {
            "Sources/App/App.swift": "enum Constants { static let title = \"Hi\" }\n",
            "Sources/App/DemoApp.swift": "@main struct DemoApp {}\n",
        },
    )
    assert graph.nodes["Sources/App/DemoApp.swift"]["is_entry_point"] is True
    assert graph.nodes["Sources/App/DemoApp.swift"]["is_application_main"] is True
    assert graph.nodes["Sources/App/App.swift"]["is_entry_point"] is False


def test_swift_main_swift_stays_entry_point_alongside_attribute(tmp_path: Path) -> None:
    graph, _ = _swift_entry_graph(
        tmp_path,
        {
            "Sources/Tool/main.swift": "print(\"hi\")\n",
            "Sources/App/DemoApp.swift": "@UIApplicationMain class AppDelegate {}\n",
        },
    )
    assert graph.nodes["Sources/Tool/main.swift"]["is_entry_point"] is True
    assert graph.nodes["Sources/App/DemoApp.swift"]["is_entry_point"] is True
    assert graph.nodes["Sources/App/DemoApp.swift"]["is_application_main"] is True


def test_swift_attributed_app_swift_keeps_entry_point(tmp_path: Path) -> None:
    graph, _ = _swift_entry_graph(
        tmp_path,
        {"Sources/App/App.swift": "@NSApplicationMain class AppDelegate {}\n"},
    )
    assert graph.nodes["Sources/App/App.swift"]["is_entry_point"] is True
    assert graph.nodes["Sources/App/App.swift"]["is_application_main"] is True


def test_swift_package_without_attributes_keeps_app_swift_as_entry(tmp_path: Path) -> None:
    graph, _ = _swift_entry_graph(
        tmp_path,
        {"Sources/App/App.swift": "enum Constants {}\n"},
    )
    assert graph.nodes["Sources/App/App.swift"]["is_entry_point"] is True
    assert graph.nodes["Sources/App/App.swift"]["is_application_main"] is False


def test_swift_two_targets_scopes_app_swift_fallback_to_owning_target(tmp_path: Path) -> None:
    graph, _ = _swift_entry_graph(
        tmp_path,
        {
            "Sources/One/Start.swift": "@main struct OneApp {}\n",
            "Sources/One/App.swift": "enum OneConfig {}\n",
            "Sources/Two/App.swift": "enum TwoConfig {}\n",
        },
    )
    assert graph.nodes["Sources/One/Start.swift"]["is_entry_point"] is True
    assert graph.nodes["Sources/One/Start.swift"]["is_application_main"] is True
    assert graph.nodes["Sources/One/App.swift"]["is_entry_point"] is False
    assert graph.nodes["Sources/Two/App.swift"]["is_entry_point"] is True
    assert graph.nodes["Sources/Two/App.swift"]["is_application_main"] is False
