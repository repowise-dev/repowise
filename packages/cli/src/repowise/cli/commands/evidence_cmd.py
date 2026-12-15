"""``repowise evidence``: ingest what a real run showed and join it to the code.

``evidence add`` reads one ``repowise-evidence-v1`` file (a profile,
benchmark results, test timings or query counts), or a profiler's,
benchmark runner's or test runner's own output in a format of
:data:`~repowise.core.evidence.profile_formats.profile_formats` (converted
to v1 first; several profiles of one run merged into one), joins its entries to the indexed symbols and stores
the run with where it came from: the commit, the checkout, the workload and
its class, and what did not map. The steps live in
:mod:`repowise.core.evidence.add`; this module words them.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Collection, Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NoReturn

import click
from rich.markup import escape

from repowise.cli._setup import configure_cli_logging
from repowise.cli.commands._report_ingest import (
    open_ingest_target,
    refuse_partial,
    report_stored_partial,
)
from repowise.cli.errors import with_reason
from repowise.cli.helpers import (
    ensure_repowise_dir,
    get_db_url_for_repo,
    reconcile_schema_best_effort,
    resolve_command_target,
    run_async,
)
from repowise.cli.output import emit_json, emit_refusal, format_option, notice_console
from repowise.core.evidence import EVIDENCE_FORMAT
from repowise.core.evidence.add import (
    EvidenceRefusedError,
    PreparedEvidence,
    check_file_size,
    check_options,
    detect_environment,
    evidence_caps,
    evidence_paths,
    evidence_report_dir,
    prepare_evidence_files,
    read_kind,
)
from repowise.core.evidence.ci_snippet import CI_KINDS
from repowise.core.evidence.format_v1 import VALUE_KINDS
from repowise.core.evidence.ingest import FLAG_WORKLOAD_CLASSES, run_class
from repowise.core.evidence.profile_formats import profile_formats
from repowise.core.evidence.profile_formats.model import wall_time


def _measured_at(_ctx: Any, _param: Any, value: str | None) -> datetime | str | None:
    """``--measured-at``: an ISO 8601 time with its UTC offset, or ``now``
    (kept as the word: the file's own time, when it records one, is closer)."""
    if value is None:
        return None
    if value.strip().lower() == "now":
        return "now"
    at = wall_time(value)
    if at is None:
        raise click.BadParameter(
            f"{value!r} is not an ISO 8601 time with its UTC offset: write it like "
            "2026-12-05T09:00:00Z, or now for a run that just finished"
        )
    return at


def _window(_ctx: Any, _param: Any, value: str | None) -> tuple[datetime, datetime] | None:
    """``--window START/END``: two ISO 8601 times with their UTC offsets, START first."""
    if value is None:
        return None
    start, _, end = value.partition("/")
    first, last = wall_time(start.strip()), wall_time(end.strip())
    if first is None or last is None or first >= last:
        raise click.BadParameter(
            f"{value!r} is not START/END: two ISO 8601 times with their UTC offsets, "
            "START first, like 2026-12-05T09:00:00Z/2026-12-05T09:02:00Z"
        )
    return first, last


def _said_or_ran(value: datetime | str | None) -> tuple[datetime | None, datetime | None]:
    """``--measured-at`` as ``add_run``'s *measured_at* (a time given) or *ran_at* (``now``)."""
    if isinstance(value, datetime) or value is None:
        return value, None
    return None, datetime.now(UTC)


def _resolve_repo(path: str | None, notices: Any, command: str = "evidence") -> Path:
    """The repository to ingest into (workspace-aware, like ``coverage``)."""
    target = resolve_command_target(path=path)
    return target.narrow(notices, command=command, repo_option=False)


@click.group("evidence")
def evidence_group() -> None:
    """Ingest runtime evidence (profiles, benchmarks, test timings, query counts)."""


@evidence_group.command("add")
@click.argument(
    "files", metavar="FILE...", nargs=-1, required=True, type=click.Path(path_type=Path)
)
@click.option(
    "--workload",
    "workload",
    default=None,
    help="What ran, e.g. 'cli build'. Required, except for an error file that names one "
    "service (an OpenTelemetry service.name, a repowise-sentry export's or an "
    "errors-export's project): its "
    "name is used.",
)
@click.option(
    "--command",
    "command",
    default=None,
    help="The command line that ran it, e.g. 'black src': one program and its arguments, "
    "no shell syntax outside single quotes. An entry point's verify line "
    "reruns it under perf measure; without it, a name that does not read as a command "
    "gets a placeholder. Defaults to the one a pyinstrument speedscope file names.",
)
@click.option(
    "--class",
    "workload_class",
    default=None,
    help="Workload class: " + ", ".join(FLAG_WORKLOAD_CLASSES) + ". Required, except for "
    "a route_latency or statement_stats file, which is production by its kind, and a test "
    "report (JUnit XML, go test -json), which is unit_test unless named.",
)
@click.option(
    "--commit",
    default=None,
    help="The full SHA measured. Defaults to the file's commit_sha; required for a converted file.",
)
@click.option(
    "--checkout-root",
    default=None,
    type=click.Path(file_okay=False, path_type=Path),
    help="The checkout the run used. Defaults to the repository root.",
)
@click.option(
    "--runtime-root",
    default=None,
    help="The directory a profile's code ran from, as the runtime saw it, when not the "
    "checkout: a container's /app, a deploy's /srv/api. Frames are read under it and "
    "joined to the checkout's files. Defaults to the checkout.",
)
@click.option(
    "--dirty/--clean",
    default=None,
    help="Whether the tree had uncommitted changes when measured. Defaults to the "
    "file's dirty field, else the working tree when the commit is HEAD.",
)
@click.option(
    "--environment",
    default=None,
    help="Where it ran, one word. Defaults to the OS and whether this is a CI job, "
    "e.g. linux-ci or macos-local; production for a production file.",
)
@click.option(
    "--input-format",
    default=None,
    help="Read FILE as this format instead of detecting it from the content: "
    + ", ".join([EVIDENCE_FORMAT, *profile_formats.names])
    + ", or one a plugin registers.",
)
@click.option(
    "--value-kind",
    type=click.Choice(sorted(VALUE_KINDS)),
    default=None,
    help="The clock a converted profile sampled. Needed when the profiler's output "
    "does not say (collapsed stacks, py-spy).",
)
@click.option(
    "--allow-partial",
    is_flag=True,
    default=False,
    help="Store the run even when more than half its entries did not map (flagged partial).",
)
@click.option(
    "--measured-at",
    default=None,
    callback=_measured_at,
    help="When the run was measured: an ISO 8601 time with its UTC offset, which wins over the "
    "file's, or now for a run that just finished, used when the file records no time. "
    "Defaults to the time the file records (pprof, go test -json, JUnit with an offset, "
    "pytest-benchmark, Google Benchmark, a v1 window's end); without one the run's age "
    "reads as unknown.",
)
@click.option(
    "--window",
    default=None,
    callback=_window,
    help="START/END: the wall-clock window the run covers, two ISO 8601 times with their "
    "UTC offsets, for a file that states none (a profile recorded while a production "
    "window ran). Stored with the run as a file's own window is; its end dates a run "
    "whose file records no time.",
)
@click.option(
    "--path", "repo", default=None, help="Repo path (defaults to cwd / workspace primary)."
)
@click.option("--verbose", "-v", is_flag=True, default=False, help="Show debug logs.")
@format_option()
def evidence_add(
    files: tuple[Path, ...],
    workload: str | None,
    command: str | None,
    workload_class: str | None,
    commit: str | None,
    checkout_root: Path | None,
    runtime_root: str | None,
    dirty: bool | None,
    environment: str | None,
    input_format: str | None,
    value_kind: str | None,
    allow_partial: bool,
    measured_at: datetime | str | None,
    window: tuple[datetime, datetime] | None,
    repo: str | None,
    verbose: bool,
    fmt: str,
) -> None:
    """Ingest the evidence of one run of a named workload.

    FILE is a repowise-evidence-v1 document, or a profile, benchmark
    results or a test report as the tool wrote them (Speedscope JSON, Go pprof,
    V8 .cpuprofile, collapsed stacks, Python cProfile/pstats, pytest-benchmark,
    hyperfine or Vitest
    benchmark JSON, Criterion estimates,
    go test -bench or go test -json output, JUnit XML, a pg_stat_statements CSV or MySQL digest TSV from
    psql --csv, a Micrometer Prometheus scrape), detected from its content. Several
    profiles (a parent process and its workers, or a directory holding one file
    per process) merge into one run; they must share a format, unit, tool and
    clock.
    A single profile that spent time starting or waiting on other processes
    gets a warning that their work is not in it. JUnit XML reports (a Maven or
    Gradle report directory, or a quoted glob such as '**/target/surefire-reports/*.xml'
    for one directory per module) read as one run; other files beside them are left out.
    A profile's frames join to the indexed functions only under the checkout
    root (or --runtime-root, where the code ran), each checked by a second
    signal; the rest are counted by reason.
    v1 entries name their function (path, qualified name, line) and match
    exactly. Evidence from another commit than HEAD keeps its commit and
    reads as stale; it is never re-mapped. The production class is set only
    by a verified source or a production kind (route_latency, statement_stats:
    leave --class out, and --commit is optional since a window spans
    deploys), never by this flag.

    Examples:

        repowise evidence add prof.json --workload "cli build" --class entry_point
        repowise evidence add prof.speedscope.json --workload "cli build" --class entry_point --commit $(git rev-parse HEAD)
        repowise evidence add prof.speedscope.json --workload "format" --command "black src" --class entry_point --commit $(git rev-parse HEAD)
        repowise evidence add stacks.txt --workload "api" --class load_test --value-kind cpu --commit $(git rev-parse HEAD)
        repowise evidence add api.pprof --workload "api" --class load_test --runtime-root /app --commit $(git rev-parse HEAD)
        repowise evidence add bench.json --workload "pytest bench" --class benchmark --commit $(git rev-parse HEAD)
        repowise evidence add bench.json --workload "go bench" --class benchmark --format json
        repowise evidence add parent.json worker-1.json worker-2.json --workload "build" --class entry_point --commit $(git rev-parse HEAD)
        repowise evidence add .repowise/node-app --workload "node app" --class entry_point --commit $(git rev-parse HEAD)
        repowise evidence add target/surefire-reports --workload "maven tests" --class unit_test --commit $(git rev-parse HEAD)
        repowise evidence add statements.csv --workload "prod db"
        repowise evidence add traces.json --runtime-root /app

    Exits 1 when nothing was stored, 2 on a usage error.
    """
    configure_cli_logging(verbose=verbose)
    notices = notice_console(fmt)
    commit = commit.lower() if commit is not None else None
    named_environment = environment
    # The options left out, so a refusal of one reads as missing, not invalid.
    unset = _unset(
        ("--workload", workload),
        ("--command", command),
        ("--class", workload_class),
        ("--commit", commit),
        ("--checkout-root", checkout_root),
        ("--runtime-root", runtime_root),
        ("--environment", environment),
        ("--input-format", input_format),
        ("--value-kind", value_kind),
        ("--measured-at", measured_at),
        ("--window", window),
    )
    try:
        check_options(
            workload, workload_class, environment or detect_environment(), commit, command=command
        )
    except EvidenceRefusedError as exc:
        _refuse(exc, fmt, unset)

    repo_path = _resolve_repo(repo, notices)
    said, ran_at = _said_or_ran(measured_at)
    try:
        payload = add_run(
            files,
            repo_path=repo_path,
            workload=workload,
            command=command,
            workload_class=workload_class,
            commit=commit,
            checkout_root=checkout_root,
            runtime_root=runtime_root,
            dirty=dirty,
            environment=named_environment,
            input_format=input_format,
            value_kind=value_kind,
            allow_partial=allow_partial,
            notices=notices,
            measured_at=said,
            ran_at=ran_at,
            window=window,
        )
    except EvidenceRefusedError as exc:
        _refuse(exc, fmt, unset)
    if payload["stored"]:
        from repowise.cli.commands.next_cmd import next_pointer, pointer_line

        _refresh_agent_files(repo_path, notices)
        payload["next"] = next_pointer(repo_path)
        line = pointer_line(payload["next"])
        if line and fmt != "json":
            notices.print(line)
    if fmt == "json":
        emit_json(payload)
    if not payload["stored"]:
        raise with_reason(click.exceptions.Exit(1), payload.get("reason") or "not_stored")


def add_run(
    files: tuple[Path, ...],
    *,
    repo_path: Path,
    workload: str | None,
    command: str | None,
    workload_class: str | None,
    commit: str | None,
    checkout_root: Path | None,
    dirty: bool | None,
    environment: str | None,
    input_format: str | None,
    value_kind: str | None,
    allow_partial: bool,
    notices: Any,
    measured_at: datetime | None = None,
    ran_at: datetime | None = None,
    window: tuple[datetime, datetime] | None = None,
    runtime_root: str | None = None,
) -> dict[str, Any]:
    """Read *files* as one run and store it: ``evidence add`` after its options
    are checked, also run by ``perf profile``. Returns the JSON payload; raises
    :class:`EvidenceRefusedError` for a file it will not take, and
    ``click.BadParameter`` for an unreadable file or a class the kind refuses.
    *environment* is the one named, None for the detected one. *measured_at*
    is the run's time as said; else the time the file records, else *ran_at*
    (:func:`~repowise.core.evidence.add.store_evidence`). *window* is the
    wall-clock window the run covers, for a file that states none. *runtime_root*
    is the directory the profiled code ran from, when not the checkout.
    *workload* None takes the one an error file names (:func:`_file_workload`)."""
    named_environment = environment
    environment = environment or detect_environment()
    ensure_repowise_dir(repo_path)
    root = (checkout_root or repo_path).resolve()
    if not root.is_dir():
        raise with_reason(
            click.BadParameter(f"{root} is not a directory.", param_hint="--checkout-root"),
            "invalid_checkout_root",
        )

    from repowise.core.repo_config import load_repo_config

    max_file_mb, caps, problems = evidence_caps(load_repo_config(repo_path))
    for problem in problems:
        notices.print(f"[yellow]Ignoring {escape(problem)}.[/yellow]")
    prepared = _read_run(
        files,
        root,
        max_file_mb,
        commit=commit,
        dirty=dirty,
        input_format=input_format,
        value_kind=value_kind,
        runtime_root=runtime_root,
    )
    if workload is None:
        workload = _file_workload(prepared)
    # The class the file's kind takes, refused before the index is opened (a
    # converted profile is a profile).
    stored_class, why = run_class(read_kind(prepared), workload_class)
    if why is not None:
        reason = "missing_class" if workload_class is None else "invalid_class"
        raise with_reason(click.BadParameter(why, param_hint="--class"), reason)
    if stored_class == "production" and named_environment is None:
        # Production ran where users are, not on the machine adding the file.
        environment = "production"
    return run_async(
        _ingest(
            repo_path=repo_path,
            prepared=prepared,
            workload=workload.strip(),
            command=command,
            workload_class=workload_class,
            environment=environment,
            allow_partial=allow_partial,
            caps=caps,
            notices=notices,
            measured_at=measured_at,
            ran_at=ran_at,
            window=window,
        )
    )


def _file_workload(prepared: PreparedEvidence) -> str:
    """The workload an error file names (its one service), for a run added with
    no ``--workload``; every other file, and one naming none, needs the option."""
    from repowise.core.evidence.error_convert import file_workload
    from repowise.core.evidence.format_v1 import EvidenceFormatError

    named = None
    if prepared.errors is not None:
        try:
            named = file_workload(prepared.errors)
        except EvidenceFormatError as exc:
            raise EvidenceRefusedError("invalid_evidence", str(exc), exc.hint) from None
    if named is None:
        raise with_reason(
            click.MissingParameter(
                ctx=click.get_current_context(silent=True),
                param_hint="'--workload'",
                param_type="option",
            ),
            "missing_workload",
        )
    return named


def _read_run(
    files: tuple[Path, ...],
    root: Path,
    max_file_mb: float,
    *,
    commit: str | None,
    dirty: bool | None,
    input_format: str | None,
    value_kind: str | None,
    runtime_root: str | None = None,
) -> PreparedEvidence:
    """Read and check *files* as one run, each refused by size before it is read."""
    try:
        paths = evidence_paths(files)
    except OSError as exc:
        raise _unreadable(exc) from None
    try:
        heads = [_size_and_head(path) for path in paths]
    except OSError as exc:
        raise _unreadable(exc) from None
    # Checked before reading, so a file too large is never loaded.
    for path, (size, head) in zip(paths, heads, strict=True):
        check_file_size(size, max_file_mb, str(path), head)
    return prepare_evidence_files(
        [(path, path.read_bytes()) for path in paths],
        report_dir=evidence_report_dir(paths, root),
        checkout_root=root,
        commit=commit,
        dirty=dirty,
        input_format_name=input_format,
        value_kind=value_kind,
        # Again on the bytes read, which a file replaced since the check can change.
        max_file_mb=max_file_mb,
        runtime_root=runtime_root,
    )


def _refresh_agent_files(repo_path: Path, notices: Any) -> None:
    """Re-render the managed CLAUDE.md / AGENTS.md sections, best-effort, so
    their speed-work line appears with the first stored run instead of at the
    next ``repowise update``.

    Only a file that already carries repowise's section is refreshed: a run is
    not the place to create one. Setup decides which agent files a repo has
    (none after ``init --no-editor-setup``), and a new untracked file would
    also make the tree read dirty for the next measurement.
    """
    try:
        from repowise.cli.editor_integrations.claude import ClaudeCodeSetup
        from repowise.cli.editor_integrations.codex import CodexSetup
        from repowise.cli.editor_setup import refresh_editor_project_files

        # The agent instruction files only: no editor config, no hooks. Each
        # refresh skips a file that has no repowise section.
        refresh_editor_project_files(
            notices, repo_path, integrations=(ClaudeCodeSetup(), CodexSetup()), heal_hooks=False
        )
    except Exception:  # the run is stored; a stale agent file never fails the add
        logging.getLogger(__name__).debug("evidence add: agent file refresh skipped", exc_info=True)


def _unreadable(exc: OSError) -> click.BadParameter:
    """The usage error for a FILE that could not be read."""
    message = f"cannot read {exc.filename or 'FILE'}: {exc.strerror}"
    return with_reason(click.BadParameter(message, param_hint="FILE"), "unreadable_file")


def _size_and_head(path: Path) -> tuple[int, bytes]:
    """*path*'s size and the first bytes its format is sniffed from."""
    from repowise.core.evidence.profile_formats import SNIFF_BYTES

    with path.open("rb") as f:
        return os.fstat(f.fileno()).st_size, f.read(SNIFF_BYTES)


def _refuse(exc: EvidenceRefusedError, fmt: str, unset: Collection[str] = ()) -> NoReturn:
    """A usage error for an option at fault, else the refusal for the file.
    *unset* names the options left out, whose refusal is recorded as missing."""
    if exc.option is not None:
        reason = _option_reason(exc.option, missing=exc.option in unset)
        raise with_reason(click.BadParameter(str(exc), param_hint=exc.option), reason) from None
    emit_refusal(exc.code, str(exc), fmt, remedy=exc.hint)
    raise exc  # unreachable: emit_refusal exits


def _unset(*options: tuple[str, object]) -> set[str]:
    """The names of *options* given no value."""
    return {name for name, value in options if value is None}


def _option_reason(option: str, *, missing: bool = False) -> str:
    """``invalid_<option>`` (``missing_<option>`` for one left out) for the option
    a refusal names: ``--checkout-root`` -> ``invalid_checkout_root``, ``FILE`` ->
    ``invalid_file``. The name comes from the code that refused it, never from
    what was typed."""
    prefix = "missing_" if missing else "invalid_"
    return prefix + option.lstrip("-").replace("-", "_").lower()


async def _ingest(*, repo_path: Path, **ingest: Any) -> dict[str, Any]:
    """Open the index at *repo_path* and store the run (:func:`_store`)."""
    from repowise.core.persistence import create_engine, create_session_factory, get_session

    url = get_db_url_for_repo(repo_path)
    await reconcile_schema_best_effort(url)
    engine = create_engine(url)
    try:
        async with get_session(create_session_factory(engine)) as session:
            return await _store(session, repo_path=repo_path, **ingest)
    finally:
        await engine.dispose()


async def _store(
    session: Any,
    *,
    repo_path: Path,
    prepared: PreparedEvidence,
    workload: str,
    command: str | None,
    workload_class: str | None,
    environment: str,
    allow_partial: bool,
    caps: Any,
    notices: Any,
    measured_at: datetime | None = None,
    ran_at: datetime | None = None,
    window: tuple[datetime, datetime] | None = None,
) -> dict[str, Any]:
    """Store the run (:func:`~repowise.core.evidence.add.store_evidence`) and say what happened."""
    from repowise.core.evidence.add import store_evidence
    from repowise.core.evidence.hotness import rank_floor

    target = await open_ingest_target(session, repo_path, what="evidence", out=notices)
    if target is None:
        return {"stored": False, "reason": "no_index"}
    stored = await store_evidence(
        session,
        target.repo,
        prepared,
        repo_path=repo_path,
        workload=workload,
        workload_class=workload_class,
        environment=environment,
        allow_partial=allow_partial,
        caps=caps,
        command=command,
        measured_at=measured_at,
        ran_at=ran_at,
        window=window,
    )
    payload = stored.payload
    conversion = payload.get("conversion")
    if conversion is not None:
        _report_conversion(notices, prepared.format, conversion, prepared.profiles)
        _warn_short_run(
            notices,
            workload_class,
            prepared.value_kind or prepared.run.value_kind,
            conversion,
            min_samples=rank_floor(repo_path),
            # A partly mapped run never ranks, and says so by its mark, not a note.
            ranks=payload["stored"]
            and not payload.get("mapping_partial")
            and not payload.get("unranked"),
        )
    for warning in payload.get("warnings", ()):
        notices.print(f"[yellow]{escape(warning['message'])} {escape(warning['remedy'])}[/yellow]")
    # A refusal before the join (the error workload cap) carries no counts.
    _report_uncommitted(notices, payload.get("skipped", {}))
    if payload["stored"]:
        _report_stored(
            notices,
            payload,
            payload["restamped"],
            stored.rows_kept,
            payload["truncated"],
            payload["index_commit"],
        )
        if payload.get("unranked"):
            notices.print(f"[yellow]Ranks no function: {escape(payload['unranked'])}.[/yellow]")
        if payload["kind"] == "test_timing" and not payload["restamped"]:
            notices.print("Where the suite's time goes: [cyan]repowise evidence tests[/cyan]")
        compared = await _compare_stored(session, target.repo.id, repo_path, payload)
        if compared is not None:
            payload["compare"] = compared
            notices.print(_comparison_markup(compared))
    elif payload["reason"] == "mostly_unmapped":
        refuse_partial(
            "evidence file",
            "write each entry's path relative to the repository root and its "
            "function as the qualified name repowise indexed",
            out=notices,
        )
    elif payload["reason"] != "max_workloads":
        notices.print("[red]No entry matched an indexed function, so nothing was stored.[/red]")
    if not payload["stored"] and payload.get("remedy"):
        notices.print(f"[yellow]{escape(payload['remedy'])}[/yellow]")
    return payload


async def _compare_stored(
    session: Any, repo_id: str, repo_path: Path, payload: dict[str, Any]
) -> dict[str, Any] | None:
    """The stored run's workload against its band of earlier runs, when it has one.

    Never fails the add: the run is stored whatever the comparison meets (a
    reading the store or git could not finish is logged and left out).
    """
    import logging

    from repowise.core.evidence.compare import comparison_payload
    from repowise.core.evidence.compare_history import load_comparisons

    try:
        # A savepoint, so a failed read cannot abort the transaction holding the run.
        async with session.begin_nested():
            comparisons = await load_comparisons(session, repo_id, repo_path)
    except Exception:  # a comparison must never undo the stored run
        logging.getLogger(__name__).warning(
            "Could not compare the run with earlier runs.", exc_info=True
        )
        return None
    # Only a comparison about the run just stored: a partially mapped run has none.
    for found in comparisons:
        if found.head_run_id == payload.get("run_id"):
            return comparison_payload(found)
    return None


def _comparison_markup(compared: dict[str, Any]) -> str:
    """A comparison's line (``comparison_payload``), yellow when it is slower."""
    line = escape(compared["line"])
    return line if compared["verdict"] == "within_noise" else f"[yellow]{line}[/yellow]"


def _ordering_skipped_summary(summary: dict[str, Any]) -> str:
    """Format skipped repo frames summary for an ordering-only conversion."""
    skipped_counts = {r: c for r, c in summary.get("skipped", {}).items() if r != "outside_repo"}
    if not skipped_counts:
        return "all repo frames resolved" if summary.get("symbols") else "no repo frames"
    reasons = ", ".join(f"{r} ({c})" if c > 1 else r for r, c in sorted(skipped_counts.items()))
    total_skipped = sum(skipped_counts.values())
    suffix = "s" if total_skipped != 1 else ""
    return f"{total_skipped} repo frame{suffix} skipped ({reasons})"


def _report_conversion(notices: Any, name: str, summary: dict[str, Any], profiles: int) -> None:
    """Where the profile's time went and how its frames joined, never silent."""
    from repowise.core.evidence.status import split_words

    if summary.get("total") is None:
        skipped = _ordering_skipped_summary(summary)
        notices.print(f"Converted {escape(name)}: ordering of functions only; {skipped}.")
        return
    rate = summary["skip_rate"]
    split = split_words(summary) or "repo code itself unknown"
    managed = summary.get("managed_share")
    if managed is not None:
        # dotnet-trace's thread time: the share running managed code (native
        # code, computing or blocked, is the rest).
        split += f", managed code running {managed:.0%}"
    idle = summary.get("idle_share")
    of_run = f"{_total(summary['total'])} {escape(summary['unit'])}"
    if idle and round(idle, 2) > 0:
        # Threads parked waiting for work, no repo frame on them: out of the run's total.
        of_run += f" (idle threads left out: {idle:.0%} of the time recorded)"
    unowned = summary.get("unowned_libraries") or {}
    if unowned:
        # Library time no row holds: no repo frame is on its stacks.
        named = ", ".join(f"{name} {share:.0%}" for name, share in unowned.items())
        their = "its stacks" if len(unowned) == 1 else "their stacks"
        of_run += escape(f"; {named} of the run, with no repo function on {their}")
    merged = f" ({profiles} profiles merged into one run)" if profiles > 1 else ""
    notices.print(
        f"Converted {escape(name)}{merged}: {split} of {of_run}; "
        f"{escape(_skipped_words(rate, summary['skipped_share_by_reason']))}."
    )


#: Skip reasons of files under the checkout that nobody here maintains: their
#: frames are charged to the repo function that called them, never repo frames.
_LEFT_OUT_FILES = ("vendored", "generated")
_LEFT_OUT = (*_LEFT_OUT_FILES, "compiler_made")


def _skipped_words(rate: float | None, by_reason: dict[str, float]) -> str:
    """How much repo frame time did not join, by reason. Vendored and generated
    files under the checkout (a ``node_modules`` beside the code) and
    compiler-made JVM methods are no repo frames, so the share is over the rest
    and they are named apart."""
    if rate is None:
        return "no repo frames"
    left_out = [r for r in _LEFT_OUT if r in by_reason]
    if not left_out:
        reasons = ", ".join(f"{reason} {part:.0%}" for reason, part in by_reason.items())
        return f"{rate:.0%} of repo frame time skipped" + (f" ({reasons})" if reasons else "")
    file_reasons = [r for r in _LEFT_OUT_FILES if r in by_reason]
    has_compiler = "compiler_made" in by_reason
    own = 1.0 - sum(by_reason[r] for r in left_out)
    if own < 0.005:  # under the rounding of the shares: nothing left to read over
        parts = []
        if file_reasons:
            parts.append(f"{' and '.join(file_reasons)} files")
        if has_compiler:
            parts.append("compiler-made bridge and accessor methods")
        return f"almost all frame time under the checkout is in {' and '.join(parts)} (charged to their callers)"
    reasons = ", ".join(
        f"{reason} {part / own:.0%}"
        for reason, part in by_reason.items()
        if reason not in _LEFT_OUT
    )
    skipped = max(rate - (1.0 - own), 0.0) / own
    clauses = []
    if file_reasons:
        clauses.append(
            f"{' and '.join(file_reasons)} files under the checkout left out (charged to their callers)"
        )
    if has_compiler:
        clauses.append("compiler-made bridge and accessor methods charged to their callers")
    return (
        f"{skipped:.0%} of repo frame time skipped"
        + (f" ({reasons})" if reasons else "")
        + ", "
        + ", ".join(clauses)
    )


#: Seconds in one unit of a timed profile; a ``samples`` unit says nothing of time.
_SECONDS = {"s": 1.0, "ms": 1e-3, "us": 1e-6, "ns": 1e-9}
#: An entry point measured for less than this most likely did no real work,
#: when its profile counted no samples to say so.
_SHORT_RUN_S = 3.0


def _warn_short_run(
    notices: Any,
    workload_class: str | None,
    value_kind: str | None,
    summary: dict[str, Any],
    *,
    min_samples: int,
    ranks: bool = False,
) -> None:
    """Warn (never refuse) when an entry point's profile is too short to rank anything.

    A program that deferred to another process or printed its usage exits 0
    having measured nothing representative. A run that counted its samples is
    too short when the whole run holds fewer than one function needs to rank
    (*min_samples*, ``evidence.rank_min_samples``) and it ranks none (*ranks*:
    a timed sampler puts a long wait in a few samples, and the function owning
    it still ranks, ``evidence.hotness``). A run of a second or two that holds
    more is a real workload (a CLI's cold start), and when its functions fall
    under the floor the stored run says so itself (``Ranks no function: N
    samples, too few ...``). A wall-clock profile that counted none falls back
    to its length.
    """
    if workload_class != "entry_point":
        return
    samples = summary.get("samples")
    if samples is not None:
        if samples >= min_samples or ranks:
            return
        plural = "s" if samples != 1 else ""
        held = (
            f"holds {samples:,} sample{plural}, fewer than one function needs to rank "
            f"({min_samples})"
        )
    else:
        per = _SECONDS.get(summary["unit"])
        if value_kind != "wall" or per is None or summary.get("total") is None:
            return
        seconds = summary["total"] * per
        if seconds >= _SHORT_RUN_S:
            return
        held = f"covers {seconds:.1f} s"
    notices.print(
        f"[yellow]This entry point's profile {held}: a run "
        "that deferred its work or printed its usage measures little. Check its output, and "
        "if it did no real work, run it again with arguments that do.[/yellow]"
    )


def _report_stored(
    notices: Any,
    summary: dict[str, Any],
    restamped: bool,
    stored: int,
    truncated: int,
    index_commit: str | None,
) -> None:
    """Print what was stored, what was left out and whether it reads as current."""
    verb = "Restamped" if restamped else "Stored"
    notices.print(
        f"[green]{verb} {summary['kind']} evidence for {escape(summary['workload'])}[/green]"
        f"{escape(_production_window(summary))}: {stored} of {summary['entries']} entries "
        f"{_stored_at(summary)}."
    )
    labels = (("Skipped", summary["skipped"]), ("Kept without a function", summary["unlinked"]))
    for label, counts in labels:
        if counts:
            reasons = ", ".join(f"{reason} {count}" for reason, count in counts.items())
            notices.print(f"[yellow]{label}, by reason: {escape(reasons)}.[/yellow]")
    if truncated:
        notices.print(f"[yellow]{truncated} entries left out at the per-run cap.[/yellow]")
    if summary["tests_failed"]:
        notices.print(
            f"[yellow]{summary['tests_failed']:,} tests failed in the profiled run; the suite "
            "still ran, so the profile is kept and the count is recorded on the run.[/yellow]"
        )
    if summary["mapping_partial"]:
        report_stored_partial("evidence", out=notices)
    if summary.get("low_signal"):
        notices.print(_low_signal_note(summary["low_signal"]).strip())
    _report_staleness(notices, summary, index_commit)


def _stored_at(summary: dict[str, Any]) -> str:
    """``stored at <commit>``; for an error run, which spans deploys, how many
    samples were checked at their own release and how many named none (one
    whose release git cannot read gets its own warning)."""
    checked = summary.get("samples_checked")
    if checked is None:
        commit = summary["commit_sha"]
        return f"stored at {commit[:12] if commit else 'an unknown deployed commit'}"
    words = f"stored; {checked} sample{'' if checked == 1 else 's'} checked at their own release"
    unknown = summary["unlinked"].get("release_unknown")
    return words + (f", {unknown} with none (release_unknown)" if unknown else "")


#: Skip reasons that mean the profiled code had uncommitted edits.
_UNCOMMITTED_REASONS = ("edited", "dirty", "dirty_file")


def _report_uncommitted(notices: Any, skipped: dict[str, int]) -> None:
    """What to do when frames ran in uncommitted edits, stored or not."""
    if any(skipped.get(r) for r in _UNCOMMITTED_REASONS):
        notices.print(
            "[yellow]Some frames ran in uncommitted edits and were left out. To measure those "
            "functions, commit, run `repowise update`, then add this profile again with "
            "--commit at the new HEAD.[/yellow]"
        )


def _production_window(summary: dict[str, Any]) -> str:
    """`` in production over <start> to <end>`` for a production run; ``""`` otherwise."""
    window = summary.get("window")
    if not window:
        return ""
    if not (window["start"] or window["end"]):
        return " in production"
    return f" in production over {window['start'] or '?'} to {window['end'] or '?'}"


def _report_staleness(notices: Any, summary: dict[str, Any], index_commit: str | None) -> None:
    if summary["stale"] and summary.get("commit_checked"):
        notices.print(
            "[yellow]Measured at another commit than HEAD: only functions whose code reads "
            "the same at the indexed commit were joined, and read as unchanged; frames in code "
            "changed since are counted as changed_since_profile.[/yellow]"
        )
    elif summary["stale"]:
        notices.print(
            "[yellow]Measured at another commit than HEAD: it is kept with its own "
            "commit and reads as stale.[/yellow]"
        )
    elif index_commit and summary["commit_sha"] and index_commit != summary["commit_sha"]:
        notices.print(
            "[yellow]The index is at another commit than the one measured; run "
            "[cyan]repowise update[/cyan] and add the file again to join it to the "
            "current code.[/yellow]"
        )


@evidence_group.command("setup")
@click.option(
    "--path", "repo", default=None, help="Repo path (defaults to cwd / workspace primary)."
)
@click.option(
    "--write",
    is_flag=True,
    help="Also write a CI file that runs each unit's tests with coverage and JUnit XML "
    "and keeps them as artifacts.",
)
@click.option(
    "--ci",
    type=click.Choice(CI_KINDS),
    default=None,
    help="The CI file --write writes. Default: gitlab with a .gitlab-ci.yml and no "
    "GitHub workflows, else github.",
)
@format_option()
def evidence_setup_command(repo: str | None, write: bool, ci: str | None, fmt: str) -> None:
    """Print how to collect evidence here; run nothing, write nothing without --write.

    For each build unit: the stack, the command that writes a coverage report
    repowise reads (run from the unit's root), what it needs first, where the
    report lands, and the exact ingest line (run from the repository root).
    Then its runtime targets, entry points and benchmarks before the unit-test
    suite, each with a profiler command that needs no privileges and the exact
    ``evidence add`` line. ``next_call`` lists the steps to run next, each
    with its directory: a coverage report on disk first, then the best
    profile, then the tests with coverage, which also write and ingest the
    test timings. ``stack: unknown`` when repowise is
    not sure how a unit runs. Works before the repository is indexed.

    --write adds one CI file (``.github/workflows/repowise-evidence.yml`` or
    ``.gitlab/repowise-evidence.yml``) with a job per unit that runs its tests
    with coverage and JUnit XML on pull requests and default-branch pushes and
    keeps both as artifacts. It never overwrites a file that differs.

    Examples:

        repowise evidence setup
        repowise evidence setup --format json
        repowise evidence setup --write
        repowise evidence setup --write --ci gitlab
    """
    if ci is not None and not write:
        raise with_reason(
            click.UsageError(
                f"--ci names the file --write writes; add --write: "
                f"repowise evidence setup --write --ci {ci}"
            ),
            "ci_needs_write",
        )
    _print_setup(repo, fmt, write=write, ci=ci, command="evidence")


def _print_setup(
    repo: str | None,
    fmt: str,
    *,
    coverage_only: bool = False,
    write: bool = False,
    ci: str | None = None,
    command: str,
) -> None:
    """Shared by ``evidence setup`` and ``coverage setup`` (*coverage_only*)."""
    from repowise.core.evidence.ci_snippet import detect_ci
    from repowise.core.evidence.setup import evidence_setup
    from repowise.core.git_refs import default_branch
    from repowise.core.workspace.update.state import get_head_commit

    notices = notice_console(fmt)
    repo_path = _resolve_repo(repo, notices, command)
    if write:
        ci = ci or detect_ci(repo_path)
    indexed, units, coverage_commit, runtime, index_error, index_fix = run_async(
        _stored_inputs(repo_path, runtime=not coverage_only)
    )
    plan = evidence_setup(
        repo_path,
        indexed=indexed,
        units=units,
        head=get_head_commit(repo_path),
        coverage_commit=coverage_commit,
        runtime=runtime,
        coverage_only=coverage_only,
        index_error=index_error,
        index_fix=index_fix,
        ci=ci if write else None,
        branch=default_branch(str(repo_path)) if write else None,
    )
    if write:
        _write_ci(repo_path, plan["ci"], fmt)
    if fmt == "json":
        emit_json(plan)
        return
    for unit in plan["units"]:
        for line in _setup_lines(unit):
            notices.print(line)
    _print_errors(plan, notices)
    _print_next(plan, notices)


def _print_errors(plan: dict[str, Any], notices: Any) -> None:
    """The error tracker offer, unless ``next_call`` already is it (then it has no steps here)."""
    from repowise.core.evidence.setup import ERROR_TRACKERS

    errors = plan.get("errors")
    if errors is None or "steps" not in errors:
        return
    tracker = ERROR_TRACKERS[errors["source"]]
    notices.print(
        f"[bold]Production errors[/bold]: {tracker} is declared in "
        f"{escape(', '.join(errors['declared_in']))}. {escape(errors['purpose'])}"
    )
    _print_call_body(errors, notices)


def _print_next(plan: dict[str, Any], notices: Any) -> None:
    """The plan's reason and ``next_call``, in words."""
    call = plan["next_call"]
    if plan["reason"]:
        notices.print(f"[yellow]{escape(plan['reason'])}[/yellow]")
    if call is None:
        return
    notices.print(f"[bold]Next[/bold]: {escape(call['purpose'])}")
    _print_call_body(call, notices)
    if call.get("fallback"):
        notices.print(
            f"[bold]If the program cannot run here[/bold]: {escape(call['fallback']['purpose'])} "
            "[dim](--format json lists its steps)[/dim]"
        )
    if call.get("optional"):
        optional = call["optional"]
        notices.print(
            f"[bold]Optional[/bold]: {escape(', '.join(optional['workloads']))}. "
            f"{escape(optional['purpose'])}"
        )


def _print_call_body(call: dict[str, Any], notices: Any) -> None:
    """A call's Collector config, when it has one, then its steps."""
    if call.get("collector"):
        notices.print(
            f"  [dim]add to the Collector's config:[/dim]\n[cyan]{escape(call['collector'])}[/cyan]"
        )
    for step in call["steps"]:
        env = f" with {_env_words(step['env'])} in its environment" if step.get("env") else ""
        notices.print(
            f"  [dim]in {escape(step['cwd'])}{escape(env)}[/dim]\n    [cyan]{escape(step['run'])}[/cyan]"
        )


def _write_ci(repo_path: Path, snippet: dict[str, Any], fmt: str) -> None:
    """Write *snippet*'s CI file under *repo_path*; refuse when none applies or a different one is there.

    Sets ``snippet["written"]``: True when written, False when the same file was already there.
    """
    content = snippet.pop("content")
    if content is None:
        emit_refusal(
            "no_ci_command",
            "No unit has a test command repowise is sure of, so no CI file was written.",
            fmt,
            remedy="Run `repowise evidence setup` and see each unit's reason.",
            skipped=snippet["skipped"],
        )
    target = repo_path / snippet["path"]
    try:
        existing = target.read_text(encoding="utf-8") if target.exists() else None
    except OSError:
        existing = ""
    if existing is not None and existing != content:
        emit_refusal(
            "ci_file_exists",
            f"{snippet['path']} already exists and differs; nothing was written.",
            fmt,
            remedy=f"Remove {snippet['path']} to write a fresh one, or edit it by hand.",
            path=snippet["path"],
        )
    snippet["written"] = existing is None
    if existing is None:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8", newline="\n")
    if fmt != "json":
        _print_written(snippet, notice_console(fmt))


def _print_written(snippet: dict[str, Any], notices: Any) -> None:
    """What ``--write`` did, how to include a GitLab file, and the units it left out."""
    verb = "Wrote" if snippet["written"] else "Unchanged"
    notices.print(f"[bold]{verb}[/bold] {escape(snippet['path'])} ({len(snippet['units'])} job(s))")
    if snippet["ci"] == "gitlab":
        notices.print(
            f"  include it from .gitlab-ci.yml: [cyan]include: [{{local: {escape(snippet['path'])}}}][/cyan]"
        )
    for unit in snippet["skipped"]:
        notices.print(
            f"  [yellow]skipped {escape(unit['root'] or 'the repository root')}: "
            f"{escape(unit['reason'] or '')}[/yellow]"
        )


def _env_words(env: dict[str, str]) -> str:
    """An environment mapping as ``NAME=value`` words."""
    return " ".join(f"{name}={value}" for name, value in env.items())


def _timings_lines(timings: dict[str, Any] | None) -> list[str]:
    """How a unit's tests write JUnit XML, and the line that ingests it."""
    if not timings:
        return []
    how = (
        f"add [cyan]{escape(timings['flag'])}[/cyan] to the test command"
        if timings["flag"]
        else "written by default"
    )
    if timings.get("env"):
        how += f" with [cyan]{escape(_env_words(timings['env']))}[/cyan] in its environment"
    lines = [f"  test timings: {how}, report {escape(timings['report'])}"]
    if timings["ingest"]:
        lines.append(f"    then: [cyan]{escape(timings['ingest'])}[/cyan]")
    return lines


def _setup_lines(unit: dict[str, Any]) -> list[str]:
    """One unit's coverage plan, test timings and runtime targets, in words."""
    cov = unit["coverage"]
    tools = ", ".join(t for t in (unit["runner"], unit["package_manager"]) if t)
    head = f"[bold]{unit['stack']}[/bold]" + (f" ({escape(tools)})" if tools else "")
    lines = [f"{head} at {escape(unit['root'] or 'the repository root')}"]
    if cov["command"]:
        lines += [f"  needs: [cyan]{escape(p)}[/cyan]" for p in cov["prerequisites"]]
        lines.append(f"  coverage: [cyan]{escape(cov['command'])}[/cyan]")
        if cov.get("env"):
            lines.append(
                f"    with [cyan]{escape(_env_words(cov['env']))}[/cyan] in its environment"
            )
    elif cov["reason"]:
        lines.append(f"  [yellow]{escape(cov['reason'])}[/yellow]")
    # The reason is the last note when there is no command; the rest say what the command installs or skips.
    lines += [f"  [dim]note: {escape(n)}[/dim]" for n in cov["notes"] if n != cov["reason"]]
    if cov["found"]:
        lines.append(f"  on disk: {escape(', '.join(cov['found']))}")
    if cov["ingest"]:
        lines.append(f"  ingest (from the repository root): [cyan]{escape(cov['ingest'])}[/cyan]")
    lines += _timings_lines(unit.get("test_timings"))
    return lines + _runtime_lines(
        unit.get("runtime", ()), set(cov["prerequisites"] if cov["command"] else ())
    )


def _runtime_lines(targets: Iterable[dict[str, Any]], shown: set[str]) -> list[str]:
    """Each runtime target in words, after the install steps it needs that *shown* does not hold.

    A target with a reason never reaches ``next_call``, whose steps carry the installs, so
    its own (``dotnet tool install --global dotnet-trace``) would otherwise go unprinted.
    Each step prints once per unit; removing an older profile is ``perf profile``'s own step.
    """
    from repowise.core.evidence.setup import CLEAN_STEP

    lines: list[str] = []
    for target in targets:
        head = f"  {target['class']} [bold]{escape(target['workload'])}[/bold]"
        if not target["command"]:
            lines.append(f"{head}: [yellow]{escape(target['reason'])}[/yellow]")
            continue
        needs = [
            p
            for p in target.get("prerequisites") or ()
            if p not in shown and not p.startswith(CLEAN_STEP)
        ]
        shown.update(needs)
        lines += [f"  needs: [cyan]{escape(p)}[/cyan]" for p in needs]
        lines.append(f"{head}: [cyan]{escape(target['command'])}[/cyan]")
        if target["reason"]:
            lines.append(f"    [yellow]{escape(target['reason'])}[/yellow]")
        if target.get("note"):
            lines.append(f"    [dim]note: {escape(target['note'])}[/dim]")
        if target["ingest"]:
            lines.append(f"    then: [cyan]{escape(target['ingest'])}[/cyan]")
    return lines


async def _stored_inputs(
    repo_path: Path, *, runtime: bool
) -> tuple[bool, Any, str | None, Any, str | None, str]:
    """Whether *repo_path* has an index, its stored build units, the commit its
    newest coverage measured, its runtime inputs, why an existing index could
    not be read (None when it could, or when there is none), and the command
    that fixes it.

    Opens the store only when one exists, so a repository never indexed gets
    its plan and no empty store is left behind.
    """
    from repowise.cli.helpers import StaleIndexError, repo_index_session
    from repowise.core.evidence.setup import DOCTOR_COMMAND, UPDATE_COMMAND
    from repowise.core.persistence.crud.analysis.coverage import load_newest_ingest
    from repowise.core.persistence.crud.build_units import load_build_units
    from repowise.core.persistence.database import has_db_store

    if not has_db_store(repo_path):
        return False, None, None, None, None, DOCTOR_COMMAND
    try:
        async with repo_index_session(repo_path) as opened:
            if opened is not None:
                session, repo_id = opened
                ingest = await load_newest_ingest(session, repo_id)
                commit = ingest.ingested_commit_sha if ingest is not None else None
                units = await load_build_units(session, repo_id)
                inputs = await _runtime_inputs(session, repo_id) if runtime else None
                return True, units, commit, inputs, None, DOCTOR_COMMAND
    except StaleIndexError as exc:
        # Written by an older repowise and not repairable in place; its message says to update.
        return False, None, None, None, exc.message, UPDATE_COMMAND
    # The session swallows read errors; ask once more to tell a store that
    # does not hold this repository from one that cannot be read.
    return False, None, None, None, await _index_read_error(repo_path), DOCTOR_COMMAND


async def _runtime_inputs(session: Any, repo_id: str) -> Any:
    """The stored runtime inputs, with the error trackers still to connect.

    A failed read of those costs only the offer, never the plan.
    """
    from dataclasses import replace

    from sqlalchemy.exc import SQLAlchemyError

    from repowise.core.evidence.runtime_setup import (
        load_runtime_inputs,
        unconnected_error_reporters,
    )

    inputs = await load_runtime_inputs(session, repo_id)
    try:
        async with session.begin_nested():
            reporters = await unconnected_error_reporters(session, repo_id)
    except SQLAlchemyError:
        return inputs
    return replace(inputs, error_reporters=reporters)


async def _index_read_error(repo_path: Path) -> str | None:
    """Why the existing store cannot be read for *repo_path*, or None when it can."""
    from sqlalchemy.exc import SQLAlchemyError

    from repowise.core.persistence import create_engine, create_session_factory, get_session
    from repowise.core.persistence.crud import get_repository_by_path

    try:
        engine = create_engine(get_db_url_for_repo(repo_path))
        try:
            async with get_session(create_session_factory(engine)) as session:
                await get_repository_by_path(session, str(repo_path))
        finally:
            await engine.dispose()
    except (SQLAlchemyError, OSError, LookupError) as exc:
        first = (str(exc).splitlines() or [""])[0]
        return f"{type(exc).__name__}: {first[:200]}"
    return None


@evidence_group.command("status")
@click.option(
    "--path", "repo", default=None, help="Repo path (defaults to cwd / workspace primary)."
)
@click.option(
    "--compare",
    "compare",
    is_flag=True,
    default=False,
    help="Also compare each workload's newest run with its earlier runs: what got slower, "
    "and the commits in between that changed what it ran.",
)
@format_option()
def evidence_status_command(repo: str | None, compare: bool, fmt: str) -> None:
    """Show the runtime evidence stored: the newest run of each workload.

    Each run says how fresh it is against the indexed commit (current, stale
    or unknown), where its time went (production repo code itself, waits,
    libraries), and what was skipped.

    With --compare, each workload with an earlier run at another commit is
    compared with a band of up to 5 of them. Against 3 or more earlier runs, a
    benchmark is slower when its median is past the band's own spread and at
    least 25% worse (10% when two or more runs of the new commit pool their
    samples), with no sample overlapping; against fewer it only looks slower,
    to confirm with perf measure. Allocations per op and query counts are exact:
    any growth is slower. Profiles compare CPU self seconds and suites their
    seconds, against 3 or more runs. A slower workload names the commits in
    between that changed a function it ran.
    """
    notices = notice_console(fmt)
    repo_path = _resolve_repo(repo, notices)
    payload = run_async(_status(repo_path, compare=compare))
    if fmt == "json":
        emit_json(payload)
        return
    if not payload["indexed"]:
        notices.print("[yellow]No index yet. Run `repowise init`.[/yellow]")
        return
    if not payload["workloads"]:
        notices.print(
            "[yellow]No runtime evidence stored.[/yellow] "
            "[cyan]repowise evidence setup[/cyan] prints what to profile here and the line that adds it."
        )
        return
    for run in payload["workloads"]:
        notices.print(_status_line(run))
    if compare:
        compared = payload["compare"]
        if not compared:
            notices.print("No workload has an earlier run at another commit to compare with.")
        for found in compared:
            notices.print(_comparison_markup(found))


def _status_line(run: dict[str, Any]) -> str:
    """One workload's newest run, in words; an unknown value says so, never 0."""
    from repowise.core.evidence.status import split_words

    if run.get("errors") is not None:
        return _errors_line(run)
    split = split_words(run)
    if split is None:
        # A profile stored before the split was recorded; other kinds have none.
        explained = "; time split unknown" if run["kind"] == "profile" else ""
    else:
        unit = f" {escape(run['unit'])}" if run["unit"] else ""
        explained = f"; {split} of {_total(run['total_value'])}{unit}"
    units = run["units"]
    stored = (
        f"{units['matched']} of {units['total']} entries stored"
        if units["matched"] is not None and units["total"] is not None
        else "entry counts unknown"
    )
    return (
        f"[bold]{escape(run['workload'])}[/bold] ({run['kind']}, {run['class']}, "
        f"{escape(run['environment'])}): {run['freshness']} at "
        f"{run['commit_sha'][:12] if run['commit_sha'] else 'an unknown commit'}; "
        f"{stored}{explained}"
        + (f"; {run['tests_failed']:,} tests failed" if run["tests_failed"] else "")
        # A production run: over which window and which deploy.
        + (f"; {run['window']['claim']}" if run.get("window") else "")
        + "."
        + (" [red](partial)[/red]" if run["mapping_partial"] else "")
        + _low_signal_note(run.get("low_signal"))
        + (
            f"\n  [yellow]Ranks no function: {escape(run['unranked'])}.[/yellow]"
            if run.get("unranked")
            else ""
        )
    )


def _errors_line(run: dict[str, Any]) -> str:
    """A production error run: its groups, its window, and how many name the
    function they were raised in; how to set the release when samples have none."""
    from repowise.core.evidence.error_groups import RELEASE_REASONS

    errors = run["errors"]
    window = run.get("window") or {}
    start, end = (window.get(k) for k in ("start", "end"))
    over = f" over {start[5:10]}..{end[5:10]}" if start and end else ""
    unchecked = sum(n for reason, n in errors["unplaced"].items() if reason in RELEASE_REASONS)
    return (
        f"[bold]{escape(run['workload'])}[/bold] (errors, {escape(run['environment'])}): "
        f"{errors['groups']:,} group{'' if errors['groups'] == 1 else 's'}{over}, "
        f"{errors['placed']:,} placed on a function."
        + (
            f"\n  [yellow]{unchecked:,} {'group places' if unchecked == 1 else 'groups place'} "
            "no frame: set the SDK's release to the "
            "deployed commit SHA and fetch that commit here.[/yellow]"
            if unchecked
            else ""
        )
    )


def _low_signal_note(token: str | None) -> str:
    """The cause and fix of a profile run with no sample counts; empty otherwise."""
    from repowise.core.evidence.status import LOW_SIGNAL_FIX

    if token is None:
        return ""
    return f"\n  [yellow]Low signal: {escape(LOW_SIGNAL_FIX[token])}.[/yellow]"


def _total(value: float | None) -> str:
    """A run total with grouping and never exponent form: 1,234,567 or 0.25."""
    if value is None:
        return "unknown"
    return f"{value:,.0f}" if float(value).is_integer() else f"{value:,.2f}"


async def _read_store(repo_path: Path, read: Any, empty: dict[str, Any]) -> dict[str, Any]:
    """``await read(session, repo_row)`` on the repository's store, with ``repo`` and
    ``indexed``; *empty* in its place when the repository is not indexed, so a
    JSON reader never meets a missing key."""
    from repowise.core.persistence import create_engine, create_session_factory, get_session
    from repowise.core.persistence.crud import get_repository_by_path

    url = get_db_url_for_repo(repo_path)
    await reconcile_schema_best_effort(url)
    engine = create_engine(url)
    try:
        async with get_session(create_session_factory(engine)) as session:
            repo_row = await get_repository_by_path(session, str(repo_path))
            if repo_row is None:
                return {"repo": str(repo_path), "indexed": False, **empty}
            return {"repo": str(repo_path), "indexed": True, **await read(session, repo_row)}
    finally:
        await engine.dispose()


async def _add_error_tallies(session: Any, workloads: list[dict[str, Any]]) -> None:
    """Give each error run its groups, how many name a function, and the rest
    by reason; every other run is left as it is. One read."""
    from repowise.core.persistence.crud import error_group_tally

    errors = [w for w in workloads if w["kind"] == "error_event"]
    tally = await error_group_tally(session, [w["run_id"] for w in errors])
    for workload in errors:
        by_reason = tally.get(workload["run_id"], {})
        workload["errors"] = {
            "groups": sum(by_reason.values()),
            "placed": by_reason.get(None, 0),
            "unplaced": dict(sorted((k, v) for k, v in by_reason.items() if k)),
        }


async def _status(repo_path: Path, *, compare: bool = False) -> dict[str, Any]:
    from repowise.core.evidence.compare import comparison_payload
    from repowise.core.evidence.compare_history import load_comparisons
    from repowise.core.evidence.hotness import rank_floor
    from repowise.core.evidence.status import evidence_status
    from repowise.core.persistence.crud import list_evidence_runs, unranked_notes

    async def read(session: Any, repo_row: Any) -> dict[str, Any]:
        runs = await list_evidence_runs(session, repo_row.id)
        out = evidence_status(runs, repo_row.head_commit)
        shown = {w["run_id"] for w in out["workloads"]}
        notes = await unranked_notes(
            session,
            repo_row.id,
            [r for r in runs if r.id in shown],
            min_samples=rank_floor(repo_path),
        )
        for workload in out["workloads"]:
            # Only a profile run that ranks nothing, so every other entry is unchanged.
            if workload["run_id"] in notes:
                workload["unranked"] = notes[workload["run_id"]]
        await _add_error_tallies(session, out["workloads"])
        if compare:
            found = await load_comparisons(session, repo_row.id, repo_path)
            out["compare"] = [comparison_payload(c) for c in found]
        return out

    empty = evidence_status([], None)
    if compare:
        empty["compare"] = []
    return await _read_store(repo_path, read, empty)


@evidence_group.command("tests")
@click.option(
    "--path", "repo", default=None, help="Repo path (defaults to cwd / workspace primary)."
)
@click.option(
    "--limit",
    type=click.IntRange(1, 500),
    default=20,
    show_default=True,
    help="Tests and files to list.",
)
@format_option()
def evidence_tests_command(repo: str | None, limit: int, fmt: str) -> None:
    """Show which groups of tests make the suite slow, and the slowest tests.

    Reads the JUnit XML timings ``evidence add`` stored (the newest run of each
    test workload). With a per-test coverage map (``repowise coverage add`` with
    per-test contexts), up to 3 groups of tests that run the same production
    code and take longer than the rest, each with the time it adds and the
    fixture its tests share; without one, how concentrated the time is. A suite
    under a minute, or with no group 5 s over the rest, gets one line. Timing
    orders, never gates.

    Examples:

        repowise evidence tests
        repowise evidence tests --limit 50 --format json
    """
    notices = notice_console(fmt)
    repo_path = _resolve_repo(repo, notices)
    payload = run_async(_tests(repo_path, limit))
    if fmt == "json":
        emit_json(payload)
        return
    if not payload["indexed"]:
        notices.print("[yellow]No index yet. Run `repowise init`.[/yellow]")
        return
    if payload["status"] != "measured":
        notices.print(
            "[yellow]No test timings stored.[/yellow] "
            f"[cyan]{escape(payload['command'])}[/cyan] prints how this repository's tests write JUnit XML."
        )
        return
    for line in _tests_lines(payload):
        notices.print(line)


async def _tests(repo_path: Path, limit: int) -> dict[str, Any]:
    from repowise.core.evidence.suite_cost import no_timings, suite_costs

    async def read(session: Any, repo_row: Any) -> dict[str, Any]:
        return await suite_costs(session, repo_row.id, repo_row.head_commit, limit=limit)

    return await _read_store(repo_path, read, no_timings())


def _tests_lines(payload: dict[str, Any]) -> list[str]:
    """Where the suite's time goes, in words: one line when nothing is worth a list."""
    cost = payload["cost"]
    total = f"{cost['seconds']:,.1f} s"
    if cost["verdict"] == "small_suite":
        return [
            f"Tests take {total} in all ({cost['timed']:,} timed): under a minute, nothing to speed up."
        ]
    if cost["verdict"] == "small_excess":
        return [
            f"Tests take {total} ({cost['timed']:,} timed), spread evenly: no group of tests "
            "runs 5 s over the rest."
        ]
    lines = _cost_lead(cost, payload.get("suite"))
    for i, cluster in enumerate(cost["clusters"], 1):
        lines.extend(_cluster_lines(i, cluster))
    runs = ", ".join(
        f"{escape(r['workload'])} ({r['freshness']} at {(r['commit_sha'] or 'unknown')[:12]})"
        for r in payload["runs"]
    )
    lines.append(f"[bold]Slowest tests[/bold] of {payload['tests_total']:,} timed, from {runs}:")
    for test in payload["slow_tests"]:
        shared = (
            " [dim](may include its class's shared fixtures)[/dim]"
            if test["first_in_class"]
            else ""
        )
        failed = f" [red]{test['outcome']}[/red]" if test["outcome"] in ("failed", "error") else ""
        lines.append(f"  {test['duration_s']:8.2f}s  {escape(test['test_id'])}{failed}{shared}")
    suite = payload.get("suite")
    cut = sum(r["units"]["truncated"] or 0 for r in payload["runs"])
    if cut:
        whole = ""
        if suite is not None:
            whole = f"; with them the {suite['timed']:,} timed tests take {suite['seconds']:,.1f}s"
            # Folds add up per workload: a test two workloads run counts in each.
            n = len(payload["runs"])
            whole += f", summed over {n} workloads" if n > 1 else " in all"
        lines.append(
            f"[dim]{cut:,} faster or untimed tests were left out at the per-run cap{whole}.[/dim]"
        )
    return lines


def _cost_lead(cost: dict[str, Any], suite: dict[str, Any] | None) -> list[str]:
    """What to look at first and what it saves, then how the time is spread."""
    total = f"{cost['seconds']:,.1f} s"
    top = cost["concentration"]
    spread = f"; the slowest {top['tests']:,} take {top['share']:.0%} of it" if top else ""
    shape = f"Tests take {total} ({cost['timed']:,} timed){spread}."
    if suite is not None:
        shape += f" [dim]{_histogram_text(suite['histogram'])}[/dim]"
    if cost["verdict"] == "no_test_map":
        return [
            shape,
            "To see which code makes them slow, record a per-test coverage map: "
            f"[cyan]{escape(cost['command'])}[/cyan], then [cyan]repowise coverage add .coverage[/cyan].",
        ]
    first = cost["clusters"][0]
    via = ""
    if first["fixture"]:
        fx = first["fixture"]
        via = f", {fx['tests']} of them through fixture [cyan]{escape(fx['name'])}[/cyan] ({_where(fx)})"
    return [
        f"[bold]Start with the {first['tests']:,} tests that run {_files(first)}[/bold]: they take "
        f"{first['excess_s']:,.1f} s more than the rest's pace ({_share(first)} of the suite){via}.",
        shape,
        "[bold]Groups of tests slower than the rest[/bold] (time over the others' mean):",
    ]


def _histogram_text(histogram: list[dict[str, Any]]) -> str:
    """``By duration: 300 at 10-100 ms, 12 at 0.1-1 s, 2 over 100 s.``, empty buckets left out."""

    def bound(le: float) -> str:
        return f"{le * 1000:g}" if le < 1 else f"{le:g}"

    parts, below = [], None
    for bucket in histogram:
        n, le = bucket["tests"], bucket["le"]
        if n and below is None:
            parts.append(f"{n:,} under {bound(le)} {'ms' if le < 1 else 's'}")
        elif n and le is None:
            parts.append(f"{n:,} over {bound(below)} s")
        elif n:
            unit = "ms" if le < 1 else "s"
            low = bound(below) if (below < 1) == (le < 1) else f"{below:g}"
            parts.append(f"{n:,} at {low}-{bound(le)} {unit}")
        below = le
    return f"By duration: {', '.join(parts)}." if parts else ""


def _cluster_lines(i: int, cluster: dict[str, Any]) -> list[str]:
    lines = [
        f"  {i}. {cluster['tests']:,} tests at {cluster['mean_s']:.2f} s each vs "
        f"{cluster['others_mean_s']:.2f} s: +{cluster['excess_s']:,.1f} s ({_share(cluster)})",
        f"     run: {_files(cluster, cap=None)}",
    ]
    if cluster.get("within"):
        outer = cluster["within"]
        lines.append(
            f"     [dim]inside the {outer['tests']:,} tests that run {_files(outer)}[/dim]"
        )
    if cluster["fixture"]:
        fx = cluster["fixture"]
        others = f"{fx['others']:,} other timed tests" if fx["others"] else "no other timed test"
        lines.append(
            f"     fixture: [cyan]{escape(fx['name'])}[/cyan] ({_where(fx)}), asked for by "
            f"{fx['tests']:,} of them and {others}"
        )
    slowest = ", ".join(
        f"{escape(_short_test(t['test_id']))} {t['duration_s']:.2f} s" for t in cluster["slowest"]
    )
    lines.append(f"     slowest: {slowest}")
    return lines


def _short_test(test_id: str) -> str:
    """``tests/unit/test_add.py::test_a[x/y]`` as ``test_add.py::test_a[x/y]``."""
    path, sep, name = test_id.partition("::")
    return f"{path.rsplit('/', 1)[-1]}{sep}{name}"


def _files(group: dict[str, Any], cap: int | None = 1) -> str:
    """A group's files, the first *cap* of them named (all listed ones for ``None``)."""
    shown = group["files"] if cap is None else group["files"][:cap]
    more = group["files_total"] - len(shown)
    named = ", ".join(escape(f) for f in shown)
    return f"{named} and {more} more file{'s' if more != 1 else ''}" if more else named


def _share(group: dict[str, Any]) -> str:
    return f"{group['share']:.0%}" if group["share"] is not None else "unknown share"


def _where(fixture: dict[str, Any]) -> str:
    line = f":{fixture['line']}" if fixture["line"] else ""
    return f"{escape(fixture['file_path'])}{line}"
