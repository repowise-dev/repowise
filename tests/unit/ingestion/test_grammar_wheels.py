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
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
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


def _locked_pack() -> dict:
    lock = tomllib.loads((_ROOT / "uv.lock").read_text(encoding="utf-8"))
    return next(p for p in lock["package"] if p["name"] == "tree-sitter-language-pack")


def test_the_wheels_come_from_the_pack_release_uv_lock_installs(build: ModuleType) -> None:
    """CI tests the queries against the locked pack, so the wheels carry those grammars."""
    assert _locked_pack()["version"] == build.PACK_VERSION, (
        "bump PACK_VERSION in scripts/build_grammar_wheels.py and release repowise-grammars"
    )


def test_a_linux_wheel_needs_no_older_glibc_than_the_pack_wheel_it_pins(
    build: ModuleType,
) -> None:
    """Older glibc must miss the platform wheel, or its pin would build the pack from source."""
    import re

    floors = {
        tuple(map(int, m.groups()))
        for wheel in _locked_pack().get("wheels", [])
        if (m := re.search(r"manylinux_(\d+)_(\d+)_", wheel["url"]))
    }
    assert floors and max(floors) <= build._GLIBC_FLOOR


@pytest.mark.parametrize(
    ("symbols", "tag"),
    [
        ([b"GLIBC_2.2.5", b"GLIBC_2.4"], "manylinux_2_34_x86_64"),
        ([b"GLIBC_2.4", b"GLIBC_2.35"], "manylinux_2_35_x86_64"),
        ([], "manylinux_2_34_x86_64"),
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
        libs = f"repowise_grammars/cache/tree-sitter-language-pack/v{build.PACK_VERSION}/libs"
        assert {f"{libs}/{name}" for name in libraries} <= names
        assert "repowise_grammars/__init__.py" in names
        wheel_meta = archive.read("repowise_grammars-0.1.0.dist-info/WHEEL").decode()
        assert "Tag: py3-none-win_amd64" in wheel_meta
        assert "Root-Is-Purelib: false" in wheel_meta
        metadata = archive.read("repowise_grammars-0.1.0.dist-info/METADATA").decode()
        # The pack finds the libraries only in its own version's cache folder.
        assert f"Requires-Dist: tree-sitter-language-pack=={build.PACK_VERSION}" in metadata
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


def test_the_any_wheel_holds_no_libraries_and_pins_no_pack(
    build: ModuleType, tmp_path: Path
) -> None:
    """Every other platform keeps whatever pack it resolves and downloads on first use."""
    wheel = build.write_wheel(tmp_path, "any", {})

    assert wheel.name == "repowise_grammars-0.1.0-py3-none-any.whl"
    with zipfile.ZipFile(wheel) as archive:
        assert not [n for n in archive.namelist() if "/cache/" in n]
        assert (
            "Requires-Dist"
            not in archive.read("repowise_grammars-0.1.0.dist-info/METADATA").decode()
        )
        assert (
            "Root-Is-Purelib: true"
            in archive.read("repowise_grammars-0.1.0.dist-info/WHEEL").decode()
        )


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


def _package(tmp_path: Path, pack_version: str | None) -> Path:
    """A repowise-grammars install, with COBOL in *pack_version*'s cache folder unless ``None``."""
    package = tmp_path / "repowise_grammars"
    package.mkdir()
    source = _ROOT / "packages" / "grammars" / "src" / "repowise_grammars" / "__init__.py"
    (package / "__init__.py").write_bytes(source.read_bytes())
    if pack_version is not None:
        libs = package / "cache" / "tree-sitter-language-pack" / f"v{pack_version}" / "libs"
        libs.mkdir(parents=True)
        (libs / "tree_sitter_cobol.dll").write_bytes(b"")
    return package


@pytest.fixture
def installed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Install a fake repowise-grammars; returns the factory and the pack configs it gets."""
    import tree_sitter_language_pack as pack

    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "repowise_grammars", raising=False)
    monkeypatch.delenv(grammars.GRAMMAR_DIR_ENV, raising=False)
    grammars._bundled_grammar_dir.cache_clear()
    configured: list[str] = []
    monkeypatch.setattr(pack, "configure", lambda config: configured.append(config.cache_dir))
    yield (lambda version: _package(tmp_path, version)), configured
    grammars._bundled_grammar_dir.cache_clear()


def test_the_pack_reads_grammars_from_an_installed_wheel(installed) -> None:
    import tree_sitter_language_pack as pack

    make, configured = installed
    package = make(pack.__version__)

    grammars._configure_grammar_dir(pack)

    assert configured == [str(package / "cache")]


def test_the_grammar_dir_setting_wins_over_the_wheel(
    installed, monkeypatch: pytest.MonkeyPatch
) -> None:
    import tree_sitter_language_pack as pack

    make, configured = installed
    make(pack.__version__)
    monkeypatch.setenv(grammars.GRAMMAR_DIR_ENV, "/staged")

    grammars._configure_grammar_dir(pack)

    assert configured == ["/staged"]


@pytest.mark.parametrize("version", [None, "0.0.1"], ids=["sdist", "other-pack-release"])
def test_a_wheel_without_this_packs_libraries_leaves_the_download_in_place(
    installed, version: str | None
) -> None:
    """A build from the sdist, or for another pack release, must not hide the download."""
    import tree_sitter_language_pack as pack

    make, configured = installed
    make(version)

    grammars._configure_grammar_dir(pack)

    assert configured == []
