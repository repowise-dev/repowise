"""A TypeScript abstract method is a symbol of its class.

``abstract run(): T;`` has no body, like an overload signature, but it is the
member a subclass implements, as an abstract method is in Java, C# or Kotlin.
"""

from __future__ import annotations

from pathlib import Path

from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder

SOURCE = """\
export abstract class Job<T> {
  abstract run(): T;
  protected abstract label(prefix: string): string;
  start(): T {
    return this.run();
  }
}
"""


def _parse(tmp_path: Path):
    (tmp_path / "job.ts").write_text(SOURCE)
    (fi,) = FileTraverser(tmp_path).traverse()
    parsed = ASTParser().parse_file(fi, Path(fi.abs_path).read_bytes())
    builder = GraphBuilder(repo_path=tmp_path)
    builder.add_file(parsed)
    return parsed, builder.build()


def test_abstract_methods_are_members_of_the_class(tmp_path: Path) -> None:
    parsed, _ = _parse(tmp_path)
    rows = {
        s.id: (s.kind, s.parent_name, s.visibility, s.start_line, s.is_declaration, s.signature)
        for s in parsed.symbols
        if s.parent_name == "Job"
    }
    assert rows == {
        "job.ts::Job::run": ("method", "Job", "public", 2, False, "run() -> T"),
        "job.ts::Job::label": (
            "method",
            "Job",
            "protected",
            3,
            False,
            "label(prefix: string) -> string",
        ),
        "job.ts::Job::start": ("method", "Job", "public", 4, False, "start() -> T"),
    }


def test_abstract_method_is_a_graph_node(tmp_path: Path) -> None:
    _, graph = _parse(tmp_path)
    assert graph.nodes["job.ts::Job::run"]["start_line"] == 2
