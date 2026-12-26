"""``repowise perf``: time a command before and after a change, and gate on exact evidence.

``perf measure`` runs only the command typed after ``--``, the way
``distill`` does; the rule that turns run times into a verdict lives in
:mod:`repowise.core.perf_measure`. ``perf check`` runs nothing: it compares
the exact values of stored benchmark runs with a saved baseline, by the rule
in :mod:`repowise.core.perf_check`.
"""

from __future__ import annotations

import random
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any, NoReturn

import click
from rich.markup import escape

from repowise.cli.ci import EXIT_GATE_FAILED, cannot_evaluate
from repowise.cli.commands.perf_profile_cmd import perf_profile_command
from repowise.cli.errors import with_reason
from repowise.cli.helpers import (
    ensure_repowise_dir,
    find_repowise_repo_root,
    get_db_url_for_repo,
    get_repowise_dir,
    reconcile_schema_best_effort,
    resolve_command_target,
    run_async,
)
from repowise.cli.output import emit_json, format_option, notice_console
from repowise.core import perf_check
from repowise.core.command_runner import (
    CommandRun,
    UnrenderableCommandError,
    render_command,
    run_command,
)
from repowise.core.git_head import find_checkout, read_head_commit
from repowise.core.perf_measure import (
    DEFAULT_RUNS,
    EXTEND_FACTOR,
    HARDWARE_KEYS,
    MIN_RUNS,
    NOOP_COMMAND,
    TOO_CHEAP_MULTIPLE,
    WIDE_UNPAIRED_BAND,
    Baseline,
    BaselineError,
    CommandFailedError,
    Comparison,
    RoundSide,
    Side,
    baseline_path,
    collect,
    collect_rounds,
    compare,
    compare_paired,
    extend_rounds,
    load_baseline,
    machine_mismatch,
    machine_probe,
    machine_scope,
    placed_apart,
    save_baseline,
    spawn_cost,
    split_noise,
    straddles,
    timings,
    too_cheap,
)

_DEFAULT_TIMEOUT = 600.0
#: A slower verdict. Informational: an agent branches on it; nothing gates on it.
_EXIT_SLOWER = 1
_VERDICT_LABEL = {
    "faster": "Faster",
    "slower": "Slower",
    "noise": "Noise",
    "too_cheap": "Too cheap to time",
}


@click.group("perf")
def perf_group() -> None:
    """Compare a command's wall time, or a benchmark's allocations, before and after a change."""


perf_group.add_command(perf_profile_command)


