"""Tests for the CMake reader."""

from __future__ import annotations

from pathlib import Path

from repowise.core.ingestion.external_systems import cmake


def _write(tmp_path: Path, rel: str, text: str) -> Path:
    p = tmp_path / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def test_add_executable_with_inline_sources(tmp_path):
    cml = _write(tmp_path, "CMakeLists.txt", """
        cmake_minimum_required(VERSION 3.10)
        project(demo)
        add_executable(demo_app main.cc helper.cc helper.h)
    """)
    cm = cmake.parse_cmake_lists(cml, repo_root=tmp_path)
    assert cm.path == "CMakeLists.txt"
    assert len(cm.targets) == 1
    t = cm.targets[0]
    assert t.name == "demo_app"
    assert t.kind == "executable"
    assert "main.cc" in t.sources and "helper.cc" in t.sources
    assert "helper.h" in t.private_headers


def test_add_library_with_target_sources_public(tmp_path):
    _write(tmp_path, "lib/CMakeLists.txt", """
        add_library(libfoo STATIC)
        target_sources(libfoo PRIVATE foo.cc)
        target_sources(libfoo PUBLIC include/foo/foo.h)
        target_include_directories(libfoo PUBLIC include)
    """)
    cm = cmake.parse_cmake_lists(tmp_path / "lib/CMakeLists.txt", repo_root=tmp_path)
    t = cm.targets[0]
    assert t.kind == "library_static"
    assert "lib/foo.cc" in t.sources
    assert "lib/include/foo/foo.h" in t.public_headers
    assert "lib/include" in t.include_dirs


def test_directory_variables_resolve_to_the_subdirectory(tmp_path):
    _write(tmp_path, "core/CMakeLists.txt", """
        add_library(core STATIC ${CMAKE_CURRENT_SOURCE_DIR}/a.cpp)
        target_include_directories(core PUBLIC "${CMAKE_CURRENT_SOURCE_DIR}")
        target_include_directories(core PUBLIC ${CMAKE_CURRENT_LIST_DIR}/../shared)
        target_include_directories(core PRIVATE "${PROJECT_SOURCE_DIR}/core/detail")
        target_include_directories(core PRIVATE ${CMAKE_SOURCE_DIR}/third)
        add_subdirectory(${CMAKE_CURRENT_SOURCE_DIR}/sub)
    """)
    cm = cmake.parse_cmake_lists(tmp_path / "core/CMakeLists.txt", repo_root=tmp_path)
    t = cm.targets[0]
    assert t.sources == ["core/a.cpp"]
    assert t.include_dirs == ["core", "shared"]
    assert t.private_include_dirs == ["core/detail", "third"]
    assert cm.subdirectories == ["core/sub"]


def test_directory_variables_survive_a_root_with_a_space(tmp_path):
    root = tmp_path / "my repo"
    _write(root, "a/b/CMakeLists.txt", """
        add_library(lib STATIC x.cpp)
        target_include_directories(lib PUBLIC ${PROJECT_SOURCE_DIR}/include)
    """)
    cm = cmake.parse_cmake_lists(root / "a/b/CMakeLists.txt", repo_root=root)
    assert cm.targets[0].include_dirs == ["include"]


def test_a_drive_letter_path_counts_as_absolute():
    root = "D:/work/repo"
    assert cmake._resolve_repo_rel("core", "D:/work/repo/core/inc", repo_root_posix=root) == "core/inc"
    assert cmake._resolve_repo_rel("core", "C:/sdk/include", repo_root_posix=root) == "C:/sdk/include"
    assert cmake._resolve_repo_rel("core", "inc/../x", repo_root_posix=root) == "core/x"
    assert cmake._resolve_repo_rel("core", "${SDK}/inc", repo_root_posix=root) == "${SDK}/inc"


def test_get_filename_component_names_a_source_root(tmp_path):
    _write(tmp_path, "app/cpp/CMakeLists.txt", """
        get_filename_component(NATIVE_DIR "${CMAKE_CURRENT_SOURCE_DIR}/../../native" ABSOLUTE)
        get_filename_component(UP_DIR "${CMAKE_CURRENT_SOURCE_DIR}/../shared/x.txt" DIRECTORY)
        add_library(analysis SHARED ${NATIVE_DIR}/dsp/tempo.cpp ${UP_DIR}/io.cpp jni/glue.cpp)
    """)
    cm = cmake.parse_cmake_lists(tmp_path / "app/cpp/CMakeLists.txt", repo_root=tmp_path)
    assert sorted(cm.targets[0].sources) == [
        "app/cpp/jni/glue.cpp", "app/shared/io.cpp", "native/dsp/tempo.cpp",
    ]


