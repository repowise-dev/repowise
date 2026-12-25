"""``core.fsutils.directory_bytes``: the size ``status``, doctor and the Stats page show."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from repowise.core.fsutils import directory_bytes


def _tree(root: Path) -> Path:
    repowise = root / ".repowise"
    (repowise / "lancedb" / "pages" / "_versions").mkdir(parents=True)
    (repowise / "wiki.db").write_bytes(b"x" * 100)
    (repowise / ".env").write_bytes(b"k" * 7)
    (repowise / "lancedb" / "pages" / "chunk.lance").write_bytes(b"y" * 50)
    (repowise / "lancedb" / "pages" / "_versions" / "1.manifest").write_bytes(b"z" * 3)
    (repowise / "empty").mkdir()
    return repowise


def _rglob_bytes(root: Path) -> int:
    """The walk this helper replaced, kept here as the reference answer."""
    return sum(p.stat().st_size for p in root.rglob("*") if p.is_file())


def test_sums_every_file_at_every_depth_including_dotfiles(tmp_path: Path) -> None:
    repowise = _tree(tmp_path)
    assert directory_bytes(repowise) == 160 == _rglob_bytes(repowise)


def test_accepts_a_string_path(tmp_path: Path) -> None:
    assert directory_bytes(str(_tree(tmp_path))) == 160


def test_missing_directory_and_plain_file_are_zero(tmp_path: Path) -> None:
    assert directory_bytes(tmp_path / "no-such-dir") == 0
    (tmp_path / "f").write_bytes(b"abc")
    assert directory_bytes(tmp_path / "f") == 0


def test_links_count_as_rglob_counts_them(tmp_path: Path) -> None:
    """A linked file counts its target; a linked directory is not descended."""
    repowise = _tree(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "big.bin").write_bytes(b"o" * 1000)
    try:
        os.symlink(outside / "big.bin", repowise / "linked.bin")
        os.symlink(outside, repowise / "linked-dir", target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks need a privilege this machine does not grant")
    assert directory_bytes(repowise) == 1160 == _rglob_bytes(repowise)


def test_a_dangling_link_is_skipped(tmp_path: Path) -> None:
    repowise = _tree(tmp_path)
    try:
        os.symlink(tmp_path / "gone.bin", repowise / "dangling.bin")
    except (OSError, NotImplementedError):
        pytest.skip("symlinks need a privilege this machine does not grant")
    assert directory_bytes(repowise) == 160