@perf_group.command(
    "measure",
    # Options are parsed only before the command, so a command that takes
    # --runs or --save of its own is never touched.
    context_settings={"ignore_unknown_options": True, "allow_interspersed_args": False},
    short_help="Time a command and say whether a change made it faster or slower.",
)
@click.option("--save", "save_name", metavar="NAME", help="Store these runs as baseline NAME.")
@click.option(
    "--against", "against_name", metavar="NAME", help="Compare these runs with baseline NAME."
)
@click.option(
    "--base-dir",
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    help="Run paired rounds between this checkout (base) and the current directory (head). "
    "Put it beside the head, e.g. ../main.",
)
@click.option(
    "--runs",
    type=click.IntRange(MIN_RUNS, 1000),
    default=DEFAULT_RUNS,
    show_default=True,
    help="Timed runs per side (rounds, with --base-dir).",
)
@click.option(
    "--warmup",
    type=click.IntRange(0, 100),
    default=1,
    show_default=True,
    help="Untimed runs per side before the timed ones.",
)
@click.option(
    "--timeout",
    type=click.FloatRange(min=0, min_open=True),
    default=_DEFAULT_TIMEOUT,
    show_default=True,
    help="Seconds one run may take before it is killed.",
)
@click.option(
    "--check",
    "check",
    metavar="CMD",
    help=(
        "A behaviour check (the tests covering the change) run once on each side "
        "before timing. A side whose check fails gets no speed verdict."
    ),
)
@format_option()
@click.argument("command", nargs=-1, required=True, type=click.UNPROCESSED)
def perf_measure_command(
    save_name: str | None,
    against_name: str | None,
    base_dir: Path | None,
    runs: int,
    warmup: int,
    timeout: float,
    check: str | None,
    fmt: str,
    command: tuple[str, ...],
) -> None:
    """Run COMMAND several times and say whether a change made it faster.

    \b
        repowise perf measure --base-dir ../main-checkout -- python -m mypkg build
        repowise perf measure --base-dir ../main --check "pytest tests/test_x.py" -- mypkg run
        repowise perf measure --save base -- pytest tests/test_parse.py
        <edit the code>
        repowise perf measure --against base -- pytest tests/test_parse.py

    Pick one mode. --base-dir (paired, the stronger) runs rounds of base,
    head and an A/A control that repeats base or head in turn, each pair of
    rounds in a random order and then that order with head and base swapped.
    The speed is the median of the per-round head/base ratios with a 95%
    bootstrap interval; the A/A band is how far the control ratios' median
    sits from 1, at least 2%. A noise whose estimate is past the band runs up
    to twice --runs rounds and is decided again at 97.5%. --save stores runs in
    .repowise/perf/NAME.json with the commit, the machine and whether the
    tree was dirty; --against runs the same command again and compares the
    medians, unpaired, across two different sessions. Each of those runs
    follows a short CPU probe, the same code in both sessions: the band is how
    far the probe moved between them plus the split-half lean, never under
    twice the split-half noise or 5%.
    It refuses a baseline taken on different hardware.

    The verdict is Faster or Slower only when the whole interval clears the
    band, else Noise. With --base-dir, base and head must sit side by side
    (../main beside this checkout, on one filesystem): placed apart the
    verdict is Noise, since where a checkout sits can move its time. When a base run takes under twice what an empty shell
    takes to start it is Too cheap to time, with no speed verdict. CPU time
    (user + system, child processes included) is shown next to wall time.

    --check runs a behaviour check once on each side before timing: when it
    fails on head twice the verdict is Behaviour changed and nothing is timed.
    A base that fails its check, or a head check that times out or passes on
    its second run (flaky), is refused. --save stores the check and
    --against reruns the check the baseline passed and refuses any other.

    Exit codes: 0 saved, faster, noise or too cheap; 1 slower or behaviour
    changed; 2 nothing could be measured (a run failed or timed out, a bad
    baseline, another machine, a base that fails its check). Every run must exit 0: a failing command is an error, never a
    timing. Wall time is noisy, so the exit code is informational: do not
    gate CI on it.
    """
    modes = [m for m in (save_name, against_name, base_dir) if m is not None]
    if len(modes) != 1:
        cannot_evaluate(fmt, "usage", "pass exactly one of --save, --against or --base-dir")
    try:
        command_str = render_command(command)
    except UnrenderableCommandError as exc:
        cannot_evaluate(fmt, "unrenderable_command", str(exc))

    here = Path.cwd().resolve()
    job = _Job(
        command=command_str,
        # As typed, for the progress line; the rendered line carries cmd.exe escapes.
        shown=" ".join(command),
        runner=partial(_run_once, command_str, timeout),
        noop=partial(_run_once, NOOP_COMMAND, timeout),
        check=check,
        timeout=timeout,
        here=here,
        runs=runs,
        warmup=warmup,
        fmt=fmt,
    )
    try:
        if save_name is not None:
            _save(job, save_name)
        elif against_name is not None:
            _against(job, against_name)
        else:
            assert base_dir is not None
            _interleaved(job, base_dir.resolve())
    except CommandFailedError as exc:
        cannot_evaluate(fmt, "command_failed", _failure_message(exc))
    except BaselineError as exc:
        cannot_evaluate(fmt, "baseline", str(exc))
    except OSError as exc:
        cannot_evaluate(fmt, "io_error", f"could not run or store the measurement: {exc}")
    except ValueError as exc:
        # A run the clock timed at 0 s has no ratio; never let it read as exit 1 (slower).
        cannot_evaluate(fmt, "unmeasurable", f"the run times cannot be compared: {exc}")
    except KeyboardInterrupt:
        cannot_evaluate(fmt, "interrupted", "interrupted; nothing was measured or saved")


@dataclass(frozen=True)
class _Job:
    """One invocation's command and settings, shared by the three modes."""

    command: str
    shown: str
    runner: Callable[[Path], CommandRun]
    #: The same runner bound to an empty command, for the start-up cost.
    noop: Callable[[Path], CommandRun]
    #: The behaviour check typed with ``--check``.
    check: str | None
    timeout: float
    here: Path
    runs: int
    warmup: int
    fmt: str

    def announce(self, *, paired: bool) -> None:
        notice_console(self.fmt).print(
            _plan_line(self.shown, self.runs, self.warmup, paired=paired)
        )

    def collect(self, *, side: str = "head") -> Side:
        """Unpaired runs, each timed right after a :func:`machine_probe`."""
        probes: list[float] = []

        def probed(cwd: Path) -> CommandRun:
            probes.append(machine_probe())
            return self.runner(cwd)

        runs = collect(probed, self.here, runs=self.runs, warmup=self.warmup, side=side)
        # Warmup runs were probed too; keep the probes of the timed runs.
        return _side(runs, self.here, probes[-len(runs) :])

    def spawn(self) -> float | None:
        return spawn_cost(self.noop, self.here)

    def run_check(self, check: str, cwd: Path) -> CommandRun:
        notice_console(self.fmt).print(f"[dim]Checking behaviour in {escape(str(cwd))}[/dim]")
        return run_command(check, cwd=cwd, timeout=self.timeout, measure_cpu=False)

    def refuse_failing_base(self, check: str, cwd: Path) -> None:
        """Run *check* on the base; a base that fails it has nothing to compare against."""
        run = self.run_check(check, cwd)
        if not run.ok:
            cannot_evaluate(
                self.fmt,
                "check_failed",
                _with_tail(
                    f"the check `{check}` fails on the base ({_how(run)}); fix it "
                    "before timing, or the comparison has no behaviour to keep",
                    run,
                ),
            )

    def check_head(self, check: str, base: str | None, *, baseline: str | None) -> dict[str, Any]:
        """Run *check* on head; exit with ``behaviour_changed`` when it fails twice.

        A check that does not finish, or fails once and then passes, cannot
        say whether behaviour changed: nothing is measured (exit 2).
        """
        run = self.run_check(check, self.here)
        if run.ok:
            return _check_doc(check, base)
        if run.timed_out:
            cannot_evaluate(
                self.fmt,
                "check_timed_out",
                f"the check `{check}` did not finish on head within {self.timeout:g} s; "
                "nothing was timed. Raise --timeout",
            )
        again = self.run_check(check, self.here)
        if again.ok:
            cannot_evaluate(
                self.fmt,
                "check_flaky",
                _with_tail(
                    f"the check `{check}` failed on head, then passed when run again: a "
                    "flaky check cannot say whether behaviour changed; nothing was timed",
                    run,
                ),
            )
        _emit_behaviour_changed(self, check, again, base, baseline=baseline)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _save(job: _Job, name: str) -> None:
    baseline, path = save_runs(job, name)
    _emit_saved(baseline, path, job.fmt)


