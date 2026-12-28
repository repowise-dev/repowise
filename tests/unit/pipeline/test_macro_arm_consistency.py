"""A multi-arm macro sits on one arm in every build path.

The arm is picked at parse time from the repo's macro facts, so an update that
patches the graph, an update after an edit to the header that decides the arm,
and a resumed run all agree with a fresh build, in the graph node and in the
parsed symbol the stored rows are written from.
"""

from __future__ import annotations

import asyncio
import json
import shutil
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from repowise.core.pipeline.incremental import build_repo_graph
from repowise.core.pipeline.incremental.graph import persisted_paths
from repowise.core.pipeline.phases.ingestion import reparse_for_resume

_MACRO = "check.h::CHK_VERIFY"
_CHECK_H = """\
#pragma once
#include "config.h"
#ifdef CHK_ENABLE
#define CHK_VERIFY(x) report_failure(x)
#else
#define CHK_VERIFY(x) ((void)0)
#endif
"""
_CONFIG_H = """\
#pragma once
#if defined(CHK_DEBUG) && !defined(CHK_ENABLE)
#define CHK_ENABLE
#endif
"""
_USE_CPP = '#include "check.h"\nint run(int v) { CHK_VERIFY(v); return v; }\n'
_FIRST_ARM, _BUILD_ARM = 4, 6


def _tree(root: Path, flags: list[str]) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "check.h").write_text(_CHECK_H)
    (root / "config.h").write_text(_CONFIG_H)
    (root / "use.cpp").write_text(_USE_CPP)
    _database(root, flags)
    return root


def _database(root: Path, flags: list[str]) -> None:
    entry = {
        "directory": str(root),
        "arguments": ["clang++", *flags, "-c", str(root / "use.cpp")],
        "file": str(root / "use.cpp"),
    }
    (root / "compile_commands.json").write_text(json.dumps([entry]))


def _seed(graph_builder: Any) -> dict[str, list]:
    from repowise.core.pipeline.incremental.resolution_cache import save_resolutions

    index_dir = Path(graph_builder._repo_path) / ".repowise"
    index_dir.mkdir(exist_ok=True)
    save_resolutions(
        index_dir,
        graph_builder._parsed_files.values(),
        graph_builder.import_resolutions,
        graph_builder._source_map,
        engine_reads=graph_builder.engine_reads,
    )
    graph = graph_builder.graph()
    return {
        "nodes": [(node, dict(attrs)) for node, attrs in graph.nodes(data=True)],
        "edges": [(s, t, dict(attrs)) for s, t, attrs in graph.edges(data=True)],
    }


def _lines(graph_builder: Any) -> tuple[int, int]:
    """``(graph node line, parsed symbol line)`` of the macro."""
    node = graph_builder.graph().nodes[_MACRO]["start_line"]
    parsed = graph_builder._parsed_files["check.h"]
    symbol = next(s for s in parsed.symbols if s.id == _MACRO)
    return node, symbol.start_line


def _full(tree: Path, dest: Path) -> Any:
    """A from-scratch build of a copy of *tree*, its database pointed at the copy."""
    shutil.copytree(tree, dest, ignore=shutil.ignore_patterns(".repowise"))
    database = dest / "compile_commands.json"
    entries = json.loads(database.read_text())
    moved = json.dumps(entries).replace(json.dumps(str(tree))[1:-1], json.dumps(str(dest))[1:-1])
    database.write_text(moved)
    return build_repo_graph(dest, [], collect_sources=True)[2]


def test_a_patched_update_keeps_the_build_arm(tmp_path: Path) -> None:
    tree = _tree(tmp_path / "repo", ["-DNDEBUG"])
    seed = _seed(build_repo_graph(tree, [], collect_sources=True)[2])
    (tree / "use.cpp").write_text(_USE_CPP.replace("return v;", "return v + 1;"))

    patched = build_repo_graph(
        tree, [], collect_sources=True, seed_edges=seed, patch_requested=True
    )[2]

    assert _lines(patched) == (_BUILD_ARM, _BUILD_ARM)
    assert _lines(_full(tree, tmp_path / "full")) == (_BUILD_ARM, _BUILD_ARM)


