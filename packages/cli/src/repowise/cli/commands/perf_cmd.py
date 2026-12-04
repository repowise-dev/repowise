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
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial
from pathlib import Path

import click
from rich.markup import escape

from repowise.cli.ci import EXIT_GATE_FAILED, cannot_evaluate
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
    machine_scope,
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
    help="Run paired rounds between this checkout (base) and the current directory (head).",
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
@format_option()
@click.argument("command", nargs=-1, required=True, type=click.UNPROCESSED)
def perf_measure_command(
    save_name: str | None,
    against_name: str | None,
    base_dir: Path | None,
    runs: int,
    warmup: int,
    timeout: float,
    fmt: str,
    command: tuple[str, ...],
) -> None:
    """Run COMMAND several times and say whether a change made it faster.

    \b
        repowise perf measure --base-dir ../main-checkout -- python -m mypkg build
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
    medians, unpaired, against twice the split-half noise, at least 5%. It
    refuses a baseline taken on different hardware.

    The verdict is Faster or Slower only when the whole interval clears the
    band, else Noise. When a base run takes under twice what an empty shell
    takes to start it is Too cheap to time, with no speed verdict. CPU time
    (user + system, child processes included) is shown next to wall time.

    Exit codes: 0 saved, faster, noise or too cheap; 1 slower; 2 nothing
    could be measured (a run failed or timed out, a bad baseline, another
    machine). Every run must exit 0: a failing command is an error, never a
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
    here: Path
    runs: int
    warmup: int
    fmt: str

    def announce(self, *, paired: bool) -> None:
        notice_console(self.fmt).print(
            _plan_line(self.shown, self.runs, self.warmup, paired=paired)
        )

    def collect(self, *, side: str = "head") -> Side:
        runs = collect(self.runner, self.here, runs=self.runs, warmup=self.warmup, side=side)
        return _side(runs, self.here)

    def spawn(self) -> float | None:
        return spawn_cost(self.noop, self.here)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _save(job: _Job, name: str) -> None:
    root = _repo_root(job.here)
    baseline_path(get_repowise_dir(root), name)  # refuse a bad name before any run
    repowise_dir = ensure_repowise_dir(root)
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
    )
    path = save_baseline(repowise_dir, baseline)
    _emit_saved(baseline, path, job.fmt)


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
    job.announce(paired=False)
    head = job.collect()
    if _same_code(baseline.side, head):
        notice_console(job.fmt).print(
            "[yellow]Warning:[/yellow] base and head are the same commit with "
            "clean trees, so this compares the code with itself"
        )
    # The larger start-up cost of the two sessions: a run too cheap to time in
    # either is too cheap to compare.
    spawns = [s for s in (baseline.spawn_s, job.spawn()) if s is not None]
    result = compare(baseline.side, head, spawn_s=max(spawns, default=None))
    _emit_comparison(result, job, baseline=baseline, machine=machine)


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
    job.announce(paired=True)
    rng = random.Random()
    runs = collect_rounds(
        job.runner, base_root, job.here, rounds=job.runs, warmup=job.warmup, rng=rng
    )
    spawn_s = job.spawn()
    result = _paired(runs, base_root, job, spawn_s)
    if straddles(result):
        most = EXTEND_FACTOR * job.runs
        notice_console(job.fmt).print(
            f"The estimate is past the band but its interval is not: running up to {most} "
            "rounds in all"
        )
        runs = extend_rounds(job.runner, base_root, job.here, runs, rounds=most, rng=rng)
        result = _paired(runs, base_root, job, spawn_s)
    _emit_comparison(result, job, baseline=None, machine=machine_scope())


def _paired(
    runs: dict[RoundSide, list[CommandRun]], base_root: Path, job: _Job, spawn_s: float | None
) -> Comparison:
    control_wall, control_cpu = timings(runs["control"])
    return compare_paired(
        _side(runs["base"], base_root),
        Side(control_wall, cpu_samples=control_cpu),  # base and head in turn: no one commit
        _side(runs["head"], job.here),
        spawn_s=spawn_s,
        planned_rounds=job.runs,
    )


def _same_code(base: Side, head: Side) -> bool:
    return bool(head.commit) and head.commit == base.commit and not (head.dirty or base.dirty)


def _failure_message(exc: CommandFailedError) -> str:
    message = f"{exc}; nothing was measured. Fix the command first."
    tail = exc.run.output_tail.strip()
    return f"{message}\nLast output:\n{tail}" if tail else message


def _run_once(command: str, timeout: float, cwd: Path) -> CommandRun:
    return run_command(command, cwd=cwd, timeout=timeout, measure_cpu=True)


def _repo_root(here: Path) -> Path:
    """Where ``.repowise/`` is: the nearest one up, else the checkout root, else here."""
    found = find_repowise_repo_root(here)
    if found is not None:
        return found
    checkout = find_checkout(here)
    return checkout.root if checkout is not None else here


def _side(runs: list[CommandRun], cwd: Path) -> Side:
    samples, cpu = timings(runs)
    checkout = find_checkout(cwd)
    if checkout is None:
        return Side(samples, None, None, str(cwd), cpu)
    return Side(samples, read_head_commit(checkout.root), _dirty(checkout.root), str(cwd), cpu)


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
    result: Comparison, job: _Job, *, baseline: Baseline | None, machine: dict[str, str]
) -> None:
    measured_at = _now()
    if job.fmt == "json":
        emit_json(
            {
                **result.to_json(),
                "command": job.command,
                "baseline": baseline.name if baseline else None,
                "machine": machine,
                "measured_at": measured_at,
                "baseline_machine": baseline.environment if baseline else None,
                "baseline_measured_at": baseline.measured_at if baseline else None,
            }
        )
    else:
        for line in _comparison_lines(result):
            click.echo(line)
        click.echo(_machine_line(machine, measured_at))
        if baseline is not None and baseline.measured_at:
            click.echo(f"  baseline measured {baseline.measured_at}")
    # Informational: a slower verdict exits 1 so an agent can branch on it.
    if result.verdict == "slower":
        raise click.exceptions.Exit(_EXIT_SLOWER)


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
        how = "before and after: unpaired, runs from two sessions"
    lines = [f"{_VERDICT_LABEL[result.verdict]} ({how})", _side_line("base", result.base)]
    if result.control is not None:
        lines.append(_side_line("control", result.control))
    lines += [_side_line("head", result.head), _speed_line(result), _band_line(result)]
    if result.verdict == "too_cheap" and result.spawn_s is not None:
        lines.append(_too_cheap_line(result.base.median, result.spawn_s))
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
    if result.control_spread is not None:
        q1, q3 = result.control_spread
        source = (
            f"A/A band {result.threshold:.1%} (control ratios median "
            f"{result.control_median:.3f}, Q1 {q1:.3f} to Q3 {q3:.3f})"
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

    async with repo_index_session(repo_path) as opened:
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
        async with repo_index_session(repo_path) as opened:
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
        raise click.exceptions.Exit(EXIT_GATE_FAILED)


__all__ = ["perf_check_command", "perf_group", "perf_measure_command"]