def save_runs(job: _Job, name: str, *, checked: bool = False) -> tuple[Baseline, Path]:
    """Time *job* and store it as baseline *name*. *checked*: its check already
    passed in this session (``perf profile`` runs it before profiling), so it is
    stored without running it again."""
    root = _repo_root(job.here)
    baseline_path(get_repowise_dir(root), name)  # refuse a bad name before any run
    repowise_dir = ensure_repowise_dir(root)
    if job.check and not checked:
        job.refuse_failing_base(job.check, job.here)
    job.announce(paired=False)
    side = job.collect(side="base")
    baseline = Baseline(
        name=name,
        command=job.command,
        warmup=job.warmup,
        measured_at=_now(),
        side=side,
        environment=machine_scope(),
        spawn_s=job.spawn(),
        check=job.check,
    )
    path = save_baseline(repowise_dir, baseline)
    spread = split_noise(side.samples)
    if spread >= WIDE_UNPAIRED_BAND:
        notice_console(job.fmt).print(
            f"[yellow]Warning:[/yellow] these runs moved {spread:.0%} between their first and "
            "second half, so a comparison against them cannot call a change under that. Save "
            "again when the machine is quieter, or use --base-dir for a paired comparison"
        )
    return baseline, path


def _against(job: _Job, name: str) -> None:
    baseline = load_baseline(get_repowise_dir(_repo_root(job.here)), name)
    if baseline.command != job.command:
        cannot_evaluate(
            job.fmt,
            "command_mismatch",
            f"baseline {name!r} timed `{baseline.command}`, not "
            f"`{job.command}`; compare the same command or save a new baseline",
        )
    machine = machine_scope()
    _check_machine(job.fmt, baseline.environment, machine)
    check = _against_check(job, baseline)
    checked = None
    if check:
        checked = job.check_head(check, "passed", baseline=baseline.name)
    job.announce(paired=False)
    head = job.collect()
    if _same_code(baseline.side, head):
        notice_console(job.fmt).print(
            "[yellow]Warning:[/yellow] base and head are the same commit with "
            "clean trees, so this compares the code with itself"
        )
    other_python = _other_python(baseline.environment, machine)
    if other_python:
        # The probe is Python bytecode: two interpreters time it differently.
        head = replace(head, probe_samples=None)
    # The larger start-up cost of the two sessions: a run too cheap to time in
    # either is too cheap to compare.
    spawns = [s for s in (baseline.spawn_s, job.spawn()) if s is not None]
    result = compare(baseline.side, head, spawn_s=max(spawns, default=None))
    _emit_comparison(
        result,
        job,
        baseline=baseline,
        machine=machine,
        check=checked,
        hint=_unpaired_hint(result, baseline, other_python),
    )


def _other_python(saved: dict[str, str], current: dict[str, str]) -> str | None:
    """The baseline's Python version when it differs from this one's, else ``None``."""
    before, now = saved.get("python"), current.get("python")
    return before if before and now and before != now else None


def _unpaired_hint(result: Comparison, baseline: Baseline, other_python: str | None) -> str | None:
    """What to do when an unpaired result cannot say much: why the band is what it is."""
    paired_advice = "or use --base-dir with a checkout of the base for a paired comparison"
    if result.verdict == "too_cheap":
        return None
    if result.machine_drift is None:
        why = (
            f"was saved under Python {other_python}, whose machine probe this one cannot compare"
            if other_python and baseline.side.probe_samples
            else "was saved without the machine probe (an earlier version)"
        )
        return (
            f"baseline {baseline.name!r} {why}, so the band is twice the split-half noise "
            f"and cannot see how the machine changed between sessions. Save it again, {paired_advice}"
        )
    if result.verdict == "noise" and result.threshold >= WIDE_UNPAIRED_BAND:
        return (
            f"two sessions this far apart cannot call a change under {result.threshold:.0%}: "
            f"run again when the machine is quieter, {paired_advice}"
        )
    return None


