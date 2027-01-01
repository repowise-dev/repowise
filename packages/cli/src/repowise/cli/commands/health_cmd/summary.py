"""Console renderers for the top-of-report summary lines.

The Fix-first lead, performance-risk headline, band distribution, README
badge, and the "does the score find the bugs?" defect-accuracy line.
"""

from __future__ import annotations

import shlex
from typing import Any

from repowise.cli.helpers import console


def _render_fix_first(loaded: tuple[Any, Any] | None) -> None:
    """What to fix first, as core ranks it: title, where, why, effort, how to
    verify. ``loaded`` is the head of the due queue and the items' stored
    counts. The backlog (``later`` items) is counted on its own line, never
    listed among the queue's items."""
    from rich.markup import escape

    if loaded is None:
        return
    queue, counts = loaded
    backlog = max(counts.eligible - counts.due, 0)
    if not queue.items:
        empty = "nothing due" if backlog else "nothing eligible"
        console.print(f"\n[bold]Fix first[/bold]: {empty} in the stored analysis.")
        _render_backlog_line(backlog)
        return
    shown = queue.items
    console.print(
        f"\n[bold]Fix first[/bold] [dim]({len(shown)} of {counts.due:,} due; "
        f"{counts.inventory:,} in the inventory, tests, tooling and "
        "history-only files left out)[/dim]"
    )
    # Numbered by place in the queue: a backlog item between two due ones
    # holds a rank but no place here.
    for place, item in enumerate(shown, 1):
        target = item.target
        where = target.file_path + (f":{target.line_start}" if target.line_start else "")
        console.print(
            f" {place}. [bold]{escape(item.title)}[/bold] "
            f"[dim]{item.tier} · effort {item.effort.bucket} · {item.gain.text}[/dim]"
        )
        console.print(f"    [cyan]{escape(where)}[/cyan]")
        console.print(f"    {escape(item.why)}")
        if item.verify.command:
            note = _verify_count_note(item.verify)
            console.print(f"    [dim]verify:[/dim] {escape(item.verify.command)}{note}")
        for line in _measure_lines(item.verify.measure):
            console.print(line)
    _render_backlog_line(backlog)


def _render_backlog_line(backlog: int) -> None:
    """The backlog's count on a line of its own, never among the queue's items."""
    if backlog:
        console.print(
            f"[dim]Backlog: {backlog:,} lower-priority item{'s' if backlog != 1 else ''}, "
            'kept apart from the queue (Code Health page; MCP get_health include=["backlog"]).'
            "[/dim]"
        )


def _pytest_targets(command: str) -> list[str] | None:
    """Non-flag targets of a ``pytest ...`` command, else ``None``."""
    if not command.startswith("pytest "):
        return None
    try:
        tokens = shlex.split(command)[1:]
    except ValueError:
        return None
    return [tok for tok in tokens if not tok.startswith("-")]


def _legacy_verify_count(verify: Any, total: int) -> tuple[int, bool]:
    """Infer ``(ran, widened)`` for pre-``command_tests`` snapshots."""
    listed_tests = getattr(verify, "tests", ()) or ()
    listed = len(listed_tests)
    if not listed or listed >= total:
        return 0, False
    targets = _pytest_targets(verify.command)
    file_only_targets = bool(targets and all("::" not in tok for tok in targets))
    if any("::" in getattr(t, "path", "") for t in listed_tests):
        return listed, file_only_targets
    if targets is not None and file_only_targets:
        return min(len(targets), total), False
    return listed, False


def _verify_count_note(verify: Any) -> str:
    """Disclosure appended to ``verify:`` when the command runs a capped slice."""
    total = int(getattr(verify, "tests_total", 0) or 0)
    if not verify.command or total <= 0:
        return ""
    ran = getattr(verify, "command_tests", None)
    widened = bool(getattr(verify, "command_widened", False))
    if ran is None:
        ran, widened = _legacy_verify_count(verify, total)
    if ran <= 0 or ran >= total:
        return ""
    if widened:
        return f" [dim](runs containing files; {ran}+ of {total:,} tests that reach it)[/dim]"
    return f" [dim](runs {ran} of {total:,} tests that reach it)[/dim]"


