"""What to run to collect evidence, per build unit: the plan ``evidence setup`` prints.

:func:`evidence_setup` reads a checkout and says, for each unit the coverage
stacks name (:mod:`repowise.core.test_runners.stacks`), the command that
writes a report repowise reads, what that command needs first, where the
report lands, and the exact ``repowise`` line that ingests it, then the
runtime targets worth profiling (:mod:`.runtime_setup`) and the JUnit XML
report its tests can write for test timings. A report already on
disk comes first. ``next_call`` is the sequence of steps an agent runs next,
each with the directory it runs in (and, for a step that needs it, the
environment). Its test step writes the test timings with the coverage, so one
run gives both. Nothing is written.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Collection, Iterable, Sequence
from pathlib import Path
from typing import Any

from ..build_units.model import BuildUnitIndex
from ..settings.plugins import set_secret_command
from ..test_runners.packages import quote_arg
from ..test_runners.stacks import Stack, detect_repo_stacks
from .ci_snippet import ci_snippet
from .runtime_setup import (
    ARGS_PLACEHOLDER,
    CLASS_ORDER,
    EVIDENCE_STATUS_COMMAND,
    PERF_PROFILE,
    RuntimeInputs,
    evidence_ingest_line,
    is_offered,
    offered_targets,
    runtime_targets,
    stores_run,
    timed_target,
)

#: Builds the index evidence joins to; no model calls, no API key.
INIT_COMMAND = "repowise init --yes --no-prose"
#: What a person runs; ``SETUP_COMMAND`` is the same plan as JSON for an agent.
EVIDENCE_SETUP = "repowise evidence setup"
SETUP_COMMAND = f"{EVIDENCE_SETUP} --format json"
#: The coverage part of the plan alone.
COVERAGE_SETUP = "repowise coverage setup"
COVERAGE_STATUS_COMMAND = "repowise coverage status"
#: Says what is wrong with an index that exists but cannot be read.
DOCTOR_COMMAND = "repowise doctor"
#: Brings an index written by an older repowise up to date.
UPDATE_COMMAND = "repowise update"

#: Error trackers by the name a person knows them by.
ERROR_TRACKERS = {"sentry": "Sentry", "opentelemetry": "OpenTelemetry"}
#: The secret the ``repowise-sentry`` plugin reads its token from.
SENTRY_TOKEN_ENV = "REPOWISE_PLUGIN_SENTRY_TOKEN"
#: Where the plugin sends that token: a destination, read from the process environment only.
SENTRY_BASE_URL_ENV = "REPOWISE_PLUGIN_SENTRY_BASE_URL"
#: For an organization not on sentry.io, in every Sentry offer.
SENTRY_BASE_URL_NOTE = (
    f"On the EU region or a self-hosted Sentry, also set {SENTRY_BASE_URL_ENV} (https://de.sentry.io "
    "or the instance's URL) in the environment that runs repowise, never in .repowise/.env."
)
#: What the OpenTelemetry Collector adds to write what ``evidence add`` reads.
OTEL_COLLECTOR_SNIPPET = """exporters:
  file:
    path: ./traces.json
