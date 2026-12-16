"""The repowise-grammars wheels: what the build script writes and how repowise finds it."""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import struct
import sys
import tomllib
import zipfile
from pathlib import Path
from types import ModuleType

import pytest

from repowise.core.ingestion.parser import grammars

_ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture(scope="module")
def build() -> ModuleType:
    path = _ROOT / "scripts" / "build_grammar_wheels.py"
    spec = importlib.util.spec_from_file_location("build_grammar_wheels", path)
    module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


def _macho(major: int, minor: int, command: int = 0x32) -> bytes:
    """A thin 64-bit Mach-O header with one version load command."""
    version = (major << 16) | (minor << 8)
    header = b"\xcf\xfa\xed\xfe" + struct.pack("<IIIIIII", 0, 0, 0, 1, 24, 0, 0)
    if command == 0x32:
        load = struct.pack("<IIIIII", command, 24, 1, version, version, 0)
    else:
        load = struct.pack("<IIII", command, 16, version, version) + bytes(8)
    return header + load


def test_the_wheel_grammars_are_every_grammar_repowise_loads_from_the_pack(
    build: ModuleType,
) -> None:
    from repowise.core.ingestion.languages.registry import REGISTRY

    runtime = {
        spec.grammar_loader_args[0] if spec.grammar_loader_args else spec.tag
        for spec in REGISTRY.all_specs()
        if grammars.downloads_grammar_at_runtime(spec.tag)
    }
    assert set(build.GRAMMARS) == runtime | set(grammars.EMBEDDED_RUNTIME_GRAMMARS)


def test_the_wheels_come_from_the_pack_release_uv_lock_installs(build: ModuleType) -> None:
    """CI tests the queries against the locked pack, so the wheels carry those grammars."""
    lock = tomllib.loads((_ROOT / "uv.lock").read_text(encoding="utf-8"))
    locked = {p["name"]: p["version"] for p in lock["package"]}
    assert locked["tree-sitter-language-pack"] == build.PACK_VERSION, (
        "bump PACK_VERSION in scripts/build_grammar_wheels.py and release repowise-grammars"
    )


@pytest.mark.parametrize(
    ("symbols", "tag"),
    [
        ([b"GLIBC_2.2.5", b"GLIBC_2.4"], "manylinux_2_17_x86_64"),
        ([b"GLIBC_2.4", b"GLIBC_2.28"], "manylinux_2_28_x86_64"),
        ([], "manylinux_2_17_x86_64"),
    ],
)
def test_a_linux_wheel_is_tagged_with_the_newest_glibc_its_libraries_need(
    build: ModuleType, symbols: list[bytes], tag: str
) -> None:
    libraries = {"libtree_sitter_cobol.so": b"\x7fELF" + b"\0".join(symbols)}
    assert build.platform_tag("linux-x86_64", libraries) == tag


def test_a_macos_wheel_is_tagged_with_the_newest_minimum_version(build: ModuleType) -> None:
    libraries = {"a.dylib": _macho(14, 2), "b.dylib": _macho(15, 0)}
    assert build.platform_tag("macos-arm64", libraries) == "macosx_15_0_arm64"
    # Before macOS 11 the minor version is part of the tag.
    old = {"a.dylib": _macho(10, 13, command=0x24)}
    assert build.platform_tag("macos-x86_64", old) == "macosx_10_13_x86_64"


def test_a_windows_wheel_is_tagged_by_architecture(build: ModuleType) -> None:
    assert build.platform_tag("windows-aarch64", {}) == "win_arm64"
    assert build.platform_tag("windows-x86_64", {}) == "win_amd64"


def test_the_wheel_holds_the_libraries_and_a_record_that_matches(
    build: ModuleType, tmp_path: Path
) -> None:
    libraries = {f"tree_sitter_{g}.dll": g.encode() * 10 for g in build.GRAMMARS}

    wheel = build.write_wheel(tmp_path, "win_amd64", libraries)

    assert wheel.name == "repowise_grammars-0.1.0-py3-none-win_amd64.whl"
    with zipfile.ZipFile(wheel) as archive:
        names = set(archive.namelist())
        assert {f"repowise_grammars/libs/{name}" for name in libraries} <= names
        assert "repowise_grammars/__init__.py" in names
        wheel_meta = archive.read("repowise_grammars-0.1.0.dist-info/WHEEL").decode()
        assert "Tag: py3-none-win_amd64" in wheel_meta
        assert "Root-Is-Purelib: false" in wheel_meta
        record = archive.read("repowise_grammars-0.1.0.dist-info/RECORD").decode()
        for line in filter(None, record.splitlines()):
            path, digest, size = line.split(",")
            if not digest:
                continue
            data = archive.read(path)
            expected = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=")
            assert digest == f"sha256={expected.decode()}"
            assert int(size) == len(data)
        assert names == {line.split(",")[0] for line in record.splitlines() if line}


