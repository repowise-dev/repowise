"""An update drops what an earlier index stored for a link that leads outside the repository."""

from __future__ import annotations

import os
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from click.testing import CliRunner

from repowise.core.workspace.config import WORKSPACE_CEILING_ENV_VAR

from .test_update_store_parity import _INIT, _commit, _git, _invoke, _write

_READERS = (
    "repowise.core.ingestion.traverser",
    "repowise.core.analysis.decisions.adr",
    "repowise.core.analysis.decisions.extractor",
    "repowise.core.analysis.decisions.source_files",
    "repowise.core.generation.concept_tree.vocabulary",
    "repowise.core.generation.flow_entries",
)
_MARK = "sharedmarker"


def _rows(repo: Path, sql: str) -> list[tuple]:
    with closing(sqlite3.connect(repo / ".repowise" / "wiki.db")) as conn:
        return conn.execute(sql).fetchall()


def _live_pages(repo: Path) -> set[str]:
    return {
        row[0]
        for row in _rows(
            repo, "SELECT target_path FROM wiki_pages WHERE freshness_status != 'tombstone'"
        )
    }


def test_an_update_drops_the_rows_of_a_link_outside(tmp_path: Path, monkeypatch) -> None:
    outside = tmp_path / "outside"
    _write(
        outside,
        {
            "shared.py": f'def {_MARK}():\n    """{_MARK}"""\n    return 1\n',
            "0001-queue.md": f"# ADR 1: {_MARK}\n\n## Status\nAccepted\n\n## Decision\n{_MARK}\n",
        },
    )
    repo = tmp_path / "repo"
    _write(
        repo,
        {
            "pkg/a.py": "def helper():\n    return 2\n",
            "pkg/b.py": "from pkg.a import helper\n\n\ndef run():\n    return helper()\n",
        },
    )
    (repo / "docs" / "adr").mkdir(parents=True)
    try:
        os.symlink(outside / "shared.py", repo / "pkg" / "shared.py")
        os.symlink(outside / "0001-queue.md", repo / "docs" / "adr" / "0001-queue.md")
        os.symlink("a.py", repo / "pkg" / "inside.py")
    except (OSError, NotImplementedError) as exc:  # pragma: no cover - env dependent
        pytest.skip(f"cannot create a symlink here: {exc}")
    _git(repo, "init", "-q")
    _git(repo, "config", "core.symlinks", "true")
    _commit(repo, "seed")

    monkeypatch.setenv(WORKSPACE_CEILING_ENV_VAR, str(tmp_path))
    monkeypatch.setenv("REPOWISE_DB_URL", f"sqlite+aiosqlite:///{repo / '.repowise' / 'wiki.db'}")
    runner = CliRunner()
    # An index from before such links were left out.
    with monkeypatch.context() as earlier:
        for module in _READERS:
            earlier.setattr(f"{module}.link_leaves", lambda *_a: False)
        _invoke(runner, repo, *_INIT)
    assert "pkg/shared.py" in _live_pages(repo)
    assert _rows(repo, "SELECT 1 FROM decision_records"), "the fixture must hold a decision"

    _write(repo, {"pkg/b.py": "from pkg.a import helper\n\n\ndef run():\n    return helper() + 1\n"})
    _commit(repo, "feat: add one")
    _invoke(runner, repo, "update", "--index-only", "--no-workspace", "--no-agents")

    live = _live_pages(repo)
    assert "pkg/a.py" in live and "pkg/inside.py" in live
    assert not {path for path in live if path.startswith(("pkg/shared.py", "docs/adr/0001"))}
    for sql in (
        f"SELECT 1 FROM wiki_symbols WHERE name = '{_MARK}'",
        "SELECT 1 FROM graph_nodes WHERE node_id LIKE 'pkg/shared.py%'",
        "SELECT 1 FROM decision_records",
    ):
        assert _rows(repo, sql) == [], sql
    # The page of the folder that held it waits for its next render, like any other
    # page whose input changed. No page that reads as current names it.
    naming = f"SELECT id, freshness_status FROM wiki_pages WHERE content LIKE '%{_MARK}%'"
    status = dict(_rows(repo, naming))
    assert status["module_page:pkg"] == "stale"
    assert "fresh" not in status.values()
    searchable = {row[0] for row in _rows(repo, "SELECT page_id FROM page_fts")}
    assert not {page for page, state in status.items() if state == "tombstone"} & searchable

    # A later update finds nothing left to retire: the removal date stays.
    retired = "SELECT id, updated_at FROM wiki_pages WHERE freshness_status = 'tombstone'"
    before = _rows(repo, retired)
    assert before
    _write(repo, {"pkg/b.py": "from pkg.a import helper\n\n\ndef run():\n    return helper()\n"})
    _commit(repo, "fix: drop it again")
    _invoke(runner, repo, "update", "--index-only", "--no-workspace", "--no-agents")
    assert _rows(repo, retired) == before
