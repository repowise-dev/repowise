"""Tests for the C/C++ workspace index + include resolver."""

from __future__ import annotations

from pathlib import Path

import networkx as nx
import pytest

from repowise.core.ingestion.graph._import_targets import resolve_import_targets
from repowise.core.ingestion.graph._stem import build_stem_map
from repowise.core.ingestion.models import Import
from repowise.core.ingestion.resolvers.context import ResolverContext
from repowise.core.ingestion.resolvers.cpp import resolve_cpp_import
from repowise.core.ingestion.resolvers.cpp_workspace import (
    build_cpp_workspace_index,
    is_stdlib_include,
)


def _write(tmp_path: Path, rel: str, text: str) -> Path:
    p = tmp_path / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def _make_ctx(tmp_path: Path, paths: list[str]) -> ResolverContext:
    return ResolverContext(
        path_set=set(paths),
        stem_map={Path(p).stem.lower(): [p] for p in paths},
        graph=nx.DiGraph(),
        repo_path=tmp_path,
    )


def test_public_header_layout_includes_lib_dir(tmp_path):
    _write(tmp_path, "CMakeLists.txt", """
        add_library(coffee STATIC src/brew.cc)
        target_sources(coffee PUBLIC include/coffee/brew.h)
        target_include_directories(coffee PUBLIC include)
    """)
    _write(tmp_path, "include/coffee/brew.h", "// header\n")
    _write(tmp_path, "src/brew.cc", "// impl\n")
    paths = ["include/coffee/brew.h", "src/brew.cc", "CMakeLists.txt"]

    ctx = _make_ctx(tmp_path, paths)
    index = build_cpp_workspace_index(ctx)
    assert "include/coffee/brew.h" in index.public_header_includes.values()
    # Both literal and include-dir-stripped keys map to the file
    assert index.public_header_includes.get("coffee/brew.h") == "include/coffee/brew.h"


def test_resolve_public_header_via_workspace(tmp_path):
    _write(tmp_path, "CMakeLists.txt", """
        add_library(coffee STATIC src/brew.cc)
        target_sources(coffee PUBLIC include/coffee/brew.h)
        target_include_directories(coffee PUBLIC include)
    """)
    _write(tmp_path, "include/coffee/brew.h", "// header\n")
    _write(tmp_path, "src/brew.cc", '#include "coffee/brew.h"\n')
    paths = ["include/coffee/brew.h", "src/brew.cc", "CMakeLists.txt"]
    ctx = _make_ctx(tmp_path, paths)

    target = resolve_cpp_import("coffee/brew.h", "src/brew.cc", ctx)
    assert target == "include/coffee/brew.h"


def test_resolve_importer_relative_still_works(tmp_path):
    _write(tmp_path, "src/util.h", "")
    _write(tmp_path, "src/util.cc", '#include "util.h"\n')
    paths = ["src/util.h", "src/util.cc"]
    ctx = _make_ctx(tmp_path, paths)
    target = resolve_cpp_import("util.h", "src/util.cc", ctx)
    assert target == "src/util.h"


def test_stdlib_includes_are_dropped(tmp_path):
    paths = ["main.cc"]
    ctx = _make_ctx(tmp_path, paths)
    assert is_stdlib_include("vector")
    assert is_stdlib_include("stdio.h")
    assert resolve_cpp_import("vector", "main.cc", ctx) is None
    assert resolve_cpp_import("stdio.h", "main.cc", ctx) is None


