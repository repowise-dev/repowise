"""``repowise perf measure`` and ``perf check``: modes, exit codes and the JSON document."""

from __future__ import annotations

import json
import random
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from repowise.cli.commands import perf_cmd
from repowise.core.command_runner import CommandRun
from repowise.core.perf_measure import NOOP_COMMAND
from tests.unit._cli_runner import split_runner
from tests.unit.cli import test_evidence_cmd
from tests.unit.cli.test_evidence_cmd import _GO_BENCH, _go_bench_repo
from tests.unit.cli.test_evidence_cmd import _add as _evidence_add

_JITTER = [1.00, 1.01, 0.99, 1.02, 0.98]


def _fake_runner(
    monkeypatch,
    seconds_for: Callable[[Path, int], float],
    *,
    fail_at: int = 0,
    spawn: float = 0.001,
    failing_checks: Callable[[Path], bool | str] = lambda _cwd: False,
    probe: float = 0.02,
):
    """Patch the runner: run *i* in *cwd* takes ``seconds_for(cwd, i)``.

    The start-up probe (the no-op command) takes *spawn* seconds and is not
    recorded in the returned calls. The machine probe takes *probe* seconds.
    A behaviour check (a command starting ``check``) fails where
    *failing_checks* says, and is recorded in ``calls.checks``.
    """
    calls = _Calls()
    monkeypatch.setattr(perf_cmd, "machine_probe", lambda: probe)

    def fake(command: str, *, cwd: Path, timeout: float, measure_cpu: bool) -> CommandRun:
        if command == NOOP_COMMAND:
            return CommandRun(0, spawn, False, "", spawn)
        if command.startswith("check"):
            assert not measure_cpu
            calls.checks.append((command, cwd))
            failed = failing_checks(cwd)
            if failed == "timeout":
                return CommandRun(None, 0.1, True, "")
            return CommandRun(1 if failed else 0, 0.1, False, "FAILED test_x" if failed else "")
        assert measure_cpu
        calls.append((command, cwd))
        if fail_at and len(calls) == fail_at:
            return CommandRun(1, 0.1, False, "collected 3 items\nE   AssertionError: off by one")
        return CommandRun(0, seconds_for(cwd, len(calls)), False, "")

    monkeypatch.setattr(perf_cmd, "run_command", fake)
    return calls


class _Calls(list):
    """The timed runs, in order; ``checks`` holds the behaviour checks."""

    def __init__(self) -> None:
        super().__init__()
        self.checks: list[tuple[str, Path]] = []


def _steady(level: float) -> Callable[[Path, int], float]:
    return lambda _cwd, i: level * _JITTER[i % len(_JITTER)]


@pytest.fixture()
def repo(tmp_path: Path, monkeypatch) -> Path:
    (tmp_path / ".repowise").mkdir()
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _invoke(*args: str):
    return split_runner().invoke(perf_cmd.perf_group, ["measure", *args])


def test_save_then_against_round_trip(repo: Path, monkeypatch) -> None:
    _fake_runner(monkeypatch, _steady(1.0))
    saved = _invoke("--save", "base", "--format", "json", "--", "pytest", "-x")
    assert saved.exit_code == 0, saved.output
    doc = json.loads(saved.stdout)
    assert doc["verdict"] == "saved" and doc["base"]["runs"] == 10
    assert (repo / ".repowise" / "perf" / "base.json").is_file()

    _fake_runner(monkeypatch, _steady(0.5))
    result = _invoke("--against", "base", "--format", "json", "--", "pytest", "-x")
    assert result.exit_code == 0, result.output
    doc = json.loads(result.stdout)
    assert doc["mode"] == "before_after" and doc["verdict"] == "faster"
    assert doc["paired"] is False and doc["threshold_rule"] == "machine_drift"
    assert doc["machine_drift"] == {"base_probe_s": 0.02, "head_probe_s": 0.02, "ratio": 1.0}
    assert doc["hint"] is None
    assert doc["baseline"] == "base" and doc["command"] == "pytest -x"
    assert set(doc["ratio"]) == {"estimate", "low", "high", "q1", "q3", "confidence", "method"}
    assert doc["ratio"]["high"] < 1 - doc["threshold"]
    assert set(doc["head"]) == {
        "runs", "median_s", "samples_s", "noise", "cpu_median_s", "commit", "dirty", "cwd",
    }  # fmt: skip
    assert len(doc["head"]["samples_s"]) == 10
    assert doc["machine"] == doc["baseline_machine"]
    assert doc["machine"]["cpu_model"] == perf_cmd.machine_scope()["cpu_model"]
    assert doc["too_cheap"] is False and doc["spawn_s"] == 0.001


