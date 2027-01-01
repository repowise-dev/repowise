"""The unused-method pass: which C# methods it reports, and what holds one back."""

from __future__ import annotations

import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from repowise.core.analysis.dead_code import DeadCodeAnalyzer
from repowise.core.analysis.dead_code.finding_helpers import _one_per_place
from repowise.core.analysis.dead_code.models import DeadCodeFindingData, DeadCodeKind
from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder

#: A live caller: ``Main`` is an entry point.
_MAIN = "public static class Program {{\n  public static void Main() {{ {} }}\n}}\n"


def _findings(root: Path, files: dict[str, str], floor: float) -> list[DeadCodeFindingData]:
    for path, text in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text, encoding="utf-8")
    parser, builder, parsed, sources = ASTParser(), GraphBuilder(root), {}, {}
    for info in FileTraverser(root).traverse():
        sources[info.path] = Path(info.abs_path).read_bytes()
        parsed[info.path] = parser.parse_file(info, sources[info.path])
        builder.add_file(parsed[info.path])
    analyzer = DeadCodeAnalyzer(
        builder.build(), parsed_files=parsed, repo_root=root, source_map=sources
    )
    report = analyzer.analyze({"min_confidence": floor})
    return [f for f in report.findings if f.kind is DeadCodeKind.UNUSED_METHOD]


def _methods(root: Path, files: dict[str, str], floor: float = 0.0) -> dict[str, DeadCodeFindingData]:
    return {f.symbol_name: f for f in _findings(root, files, floor)}


def test_overloads_on_one_line_are_one_finding(tmp_path: Path) -> None:
    source = (
        "public class Cache {\n"
        "  public void Purge(int a) { } public void Purge(string s) { }\n"
        "  public void Expire(int a) { }\n"
        "  public void Expire(string s) { }\n}\n"
    )
    found = _findings(tmp_path, {"Cache.cs": source, "Program.cs": _MAIN.format("")}, 0.0)
    assert sorted((f.symbol_name, f.start_line) for f in found) == [
        ("Expire", 3),
        ("Expire", 4),
        ("Purge", 2),
    ]


def test_overloads_on_one_line_get_the_lowest_confidence(tmp_path: Path) -> None:
    files = {
        "README.md": "Call `cache.Purge(1)` to clear it.\n",
        "Program.cs": _MAIN.format(""),
    }
    public, private = "public void Purge(int a) { }", "private void Purge(string s) { }"
    for order in ((public, private), (private, public)):
        source = f"public class Cache {{\n  {' '.join(order)}\n}}\n"
        root = tmp_path / order[0].split()[0]
        (found,) = _findings(root, files | {"Cache.cs": source}, 0.0)
        assert found.confidence == 0.3
        # The other overload still shows when this one is under the threshold.
        (shown,) = _findings(root, files | {"Cache.cs": source}, 0.4)
        assert shown.confidence > 0.3


def test_findings_without_a_span_are_not_merged() -> None:
    lost = DeadCodeFindingData(
        kind=DeadCodeKind.UNUSED_EXPORT,
        file_path="a.py",
        symbol_name="run",
        symbol_kind="function",
        confidence=0.7,
        reason="",
        last_commit_at=None,
        commit_count_90d=0,
        lines=0,
        evidence=[],
        safe_to_delete=False,
        primary_owner=None,
        age_days=None,
    )
    assert len(_one_per_place([lost, lost], 0.4)) == 2
    known = replace(lost, start_line=3, end_line=4)
    assert _one_per_place([known, known], 0.4) == [known]


def test_signatures_the_repository_marks_as_vendored_are_not_judged(tmp_path: Path) -> None:
    files = {
        "engine/stubs/net/list.cs": "public class List {\n  public void Sort() { }\n}\n",
        "Program.cs": _MAIN.format(""),
    }
    assert set(_methods(tmp_path / "plain", files)) == {"Sort"}
    marks = {".gitattributes": "engine/stubs/** linguist-vendored\n"}
    assert not _methods(tmp_path / "marked", files | marks)


def test_a_method_only_dead_methods_use_is_dead(tmp_path: Path) -> None:
    found = _methods(
        tmp_path,
        {
            "Box.cs": (
                "namespace App {\n  public class Box {\n    public void Used() { }\n"
                "    public void Lost() { Helper(); }\n    private void Helper() { }\n  }\n}\n"
            ),
            "Program.cs": _MAIN.format("new App.Box().Used();"),
        },
    )
    assert set(found) == {"Lost", "Helper"}
    assert (found["Lost"].confidence, found["Helper"].confidence) == (0.8, 0.65)
    assert found["Lost"].reason == "Method 'Lost' of 'Box' is not used in this repository"
    assert found["Helper"].reason == "Method 'Helper' of 'Box' is used only by unused methods: Box.Lost"
    assert not any(f.safe_to_delete for f in found.values())