def test_include_resolves_to_the_header_alone(tmp_path):
    """An include of a target's header is one edge, never one per TU of the target."""
    _write(tmp_path, "CMakeLists.txt", """
        add_library(coffee STATIC src/brew.cc src/grind.cc)
        target_sources(coffee PUBLIC include/coffee/brew.h)
        target_include_directories(coffee PUBLIC include)
    """)
    _write(tmp_path, "include/coffee/brew.h", "")
    _write(tmp_path, "src/brew.cc", '#include "coffee/brew.h"\n')
    _write(tmp_path, "src/grind.cc", "")
    paths = [
        "include/coffee/brew.h", "src/brew.cc", "src/grind.cc", "CMakeLists.txt",
    ]
    ctx = _make_ctx(tmp_path, paths)

    imp = Import(
        raw_statement='#include "coffee/brew.h"',
        module_path="coffee/brew.h",
        imported_names=["brew"],
        is_relative=False,
        resolved_file=None,
    )
    assert resolve_import_targets(imp, "src/brew.cc", "cpp", ctx) == ("include/coffee/brew.h",)


def test_stem_fallback_prefers_the_named_header_over_its_source(tmp_path):
    # No build file and no include root: only the stem map can answer, and it
    # ranks the .cpp beside the .hpp first.
    paths = ["engine/data/Clump.cpp", "engine/data/Clump.hpp", "engine/loaders/Loader.cpp"]
    ctx = _make_ctx(tmp_path, paths)
    ctx.stem_map["clump"] = ["engine/data/Clump.cpp", "engine/data/Clump.hpp"]
    resolved = resolve_cpp_import("data/Clump.hpp", "engine/loaders/Loader.cpp", ctx)
    assert resolved == "engine/data/Clump.hpp"


def test_stem_fallback_never_lands_a_header_include_on_a_source(tmp_path):
    paths = ["engine/data/Clump.cpp", "engine/loaders/Loader.cpp", "tools/clump.py"]
    ctx = _make_ctx(tmp_path, paths)
    ctx.stem_map["clump"] = ["engine/data/Clump.cpp", "tools/clump.py"]
    assert resolve_cpp_import("data/Clump.hpp", "engine/loaders/Loader.cpp", ctx) is None
    # Still wrapped in angle brackets: the same file name, the same refusal.
    assert resolve_cpp_import("<data/Clump.hpp>", "engine/loaders/Loader.cpp", ctx) is None


def test_stem_fallback_takes_an_extensionless_include_only_by_exact_name(tmp_path):
    # ``<format>`` is a standard header, not the repo's vendored format.cpp.
    paths = ["third/format.cpp", "third/format.h", "qt/QString", "app/main.cpp"]
    ctx = _make_ctx(tmp_path, paths)
    ctx.stem_map["format"] = ["third/format.cpp", "third/format.h"]
    assert resolve_cpp_import("format", "app/main.cpp", ctx) is None
    assert resolve_cpp_import("QString", "app/main.cpp", ctx) == "qt/QString"


def _stem_ctx(tmp_path: Path, paths: list[str]) -> ResolverContext:
    return ResolverContext(
        path_set=set(paths),
        stem_map=build_stem_map(set(paths)),
        graph=nx.DiGraph(),
        repo_path=tmp_path,
    )


def test_path_qualified_include_takes_the_header_whose_path_ends_with_it(tmp_path):
    # Two headers share a file name; the stem map ranks ``a/`` first.
    paths = ["a/storage/x.h", "b/storage/x.h", "c/user.cpp"]
    ctx = _stem_ctx(tmp_path, paths)
    assert resolve_cpp_import("b/storage/x.h", "c/user.cpp", ctx) == "b/storage/x.h"
    assert resolve_cpp_import("<b/storage/x.h>", "c/user.cpp", ctx) == "b/storage/x.h"
    # A suffix matches whole directory names only.
    ctx = _stem_ctx(tmp_path, ["ab/storage/x.h", "src/user.cpp"])
    assert resolve_cpp_import("b/storage/x.h", "src/user.cpp", ctx) is None


def test_path_qualified_include_tie_goes_to_the_header_nearest_the_importer(tmp_path):
    paths = [
        "render/gl/storage/texture.h",
        "render/vk/storage/texture.h",
        "render/vk/backend/device.cpp",
        "render/gl/rasterizer.cpp",
    ]
    ctx = _stem_ctx(tmp_path, paths)
    assert (
        resolve_cpp_import("storage/texture.h", "render/vk/backend/device.cpp", ctx)
        == "render/vk/storage/texture.h"
    )
    assert (
        resolve_cpp_import("storage/texture.h", "render/gl/rasterizer.cpp", ctx)
        == "render/gl/storage/texture.h"
    )