def test_a_slowdown_exits_one_and_prints_the_interval(repo: Path, monkeypatch) -> None:
    _fake_runner(monkeypatch, _steady(1.0))
    assert _invoke("--save", "base", "--", "pytest").exit_code == 0
    _fake_runner(monkeypatch, _steady(1.5))
    result = _invoke("--against", "base", "--", "pytest")
    assert result.exit_code == 1
    lines = result.stdout.splitlines()
    assert (
        "Slower (unpaired: runs from two different sessions, the baseline's and this one)" in lines
    )
    assert "95% interval" in result.output
    assert any(line.startswith("  machine ") for line in lines)


def test_an_unclear_change_is_noise_and_exits_zero(repo: Path, monkeypatch) -> None:
    _fake_runner(monkeypatch, _steady(1.0))
    _invoke("--save", "base", "--", "pytest")
    _fake_runner(monkeypatch, _steady(1.02))
    result = _invoke("--against", "base", "--format", "json", "--", "pytest")
    assert result.exit_code == 0
    assert json.loads(result.stdout)["verdict"] == "noise"


def test_a_machine_that_slowed_between_sessions_widens_the_band(repo: Path, monkeypatch) -> None:
    _fake_runner(monkeypatch, _steady(1.0), probe=0.020)
    assert _invoke("--save", "base", "--", "pytest").exit_code == 0
    # Head 25% slower, and the probe 25% slower with it: the machine moved.
    _fake_runner(monkeypatch, _steady(1.25), probe=0.025)
    doc = json.loads(_invoke("--against", "base", "--format", "json", "--", "pytest").stdout)
    assert doc["verdict"] == "noise" and doc["threshold"] >= 0.25
    assert doc["machine_drift"]["ratio"] == pytest.approx(1.25)
    assert "--base-dir" in doc["hint"]
    text = _invoke("--against", "base", "--", "pytest").stdout
    assert "ran 25.0% slower than in the baseline's session" in text
    assert "  hint    two sessions this far apart cannot call a change under" in text


def test_save_stores_the_probes_of_the_timed_runs_not_the_warmup(repo: Path, monkeypatch) -> None:
    _fake_runner(monkeypatch, _steady(1.0))
    count = iter(range(1, 100))
    monkeypatch.setattr(perf_cmd, "machine_probe", lambda: next(count) / 100)
    assert _invoke("--save", "base", "--warmup", "2", "--runs", "4", "--", "pytest").exit_code == 0
    stored = json.loads((repo / ".repowise" / "perf" / "base.json").read_text(encoding="utf-8"))
    assert stored["probe_samples"] == [0.03, 0.04, 0.05, 0.06]


def test_a_steady_machine_reads_as_fast_as_the_baseline(repo: Path, monkeypatch) -> None:
    _fake_runner(monkeypatch, _steady(1.0))
    _invoke("--save", "base", "--", "pytest")
    text = _invoke("--against", "base", "--", "pytest").stdout
    assert "ran as fast as in the baseline's session" in text


def _strip_probe(repo: Path) -> None:
    path = repo / ".repowise" / "perf" / "base.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw.pop("probe_samples")
    path.write_text(json.dumps(raw), encoding="utf-8")


def test_a_baseline_without_the_probe_falls_back_and_says_so(repo: Path, monkeypatch) -> None:
    _fake_runner(monkeypatch, _steady(1.0))
    _invoke("--save", "base", "--", "pytest")
    _strip_probe(repo)
    doc = json.loads(_invoke("--against", "base", "--format", "json", "--", "pytest").stdout)
    assert doc["threshold_rule"] == "split_noise" and doc["machine_drift"] is None
    assert "saved without the machine probe" in doc["hint"]


def test_a_baseline_from_another_python_falls_back_and_says_so(repo: Path, monkeypatch) -> None:
    _fake_runner(monkeypatch, _steady(1.0))
    _invoke("--save", "base", "--", "pytest")
    path = repo / ".repowise" / "perf" / "base.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["environment"]["python"] = "2.7.18"
    path.write_text(json.dumps(raw), encoding="utf-8")
    doc = json.loads(_invoke("--against", "base", "--format", "json", "--", "pytest").stdout)
    assert doc["threshold_rule"] == "split_noise"
    assert "saved under Python 2.7.18" in doc["hint"]


