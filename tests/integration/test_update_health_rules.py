"""An update scores under ``health-rules.json`` exactly as a fresh index does."""

from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
from contextlib import closing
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


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@e.x", *args],
        cwd=repo,
        check=True,
        capture_output=True,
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