def _render_agent_hidden_line(hidden: int) -> None:
    """Name the measured hotspots this report counts and ``get_health`` does
    not (``crud.agent_hidden``), so the two surfaces' totals read as different
    things rather than a disagreement."""
    if hidden:
        console.print(
            f"[dim]Fix first and the causes above count {hidden} measured hotspot"
            f"{'s' if hidden != 1 else ''} with no next step yet (investigate: profile first); "
            "get_health leaves those out.[/dim]"
        )


def _measure_lines(measure: dict[str, Any] | None) -> list[str]:
    """How a performance item is re-measured (``verify.measure``): the baseline
    before the edit, the comparison after it, from the directory it runs in."""
    from rich.markup import escape

    if not measure:
        return []
    where = f" [dim](from {escape(measure.get('cwd') or 'the repository root')})[/dim]"
    return [
        f"    [dim]measure before:[/dim] {escape(measure['before'])}{where}",
        f"    [dim]measure after:[/dim] {escape(measure['after'])}{where}",
    ]


def _render_performance_section(report: Any, coverage: Any, causes: Any | None) -> None:
    """Honest performance headline: the open causes + coverage + scope.

    Leads with the causes worth fixing now (``crud.performance_headline``, as
    every surface counts them) and how much of the analyzed code a perf
    detector actually ran on, so a mostly-unsupported-language repo reads a low
    coverage % rather than a meaningless bounded 10/10. Silent when no code file
    carries a supported language (nothing to say).
    """
    if not coverage.analyzed_files:
        return
    perf_avg = report.kpis.get("performance_average")

    parts = []
    if causes is not None:
        # Measured hotspots with no next step read as investigate, as Fix first labels them.
        investigate = f" · {causes.investigate:,} to investigate" if causes.investigate else ""
        parts.append(
            f"[bold]{causes.now:,}[/bold] cause{'s' if causes.now != 1 else ''} worth "
            f"fixing now{investigate} · {causes.production:,} open in production code · "
            f"{causes.all:,} overall"
        )
        if causes.per_10k_loc is not None:
            parts.append(f"{causes.per_10k_loc}/10K covered LOC")
    if isinstance(perf_avg, (int, float)):
        parts.append(f"avg score {perf_avg:.1f}/10")
    console.print(
        "\n[bold]Performance[/bold] "
        "[dim](static, high-precision/low-recall)[/dim]: " + " · ".join(parts)
    )

    cov_line = (
        f"[dim]Coverage:[/dim] perf ran on {coverage.pct_loc}% of analyzed code lines "
        f"({coverage.covered_files}/{coverage.analyzed_files} files)"
    )
    if coverage.skipped_files:
        langs = ", ".join(f"{lang} x{n}" for lang, n in coverage.unsupported_languages[:3])
        cov_line += f"; {coverage.skipped_files} skipped in unsupported languages ({langs})"
    console.print(cov_line)
    console.print(
        "[dim]Scope: I/O-in-loop (N+1 on database calls), resource/regex/defer-in-loop, "
        "blocking-in-async. "
        "Not covered: algorithmic blowups, GC pressure, ORM lazy-load N+1.[/dim]"
    )


_MEASURED_GROUPS = (
    ("measured", "Measured"),
    ("measured_in_tests", "Measured in tests"),
    ("statements", "Production statements"),
    ("routes", "Production routes"),
)


