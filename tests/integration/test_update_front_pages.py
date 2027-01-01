"""The overview and Getting Started say so when an update leaves them behind."""

from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from repowise.cli.commands.update_cmd import stale_targets
from repowise.cli.helpers import release_update_lock
from repowise.cli.main import cli
from repowise.core.providers.llm.mock import MockProvider

_BEFORE = {
    "README.md": "# Shop\n\nShop is a small service that lists the items of a store.\n",
    "requirements.txt": "fastapi==0.110.0\n",
    "Makefile": "test:\n\tpytest tests\n",
    "api/__init__.py": "",
    "core/__init__.py": "",
    "core/db.py": "def load(key):\n    return key\n",
    "api/app.py": "from core.db import load\n\n\ndef items():\n    return load('all')\n",
}
_AFTER = {
    "requirements.txt": "fastapi==0.111.0\n",
    "Makefile": "build:\n\tpython -m build\n\ntest:\n\tpytest tests\n",
    "api/orders.py": "from core.db import load\n\n\ndef orders():\n    return load('orders')\n",
}


def _git(repo: Path, *args: str) -> None:
    who = ["-c", "user.name=t", "-c", "user.email=t@e.x", "-c", "core.autocrlf=false"]
    subprocess.run(["git", *who, *args], cwd=repo, check=True, capture_output=True)


def _commit(repo: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text, encoding="utf-8", newline="\n")
    _git(repo, "add", *files)
    _git(repo, "commit", "-qm", "change")


def _run(repo: Path, monkeypatch: pytest.MonkeyPatch, command: str, *args: str) -> None:
    (repo / ".repowise").mkdir(exist_ok=True)
    monkeypatch.setenv("REPOWISE_DB_URL", f"sqlite+aiosqlite:///{repo / '.repowise' / 'wiki.db'}")
    result = CliRunner().invoke(cli, [command, str(repo), *args], catch_exceptions=False)
    release_update_lock(repo)
    assert result.exit_code == 0, result.output