service:
  pipelines:
    traces: {exporters: [file]}"""
_SENTRY_PURPOSE = (
    "Connect production errors from Sentry, so each error group names the function it was "
    "raised in. Ask the person once for the Sentry organization and project slugs, for the "
    "steps that set plugins.sentry.org and plugins.sentry.projects, and to create a Sentry "
    "internal-integration token (scopes org:read, project:read, event:read) and save it "
    f"themselves with `{set_secret_command(SENTRY_TOKEN_ENV)}` in their terminal, so later "
    "syncs have it. Never pipe it in yourself. Never ask for the token in the chat and never "
    "make one up; once it is saved, run the sync without setting it. For "
    "plugins.sentry.runtime_root, use the directory the deployed app's code lives in (a "
    "container's /app; leave that step out when the app runs from this checkout). A group "
    "names a function only when its sample's "
    "release is the deployed commit's full SHA: check that the code or its deploy sets the "
    "SDK's release to it (release= in the SDK's init, or SENTRY_RELEASE=<sha> where it "
    "deploys), and tell the person when it does not. With no token, store any event's JSON "
    "(the event page's JSON link) instead: "
    "repowise evidence add event.json --workload <service> --runtime-root <path>. "
    + SENTRY_BASE_URL_NOTE
)
#: Appended to the OpenTelemetry offer's purpose: the commit each sample is placed at.
_OTEL_RELEASE = (
    " A group names a function only when the service reports the deployed commit's full SHA: "
    "check that its deploy sets OTEL_RESOURCE_ATTRIBUTES=vcs.ref.head.revision=<sha> (or "
    "service.version to the SHA), and tell the person when it does not."
)
_OTEL_PURPOSE = (
    "Connect production errors from OpenTelemetry, so each error group names the function it "
    "was raised in. Add this file exporter to the Collector's config (keep the exporters its "
    "traces pipeline already lists), copy the traces.json it writes here and replace <path> "
    "with the directory the service's code lives in (a container's /app; leave "
    "--runtime-root out when it runs from this checkout). The run is named after the "
    "service.name the file holds."
)

# A report glob ``coverage add`` expands itself, so no shell may expand it first.
_GLOB = re.compile(r"[*?\[\]{}]")


def _report_arg(path: str) -> str:
    """*path* as one argument: a glob single-quoted (literal in sh and PowerShell alike)."""
    return f"'{path}'" if _GLOB.search(path) and "'" not in path else quote_arg(path)


def coverage_ingest_line(reports: Iterable[str]) -> str:
    """The ``coverage add`` line for *reports*, repo-relative, run from the repository root."""
    return "repowise coverage add " + " ".join(_report_arg(r) for r in reports)


def _joined(root: str, rel: str) -> str:
    return posixpath.join(root, rel) if root else rel


def _written_reports(stack: Stack) -> list[str]:
    """What the stack's command writes, repo-relative: the report, and ``.coverage`` with contexts."""
    reports = list(stack.report_paths()[:1])
    reports += [_joined(stack.root, r) for r in stack.push_reports.split()]
    return reports


def _found(repo_root: Path, stack: Stack, claimed: set[str]) -> list[str]:
    """Reports matching *stack*'s globs already on disk, minus ones a deeper unit claimed."""
    from ..analysis.health.coverage import discover_artifacts

    out: list[str] = []
    globs = [*stack.report_paths(), *(_joined(stack.root, r) for r in stack.push_reports.split())]
    for path in discover_artifacts(repo_root, globs=globs):
        try:
            rel = path.resolve().relative_to(repo_root.resolve()).as_posix()
        except ValueError:
            continue
        if rel not in claimed:
            claimed.add(rel)
            out.append(rel)
    return out


def _measures(repo_root: Path, found: list[str], head: str | None) -> bool:
    """Whether reports *found* on disk measure *head*, by the commit ``coverage add`` would stamp.

    A report written before the last commit is stamped with the commit it
    measured, so ingesting it again never brings coverage to HEAD: the unit's
    command has to run again instead.
    """
    from ..analysis.health.coverage import measurement_commit, oldest_report_time

    if head is None:
        return True
    when = oldest_report_time(repo_root / p for p in found)
    return measurement_commit(repo_root, when, head) == head


def _coverage_unit(stack: Stack, found: list[str], current: bool) -> dict[str, Any]:
    """One unit's coverage plan, from :meth:`Stack.to_dict` plus what is on disk.

    *current*: the reports *found* measure HEAD. Reports from an older commit
    are listed, and the ingest line names what the command writes instead.
    """
    shown = stack.to_dict()
    if found and (current or not shown["command"]):
        ingest: str | None = coverage_ingest_line(found)
    elif shown["command"]:
        ingest = coverage_ingest_line(_written_reports(stack))
    else:
        ingest = None
    has_map = shown["command"] and stack.push_reports
    per_test_map = _joined(stack.root, stack.push_reports.split()[0]) if has_map else None
    return {
        "root": shown["root"],
        "stack": shown["stack"],
        "runner": shown["runner"],
        "package_manager": shown["package_manager"],
        "coverage": {
            "command": shown["command"],
            # What the command needs in its environment, name to value (None: nothing).
            "env": stack.environ() or None,
            "prerequisites": shown["prerequisites"],
            "reports": shown["reports"],
            "found": found,
            "found_current": bool(found) and current,
            "ingest": ingest,
            # The file the command also writes that builds the per-test map
            # (coverage.py's ``.coverage`` with test contexts); ingest it with the report.
            "per_test_map": per_test_map,
            "reason": shown["reason"],
            "notes": shown["notes"],
        },
    }


def _step(repo_root: Path, rel_dir: str, command: str) -> dict[str, Any]:
    return {"cwd": str(repo_root / rel_dir) if rel_dir else str(repo_root), "run": command}


