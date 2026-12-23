"""A bare Java call names a member of the innermost enclosing type that has one (JLS 15.12.1).

The same-file table is flat and last-wins, so an inherited ``getMillis()``
bound to a nested class's ``getMillis`` in the same file, and a name no
enclosing type has bound to any class that declares it.
"""

from __future__ import annotations

from pathlib import Path

from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder


def _calls(repo: Path, files: dict[str, str], caller: str) -> set[str]:
    """What *caller* calls, once *files* are built into a graph."""
    for name, text in files.items():
        path = repo / "src/main/java/p" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    parser = ASTParser()
    builder = GraphBuilder(repo_path=repo)
    for info in FileTraverser(repo).traverse():
        builder.add_file(parser.parse_file(info, Path(info.abs_path).read_bytes()))
    return {
        t.removeprefix("src/main/java/p/")
        for s, t, d in builder.build().edges(data=True)
        if d.get("edge_type") == "calls" and s == f"src/main/java/p/{caller}"
    }


_BASE = "package p;\npublic class Base {\n  public long millis() { return 1; }\n}\n"


def test_an_inherited_member_beats_a_nested_class_method(tmp_path: Path) -> None:
    files = {
        "Base.java": _BASE,
        "When.java": (
            "package p;\nclass When extends Base {\n"
            "  long plus() { return millis(); }\n"
            "  static class Property {\n    long millis() { return 2; }\n  }\n}\n"
        ),
    }
    assert _calls(tmp_path, files, "When.java::When::plus") == {"Base.java::Base::millis"}


def test_the_outer_class_inherited_member_answers_inside_a_nested_class(tmp_path: Path) -> None:
    files = {
        "Base.java": _BASE,
        "When.java": (
            "package p;\nclass When extends Base {\n"
            "  class Property {\n    long read() { return millis(); }\n  }\n"
            "  static class Other {\n    long millis() { return 2; }\n  }\n}\n"
        ),
    }
    assert _calls(tmp_path, files, "When.java::Property::read") == {"Base.java::Base::millis"}


def test_the_innermost_type_with_the_member_wins(tmp_path: Path) -> None:
    """``Inner`` inherits ``millis``, so the outer class's own ``millis`` is hidden."""
    files = {
        "Base.java": _BASE,
        "When.java": (
            "package p;\nclass When {\n  long millis() { return 3; }\n"
            "  static class Inner extends Base {\n    long read() { return millis(); }\n  }\n}\n"
        ),
    }
    assert _calls(tmp_path, files, "When.java::Inner::read") == {"Base.java::Base::millis"}


def test_an_interface_default_method_is_inherited(tmp_path: Path) -> None:
    files = {
        "Timed.java": ("package p;\ninterface Timed {\n  default long millis() { return 1; }\n}\n"),
        "When.java": (
            "package p;\nclass When implements Timed {\n"
            "  long plus() { return millis(); }\n"
            "  static class Property {\n    long millis() { return 2; }\n  }\n}\n"
        ),
    }
    assert _calls(tmp_path, files, "When.java::When::plus") == {"Timed.java::Timed::millis"}


def test_a_method_of_an_unrelated_class_is_not_called(tmp_path: Path) -> None:
    """``millis`` comes from a base outside the repository."""
    files = {
        "When.java": (
            "package p;\nimport lib.Clock;\nclass When extends Clock {\n"
            "  long plus() { return millis(); }\n"
            "  static class Property {\n    long millis() { return 2; }\n  }\n}\n"
        ),
    }
    assert _calls(tmp_path, files, "When.java::When::plus") == set()


def test_construction_still_reaches_a_nested_and_a_sibling_class(tmp_path: Path) -> None:
    files = {
        "Point.java": "package p;\nclass Point {\n  Point(int x) {}\n}\n",
        "When.java": (
            "package p;\nclass When {\n  void make() { new Property(1); new Point(2); }\n"
            "  static class Property {\n    Property(int x) {}\n  }\n}\n"
        ),
    }
    assert _calls(tmp_path, files, "When.java::When::make") == {
        "When.java::Property::Property",
        "Point.java::Point::Point",
    }


def test_a_static_import_still_binds(tmp_path: Path) -> None:
    files = {
        "Checks.java": (
            "package p;\nclass Checks {\n  static void check(int x) {}\n"
            "  static void other() {}\n}\n"
        ),
        "When.java": (
            "package p;\nimport static p.Checks.check;\nclass When {\n"
            "  void make() { check(1); }\n}\n"
        ),
    }
    assert _calls(tmp_path, files, "When.java::When::make") == {"Checks.java::Checks::check"}


def test_an_anonymous_class_calls_its_own_and_its_base_members(tmp_path: Path) -> None:
    files = {
        "Base.java": _BASE,
        "When.java": (
            "package p;\nclass When {\n"
            "  long millis() { return 3; }\n"
            "  Object make() {\n"
            "    return new Base() {\n"
            "      long own() { return 4; }\n"
            "      long read() { return own() + millis(); }\n"
            "    };\n  }\n}\n"
        ),
    }
    assert _calls(tmp_path, files, "When.java::When::make::Base::read") == {
        "When.java::When::make::Base::own",
        "Base.java::Base::millis",
    }


def test_an_anonymous_class_sees_the_class_around_it(tmp_path: Path) -> None:
    files = {
        "When.java": (
            "package p;\nclass When {\n  void tick() {}\n"
            "  Runnable make() {\n"
            "    return new Runnable() {\n"
            "      public void run() { tick(); }\n    };\n  }\n}\n"
        ),
    }
    caller = "When.java::When::make::Runnable::run"
    assert _calls(tmp_path, files, caller) == {"When.java::When::tick"}


def test_a_chain_started_on_a_construction_or_a_field_is_typed(tmp_path: Path) -> None:
    files = {
        "Builder.java": (
            "package p;\nclass Builder {\n  Builder size(int n) { return this; }\n"
            "  void done() {}\n}\n"
        ),
        "Shelf.java": (
            "package p;\nclass Shelf {\n  Shelf size(int n) { return this; }\n  void done() {}\n}\n"
        ),
        "When.java": (
            "package p;\nclass When {\n  Builder field;\n"
            "  void made() { new Builder().size(1).done(); }\n"
            "  void held() { this.field.size(1).done(); }\n}\n"
        ),
    }
    called = {"Builder.java::Builder::size", "Builder.java::Builder::done"}
    assert called <= _calls(tmp_path, files, "When.java::When::made")
    assert _calls(tmp_path, files, "When.java::When::held") == called


def test_an_inherited_overload_answers_what_the_declared_one_cannot_take(tmp_path: Path) -> None:
    files = {
        "Base.java": "package p;\nclass Base {\n  void f(int a) {}\n}\n",
        "Far.java": "package p;\nclass Far {\n  void f(int a) {}\n}\n",
        "When.java": (
            "package p;\nclass When extends Base {\n"
            "  void f(int a, int b) { f(a); }\n  void g() { f(1, 2); }\n}\n"
        ),
    }
    assert _calls(tmp_path, files, "When.java::When::f") == {"Base.java::Base::f"}
    assert _calls(tmp_path, files, "When.java::When::g") == {"When.java::When::f"}