def test_a_bundle_missing_a_grammar_fails_the_build(build: ModuleType) -> None:
    import io
    import tarfile

    zstd = pytest.importorskip("compression.zstd")
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        info = tarfile.TarInfo("./libtree_sitter_cobol.so")
        info.size = 3
        tar.addfile(info, io.BytesIO(b"elf"))

    with pytest.raises(SystemExit, match="bundle has no"):
        build.extract_libraries("linux-x86_64", zstd.compress(buffer.getvalue()))


@pytest.fixture
def bundled(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[str]:
    """A repowise-grammars folder holding the COBOL library only; returns the loads."""
    (tmp_path / "tree_sitter_cobol.dll").write_bytes(b"")
    monkeypatch.setattr(grammars, "_bundled_grammar_dir", lambda: tmp_path)
    monkeypatch.delenv(grammars.GRAMMAR_DIR_ENV, raising=False)
    loads: list[str] = []

    def _load(path: Path, name: str) -> object:
        import tree_sitter_python
        from tree_sitter import Language

        loads.append(path.name)
        return Language(tree_sitter_python.language())

    monkeypatch.setattr(grammars, "_load_library", _load)
    return loads


@pytest.fixture
def pack_calls(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The language pack as an offline machine sees it: every load raises."""
    import tree_sitter_language_pack as pack

    calls: list[str] = []

    def _offline(name: str) -> object:
        calls.append(name)
        raise RuntimeError("Download error: Failed to fetch manifest")

    monkeypatch.setattr(pack, "get_language", _offline)
    monkeypatch.setattr(grammars, "_GRAMMAR_FAILURES", {})
    return calls


def test_an_installed_wheel_serves_its_grammars_without_the_pack(
    bundled: list[str], pack_calls: list[str]
) -> None:
    assert grammars._load_runtime_grammar("cobol", "get_language", ("cobol",), 1) is not None
    assert bundled == ["tree_sitter_cobol.dll"]
    assert pack_calls == []


def test_a_grammar_the_wheel_lacks_comes_from_the_pack(
    bundled: list[str], pack_calls: list[str]
) -> None:
    assert grammars._load_runtime_grammar("tcl", "get_language", ("tcl",), 1) is None
    assert bundled == []
    assert pack_calls == ["tcl"]


def test_the_grammar_dir_setting_wins_over_the_wheel(
    bundled: list[str], pack_calls: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(grammars.GRAMMAR_DIR_ENV, "/staged")
    import tree_sitter_language_pack as pack

    monkeypatch.setattr(pack, "configure", lambda config: None)

    grammars._load_runtime_grammar("cobol", "get_language", ("cobol",), 1)

    assert bundled == []
    assert pack_calls == ["cobol"]


def test_a_wheel_library_that_will_not_load_falls_back_to_the_pack(
    bundled: list[str], pack_calls: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def _broken(path: Path, name: str) -> object:
        raise OSError("not a valid Win32 application")

    monkeypatch.setattr(grammars, "_load_library", _broken)

    grammars._load_runtime_grammar("cobol", "get_language", ("cobol",), 1)

    assert pack_calls == ["cobol"]


def test_doctor_reports_a_grammar_the_wheel_ships_as_cached(
    bundled: list[str], tmp_path: Path
) -> None:
    assert grammars.runtime_grammar_cache("cobol") == (True, str(tmp_path))


@pytest.mark.parametrize("libraries", [False, True])
def test_the_package_reports_its_libraries_only_when_it_has_some(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, libraries: bool
) -> None:
    """A build from the sdist has no libraries and must leave the download in place."""
    package = tmp_path / "repowise_grammars"
    (package / "libs").mkdir(parents=True)
    source = _ROOT / "packages" / "grammars" / "src" / "repowise_grammars" / "__init__.py"
    (package / "__init__.py").write_bytes(source.read_bytes())
    if libraries:
        (package / "libs" / "tree_sitter_cobol.dll").write_bytes(b"")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "repowise_grammars", raising=False)

    found = grammars._bundled_grammar_dir.__wrapped__()

    assert found == (package / "libs" if libraries else None)
