"""What the type engine's C# calls keep alive in the dead-code report."""

from __future__ import annotations

from pathlib import Path

from repowise.core.analysis.dead_code import DeadCodeAnalyzer
from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder


def _reported(root: Path, files: dict[str, str]) -> set[str]:
    for path, text in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text, encoding="utf-8")
    parser, builder, parsed = ASTParser(), GraphBuilder(root), {}
    for info in FileTraverser(root).traverse():
        parsed[info.path] = parser.parse_file(info, Path(info.abs_path).read_bytes())
        builder.add_file(parsed[info.path])
    analyzer = DeadCodeAnalyzer(builder.build(), parsed_files=parsed, repo_root=root)
    return {f.symbol_name for f in analyzer.analyze().findings if f.symbol_name}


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
