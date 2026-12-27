"""A bare Java call names a member of the innermost enclosing type that has one (JLS 15.12.1).

The same-file table is flat and last-wins, so an inherited ``getMillis()``
bound to a nested class's ``getMillis`` in the same file, and a name no
enclosing type has bound to any class that declares it.
"""

from __future__ import annotations

from pathlib import Path

import pytest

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


_CHECKS = (
    "package q;\npublic class Checks {\n  public static void check(int x) {}\n"
    "  public static Checks of() { return null; }\n  public void next() {}\n"
    "  public static class In {\n    public static void deep(int x) {}\n  }\n}\n"
)


@pytest.mark.parametrize(
    ("opened", "body", "expected"),
    [
        ("q.Checks", "check(1);", "Checks::check"),
        ("q.Checks", "of().next();", "Checks::next"),
        ("q.Checks.In", "deep(1);", "In::deep"),
        ("q.Heir", "check(1);", "Checks::check"),
    ],
)
def test_a_static_wildcard_import_opens_a_type(
    tmp_path: Path, opened: str, body: str, expected: str
) -> None:
    files = {
        "../q/Checks.java": _CHECKS,
        "../q/Heir.java": "package q;\npublic class Heir extends Checks {}\n",
        "When.java": (
            f"package p;\nimport static {opened}.*;\nclass When {{\n  void make() {{ {body} }}\n}}\n"
        ),
    }
    assert f"src/main/java/q/Checks.java::{expected}" in _calls(
        tmp_path, files, "When.java::When::make"
    )


def test_same_named_nested_classes_keep_their_own_members(tmp_path: Path) -> None:
    files = {
        "Base.java": _BASE,
        "When.java": (
            "package p;\nclass When {\n"
            "  static class A {\n    static class Builder {\n"
            "      void a() { own(); }\n      void own() {}\n    }\n  }\n"
            "  static class B {\n    static class Builder extends Base {\n"
            "      long b() { return millis(); }\n    }\n  }\n}\n"
        ),
    }
    assert _calls(tmp_path, files, "When.java::Builder::a") == {"When.java::Builder::own"}
    assert _calls(tmp_path, files, "When.java::Builder::b") == {"Base.java::Base::millis"}


def test_a_record_inherits_an_interface_default_method(tmp_path: Path) -> None:
    files = {
        "Timed.java": "package p;\ninterface Timed {\n  default long millis() { return 1; }\n}\n",
        "Base.java": _BASE,
        "When.java": (
            "package p;\nrecord When(int x) implements Timed {\n"
            "  long plus() { return millis(); }\n}\n"
        ),
    }
    assert _calls(tmp_path, files, "When.java::When::plus") == {"Timed.java::Timed::millis"}


@pytest.mark.parametrize(
    ("base", "heading"),
    [
        ("package p;\npublic class Base {\n  private void check(int x) {}\n}\n", "extends Base"),
        ("package r;\npublic class Base {\n  void check(int x) {}\n}\n", "extends r.Base"),
        (
            "package p;\npublic interface Base {\n  static void check(int x) {}\n}\n",
            "implements Base",
        ),
    ],
)
def test_a_member_that_is_not_inherited_does_not_hide_a_static_import(
    tmp_path: Path, base: str, heading: str
) -> None:
    where = "../r/Base.java" if base.startswith("package r") else "Base.java"
    imported = "import static q.Checks.check;\n"
    when = f"class When {heading} {{\n  void make() {{ check(1); }}\n}}\n"
    files = {
        where: base,
        "../q/Checks.java": _CHECKS,
        "When.java": "package p;\n" + imported + when,
    }
    caller = "When.java::When::make"
    assert _calls(tmp_path, files, caller) == {"src/main/java/q/Checks.java::Checks::check"}
    files["When.java"] = "package p;\n" + when
    assert _calls(tmp_path, files, caller) == set()


@pytest.mark.parametrize(
    "body",
    [
        "Object o = new Base() {\n    long x = millis();\n  };",
        "Object o = new Base() {{ millis(); }};",
        "Object o = new Base(new Object() { int y; }) {{ millis(); }};",
        "void make() {\n    class Local extends Base {\n      void run() { millis(); }\n    }\n  }",
    ],
)
def test_a_class_with_no_symbol_reaches_what_it_inherits(tmp_path: Path, body: str) -> None:
    files = {
        "Base.java": _BASE,
        "When.java": "package p;\nclass When {\n  " + body + "\n}\n",
    }
    assert "Base.java::Base::millis" in {
        callee
        for caller in ("When.java::When", "When.java::When::make", "When.java")
        for callee in _calls(tmp_path, files, caller)
    }


@pytest.mark.parametrize(
    "head", ["new Out.Builder().opt()", "((Out.Builder) o).opt()", "new Out.Builder[1][0].opt()"]
)
def test_a_chain_goes_on_past_a_head_with_a_written_type(tmp_path: Path, head: str) -> None:
    files = {
        "Out.java": (
            "package p;\nclass Out {\n  void done() {}\n  static class Builder {\n"
            "    Builder opt() { return this; }\n    Out build() { return null; }\n  }\n}\n"
        ),
        "When.java": (
            f"package p;\nclass When {{\n  void make(Object o) {{ {head}.build().done(); }}\n}}\n"
        ),
    }
    called = _calls(tmp_path, files, "When.java::When::make")
    assert {"Out.java::Builder::build", "Out.java::Out::done"} <= called


