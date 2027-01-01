"""The unused-method pass on Java: off unless asked for, what it reports, what holds one back."""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core.analysis.dead_code import DeadCodeAnalyzer
from repowise.core.analysis.dead_code.models import DeadCodeFindingData, DeadCodeKind
from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder

#: A type nothing touches: that it is listed shows that the pass ran.
_SPARE = {"Spare.java": "class Spare {\n  void spare() { }\n}\n"}


def _analyzer(root: Path, files: dict[str, str]) -> DeadCodeAnalyzer:
    for path, text in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text, encoding="utf-8")
    parser, builder, parsed, sources = ASTParser(), GraphBuilder(root), {}, {}
    for info in FileTraverser(root).traverse():
        sources[info.path] = Path(info.abs_path).read_bytes()
        parsed[info.path] = parser.parse_file(info, sources[info.path])
        builder.add_file(parsed[info.path])
    return DeadCodeAnalyzer(
        builder.build(), parsed_files=parsed, repo_root=root, source_map=sources
    )


def _methods(root: Path, files: dict[str, str]) -> dict[str, DeadCodeFindingData]:
    """The findings by ``Type.method``, as the option asks for them."""
    report = _analyzer(root, files).analyze({"min_confidence": 0.0, "detect_java_methods": True})
    found = [f for f in report.findings if f.kind is DeadCodeKind.UNUSED_METHOD]
    return {f"{Path(f.file_path).stem}.{f.symbol_name}": f for f in found}


_BOX = "class Box {{\n  {}\n  void lost() {{ }}\n}}\n"


def test_java_methods_are_judged_only_when_asked_for(tmp_path: Path) -> None:
    analyzer = _analyzer(tmp_path, {"Box.java": _BOX.format("")})
    for config in (None, {"min_confidence": 0.0}, {"detect_unused_methods": True}):
        report = analyzer.analyze(config)
        assert not [f for f in report.findings if f.kind is DeadCodeKind.UNUSED_METHOD]
    off = {"detect_unused_methods": False, "detect_java_methods": True}
    assert not [f for f in analyzer.analyze(off).findings if f.kind is DeadCodeKind.UNUSED_METHOD]


def test_a_method_only_dead_methods_use_is_dead(tmp_path: Path) -> None:
    found = _methods(
        tmp_path,
        {
            "Box.java": "class Box {\n  void used() { }\n  void lost() { helper(); }\n"
            "  private void helper() { }\n}\n",
            "App.java": "class App {\n  public static void main(String[] a) { new Box().used(); }\n}\n",
        },
    )
    assert set(found) == {"Box.lost", "Box.helper"}
    assert (found["Box.lost"].confidence, found["Box.helper"].confidence) == (0.8, 0.65)
    assert not any(f.safe_to_delete for f in found.values())


_STORE = "interface Store {\n  void load();\n  void purge(String key);\n}\n"
_APP = "class App {\n  public static void main(String[] a) { run(null); }\n  static void run(Store s) { s.load(); }\n}\n"


def _store(name: str, more: str = "") -> str:
    return (
        f"class {name} implements Store {{\n  @Override public void load() {{ }}\n"
        f"  @Override public void purge(String key) {{ }}\n{more}}}\n"
    )


def test_an_interface_method_is_listed_with_its_implementations(tmp_path: Path) -> None:
    files = {
        "Store.java": _STORE,
        "Disk.java": _store("Disk"),
        "Memory.java": _store("Memory"),
        "App.java": _APP,
    }
    found = _methods(tmp_path, files)
    assert set(found) == {"Store.purge"}
    assert found["Store.purge"].reason == (
        "Method 'purge' of 'Store' is not used in this repository. "
        "It is one member with Disk.purge, Memory.purge: remove all"
    )
    assert found["Store.purge"].evidence[1:] == [
        "Remove with it: Disk.java:3", "Remove with it: Memory.java:3",
    ]  # fmt: skip


