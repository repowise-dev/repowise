"""What the type engine's C# calls keep alive in the dead-code report."""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core.analysis.dead_code import DeadCodeAnalyzer
from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder
from repowise.core.ingestion.open_calls import OpenCalls
from tests.unit._open_calls import open_calls


def _analyzed(root: Path, files: dict[str, str]) -> DeadCodeAnalyzer:
    for path, text in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text, encoding="utf-8")
    parser, builder, parsed = ASTParser(), GraphBuilder(root), {}
    for info in FileTraverser(root).traverse():
        parsed[info.path] = parser.parse_file(info, Path(info.abs_path).read_bytes())
        builder.add_file(parsed[info.path])
    return DeadCodeAnalyzer(builder.build(), parsed_files=parsed, repo_root=root)


def _reported(root: Path, files: dict[str, str]) -> set[str]:
    return {f.symbol_name for f in _analyzed(root, files).analyze().findings if f.symbol_name}


def test_a_type_whose_constructor_a_call_leaves_open_is_used(tmp_path: Path) -> None:
    """One of the two constructors runs, and nobody can say which, so there is no edge."""
    found = _reported(
        tmp_path,
        {
            "Job.cs": "public class Job {\n  public Job(int n) { }\n  public Job(string s) { }\n}\n",
            "Lost.cs": "public class Lost {\n  public Lost(int n) { }\n}\n",
            "Box.cs": (
                "public class Box {\n  public class Inner {\n"
                "    public Inner(int n) { }\n    public Inner(string s) { }\n  }\n}\n"
            ),
            "Use.cs": (
                "public class Use {\n  public void Go() {\n"
                "    new Job(Vendor.Value());\n    new Box.Inner(Vendor.Value());\n  }\n}\n"
            ),
        },
    )
    assert "Lost" in found
    assert not {"Job", "Inner"} & found


def test_a_nested_type_that_is_only_constructed_is_used(tmp_path: Path) -> None:
    found = _reported(
        tmp_path,
        {
            "Actions.cs": (
                "public abstract class Act {\n"
                "  public class Later : Act {\n    public Later(int n) { }\n  }\n"
                "  public class Lost : Act {\n    public Lost(int n) { }\n  }\n}\n"
            ),
            "Use.cs": "public class Use {\n  public Act Go() => new Act.Later(1);\n}\n",
        },
    )
    assert "Lost" in found
    assert "Later" not in found


def test_a_type_of_another_dotnet_language_is_used(tmp_path: Path) -> None:
    project = (
        '<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup><TargetFramework>net8.0'
        "</TargetFramework></PropertyGroup>{}</Project>"
    )
    reference = '<ItemGroup><ProjectReference Include="../lib/lib.vbproj"/></ItemGroup>'
    files = {
        "lib/lib.vbproj": project.format(""),
        "lib/Calc.vb": (
            "Namespace LibN\nPublic Class Calc\n  Public Function Add(a As Integer) As Integer\n"
            "    Return a\n  End Function\n  Public Shared Sub Boot()\n  End Sub\nEnd Class\n"
            "Public Class Lost\nEnd Class\nEnd Namespace\n"
        ),
        "app/app.csproj": project.format(reference),
        "app/Use.cs": (
            "using LibN;\nnamespace App;\npublic class Use {\n  public void Go() {\n"
            "    var c = new Calc();\n    c.Add(1);\n    Calc.Boot();\n  }\n}\n"
        ),
    }
    found = _analyzed(tmp_path, files)
    calls = {
        target.partition("::")[2]
        for source, target, data in found.graph.edges(data=True)
        if data["edge_type"] == "calls" and source.startswith("app/")
    }
    assert calls == {"LibN::Calc", "Calc::Add", "Calc::Boot"}
    names = {f.symbol_name for f in found.analyze().findings}
    assert "Lost" in names
    assert "Calc" not in names


def test_a_call_left_undecided_is_recorded_with_what_it_may_run(tmp_path: Path) -> None:
    files = {
        "Job.cs": (
            "public class Job {\n  public void Run(int n) { }\n  public void Run(string s) { }\n"
            "  public void Go() { Run(Vendor.Value()); Run(1); }\n}\n"
        )
    }
    (call,) = [c for c in open_calls(_analyzed(tmp_path, files).graph) if c.name == "Run"]
    assert (call.name, call.caller, call.line) == ("Run", "Job.cs::Job::Go", 4)
    assert (call.reason, call.closed) == ("overload", True)
    assert {c.partition("#")[0] for c in call.candidates} == {"Job.cs::Job::Run"}
    assert len(call.candidates) == 2


