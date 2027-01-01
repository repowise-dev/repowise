"""``repowise perf profile``: profile a command, store what it measured, save a baseline.

One command for the loop ``evidence setup`` otherwise prints as steps: the
profiler the command's language takes (:mod:`repowise.core.evidence.profile_command`),
one run under it, ``evidence add`` of the profile (:func:`~.evidence_cmd.add_run`),
the measured rows of that run as ``repowise health`` prints them, and a
``perf measure`` baseline of the same command without the profiler
(:func:`~.perf_cmd.save_runs`), so ``perf measure --against`` checks a fix.
It installs nothing: a missing profiler is named with its install line.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
from dataclasses import replace
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any, NoReturn

import click
from rich.markup import escape

from repowise.cli.errors import with_reason
from repowise.cli.helpers import run_async
from repowise.cli.output import emit_json, format_option, notice_console
from repowise.core.evidence.ingest import FLAG_WORKLOAD_CLASSES
from repowise.core.evidence.profile_command import (
    PYTHON_PROFILERS,
    ProfilePlan,
    ProfileRefusal,
    command_tokens,
    is_root_user,
    plan_profile,
    run_environment,
    shell_word,
    stored_command,
)
from repowise.core.perf_measure import DEFAULT_RUNS, MIN_RUNS
from repowise.core.programs import user_environ

#: Exit when nothing could run: a usage error, a missing profiler, a failed run.
_EXIT_NOTHING_RAN = 2
#: Exit when the profile was read but nothing was stored, as ``evidence add``.
_EXIT_NOT_STORED = 1
_DEFAULT_TIMEOUT = 600.0
#: Rows of the run shown; the run's ``total`` says how many it ranks.
_ROWS = 5
#: A baseline the profiled run says would take longer than this is left for
#: the agent to start (an agent's shell call is often cut at 10 to 15 minutes).
_BASELINE_BUDGET_S = 900.0
#: Names of left-out processes a note lists; the rest are counted.
_DROPPED_SHOWN = 5
#: The baseline name a measured row's verify line uses (``--save before``).
BASELINE = "before"
#: A pyinstrument run with fewer samples than this at 10 ms is profiled again
#: every 1 ms: a function with 5% of the run, about what the fifth printed row
#: holds, then falls under the 30 samples (``evidence.rank_min_samples``'
#: default) ranking needs. A run at or over it ranks its top rows from the 10 ms
#: profile as it is: pyinstrument's 1 ms hook weighs on call-heavy functions, so
#: a re-sample reorders near-tied rows (sqlfluff lint, 873 samples at 10 ms:
#: ``longest_match`` 3.1% self at 10 ms, 5.7% at 1 ms), which costs precision
#: where the run could already rank. A CLI's cold start (0.5 s, 50 samples)
#: still re-samples.
_FINE_BELOW = 600
#: The 1 ms runs repeat until they hold this many samples: a function with 1% of
#: the run then holds the 30 samples ranking needs.
_FINE_SAMPLES = 3000
#: At most this many 1 ms runs, started only while they fit about this many seconds.
_FINE_MAX_RUNS = 20
_FINE_BUDGET_S = 30.0


@click.command(
    "profile",
    # Options are parsed only before the command, as ``perf measure`` does.
    context_settings={"ignore_unknown_options": True, "allow_interspersed_args": False},
    short_help="Profile a command, store what it measured and save a baseline to time a fix.",
)
@click.option(
    "--class",
    "workload_class",
    type=click.Choice(FLAG_WORKLOAD_CLASSES),
    default=None,
    help="Workload class. Default: unit_test or benchmark for a test or benchmark command, "
    "else entry_point.",
)
@click.option(
    "--workload", default=None, help="Workload name. Default: the program and its subcommand."
)
@click.option(
    "--profiler",
    type=click.Choice(PYTHON_PROFILERS),
    default=None,
    help="For a Python command: pyinstrument (in process) or py-spy (sampled from outside). "
    "Default: pyinstrument for python script.py, python -m and this repository's console "
    "scripts, py-spy for any other Python command.",
)
@click.option(
    "--save",
    "save_name",
    metavar="NAME",
    help="Baseline name. Default: before, or a name of its own when before holds another command.",
)
@click.option(
    "--no-baseline", is_flag=True, default=False, help="Profile and store only; time nothing."
)
@click.option(
    "--runs",
    type=click.IntRange(MIN_RUNS, 1000),
    default=DEFAULT_RUNS,
    show_default=True,
    help="Timed runs for the baseline.",
)
@click.option(
    "--timeout",
    type=click.FloatRange(min=0, min_open=True),
    default=_DEFAULT_TIMEOUT,
    show_default=True,
    help="Seconds one run may take before it is killed.",
)
@click.option(
    "--duration",
    type=click.FloatRange(min=0, min_open=True),
    default=None,
    metavar="SECONDS",
    help="Stop the run after this many seconds, as Ctrl-C would, and store what it profiled: "
    "for a server you send requests to while it runs. Not on Windows: stop it with Ctrl-C.",
)
@click.option(
    "--check",
    metavar="CMD",
    help="A behaviour check (the tests of the code you will change), run once before "
    "profiling and stored with the baseline, so --against reruns it.",
)
@format_option()
@click.argument("command", nargs=-1, required=True, type=click.UNPROCESSED)
def perf_profile_command(
    workload_class: str | None,
    workload: str | None,
    profiler: str | None,
    save_name: str | None,
    no_baseline: bool,
    runs: int,
    timeout: float,
    duration: float | None,
    check: str | None,
    fmt: str,
    command: tuple[str, ...],
) -> None:
    """Profile COMMAND once, store the profile, show what it measured, and save a baseline.

    \b
        repowise perf profile -- python app.py build
        repowise perf profile --check "pytest tests/test_build.py" -- mytool build
        repowise perf profile --class entry_point -- go test -run TestEndToEnd ./app
        repowise perf profile -- node bin/cli.js build
        repowise perf profile -- java -cp build/libs/app.jar com.acme.Main build
        repowise perf profile -- cargo run --release -- build
        repowise perf profile --duration 60 -- gunicorn app:app
        <fix the code>
        repowise perf measure --against before -- mytool build

    The profiler follows the command: pyinstrument in process for python
    script.py, python -m and this repository's console scripts, py-spy for any
    other Python command, go test -cpuprofile for go test, node --cpu-prof
    for node, async-profiler (when asprof is on PATH) or JDK Flight Recorder
    for java, and Linux perf for cargo run, cargo test, cargo bench and a
    binary in the checkout's target directory. A missing profiler is named
    with its install line; nothing is installed. The run must exit 0, or nothing is stored. The profile is
    stored as evidence add would (the workload, its class, the commit and the
    command without the profiler), then the run's measured rows are printed as
    repowise health prints them: the next step, why, the verdict and the
    verify line. Last, the command runs --runs more times without the profiler
    and is saved as the perf measure baseline before (when before holds
    another command, under a name of this command's own); after a fix, the
    printed perf measure --against line says Faster, Slower or Noise. An
    existing baseline of the same command is kept unless --save names one.

    A run that does not end by itself (a server) is stopped with Ctrl-C, with
    SIGTERM, or after --duration seconds: the program gets SIGINT, as Ctrl-C
    in its own terminal would, its profiler writes the profile, and the run is
    stored as it stands, without its exit code checked, a stored command or a
    baseline, and as a load test unless --class names a class. A second Ctrl-C aborts and stores nothing. A profiler that writes
    only when the program exits (node --cpu-prof) needs a program that exits
    cleanly on SIGINT. On Windows the console sends Ctrl-C to the program itself
    and --duration is refused.

    Exit codes: 0 stored (and the baseline saved, kept or skipped); 1 the
    profile was read but nothing was stored; 2 nothing could run (a usage
    error, no index, a missing profiler, a run that failed) or the baseline
    could not be saved.
    """
    from repowise.cli.commands.perf_cmd import _repo_root
    from repowise.core.git_head import find_checkout, read_head_commit

    tokens = command_tokens(command)
    if isinstance(tokens, ProfileRefusal):
        _refused(tokens, fmt)
    if duration is not None and (why := _duration_refusal(duration, timeout)):
        _refused(ProfileRefusal("usage", why), fmt, reason="duration_refused")
    here = Path.cwd().resolve()
    root = _repo_root(here)
    checkout = find_checkout(here)
    head = read_head_commit(checkout.root) if checkout is not None else None
    if head is None:
        _refused(
            ProfileRefusal("usage", "not a git checkout: evidence needs the commit it measured"),
            fmt,
            reason="not_a_checkout",
        )
    if not _indexed(root):
        _refused(
            ProfileRefusal(
                "no_index",
                "this repository has no index to join the profile to: run `repowise init --yes "
                "--no-prose` (no API key), then this again",
            ),
            fmt,
        )
    plan = _plan(tokens, root, profiler, workload, workload_class)
    if isinstance(plan, ProfileRefusal):
        _refused(plan, fmt)
    _Profile(plan, root, here, (checkout.root, head), fmt, timeout, duration).run(
        check=check,
        save_name=save_name,
        no_baseline=no_baseline,
        runs=runs,
        class_inferred=workload_class is None,
    )


def _duration_refusal(duration: float, timeout: float) -> str | None:
    """Why --duration *duration* cannot run, or None."""
    if os.name == "nt":
        return (
            "--duration stops the run with SIGINT, which Windows cannot send to one program: "
            "leave it out and stop the run with Ctrl-C"
        )
    if not duration < timeout:  # a NaN too
        return (
            f"--duration ({duration:g} s) must be shorter than --timeout ({timeout:g} s): the "
            "program needs time after it is stopped to exit and write its profile"
        )
    return None


def _plan(
    tokens: tuple[str, ...],
    root: Path,
    profiler: str | None,
    workload: str | None,
    workload_class: str | None,
) -> ProfilePlan | ProfileRefusal:
    from repowise.core.entries.programs import console_scripts

    return plan_profile(
        tokens,
        repo_root=root,
        which=shutil.which,
        imports=_imports,
        console_scripts=console_scripts(root),
        profiler=profiler,
        workload=workload,
        workload_class=workload_class,
        is_root=is_root_user(),
    )


def _imports(launcher: tuple[str, ...] | list[str], module: str) -> bool:
    """Whether ``<launcher> -c "import <module>"`` succeeds: the profiler is where the program runs."""
    # Resolved on PATH as the shell will: Windows' CreateProcess looks beside
    # repowise's own python first, which would answer for the wrong interpreter.
    head, *rest = launcher
    try:
        done = subprocess.run(
            [shutil.which(head) or head, *rest, "-c", f"import {module}"],
            env=user_environ(),
            capture_output=True,
            timeout=120,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0


def _indexed(root: Path) -> bool:
    from repowise.cli.helpers import repo_index_session

    async def _do() -> bool:
        async with repo_index_session(root) as opened:
            return opened is not None

    try:
        return bool(run_async(_do()))
    except Exception:
        return False


def _handed_off(profile: bytes) -> str | None:
    """Why a pyinstrument *profile* (the main thread alone) left work out: it
    waited on an event loop, on work in flight on other threads, or on other
    processes for :data:`~repowise.core.evidence.profile_convert.HANDED_OFF` of
    its run or more. None otherwise, and for a file ingest will refuse (it names
    what is wrong)."""
    from repowise.core.evidence.format_v1 import EvidenceFormatError
    from repowise.core.evidence.profile_convert import HANDED_OFF, handed_off_share
    from repowise.core.evidence.profile_formats import speedscope

    try:
        share = handed_off_share(speedscope.read(profile))
    except (EvidenceFormatError, ValueError):
        return None
    if share < HANDED_OFF:
        return None
    return (
        f"pyinstrument samples the main thread alone, and {share:.0%} of its run waited on "
        "an event loop, on work in flight on other threads, or on other processes"
    )


def _rate_for(threads: ProfilePlan, first: bytes) -> ProfilePlan:
    """*threads* (py-spy's plan) sampling every 1 ms when the first run held under
    :data:`_FINE_BELOW` samples, too few to rank short functions at 10 ms (the
    re-sample :meth:`_Profile._sample_finely` would have run); as it is otherwise."""
    import json

    from repowise.core.evidence.profile_command import profile_samples, sampled_finely

    try:
        held = profile_samples(json.loads(first))
    except (ValueError, TypeError, AttributeError):
        return threads
    return sampled_finely(threads) if held < _FINE_BELOW else threads


def _refused(refusal: ProfileRefusal, fmt: str, *, reason: str | None = None) -> NoReturn:
    """Say why nothing ran and what to do, then exit 2. *reason* names a
    ``usage`` refusal more closely for telemetry; the output is the same."""
    if fmt == "json":
        emit_json(
            {
                "status": refusal.status,
                "message": refusal.message,
                **({"install": list(refusal.install)} if refusal.install else {}),
                **({"language": refusal.language} if refusal.language else {}),
            }
        )
    else:
        notices = notice_console(fmt)
        notices.print(f"[red]{escape(refusal.message)}[/red]")
        for line in refusal.install:
            notices.print(f"  {escape(line)}")
    raise with_reason(click.exceptions.Exit(_EXIT_NOTHING_RAN), reason or refusal.status)


class _Profile:
    """One ``perf profile`` invocation: the plan, where it runs, and its output."""

    def __init__(
        self,
        plan: ProfilePlan,
        root: Path,
        here: Path,
        checkout: tuple[Path, str],
        fmt: str,
        timeout: float,
        duration: float | None = None,
    ) -> None:
        self.plan, self.root, self.here = plan, root, here
        self.checkout, self.head = checkout
        self.fmt, self.timeout, self.duration = fmt, timeout, duration
        #: The profiled run was stopped (Ctrl-C, SIGTERM or --duration), not run to its end.
        self.stopped = False
        self.notices = notice_console(fmt)
        self.notes: list[str] = list(plan.notes)
        self.command = stored_command(plan.timed)
        #: When the profiled run started: the stored run's measurement time.
        self.started: datetime | None = None
        #: The process id py-spy's wrapper wrote (:meth:`_spy_run`).
        self._wrapper_pid = 0

    def run(
        self,
        *,
        check: str | None,
        save_name: str | None,
        no_baseline: bool,
        runs: int,
        class_inferred: bool,
    ) -> None:
        from repowise.core.command_runner import UnrenderableCommandError, render_command

        try:
            timed = render_command(self.plan.timed)
            profiled = render_command(self.plan.run)
        except UnrenderableCommandError as exc:
            self.fail("unrenderable_command", str(exc))
        job = self._job(timed, check, runs)
        if check:
            job.refuse_failing_base(check, self.here)
        seconds = self._profiled(profiled, class_inferred)
        payload = self._ingest()
        doc: dict[str, Any] = {
            "status": "profiled" if payload.get("stored") else "not_stored",
            "command": self.command,
            "workload": self.plan.workload,
            "class": self.plan.workload_class,
            "class_inferred": class_inferred,
            "language": self.plan.language,
            "profiler": self.plan.profiler,
            "profile": self.plan.profile,
            "evidence": _evidence_summary(payload),
        }
        if not payload.get("stored"):
            self.emit(doc, measured=None)
            raise with_reason(
                click.exceptions.Exit(_EXIT_NOT_STORED), payload.get("reason") or "not_stored"
            )
        measured = self._measured(payload.get("run_id"))
        doc["measured"] = measured
        baseline, retry = (
            (None, None)
            if no_baseline or self.stopped
            else self._baseline(job, save_name, seconds, runs)
        )
        doc["baseline"] = baseline
        doc["next_call"] = _next_call(self.here, baseline, retry, self.plan.timed)
        doc["notes"] = self.notes
        self.emit(doc, measured=measured)
        if retry is not None and baseline is None and retry.get("failed"):
            raise with_reason(click.exceptions.Exit(_EXIT_NOTHING_RAN), "baseline_failed")

    # -- stages ---------------------------------------------------------------

    def _profiled(self, profiled: str, class_inferred: bool) -> float:
        """Profile the run, sampled again when it needs it; its seconds."""
        try:
            seconds = self._profile(profiled, class_inferred)
            # A stopped run (a server) is not run again: it would wait to be stopped too.
            if not self.stopped and not self._sample_threads():
                self._sample_finely(seconds)
        finally:
            # A JFR recording or perf.data (hundreds of MB with DWARF stacks) never
            # outlives the run, converted or not.
            for rel in self.plan.scratch if self.plan.convert else ():
                (self.root / rel).unlink(missing_ok=True)
        if self.stopped and class_inferred:
            self._as_load_test()
        return seconds

    def _as_load_test(self) -> None:
        """A program stopped by hand is a server under the load it was sent: its
        rows are checked by running that load again, not by timing a command."""
        if self.plan.workload_class != "entry_point":
            return
        self.plan = replace(self.plan, workload_class="load_test")
        self.notes.append(
            "Stored as a load test: a server's rows are checked by profiling the same load "
            "again after the change. Pass --class to choose another."
        )

    def _job(self, timed: str, check: str | None, runs: int) -> Any:
        from repowise.cli.commands.perf_cmd import _Job, _run_once
        from repowise.core.perf_measure import NOOP_COMMAND

        return _Job(
            command=timed,
            shown=" ".join(self.plan.timed),
            runner=partial(_run_once, timed, self.timeout),
            noop=partial(_run_once, NOOP_COMMAND, self.timeout),
            check=check,
            timeout=self.timeout,
            here=self.here,
            runs=runs,
            warmup=1,
            fmt=self.fmt,
        )

    def _profile(self, profiled: str, class_inferred: bool) -> float:
        """Run the command under the profiler once; exit 2 unless it ran clean and wrote a profile."""
        from repowise.core.command_runner import run_command
        from repowise.core.git_head import read_head_commit

        plan = self.plan
        self._clean()
        workload_label = (
            f' as {plan.workload_class} "{escape(plan.workload)}"'
            if not class_inferred or plan.workload_class != "entry_point"
            else ""
        )
        self.notices.print(
            f"Profiling `{escape(' '.join(plan.timed))}` with {escape(plan.profiler)}"
            f"{workload_label}"
        )
        self.started = datetime.now(UTC)
        run = run_command(
            profiled,
            cwd=self.here,
            env=run_environment(plan, os.environ),
            timeout=self.timeout,
            stoppable=True,
            stop_after=self.duration,
        )
        self.stopped = run.stopped
        if run.timed_out:
            self.fail(
                "timed_out",
                f"the run was stopped but had not exited when --timeout ({self.timeout:g} s from "
                "its start) ended; nothing was stored"
                if run.stopped
                else f"the run did not finish within {self.timeout:g} s; nothing was stored. "
                "Raise --timeout, or stop a server with Ctrl-C or --duration",
                run,
            )
        if run.stopped:
            # Stopped by hand, the program ends however SIGINT ends it: no exit code to judge.
            if plan.exit_file:
                Path(plan.exit_file).unlink(missing_ok=True)
            self.notes.append(
                f"The run was stopped after {run.seconds:.0f} s and stored as it stands: its "
                "exit code is not checked, and a stopped run stores no command and times no "
                "baseline, since it has no end to time."
            )
        else:
            code = self._exit_code(run)
            if code != 0:
                self.fail(
                    "command_failed",
                    f"the command exited {code}; a failed run is never stored. Fix it, then "
                    "profile again",
                    run,
                )
        if plan.convert:
            self._convert(run)
        if not self._wrote_profile():
            self.fail(
                "no_profile",
                f"{plan.profiler} wrote no profile at {plan.profile} after the run was stopped: "
                "a profiler that writes on exit writes nothing when SIGINT kills the program, so "
                "make the program exit cleanly on SIGINT"
                if run.stopped
                else f"{plan.profiler} wrote no profile at {plan.profile}: the program may have "
                "handed its work to another process, or the profiler could not read it",
                run,
            )
        if read_head_commit(self.checkout) != self.head:
            self.fail("head_moved", "HEAD moved while the command ran; profile again on one commit")
        return run.seconds

    def _sample_finely(self, seconds: float) -> None:
        """Profile a short pyinstrument run again every 1 ms, and merge the runs.

        A run of *seconds* whose profile holds under :data:`_FINE_BELOW` samples
        at the recipe's 10 ms (a CLI's cold start: 0.5 s is 50 samples, fewer than
        one function needs to rank) runs again under the plan's ``fine_run``
        until the runs hold :data:`_FINE_SAMPLES`, at most :data:`_FINE_MAX_RUNS` runs and
        about :data:`_FINE_BUDGET_S` seconds. The runs merge into the one profile
        of the average run (:func:`merge_repeated_runs`), and a note says so. The
        rank floor is not lowered: the samples are more, not cheaper. When no
        repeat succeeds the first run's profile is kept, with a note.
        """
        import json

        from repowise.core.evidence.profile_command import merge_repeated_runs, profile_samples
        from repowise.core.git_head import read_head_commit

        path = self.root / self.plan.profile
        fine = self._fine_command(seconds)
        if fine is None:
            return
        first = path.read_bytes()
        try:
            held = profile_samples(json.loads(first))
        except ValueError:
            return  # ingest names what is wrong with it
        if held >= _FINE_BELOW:
            return
        docs, why = self._fine_runs(fine, path)
        if read_head_commit(self.checkout) != self.head:
            self.fail("head_moved", "HEAD moved while the command ran; profile again on one commit")
        said = f"The run held {held:,} samples at pyinstrument's 10 ms interval"
        if not docs:
            path.write_bytes(first)
            self.notes.append(
                f"{said}; profiling it again every 1 ms failed ({why}), so the 10 ms profile "
                "is stored."
            )
            return
        path.write_text(json.dumps(merge_repeated_runs(docs), separators=(",", ":")), "utf-8")
        total = sum(profile_samples(d) for d in docs)
        self.notes.append(
            f"{said}, too few to rank short functions, so it ran {len(docs)} more "
            f"time{'s' if len(docs) != 1 else ''} sampled every 1 ms: the stored profile "
            f"merges those runs ({total:,} samples), its times averaged over them."
        )

    def _sample_threads(self) -> bool:
        """Profile the command again under py-spy across every thread and process
        when the pyinstrument run handed work to other threads or processes;
        True when that profile replaced the first.

        pyinstrument samples the main thread alone, so a run that hands its work
        to ``asyncio.to_thread``, an executor or worker processes shows only the
        loop, the wait or the fork (:func:`_handed_off`). py-spy ``--idle --subprocesses`` samples every thread of every process on
        the same wall clock; the speedscope reader folds them into one run, a
        thread parked waiting for work with no repo frame counts as idle, and a
        wait on work the run sampled elsewhere counts in no bucket. py-spy's own
        wrapper process is left out (:func:`~repowise.core.evidence.profile_command.fold_threads`).
        When py-spy cannot run, its run fails, or no thread but the main one ran
        work (an event loop awaiting its own I/O), the first profile is stored,
        with a note.
        """
        from repowise.core.git_head import read_head_commit

        threads = self.plan.threads
        path = self.root / self.plan.profile
        if threads is None or not path.is_file():
            return False
        first = path.read_bytes()
        said = _handed_off(first)
        if said is None:
            return False
        if isinstance(threads, ProfileRefusal):
            self.notes.append(
                f"{said}; work other threads ran is not in this profile. {threads.message}"
            )
            return False
        spy = _rate_for(threads, first)
        count, why = self._threads_run(spy)
        if read_head_commit(self.checkout) != self.head:
            self.fail("head_moved", "HEAD moved while the command ran; profile again on one commit")
        if why is not None:
            path.write_bytes(first)
            self.notes.append(f"{said}; {why}, so the main thread's profile is stored.")
            return False
        self.plan = replace(spy, notes=self.plan.notes)
        self.notes.append(
            f"{said}, so it ran again under py-spy sampling every thread and worker process"
            f"{'' if spy is threads else ' every 1 ms'}: the stored profile folds its {count} "
            f"thread{'s' if count != 1 else ''} into one run, threads parked waiting for work "
            "count as idle, and a wait on work they ran is no wait."
        )
        return True

    def _threads_run(self, threads: ProfilePlan) -> tuple[int, str | None]:
        """Run *threads* (py-spy's plan) and keep its profile without the wrapper:
        ``(threads, None)``, or ``(0, why)`` when there is no profile to keep."""
        why = self._spy_run(threads)
        if why is not None:
            return 0, f"profiling every thread with py-spy failed ({why})"
        return self._fold(threads)

    def _fold(self, threads: ProfilePlan) -> tuple[int, str | None]:
        """Write py-spy's profile without its wrapper process (the pid after the exit code)."""
        import json

        from repowise.core.evidence.profile_command import fold_threads

        path = self.root / threads.profile
        try:
            folded = fold_threads(json.loads(path.read_bytes()), self._wrapper_pid)
        except (OSError, ValueError, KeyError, TypeError):
            folded = None
        if folded is None:
            return (
                0,
                "py-spy's profile does not name each thread's process, so its wrapper cannot be left out",
            )
        doc, count, worked = folded
        if not worked:
            return 0, "py-spy found no thread but the main one running work"
        path.write_text(json.dumps(doc, separators=(",", ":")), "utf-8")
        return count, None

    def _spy_run(self, threads: ProfilePlan) -> str | None:
        """Run *threads*; None when it ran clean and wrote a profile, else why not."""
        from repowise.core.command_runner import (
            UnrenderableCommandError,
            render_command,
            run_command,
        )

        try:
            line = render_command(threads.run)
        except UnrenderableCommandError as exc:
            return str(exc)
        path = self.root / threads.profile
        path.unlink(missing_ok=True)
        self.notices.print(
            f"Profiling `{escape(' '.join(threads.timed))}` again with py-spy, every thread"
        )
        run = run_command(line, cwd=self.here, timeout=self.timeout)
        exit_file = Path(threads.exit_file or "")
        try:
            # The wrapper writes the program's exit code, then its own process id.
            code_pid = [int(w) for w in exit_file.read_text(encoding="utf-8").split()]
            code: int | None = code_pid[0]
            self._wrapper_pid = code_pid[1]
        except (OSError, ValueError, IndexError):
            code = None
        exit_file.unlink(missing_ok=True)
        if run.timed_out:
            return f"the run did not finish within {self.timeout:g} s"
        if code is None:
            return f"py-spy exited {run.exit_code} before the program's exit was recorded"
        if code != 0:
            return f"the command exited {code}"
        return None if path.is_file() else "py-spy wrote no profile"

    def _fine_command(self, seconds: float) -> str | None:
        """The 1 ms run as a command line, when the profiled run of *seconds* may take one.

        Ceiling: a run over a third of :data:`_FINE_BUDGET_S` is not repeated, since
        pyinstrument's hook costs more at 1 ms and one repeat could pass the budget;
        such a run holds 1,000 samples at 10 ms already.
        """
        from repowise.core.command_runner import UnrenderableCommandError, render_command

        path = self.root / self.plan.profile
        if not self.plan.fine_run or seconds > _FINE_BUDGET_S / 3 or not path.is_file():
            return None
        try:
            return render_command(self.plan.fine_run)
        except UnrenderableCommandError:
            return None

    def _fine_runs(self, fine: str, path: Path) -> tuple[list[dict[str, Any]], str | None]:
        """``(profiles, why)``: the 1 ms runs' profiles, or none and why one failed.

        Any failed run discards them all, so a stored profile never mixes runs that
        did the work with one that did not. A run is killed at the budget.
        """
        import json

        from repowise.core.command_runner import run_command
        from repowise.core.evidence.profile_command import profile_samples

        docs: list[dict[str, Any]] = []
        samples, spent = 0, 0.0
        while samples < _FINE_SAMPLES and len(docs) < _FINE_MAX_RUNS:
            if docs and spent + spent / len(docs) > _FINE_BUDGET_S:
                break
            path.unlink(missing_ok=True)
            run = run_command(fine, cwd=self.here, timeout=min(self.timeout, _FINE_BUDGET_S))
            spent += run.seconds
            why = _fine_failure(run, path)
            if why is None:
                try:
                    docs.append(json.loads(path.read_bytes()))
                except ValueError:
                    why = "a run wrote an unreadable profile"
            if why is not None:
                return [], why
            samples += profile_samples(docs[-1])
        return docs, None

    def _convert(self, run: Any) -> None:
        """Write the profile from the run's recording: ``jfr print`` of a JFR
        recording, or ``perf script`` of ``perf.data`` folded into collapsed stacks.
        Exit 2 when there is no recording, the tool fails, or no frame names a
        file of the checkout."""
        from repowise.core.evidence.perf_script_fold import fold_perf_script

        plan = self.plan
        recordings = [self.root / rel for rel in plan.scratch]
        if not any(path.is_file() for path in recordings):
            self.fail(
                "no_profile",
                f"{plan.profiler} wrote no recording at {plan.scratch[0]}: the program may have "
                "handed its work to another process, or the profiler could not start",
                run,
            )
        out = self.root / plan.profile
        tool = " ".join(plan.convert[:2])
        try:
            # Ceiling: perf script's text is read whole to fold it; a run of many
            # minutes at 250 Hz is tens of MB.
            with out.open("wb") as sink:
                done = subprocess.run(
                    list(plan.convert),
                    cwd=self.here,
                    stdout=sink,
                    stderr=subprocess.PIPE,
                    timeout=self.timeout,
                    check=False,
                )
        except (OSError, subprocess.SubprocessError) as exc:
            out.unlink(missing_ok=True)
            self.fail(
                "convert_failed",
                f"`{tool}` could not convert the recording within --timeout ({self.timeout:g} s) "
                f"or could not start: {exc}. perf script reads each frame's source line, which "
                "takes long on a long run: raise --timeout",
            )
        if done.returncode != 0:
            out.unlink(missing_ok=True)
            tail = done.stderr.decode("utf-8", "replace")[-2000:]
            self.fail(
                "convert_failed",
                f"`{tool}` exited {done.returncode} converting the recording",
                SimpleNamespace(output_tail=tail),
            )
        if plan.fold_perf_script:
            fold = fold_perf_script(
                out.read_text(encoding="utf-8", errors="replace"), str(self.root.resolve())
            )
            out.write_text(fold.collapsed, encoding="utf-8")
            if fold.dropped:
                shown = ", ".join(fold.dropped[:_DROPPED_SHOWN])
                more = len(fold.dropped) - _DROPPED_SHOWN
                self.notes.append(
                    "Left out of the profile, as they ran no code of this checkout: "
                    + shown
                    + (f" and {more} more" if more > 0 else "")
                    + "."
                )
            if not fold.collapsed:
                out.unlink(missing_ok=True)
                if not fold.samples:
                    self.fail(
                        "no_profile",
                        f"{plan.profiler} recorded no call-chain samples: a run this short is "
                        "not sampled; profile a longer run",
                        run,
                    )
                self.fail(
                    "no_profile",
                    f"none of the run's {fold.samples} samples has a frame that names a file of "
                    "this checkout: the binary was most likely built without line tables. Build "
                    'with them (debug = "line-tables-only" under [profile.release] in Cargo.toml, '
                    "or CARGO_PROFILE_RELEASE_DEBUG=line-tables-only in the environment of this run "
                    "and of the baseline), then profile again",
                )

    def _exit_code(self, run: Any) -> int:
        """The program's exit code: the py-spy wrapper's file when it has one, else the run's.
        Exit 2 when py-spy failed or never started the program."""
        if self.plan.exit_file is None:
            return run.exit_code
        exit_file = Path(self.plan.exit_file)
        try:
            code = int(exit_file.read_text(encoding="utf-8").strip())
            exit_file.unlink(missing_ok=True)
            return code
        except (OSError, ValueError):
            self.fail(
                "profiler_failed",
                f"{self.plan.profiler} exited {run.exit_code} before the program's exit was "
                "recorded: a program that ends before the profiler attaches (under a second), or "
                "one the profiler may not read (see its output), is not profiled",
                run,
            )

    def _clean(self) -> None:
        """Remove what an earlier run left at the profile's paths, so it never joins this one."""
        for rel in (self.plan.profile, *self.plan.scratch):
            path = self.root / rel
            files = [c for c in path.iterdir() if c.is_file()] if path.is_dir() else [path]
            for file in files:
                file.unlink(missing_ok=True)
        if self.plan.exit_file:
            Path(self.plan.exit_file).unlink(missing_ok=True)
        (self.root / self.plan.profile).parent.mkdir(parents=True, exist_ok=True)

    def _wrote_profile(self) -> bool:
        path = self.root / self.plan.profile
        if path.is_dir():
            return any(p.is_file() for p in path.iterdir())
        return path.is_file()

    def _ingest(self) -> dict[str, Any]:
        from repowise.cli.commands.evidence_cmd import add_run
        from repowise.cli.editor_setup import refresh_agent_files
        from repowise.core.evidence.add import (
            EvidenceRefusedError,
            check_options,
            detect_environment,
        )

        # A stopped run (a server) has no end for a verify line to time.
        command: str | None = None if self.stopped else self.command
        try:
            check_options(
                self.plan.workload,
                self.plan.workload_class,
                detect_environment(),
                self.head,
                command=command,
            )
        except EvidenceRefusedError as exc:
            if exc.option != "--command":
                self.fail("invalid_option", str(exc))
            command = None
            self.notes.append(
                "The command holds characters a verify line does not print as one program, "
                "so the run is stored without it."
            )
        try:
            payload = add_run(
                (self.root / self.plan.profile,),
                repo_path=self.root,
                workload=self.plan.workload,
                command=command,
                workload_class=self.plan.workload_class,
                commit=self.head,
                checkout_root=None,
                dirty=None,
                environment=None,
                input_format=self.plan.input_format,
                value_kind=self.plan.value_kind,
                allow_partial=False,
                notices=self.notices,
                # The profile's own start, when it records one, is later and closer (a build ran first).
                ran_at=self.started,
            )
        except EvidenceRefusedError as exc:
            self.fail(exc.code, str(exc) + (f" {exc.hint}" if exc.hint else ""))
        except click.BadParameter as exc:
            self.fail("invalid_option", exc.format_message())
        if payload.get("stored"):
            refresh_agent_files(self.root, self.notices)
        return payload

    def _measured(self, run_id: str | None) -> dict[str, Any] | None:
        """The stored run's measured block (``crud.measured_costs`` for this run), or None
        when it ranks no function (its ``unranked`` line says why)."""
        from repowise.cli.helpers import repo_index_session
        from repowise.core.persistence.crud import measured_costs

        if not run_id:
            return None

        async def _do() -> Any:
            async with repo_index_session(self.root) as opened:
                if opened is None:
                    return None
                return await measured_costs(*opened, run_id=run_id, limit=_ROWS)

        try:
            return run_async(_do())
        except Exception:  # the run is stored; the rows are a view of it
            return None

    def _baseline(
        self, job: Any, save_name: str | None, seconds: float, runs: int
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """``(baseline, retry)``: the saved (or kept) baseline, or the step that saves it."""
        from repowise.cli.commands.perf_cmd import save_runs
        from repowise.core.perf_measure import BaselineError, CommandFailedError

        name = save_name or self._default_name(job.command)
        save_line = _measure_line("--save", name, job.check, self.plan.timed)
        kept = None if save_name else self._saved(name)
        if kept is not None and _same_baseline(kept, job):
            self.notes.append(
                f"Kept baseline {name!r} (saved {kept.measured_at[:10]} at "
                f"{(kept.side.commit or '?')[:7]}); pass --save {name} to replace it."
            )
            return _baseline_doc(kept, None, kept=True), None
        estimate = seconds * (runs + job.warmup)
        if estimate > _BASELINE_BUDGET_S:
            self.notes.append(
                f"The baseline would take about {estimate / 60:.0f} minutes ({runs + job.warmup} runs "
                "at the profiled pace), so it was not started: run the save step yourself."
            )
            return None, {"run": save_line, "failed": False}
        try:
            baseline, path = save_runs(job, name, checked=True)
        except (CommandFailedError, BaselineError, OSError, ValueError) as exc:
            self.notes.append(f"The baseline was not saved: {exc}")
            return None, {"run": save_line, "failed": True}
        if kept is not None:
            self.notes.append(f"Replaced baseline {name!r}, which timed `{kept.command}`.")
        return _baseline_doc(baseline, path, kept=False), None

    def _default_name(self, command: str) -> str:
        """``before``, unless it holds another command's runs: then a name of this
        command's own, so profiling commands in turn keeps each one's baseline."""
        from repowise.core.perf_measure import baseline_name

        kept = self._saved(BASELINE)
        if kept is None or kept.command == command:
            return BASELINE
        # From the command alone, so another --workload label finds the same baseline.
        digest = hashlib.sha1(command.encode("utf-8")).hexdigest()[:8]
        return f"{baseline_name(command)[:55].rstrip('-.')}-{digest}"

    def _saved(self, name: str) -> Any:
        """Baseline *name* as stored, or None when there is none to read."""
        from repowise.cli.helpers import get_repowise_dir
        from repowise.core.perf_measure import BaselineError, load_baseline

        try:
            return load_baseline(get_repowise_dir(self.root), name)
        except BaselineError:
            return None

    # -- output ---------------------------------------------------------------

    def fail(self, code: str, message: str, run: Any = None) -> NoReturn:
        tail = (run.output_tail.strip() if run is not None else "") or None
        if self.fmt == "json":
            emit_json(
                {
                    "status": code,
                    "message": message,
                    "command": self.command,
                    **({"output_tail": tail} if tail else {}),
                }
            )
        else:
            self.notices.print(f"[red]{escape(message)}[/red]")
            if tail:
                self.notices.print(f"Last output:\n{escape(tail)}")
        raise with_reason(click.exceptions.Exit(_EXIT_NOTHING_RAN), code)

    def emit(self, doc: dict[str, Any], *, measured: dict[str, Any] | None) -> None:
        if self.fmt == "json":
            emit_json(doc)
            return
        from repowise.cli.commands.health_cmd.summary import _render_measured_costs

        _render_measured_costs(measured)
        for line in _closing_lines(doc, measured):
            click.echo(line)


def _fine_failure(run: Any, path: Path) -> str | None:
    """Why a 1 ms run cannot be merged, or None when it ran clean and wrote its profile."""
    if run.timed_out:
        return "a run timed out"
    if run.exit_code != 0:
        return f"a run exited {run.exit_code}"
    return None if path.is_file() else "a run wrote no profile"


def _same_baseline(kept: Any, job: Any) -> bool:
    """Whether *kept* is the baseline *job* would save: the same command, run in the
    same directory, with the same check (or none asked for now)."""
    return (
        kept.command == job.command
        and kept.side.cwd == str(job.here)
        and (job.check is None or kept.check == job.check)
    )


def _closing_lines(doc: dict[str, Any], measured: dict[str, Any] | None) -> list[str]:
    """What follows the measured rows in text: where the rows past :data:`_ROWS`
    are, notes, the baseline, the next step."""
    lines = []
    more = _rows_left(measured)
    if more:
        lines.append(
            f"{more:,} more row{'s' if more != 1 else ''}: repowise health, or "
            'get_health(include=["performance"], limit=10)'
        )
    if doc["status"] == "profiled" and measured is None and doc["class"] == "benchmark":
        lines.append(
            "\nA benchmark profile ranks no function. If this command runs the program's "
            "real work, profile it again with --class entry_point."
        )
    lines += doc.get("notes") or ()
    baseline = doc.get("baseline")
    if baseline and not baseline["kept"]:
        cheap = ", too cheap to time" if baseline["too_cheap"] else ""
        lines.append(
            f"Saved baseline {baseline['name']!r}: median {baseline['median_s']:.3f} s over "
            f"{baseline['runs']} runs{cheap}"
        )
    call = doc.get("next_call") or {}
    lines += [f"{call['purpose']}\n  {step['run']}" for step in call.get("steps", ())]
    return lines


def _rows_left(measured: dict[str, Any] | None) -> int:
    """Ranked rows of the run the :data:`_ROWS` printed leave out (each group's
    ``total`` counts its rows before the cut)."""
    groups = (measured or {}).get("measured"), (measured or {}).get("measured_in_tests")
    return sum(g["total"] - len(g["rows"]) for g in groups if g)


def _evidence_summary(payload: dict[str, Any]) -> dict[str, Any]:
    """The part of the ``evidence add`` result an agent acts on."""
    keys = (
        "stored",
        "run_id",
        "reason",
        "commit_sha",
        "entries",
        "matched",
        "skipped",
        "unranked",
        "remedy",
        "stale",
        "warnings",
    )
    out = {k: payload[k] for k in keys if payload.get(k) not in (None, {}, [])}
    conversion = payload.get("conversion") or {}
    for key in ("repo_self_share", "wait_share", "library_share"):
        if conversion.get(key) is not None:
            out[key] = conversion[key]
    return out


def _baseline_doc(baseline: Any, path: Path | None, *, kept: bool) -> dict[str, Any]:
    from repowise.core.perf_measure import too_cheap

    return {
        "name": baseline.name,
        "kept": kept,
        "command": baseline.command,
        "check": baseline.check,
        "median_s": baseline.side.median,
        "runs": len(baseline.side.samples),
        "too_cheap": too_cheap(baseline.side.median, baseline.spawn_s),
        "measured_at": baseline.measured_at,
        **({"path": str(path)} if path else {}),
    }


def _measure_line(flag: str, name: str, check: str | None, timed: tuple[str, ...]) -> str:
    """The ``perf measure`` line for the baseline, the command as typed words."""
    checked = f" --check {shell_word(check)}" if check and flag == "--save" else ""
    return f"repowise perf measure {flag} {name}{checked} -- {stored_command(timed)}"


def _next_call(
    here: Path,
    baseline: dict[str, Any] | None,
    retry: dict[str, Any] | None,
    timed: tuple[str, ...],
) -> dict[str, Any] | None:
    """What to run next, in ``evidence setup``'s shape: after the fix, the comparison;
    with no baseline yet, the step that saves one."""
    if baseline is not None:
        return {
            "purpose": "After the fix, compare with the baseline"
            + (" (its check runs first)" if baseline["check"] else "")
            + ":",
            "steps": [
                {"cwd": str(here), "run": _measure_line("--against", baseline["name"], None, timed)}
            ],
        }
    if retry is not None:
        return {
            "purpose": "Save the baseline before the fix:",
            "steps": [{"cwd": str(here), "run": retry["run"]}],
        }
    return None
