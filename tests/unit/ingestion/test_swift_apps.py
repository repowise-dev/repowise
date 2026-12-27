"""Apps of Swift and Objective-C: Xcode targets, bridging headers and the types of Apple."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from tests.unit.ingestion.test_swift_type_engine import _ask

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
    func add(_ s: Selector) {}
}
""") == {"labels": "View.tap#2", "on_type": "View.tap#2"}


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
    func present(_ other: UIViewController, quietly: Bool = true) {}
    func attach(_ other: UIViewController, quietly: Bool = true) {}
}
func run(a: A, c: UIViewController) {
    "a".«library»hasPrefix("b"); a.«exact»show("x"); c.«may_be_theirs»present(c); c.«given»present(c, quietly: false); c.«only_ours»attach(c)
}
""") == {
        "library": "outside", "exact": "A.show#1", "may_be_theirs": "?member", "given": "UIViewController.present",
        "only_ours": "UIViewController.attach",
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


# -- Limits ------------------------------------------------------------------


@pytest.mark.parametrize(
    "line",
    ["let g{0} = g{1}.f(g{2})\n", "protocol P{0}: P{1} {{}}\nextension P{0} {{ func q{0}() {{ q{1}() }} }}\n"],
    ids=["values", "protocols"],
)
def test_a_long_chain_is_not_followed_to_its_end_for_every_link(one, line: str) -> None:
    text = "struct A { func f(_ x: A) -> A { self } }\n"
    text += "".join(line.format(i, i + 1, i + 2) for i in range(1500))
    started = time.process_time()
    one(text)
    assert time.process_time() - started < 8