def test_the_callers_of_an_override_are_named_on_its_base(tmp_path: Path) -> None:
    source = (
        "class Base {\n  void purge() { }\n}\n"
        "class Sub extends Base {\n  void purge() { }\n  void cleanup() { purge(); }\n}\n"
    )
    found = _methods(tmp_path, {"Base.java": source})
    assert set(found) == {"Base.purge", "Base.cleanup"}
    assert "is used only by unused methods: Sub.cleanup. It is one member with Sub.purge" in (
        found["Base.purge"].reason
    )


@pytest.mark.parametrize(
    ("base", "override", "together"),
    [
        ("String key", "Sub this, final String key", True),
        ("String key", "Sub this /* receiver */, String key", True),
        ("String key", '@Tag("https://x(") String key', True),
        ("T... keys", "String... keys", True),
        ("String [ ] keys", "String key", False),
        ("java.util.Map<String, int[]> m", "Map<String, int[]> m", True),
        ("String... keys", "String key", False),
        ("String[] keys", "String key", False),
    ],
)
def test_only_an_override_of_the_same_parameters_goes_with_its_base(
    tmp_path: Path, base: str, override: str, together: bool
) -> None:
    source = (
        f"abstract class Base<T> {{\n  abstract void purge({base});\n}}\n"
        f"class Sub extends Base<String> {{\n  void purge({override}) {{ }}\n}}\n"
    )
    found = _methods(tmp_path, {"src(v2)/Base.java": source})
    assert set(found) == ({"Base.purge"} if together else set())


def test_a_method_another_package_cannot_see_is_not_overridden(tmp_path: Path) -> None:
    files = {
        "a/Base.java": "package a;\npublic class Base {\n  void purge() { }\n}\n",
        "b/Sub.java": "package b;\nimport a.Base;\nclass Sub extends Base {\n  void purge() { }\n}\n",
    }
    assert not _methods(tmp_path / "apart", files)
    marked = {path: f"/* notice */ {text}" for path, text in files.items()}
    assert not _methods(tmp_path / "marked", marked)
    files["b/Sub.java"] = files["b/Sub.java"].replace("package b;", "package a;")
    assert set(_methods(tmp_path / "same", files)) == {"Base.purge"}


@pytest.mark.parametrize(
    ("path", "text"),
    [
        ("Use.java", "class Use {\n  void go(Disk d) { d.purge(\"a\"); }\n  static { new Use().go(null); }\n}\n"),
        ("src/test/java/FakeTest.java", _store("FakeTest")),
        (
            "Anon.java",
            "class Anon {\n  static Store s = new Store() {\n    public void load() { }\n"
            "    public void purge(String key) { }\n  };\n}\n",
        ),
        (
            "Local.java",
            "class Local {\n  static void main(String[] a) {\n    class Inner implements Store {\n"
            "      public void load() { }\n      public void purge(String key) { }\n    }\n  }\n}\n",
        ),
        ("Kt.kt", "class Kt : Store {\n  override fun load() { }\n  override fun purge(key: String) { }\n}\n"),
        (
            "Other.java",
            "interface Other {\n  void purge(String key);\n  void more();\n}\n"
            "class Both implements Store, Other {\n  public void load() { }\n  public void more() { }\n"
            "  public void purge(String key) { }\n}\n",
        ),
        (
            "Base.java",
            "class Base {\n  public void purge(String key) { }\n}\n"
            "class Heir extends Base implements Store {\n  public void load() { }\n}\n",
        ),
        ("Ext.java", "class Ext extends lib.Thing implements Store {\n  public void load() { }\n  public void purge(String key) { }\n}\n"),
        ("By.java", "@Uses(Disk.class)\nclass By { }\n"),
    ],
    ids=["used", "test", "anonymous", "local", "kotlin", "two-interfaces", "inherited", "outside-base", "named-in-annotation"],
)
def test_an_interface_method_with_an_implementation_that_must_stay_is_held(
    tmp_path: Path, path: str, text: str
) -> None:
    files = {"Store.java": _STORE, "Disk.java": _store("Disk"), "App.java": _APP, path: text}
    assert not {f for f in _methods(tmp_path, files) if f.endswith(".purge")}