def _found_call(repo_root: Path, units: Sequence[dict[str, Any]]) -> dict[str, Any] | None:
    """Ingest every report on disk that measures HEAD, of every unit, in one call."""
    current = [r for u in units if u["coverage"]["found_current"] for r in u["coverage"]["found"]]
    if not current:
        return None
    return {
        "purpose": "Ingest the coverage reports already on disk.",
        "steps": [
            _step(repo_root, "", coverage_ingest_line(current)),
            _step(repo_root, "", COVERAGE_STATUS_COMMAND),
        ],
    }


def _timed(unit: dict[str, Any]) -> dict[str, Any] | None:
    """The unit's test timings when its test step writes and ingests them, else None."""
    timings = unit.get("test_timings") or {}
    return timings if timings.get("command") and timings.get("ingest") else None


def _wants_tests(unit: dict[str, Any], covered: bool, done: Collection[str]) -> bool:
    """Whether the unit's tests still have something to measure: coverage, or its timings."""
    timings = _timed(unit)
    if not unit["coverage"]["command"]:
        return False
    return not covered or (timings is not None and timings["workload"] not in done)


def _test_run(repo_root: Path, unit: dict[str, Any]) -> dict[str, Any]:
    """The unit's test step: its coverage command, with the timings flag when it takes one,
    and the environment both need."""
    cov, timings = unit["coverage"], _timed(unit)
    run = _step(repo_root, unit["root"], timings["command"] if timings else cov["command"])
    env = {**(cov["env"] or {}), **((timings or {}).get("env") or {})}
    if env:
        run["env"] = env
    return run


def _coverage_call(
    repo_root: Path, units: Sequence[dict[str, Any]], *, covered: bool, done: Collection[str]
) -> dict[str, Any] | None:
    """Run the first unit with a coverage command that still has something to measure, and ingest
    what it wrote: the coverage report and, where the runner writes one, its test timings.

    *covered*: coverage at this commit is stored, so only a unit whose test timings
    are not (*done* lacks their workload) runs again.
    """
    unit = next((u for u in units if _wants_tests(u, covered, done)), None)
    if unit is None:
        return None
    cov, timings = unit["coverage"], _timed(unit)
    where = unit["root"] or "the repository root"
    return {
        "purpose": f"Run the {unit['stack']} tests in {where} with coverage"
        + (" and test timings, then ingest both." if timings else ", then ingest the report."),
        "steps": [
            *(_step(repo_root, unit["root"], p) for p in cov["prerequisites"]),
            _test_run(repo_root, unit),
            _step(repo_root, "", cov["ingest"]),
            *([_step(repo_root, "", _just_ran(timings["ingest"]))] if timings else []),
            _step(repo_root, "", COVERAGE_STATUS_COMMAND),
        ],
    }


def _just_ran(ingest: str) -> str:
    """*ingest* as the step right after the run that wrote its file: the run
    finished now, which the stored run keeps as its time (``--measured-at``)."""
    return f"{ingest} --measured-at now"


def _best_target(units: Sequence[dict[str, Any]], done: Collection[str]) -> dict[str, Any] | None:
    """The best target not in *done* (entry point, then benchmark, then tests) setup can run.

    A target with a ``reason`` (an entry point waiting for its arguments) is the agent's to finish, never a step.
    """
    targets = [
        t
        for u in units
        for t in u.get("runtime", ())
        if t["ingest"] and t["reason"] is None and t["workload"] not in done
    ]
    return min(targets, key=lambda t: CLASS_ORDER.index(t["class"])) if targets else None


def _profile_call(repo_root: Path, target: dict[str, Any], *, lead: str = "") -> dict[str, Any]:
    """Profile *target* and ingest it; *lead* opens the purpose when set."""
    cwd = {"cwd": target["cwd"]}
    purpose = lead or f"Profile {target['workload']} ({target['class']}), then ingest the profile."
    note = f" {target['note']}" if target.get("note") else ""
    return {
        "purpose": purpose + note,
        "steps": [
            *({**cwd, "run": p} for p in target["prerequisites"]),
            {**cwd, "run": target["command"]},
            # A ``perf profile`` command stores its run itself: no ingest line.
            *([_step(repo_root, "", _just_ran(target["ingest"]))] if target["ingest"] else []),
            _step(repo_root, "", EVIDENCE_STATUS_COMMAND),
        ],
    }


def _entry_measured(target: dict[str, Any], done: Collection[str]) -> bool:
    """Whether a run of the entry point *target* is stored under filled arguments
    (``app`` or ``app build``); one stored under the unfilled name (``app <args>``) does not count.
    *done* holds only runs of the program (:func:`_measured_at` with *entry*), so a
    benchmark named ``app bench`` is not one."""
    workload = target["workload"]
    return any(
        (d == workload or d.startswith(workload + " ")) and ARGS_PLACEHOLDER not in d for d in done
    )


