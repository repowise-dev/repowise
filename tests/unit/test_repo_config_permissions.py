"""File permission tests for save_repo_config (#5676)."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from repowise.core import fsutils
from repowise.core.repo_config import get_repowise_dir, save_repo_config


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes only")
def test_save_repo_config_uses_umask_for_new_file(tmp_path: Path) -> None:
    old_umask = os.umask(0o022)
    try:
        save_repo_config(tmp_path, {"provider": "anthropic"})
    finally:
        os.umask(old_umask)

    cfg = get_repowise_dir(tmp_path) / "config.yaml"
    assert stat.S_IMODE(cfg.stat().st_mode) == 0o644


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes only")
def test_save_repo_config_preserves_existing_mode(tmp_path: Path) -> None:
    cfg = get_repowise_dir(tmp_path) / "config.yaml"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text("provider: openai\n", encoding="utf-8")
    os.chmod(cfg, 0o640)

    save_repo_config(tmp_path, {"provider": "anthropic"})
    assert stat.S_IMODE(cfg.stat().st_mode) == 0o640


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes only")
def test_save_repo_config_closes_temp_file_when_chmod_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = get_repowise_dir(tmp_path) / "config.yaml"
    save_repo_config(tmp_path, {"provider": "openai"})
    original = cfg.read_bytes()
    opened_fds: list[int] = []
    make_temp_file = fsutils.make_temp_file

    def track_temp_file(directory: Path, *, prefix: str, suffix: str, mode: int) -> tuple[int, str]:
        fd, name = make_temp_file(directory, prefix=prefix, suffix=suffix, mode=mode)
        opened_fds.append(fd)
        return fd, name

    def fail_chmod(path: str, mode: int) -> None:
        raise PermissionError("cannot set config permissions")

    with monkeypatch.context() as patch:
        patch.setattr(fsutils, "make_temp_file", track_temp_file)
        patch.setattr(os, "chmod", fail_chmod)
        with pytest.raises(PermissionError, match="cannot set config permissions"):
            save_repo_config(tmp_path, {"provider": "anthropic"})

    [fd] = opened_fds
    with pytest.raises(OSError):
        os.fstat(fd)
    assert list(cfg.parent.iterdir()) == [cfg]
    assert cfg.read_bytes() == original