def test_path_qualified_include_with_no_suffix_match_has_no_edge(tmp_path):
    # ``net/x.h`` is not in the repo; another directory's x.h is a different file.
    paths = ["a/storage/x.h", "b/storage/x.h", "c/user.cpp"]
    ctx = _stem_ctx(tmp_path, paths)
    assert resolve_cpp_import("net/x.h", "c/user.cpp", ctx) is None
    # A leading ``../`` that missed the importer-relative join still matches by suffix.
    assert resolve_cpp_import("../b/storage/x.h", "c/deep/user.cpp", ctx) == "b/storage/x.h"


def test_path_qualified_include_spellings_normalise_before_matching(tmp_path):
    paths = ["a/storage/x.h", "b/storage/Util.h", "b/storage/x.h", "b/deep/user.cpp"]
    ctx = _stem_ctx(tmp_path, paths)
    assert resolve_cpp_import("net/../b/storage/x.h", "b/deep/user.cpp", ctx) == "b/storage/x.h"
    assert resolve_cpp_import("b\\storage\\x.h", "b/deep/user.cpp", ctx) == "b/storage/x.h"
    assert resolve_cpp_import("Storage/util.h", "b/deep/user.cpp", ctx) == "b/storage/Util.h"
    # ``../x.h`` that missed the join is still path-qualified: nearest ``x.h``.
    ctx = _stem_ctx(tmp_path, ["a/x.h", "b/x.h", "b/deep/user.cpp"])
    assert resolve_cpp_import("../x.h", "b/deep/user.cpp", ctx) == "b/x.h"


def test_bare_include_keeps_the_stem_rules(tmp_path):
    paths = ["a/storage/x.h", "b/storage/x.h", "c/user.cpp"]
    ctx = _stem_ctx(tmp_path, paths)
    assert resolve_cpp_import("x.h", "c/user.cpp", ctx) == ctx.stem_map["x"][0]


def test_compile_commands_include_dir_wins_over_the_suffix_match(tmp_path, monkeypatch):
    # ``a/storage/x.h`` is nearer, but the compile database puts ``b/`` on the path.
    paths = ["a/storage/x.h", "b/storage/x.h", "a/src/user.cpp"]
    ctx = _stem_ctx(tmp_path, paths)
    monkeypatch.setattr(ctx, "extract_include_dirs", lambda _imp: [str(tmp_path / "b")])
    assert resolve_cpp_import("storage/x.h", "a/src/user.cpp", ctx) == "b/storage/x.h"


def test_target_include_dir_wins_over_the_suffix_match(tmp_path):
    _write(tmp_path, "CMakeLists.txt", """
        add_library(app STATIC a/src/user.cpp)
        target_include_directories(app PUBLIC b)
    """)
    paths = ["a/storage/x.h", "b/storage/x.h", "a/src/user.cpp", "CMakeLists.txt"]
    for rel in paths[:3]:
        _write(tmp_path, rel, "")
    ctx = _stem_ctx(tmp_path, paths)
    assert resolve_cpp_import("storage/x.h", "a/src/user.cpp", ctx) == "b/storage/x.h"


def test_project_export_macro_discovery(tmp_path):
    _write(tmp_path, "CMakeLists.txt", """
        add_library(coffee STATIC src/brew.cc)
        target_sources(coffee PUBLIC include/coffee/api.h)
        target_include_directories(coffee PUBLIC include)
    """)
    _write(tmp_path, "include/coffee/api.h", """
#if defined(_WIN32)
#define COFFEE_EXPORT __declspec(dllexport)
#else
#define COFFEE_EXPORT __attribute__((visibility("default")))
#endif

class COFFEE_EXPORT Brewer { };
""")
    _write(tmp_path, "src/brew.cc", "")
    paths = ["include/coffee/api.h", "src/brew.cc", "CMakeLists.txt"]
    ctx = _make_ctx(tmp_path, paths)

    index = build_cpp_workspace_index(ctx)
    assert "COFFEE_EXPORT" in index.project_export_macros


