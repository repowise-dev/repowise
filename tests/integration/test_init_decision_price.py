"""Init reads decisions with a model once it may spend, and again only for new input."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from repowise.cli.main import cli

LANES = {"pr", "git_archaeology", "comment"}


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    _commit(root, "# WHY: ints are exact\nX = 1\n")
    return root


def _commit(root: Path, code: str) -> None:
    def git(*args: str) -> None:
        cmd = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args]
        subprocess.run(cmd, cwd=root, check=True, capture_output=True)

    git("init", "-q")
    (root / "a.py").write_text(code, encoding="utf-8")
    git("add", "a.py")
    git("commit", "-qm", "change a")


@pytest.fixture
def init(repo: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """Run ``init`` with the mock model; returns whether each extraction had a model."""
    from repowise.cli.commands.init_cmd import _generate
    from repowise.core.pipeline import orchestrator

    real = orchestrator._run_decision_extraction
    seen: list[bool] = []

    async def _recorded(*args: Any, **kwargs: Any) -> Any:
        seen.append(kwargs["llm_client"] is not None)
        return await real(*args, **kwargs)

    monkeypatch.setattr(orchestrator, "_run_decision_extraction", _recorded)
    monkeypatch.setenv("REPOWISE_NO_SAVE_KEY", "1")

    def _init(*args: str, declined: bool = False) -> list[bool]:
        monkeypatch.setattr(_generate, "cost_gate_declined", lambda *_a, **_k: declined)
        seen.clear()
        flags = ["--provider", "mock", "--embedder", "mock", "--no-editor-setup", "--no-hook"]
        result = CliRunner().invoke(cli, ["init", str(repo), *flags, *args])
        # A price nobody could accept ends with a gap (exit 2).
        assert result.exit_code == (2 if declined else 0), result.output
        return list(seen)

    return _init


def _state(repo: Path) -> dict[str, Any]:
    return json.loads((repo / ".repowise" / "state.json").read_text(encoding="utf-8"))


def test_a_second_init_reads_only_new_input(repo: Path, init: Any) -> None:
    assert init("--dry-run") == []
    assert init() == [True]
    assert init() == []
    assert init("--force") == [True]
    _commit(repo, "# WHY: floats are fast\nX = 1.0\n")
    assert init() == [True]


def test_a_deleted_store_is_read_again(repo: Path, init: Any) -> None:
    assert init() == [True]
    for path in (repo / ".repowise").glob("wiki.db*"):
        path.unlink()
    assert init() == [True]


def test_a_deleted_store_is_read_again_after_an_interrupt(
    repo: Path, init: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from repowise.cli.commands.init_cmd import command

    assert init() == [True]
    for path in (repo / ".repowise").glob("wiki.db*"):
        path.unlink()

    def _interrupt(_run: Any) -> None:
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        # The pages are saved by now, the decisions are not.
        patch.setattr(command, "extract_decisions", _interrupt)
        with pytest.raises(AssertionError):
            init()
    assert init("--resume") == [True]


def test_a_resumed_run_reads_input_that_arrived_since(repo: Path, init: Any) -> None:
    assert init() == [True]
    assert init("--resume") == []
    _commit(repo, "# WHY: floats are fast\nX = 1.0\n")
    assert init("--resume") == [True]


@pytest.mark.parametrize("flags", [(), ("--resume",)])
def test_a_declined_price_leaves_the_decisions_for_a_later_yes(
    repo: Path, init: Any, flags: tuple[str, ...]
) -> None:
    assert init(declined=True) == [False]
    assert set(_state(repo)["decision_lanes_pending"]) == LANES
    assert init(*flags) == [True]
    assert "decision_lanes_pending" not in _state(repo)
    assert init() == []