def test_save_warns_when_its_own_runs_spread_too_far(repo: Path, monkeypatch) -> None:
    _fake_runner(monkeypatch, lambda _cwd, i: 1.0 if i <= 6 else 1.2)
    result = _invoke("--save", "base", "--format", "json", "--", "pytest")
    assert result.exit_code == 0
    assert "moved 20% between their first and second half" in result.stderr
    _fake_runner(monkeypatch, _steady(1.0))
    assert "Warning" not in _invoke("--save", "quiet", "--format", "json", "--", "pytest").stderr


def test_paired_json_has_no_unpaired_keys(repo: Path, monkeypatch, tmp_path_factory) -> None:
    base = tmp_path_factory.mktemp("base")
    _fake_runner(monkeypatch, _steady(1.0))
    doc = json.loads(_invoke("--base-dir", str(base), "--format", "json", "--", "pytest").stdout)
    assert "hint" not in doc and "machine_drift" not in doc


def test_save_records_the_commit_and_dirty_state(repo: Path, monkeypatch) -> None:
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run([*git, "init", "-q"], cwd=repo, check=True)
    (repo / "a.txt").write_text("one", encoding="utf-8")
    subprocess.run([*git, "add", "a.txt"], cwd=repo, check=True)
    subprocess.run([*git, "commit", "-qm", "one"], cwd=repo, check=True)
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True, check=True
    ).stdout.strip()
    (repo / "a.txt").write_text("two", encoding="utf-8")

    _fake_runner(monkeypatch, _steady(1.0))
    result = _invoke("--save", "base", "--format", "json", "--", "pytest")
    doc = json.loads(result.stdout)
    assert doc["base"]["commit"] == head and doc["base"]["dirty"] is True
    stored = json.loads((repo / ".repowise" / "perf" / "base.json").read_text(encoding="utf-8"))
    assert stored["commit"] == head and stored["dirty"] is True


def test_base_dir_runs_mirrored_rounds_with_an_aa_control(
    repo: Path, tmp_path_factory, monkeypatch
) -> None:
    base_dir = tmp_path_factory.mktemp("base").resolve()
    # Noiseless runs, so the A/A band is exactly its 2% floor, and a 4%
    # speedup clears it where the 5% before-and-after floor would not.
    calls = _fake_runner(monkeypatch, lambda cwd, i: 1.0 if cwd == base_dir else 0.96)
    result = _invoke("--base-dir", str(base_dir), "--runs", "4", "--format", "json", "--", "make")
    assert result.exit_code == 0, result.output
    doc = json.loads(result.stdout)
    assert doc["mode"] == "interleaved" and doc["paired"] is True
    assert doc["threshold"] == pytest.approx(0.02) and doc["threshold_rule"] == "aa_band"
    assert doc["verdict"] == "faster"
    assert doc["control"]["runs"] == 4
    assert doc["control_ratio"] == {"median": 1.0, "q1": 1.0, "q3": 1.0}
    # The control runs in both checkouts, so it names no commit.
    assert doc["control"]["commit"] is None
    assert doc["ratio"]["q1"] == pytest.approx(0.96)
    sides = ["base" if cwd == base_dir else "head" for _cmd, cwd in calls]
    # One warmup per side, then 4 rounds of 3 runs; the control alternates
    # checkouts, so both run equally often.
    assert sides[:2] == ["base", "head"] and len(sides) == 14
    assert sides.count("base") == sides.count("head") == 7


def test_a_paired_result_on_the_band_edge_runs_more_rounds(
    repo: Path, tmp_path_factory, monkeypatch
) -> None:
    base_dir = tmp_path_factory.mktemp("base").resolve()
    seeded = random.Random
    # The session draws its round orders unseeded; seed them so the runs line up.
    monkeypatch.setattr(perf_cmd.random, "Random", lambda *a: seeded(*(a or (1,))))
    # Head runs are 1.0 or 1.06 s by turns: the interval spans the 2% band edge.
    calls = _fake_runner(
        monkeypatch, lambda cwd, i: 1.0 if cwd == base_dir else (1.06 if i % 4 < 2 else 1.0)
    )
    result = _invoke("--base-dir", str(base_dir), "--runs", "4", "--format", "json", "--", "make")
    doc = json.loads(result.stdout)
    assert doc["rounds"] == {"used": 8, "planned": 4, "extended": True}
    assert doc["ratio"]["confidence"] == pytest.approx(0.975)
    assert len(calls) == 2 + 8 * 3  # warmups, then 8 rounds of three runs
    assert "running up to 8 rounds" in result.stderr