def _ffi_plugin_fixture(tmp_path, extra_header: str = ""):
    _write(tmp_path, "src/health_connect/CMakeLists.txt", """
        cmake_minimum_required(VERSION 3.10)
        project(health_connect VERSION 0.0.1 LANGUAGES C)
        add_library(health_connect SHARED
          "./health_connect.c"
        )
    """)
    _write(tmp_path, "src/health_connect/dartjni.h", """
#pragma once
#if _WIN32
#define FFI_PLUGIN_EXPORT __declspec(dllexport)
#else
#define FFI_PLUGIN_EXPORT
#endif
FFI_PLUGIN_EXPORT int SpawnJvm(int args);
""" + extra_header)
    _write(tmp_path, "src/health_connect/health_connect.c", """
#include "dartjni.h"
FFI_PLUGIN_EXPORT
int SpawnJvm(int args) { return args + 1; }
""")
    paths = [
        "src/health_connect/CMakeLists.txt",
        "src/health_connect/dartjni.h",
        "src/health_connect/health_connect.c",
    ]
    return _make_ctx(tmp_path, paths)


def test_export_macro_found_in_header_beside_sources(tmp_path):
    # Flutter FFI plugin layout: no public headers declared, no include/.
    index = build_cpp_workspace_index(_ffi_plugin_fixture(tmp_path))
    assert "FFI_PLUGIN_EXPORT" in index.project_export_macros


@pytest.mark.parametrize("header", ["api.hh", "api.h++", "api.hpp", "api.hxx"])
def test_export_macro_found_in_other_header_extensions(tmp_path, header):
    _write(tmp_path, "CMakeLists.txt", "add_library(coffee SHARED src/brew.cc)\n")
    _write(tmp_path, f"src/{header}", "#define COFFEE_EXPORT __declspec(dllexport)\n")
    _write(tmp_path, "src/brew.cc", "")
    paths = [f"src/{header}", "src/brew.cc", "CMakeLists.txt"]
    index = build_cpp_workspace_index(_make_ctx(tmp_path, paths))
    assert "COFFEE_EXPORT" in index.project_export_macros


def test_non_export_macro_beside_sources_is_filtered(tmp_path):
    ctx = _ffi_plugin_fixture(tmp_path, "#define BUFFER_SIZE 4096\n")
    index = build_cpp_workspace_index(ctx)
    assert "BUFFER_SIZE" not in index.project_export_macros
    assert "FFI_PLUGIN_EXPORT" in index.project_export_macros


def test_include_dir_fallback_unchanged_by_source_dir_scan(tmp_path):
    # include/ still wins; a header beside the sources is not scanned.
    _write(tmp_path, "CMakeLists.txt", "add_library(coffee STATIC src/brew.cc)\n")
    _write(tmp_path, "include/coffee/api.h",
           "#define COFFEE_EXPORT __declspec(dllexport)\n")
    _write(tmp_path, "src/brew.cc", "")
    _write(tmp_path, "src/local.h", "#define LOCAL_EXPORT __declspec(dllexport)\n")
    paths = ["include/coffee/api.h", "src/brew.cc", "src/local.h", "CMakeLists.txt"]
    index = build_cpp_workspace_index(_make_ctx(tmp_path, paths))
    assert "COFFEE_EXPORT" in index.project_export_macros
    assert "LOCAL_EXPORT" not in index.project_export_macros


