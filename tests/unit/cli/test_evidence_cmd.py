"""``repowise evidence add`` against a small real index."""

from __future__ import annotations

import asyncio
import gzip
import json
import shutil
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import select

from repowise.cli.commands import evidence_cmd
from repowise.core.persistence import create_session_factory, get_session
from repowise.core.persistence.database import create_engine, init_db
from repowise.core.persistence.models import (
    EvidenceBenchmarkResult,
    EvidenceRun,
    EvidenceSymbolCost,
    FunctionFact,
    GraphNode,
    HealthFileMetric,
    Repository,
    SymbolHotness,
    WikiSymbol,
)
from tests.unit._cli_runner import split_runner
from tests.unit.evidence.test_profile_formats import _pprof


def _git_repo(root: Path) -> str:
    import git as gitpython

    repo = gitpython.Repo.init(root)
    with repo.config_writer() as cw:
        cw.set_value("user", "name", "Alice")
        cw.set_value("user", "email", "alice@example.com")
    (root / "src").mkdir()
    (root / "src" / "app.py").write_text("def build():\n    pass\n")
    (root / "src" / "edited.py").write_text("def f():\n    pass\n")
    repo.index.add(["src/app.py", "src/edited.py"])
    head = repo.index.commit("init").hexsha
    repo.close()
    return head


def _index(root: Path) -> None:
    async def build() -> None:
        (root / ".repowise").mkdir()
        engine = create_engine(f"sqlite+aiosqlite:///{root / '.repowise' / 'wiki.db'}")
        try:
            await init_db(engine)
            async with get_session(create_session_factory(engine)) as session:
                session.add(Repository(id="r1", name="t", local_path=str(root), url=""))
                await session.flush()
                for path, name in (("src/app.py", "build"), ("src/edited.py", "f")):
                    session.add(HealthFileMetric(repository_id="r1", file_path=path))
                    session.add(
                        WikiSymbol(
                            repository_id="r1", file_path=path, symbol_id=f"{path}::{name}",
                            name=name, qualified_name=name, kind="function", start_line=1,
                            end_line=2,
                        )
                    )
        finally:
            await engine.dispose()

    asyncio.run(build())


#: One repo and index per test process, built by the first :func:`_indexed_copy`.
_TEMPLATE: list[tuple[Path, str]] = []


def _indexed_copy(root: Path, factory: pytest.TempPathFactory) -> str:
    """Put a copy of the :func:`_git_repo` + :func:`_index` checkout at *root*; return its head.

    Building the repo and index cost each test that took them about 0.7 s; the
    copy costs a few milliseconds. Every test still gets its own files and
    ``wiki.db``, so tests that write to them stay independent.
    """
    if not _TEMPLATE:
        template = factory.mktemp("indexed-template")
        head = _git_repo(template)
        _index(template)
        _TEMPLATE.append((template, head))
    template, head = _TEMPLATE[0]
    shutil.copytree(template, root, dirs_exist_ok=True)
    db = sqlite3.connect(root / ".repowise" / "wiki.db")
    try:
        with db:
            db.execute("UPDATE repositories SET local_path = ?", (str(root),))
    finally:
        db.close()
    return head


def _stored(root: Path) -> tuple[list, list]:
    async def read() -> tuple[list, list]:
        engine = create_engine(f"sqlite+aiosqlite:///{root / '.repowise' / 'wiki.db'}")
        try:
            async with get_session(create_session_factory(engine)) as session:
                runs = list((await session.execute(select(EvidenceRun))).scalars())
                costs = list((await session.execute(select(EvidenceSymbolCost))).scalars())
                return runs, costs
        finally:
            await engine.dispose()

    return asyncio.run(read())


@pytest.fixture
def indexed(
    tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, str]:
    head = _indexed_copy(tmp_path, tmp_path_factory)
    monkeypatch.setattr(evidence_cmd, "_resolve_repo", lambda _p, _n: tmp_path)
    monkeypatch.delenv("REPOWISE_DB_URL", raising=False)
    monkeypatch.delenv("REPOWISE_DATABASE_URL", raising=False)
    return tmp_path, head


def _write(root: Path, **fields) -> Path:
    doc = {
        "format": "repowise-evidence-v1", "kind": "profile", "value_kind": "wall",
        "unit": "samples", "total": 100, "explained": 60, "repo_self": 45, "waits": 30,
        "libraries": 10,
        "tool": {"name": "pyinstrument", "version": "4.6.2"},
        "skipped": {"outside_repo": 5},
        "symbols": [
            {"path": "src/app.py", "function": "build", "line": 1, "self": 40, "total": 60},
            {"path": "src/app.py", "function": "missing", "total": 3},
        ],
        **fields,
    }
    path = root / "prof.json"
    path.write_text(json.dumps(doc))
    return path


def _add(*args: str):
    return split_runner().invoke(evidence_cmd.evidence_group, ["add", *args])


def _json(result) -> dict:
    assert result.stdout.strip(), (result.output, result.exception)
    try:
        return json.loads(result.stdout)
    except ValueError:
        raise AssertionError(result.stdout[:2000]) from None


def test_add_stores_the_run_with_its_provenance(indexed) -> None:
    root, head = indexed
    result = _add(
        str(_write(root)), "--workload", "cli build", "--class", "entry_point",
        "--commit", head, "--environment", "local", "--format", "json",
    )
    assert result.exit_code == 0, result.output
    payload = _json(result)
    assert payload["stored"] is True
    assert (payload["matched"], payload["stale"], payload["dirty"]) == (1, False, False)
    assert payload["skipped"] == {"outside_repo": 5, "unknown_symbol": 1}
    # The next rung, as `repowise next` leads with it.
    assert payload["next"]["command"] == "repowise agents add"

    (run,), (cost,) = _stored(root)
    assert (run.kind, run.workload_name, run.workload_class) == ("profile", "cli build",
                                                                  "entry_point")
    assert (run.commit_sha, run.dirty, run.environment) == (head, False, "local")
    assert run.checkout_root == str(root.resolve())
    assert (run.tool_name, run.tool_version, run.value_kind, run.unit) == (
        "pyinstrument", "4.6.2", "wall", "samples",
    )
    assert (run.units_total, run.units_matched, run.units_skipped, run.units_outside_repo) == (
        7, 1, 1, 5,
    )
    assert json.loads(run.skipped_json) == {"outside_repo": 5, "unknown_symbol": 1}
    assert (run.total_value, run.explained_value, run.source) == (100, 60, "cli")
    assert (run.repo_self_value, run.wait_value, run.library_value) == (45, 30, 10)
    assert (cost.symbol_id, cost.total_value, cost.self_value) == ("src/app.py::build", 60, 40)

    again = _add(
        str(_write(root)), "--workload", "cli build", "--class", "entry_point",
        "--commit", head, "--environment", "local", "--format", "json",
    )
    assert _json(again)["restamped"] is True
    assert len(_stored(root)[0]) == 1


def test_add_stores_the_time_measured_at_names(indexed) -> None:
    root, head = indexed
    base = [str(_write(root)), "--workload", "cli build", "--class", "entry_point",
            "--commit", head]

    refused = _add(*base, "--measured-at", "2026-11-20T10:00:00")
    assert refused.exit_code == 2
    assert "UTC offset" in refused.stderr

    result = _add(*base, "--measured-at", "2026-11-20T10:00:00+05:30")
    assert result.exit_code == 0, result.output
    (run,), _ = _stored(root)
    assert run.measured_at == datetime(2026, 11, 20, 4, 30)

    before = datetime.now(UTC).replace(tzinfo=None, microsecond=0)
    assert _add(*base, "--environment", "ci", "--measured-at", "now").exit_code == 0
    latest = max(_stored(root)[0], key=lambda run: run.ingested_at)
    assert latest.measured_at >= before


def test_add_stores_the_window_a_profile_covers(indexed) -> None:
    root, head = indexed
    base = [str(_write(root)), "--workload", "cli build", "--class", "entry_point",
            "--commit", head]

    for bad in ("2026-12-05T09:00:00Z", "2026-12-05T09:02:00Z/2026-12-05T09:00:00Z",
                "2026-12-05T09:00:00/2026-12-05T09:02:00Z"):
        refused = _add(*base, "--window", bad)
        assert refused.exit_code == 2 and "START/END" in refused.stderr, bad

    result = _add(*base, "--window", "2026-12-05T09:00:00Z/2026-12-05T14:32:00+05:30")
    assert result.exit_code == 0, result.output
    (run,), _ = _stored(root)
    assert (run.window_start, run.window_end) == (
        datetime(2026, 12, 5, 9, 0), datetime(2026, 12, 5, 9, 2),
    )
    # A file that records no time is dated by the window's end, as a v1 window is.
    assert run.measured_at == datetime(2026, 12, 5, 9, 2)
    # Added again (the same run) under a corrected window: the stored run takes it.
    again = _add(*base, "--window", "2026-12-05T08:59:00Z/2026-12-05T09:02:00Z")
    assert again.exit_code == 0, again.output
    (run,), _ = _stored(root)
    assert run.window_start == datetime(2026, 12, 5, 8, 59)


def test_a_file_that_states_its_window_refuses_another(indexed) -> None:
    root, head = indexed
    stated = _write(root, window={"start": "2026-12-05T09:00:00Z", "end": "2026-12-05T09:02:00Z"})

    result = _add(str(stated), "--workload", "cli build", "--class", "entry_point",
                  "--commit", head, "--window", "2026-12-05T09:00:00Z/2026-12-05T09:05:00Z")

    assert result.exit_code == 2
    assert "states its own window" in result.stderr
    assert _stored(root)[0] == []


def test_measured_at_now_gives_way_to_the_time_the_file_records(indexed) -> None:
    root, head = indexed
    report = root / "junit.xml"
    report.write_bytes(
        b'<testsuites><testsuite name="pytest" timestamp="2026-11-20T10:00:00Z">'
        b'<testcase classname="t" name="test_a" time="1.0" /></testsuite></testsuites>'
    )

    result = _add(str(report), "--workload", "tests", "--class", "unit_test", "--commit", head,
                  "--measured-at", "now")

    assert result.exit_code == 0, result.output
    (run,), _ = _stored(root)
    assert run.measured_at == datetime(2026, 11, 20, 10)


def test_add_stores_the_command_that_ran_the_workload(indexed) -> None:
    root, head = indexed
    result = _add(
        str(_write(root)), "--workload", "cli build", "--command", "uv run cli build --fast",
        "--class", "entry_point", "--commit", head, "--format", "json",
    )
    assert result.exit_code == 0, result.output
    assert _json(result)["command"] == "uv run cli build --fast"
    (run,), _ = _stored(root)
    assert (run.workload_name, run.workload_command) == ("cli build", "uv run cli build --fast")