def test_a_clean_paired_result_stays_at_its_rounds(
    repo: Path, tmp_path_factory, monkeypatch
) -> None:
    base_dir = tmp_path_factory.mktemp("base").resolve()
    _fake_runner(monkeypatch, lambda cwd, i: 1.0)
    result = _invoke("--base-dir", str(base_dir), "--runs", "4", "--", "make")
    assert result.exit_code == 0
    assert "Noise (interleaved: 4 paired rounds with an A/A control)" in result.stdout
    assert "running up to" not in result.stderr


def test_paired_text_names_the_control_and_the_aa_band(
    repo: Path, tmp_path_factory, monkeypatch
) -> None:
    base_dir = tmp_path_factory.mktemp("base").resolve()
    _fake_runner(monkeypatch, lambda cwd, i: 1.0 if cwd == base_dir else 1.5)
    result = _invoke("--base-dir", str(base_dir), "--runs", "4", "--", "make")
    assert result.exit_code == 1
    lines = result.stdout.splitlines()
    assert "Slower (interleaved: 4 paired rounds with an A/A control)" in lines
    # The control runs base and head in turn: its ratios are shown, never a median time of its own.
    assert not any(line.startswith("  control ") for line in lines)
    assert any("A/A band 2.0% (control ratios median" in line for line in lines)


def test_a_base_placed_apart_from_the_head_reads_noise_and_says_where_to_put_it(
    repo: Path, tmp_path_factory, monkeypatch
) -> None:
    # An install elsewhere (a deeper path, another parent): a 20% speedup still
    # cannot be told from what the place does to a run.
    base_dir = (tmp_path_factory.mktemp("lib") / "node_modules" / "tool").resolve()
    base_dir.mkdir(parents=True)
    calls = _fake_runner(monkeypatch, lambda cwd, i: 1.0 if cwd == base_dir else 0.8)
    result = _invoke("--base-dir", str(base_dir), "--runs", "4", "--format", "json", "--", "make")
    assert result.exit_code == 0, result.output
    doc = json.loads(result.stdout)
    assert doc["verdict"] == "noise" and doc["ratio"]["estimate"] == pytest.approx(0.8)
    assert "not beside the head" in doc["placed_apart"]
    assert "beside the head" in result.stderr
    assert len(calls) == 2 + 4 * 3  # never extended: more rounds cannot move a placement
    text = _invoke("--base-dir", str(base_dir), "--runs", "4", "--", "make").stdout
    assert any(line.startswith("Noise (interleaved") for line in text.splitlines())
    assert any(line.startswith("  placed  ") for line in text.splitlines())


def test_a_base_placed_apart_never_reads_slower_and_too_cheap_still_comes_first(
    repo: Path, tmp_path_factory, monkeypatch
) -> None:
    base_dir = (tmp_path_factory.mktemp("lib") / "node_modules" / "tool").resolve()
    base_dir.mkdir(parents=True)
    _fake_runner(monkeypatch, lambda cwd, i: 1.0 if cwd == base_dir else 1.023)
    slower = _invoke("--base-dir", str(base_dir), "--runs", "4", "--format", "json", "--", "make")
    assert slower.exit_code == 0 and json.loads(slower.stdout)["verdict"] == "noise"
    _fake_runner(monkeypatch, lambda cwd, i: 0.03 if cwd == base_dir else 0.06, spawn=0.02)
    cheap = _invoke("--base-dir", str(base_dir), "--runs", "4", "--", "true")
    assert "Too cheap to time" in cheap.stdout
    assert "no Faster or Slower verdict" in cheap.stdout
    assert not any(line.startswith("  placed  ") for line in cheap.stdout.splitlines())


def test_a_base_beside_the_head_keeps_its_document(
    repo: Path, tmp_path_factory, monkeypatch
) -> None:
    base_dir = tmp_path_factory.mktemp("base").resolve()
    _fake_runner(monkeypatch, lambda cwd, i: 1.0 if cwd == base_dir else 0.8)
    result = _invoke("--base-dir", str(base_dir), "--runs", "4", "--format", "json", "--", "make")
    doc = json.loads(result.stdout)
    assert doc["verdict"] == "faster" and "placed_apart" not in doc
    assert "beside" not in result.stderr


