"""What an Xcode project says of its targets."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from repowise.core.ingestion.resolvers.xcode_project import parse_plist, read_targets, read_xcconfig

_PROJECT = """// !$*UTF8*$!
{ objects = {
  R = {isa = PBXProject; mainGroup = G; projectDirPath = ""; buildConfigurationList = RL; targets = (T, U, ); };
  RL = {isa = XCConfigurationList; buildConfigurations = (RC, ); };
  RC = {isa = XCBuildConfiguration; name = Debug; buildSettings = {
    SWIFT_OBJC_BRIDGING_HEADER = "$(SRCROOT)/$(TARGET_NAME)/$(PREFIX)-Bridge.h"; PREFIX = All; }; };
  G = {isa = PBXGroup; children = (A, F /* folder */, S, X, ); sourceTree = "<group>"; };
  A = {isa = PBXFileReference; path = "A file.swift"; sourceTree = "<group>"; };
  F = {isa = PBXGroup; path = Code; children = (B, C, ); sourceTree = "<group>"; };
  B = {isa = PBXFileReference; path = B.swift; sourceTree = "<group>"; };
  C = {isa = PBXFileReference; path = Else/C.swift; sourceTree = SOURCE_ROOT; };
  S = {isa = PBXFileSystemSynchronizedRootGroup; path = Synced; exceptions = (E, ); sourceTree = "<group>"; };
  E = {isa = PBXFileSystemSynchronizedBuildFileExceptionSet; membershipExceptions = (Sub/No.swift, ); target = U; };
  X = {isa = PBXFileReference; path = Config/U.xcconfig; sourceTree = "<group>"; };
  T = {isa = PBXNativeTarget; name = App; buildPhases = (P, ); };
  P = {isa = PBXSourcesBuildPhase; files = (BA, BB, BC, GONE, ); };
  BA = {isa = PBXBuildFile; fileRef = A; }; BB = {isa = PBXBuildFile; fileRef = B; };
  BC = {isa = PBXBuildFile; fileRef = C; };
  U = {isa = PBXNativeTarget; name = Kit; buildConfigurationList = UL; fileSystemSynchronizedGroups = (S, ); };
  UL = {isa = XCConfigurationList; buildConfigurations = (UC, ); };
  UC = {isa = XCBuildConfiguration; name = Debug; baseConfigurationReference = X; buildSettings = { }; };
}; rootObject = R; }
"""
_FILES = {
    "ios/App.xcodeproj/project.pbxproj": _PROJECT,
    "ios/Config/U.xcconfig": '#include "Base.xcconfig"\nPREFIX = Kit // the short one\n',
    "ios/Config/Base.xcconfig": '#include "U.xcconfig"\nPREFIX = Base\nOTHER[sdk=ios*] = "1"\n',
}


def _read(path: str) -> str:
    return _FILES.get(path, "")


def test_a_target_has_the_files_of_its_phases_and_folders() -> None:
    app, kit = read_targets("ios/App.xcodeproj", _read)
    assert app.files == {"ios/A file.swift", "ios/Code/B.swift", "ios/Else/C.swift"}
    assert app.compiles("ios/Code/B.swift")
    assert not app.compiles("ios/Synced/D.swift")
    assert kit.compiles("ios/Synced/Deep/D.swift")
    assert not kit.compiles("ios/Synced/Sub/No.swift")


def test_a_bridging_header_is_written_with_the_settings_of_its_target() -> None:
    _, kit = read_targets("ios/App.xcodeproj", _read)
    assert kit.bridging_headers == ("ios/Kit/Kit-Bridge.h",)


def test_the_settings_file_of_a_target_may_be_in_a_folder_taken_in_as_it_is() -> None:
    inside = "baseConfigurationReferenceAnchor = S; baseConfigurationReferenceRelativePath = Set/K.xcconfig;"
    held = {
        "ios/App.xcodeproj/project.pbxproj": _PROJECT.replace("baseConfigurationReference = X;", inside),
        "ios/Synced/Set/K.xcconfig": "PRODUCT_NAME = Tools\n",
    }
    _, kit = read_targets("ios/App.xcodeproj", lambda path: held.get(path, ""))
    assert kit.modules == ("Tools",)


def test_a_target_is_a_module_with_the_name_of_its_product() -> None:
    app, kit = read_targets("ios/App.xcodeproj", _read)
    assert (app.modules, kit.modules) == (("App",), ("Kit",))
    text = _PROJECT.replace("baseConfigurationReference = X; buildSettings = { };", "buildSettings = { PRODUCT_NAME = Tools; };")
    _, kit = read_targets("ios/App.xcodeproj", lambda _: text)
    assert kit.modules == ("Tools",)


def test_a_bundle_of_tests_says_so() -> None:
    kind = 'productType = "com.apple.product-type.bundle.unit-test"; '
    text = _PROJECT.replace("name = App; ", f"name = App; {kind}")
    app, kit = read_targets("ios/App.xcodeproj", lambda _: text)
    assert (app.tests, kit.tests) == (True, False)


def test_an_exception_adds_a_file_to_a_target_without_the_folder() -> None:
    text = _PROJECT.replace("(Sub/No.swift, ); target = U;", "(Sub/No.swift, ); target = T;")
    app, kit = read_targets("ios/App.xcodeproj", lambda _: text)
    assert app.compiles("ios/Synced/Sub/No.swift")
    assert kit.compiles("ios/Synced/Sub/No.swift")


def test_settings_files_that_include_each_other_end() -> None:
    assert read_xcconfig("ios/Config/U.xcconfig", _read) == {"PREFIX": "Kit", "OTHER": "1"}


def test_a_broken_project_says_nothing() -> None:
    for text in ("", "{", "{ a = ; }", "}", "{ objects = (1); }", _PROJECT[:900]):
        assert read_targets("x.xcodeproj", lambda _, text=text: text) == []
    assert parse_plist('{ a = (1, "b\\"c", { d = e; }, ); }') == {"a": ["1", 'b\\"c', {"d": "e"}]}


def test_a_target_says_its_id_kind_sources_and_dependencies() -> None:
    app, kit = read_targets("ios/App.xcodeproj", _read)
    assert (app.id, kit.id) == ("T", "U")
    assert (app.native, kit.native) == (True, True)
    assert app.sources == {"ios/A file.swift", "ios/Code/B.swift", "ios/Else/C.swift"}
    assert kit.sources == set()
    assert (app.depends_on, kit.depends_on) == (set(), set())
    assert kit.compiles_source("ios/Synced/Deep/D.SWIFT")
    assert not kit.compiles_source("ios/Synced/Deep/D.h")
    assert not kit.compiles_source("ios/Synced/icon.png")
    assert not kit.compiles_source("ios/Synced/Sub/No.swift")
    assert kit.compiles("ios/Synced/icon.png")


def test_only_a_sources_phase_and_compiled_exceptions_are_sources() -> None:
    text = _PROJECT.replace("(Sub/No.swift, ); target = U;", "(Sub/No.swift, Sub/icon.png, ); target = T;")
    text = text.replace("isa = PBXSourcesBuildPhase", "isa = PBXResourcesBuildPhase")
    app, _ = read_targets("ios/App.xcodeproj", lambda _: text)
    assert app.sources == {"ios/Synced/Sub/No.swift"}
    assert "ios/Synced/Sub/icon.png" in app.files
    assert "ios/Code/B.swift" in app.files


def test_a_dependency_is_followed_by_id_and_an_aggregate_is_not_native() -> None:
    text = _PROJECT.replace("name = App; ", "name = App; dependencies = (D, ); ").replace(
        "X = {isa = PBXFileReference;",
        "D = {isa = PBXTargetDependency; targetProxy = PX; };\n"
        "  PX = {isa = PBXContainerItemProxy; containerPortal = R; remoteGlobalIDString = U; };\n"
        "  X = {isa = PBXFileReference;",
    )
    app, kit = read_targets("ios/App.xcodeproj", lambda _: text)
    assert (app.depends_on, kit.depends_on) == ({"U"}, set())
    remote = text.replace("containerPortal = R;", "containerPortal = Z;")
    assert read_targets("ios/App.xcodeproj", lambda _: remote)[0].depends_on == set()
    aggregate = text.replace("U = {isa = PBXNativeTarget;", "U = {isa = PBXAggregateTarget;")
    assert read_targets("ios/App.xcodeproj", lambda _: aggregate)[1].native is False


@pytest.mark.parametrize("written", ["nonsense", "(a, b, )"])
def test_build_settings_that_are_no_table_say_nothing(written: str) -> None:
    written = written if written.startswith("(") else f'"{written}"'
    text = _PROJECT.replace("buildSettings = { };", f"buildSettings = {written};")
    _, kit = read_targets("ios/App.xcodeproj", lambda _: text)
    assert (kit.name, kit.modules) == ("Kit", ("Kit",))


def _counted(files: dict[str, str]) -> tuple[list[str], Callable[[str], str]]:
    reads: list[str] = []

    def read(path: str) -> str:
        reads.append(path)
        if len(reads) > 2 * len(files):
            raise AssertionError(f"read {len(reads)} times for {len(files)} files")
        return files.get(path, "")

    return reads, read


def test_a_settings_file_that_includes_itself_is_read_once() -> None:
    files = {"A.xcconfig": '#include "A.xcconfig"\n#include "A.xcconfig"\nKEY = a\n'}
    reads, read = _counted(files)
    assert read_xcconfig("A.xcconfig", read) == {"KEY": "a"}
    assert reads == ["A.xcconfig"]


def test_a_deep_chain_of_double_includes_reads_each_file_once() -> None:
    files = {f"{n}.xcconfig": f'#include "{n + 1}.xcconfig"\n' * 2 for n in range(30)}
    files["30.xcconfig"] = "KEY = end\n"
    reads, read = _counted(files)
    assert read_xcconfig("0.xcconfig", read) == {"KEY": "end"}
    assert sorted(reads) == sorted(files)


def test_a_repeated_include_applies_again() -> None:
    files = {
        "top.xcconfig": '#include "a.xcconfig"\n#include "b.xcconfig"\n#include "a.xcconfig"\n',
        "a.xcconfig": "KEY = a\n",
        "b.xcconfig": "KEY = b\nOTHER = b\n",
    }
    reads, read = _counted(files)
    assert read_xcconfig("top.xcconfig", read) == {"KEY": "a", "OTHER": "b"}
    assert sorted(reads) == sorted(files)


def test_mutual_double_includes_read_each_file_once() -> None:
    files = {
        "a.xcconfig": '#include "b.xcconfig"\n#include "b.xcconfig"\nA = 1\n',
        "b.xcconfig": '#include "a.xcconfig"\n#include "a.xcconfig"\nB = 2\n',
    }
    reads, read = _counted(files)
    assert read_xcconfig("a.xcconfig", read) == {"A": "1", "B": "2"}
    assert reads == ["a.xcconfig", "b.xcconfig"]
