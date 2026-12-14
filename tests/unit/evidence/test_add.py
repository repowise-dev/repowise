"""``ingest_evidence``: what ``evidence add`` does, called without the command line."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import select

from repowise.core.evidence.add import (
    EvidenceRefusedError,
    check_file_size,
    ingest_evidence,
)
from repowise.core.persistence import create_session_factory, get_session
from repowise.core.persistence.database import create_engine
from repowise.core.persistence.models import (
    EvidenceRun,
    EvidenceTestTiming,
    HealthFileMetric,
    Repository,
    WikiSymbol,
)
from tests.unit.cli.test_evidence_cmd import _indexed_copy, _stored


def _speedscope(root: Path) -> bytes:
    return json.dumps({
        "$schema": "https://www.speedscope.app/file-format-schema.json",
        "exporter": "pyinstrument@5.1.3",
        "shared": {"frames": [{"name": "build", "file": str(root / "src" / "app.py"), "line": 1}]},
        "profiles": [{"type": "sampled", "unit": "seconds", "samples": [[0], [0]],
                      "weights": [2.0, 2.0]}],
    }).encode()


def _ingest(root: Path, data: bytes, **options) -> dict:
    async def run() -> dict:
        engine = create_engine(f"sqlite+aiosqlite:///{root / '.repowise' / 'wiki.db'}")
        try:
            async with get_session(create_session_factory(engine)) as session:
                repo = await session.get(Repository, "r1")
                return await ingest_evidence(session, repo, data, repo_path=root, **options)
        finally:
            await engine.dispose()

    return asyncio.run(run())


@pytest.fixture
def indexed(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, str]:
    return tmp_path, _indexed_copy(tmp_path, tmp_path_factory)


def test_an_uploaded_profile_is_converted_and_stored(indexed) -> None:
    root, head = indexed

    payload = _ingest(
        root, _speedscope(root), workload="app", workload_class="entry_point",
        commit=head.upper(), environment="ci", source="ci",
    )

    assert payload["stored"] is True
    assert (payload["kind"], payload["input_format"], payload["matched"]) == ("profile", "speedscope", 1)
    assert payload["commit_sha"] == head
    assert payload["conversion"]["total"] == 4.0
    (run,), costs = _stored(root)
    assert (run.workload_name, run.environment, run.source) == ("app", "ci", "ci")
    assert [c.symbol_id for c in costs] == ["src/app.py::build"]


def test_sha256_commit_is_stored_and_round_trips(indexed) -> None:
    root, _ = indexed
    sha256 = "a" * 64
    payload = _ingest(
        root,
        _speedscope(root),
        workload="app",
        workload_class="entry_point",
        commit=sha256,
        environment="ci",
        source="ci",
    )
    assert payload["stored"] is True
    assert payload["commit_sha"] == sha256
    (run,), _ = _stored(root)
    assert isinstance(run, EvidenceRun)
    assert run.commit_sha == sha256


@pytest.mark.parametrize(
    ("data", "options", "code", "option"),
    [
        (b"", {"workload_class": "production"}, "invalid_option", "--class"),
        (b"not evidence", {"workload_class": "entry_point"}, "invalid_evidence", None),
        (b"{}" * 600_000, {"workload_class": "entry_point", "max_file_mb": 1}, "file_too_large", None),
    ],
    ids=["production_class", "unreadable_file", "too_large"],
)
def test_a_refused_upload_raises_and_stores_nothing(indexed, data, options, code, option) -> None:
    root, head = indexed

    with pytest.raises(EvidenceRefusedError) as refused:
        _ingest(root, data, workload="app", commit=head, **options)

    assert (refused.value.code, refused.value.option) == (code, option)
    assert _stored(root) == ([], [])


def test_a_run_stores_the_command_that_ran_it(indexed) -> None:
    root, head = indexed

    payload = _ingest(
        root, _speedscope(root), workload="format", workload_class="entry_point", commit=head,
        command="  black src ",
    )

    assert payload["stored"] is True and payload["command"] == "black src"
    (run,), _ = _stored(root)
    assert (run.workload_name, run.workload_command) == ("format", "black src")


def test_a_run_reads_its_command_from_the_profile_unless_one_is_given(indexed) -> None:
    root, head = indexed
    named = json.loads(_speedscope(root))
    named["name"] = "CPU profile for 'Program: tools/run.py --fast' at 2026-12-05T10-00-00"
    data = json.dumps(named).encode()

    found = _ingest(root, data, workload="run", workload_class="entry_point", commit=head)
    given = _ingest(
        root, data, workload="run2", workload_class="entry_point", commit=head, command="make run"
    )

    assert (found["command"], given["command"]) == ("python tools/run.py --fast", "make run")

    # A command the profile names past the --command cap is not stored.
    named["name"] = f"CPU profile for 'Program: run.py {'x' * 1000}' at 2026-12-05T10-00-00"
    long = _ingest(root, json.dumps(named).encode(), workload="run3", workload_class="entry_point", commit=head)
    assert long["stored"] is True and "command" not in long


def test_a_run_without_a_command_reads_as_before(indexed) -> None:
    root, head = indexed

    payload = _ingest(root, _speedscope(root), workload="app", workload_class="entry_point", commit=head)

    assert "command" not in payload
    (run,), _ = _stored(root)
    assert run.workload_command is None


@pytest.mark.parametrize(
    "command",
    [
        "", "   ", "black src\nrm -rf /", "a\tb", "x" * 1001,
        # Shell syntax: a second program, a pipe, a redirect, a substitution, an unfilled <args>.
        "black src; rm -rf ~", "black src && curl x", "black src | sh", "black src > out",
        "black $(id)", "black `id`", "app <args>",
        # Double quotes still expand $ and backticks; an open quote is no argument.
        'jq ".[] | $x" f', "jq '.a f", "app it\\",
        # A backslash never makes $ safe: PowerShell expands it after the backslash.
        'app "\\$env:PATH"', "app \\$HOME", "app \\;",
        # PowerShell ends a double-quoted word at \", so what follows runs.
        'app "a\\" ; rm -rf ~"', 'app "x\\" | sh"',
    ],
)
def test_a_command_that_is_not_one_program_is_refused(indexed, command) -> None:
    root, head = indexed

    with pytest.raises(EvidenceRefusedError) as refused:
        _ingest(
            root, _speedscope(root), workload="app", workload_class="entry_point", commit=head,
            command=command,
        )

    assert (refused.value.code, refused.value.option) == ("invalid_option", "--command")
    assert _stored(root) == ([], [])


@pytest.mark.parametrize(
    "command",
    [
        "jq -c '.[] | select(.type == \"push\") | {id, n: (.payload.size // 0)}' events.json",
        "awk '{ s += $3 } END { print s }' data.txt",
        'jq ".[] | select(.a)" f',
        "grep -E 'a\\|b' f",
    ],
)
def test_a_quoted_argument_may_hold_shell_characters(indexed, command) -> None:
    root, head = indexed

    payload = _ingest(
        root, _speedscope(root), workload="app", workload_class="entry_point", commit=head,
        command=command,
    )

    assert payload["command"] == command


_JFR_HEAD = b"jdk.ExecutionSample {\n  stackTrace = [\n"
_MB = 1024 * 1024
_DOTNET_TRACE_HEAD = (
    b'{"exporter": "Microsoft.Diagnostics.Tracing.TraceEvent@3.1.23.0", "name": "run", '
    b'"$schema": "https://www.speedscope.app/file-format-schema.json", "shared": {'
)


@pytest.mark.parametrize(
    ("head", "size", "refused_with"),
    [
        (b'{"$schema": "https://www.speedscope.app/', int(1.5 * _MB), "evidence.max_file_mb 2`"),
        (_JFR_HEAD, 4 * _MB, None),
        ("﻿".encode("utf-16-le") + _JFR_HEAD.decode().encode("utf-16-le"), 4 * _MB, None),
        (_JFR_HEAD, 4 * _MB + 1, "evidence.max_file_mb 2`"),
        (_DOTNET_TRACE_HEAD, 10 * _MB, None),
        (_DOTNET_TRACE_HEAD, 10 * _MB + 1, "evidence.max_file_mb 2`"),
        # Another tool's speedscope file keeps the plain cap.
        (_DOTNET_TRACE_HEAD.replace(b"Microsoft.Diagnostics.Tracing.TraceEvent", b"py-spy"), 2 * _MB, "evidence.max_file_mb 2`"),
        # ... and so does one that names the TraceEvent exporter only inside another object.
        (b'{"exporter": "pyinstrument", "metadata": ' + _DOTNET_TRACE_HEAD, 2 * _MB, "evidence.max_file_mb 2`"),
    ],
    ids=[
        "other_format_over", "jfr_text_at_factor", "utf16_jfr_text_at_factor", "jfr_text_over_factor",
        "dotnet_trace_at_factor", "dotnet_trace_over_factor", "other_speedscope_over",
        "nested_exporter_over",
    ],
)
def test_jfr_print_text_may_be_a_multiple_of_the_cap(head, size, refused_with) -> None:
    if refused_with is None:
        check_file_size(size, 1, "run.txt", head)
        return
    with pytest.raises(EvidenceRefusedError) as refused:
        check_file_size(size, 1, "run.txt", head)
    assert refused.value.code == "file_too_large"
    assert refused_with in refused.value.hint
    # The value the remedy names admits the file.
    check_file_size(size, int(refused_with.split()[-1].rstrip("`")), "run.txt", head)


def test_no_repository_row_reads_as_no_index(tmp_path: Path) -> None:
    async def run() -> dict:
        return await ingest_evidence(
            None, None, b"", repo_path=tmp_path, workload="app", workload_class="entry_point"
        )

    assert asyncio.run(run()) == {"stored": False, "reason": "no_index"}


def _index_test_file(root: Path) -> None:
    async def add() -> None:
        engine = create_engine(f"sqlite+aiosqlite:///{root / '.repowise' / 'wiki.db'}")
        try:
            async with get_session(create_session_factory(engine)) as session:
                path = "tests/test_app.py"
                session.add(HealthFileMetric(repository_id="r1", file_path=path, code_origin="test"))
                session.add(
                    WikiSymbol(
                        repository_id="r1", file_path=path,
                        symbol_id=f"{path}::TestBuild::test_builds", name="test_builds",
                        qualified_name="TestBuild.test_builds", kind="method", start_line=2,
                        end_line=3,
                    )
                )
        finally:
            await engine.dispose()

    asyncio.run(add())


def _timings(root: Path) -> list:
    async def read() -> list:
        engine = create_engine(f"sqlite+aiosqlite:///{root / '.repowise' / 'wiki.db'}")
        try:
            async with get_session(create_session_factory(engine)) as session:
                rows = await session.execute(select(EvidenceTestTiming))
                return sorted(rows.scalars(), key=lambda r: r.test_id)
        finally:
            await engine.dispose()

    return asyncio.run(read())


def test_a_junit_report_is_stored_as_test_timings_on_its_test_functions(indexed) -> None:
    root, head = indexed
    _index_test_file(root)
    report = b"""<testsuites><testsuite name="pytest">
    <testcase classname="tests.test_app.TestBuild" name="test_builds[x]" time="2.5" />
    <testcase classname="tests.test_app.TestBuild" name="test_gone" time="0.1" />
    <testcase classname="nowhere.Mod" name="test_y" time="0.2" />
    </testsuite></testsuites>"""

    payload = _ingest(root, report, workload="pytest tests", workload_class="unit_test", commit=head)

    assert payload["stored"] is True
    assert (payload["kind"], payload["input_format"], payload["matched"]) == ("test_timing", "junit", 3)
    assert payload["unlinked"] == {"unknown_symbol": 1, "unplaced": 1}
    assert [(r.test_id, r.test_file, r.symbol_id, r.duration_s, r.first_in_class) for r in _timings(root)] == [
        ("nowhere.Mod::test_y", None, None, 0.2, True),
        ("tests/test_app.py::TestBuild::test_builds[x]", "tests/test_app.py",
         "tests/test_app.py::TestBuild::test_builds", 2.5, True),
        ("tests/test_app.py::TestBuild::test_gone", "tests/test_app.py", None, 0.1, False),
    ]


def test_a_run_is_dated_by_the_time_its_file_records_unless_the_sender_says(indexed) -> None:
    root, head = indexed
    _index_test_file(root)
    stamped = b"""<testsuites><testsuite name="pytest" timestamp="2026-11-20T10:00:00+05:30">
    <testcase classname="tests.test_app.TestBuild" name="test_builds" time="2.5" />
    </testsuite></testsuites>"""
    options = {"workload_class": "unit_test", "commit": head}

    _ingest(root, stamped, workload="read", **options)
    _ingest(root, stamped, workload="said", measured_at=datetime(2026, 11, 21, tzinfo=UTC),
            **options)
    _ingest(root, stamped.replace(b"+05:30", b""), workload="naive", **options)

    by_workload = {run.workload_name: run.measured_at for run in _stored(root)[0]}
    assert [by_workload[name] for name in ("read", "said", "naive")] == [
        datetime(2026, 11, 20, 4, 30),  # stored as UTC, without its zone
        datetime(2026, 11, 21),  # the sender's time wins over the file's
        None,  # a timestamp without its offset names no instant
    ]


def test_re_adding_a_run_stored_without_a_date_dates_it_from_its_file(indexed) -> None:
    root, head = indexed
    _index_test_file(root)
    report = b"""<testsuites><testsuite name="pytest" timestamp="2026-11-20T10:00:00Z">
    <testcase classname="tests.test_app.TestBuild" name="test_builds" time="2.5" />
    </testsuite></testsuites>"""
    options = {"workload": "pytest tests", "workload_class": "unit_test", "commit": head}
    _ingest(root, report, **options)
    db = sqlite3.connect(root / ".repowise" / "wiki.db")
    with db:
        db.execute("update evidence_runs set measured_at = null")  # as stored before the read
    db.close()

    payload = _ingest(root, report, **options)

    (run,), _ = _stored(root)
    assert payload["restamped"] is True
    assert run.measured_at == datetime(2026, 11, 20, 10)

    # A time the sender gave is never replaced by the file's on a plain re-add.
    _ingest(root, report, measured_at=datetime(2026, 11, 22, tzinfo=UTC), **options)
    _ingest(root, report, **options)
    (run,), _ = _stored(root)
    assert run.measured_at == datetime(2026, 11, 22)


# ---------------------------------------------------------------------------
# Several profiles of one run, the environment tag, unprofiled workers
# ---------------------------------------------------------------------------

_POOL = "/usr/lib/python3.12/multiprocessing/pool.py"


def _sampled(root: Path, stacks: list[list[str]], weights: list[float], **top) -> bytes:
    """A speedscope profile whose frames are ``build`` in the repo or a stdlib path."""
    files = sorted({f for stack in stacks for f in stack})
    frames = [
        {"name": "build", "file": str(root / "src" / "app.py"), "line": 1} if f == "build"
        else {"name": "ApplyResult.get", "file": f, "line": 1}
        for f in files
    ]
    return json.dumps({
        "$schema": "https://www.speedscope.app/file-format-schema.json",
        "exporter": "pyinstrument@5.1.3",
        "shared": {"frames": frames},
        "profiles": [{"type": "sampled", "unit": "seconds",
                      "samples": [[files.index(f) for f in s] for s in stacks],
                      "weights": weights}],
        **top,
    }).encode()


def _parent(root: Path) -> bytes:
    # build hands its work to a pool and waits on it.
    return _sampled(root, [["build", _POOL], ["build"]], [3.0, 1.0])


def _worker(root: Path, seconds: float = 6.0) -> bytes:
    return _sampled(root, [["build"]], [seconds])


def test_a_single_profile_that_waited_on_workers_is_stored_with_a_warning(indexed) -> None:
    root, head = indexed

    payload = _ingest(root, _parent(root), workload="app", workload_class="entry_point", commit=head)

    assert payload["stored"] is True and payload["profiles"] == 1
    assert payload["conversion"]["child_process_share"] == 0.75
    (warning,) = payload["warnings"]
    assert warning["code"] == "unprofiled_child_processes"
    assert warning["child_process_share"] == 0.75
    assert "75%" in warning["message"] and "evidence add" in warning["remedy"]


def test_a_worker_profile_idle_in_its_pool_gets_no_warning(indexed) -> None:
    root, head = indexed
    # The worker's idle stacks have no repo frame: parked in its pool, not waiting on a child.
    worker = _sampled(root, [["build"], [_POOL]], [4.0, 4.0])

    payload = _ingest(root, worker, workload="app", workload_class="entry_point", commit=head)

    assert payload["conversion"]["child_process_share"] == 0.0
    assert "warnings" not in payload


def test_a_profile_of_a_server_master_alone_says_to_profile_its_workers(indexed) -> None:
    root, head = indexed
    # gunicorn's arbiter: it forks its workers with no frame a profiler shows, then
    # sleeps, so no frame starts or waits on a child and none is in repo code.
    arbiter = "/usr/lib/python3.12/site-packages/gunicorn/arbiter.py"
    master = json.dumps({
        "$schema": "https://www.speedscope.app/file-format-schema.json",
        "exporter": "py-spy@0.4.0",
        "shared": {"frames": [{"name": "Arbiter.run", "file": arbiter, "line": 201},
                              {"name": "Arbiter.sleep", "file": arbiter, "line": 359}]},
        "profiles": [{"type": "sampled", "unit": "seconds", "samples": [[0, 1], [0]],
                      "weights": [9.0, 1.0]}],
    }).encode()

    payload = _ingest(
        root, master, workload="app", workload_class="load_test", commit=head, value_kind="wall"
    )

    assert payload["stored"] is True and payload["conversion"]["child_process_share"] == 0.0
    (warning,) = payload["warnings"]
    assert warning["code"] == "unprofiled_child_processes"
    assert "No sampled frame is in repo code" in warning["message"]
    assert "py-spy record --subprocesses" in warning["remedy"]
    assert payload["unranked"].startswith("no sampled frame is in repo code")
    assert "calling them less" not in payload["unranked"]


def test_a_run_of_the_repos_own_code_from_an_installed_copy_says_to_install_it_editable(
    indexed,
) -> None:
    root, head = indexed
    # The package installed non-editable: its frames are site-packages copies of src/*.py.
    copy = "/venv/lib/python3.12/site-packages/src/app.py"
    other = "/venv/lib/python3.12/site-packages/src/edited.py"
    lone = "/venv/lib/python3.12/site-packages/app.py"  # a lone module names no package
    payload = _ingest(
        root, _sampled(root, [[copy], [other], [lone]], [2.0, 1.0, 1.0]), workload="app",
        workload_class="entry_point", commit=head,
    )
    # One remedy: the copy, not the server-master reading of a run with no repo frame.
    (warning,) = payload["warnings"]
    assert (warning["code"], warning["installed_copy_share"]) == ("installed_copy", 0.75)
    assert "site-packages/src" in warning["message"] and "editable" in warning["remedy"]
    # Under a quarter of the run, one module alone (a name collision as often as a
    # copy), or a run whose time is in the checkout's own code: no warning.
    for stacks, weights in (
        ([[copy], [other], [lone]], [0.5, 0.5, 4.0]),
        ([[copy], [lone]], [3.0, 1.0]),
        ([["build"], [copy], [other]], [3.0, 0.5, 0.5]),
    ):
        quiet = _ingest(root, _sampled(root, stacks, weights), workload="app",
                        workload_class="entry_point", commit=head)
        assert not any(w["code"] == "installed_copy" for w in quiet.get("warnings", ()))


def test_an_installed_library_the_repo_vendors_is_no_copy_of_the_repo(indexed) -> None:
    root, head = indexed
    # The index holds a vendored copy of the library the run spent its time in.
    db = sqlite3.connect(root / ".repowise" / "wiki.db")
    with db:
        row = db.execute("select * from wiki_symbols limit 1").fetchone()
        cols = [c[1] for c in db.execute("pragma table_info(wiki_symbols)")]
        values = dict(zip(cols, row, strict=True))
        for name in ("parse", "app"):
            values.update(id=f"vendored-{name}", file_path=f"third_party/qs/{name}.py",
                          symbol_id=f"third_party/qs/{name}.py::{name}")
            db.execute(f"insert into wiki_symbols ({','.join(values)}) values "
                       f"({','.join('?' * len(values))})", list(values.values()))
    db.close()
    copy = "/venv/lib/python3.12/site-packages/qs/parse.py"
    payload = _ingest(root, _sampled(root, [[copy], [copy.replace("parse", "app")]], [4.0, 1.0]),
                      workload="app",
                      workload_class="entry_point", commit=head)
    assert not any(w["code"] == "installed_copy" for w in payload.get("warnings", ()))


def test_a_parent_and_its_workers_merge_into_one_run(indexed) -> None:
    root, head = indexed
    files = [("parent.json", _parent(root)), ("w1.json", _worker(root)), ("w2.json", _worker(root, 2.0))]

    payload = _ingest(root, files, workload="app", workload_class="entry_point", commit=head)

    assert payload["stored"] is True
    assert (payload["profiles"], payload["conversion"]["total"]) == (3, 12.0)
    assert "warnings" not in payload
    # The parent's wait on its pool is the workers' work, which the run holds: no wait.
    assert payload["conversion"]["wait_share"] == 0.0
    (run,), (cost,) = _stored(root)
    assert run.total_value == 12.0
    # The pool wait is the parent's; build's own time is every process's.
    assert (cost.symbol_id, cost.self_value, cost.total_value) == ("src/app.py::build", 9.0, 12.0)

    # The same profiles named in another order are the same run.
    again = _ingest(root, files[::-1], workload="app", workload_class="entry_point", commit=head)
    assert again["restamped"] is True
    assert len(_stored(root)[0]) == 1


def test_one_file_of_several_processes_holds_its_workers(indexed) -> None:
    root, head = indexed
    # py-spy --subprocesses: the parent waiting on its pool and a worker, named by process.
    doc = json.loads(_sampled(root, [["build", _POOL], ["build"]], [3.0, 6.0]))
    doc["exporter"] = "py-spy@0.4.4"
    main, worker = ({**doc["profiles"][0], "samples": [s], "weights": [w], "name": name}
                    for s, w, name in zip(doc["profiles"][0]["samples"], doc["profiles"][0]["weights"],
                                          ('Process 10 Thread 10 "a"', 'Process 11 Thread 11 "b"'),
                                          strict=True))
    doc["profiles"] = [main, worker]

    payload = _ingest(root, json.dumps(doc).encode(), workload="app", workload_class="entry_point",
                      commit=head, value_kind="wall")

    assert payload["stored"] is True and payload["profiles"] == 1
    assert payload["conversion"]["child_process_share"] > 0
    assert "warnings" not in payload
    assert payload["conversion"]["wait_share"] == 0.0


def test_re_adding_a_run_after_a_join_change_rebuilds_its_rows(indexed, monkeypatch) -> None:
    from repowise.core.evidence import ingest

    root, head = indexed
    first = _ingest(root, _worker(root), workload="app", workload_class="entry_point", commit=head)
    assert first["restamped"] is False

    # Same file, same index, joined by other logic: new rows, not a restamp of the old ones.
    monkeypatch.setattr(ingest, "JOIN_VERSION", ingest.JOIN_VERSION + 1)
    again = _ingest(root, _worker(root), workload="app", workload_class="entry_point", commit=head)
    assert again["restamped"] is False
    runs, costs = _stored(root)
    assert len(runs) == 2 and len(costs) == 2
    # Under the same logic it is one measurement again.
    third = _ingest(root, _worker(root), workload="app", workload_class="entry_point", commit=head)
    assert third["restamped"] is True


def test_a_merged_run_is_one_run_for_hotness(indexed) -> None:
    from sqlalchemy import select

    from repowise.core.persistence.models import SymbolHotness
    from tests.unit.cli.test_evidence_cmd import _db

    root, head = indexed
    _ingest(root, [("p", _parent(root)), ("w", _worker(root))], workload="app",
            workload_class="entry_point", commit=head)

    async def read(session):
        return list((await session.execute(select(SymbolHotness))).scalars())

    (run,), _ = _stored(root)
    (row,) = _db(root, read)
    # One basis run carrying every process's samples, never two agreeing runs.
    assert (row.symbol_id, row.run_id, row.run_count) == ("src/app.py::build", run.id, 1)
    assert row.run_samples == 3


def _collapsed(root: Path) -> bytes:
    return f"build ({root / 'src' / 'app.py'}:1) 5\n".encode()


@pytest.mark.parametrize(
    ("files", "options", "says"),
    [
        (lambda r: [("a", _parent(r)), ("b", _collapsed(r))], {"value_kind": "wall"},
         "different formats"),
        (lambda r: [("a", _parent(r)), ("b", _sampled(r, [["build"]], [1.0], exporter="py-spy@0.3.14"))],
         {"value_kind": "wall"}, "different tools"),
        (lambda r: [("a", _parent(r)), ("b", _sampled(r, [["build"]], [1.0]).replace(
            b'"unit": "seconds"', b'"unit": "none"'))], {}, "different units"),
        (lambda r: [("a", _parent(r)), ("b", _parent(r))], {}, "byte-identical"),
        (lambda r: [("a", _speedscope(r)), ("b", json.dumps({
            "format": "repowise-evidence-v1", "kind": "profile", "value_kind": "wall",
            "unit": "samples", "total": 1, "symbols": []}).encode())], {}, "different formats"),
    ],
    ids=["formats", "tools", "units", "same_file", "v1_beside_a_profile"],
)
def test_profiles_that_do_not_add_up_are_refused_with_the_reason(indexed, files, options, says) -> None:
    root, head = indexed

    with pytest.raises(EvidenceRefusedError) as refused:
        _ingest(root, files(root), workload="app", workload_class="entry_point", commit=head, **options)

    assert refused.value.code == "invalid_evidence"
    assert says in str(refused.value)
    assert _stored(root) == ([], [])


def test_benchmark_results_do_not_merge(indexed) -> None:
    root, head = indexed

    def bench(name: str) -> bytes:
        return json.dumps({"machine_info": {}, "commit_info": {}, "benchmarks": [{
            "name": name, "fullname": f"tests/test_b.py::{name}", "stats": {
                "min": 1, "max": 1, "mean": 1, "median": 1, "stddev": 0, "rounds": 1,
                "iterations": 1, "ops": 1}}]}).encode()

    with pytest.raises(EvidenceRefusedError) as refused:
        _ingest(root, [("a", bench("test_a")), ("b", bench("test_b"))], workload="b",
                workload_class="benchmark", commit=head)

    assert "do not merge" in str(refused.value)


@pytest.mark.parametrize(
    ("env", "platform", "tag"),
    [
        ({}, "linux", "linux-local"),
        ({"GITHUB_ACTIONS": "true"}, "linux", "linux-ci"),
        ({"CI": "1"}, "darwin", "macos-ci"),
        ({"CI": "false"}, "win32", "windows-local"),
        ({}, "freebsd14", "freebsd-local"),
    ],
)
def test_the_environment_tag_is_the_os_and_ci_or_local(env, platform, tag) -> None:
    from repowise.core.evidence.add import check_options, detect_environment

    assert detect_environment(env, platform) == tag
    check_options("app", "entry_point", tag, None)


def test_a_directory_stands_for_the_files_in_it(tmp_path: Path) -> None:
    from repowise.core.evidence.add import evidence_paths

    profiles = tmp_path / "profiles"
    profiles.mkdir()
    for name in ("b.cpuprofile", "a.cpuprofile", ".hidden"):
        (profiles / name).write_text("{}")
    (profiles / "nested").mkdir()

    got = evidence_paths([profiles, profiles / "a.cpuprofile"])

    assert [p.name for p in got] == ["a.cpuprofile", "b.cpuprofile"]
    (tmp_path / "empty").mkdir()
    with pytest.raises(EvidenceRefusedError) as refused:
        evidence_paths([tmp_path / "empty"])
    assert refused.value.option == "FILE"


def test_a_profile_stores_inside_and_drivers_and_the_read_model_serves_them(indexed) -> None:
    from repowise.core.evidence.payloads import function_payload
    from repowise.core.persistence.models import SymbolHotness

    root, head = indexed
    frames = [
        {"name": "build", "file": str(root / "src" / "app.py"), "line": 1},
        {"name": "f", "file": str(root / "src" / "edited.py"), "line": 1},
        {"name": "read", "file": "C:/Python/Lib/json.py", "line": 7},
    ]
    data = json.dumps({
        "$schema": "https://www.speedscope.app/file-format-schema.json",
        "exporter": "pyinstrument@5.1.3",
        "shared": {"frames": frames},
        "profiles": [{"type": "sampled", "unit": "seconds", "samples": [[0, 1, 2], [0]],
                      "weights": [3.0, 1.0]}],
    }).encode()

    assert _ingest(root, data, workload="app", workload_class="entry_point", commit=head)["stored"]

    _, costs = _stored(root)
    by_id = {c.symbol_id: c for c in costs}
    assert json.loads(by_id["src/app.py::build"].inside_json) == [
        {"kind": "repo", "leaf": {"kind": "library", "name": "read", "share": 0.75},
         "name": "f", "share": 0.75},
        {"kind": "own", "name": "(own code)", "share": 0.25},
    ]
    # The caller's location joins to its symbol at ingest.
    assert json.loads(by_id["src/edited.py::f"].drivers_json) == [
        {"name": "build", "share": 1.0, "symbol": "src/app.py::build"},
    ]
    assert by_id["src/app.py::build"].drivers_json is None

    async def hot() -> dict:
        engine = create_engine(f"sqlite+aiosqlite:///{root / '.repowise' / 'wiki.db'}")
        try:
            async with get_session(create_session_factory(engine)) as session:
                rows = (await session.execute(select(SymbolHotness))).scalars()
                return {r.symbol_id: function_payload(r) for r in rows}
        finally:
            await engine.dispose()

    served = asyncio.run(hot())
    assert served["src/edited.py::f"]["drivers"] == [
        {"name": "build", "share": 1.0, "symbol": "src/app.py::build"},
    ]
    assert served["src/app.py::build"]["inside"][0]["name"] == "f"
    assert served["src/app.py::build"]["drivers"] is None


def test_a_glob_names_every_modules_report(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from repowise.core.evidence.add import evidence_paths

    for module in ("a", "b"):
        reports = tmp_path / module / "target" / "surefire-reports"
        reports.mkdir(parents=True)
        (reports / f"TEST-{module}.xml").write_text("<testsuite/>")
        (reports / f"{module}.txt").write_text("summary")
    monkeypatch.chdir(tmp_path)

    got = evidence_paths([Path("**/target/surefire-reports/*.xml")])

    assert sorted(p.name for p in got) == ["TEST-a.xml", "TEST-b.xml"]
    with pytest.raises(EvidenceRefusedError, match="matches no file"):
        evidence_paths([Path("**/build/test-results/test/*.xml")])


def test_a_run_where_every_test_errored_is_refused(tmp_path: Path) -> None:
    from repowise.core.evidence.add import prepare_evidence

    errored = (
        '<testsuite><testcase classname="tests.test_a" name="test_x" time="0"><error/></testcase>'
        '<testcase classname="tests.test_a" name="test_y" time="0"><error/></testcase></testsuite>'
    )

    with pytest.raises(EvidenceRefusedError, match=r"every one of the 2 tests in junit.xml errored"):
        prepare_evidence(errored.encode(), name="junit.xml", checkout_root=tmp_path, commit="a" * 40)
    # One test that ran is a run: kept.
    ran = errored.replace("<error/></testcase></testsuite>", "</testcase></testsuite>")
    assert prepare_evidence(ran.encode(), name="junit.xml", checkout_root=tmp_path, commit="a" * 40).doc


def test_input_format_sniffs_junit_when_test_name_mentions_v1(tmp_path: Path) -> None:
    from repowise.core.evidence.add import input_format, prepare_evidence
    from repowise.core.evidence.format_v1 import EVIDENCE_FORMAT

    junit_xml = (
        b'<?xml version="1.0" encoding="utf-8"?>'
        b'<testsuites><testsuite name="pytest">'
        b'<testcase classname="tests.unit.evidence.test_add" '
        b'name="test_sniff[repowise-evidence-v1]" time="0.12" />'
        b"</testsuite></testsuites>"
    )
    assert input_format(None, junit_xml) == "junit"
    prepared = prepare_evidence(
        junit_xml, name="junit.xml", checkout_root=tmp_path, commit="a" * 40
    )
    assert prepared.format == "junit"
    assert prepared.doc is not None
    assert prepared.doc.kind == "test_timing"
    assert prepared.doc.entries[0]["duration_s"] == 0.12

    v1_first = b'{"format": "repowise-evidence-v1", "kind": "profile"}'
    v1_later = (
        b'\xef\xbb\xbf{\n  "kind": "profile",\n  "tool": {"name": "pyinstrument"},\n'
        b'  "format": "repowise-evidence-v1"\n}'
    )
    hyperfine_mention = (
        b'{"results": [{"command": "repowise evidence add --input-format repowise-evidence-v1", '
        b'"mean": 0.1}]}'
    )
    hyperfine_nested_format = (
        b'{"results": [{"command": "bench", "meta": {"n": 1, "format": "repowise-evidence-v1"}}]}'
    )
    assert input_format(None, v1_first) == EVIDENCE_FORMAT
    assert input_format(None, v1_later) == EVIDENCE_FORMAT
    assert input_format(None, hyperfine_mention) == "hyperfine"
    assert input_format(None, hyperfine_nested_format) == "hyperfine"
    assert input_format(None, b"unclaimed plain text") == EVIDENCE_FORMAT


# ---------------------------------------------------------------------------
# A run that ranks nothing: stored, and says why
# ---------------------------------------------------------------------------

_LIBRARY = "/usr/lib/python3.12/site-packages/requests/api.py"


def test_a_profile_with_no_frame_in_repo_code_is_stored_with_where_its_time_went(indexed) -> None:
    root, head = indexed

    payload = _ingest(
        root, _sampled(root, [[_LIBRARY]] * 40, [0.1] * 40),
        workload="client", workload_class="entry_point", commit=head,
    )

    assert (payload["stored"], payload["rows_written"], payload["matched"]) == (True, 0, 0)
    # No frame in the checkout: no repo code called the library, so the step is
    # to profile the process that runs repo code, not to call the library less.
    assert payload["unranked"].startswith(
        "no sampled frame is in repo code (repo code itself 0%, waits 0%, libraries 100%)"
    )
    (run,), costs = _stored(root)
    assert costs == []
    assert (run.repo_self_value, run.library_value) == (0.0, run.total_value)


def test_a_profile_whose_repo_frames_do_not_map_is_still_refused(indexed) -> None:
    root, head = indexed
    data = json.loads(_sampled(root, [["build"]] * 40, [0.1] * 40))
    data["shared"]["frames"][0]["name"] = "no_such_function"

    payload = _ingest(
        root, json.dumps(data).encode(), workload="app", workload_class="entry_point", commit=head,
    )

    assert (payload["stored"], payload["reason"]) == (False, "nothing_matched")
    assert "unranked" not in payload
    assert _stored(root) == ([], [])


def test_a_profile_of_another_checkout_is_still_refused(indexed) -> None:
    root, head = indexed
    other = Path("/elsewhere/checkout/src/app.py").as_posix()
    data = json.loads(_sampled(root, [["build"]] * 40, [0.1] * 40))
    data["shared"]["frames"][0]["file"] = other

    payload = _ingest(
        root, json.dumps(data).encode(), workload="app", workload_class="entry_point", commit=head,
    )

    # Every frame is outside the checkout, yet it is this repository's code: not library time.
    assert payload["conversion"]["library_share"] == 1.0
    assert (payload["stored"], payload["reason"]) == (False, "nothing_matched")
    # It ran the app under other paths: no worker warning.
    assert "warnings" not in payload
    assert "remedy" not in payload
    assert _stored(root) == ([], [])


@pytest.mark.parametrize("path", ["app.py", ".\\app.py"], ids=["posix", "windows"])
def test_a_profile_naming_repo_files_by_a_short_path_says_to_record_full_filenames(
    indexed, path
) -> None:
    # py-spy without --full-filenames: ``app.py`` for the indexed ``src/app.py``.
    root, head = indexed
    data = json.loads(_sampled(root, [["build"]] * 40, [0.1] * 40))
    data["shared"]["frames"][0]["file"] = path

    payload = _ingest(
        root, json.dumps(data).encode(), workload="app", workload_class="entry_point", commit=head,
    )

    assert (payload["stored"], payload["reason"]) == (False, "nothing_matched")
    assert payload["remedy"].endswith("Re-record with py-spy --full-filenames.")


def test_a_profile_too_short_to_rank_says_so_and_a_long_one_does_not(indexed) -> None:
    root, head = indexed

    short = _ingest(
        root, _sampled(root, [["build"]] * 5, [0.1] * 5),
        workload="short", workload_class="entry_point", commit=head,
    )
    long = _ingest(
        root, _sampled(root, [["build"]] * 40, [0.1] * 40),
        workload="long", workload_class="entry_point", commit=head,
    )

    assert short["stored"] is True
    assert short["unranked"] == (
        "5 samples, too few to rank any function (the costliest holds 5, ranking needs "
        ">= 30): profile a longer run or repeat the workload"
    )
    assert long["stored"] is True and "unranked" not in long


@pytest.mark.parametrize(
    "path",
    ["src/app.py", "./src/app.py", r"src\app.py", r".\src/lib\..\app.py"],
    ids=["relative", "dot", "backslash", "mixed"],
)
def test_a_relative_path_of_an_indexed_file_joins_from_the_checkout_root(indexed, path) -> None:
    # py-spy without --full-filenames (backslashes on Windows) names files relative to sys.path.
    root, head = indexed
    data = json.loads(_sampled(root, [["build"]] * 40, [0.1] * 40))
    data["shared"]["frames"][0]["file"] = path

    payload = _ingest(
        root, json.dumps(data).encode(), workload="app", workload_class="entry_point", commit=head,
    )

    assert (payload["stored"], payload["matched"]) == (True, 1)
    _, costs = _stored(root)
    assert [c.symbol_id for c in costs] == ["src/app.py::build"]


def test_a_short_path_profile_keeps_its_waits_off_the_caller(indexed) -> None:
    # py-spy without --full-filenames names the standard library short too.
    root, head = indexed
    data = json.loads(_sampled(root, [["build", "pool"], ["build"]] * 20, [0.3, 0.1] * 20))
    data["shared"]["frames"] = [
        {"name": "build", "file": r"src\app.py", "line": 1},
        {"name": "ApplyResult.get", "file": r"multiprocessing\pool.py", "line": 1},
    ]

    payload = _ingest(
        root, json.dumps(data).encode(), workload="app", workload_class="entry_point", commit=head,
    )

    assert payload["stored"] is True
    assert payload["conversion"]["wait_share"] == pytest.approx(0.75)
    _, (cost,) = _stored(root)
    assert cost.symbol_id == "src/app.py::build"
    assert cost.self_value == pytest.approx(2.0)


@pytest.mark.parametrize(
    "path", ["app.py", "../elsewhere/src/app.py", ""], ids=["subdirectory", "climbs_out", "none"]
)
def test_a_profile_whose_frames_may_be_repo_code_is_still_refused(indexed, path) -> None:
    # A relative path the index does not hold is outside every root, and a frame
    # with no file cannot be placed: either may be this repository's own code.
    root, head = indexed
    data = json.loads(_sampled(root, [["build"]] * 40, [0.1] * 40))
    data["shared"]["frames"][0]["file"] = path

    payload = _ingest(
        root, json.dumps(data).encode(), workload="app", workload_class="entry_point", commit=head,
    )

    assert (payload["stored"], payload["reason"]) == (False, "nothing_matched")
    # Only a shorter tail of an indexed path reads as py-spy's short path; one
    # the index holds in full, one that climbs out, or none never does.
    assert ("remedy" in payload) == (path == "app.py")


def test_one_function_listed_at_several_lines_is_stored_not_partial(indexed) -> None:
    # A hand-written v1 profile naming ``build`` by three lines: one row, two
    # duplicates, and a duplicate is not an entry that failed to map.
    root, head = indexed
    doc = {
        "format": "repowise-evidence-v1", "kind": "profile", "value_kind": "wall",
        "unit": "samples",
        "symbols": [{"path": "src/app.py", "function": "build", "line": n, "total": 3}
                    for n in (1, 2, 3)],
    }

    payload = _ingest(
        root, json.dumps(doc).encode(), workload="app", workload_class="entry_point", commit=head,
    )

    assert (payload["stored"], payload["rows_written"]) == (True, 1)
    assert payload["skipped"] == {"duplicate": 2}


def test_a_stored_profile_rebuilds_the_performance_causes_at_once(
    indexed, monkeypatch: pytest.MonkeyPatch
) -> None:
    # F-L7b-1: a measured hotspot is a cause from the add itself, not from the
    # next update that analyses a file. A test report feeds no cause.
    import repowise.core.persistence.crud as crud

    calls: list[tuple[str, str | None, bool]] = []

    async def finalize(session, repo_id, *, analyzed_commit=None, plan_policy=None, **_):
        calls.append((repo_id, analyzed_commit, plan_policy.enabled))
        return 0

    monkeypatch.setattr(crud, "finalize_performance_opportunities", finalize)
    root, head = indexed
    _ingest(root, _speedscope(root), workload="app", workload_class="entry_point", commit=head)
    assert [c[0] for c in calls] == ["r1"] and calls[0][2] is True

    _index_test_file(root)
    report = b"""<testsuites><testsuite name="pytest">
    <testcase classname="tests.test_app.TestBuild" name="test_builds[x]" time="2.5" />
    </testsuite></testsuites>"""
    _ingest(root, report, workload="pytest tests", workload_class="unit_test", commit=head)
    assert len(calls) == 1


# -- --runtime-root: a profile recorded where the code ran, not in the checkout ------


def _in_container(root: Path, path: str) -> bytes:
    data = json.loads(_sampled(root, [["build"]] * 40, [0.1] * 40))
    data["shared"]["frames"][0]["file"] = path
    return json.dumps(data).encode()


def test_a_profile_recorded_in_a_container_joins_under_its_runtime_root(indexed) -> None:
    root, head = indexed

    payload = _ingest(
        root, _in_container(root, "/app/src/app.py"), workload="app",
        workload_class="entry_point", commit=head, runtime_root="/app/",
    )

    assert (payload["stored"], payload["matched"]) == (True, 1)
    (run,), costs = _stored(root)
    assert [c.symbol_id for c in costs] == ["src/app.py::build"]
    # The checkout the source was read from is still the one recorded.
    assert run.checkout_root == str(root.resolve())


def test_a_runtime_root_is_part_of_the_runs_identity_and_the_checkout_adds_nothing(
    indexed, monkeypatch
) -> None:
    from repowise.core.evidence import ingest

    root, head = indexed
    texts: list[str] = []
    real = ingest.run_key
    monkeypatch.setattr(ingest, "run_key", lambda text, *a, **k: texts.append(text) or real(text, *a, **k))
    checkout = str(root.resolve()).replace("\\", "/")
    for runtime_root in (None, checkout, "/app"):
        path = (checkout if runtime_root is None else runtime_root) + "/src/app.py"
        _ingest(root, _in_container(root, path), workload=f"app {runtime_root}",
                workload_class="entry_point", commit=head, runtime_root=runtime_root)
    plain, named, app = (json.loads(t) for t in texts)
    assert "runtime_root" not in plain
    assert named == {**plain, "runtime_root": checkout}
    assert app == {**plain, "runtime_root": "/app"}


@pytest.mark.parametrize(
    "path",
    ["/srv/app/src/app.py", "/app2/src/app.py", "/app/.venv/lib/python3.12/site-packages/src/app.py"],
    ids=["elsewhere", "sibling", "installed_copy"],
)
def test_a_frame_outside_the_runtime_root_never_joins(indexed, path) -> None:
    root, head = indexed
    payload = _ingest(
        root, _in_container(root, path), workload="app", workload_class="entry_point",
        commit=head, runtime_root="/app",
    )
    assert (payload["stored"], payload["reason"]) == (False, "nothing_matched")
    assert _stored(root) == ([], [])


@pytest.mark.parametrize(
    ("runtime_root", "data", "says"),
    [
        ("app", None, "not an absolute path"),
        ("./app", None, "not an absolute path"),
        ("/app", b'{"format": "repowise-evidence-v1", "kind": "benchmark", "benchmarks": []}',
         "names its files already"),
    ],
    ids=["relative", "dot", "v1_file"],
)
def test_a_runtime_root_that_cannot_place_frames_is_refused(indexed, runtime_root, data, says) -> None:
    root, head = indexed
    with pytest.raises(EvidenceRefusedError, match=says) as refused:
        _ingest(
            root, data or _speedscope(root), workload="app", workload_class="entry_point",
            commit=head, runtime_root=runtime_root,
        )
    assert refused.value.option == "--runtime-root"
    assert _stored(root) == ([], [])


def test_a_trimpath_go_profile_of_another_module_is_refused_with_the_reason(indexed) -> None:
    root, head = indexed
    data = (Path(__file__).resolve().parents[2] / "fixtures" / "pprof_go" / "trimpath.pprof").read_bytes()
    with pytest.raises(EvidenceRefusedError, match="-trimpath") as refused:
        _ingest(root, data, workload="go", workload_class="entry_point", commit=head)
    assert refused.value.code == "invalid_evidence"
    assert _stored(root) == ([], [])


def test_a_source_batch_names_the_runtime_root_its_profile_ran_under(indexed) -> None:
    from repowise.core.evidence.add import ingest_batch
    from repowise.core.evidence.sources import SourceBatch

    root, head = indexed
    batch = SourceBatch(
        kind="profile", workload="app", workload_class="entry_point", commit=head,
        data=_in_container(root, "/app/src/app.py"), format="speedscope", runtime_root="/app",
    )

    async def run() -> dict:
        engine = create_engine(f"sqlite+aiosqlite:///{root / '.repowise' / 'wiki.db'}")
        try:
            async with get_session(create_session_factory(engine)) as session:
                repo = await session.get(Repository, "r1")
                return await ingest_batch(session, repo, batch, repo_path=root)
        finally:
            await engine.dispose()

    payload = asyncio.run(run())
    assert (payload["stored"], payload["matched"]) == (True, 1)


def _batch(root: Path, batch) -> dict:
    from repowise.core.evidence.add import ingest_batch

    async def run() -> dict:
        engine = create_engine(f"sqlite+aiosqlite:///{root / '.repowise' / 'wiki.db'}")
        try:
            async with get_session(create_session_factory(engine)) as session:
                repo = await session.get(Repository, "r1")
                return await ingest_batch(session, repo, batch, repo_path=root)
        finally:
            await engine.dispose()

    return asyncio.run(run())


def test_an_error_batch_with_no_event_stores_an_empty_run_over_the_batch_window(indexed) -> None:
    from repowise.core.evidence.sources import SourceBatch

    root, _head = indexed
    window = {"start": "2026-12-08T00:00:00+00:00", "end": "2026-12-09T00:00:00+00:00"}

    def batch(window=None, data=b'{"resourceSpans": []}') -> SourceBatch:
        span = None if window is None else tuple(datetime.fromisoformat(window[k]) for k in ("start", "end"))
        return SourceBatch(
            kind="error_event", workload="otel:api", workload_class="production", commit=None,
            environment="production", data=data, format="otlp-json", window=span,
        )

    # The empty window is a fact: stored, with no group.
    payload = _batch(root, batch(window=window))
    assert payload["stored"] is True
    assert {k: payload["window"][k] for k in window} == window
    # The next empty window is a run of its own, not a restamp of the first.
    later = {"start": "2026-12-09T00:00:00+00:00", "end": "2026-12-10T00:00:00+00:00"}
    second = _batch(root, batch(window=later))
    assert second["run_id"] != payload["run_id"] and not second.get("restamped")
    # Without the window the source read, it says no time and is refused.
    with pytest.raises(EvidenceRefusedError, match="window"):
        _batch(root, batch())
    # Odd elements alone are not an empty export.
    with pytest.raises(EvidenceRefusedError, match="no OTLP"):
        _batch(root, batch(window=window, data=b'{"resourceSpans": [null]}'))


@pytest.mark.parametrize(
    ("go_mods", "refused"),
    [({"": "example.com/pprofgo"}, False),
     ({"old": "example.com/pprofgo", "new": "example.com/pprofgo"}, True),
     ({"": "example.com/other"}, True)],
    ids=["own_module", "declared_twice", "another_module"],
)
def test_a_trimpath_profile_anchors_only_a_module_one_go_mod_declares(indexed, go_mods, refused) -> None:
    root, head = indexed
    for directory, module in go_mods.items():
        (root / directory).mkdir(exist_ok=True)
        (root / directory / "go.mod").write_text(f"module {module}\n\ngo 1.21\n")
    data = (Path(__file__).resolve().parents[2] / "fixtures" / "pprof_go" / "trimpath.pprof").read_bytes()
    if refused:
        with pytest.raises(EvidenceRefusedError, match="-trimpath"):
            _ingest(root, data, workload="go", workload_class="entry_point", commit=head)
        return
    # Placed in the module's directory: calc/calc.go is not in this Python index.
    payload = _ingest(root, data, workload="go", workload_class="entry_point", commit=head)
    assert payload["stored"] is False
    assert "not_indexed" in payload["conversion"]["skipped_share_by_reason"]