def _calls(root: Path, library: str, text: str, use: str) -> set[str]:
    """What the C# project's calls run in the *library* project of another language."""
    reference = f'<ItemGroup><ProjectReference Include="../lib/lib.{library}proj"/></ItemGroup>'
    compiled = '<ItemGroup><Compile Include="Code.fs"/></ItemGroup>' if library == "fs" else ""
    project = '<Project Sdk="Microsoft.NET.Sdk">{}</Project>'
    files = {
        f"lib/lib.{library}proj": project.format(compiled),
        f"lib/Code.{library}": text,
        "app/app.csproj": project.format(reference),
        "app/Use.cs": use,
    }
    return {
        target.partition("::")[2]
        for source, target, data in _analyzed(root, files).graph.edges(data=True)
        if data["edge_type"] == "calls" and source.startswith("app/")
    }


def test_the_modules_and_types_of_fsharp_are_called(tmp_path: Path) -> None:
    library = (
        "namespace LibN\n\nmodule Utils =\n    let twice (a: int) = a * 2\n"
        "    module Deep =\n        let thrice (a: int) = a * 3\n\n"
        "type Calc() =\n    member this.Add(a: int) = a\n"
    )
    use = (
        "using LibN;\nnamespace App;\npublic class Use {\n  public void Go() {\n"
        "    Utils.twice(1);\n    Utils.Deep.thrice(1);\n    new Calc().Add(1);\n  }\n}\n"
    )
    assert _calls(tmp_path, "fs", library, use) >= {
        "Utils::twice",
        "Utils.Deep::thrice",
        "Calc::Add",
    }


def test_a_file_that_is_one_fsharp_module_is_called(tmp_path: Path) -> None:
    library = "module LibN.Tools\n\nlet once (a: int) = a\n"
    use = (
        "using LibN;\nusing static LibN.Tools;\nnamespace App;\npublic class Use {\n"
        "  public void Go() { Tools.once(1); }\n  public void Bare() { once(1); }\n}\n"
    )
    assert _calls(tmp_path, "fs", library, use) == {"once"}


def test_what_follows_a_nested_vb_namespace_is_outside_of_it(tmp_path: Path) -> None:
    library = (
        "Namespace A\nNamespace B\nPublic Class In1\n  Public Sub M()\n  End Sub\nEnd Class\n"
        "End Namespace\nPublic Class After(Of T)\n  Public Sub N()\n  End Sub\nEnd Class\n"
        "End Namespace\n"
    )
    use = (
        "using A;\nusing Vendor;\nnamespace App;\npublic class Use {\n"
        "  public void Go(A.B.In1 one, After<int> two) { one.M(); two.N(); }\n}\n"
    )
    assert _calls(tmp_path, "vb", library, use) == {"In1::M", "After::N"}


@pytest.mark.parametrize(
    ("call", "called"),
    [
        ("Utils.Twice(1);", {"Utils::Twice"}),
        ("LibN.Utils.Twice(1);", {"Utils::Twice"}),
        ("Twice(1);", {"Utils::Twice"}),
        ("Utils.Shout(s);", {"Utils::Shout"}),
        # An instance's method is not called on the type.
        ("Plain.Shown();", set()),
    ],
)
@pytest.mark.parametrize(
    "before", ["", '<Obsolete("Class Utils")> ', '<Obsolete("Class Utils")>\n']
)
def test_the_members_of_a_vb_module_are_static(
    tmp_path: Path, call: str, called: set[str], before: str
) -> None:
    library = (
        f"Namespace LibN\n{before}Public Module Utils\n"
        "  Public Function Twice(a As Integer) As Integer\n    Return a\n  End Function\n"
        "  <Extension>\n  Public Sub Shout(s As String)\n  End Sub\nEnd Module\n"
        "Public Class Plain\n  Public Sub Shown()\n  End Sub\nEnd Class\nEnd Namespace\n"
    )
    use = (
        "using LibN;\nusing static LibN.Utils;\nnamespace App;\n"
        f"public class Use {{\n  public void Go(string s) {{ {call} }}\n}}\n"
    )
    assert _calls(tmp_path, "vb", library, use) == called


def test_a_call_of_an_unknown_receiver_is_open_for_any_member_of_its_name(tmp_path: Path) -> None:
    files = {
        "Job.cs": (
            "using Vendor;\npublic class Job {\n  public void Run() { }\n"
            "  public void Go(Store s) { s.Find().Run(); s.Find().Save(); }\n}\n"
        )
    }
    graph = _analyzed(tmp_path, files).graph
    assert {(c.name, c.closed, c.candidates) for c in open_calls(graph)} >= {("Run", False, ())}
    (found,) = OpenCalls(graph).reaching("Job.cs::Job::Run")
    assert found.caller == "Job.cs::Job::Go"


