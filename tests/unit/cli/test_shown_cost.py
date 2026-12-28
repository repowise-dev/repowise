"""The cost a command shows: a dry run names its price, an update the calls it leaves behind."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner

from repowise.cli.main import cli
from repowise.core.changes import summary, summary_job


def _git(root: Path, *args: str) -> None:
    who = {f"GIT_{r}_{k}": v for r in ("AUTHOR", "COMMITTER") for k, v in
           (("NAME", "Ann"), ("EMAIL", "ann@example.com"))}
    subprocess.run(["git", *args], cwd=root, env={**os.environ, **who}, check=True, capture_output=True)


def _commit(root: Path, name: str, message: str) -> None:
    (root / name).write_text(f"def {name[0]}():\n    return 1\n", encoding="utf-8")
    _git(root, "add", name)
    _git(root, "commit", "-q", "-m", message)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "commit.gpgsign", "false")
    _commit(root, "a.py", "feat: a (#1)")
    return root


def _run(*args: str) -> str:
    result = CliRunner().invoke(cli, list(args))
    assert result.exit_code == 0, result.output
    return " ".join(result.output.split())


def test_a_dry_run_shows_the_price(repo: Path) -> None:
    out = _run("init", str(repo), "--no-workspace", "--provider", "mock", "--dry-run")
    assert "Would write" in out and "Estimated $" in out
    assert out.index("Estimated $") < out.index("Dry run: no pages generated.")
    assert not (repo / ".repowise" / "wiki.db").exists()


def test_an_update_names_the_model_calls_it_starts_in_the_background(repo: Path, monkeypatch) -> None:
    _run("init", str(repo), "--no-workspace", "--no-prose", "--yes", "--embedder", "mock",
         "--no-editor-setup")
    _commit(repo, "b.py", "feat: b (#2)")
    spawned: list[list[str]] = []
    monkeypatch.setattr("repowise.core.spawn.spawn_detached", lambda argv, *_a: spawned.append(argv))
    monkeypatch.setenv(summary_job.BACKGROUND_ENV, "1")
    monkeypatch.setattr(summary, "summaries_wanted", lambda _p: True)

    out = _run("update", str(repo), "--index-only")
    assert any("summary_job" in part for argv in spawned for part in argv)
    assert "Change summaries: up to 2 model calls in the background" in out
    assert "repowise config set changes.summaries false" in out

    monkeypatch.setattr(summary, "summaries_wanted", lambda _p: False)
    _commit(repo, "c.py", "feat: c (#3)")
    assert "Change summaries" not in _run("update", str(repo), "--index-only")


@pytest.mark.parametrize(
    ("provider", "model", "price"),
    [
        ("openai", "gpt-6-luna", "about $0.0"),
        ("claude_cli", "claude_cli/sonnet", "uses your Claude Code login"),
        ("ollama", "gpt-6-luna", None),
        ("openai", "a-model-without-a-price", None),
    ],
)
def test_the_line_prices_the_calls_when_it_can(tmp_path, provider, model, price) -> None:
    (tmp_path / ".repowise").mkdir()
    (tmp_path / ".repowise" / "config.yaml").write_text(
        f"provider: {provider}\nmodel: {model}\n", encoding="utf-8"
    )
    line = summary.background_spend_line(tmp_path, 50)
    assert "up to 50 model calls in the background" in line
    if price is None:
        assert "$" not in line and "login" not in line
    else:
        assert price in line