def _init(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    flags = "--no-workspace --no-prose --yes --no-editor-setup --embedder mock"
    _run(repo, monkeypatch, "init", *flags.split())


def _front_pages(repo: Path) -> dict[str, tuple[str, Any, str]]:
    with closing(sqlite3.connect(repo / ".repowise" / "wiki.db")) as db:
        rows = db.execute(
            "SELECT id, content, metadata_json, freshness_status FROM wiki_pages"
            " WHERE page_type = 'repo_overview' OR id LIKE '%getting_started'"
        ).fetchall()
    return {
        pid: (text, json.loads(meta).get("wiki_links"), fresh) for pid, text, meta, fresh in rows
    }


def _freshness(repo: Path) -> set[str]:
    return {fresh for _, _, fresh in _front_pages(repo).values()}


def test_front_pages_stay_stale_until_they_are_rendered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    updated, indexed = tmp_path / "a" / "shop", tmp_path / "b" / "shop"
    updated.mkdir(parents=True)
    _git(updated, "init", "-q")
    _commit(updated, _BEFORE)
    _init(updated, monkeypatch)
    assert len(_front_pages(updated)) == 2

    _commit(updated, {"core/db.py": "def load(key):\n    return key or None\n"})
    _run(updated, monkeypatch, "update", "--no-workspace")
    assert _freshness(updated) == {"fresh"}

    _commit(updated, _AFTER)
    _run(updated, monkeypatch, "update", "--no-workspace", "--dry-run")
    assert _freshness(updated) == {"fresh"}
    _run(updated, monkeypatch, "update", "--no-workspace")
    assert _freshness(updated) == {"stale"}

    # A later update that renders neither page does not call them fresh.
    _commit(updated, {"core/db.py": "def load(key):\n    return key\n"})
    _run(updated, monkeypatch, "update", "--no-workspace")
    assert _freshness(updated) == {"stale"}

    shutil.copytree(updated, indexed, ignore=shutil.ignore_patterns(".repowise"))
    _run(updated, monkeypatch, "update", "--no-workspace", "--full")
    _init(indexed, monkeypatch)
    assert _freshness(updated) == {"fresh"}
    assert _front_pages(updated) == _front_pages(indexed)


def _file_pages(repo: Path) -> dict[str, tuple[str, str]]:
    with closing(sqlite3.connect(repo / ".repowise" / "wiki.db")) as db:
        rows = db.execute(
            "SELECT id, content, freshness_status FROM wiki_pages"
            " WHERE page_type = 'file_page' AND freshness_status != 'tombstone'"
        ).fetchall()
    return {page_id: (text, fresh) for page_id, text, fresh in rows}


def _all_pages(repo: Path) -> dict[str, tuple[str, str]]:
    with closing(sqlite3.connect(repo / ".repowise" / "wiki.db")) as db:
        rows = db.execute(
            "SELECT id, content, freshness_status FROM wiki_pages"
            " WHERE freshness_status != 'tombstone'"
        ).fetchall()
    return {page_id: (text, fresh) for page_id, text, fresh in rows}


def test_a_full_update_writes_the_pages_of_a_fresh_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    updated, indexed = tmp_path / "a" / "shop", tmp_path / "b" / "shop"
    updated.mkdir(parents=True)
    _git(updated, "init", "-q")
    _commit(updated, _BEFORE)
    for n in range(6):  # no import links the two files that change together
        _commit(
            updated,
            {
                "api/prices.py": f"def prices():\n    return {n}\n",
                "core/tax.py": f"def tax():\n    return {n}\n",
            },
        )
    shutil.copytree(updated, indexed)
    _init(updated, monkeypatch)
    _run(updated, monkeypatch, "update", "--no-workspace", "--full")
    _init(indexed, monkeypatch)

    assert "## Changes together with" in _file_pages(indexed)["file_page:core/tax.py"][0]
    assert _all_pages(updated) == _all_pages(indexed)


def test_a_rename_leaves_no_fresh_page_naming_the_old_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    updated, indexed = tmp_path / "a" / "shop", tmp_path / "b" / "shop"
    updated.mkdir(parents=True)
    _git(updated, "init", "-q")
    _commit(updated, _BEFORE)
    _init(updated, monkeypatch)
    assert "api/app.py" in _file_pages(updated)["file_page:core/db.py"][0]

    _git(updated, "mv", "api/app.py", "api/items.py")
    _git(updated, "commit", "-qm", "rename")
    _run(updated, monkeypatch, "update", "--no-workspace")

    shutil.copytree(updated, indexed, ignore=shutil.ignore_patterns(".repowise"))
    _init(indexed, monkeypatch)
    assert _file_pages(updated) == _file_pages(indexed)
    with closing(sqlite3.connect(updated / ".repowise" / "wiki.db")) as db:
        naming = db.execute(
            "SELECT id FROM wiki_pages"
            " WHERE freshness_status = 'fresh' AND content LIKE '%api/app.py%'"
        ).fetchall()
    assert naming == []


def test_pages_naming_a_gone_file_add_no_model_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same rename on a wiki a model wrote, with and without the rule."""
    repo, saved = tmp_path / "shop", tmp_path / "saved"
    repo.mkdir()
    _git(repo, "init", "-q")
    _commit(repo, _BEFORE)
    flags = "--no-workspace --provider mock --yes --no-editor-setup --embedder mock"
    _run(repo, monkeypatch, "init", *flags.split())
    _git(repo, "mv", "api/app.py", "api/items.py")
    _git(repo, "commit", "-qm", "rename")
    shutil.copytree(repo, saved)

    prompts: list[str] = []
    generate = MockProvider.generate

    async def recorded(self: MockProvider, system_prompt: str, *args: Any, **kwargs: Any) -> Any:
        prompts.append(system_prompt)
        return await generate(self, system_prompt, *args, **kwargs)

    monkeypatch.setattr(MockProvider, "generate", recorded)

    def update() -> list[str]:
        prompts.clear()
        _run(repo, monkeypatch, "update", "--no-workspace", "--provider", "mock")
        return sorted(prompts)

    with_rule = update()
    text, fresh = _file_pages(repo)["file_page:core/db.py"]
    assert fresh == "fresh" and "api/items.py" in text and "api/app.py" not in text

    # At the same path: a copy elsewhere is another repository, with no page yet.
    repo.rename(tmp_path / "with_rule")
    saved.rename(repo)
    monkeypatch.setattr(stale_targets, "stale_pages_naming_gone_files", lambda *_: None)
    assert with_rule == update()
    assert "api/app.py" in _file_pages(repo)["file_page:core/db.py"][0]
