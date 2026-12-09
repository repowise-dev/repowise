"""``repowise perf profile`` against a small real index, with a stand-in profiler."""

from __future__ import annotations

import json
import re
import sys
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
from click.testing import CliRunner

from repowise.cli.commands import perf_profile_cmd
from repowise.cli.commands.perf_cmd import perf_group
from repowise.core.evidence.profile_command import ProfilePlan, ProfileRefusal
from repowise.core.persistence.models import FunctionFact, Repository
from tests.unit.cli.test_evidence_cmd import _db, _indexed_copy, _stored

#: Writes a repowise-evidence-v1 profile of ``src/app.py::build`` to the path it is given.
_WRITE_PROFILE = (
    "import json,sys;json.dump({'format':'repowise-evidence-v1','kind':'profile','value_kind':'wall',"
    "'unit':'samples','total':100,'repo_self':80,'waits':0,'libraries':20,"
    "'symbols':[{'path':'src/app.py','function':'build','line':1,'self':80,'total':100,'self_samples':80,'total_samples':100}]},"
    "open(sys.argv[1],'w'))"
)


@pytest.fixture
def repo(tmp_path: Path, tmp_path_factory, monkeypatch: pytest.MonkeyPatch) -> Path:
    head = _indexed_copy(tmp_path, tmp_path_factory)

    async def at_head(session) -> None:
        # Indexed at HEAD with the function's body known, so its row reads current and ranks.
        (await session.get(Repository, "r1")).head_commit = head
        session.add(
            FunctionFact(
                repository_id="r1",
                symbol_id="src/app.py::build",
                body_digest="d" * 32,
                lineage_id="L" * 16,
            )
        )

    _db(tmp_path, at_head)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("REPOWISE_DB_URL", raising=False)
    monkeypatch.delenv("REPOWISE_DATABASE_URL", raising=False)
    return tmp_path


def _stand_in(
    monkeypatch: pytest.MonkeyPatch,
    root: Path,
    *,
    exit_code: int = 0,
    workload_class: str = "entry_point",
    timed: tuple[str, ...] | None = None,
) -> None:
    """Plan every command as a run that writes a v1 profile."""
    profile = ".repowise/app-build.json"
    plan = ProfilePlan(
        language="python",
        profiler="stand-in",
        run=(sys.executable, "-c", _WRITE_PROFILE + f";sys.exit({exit_code})", str(root / profile)),
        profile=profile,
        input_format="repowise-evidence-v1",
        value_kind=None,
        workload="app build",
        workload_class=workload_class,
        timed=timed if timed is not None else (sys.executable, "-c", "pass"),
    )
    monkeypatch.setattr(perf_profile_cmd, "_plan", lambda *_a, **_k: plan)


def _profile(*args: str):
    return CliRunner(mix_stderr=False).invoke(perf_group, ["profile", *args])


def test_one_command_profiles_stores_shows_the_rows_and_saves_a_baseline(repo, monkeypatch) -> None:
    _stand_in(monkeypatch, repo)

    result = _profile("--runs", "4", "--format", "json", "--", "app", "build")

    assert result.exit_code == 0, (result.stdout, result.stderr)
    doc = json.loads(result.stdout)
    assert (
        doc["status"] == "profiled"
        and doc["class"] == "entry_point"
        and doc["class_inferred"] is True
    )
    assert doc["evidence"]["stored"] is True and doc["evidence"]["matched"] == 1
    (row,) = doc["measured"]["measured"]["rows"]
    assert row["symbol_id"] == "src/app.py::build"
    assert doc["baseline"]["name"] == "before" and doc["baseline"]["kept"] is False
    assert doc["baseline"]["runs"] == 4
    (step,) = doc["next_call"]["steps"]
    assert step["run"].startswith("repowise perf measure --against before -- ")
    # The run stores the command without the profiler, so its verify line reruns it.
    assert (repo / ".repowise" / "perf" / "before.json").is_file()

    # Profiled again before the fix, the baseline of the same command is kept.
    again = json.loads(_profile("--runs", "4", "--format", "json", "--", "app", "build").stdout)
    assert again["baseline"]["kept"] is True
    assert any("Kept baseline 'before'" in n for n in again["notes"])


def test_a_failed_run_is_never_stored(repo, monkeypatch) -> None:
    _stand_in(monkeypatch, repo, exit_code=3)

    result = _profile("--format", "json", "--", "app", "build")

    assert result.exit_code == 2
    doc = json.loads(result.stdout)
    assert doc["status"] == "command_failed" and "exited 3" in doc["message"]
    assert not (repo / ".repowise" / "perf" / "before.json").exists()