def _against_check(job: _Job, baseline: Baseline) -> str | None:
    """The check to run on head: the one the baseline passed. A different one,
    or one the baseline was never checked with, is refused: a head failing it
    would say nothing about whether behaviour changed."""
    if job.check and job.check != baseline.check:
        saved = (
            f"was checked with `{baseline.check}`"
            if baseline.check
            else "was saved without a check"
        )
        cannot_evaluate(
            job.fmt,
            "check_mismatch",
            f"baseline {baseline.name!r} {saved}, not `{job.check}`; drop --check to "
            "reuse its check, or save the baseline again with this one",
        )
    return baseline.check


def _check_machine(fmt: str, saved: dict[str, str], current: dict[str, str]) -> None:
    """Refuse run times from other hardware; warn when the baseline cannot say."""
    differ = machine_mismatch(saved, current)
    if differ:
        detail = ", ".join(f"{key} {saved[key]!r} here {current[key]!r}" for key in differ)
        cannot_evaluate(
            fmt,
            "machine_mismatch",
            f"the baseline was measured on other hardware ({detail}); run times from "
            "two machines cannot be compared. Save a new baseline here, or use --base-dir",
        )
    notices = notice_console(fmt)
    if not all(saved.get(key) for key in HARDWARE_KEYS):
        notices.print(
            "[yellow]Warning:[/yellow] the baseline does not record its machine; "
            "compare only if it was measured on this one"
        )
    elif saved.get("host") != current.get("host"):
        notices.print(
            "[yellow]Warning:[/yellow] the baseline was measured on another host with "
            "the same hardware, so the comparison mixes in that machine's load"
        )


def _interleaved(job: _Job, base_root: Path) -> None:
    if base_root == job.here:
        cannot_evaluate(
            job.fmt, "usage", "--base-dir is the current directory; name another checkout"
        )
    checked = None
    if job.check:
        job.refuse_failing_base(job.check, base_root)
        checked = job.check_head(job.check, "passed", baseline=None)
    apart = placed_apart(base_root, job.here)
    if apart:
        notice_console(job.fmt).print(
            f"[yellow]Warning:[/yellow] {escape(apart)}: where a checkout sits can move "
            "its time, so this run gives no Faster or Slower verdict"
        )
    job.announce(paired=True)
    rng = random.Random()
    runs = collect_rounds(
        job.runner, base_root, job.here, rounds=job.runs, warmup=job.warmup, rng=rng
    )
    spawn_s = job.spawn()
    result = _paired(runs, base_root, job, spawn_s, apart)
    if straddles(result):
        most = EXTEND_FACTOR * job.runs
        notice_console(job.fmt).print(
            f"The estimate is past the band but its interval is not: running up to {most} "
            "rounds in all"
        )
        runs = extend_rounds(job.runner, base_root, job.here, runs, rounds=most, rng=rng)
        result = _paired(runs, base_root, job, spawn_s, apart)
    _emit_comparison(result, job, baseline=None, machine=machine_scope(), check=checked)


def _apart_words(apart: str, here: Path) -> str:
    """What a placed-apart run means and how to fix it."""
    return (
        f"{apart}. Where a checkout sits can move its time by a few percent, which the "
        "A/A control cannot see, so the verdict is Noise whatever the times say. Put a "
        f"copy of the base beside the head (in {here.parent}) and run again"
    )


def _paired(
    runs: dict[RoundSide, list[CommandRun]],
    base_root: Path,
    job: _Job,
    spawn_s: float | None,
    apart: str | None = None,
) -> Comparison:
    control_wall, control_cpu = timings(runs["control"])
    return compare_paired(
        _side(runs["base"], base_root),
        Side(control_wall, cpu_samples=control_cpu),  # base and head in turn: no one commit
        _side(runs["head"], job.here),
        spawn_s=spawn_s,
        planned_rounds=job.runs,
        apart=apart,
    )


def _same_code(base: Side, head: Side) -> bool:
    return bool(head.commit) and head.commit == base.commit and not (head.dirty or base.dirty)


def _failure_message(exc: CommandFailedError) -> str:
    return _with_tail(f"{exc}; nothing was measured. Fix the command first.", exc.run)


def _with_tail(message: str, run: CommandRun) -> str:
    tail = run.output_tail.strip()
    return f"{message}\nLast output:\n{tail}" if tail else message


def _how(run: CommandRun) -> str:
    return "timed out" if run.timed_out else f"exit {run.exit_code}"


def _check_doc(check: str, base: str | None, head: str = "passed") -> dict[str, Any]:
    """The ``check`` part of the JSON: the command and how each side did
    (``passed``, ``failed``, or ``None`` when that side was not checked)."""
    return {"command": check, "base": base, "head": head}


