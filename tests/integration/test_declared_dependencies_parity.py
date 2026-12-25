"""The pages say the same of the declared dependencies, whichever command writes them."""

from __future__ import annotations

import json
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from repowise.cli.helpers import release_update_lock
from repowise.cli.main import cli
from repowise.core.providers.llm.mock import MockProvider

_FOUND = "service framework(s) detected: fastapi"
_HOW = "onboarding:onboarding/how_it_works"
_FILES = {
    "requirements.txt": "fastapi\npsycopg2\n",
    "api/__init__.py": "",
    "core/__init__.py": "",
    "core/db.py": (
        "import psycopg2\n\n\ndef load(key):\n"
        "    return psycopg2.connect('shop').cursor().execute('SELECT id FROM items')\n"
    ),
    "api/app.py": (
        "from fastapi import FastAPI\n\nfrom core.db import load\n\napp = FastAPI()\n\n\n"
        "@app.get('/items')\ndef items():\n    return checked(load('all'))\n\n\n"
        "def checked(rows):\n    return clean(rows)\n\n\ndef clean(rows):\n    return rows\n"
    ),
}


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@e.x", *args],
        cwd=repo,
        check=True,
        capture_output=True,
    )


def _run(repo: Path, command: str, *args: str) -> None:
    result = CliRunner().invoke(cli, [command, str(repo), *args], catch_exceptions=False)
    release_update_lock(repo)
    assert result.exit_code == 0, result.output


def _db(repo: Path) -> Any:
    return closing(sqlite3.connect(repo / ".repowise" / "wiki.db"))


def _pages(repo: Path) -> tuple[str, dict[str, Any]]:
    """How It Works, and the system map stored with the overview."""
    with _db(repo) as db:
        how = db.execute("SELECT content FROM wiki_pages WHERE id = ?", (_HOW,)).fetchone()[0]
        meta = db.execute(
            "SELECT metadata_json FROM wiki_pages WHERE page_type = 'repo_overview'"
        ).fetchone()[0]
    return how, json.loads(meta)["system_map"]


def _mark_stale(repo: Path, *page_types: str) -> None:
    with _db(repo) as db:
        db.execute(
            "UPDATE wiki_pages SET freshness_status = 'stale', content = 'old', metadata_json = '{}'"
            f" WHERE page_type IN ({', '.join('?' * len(page_types))})",
            page_types,
        )
        db.commit()


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "shop"
    for name, text in _FILES.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    (root / ".repowise").mkdir()
    monkeypatch.setenv("REPOWISE_DB_URL", f"sqlite+aiosqlite:///{root / '.repowise' / 'wiki.db'}")
    _git(root, "init", "-q")
    _git(root, "add", "requirements.txt", "api", "core")
    _git(root, "commit", "-qm", "init")
    return root


def test_init_update_and_generate_know_the_declared_dependencies(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _run(
        repo, "init", "--no-workspace", "--no-prose", "--yes", "--no-editor-setup", "--embedder", "mock"
    )
    how, system_map = _pages(repo)
    assert _FOUND in how
    assert "psycopg2" in json.dumps(system_map)

    # An update leaves the overview to `generate`.
    _mark_stale(repo, "onboarding")
    with (repo / "api" / "app.py").open("a", encoding="utf-8") as fh:
        fh.write("\n# items\n")
    _git(repo, "commit", "-qam", "comment")
    _run(repo, "update", "--no-workspace")
    assert _pages(repo) == (how, system_map)

    prompts: list[str] = []
    real = MockProvider.generate

    async def seen(self: Any, *args: Any, **kwargs: Any) -> Any:
        prompts.append(str(args) + str(kwargs))
        return await real(self, *args, **kwargs)

    monkeypatch.setattr(MockProvider, "generate", seen)
    _mark_stale(repo, "onboarding", "repo_overview")
    _run(repo, "generate", "--stale", "--yes", "--provider", "mock")
    assert any(_FOUND in prompt for prompt in prompts)
    assert _pages(repo)[1] == system_map