def _db(root: Path, work):
    async def run():
        engine = create_engine(f"sqlite+aiosqlite:///{root / '.repowise' / 'wiki.db'}")
        try:
            async with get_session(create_session_factory(engine)) as session:
                return await work(session)
        finally:
            await engine.dispose()

    return asyncio.run(run())


def test_a_profile_stamps_lineage_and_body_and_rebuilds_hotness(indexed) -> None:
    root, head = indexed

    async def at_head(session) -> None:
        (await session.get(Repository, "r1")).head_commit = head
        session.add(FunctionFact(repository_id="r1", symbol_id="src/app.py::build",
                                 body_digest="d" * 32, lineage_id="L" * 16))
        session.add(GraphNode(repository_id="r1", node_id="src/app.py::build",
                              node_type="symbol"))

    _db(root, at_head)
    result = _add(str(_write(root)), "--workload", "cli build", "--class", "entry_point",
                  "--commit", head, "--format", "json")
    assert result.exit_code == 0, result.output

    async def read(session):
        cost = (await session.execute(select(EvidenceSymbolCost))).scalar_one()
        hot = (await session.execute(select(SymbolHotness))).scalar_one()
        return cost, hot

    cost, hot = _db(root, read)
    assert (cost.lineage_id, cost.body_digest) == ("L" * 16, "d" * 32)
    assert (hot.symbol_id, hot.freshness, hot.rank, hot.tier) == (
        "src/app.py::build", "current", 1, "lead_candidate",
    )
    # Ranked by its cost (self samples), with the run's split beside it.
    assert (hot.samples, hot.run_samples, hot.repo_self_share) == (40, 100, 0.45)
    assert (hot.wait_share, hot.library_share) == (0.3, 0.1)


def test_code_outside_production_is_counted_before_the_cap(indexed) -> None:
    root, head = indexed
    (root / ".repowise" / "config.yaml").write_text("evidence:\n  max_symbols_per_run: 1\n")

    async def a_test(session) -> None:
        (await session.get(Repository, "r1")).head_commit = head
        session.add(WikiSymbol(
            repository_id="r1", file_path="tests/test_app.py",
            symbol_id="tests/test_app.py::test_build", name="test_build",
            qualified_name="test_build", kind="function", start_line=1, end_line=2,
        ))

    _db(root, a_test)
    path = _write(root, symbols=[
        {"path": "src/app.py", "function": "build", "line": 1, "self": 10, "total": 60},
        {"path": "tests/test_app.py", "function": "test_build", "line": 1, "self": 1,
         "total": 20},
    ])
    result = _add(str(path), "--workload", "w", "--class", "unit_test", "--commit", head,
                  "--format", "json")
    assert result.exit_code == 0, result.output
    assert _json(result)["truncated"] == 1

    async def read(session):
        run = (await session.execute(select(EvidenceRun))).scalar_one()
        hot = (await session.execute(select(SymbolHotness))).scalar_one()
        return run, hot

    run, hot = _db(root, read)
    # The test function was cut by the cap and is still counted.
    assert run.unlisted_symbols == 1
    assert (hot.symbol_id, hot.run_unlisted) == ("src/app.py::build", 1)


def test_a_stored_run_refreshes_the_agent_files_only(indexed, monkeypatch) -> None:
    """The speed-work line needs CLAUDE.md / AGENTS.md re-rendered; editor
    config and hooks are left alone."""
    from repowise.cli import editor_setup

    calls = []
    monkeypatch.setattr(
        editor_setup, "refresh_editor_project_files", lambda *a, **kw: calls.append(kw)
    )
    root, head = indexed
    _agent_files(root, claude=True, agents=True)
    result = _add(str(_write(root)), "--workload", "cli build", "--class", "entry_point",
                  "--commit", head, "--format", "json")
    assert result.exit_code == 0, result.output
    assert _json(result)["stored"] is True
    (kw,) = calls
    assert kw["heal_hooks"] is False
    assert [type(i).__name__ for i in kw["integrations"]] == ["ClaudeCodeSetup", "CodexSetup"]


def _agent_files(root: Path, *, claude: bool = False, agents: bool = False) -> None:
    """The agent files setup wrote, each with repowise's managed section."""
    from repowise.core.generation.editor_files import AgentsMdGenerator, ClaudeMdGenerator

    for on, gen, path in (
        (claude, ClaudeMdGenerator, root / ".claude" / "CLAUDE.md"),
        (agents, AgentsMdGenerator, root / "AGENTS.md"),
    ):
        if on:
            path.parent.mkdir(parents=True, exist_ok=True)
            start = gen.MARKER_START_FMT.format(tag=gen.marker_tag)
            end = gen.MARKER_END_FMT.format(tag=gen.marker_tag)
            path.write_text(f"# mine\n{start}\nold\n{end}\n", encoding="utf-8")


@pytest.mark.parametrize("no_editor_setup", [True, False])
def test_a_stored_run_never_creates_an_agent_file(indexed, no_editor_setup) -> None:
    """Indexed with ``--no-editor-setup`` (or with no agent file chosen), a run writes none."""
    from repowise.cli.helpers import save_config_partial

    root, head = indexed
    if no_editor_setup:
        save_config_partial(root, editor_setup=False)
    result = _add(str(_write(root)), "--workload", "cli build", "--class", "entry_point",
                  "--commit", head, "--format", "json")
    assert result.exit_code == 0, result.output
    assert _json(result)["stored"] is True
    assert not (root / ".claude" / "CLAUDE.md").exists()
    assert not (root / "AGENTS.md").exists()


def test_a_stored_run_refreshes_only_the_agent_files_setup_wrote(indexed) -> None:
    root, head = indexed
    _agent_files(root, claude=True)
    result = _add(str(_write(root)), "--workload", "cli build", "--class", "entry_point",
                  "--commit", head, "--format", "json")
    assert result.exit_code == 0, result.output
    text = (root / ".claude" / "CLAUDE.md").read_text(encoding="utf-8")
    assert text.startswith("# mine\n") and "\nold\n" not in text  # the section was re-rendered
    assert not (root / "AGENTS.md").exists()


def test_a_user_written_claude_md_stays_untouched_when_only_agents_md_is_ours(indexed) -> None:
    root, head = indexed
    _agent_files(root, agents=True)
    mine = root / ".claude" / "CLAUDE.md"
    mine.parent.mkdir()
    mine.write_bytes(b"# my own rules\r\n")
    result = _add(str(_write(root)), "--workload", "cli build", "--class", "entry_point",
                  "--commit", head, "--format", "json")
    assert result.exit_code == 0, result.output
    assert mine.read_bytes() == b"# my own rules\r\n"
    text = (root / "AGENTS.md").read_text(encoding="utf-8")
    assert text.startswith("# mine\n") and "\nold\n" not in text


def test_an_uppercase_commit_is_stored_lowercase(indexed) -> None:
    root, head = indexed
    result = _add(str(_write(root)), "--workload", "w", "--class", "entry_point",
                  "--commit", head.upper(), "--format", "json")
    assert result.exit_code == 0, result.output
    assert _json(result)["dirty"] is False  # read as HEAD, so the tree was checked
    (run,), _ = _stored(root)
    assert run.commit_sha == head


def test_production_is_never_set_by_a_flag(indexed) -> None:
    root, head = indexed
    result = _add(str(_write(root)), "--workload", "w", "--class", "production",
                  "--commit", head)
    assert result.exit_code == 2
    assert "verified source" in result.stderr
    assert _stored(root) == ([], [])


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--class", "entry_point"], "which commit was measured"),
        (["--class", "entry_point", "--commit", "abc"], "40- or 64-character"),
        (["--class", "smoke"], "is not one of"),
        (["--class", "entry_point", "--commit", "b" * 40, "--environment", "my laptop"],
         "one word"),
        (["--class", "entry_point", "--commit", "b" * 40, "--command", " "], "name the command"),
    ],
)
def test_usage_errors_exit_2(indexed, args, message) -> None:
    root, _head = indexed
    result = _add(str(_write(root)), "--workload", "w", *args)
    assert result.exit_code == 2
    assert message in result.stderr


def test_a_file_commit_that_disagrees_with_the_flag_is_refused(indexed) -> None:
    root, head = indexed
    result = _add(str(_write(root, commit_sha="c" * 40)), "--workload", "w",
                  "--class", "entry_point", "--commit", head)
    assert result.exit_code == 2
    assert "pass the same commit" in result.stderr


def test_invalid_files_are_refused_as_json(indexed) -> None:
    root, head = indexed
    bad = root / "bad.json"
    bad.write_text(json.dumps({"format": "repowise-evidence-v1", "kind": "trace"}))
    result = _add(str(bad), "--workload", "w", "--class", "entry_point", "--commit", head,
                  "--format", "json")
    assert result.exit_code == 1
    assert _json(result)["error"] == "invalid_evidence"


def test_a_profile_of_bundled_code_is_refused_against_the_index(indexed) -> None:
    root, head = indexed
    (root / "src" / "bundle.js").write_text("function a() {}\n//# sourceMappingURL=bundle.js.map\n")
    url = (root / "src" / "bundle.js").as_uri()
    profile = root / "app.cpuprofile"
    profile.write_text(json.dumps({
        "nodes": [
            {"id": 1, "callFrame": {"functionName": "(root)", "url": "", "lineNumber": -1,
                                    "columnNumber": -1}, "children": [2]},
            {"id": 2, "callFrame": {"functionName": "a", "url": url, "lineNumber": 0,
                                    "columnNumber": 10}},
        ],
        "startTime": 0, "endTime": 2000, "samples": [2], "timeDeltas": [1000],
    }))
    result = _add(str(profile), "--workload", "w", "--class", "entry_point", "--commit", head,
                  "--format", "json")
    assert result.exit_code == 1
    out = _json(result)
    assert out["error"] == "invalid_evidence" and "source map" in out["message"]
    assert _stored(root) == ([], [])


@pytest.mark.parametrize("given", [(), ("--input-format", "pprof")])
def test_an_empty_profile_is_named_as_such(indexed, given) -> None:
    # A test binary that panicked leaves a zero-byte profile behind.
    root, head = indexed
    empty = root / "cpu.pprof"
    empty.write_bytes(b"")
    result = _add(str(empty), "--workload", "w", "--class", "entry_point", "--commit", head,
                  *given, "--format", "json")
    assert result.exit_code == 1
    out = _json(result)
    assert out["error"] == "invalid_evidence" and "is empty" in out["message"]
    assert "crash" in out["remedy"] and "JSON object" not in out["message"]