def _waiting_entry_points(
    planned: Sequence[dict[str, Any]], done: Collection[str]
) -> list[dict[str, Any]]:
    """Entry points waiting for their arguments, or servers waiting for requests, not measured here."""
    return [
        t
        for u in planned
        for t in u.get("runtime", ())
        if t["class"] == "entry_point"
        and t["command"]
        and is_offered(t)
        and t["reason"]
        and not _entry_measured(t, done)
    ]


#: Opens the purpose of a profile of tests or benchmarks when no entry point is found,
#: so nobody expects ``get_answer`` to lead with it.
_NO_LEAD_NOTE = (
    "Profile {workload} ({cls}), then ingest the profile. Repowise found no entry point "
    "to profile here, and only a run of the program leads a speed answer, so answers will "
    "not lead with this run. A representative run of the program, added with "
    "`--class entry_point`, would."
)


#: Ends the lead call's purpose when nothing else is left to run, so an agent that
#: cannot run the program here stops instead of repeating it.
_ONLY_LEAD_LEFT = "Nothing else is left to run here: if the program cannot run here, stop."


def _lead_target(planned: Sequence[dict[str, Any]]) -> dict[str, Any] | None:
    """The entry point a call leads with while no run that may lead a speed answer is stored.

    No stored workload counts as its run: with none of a leading class stored, a
    workload that shares its name (``app bench``, a benchmark) did not measure it.
    """
    waiting = _waiting_entry_points(planned, ())
    return waiting[0] if waiting else None


#: Reads the workload and the stored command back off an ingest line
#: (:func:`~.runtime_setup.evidence_ingest_line` writes both in double quotes).
_INGEST_WORKLOAD = re.compile(r'--workload "([^"]*)"')
_INGEST_COMMAND = re.compile(r'--command "([^"]*)"')
#: Prerequisite steps ``perf profile`` does itself: removing an older profile.
CLEAN_STEP = "git clean "


def _one_command_call(target: dict[str, Any], lead: str) -> dict[str, Any] | None:
    """An entry point waiting for its arguments as one ``repowise perf profile`` step
    (profile, ingest under the same workload and command), after the unit's own
    install steps; None when its ingest line stores no command (a nested unit, a
    command a shell reads differently) or the unit runs under ``uv``, whose recipe
    brings pyinstrument with ``--with`` instead of an install step."""
    workload = _INGEST_WORKLOAD.search(target["ingest"] or "")
    command = _INGEST_COMMAND.search(target["ingest"] or "")
    if not workload or not command or command.group(1).startswith("uv run"):
        return None
    cwd = {"cwd": target["cwd"]}
    return {
        "purpose": f"{lead} Replace both {ARGS_PLACEHOLDER} with the arguments of a representative "
        f"run: in --workload a short name for them (the subcommand), after -- the full "
        "arguments. One command profiles the run and stores it.",
        "steps": [
            *({**cwd, "run": p} for p in target["prerequisites"] if not p.startswith(CLEAN_STEP)),
            {
                **cwd,
                "run": f"{PERF_PROFILE} --no-baseline --class {target['class']} "
                f'--workload "{workload.group(1)}" -- {command.group(1)}',
            },
        ],
    }


def _lead_call(
    root: Path, planned: Sequence[dict[str, Any]], fallback: dict[str, Any] | None
) -> dict[str, Any] | None:
    """With no run stored that may lead a speed answer, the first entry point waiting for its
    arguments, ahead of the tests; *fallback* is what to run instead when the program cannot
    run here. None when no entry point waits.

    Its steps hold ``<args>``, which a shell refuses as printed, so the agent fills them in.
    """
    target = _lead_target(planned)
    if target is None:
        return None
    lead = (
        f"Profile a real run of {target['workload']} first: a speed answer leads only "
        "with a run of the program, never with its tests."
    )
    call = _one_command_call(target, lead) or _profile_call(
        root, target, lead=f"{lead} {target['reason']}"
    )
    if fallback:
        return {**call, "fallback": fallback}
    # Everything else is measured: an agent that cannot run the program here is done.
    return {**call, "purpose": call["purpose"] + " " + _ONLY_LEAD_LEFT}


