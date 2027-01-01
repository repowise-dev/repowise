"""The members of a class expression bound at module level are its symbols.

``const C = class { m() {} }`` is a class symbol ``C``; its methods belong to
it, as a ``class C {}`` declaration's do. A class expression inside a function
stays local.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder

SOURCE = """\
const Store = class {
  get(key) {
    return key;
  }
};
export const Cache = class Inner {
  put(key, value) {}
};
const Wrapped = (class {
  load() {}
});
function local() {
  const Hidden = class {
    peek() {}
  };
  return Hidden;
}
"""


def _parse(tmp_path: Path, name: str):
    (tmp_path / name).write_text(SOURCE)
    (fi,) = FileTraverser(tmp_path).traverse()
    parsed = ASTParser().parse_file(fi, Path(fi.abs_path).read_bytes())
    builder = GraphBuilder(repo_path=tmp_path)
    builder.add_file(parsed)
    return parsed, builder.build()


@pytest.mark.parametrize("name", ["store.ts", "store.js"])
def test_class_expression_methods_belong_to_the_binding(tmp_path: Path, name: str) -> None:
    parsed, graph = _parse(tmp_path, name)
    rows = {s.id: (s.kind, s.parent_name, s.start_line) for s in parsed.symbols}
    assert rows[f"{name}::Store::get"] == ("method", "Store", 2)
    assert rows[f"{name}::Cache::put"] == ("method", "Cache", 7)
    assert rows[f"{name}::Wrapped::load"] == ("method", "Wrapped", 10)
    assert not any(s.name == "peek" for s in parsed.symbols)
    assert graph.nodes[f"{name}::Store::get"]["start_line"] == 2