def test_entries_in_files_edited_since_the_commit_are_skipped(indexed) -> None:
    root, head = indexed
    (root / "src" / "edited.py").write_text("def f():\n    return 1\n")
    result = _add(
        str(_write(root, symbols=[
            {"path": "src/app.py", "function": "build", "total": 5},
            {"path": "src/edited.py", "function": "f", "total": 5},
        ])),
        "--workload", "w", "--class", "unit_test", "--commit", head, "--format", "json",
    )
    payload = _json(result)
    assert payload["dirty"] is True
    assert payload["skipped"]["dirty_file"] == 1


def _frames_profile(root: Path, frames: list[tuple[str, str, int]]) -> Path:
    """A pyinstrument speedscope profile with one 4 s sample per (function, file, line)."""
    profile = root / "edits.speedscope.json"
    profile.write_text(json.dumps({
        "$schema": "https://www.speedscope.app/file-format-schema.json",
        "exporter": "pyinstrument@5.1.3",
        "shared": {"frames": [{"name": name, "file": str(root / "src" / file), "line": line}
                              for name, file, line in frames]},
        "profiles": [{"type": "sampled", "unit": "seconds",
                      "samples": [[i] for i in range(len(frames))],
                      "weights": [4.0] * len(frames)}],
    }))
    return profile


def test_a_profile_of_uncommitted_edits_joins_only_the_unchanged_functions(indexed) -> None:
    root, head = indexed
    # `f` moved down three lines, unchanged; `g` is new; `build`'s body was edited.
    edited = "import os\n\n\ndef f():\n    pass\n\n\ndef g():\n    return 1\n"
    (root / "src" / "edited.py").write_text(edited)
    (root / "src" / "app.py").write_text("def build():\n    return 2\n")
    profile = _frames_profile(root, [("f", "edited.py", 5), ("g", "edited.py", 9),
                                     ("build", "app.py", 2)])

    result = _add(str(profile), "--workload", "app", "--class", "entry_point", "--commit", head)

    assert result.exit_code == 0, result.output
    assert "uncommitted edits" in result.output
    assert "repowise update" in result.output
    (run,), costs = _stored(root)
    assert run.dirty is True
    assert [c.symbol_id for c in costs] == ["src/edited.py::f"]
    assert json.loads(run.skipped_json)["edited"] == 2


def test_a_redefined_function_on_disk_never_joins_the_indexed_one(indexed) -> None:
    root, head = indexed
    # A second `def f` below the unchanged one: its frames are not the indexed f's.
    (root / "src" / "edited.py").write_text("def f():\n    pass\n\n\ndef f():\n    return 2\n")
    profile = _frames_profile(root, [("build", "app.py", 1), ("f", "edited.py", 6)])
    result = _add(str(profile), "--workload", "app", "--class", "entry_point", "--commit", head,
                  "--format", "json")
    assert _json(result)["skipped"].get("edited") == 1
    _, costs = _stored(root)
    assert [c.symbol_id for c in costs] == ["src/app.py::build"]


def test_a_profile_of_only_edited_functions_still_says_what_to_do(indexed) -> None:
    root, head = indexed
    (root / "src" / "app.py").write_text("def build():\n    return 2\n")
    result = _add(str(_frames_profile(root, [("build", "app.py", 2)])), "--workload", "app",
                  "--class", "entry_point", "--commit", head)
    assert "nothing was stored" in result.output
    assert "repowise update" in result.output


def test_a_profile_of_short_py_spy_paths_says_to_record_full_filenames(indexed) -> None:
    root, head = indexed
    # py-spy without --full-filenames names src/app.py as app.py (src layout).
    profile = _frames_profile(root, [("build", "app.py", 1)])
    data = json.loads(profile.read_text())
    data["shared"]["frames"][0]["file"] = "app.py"
    data["profiles"][0]["samples"] = [[0]] * 40
    data["profiles"][0]["weights"] = [0.1] * 40
    profile.write_text(json.dumps(data))
    result = _add(str(profile), "--workload", "app", "--class", "entry_point", "--commit", head)
    assert "nothing was stored" in result.output
    assert "py-spy --full-filenames" in result.output


def test_another_commit_is_kept_and_reads_stale(indexed) -> None:
    root, _head = indexed
    other = "d" * 40
    result = _add(str(_write(root)), "--workload", "w", "--class", "benchmark",
                  "--commit", other, "--format", "json")
    payload = _json(result)
    assert (payload["stored"], payload["stale"], payload["dirty"]) == (True, True, None)
    (run,), _ = _stored(root)
    assert (run.commit_sha, run.dirty) == (other, None)


def test_a_mostly_unmapped_file_stores_nothing_unless_allowed(indexed) -> None:
    root, head = indexed
    path = _write(root, symbols=[
        {"path": "src/app.py", "function": "build", "total": 5},
        {"path": "lib/a.py", "function": "x", "total": 5},
        {"path": "lib/b.py", "function": "y", "total": 5},
    ])
    refused = _add(str(path), "--workload", "w", "--class", "entry_point", "--commit", head,
                   "--format", "json")
    assert refused.exit_code == 1
    assert _json(refused)["reason"] == "mostly_unmapped"
    assert _stored(root) == ([], [])

    allowed = _add(str(path), "--workload", "w", "--class", "entry_point", "--commit", head,
                   "--allow-partial", "--format", "json")
    assert allowed.exit_code == 0
    (run,), _ = _stored(root)
    assert run.mapping_partial is True


def test_statements_the_index_never_looked_for_are_not_blamed_on_the_file(indexed) -> None:
    root, head = indexed
    path = root / "queries.json"
    path.write_text(json.dumps({
        "format": "repowise-evidence-v1", "kind": "query_count",
        "queries": [{"scope": {"kind": "test", "id": "t1"}, "query": "select 1",
                     "statement_fp": "0123456789abcdef", "count": 1}],
    }))
    result = _add(str(path), "--workload", "w", "--class", "unit_test", "--commit", head)
    assert result.exit_code == 1
    said = " ".join(result.output.split())
    assert "Run `repowise update`" in said and "Nothing was stored." in said
    assert "--allow-partial" not in said and "relative to the repository root" not in said


def test_a_file_over_the_size_cap_is_refused_before_it_is_read(indexed) -> None:
    root, head = indexed
    (root / ".repowise" / "config.yaml").write_text("evidence:\n  max_file_mb: 0.0001\n")
    result = _add(str(_write(root)), "--workload", "w", "--class", "entry_point",
                  "--commit", head, "--format", "json")
    assert result.exit_code == 1
    refusal = _json(result)
    assert refusal["error"] == "file_too_large"
    assert "repowise config set evidence.max_file_mb 1" in refusal["remedy"]


def test_jfr_print_text_is_read_up_to_four_times_the_size_cap(indexed) -> None:
    root, head = indexed
    event = "jdk.ExecutionSample {\n  stackTrace = [\n    app.Main.run() line: 3\n  ]\n}\n"
    path = root / "run.txt"
    path.write_bytes(event.encode() * 2000)
    mb = path.stat().st_size / 1048576
    config = root / ".repowise" / "config.yaml"
    args = (str(path), "--workload", "w", "--class", "entry_point", "--commit", head, "--format", "json")

    config.write_text(f"evidence:\n  max_file_mb: {mb / 3}\n")
    # Read as a profile, not refused for its size.
    assert _json(_add(*args))["kind"] == "profile"

    config.write_text(f"evidence:\n  max_file_mb: {mb / 5}\n")
    refused = _add(*args)
    assert refused.exit_code == 1
    assert _json(refused)["error"] == "file_too_large"
    assert "4 times evidence.max_file_mb" in _json(refused)["message"]

    # Naming the format does not lift the cap on a file whose content is not jfr text.
    other = root / "other.txt"
    other.write_bytes(b"x" * path.stat().st_size)
    config.write_text(f"evidence:\n  max_file_mb: {mb / 3}\n")
    named = _add(str(other), *args[1:], "--input-format", "jfr")
    assert _json(named)["error"] == "file_too_large"


def _status(*args: str):
    return split_runner().invoke(evidence_cmd.evidence_group, ["status", *args])


def test_status_names_the_newest_run_of_each_workload(indexed) -> None:
    root, head = indexed
    empty = _json(_status("--format", "json"))
    assert (empty["indexed"], empty["workloads"]) == (True, [])

    for workload in ("cli build", "cli build", "cli test"):
        fields = {"total": 200, "repo_self": 90} if workload == "cli test" else {}
        _add(str(_write(root, **fields)),
             "--workload", workload, "--class", "entry_point", "--commit", head)
    payload = _json(_status("--format", "json"))
    assert payload["runs_stored"] == {"profile": 2}
    assert [w["workload"] for w in payload["workloads"]] == ["cli test", "cli build"]
    newest = payload["workloads"][0]
    # The fixture's index row names no commit, so freshness is unknown, never current.
    assert newest["freshness"] == "unknown"
    assert (newest["repo_self_share"], newest["wait_share"]) == (0.45, 0.15)
    assert newest["units"] == {
        "total": 7, "matched": 1, "skipped": 1, "outside_repo": 5, "truncated": 0,
    }

    table = _status()
    assert table.exit_code == 0
    assert "repo code itself 45%, waits 15%, libraries 5% of 200 samples" in table.stdout


def test_status_json_keeps_its_keys_without_an_index(tmp_path, monkeypatch) -> None:
    async def empty_store() -> None:
        (tmp_path / ".repowise").mkdir()
        engine = create_engine(f"sqlite+aiosqlite:///{tmp_path / '.repowise' / 'wiki.db'}")
        try:
            await init_db(engine)
        finally:
            await engine.dispose()

    asyncio.run(empty_store())
    monkeypatch.setattr(evidence_cmd, "_resolve_repo", lambda _p, _n: tmp_path)
    monkeypatch.delenv("REPOWISE_DB_URL", raising=False)
    monkeypatch.delenv("REPOWISE_DATABASE_URL", raising=False)

    payload = _json(_status("--format", "json"))

    assert payload == {
        "repo": str(tmp_path), "indexed": False,
        "reference_commit": None, "runs_stored": {}, "workloads": [],
    }


@pytest.mark.parametrize(
    ("value", "shown"), [(200, "200"), (1234567, "1,234,567"), (1234567.0, "1,234,567"), (0.5, "0.50")]
)
def test_status_total_never_uses_exponent_form(value, shown) -> None:
    assert evidence_cmd._total(value) == shown