def _render_measured_costs(view: dict[str, Any] | None) -> None:
    """What each workload's newest run measured (``crud.measured_costs``), one
    block per run.

    Each block opens with its basis and where the run's time went, so a ranked
    function is never read without its workload. Each row is the compact text
    form of ``evidence.action_row``: the next step first, then what drove it,
    the measurement with owner and tests, and the one verify command. Stored
    evidence that ranks nothing prints why (:func:`_render_unranked`). Silent
    without runtime evidence.
    """
    from rich.markup import escape

    from repowise.core.evidence.action_row import row_text

    if not view:
        return
    if "status" in view:
        _render_unranked(view)
        return
    for key, title in _MEASURED_GROUPS:
        group = view.get(key)
        if not group:
            continue
        basis = _WINDOW_BASIS.get(key, _run_basis)
        for run in group["runs"]:
            console.print(f"\n[bold]{title}[/bold] [dim]({escape(basis(run))})[/dim]")
            for line in _run_notes(run):
                console.print(f"  [dim]{escape(line)}[/dim]")
            rows = [r for r in group["rows"] if r["run_id"] == run["run_id"]]
            for row in rows:
                # An import row reads "<file> import time", not "<file>::<module>";
                # a template line's "<file> template line 27".
                name = row["symbol_id"]
                if row.get("label"):
                    name = f"{row['file_path']} {row['label']}"
                console.print(f"  {row['rank']}. [cyan]{escape(name)}[/cyan]")
                for line in row_text(row):
                    console.print(f"     [dim]{escape(line)}[/dim]")
    _render_benchmarks(view.get("benchmarks"))


def _render_unranked(view: dict[str, Any]) -> None:
    """Why stored runtime evidence ranks no function: the ``status`` token, the
    newest run's ``note`` and the ``command`` that moves it on, as
    ``get_health`` gives them."""
    from rich.markup import escape

    status = escape(view["status"])
    console.print(f"\n[bold]Measured[/bold] [dim](ranks no function, status {status})[/dim]")
    if view.get("note"):
        console.print(f"  [dim]{escape(view['note'])}[/dim]")
    if view.get("command"):
        console.print(f"  [dim]next: {escape(view['command'])}[/dim]")


def _render_benchmarks(group: dict[str, Any] | None) -> None:
    """Each benchmark, the function it measures and its numbers per operation.
    A benchmark profile never ranks, so its results are what a benchmark says."""
    from rich.markup import escape

    if not group:
        return
    for run in group["runs"]:
        commit = f" at {run['commit'][:7]}" if run.get("commit") else ""
        basis = f'"{run["workload_name"]}"{commit}'
        console.print(f"\n[bold]Benchmarks[/bold] [dim]({escape(basis)})[/dim]")
        for row in (r for r in group["rows"] if r["run_id"] == run["run_id"]):
            measures = f" -> [cyan]{escape(row['measures'])}[/cyan]" if row.get("measures") else ""
            console.print(f"  {escape(row['benchmark'])}{measures}")
            console.print(f"     [dim]{escape(_benchmark_numbers(row))}[/dim]")


def _render_connect_line(freshness: dict[str, Any] | None) -> None:
    """One line pointing at ``evidence setup`` when no runtime evidence is
    stored, so the performance figures above read as code shape. Silent when
    the store cannot say."""
    from repowise.core.evidence.setup import EVIDENCE_SETUP

    if not freshness or freshness["runtime"]["present"]:
        return
    console.print(
        "\n[dim]No runtime evidence stored, so performance here is code shape only. "
        f"Connect a real run: [bold]{EVIDENCE_SETUP}[/bold] prints the profile and "
        "ingest commands.[/dim]"
    )


def _benchmark_numbers(row: dict[str, Any]) -> str:
    """``1,234 ns/op, 11 allocs/op, 2,048 B/op``: what the tool gave."""
    parts = []
    if row.get("time") is not None:
        time = row["time"]
        shown = f"{time:,.0f}" if time >= 100 else f"{time:.3g}"
        parts.append(f"{shown} {row.get('unit') or 'units'}/op")
    if row.get("allocs_per_op") is not None:
        parts.append(f"{row['allocs_per_op']:,.0f} allocs/op")
    if row.get("bytes_per_op") is not None:
        parts.append(f"{row['bytes_per_op']:,.0f} B/op")
    return ", ".join(parts) or "no numbers stored"


