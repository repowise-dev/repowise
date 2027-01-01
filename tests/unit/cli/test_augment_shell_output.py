"""Shortening a shell command's output after it ran.

Driven through ``_run_augment``, the hook's own entry, so each test pins what
Claude Code would receive: the wire payload, or nothing.
"""

from __future__ import annotations

import io
import json
import sqlite3
import time
from pathlib import Path

import pytest

from repowise.cli.commands.augment_cmd import _run_augment, command
from repowise.core.distill.engine import HOST_OUTPUT_CAP_CHARS
from repowise.core.distill.markers import parse_marker_refs
from repowise.core.distill.store import OmissionStore, default_store_path

_LOG = "\n".join(
    f"commit {i:040x}\nAuthor: A <a@example.com>\nDate:   Mon Dec 1 10:00:00 2026\n\n"
    f"    change number {i}\n\n    A body line that explains change {i} at some length.\n"
    for i in range(60)
)
_ON = "distill:\n  commands:\n    enabled: true\n"


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("BASH_MAX_OUTPUT_LENGTH", raising=False)
    # Each test is its own tool event; the racing-twin guard has its own test.
    monkeypatch.setattr(command, "_claim_emission", lambda *_: True)
    root = tmp_path / "repo"
    (root / ".repowise").mkdir(parents=True)
    (root / ".repowise" / "config.yaml").write_text(_ON, encoding="utf-8")
    return root


def _response(stdout: str = _LOG, **extra: object) -> dict:
    return {"stdout": stdout, "stderr": "", "interrupted": False, "isImage": False, **extra}


def _fire(
    monkeypatch: pytest.MonkeyPatch,
    cwd: Path,
    cmd: str = "git log -60",
    response: object = None,
    *,
    tool: str = "Bash",
    mode: str = "auto",
    client: str | None = None,
    **payload: object,
) -> dict | None:
    """The hook's ``updatedToolOutput`` for one shell call, or None."""
    event = {
        "hook_event_name": "PostToolUse",
        "tool_name": tool,
        "tool_input": {"command": cmd},
        "tool_response": _response() if response is None else response,
        "cwd": str(cwd),
        "session_id": "s1",
        "permission_mode": mode,
        **payload,
    }
    out = io.StringIO()
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(event)))
    monkeypatch.setattr(command, "_response_stream", out)
    _run_augment(client=client)
    if not out.getvalue():
        return None
    return json.loads(out.getvalue())["hookSpecificOutput"].get("updatedToolOutput")


def _ledger(repo: Path) -> list[dict]:
    db = default_store_path(repo)
    if not db.exists():
        return []
    con = sqlite3.connect(db)
    con.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in con.execute("SELECT * FROM savings_events")]
    finally:
        con.close()


@pytest.mark.parametrize("mode", ["auto", "default", "acceptEdits", "plan", "bypassPermissions"])
def test_a_long_output_is_shortened_in_every_permission_mode(repo, monkeypatch, mode) -> None:
    served = _fire(monkeypatch, repo, mode=mode)
    assert served is not None
    assert len(served["stdout"]) < len(_LOG) / 2
    assert "change number 59" in served["stdout"]


def test_commands_the_rewrite_leaves_alone_in_auto_mode_are_covered(repo, monkeypatch) -> None:
    passed = "\n".join(f"tests/test_a.py::test_{i} PASSED" for i in range(300))
    assert _fire(monkeypatch, repo, "pytest -v", _response(f"{passed}\n== 300 passed in 2s =="))
    assert _fire(monkeypatch, repo, "cd /somewhere/else && git log -60")


def test_only_stdout_moves(repo, monkeypatch) -> None:
    response = _response(
        stderr="warning: slow\n", returnCodeInterpretation="ok", gitOperation={"kind": "log"}
    )
    served = _fire(monkeypatch, repo, response=response)
    assert {k: v for k, v in served.items() if k != "stdout"} == {
        k: v for k, v in response.items() if k != "stdout"
    }


def test_the_store_holds_exactly_what_the_agent_would_have_seen(repo, monkeypatch) -> None:
    text = _LOG.replace("change number 3", "\x1b[31mcafé 中文 \ufffd\x1b[0m")
    served = _fire(monkeypatch, repo, response=_response(text))
    (ref,) = parse_marker_refs(served["stdout"])
    with OmissionStore(default_store_path(repo)) as store:
        assert store.get(ref) == text


def test_the_saving_counts_what_was_shown_and_names_its_marker(repo, monkeypatch) -> None:
    served = _fire(monkeypatch, repo)
    (event,) = _ledger(repo)
    assert event["surface"] == "hook"
    assert event["agent"] == "claude_code"
    assert event["baseline_input_tokens"] == len(_LOG) // 4
    assert event["delivered_input_tokens"] == len(served["stdout"]) // 4
    # The transcript backfill skips refs the ledger already names.
    refs = parse_marker_refs(served["stdout"])
    with OmissionStore(default_store_path(repo)) as store:
        assert set(store.savings().recorded_omission_refs(refs)) == set(refs)