def test_an_edit_to_the_deciding_header_moves_the_macro_in_the_update(tmp_path: Path) -> None:
    tree = _tree(tmp_path / "repo", ["-DNDEBUG"])
    first = build_repo_graph(tree, [], collect_sources=True)[2]
    assert _lines(first) == (_BUILD_ARM, _BUILD_ARM)
    seed = _seed(first)
    # The switch is now on whenever the build defines it, so neither arm can be ruled out.
    (tree / "config.h").write_text("#pragma once\n#define CHK_ENABLE\n")

    updated = build_repo_graph(
        tree, [], collect_sources=True, seed_edges=seed, patch_requested=True
    )[2]

    assert _lines(updated) == (_FIRST_ARM, _FIRST_ARM)
    assert _lines(_full(tree, tmp_path / "full")) == (_FIRST_ARM, _FIRST_ARM)
    # Its stored symbol rows are rewritten with the diffed file's, though its bytes did not change.
    diffed = [SimpleNamespace(path="config.h")]
    assert persisted_paths(diffed, updated) == ["config.h", "check.h"]


def test_an_unrelated_update_persists_only_the_diff(tmp_path: Path) -> None:
    tree = _tree(tmp_path / "repo", ["-DNDEBUG"])
    seed = _seed(build_repo_graph(tree, [], collect_sources=True)[2])
    (tree / "use.cpp").write_text(_USE_CPP.replace("return v;", "return v + 2;"))

    updated = build_repo_graph(
        tree, [], collect_sources=True, seed_edges=seed, patch_requested=True
    )[2]

    assert persisted_paths([SimpleNamespace(path="use.cpp")], updated) == ["use.cpp"]


def test_the_parse_cache_keys_only_multi_arm_files_on_the_facts(tmp_path: Path) -> None:
    from repowise.core.ingestion.parse_cache import ParseCache

    cache = ParseCache(tmp_path)
    cache.key_on_macro_facts(frozenset({"check.h"}), "abc")
    assert cache._key("check.h", "h1") == ("check.h", "h1|macro:abc")
    assert cache._key("use.cpp", "h2") == ("use.cpp", "h2")


def test_new_flags_re_pick_the_arm_through_a_warm_cache(tmp_path: Path) -> None:
    tree = _tree(tmp_path / "repo", ["-DNDEBUG"])
    assert _lines(build_repo_graph(tree, [], collect_sources=True)[2]) == (_BUILD_ARM, _BUILD_ARM)
    _database(tree, ["-DCHK_ENABLE"])

    assert _lines(build_repo_graph(tree, [], collect_sources=True)[2]) == (_FIRST_ARM, _FIRST_ARM)


def test_a_resumed_run_parses_the_same_arm(tmp_path: Path) -> None:
    tree = _tree(tmp_path / "repo", ["-DNDEBUG"])
    parsed_files, *_rest = asyncio.run(
        reparse_for_resume(
            tree,
            exclude_patterns=None,
            include_submodules=False,
            include_nested_repos=False,
            skip_tests=False,
            skip_infra=False,
            progress=None,
        )
    )
    check = next(pf for pf in parsed_files if pf.file_info.path == "check.h")
    assert next(s for s in check.symbols if s.id == _MACRO).start_line == _BUILD_ARM


def test_the_parse_pool_carries_the_facts_to_its_workers(tmp_path: Path) -> None:
    from repowise.core.ingestion import FileTraverser
    from repowise.core.ingestion.cpp_active_arms import compute_macro_facts
    from repowise.core.pipeline.phases.ingestion import parse_guarded

    tree = _tree(tmp_path / "repo", ["-DNDEBUG"])
    items = [(fi, Path(fi.abs_path).read_bytes()) for fi in FileTraverser(tree).traverse()]
    facts = compute_macro_facts(tree, [(fi.path, fi.language, raw) for fi, raw in items])
    assert facts is not None and facts.files == {"check.h"}

    results = parse_guarded([(i, item, "") for i, item in enumerate(items)], macro_facts=facts)

    check = next(
        r for r in results if getattr(r, "file_info", None) and r.file_info.path == "check.h"
    )
    assert next(s for s in check.symbols if s.id == _MACRO).start_line == _BUILD_ARM


def test_removing_the_database_marks_the_macro_file_for_persistence(tmp_path: Path) -> None:
    tree = _tree(tmp_path / "repo", ["-DNDEBUG"])
    seed = _seed(build_repo_graph(tree, [], collect_sources=True)[2])
    (tree / "compile_commands.json").unlink()

    updated = build_repo_graph(
        tree, [], collect_sources=True, seed_edges=seed, patch_requested=True
    )[2]

    assert _lines(updated) == (_FIRST_ARM, _FIRST_ARM)
    assert "check.h" in updated.macro_reparsed_paths
