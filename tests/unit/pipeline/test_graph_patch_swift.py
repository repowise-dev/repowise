"""An update to a Swift package gives the graph a full build gives, also where the edit
changes what a call in another file runs."""

from __future__ import annotations

import pytest

from tests.unit._graph_parity import PatchedRepo, parse_in_process

PROJECT = {
    "Package.swift": (
        "// swift-tools-version:5.9\nimport PackageDescription\n"
        'let package = Package(name: "Shop", targets: [\n'
        '  .target(name: "Shop", dependencies: ["Kit"]),\n  .target(name: "Kit"),\n'
        '  .target(name: "Spare"),\n  .target(name: "Sound"),\n])\n'
    ),
    "Sources/Kit/Kit.swift": "public struct Tool { public init() {} ; public func turn() {} }\n",
    "Sources/Kit/List.swift": "public struct List { public init(id: Int) {} }\n",
    "Sources/Spare/Spare.swift": "public struct Tool { public init() {} ; public func turn() {} }\n",
    "Sources/Shop/Base.swift": "class Base { func save() {} }\n",
    "Sources/Shop/Other.swift": "class Other { func save() {} }\n",
    "Sources/Shop/Child.swift": "class Child: Base { func own() {} }\n",
    "Sources/Shop/Box.swift": (
        "struct Box {\n    var made = Child()\n    var written: Child { made }\n"
        "    func take() -> Child { made }\n    func each(_ run: (Child) -> Void) { run(made) }\n}\n"
        "typealias Kept = Base\n"
    ),
    "Sources/Shop/Box+More.swift": "extension Box { func more() -> Kept { made } }\n",
    "Sources/Shop/Sum.swift": "func sum(_ a: Int) {}\nfunc sum(_ a: String) {}\n",
    "Sources/Shop/Put.swift": (
        "protocol Mark {}\nstruct Dot {}\nfunc put(_ a: Mark) {}\nfunc put(_ a: Any) {}\n"
    ),
    "Sources/Shop/Keys.swift": "extension EnvironmentValues { var kept: Base { Base() } }\n",
    "Sources/Shop/Use.swift": (
        "import Kit\nimport Sound\nstruct Page {\n    @Environment(\\.kept) var kept\n"
        "    func go() { kept.save(); _ = List { 1 } }\n}\nfunc use(box: Box) {\n    box.made.save()\n    box.take().save()\n"
        "    box.written.save()\n    box.more().save()\n    box.each { $0.save() }\n"
        "    Tool().turn()\n    sum(1)\n    beep()\n    put(Dot())\n}\n"
    ),
    "Sources/Sound/beep.h": "void beep(void);\n",
    "Sources/Sound/beep.c": '#include "beep.h"\nvoid beep(void) {}\n',
    "Sources/Sound/deep.h": "void other(void);\n",
}
BOX, SHOP = "Sources/Shop/Box.swift", "Sources/Shop/"


@pytest.fixture(scope="module")
def repo(tmp_path_factory: pytest.TempPathFactory):
    with pytest.MonkeyPatch.context() as patch:
        parse_in_process(patch)
        yield PatchedRepo(tmp_path_factory.mktemp("swift"), PROJECT)


def _swap(path: str, old: str, new: str) -> dict[str, str]:
    assert old in PROJECT[path]
    return {**PROJECT, path: PROJECT[path].replace(old, new)}


def _calls_from_use(repo: PatchedRepo) -> set[str]:
    return {
        v.partition("::")[2] if "Shop/" in v else v
        for (u, v), attrs in repo.full[1].items()
        if u.startswith(f"{SHOP}Use.swift::") and dict(attrs).get("edge_type") == "calls"
    }


def test_the_project_has_the_calls_the_edits_move(repo: PatchedRepo) -> None:
    assert _calls_from_use(repo) == {
        "Base::save", "Box::take", "Box::more", "Box::each", "sum#1(_:Int)", "put#1(_:Any)", "Dot",
        "Sources/Kit/Kit.swift::Tool", "Sources/Kit/Kit.swift::Tool::turn",
        "Sources/Sound/beep.c::beep",
    }


