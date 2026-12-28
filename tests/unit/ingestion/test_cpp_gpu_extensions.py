"""CUDA (``.cu``, ``.cuh``) and Metal (``.metal``) are read as C++.

No spec claimed the three extensions, so GPU sources were counted as
``skipped_unknown_language``: their kernels had no symbols and an
``#include "blur.cuh"`` led nowhere.
"""

from __future__ import annotations

from pathlib import Path

from repowise.core.entry_candidacy import is_header
from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder
from repowise.core.ingestion.languages.registry import REGISTRY
from repowise.core.ingestion.resolvers.cpp import _HEADER_EXTS, _SOURCE_TU_EXTS

HEADER = "#pragma once\n__device__ float clampf(float v);\n"
SOURCE = (
    '#include "blur.cuh"\n'
    "__device__ float clampf(float v) { return v < 0 ? 0 : v; }\n"
    "__global__ void blur_kernel(float* out, int n) { out[0] = clampf(out[0]); }\n"
)


def _build(repo: Path):
    parser = ASTParser()
    builder = GraphBuilder(repo_path=repo)
    for fi in FileTraverser(repo).traverse():
        builder.add_file(parser.parse_file(fi, Path(fi.abs_path).read_bytes()))
    return builder.build()


def _write(repo: Path) -> None:
    (repo / "blur.cuh").write_text(HEADER)
    (repo / "blur.cu").write_text(SOURCE)
    (repo / "main.cpp").write_text(
        '#include "blur.cuh"\nfloat use(float v) { return clampf(v); }\n'
    )


class TestExtensionRegistration:
    def test_gpu_extensions_map_to_cpp(self) -> None:
        for ext in (".cu", ".cuh", ".metal"):
            assert REGISTRY.from_extension(ext) == "cpp"

    def test_sources_and_headers_are_sorted(self) -> None:
        assert ".cu" in _SOURCE_TU_EXTS and ".metal" in _SOURCE_TU_EXTS
        assert ".cuh" in _HEADER_EXTS and ".cuh" not in _SOURCE_TU_EXTS
        assert is_header("src/blur.cuh")
        assert not is_header("src/blur.cu")


class TestCudaGraph:
    def test_kernel_is_indexed(self, tmp_path: Path) -> None:
        _write(tmp_path)
        graph = _build(tmp_path)
        assert graph.has_node("blur.cu::blur_kernel")
        assert graph.has_node("blur.cu::clampf")

    def test_include_of_a_cuh_is_an_import_edge(self, tmp_path: Path) -> None:
        _write(tmp_path)
        graph = _build(tmp_path)
        assert graph.has_edge("blur.cu", "blur.cuh")
        assert graph.has_edge("main.cpp", "blur.cuh")

    def test_cuh_pairs_with_its_cu(self, tmp_path: Path) -> None:
        _write(tmp_path)
        graph = _build(tmp_path)
        assert graph.has_edge("blur.cuh", "blur.cu")
