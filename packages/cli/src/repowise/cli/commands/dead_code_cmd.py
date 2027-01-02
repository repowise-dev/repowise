"""``repowise dead-code`` — detect dead and unused code."""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import replace
from pathlib import Path
from typing import Any

import click
from rich.table import Table

from repowise.cli.helpers import (
    console,
    cross_repo_cut_inputs,
    get_head_commit,
    load_config,
    load_state,
    repo_index_session,
    resolve_command_target,
    run_async,
    silence_logs_for_machine_output_until_close,
)
from repowise.cli.output import notice_console
from repowise.core.analysis.dead_code.models import DeadCodeFindingData, DeadCodeReport
from repowise.core.analysis.dead_code.risk_factors import LIST_FLOOR
from repowise.core.analysis.dead_code.serving import (
    EVERYTHING_STORED,
    NEED_A_LOOK_COMMAND,
    TIER_FLOORS,
    CrossRepoLookup,
    ServedFinding,
    coverage_line,
    finding_order,
    fold_dead_files,
    is_safe,
    judged_split,
    need_a_look_text,
    not_judged_line,
    passes_floor,
    safe_only_note,
    serve_findings,
    split_production,
    tier_of,
)
from repowise.core.analysis.finding_registry import preview_lines

#: The floor ``init`` and ``update`` store findings at: they run the analyzer
#: with its default config, which keeps nothing below this and runs every
#: detector. A request inside that config is answered from the store.
_STORED_FLOOR = EVERYTHING_STORED

#: Finding kind to the config switch that detects it.
_KIND_SWITCH = {
    "unreachable_file": "detect_unreachable_files",
    "unused_export": "detect_unused_exports",
    "unused_internal": "detect_unused_internals",
    "unused_method": "detect_unused_methods",
    "zombie_package": "detect_zombie_packages",
}


def _live_reason(min_confidence: float, java_methods: bool) -> str | None:
    """Why the stored findings cannot answer this request, or ``None`` if they can.

    An index behind HEAD still answers, with a note, as ``health`` and
    ``get_dead_code`` do: the live analysis re-parses the whole tree, minutes
    on a large repository, for a read command.
    """
    if java_methods:
        return "the index holds no unused Java methods"
    if min_confidence < _STORED_FLOOR:
        return (
            f"--min-confidence {min_confidence:g} is below the {_STORED_FLOOR:g} "
            "floor the index stored"
        )
    return None


async def _read_stored(repo_path: Path, config: dict, notices: Any) -> DeadCodeReport | None:
    """The findings the last ``init``/``update`` stored, or ``None`` when they cannot answer.

    They cannot with no readable index, or when the last index run did not
    finish the pass: its rows are missing or an earlier run's, not a clean result.
    """
    from sqlalchemy.exc import SQLAlchemyError

    from repowise.core.components.store import dead_code_failed
    from repowise.core.persistence.crud import finding_data_from_row, get_dead_code_findings

    async with repo_index_session(repo_path) as opened:
        if opened is None:
            return None
        session, repo_id = opened
        try:
            if await dead_code_failed(session, repo_id):
                notices.print(
                    "[yellow]Dead-code analysis did not finish on the last index run, so "
                    "the index holds no clean result; computing live. Run 'repowise init' "
                    "to rerun it.[/yellow]"
                )
                return None
            # Withheld kinds included: this command never applied the registry,
            # and ``--include-internals`` asks for the hidden kind by name.
            rows = await get_dead_code_findings(session, repo_id, include_withheld=True)
        except (SQLAlchemyError, OSError):
            return None
    wanted = {kind for kind, switch in _KIND_SWITCH.items() if config[switch]}
    return DeadCodeReport.from_findings(
        [finding_data_from_row(r) for r in rows if r.kind in wanted]
    )


