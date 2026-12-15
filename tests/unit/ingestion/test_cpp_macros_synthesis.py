"""Unit tests for C/C++ registration-macro synthetic-symbol synthesis."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import networkx as nx

from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder
from repowise.core.ingestion.extractors.synthetic_symbols.cpp_macros import (
    cpp_macro_synthetic_symbols,
)
from repowise.core.ingestion.graph_warmups import _CPP_ENTRY_MARKERS, _mark_cpp_entry_point_files
from repowise.core.ingestion.models import FileInfo
from repowise.core.ingestion.parser import parse_file

_UNREAL_PROJECT_FILES: tuple[tuple[str, str], ...] = (
    ("ShooterGame.uproject", '{"FileVersion": 3, "Modules": [{"Name": "ShooterGame"}]}\n'),
    ("Source/ShooterCore/ShooterCore.Build.cs", "public class ShooterCore {}\n"),
    ("Source/ShooterGame/ShooterGame.Build.cs", "public class ShooterGame {}\n"),
    (
        "Source/ShooterCore/Public/ShooterLog.h",
        "#pragma once\nDECLARE_LOG_CATEGORY_EXTERN(LogShooter, Log, All);\n",
    ),
    (
        "Source/ShooterCore/Private/ShooterLog.cpp",
        '#include "ShooterLog.h"\n'
        "DEFINE_LOG_CATEGORY(LogShooter);\n"
        "DEFINE_LOG_CATEGORY_STATIC(LogShooterPrivate, Log, All);\n",
    ),
    (
        "Source/ShooterCore/Private/ShooterCoreModule.cpp",
        "IMPLEMENT_MODULE(FDefaultModuleImpl, ShooterCore);\n",
    ),
    (
        "Source/ShooterGame/Private/ShooterGame.cpp",
        'IMPLEMENT_PRIMARY_GAME_MODULE(FDefaultGameModuleImpl, ShooterGame, "ShooterGame");\n',
    ),
    (
        "Source/ShooterCore/Private/PlainHelper.cpp",
        "int helper(int x) { return x + 1; }\n",
    ),
)
_UNREAL_FILES_BY_PATH = dict(_UNREAL_PROJECT_FILES)


def _fi(rel: str, abs_: Path, lang: str = "cpp") -> FileInfo:
    return FileInfo(
        path=rel,
        abs_path=str(abs_),
        language=lang,
        size_bytes=abs_.stat().st_size,
        git_hash="",
        last_modified=datetime.now(),
        is_test=False,
        is_config=False,
        is_api_contract=False,
        is_entry_point=False,
    )


def _parse(tmp_path: Path, name: str, src: str, lang: str = "cpp"):
    f = tmp_path / name
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(src, encoding="utf-8")
    return parse_file(_fi(name, f, lang), src.encode("utf-8"))


class TestCppMacroSynthesis:
    def test_pybind11_module_emits_synthetic_module_symbol(
        self, tmp_path: Path
    ) -> None:
        src = """\
#include <pybind11/pybind11.h>
namespace py = pybind11;
int add(int a, int b) { return a + b; }
PYBIND11_MODULE(my_ext, m) {
  m.def("add", &add);
}
"""
        pf = _parse(tmp_path, "binding.cc", src)
        by_name = {s.name: s for s in pf.symbols}
        assert "my_ext" in by_name
        assert by_name["my_ext"].kind == "module"

    def test_boost_python_module_emits_synthetic_symbol(self, tmp_path: Path) -> None:
        src = """\
#include <boost/python.hpp>
BOOST_PYTHON_MODULE(legacy_ext) {
}
"""
        pf = _parse(tmp_path, "boost_binding.cc", src)
        names = {s.name for s in pf.symbols}
        assert "legacy_ext" in names

    def test_gflags_define_emits_FLAGS_prefixed_symbol(self, tmp_path: Path) -> None:
        src = """\
#include <gflags/gflags.h>
DEFINE_string(host, "localhost", "the host");
DEFINE_int32(port, 8080, "the port");
"""
        pf = _parse(tmp_path, "flags.cc", src)
        names = {s.name for s in pf.symbols}
        assert "FLAGS_host" in names
        assert "FLAGS_port" in names

    def test_absl_flag_emits_FLAGS_prefixed_symbol(self, tmp_path: Path) -> None:
        src = """\
#include <absl/flags/flag.h>
ABSL_FLAG(std::string, host, "localhost", "the host");
"""
        pf = _parse(tmp_path, "absl_flags.cc", src)
        names = {s.name for s in pf.symbols}
        assert "FLAGS_host" in names

    def test_no_macros_no_synthetic_symbols(self, tmp_path: Path) -> None:
        """Cheap reject path: source without any macro token emits nothing."""
        src = """\