def test_the_reason_names_the_other_half_of_an_interface_member(tmp_path: Path) -> None:
    """Removing one half alone does not compile."""
    source = (
        "public interface IClient {\n  void Stop();\n  void Drop(int a);\n}\n"
        "public class Client : IClient {\n  public void Stop() { }\n"
        "  public void Drop(int a) { Wipe(); }\n  private void Wipe() { }\n}\n"
        "public class Fake : IClient {\n  public void Stop() { }\n  public void Drop(int a) { }\n}\n"
    )
    one = source.partition("public class Fake")[0]
    found = _findings(tmp_path / "one", {"Client.cs": one, "Program.cs": _MAIN.format("")}, 0.0)
    assert [f.reason for f in found if f.symbol_name == "Stop"] == [
        f"Method 'Stop' of '{this}' is not used in this repository. "
        f"It is one member with {other}.Stop: remove both"
        for this, other in (("Client", "IClient"), ("IClient", "Client"))
    ]
    assert [f.reason for f in found if f.symbol_name == "Wipe"] == [
        "Method 'Wipe' of 'Client' is used only by unused methods: Client.Drop"
    ]
    found = _findings(tmp_path / "two", {"Client.cs": source, "Program.cs": _MAIN.format("")}, 0.0)
    reasons = {f.reason.partition(". ")[2] for f in found if f.symbol_name == "Stop"}
    assert reasons == {
        f"It is one member with {others}: remove all"
        for others in ("Client.Stop, Fake.Stop", "Client.Stop, IClient.Stop", "Fake.Stop, IClient.Stop")
    }


@pytest.mark.parametrize(
    ("base", "child"),
    [("void Load(int a)", "void Load(string a)"), ("void Load(int a)", "new void Load(int b)")],
    ids=["other-parameters", "hides-it"],
)
def test_a_namesake_that_stands_alone_is_no_other_half(tmp_path: Path, base: str, child: str) -> None:
    source = (
        f"public class Shelf {{\n  public {base} {{ }}\n}}\n"
        f"public class Rack : Shelf {{\n  public {child} {{ }}\n}}\n"
    )
    found = _findings(tmp_path, {"Shelf.cs": source, "Program.cs": _MAIN.format("")}, 0.0)
    assert sorted(f.reason for f in found) == [
        f"Method 'Load' of '{name}' is not used in this repository" for name in ("Rack", "Shelf")
    ]


def test_a_use_of_a_base_member_is_a_use_of_its_override(tmp_path: Path) -> None:
    found = _methods(
        tmp_path,
        {
            "Shapes.cs": (
                "namespace App {\n  public abstract class Shape {\n    public abstract void Draw();\n"
                "    public abstract void Fold();\n  }\n"
                "  public class Square : Shape {\n    public override void Draw() { }\n"
                "    public override void Fold() { }\n  }\n}\n"
            ),
            "Program.cs": (
                "public static class Program {\n  public static void Main() { Show(null); }\n"
                "  static void Show(App.Shape s) { s.Draw(); }\n}\n"
            ),
        },
    )
    assert set(found) == {"Fold"}


@pytest.mark.parametrize(
    ("member", "extra"),
    [
        ("[Command] public void Kept() { }", {}),
        ("public partial void Kept();", {}),
        ("public void Kept() { }", {"view.xaml": '<Button Click="Kept"/>'}),
        ("public static void Kept() { }", {"gen.tt": "<# Kept(); #>"}),
        ("public void Kept() { }", {"By.cs": 'class By { string N = "Kept"; }'}),
        ("public void Kept() { } public System.Action Go() => Kept;", {}),
        (
            "public static void SetKept(object o) { } public static object KeptProperty;",
            {},
        ),
        (
            'public static void SetKept(object o) { } static object P = X.RegisterAttached("Kept");',
            {},
        ),
    ],
    ids=[
        "attribute",
        "partial",
        "markup",
        "template",
        "string",
        "handed-over",
        "attached-property",
        "attached-registration",
    ],
)
def test_a_method_something_unseen_may_run_is_not_reported(
    tmp_path: Path, member: str, extra: dict[str, str]
) -> None:
    files = {"Box.cs": f"public class Box {{\n  {member}\n  public void Lost() {{ }}\n}}\n", **extra}
    found = _methods(tmp_path, files)
    assert "Lost" in found
    assert not {"Kept", "SetKept"} & set(found)