def _collapsed(root: Path, other: Path) -> Path:
    path = root / "stacks.txt"
    path.write_text(
        "\n".join([
            f"main (/usr/lib/python3/runpy.py:5);build ({root / 'src' / 'app.py'}:2) 6",
            f"main (/usr/lib/python3/runpy.py:5);build ({other / 'src' / 'app.py'}:2) 3",
            f"main (/usr/lib/python3/runpy.py:5);gone ({root / 'src' / 'app.py'}:2) 1",
        ])
    )
    return path


def test_a_collapsed_profile_is_converted_and_stored(indexed, tmp_path_factory) -> None:
    root, head = indexed
    other = tmp_path_factory.mktemp("other-checkout")
    result = _add(
        str(_collapsed(root, other)), "--workload", "cli build", "--class", "entry_point",
        "--commit", head, "--value-kind", "cpu", "--format", "json",
    )
    assert result.exit_code == 0, result.output
    payload = _json(result)
    assert (payload["input_format"], payload["matched"]) == ("collapsed", 1)
    assert payload["skipped"] == {"outside_repo": 2, "second_signal_mismatch": 1}
    conversion = payload["conversion"]
    assert (conversion["total"], conversion["unit"]) == (10.0, "samples")
    assert conversion["explained_share"] == 0.6
    # runpy only sits above the repo frame: all of build's time is repo code itself.
    assert (conversion["repo_self_share"], conversion["wait_share"]) == (0.6, 0.0)
    assert conversion["skip_rate"] == round(1 / 7, 4)

    (run,), (cost,) = _stored(root)
    assert (run.value_kind, run.unit, run.total_value, run.explained_value) == (
        "cpu", "samples", 10.0, 6.0,
    )
    # The stack with no repo frame (runpy, then another checkout's file) runs only
    # code this repo does not maintain: libraries.
    assert (run.repo_self_value, run.wait_value, run.library_value) == (6.0, 0.0, 3.0)
    assert (cost.symbol_id, cost.total_value, cost.self_value, cost.total_samples) == (
        "src/app.py::build", 6.0, 6.0, 6,
    )


def test_a_converted_profile_needs_its_clock(indexed, tmp_path_factory, instrumented) -> None:
    root, head = indexed
    other = tmp_path_factory.mktemp("other-checkout")
    result, event = instrumented(evidence_cmd.evidence_group, [
        "add", str(_collapsed(root, other)), "--workload", "w", "--class", "entry_point",
        "--commit", head,
    ])
    assert result.exit_code == 2
    assert "--value-kind" in result.stderr
    assert event["extra"] == {"failure_reason": "missing_value_kind"}
    assert _stored(root) == ([], [])


def test_input_format_is_checked_against_the_registry(indexed) -> None:
    root, head = indexed
    result = _add(
        str(_write(root)), "--workload", "w", "--class", "entry_point", "--commit", head,
        "--input-format", "nosuch",
    )
    assert result.exit_code == 2
    assert all(name in result.stderr for name in ("speedscope", "pprof", "pytest-benchmark", "collapsed"))


def test_input_format_overrides_the_sniff(indexed) -> None:
    root, head = indexed
    result = _add(
        str(_write(root)), "--workload", "w", "--class", "entry_point", "--commit", head,
        "--input-format", "speedscope", "--format", "json",
    )
    assert result.exit_code == 1
    assert _json(result)["error"] == "invalid_evidence"


def test_a_gzipped_pprof_profile_is_sniffed_and_keeps_its_own_clock(indexed) -> None:
    root, head = indexed
    data = _pprof(
        samples=[([2, 1], [4, 40_000_000]), ([1], [1, 10_000_000])],
        locations={1: [(1, 0)], 2: [(2, 2)]},
        functions={1: ("runtime.main", "/usr/local/go/src/runtime/proc.go", 1),
                   2: ("build", str(root / "src" / "app.py"), 1)},
    )
    path = root / "cpu.pprof"
    path.write_bytes(gzip.compress(data))
    result = _add(
        str(path), "--workload", "w", "--class", "entry_point", "--commit", head,
        "--format", "json",
    )
    assert result.exit_code == 0, result.output
    payload = _json(result)
    assert (payload["input_format"], payload["matched"]) == ("pprof", 1)
    assert payload["conversion"]["unit"] == "ns"
    assert payload["conversion"]["explained_share"] == 0.8
    (run,), (cost,) = _stored(root)
    assert (run.value_kind, run.total_value) == ("cpu", 50_000_000)
    assert (cost.symbol_id, cost.total_samples) == ("src/app.py::build", 4)


_BENCH_FIXTURE = Path(__file__).parents[2] / "fixtures" / "evidence" / "pytest_benchmark.json"


def _index_benchmarks(root: Path) -> None:
    async def add() -> None:
        engine = create_engine(f"sqlite+aiosqlite:///{root / '.repowise' / 'wiki.db'}")
        try:
            async with get_session(create_session_factory(engine)) as session:
                path = "benchmarks/test_speed.py"
                for sid, name, line in (
                    ("test_sum", "test_sum", 8),
                    ("TestCache::test_get", "test_get", 13),
                    ("test_sized", "test_sized", 18),
                ):
                    session.add(
                        WikiSymbol(
                            repository_id="r1", file_path=path, symbol_id=f"{path}::{sid}",
                            name=name, qualified_name="benchmarks.test_speed."
                            + sid.replace("::", "."), kind="function", start_line=line,
                            end_line=line + 1,
                        )
                    )
        finally:
            await engine.dispose()

    asyncio.run(add())


def _bench_file(root: Path, commit: str) -> Path:
    data = json.loads(_BENCH_FIXTURE.read_text())
    data["commit_info"]["id"] = commit
    path = root / "bench.json"
    path.write_text(json.dumps(data, indent=4))
    return path


def _benchmarks(root: Path) -> list:
    async def read() -> list:
        engine = create_engine(f"sqlite+aiosqlite:///{root / '.repowise' / 'wiki.db'}")
        try:
            async with get_session(create_session_factory(engine)) as session:
                return list((await session.execute(select(EvidenceBenchmarkResult))).scalars())
        finally:
            await engine.dispose()

    return asyncio.run(read())


def test_pytest_benchmark_output_is_stored_as_a_benchmark_series(indexed) -> None:
    root, head = indexed
    _index_benchmarks(root)
    result = _add(
        str(_bench_file(root, head)), "--workload", "pytest bench", "--class", "benchmark",
        "--commit", head, "--format", "json",
    )
    assert result.exit_code == 0, result.output
    payload = _json(result)
    assert (payload["input_format"], payload["kind"], payload["matched"]) == (
        "pytest-benchmark", "benchmark", 4,
    )
    assert (payload["skipped"], payload["unlinked"], payload["dirty"]) == ({}, {}, False)
    assert "conversion" not in payload

    (run,), costs = _stored(root)
    assert costs == []
    assert (run.kind, run.workload_class, run.unit, run.tool_name) == (
        "benchmark", "benchmark", None, "pytest-benchmark",
    )
    rows = {r.benchmark_key: r for r in _benchmarks(root)}
    assert {k: r.symbol_id for k, r in rows.items()} == {
        "benchmarks/test_speed.py::test_sum": "benchmarks/test_speed.py::test_sum",
        "benchmarks/test_speed.py::TestCache::test_get":
            "benchmarks/test_speed.py::TestCache::test_get",
        "benchmarks/test_speed.py::test_sized[10]": "benchmarks/test_speed.py::test_sized",
        "benchmarks/test_speed.py::test_sized[20]": "benchmarks/test_speed.py::test_sized",
    }
    get = rows["benchmarks/test_speed.py::TestCache::test_get"]
    stats = json.loads(_BENCH_FIXTURE.read_text())["benchmarks"][1]["stats"]
    assert (get.unit, get.median, get.rounds, get.iterations) == (
        "s", stats["median"], stats["rounds"], stats["iterations"],
    )


def test_criterion_output_is_stored_using_its_sibling_benchmark_id(indexed) -> None:
    root, head = indexed
    fixture = _BENCH_FIXTURE.parent / "criterion/sort/32/new"
    path = root / "renamed-estimates.json"
    path.write_bytes((fixture / "estimates.json").read_bytes())
    path.with_name("benchmark.json").write_bytes((fixture / "benchmark.json").read_bytes())

    result = _add(
        str(path), "--workload", "rust bench", "--class", "benchmark",
        "--commit", head, "--format", "json",
    )
    assert result.exit_code == 0, result.output
    payload = _json(result)
    assert (payload["stored"], payload["input_format"], payload["kind"], payload["rows_written"]) == (
        True, "criterion", "benchmark", 1,
    )
    (row,) = _benchmarks(root)
    assert (row.benchmark_key, row.unit, row.lower_is_better, row.symbol_id) == (
        "sort/32", "ns", True, None,
    )
    point_estimates = json.loads(path.read_bytes())
    assert (row.mean, row.median, row.stddev) == tuple(
        point_estimates[key]["point_estimate"] for key in ("mean", "median", "std_dev")
    )


def test_a_benchmark_function_not_indexed_keeps_its_series(indexed) -> None:
    root, head = indexed
    result = _add(
        str(_bench_file(root, head)), "--workload", "w", "--class", "benchmark",
        "--commit", head, "--format", "json",
    )
    assert result.exit_code == 0, result.output
    assert _json(result)["unlinked"] == {"unknown_file": 4}
    assert {r.symbol_id for r in _benchmarks(root)} == {None}


def test_pytest_benchmark_needs_the_commit_flag_and_cross_checks_it(indexed) -> None:
    root, head = indexed
    path = _bench_file(root, head)
    result = _add(str(path), "--workload", "w", "--class", "benchmark")
    assert result.exit_code == 2
    assert "--commit" in result.stderr and "commit_sha in the file" not in result.stderr

    other = "e" * 40
    result = _add(str(path), "--workload", "w", "--class", "benchmark", "--commit", other)
    assert result.exit_code == 2
    assert f"records commit {head}" in result.stderr
    assert _stored(root) == ([], [])


def test_value_kind_on_a_benchmark_file_says_it_has_no_clock(indexed) -> None:
    root, head = indexed
    result = _add(
        str(_bench_file(root, head)), "--workload", "w", "--class", "benchmark",
        "--commit", head, "--value-kind", "wall",
    )
    assert result.exit_code == 2
    assert "records no clock" in result.stderr
    assert _stored(root) == ([], [])