def test_a_method_a_lambda_implements_beside_a_default_overload_is_held(tmp_path: Path) -> None:
    source = (
        "interface Task {\n  void execute(String s);\n  default void execute(int i) { }\n}\n"
        "class App {\n  Task t = s -> { };\n}\n"
    )
    assert set(_methods(tmp_path, {"Task.java": source, **_SPARE})) == {"Spare.spare"}


def test_a_method_a_lambda_may_implement_is_held(tmp_path: Path) -> None:
    files = {
        "Task.java": "interface Task {\n  void work();\n  void reset();\n}\n",
        "Quick.java": "interface Quick extends Task {\n  default void reset() { }\n}\n",
        "App.java": "class App {\n  public static void main(String[] a) { Quick q = () -> { }; }\n}\n",
        **_SPARE,
    }
    assert set(_methods(tmp_path, files)) == {"Spare.spare", "Task.reset"}


def test_the_body_of_an_enum_constant_goes_with_the_enum_method(tmp_path: Path) -> None:
    source = (
        "enum Step {\n  START {\n    @Override Step after() { return END; }\n  },\n  END;\n"
        "  Step after() { return START; }\n}\n"
    )
    found = _methods(tmp_path / "dead", {"Step.java": source})
    assert set(found) == {"Step.after"}
    assert found["Step.after"].start_line == 6
    assert found["Step.after"].evidence[1:] == ["Remove with it: Step.java:3"]
    use = "class App {\n  public static void main(String[] a) { Step.START.after(); }\n}\n"
    assert not _methods(tmp_path / "used", {"Step.java": source, "App.java": use})


@pytest.mark.parametrize(
    ("member", "extra"),
    [
        ("@Scheduled void kept() { }", {}),
        ("void kept(@Observes Event e) { }", {}),
        ("native void kept();", {}),
        ("@Override public void kept() { }", {}),
        ("public void close() { }", {}),
        ("private int kept; int getKept() { return kept; }", {}),
        ("int getKept() { return 1; }", {"Main.kt": "fun size(b: Box) = b.kept\n"}),
        ("int getKept() { return 1; }", {"res/form.xml": '<Text text="@{box.kept}"/>'}),
        ("void kept() { }", {"beans.xml": '<bean class="Box" init-method="kept"/>'}),
        ("void kept() { }", {"By.java": 'class By { String n = "kept"; }'}),
        ("static void kept() { } Runnable r = Box::kept;", {}),
        (
            "void doKept() { }",
            {"By.java": 'class By { Object o(String k) { return getMethod("do" + k); } }'},
        ),
        ("void kept() { }", {"By.java": "@Uses(Box.class) class By { }"}),
        ("void kept() { }", {"By.java": "@Uses(label = \"(\", of = {Spare.class, Box.class}) class By { }"}),
        ("int getId() { return 1; }", {"Main.kt": "fun size(b: Box) = b.id\n"}),
        ("int getURL() { return 1; }", {"Main.kt": "fun size(b: Box) = b.url\n"}),
        ("public static void premain(String args) { }", {}),
        ("void kept() { }", {"cb.c": 'void f() { GetMethodID(e, c, "kept", "()V"); }\n'}),
        ("int kept() { return 1; }", {"page.mustache": "Total: {{kept}}\n"}),
    ],
    ids=[
        "annotation", "observer", "native", "override-of-nothing", "jdk-base", "field-accessor",
        "kotlin-property", "layout-property", "xml-method", "string", "method-reference",
        "built-name", "named-in-annotation", "second-in-annotation", "short-property", "acronym-property",
        "agent", "native-code", "template",
    ],
)  # fmt: skip
def test_a_method_something_unseen_may_run_is_not_reported(
    tmp_path: Path, member: str, extra: dict[str, str]
) -> None:
    if "Spare.class" in str(extra):
        extra = {**extra, "Spare2.java": "class Spare2 {\n  void spare() { }\n}\n"}
    found = set(_methods(tmp_path, {"Box.java": _BOX.format(member), **_SPARE, **extra}))
    assert found & {"Spare.spare", "Spare2.spare"}
    assert not {f for f in found if f.startswith("Box.")} - {"Box.lost"}
    if "By.java" not in extra:
        assert "Box.lost" in found