def test_project_macro_defined_as_a_system_export_macro(tmp_path):
    _write(tmp_path, "include/coffee/api.h", """
#if defined(COFFEE_LIBRARY)
#  define COFFEE_EXPORT Q_DECL_EXPORT
#else
#  define COFFEE_EXPORT Q_DECL_IMPORT
#endif
#define COFFEE_EXPORTER_NAME Q_DECL_EXPORT_SUFFIX
""")
    index = build_cpp_workspace_index(_make_ctx(tmp_path, ["include/coffee/api.h"]))
    assert "COFFEE_EXPORT" in index.project_export_macros
    assert "COFFEE_EXPORTER_NAME" not in index.project_export_macros


_JNI_SOURCE = """\
#include <jni.h>

static void read_axis() {}

extern "C" {

JNIEXPORT void JNICALL Java_org_example_NativeLib_joyaxis(JNIEnv *env, jclass clazz, jint axis) {
\tread_axis();
}

void after_the_exports(int x) {}

PyMODINIT_FUNC PyInit_spam(void) { return 0; }
}
"""


def test_system_export_macro_marks_its_function_exported(tmp_path):
    # ``JNIEXPORT`` comes from the JDK's ``jni.h``, never from the repository,
    # and the repository here has no build file at all.
    from repowise.core.ingestion.graph_warmups import _warmup_cpp
    from repowise.core.ingestion.parser import ASTParser
    from tests.unit.ingestion.parser._helpers import _make_file_info

    path = "platform/mobile/native_lib_jni.cpp"
    _write(tmp_path, path, _JNI_SOURCE)
    parsed = ASTParser().parse_file(_make_file_info(path, "cpp"), _JNI_SOURCE.encode())
    ctx = _make_ctx(tmp_path, [path])
    for sym in parsed.symbols:
        ctx.graph.add_node(sym.id, name=sym.name, visibility=sym.visibility)
    ctx.parsed_files = {path: parsed}

    _warmup_cpp(ctx)

    exported = {
        data["name"] for _, data in ctx.graph.nodes(data=True) if data.get("is_exported_symbol")
    }
    assert exported == {"Java_org_example_NativeLib_joyaxis", "PyInit_spam"}


def test_no_workspace_falls_back_to_stem(tmp_path):
    _write(tmp_path, "src/util.h", "")
    paths = ["src/util.h", "src/main.cc"]
    ctx = _make_ctx(tmp_path, paths)
    # No CMakeLists, no compile_commands — must still find util.h via stem
    target = resolve_cpp_import("util.h", "src/main.cc", ctx)
    assert target == "src/util.h"


def test_siblings_in_targets(tmp_path):
    _write(tmp_path, "CMakeLists.txt", """
        add_library(thing STATIC a.cc b.cc c.cc)
        target_sources(thing PUBLIC a.h)
    """)
    for f in ("a.cc", "b.cc", "c.cc", "a.h"):
        _write(tmp_path, f, "")
    paths = ["a.cc", "b.cc", "c.cc", "a.h", "CMakeLists.txt"]
    ctx = _make_ctx(tmp_path, paths)
    index = build_cpp_workspace_index(ctx)
    siblings = set(index.siblings_in_targets("a.cc"))
    assert siblings == {"b.cc", "c.cc"}


def test_a_function_head_export_macro_still_marks_the_definition(tmp_path):
    """The parser blanks ``COFFEE_EXPORT`` off ``int Brew(..)``'s head, so the mark reads the head."""
    from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder

    _write(tmp_path, "CMakeLists.txt", "add_library(coffee SHARED src/brew.cc)\n")
    _write(tmp_path, "include/coffee/api.h", "#define COFFEE_EXPORT __declspec(dllexport)\n")
    _write(
        tmp_path,
        "src/brew.cc",
        '#include "coffee/api.h"\nCOFFEE_EXPORT int Brew(int n) { return n; }\n'
        "int Local(int n) { return n; }\n"
        "COFFEE_EXPORT int Shown() { return 1; } static int Hidden() { return 2; }\n"
        "/* COFFEE_EXPORT */ static int Quiet() { return 3; }\n",
    )
    builder, parser = GraphBuilder(repo_path=tmp_path), ASTParser()
    for fi in FileTraverser(tmp_path).traverse():
        builder.add_file(parser.parse_file(fi, Path(fi.abs_path).read_bytes()))
    graph = builder.build()
    assert graph.nodes["src/brew.cc::Brew"]["signature"] == "Brew(int n) -> int"
    assert graph.nodes["src/brew.cc::Brew"]["is_exported_symbol"] is True
    assert graph.nodes["src/brew.cc::Shown"]["is_exported_symbol"] is True
    for name in ("Local", "Hidden", "Quiet"):
        assert not graph.nodes[f"src/brew.cc::{name}"].get("is_exported_symbol")