def test_a_benchmark_never_links_to_a_method_sharing_its_bare_name(indexed) -> None:
    root, head = indexed
    _index_benchmarks(root)
    data = json.loads(_bench_file(root, head).read_text())
    bench = data["benchmarks"][0]
    bench["name"], bench["fullname"] = "test_get", "benchmarks/test_speed.py::test_get"
    data["benchmarks"] = [bench]
    path = root / "bench.json"
    path.write_text(json.dumps(data, indent=4))
    result = _add(
        str(path), "--workload", "w", "--class", "benchmark", "--commit", head, "--format", "json",
    )
    assert result.exit_code == 0, result.output
    assert _json(result)["unlinked"] == {"unknown_symbol": 1}
    assert [r.symbol_id for r in _benchmarks(root)] == [None]


_GO_BENCH = Path(__file__).parents[2] / "fixtures" / "go_bench"


def _go_bench_repo(root: Path) -> str:
    """The Go fixture module committed into *root*, its benchmarks indexed; the new HEAD."""
    import shutil

    import git as gitpython

    shutil.copy(_GO_BENCH / "go.mod", root / "go.mod")
    shutil.copytree(_GO_BENCH / "strs", root / "strs")
    repo = gitpython.Repo(root)
    repo.index.add(["go.mod", "strs/join.go", "strs/join_test.go"])
    head = repo.index.commit("go").hexsha
    repo.close()

    async def add() -> None:
        engine = create_engine(f"sqlite+aiosqlite:///{root / '.repowise' / 'wiki.db'}")
        try:
            async with get_session(create_session_factory(engine)) as session:
                path = "strs/join_test.go"
                session.add(HealthFileMetric(repository_id="r1", file_path=path, code_origin="test"))
                for name, line in (("BenchmarkJoin", 10), ("BenchmarkConcat", 16)):
                    session.add(
                        WikiSymbol(
                            repository_id="r1", file_path=path, symbol_id=f"{path}::{name}",
                            name=name, qualified_name=name, kind="function", start_line=line,
                            end_line=line + 5,
                        )
                    )
        finally:
            await engine.dispose()

    asyncio.run(add())
    return head


def test_go_bench_output_is_stored_with_exact_allocations(indexed) -> None:
    root, _ = indexed
    head = _go_bench_repo(root)
    result = _add(
        str(_GO_BENCH / "bench.txt"), "--workload", "go bench results ./strs",
        "--class", "benchmark", "--commit", head, "--format", "json",
    )
    assert result.exit_code == 0, result.output
    payload = _json(result)
    assert (payload["input_format"], payload["kind"], payload["matched"], payload["unlinked"]) == (
        "go-bench", "benchmark", 3, {},
    )
    rows = {r.benchmark_key: r for r in _benchmarks(root)}
    join = rows["example.com/gobench/strs.BenchmarkJoin"]
    assert (join.symbol_id, join.unit, join.rounds) == ("strs/join_test.go::BenchmarkJoin", "ns", 2)
    assert (join.allocs_per_op, join.bytes_per_op) == (1, 24)
    concat = rows["example.com/gobench/strs.BenchmarkConcat/n=5"]
    assert (concat.symbol_id, concat.allocs_per_op) == ("strs/join_test.go::BenchmarkConcat", 4)


def test_a_red_suites_profile_is_stored_with_its_failed_count(indexed) -> None:
    root, head = indexed
    path = root / "suite.speedscope.json"
    path.write_text(json.dumps({
        "$schema": "https://www.speedscope.app/file-format-schema.json",
        "exporter": "pyinstrument@5.1.3",
        "shared": {"frames": [{"name": "build", "file": str(root / "src" / "app.py"), "line": 1}]},
        "profiles": [{"type": "sampled", "unit": "seconds", "samples": [[0], [0]], "weights": [0.5, 0.5]}],
        "testsFailed": 2,
    }))

    result = _add(str(path), "--workload", "python tests", "--class", "unit_test",
                  "--commit", head, "--format", "json")

    assert result.exit_code == 0, result.output
    assert _json(result)["tests_failed"] == 2
    (run,), _ = _stored(root)
    assert run.tests_failed == 2
    assert "2 tests failed" in _status().stdout


@pytest.mark.parametrize(("unit", "scale"), [("s", 1), ("ms", 1000), ("us", 10**6), ("ns", 10**9)])
def test_speedscope_total_words_convert_both_values_to_seconds(unit, scale) -> None:
    run = {"unit": unit, "profile_count": 4, "longest_profile_span": 3.14 * scale}
    assert evidence_cmd._profile_total_words(9.46 * scale, run) == (
        "9.46 s summed over 4 profiles, the longest 3.14 s"
    )


def test_speedscope_total_words_keep_missing_spans_distinct_from_zero() -> None:
    words = evidence_cmd._profile_total_words
    assert words(10, {"unit": "ms"}) == "10 ms"
    assert words(10, {"unit": "ms", "profile_count": 1, "longest_profile_span": 10}) == "10 ms"
    assert words(10, {"unit": "samples", "profile_count": 2}) == "10 samples"
    run = {"unit": "s", "profile_count": 2, "longest_profile_span": None}
    assert words(10, run) == "10 s summed over 2 profiles"
    assert words(10, {**run, "longest_profile_span": 0}) == "10 s summed over 2 profiles, the longest 0 s"


@pytest.mark.parametrize(("unit", "total", "longest"), [
    ("ms", "0.003", "0.002"), ("us", "0.000003", "0.000002"),
    ("ns", "0.000000003", "0.000000002"),
])
def test_speedscope_short_spans_stay_positive(unit, total, longest) -> None:
    run = {"unit": unit, "profile_count": 2, "longest_profile_span": 2}
    assert evidence_cmd._profile_total_words(3, run) == (
        f"{total} s summed over 2 profiles, the longest {longest} s"
    )


def test_speedscope_repeated_runs_show_average_in_add_and_status(indexed) -> None:
    from repowise.core.evidence.profile_command import merge_repeated_runs

    root, head = indexed
    docs = []
    for seconds in (0.2, 0.4):
        path = _speedscope(root, seconds)
        doc = json.loads(path.read_text())
        doc["profiles"][0].update(startValue=0, endValue=seconds)
        docs.append(doc)
    path.write_text(json.dumps(merge_repeated_runs(docs)))
    added = _add(str(path), "--workload", "average", "--class", "entry_point", "--commit", head)
    assert added.exit_code == 0, added.output
    path.unlink()
    status = _status()
    assert status.exit_code == 0, status.output
    for result in (added, status):
        assert "libraries 0% of 0.30 s" in " ".join(result.output.split())
        assert "summed over" not in result.output
        assert "the longest" not in result.output
    (run,), (cost,) = _stored(root)
    assert run.total_value == pytest.approx(0.3)
    assert cost.total_samples == 4


def test_speedscope_single_profile_wording_and_legacy_status(indexed) -> None:
    root, head = indexed
    path = _speedscope(root, 4)
    doc = json.loads(path.read_text())
    doc["profiles"][0].update(startValue=10, endValue=14)
    path.write_text(json.dumps(doc))
    added = _add(str(path), "--workload", "single", "--class", "entry_point", "--commit", head)
    assert added.exit_code == 0, added.output
    assert "libraries 0% of 4 s;" in " ".join(added.output.split())
    assert "libraries 0% of 4 s." in " ".join(_status().output.split())
    with sqlite3.connect(root / ".repowise" / "wiki.db") as db:
        db.execute("UPDATE evidence_runs SET profile_count = NULL, longest_profile_span = NULL")
    assert "libraries 0% of 4 s." in " ".join(_status().output.split())



def test_speedscope_multi_profile_duration_survives_add_and_status(indexed) -> None:
    root, head = indexed
    path = _speedscope(root, 1)
    doc = json.loads(path.read_text())
    doc["exporter"] = "py-spy"
    doc["profiles"] = [
        {"type": "sampled", "unit": "milliseconds", "samples": [[0]], "weights": [weight],
         "startValue": start, "endValue": start + weight}
        for start, weight in [(1000, 3140), (9000, 2000), (500, 2200), (3000, 2120)]
    ]
    path.write_text(json.dumps(doc))
    args = (str(path), "--workload", "busy", "--class", "entry_point", "--value-kind", "cpu",
            "--commit", head)
    added = _add(*args)
    assert added.exit_code == 0, added.output
    words = "repo code itself 100%, waits 0%, libraries 0% of 9.46 s summed over 4 profiles, the longest 3.14 s"
    assert words in " ".join(added.output.split())
    assert "profiles merged" not in added.output
    assert _json(_add(*args, "--format", "json"))["profiles"] == 1
    (run,), (cost,) = _stored(root)
    assert (run.profile_count, run.longest_profile_span, run.total_value, run.unit) == (4, 3140, 9460, "ms")
    assert (cost.symbol_id, cost.self_value, cost.total_value, cost.total_samples) == (
        "src/app.py::build", 9460, 9460, 4,
    )
    path.unlink()
    status = _status()
    assert status.exit_code == 0, status.output
    assert words in " ".join(status.output.split())

    # Same stacks, weights and commit, but a different declared span.
    doc["profiles"][0]["endValue"] = 4500
    path.write_text(json.dumps(doc))
    changed = _add(*args)
    assert changed.exit_code == 0, changed.output
    assert "the longest 3.50 s" in " ".join(_status().output.split())
    assert len(_stored(root)[0]) == 2



def _speedscope(root: Path, seconds: float, samples: int = 2) -> Path:
    path = root / "app.speedscope.json"
    path.write_text(json.dumps({
        "$schema": "https://www.speedscope.app/file-format-schema.json",
        "exporter": "pyinstrument@5.1.3",
        "shared": {"frames": [{"name": "build", "file": str(root / "src" / "app.py"), "line": 1}]},
        "profiles": [{"type": "sampled", "unit": "seconds", "samples": [[0]] * samples,
                      "weights": [seconds / samples] * samples}],
    }))
    return path


@pytest.mark.parametrize(
    ("seconds", "samples", "warned"),
    [(0.4, 2, "holds 2 samples, fewer than one function needs to rank (30)"),
     (12.0, 2, "holds 2 samples"),
     # A cold start of a second or so is the workload when it holds enough samples.
     (0.9, 300, None)],
)
def test_a_short_entry_point_run_is_stored_with_a_warning(indexed, seconds, samples, warned) -> None:
    root, head = indexed

    result = _add(str(_speedscope(root, seconds, samples)), "--workload", "app update", "--class",
                  "entry_point", "--commit", head)

    assert result.exit_code == 0, result.output
    if warned:
        assert warned in result.output
    else:
        assert "deferred its work" not in result.output
    assert len(_stored(root)[0]) == 1


