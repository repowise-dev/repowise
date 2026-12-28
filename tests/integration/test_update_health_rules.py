"""An update scores under ``health-rules.json`` exactly as a fresh index does."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from click.testing import CliRunner

from repowise.cli.helpers import release_update_lock
from repowise.cli.main import cli

_BUSY = ("src/core.py", "src/legacy/old.py")
_NESTED = """\
def pick(a, b, c):
    for x in a:
        if x:
            for y in b:
                if y and x > y:
                    while c:
                        if c == x or c == y:
                            return x
                        c -= 1
    return None
"""


def _git(repo: Path, *args: str, days_ago: int = 0) -> None:
    when = (datetime.now(UTC) - timedelta(days=days_ago)).isoformat()
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@e.x", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        env={**os.environ, "GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when},
    )


def _fix(repo: Path, number: int, paths: tuple[str, ...]) -> None:
    for path in paths:
        with (repo / path).open("a", encoding="utf-8", newline="\n") as fh:
            fh.write(f"\n\ndef step_{number}(x):\n    return x + {number}\n")
    _git(repo, "add", "src")
    _git(repo, "commit", "-qm", f"fix: wrong total {number}")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "updated" / "shop"
    (root / "src" / "legacy").mkdir(parents=True)
    for path in _BUSY:
        (root / path).write_text(_NESTED, encoding="utf-8")
    for number in range(12):
        (root / "src" / f"idle{number}.py").write_text(f"N = {number}\n", encoding="utf-8")
    _git(root, "init", "-q")
    _git(root, "add", "src")
    _git(root, "commit", "-qm", "feat: start")
    for number in range(4):
        _fix(root, number, _BUSY)
    return root


def _run(monkeypatch: pytest.MonkeyPatch, command: str, repo: Path) -> None:
    monkeypatch.setenv("REPOWISE_DB_URL", f"sqlite+aiosqlite:///{repo / '.repowise' / 'wiki.db'}")
    result = CliRunner().invoke(cli, [command, str(repo), "--index-only"], catch_exceptions=False)
    release_update_lock(repo)
    assert result.exit_code == 0, result.output


def _write_rules(repo: Path, rules: dict) -> None:
    (repo / ".repowise").mkdir(exist_ok=True)
    (repo / ".repowise" / "health-rules.json").write_text(json.dumps(rules), encoding="utf-8")


def _fresh(monkeypatch: pytest.MonkeyPatch, repo: Path, rules: dict) -> Path:
    copy = repo.parent.parent / "fresh" / repo.name
    shutil.copytree(repo, copy, ignore=shutil.ignore_patterns(".repowise"))
    _write_rules(copy, rules)
    _run(monkeypatch, "init", copy)
    return copy


def _health(repo: Path) -> dict[str, list[tuple]]:
    with closing(sqlite3.connect(repo / ".repowise" / "wiki.db")) as db:
        return {
            "findings": sorted(
                db.execute(
                    "SELECT file_path, biomarker_type, severity, coalesce(function_name, ''), "
                    "round(health_impact, 3) FROM health_findings"
                )
            ),
            "metrics": sorted(
                db.execute(
                    "SELECT file_path, round(score, 2), round(structure_deduction, 3), "
                    "round(history_deduction, 3) FROM health_file_metrics"
                )
            ),
        }


def test_an_update_keeps_the_rules_the_index_was_built_with(repo, monkeypatch) -> None:
    """The history refresh runs over every file, so it has to read the rules too."""
    rules = {
        "profile": "small-team",
        "disabled_biomarkers": ["churn_risk"],
        "severity_overrides": {"prior_defect": "medium"},
        "rules": [
            {"path": "src/legacy/**", "disabled_biomarkers": ["prior_defect"]},
            {"path": "src/core.py", "severity_overrides": {"prior_defect": "low"}},
        ],
    }
    _write_rules(repo, rules)
    _run(monkeypatch, "init", repo)
    _fix(repo, 9, ("src/idle0.py",))
    _run(monkeypatch, "update", repo)

    stored = _health(repo)
    history = {
        (path, marker, severity)
        for path, marker, severity, *_ in stored["findings"]
        if marker in ("churn_risk", "prior_defect", "change_entropy")
    }
    assert history == {
        ("src/core.py", "prior_defect", "low"),
        ("src/idle0.py", "prior_defect", "medium"),
        ("src/core.py", "change_entropy", "low"),
        ("src/legacy/old.py", "change_entropy", "low"),
    }
    assert stored == _health(_fresh(monkeypatch, repo, rules))


def test_an_update_applies_an_edit_that_only_changes_severities(repo, monkeypatch) -> None:
    """The re-score after a rules edit read them only when one switched a marker off."""
    rules = {"profile": "small-team", "severity_overrides": {"complex_method": "low"}}
    _run(monkeypatch, "init", repo)
    _write_rules(repo, rules)
    _run(monkeypatch, "update", repo)

    stored = _health(repo)
    assert ("src/core.py", "complex_method", "low") in {row[:3] for row in stored["findings"]}
    assert stored == _health(_fresh(monkeypatch, repo, rules))


def _edit_old_code(repo: Path) -> None:
    """A function untouched for three years, then changed often this month."""
    path = repo / "src" / "vault.py"
    lines = ["def seal(x):", *(f"    x += {n}" for n in range(40)), "    return x", ""]
    for number, days_ago in enumerate((1100, *range(12, 1, -1))):
        lines[number + 1] = f"    x -= {number}"
        path.write_text("\n".join(lines), encoding="utf-8", newline="\n")
        _git(repo, "add", "src")
        _git(repo, "commit", "-qm", f"feat: seal {number}", days_ago=days_ago)


def _old_code(repo: Path) -> list[tuple]:
    return [row for row in _health(repo)["findings"] if row[1] == "code_age_volatility"]


def test_removing_a_severity_override_restores_the_marker(repo, monkeypatch) -> None:
    """The re-score has no blame, so it replays the row the override relabelled."""
    _edit_old_code(repo)
    _run(monkeypatch, "init", repo)
    measured = _old_code(repo)
    assert [row[2] for row in measured] == ["critical"]

    _write_rules(repo, {"severity_overrides": {"code_age_volatility": "low"}})
    _run(monkeypatch, "update", repo)
    assert [row[2] for row in _old_code(repo)] == ["low"]

    _write_rules(repo, {})
    _run(monkeypatch, "update", repo)
    assert _old_code(repo) == measured
    assert _health(repo) == _health(_fresh(monkeypatch, repo, {}))


def _open_plans(repo: Path) -> list[tuple]:
    with closing(sqlite3.connect(repo / ".repowise" / "wiki.db")) as db:
        return db.execute(
            "SELECT file_path, refactoring_type FROM refactoring_suggestions WHERE status = 'open'"
        ).fetchall()


def test_an_update_closes_the_plans_when_refactoring_is_switched_off(repo, monkeypatch) -> None:
    steps = "".join(
        f"    total_{n} = 0\n"
        "    for item in rows:\n"
        f"        if item.kind == {n} and item.price > {n}:\n"
        "            for tax in item.taxes:\n"
        f"                if tax.rate > {n}:\n"
        f"                    total_{n} += item.price * tax.rate\n"
        f"    out.append(total_{n})\n"
        for n in range(14)
    )
    (repo / "src" / "report.py").write_text(
        f"def report(rows, out):\n{steps}    return out\n", encoding="utf-8"
    )
    _git(repo, "add", "src")
    _git(repo, "commit", "-qm", "feat: report")
    _run(monkeypatch, "init", repo)
    assert _open_plans(repo)

    with (repo / ".repowise" / "config.yaml").open("a", encoding="utf-8") as fh:
        fh.write("\nrefactoring:\n  enabled: false\n")
    _run(monkeypatch, "update", repo)
    assert _open_plans(repo) == []
