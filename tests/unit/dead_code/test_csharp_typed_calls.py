"""What the type engine's C# calls keep alive in the dead-code report."""

from __future__ import annotations

from pathlib import Path

from repowise.core.analysis.dead_code import DeadCodeAnalyzer
from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder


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


def test_a_call_left_undecided_is_counted_on_its_caller(tmp_path: Path) -> None:
    files = {
        "Job.cs": (
            "public class Job {\n  public void Run(int n) { }\n  public void Run(string s) { }\n"
            "  public void Go() { Run(Vendor.Value()); Run(1); }\n}\n"
        )
    }
    graph = _analyzed(tmp_path, files).graph
    counts = {n: c for n, c in graph.nodes(data="undecided_calls") if c}
    assert counts == {"Job.cs::Job::Go": 1}
