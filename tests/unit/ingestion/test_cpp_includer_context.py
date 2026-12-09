"""A C++ header types names through what every unit that includes it reaches.

An ``.inl`` included at the bottom of its class header, or a header written for
an umbrella or precompiled-header build, uses names only its includer brought
in. Two same-named classes elsewhere in the repository keep the repository-wide
tier from answering, so only the units' shared reach can pick one.
"""

from __future__ import annotations

from pathlib import Path

from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder

_ENGINE_VEC = "class Vec3 { public: float Dot(const Vec3& o) const { return 0; } };\n"
_SHADER_VEC = "struct Vec3 { float Dot(const Vec3& o) const { return 1; } };\n"
_QUAT_H = (
    '#include "vec3.h"\n'
    "class Quat { public: float Angle(const Vec3& a, const Vec3& b) const; };\n"
    '#include "quat.inl"\n'
)
_QUAT_INL = "inline float Quat::Angle(const Vec3& a, const Vec3& b) const { return a.Dot(b); }\n"
_ENGINE_DOT = "engine/math/vec3.h::Vec3::Dot"
_SHADER_DOT = "shaders/vec3.h::Vec3::Dot"


def _write(repo: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def _build(repo: Path):
    builder = GraphBuilder(repo_path=repo)
    parser = ASTParser()
    for fi in FileTraverser(repo).traverse():
        builder.add_file(parser.parse_file(fi, Path(fi.abs_path).read_bytes()))
    return builder.build()


def _callees(graph, caller: str) -> set[str]:
    return {
        target
        for _source, target, data in graph.out_edges(caller, data=True)
        if data.get("edge_type") == "calls"
    }


def _engine(repo: Path, **extra: str) -> None:
    _write(
        repo,
        {
            "engine/math/vec3.h": _ENGINE_VEC,
            "shaders/vec3.h": _SHADER_VEC,
            "engine/math/quat.h": _QUAT_H,
            "engine/math/quat.inl": _QUAT_INL,
            "engine/main.cpp": '#include "math/quat.h"\nint main() { return 0; }\n',
            **extra,
        },
    )


def test_inl_types_a_parameter_through_its_includer(tmp_path: Path) -> None:
    _engine(tmp_path)
    graph = _build(tmp_path)
    assert _callees(graph, "engine/math/quat.inl::Quat::Angle") == {_ENGINE_DOT}


def test_a_test_includer_lends_no_context(tmp_path: Path) -> None:
    # A test that includes the fragment beside the other Vec3 would make the
    # class ambiguous if its reach counted.
    _engine(
        tmp_path,
        **{
            "tests/test_quat.cpp": (
                '#include "../shaders/vec3.h"\n#include "../engine/math/quat.inl"\n'
                "int run() { return 0; }\n"
            )
        },
    )
    graph = _build(tmp_path)
    assert _callees(graph, "engine/math/quat.inl::Quat::Angle") == {_ENGINE_DOT}


def test_includers_do_not_lend_each_other_context(tmp_path: Path) -> None:
    # Two sources include the same include-less header; the shader one's reach
    # must not reach the engine source's own sites through it.
    _write(
        tmp_path,
        {
            "engine/math/vec3.h": _ENGINE_VEC,
            "shaders/vec3.h": _SHADER_VEC,
            "common/types.h": "typedef int Id;\n",
            "engine/use.cpp": (
                '#include "math/vec3.h"\n#include "../common/types.h"\n'
                "float f(const Vec3& a) { return a.Dot(a); }\n"
            ),
            "shaders/use.cpp": (
                '#include "vec3.h"\n#include "../common/types.h"\n'
                "float g(const Vec3& a) { return a.Dot(a); }\n"
            ),
        },
    )
    graph = _build(tmp_path)
    assert _callees(graph, "engine/use.cpp::f") == {_ENGINE_DOT}
    assert _callees(graph, "shaders/use.cpp::g") == {_SHADER_DOT}


def _unit(name: str, *headers: str) -> str:
    includes = "".join(f'#include "{h}"\n' for h in headers)
    return f"{includes}int {name}() {{ return 0; }}\n"


_QUAT_H_BARE = _QUAT_H.replace('#include "vec3.h"\n', "")


def test_units_that_reach_different_classes_lend_neither(tmp_path: Path) -> None:
    # One unit brings the engine Vec3, the other the shader one: the fragment
    # is compiled with each, so neither is the class it means.
    _engine(
        tmp_path,
        **{
            "engine/math/quat.h": _QUAT_H_BARE,
            "engine/main.cpp": _unit("main", "math/vec3.h", "math/quat.h"),
            "shaders/main.cpp": _unit("run", "vec3.h", "../engine/math/quat.h"),
        },
    )
    graph = _build(tmp_path)
    assert _callees(graph, "engine/math/quat.inl::Quat::Angle") == set()


def test_units_that_share_an_umbrella_lend_it(tmp_path: Path) -> None:
    # Every unit includes the umbrella first; the header itself includes nothing.
    _engine(
        tmp_path,
        **{
            "engine/math/quat.h": _QUAT_H_BARE,
            "engine/engine.h": '#include "math/vec3.h"\n',
            "engine/main.cpp": _unit("main", "engine.h", "math/quat.h"),
            "engine/other.cpp": _unit("other", "engine.h", "math/quat.h"),
        },
    )
    graph = _build(tmp_path)
    assert _callees(graph, "engine/math/quat.inl::Quat::Angle") == {_ENGINE_DOT}


def test_a_file_of_another_language_is_no_unit(tmp_path: Path) -> None:
    # A script importing the fragment as an asset compiles nothing with it.
    _engine(tmp_path, **{"web/asset.js": 'import "../engine/math/quat.inl";\n'})
    graph = _build(tmp_path)
    assert _callees(graph, "engine/math/quat.inl::Quat::Angle") == {_ENGINE_DOT}


def test_a_generated_test_unit_lends_no_context(tmp_path: Path) -> None:
    _engine(
        tmp_path,
        **{
            "tests/rival.generated.cpp": _unit(
                "rival", "../shaders/vec3.h", "../engine/math/quat.h"
            )
        },
    )
    graph = _build(tmp_path)
    assert _callees(graph, "engine/math/quat.inl::Quat::Angle") == {_ENGINE_DOT}