def _emit_behaviour_changed(
    job: _Job, check: str, run: CommandRun, base: str | None, *, baseline: str | None
) -> NoReturn:
    """Head fails the check: no speed verdict, exit 1."""
    if job.fmt == "json":
        emit_json(
            {
                "mode": "before_after" if baseline else "interleaved",
                "verdict": "behaviour_changed",
                "command": job.command,
                "baseline": baseline,
                "check": {
                    **_check_doc(check, base, "failed"),
                    "exit_code": run.exit_code,
                    "timed_out": run.timed_out,
                    "output_tail": run.output_tail,
                },
            }
        )
    else:
        click.echo(
            _with_tail(
                f"Behaviour changed: the check `{check}` fails on head ({_how(run)}), "
                "so there is no speed verdict. Fix the behaviour, then time it.",
                run,
            )
        )
    raise _verdict_exit(_EXIT_SLOWER, "behaviour_changed")


def _verdict_exit(code: int, verdict: str) -> click.exceptions.Exit:
    """The exit for a verdict the command reached: it measured and said so, so
    telemetry records ``check_failed`` with the verdict, never ``error``. Still
    a Click ``Exit``, so an embedding caller gets the code back as before."""
    exc = with_reason(click.exceptions.Exit(code), verdict)
    exc.status = "check_failed"
    return exc


def _run_once(command: str, timeout: float, cwd: Path) -> CommandRun:
    return run_command(command, cwd=cwd, timeout=timeout, measure_cpu=True)


def _repo_root(here: Path) -> Path:
    """Where ``.repowise/`` is: the nearest one up, else the checkout root, else here."""
    found = find_repowise_repo_root(here)
    if found is not None:
        return found
    checkout = find_checkout(here)
    return checkout.root if checkout is not None else here


def _side(runs: list[CommandRun], cwd: Path, probes: list[float] | None = None) -> Side:
    samples, cpu = timings(runs)
    checkout = find_checkout(cwd)
    if checkout is None:
        return Side(samples, None, None, str(cwd), cpu, probes)
    commit = read_head_commit(checkout.root)
    return Side(samples, commit, _dirty(checkout.root), str(cwd), cpu, probes)


def _dirty(root: Path) -> bool | None:
    from repowise.core.analysis.change_risk.features import working_tree_is_dirty

    try:
        return working_tree_is_dirty(str(root))
    except Exception:
        # The dirty flag is context for the reader; a git that cannot answer
        # leaves it unknown rather than failing a measurement that worked.
        return None


def _plan_line(command: str, runs: int, warmup: int, *, paired: bool) -> str:
    if paired:
        what = f"{warmup} warmup per side + {runs} rounds of base, head and an A/A control"
    else:
        what = f"{warmup} warmup + {runs} runs"
    return f"[dim]Timing `{escape(command)}`: {what}[/dim]"


def _fmt_seconds(value: float) -> str:
    return f"{value * 1000:.1f} ms" if value < 1 else f"{value:.3f} s"


def _side_line(label: str, side: Side) -> str:
    where = []
    if side.cpu_median is not None:
        where.append(f"cpu {_fmt_seconds(side.cpu_median)}")
    if side.commit:
        where.append(f"commit {side.commit[:12]}")
    if side.dirty:
        where.append("dirty tree")
    suffix = f", {', '.join(where)}" if where else ""
    return (
        f"  {label:<7} median {_fmt_seconds(side.median)} "
        f"({len(side.samples)} runs, noise {split_noise(side.samples):.1%}{suffix})"
    )


def _machine_line(machine: dict[str, str], measured_at: str) -> str:
    parts = [
        f"{machine.get('os', '?')} {machine.get('os_release', '')}".strip(),
        machine.get("arch", ""),
        f"{machine.get('logical_cpus') or '?'} logical CPUs",
        machine.get("cpu_model", ""),
        f"Python {machine.get('python', '?')}",
        measured_at[:10],
    ]
    return "  machine " + ", ".join(p for p in parts if p)


def _too_cheap_line(base_median: float, spawn_s: float) -> str:
    return (
        f"  too cheap: a base run takes {_fmt_seconds(base_median)}, under "
        f"{TOO_CHEAP_MULTIPLE:g}x the {_fmt_seconds(spawn_s)} an empty shell takes to "
        "start, so start-up noise decides the ratio. Time a larger workload."
    )


def _emit_saved(baseline: Baseline, path: Path, fmt: str) -> None:
    cheap = too_cheap(baseline.side.median, baseline.spawn_s)
    if fmt == "json":
        emit_json(
            {
                "mode": "save",
                "verdict": "saved",
                "baseline": baseline.name,
                "path": str(path),
                "command": baseline.command,
                "base": baseline.side.to_json(),
                "spawn_s": baseline.spawn_s,
                "too_cheap": cheap,
                "machine": baseline.environment,
                "measured_at": baseline.measured_at,
            }
        )
        return
    click.echo(f"Saved baseline {baseline.name!r} to {path}")
    click.echo(_side_line("base", baseline.side))
    if cheap and baseline.spawn_s is not None:
        click.echo(_too_cheap_line(baseline.side.median, baseline.spawn_s))
    click.echo(_machine_line(baseline.environment, baseline.measured_at))