async def _finding_origins(repo_path: Path, findings: list) -> dict[str, str]:
    """The stored origin of each finding's path; empty with no readable index,
    where :func:`split_production` reads each path's own."""
    from sqlalchemy.exc import SQLAlchemyError

    from repowise.core.persistence.crud.analysis.dead_code import finding_origins

    async with repo_index_session(repo_path) as opened:
        if opened is None:
            return {}
        session, repo_id = opened
        try:
            return await finding_origins(session, repo_id, findings)
        except (SQLAlchemyError, OSError):
            return {}


async def _production_languages(repo_path: Path) -> dict[str, int]:
    """The indexed languages of production files with their file counts, most
    files first; empty with no readable index.

    Deliberate shortcut: a live run reads the indexed languages, so it prints no
    coverage line over a repository never indexed, and names the indexed
    languages when the working tree has changed them. Reading the languages
    off the live graph is the upgrade path.
    """
    from sqlalchemy.exc import SQLAlchemyError

    from repowise.core.persistence.crud.analysis.dead_code import production_languages

    async with repo_index_session(repo_path) as opened:
        if opened is None:
            return {}
        session, repo_id = opened
        try:
            return await production_languages(session, repo_id)
        except (SQLAlchemyError, OSError):
            return {}


def _coverage(languages: dict[str, int], config: dict) -> str | None:
    """The coverage line for this run over the production *languages*. The CLI
    lists every finding, so its list always reads as exhaustive; the line names
    the default passes, so a run with one of them off names only the
    languages no pass judges."""
    switches = (
        "detect_unreachable_files",
        "detect_unused_exports",
        "detect_zombie_packages",
        "detect_unused_methods",
    )
    if not all(config[switch] for switch in switches):
        return not_judged_line(languages)
    return coverage_line(
        languages,
        private_listed=bool(config["detect_unused_internals"]),
        private_opt_in="--include-internals",
        java_methods=config["detect_java_methods"],
    )


def _production_only(repo_path: Path, findings: list, notices: Any) -> list:
    """The findings in production code, as ``get_dead_code`` and the reports count them."""
    kept, outside = split_production(findings, run_async(_finding_origins(repo_path, findings)))
    if outside:
        held = ", ".join(f"{origin} {n}" for origin, n in sorted(outside.items()))
        notices.print(
            f"[dim]{sum(outside.values())} finding(s) outside production code not shown "
            f"({held}).[/dim]"
        )
    return kept


def _notice_stored(repo_path: Path, notices: Any) -> None:
    from repowise.core.analysis.change_risk import working_tree_is_dirty

    notices.print(
        f"[dim]Read from the index. Findings below {_STORED_FLOOR:g} are not stored; "
        "--min-confidence 0.0 computes them live.[/dim]"
    )
    head = get_head_commit(repo_path)
    indexed = load_state(repo_path).get("last_sync_commit")
    if head and indexed and head != indexed:
        notices.print(
            f"[yellow]Index is behind HEAD: indexed {indexed[:7]}, now {head[:7]}. "
            "Run 'repowise update' to refresh these findings.[/yellow]"
        )
    elif working_tree_is_dirty(str(repo_path)):
        notices.print(
            "[yellow]The working tree has changes the index does not include; "
            "run 'repowise update' after committing to refresh these findings.[/yellow]"
        )