def test_a_command_quicker_than_twice_an_empty_shell_gets_no_speed_verdict(
    repo: Path, tmp_path_factory, monkeypatch
) -> None:
    base_dir = tmp_path_factory.mktemp("base").resolve()
    _fake_runner(monkeypatch, lambda cwd, i: 0.03 if cwd == base_dir else 0.06, spawn=0.02)
    result = _invoke("--base-dir", str(base_dir), "--runs", "4", "--", "true")
    assert result.exit_code == 0, result.output
    assert any(line.startswith("Too cheap to time (") for line in result.stdout.splitlines())
    assert "an empty shell takes to start" in result.stdout


def test_against_keeps_a_baseline_too_cheap_to_time_too_cheap(repo: Path, monkeypatch) -> None:
    # The empty shell took 20 ms when the baseline was saved and 5 ms now: the
    # 30 ms base run is too cheap in the session that measured it.
    _fake_runner(monkeypatch, _steady(0.03), spawn=0.02)
    _invoke("--save", "base", "--", "make")
    _fake_runner(monkeypatch, _steady(0.06), spawn=0.005)
    result = _invoke("--against", "base", "--format", "json", "--", "make")
    assert result.exit_code == 0
    doc = json.loads(result.stdout)
    assert doc["verdict"] == "too_cheap" and doc["spawn_s"] == 0.02


def test_against_refuses_a_baseline_from_other_hardware(repo: Path, monkeypatch) -> None:
    _fake_runner(monkeypatch, _steady(1.0))
    _invoke("--save", "base", "--", "pytest")
    path = repo / ".repowise" / "perf" / "base.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["environment"]["logical_cpus"] = "1024"
    path.write_text(json.dumps(raw), encoding="utf-8")
    calls = _fake_runner(monkeypatch, _steady(1.0))
    result = _invoke("--against", "base", "--format", "json", "--", "pytest")
    assert result.exit_code == 2
    doc = json.loads(result.stdout)
    assert doc["error"] == "machine_mismatch" and "logical_cpus" in doc["message"]
    assert calls == []


def test_save_stores_the_machine_and_start_up_cost(repo: Path, monkeypatch) -> None:
    _fake_runner(monkeypatch, _steady(1.0))
    result = _invoke("--save", "base", "--format", "json", "--", "pytest")
    doc = json.loads(result.stdout)
    assert doc["spawn_s"] == 0.001 and doc["too_cheap"] is False
    stored = json.loads((repo / ".repowise" / "perf" / "base.json").read_text(encoding="utf-8"))
    assert stored["environment"]["logical_cpus"] and stored["spawn_s"] == 0.001
    assert stored["cpu_samples"] is None


def test_a_failing_run_exits_two_with_its_last_output(repo: Path, monkeypatch) -> None:
    _fake_runner(monkeypatch, _steady(1.0), fail_at=3)
    result = _invoke("--save", "base", "--format", "json", "--", "pytest")
    assert result.exit_code == 2
    doc = json.loads(result.stdout)
    assert doc["error"] == "command_failed"
    assert "base run 2 exited 1" in doc["message"]
    assert "AssertionError: off by one" in doc["message"]
    assert not (repo / ".repowise" / "perf" / "base.json").exists()


@pytest.mark.parametrize(
    ("args", "code"),
    [
        (["--", "pytest"], "usage"),
        (["--save", "a", "--against", "b", "--", "pytest"], "usage"),
        (["--against", "missing", "--", "pytest"], "baseline"),
        (["--save", "../x", "--", "pytest"], "baseline"),
        (["--save", "base\n", "--", "pytest"], "baseline"),
    ],
)
def test_refusals_exit_two_with_a_json_error(repo: Path, monkeypatch, args, code) -> None:
    calls = _fake_runner(monkeypatch, _steady(1.0))
    result = _invoke("--format", "json", *args)
    assert result.exit_code == 2
    assert json.loads(result.stdout)["error"] == code
    assert calls == []