int main() { return 0; }
"""
        pf = _parse(tmp_path, "plain.cc", src)
        # Only the real ``main`` symbol — no synthetic adds.
        synth_names = {s.name for s in pf.symbols if "PYBIND11" in (s.signature or "")
                       or "BOOST_PYTHON" in (s.signature or "")
                       or "ABSL_FLAG" in (s.signature or "")
                       or "DEFINE_*" in (s.signature or "")}
        assert synth_names == set()

    def test_unreal_log_category_declare_and_define(self, tmp_path: Path) -> None:
        hdr = _parse(
            tmp_path,
            "Source/ShooterCore/Public/ShooterLog.h",
            "#pragma once\n"
            "DECLARE_LOG_CATEGORY_EXTERN(LogShooter, Log, All);\n"
            "DECLARE_LOG_CATEGORY_CLASS(LogShooterClass, Warning, All);\n",
        )
        hdr_by_name = {s.name: s for s in hdr.symbols}
        assert hdr_by_name["LogShooter"].kind == "variable"
        assert hdr_by_name["LogShooter"].is_declaration is True
        assert hdr_by_name["LogShooterClass"].kind == "variable"
        assert hdr_by_name["LogShooterClass"].is_declaration is True

        cpp = _parse(
            tmp_path,
            "Source/ShooterCore/Private/ShooterLog.cpp",
            '#include "ShooterLog.h"\nDEFINE_LOG_CATEGORY(LogShooter);\n',
        )
        cpp_by_name = {s.name: s for s in cpp.symbols}
        assert cpp_by_name["LogShooter"].kind == "variable"
        assert cpp_by_name["LogShooter"].is_declaration is False
        assert cpp_by_name["LogShooter"].visibility == "public"

        static_cpp = _parse(
            tmp_path,
            "Source/ShooterCore/Private/LocalLog.cpp",
            "DEFINE_LOG_CATEGORY_STATIC(LogLocal, Log, All);\n",
        )
        static_by_name = {s.name: s for s in static_cpp.symbols}
        assert static_by_name["LogLocal"].kind == "variable"
        assert static_by_name["LogLocal"].is_declaration is False
        assert static_by_name["LogLocal"].visibility == "private"

    def test_unreal_implement_module_variants_emit_module_symbols(self, tmp_path: Path) -> None:
        for marker in ("IMPLEMENT_MODULE", "IMPLEMENT_GAME_MODULE", "IMPLEMENT_PRIMARY_GAME_MODULE"):
            assert marker in _CPP_ENTRY_MARKERS

        primary = _parse(
            tmp_path,
            "Source/ShooterGame/Private/ShooterGame.cpp",
            'IMPLEMENT_PRIMARY_GAME_MODULE(FDefaultGameModuleImpl, ShooterGame, "ShooterGame");\n',
        )
        core = _parse(
            tmp_path,
            "Source/ShooterCore/Private/ShooterCore.cpp",
            "IMPLEMENT_MODULE(FDefaultModuleImpl, ShooterCore);\n",
        )
        game = _parse(
            tmp_path,
            "Source/ShooterUI/Private/ShooterUI.cpp",
            "IMPLEMENT_GAME_MODULE(FDefaultGameModuleImpl, ShooterUI);\n",
        )
        assert {s.name: s.kind for s in primary.symbols} == {"ShooterGame": "module"}
        assert {s.name: s.kind for s in core.symbols} == {"ShooterCore": "module"}
        assert {s.name: s.kind for s in game.symbols} == {"ShooterUI": "module"}

    def test_unreal_macros_skip_non_literal_and_macro_built_forms(self, tmp_path: Path) -> None:
        src = """\