def evidence_setup(
    repo_root: str | Path,
    *,
    indexed: bool,
    units: BuildUnitIndex | None = None,
    head: str | None = None,
    coverage_commit: str | None = None,
    runtime: RuntimeInputs | None = None,
    coverage_only: bool = False,
    index_error: str | None = None,
    index_fix: str = DOCTOR_COMMAND,
    ci: str | None = None,
    branch: str | None = None,
) -> dict[str, Any]:
    """The setup plan for the checkout at *repo_root*, JSON-ready.

    *units* is the stored build-unit index (``None`` or empty without an
    index); *indexed* says whether the repository has one, since every ingest
    line needs it. *head* is the commit the checkout is at, when git can say.
    *coverage_commit* is the commit the newest stored coverage measured.
    *runtime* is what the index knows about entry points and benchmarks; each
    unit lists its runtime targets unless *coverage_only*. ``next_call``
    ingests a coverage report on disk first, then profiles the best runtime
    target, then runs a unit's tests with coverage. What is already stored
    for *head* (coverage, a workload's run) is not asked for again, so an
    agent that reruns setup after each step comes to an end.
    *index_error* is why an index that exists could not be read: the plan
    then sends the agent to *index_fix* (``repowise doctor`` unless the
    error names another), never to a fresh ``init``.
    With *ci* (``github`` or ``gitlab``), ``ci`` holds the CI file that runs
    each unit's tests with coverage on pushes to *branch*
    (:func:`~.ci_snippet.ci_snippet`); the caller writes it.
    """
    root = Path(repo_root)
    stacks = detect_repo_stacks(root, units)
    claimed: set[str] = set()
    # Deepest unit first, so a nested unit keeps its own report from the root's globs.
    found = {
        id(s): _found(root, s, claimed)
        for s in sorted(stacks, key=lambda s: -(s.root.count("/") + bool(s.root)))
    }
    planned = [_coverage_unit(s, found[id(s)], _measures(root, found[id(s)], head)) for s in stacks]
    if not coverage_only:
        _add_runtime(root, stacks, planned, runtime, head, units)
        for stack, unit in zip(stacks, planned, strict=True):
            unit["test_timings"] = _test_timings(stack, head)
    covered = head is not None and coverage_commit == head
    done = _measured_at(runtime, head)
    # A unit whose timings report on disk was written at this commit already ran its tests
    # here: its ingest failed or was refused, and running the suite again changes nothing.
    ran = {
        unit["test_timings"]["workload"]
        for stack, unit in zip(stacks, planned, strict=True)
        if covered and unit.get("test_timings") and _timings_ran(root, stack, head)
    }
    leads = runtime is None or runtime.leads
    errors = (
        None if coverage_only or runtime is None else errors_offer(root, runtime.error_reporters)
    )
    # The error tracker comes last: it needs the person's token, everything runnable first.
    runnable = _next_call(
        root, planned, indexed=indexed, covered=covered, done=done, ran=ran, leads=leads
    )
    first = runnable or _errors_call(errors)
    # The entry point a call leads with is its steps, so ``optional`` names only the others.
    lead = None if leads else _lead_target(planned)
    led = lead if lead is not None and _leads_with(first, lead) else None
    entry_done = _measured_at(runtime, head, entry=True)
    next_call = _with_optional(first, _optional_entry_points(planned, entry_done, led))
    if next_call is not None:
        reason = None
    elif indexed and covered and not coverage_only and not _offers_runtime(planned):
        reason = (
            "Coverage at this commit is ingested. No unit has an entry point, benchmark "
            "or test suite repowise can profile, so there is nothing left to run."
        )
    elif indexed and covered:
        reason = "Evidence at this commit is ingested; nothing left to run."
    else:
        reason = "No unit has a command repowise is sure of; see each unit's reason."
    if index_error is not None:
        next_call = {
            "purpose": "The index exists but could not be read; find out why.",
            "steps": [_step(root, "", index_fix)],
        }
        reason = f"The index could not be read: {index_error}"
    plan = {
        "repo": str(root),
        "indexed": indexed,
        "commit": head,
        "units": planned,
        "next_call": next_call,
        "reason": reason,
    }
    if errors is not None:
        plan["errors"] = _errors_block(errors, called=runnable is None)
    if ci is not None:
        plan["ci"] = ci_snippet(stacks, ci, branch)
    return plan


def _test_timings(stack: Stack, head: str | None) -> dict[str, Any] | None:
    """How the unit's test run writes JUnit XML (or ``go test -json``), and the line that
    ingests it; None when unknown.

    ``flag`` is what to add to the unit's own test command (None: the runner
    writes the report by default); ``env`` is what that command needs in its
    environment for the report, name to value (None: nothing). ``command`` is
    the unit's coverage command with the flag added, the one ``next_call`` runs,
    so one run gives coverage and test timings (None when the flag cannot be
    added to it). ``workload`` is the name the timings are stored under.
    """
    if not stack.junit_report:
        return None
    report = _joined(stack.root, stack.junit_report)
    # ``go test`` names Go's runner; the workload reads ``go tests``.
    runner = (stack.suite.split() or [stack.runner or stack.language])[0].removesuffix(" test")
    workload = f"{stack.root}: {runner} tests" if stack.root else f"{runner} tests"
    command = stack.to_dict()["command"]
    return {
        "flag": stack.junit_flag or None,
        "env": stack.junit_environ() or None,
        "report": report,
        "command": stack.with_junit(command) if command else None,
        "workload": workload,
        "ingest": evidence_ingest_line(_report_arg(report), workload, "unit_test", head)
        if head
        else None,
    }


