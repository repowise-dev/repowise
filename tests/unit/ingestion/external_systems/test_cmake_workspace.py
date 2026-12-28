"""Parsing boundaries for local CMake workspace dependencies."""

from pathlib import Path

from repowise.core.ingestion.external_systems.cmake import (
    _SOURCE_TOKENS,
    _first_declarations,
    _local_source,
    _scan_commands,
    _source_token,
    _top_level_commands,
    discover_cmake_reactor,
    local_source_dirs,
)


def test_incomplete_command_does_not_hide_an_earlier_complete_source():
    text = "add_subdirectory(../first out)\nadd_subdirectory(../second"
    [first] = _scan_commands(text, strict=True)
    assert _local_source(first) == "../first"
    # The existing target reader tolerates partial files.
    assert len(_scan_commands(text)) == 2


def test_bracket_argument_cannot_promote_the_binary_directory_to_source():
    text = "add_subdirectory([=[generated)]=] ../binary) # trailing comment"
    masked = _SOURCE_TOKENS.sub(_source_token, text)
    [command] = _scan_commands(masked, strict=True)
    assert _local_source(command) is None


def test_first_declaration_keeps_its_position_inside_the_conditional():
    text = (
        "if(USE_REMOTE)\n"
        "  FetchContent_Declare(Lib URL https://example.org/lib)\n"
        "endif()\n"
        "FetchContent_Declare(lib SOURCE_DIR ${CMAKE_CURRENT_SOURCE_DIR}/../lib)\n"
        "add_subdirectory(../tools out)\n"
    )
    declarations = [cmd for cmd in _first_declarations(text) if cmd.name == "fetchcontent_declare"]
    assert [cmd.args[0] for cmd in declarations] == ["Lib"]
    [tools] = _top_level_commands(text)
    assert _local_source(tools) == "../tools"


def test_reactor_keeps_sibling_sources_outside_the_local_build(tmp_path: Path):
    app = tmp_path / "app"
    app.mkdir()
    manifest = app / "CMakeLists.txt"
    manifest.write_text('add_subdirectory("../shared lib" out)\n', encoding="utf-8")
    sibling = tmp_path / "shared lib"
    sibling.mkdir()
    (sibling / "CMakeLists.txt").touch()
    generated = app / "cmake-build-release"
    generated.mkdir()
    (generated / "CMakeLists.txt").touch()

    assert list(local_source_dirs(manifest)) == ["../shared lib"]
    assert [cm.path for cm in discover_cmake_reactor(app)] == ["CMakeLists.txt"]