def test_a_twin_that_already_emitted_leaves_one_ledger_row(repo, monkeypatch) -> None:
    monkeypatch.setattr(command, "_claim_emission", lambda *_: False)
    assert _fire(monkeypatch, repo) is None
    assert _ledger(repo) == []


@pytest.mark.parametrize(
    "response",
    [
        _response("short"),
        _response(isImage=True),
        _response(interrupted=True),
        _response(backgroundTaskId="b1"),
        _response(hiddenRunFailure=True),
        _response(persistedOutputPath="/tmp/out.txt", persistedOutputSize=90_000),
        _response((_LOG * 10)[:HOST_OUTPUT_CAP_CHARS]),
        _response(_LOG + "\n[repowise#a1b2c3d4e5f6: 9 lines omitted (~61 tokens)]"),
        _LOG,
        {"stdout": None},
    ],
    ids=[
        "short",
        "image",
        "interrupted",
        "background",
        "hidden-failure",
        "saved-to-file",
        "fills-the-window",
        "already-distilled",
        "error-text",
        "no-stdout",
    ],
)
def test_a_response_that_is_not_one_plain_finished_output_stays(
    repo, monkeypatch, response
) -> None:
    assert _fire(monkeypatch, repo, response=response) is None
    assert _ledger(repo) == []


def test_a_smaller_host_window_is_respected(repo, monkeypatch) -> None:
    monkeypatch.setenv("BASH_MAX_OUTPUT_LENGTH", "8000")
    assert _fire(monkeypatch, repo, response=_response(_LOG[:8000])) is None
    assert _fire(monkeypatch, repo, response=_response(_LOG[:7900])) is not None


@pytest.mark.parametrize(
    "cmd",
    [
        "repowise distill git log -60",
        "repowise expand a1b2c3d4e5f6",
        "cd src && /opt/venv/bin/repowise expand a1b2c3d4e5f6 | tail -400",
        "uv run repowise expand a1b2c3d4e5f6",
        '"C:/venv/Scripts/repowise.exe" expand a1b2c3d4e5f6',
        "git log -60 && git status",
        "git log -60; cat VERSION",
        "python report.py",
        "cat src/app.py",
        "git log -60 > log.txt",
    ],
)
def test_commands_left_alone(repo, monkeypatch, cmd) -> None:
    assert _fire(monkeypatch, repo, cmd) is None


def test_a_folder_named_repowise_is_not_repowise(repo, monkeypatch) -> None:
    assert _fire(monkeypatch, repo, "cd /work/repowise && git log -60") is not None


def test_powershell_aliases_print_something_else(repo, monkeypatch) -> None:
    listing = "\n".join(f"-a---- 12/1/2026 10:00 {i} file_{i}.txt" for i in range(200))
    assert _fire(monkeypatch, repo, "ls", _response(listing), tool="PowerShell") is None
    assert _fire(monkeypatch, repo, tool="PowerShell") is not None


@pytest.mark.parametrize(
    "config",
    [
        "{}\n",
        "distill:\n  enabled: false\n  commands:\n    enabled: true\n",
        "distill:\n  commands:\n    enabled: false\n",
        "distill:\n  commands:\n    enabled: true\n    permission: off\n",
        "distill:\n  commands:\n    enabled: true\n    families: {git_log: off}\n",
        "distill:\n  commands:\n    enabled: true\n    disabled_filters: [git_log]\n",
        "distill: [\n",
    ],
    ids=["never-asked", "distill-off", "declined", "off", "family-off", "filter-off", "broken"],
)
def test_the_distill_switches_turn_it_off(repo, monkeypatch, config) -> None:
    (repo / ".repowise" / "config.yaml").write_text(config, encoding="utf-8")
    assert _fire(monkeypatch, repo) is None


def test_silent_outside_a_repo_for_old_clients_and_for_codex(repo, monkeypatch, tmp_path) -> None:
    (tmp_path / "bare").mkdir()
    assert _fire(monkeypatch, tmp_path / "bare") is None
    assert _fire(monkeypatch, repo, client="codex") is None
    monkeypatch.setenv("REPOWISE_HOOK_UPDATED_OUTPUT", "0")
    assert _fire(monkeypatch, repo) is None


def test_a_failure_keeps_the_original(repo, monkeypatch) -> None:
    from repowise.core.distill import engine

    def _broken(*_args, **_kwargs):
        raise RuntimeError("filter broke")

    monkeypatch.setattr(engine, "distill_output", _broken)
    assert _fire(monkeypatch, repo) is None