def _timings_ran(repo_root: Path, stack: Stack, head: str | None) -> bool:
    """Whether the unit's test timings report is on disk and was written at *head*."""
    from ..analysis.health.coverage import discover_artifacts

    report = _joined(stack.root, stack.junit_report)
    pattern = report if report.endswith((".xml", ".json")) else f"{report}/*.xml"
    found = discover_artifacts(repo_root, globs=[pattern])
    rel = [p.resolve().relative_to(repo_root.resolve()).as_posix() for p in found]
    return bool(rel) and _measures(repo_root, rel, head)


def errors_reporter(reporters: Iterable[tuple[str, str]]) -> tuple[str, list[str]] | None:
    """The one error tracker to offer and the manifests that declare it, from
    ``(source, manifest)`` pairs (:func:`~.runtime_setup.error_reporters`): Sentry
    when declared, whose plugin syncs every window, else OpenTelemetry."""
    pairs = list(reporters)
    if not pairs:
        return None
    source = "sentry" if any(s == "sentry" for s, _ in pairs) else "opentelemetry"
    return source, sorted({m for s, m in pairs if s == source})


def errors_offer(root: Path, reporters: Iterable[tuple[str, str]]) -> dict[str, Any] | None:
    """How to connect the error tracker the code reports to, as a call; None with none.

    Sentry: the steps its catalog row has left (install ``repowise-sentry``
    where repowise runs, the organization and project, then sync with the token
    the person saved). OpenTelemetry: the Collector's ``file`` exporter, then
    ``evidence add`` on what it wrote.
    """
    chosen = errors_reporter(reporters)
    if chosen is None:
        return None
    source, declared = chosen
    if source == "sentry":
        # No secret step: the person saves the token in .repowise/.env, which
        # the plugin reads, and a placeholder set here would win over it.
        # Synced, yet no error is stored: the sync is the step that stores one.
        steps = [_step(root, "", s["command"]) for s in _sentry_steps(root) if not s["secret"]]
        steps = steps or [_step(root, "", "repowise sources sync --source sentry")]
        return {
            "source": source,
            "declared_in": declared,
            "purpose": _SENTRY_PURPOSE,
            "steps": steps,
        }
    return {
        "source": source,
        "declared_in": declared,
        "purpose": _OTEL_PURPOSE + _OTEL_RELEASE,
        "collector": OTEL_COLLECTOR_SNIPPET,
        "steps": [
            _step(
                root,
                "",
                "repowise evidence add traces.json --runtime-root <path>",
            )
        ],
    }


def _sentry_steps(root: Path) -> list[dict[str, Any]]:
    """The steps Sentry's catalog row has left here; every step when the
    repository's config cannot be read to tell."""
    from ..plugins.catalog import CatalogRow, _install_command, catalog_rows, entry, row_steps
    from ..repo_config import RepoConfigError

    try:
        row = next(r for r in catalog_rows(root, signals={}) if r.entry.id == "sentry")
    except RepoConfigError:
        item = entry("sentry")
        assert item is not None
        row = CatalogRow(item, "not_installed", next_command=_install_command(item))
    return row_steps(row)


def _errors_block(errors: dict[str, Any], *, called: bool) -> dict[str, Any]:
    """The plan's ``errors``: the tracker and where it is declared, and its call
    unless ``next_call`` already is that call (one copy of it in the plan)."""
    if called:
        return {"source": errors["source"], "declared_in": errors["declared_in"]}
    return errors


def _errors_call(errors: dict[str, Any] | None) -> dict[str, Any] | None:
    """The offer as a ``next_call``: what it is for and its steps."""
    if errors is None:
        return None
    return {k: v for k, v in errors.items() if k in ("purpose", "collector", "steps")}


def _offers_runtime(planned: Sequence[dict[str, Any]]) -> bool:
    """Whether any unit lists a runtime target with an ingest line (:func:`offered_targets`)."""
    return any(is_offered(t) for u in planned for t in u.get("runtime", ()))