def test_a_directory_of_junit_reports_is_one_run(indexed) -> None:
    root, head = indexed
    reports = root / "target" / "surefire-reports"
    reports.mkdir(parents=True)
    for name in ("A", "B"):
        (reports / f"TEST-com.acme.{name}Test.xml").write_text(
            f'<testsuite name="com.acme.{name}Test">'
            f'<testcase classname="com.acme.{name}Test" name="works()" time="0.5"/></testsuite>'
        )
    (reports / "com.acme.ATest.txt").write_text("not read")

    result = _add(
        str(reports), "--workload", "maven tests", "--class", "unit_test",
        "--commit", head, "--format", "json",
    )

    assert result.exit_code == 0, result.output
    payload = _json(result)
    assert (payload["input_format"], payload["kind"], payload["entries"]) == ("junit", "test_timing", 2)


def test_a_junit_report_is_unit_test_unless_a_class_is_named(indexed) -> None:
    root, head = indexed
    report = root / "junit.xml"
    report.write_text('<testsuite><testcase classname="tests.test_x" name="test_a" time="0.5"/></testsuite>')

    result = _add(str(report), "--workload", "tests", "--commit", head, "--format", "json")

    assert result.exit_code == 0, result.output
    assert _json(result)["class"] == "unit_test"
    named = _add(str(report), "--workload", "load", "--class", "load_test", "--commit", head,
                 "--format", "json")
    assert _json(named)["class"] == "load_test"
    text = _add(str(report), "--workload", "more tests", "--commit", head)
    assert "repowise evidence tests" in text.stdout + text.stderr


def test_several_profiles_and_a_directory_merge_into_one_tagged_run(
    indexed, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.unit.evidence.test_add import _parent, _worker

    root, head = indexed
    monkeypatch.setenv("CI", "true")
    workers = root / "workers"
    workers.mkdir()
    (workers / "w1.speedscope.json").write_bytes(_worker(root, 6.0))
    (workers / "w2.speedscope.json").write_bytes(_worker(root, 2.0))
    parent = root / "parent.speedscope.json"
    parent.write_bytes(_parent(root))

    result = _add(str(parent), str(workers), "--workload", "app", "--class", "entry_point",
                  "--commit", head, "--format", "json")

    assert result.exit_code == 0, result.output
    payload = _json(result)
    assert (payload["profiles"], payload["conversion"]["total"]) == (3, 12.0)
    assert payload["environment"].endswith("-ci") and "warnings" not in payload
    (run,), _ = _stored(root)
    assert run.environment == payload["environment"]

    text = _add(str(parent), str(workers), "--workload", "app", "--class", "entry_point",
                "--commit", head)
    assert "3 profiles merged into one run" in text.output


def test_a_parent_profile_alone_warns_its_workers_were_not_profiled(indexed) -> None:
    from tests.unit.evidence.test_add import _parent

    root, head = indexed
    parent = root / "parent.speedscope.json"
    parent.write_bytes(_parent(root))

    result = _add(str(parent), "--workload", "app", "--class", "entry_point", "--commit", head)

    assert result.exit_code == 0, result.output
    assert "75% of this run went to starting or waiting on other processes" in result.output


def test_mixed_formats_in_one_run_are_refused_as_json(indexed) -> None:
    from tests.unit.evidence.test_add import _parent

    root, head = indexed
    parent = root / "parent.speedscope.json"
    parent.write_bytes(_parent(root))
    stacks = root / "stacks.txt"
    stacks.write_text(f"build ({root / 'src' / 'app.py'}:1) 5\n")

    result = _add(str(parent), str(stacks), "--workload", "app", "--class", "entry_point",
                  "--commit", head, "--value-kind", "wall", "--format", "json")

    assert result.exit_code == 1, result.output
    assert "different formats" in result.stdout
    assert _stored(root) == ([], [])


def _tests(*args: str):
    return split_runner().invoke(evidence_cmd.evidence_group, ["tests", *args])


def test_tests_lists_the_slowest_tests_of_the_stored_junit_run(indexed) -> None:
    root, head = indexed
    assert _json(_tests("--format", "json"))["status"] == "no_test_timings"
    report = root / "junit.xml"
    report.write_text(
        '<testsuite name="pytest">'
        '<testcase classname="tests.test_app" name="test_fast" time="0.25"/>'
        '<testcase classname="tests.test_app" name="test_slow" time="4.5"/>'
        "</testsuite>"
    )
    added = _add(str(report), "--workload", "pytest", "--class", "unit_test", "--commit", head)
    assert added.exit_code == 0, added.output

    payload = _json(_tests("--format", "json", "--limit", "1"))

    assert payload["status"] == "measured"
    (slowest,) = payload["slow_tests"]
    assert (slowest["test_id"].endswith("::test_slow"), slowest["duration_s"]) == (True, 4.5)
    assert payload["tests_total"] == 2
    assert payload["cost"]["verdict"] == "small_suite"
    table = _tests()
    assert table.exit_code == 0
    # A suite under a minute is one line: no list to read.
    assert table.stdout.strip() == (
        "Tests take 4.8 s in all (2 timed): under a minute, nothing to speed up."
    )


def test_a_capped_junit_run_keeps_its_slowest_tests_and_folds_them_all(indexed) -> None:
    root, head = indexed
    (root / ".repowise" / "config.yaml").write_text("evidence:\n  max_rows_per_run: 1\n")
    report = root / "junit.xml"
    report.write_text(
        '<testsuite name="pytest">'
        '<testcase classname="tests.test_app" name="test_fast" time="2.5"/>'
        '<testcase classname="tests.test_app" name="test_slow" time="45"/>'
        '<testcase classname="tests.test_app" name="test_mid" time="12.5"/>'
        "</testsuite>"
    )
    added = _add(str(report), "--workload", "pytest", "--class", "unit_test", "--commit", head,
                 "--format", "json")
    assert added.exit_code == 0, added.output
    assert _json(added)["truncated"] == 2

    payload = _json(_tests("--format", "json"))

    # The report lists the slow test second; the cap keeps it, not the first.
    assert [t["test_id"].rsplit("::", 1)[1] for t in payload["slow_tests"]] == ["test_slow"]
    suite = payload["suite"]
    assert (suite["tests"], suite["timed"], suite["seconds"]) == (3, 3, 60.0)
    # A minute of tests and no per-test map: the slow list, and what the cap left out.
    assert "2 faster or untimed tests were left out at the per-run cap" in _tests().stdout



@pytest.mark.parametrize("elsewhere", [False, True])
def test_a_vitest_report_below_the_root_lands_on_the_units_test_files(
    indexed, tmp_path_factory: pytest.TempPathFactory, elsewhere: bool
) -> None:
    from repowise.core.persistence.models import EvidenceTestTiming

    root, head = indexed
    # The run may come from another checkout of the repository (--checkout-root).
    checkout = tmp_path_factory.mktemp("checkout") if elsewhere else root

    async def index_test_file() -> None:
        engine = create_engine(f"sqlite+aiosqlite:///{root / '.repowise' / 'wiki.db'}")
        try:
            async with get_session(create_session_factory(engine)) as session:
                session.add(HealthFileMetric(repository_id="r1", file_path="web/src/cart.test.ts",
                                             code_origin="test"))
        finally:
            await engine.dispose()

    asyncio.run(index_test_file())
    # Vitest ran in web/ and names its files from there.
    (checkout / "web").mkdir()
    (checkout / "web" / "junit.xml").write_text(
        '<testsuites><testsuite name="src/cart.test.ts">'
        '<testcase classname="src/cart.test.ts" name="cart &gt; adds" time="0.5"/></testsuite></testsuites>'
    )

    where = ["--checkout-root", str(checkout)] if elsewhere else []
    result = _add(str(checkout / "web" / "junit.xml"), "--workload", "web: vitest tests", "--class",
                  "unit_test", "--commit", head, *where)

    assert result.exit_code == 0, result.output

    async def stored() -> list:
        engine = create_engine(f"sqlite+aiosqlite:///{root / '.repowise' / 'wiki.db'}")
        try:
            async with get_session(create_session_factory(engine)) as session:
                return list((await session.execute(select(EvidenceTestTiming))).scalars())
        finally:
            await engine.dispose()

    (row,) = asyncio.run(stored())
    assert (row.test_id, row.test_file) == ("web/src/cart.test.ts::cart > adds", "web/src/cart.test.ts")


_NO_MAP = {"verdict": "no_test_map", "seconds": 90.0, "timed": 4,
           "concentration": {"tests": 1, "share": 0.5}, "clusters": [],
           "command": "pytest --cov --cov-context=test"}


def test_tests_leads_with_the_first_group_what_it_costs_and_its_fixture() -> None:
    cluster = {
        "files": ["src/db.py", "src/store.py"], "files_total": 4, "tests": 29,
        "mean_s": 1.44, "others_mean_s": 0.09, "excess_s": 39.2, "share": 0.55,
        "slowest": [{"test_id": "tests/unit/test_add.py::test_a", "duration_s": 3.73}],
        "fixture": {"name": "indexed", "file_path": "tests/unit/test_add.py", "line": 48,
                    "tests": 15, "others": 0},
        "within": {"files": ["src/plugins.py"], "files_total": 1, "tests": 161},
    }
    histogram = [{"le": le, "tests": n, "seconds": 0.0}
                 for le, n in zip([0.001, 0.01, 0.1, 1.0, 10.0, 100.0, None], [0, 0, 311, 39, 22, 0, 0], strict=True)]
    payload = {
        "runs": [], "tests_total": 372, "slow_tests": [],
        "suite": {"timed": 372, "seconds": 71.0, "histogram": histogram},
        "cost": {"verdict": "clusters", "seconds": 71.0, "timed": 372,
                 "concentration": {"tests": 37, "share": 0.735}, "clusters": [cluster], "command": None},
    }

    lines = evidence_cmd._tests_lines(payload)

    assert lines[0] == (
        "[bold]Start with the 29 tests that run src/db.py and 3 more files[/bold]: they take "
        "39.2 s more than the rest's pace (55% of the suite), 15 of them through fixture "
        "[cyan]indexed[/cyan] (tests/unit/test_add.py:48)."
    )
    assert lines[1] == (
        "Tests take 71.0 s (372 timed); the slowest 37 take 74% of it. "
        "[dim]By duration: 311 at 10-100 ms, 39 at 0.1-1 s, 22 at 1-10 s.[/dim]"
    )
    text = "\n".join(lines)
    assert "29 tests at 1.44 s each vs 0.09 s: +39.2 s (55%)" in text
    assert "run: src/db.py, src/store.py and 2 more files" in text
    assert "inside the 161 tests that run src/plugins.py" in text
    assert "asked for by 15 of them and no other timed test" in text
    assert "slowest: test_add.py::test_a 3.73 s" in text


def test_tests_without_a_map_says_how_to_record_one() -> None:
    payload = {"runs": [], "tests_total": 4, "slow_tests": [], "suite": None, "cost": _NO_MAP}

    text = " ".join(evidence_cmd._tests_lines(payload))

    assert "Tests take 90.0 s (4 timed); the slowest 1 take 50% of it." in text
    assert "record a per-test coverage map: [cyan]pytest --cov --cov-context=test[/cyan]" in text


def test_tests_with_no_group_worth_a_list_is_one_line() -> None:
    payload = {"runs": [], "tests_total": 4, "slow_tests": [{"test_id": "t", "duration_s": 30.0}],
               "cost": {**_NO_MAP, "verdict": "small_excess", "command": None}}

    assert evidence_cmd._tests_lines(payload) == [
        "Tests take 90.0 s (4 timed), spread evenly: no group of tests runs 5 s over the rest."
    ]


def test_tests_says_how_many_the_cap_left_out_without_a_fold() -> None:
    run = {"workload": "pytest", "freshness": "current", "commit_sha": "a" * 40,
           "units": {"truncated": 7}}
    payload = {
        "runs": [run], "tests_total": 2, "slow_tests": [], "suite": None, "cost": _NO_MAP,
    }

    text = " ".join(evidence_cmd._tests_lines(payload))

    assert "7 faster or untimed tests were left out at the per-run cap." in text


def test_tests_names_a_suite_total_over_several_workloads_as_a_sum() -> None:
    def run(name: str) -> dict:
        return {"workload": name, "freshness": "current", "commit_sha": "a" * 40,
                "units": {"truncated": 1}}

    payload = {
        "runs": [run("pytest"), run("vitest")], "tests_total": 2, "slow_tests": [],
        "suite": {"timed": 4, "seconds": 9.0, "histogram": []}, "cost": _NO_MAP,
    }

    text = " ".join(evidence_cmd._tests_lines(payload))

    assert "the 4 timed tests take 9.0s, summed over 2 workloads." in text


_PRODUCTION = Path(__file__).parents[1] / "evidence" / "fixtures" / "production"


def test_a_statement_export_is_stored_as_production_with_no_class(indexed) -> None:
    root, _head = indexed
    csv = root / "statements.csv"
    csv.write_bytes((_PRODUCTION / "pg_stat_statements.csv").read_bytes())

    result = _add(str(csv), "--workload", "prod db")

    assert result.exit_code == 0, (result.output, result.exception)
    assert "in production" in result.stderr + result.stdout
    assert "unknown deployed commit" in result.stderr + result.stdout
    (run,), _ = _stored(root)
    # Production ran where users are, not on the machine adding the file.
    assert (run.kind, run.workload_class, run.environment) == (
        "statement_stats", "production", "production",
    )


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--class", "production"], "never from --class"),
        (["--class", "load_test"], "production by what it measures"),
    ],
)
def test_a_production_file_refuses_a_typed_class_in_one_line(indexed, args, message) -> None:
    root, _head = indexed
    path = root / "statements.json"
    path.write_bytes((_PRODUCTION / "statement_stats.json").read_bytes())

    result = _add(str(path), "--workload", "prod db", *args)

    assert result.exit_code == 2
    error = [line for line in result.stderr.splitlines() if line.startswith("Error")]
    assert len(error) == 1 and message in error[0]