@pytest.mark.skipif(sys.platform != "win32", reason="only cmd.exe lines hold carets")
def test_against_reads_a_baseline_saved_before_percent_signs_had_a_caret(
    repo: Path, monkeypatch
) -> None:
    _fake_runner(monkeypatch, _steady(1.0))
    _invoke("--save", "base", "--", "tool", "--format=%h")
    (saved,) = (repo / ".repowise").rglob("base.json")
    text = saved.read_text(encoding="utf-8")
    assert "%^h" in text
    saved.write_text(text.replace("%^h", "%h"), encoding="utf-8")
    result = _invoke("--against", "base", "--format", "json", "--", "tool", "--format=%h")
    assert "command_mismatch" not in result.output


def test_against_refuses_a_different_command(repo: Path, monkeypatch) -> None:
    _fake_runner(monkeypatch, _steady(1.0))
    _invoke("--save", "base", "--", "pytest", "-x")
    calls = _fake_runner(monkeypatch, _steady(1.0))
    result = _invoke("--against", "base", "--format", "json", "--", "pytest", "-k", "slow")
    assert result.exit_code == 2
    assert json.loads(result.stdout)["error"] == "command_mismatch"
    assert calls == []


def test_options_after_the_separator_belong_to_the_command(repo: Path, monkeypatch) -> None:
    calls = _fake_runner(monkeypatch, _steady(1.0))
    result = _invoke("--save", "base", "--runs", "4", "--warmup", "0", "--", "tool", "--runs", "9")
    assert result.exit_code == 0, result.output
    assert len(calls) == 4
    assert calls[0][0].endswith("tool --runs 9")


def test_base_dir_must_be_another_checkout(repo: Path, monkeypatch) -> None:
    calls = _fake_runner(monkeypatch, _steady(1.0))
    result = _invoke("--base-dir", str(repo), "--format", "json", "--", "make")
    assert result.exit_code == 2
    assert json.loads(result.stdout)["error"] == "usage"
    assert calls == []


def test_a_command_that_cannot_start_exits_two_with_a_document(repo: Path, monkeypatch) -> None:
    def broken(command: str, *, cwd: Path, timeout: float, measure_cpu: bool) -> CommandRun:
        raise FileNotFoundError("no shell")

    monkeypatch.setattr(perf_cmd, "run_command", broken)
    result = _invoke("--save", "base", "--format", "json", "--", "make")
    assert result.exit_code == 2
    assert json.loads(result.stdout)["error"] == "io_error"


def test_check_runs_on_both_sides_before_timing_and_is_reported(
    repo: Path, tmp_path_factory, monkeypatch
) -> None:
    base_dir = tmp_path_factory.mktemp("base").resolve()
    calls = _fake_runner(monkeypatch, lambda cwd, i: 1.0 if cwd == base_dir else 0.9)
    result = _invoke(
        "--base-dir", str(base_dir), "--runs", "4", "--check", "check -q", "--format", "json",
        "--", "make",
    )  # fmt: skip
    assert result.exit_code == 0, result.output
    doc = json.loads(result.stdout)
    assert doc["verdict"] == "faster"
    assert doc["check"] == {"command": "check -q", "base": "passed", "head": "passed"}
    assert calls.checks == [("check -q", base_dir), ("check -q", repo.resolve())]


def test_a_head_that_fails_its_check_gets_no_speed_verdict(
    repo: Path, tmp_path_factory, monkeypatch
) -> None:
    base_dir = tmp_path_factory.mktemp("base").resolve()
    calls = _fake_runner(
        monkeypatch,
        lambda cwd, i: 1.0 if cwd == base_dir else 0.5,
        failing_checks=lambda cwd: cwd != base_dir,
    )
    args = ("--base-dir", str(base_dir), "--check", "check -q", "--", "make")
    result = _invoke(*args)
    assert result.exit_code == 1
    assert "Behaviour changed: the check `check -q` fails on head (exit 1)" in result.stdout
    assert "FAILED test_x" in result.stdout
    assert calls == []  # nothing was timed
    doc = json.loads(_invoke("--format", "json", *args).stdout)
    assert doc["verdict"] == "behaviour_changed"
    assert (doc["check"]["base"], doc["check"]["head"]) == ("passed", "failed")