def runtime_offer(
    repo_root: str | Path,
    *,
    units: BuildUnitIndex | None,
    runtime: RuntimeInputs,
    head: str | None,
) -> list[dict[str, Any]]:
    """:func:`~.runtime_setup.offered_targets` for the checkout at *repo_root*:
    the runtime targets its plan prints an ingest line for. Blocking reads."""
    root = Path(repo_root)
    stacks = detect_repo_stacks(root, units)
    return offered_targets(stacks, root, runtime, head, _go_mains(root, stacks), units)


async def load_runtime_offer(
    session: Any, repository_id: str, repo_root: str | Path | None, head: str | None
) -> list[dict[str, Any]] | None:
    """:func:`runtime_offer` from the stored build units and runtime inputs;
    None when *repo_root* is not a checkout on this machine."""
    import asyncio

    from ..persistence.crud.build_units import load_build_units
    from .runtime_setup import load_runtime_inputs

    root = Path(repo_root) if repo_root else None
    if root is None or not root.is_dir():
        return None
    units = await load_build_units(session, repository_id)
    runtime = await load_runtime_inputs(session, repository_id)
    return await asyncio.to_thread(runtime_offer, root, units=units, runtime=runtime, head=head)


def offered_classes(offer: Iterable[dict[str, Any]]) -> tuple[str, ...]:
    """The workload classes in *offer*, in :data:`~.runtime_setup.CLASS_ORDER`."""
    found = {t["class"] for t in offer}
    return tuple(c for c in CLASS_ORDER if c in found)


def _with_optional(
    next_call: dict[str, Any] | None, optional: dict[str, Any] | None
) -> dict[str, Any] | None:
    """*next_call* carrying *optional* under ``optional``.

    With no step left, the call is still there, with no steps, so an agent
    that stops at a null ``next_call`` never stops before the entry points.
    """
    if optional is None:
        return next_call
    if next_call is None:
        next_call = {
            "purpose": "Only entry points waiting for their arguments are left.",
            "steps": [],
        }
    return {**next_call, "optional": optional}


def _leads_with(call: dict[str, Any] | None, target: dict[str, Any]) -> bool:
    """Whether *call* runs *target*: its steps hold ``<args>`` (:func:`_lead_call`), or
    run the target's own command (a server's)."""
    steps = (call or {}).get("steps", ())
    return _holds_args(call) or any(s["run"] == target["command"] for s in steps)


def _holds_args(call: dict[str, Any] | None) -> bool:
    """Whether *call*'s steps hold ``<args>``: it leads with an entry point (:func:`_lead_call`)."""
    return any(ARGS_PLACEHOLDER in s["run"] for s in (call or {}).get("steps", ()))


def _optional_entry_points(
    planned: Sequence[dict[str, Any]], done: Collection[str], led: dict[str, Any] | None = None
) -> dict[str, Any] | None:
    """Entry points waiting for their arguments, or servers waiting for requests,
    not measured here, by workload.

    Never a step, so named here. An entry point counts as measured once a
    profile of the program (an ``entry_point`` or ``load_test`` run, *done*) is
    stored at this commit as ``app`` or ``app build``, but not a benchmark
    named ``app bench`` nor a run stored under the unfilled name (``app <args>``). Only names,
    so the default answer stays small; each target's command and ingest line
    are in ``units[].runtime``.
    """
    waiting = [t for t in _waiting_entry_points(planned, done) if t is not led]
    if not waiting:
        return None
    stores = ", where it has one" if any(map(stores_run, waiting)) else ""
    return {
        "purpose": f"Fill {ARGS_PLACEHOLDER} of these entry points (units[].runtime) with a "
        "representative run, or send a server representative requests while it runs, then run "
        f"each command and its ingest line{stores}.",
        "workloads": [t["workload"] for t in waiting],
    }


def _add_runtime(
    root: Path,
    stacks: Sequence[Stack],
    planned: Sequence[dict[str, Any]],
    runtime: RuntimeInputs | None,
    head: str | None,
    units: BuildUnitIndex | None,
) -> None:
    """Give each planned unit its runtime targets; none without runtime inputs (no index)."""
    mains = _go_mains(root, stacks) if runtime is not None else []
    roots = {s.root for s in stacks}
    for stack, unit in zip(stacks, planned, strict=True):
        unit["runtime"] = (
            runtime_targets(stack, root, runtime, head, mains, roots, units)
            if runtime is not None
            else []
        )