@pytest.mark.parametrize(
    "given",
    [
        'var bridge = new Bridge(); browser.JavascriptObjectRepository.Register("app", bridge, true);',
        'browser.RegisterJsObject("app", new Bridge());',
        'browser.AddHostObjectToScript(nameof(Bridge), new Bridge());',
        'Bridge bridge = Make(); view.AddHostObjectToScript("app", bridge);',
        "browser.ObjectForScripting = new App.Bridge();",
        'browser.RegisterAsyncJsObject("app", Factory.Create());',
    ],
    ids=["cefsharp", "created", "name-of", "webview2", "web-browser", "type-not-shown"],
)
def test_what_a_page_may_call_is_not_reported(tmp_path: Path, given: str) -> None:
    """The script writes ``app.openFolder()`` in a page, or nowhere in the repository."""
    source = (
        "namespace App {{\n  public class Bridge {{\n    public void OpenFolder() {{ }}\n  }}\n"
        "  public class Window {{\n    public static Bridge Make() {{ return null; }}\n"
        "    public static void Show() {{ {} }}\n  }}\n"
        "  public class Panel {{\n    public void Lost() {{ }}\n  }}\n}}\n"
    )
    files = {"Window.cs": source.format(given), "Program.cs": _MAIN.format("App.Window.Show();")}
    found = _methods(tmp_path, files)
    assert "OpenFolder" not in found
    # Only the type that is given away is held, when the file shows which one it is.
    assert ("Lost" in found) is ("Async" not in given)
    other = _methods(tmp_path / "other", {**files, "Window.cs": source.format('Log.Register("app", x);')})
    assert {"OpenFolder", "Lost"} <= set(other)


def test_an_undecided_call_holds_every_method_it_could_run(tmp_path: Path) -> None:
    found = _methods(
        tmp_path,
        {
            "Box.cs": "public class Box {\n  public void Send(int n) { }\n  public void Lost() { }\n}\n",
            "Program.cs": _MAIN.format("Vendor.Make().Send(1);"),
        },
    )
    assert set(found) == {"Lost"}


def test_a_type_with_a_base_outside_the_repository_keeps_its_open_members(tmp_path: Path) -> None:
    found = _methods(
        tmp_path,
        {
            "Page.cs": (
                "public class Page : Vendor.Widget {\n  public void Render() { }\n"
                "  private void Lost() { }\n}\n"
            )
        },
    )
    assert set(found) == {"Lost"}


def test_a_type_handed_to_a_library_lowers_the_confidence(tmp_path: Path) -> None:
    files = {
        "Bridge.cs": "public class Bridge {\n  public void Ping() { }\n}\n",
        "Program.cs": _MAIN.format('Vendor.Register("b", new Bridge());'),
    }
    assert _methods(tmp_path, files)["Ping"].confidence == 0.3
    assert not _methods(tmp_path, files, floor=0.4)


def test_a_member_of_a_com_interface_holds_its_place(tmp_path: Path) -> None:
    found = _methods(
        tmp_path,
        {
            "Com.cs": (
                'public static class Com {\n  [ComImport, Guid("77-0a"), InterfaceType(Kind.Unknown)]\n'
                "  private interface IFactory {\n    void Slot();\n  }\n"
                "  public static void Lost() { }\n}\n"
            )
        },
    )
    assert set(found) == {"Lost"}


def test_a_unity_project_is_not_judged(tmp_path: Path) -> None:
    files = {
        "ProjectSettings/ProjectVersion.txt": "m_EditorVersion: 2022.3.1f1\n",
        "Assets/Box.cs": "public class Box {\n  public void Lost() { }\n}\n",
    }
    assert not _methods(tmp_path, files)


def test_a_static_get_is_no_attached_property(tmp_path: Path) -> None:
    source = "public class Box {\n  static object Property;\n  public static void Get() { }\n}\n"
    assert set(_methods(tmp_path, {"Box.cs": source})) == {"Get"}


def test_a_script_of_a_unity_package_is_not_judged(tmp_path: Path) -> None:
    script = "using UnityEngine;\npublic class Spin : MonoBehaviour {\n  void Update() { }\n}\n"
    plain = "public class Box {\n  public void Lost() { }\n}\n"
    assert set(_methods(tmp_path, {"Runtime/Spin.cs": script, "Box.cs": plain})) == {"Lost"}


def test_a_method_of_a_test_file_is_not_judged_but_its_use_counts(tmp_path: Path) -> None:
    found = _methods(
        tmp_path,
        {
            "src/Box.cs": "public class Box {\n  public void Checked() { }\n  public void Lost() { }\n}\n",
            "tests/BoxTests.cs": (
                "public class BoxTests {\n  [Fact] public void Works() { new Box().Checked(); }\n"
                "  void Idle() { }\n}\n"
            ),
        },
    )
    assert set(found) == {"Lost"}