def _analyze_live(repo_path: Path, config: dict, notices: Any) -> DeadCodeReport:
    """Parse the working tree and run the analyzer over it.

    The graph is the one ``update`` builds (same file set, framework and
    dynamic-hint edges), so a live answer differs from the stored one only by
    the code that changed. ``read_only`` keeps this command from writing into
    the index.
    """
    from repowise.core.analysis.dead_code import DeadCodeAnalyzer
    from repowise.core.ingestion.git_indexer import GitIndexer
    from repowise.core.pipeline.incremental import build_repo_graph

    state = load_state(repo_path)
    _parsed, source_map, graph_builder, _structure, _count = build_repo_graph(
        repo_path,
        list(load_config(repo_path).get("exclude_patterns") or []),
        collect_sources=True,
        include_submodules=bool(state.get("include_submodules", False)),
        include_nested_repos=bool(state.get("include_nested_repos", False)),
        log=notices.print,
        read_only=True,
    )

    # Git metadata (best effort)
    git_meta_map: dict = {}
    try:
        _, metadata_list = run_async(GitIndexer(repo_path, read_only=True).index_repo(""))
        git_meta_map = {m["file_path"]: m for m in metadata_list}
    except Exception:
        pass

    # parsed_files powers the source-scan rescues (dynamic-import markers,
    # bundler resolve.alias targets, export-alias maps).
    analyzer = DeadCodeAnalyzer(
        graph_builder.graph(),
        git_meta_map,
        parsed_files=graph_builder._parsed_files,
        source_map=source_map,
        repo_root=repo_path,
        unindexed_source_files=graph_builder.traversal_stats.unindexed_source_files(),
        dotnet_index=getattr(graph_builder, "dotnet_index", None),
        build_units=getattr(graph_builder, "build_units", None),
    )
    return analyzer.analyze(config)


def _with_cut(served: ServedFinding) -> DeadCodeFindingData:
    if served.cross_repo_note is None:
        return served.row
    return replace(
        served.row,
        confidence=served.confidence,
        safe_to_delete=is_safe(served),
        evidence=[*served.row.evidence, served.cross_repo_note],
    )


def _cut_cross_repo(findings: list, lookup: CrossRepoLookup | None, alias: str | None) -> tuple:
    """The cross-repo cut every surface applies, and how many rows it touched."""
    served = serve_findings(findings, lookup, alias)
    touched = sum(1 for s in fold_dead_files(served) if s.cross_repo_note)
    return [_with_cut(s) for s in served], touched


def _verdict_word(finding: Any) -> str:
    return "safe to delete" if finding.safe_to_delete else "for review"


def _held_back_lines(below: int, min_confidence: float, kind: str | None, unseen: int) -> list[str]:
    """What the list leaves out and how to see it: *below* findings under
    *min_confidence*, and the *unseen* ones a live run found under the stored floor."""
    only = f" --kind {kind}" if kind else ""
    lines = []
    if min_confidence == LIST_FLOOR:
        if more := need_a_look_text(below, NEED_A_LOOK_COMMAND + only):
            lines.append(more)
    elif below:
        lines.append(
            f"{below} more below {min_confidence:g}: "
            f"repowise dead-code --min-confidence {_STORED_FLOOR:g}{only}"
        )
    if unseen:
        floor = min(min_confidence, _STORED_FLOOR)
        lines.append(
            f"{unseen} finding(s) hidden below threshold (confidence < {floor:.2g}); "
            "pass --min-confidence 0.0 to see them."
        )
    return lines