def test_a_flaky_or_unfinished_head_check_measures_nothing(
    repo: Path, tmp_path_factory, monkeypatch
) -> None:
    base_dir = tmp_path_factory.mktemp("base").resolve()
    head_runs = iter([True, False])
    calls = _fake_runner(
        monkeypatch,
        _steady(1.0),
        failing_checks=lambda cwd: cwd != base_dir and next(head_runs),
    )
    args = ("--base-dir", str(base_dir), "--check", "check -q", "--format", "json", "--", "make")
    result = _invoke(*args)
    assert result.exit_code == 2
    assert json.loads(result.stdout)["error"] == "check_flaky"
    assert calls == []

    _fake_runner(
        monkeypatch, _steady(1.0), failing_checks=lambda cwd: cwd != base_dir and "timeout"
    )
    result = _invoke(*args)
    assert result.exit_code == 2
    assert json.loads(result.stdout)["error"] == "check_timed_out"


def test_a_base_that_fails_its_check_is_refused(repo: Path, monkeypatch) -> None:
    calls = _fake_runner(monkeypatch, _steady(1.0), failing_checks=lambda _cwd: True)
    result = _invoke("--save", "base", "--check", "check -q", "--format", "json", "--", "make")
    assert result.exit_code == 2
    doc = json.loads(result.stdout)
    assert doc["error"] == "check_failed" and "fails on the base" in doc["message"]
    assert calls == [] and not (repo / ".repowise" / "perf" / "base.json").exists()


def test_against_reruns_the_check_the_baseline_passed(repo: Path, monkeypatch) -> None:
    _fake_runner(monkeypatch, _steady(1.0))
    assert _invoke("--save", "base", "--check", "check -q", "--", "make").exit_code == 0
    calls = _fake_runner(monkeypatch, _steady(1.0), failing_checks=lambda _cwd: True)
    result = _invoke("--against", "base", "--format", "json", "--", "make")
    assert result.exit_code == 1
    doc = json.loads(result.stdout)
    assert doc["verdict"] == "behaviour_changed" and doc["mode"] == "before_after"
    # A failing head check runs twice before it reads as changed behaviour.
    assert calls.checks == [("check -q", repo.resolve())] * 2 and calls == []

    _fake_runner(monkeypatch, _steady(1.0))
    passed = json.loads(_invoke("--against", "base", "--format", "json", "--", "make").stdout)
    assert passed["check"] == {"command": "check -q", "base": "passed", "head": "passed"}

    other = _invoke("--against", "base", "--check", "check -x", "--format", "json", "--", "make")
    assert other.exit_code == 2 and json.loads(other.stdout)["error"] == "check_mismatch"


def test_without_a_check_the_document_says_so(repo: Path, monkeypatch) -> None:
    _fake_runner(monkeypatch, _steady(1.0))
    _invoke("--save", "base", "--", "make")
    doc = json.loads(_invoke("--against", "base", "--format", "json", "--", "make").stdout)
    assert doc["check"] is None
    # A check the baseline was never run with says nothing about the base.
    calls = _fake_runner(monkeypatch, _steady(1.0))
    result = _invoke("--against", "base", "--check", "check -q", "--format", "json", "--", "make")
    assert result.exit_code == 2 and json.loads(result.stdout)["error"] == "check_mismatch"
    assert calls == [] and calls.checks == []


# --- perf check -------------------------------------------------------------

#: The evidence tests' small indexed git repo, shared.
indexed = test_evidence_cmd.indexed


def _check(root: Path, *args: str):
    return split_runner().invoke(
        perf_cmd.perf_group, ["check", "--path", str(root), *args]
    )


def _ingest(root: Path, head: str, text: str, name: str) -> None:
    path = root / name
    path.write_text(text)
    result = _evidence_add(
        str(path), "--workload", "go bench results ./strs", "--class", "benchmark",
        "--commit", head, "--format", "json",
    )
    assert result.exit_code == 0, result.output


