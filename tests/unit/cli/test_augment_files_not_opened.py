"""The hooks' side of files not opened: credit a replaced Read, note a later one.

A collapsed re-read credits its file once for the session; a later Read of a
credited path is noted, after the response, so the credit lapses. A repowise
MCP answer marks the files it served, so a Read of one is noted too. None of
this ever changes what the hook returns.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from repowise.cli.commands.augment_cmd import _handle_post_tool_use, read_state
from repowise.cli.commands.augment_cmd.read_state import _load_session_state
from repowise.cli.commands.augment_cmd.served_reads import _handle_mcp_read_post
from repowise.core.savings.service import load_report

SESSION = "sess-files"
_BODY = "\n".join(f"line {i} carrying enough text to be worth not repeating" for i in range(120))


def _make_repo(path: Path) -> Path:
    (path / ".repowise").mkdir(parents=True)
    (path / ".repowise" / "config.yaml").write_text(
        "hooks:\n  read_reread: true\n", encoding="utf-8"
    )
    (path / "a.py").write_text(_BODY, encoding="utf-8")
    return path


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("REPOWISE_HOOK_UPDATED_OUTPUT", "1")
    return _make_repo(tmp_path)


def _read(repo: Path, body: str = _BODY):
    result = _handle_post_tool_use(
        "Read",
        {"file_path": str(repo / "a.py")},
        {
            "type": "text",
            "file": {
                "filePath": str(repo / "a.py"),
                "content": body,
                "numLines": body.count("\n") + 1,
                "startLine": 1,
                "totalLines": body.count("\n") + 1,
            },
        },
        str(repo),
        session_id=SESSION,
    )
    if result.on_emitted is not None:
        result.on_emitted()
    return result


def _files(repo: Path) -> tuple[int, int]:
    report = load_report(repo)
    assert report is not None
    return report.files_not_opened, report.tool_calls_answered


def test_a_collapsed_reread_credits_its_file_and_a_later_read_cancels_it(repo: Path) -> None:
    _read(repo)
    collapsed = _read(repo)
    assert collapsed.replacement is not None
    assert _files(repo) == (1, 1)
    assert "a.py" in _load_session_state(repo, SESSION)["credited"]

    # The file changes, so the next Read is served whole: the agent opened it.
    changed = _BODY + "\nnew line"
    (repo / "a.py").write_text(changed, encoding="utf-8")
    served = _read(repo, changed)
    assert served.replacement is None
    assert _files(repo) == (0, 1)
    # Noted once: the path leaves the credited list until something credits it again.
    assert "a.py" not in _load_session_state(repo, SESSION)["credited"]


def test_an_uncredited_read_writes_nothing(repo: Path) -> None:
    result = _read(repo)
    assert result.replacement is None
    # No ledger was ever needed for a plain first Read.
    assert load_report(repo) is None or _files(repo) == (0, 0)


def _changed_read(repo: Path):
    _read(repo)
    _read(repo)
    changed = _BODY + "\nnew line"
    (repo / "a.py").write_text(changed, encoding="utf-8")
    return _read(repo, changed)


def test_a_failing_read_note_never_changes_the_hook_result(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    control = _changed_read(_make_repo(tmp_path / "control"))

    def boom(*_args, **_kwargs):
        raise RuntimeError("forced")

    from repowise.cli.commands.augment_cmd import _shared

    monkeypatch.setattr(read_state, "note_credited", boom)
    monkeypatch.setattr(_shared, "record_file_read", boom)
    monkeypatch.setattr(read_state, "_then", boom)
    forced = _changed_read(repo)
    assert (forced.replacement, forced.context) == (control.replacement, control.context)


def test_an_mcp_answer_marks_the_files_it_served(repo: Path) -> None:
    output = json.dumps(
        {
            "targets": {
                "a.py": {"type": "file", "docs": {}},
                "pkg": {"type": "module"},
                "b.py::f": {"type": "symbol", "skeleton": {"of_file": "b.py"}},
            },
            "citations": ["c.py"],
        }
    )
    _handle_mcp_read_post([{"type": "text", "text": output}], str(repo), SESSION)
    assert _load_session_state(repo, SESSION)["credited"] == ["a.py", "b.py", "c.py"]


def test_a_broken_mcp_payload_marks_nothing_and_never_raises(repo: Path) -> None:
    _handle_mcp_read_post({"targets": ["not", "a", "dict"], "citations": 7}, str(repo), SESSION)
    assert _load_session_state(repo, SESSION)["credited"] == []


def test_a_sidecar_from_a_newer_repowise_changes_nothing_the_hook_returns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A downgrade leaves a newer store: same replies, no ledger rows, file not restamped."""
    import sqlite3

    from repowise.cli.commands.augment_cmd._shared import record_forgone
    from repowise.core.distill.store import OmissionStore
    from repowise.core.savings.recorder import sidecar_path

    monkeypatch.setenv("REPOWISE_HOOK_UPDATED_OUTPUT", "1")
    replies, totals = {}, {}
    for name, version in (("current", None), ("newer", 99)):
        repo = _make_repo(tmp_path / name)
        db = sidecar_path(repo)
        OmissionStore(db).close()
        if version is not None:
            with sqlite3.connect(db) as conn:
                conn.execute(f"PRAGMA user_version={version}")
        served = _read(repo)
        collapsed = _read(repo)
        assert collapsed.replacement is not None
        replies[name] = json.dumps(
            [(r.replacement, r.context) for r in (served, collapsed)], default=str
        ).replace(json.dumps(str(repo))[1:-1], "<repo>")
        record_forgone(repo, source="hook-read", path="a.py", raw_tokens=90, distilled_tokens=9)
        totals[name] = _files(repo)
    assert replies["newer"] == replies["current"]
    # The newer store is read, not written: nothing credited, still stamped 99.
    assert totals == {"current": (1, 1), "newer": (0, 0)}
    conn = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 99
        for table in ("savings", "savings_events", "savings_file_reads", "savings_opportunities"):
            assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}
        assert "forgone_savings" not in tables
    finally:
        conn.close()


