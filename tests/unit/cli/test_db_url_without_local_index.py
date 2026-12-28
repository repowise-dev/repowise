"""``search`` and MCP tool-adapter commands honor ``REPOWISE_DB_URL`` without ``.repowise/`` (#8572)."""

from __future__ import annotations

import asyncio
from pathlib import Path

from click.testing import CliRunner

from repowise.cli.commands import _tool_adapters as _ta
from repowise.cli.commands.ask_cmd import ask_command
from repowise.cli.commands.search_cmd import search_command
from repowise.core.persistence import create_engine, init_db


def _init_empty_db(db_path: Path) -> str:
    db_url = f"sqlite+aiosqlite:///{db_path}"

    async def _setup() -> None:
        engine = create_engine(db_url)
        await init_db(engine)
        await engine.dispose()

    asyncio.run(_setup())
    return db_url


def test_tool_adapter_allows_configured_db_without_local_repowise_dir(
    monkeypatch, tmp_path: Path
) -> None:
    repo = tmp_path / "checkout"
    (repo / ".git").mkdir(parents=True)
    monkeypatch.setenv("REPOWISE_DB_URL", f"sqlite+aiosqlite:///{tmp_path / 'shared.db'}")

    calls: list[tuple[Path, str]] = []

    def _fake_run(repo_path, _factory, tool_name, **_kwargs):
        calls.append((Path(repo_path), tool_name))
        return {"answer": "ok"}

    monkeypatch.setattr(_ta, "run", _fake_run)

    result = CliRunner().invoke(ask_command, ["what is x", "--path", str(repo), "--no-workspace"])

    assert result.exit_code == 0, result.output
    assert calls == [(repo.resolve(), "get_answer")]
    assert not (repo / ".repowise").exists()


def test_search_with_empty_configured_db_reports_not_indexed_and_creates_no_dir(
    monkeypatch, tmp_path: Path
) -> None:
    repo = tmp_path / "checkout"
    (repo / ".git").mkdir(parents=True)
    db_url = _init_empty_db(tmp_path / "shared.db")
    monkeypatch.setenv("REPOWISE_DB_URL", db_url)

    result = CliRunner().invoke(search_command, ["a", str(repo), "--no-workspace"])

    assert result.exit_code != 0
    assert "no repowise index" in result.output.lower()
    assert not (repo / ".repowise").exists()


def test_ask_with_empty_configured_db_reports_not_indexed_and_creates_no_dir(
    monkeypatch, tmp_path: Path
) -> None:
    repo = tmp_path / "checkout"
    (repo / ".git").mkdir(parents=True)
    db_url = _init_empty_db(tmp_path / "shared.db")
    monkeypatch.setenv("REPOWISE_DB_URL", db_url)

    result = CliRunner().invoke(ask_command, ["what is x", "--path", str(repo), "--no-workspace"])

    assert result.exit_code != 0
    assert "no repowise index" in result.output.lower()
    assert not (repo / ".repowise").exists()


def test_search_without_db_url_or_repowise_dir_keeps_existing_message(
    monkeypatch, tmp_path: Path
) -> None:
    repo = tmp_path / "checkout"
    (repo / ".git").mkdir(parents=True)
    monkeypatch.delenv("REPOWISE_DB_URL", raising=False)
    monkeypatch.delenv("REPOWISE_DATABASE_URL", raising=False)

    result = CliRunner().invoke(search_command, ["a", str(repo), "--no-workspace"])

    assert result.exit_code == 0
    assert "No indexed repos to search. Run 'repowise init' first." in result.output
    assert not (repo / ".repowise").exists()