def test_the_overload_that_takes_the_arguments_wins_across_supertypes(tmp_path: Path) -> None:
    files = {
        "Mid.java": "package p;\nclass Mid {\n  void f(int a) {}\n}\n",
        "I.java": "package p;\ninterface I {\n  default void f() {}\n}\n",
        "When.java": (
            "package p;\nclass When extends Mid implements I {\n"
            "  void one() { f(1); }\n  void none() { f(); }\n}\n"
        ),
    }
    assert _calls(tmp_path, files, "When.java::When::one") == {"Mid.java::Mid::f"}
    assert _calls(tmp_path, files, "When.java::When::none") == {"I.java::I::f"}


def test_a_default_method_far_up_the_interfaces_is_inherited(tmp_path: Path) -> None:
    files = {f"I{n}.java": f"package p;\ninterface I{n} extends I{n + 1} {{}}\n" for n in range(7)}
    files["I7.java"] = "package p;\ninterface I7 {\n  default void far() {}\n}\n"
    files["When.java"] = "package p;\nclass When implements I0 {\n  void make() { far(); }\n}\n"
    assert _calls(tmp_path, files, "When.java::When::make") == {"I7.java::I7::far"}


def test_a_type_that_closes_on_the_line_of_a_call_does_not_hold_it(tmp_path: Path) -> None:
    files = {
        "Base.java": _BASE,
        "Far.java": "package p;\nclass Far {\n  long millis() { return 5; }\n}\n",
        "When.java": (
            "package p;\nclass When {\n  static class In extends Base { int x; } "
            "long a() { return millis(); }\n  long millis() { return 2; }\n}\n"
        ),
    }
    called = {
        callee
        for caller in ("When.java::When::a", "When.java::When::In")
        for callee in _calls(tmp_path, files, caller)
    }
    assert called == {"When.java::When::millis"}


def test_two_static_imports_of_one_name_both_count(tmp_path: Path) -> None:
    files = {
        "../q/Checks.java": _CHECKS,
        "When.java": (
            "package p;\nimport static q.Checks.check;\nimport static lib.Asserts.check;\n"
            "class When {\n  void make() { check(1); }\n}\n"
        ),
    }
    called = _calls(tmp_path, files, "When.java::When::make")
    assert called == {"src/main/java/q/Checks.java::Checks::check"}


def test_a_class_extends_the_type_its_own_member_type_is_named_after(tmp_path: Path) -> None:
    files = {
        "Base.java": _BASE,
        "When.java": (
            "package p;\nclass When extends Base {\n  long a() { return millis(); }\n"
            "  static class Base {\n    long b() { return millis(); }\n  }\n}\n"
        ),
    }
    assert _calls(tmp_path, files, "When.java::When::a") == {"Base.java::Base::millis"}
    assert _calls(tmp_path, files, "When.java::Base::b") == {"Base.java::Base::millis"}


def test_a_chained_argument_still_picks_the_overload(tmp_path: Path) -> None:
    files = {
        "Clock.java": (
            "package p;\nclass Clock {\n  static Clock get() { return null; }\n"
            "  Era era() { return null; }\n}\nclass Era {}\n"
        ),
        "When.java": (
            "package p;\nclass When {\n  void read(Clock c) {}\n  void read(Era e) {}\n"
            "  void make() { read(Clock.get().era()); }\n}\n"
        ),
    }
    assert "When.java::When::read#1(Era)" in _calls(tmp_path, files, "When.java::When::make")


def test_a_nested_class_extends_past_its_own_member_type(tmp_path: Path) -> None:
    files = {
        "Bar.java": "package p;\nclass Bar {\n  void bf() {}\n}\n",
        "Work.java": (
            "package p;\nclass Work {\n  static class Kid extends Bar {\n"
            "    void g() { bf(); }\n    static class Bar {}\n  }\n}\n"
        ),
    }
    assert _calls(tmp_path, files, "Work.java::Kid::g") == {"Bar.java::Bar::bf"}


@pytest.mark.parametrize(
    "body",
    [
        "class Mid extends Base {}\n    class Loc extends Mid {\n      void run() { millis(); }\n    }",
        "class Mid extends Base {}\n    new Mid() {{ millis(); }};",
        "new @Deprecated Base() {{ millis(); }};",
    ],
)
def test_a_local_class_may_inherit_through_another(tmp_path: Path, body: str) -> None:
    files = {
        "Base.java": _BASE,
        "When.java": f"package p;\nclass When {{\n  void make() {{\n    {body}\n  }}\n}}\n",
    }
    assert "Base.java::Base::millis" in _calls(tmp_path, files, "When.java::When::make")


@pytest.mark.parametrize(
    ("imports", "expected"),
    [("", {"Far.java::Far::zed"}), ("import lib.GenBase;\n", set())],
)
def test_a_supertype_the_index_lacks_keeps_the_match_by_name(
    tmp_path: Path, imports: str, expected: set[str]
) -> None:
    files = {
        "Far.java": "package p;\nclass Far {\n  void zed() {}\n}\n",
        "Work.java": (
            f"package p;\n{imports}class Work extends GenBase {{\n  void go() {{ zed(); }}\n}}\n"
        ),
    }
    assert _calls(tmp_path, files, "Work.java::Work::go") == expected