def _run_notes(run: dict[str, Any]) -> list[str]:
    """A run's ``note``, the functions that hold its time through one shared
    helper, and the functions it measured whose code changed since."""
    lines = [f"note: {run['note']}"] if run.get("note") else []
    lines += [f"start at {c['symbol_id']}: {c['reason']}" for c in run.get("covering") or ()]
    changed = run.get("changed_since")
    if changed:
        names = ", ".join(f"{c['symbol_id']} ({c['share']:.0%})" for c in changed)
        lines.append(
            f"changed since this run, so not ranked: {names}: run the workload again to measure them"
        )
    return lines


def _run_basis(run: dict[str, Any]) -> str:
    """``entry_point "api" at abc1234, 3 days old: repo code itself 47%, waits 30%,
    libraries 12% of 5,300 samples``. A production run names its window and
    deploy instead: ``"api" in production over 2026-10-30 to 2026-11-26,
    deployed commit unknown, 1 day old: ...``."""
    from repowise.core.evidence.status import split_words

    window = run.get("window")
    if window:
        parts = [f'"{run["workload_name"]}" {window["claim"]}']
    else:
        parts = [f'{run["workload_class"]} "{run["workload_name"]}"']
        if run.get("commit"):
            parts.append(f"at {run['commit'][:7]}")
    if run.get("age_days") is not None:
        parts.append(f"{run['age_days']} day{'s' if run['age_days'] != 1 else ''} old")
    basis = ", ".join(parts)
    samples = run.get("samples")
    split = split_words(run)
    if split is None:
        where = "time split unknown (stored before it was recorded; add the profile again)"
    else:
        where = split + (f" of {samples:,} samples" if samples else " of the run")
    if run.get("ordering_only"):
        where += "; traced, so the order counts and no share is given"
    return f"{basis}: {where}"


def _statement_basis(run: dict[str, Any]) -> str:
    """``production "orders-db" at abc1234 over 2026-11-01 to 2026-11-26: 1,234 ms
    in 50 statements, 20% on no single function``."""
    return _window_basis(run, f"{run['statements']:,} statements")


def _route_basis(run: dict[str, Any]) -> str:
    """``production "api" over 2026-11-01 to 2026-11-26: 9,876 ms in 1,200
    requests to 12 routes, 5% on no single function``."""
    return _window_basis(run, f"{run['requests']:,} requests to {run['routes']:,} routes")


def _window_basis(run: dict[str, Any], what: str) -> str:
    parts = [f'{run["workload_class"]} "{run["workload_name"]}"']
    if run.get("commit"):
        parts.append(f"at {run['commit'][:7]}")
    if run.get("window_start") and run.get("window_end"):
        parts.append(f"over {run['window_start'][:10]} to {run['window_end'][:10]}")
    where = f"{run['total_ms']:,.0f} ms in {what}"
    off = sum(v["share"] or 0.0 for v in run["unattributed"].values())
    if off:
        where += f", {off * 100:.0f}% on no single function"
    return f"{' '.join(parts)}: {where}"


_WINDOW_BASIS = {"statements": _statement_basis, "routes": _route_basis}


def _render_split_line(kpis: dict) -> None:
    """The headline's two halves, so a reader can see which one holds it down."""
    structure = kpis.get("structure_average")
    history = kpis.get("history_average")
    if structure is None or history is None:
        return
    structure_shown = max(0.0, round(float(structure), 2))
    history_shown = max(0.0, round(float(history), 2))
    if structure_shown <= 0 and history_shown <= 0:
        return
    total = structure_shown + history_shown
    note = " History answers to time, not to editing." if history_shown > 0 else ""
    console.print(
        f"{total:.2f}[dim] points off: [/dim]{structure_shown:.2f}[dim] from code shape, [/dim]"
        f"{history_shown:.2f}[dim] from history.{note}[/dim]"
    )