def test_no_baseline_profiles_and_stores_only(repo, monkeypatch) -> None:
    _stand_in(monkeypatch, repo)

    doc = json.loads(_profile("--no-baseline", "--format", "json", "--", "app", "build").stdout)

    assert doc["status"] == "profiled" and doc["baseline"] is None and doc["next_call"] is None


@pytest.mark.parametrize(
    ("class_option", "workload_class", "command", "expected_header"),
    [
        ((), "entry_point", ("python", "app.py"), "Profiling `python app.py` with stand-in"),
        (
            ("--class", "entry_point"),
            "entry_point",
            ("python", "app.py"),
            'Profiling `python app.py` with stand-in as entry_point "app build"',
        ),
        (
            (),
            "unit_test",
            ("pytest", "tests/test_app.py"),
            'Profiling `pytest tests/test_app.py` with stand-in as unit_test "app build"',
        ),
        (
            (),
            "benchmark",
            ("python", "benchmark.py"),
            'Profiling `python benchmark.py` with stand-in as benchmark "app build"',
        ),
    ],
)
def test_profile_header_only_omits_an_inferred_entry_point_class(
    repo, monkeypatch, class_option, workload_class, command, expected_header
) -> None:
    _stand_in(monkeypatch, repo, workload_class=workload_class, timed=command)

    result = _profile("--no-baseline", *class_option, "--", *command)

    assert result.exit_code == 0, (result.stdout, result.stderr)
    assert result.stdout.splitlines()[0] == expected_header