def test_get_filename_component_base_dir_and_parent_of_the_current_dir(tmp_path):
    _write(tmp_path, "app/CMakeLists.txt", """
        get_filename_component(D native ABSOLUTE BASE_DIR "${CMAKE_SOURCE_DIR}")
        get_filename_component(P "${CMAKE_CURRENT_SOURCE_DIR}" DIRECTORY)
        add_library(x ${D}/x.cpp ${P}/shared/y.cpp)
    """)
    cm = cmake.parse_cmake_lists(tmp_path / "app/CMakeLists.txt", repo_root=tmp_path)
    assert sorted(cm.targets[0].sources) == ["native/x.cpp", "shared/y.cpp"]


def test_add_subdirectory_reactor(tmp_path):
    _write(tmp_path, "CMakeLists.txt", """
        add_subdirectory(libfoo)
        add_subdirectory(app)
    """)
    _write(tmp_path, "libfoo/CMakeLists.txt", "add_library(foo SHARED foo.cc)")
    _write(tmp_path, "app/CMakeLists.txt", "add_executable(my_app main.cc)")
    files = cmake.discover_cmake_reactor(tmp_path)
    by_path = {f.path: f for f in files}
    assert "CMakeLists.txt" in by_path
    assert "libfoo/CMakeLists.txt" in by_path
    assert "app/CMakeLists.txt" in by_path
    libfoo = by_path["libfoo/CMakeLists.txt"]
    assert libfoo.targets[0].kind == "library_shared"
    app = by_path["app/CMakeLists.txt"]
    assert app.targets[0].kind == "executable"


def test_if_block_marks_conditional_sources(tmp_path):
    _write(tmp_path, "CMakeLists.txt", """
        add_library(plat STATIC stub.cc)
        if(WIN32)
          target_sources(plat PRIVATE env_windows.cc)
        endif()
        if(UNIX)
          target_sources(plat PRIVATE env_posix.cc)
        endif()
    """)
    cm = cmake.parse_cmake_lists(tmp_path / "CMakeLists.txt", repo_root=tmp_path)
    t = cm.targets[0]
    assert "env_windows.cc" in t.conditional_sources
    assert "env_posix.cc" in t.conditional_sources
    assert "stub.cc" not in t.conditional_sources


def test_a_name_declared_in_if_and_else_arms_is_one_target(tmp_path):
    _write(tmp_path, "CMakeLists.txt", """
        if(WIN32)
          add_library(env STATIC env_windows.cc)
        else()
          add_library(env STATIC env_posix.cc)
        endif()
        target_link_libraries(env PRIVATE util)
    """)
    cm = cmake.parse_cmake_lists(tmp_path / "CMakeLists.txt", repo_root=tmp_path)
    assert [t.name for t in cm.targets] == ["env"]
    t = cm.targets[0]
    assert t.sources == ["env_windows.cc", "env_posix.cc"]
    assert t.conditional_sources == ["env_windows.cc", "env_posix.cc"]
    assert t.link_deps == ["util"]


def test_find_package_emits_external_record(tmp_path):
    cml = _write(tmp_path, "CMakeLists.txt", """
        find_package(Boost 1.74 REQUIRED)
        find_package(OpenSSL REQUIRED)
    """)
    records = cmake.parse(cml, tmp_path)
    names = {r.name for r in records}
    assert names == {"Boost", "OpenSSL"}
    boost = next(r for r in records if r.name == "Boost")
    assert boost.version == "1.74"
    assert boost.ecosystem == "cmake"


def test_hash_inside_string_is_not_a_comment(tmp_path):
    cml = _write(tmp_path, "CMakeLists.txt", """
        message(STATUS "issue #12 (see docs)")
        find_package(Boost 1.74 REQUIRED)  # a "quoted" word
        find_package(OpenSSL REQUIRED)
    """)
    assert [r.name for r in cmake.parse(cml, tmp_path)] == ["Boost", "OpenSSL"]


def test_bracket_comments_of_any_length_are_skipped(tmp_path):
    cml = _write(tmp_path, "CMakeLists.txt", """
        #[[ find_package(Boost) ]] find_package(ZLIB)
        #[==[
        find_package(OpenSSL) ]]
        find_package(CURL)
        ]==]
    """)
    assert [r.name for r in cmake.parse(cml, tmp_path)] == ["ZLIB"]


def test_set_expansion(tmp_path):
    _write(tmp_path, "CMakeLists.txt", """
        set(LIB_SRC a.cc b.cc)
        add_library(thing STATIC ${LIB_SRC})
    """)
    cm = cmake.parse_cmake_lists(tmp_path / "CMakeLists.txt", repo_root=tmp_path)
    t = cm.targets[0]
    assert "a.cc" in t.sources and "b.cc" in t.sources