def _ranged_read(repo: Path, body: str, offset: int, limit: int):
    lines = body.split("\n")
    window = lines[offset - 1 : offset - 1 + limit]
    result = _handle_post_tool_use(
        "Read",
        {"file_path": str(repo / "a.py"), "offset": offset, "limit": limit},
        {
            "type": "text",
            "file": {
                "filePath": str(repo / "a.py"),
                "content": "\n".join(window),
                "numLines": len(window),
                "startLine": offset,
                "totalLines": len(lines),
            },
        },
        str(repo),
        session_id=SESSION,
    )
    if result.on_emitted is not None:
        result.on_emitted()
    return result


def test_a_ranged_read_keeps_the_credit_and_a_whole_read_cancels_it(repo: Path) -> None:
    _read(repo)
    assert _read(repo).replacement is not None
    assert _files(repo) == (1, 1)

    # An anchored slice of the file: the agent still did not read the rest.
    _ranged_read(repo, _BODY, offset=40, limit=20)
    assert _files(repo) == (1, 1)
    assert "a.py" in _load_session_state(repo, SESSION)["credited"]

    changed = _BODY + "\nnew line"
    (repo / "a.py").write_text(changed, encoding="utf-8")
    _read(repo, changed)
    assert _files(repo) == (0, 1)


def test_a_range_covering_nearly_the_whole_file_cancels_the_credit(repo: Path) -> None:
    _read(repo)
    _read(repo)
    assert _files(repo) == (1, 1)
    _ranged_read(repo, _BODY, offset=5, limit=200)
    assert _files(repo) == (0, 1)


@pytest.mark.parametrize(
    ("tool_input", "file_block", "whole"),
    [
        ({}, {"numLines": 120, "totalLines": 120}, True),
        # A rangeless Read returns the first 2,000 lines, the same window the credit sized.
        ({}, {"numLines": 2000, "totalLines": 10_000}, True),
        ({"offset": "1", "limit": "50"}, {"numLines": 50}, False),
        ({"offset": 40, "limit": 20}, {"numLines": 20, "totalLines": 120}, False),
        ({"offset": 1, "limit": 2000}, {"numLines": 120, "totalLines": 120}, True),
        ({"offset": 3, "limit": 5}, {"numLines": 5, "totalLines": 6}, False),
        ({"offset": 2, "limit": 5}, {"numLines": 5, "totalLines": 5}, True),
        # No totalLines: whole only when a read from the top ran out before its limit.
        ({"limit": 500}, {"numLines": 120}, True),
        ({"offset": 1, "limit": 50}, {"numLines": 50}, False),
        ({"offset": 60, "limit": 500}, {"numLines": 61}, False),
        ({"limit": 50}, {}, False),
    ],
)
def test_what_counts_as_reading_the_whole_file(tool_input, file_block, whole) -> None:
    output = {"type": "text", "file": {"content": "", **file_block}}
    assert read_state._reads_whole_file(tool_input, output) is whole