def test_a_profile_still_needs_its_class(indexed) -> None:
    root, head = indexed
    result = _add(str(_write(root)), "--workload", "w", "--commit", head)
    assert result.exit_code == 2
    assert "name the workload class" in result.stderr
    assert _stored(root) == ([], [])


def test_add_and_status_compare_a_run_with_its_band(indexed) -> None:
    import git as gitpython

    root, _ = indexed
    base = _go_bench_repo(root)
    text = (_GO_BENCH / "bench.txt").read_text()
    workload = ("--workload", "go bench results ./strs", "--class", "benchmark")
    for i, ns in enumerate(("50.75", "50.80", "50.70")):
        path = root / f"band{i}.txt"
        path.write_text(text.replace("50.75 ns/op", f"{ns} ns/op"))
        result = _add(str(path), *workload, "--commit", base, "--format", "json")
        assert result.exit_code == 0, result.output
        # Runs of one commit have no earlier run to compare with.
        assert "compare" not in _json(result)
    repo = gitpython.Repo(root)
    head = repo.index.commit("strs: join twice").hexsha
    repo.close()
    slow = root / "slow.txt"
    slow.write_text(text.replace("56.20 ns/op", "156.2 ns/op").replace("50.75 ns/op", "150.7 ns/op"))

    added = _add(str(slow), *workload, "--commit", head, "--format", "json")

    assert added.exit_code == 0, added.output
    compared = _json(added)["compare"]
    assert (compared["verdict"], compared["band_runs"], compared["head_commit"]) == (
        "slower", 3, head,
    )
    assert compared["slower"][0]["name"] == "example.com/gobench/strs.BenchmarkJoin"
    assert compared["cause"]["commits_in_range"] == 1
    status = _json(_status("--compare", "--format", "json"))
    assert [c["verdict"] for c in status["compare"]] == ["slower"]
    assert "BenchmarkJoin 2.87x" in _status("--compare").stdout
    assert "compare" not in _json(_status("--format", "json"))


def test_a_run_that_ranks_nothing_is_stored_and_says_why_in_add_and_status(indexed) -> None:
    root, head = indexed
    args = ("--class", "entry_point", "--commit", head)
    # Library-bound: no frame in repo code, once refused as "nothing matched".
    library = _write(root, repo_self=0, waits=0, libraries=90, explained=0,
                     skipped={"outside_repo": 12}, symbols=[])
    added = _add(str(library), "--workload", "client", *args)
    assert added.exit_code == 0, added.output
    # Every entry outside the checkout: no repo code called the libraries.
    assert "Ranks no function: no sampled frame is in repo code (repo code itself 0%, waits 0%, " \
        "libraries 90%), so no function ranks." in " ".join(added.output.split())
    # Too short: the one function holds 12 samples, under the floor of 30.
    short = _write(root, symbols=[{"path": "src/app.py", "function": "build", "line": 1,
                                   "self": 12, "total": 20}])
    assert _add(str(short), "--workload", "short", *args).exit_code == 0

    workloads = {w["workload"]: w for w in _json(_status("--format", "json"))["workloads"]}
    assert workloads["client"]["unranked"].startswith("no sampled frame is in repo code")
    assert "py-spy record --subprocesses" in workloads["client"]["unranked"]
    assert workloads["short"]["unranked"] == (
        "100 samples, too few to rank any function (the costliest holds 12, ranking needs "
        ">= 30): profile a longer run or repeat the workload"
    )
    table = " ".join(_status().stdout.split())
    assert "Ranks no function: 100 samples, too few to rank any function" in table

    # A run that ranks keeps its entry as it was.
    _add(str(_write(root)), "--workload", "cli build", *args)
    workloads = {w["workload"]: w for w in _json(_status("--format", "json"))["workloads"]}
    assert "unranked" not in workloads["cli build"]


class _Printed:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def print(self, text: str) -> None:
        self.lines.append(text)


def _short_run_warning(cls="entry_point", kind="wall", ranks=False, **summary) -> list[str]:
    out = _Printed()
    evidence_cmd._warn_short_run(
        out, cls, kind, {"unit": "s", "total": 1.8, **summary}, min_samples=30, ranks=ranks
    )
    return out.lines


def test_a_cold_start_run_with_enough_samples_gets_no_short_run_warning() -> None:
    # `hermes status`: 1.6 s and 149 samples is the workload, not a run that did nothing.
    assert _short_run_warning(samples=149) == []
    # Fewer samples than one function needs to rank: no share in it can be trusted.
    (line,) = _short_run_warning(samples=12)
    assert "holds 12 samples, fewer than one function needs to rank (30)" in line
    assert "printed its usage" in line
    # `hermes --version`: 22 timed samples, most of them long waits, and the
    # function owning the waits ranks: the run measured something.
    assert _short_run_warning(samples=22, ranks=True) == []
    # A wall-clock run that counted no samples falls back to its length.
    (line,) = _short_run_warning(samples=None)
    assert "covers 1.8 s" in line
    assert _short_run_warning(samples=None, total=4.0) == []
    assert _short_run_warning(samples=None, kind="cpu") == []
    assert _short_run_warning("unit_test", samples=3) == []


def test_the_conversion_line_names_idle_threads_only_when_some_idled() -> None:
    from rich.console import Console

    from repowise.cli.commands.evidence_cmd import _report_conversion

    base = {"total": 10.0, "unit": "s", "skip_rate": 0.0, "skipped_share_by_reason": {},
            "repo_self_share": 0.01, "wait_share": 0.0, "library_share": 0.23}
    for summary, shown in (({**base, "idle_share": 0.75}, True), (base, False)):
        console = Console(record=True, width=200)
        _report_conversion(console, "speedscope", summary, 1)
        assert ("idle threads left out: 75% of the time recorded" in console.export_text()) is shown
    # dotnet-trace's thread time says how much of it ran managed code.
    console = Console(record=True, width=200)
    _report_conversion(console, "speedscope", {**base, "managed_share": 0.4}, 1)
    assert "libraries 23%, managed code running 40% of 10 s;" in console.export_text()