def _build_cpp_import_edges(tmp_path: Path, files: dict[str, str]) -> set[tuple[str, str]]:
    from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder

    for rel, content in files.items():
        _write(tmp_path, rel, content)
    builder, parser = GraphBuilder(tmp_path), ASTParser()
    for info in FileTraverser(tmp_path).traverse():
        builder.add_file(parser.parse_file(info, Path(info.abs_path).read_bytes()))
    return {
        (a, b)
        for a, b, data in builder.build().edges(data=True)
        if data.get("edge_type") == "imports"
    }


def test_quoted_stdlib_named_header_beside_includer_resolves(tmp_path: Path) -> None:
    """``#include "threads.h"`` resolves to a sibling header even though ``threads.h`` is stdlib."""
    edges = _build_cpp_import_edges(
        tmp_path,
        {
            "src/main.c": (
                '#include "threads.h"\n'
                '#include "pool.h"\n'
                "int main(void) { return thread_count() + pool_size(); }\n"
            ),
            "src/threads.h": "static inline int thread_count(void) { return 4; }\n",
            "src/pool.h": "static inline int pool_size(void) { return 8; }\n",
        },
    )
    assert ("src/main.c", "src/threads.h") in edges
    assert ("src/main.c", "src/pool.h") in edges


def test_angle_stdlib_named_header_beside_includer_still_dropped(tmp_path: Path) -> None:
    """``#include <threads.h>`` does not bind to a sibling ``threads.h``."""
    edges = _build_cpp_import_edges(
        tmp_path,
        {
            "src/main.c": "#include <threads.h>\nint main(void) { return 0; }\n",
            "src/threads.h": "static inline int thread_count(void) { return 4; }\n",
        },
    )
    assert ("src/main.c", "src/threads.h") not in edges


def test_quoted_stdlib_header_absent_beside_includer_does_not_guess_elsewhere(tmp_path: Path) -> None:
    """``#include "stdio.h"`` with no sibling ``stdio.h`` stays dropped even if another dir has one."""
    edges = _build_cpp_import_edges(
        tmp_path,
        {
            "src/main.c": '#include "stdio.h"\nint main(void) { return 0; }\n',
            "vendor/stdio.h": "/* unrelated */\n",
        },
    )
    assert ("src/main.c", "vendor/stdio.h") not in edges
    assert edges == set()


def test_quoted_include_prefers_the_sibling_to_a_public_header(tmp_path: Path) -> None:
    """The includer's directory comes before the include dirs of its target."""
    files = {
        "CMakeLists.txt": (
            "add_library(app src/main.c)\n"
            "target_sources(app PUBLIC include/threads.h include/pool.h)\n"
            "target_include_directories(app PUBLIC include)\n"
        ),
        "src/main.c": '#include "threads.h"\n#include "pool.h"\n#include <pool.h>\n',
        "src/threads.h": "int own(void);\n",
        "src/pool.h": "int own_pool(void);\n",
        "include/threads.h": "int shared(void);\n",
        "include/pool.h": "int shared_pool(void);\n",
    }
    assert _build_cpp_import_edges(tmp_path, files) == {
        ("src/main.c", "src/threads.h"),
        ("src/main.c", "src/pool.h"),
        ("src/main.c", "include/pool.h"),
    }
