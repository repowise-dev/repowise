"""One file nobody can parse costs that file, never the run or the rows of the others."""

from __future__ import annotations

import shutil
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path

import pytest
from click.testing import CliRunner

from repowise.cli.main import cli
from repowise.core.update_lock import release_own_update_lock

_HEALTHY = {
    "package.json": '{"name": "shop", "dependencies": {"express": "^4"}}',
    "pyproject.toml": '[project]\nname = "shop"\ndependencies = ["flask"]\n',
    "serverless.yml": "functions:\n  get:\n    handler: src/app.items\n",
    "src/app.py": "from src.db import load\n\n\ndef items(event, context):\n    return load()\n",
    "src/db.py": "def load():\n    return []\n",
}
_DIGITS = "9" * 6000
_BAD = {
    "a/package.json": "[" * 120_000,
    "b/package.json": '{"exports": ' + '{"a": ' * 400 + "1" + "}" * 401,
    "c/package.json": f'{{"name": {_DIGITS}}}',
    "a/pyproject.toml": "a = " + "[" * 5000 + "]" * 5000,
    "b/pyproject.toml": f"a = {_DIGITS}",
    "a/serverless.yml": "a: " + "[" * 5000 + "]" * 5000,
    "b/serverless.yml": "a: 2024-13-45",
    "a/deep.py": "x = q" + ".f(1)" * 3000 + "\n",
}
_ROWS = {
    "nodes": "SELECT node_id, node_type, language, symbol_count FROM graph_nodes",
    "edges": "SELECT source_node_id, target_node_id, edge_type, confidence FROM graph_edges",
    "symbols": "SELECT symbol_id, kind, start_line, end_line FROM wiki_symbols",
    "health": "SELECT file_path, score FROM health_file_metrics",
    "externals": "SELECT name, declared_in FROM external_systems",
}


def _write(repo: Path, files: dict[str, str], message: str) -> None:
    for path, text in files.items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(text, encoding="utf-8")
    for args in (["init", "-q"], ["add", "-A", "--", *files], ["commit", "-qm", message]):
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@e.x", *args],
            cwd=repo,
            check=True,
            capture_output=True,
        )


def _run(command: str, repo: Path, *args: str) -> None:
    try:
        result = CliRunner().invoke(
            cli, [command, str(repo), "--index-only", "--no-workspace", *args], catch_exceptions=False
        )
    finally:
        release_own_update_lock(repo)
    assert result.exit_code == 0, result.output


def _healthy_rows(repo: Path) -> dict[str, list[tuple]]:
    with closing(sqlite3.connect(repo / ".repowise" / "wiki.db")) as db:
        found = {name: db.execute(query).fetchall() for name, query in _ROWS.items()}
    return {
        name: sorted(
            (row for row in rows if not any(bad in str(v) for v in row for bad in _BAD)), key=repr
        )
        for name, rows in found.items()
    }


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for name in ("REPOWISE_DB_URL", "REPOWISE_DATABASE_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("REPOWISE_SKIP_EDITOR_SETUP", "1")
    root = tmp_path / "repo"
    root.mkdir()
    _write(root, _HEALTHY, "healthy")
    return root


def test_bad_files_leave_the_rows_of_the_others_as_they_were(repo: Path) -> None:
    _run("init", repo, "--no-hook")
    alone = _healthy_rows(repo)
    assert ("serverless.yml", "src/app.py") in {edge[:2] for edge in alone["edges"]}

    _write(repo, _BAD, "bad files")
    _run("update", repo)
    assert _healthy_rows(repo) == alone

    shutil.rmtree(repo / ".repowise")
    _run("init", repo, "--no-hook")
    assert _healthy_rows(repo) == alone