def test_check_gates_on_allocations_per_op_never_on_time(indexed) -> None:
    root, _ = indexed
    head = _go_bench_repo(root)
    text = (_GO_BENCH / "bench.txt").read_text()
    _ingest(root, head, text, "before.txt")

    saved = _check(root, "--save", "base", "--format", "json")
    assert saved.exit_code == 0, saved.output
    assert json.loads(saved.stdout)["benchmarks"] == {"go bench results ./strs": 3}
    assert (root / ".repowise" / "perf" / "exact" / "base.json").is_file()

    # Nothing ran since the baseline: nothing to judge.
    same = _check(root, "--against", "base", "--format", "json")
    assert same.exit_code == 2
    assert json.loads(same.stdout)["error"] == "cannot_judge"

    # Ten times slower, allocating the same: passes.
    _ingest(root, head, text.replace("112.0 ns/op", "1120 ns/op"), "slower.txt")
    slower = _check(root, "--against", "base")
    assert slower.exit_code == 0, slower.output
    assert slower.stdout.startswith("Passed: 0 of 3 benchmarks")

    _ingest(root, head, text.replace("40 B/op\t       4 allocs/op", "48 B/op\t       6 allocs/op"),
            "more.txt")
    more = _check(root, "--against", "base", "--format", "json")
    assert more.exit_code == 1, more.output
    payload = json.loads(more.stdout)
    assert (payload["verdict"], payload["baseline"], payload["metrics"]) == (
        "regressed", "base", ["allocs_per_op"],
    )
    assert [(c["benchmark"], c["base"], c["head"]) for c in payload["regressed"]] == [
        ("example.com/gobench/strs.BenchmarkConcat/n=5", 4, 6),
    ]


def test_check_needs_one_mode_and_stored_exact_values(indexed) -> None:
    root, _ = indexed
    both = _check(root, "--save", "a", "--against", "b", "--format", "json")
    assert both.exit_code == 2 and json.loads(both.stdout)["error"] == "usage"
    empty = _check(root, "--save", "base", "--format", "json")
    assert empty.exit_code == 2 and json.loads(empty.stdout)["error"] == "no_exact_evidence"
    # No Go benchmark here: nothing to gate, and no setup target that setup never prints.
    message = json.loads(empty.stdout)["message"]
    assert "nothing to gate" in message and "target" not in message
    assert "repowise perf measure" in message
    missing = _check(root, "--against", "nope", "--format", "json")
    assert missing.exit_code == 2 and json.loads(missing.stdout)["error"] == "baseline"


def test_check_names_the_go_benchmark_target_setup_prints(indexed) -> None:
    root, _ = indexed
    _go_bench_repo(root)
    empty = _check(root, "--save", "base", "--format", "json")
    assert empty.exit_code == 2
    message = json.loads(empty.stdout)["message"]
    assert "Go benchmark results target `repowise evidence setup` prints" in message


def test_check_names_a_workload_the_baseline_lacks(indexed) -> None:
    root, _ = indexed
    head = _go_bench_repo(root)
    _ingest(root, head, (_GO_BENCH / "bench.txt").read_text(), "before.txt")
    assert _check(root, "--save", "base").exit_code == 0
    result = _check(root, "--against", "base", "--workload", "other", "--format", "json")
    assert result.exit_code == 2
    assert "has no workload 'other'" in json.loads(result.stdout)["message"]


def test_a_workload_filtered_save_keeps_the_baselines_other_workloads(indexed) -> None:
    root, _ = indexed
    head = _go_bench_repo(root)
    text = (_GO_BENCH / "bench.txt").read_text()
    _ingest(root, head, text, "before.txt")
    path = root / "other.txt"
    path.write_text(text.replace("BenchmarkJoin", "BenchmarkSplit"))
    result = _evidence_add(
        str(path), "--workload", "other", "--class", "benchmark", "--commit", head,
    )
    assert result.exit_code == 0, result.output
    assert _check(root, "--save", "base").exit_code == 0

    saved = _check(root, "--save", "base", "--workload", "other", "--format", "json")
    assert saved.exit_code == 0, saved.output
    assert json.loads(saved.stdout)["benchmarks"] == {"go bench results ./strs": 3, "other": 3}


def test_a_slower_verdict_is_a_check_result_not_an_error(repo: Path, monkeypatch, instrumented):
    _fake_runner(monkeypatch, _steady(1.0))
    assert _invoke("--save", "base", "--", "pytest").exit_code == 0
    _fake_runner(monkeypatch, _steady(1.5))

    result, event = instrumented(perf_cmd.perf_group, ["measure", "--against", "base", "--", "pytest"])

    assert result.exit_code == 1 and "Slower" in result.stdout
    assert event["status"] == "check_failed" and event["error_type"] is None
    assert event["extra"] == {"failure_reason": "slower"}


def test_two_modes_record_the_usage_refusal(repo: Path, instrumented) -> None:
    result, event = instrumented(
        perf_cmd.perf_group, ["measure", "--save", "a", "--against", "b", "--", "pytest"]
    )

    assert result.exit_code == 2
    assert event["status"] == "error"
    assert event["extra"] == {"failure_reason": "usage"}
