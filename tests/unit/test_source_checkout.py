"""``checkout_root``: repowise's own checkout, read from where its code is."""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core import source_checkout
from repowise.core.source_checkout import checkout_root

ROOT = Path(__file__).resolve().parents[2]


def test_a_checkout_is_its_root_from_any_working_folder(monkeypatch, tmp_path) -> None:
    module = ROOT / "packages" / "core" / "src" / "repowise" / "core" / "source_checkout.py"
    assert module.is_file()
    monkeypatch.chdir(tmp_path)
    assert checkout_root(module) == ROOT
    assert checkout_root() == checkout_root(source_checkout.__file__)


@pytest.mark.parametrize(
    "folder", [".venv/Lib/site-packages", ".venv/lib/python3.12/site-packages", "vendor", "packages/core"]
)
def test_an_installed_copy_inside_a_project_has_no_checkout(tmp_path, folder) -> None:
    (tmp_path / ".git").mkdir()
    (tmp_path / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
    assert checkout_root(tmp_path / folder / "repowise" / "core" / "source_checkout.py") is None