def _emit_comparison(
    result: Comparison,
    job: _Job,
    *,
    baseline: Baseline | None,
    machine: dict[str, str],
    check: dict[str, Any] | None = None,
    hint: str | None = None,
) -> None:
    measured_at = _now()
    if job.fmt == "json":
        emit_json(
            {
                **result.to_json(),
                "check": check,
                "command": job.command,
                "baseline": baseline.name if baseline else None,
                "machine": machine,
                "measured_at": measured_at,
                "baseline_machine": baseline.environment if baseline else None,
                "baseline_measured_at": baseline.measured_at if baseline else None,
                # Unpaired only, so a paired document keeps exactly its keys.
                **({"hint": hint} if baseline else {}),
            }
        )
    else:
        lines = _comparison_lines(result) + ([f"  hint    {hint}"] if hint else [])
        for line in lines + _context_lines(check, machine, measured_at, baseline):
            click.echo(line)
    # Informational: a slower verdict exits 1 so an agent can branch on it.
    if result.verdict == "slower":
        raise _verdict_exit(_EXIT_SLOWER, "slower")


def _context_lines(
    check: dict[str, Any] | None,
    machine: dict[str, str],
    measured_at: str,
    baseline: Baseline | None,
) -> list[str]:
    """What the comparison ran under: the check it passed, the machine, the baseline's date."""
    lines = []
    if check is not None:
        sides = "base and head" if check["base"] else "head"
        lines.append(f"  check   `{check['command']}` passed on {sides}")
    lines.append(_machine_line(machine, measured_at))
    if baseline is not None and baseline.measured_at:
        lines.append(f"  baseline measured {baseline.measured_at}")
    return lines


def _comparison_lines(result: Comparison) -> list[str]:
    if result.paired:
        used, planned = len(result.base.samples), result.planned_rounds
        grown = (
            f" (extended from {planned}: the first interval reached past the band)"
            if planned is not None and used > planned
            else ""
        )
        how = f"interleaved: {used} paired rounds{grown} with an A/A control"
    else:
        how = "unpaired: runs from two different sessions, the baseline's and this one"
    # The A/A control runs base and head in turn, so its times are no side of
    # their own: only its ratios mean something, and the band line gives them.
    lines = [
        f"{_VERDICT_LABEL[result.verdict]} ({how})",
        _side_line("base", result.base),
        _side_line("head", result.head),
        _speed_line(result),
        _band_line(result),
    ]
    if result.verdict == "too_cheap" and result.spawn_s is not None:
        lines.append(_too_cheap_line(result.base.median, result.spawn_s))
    elif result.apart:
        lines.append(f"  placed  {_apart_words(result.apart, Path(result.head.cwd or '.'))}")
    share = result.cpu_per_wall()
    if share is not None and (result.cpu_json() or {}).get("parallel"):
        lines.append(
            f"  parallel: about {share:.1f} CPU seconds per wall second, so CPU "
            "time can drop while wall time holds"
        )
    return lines


def _speed_line(result: Comparison) -> str:
    iv = result.interval
    rounds = ""
    if result.spread is not None:
        rounds = f" (rounds Q1 {result.spread[0]:.3f} to Q3 {result.spread[1]:.3f})"
    cpu = result.cpu_json()
    cpu_part = f"; cpu head/base {cpu['ratio']:.3f}" if cpu and cpu["ratio"] else ""
    return (
        f"  speed   head/base {iv.estimate:.3f}{rounds}, {iv.confidence * 100:g}% interval "
        f"{iv.low:.3f} to {iv.high:.3f}{cpu_part}"
    )


def _band_line(result: Comparison) -> str:
    drift = result.machine_drift
    if result.control_spread is not None:
        q1, q3 = result.control_spread
        source = (
            f"A/A band {result.threshold:.1%} (control ratios median "
            f"{result.control_median:.3f}, Q1 {q1:.3f} to Q3 {q3:.3f})"
        )
    elif drift is not None:
        lean = max(split_noise(result.base.samples), split_noise(result.head.samples))
        moved = (
            "as fast as"
            if abs(drift - 1) < 0.0005
            else f"{abs(drift - 1):.1%} {'slower' if drift > 1 else 'faster'} than"
        )
        source = (
            f"band {result.threshold:.1%} (a CPU probe timed before each run ran "
            f"{moved} in the baseline's session, plus {lean:.1%} split-half lean; at least 5%)"
        )
    else:
        source = (
            f"threshold {result.threshold:.1%} (twice the split-half noise, at least 5% unpaired)"
        )
    return (
        f"  {source}: a verdict needs the interval below "
        f"{1 - result.threshold:.3f} or above {1 + result.threshold:.3f}"
    )


