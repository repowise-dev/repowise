"""Scoring every file of an unchanged index again leaves what the index found.

`health --recompute` and `update --full` replace every stored finding, so
anything they do not analyse or derive again is gone until the next index.
"""

from __future__ import annotations

import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path

import pytest
from click.testing import CliRunner

from repowise.cli.main import cli
from repowise.core.update_lock import release_own_update_lock


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@e.x", *args],
        cwd=repo,
        check=True,
        capture_output=True,
    )


def _run(*args: str) -> None:
    done = CliRunner().invoke(cli, list(args), catch_exceptions=False)
    assert done.exit_code == 0, done.output


def _sql(repo: Path, query: str) -> list[tuple]:
    with closing(sqlite3.connect(repo / ".repowise" / "wiki.db")) as conn:
        rows = conn.execute(query).fetchall()
        conn.commit()
        return rows


_LEDGER = """
class Ledger:
    def __init__(self, rows):
        self.rows = rows

    def balance(self, account, since, until, currency):
        total = {step}
        for row in self.rows:
            if row.account == account:
                if since <= row.day <= until:
                    if row.currency == currency:
                        total += row.amount
                    elif row.rate and not row.locked:
                        total += row.amount * row.rate
        return total
"""


def _orders(step: int) -> str:
    branches = "".join(
        f"    if a > {i}:\n        for x in range(b):\n            if x % {i + 2} == 0 and c:\n"
        f"                if d or e:\n                    total += x * {i + step}\n"
        for i in range(12)
    )
    return f"def settle(a, b, c, d, e):\n    total = 0\n{branches}    return total\n"


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An index with a hidden coupling, ungoverned hotspots and symbol pages."""
    monkeypatch.delenv("REPOWISE_DB_URL", raising=False)
    monkeypatch.delenv("REPOWISE_DATABASE_URL", raising=False)
    root = tmp_path / "repo"
    (root / "app").mkdir(parents=True)
    _git(tmp_path, "init", "-q", "-b", "main", str(root))
    (root / ".gitignore").write_text(".repowise/\n", encoding="utf-8")
    for i in range(8):  # what the two hot files are hot against
        (root / f"app/quiet{i}.py").write_text(
            f"from app.orders import settle\n\n\ndef quiet{i}(x):\n    return settle(x, x, x, x, x)\n",
            encoding="utf-8",
        )
    for step in range(8):
        (root / "app/orders.py").write_text(_orders(step), encoding="utf-8")
        (root / "app/ledger.py").write_text(_LEDGER.replace("{step}", str(step)), encoding="utf-8")
        _git(root, "add", "-A")
        _git(root, "commit", "-qm", f"change {step}")
    _run(
        "init", str(root), "--yes", "--no-prose", "--no-editor-setup", "--no-hook",
        "--no-workspace", "--embedder", "mock",
    )
    release_own_update_lock(root)
    return root


_KEPT = {
    "findings": "SELECT biomarker_type, file_path, function_name, health_impact, public_id,"
    " opportunity_id, queue_eligible, queue_reason, queue_tier"
    " FROM health_findings WHERE status = 'open'",
    "metrics": "SELECT file_path, score, nloc, max_ccn FROM health_file_metrics",
    "plans": "SELECT public_id, status, line_start, line_end, plan_json FROM refactoring_suggestions",
    "queue": "SELECT opportunity_id, status, queue_position, lead_biomarker"
    " FROM refactoring_opportunities",
}


def _kept(repo: Path) -> dict[str, list[tuple]]:
    return {name: sorted(_sql(repo, query), key=repr) for name, query in _KEPT.items()}


def test_a_recompute_stores_what_the_index_stored(repo: Path) -> None:
    before = _kept(repo)
    kinds = {row[0] for row in before["findings"]}
    assert {"hidden_coupling", "ungoverned_hotspot"} <= kinds
    assert before["plans"] and before["queue"]

    _run("health", str(repo), "--recompute", "--no-workspace")

    assert _kept(repo) == before


def test_a_recompute_reads_the_configured_history_window(repo: Path) -> None:
    _run("config", "set", "commit_limit", "3", "--path", str(repo))
    _run("update", str(repo), "--index-only")
    release_own_update_lock(repo)
    before = _kept(repo)

    _run("health", str(repo), "--recompute", "--no-workspace")

    assert _kept(repo) == before


def test_a_full_update_keeps_the_governance_findings_and_the_symbol_pages(repo: Path) -> None:
    ungoverned = _KEPT["findings"] + " AND biomarker_type = 'ungoverned_hotspot'"
    pages = "SELECT id, content FROM wiki_pages WHERE page_type = 'symbol_spotlight' ORDER BY id"
    before, plans, spotlights = _sql(repo, ungoverned), _kept(repo)["plans"], _sql(repo, pages)
    assert before
    assert any("Estimated complexity" in content for _id, content in spotlights)

    _run("update", str(repo), "--full", "--yes")

    assert sorted(_sql(repo, ungoverned)) == sorted(before)
    assert _kept(repo)["plans"] == plans
    assert _sql(repo, pages) == spotlights
