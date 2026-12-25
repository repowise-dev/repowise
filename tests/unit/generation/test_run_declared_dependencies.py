"""Where a page run takes the declared dependencies from."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from repowise.core.generation.page_generator.orchestrate import _GenerationRun
from repowise.core.ingestion import external_systems


def _rows(given: list[dict] | None, repo: Path | None, warned: list[str]) -> list[dict]:
    run = SimpleNamespace(_given_systems=given, repo_path=repo, on_warning=warned.append)
    return _GenerationRun.external_systems.func(run)


def test_rows_are_read_only_when_the_caller_gave_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "requirements.txt").write_text("fastapi\n", encoding="utf-8")
    warned: list[str] = []
    assert [row["name"] for row in _rows(None, tmp_path, warned)] == ["fastapi"]
    assert _rows([], tmp_path, warned) == []
    assert _rows(None, None, warned) == []
    assert not warned

    def broken(_root: Path) -> list[dict]:
        raise OSError("unreadable")

    monkeypatch.setattr(external_systems, "external_system_rows", broken)
    assert _rows(None, tmp_path, warned) == []
    assert warned == ["Declared dependencies: unreadable"]