@perf_group.command(
    "check", short_help="Fail when a change makes a benchmark allocate more per operation."
)
@click.option(
    "--save",
    "save_name",
    metavar="NAME",
    help="Store the newest benchmark run of each workload as exact baseline NAME.",
)
@click.option(
    "--against",
    "against_name",
    metavar="NAME",
    help="Compare the newest benchmark runs with exact baseline NAME.",
)
@click.option(
    "--workload",
    default=None,
    help="Only this workload's runs. With --save, the baseline's other workloads are kept.",
)
@click.option("--path", "repo", default=None, help="Repo path (defaults to cwd / workspace primary).")
@format_option()
def perf_check_command(
    save_name: str | None,
    against_name: str | None,
    workload: str | None,
    repo: str | None,
    fmt: str,
) -> None:
    """Gate a change on exact runtime evidence: allocations per operation.

    \b
        repowise perf check --save base
        <edit the code, run the benchmarks again, repowise evidence add the results>
        repowise perf check --against base

    Reads the newest stored benchmark run of each workload (go test -bench
    -benchmem results ingested with repowise evidence add). --save stores
    their allocations per operation in .repowise/perf/exact/NAME.json, beside
    perf measure's baselines and never in place of one. --against compares
    the newest runs now with that baseline: a benchmark that allocates more
    per operation than before regresses. A workload whose newest run is still
    the saved one, not ingested since, was not run again and is not judged;
    a benchmark the run now lacks is listed as dropped.

    Timing never gates: time per operation is stored, but only exact values
    are compared. perf measure compares wall time.

    Exit codes: 0 saved, or no exact value grew; 1 a benchmark allocates more
    per operation; 2 nothing could be judged (no index, no exact value on
    both sides, a bad baseline) or a usage error.
    """
    if (save_name is None) == (against_name is None):
        cannot_evaluate(fmt, "usage", "pass exactly one of --save or --against")
    notices = notice_console(fmt)
    repo_path = resolve_command_target(path=repo).narrow(notices, command="perf", repo_option=False)
    try:
        if save_name is not None:
            perf_check.snapshot_path(get_repowise_dir(repo_path), save_name)  # refuse a bad name first
            current = _current_snapshot(repo_path, workload, fmt)
            if not current["workloads"]:
                cannot_evaluate(fmt, "no_exact_evidence", _no_exact(repo_path))
            if workload is not None:
                current = _keep_other_workloads(repo_path, save_name, current)
            path = perf_check.save_snapshot(ensure_repowise_dir(repo_path), save_name, current)
            _emit_snapshot_saved(save_name, path, current, fmt)
        else:
            assert against_name is not None
            base = perf_check.load_snapshot(get_repowise_dir(repo_path), against_name)
            if workload is not None:
                if workload not in base["workloads"]:
                    cannot_evaluate(
                        fmt, "baseline", f"baseline {against_name!r} has no workload {workload!r}"
                    )
                base = {**base, "workloads": {workload: base["workloads"][workload]}}
            head = _current_snapshot(repo_path, workload, fmt)
            result = perf_check.compare(base, head)
            if result["verdict"] == "regressed":
                result["causes"] = _regression_causes(repo_path, base, head, result["regressed"])
            _emit_check(result, against_name, fmt)
    except BaselineError as exc:
        cannot_evaluate(fmt, "baseline", str(exc))
    except OSError as exc:
        cannot_evaluate(fmt, "io_error", f"could not read or store the baseline: {exc}")


def _keep_other_workloads(repo_path: Path, name: str, current: dict) -> dict:
    """*current* (one workload) over baseline *name*'s other workloads, when it exists."""
    if not perf_check.snapshot_path(get_repowise_dir(repo_path), name).is_file():
        return current
    kept = perf_check.load_snapshot(get_repowise_dir(repo_path), name)["workloads"]
    return {**current, "workloads": dict(sorted({**kept, **current["workloads"]}.items()))}


_NO_EXACT = (
    "no stored benchmark run reports allocations per operation; run the Go benchmark "
    "results target `repowise evidence setup` prints and its ingest line, then save"
)
_NOTHING_TO_GATE = (
    "no stored benchmark run reports allocations per operation, and this repository has no "
    "Go benchmark (`go test -bench`) that `repowise evidence setup` can run, so there is "
    "nothing to gate; `repowise perf measure -- <command>` compares a command's wall time "
    "before and after a change"
)


def _no_exact(repo_path: Path) -> str:
    """Why there is nothing to save: name setup's Go benchmark results target only when it prints one."""
    head = read_head_commit(repo_path)
    # Without a commit setup offers nothing to ingest, which says nothing about the benchmarks.
    offer = run_async(_runtime_offer(repo_path, head)) if head else None
    if offer is None or any(t.get("format") in perf_check.EXACT_FORMATS for t in offer):
        return _NO_EXACT
    return _NOTHING_TO_GATE


async def _runtime_offer(repo_path: Path, head: str) -> list[dict] | None:
    from repowise.cli.helpers import repo_index_session
    from repowise.core.evidence.setup import load_runtime_offer

    async with repo_index_session(repo_path, optional=True) as opened:
        if opened is None:
            return None
        session, repo_id = opened
        return await load_runtime_offer(session, repo_id, repo_path, head)


def _current_snapshot(repo_path: Path, workload: str | None, fmt: str) -> dict:
    """The newest benchmark run of each workload with its exact values; exits 2 without an index."""
    from sqlalchemy.exc import SQLAlchemyError

    try:
        current = run_async(_read_current(repo_path, workload))
    except SQLAlchemyError as exc:
        cannot_evaluate(fmt, "store_error", f"could not read the stored evidence: {exc}")
    if current is None:
        cannot_evaluate(fmt, "no_index", "No index for this repository. Run `repowise init`.")
    return current


