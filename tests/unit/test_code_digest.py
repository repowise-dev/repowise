"""A digest of source files, and the graph fingerprint made from it."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from repowise.core import code_digest as module
from repowise.core.code_digest import code_digest
from repowise.core.ingestion import graph_fingerprint as graph
from repowise.core.ingestion.parse_cache import parser_fingerprint

_CORE = Path(module.__file__).resolve().parent

#: Modules ingestion uses that decide nothing about a graph's nodes or edges.
_NOT_GRAPH_SOURCES = {
    "__init__.py",
    "analysis/__init__.py",
    "analysis/graph_view.py",
    "author_identity.py",
    "cache_seal.py",
    "cancellation.py",
    "code_digest.py",
    "extras.py",
    "file_facts.py",
    "file_threads.py",
    "forges/remote.py",
    "git_refs.py",
    "git_repo.py",
    "lazy_exports.py",
    "one_file.py",
    "pipeline/__init__.py",
    "pipeline/parse_pool.py",
    "pipeline/phases/__init__.py",
    "pipeline/progress.py",
    "platform/__init__.py",
    "platform/offline.py",
    "private_paths.py",
    "registry/plugins.py",
    "repo_formatters.py",
    "upgrade/version.py",
}
#: Its own metrics, read after the graph is built.
_METRIC_MODULES = {"_betweenness.py", "_centrality_cache.py", "_metrics.py", "_pagerank.py"}


@pytest.fixture
def tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    (tmp_path / "pkg" / "sub").mkdir(parents=True)
    (tmp_path / "pkg" / "a.py").write_bytes(b"x = 1\n")
    (tmp_path / "pkg" / "sub" / "b.py").write_bytes(b"y = 2\n")
    (tmp_path / "one.py").write_bytes(b"z = 3\n")
    monkeypatch.setattr(module, "_CORE", tmp_path)
    code_digest.cache_clear()
    yield tmp_path
    code_digest.cache_clear()


def _digest(*sources: str, skip: tuple[str, ...] = ()) -> str:
    code_digest.cache_clear()
    return code_digest(*sources, skip=skip)


def test_any_edit_added_or_renamed_file_moves_it(tree: Path) -> None:
    seen = [_digest("pkg", "one.py")]
    (tree / "pkg" / "sub" / "b.py").write_bytes(b"y = 3\n")
    seen.append(_digest("pkg", "one.py"))
    (tree / "one.py").write_bytes(b"z = 4\n")
    seen.append(_digest("pkg", "one.py"))
    (tree / "pkg" / "c.py").write_bytes(b"")
    seen.append(_digest("pkg", "one.py"))
    (tree / "pkg" / "c.py").rename(tree / "pkg" / "d.py")
    seen.append(_digest("pkg", "one.py"))

    assert len(set(seen)) == len(seen)


def test_line_endings_other_files_and_order_do_not(tree: Path) -> None:
    before = _digest("pkg", "one.py")
    (tree / "pkg" / "a.py").write_bytes(b"x = 1\r\n")
    (tree / "pkg" / "notes.md").write_bytes(b"n")
    (tree / "other.py").write_bytes(b"o = 1\n")

    assert _digest("one.py", "pkg", "pkg/a.py") == before


def test_a_named_data_file_counts_byte_for_byte(tree: Path) -> None:
    data = tree / "pkg" / "types.gz"
    data.write_bytes(b"1\n")
    before = _digest("pkg", "pkg/types.gz")
    data.write_bytes(b"1\r\n")

    assert _digest("pkg", "pkg/types.gz") != before


def test_a_skipped_directory_does_not_count(tree: Path) -> None:
    before = _digest("pkg", skip=("pkg/sub",))
    (tree / "pkg" / "sub" / "b.py").write_bytes(b"y = 3\n")

    assert _digest("pkg", skip=("pkg/sub",)) == before


def test_a_source_that_is_not_there_is_an_error(tree: Path) -> None:
    for missing in ("nowhere", "nowhere.py"):
        with pytest.raises(FileNotFoundError):
            _digest(missing)


@pytest.fixture
def fingerprint():
    def compute() -> str:
        graph.graph_fingerprint.cache_clear()
        return graph.graph_fingerprint()

    yield compute
    graph.graph_fingerprint.cache_clear()


def test_a_resolver_change_moves_the_graph_and_not_the_parse_cache(
    fingerprint, monkeypatch: pytest.MonkeyPatch
) -> None:
    real, parsers = module._source_files, parser_fingerprint()
    before = fingerprint()

    def edited(sources, skip):
        return [
            (path, data + b"#" if path == "ingestion/resolvers/go.py" else data)
            for path, data in real(sources, skip)
        ]

    monkeypatch.setattr(module, "_source_files", edited)
    code_digest.cache_clear()
    try:
        assert fingerprint() != before
        parser_fingerprint.cache_clear()
        assert parser_fingerprint() == parsers
    finally:
        code_digest.cache_clear()


def test_an_install_without_sources_falls_back_to_its_version(
    fingerprint, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unreadable(*_: object, **__: object) -> str:
        raise FileNotFoundError

    monkeypatch.setattr(graph, "code_digest", unreadable)
    first = fingerprint()
    monkeypatch.setattr(graph, "__version__", "0.0.0")

    assert len(first) == 64
    assert fingerprint() != first


def _imported_files(path: Path, known: set[str]) -> set[str]:
    """Core files *path* imports, relative to the package, wherever the import sits."""
    package = ("repowise", "core", *path.relative_to(_CORE).parts[:-1])
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            head = package[: len(package) - node.level + 1] if node.level else ()
            base = ".".join((*head, *filter(None, [node.module])))
            names |= {base} | {f"{base}.{alias.name}" for alias in node.names}
    stems = {"/".join(n.split(".")[2:]) for n in names if n.startswith("repowise.core.")}
    return known & {f"{stem}{end}" for stem in stems for end in (".py", "/__init__.py")}


def test_every_module_ingestion_uses_is_a_graph_source_or_decides_nothing() -> None:
    covered = {
        path for path, _ in module._source_files(graph.GRAPH_SOURCES, graph.GRAPH_SOURCES_SKIPPED)
    }
    known = {path.relative_to(_CORE).as_posix() for path in _CORE.rglob("*.py")}
    used: set[str] = set()
    for rel in covered:
        if (
            rel.startswith("ingestion/")
            and rel.endswith(".py")
            and rel.rsplit("/", 1)[-1] not in _METRIC_MODULES
        ):
            used |= _imported_files(_CORE / rel, known)
    unlisted = {
        rel
        for rel in used - covered - _NOT_GRAPH_SOURCES
        if not rel.startswith((*graph.GRAPH_SOURCES_SKIPPED, "persistence/"))
    }

    assert not unlisted, "add to GRAPH_SOURCES, or to _NOT_GRAPH_SOURCES if no graph depends on it"


def test_every_data_file_beside_a_graph_source_is_named() -> None:
    beside = {
        path.relative_to(_CORE).as_posix()
        for source in graph.GRAPH_SOURCES
        for path in (_CORE / source).rglob("*")
        if path.is_file() and path.suffix not in {".py", ".pyc", ".md", ".scm"}
    }

    assert beside <= set(graph.GRAPH_SOURCES)
