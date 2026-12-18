"""What the analysis could not see in one repository: the index's own blind spots.

:func:`coverage_for` reads what the index already stores (file nodes with their
language, parse-error flag and symbol count, the stored index scope, coverage
ingests, the imported advisory document and the edges of mainframe files) and
says what was not parsed, not scored or not imported. A blind spot the index
does not record is reported as ``unresolved``, never computed here and never
read as "nothing missing". Without this a reader takes silence for health.

The ``index-coverage`` report sections and the remediation document's
``coverage`` block are both built from it.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from repowise.core.report.model import ReportContext

#: Paths named per blind spot; the count stays exact.
SAMPLE = 10

#: Languages whose call links come from mainframe link rules (COPY, CALL, JCL
#: EXEC, CICS), so the coverage page says how far those links resolved.
MAINFRAME_LANGUAGES = frozenset({"cobol", "jcl"})

#: Not stored by the index: types excluded at init are not counted per type.
EXCLUDED_BY_TYPE_UNRESOLVED = "the index does not record which file types init excluded"
#: Not stored by the index: which mainframe link kinds resolved.
LINK_KINDS_UNRESOLVED = "the index does not record which mainframe link kinds resolved"


async def _file_nodes(ctx: ReportContext) -> list[tuple[str, str, bool, int]]:
    from sqlalchemy import select

    from repowise.core.persistence.crud import indexed_file
    from repowise.core.persistence.models import GraphNode

    rows = await ctx.session.execute(
        select(GraphNode.node_id, GraphNode.language, GraphNode.has_error, GraphNode.symbol_count)
        .where(GraphNode.repository_id == ctx.repository_id, indexed_file())
        .order_by(GraphNode.node_id)
    )
    return [(path, lang or "unknown", bool(err), int(n or 0)) for path, lang, err, n in rows]


def _language_claims(languages: list[str]) -> dict[str, list[str]]:
    """Which indexed languages get no parser, no health score or no dead-code claim."""
    from repowise.core.analysis.finding_registry import previews_on
    from repowise.core.analysis.health.complexity.languages import has_health_dialect
    from repowise.core.ingestion.languages.registry import REGISTRY

    no_dead = REGISTRY.dead_code_exempt_languages()
    preview = {g.language for g in previews_on("dead_code")}
    code = [lang for lang in languages if (s := REGISTRY.get(lang)) is not None and s.is_code]
    # Code with no symbol queries (the "lightweight" and "structural" rungs);
    # infrastructure files have handlers of their own, so they are not counted.
    return {
        "not_parsed": sorted(
            lang
            for lang in code
            if (s := REGISTRY.get(lang)) is not None and s.scm_file is None and not s.is_infra
        ),
        "without_health": sorted(lang for lang in code if not has_health_dialect(lang)),
        "without_dead_code": sorted(lang for lang in code if lang in no_dead),
        "dead_code_preview": sorted(lang for lang in code if lang in preview),
    }


def _files_block(nodes: list[tuple[str, str, bool, int]], parseable: set[str]) -> dict[str, Any]:
    errors = [p for p, _lang, err, _n in nodes if err]
    # A file of a parsed language that yielded no symbol: unread code, or a file of data.
    empty = [p for p, lang, err, n in nodes if lang in parseable and not err and n == 0]
    return {
        "parse_errors": len(errors),
        "parse_error_files": errors[:SAMPLE],
        "zero_symbol_files": len(empty),
        "zero_symbol_sample": empty[:SAMPLE],
    }


async def _coverage_report(ctx: ReportContext) -> dict[str, Any]:
    from sqlalchemy import func, select

    from repowise.core.persistence.models import CoverageFile, CoverageIngest

    files = await ctx.session.scalar(
        select(func.count())
        .select_from(CoverageFile)
        .where(CoverageFile.repository_id == ctx.repository_id)
    )
    latest = await ctx.session.scalar(
        select(func.max(CoverageIngest.ingested_at)).where(
            CoverageIngest.repository_id == ctx.repository_id
        )
    )
    return {
        "ingested": bool(files) or latest is not None,
        "files": int(files or 0),
        "ingested_at": latest.date().isoformat() if latest else None,
    }


async def _advisories(ctx: ReportContext) -> dict[str, Any]:
    from sqlalchemy import func, select

    from repowise.core.persistence.models import PackageAdvisory

    count, imported = (
        await ctx.session.execute(
            select(func.count(), func.max(PackageAdvisory.imported_at)).where(
                PackageAdvisory.repository_id == ctx.repository_id
            )
        )
    ).one()
    return {
        "imported": bool(count),
        "imported_at": imported.date().isoformat() if imported else None,
    }


def _own(src: str, dst: str) -> bool:
    """Whether the edge stays inside one file (the file and its symbols)."""
    return src.split("::", 1)[0] == dst.split("::", 1)[0]


async def _mainframe_links(
    ctx: ReportContext, nodes: list[tuple[str, str, bool, int]]
) -> dict[str, Any] | None:
    """Stored edges touching COBOL and JCL files, by edge type; ``None`` without any."""
    from sqlalchemy import select

    from repowise.core.components.store import _rows_for
    from repowise.core.persistence.models import GraphEdge

    paths = {p for p, lang, _e, _n in nodes if lang in MAINFRAME_LANGUAGES}
    if not paths:
        return None
    query = select(
        GraphEdge.id, GraphEdge.source_node_id, GraphEdge.target_node_id, GraphEdge.edge_type
    ).where(GraphEdge.repository_id == ctx.repository_id)
    found = {}
    for column in (GraphEdge.source_node_id, GraphEdge.target_node_id):
        for row in await _rows_for(ctx.session, query, column, sorted(paths)):
            found[row[0]] = row[1:]  # an edge between two of them is read twice, kept once
    linked: set[str] = set()
    kinds: Counter[str] = Counter()
    for src, dst, kind in found.values():
        if _own(src, dst):
            continue  # a file defining its own symbols links it to nothing
        linked.update(p for p in (src, dst) if p in paths)
        kinds[kind] += 1
    return {
        "files": len(paths),
        "linked_files": len(linked),
        "edge_types": dict(sorted(kinds.items())),
        "link_kinds": {"basis": "unresolved", "reason": LINK_KINDS_UNRESOLVED},
    }


def _scope(ctx: ReportContext) -> dict[str, Any]:
    from repowise.core.index_scope import load_index_scope

    scope = load_index_scope(ctx.repo_root) or {}
    generated = ((scope.get("dropped_files") or {}).get("generated") or {}).get("count")
    analysis = scope.get("analysis") or {}
    return {
        "excluded": {
            "generated": generated,
            "by_type": {"basis": "unresolved", "reason": EXCLUDED_BY_TYPE_UNRESOLVED},
        },
        "analyses_unavailable": list(analysis.get("unavailable") or []),
    }


async def coverage_for(ctx: ReportContext) -> dict[str, Any]:
    """The blind spots of one repository's index (cached on *ctx*).

    Keys: ``files`` and ``languages`` (file count per language), ``not_parsed``
    (languages with no parser, and their files), ``parse_errors`` with a
    ``parse_error_files`` sample, ``zero_symbol_files`` with a sample,
    ``excluded`` (``generated``: files init dropped as generated, ``None`` when
    not recorded; ``by_type``: unresolved), ``languages_without_health``,
    ``languages_without_dead_code``, ``dead_code_preview``, ``coverage_report``
    (``ingested``, ``files``, ``ingested_at``), ``advisories`` (``imported``,
    ``imported_at``), ``analyses_unavailable`` and ``mainframe_links`` (``None``
    without COBOL or JCL files).
    """
    if "index_coverage" in ctx._cache:
        return ctx._cache["index_coverage"]
    nodes = await _file_nodes(ctx)
    languages = Counter(lang for _p, lang, _e, _n in nodes)
    claims = _language_claims(sorted(languages))
    parseable = set(languages) - set(claims["not_parsed"])
    out: dict[str, Any] = {
        "files": len(nodes),
        "languages": dict(languages.most_common()),
        "not_parsed": {
            "languages": claims["not_parsed"],
            "files": sum(languages[lang] for lang in claims["not_parsed"]),
        },
        **_files_block(nodes, parseable),
        **_scope(ctx),
        "languages_without_health": claims["without_health"],
        "languages_without_dead_code": claims["without_dead_code"],
        "dead_code_preview": claims["dead_code_preview"],
        "coverage_report": await _coverage_report(ctx),
        "advisories": await _advisories(ctx),
        "mainframe_links": await _mainframe_links(ctx, nodes),
    }
    ctx._cache["index_coverage"] = out
    return out


def _evidence_caveat(coverage: dict[str, Any]) -> str | None:
    """A file or language the index read nothing from."""
    links = coverage.get("mainframe_links")
    if links and links["linked_files"] < links["files"]:
        return f"Mainframe: {links['linked_files']} of {links['files']} COBOL/JCL files linked"
    files = coverage.get("files") or 0
    errors = coverage.get("parse_errors") or 0
    if files and errors / files >= 0.05:
        return f"{errors} of {files} files did not parse cleanly"
    if coverage.get("languages_without_health"):
        return "No health score for " + ", ".join(coverage["languages_without_health"])
    return None


def coverage_caveat(coverage: dict[str, Any]) -> str | None:
    """The main gap in one line, for a portfolio row; ``None`` when nothing is missing."""
    if caveat := _evidence_caveat(coverage):
        return caveat
    if not (coverage.get("coverage_report") or {}).get("ingested"):
        return "No coverage report ingested"
    if not (coverage.get("advisories") or {}).get("imported"):
        return "No advisory file imported"
    return None


def _pairs_tests(language: str) -> bool:
    """Whether the language has a test naming or layout convention tests pair by."""
    from repowise.core.ingestion.languages.registry import REGISTRY

    spec = REGISTRY.get(language)
    if spec is None:
        return False
    return any(
        getattr(spec, name)
        for name in dir(spec)
        if name.startswith("test_") or name == "suite_anchor_stems"
    )


async def unanalysed_languages(ctx: ReportContext) -> dict[str, list[str]]:
    """The production code languages an analysis does not cover, by display name.

    ``code``: every production code language. ``dead_code``: those dead-code
    analysis leaves out (``dead_code_exempt``). ``test_reach``: those with no
    test convention of their own to pair tests by. Cached on *ctx*.
    """
    if "unanalysed_languages" in ctx._cache:
        return ctx._cache["unanalysed_languages"]
    from repowise.core.ingestion.languages.registry import REGISTRY
    from repowise.core.persistence.crud.analysis.dead_code import production_file_languages

    specs = [
        s
        for lang in await production_file_languages(ctx.session, ctx.repository_id)
        if (s := REGISTRY.get(lang)) is not None and s.is_code
    ]
    out = {
        "code": [s.display_name for s in specs],
        "dead_code": [s.display_name for s in specs if s.dead_code_exempt],
        "test_reach": [s.display_name for s in specs if not _pairs_tests(s.tag)],
    }
    ctx._cache["unanalysed_languages"] = out
    return out


async def not_analysed(ctx: ReportContext, analysis: str) -> str | None:
    """``"not analysed for COBOL"`` when *analysis* (``dead_code`` or
    ``test_reach``) covers none of the repository's production code languages,
    else ``None``. A figure for such a repository is never a zero."""
    langs = await unanalysed_languages(ctx)
    if langs["code"] and len(langs[analysis]) == len(langs["code"]):
        return "not analysed for " + ", ".join(langs[analysis])
    return None


async def reach_not_analysed(ctx: ReportContext, reach: dict[str, Any] | None) -> str | None:
    """Why an inferred test reach of 0 is not a measurement, or ``None``.

    No test reached any file, no coverage report measured one, and none of
    the production code languages has a test convention to pair by.
    """
    reach = reach or {}
    if reach.get("basis") != "inferred" or reach.get("reached_files") or "line_coverage" in reach:
        return None
    return await not_analysed(ctx, "test_reach")


__all__ = [
    "coverage_caveat",
    "coverage_for",
    "not_analysed",
    "reach_not_analysed",
    "unanalysed_languages",
]