#define MY_DECLARE_LOG(Name) DECLARE_LOG_CATEGORY_EXTERN(Name, Log, All)
#define MY_PRIMARY_MOD(Name) \\
    IMPLEMENT_PRIMARY_GAME_MODULE(FDefaultGameModuleImpl, Name, #Name)
#define DECLARE_LOG_CATEGORY_EXTERN(CategoryName, DefaultVerbosity, CompileTimeVerbosity)
// DEFINE_LOG_CATEGORY(LogCommented);
/* IMPLEMENT_MODULE(FDefaultModuleImpl, CommentedMod); */
DECLARE_LOG_CATEGORY_EXTERN(Log##Suffix, Log, All);
DECLARE_LOG_CATEGORY_CLASS(CAT_NAME(Foo), Log, All);
DEFINE_LOG_CATEGORY(Log##Suffix);
DEFINE_LOG_CATEGORY_STATIC(CAT_NAME(Foo), Log, All);
DEFINE_LOG_CATEGORY("LogString");
IMPLEMENT_MODULE(FDefaultModuleImpl, MOD_NAME(Foo));
IMPLEMENT_GAME_MODULE(FDefaultGameModuleImpl, Mod##Suffix);
IMPLEMENT_PRIMARY_GAME_MODULE(MAKE_IMPL(A, B), ShooterGame, "ShooterGame");
const char *s = "DEFINE_LOG_CATEGORY(InString)";
"""
        pf = _parse(tmp_path, "macro_built.cpp", src)
        assert {s.name for s in pf.symbols} <= {
            "MY_DECLARE_LOG",
            "MY_PRIMARY_MOD",
            "DECLARE_LOG_CATEGORY_EXTERN",
        }
        assert [s for s in pf.symbols if s.kind in ("variable", "module")] == []

    def test_unreal_project_ingestion_marks_game_module_entry_point(self, tmp_path: Path) -> None:
        for rel, body in _UNREAL_PROJECT_FILES:
            p = tmp_path / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(body, encoding="utf-8")

        builder, parser = GraphBuilder(repo_path=tmp_path), ASTParser()
        parsed_by_path = {}
        for fi in FileTraverser(tmp_path).traverse():
            pf = parser.parse_file(fi, _UNREAL_FILES_BY_PATH[fi.path].encode("utf-8"))
            parsed_by_path[fi.path] = pf
            builder.add_file(pf)
        graph = builder.build()

        assert "Source/ShooterCore/Public/ShooterLog.h::LogShooter" in graph.nodes
        assert "Source/ShooterCore/Private/ShooterLog.cpp::LogShooter" in graph.nodes
        assert "Source/ShooterCore/Private/ShooterLog.cpp::LogShooterPrivate" in graph.nodes
        assert "Source/ShooterGame/Private/ShooterGame.cpp::ShooterGame" in graph.nodes

        game_node = graph.nodes["Source/ShooterGame/Private/ShooterGame.cpp"]
        assert game_node.get("is_entry_point") is True
        assert game_node.get("is_reachability_root") is True
        assert parsed_by_path["Source/ShooterGame/Private/ShooterGame.cpp"].file_info.is_entry_point is True

        core_node = graph.nodes["Source/ShooterCore/Private/ShooterCoreModule.cpp"]
        assert core_node.get("is_reachability_root") is True
        assert not core_node.get("is_entry_point")

        plain_node = graph.nodes["Source/ShooterCore/Private/PlainHelper.cpp"]
        assert not plain_node.get("is_reachability_root")
        assert not plain_node.get("is_entry_point")
        assert [s.name for s in parsed_by_path["Source/ShooterCore/Private/PlainHelper.cpp"].symbols] == ["helper"]

    def test_wrapper_define_of_primary_game_module_is_not_entry_point(self, tmp_path: Path) -> None:
        src = (
            "#define WRAP_PRIMARY(Mod) \\\n"
            "    IMPLEMENT_PRIMARY_GAME_MODULE(FDefaultGameModuleImpl, Mod, #Mod)\n"
        )
        pf = _parse(tmp_path, "MacroWrapper.cpp", src)
        graph = nx.DiGraph()
        graph.add_node(pf.file_info.path, node_type="file", is_entry_point=False)
        _mark_cpp_entry_point_files({pf.file_info.path: pf}, graph, {pf.file_info.path: src.encode()})
        assert not graph.nodes[pf.file_info.path].get("is_entry_point")

    def test_string_containing_comment_tokens_does_not_mask_macros(self, tmp_path: Path) -> None:
        src = (
            'const TCHAR* Glob = TEXT("Source/*");\n'
            'const TCHAR* Url = TEXT("https://x"); DEFINE_LOG_CATEGORY(LogAfterUrl);\n'
            'IMPLEMENT_PRIMARY_GAME_MODULE(FDefaultGameModuleImpl, GameAfterGlob, "GameAfterGlob");\n'
        )
        pf = _parse(tmp_path, "Source/GameAfterGlob/Private/GameAfterGlob.cpp", src)
        direct = cpp_macro_synthetic_symbols(None, src, pf.file_info)  # type: ignore[arg-type]
        assert {s.name: s.kind for s in direct} == {
            "LogAfterUrl": "variable",
            "GameAfterGlob": "module",
        }
        assert {s.name: s.kind for s in pf.symbols}.items() >= {
            "LogAfterUrl": "variable",
            "GameAfterGlob": "module",
        }.items()

        graph = nx.DiGraph()
        graph.add_node(pf.file_info.path, node_type="file", is_entry_point=False)
        _mark_cpp_entry_point_files({pf.file_info.path: pf}, graph, {pf.file_info.path: src.encode()})
        assert graph.nodes[pf.file_info.path].get("is_reachability_root") is True
        assert graph.nodes[pf.file_info.path].get("is_entry_point") is True