def _measured_at(
    runtime: RuntimeInputs | None, head: str | None, *, entry: bool = False
) -> set[str]:
    """Workloads with a stored run at *head*; with *entry*, only profiles of the program."""
    if runtime is None or head is None:
        return set()
    runs = runtime.entry_measured if entry else runtime.measured
    return {workload for workload, commit in runs if commit == head}


def _next_call(
    root: Path,
    planned: Sequence[dict[str, Any]],
    *,
    indexed: bool,
    covered: bool,
    done: set[str],
    ran: Collection[str] = (),
    leads: bool = True,
) -> dict[str, Any] | None:
    """Index first; then a report on disk, the best profile, the tests with coverage.

    *covered*: coverage at this commit is stored. *done*: workloads measured here.
    *ran*: test-timing workloads whose report on disk was written at this commit.
    *leads*: a run that may lead a speed answer is stored; without one, an entry
    point waiting for its arguments comes before the tests (:func:`_lead_call`),
    and a profile of tests or benchmarks says it will not lead.
    """
    if not indexed:
        return {
            "purpose": "Index the repository (evidence joins to the index), then ask again.",
            "steps": [_step(root, "", INIT_COMMAND), _step(root, "", SETUP_COMMAND)],
        }
    found = None if covered else _found_call(root, planned)
    if found is not None:
        return found
    best = _best_target(planned, done)
    runnable = (_profile_call(root, best) if best else None) or _coverage_call(
        root, planned, covered=covered, done={*done, *ran}
    )
    if leads or (best is not None and best["class"] == "entry_point"):
        return runnable
    return _without_lead(root, planned, best, runnable)


def _without_lead(
    root: Path,
    planned: Sequence[dict[str, Any]],
    best: dict[str, Any] | None,
    runnable: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """``next_call`` while no run that may lead a speed answer is stored: an entry point
    waiting for its arguments first (*runnable* as its fallback), else *runnable*, its
    purpose saying it will not lead when no entry point is offered at all."""
    lead = _lead_call(root, planned, runnable)
    if lead is not None:
        return lead
    if best is None or _offers_entry_point(planned):
        return runnable
    return _profile_call(
        root, best, lead=_NO_LEAD_NOTE.format(workload=best["workload"], cls=best["class"])
    )


def _offers_entry_point(planned: Sequence[dict[str, Any]]) -> bool:
    """Whether any unit lists an entry point with an ingest line, measured here or not."""
    return any(
        t["class"] == "entry_point" and is_offered(t) for u in planned for t in u.get("runtime", ())
    )


def timed_targets(
    repo_root: str | Path,
    paths: Iterable[str],
    *,
    units: BuildUnitIndex | None,
    runtime: RuntimeInputs,
    stacks: Sequence[Stack] | None = None,
    go_mains: Sequence[str] | None = None,
) -> dict[str, dict[str, Any]]:
    """For each repo-relative path in *paths*, the workload ``perf measure``
    times for a change there (:func:`~.runtime_setup.timed_target`); a path
    with none is left out. One stack detection for all of them, or *stacks*
    when the caller already detected them for this tree. Pass *go_mains*
    when the caller already cached :func:`detect_go_mains` for the session.
    Blocking reads.
    """
    root = Path(repo_root)
    if stacks is None:
        stacks = detect_repo_stacks(root, units)
    mains = list(go_mains) if go_mains is not None else detect_go_mains(root, stacks)
    out: dict[str, dict[str, Any]] = {}
    # Files of one language in one directory share a unit, so its targets are read once.
    seen: dict[tuple[str, str], dict[str, Any] | None] = {}
    for path in paths:
        key = (posixpath.splitext(path)[1], posixpath.dirname(path))
        if key not in seen:
            seen[key] = timed_target(stacks, root, runtime, path, mains, units)
        target = seen[key]
        if target:
            out[path] = target
    return out


def detect_go_mains(root: Path, stacks: Sequence[Stack]) -> list[str]:
    """Go ``package main`` directories, read only when a unit is Go."""
    if not any(s.language == "go" for s in stacks):
        return []
    from ..analysis.published_packages import BuildFacts, go_main_packages

    return go_main_packages(BuildFacts(root))


_go_mains = detect_go_mains


__all__ = [
    "COVERAGE_SETUP",
    "COVERAGE_STATUS_COMMAND",
    "DOCTOR_COMMAND",
    "ERROR_TRACKERS",
    "EVIDENCE_SETUP",
    "INIT_COMMAND",
    "SETUP_COMMAND",
    "UPDATE_COMMAND",
    "coverage_ingest_line",
    "errors_offer",
    "errors_reporter",
    "evidence_setup",
    "load_runtime_offer",
    "offered_classes",
    "runtime_offer",
    "timed_targets",
]
