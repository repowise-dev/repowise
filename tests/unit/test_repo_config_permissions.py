"""File permission tests for save_repo_config (#5676)."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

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
