"""Unit tests for C/C++ registration-macro synthetic-symbol synthesis."""

from __future__ import annotations

import inspect
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import networkx as nx

from repowise.core.ingestion.extractors.synthetic_symbols.cpp_macros import _symbol
from repowise.core.ingestion.graph_warmups import (
    _CPP_ENTRY_MARKERS,
    _mark_cpp_entry_point_files,
)
from repowise.core.ingestion.models import FileInfo
from repowise.core.ingestion.parser import parse_file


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
    f.write_text(src)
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


class TestUnrealMacroSynthesis:
    def test_log_category_declaration_in_header_emits_symbol(
        self, tmp_path: Path
    ) -> None:
        src = """\
#pragma once
DECLARE_LOG_CATEGORY_EXTERN(LogShooter, Log, All);
void ShooterStart();
"""
        pf = _parse(tmp_path, "ShooterLog.h", src, lang="cpp")

        by_name = {s.name: s for s in pf.symbols}
        assert by_name["LogShooter"].kind == "variable"
        assert "ShooterStart" in by_name

    def test_log_category_class_declaration_keeps_enclosing_class(
        self, tmp_path: Path
    ) -> None:
        src = """\
class AShooterActor {
DECLARE_LOG_CATEGORY_CLASS(LogShooterActor, Log, All)
public:
    void Tick();
};
"""
        pf = _parse(tmp_path, "ShooterActor.h", src, lang="cpp")

        by_name = {s.name: s for s in pf.symbols}
        assert by_name["AShooterActor"].kind == "class"
        assert by_name["Tick"].kind == "method"
        assert by_name["LogShooterActor"].kind == "variable"

    def test_log_category_definition_emits_symbol(self, tmp_path: Path) -> None:
        src = """\
#include "ShooterLog.h"
DEFINE_LOG_CATEGORY(LogShooter);
"""
        pf = _parse(tmp_path, "ShooterLog.cpp", src, lang="cpp")

        by_name = {s.name: s for s in pf.symbols}
        assert by_name["LogShooter"].kind == "variable"

    def test_static_log_category_definition_emits_symbol(
        self, tmp_path: Path
    ) -> None:
        src = """\
DEFINE_LOG_CATEGORY_STATIC(LogLocal, Warning, All);
"""
        pf = _parse(tmp_path, "LocalLog.cpp", src, lang="cpp")

        by_name = {s.name: s for s in pf.symbols}
        assert by_name["LogLocal"].kind == "variable"

    def test_implement_module_emits_module_symbol(self, tmp_path: Path) -> None:
        src = """\
IMPLEMENT_MODULE(FDefaultModuleImpl, ShooterCore)
"""
        pf = _parse(tmp_path, "ShooterCore.cpp", src, lang="cpp")

        by_name = {s.name: s for s in pf.symbols}
        assert by_name["ShooterCore"].kind == "module"

    def test_implement_game_module_emits_module_symbol(self, tmp_path: Path) -> None:
        src = """\
IMPLEMENT_GAME_MODULE(FDefaultGameModuleImpl, ShooterEditor)
"""
        pf = _parse(tmp_path, "ShooterEditor.cpp", src, lang="cpp")

        by_name = {s.name: s for s in pf.symbols}
        assert by_name["ShooterEditor"].kind == "module"

    def test_implement_primary_game_module_emits_module_symbol(
        self, tmp_path: Path
    ) -> None:
        src = """\
IMPLEMENT_PRIMARY_GAME_MODULE(FDefaultGameModuleImpl, ShooterGame, "ShooterGame");
"""
        pf = _parse(tmp_path, "ShooterGame.cpp", src, lang="cpp")

        by_name = {s.name: s for s in pf.symbols}
        assert by_name["ShooterGame"].kind == "module"

    def test_macro_defined_in_another_macro_is_skipped(
        self, tmp_path: Path
    ) -> None:
        src = """\
#define MY_LOG(name) DECLARE_LOG_CATEGORY_EXTERN(name, Log, All)
#define MY_MODULE(name) IMPLEMENT_MODULE(FDefaultModuleImpl, name)
"""
        pf = _parse(tmp_path, "Macros.h", src, lang="cpp")

        # The parameter is not a real symbol: only the ``#define``'s own
        # name may come from the grammar.
        assert "name" not in {s.name for s in pf.symbols}

    def test_macro_defined_across_continuation_lines_is_skipped(
        self, tmp_path: Path
    ) -> None:
        src = """\
#define MY_LOG(name) \\
    DECLARE_LOG_CATEGORY_EXTERN(name, Log, All)
#define MY_MODULE(name) \\
    IMPLEMENT_MODULE(FDefaultModuleImpl, name)
"""
        pf = _parse(tmp_path, "ContinuedMacros.h", src, lang="cpp")

        assert "name" not in {s.name for s in pf.symbols}

    def test_indented_define_is_skipped(self, tmp_path: Path) -> None:
        src = """\
    #define MY_LOG(name) DECLARE_LOG_CATEGORY_EXTERN(name, Log, All)
"""
        pf = _parse(tmp_path, "IndentedMacros.h", src, lang="cpp")

        assert "name" not in {s.name for s in pf.symbols}

    def test_computed_argument_is_skipped(self, tmp_path: Path) -> None:
        src = """\
DECLARE_LOG_CATEGORY_EXTERN(LOG_NAME(LogShooter), Log, All);
IMPLEMENT_MODULE(MODULE_CLASS(FImpl), MODULE_NAME);
"""
        pf = _parse(tmp_path, "computed.cpp", src, lang="cpp")

        assert not {"LOG_NAME", "MODULE_CLASS", "MODULE_NAME"} & {
            s.name for s in pf.symbols
        }