def test_a_worktree_without_its_own_index_stores_where_expand_looks(
    repo, monkeypatch, tmp_path
) -> None:
    """It takes the main checkout's switch, but ``expand`` there reads the home store."""
    from repowise.cli._helpers import paths
    from repowise.cli.commands import expand_cmd

    worktree = tmp_path / "wt"
    worktree.mkdir()
    monkeypatch.setattr(
        paths, "borrowed_index_base", lambda c: repo if Path(c) == worktree.resolve() else None
    )
    served = _fire(monkeypatch, worktree)
    (ref,) = parse_marker_refs(served["stdout"])

    monkeypatch.chdir(worktree)
    found = [p for p in expand_cmd._candidate_stores() if p.exists()]
    with OmissionStore(found[0]) as store:
        assert store.get(ref) == _LOG
    assert len(_ledger(repo)) == 1


def test_the_payload_is_read_as_utf8_whatever_the_code_page(monkeypatch) -> None:
    from repowise.cli import augment_hook
    from repowise.cli.commands import augment_cmd

    stdin = io.TextIOWrapper(io.BytesIO("café 中文".encode()), encoding="cp1252")
    seen: list[str] = []
    monkeypatch.setattr("sys.stdin", stdin)
    monkeypatch.setattr("sys.argv", ["repowise-augment"])
    monkeypatch.setattr(augment_cmd, "_run_augment", lambda **_: seen.append(stdin.read()))
    with pytest.raises(SystemExit):
        augment_hook.main()
    assert seen == ["café 中文"]


def test_an_unreadable_switch_is_not_a_yes(repo, monkeypatch) -> None:
    (repo / ".repowise" / "config.yaml").write_text(
        "distill:\n  commands:\n    enabled: maybe\n", encoding="utf-8"
    )
    assert _fire(monkeypatch, repo) is None


def test_one_repos_store_limits_do_not_prune_the_shared_home_store(
    repo, monkeypatch, tmp_path
) -> None:
    home_store = default_store_path(Path.home())
    store = OmissionStore(home_store)
    other = store.put("another repo's output", source="cli:t", original_tokens=9, kept_tokens=1)
    store.close()
    limits = "  omission_store:\n    ttl_days: 0.0000001\n"
    (repo / ".repowise" / "config.yaml").write_text(_ON + limits, encoding="utf-8")
    worktree = tmp_path / "wt"
    worktree.mkdir()
    monkeypatch.setattr(
        "repowise.cli.commands.augment_cmd.shell_output._find_repo_root", lambda _cwd: repo
    )
    assert _fire(monkeypatch, worktree) is not None
    store = OmissionStore(home_store)
    assert store.get(other) == "another repo's output"
    store.close()


def test_a_result_over_the_reply_limit_is_not_stored(repo, monkeypatch) -> None:
    monkeypatch.setattr("repowise.cli.commands.augment_cmd.shell_output.MAX_OUTPUT_CHARS", 500)
    assert _fire(monkeypatch, repo) is None
    store = OmissionStore(default_store_path(repo))
    assert store._conn.execute("SELECT count(*) FROM omissions").fetchone()[0] == 0
    store.close()


def test_a_locked_store_gives_the_original_back_quickly(repo, monkeypatch) -> None:
    path = default_store_path(repo)
    OmissionStore(path).close()
    lock = sqlite3.connect(path, isolation_level=None)
    lock.execute("BEGIN EXCLUSIVE")
    try:
        start = time.monotonic()
        assert _fire(monkeypatch, repo) is None
        assert time.monotonic() - start < 4
    finally:
        lock.close()


def test_tail_of_an_indexed_source_file_stays(repo, monkeypatch) -> None:
    noise = "\n".join(f"2026-12-01 10:00:{i % 60:02d} INFO heartbeat ok" for i in range(300))
    assert _fire(monkeypatch, repo, "tail -n 400 app.py", _response(noise)) is not None
    monkeypatch.setattr(
        "repowise.core.distill.cat_target.locate_index", lambda path: ("db", Path(path).name)
    )
    monkeypatch.setattr(
        "repowise.core.distill.cat_target.has_indexed_symbols", lambda _db, rel: rel == "app.py"
    )
    assert _fire(monkeypatch, repo, "tail -n 400 app.py", _response(noise)) is None
    assert _fire(monkeypatch, repo, "cd src && tail -n 400 app.py", _response(noise)) is None
    assert _fire(monkeypatch, repo, "tail -n 400 server.log", _response(noise)) is not None


def test_a_twin_with_an_extra_notice_does_not_count_the_saving_again(repo, monkeypatch) -> None:
    claims: set[tuple] = set()

    def claim(*key: str) -> bool:
        return key not in claims and not claims.add(key)

    monkeypatch.setattr(command, "_claim_emission", claim)
    for notice in ("stale index", None):
        monkeypatch.setattr(command, "commit_capture_notice", lambda *_a, n=notice: n)
        assert _fire(monkeypatch, repo) is not None
    store = OmissionStore(default_store_path(repo))
    assert store._conn.execute("SELECT count(*) FROM savings").fetchone()[0] == 1
    store.close()