def test_self_appending_set_grows_linearly(tmp_path):
    # FLAGS is never defined before the first append, so its value keeps a
    # literal ``${FLAGS}``. Rescanning that reference doubled the value on
    # every pass and every later ``set``.
    appends = "\n".join(f'set(FLAGS "${{FLAGS}} -f{i}")' for i in range(12))
    _write(tmp_path, "CMakeLists.txt", appends)
    cm = cmake.parse_cmake_lists(tmp_path / "CMakeLists.txt", repo_root=tmp_path)
    assert cm.variables["FLAGS"] == "${FLAGS} " + " ".join(f"-f{i}" for i in range(12))


def test_a_value_is_expanded_when_set_not_when_used(tmp_path):
    # As in CMake: DIR is undefined when SRC is set, so a later DIR does not
    # reach into SRC's stored value.
    _write(tmp_path, "CMakeLists.txt", """
        set(SRC ${DIR}/a.cc)
        set(DIR lib)
        set(OUT ${SRC})
    """)
    cm = cmake.parse_cmake_lists(tmp_path / "CMakeLists.txt", repo_root=tmp_path)
    assert cm.variables["OUT"] == "${DIR}/a.cc"


def test_nested_variable_names_still_expand(tmp_path):
    _write(tmp_path, "CMakeLists.txt", """
        set(KIND fast)
        set(SRC_fast fast.cc)
        add_library(thing STATIC ${SRC_${KIND}})
    """)
    cm = cmake.parse_cmake_lists(tmp_path / "CMakeLists.txt", repo_root=tmp_path)
    assert cm.targets[0].sources == ["fast.cc"]


def test_target_compile_definitions(tmp_path):
    _write(tmp_path, "CMakeLists.txt", """
        add_library(thing STATIC a.cc)
        target_compile_definitions(thing PRIVATE -DTHING_EXPORT_BUILD THING_API)
    """)
    cm = cmake.parse_cmake_lists(tmp_path / "CMakeLists.txt", repo_root=tmp_path)
    t = cm.targets[0]
    assert "THING_EXPORT_BUILD" in t.compile_defines
    assert "THING_API" in t.compile_defines


def test_malformed_does_not_raise(tmp_path):
    p = tmp_path / "CMakeLists.txt"
    p.write_text("add_executable(", encoding="utf-8")
    cm = cmake.parse_cmake_lists(p, repo_root=tmp_path)
    # Trailing-open paren is tolerated; either zero targets or the args are
    # captured but we don't crash.
    assert isinstance(cm.targets, list)


def test_orphan_glob_reads_the_snapshot_when_given_one(tmp_path):
    """A snapshot answers the orphan sweep, and answers it the same way.

    ``discover_cmake_reactor`` falls back to a repo-wide glob for
    ``CMakeLists.txt`` files no ``add_subdirectory`` chain reached. That glob
    is the one every resolver used to pay for separately; it now reads a
    shared :class:`WalkSnapshot` when the caller has one. Same files either
    way — a caller must not be able to tell which path served it.
    """
    from repowise.core.fs_walk import WalkSnapshot

    _write(tmp_path, "CMakeLists.txt", "project(top)")
    _write(tmp_path, "orphan/CMakeLists.txt", "add_library(orphan STATIC o.cc)")

    live = cmake.discover_cmake_reactor(tmp_path)
    shared = cmake.discover_cmake_reactor(tmp_path, snapshot=WalkSnapshot(tmp_path))

    assert {f.path for f in shared} == {f.path for f in live}
    assert "orphan/CMakeLists.txt" in {f.path for f in shared}


def test_orphan_glob_honours_the_snapshot_nested_repo_setting(tmp_path):
    """The snapshot decides whether a nested checkout is in scope.

    Pruning nested git repos is the default, so an orphan under one stays
    hidden. A snapshot built with ``prune_nested_git=False`` — what a repo
    indexed with ``--include-nested-repos`` gets — surfaces it, which is the
    point of sharing the traverser's own boundary rather than restating it.
    """
    from repowise.core.fs_walk import WalkSnapshot

    _write(tmp_path, "CMakeLists.txt", "project(top)")
    _write(tmp_path, "vendored/.git", "gitdir: elsewhere")
    _write(tmp_path, "vendored/CMakeLists.txt", "add_library(vend STATIC v.cc)")

    pruned = cmake.discover_cmake_reactor(tmp_path, snapshot=WalkSnapshot(tmp_path))
    included = cmake.discover_cmake_reactor(
        tmp_path, snapshot=WalkSnapshot(tmp_path, prune_nested_git=False)
    )

    assert "vendored/CMakeLists.txt" not in {f.path for f in pruned}
    assert "vendored/CMakeLists.txt" in {f.path for f in included}