async def _read_current(repo_path: Path, workload: str | None) -> dict | None:
    from repowise.core.persistence import create_engine, create_session_factory, get_session
    from repowise.core.persistence.crud import (
        benchmark_results,
        get_repository_by_path,
        list_evidence_runs,
    )

    url = get_db_url_for_repo(repo_path)
    await reconcile_schema_best_effort(url)
    engine = create_engine(url)
    try:
        async with get_session(create_session_factory(engine)) as session:
            repo_row = await get_repository_by_path(session, str(repo_path))
            if repo_row is None:
                return None
            runs = await list_evidence_runs(session, repo_row.id)
            newest = perf_check.newest_runs(runs, workload)
            rows = await benchmark_results(session, [run.id for run in newest.values()])
            return perf_check.snapshot(newest, rows)
    finally:
        await engine.dispose()


def _emit_snapshot_saved(name: str, path: Path, snap: dict, fmt: str) -> None:
    counts = {w: len(v["benchmarks"]) for w, v in snap["workloads"].items()}
    if fmt == "json":
        emit_json(
            {
                "mode": "save",
                "verdict": "saved",
                "baseline": name,
                "path": str(path),
                "metrics": list(perf_check.EXACT_METRICS),
                "benchmarks": counts,
            }
        )
        return
    click.echo(f"Saved exact baseline {name!r} to {path}")
    for workload, count in counts.items():
        click.echo(f"  {workload}: {count} benchmarks")


def _regression_causes(
    repo_path: Path, base: dict, head: dict, regressed: list[dict]
) -> list[dict]:
    """Per regressed workload, the commits between the baseline's run and the run
    now that changed what its regressed benchmarks ran (``evidence.compare``'s
    cause line). Best effort: a check never fails on it."""
    from repowise.cli.helpers import repo_index_session
    from repowise.core.evidence.compare import cause_words
    from repowise.core.evidence.compare_history import benchmark_cause
    from repowise.core.persistence.crud import benchmark_results

    keys: dict[str, set[str]] = {}
    for change in regressed:
        keys.setdefault(change["workload"], set()).add(change["benchmark"])

    async def read() -> list[dict]:
        out: list[dict] = []
        async with repo_index_session(repo_path, optional=True) as opened:
            if opened is None:
                return out
            session, repo_id = opened
            for name, benchmarks in sorted(keys.items()):
                before, now = base["workloads"].get(name), head["workloads"].get(name)
                if before is None or now is None:
                    continue
                rows = await benchmark_results(session, [now["run_id"]])
                functions = sorted(
                    {r.symbol_id for r in rows if r.benchmark_key in benchmarks and r.symbol_id}
                )
                cause = await benchmark_cause(
                    session,
                    repo_id,
                    repo_path,
                    before.get("commit_sha"),
                    now.get("commit_sha"),
                    functions,
                )
                if cause is not None:
                    out.append(
                        {
                            "workload": name,
                            "line": cause_words(cause),
                            "commits": [
                                {
                                    "sha": c.sha,
                                    "subject": c.subject,
                                    "pr": c.pr,
                                    "functions": list(c.functions),
                                }
                                for c in cause.commits
                            ],
                        }
                    )
        return out

    try:
        return run_async(read())
    except Exception:  # the verdict stands without its cause
        return []


def _emit_check(result: dict, name: str, fmt: str) -> None:
    if result["verdict"] == "cannot_judge":
        cannot_evaluate(fmt, "cannot_judge", f"nothing to judge against {name!r}: {result['reason']}")
    if fmt == "json":
        emit_json({**result, "baseline": name})
    else:
        verdict = "Regressed" if result["verdict"] == "regressed" else "Passed"
        click.echo(
            f"{verdict}: {len(result['regressed'])} of {result['compared']} benchmarks "
            f"allocate more per operation than baseline {name!r}"
        )
        for change in (*result["regressed"], *result["improved"]):
            click.echo(
                f"  {change['change']:<9} {change['workload']}: {change['benchmark']} "
                f"allocs/op {change['base']:g} -> {change['head']:g}"
            )
        for cause in result.get("causes", ()):
            click.echo(f"  {cause['workload']}: {cause['line']}")
        notices = notice_console(fmt)
        dropped = [f"{d['workload']}: {d['benchmark']}" for d in result["dropped"]]
        for names, words in (
            (result["not_rerun"], "not run again since the baseline"),
            (result["missing"], "no stored run now"),
            (dropped, "benchmark gone from the run now"),
        ):
            if names:
                notices.print(f"[yellow]Not judged ({words}):[/yellow] {escape(', '.join(names))}")
        notices.print("[dim]Timing is not judged; perf measure compares wall time.[/dim]")
    if result["verdict"] == "regressed":
        raise _verdict_exit(EXIT_GATE_FAILED, "regressed")


__all__ = ["perf_check_command", "perf_group", "perf_measure_command"]
