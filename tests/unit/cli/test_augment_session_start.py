"""Claude Code SessionStart context block: freshness states and gating.

The block's whole value is calibrated trust, so the contract under test is
which state gets emitted (update-in-flight / behind), that a current index or
a git failure says nothing (never a false "current" claim), and that the
call-first line comes only where no generated CLAUDE.md block carries it.
Outside an indexed repo the handler must stay silent.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from repowise.cli.commands.augment_cmd import session_start

_INDEXED = "1" * 40
_LIVE = "2" * 40


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    (tmp_path / ".repowise").mkdir()
    (tmp_path / ".repowise" / "state.json").write_text(
        json.dumps({"last_sync_commit": _INDEXED}), encoding="utf-8"
    )
    return tmp_path


def _handle(cwd: Path) -> str | None:
    return session_start._handle_claude_session_start(str(cwd))


def _write_agent_block(repo: Path) -> None:
    """The block ``repowise init`` writes, which already carries the call-first line."""
    (repo / ".claude").mkdir()
    (repo / ".claude" / "CLAUDE.md").write_text(
        f"{session_start._AGENT_BLOCK_MARKER} -->\n<!-- REPOWISE:END -->\n", encoding="utf-8"
    )


def test_current_index_is_silent(repo, monkeypatch) -> None:
    monkeypatch.setattr(session_start, "_git_head", lambda p: _INDEXED)
    _write_agent_block(repo)
    assert _handle(repo) is None


def test_subagent_start_emits_steer_even_with_claude_md_block(repo) -> None:
    _write_agent_block(repo)
    result = session_start._handle_claude_subagent_start(str(repo))
    assert (
        result
        == f"[repowise {session_start.emitting_build()}] {session_start.AGENT_STEER_DEFERRED}"
    )


@pytest.mark.parametrize(
    "handler",
    [session_start._handle_claude_session_start, session_start._handle_claude_subagent_start],
)
@pytest.mark.parametrize("state", [b"[]", b"\xff"])
def test_invalid_state_is_ignored_by_both_handlers(tmp_path: Path, handler, state: bytes) -> None:
    state_path = tmp_path / ".repowise" / "state.json"
    state_path.parent.mkdir()
    state_path.write_bytes(state)

    assert handler(str(tmp_path)) is None


def test_current_index_without_agent_block_gives_only_the_call_first_line(
    repo, monkeypatch
) -> None:
    monkeypatch.setattr(session_start, "_git_head", lambda p: _INDEXED)
    out = _handle(repo)
    assert out is not None
    assert out.endswith(session_start.AGENT_STEER_DEFERRED)
    assert "current" not in out
    assert _INDEXED[:8] not in out


def test_call_first_opt_out_keeps_the_rest_of_session_start(repo, monkeypatch) -> None:
    monkeypatch.setattr(session_start, "_git_head", lambda p: _LIVE)
    monkeypatch.setattr(session_start, "_changed_file_count", lambda *a: 2)
    monkeypatch.setattr(session_start, "_setup_line", lambda p: "Finish setup")
    monkeypatch.setattr(session_start, "_session_decision_block", lambda *a: "Standing decision")
    original = _handle(repo)
    assert original and "stale_warning" in original
    assert original.endswith("Finish setup\nStanding decision")

    monkeypatch.setenv("REPOWISE_NO_CALL_FIRST", "yes")
    assert _handle(repo) == original.replace(session_start.AGENT_STEER_DEFERRED + "\n", "")


@pytest.mark.parametrize("handler", [_handle, session_start._handle_claude_subagent_start])
def test_call_first_opt_out_is_silent_for_steer_only_startup(repo, monkeypatch, handler) -> None:
    monkeypatch.setattr(session_start, "_git_head", lambda p: _INDEXED)
    monkeypatch.setenv("REPOWISE_NO_CALL_FIRST", "1")
    assert handler(repo) is None
    monkeypatch.delenv("REPOWISE_NO_CALL_FIRST")
    assert handler(repo).endswith(session_start.AGENT_STEER_DEFERRED)


def test_locked_index_skips_the_decision_queries(repo, monkeypatch) -> None:
    """Each decision query would wait out its own busy timeout and fail."""
    monkeypatch.setattr(session_start, "_git_head", lambda p: _INDEXED)
    unlocked = _handle(repo)
    monkeypatch.setattr(session_start, "index_locked", lambda p: True)
    monkeypatch.setattr(
        session_start,
        "_decision_block",
        lambda *a: pytest.fail("decision queries ran against a locked index"),
    )
    assert _handle(repo) == unlocked


def test_behind_head_with_changed_count(repo, monkeypatch) -> None:
    monkeypatch.setattr(session_start, "_git_head", lambda p: _LIVE)
    monkeypatch.setattr(session_start, "_read_in_flight_marker", lambda p: None)
    monkeypatch.setattr(session_start, "_changed_file_count", lambda p, a, b: 12)
    out = _handle(repo)
    assert out is not None
    assert out.startswith("[repowise ")
    assert f"indexed {_INDEXED[:8]}, now {_LIVE[:8]}" in out
    assert "(12 files changed since)" in out
    assert "stale_warning" in out
    assert "repowise update" in out


def test_behind_head_without_changed_count(repo, monkeypatch) -> None:
    monkeypatch.setattr(session_start, "_git_head", lambda p: _LIVE)
    monkeypatch.setattr(session_start, "_read_in_flight_marker", lambda p: None)
    monkeypatch.setattr(session_start, "_changed_file_count", lambda p, a, b: None)
    out = _handle(repo)
    assert out is not None
    assert "files changed" not in out
    assert "repowise update" in out


def test_update_in_flight_gets_positive_notice(repo, monkeypatch) -> None:
    monkeypatch.setattr(session_start, "_git_head", lambda p: _LIVE)
    monkeypatch.setattr(
        session_start,
        "_read_in_flight_marker",
        lambda p: {"source": "lock", "target_commit": _LIVE, "elapsed_seconds": 34.2},
    )
    out = _handle(repo)
    assert out is not None
    assert "update in progress" in out
    assert "started 34s ago" in out
    # Positive notice, not a stale scare.
    assert "repowise update" not in out


def test_git_failure_never_claims_current(repo, monkeypatch) -> None:
    monkeypatch.setattr(session_start, "_git_head", lambda p: None)
    out = _handle(repo)
    assert out is not None
    assert "current" not in out
    assert out.endswith(session_start.AGENT_STEER_DEFERRED)
    _write_agent_block(repo)
    assert _handle(repo) is None


def test_silent_outside_indexed_repo(tmp_path) -> None:
    assert _handle(tmp_path) is None


def test_silent_without_state_json(tmp_path) -> None:
    (tmp_path / ".repowise").mkdir()
    assert _handle(tmp_path) is None


def test_silent_without_last_sync_commit(tmp_path) -> None:
    (tmp_path / ".repowise").mkdir()
    (tmp_path / ".repowise" / "state.json").write_text("{}", encoding="utf-8")
    assert _handle(tmp_path) is None


def test_changed_file_count_real_git(tmp_path) -> None:
    import subprocess

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(tmp_path), *args],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    git("init", "-q")
    git("config", "user.email", "t@t.t")
    git("config", "user.name", "t")
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-qm", "one")
    sha1 = git("rev-parse", "HEAD")
    (tmp_path / "b.py").write_text("y = 2\n", encoding="utf-8")
    (tmp_path / "c.py").write_text("z = 3\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-qm", "two")
    sha2 = git("rev-parse", "HEAD")

    assert session_start._git_head(tmp_path) == sha2
    assert session_start._changed_file_count(tmp_path, sha1, sha2) == 2
    # An unresolvable SHA degrades to None (count omitted), never raises.
    assert session_start._changed_file_count(tmp_path, "f" * 40, sha2) is None


def test_temp_root_repowise_is_ignored(tmp_path, monkeypatch) -> None:
    """A stray .repowise at the system temp ROOT is not a repo opt-in, so a
    cwd below it stays silent; a repo created UNDER the temp root works."""
    from repowise.cli.commands.augment_cmd import _shared

    fake_tmp = tmp_path / "faketmp"
    (fake_tmp / ".repowise").mkdir(parents=True)
    cwd = fake_tmp / "work"
    cwd.mkdir()
    monkeypatch.setattr(_shared.tempfile, "gettempdir", lambda: str(fake_tmp))
    # Ancestors of tmp_path on the host may legitimately match, so pin only
    # the guard: the walk must never return the temp root itself.
    found = _shared._find_repo_root(cwd)
    assert found != fake_tmp.resolve()

    repo = fake_tmp / "checkout"
    (repo / ".repowise").mkdir(parents=True)
    assert _shared._find_repo_root(repo) == repo.resolve()


@pytest.mark.parametrize(
    "bad", ["--output=/tmp/x", "-p", "--no-index", "HEAD~1", "abc", "g" * 40, ""]
)
def test_changed_file_count_rejects_non_commit_ids(tmp_path, monkeypatch, bad) -> None:
    import subprocess

    calls: list = []
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: calls.append(a))
    assert session_start._changed_file_count(tmp_path, bad, _LIVE) is None
    assert calls == []


def test_changed_file_count_valid_id_passes_end_of_options(tmp_path, monkeypatch) -> None:
    import subprocess

    seen: list = []

    def fake_run(argv, **kwargs):
        seen.append(argv)
        return subprocess.CompletedProcess(argv, 0, stdout="a.py\nb.py\n", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert session_start._changed_file_count(tmp_path, "AbC1234", _LIVE) == 2
    assert seen == [["git", "diff", "--name-only", "--end-of-options", "AbC1234", _LIVE]]