def test_a_type_of_an_unseen_project_does_not_hide_a_namespace(tmp_path: Path) -> None:
    project = '<Project Sdk="Microsoft.NET.Sdk">{}</Project>'
    reference = '<ItemGroup><ProjectReference Include="../ftp/ftp.csproj"/></ItemGroup>'
    texts = (
        "namespace Store.Texts;\ninternal static class Disk { public static void Title() { } }\n"
    )
    use = "namespace Store;\nclass {0} {{\n  void Go() {{ Texts.{1}(); }}\n}}\n"
    files = {
        "ftp/ftp.csproj": project.format(""),
        "ftp/Texts.cs": "namespace Store;\npublic static class Texts { public static void Name() { } }\n",
        "ftp/Ftp.cs": use.format("Ftp", "Name"),
        "disk/disk.csproj": project.format(""),
        "disk/Texts.cs": texts,
        "disk/Disk.cs": use.format("Disk", "Disk.Title"),
        "app/app.csproj": project.format(reference),
        "app/App.cs": use.format("App", "Name"),
        # No project says what this file sees.
        "loose/Loose.cs": use.format("Loose", "Name"),
    }
    calls = {
        (source, target)
        for source, target, kind in _analyzed(tmp_path, files).graph.edges(data="edge_type")
        if kind == "calls"
    }
    assert calls == {
        ("ftp/Ftp.cs::Ftp::Go", "ftp/Texts.cs::Texts::Name"),
        ("disk/Disk.cs::Disk::Go", "disk/Texts.cs::Disk::Title"),
        ("app/App.cs::App::Go", "ftp/Texts.cs::Texts::Name"),
        ("loose/Loose.cs::Loose::Go", "ftp/Texts.cs::Texts::Name"),
    }


@pytest.mark.parametrize("reference", ["", '<ProjectReference Include="../other/other.csproj"/>'])
def test_a_namespace_of_an_unseen_project_does_not_hide_an_imported_type(
    tmp_path: Path, reference: str
) -> None:
    project = '<Project Sdk="Microsoft.NET.Sdk"><ItemGroup>{}</ItemGroup></Project>'
    files = {
        "other/other.csproj": project.format(""),
        "other/Late.cs": "namespace Store.Texts;\npublic static class Late { }\n",
        "disk/disk.csproj": project.format(reference),
        "disk/Texts.cs": (
            "namespace Store.Disk.General;\nstatic class Texts { public static void Title() { } }\n"
        ),
        "disk/Disk.cs": (
            "using Store.Disk.General;\nnamespace Store.Disk;\n"
            "class Drive {\n  void Go() { Texts.Title(); }\n}\n"
        ),
    }
    calls = [
        target
        for _, target, kind in _analyzed(tmp_path, files).graph.edges(data="edge_type")
        if kind == "calls"
    ]
    # With the reference, ``Store.Texts`` is met first, and the file does not compile.
    assert calls == ([] if reference else ["disk/Texts.cs::Texts::Title"])


def test_an_async_lambda_may_return_what_converts_to_the_value_of_the_task(tmp_path: Path) -> None:
    files = {
        "Job.cs": (
            "using System;\nusing System.Threading.Tasks;\n"
            "public interface IResult { }\npublic interface IBackup : IResult { }\n"
            "public class Controller {\n"
            "  public Task<IBackup> BackUp() => null;\n  public Task<int> Count() => null;\n}\n"
            "public class Job {\n"
            "  Task Run(Func<Controller, Task<IResult>> work) => null;\n"
            "  Task Good() => Run(async c => await c.BackUp());\n}\n"
        )
    }
    calls = {
        (source.rpartition("::")[2], target.rpartition("::")[2])
        for source, target, kind in _analyzed(tmp_path, files).graph.edges(data="edge_type")
        if kind == "calls"
    }
    assert calls == {("Good", "Run"), ("Good", "BackUp")}


def test_a_type_nobody_read_does_not_hide_a_known_namespace(tmp_path: Path) -> None:
    generated = "// <auto-generated/>\nnamespace Vendor.Bus;\npartial class Service { }\n"
    files = {
        "App.csproj": '<Project Sdk="Microsoft.NET.Sdk"></Project>',
        "Bus.g.cs": generated,
        "Service.cs": (
            "namespace Shop.Service;\npublic static class Start { public static void Go() { } }\n"
        ),
        "App.cs": "namespace Shop.Host;\nclass App {\n  void Run() { Shop.Service.Start.Go(); }\n}\n",
    }
    calls = [
        target
        for _, target, kind in _analyzed(tmp_path, files).graph.edges(data="edge_type")
        if kind == "calls"
    ]
    assert calls == ["Service.cs::Start::Go"]