class TestUnrealEntryMarkers:
    def test_implement_macros_are_entry_markers(self) -> None:
        assert "IMPLEMENT_MODULE" in _CPP_ENTRY_MARKERS
        assert "IMPLEMENT_GAME_MODULE" in _CPP_ENTRY_MARKERS
        assert "IMPLEMENT_PRIMARY_GAME_MODULE" in _CPP_ENTRY_MARKERS

    def test_implement_primary_game_module_file_is_a_root(
        self, tmp_path: Path
    ) -> None:
        src = 'IMPLEMENT_PRIMARY_GAME_MODULE(FDefaultGameModuleImpl, ShooterGame, "ShooterGame");\n'
        rel = "Source/ShooterGame/ShooterGame.cpp"
        abs_path = tmp_path / rel
        abs_path.parent.mkdir(parents=True)
        abs_path.write_text(src)
        parsed = {
            rel: SimpleNamespace(
                file_info=SimpleNamespace(abs_path=str(abs_path), language="cpp")
            )
        }
        graph = nx.DiGraph()
        graph.add_node(rel, node_type="file")

        _mark_cpp_entry_point_files(parsed, graph, {rel: src.encode()})

        assert graph.nodes[rel]["is_reachability_root"] is True

    def test_plain_cpp_file_is_not_a_root(self, tmp_path: Path) -> None:
        src = "int RegularFunction() { return 0; }\n"
        rel = "Source/ShooterGame/Plain.cpp"
        abs_path = tmp_path / rel
        abs_path.parent.mkdir(parents=True)
        abs_path.write_text(src)
        parsed = {
            rel: SimpleNamespace(
                file_info=SimpleNamespace(abs_path=str(abs_path), language="cpp")
            )
        }
        graph = nx.DiGraph()
        graph.add_node(rel, node_type="file")

        _mark_cpp_entry_point_files(parsed, graph, {rel: src.encode()})

        assert "is_reachability_root" not in graph.nodes[rel]


class TestMacroHelperSignature:
    def test_symbol_helper_stays_below_long_parameter_threshold(self) -> None:
        """Five parameters would trip the ``primitive_obsession`` threshold."""
        assert len(inspect.signature(_symbol).parameters) < 5