def test_the_conversion_line_names_unowned_libraries_and_leaves_vendored_files_out() -> None:
    from rich.console import Console

    from repowise.cli.commands.evidence_cmd import _report_conversion

    def line(**summary) -> str:
        base = {"total": 4_872_021.0, "unit": "us", "repo_self_share": 0.17,
                "wait_share": 0.0, "library_share": 0.73}
        console = Console(record=True, width=400)
        _report_conversion(console, "cpuprofile", {**base, **summary}, 1)
        return console.export_text().strip()

    # Prisma's `contract emit`: prettier resumed after an await, node_modules in the checkout.
    assert line(
        skip_rate=0.96,
        skipped_share_by_reason={"vendored": 0.95, "not_indexed": 0.006, "no_span": 0.004},
        unowned_libraries={"prettier": 0.48},
    ) == (
        "Converted cpuprofile: repo code itself 17%, waits 0%, libraries 73% of 4,872,021 us; "
        "prettier 48% of the run, with no repo function on its stacks; 20% of repo frame time "
        "skipped (not_indexed 12%, no_span 8%), vendored files under the checkout left out "
        "(charged to their callers)."
    )
    assert line(
        skip_rate=1.0, skipped_share_by_reason={"vendored": 0.9, "generated": 0.1},
        unowned_libraries={"prettier": 0.48, "typescript": 0.12},
    ).endswith(
        "prettier 48%, typescript 12% of the run, with no repo function on their stacks; almost all "
        "frame time under the checkout is in vendored and generated files (charged to their callers)."
    )
    # Generated files alone, and a remainder under the shares' rounding.
    assert line(skip_rate=0.6, skipped_share_by_reason={"generated": 0.5, "no_span": 0.1}).endswith(
        "20% of repo frame time skipped (no_span 20%), generated files under the checkout left out "
        "(charged to their callers)."
    )
    assert line(skip_rate=1.0, skipped_share_by_reason={"vendored": 0.9999, "no_span": 0.0001}).endswith(
        "almost all frame time under the checkout is in vendored files (charged to their callers)."
    )
    # A run with neither reads as before.
    assert line(skip_rate=0.25, skipped_share_by_reason={"no_span": 0.25}).endswith(
        "libraries 73% of 4,872,021 us; 25% of repo frame time skipped (no_span 25%)."
    )
    # Compiler-made JVM frames (bridges, accessors) are named apart without saying "files".
    out = line(skip_rate=0.12, skipped_share_by_reason={"compiler_made": 0.12})
    assert "compiler-made bridge and accessor methods charged to their callers" in out
    assert "generated files" not in out
    assert "files" not in out.split("skipped", 1)[1]


def test_runtime_root_reads_a_containers_profile_against_the_checkout(indexed) -> None:
    root, head = indexed
    profile = root / "prof.speedscope.json"
    profile.write_text(json.dumps({
        "$schema": "https://www.speedscope.app/file-format-schema.json",
        "exporter": "pyinstrument@5.1.3",
        "shared": {"frames": [{"name": "build", "file": "/app/src/app.py", "line": 1}]},
        "profiles": [{"type": "sampled", "unit": "seconds", "samples": [[0]] * 40,
                      "weights": [0.1] * 40}],
    }))
    args = (str(profile), "--workload", "app", "--class", "entry_point", "--commit", head,
            "--format", "json")

    added = _add(*args, "--runtime-root", "/app")
    assert added.exit_code == 0, added.output
    assert _json(added)["matched"] == 1

    relative = _add(*args, "--runtime-root", "app")
    assert relative.exit_code == 2
    assert "--runtime-root" in relative.stderr and "absolute" in relative.stderr


def _otlp_resource(service: str, version: str | None = None) -> dict:
    trace = 'Traceback (most recent call last):\n  File "/app/src/app.py", line 1, in build\nKeyError: 1\n'
    event = {"name": "exception", "timeUnixNano": "1765000000000000000", "attributes": [
        {"key": "exception.type", "value": {"stringValue": "KeyError"}},
        {"key": "exception.stacktrace", "value": {"stringValue": trace}},
    ]}
    attributes = [{"key": "service.name", "value": {"stringValue": service}}]
    if version is not None:
        attributes.append({"key": "service.version", "value": {"stringValue": version}})
    span = {"traceId": "t", "spanId": "s", "startTimeUnixNano": "1765000000000000000",
            "endTimeUnixNano": "1765000001000000000", "events": [event]}
    return {"resource": {"attributes": attributes}, "scopeSpans": [{"spans": [span]}]}


def _otlp(root: Path, *resources: dict) -> Path:
    path = root / "traces.json"
    path.write_text(json.dumps({"resourceSpans": list(resources)}))
    return path


def test_add_error_file_takes_no_class_and_stores_as_production(indexed) -> None:
    root, _ = indexed
    path = _otlp(root, _otlp_resource("api"))
    result = _add(str(path), "--workload", "otel:api", "--format", "json")
    payload = _json(result)
    assert payload["stored"] is True and payload["class"] == "production"
    assert payload["input_format"] == "otlp-json" and payload["environment"] == "production"
    assert payload["samples_checked"] == 0
    assert payload["unlinked"] == {"release_unknown": 1}


def test_an_error_file_naming_one_service_needs_no_workload(indexed) -> None:
    root, head = indexed
    path = _otlp(root, _otlp_resource("api", version=head))

    result = _add(str(path), "--runtime-root", "/app")

    assert result.exit_code == 0, (result.output, result.exception)
    (run,), _ = _stored(root)
    assert run.workload_name == "otel:api"
    out = " ".join((result.stdout + result.stderr).split())
    # A window spans deploys: each sample is checked at its own release, never "unknown".
    # This index records no commit, so the sample is refused (index_commit_unknown), not checked.
    assert "0 samples checked at their own release." in out
    assert "unknown deployed commit" not in out


def test_an_error_runs_stored_line_counts_samples_checked_and_with_no_release() -> None:
    summary = {"samples_checked": 3, "unlinked": {"release_unknown": 2, "no_app_frame": 1}}
    assert evidence_cmd._stored_at(summary) == (
        "stored; 3 samples checked at their own release, 2 with none (release_unknown)"
    )
    one = {"samples_checked": 1, "unlinked": {}}
    assert evidence_cmd._stored_at(one) == "stored; 1 sample checked at their own release"
    # Every other kind keeps its words.
    assert evidence_cmd._stored_at({"commit_sha": None}) == "stored at an unknown deployed commit"
    assert evidence_cmd._stored_at({"commit_sha": "a" * 40}) == f"stored at {'a' * 12}"


def test_an_error_sample_with_no_release_is_counted_as_release_unknown(indexed) -> None:
    root, _ = indexed
    path = _otlp(root, _otlp_resource("api", version="v1.2"))

    result = _add(str(path), "--runtime-root", "/app")

    assert result.exit_code == 0, (result.output, result.exception)
    out = " ".join((result.stdout + result.stderr).split())
    assert "0 samples checked at their own release, 1 with none (release_unknown)." in out


def test_an_error_sample_at_a_release_git_cannot_read_is_never_counted_as_checked(indexed) -> None:
    root, _ = indexed
    path = _otlp(root, _otlp_resource("api", version="f" * 40))

    result = _add(str(path), "--runtime-root", "/app")

    assert result.exit_code == 0, (result.output, result.exception)
    out = " ".join((result.stdout + result.stderr).split())
    assert "0 samples checked at their own release." in out
    assert "git cannot read that commit here" in out


def test_an_error_file_naming_several_services_still_needs_a_workload(indexed) -> None:
    root, _ = indexed
    path = _otlp(root, _otlp_resource("api"), _otlp_resource("web"))

    result = _add(str(path))

    assert result.exit_code != 0
    out = " ".join((result.stdout + result.stderr).split())
    assert "otel:api, otel:web" in out and "--workload" in out
    assert _stored(root) == ([], [])


def test_a_profile_still_needs_a_workload(indexed) -> None:
    root, head = indexed

    result = _add(str(_write(root)), "--class", "entry_point", "--commit", head)

    assert result.exit_code == 2
    assert "Missing option '--workload'." in result.stderr
    assert _stored(root) == ([], [])



def test_an_error_workload_past_the_cap_says_how_to_raise_it(indexed) -> None:
    root, _ = indexed
    (root / ".repowise" / "config.yaml").write_text("evidence:\n  errors:\n    max_workloads: 1\n")
    window = {"start": "2026-12-05T00:00:00+00:00", "end": "2026-12-06T00:00:00+00:00"}
    path = root / "errors.json"
    path.write_text(
        json.dumps(
            {"format": "repowise-evidence-v1", "kind": "error_event", "window": window, "errors": []}
        )
    )
    assert _add(str(path), "--workload", "a").exit_code == 0

    refused = _add(str(path), "--workload", "b")
    assert refused.exit_code == 1, refused.output
    assert "max_workloads" in refused.output
    assert "No entry matched" not in refused.output
    json_result = _add(str(path), "--workload", "b", "--format", "json")
    assert json_result.exit_code == 1
    as_json = _json(json_result)
    assert (as_json["stored"], as_json["reason"]) == (False, "max_workloads")
    assert set(as_json) == {"kind", "workload", "environment", "stored", "reason", "remedy"}


@pytest.mark.parametrize(
    ("args", "reason", "message"),
    [
        (["--workload", "w", "--commit", "b" * 40], "missing_class", "add --class with one of"),
        (["--workload", "w", "--class", "entry_point"], "missing_commit",
         "--commit $(git rev-parse HEAD)"),
        (["--workload", "w", "--class", "entry_point", "--commit", "abc"], "invalid_commit",
         "40- or 64-character"),
        (["--workload", "w", "--class", "smoke"], "invalid_class", "is not one of"),
        (["--workload", "w", "--class", "entry_point", "--measured-at", "noon"],
         "invalid_measured_at", "2026-12-05T09:00:00Z"),
    ],
)
def test_a_refused_option_records_why(indexed, instrumented, args, reason, message) -> None:
    root, _head = indexed
    result, event = instrumented(evidence_cmd.evidence_group, ["add", str(_write(root)), *args])
    assert result.exit_code == 2
    assert message in result.stderr
    assert event["status"] == "usage_error" and event["error_type"] == "BadParameter"
    assert event["extra"] == {"failure_reason": reason}


def test_a_missing_file_records_why(indexed, instrumented) -> None:
    root, _head = indexed
    result, event = instrumented(
        evidence_cmd.evidence_group,
        ["add", str(root / "nope.json"), "--workload", "w", "--class", "entry_point"],
    )
    assert result.exit_code == 2
    assert event["extra"] == {"failure_reason": "unreadable_file"}


def test_a_run_nothing_matched_records_why(indexed, instrumented) -> None:
    root, head = indexed
    path = _write(root, symbols=[{"path": "src/app.py", "function": "gone", "total": 3}])
    result, event = instrumented(
        evidence_cmd.evidence_group,
        ["add", str(path), "--workload", "w", "--class", "entry_point", "--commit", head],
    )
    assert result.exit_code == 1
    assert event["status"] == "error" and event["error_type"] == "Exit"
    assert event["extra"]["failure_reason"] in ("nothing_matched", "mostly_unmapped")


def test_a_refused_file_records_its_refusal_code(indexed, instrumented) -> None:
    root, head = indexed
    path = root / "bad.json"
    path.write_text(json.dumps({"format": "repowise-evidence-v1", "kind": "profile"}))
    result, event = instrumented(
        evidence_cmd.evidence_group,
        ["add", str(path), "--workload", "w", "--class", "entry_point", "--commit", head,
         "--format", "json"],
    )
    assert result.exit_code == 1
    assert json.loads(result.stdout)["error"] == "invalid_evidence"
    assert event["extra"] == {"failure_reason": "invalid_evidence"}
