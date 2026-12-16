"""Write the ``repowise-grammars`` platform wheels from the language pack's release bundles.

For each platform this downloads the pack's ``parsers-<platform>.tar.zst`` for
``PACK_VERSION``, checks it against the release's ``parsers.json`` sha256, takes
the six grammar libraries out unchanged, and writes one ``py3-none-<platform>``
wheel. Nothing is compiled. The wheel tag is read from the libraries
themselves: the newest glibc symbol version on Linux, the minimum OS version on
macOS. Each platform wheel pins the pack release, since the pack reads the
libraries only from its own version's cache folder. A ``py3-none-any`` wheel
with no libraries and no pin covers every other platform, where the pack
downloads the grammars on first use.

    uv run --python 3.14 --no-project scripts/build_grammar_wheels.py --out-dir dist

Python 3.14 or newer (``compression.zstd``), or the ``zstandard`` package.
``--bundle-dir`` reads ``parsers.json`` and the bundles from a folder instead
of downloading them.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import io
import re
import struct
import sys
import tarfile
import tomllib
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PACKAGE_DIR = ROOT / "packages" / "grammars"

# The pack release the libraries come from. A unit test holds it to the
# version uv.lock installs, so the wheels carry the grammars CI tests the
# queries against.
PACK_VERSION = "1.29.0"
RELEASE_URL = (
    "https://github.com/xberg-io/tree-sitter-language-pack/releases/download/v{version}/{name}"
)

# Every grammar repowise loads from the pack: the specs whose grammar_package is
# tree_sitter_language_pack, plus EMBEDDED_RUNTIME_GRAMMARS. A unit test holds
# this list to the registry.
GRAMMARS = ("apex", "cobol", "perl", "soql", "sosl", "tcl")

# Pack platform -> (wheel arch, library file name pattern).
PLATFORMS: dict[str, tuple[str, str]] = {
    "linux-x86_64": ("x86_64", "libtree_sitter_{}.so"),
    "linux-aarch64": ("aarch64", "libtree_sitter_{}.so"),
    "macos-x86_64": ("x86_64", "libtree_sitter_{}.dylib"),
    "macos-arm64": ("arm64", "libtree_sitter_{}.dylib"),
    "windows-x86_64": ("amd64", "tree_sitter_{}.dll"),
    "windows-aarch64": ("arm64", "tree_sitter_{}.dll"),
}

# The glibc of the pack's own PACK_VERSION Linux wheels, which a platform wheel
# pins: an older system takes the any wheel and keeps its pack. A unit test
# holds it to the pack wheels in uv.lock.
_GLIBC_FLOOR = (2, 34)
_GLIBC = re.compile(rb"GLIBC_(\d+)\.(\d+)")
_LC_VERSION_MIN_MACOSX = 0x24
_LC_BUILD_VERSION = 0x32
_ZIP_DATE = (2026, 1, 1, 0, 0, 0)


def _decompress_zstd(data: bytes) -> bytes:
    try:
        from compression import zstd  # Python 3.14+
    except ImportError:
        try:
            import zstandard
        except ImportError:
            sys.exit("Needs Python 3.14+ or the zstandard package to read .tar.zst bundles.")
        return zstandard.ZstdDecompressor().decompressobj().decompress(data)
    return zstd.decompress(data)


def _fetch(name: str, bundle_dir: Path | None) -> bytes:
    if bundle_dir is not None:
        return (bundle_dir / name).read_bytes()
    url = RELEASE_URL.format(version=PACK_VERSION, name=name)
    with urllib.request.urlopen(url, timeout=300) as response:
        return response.read()


def extract_libraries(platform: str, bundle: bytes) -> dict[str, bytes]:
    """The six grammar libraries in a platform's ``.tar.zst`` bundle, by file name."""
    pattern = PLATFORMS[platform][1]
    wanted = {pattern.format(grammar) for grammar in GRAMMARS}
    found: dict[str, bytes] = {}
    with tarfile.open(fileobj=io.BytesIO(_decompress_zstd(bundle))) as tar:
        for member in tar.getmembers():
            name = Path(member.name).name
            extracted = tar.extractfile(member) if name in wanted else None
            if extracted is not None:
                found[name] = extracted.read()
    missing = sorted(wanted - found.keys())
    if missing:
        raise SystemExit(f"{platform}: bundle has no {', '.join(missing)}")
    return found


def _glibc_tag(arch: str, libraries: dict[str, bytes]) -> str:
    needed = max(
        (
            (int(major), int(minor))
            for data in libraries.values()
            for major, minor in _GLIBC.findall(data)
        ),
        default=_GLIBC_FLOOR,
    )
    major, minor = max(needed, _GLIBC_FLOOR)
    return f"manylinux_{major}_{minor}_{arch}"


def _macos_min_version(data: bytes) -> tuple[int, int]:
    """The minimum macOS version a thin 64-bit Mach-O library declares."""
    if data[:4] != b"\xcf\xfa\xed\xfe":
        raise SystemExit("not a 64-bit little-endian Mach-O library")
    (ncmds,) = struct.unpack_from("<I", data, 16)
    offset = 32
    for _ in range(ncmds):
        cmd, size = struct.unpack_from("<II", data, offset)
        if cmd in (_LC_BUILD_VERSION, _LC_VERSION_MIN_MACOSX):
            field = offset + (12 if cmd == _LC_BUILD_VERSION else 8)
            (version,) = struct.unpack_from("<I", data, field)
            return version >> 16, (version >> 8) & 0xFF
        offset += size
    raise SystemExit("Mach-O library declares no minimum macOS version")