def _render_distribution_line(dist: dict) -> None:
    """One compact line: the NLOC-weighted file split across the bands."""
    from repowise.core.analysis.health.grading import (
        BAND_LABEL,
        BAND_ORDER,
        BAND_TERMINAL_COLOR,
    )

    bands = dist.get("bands") or {}
    if not dist.get("total_files"):
        return
    parts = []
    for band in BAND_ORDER:
        color = BAND_TERMINAL_COLOR[band]
        share = bands.get(band) or {}
        parts.append(
            f"[{color}]{share.get('pct', 0)}%[/{color}] {BAND_LABEL[band].lower()} "
            f"([dim]{share.get('files', 0)} files[/dim])"
        )
    console.print("[dim]Distribution (by code volume):[/dim] " + " · ".join(parts) + "\n")


def _render_badge(
    average_health: object, share: float | None = None, fmt: str = "table"
) -> None:
    """Print ready-to-paste health-badge Markdown for a README.

    Emits a static shields badge for the current score (immediately usable) and
    documents the live endpoint form for a running Repowise server / hosted repo.
    """
    import json

    import click

    from repowise.core.analysis.health.grading import (
        BADGE_UNKNOWN_COLOR,
        BAND_BADGE_COLOR,
        format_score,
        headline_band,
    )

    if not isinstance(average_health, (int, float)):
        if fmt == "json":
            click.echo(
                json.dumps(
                    {
                        "score": None,
                        "static_badge": None,
                        "live_badge": None,
                        "error": "No health score yet. Run `repowise init` first.",
                    },
                    indent=2,
                )
            )
            return
        console.print("[yellow]No health score yet. Run `repowise init` first.[/yellow]")
        return
    score = float(average_health)
    band = headline_band(score, share)
    # Neutral, not green, when too little of the repo was analysed for a band.
    color = BAND_BADGE_COLOR[band] if band is not None else BADGE_UNKNOWN_COLOR
    msg = f"{format_score(score)}/10"
    static = f"https://img.shields.io/badge/health-{msg.replace('/', '%2F')}-{color}"
    static_md = f"![code health]({static})"
    live_md = (
        "![code health](https://img.shields.io/endpoint?url="
        "<SERVER>/api/repos/<REPO_ID>/health/badge.json)"
    )
    if fmt == "json":
        click.echo(
            json.dumps(
                {
                    "score": round(score, 2),
                    "static_badge": static_md,
                    "live_badge": live_md,
                },
                indent=2,
            )
        )
        return
    console.print("[bold]Static badge (current score):[/bold]")
    console.print(f"  {static_md}")
    console.print("\n[bold]Live badge[/bold] [dim](running Repowise server or hosted repo):[/dim]")
    console.print(f"  {live_md}")


def _render_defect_accuracy_line(report: Any) -> None:
    """One-line "does the score find the bugs?" validation, or nothing.

    Silent when there isn't enough history for an honest number (the core
    compute returns ``None``).
    """
    try:
        from repowise.core.analysis.health.defect_accuracy import compute_defect_accuracy
        from repowise.core.analysis.health.ranking import deduction_by_path

        stat = compute_defect_accuracy(
            report.metrics,
            report.findings,
            deductions=deduction_by_path(report.findings),
        )
    except Exception:
        return
    if not stat:
        return

    months = max(1, round(stat["window_days"] / 30))
    window = "month" if months == 1 else f"{months} months"
    line = (
        f"[dim]Does the score find the bugs? [/dim]"
        f"[bold]{stat['hits']}/{stat['k']}[/bold]"
        f"[dim] lowest-health files had a bug fix in the last {window}[/dim]"
    )
    if stat.get("lift") is not None:
        base_pct = round(stat["base_rate"] * 100)
        prec_pct = round(stat["precision"] * 100)
        line += (
            f"[dim], [/dim][bold]{stat['lift']}x[/bold]"
            f"[dim] the {base_pct}% baseline ({prec_pct}% vs {base_pct}%).[/dim]"
        )
    else:
        line += "[dim].[/dim]"
    console.print(line + "\n")
