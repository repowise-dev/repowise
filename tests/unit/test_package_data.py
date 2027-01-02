"""Every data file a package reads at runtime is matched by its package-data glob.

MANIFEST.in also lists the templates, so a wheel built through an sdist ships
them either way. A wheel built straight from a source copy without MANIFEST.in
does not: with a flat ``templates/*.j2`` glob it left out ``templates/stub/``,
and every keyless module, flow and overview page then failed to render.
"""

from __future__ import annotations

import subprocess
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _package_dir(package: str, package_dirs: dict[str, str]) -> Path:
    prefix = max((p for p in package_dirs if package.startswith(p)), key=len)
    rest = package[len(prefix) :].lstrip(".").replace(".", "/")
    return ROOT / package_dirs[prefix] / rest


def test_package_data_globs_reach_every_file_in_their_folders() -> None:
    setuptools = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"][
        "setuptools"
    ]
    # The guard below checks the entries listed; dropping this one would pass it.
    assert "templates/**/*.j2" in setuptools["package-data"]["repowise.core.generation"]
    missed = []
    for package, patterns in setuptools["package-data"].items():
        base = _package_dir(package, setuptools["package-dir"])
        shipped = {path for pattern in patterns for path in base.glob(pattern)}
        for pattern in patterns:
            folder, suffix = pattern.split("/", 1)[0], Path(pattern).suffix
            assert (base / folder).is_dir(), f"{package}: {pattern} names no folder to check"
            present = {p for p in (base / folder).rglob(f"*{suffix}") if p.is_file()}
            missed += [p.relative_to(ROOT).as_posix() for p in sorted(present - shipped)]
    assert not missed, f"files a wheel built without MANIFEST.in would leave out: {missed}"


def test_every_data_file_in_a_package_is_listed() -> None:
    """A new data folder that no package-data entry names is missing from the wheel."""
    setuptools = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"][
        "setuptools"
    ]
    package_dirs = setuptools["package-dir"]
    shipped = {
        path
        for package, patterns in setuptools["package-data"].items()
        for pattern in patterns
        for path in _package_dir(package, package_dirs).glob(pattern)
    }
    # Tracked files only: a checkout also holds caches and editor files.
    tracked = subprocess.run(
        ["git", "ls-files", "-z", "--", *package_dirs.values()],
        cwd=ROOT,
        capture_output=True,
        check=True,
        text=True,
        encoding="utf-8",
    ).stdout.split("\0")
    present = {ROOT / name for name in tracked if name and Path(name).suffix not in {".py", ".md"}}
    assert present
    missed = sorted(p.relative_to(ROOT).as_posix() for p in present - shipped)
    assert not missed, f"data files no package-data entry names: {missed}"