def test_a_property_no_field_backs_is_less_sure(tmp_path: Path) -> None:
    source = (
        "class Box {\n  public int getCount() { return 1; }\n  public int getItem(int i) { return i; }\n"
        "  public static int getMax() { return 1; }\n}\n"
    )
    found = _methods(tmp_path, {"Box.java": source})
    assert "may read the property 'count'" in found["Box.getCount"].evidence[0]
    assert {n: f.confidence for n, f in found.items()} == {
        "Box.getCount": 0.65, "Box.getItem": 0.8, "Box.getMax": 0.8,
    }  # fmt: skip


def test_methods_code_enumerates_are_held_with_the_inherited_ones(tmp_path: Path) -> None:
    files = {
        "Box.java": _BOX.format("").replace("void", "public void"),
        "Crate.java": "class Crate extends Box {\n  public void gone() { }\n}\n",
        "Lid.java": "class Lid {\n  public void kept() { }\n}\n",
        "Jar.java": "class Jar {\n  void spare() { }\n}\n",
        "By.java": "class By {\n  Object log = LogFactory.getLog(Jar.class);\n  Object own = getLog(Lid.class.getMethods());\n  Object all = (Crate.class).getMethods();\n}\n",
        "Own.java": "class Own {\n  Object all() { return getClass().getDeclaredMethods(); }\n  void kept() { }\n}\n"
        "class Heir extends Own {\n  void more() { }\n}\n",
    }
    assert set(_methods(tmp_path, files)) == {"Jar.spare"}
    # ``getMethods`` lists only the public ones.
    found = _methods(
        tmp_path / "hidden",
        {"Lid.java": "class Lid {\n  void unlisted() { }\n}\n", "By.java": files["By.java"]},
    )
    assert set(found) == {"Lid.unlisted"}


def test_the_methods_of_a_management_interface_are_held(tmp_path: Path) -> None:
    files = {
        "CacheMBean.java": "interface CacheMBean {\n  void flush();\n  int size();\n}\n",
        "Cache.java": "class Cache implements CacheMBean {\n  public void flush() { }\n"
        "  public int size() { return 1; }\n}\n",
        **_SPARE,
    }
    assert set(_methods(tmp_path, files)) == {"Spare.spare"}


def test_a_type_marked_for_a_reader_holds_its_methods(tmp_path: Path) -> None:
    for mark in ("@Entity", "@RestController", "@DatabaseView"):
        source = f"{mark}\n{_BOX.format('')}"
        assert not _methods(tmp_path / mark[1:], {"Box.java": source})
    assert set(_methods(tmp_path / "plain", {"Box.java": _BOX.format("")})) == {"Box.lost"}


@pytest.mark.parametrize(
    "build",
    [
        "plugins { id 'java'\n id 'com.vanniktech.maven.publish' }\n",
        "plugins { id 'application'\n id 'maven-publish' }\n"
        "publishing { publications { app(MavenPublication) { from components.java } } }\n",
    ],
    ids=["library", "application"],
)
def test_the_open_methods_of_a_published_module_are_its_interface(tmp_path: Path, build: str) -> None:
    files = {
        "lib/build.gradle": build,
        "lib/src/main/java/Box.java": "public class Box {\n  public void open() { }\n  void inside() { }\n}\n",
    }
    assert set(_methods(tmp_path, files)) == {"Box.inside"}