def _stopped(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    """Every run ends as one stopped by Ctrl-C would: it ran, then SIGINT ended it.
    Returns the options each run was started with."""
    from repowise.core import command_runner

    real, calls = command_runner.run_command, []

    def stopped(command: str, **kwargs):
        calls.append(dict(kwargs))
        kwargs.pop("stoppable", None), kwargs.pop("stop_after", None)
        return replace(real(command, **kwargs), stopped=True, exit_code=-2)

    monkeypatch.setattr(command_runner, "run_command", stopped)
    return calls


def test_a_stopped_server_is_stored_as_it_stands_without_a_baseline(repo, monkeypatch) -> None:
    # A server exits however SIGINT ends it: its exit code is not judged.
    _stand_in(monkeypatch, repo, exit_code=3)
    calls = _stopped(monkeypatch)

    result = _profile("--format", "json", "--", "app", "build")

    assert result.exit_code == 0, (result.stdout, result.stderr)
    doc = json.loads(result.stdout)
    assert doc["status"] == "profiled" and doc["evidence"]["stored"] is True
    assert doc["measured"]["measured"]["rows"]
    # Not run again (no thread or 1 ms re-run), and no baseline: a stopped run has no end to time.
    assert len(calls) == 1 and calls[0]["stoppable"] is True and calls[0]["stop_after"] is None
    assert doc["baseline"] is None and doc["next_call"] is None
    assert not (repo / ".repowise" / "perf" / "before.json").exists()
    assert any(n.startswith("The run was stopped after") for n in doc["notes"])
    # Nor a command for a verify line to time: a server's rows are checked by its load again.
    (run,), _ = _stored(repo)
    assert run.workload_command is None
    assert doc["class"] == run.workload_class == "load_test"


def test_a_stopped_run_keeps_the_class_it_was_given(repo, monkeypatch) -> None:
    _stand_in(monkeypatch, repo)
    _stopped(monkeypatch)

    doc = json.loads(
        _profile("--class", "entry_point", "--format", "json", "--", "app", "build").stdout
    )

    assert doc["class"] == "entry_point" and doc["class_inferred"] is False


def test_a_stopped_run_whose_profiler_wrote_nothing_says_to_exit_on_sigint(
    repo, monkeypatch
) -> None:
    _stand_in(monkeypatch, repo)
    plan = perf_profile_cmd._plan()
    silent = replace(plan, run=(sys.executable, "-c", "pass"))
    monkeypatch.setattr(perf_profile_cmd, "_plan", lambda *_a, **_k: silent)
    _stopped(monkeypatch)

    doc = json.loads(_profile("--format", "json", "--", "app", "build").stdout)

    assert doc["status"] == "no_profile" and "exit cleanly on SIGINT" in doc["message"]
    assert _stored(repo)[0] == []


@pytest.mark.skipif(sys.platform == "win32", reason="--duration is refused on Windows")
def test_duration_stops_the_run_after_that_many_seconds(repo, monkeypatch) -> None:
    _stand_in(monkeypatch, repo)
    calls = _stopped(monkeypatch)

    result = _profile("--duration", "30", "--format", "json", "--", "app", "build")

    assert result.exit_code == 0, (result.stdout, result.stderr)
    assert calls[0]["stop_after"] == 30


@pytest.mark.skipif(sys.platform == "win32", reason="--duration is refused on Windows")
def test_duration_must_leave_the_program_time_to_exit(repo, monkeypatch) -> None:
    _stand_in(monkeypatch, repo)

    result = _profile(
        "--duration", "60", "--timeout", "60", "--format", "json", "--", "app", "build"
    )

    assert result.exit_code == 2
    assert "shorter than --timeout" in json.loads(result.stdout)["message"]


@pytest.mark.skipif(sys.platform == "win32", reason="--duration is refused on Windows")
def test_a_duration_that_is_not_a_number_is_refused(repo, monkeypatch) -> None:
    _stand_in(monkeypatch, repo)

    result = _profile("--duration", "nan", "--format", "json", "--", "app", "build")

    assert result.exit_code == 2


@pytest.mark.skipif(sys.platform != "win32", reason="POSIX sends SIGINT")
def test_duration_is_refused_on_windows(repo, monkeypatch) -> None:
    _stand_in(monkeypatch, repo)

    result = _profile("--duration", "30", "--format", "json", "--", "app", "build")

    assert result.exit_code == 2 and "Ctrl-C" in json.loads(result.stdout)["message"]


def test_the_stored_run_is_dated_by_when_the_profiled_run_started(repo, monkeypatch) -> None:
    _stand_in(monkeypatch, repo)
    before = datetime.now(UTC).replace(tzinfo=None)

    _profile("--no-baseline", "--format", "json", "--", "app", "build")

    (run,), _ = _stored(repo)
    assert before <= run.measured_at <= run.ingested_at


def test_a_refusal_says_what_to_install_and_runs_nothing(repo, monkeypatch) -> None:
    refusal = ProfileRefusal(
        "profiler_missing", "py-spy is not on PATH", install=("python -m pip install py-spy",)
    )
    monkeypatch.setattr(perf_profile_cmd, "_plan", lambda *_a, **_k: refusal)

    result = _profile("--format", "json", "--", "pytest")

    assert result.exit_code == 2
    assert json.loads(result.stdout) == {
        "status": "profiler_missing",
        "message": "py-spy is not on PATH",
        "install": ["python -m pip install py-spy"],
    }


def test_without_an_index_nothing_runs(tmp_path: Path, monkeypatch) -> None:
    import git as gitpython

    gitpython.Repo.init(tmp_path).close()
    (tmp_path / "a.txt").write_text("x")
    repo = gitpython.Repo(tmp_path)
    with repo.config_writer() as cw:
        cw.set_value("user", "name", "A")
        cw.set_value("user", "email", "a@example.com")
    repo.index.add(["a.txt"])
    repo.index.commit("init")
    repo.close()
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("REPOWISE_DB_URL", raising=False)

    result = _profile("--format", "json", "--", "python", "app.py")

    assert result.exit_code == 2
    doc = json.loads(result.stdout)
    assert doc["status"] == "no_index" and "repowise init" in doc["message"]


def test_profiling_another_command_never_replaces_the_first_ones_baseline(
    repo, monkeypatch
) -> None:
    _stand_in(monkeypatch, repo)
    first = json.loads(_profile("--runs", "4", "--format", "json", "--", "app", "build").stdout)
    assert first["baseline"]["name"] == "before"
    stored = (repo / ".repowise" / "perf" / "before.json").read_bytes()

    plan = perf_profile_cmd._plan(("app", "test"), repo, None, None, None)
    other = (sys.executable, "-c", "pass  # another command")
    monkeypatch.setattr(
        perf_profile_cmd,
        "_plan",
        lambda *_a, **_k: replace(plan, workload="app test", timed=other),
    )
    second = json.loads(_profile("--runs", "4", "--format", "json", "--", "app", "test").stdout)

    name = second["baseline"]["name"]
    assert re.fullmatch(r"before-.+-[0-9a-f]{8}", name) and second["baseline"]["kept"] is False
    assert not any("Replaced baseline" in n for n in second.get("notes") or ())
    assert (repo / ".repowise" / "perf" / "before.json").read_bytes() == stored
    (step,) = second["next_call"]["steps"]
    assert step["run"].startswith(f"repowise perf measure --against {name} -- ")
    # Profiled again, under another workload label too, the second command finds
    # and keeps its own baseline: the name comes from the command alone.
    monkeypatch.setattr(
        perf_profile_cmd,
        "_plan",
        lambda *_a, **_k: replace(plan, workload="renamed", timed=other),
    )
    again = json.loads(_profile("--runs", "4", "--format", "json", "--", "app", "test").stdout)
    assert again["baseline"]["name"] == name and again["baseline"]["kept"] is True


def test_a_baseline_saved_without_the_check_asked_for_is_replaced(repo, monkeypatch) -> None:
    _stand_in(monkeypatch, repo)
    first = _profile("--runs", "4", "--format", "json", "--", "app", "build")
    assert json.loads(first.stdout)["baseline"]["check"] is None

    check = "git --version"
    again = json.loads(
        _profile("--runs", "4", "--check", check, "--format", "json", "--", "app", "build").stdout
    )

    # Kept, --against would skip the check this run passed.
    assert again["baseline"]["kept"] is False and again["baseline"]["check"] == check
    assert any("Replaced baseline 'before'" in n for n in again["notes"])


def _recorded(monkeypatch: pytest.MonkeyPatch, root: Path, script_text: str) -> Path:
    """Plan a run that writes a recording and a convert step that prints *script_text*
    as ``perf script`` would, folded before it is stored (the Rust path)."""
    recording = root / ".repowise" / "app-build.perf.data"
    printed = root / "printed.txt"
    printed.write_text(script_text, encoding="utf-8")
    plan = ProfilePlan(
        language="rust",
        profiler="stand-in perf",
        run=(sys.executable, "-c", "import sys;open(sys.argv[1],'w').write('data')", str(recording)),
        profile=".repowise/app-build.collapsed",
        input_format="collapsed",
        value_kind="cpu",
        workload="app build",
        workload_class="entry_point",
        timed=(sys.executable, "-c", "pass"),
        scratch=(".repowise/app-build.perf.data",),
        convert=(sys.executable, "-c", "import sys;sys.stdout.write(open(sys.argv[1]).read())", str(printed)),
        fold_perf_script=True,
    )
    monkeypatch.setattr(perf_profile_cmd, "_plan", lambda *_a, **_k: plan)
    return recording


def _perf_sample(comm: str, pid: int, frames: list[tuple[str, str]]) -> str:
    """One ``perf script -F comm,pid,ip,sym,srcline`` sample block, leaf first."""
    chain = "".join(f"\t    55d5c0b1c2d{i} {sym}\n  {src}\n" for i, (sym, src) in enumerate(frames))
    return f"{comm:>16} {pid:5d} \n{chain}\n"


def test_a_converted_recording_is_folded_stored_and_removed(repo, monkeypatch) -> None:
    app = (repo / "src" / "app.py").as_posix()
    text = _perf_sample("app", 41, [("build", f"{app}:2"), ("main", "??:0")]) * 40 + _perf_sample(
        "cargo", 40, [("cargo::ops::run", "/root/.cargo/src/run.rs:9")]
    )
    recording = _recorded(monkeypatch, repo, text)

    result = _profile("--no-baseline", "--format", "json", "--", "app", "build")

    assert result.exit_code == 0, (result.stdout, result.stderr)
    doc = json.loads(result.stdout)
    assert doc["status"] == "profiled" and doc["evidence"]["matched"] == 1, doc
    (row,) = doc["measured"]["measured"]["rows"]
    assert row["symbol_id"] == "src/app.py::build"
    # cargo ran no checkout code: its samples stay out and the notes name it.
    assert any("cargo" in note for note in doc["notes"])
    folded = (repo / ".repowise" / "app-build.collapsed").read_text(encoding="utf-8")
    assert folded == f"main;build ({app}:2) 40\n"
    assert not recording.exists()


def test_a_binary_without_line_tables_is_refused_with_the_build_setting(repo, monkeypatch) -> None:
    _recorded(monkeypatch, repo, _perf_sample("app", 41, [("app::build", "??:0")]))

    result = _profile("--no-baseline", "--format", "json", "--", "app", "build")

    assert result.exit_code == 2
    doc = json.loads(result.stdout)
    assert doc["status"] == "no_profile" and "line-tables-only" in doc["message"]
    assert not (repo / ".repowise" / "app-build.collapsed").exists()


def test_a_conversion_that_fails_stores_nothing_and_leaves_no_recording(repo, monkeypatch) -> None:
    recording = _recorded(monkeypatch, repo, "")
    plan = perf_profile_cmd._plan()
    failing = replace(plan, convert=(sys.executable, "-c", "import sys;sys.stderr.write('bad data');sys.exit(4)"))
    monkeypatch.setattr(perf_profile_cmd, "_plan", lambda *_a, **_k: failing)

    result = _profile("--no-baseline", "--format", "json", "--", "app", "build")

    assert result.exit_code == 2
    doc = json.loads(result.stdout)
    assert doc["status"] == "convert_failed" and "bad data" in doc["output_tail"]
    assert not recording.exists() and not (repo / plan.profile).exists()


# -- a short Python run sampled again every 1 ms ---------------------------------

#: Writes a pyinstrument-shaped speedscope profile of ``src/app.py::build``:
#: ``<out> <samples> <seconds per sample> <app.py>``.
_WRITE_SPEEDSCOPE = (
    "import json,sys;o,n,w,f=sys.argv[1],int(sys.argv[2]),float(sys.argv[3]),sys.argv[4];"
    "json.dump({chr(36)+'schema':'https://www.speedscope.app/file-format-schema.json',"
    "'exporter':'pyinstrument@5.0.0','profiles':[{'type':'sampled','name':'python','unit':'seconds',"
    "'startValue':0,'endValue':n*w,'samples':[[0,1]]*n,'weights':[w]*n}],"
    "'shared':{'frames':[{'name':'main','file':f,'line':1},{'name':'build','file':f,'line':1}]}},"
    "open(o,'w'))"
)


def _short_run(
    monkeypatch: pytest.MonkeyPatch, root: Path, *, samples: int, fine_exit: str = "0"
) -> Path:
    """Plan a pyinstrument-shaped run of *samples* samples at 10 ms whose 1 ms run
    writes 1,000; return the profile's path."""
    profile = ".repowise/app-build.speedscope.json"
    out, app = str(root / profile), str(root / "src" / "app.py")
    plan = ProfilePlan(
        language="python",
        profiler="pyinstrument",
        run=(sys.executable, "-c", _WRITE_SPEEDSCOPE, out, str(samples), "0.01", app),
        profile=profile,
        input_format="speedscope",
        value_kind=None,
        workload="app build",
        workload_class="entry_point",
        timed=(sys.executable, "-c", "pass"),
        fine_run=(
            sys.executable, "-c", _WRITE_SPEEDSCOPE + f";sys.exit({fine_exit})",
            out, "1000", "0.001", app,
        ),
    )  # fmt: skip
    monkeypatch.setattr(perf_profile_cmd, "_plan", lambda *_a, **_k: plan)
    return root / profile


def test_a_short_run_is_profiled_again_every_millisecond_and_merged(repo, monkeypatch) -> None:
    path = _short_run(monkeypatch, repo, samples=40)

    doc = json.loads(_profile("--no-baseline", "--format", "json", "--", "app", "build").stdout)

    assert doc["status"] == "profiled", doc
    stored = json.loads(path.read_text(encoding="utf-8"))
    # Three 1 ms runs reach 3,000 samples; the 10 ms run is not among them.
    assert [len(p["samples"]) for p in stored["profiles"]] == [1000, 1000, 1000]
    assert len(stored["shared"]["frames"]) == 2
    # The times are one average run's: 1,000 samples of 1 ms.
    assert sum(sum(p["weights"]) for p in stored["profiles"]) == pytest.approx(1.0)
    assert any("40 samples" in n and "ran 3 more times" in n for n in doc["notes"]), doc["notes"]
    (row,) = doc["measured"]["measured"]["rows"]
    assert row["symbol_id"] == "src/app.py::build"


def test_a_run_just_under_the_floor_is_profiled_again(repo, monkeypatch) -> None:
    path = _short_run(monkeypatch, repo, samples=599)

    doc = json.loads(_profile("--no-baseline", "--format", "json", "--", "app", "build").stdout)

    assert [len(p["samples"]) for p in json.loads(path.read_text())["profiles"]] == [1000] * 3
    assert any("599 samples" in n for n in doc["notes"]), doc["notes"]


@pytest.mark.parametrize("samples", [600, 873])
def test_a_run_with_enough_samples_runs_once(repo, monkeypatch, samples: int) -> None:
    # 873 is sqlfluff lint's 9.4 s run: its 10 ms profile ranks its top rows,
    # and a 1 ms re-sample would reorder its near-tied rows.
    path = _short_run(monkeypatch, repo, samples=samples)

    doc = json.loads(_profile("--no-baseline", "--format", "json", "--", "app", "build").stdout)

    assert [len(p["samples"]) for p in json.loads(path.read_text())["profiles"]] == [samples]
    assert not any("1 ms" in n for n in doc["notes"])


def test_rows_past_the_printed_ones_get_a_pointer() -> None:
    doc = {"status": "profiled", "class": "entry_point", "notes": ["a note"]}
    group = {"rows": [{}] * 5, "total": 7}

    lines = perf_profile_cmd._closing_lines(doc, {"measured": group})

    assert lines[0] == '2 more rows: repowise health, or get_health(include=["performance"], limit=10)'
    assert lines[1] == "a note"
    # Every ranked row printed: no pointer.
    whole = {"measured": {"rows": [{}] * 3, "total": 3}}
    assert perf_profile_cmd._closing_lines(doc, whole) == ["a note"]
    assert perf_profile_cmd._closing_lines(doc, None) == ["a note"]


def test_the_repeats_stop_at_their_cap(repo, monkeypatch) -> None:
    monkeypatch.setattr(perf_profile_cmd, "_FINE_MAX_RUNS", 2)
    path = _short_run(monkeypatch, repo, samples=40)

    doc = json.loads(_profile("--no-baseline", "--format", "json", "--", "app", "build").stdout)

    assert [len(p["samples"]) for p in json.loads(path.read_text())["profiles"]] == [1000, 1000]
    assert any("ran 2 more times" in n for n in doc["notes"])


def test_a_failing_repeat_keeps_the_first_runs_profile(repo, monkeypatch) -> None:
    path = _short_run(monkeypatch, repo, samples=40, fine_exit="1")

    doc = json.loads(_profile("--no-baseline", "--format", "json", "--", "app", "build").stdout)

    assert doc["status"] == "profiled"
    assert [len(p["samples"]) for p in json.loads(path.read_text())["profiles"]] == [40]
    assert any("a run exited 1" in n for n in doc["notes"]), doc["notes"]


def test_one_failing_repeat_discards_the_repeats_that_ran_clean(repo, monkeypatch) -> None:
    # The first 1 ms run leaves a mark and exits 0; the second finds it and exits 1.
    mark = (repo / "ran-once").as_posix()
    fail_second = f"__import__('os').path.exists('{mark}') or open('{mark}','w').close() or 0"
    path = _short_run(monkeypatch, repo, samples=40, fine_exit=fail_second)

    doc = json.loads(_profile("--no-baseline", "--format", "json", "--", "app", "build").stdout)

    assert [len(p["samples"]) for p in json.loads(path.read_text())["profiles"]] == [40]
    assert any("a run exited 1" in n for n in doc["notes"]), doc["notes"]


# -- a pyinstrument run that waited on work other threads ran ---------------------

#: A pyinstrument-shaped profile whose main thread waits in the event loop
#: (``epoll.poll``) for all but *busy* of its 1,000 samples: ``<out> <busy> <app.py>``.
_WRITE_LOOP = (
    "import json,sys;o,b,f=sys.argv[1],int(sys.argv[2]),sys.argv[3];"
    "json.dump({chr(36)+'schema':'https://www.speedscope.app/file-format-schema.json',"
    "'exporter':'pyinstrument@5.0.0','profiles':[{'type':'sampled','name':'python','unit':'seconds',"
    "'startValue':0,'endValue':10,'samples':[[0,1]]*(1000-b)+[[0,2]]*b,'weights':[0.01]*1000}],"
    "'shared':{'frames':[{'name':'main','file':f,'line':1},{'name':'epoll.poll','file':'<built-in>',"
    "'line':0},{'name':'build','file':f,'line':1}]}},open(o,'w'))"
)
#: The same, its main thread forking a worker process instead of in the loop.
_WRITE_FORK = _WRITE_LOOP.replace(
    "{'name':'epoll.poll','file':'<built-in>','line':0}",
    "{'name':'Popen._launch','file':'/usr/lib/python3.12/multiprocessing/popen_fork.py','line':66}",
)
#: A py-spy-shaped profile of py-spy's wrapper (process 9, waiting on its child) and
#: the program's two threads: the main one in the loop's select under ``main``, a
#: worker in ``build`` for *busy* of its samples, parked in its pool for the rest; then
#: the program's exit code and the wrapper's process id into the exit file:
#: ``<out> <exit file> <code> <app.py> <busy>``.
_WRITE_THREADS = (
    "import json,sys;o,e,c,f,b=sys.argv[1],sys.argv[2],sys.argv[3],sys.argv[4],int(sys.argv[5]);"
    "json.dump({chr(36)+'schema':'https://www.speedscope.app/file-format-schema.json',"
    "'exporter':'py-spy@0.4.4','profiles':["
    "{'type':'sampled','name':'Process 9 Thread 9 \"\"','unit':'seconds','startValue':0,"
    "'endValue':10,'samples':[[4,5]]*1000,'weights':[0.01]*1000},"
    "{'type':'sampled','name':'Process 10 Thread 10 \"MainThread\"','unit':'seconds','startValue':0,"
    "'endValue':10,'samples':[[0,1]]*1000,'weights':[0.01]*1000},"
    "{'type':'sampled','name':'Process 10 Thread 11 \"asyncio_0\"','unit':'seconds',"
    "'startValue':0,'endValue':10,'samples':[[2,3]]*b+[[2]]*(1000-b),'weights':[0.01]*1000}],"
    "'shared':{'frames':[{'name':'main','file':f,'line':1},"
    "{'name':'EpollSelector.select','file':'/usr/lib/python3.12/selectors.py','line':468},"
    "{'name':'_worker','file':'/usr/lib/python3.12/concurrent/futures/thread.py','line':93},"
    "{'name':'build','file':f,'line':1},{'name':'<module>','file':'<string>','line':1},"
    "{'name':'Popen._try_wait','file':'/usr/lib/python3.12/subprocess.py','line':2011}]}},"
    "open(o,'w'));open(e,'w').write(c+' 9')"
)


def _handed_off(
    monkeypatch: pytest.MonkeyPatch, root: Path, *, busy: int = 100, code: str = "0",
    threads: ProfilePlan | ProfileRefusal | None = None, worker: int = 900,
    writer: str = _WRITE_LOOP,
) -> Path:
    """Plan a pyinstrument run busy for *busy* of 1,000 samples whose py-spy plan
    of every thread exits *code*; return the profile's path."""
    profile = ".repowise/app-build.speedscope.json"
    out, app = str(root / profile), str(root / "src" / "app.py")
    exit_file = str(root / ".repowise" / "app-build.exit")
    spy = ProfilePlan(
        language="python",
        profiler="py-spy",
        run=(sys.executable, "-c", _WRITE_THREADS, out, exit_file, code, app, str(worker)),
        profile=profile,
        input_format="speedscope",
        value_kind="wall",
        workload="app build",
        workload_class="entry_point",
        timed=(sys.executable, "-c", "pass"),
        exit_file=exit_file,
    )
    plan = ProfilePlan(
        language="python",
        profiler="pyinstrument",
        run=(sys.executable, "-c", writer, out, str(busy), app),
        profile=profile,
        input_format="speedscope",
        value_kind=None,
        workload="app build",
        workload_class="entry_point",
        timed=(sys.executable, "-c", "pass"),
        threads=spy if threads is None else threads,
    )
    monkeypatch.setattr(perf_profile_cmd, "_plan", lambda *_a, **_k: plan)
    return root / profile


def test_a_run_waiting_on_other_threads_is_profiled_again_on_every_thread(repo, monkeypatch) -> None:
    path = _handed_off(monkeypatch, repo)

    doc = json.loads(_profile("--no-baseline", "--format", "json", "--", "app", "build").stdout)

    assert doc["status"] == "profiled", doc
    # The stored run is py-spy's, its two threads folded into one run.
    assert doc["profiler"] == "py-spy"
    stored = json.loads(path.read_text(encoding="utf-8"))
    # py-spy's wrapper, sampled waiting on its child at every tick, is left out.
    assert stored["exporter"] == "py-spy@0.4.4"
    assert [p["name"].split(' "')[0] for p in stored["profiles"]] == [
        "Process 10 Thread 10",
        "Process 10 Thread 11",
    ]
    assert any("90% of its run waited" in n and "2 threads" in n for n in doc["notes"]), doc
    # The worker's function ranks: the main thread never ran it.
    (row,) = doc["measured"]["measured"]["rows"]
    assert row["symbol_id"] == "src/app.py::build"
    assert not (repo / ".repowise" / "app-build.exit").exists()


def test_a_run_that_forks_workers_is_profiled_again_with_them(repo, monkeypatch) -> None:
    # A fifth of the run forks workers: their work is in no row of the main thread's profile.
    path = _handed_off(monkeypatch, repo, busy=800, writer=_WRITE_FORK)

    doc = json.loads(_profile("--no-baseline", "--format", "json", "--", "app", "build").stdout)

    assert doc["profiler"] == "py-spy"
    assert json.loads(path.read_text())["exporter"] == "py-spy@0.4.4"
    assert any("20% of its run waited" in n and "other processes" in n for n in doc["notes"])


def test_a_run_mostly_busy_on_its_own_thread_runs_once(repo, monkeypatch) -> None:
    # Under a tenth of the run handed off.
    path = _handed_off(monkeypatch, repo, busy=950)

    doc = json.loads(_profile("--no-baseline", "--format", "json", "--", "app", "build").stdout)

    assert doc["profiler"] == "pyinstrument"
    assert json.loads(path.read_text())["exporter"] == "pyinstrument@5.0.0"
    assert not any("every thread" in n for n in doc["notes"])


def test_a_failed_thread_run_keeps_the_main_threads_profile(repo, monkeypatch) -> None:
    path = _handed_off(monkeypatch, repo, code="1")

    doc = json.loads(_profile("--no-baseline", "--format", "json", "--", "app", "build").stdout)

    assert doc["status"] == "profiled" and doc["profiler"] == "pyinstrument"
    assert json.loads(path.read_text())["exporter"] == "pyinstrument@5.0.0"
    assert any("failed (the command exited 1)" in n for n in doc["notes"]), doc["notes"]


def test_without_py_spy_the_note_says_what_the_profile_misses(repo, monkeypatch) -> None:
    missing = ProfileRefusal("profiler_missing", "py-spy is not on PATH; install it, then run this again")
    _handed_off(monkeypatch, repo, threads=missing)

    doc = json.loads(_profile("--no-baseline", "--format", "json", "--", "app", "build").stdout)

    assert doc["profiler"] == "pyinstrument"
    assert any(
        "work other threads ran is not in this profile" in n and "py-spy is not on PATH" in n
        for n in doc["notes"]
    ), doc["notes"]


def test_a_loop_awaiting_its_own_io_keeps_the_main_threads_profile(repo, monkeypatch) -> None:
    # No thread but the main one ran work: the worker only ever parked in its pool.
    path = _handed_off(monkeypatch, repo, worker=0)

    doc = json.loads(_profile("--no-baseline", "--format", "json", "--", "app", "build").stdout)

    assert doc["profiler"] == "pyinstrument"
    assert json.loads(path.read_text())["exporter"] == "pyinstrument@5.0.0"
    assert any("no thread but the main one running work" in n for n in doc["notes"]), doc["notes"]


def test_the_thread_run_of_a_short_run_samples_every_millisecond() -> None:
    spy = ProfilePlan("python", "py-spy", ("py-spy", "record", "--rate", "100", "--", "app"), "p",
                      "speedscope", "wall", "app", "entry_point", ("app",))

    def first(samples: int) -> bytes:
        profile = {"type": "sampled", "samples": [[0]] * samples, "weights": [0.01] * samples}
        return json.dumps({"profiles": [profile], "shared": {"frames": []}}).encode()

    # Under 600 samples at 10 ms: too few to rank short functions, so 1 ms.
    assert perf_profile_cmd._rate_for(spy, first(400)).run[3] == "1000"
    assert perf_profile_cmd._rate_for(spy, first(600)) is spy


def test_a_refusal_records_its_status_as_the_reason(repo, monkeypatch, instrumented) -> None:
    refusal = ProfileRefusal("profiler_missing", "py-spy is not on PATH")
    monkeypatch.setattr(perf_profile_cmd, "_plan", lambda *_a, **_k: refusal)

    result, event = instrumented(perf_group, ["profile", "--format", "json", "--", "pytest"])

    assert result.exit_code == 2
    assert event["status"] == "error" and event["error_type"] == "Exit"
    assert event["extra"] == {"failure_reason": "profiler_missing"}


def test_outside_a_checkout_records_not_a_checkout(tmp_path: Path, monkeypatch, instrumented) -> None:
    monkeypatch.chdir(tmp_path)

    result, event = instrumented(perf_group, ["profile", "--", "python", "-c", "pass"])

    assert result.exit_code == 2 and "not a git checkout" in result.output
    assert event["extra"] == {"failure_reason": "not_a_checkout"}