def _macos_tag(arch: str, libraries: dict[str, bytes]) -> str:
    major, minor = max(_macos_min_version(data) for data in libraries.values())
    # From macOS 11 on, pip matches only the major version.
    return f"macosx_{major}_{0 if major >= 11 else minor}_{arch}"


def platform_tag(platform: str, libraries: dict[str, bytes]) -> str:
    """The wheel platform tag the libraries can load on."""
    arch = PLATFORMS[platform][0]
    if platform.startswith("linux-"):
        return _glibc_tag(arch, libraries)
    if platform.startswith("macos-"):
        return _macos_tag(arch, libraries)
    return f"win_{arch}"


def _record_line(path: str, data: bytes) -> str:
    digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
    return f"{path},sha256={digest},{len(data)}"


def _metadata(project: dict, pinned: bool) -> str:
    lines = [
        "Metadata-Version: 2.4",
        f"Name: {project['name']}",
        f"Version: {project['version']}",
        f"Summary: {project['description']}",
        f"License-Expression: {project['license']}",
        "License-File: LICENSE",
        f"Requires-Python: {project['requires-python']}",
    ]
    if pinned:
        lines.append(f"Requires-Dist: tree-sitter-language-pack=={PACK_VERSION}")
    lines += [f"Classifier: {c}" for c in project.get("classifiers", [])]
    lines += [f"Project-URL: {k}, {v}" for k, v in project.get("urls", {}).items()]
    readme = (PACKAGE_DIR / project["readme"]).read_text(encoding="utf-8")
    lines.append("Description-Content-Type: text/markdown")
    return "\n".join(lines) + "\n\n" + readme


def write_wheel(out_dir: Path, tag: str, libraries: dict[str, bytes]) -> Path:
    """One wheel: the package module, the libraries (none for ``any``) and the dist-info."""
    project = tomllib.loads((PACKAGE_DIR / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    dist = f"{project['name'].replace('-', '_')}-{project['version']}"
    files: dict[str, bytes] = {
        "repowise_grammars/__init__.py": (
            PACKAGE_DIR / "src" / "repowise_grammars" / "__init__.py"
        ).read_bytes()
    }
    # The pack's own cache layout, so repowise points the pack at ``cache/``.
    libs = f"repowise_grammars/cache/tree-sitter-language-pack/v{PACK_VERSION}/libs"
    for name in sorted(libraries):
        files[f"{libs}/{name}"] = libraries[name]
    files[f"{dist}.dist-info/METADATA"] = _metadata(project, pinned=bool(libraries)).encode()
    files[f"{dist}.dist-info/WHEEL"] = (
        "Wheel-Version: 1.0\n"
        "Generator: repowise build_grammar_wheels\n"
        f"Root-Is-Purelib: {'false' if libraries else 'true'}\n"
        f"Tag: py3-none-{tag}\n"
    ).encode()
    files[f"{dist}.dist-info/licenses/LICENSE"] = (PACKAGE_DIR / "LICENSE").read_bytes()
    record_path = f"{dist}.dist-info/RECORD"
    record = [_record_line(path, data) for path, data in files.items()]
    files[record_path] = ("\n".join([*record, f"{record_path},,"]) + "\n").encode()

    out_dir.mkdir(parents=True, exist_ok=True)
    wheel = out_dir / f"{dist}-py3-none-{tag}.whl"
    with zipfile.ZipFile(wheel, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, data in files.items():
            info = zipfile.ZipInfo(path, _ZIP_DATE)
            info.compress_type = zipfile.ZIP_DEFLATED
            # Libraries need the execute bit on Linux and macOS.
            info.external_attr = (0o755 if "/libs/" in path else 0o644) << 16
            archive.writestr(info, data)
    return wheel


def build(platform: str, out_dir: Path, bundle_dir: Path | None, manifest: dict) -> Path:
    entry = manifest["platforms"][platform]
    bundle = _fetch(Path(entry["url"]).name, bundle_dir)
    if hashlib.sha256(bundle).hexdigest() != entry["sha256"]:
        raise SystemExit(f"{platform}: bundle sha256 does not match parsers.json")
    libraries = extract_libraries(platform, bundle)
    return write_wheel(out_dir, platform_tag(platform, libraries), libraries)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out-dir", type=Path, default=ROOT / "dist")
    parser.add_argument(
        "--platform", action="append", choices=sorted(PLATFORMS), help="default: all"
    )
    parser.add_argument("--bundle-dir", type=Path, help="read the bundles from here")
    args = parser.parse_args(argv)

    import json

    manifest = json.loads(_fetch("parsers.json", args.bundle_dir))
    if manifest.get("version") != PACK_VERSION:
        raise SystemExit(f"parsers.json is for {manifest.get('version')}, not {PACK_VERSION}")
    for platform in args.platform or sorted(PLATFORMS):
        wheel = build(platform, args.out_dir, args.bundle_dir, manifest)
        print(f"{platform}: {wheel.name} ({wheel.stat().st_size // 1024:,} KB)")
    print(f"any: {write_wheel(args.out_dir, 'any', {}).name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
