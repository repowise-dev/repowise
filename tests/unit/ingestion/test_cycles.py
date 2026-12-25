"""Which files a loop may run through, and which of the two kinds it is."""

from __future__ import annotations

import networkx as nx
import pytest

from repowise.core.ingestion.cycles import between_folders, file_components, file_cycles


def _graph(*links: tuple[str, str], language: str = "python", tests: tuple[str, ...] = ()) -> nx.DiGraph:
    g = nx.DiGraph()
    for path in dict.fromkeys(p for link in links for p in link):
        g.add_node(path, node_type="file", language=language, is_test=path in tests)
    g.add_edges_from(links, edge_type="imports")
    return g


def _both(a: str, b: str) -> tuple[tuple[str, str], tuple[str, str]]:
    return (a, b), (b, a)


def test_a_test_file_joins_no_loop_and_hides_none():
    # Grouped with the test, the three files are one loop; the two that ship are another.
    g = _graph(*_both("api/a.py", "core/b.py"), *_both("core/b.py", "checks/helper.py"),
               tests=("checks/helper.py",))
    assert file_cycles(g) == [("api/a.py", "core/b.py")]
    assert frozenset({"checks/helper.py"}) in file_components(g)


def test_a_vendored_loop_is_not_the_repositorys():
    assert file_cycles(_graph(*_both("vendor/lib/a.py", "vendor/lib2/b.py"))) == []


@pytest.mark.parametrize("language", ["go", "rust", "ruby", "swift"])
def test_a_language_that_compiles_a_unit_as_a_whole_has_no_file_loops(language):
    assert file_cycles(_graph(*_both("api/a", "core/b"), language=language)) == []


@pytest.mark.parametrize(
    ("files", "between"),
    [
        (("a.py", "b.py"), False),
        (("pkg/__init__.py", "pkg/sub/x.py"), False),
        (("a.py", "pkg/x.py", "pkg/sub/y.py"), False),
        (("pkg/api/x.py", "pkg/core/y.py"), True),
        # The parent holds both, yet the two sub-folders stand apart.
        (("pkg/__init__.py", "pkg/api/x.py", "pkg/core/y.py"), True),
        # A shared prefix of the name is not a shared folder.
        (("pkg/x.py", "pkg_two/y.py"), True),
        (("pkg/index.ts", "pkg/src/deep/y.ts"), False),
        # One package split over a build's source sets, and two that are not one.
        (("app/src/main/java/com/x/A.java", "app/src/main/kotlin/com/x/B.kt"), False),
        (("src/commonMain/kotlin/com/x/A.kt", "src/jvmMain/kotlin/com/x/io/B.kt"), False),
        (("app/src/main/java/com/x/A.java", "app/src/main/java/com/y/B.java"), True),
        (("app/src/main/java/com/x/A.java", "lib/src/main/java/com/x/B.java"), True),
    ],
)
def test_the_kind_is_read_from_the_folders(files, between):
    assert between_folders(files) is between
