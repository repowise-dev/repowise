"""What the analysis could not see: files not parsed, parse errors, languages
without health or dead-code claims, and evidence never imported.

Registered for the ``assessment`` report (per repository) and for the
``estate`` report (once, one line per member repository). Every figure comes from
:func:`repowise.core.report.index_coverage.coverage_for`.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from repowise.core.report.model import (
    ReportContext,
    Section,
    WorkspaceReportContext,
    capped,
    capped_names,
    check,
    report_sections,
)

_METHOD = "read from the index: file nodes, the stored index scope, coverage ingests and the advisory import"
_SUMMARY = "What the index could not see: unparsed files, parse errors, languages without claims, missing imports."


def _files(cov: dict[str, Any]) -> dict[str, Any]:
    not_parsed = cov["not_parsed"]
    langs = ", ".join(f"{lang} {n}" for lang, n in cov["languages"].items())
    return check(
        "index-coverage",
        reason=(
            f"{cov['files']} file(s) indexed; {not_parsed['files']} in languages with no symbol "
            f"parser, {cov['parse_errors']} with parse errors, "
            f"{cov['zero_symbol_files']} parsed with no symbol"
        ),
        details=[
            *([f"languages: {langs}"] if langs else []),
            *(
                [f"no symbol parser: {', '.join(not_parsed['languages'])}"]
                if not_parsed["languages"]
                else []
            ),
            *(f"parse error: {p}" for p in cov["parse_error_files"]),
        ],
        method=_METHOD,
        basis="measured",
        data=cov,
    )


def _claims(cov: dict[str, Any]) -> dict[str, Any]:
    health = cov["languages_without_health"]
    dead = cov["languages_without_dead_code"]
    preview = cov["dead_code_preview"]
    return check(
        "index-coverage:claims",
        reason=(
            f"{len(health)} indexed language(s) without health scores, {len(dead)} without "
            f"dead-code claims, {len(preview)} with dead code in preview"
        ),
        details=[
            *([f"no health score: {', '.join(health)}"] if health else []),
            *([f"no dead-code claims: {', '.join(dead)}"] if dead else []),
            *([f"dead code in preview: {', '.join(preview)}"] if preview else []),
        ],
        method="the language registry and the language gates, over the indexed languages",
        basis="measured",
    )


def _imports(cov: dict[str, Any]) -> list[dict[str, Any]]:
    report, advisories = cov["coverage_report"], cov["advisories"]
    return [
        check(
            "index-coverage:coverage-report",
            reason=(
                f"coverage report ingested ({report['files']} file(s), {report['ingested_at']})"
                if report["ingested"]
                else "no coverage report ingested, so test gaps are inferred from the graph; "
                "`repowise coverage add` ingests one"
            ),
            method="coverage ingest records",
            basis="measured" if report["ingested"] else "unresolved",
        ),
        check(
            "index-coverage:advisories",
            reason=(
                f"advisory file imported ({advisories['imported_at']})"
                if advisories["imported"]
                else "no advisory file imported, so vulnerable packages are not assessed"
            ),
            method="the stored advisory document",
            basis="measured" if advisories["imported"] else "unresolved",
        ),
    ]


def _unrecorded(cov: dict[str, Any]) -> list[dict[str, Any]]:
    excluded = cov["excluded"]
    out = [
        check(
            "index-coverage:excluded",
            reason=(
                f"{excluded['generated']} generated file(s) dropped; "
                if excluded["generated"] is not None
                else ""
            )
            + excluded["by_type"]["reason"],
            details=[f"analysis unavailable: {a}" for a in cov["analyses_unavailable"]],
            method="the stored index scope",
            basis="unresolved",
        )
    ]
    links = cov["mainframe_links"]
    if links:
        kinds = ", ".join(f"{k} {n}" for k, n in links["edge_types"].items())
        out.append(
            check(
                "index-coverage:mainframe-links",
                reason=(
                    f"{links['linked_files']} of {links['files']} COBOL/JCL file(s) have a "
                    f"resolved link; {links['link_kinds']['reason']}"
                ),
                details=[f"edges: {kinds}"] if kinds else [],
                method="stored graph edges touching COBOL and JCL files",
                basis="measured",
                data=links,
            )
        )
    return out


async def collect(ctx: ReportContext) -> list[dict[str, Any]]:
    from repowise.core.report.index_coverage import coverage_for

    cov = await coverage_for(ctx)
    return [_files(cov), _claims(cov), *_imports(cov), *_unrecorded(cov)]


def _gaps(cov: dict[str, Any]) -> list[str]:
    """One member's blind spots, as short phrases."""
    return [
        *([f"{cov['parse_errors']} file(s) with parse errors"] if cov["parse_errors"] else []),
        *(
            [f"no symbol parser: {', '.join(cov['not_parsed']['languages'])}"]
            if cov["not_parsed"]["languages"]
            else []
        ),
        *(
            [f"no health score: {', '.join(cov['languages_without_health'])}"]
            if cov["languages_without_health"]
            else []
        ),
        *([] if cov["coverage_report"]["ingested"] else ["no coverage report ingested"]),
        *([] if cov["advisories"]["imported"] else ["no advisory file imported"]),
        *(
            [f"{links['files'] - links['linked_files']} COBOL/JCL file(s) with no resolved link"]
            if (links := cov["mainframe_links"]) and links["linked_files"] < links["files"]
            else []
        ),
        *(f"analysis unavailable: {a}" for a in cov["analyses_unavailable"]),
    ]


async def collect_estate(ctx: WorkspaceReportContext) -> list[dict[str, Any]]:
    """The same blind spots, one line per member repository."""
    from repowise.core.persistence.models import Repository
    from repowise.core.report.index_coverage import coverage_for
    from repowise.core.report.sections._estate import unread

    async def read(session: Any, repository_id: str) -> dict[str, Any]:
        repo = await session.get(Repository, repository_id)
        # The stored checkout path only locates state.json (the excluded-file
        # counts); without it those read as not recorded and the rest stands.
        root = Path(repo.local_path) if repo is not None and repo.local_path else ctx.ws_root
        return await coverage_for(ReportContext(session, repository_id, root))

    found = await ctx.each_index("index_coverage", read)
    read_ok = {a: c for a, c in sorted(found.items()) if not isinstance(c, Exception)}
    lines = [f"{a}: {'; '.join(_gaps(c)) or 'nothing missing'}" for a, c in read_ok.items()]
    not_indexed = [e.get("alias") or e.get("name") for e in ctx.repos if not e.get("indexed", True)]
    notes = [
        *([f"not indexed: {capped_names(not_indexed)}"] if not_indexed else []),
        *(
            [f"index could not be read: {capped_names(failed)}"]
            if (failed := unread(found))
            else []
        ),
    ]
    with_gaps = sum(1 for c in read_ok.values() if _gaps(c))
    return [
        check(
            "index-coverage",
            reason=f"{with_gaps} of {len(read_ok)} repo(s) read have a blind spot",
            details=[*capped(lines), *notes],
            method=_METHOD + ", per member repository",
            basis="measured" if read_ok else "unresolved",
            data={"repositories": read_ok},
        )
    ]


for _name, _report, _scope, _collect in (
    ("index-coverage", "assessment", "repo", collect),
    ("estate-index-coverage", "estate", "workspace", collect_estate),
):
    report_sections.register(
        _name,
        Section(
            title="What the analysis could not see",
            summary=_SUMMARY,
            collect=_collect,
            order=95,
            report=_report,
            scope=_scope,
        ),
    )