@click.command("dead-code")
@click.argument("path", required=False, type=click.Path(exists=True))
@click.option(
    "--min-confidence",
    default=LIST_FLOOR,
    show_default=True,
    type=float,
    help="Minimum confidence to list. 0.4 adds the less certain ones.",
)
@click.option(
    "--safe-only",
    is_flag=True,
    help="Only show what is safe to delete; everything else is for review.",
)
@click.option(
    "--kind",
    type=click.Choice(list(_KIND_SWITCH)),
    help="Filter by finding kind.",
)
@click.option(
    "--format",
    "fmt",
    default="table",
    type=click.Choice(["table", "json", "md"]),
    help="Output format.",
)
@click.option(
    "--include-internals/--no-include-internals",
    default=False,
    help="Detect unused private symbols (higher false-positive rate, off by default).",
)
@click.option(
    "--include-java-methods/--no-include-java-methods",
    default=False,
    help="Preview: detect unused Java methods, for review only. Runs the analysis live.",
)
@click.option(
    "--include-zombie-packages/--no-include-zombie-packages",
    default=True,
    help="Detect monorepo packages with no external importers (on by default).",
)
@click.option(
    "--no-unreachable",
    "no_unreachable",
    is_flag=True,
    default=False,
    help="Skip detection of unreachable files (files nothing imports).",
)
@click.option(
    "--no-unused-exports",
    "no_unused_exports",
    is_flag=True,
    default=False,
    help="Skip detection of unused public exports.",
)
@click.option(
    "--repo",
    "repo_alias",
    default=None,
    help="Workspace repo alias to analyze (implies workspace mode).",
)
@click.option(
    "--no-workspace",
    is_flag=True,
    default=False,
    help="Force single-repo mode even when invoked from a workspace.",
)
@click.option(
    "--verbose",
    "-v",
    is_flag=True,
    default=False,
    help="Show debug logs from the live analysis (table format only).",
)
def dead_code_command(
    path: str | None,
    min_confidence: float,
    safe_only: bool,
    kind: str | None,
    fmt: str,
    include_internals: bool,
    include_java_methods: bool,
    include_zombie_packages: bool,
    no_unreachable: bool,
    no_unused_exports: bool,
    repo_alias: str | None,
    no_workspace: bool,
    verbose: bool,
) -> None:
    """Detect dead and unused code.

    Lists findings from 0.5 confidence up and counts the rest, which need a
    look: --min-confidence 0.4 lists them too.

    Production code only: findings in docs examples, samples, tests and
    tooling are counted by origin, not listed.

    Reads the findings the last ``init``/``update`` stored when the request is
    inside what that run computed, saying so when the index is behind HEAD;
    otherwise, or with no index, it parses the working tree and analyzes it live.

    In workspace mode, analyzes the primary repo by default; pass
    --repo <alias> to target a different repo. A finding whose file another
    workspace repo may use is never safe to delete, with the same confidence as
    on every other surface. Run once per repo.
    """
    # The live path parses the whole tree, and its structlog lines go to
    # stdout: they would corrupt JSON/Markdown and bury the table.
    if fmt != "table" or not verbose:
        silence_logs_for_machine_output_until_close()

    target = resolve_command_target(
        path=path,
        no_workspace_flag=no_workspace,
        repo_alias=repo_alias,
    )
    notices = notice_console(fmt)
    repo_path = target.narrow(notices, command="dead-code")
    notices.print(f"[bold]repowise dead-code[/bold]: {repo_path}")

    config: dict = {
        # The list counts what it leaves out down to the stored floor.
        "min_confidence": min(min_confidence, _STORED_FLOOR),
        "detect_unused_internals": include_internals,
        "detect_zombie_packages": include_zombie_packages,
        "detect_unreachable_files": not no_unreachable,
        "detect_unused_exports": not no_unused_exports,
        "detect_unused_methods": True,
    }
    if kind:
        # --kind overrides the individual detection flags to focus on one type
        config.update({switch: kind == name for name, switch in _KIND_SWITCH.items()})
    config["detect_java_methods"] = include_java_methods and config["detect_unused_methods"]

    reason = _live_reason(min_confidence, config["detect_java_methods"])
    report = None if reason else run_async(_read_stored(repo_path, config, notices))
    if report is None:
        if reason:
            notices.print(f"[dim]Computing live: {reason}.[/dim]")
        report = _analyze_live(repo_path, config, notices)
    else:
        _notice_stored(repo_path, notices)
    cut = cross_repo_cut_inputs(repo_path, None if no_workspace else target.ws_root)
    production = _production_only(repo_path, report.findings, notices)
    served, touched = _cut_cross_repo(production, cut["lookup"], cut["alias"])
    if touched:
        notices.print(
            f"[dim]{touched} finding(s) for review: another workspace repo may use "
            "their file.[/dim]"
        )
    # After the kind, cross-repo cut and confidence filters, for both paths: a symbol
    # whose file a filter left out is still listed.
    shown = fold_dead_files(f for f in served if passes_floor(f, min_confidence))
    below = sum(1 for f in fold_dead_files(served) if not passes_floor(f, min_confidence))
    held_back = _held_back_lines(below, min_confidence, kind, report.hidden_below_threshold)
    findings = sorted(shown, key=finding_order)
    lines_ready = sum(f.lines or 0 for f in findings if f.safe_to_delete)
    tier_counts = Counter(tier_of(f.confidence) for f in findings)

    if safe_only:
        safe = [f for f in findings if f.safe_to_delete]
        if note := safe_only_note(len(findings), len(safe)):
            notices.print(f"[dim]{note}[/dim]")
        findings = safe

    languages = run_async(_production_languages(repo_path))
    coverage = _coverage(languages, config)
    # Production code in no judged language: an empty list is no clean bill.
    judged, not_judged = judged_split(languages)
    unjudged = not findings and not judged and bool(not_judged)
    previews = preview_lines(
        "dead_code",
        findings,
        kind="kind",
        get=lambda f, k: f.kind.value if k == "kind" else getattr(f, k),
    )
    # The other formats name the preview only to a reader who asked for one.
    asked = previews if config["detect_java_methods"] else []
    if fmt == "json":
        # The output is a bare list, so what it leaves out goes to stderr.
        for line in [*asked, *held_back, *([coverage] if coverage else [])]:
            notices.print(f"[dim]{line}[/dim]")

    if fmt == "json":
        output = []
        for f in findings:
            output.append(
                {
                    "kind": f.kind.value,
                    "file_path": f.file_path,
                    "symbol_name": f.symbol_name,
                    "confidence": f.confidence,
                    "reason": f.reason,
                    "safe_to_delete": f.safe_to_delete,
                    "risk_factors": f.risk_factors,
                    "lines": f.lines,
                    "primary_owner": f.primary_owner,
                    "export_only": f.export_only,
                }
            )
        click.echo(json.dumps(output, indent=2))
        return

    if fmt == "md":
        click.echo("# Dead Code Report\n")
        click.echo(f"**Total findings:** {'not judged' if unjudged else len(findings)}")
        if not unjudged:
            click.echo(f"**Lines safe to delete:** {lines_ready}")
        click.echo()
        for f in findings:
            safe = f", {_verdict_word(f)}"
            name = f"`{f.symbol_name}`" if f.symbol_name else f"`{f.file_path}`"
            click.echo(f"- [{f.kind.value}] {name}: {f.reason} ({f.confidence:.0%}){safe}")
        for line in [*asked, *held_back]:
            click.echo(f"\n> {line}")
        if coverage:
            click.echo(f"\n> {coverage}")
        return

    # Table format (default)
    table = Table(title="Dead Code (not judged)" if unjudged else f"Dead Code ({len(findings)} findings)")
    table.add_column("Kind", style="cyan")
    table.add_column("File / Symbol")
    table.add_column("Confidence", justify="right")
    table.add_column("Verdict")
    table.add_column("Lines", justify="right")
    table.add_column("Reason")

    for f in findings:
        name = f.symbol_name or f.file_path
        safe = f"[green]{_verdict_word(f)}[/green]" if f.safe_to_delete else _verdict_word(f)
        table.add_row(
            f.kind.value,
            name,
            f"{f.confidence:.0%}",
            safe,
            "—" if f.lines is None else str(f.lines),
            f.reason[:60],
        )

    console.print(table)
    for line in previews:
        console.print(f"[dim]{line}[/dim]")
    tiers = ", ".join(
        f"{tier} {tier_counts[tier]}" for tier in TIER_FLOORS if tier_counts[tier]
    )
    if not unjudged:
        console.print(
            f"\nLines safe to delete: [bold]{lines_ready:,}[/bold]"
            + (f" · findings by confidence: {tiers}" if tiers else "")
        )
    for line in held_back:
        console.print(f"[dim]{line}[/dim]")
    if coverage:
        console.print(f"[dim]{coverage}[/dim]")
