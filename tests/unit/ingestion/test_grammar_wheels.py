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
from packaging.requirements import Requirement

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


def test_no_install_resolves_a_pack_newer_than_the_wheels(build: ModuleType) -> None:
    """The wheel is unused under any other pack release, and grammars download again."""
    project = tomllib.loads((_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    (pack,) = (
        requirement
        for requirement in map(Requirement, project["dependencies"])
        if requirement.name == "tree-sitter-language-pack"
    )
    upper = [spec.version for spec in pack.specifier if spec.operator == "<="]
    assert upper == [build.PACK_VERSION], (
        "the tree-sitter-language-pack bound in pyproject.toml must be PACK_VERSION"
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
        libs = f"repowise_grammars/cache/tree-sitter-language-pack/v{build.PACK_VERSION}/libs"
        assert {f"{libs}/{name}" for name in libraries} <= names
        assert "repowise_grammars/__init__.py" in names
        wheel_meta = archive.read("repowise_grammars-0.1.0.dist-info/WHEEL").decode()
        assert "Tag: py3-none-win_amd64" in wheel_meta
        assert "Root-Is-Purelib: false" in wheel_meta
        # Every artifact of one version carries the same dependencies: none.
        metadata = archive.read("repowise_grammars-0.1.0.dist-info/METADATA").decode()
        assert "Requires-Dist" not in metadata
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


def test_the_any_wheel_holds_no_libraries(build: ModuleType, tmp_path: Path) -> None:
    """Every other platform installs it with no build step and downloads on first use."""
    wheel = build.write_wheel(tmp_path, "any", {})

    assert wheel.name == "repowise_grammars-0.1.0-py3-none-any.whl"
    with zipfile.ZipFile(wheel) as archive:
        assert not [n for n in archive.namelist() if "/cache/" in n]
        assert (
            "Root-Is-Purelib: true"
            in archive.read("repowise_grammars-0.1.0.dist-info/WHEEL").decode()
        )


def test_a_bundle_missing_a_grammar_fails_the_build(
    build: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    import io
    import tarfile

    # A plain tar, so the check runs on every Python, with or without a zstd module.
    monkeypatch.setattr(build, "_decompress_zstd", lambda data: data)
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        info = tarfile.TarInfo("./libtree_sitter_cobol.so")
        info.size = 3
        tar.addfile(info, io.BytesIO(b"elf"))

    with pytest.raises(SystemExit, match="bundle has no"):
        build.extract_libraries("linux-x86_64", buffer.getvalue())


def _package(tmp_path: Path, pack_version: str | None, skip: str = "") -> Path:
    """A repowise-grammars install, every grammar but *skip* in *pack_version*'s cache folder.

    ``None`` installs no libraries, as a build from the sdist or the any wheel does.
    """
    package = tmp_path / "repowise_grammars"
    package.mkdir()
    source = _ROOT / "packages" / "grammars" / "src" / "repowise_grammars" / "__init__.py"
    (package / "__init__.py").write_bytes(source.read_bytes())
    if pack_version is not None:
        libs = package / "cache" / "tree-sitter-language-pack" / f"v{pack_version}" / "libs"
        libs.mkdir(parents=True)
        for _tag, _loader, name in grammars._runtime_grammars():
            if name != skip:
                (libs / f"tree_sitter_{name}.dll").write_bytes(b"")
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
    yield (lambda version, skip="": _package(tmp_path, version, skip)), configured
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


@pytest.mark.parametrize(
    ("version", "skip"),
    [(None, ""), ("0.0.1", ""), ("current", "tcl")],
    ids=["no-libraries", "other-pack-release", "missing-a-grammar"],
)
def test_a_wheel_without_every_grammar_for_this_pack_leaves_the_download_in_place(
    installed, version: str | None, skip: str
) -> None:
    """Else the pack would download the rest into site-packages."""
    import tree_sitter_language_pack as pack

    make, configured = installed
    make(pack.__version__ if version == "current" else version, skip)

    grammars._configure_grammar_dir(pack)

    assert configured == []


def test_offline_a_wheel_for_another_pack_release_names_both_and_the_fix(
    installed, monkeypatch: pytest.MonkeyPatch
) -> None:
    import tree_sitter_language_pack as pack

    from repowise.cli.commands.doctor_cmd._checks import core

    make, _configured = installed
    make("0.0.1")
    monkeypatch.setenv("REPOWISE_OFFLINE", "1")
    monkeypatch.setattr(pack, "downloaded_languages", lambda: [])
    monkeypatch.setattr(grammars, "_GRAMMAR_FAILURES", {})

    assert grammars._load_language("cobol") is None

    doctor = core._runtime_grammar_row("cobol", "1 files would index without symbols")
    assert not doctor.ok
    for text in (grammars._GRAMMAR_FAILURES["cobol"], doctor.detail):
        assert "built for tree-sitter-language-pack 0.0.1" in text
        assert f"but {pack.__version__} is installed" in text
        assert "tree-sitter-language-pack==0.0.1" in text


@pytest.mark.parametrize("version", [None, "current"], ids=["no-libraries", "same-release"])
def test_no_pack_mismatch_without_a_wheel_for_another_release(
    installed, version: str | None
) -> None:
    import tree_sitter_language_pack as pack

    make, _configured = installed
    make(pack.__version__ if version == "current" else version)

    assert grammars.grammar_pack_mismatch() == ""


def test_staged_grammars_make_the_wheel_release_irrelevant(
    installed, monkeypatch: pytest.MonkeyPatch
) -> None:
    make, _configured = installed
    make("0.0.1")
    monkeypatch.setenv(grammars.GRAMMAR_DIR_ENV, "/staged")

    assert grammars.grammar_pack_mismatch() == ""