@pytest.mark.parametrize(
    ("files", "moves"),
    [
        (_swap(BOX, "var made = Child()", "var made = Other()"), True),
        (_swap(BOX, "take() -> Child", "take() -> Other"), True),
        (_swap(BOX, "(Child) -> Void", "(Other) -> Void"), True),
        (_swap(BOX, "Kept = Base", "Kept = Other"), True),
        (_swap(f"{SHOP}Child.swift", ": Base", ": Other"), True),
        (_swap(f"{SHOP}Base.swift", "func save", "private func save"), True),
        (_swap(f"{SHOP}Sum.swift", "sum(_ a: Int)", "sum(_ a: Bool)"), True),
        ({**PROJECT, f"{SHOP}New.swift": "extension Child { func save(_ a: Int = 0) {} }\n"}, False),
        ({**PROJECT, f"{SHOP}New.swift": "extension Box { func beep() {} }\nfunc beep() {}\n"}, True),
        ({**PROJECT, f"{SHOP}New.swift": "extension Dot: Mark {}\n"}, True),
        (_swap(f"{SHOP}Keys.swift", "Base { Base() }", "Other { Other() }"), True),
        (_swap("Sources/Kit/List.swift", "init(id: Int)", "init(_ made: () -> Int)"), True),
        ({k: v for k, v in PROJECT.items() if k != f"{SHOP}Box+More.swift"}, True),
        (_swap("Package.swift", '"Kit"),', '"Kit", path: "Sources/Spare"),'), True),
        (_swap("Package.swift", '"Sound"', '"Noise"'), True),
        (_swap("Sources/Sound/beep.h", "void beep(void);", '#include "deep.h"'), True),
        (_swap(f"{SHOP}Use.swift", "import Kit", "import Spare"), False),
        (_swap("Sources/Sound/beep.c", "void beep", "void boop"), None),
        (_swap(f"{SHOP}Use.swift", "    sum(1)\n", '    sum("")\n'), False),
    ],
    ids=[
        "inferred-property-type", "return-type", "closure-parameter", "alias-target",
        "base-class", "member-made-private", "overload-changed", "extension-added",
        "nearer-function-added", "protocol-adopted", "value-of-a-key-path", "initializer-now-fits",
        "extension-removed", "target-moved", "target-renamed",
        "header-shows-another", "import-changed",
        "c-function-renamed", "body",
    ],
)
def test_an_edit_updates_to_the_full_graph(repo: PatchedRepo, files, moves) -> None:
    plan, wrong, moved = repo.update(files)
    repo.rewind()
    assert not wrong, "\n".join([plan.reason or "patched", *wrong])
    if moves is not None:
        assert (f"{SHOP}Use.swift" in moved) == moves, moved


def test_a_manifest_edit_that_moves_no_target_is_patched(repo: PatchedRepo) -> None:
    plan, wrong, _ = repo.update(_swap("Package.swift", '["Kit"]', '["Spare"]'))
    repo.rewind()
    assert plan.eligible, plan.reason
    assert not wrong


def test_a_body_edit_is_patched(repo: PatchedRepo) -> None:
    plan, wrong, _ = repo.update(_swap(f"{SHOP}Use.swift", "    sum(1)\n", '    sum("")\n'))
    repo.rewind()
    assert plan.eligible, plan.reason
    assert not wrong


def test_an_initializer_added_and_removed_updates_to_the_full_graph(repo: PatchedRepo) -> None:
    """Its ids and those of the one beside it change, and with them the callers of ``own``."""
    one = "class Child: Base { init(a: Int) { own() } ; func own() {} ; typealias Base = Int }\n"
    two = (
        "class Child: Base {\n init(a: Int) { own() }\n init(b: (Int) -> Bool) { save() }\n"
        " init(b: (String) -> Bool) {}\n func own() {}\n}\n"
    )
    for text in (one, two, one):
        _, wrong, _ = repo.update({**PROJECT, f"{SHOP}Child.swift": text})
        assert not wrong, "\n".join(wrong)
    repo.rewind()
