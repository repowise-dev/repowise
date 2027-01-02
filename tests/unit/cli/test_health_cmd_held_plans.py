"""A live ``health`` run lists and generates no plan of a held-back kind."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner

from repowise.cli.commands.health_cmd import health_command

#: What the Markdown report writes for an Extract Helper plan.
_MD_PLAN = "extract a helper near"


def _copy(name: str) -> str:
    body = "".join(
        f"    if row['field{i}'] > {i}:\n"
        f"        total += row['field{i}'] * {i + 3} - row['other{i}']\n"
        f"        seen.append('field{i}')\n"
        for i in range(14)
    )
    return f"def {name}(row, seen):\n    total = 0\n{body}    return total\n"


@pytest.fixture()
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.delenv("REPOWISE_DB_URL", raising=False)
    monkeypatch.delenv("REPOWISE_DATABASE_URL", raising=False)
    shop = tmp_path / "repo" / "shop"
    shop.mkdir(parents=True)
    for name in ("orders", "refunds"):
        (shop / f"{name}.py").write_text(_copy(name), encoding="utf-8")
    who = ["-c", "user.name=t", "-c", "user.email=t@e.x"]
    for args in (["init", "-q"], ["add", "-A"], [*who, "commit", "-q", "-m", "init"]):
        subprocess.run(["git", *args], cwd=shop.parent, check=True, capture_output=True)
    return shop.parent


def _run(repo: Path, *args: str, code: int = 0) -> str:
    argv = [str(repo), "--no-workspace", "--recompute", "--refactoring-targets", *args]
    result = CliRunner().invoke(health_command, argv)
    assert result.exit_code == code, result.output
    return result.output


def _kinds(repo: Path) -> set[str]:
    out = _run(repo, "--format", "json")
    payload = json.loads(out[out.index("{") :])
    plans = [*payload["refactoring_plans"], *(p for t in payload["targets"] for p in t["plans"])]
    return {p["refactoring_type"] for p in plans}


def test_a_live_run_lists_no_extract_helper_plan(repo: Path) -> None:
    assert "extract_helper" not in _kinds(repo)
    assert _MD_PLAN not in _run(repo, "--format", "md")


def test_the_run_still_finds_the_duplicate(repo: Path, dry_violation_shown: None) -> None:
    assert "extract_helper" in _kinds(repo)
    assert _MD_PLAN in _run(repo, "--format", "md")


def test_code_generation_does_not_pick_one(repo: Path) -> None:
    assert "No refactoring suggestions for this repo" in _run(
        repo, "--generate-code", "1", code=1
    )