def test_the_open_members_of_a_package_are_its_interface(tmp_path: Path) -> None:
    found = _methods(
        tmp_path,
        {
            "Lib.csproj": "<Project><PropertyGroup><PackageId>Lib</PackageId></PropertyGroup></Project>",
            "Box.cs": "namespace Lib {\n  public class Box {\n"
            "    public void Open() { }\n    internal void Shut() { }\n  }\n}\n",
        },
    )
    assert set(found) == {"Shut"}


def test_a_base_two_types_share_the_name_of_may_be_either(tmp_path: Path) -> None:
    contract = "namespace {} {{\n  public interface IMaker {{ void Make(); }}\n}}\n"
    maker = (
        "namespace {} {{\n  public class Maker{} : IMaker {{\n    public void Make() {{ }}\n"
        "    public void Run() {{ Make(); }}\n  }}\n}}\n"
    )
    found = _methods(
        tmp_path,
        {
            "admin/IMaker.cs": contract.format("Admin"),
            "web/IMaker.cs": contract.format("Web"),
            "admin/Maker.cs": maker.format("Admin", "A"),
            "Program.cs": _MAIN.format("new Admin.MakerA().Run();"),
        },
    )
    assert "Make" not in found


def test_overloads_of_as_many_parameters_stand_together(tmp_path: Path) -> None:
    found = _methods(
        tmp_path,
        {
            "Clock.cs": (
                "using System;\nnamespace App {\n  public static class Clock {\n"
                "    public static string Utc(int at) => null;\n"
                "    public static string Utc(int? at) => null;\n"
                "    public static string Utc(int at, int zone) => null;\n  }\n}\n"
            ),
            "Program.cs": _MAIN.format("App.Clock.Utc(1);"),
        },
    )
    assert (found["Utc"].start_line, len(found)) == (6, 1)


def test_code_a_documentation_page_embeds_is_not_judged(tmp_path: Path) -> None:
    files = {
        "src/Shown.cs": "class Shown {\n  public static void Sample() {\n    #region retry\n    #endregion\n  }\n}\n",
        "docs/retry.md": "<!-- snippet: retry -->\n",
    }
    assert not _methods(tmp_path, files)
    (tmp_path / "docs/retry.md").unlink()
    del files["docs/retry.md"]
    assert set(_methods(tmp_path, files)) == {"Sample"}


def test_a_file_the_index_skipped_can_call_the_other_half_of_a_type(tmp_path: Path) -> None:
    found = _methods(
        tmp_path,
        {
            "Form.cs": "partial class Form1 {\n  private void SetUp() { }\n  private void Lost() { }\n}\n",
            "Form.g.cs": "// <auto-generated/>\npartial class Form1 {\n  void Init() { SetUp(); }\n}\n",
        },
    )
    assert "SetUp" not in found
    assert "Lost" in found


def test_what_git_ignores_does_not_change_the_answer(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    files = {
        ".gitignore": "*.log\n",
        "Box.cs": "class Box {\n  public void LostThing() { }\n  public void KeptThing() { }\n}\n",
        "run.log": "at Box.LostThing()\n",
        "app.config": '<add handler="Box.KeptThing"/>\n',
    }
    _methods(tmp_path, files)
    subprocess.run(["git", "-C", str(tmp_path), "add", "Box.cs", ".gitignore"], check=True)
    assert set(_methods(tmp_path, files)) == {"LostThing"}


@pytest.mark.parametrize(
    "source",
    [
        "static class Q {\n  public static int Select(this int a, System.Func<int, int> f) => a;\n}\n",
        "class OrderHandler {\n  public static void Handle(string order) { }\n}\n",
        "class Paging {\n  public static Paging BindAsync(object context) => null;\n}\n",
        "record Key(int Id) {\n  private bool PrintMembers(StringBuilder b) => true;\n}\n",
        "[InterpolatedStringHandler]\nstruct Log {\n  public void AppendLiteral(string s) { }\n}\n",
    ],
)
def test_a_name_the_compiler_or_a_host_calls_is_not_reported(tmp_path: Path, source: str) -> None:
    assert not _methods(tmp_path, {"A.cs": source})


def test_a_generic_interface_and_its_plain_base_of_the_same_name_are_one_family(tmp_path: Path) -> None:
    source = (
        "interface ISetting { void Reload(); }\ninterface ISetting<T> : ISetting { }\n"
        "class Setting<T> : ISetting<T> {\n  public void Reload() { }\n}\n"
    )
    main = _MAIN.format("new Setting<int>().Reload();")
    assert not _methods(tmp_path, {"A.cs": source, "Program.cs": main})
