"""CRUD operations for dead-code findings (repowise persistence layer)."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from sqlalchemy import delete, not_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from repowise.core.analysis.dead_code.models import DeadCodeFindingData, DeadCodeKind
from repowise.core.analysis.dead_code.risk_factors import path_risk_factors
from repowise.core.analysis.dead_code.serving import (
    PRODUCTION_ORIGIN,
    SYMBOL_KINDS,
    CrossRepoLookup,
    ServedFinding,
    coverage_line,
    finding_origins_from,
    is_safe,
    judged_split,
    production_language_counts,
    serve_findings,
    split_listed,
    split_production,
    tier_of,
    top_files,
)
from repowise.core.analysis.finding_registry import excluded_types
from repowise.core.analysis.health.rows import field

from ...batches import scalars_in
from ...models import DeadCodeFinding, GraphNode, HealthFileMetric, _new_uuid
from .._shared import _BATCH_SIZE, _batch_delete_in, _finding_file_path
from ..repository import stamp_analysis_ran
from .index_presence import finding_in_index, untriaged
from .shown import gated_counts, shown, ungated


def _dead_code_row_kwargs(finding: Any, repository_id: str) -> dict:
    """Normalize a DeadCodeFindingData-like object or plain dict into kwargs
    for the ``DeadCodeFinding`` ORM row."""
    if hasattr(finding, "kind"):
        data = {
            "kind": str(finding.kind.value)
            if hasattr(finding.kind, "value")
            else str(finding.kind),
            "file_path": finding.file_path,
            "symbol_name": finding.symbol_name,
            "symbol_kind": finding.symbol_kind,
            "confidence": finding.confidence,
            "reason": finding.reason,
            "last_commit_at": finding.last_commit_at,
            "commit_count_90d": finding.commit_count_90d,
            "lines": finding.lines,
            "start_line": finding.start_line,
            "end_line": finding.end_line,
            "evidence_json": json.dumps(finding.evidence if hasattr(finding, "evidence") else []),
            "safe_to_delete": finding.safe_to_delete,
            "primary_owner": finding.primary_owner,
            "age_days": finding.age_days,
        }
    else:
        data = dict(finding)
        if "evidence" in data:
            data["evidence_json"] = json.dumps(data.pop("evidence"))

    return {
        "id": _new_uuid(),
        "repository_id": repository_id,
        **{
            k: v
            for k, v in data.items()
            if k not in ("id", "repository_id") and hasattr(DeadCodeFinding, k)
        },
    }


def finding_data_from_row(row: DeadCodeFinding) -> DeadCodeFindingData:
    """The analyzer's finding for a stored row: the inverse of ``_dead_code_row_kwargs``.

    Risk factors are not stored, so they are re-derived from the path, and
    deletion-readiness is re-derived the way every read surface does it.
    """
    return DeadCodeFindingData(
        kind=DeadCodeKind(row.kind),
        file_path=row.file_path,
        symbol_name=row.symbol_name,
        symbol_kind=row.symbol_kind,
        confidence=row.confidence,
        reason=row.reason,
        last_commit_at=row.last_commit_at,
        commit_count_90d=row.commit_count_90d,
        lines=row.lines,
        evidence=json.loads(row.evidence_json or "[]"),
        safe_to_delete=is_safe(row),
        primary_owner=row.primary_owner,
        age_days=row.age_days,
        risk_factors=list(path_risk_factors(row.file_path)),
        start_line=row.start_line,
        end_line=row.end_line,
    )


async def _lines_column_rejects_null(session: AsyncSession) -> bool:
    """True for a SQLite store created before ``lines`` became nullable.

    Local SQLite stores never run Alembic and the schema reconciler is
    additive-only, so such a store keeps ``lines NOT NULL``. Inserting an
    unknown (NULL) count there would fail the whole findings write.
    """
    bind = session.get_bind()
    if bind.dialect.name != "sqlite":
        return False
    rows = await session.execute(text("PRAGMA table_info(dead_code_findings)"))
    return any(row[1] == "lines" and row[3] for row in rows)


def _new_rows(findings: list[Any], repository_id: str, *, null_lines_as_zero: bool) -> list:
    rows = []
    for finding in findings:
        kwargs = _dead_code_row_kwargs(finding, repository_id)
        # Deliberate shortcut: a legacy NOT NULL store can't hold "unknown",
        # so an unreadable file's count is stored as 0 there rather than the
        # write failing. Ceiling: that store shows 0 lines for such files
        # until its table is rebuilt (a fresh store gets the nullable column).
        if null_lines_as_zero and kwargs.get("lines") is None:
            kwargs["lines"] = 0
        rows.append(DeadCodeFinding(**kwargs))
    return rows


def _finding_identity(finding: Any) -> tuple:
    """The (file, kind, symbol) triple that makes two findings the same finding.

    Compared against ``DeadCodeFinding`` rows, whose ``kind`` column holds the
    enum's *value*. Both shapes reach here: the dataclass (workspace path) and
    ``dataclasses.asdict`` output (CLI path), and ``asdict`` leaves the
    ``DeadCodeKind`` member intact rather than converting it. ``DeadCodeKind``
    is a ``StrEnum``, so ``str()`` happens to give the value today; unwrapping
    ``.value`` states the requirement instead of inheriting it from the mixin.
    """
    kind = finding.kind if hasattr(finding, "kind") else finding.get("kind", "")
    symbol = finding.symbol_name if hasattr(finding, "kind") else finding.get("symbol_name")
    return (_finding_file_path(finding), str(getattr(kind, "value", kind)), symbol)


async def replace_dead_code_findings(
    session: AsyncSession,
    repository_id: str,
    findings: list[Any],
    *,
    scope: frozenset[str] | set[str] | None = None,
) -> None:
    """Replace open dead-code findings, for *scope* or for the whole repository.

    The incremental update path used to replace findings only for the files
    that changed, which meant an unchanged file kept whatever verdict the last
    full index gave it. Dead code is a cross-file property — removing the last
    import of a module makes *that module* dead, and it is not in the change
    set — so a change-scoped write can never express the result of the
    analysis that produced it. The analyzer computes the repo-wide truth
    either way; this persists it rather than discarding the inconvenient part.

    *scope* is the set of file paths the caller can actually speak for, and
    ``None`` means all of them. It is not a performance knob and not a
    threshold: dead-code confidence is scored from per-file git metadata, and
    a file the caller has no metadata for is scored on a guess, however
    actively it is committed to. Writing that would be worse than writing
    nothing, so a caller holding partial metadata passes the part it has and
    every other file keeps its stored verdict.
    Rows outside *scope* are neither deleted nor inserted.

    Findings the user has acted on are not resurrected. The delete is scoped
    to ``status == "open"``, so a dismissed or resolved row survives it, and
    any incoming finding matching such a row by (file, kind, symbol) is
    dropped rather than re-inserted as a fresh ``open`` duplicate. Without
    that second half every repo-wide write, a full run included, would re-open
    every dismissal.

    There is no unique constraint on that triple (and ``symbol_name`` is
    nullable, so one would not bite without a functional index), hence
    delete-then-insert with the surviving keys filtered out in Python rather
    than an ``ON CONFLICT`` upsert.
    """
    acted_on = await _replace_open_rows(session, repository_id, scope)

    writable = [
        f
        for f in findings
        if (scope is None or _finding_file_path(f) in scope)
        and _finding_identity(f) not in acted_on
    ]
    null_lines_as_zero = await _lines_column_rejects_null(session)
    for i in range(0, len(writable), _BATCH_SIZE):
        batch = writable[i : i + _BATCH_SIZE]
        session.add_all(_new_rows(batch, repository_id, null_lines_as_zero=null_lines_as_zero))
        await session.flush()
    await stamp_analysis_ran(session, repository_id, "dead_code", whole_repo=scope is None)


async def _replace_open_rows(
    session: AsyncSession, repository_id: str, scope: frozenset[str] | set[str] | None
) -> set[tuple]:
    """Delete the open rows in *scope*; return the (file, kind, symbol) of its acted-on rows.

    Acted-on rows are few, so they are read repo-wide and scoped here.
    """
    repo = DeadCodeFinding.repository_id == repository_id
    acted = await session.execute(
        select(DeadCodeFinding.file_path, DeadCodeFinding.kind, DeadCodeFinding.symbol_name).where(
            repo, not_(untriaged(DeadCodeFinding))
        )
    )
    acted_on = {tuple(r) for r in acted if scope is None or r[0] in scope}
    is_open = untriaged(DeadCodeFinding)
    if scope is None:
        await session.execute(delete(DeadCodeFinding).where(repo, is_open))
    else:
        await _batch_delete_in(
            session, DeadCodeFinding, DeadCodeFinding.file_path, scope, prefilter=(repo, is_open)
        )
    await session.flush()
    return acted_on


async def get_dead_code_findings(
    session: AsyncSession,
    repository_id: str,
    *,
    kind: str | None = None,
    min_confidence: float = 0.0,
    status: str | None = "open",
    safe_to_delete: bool | None = None,
    limit: int | None = None,
    include_withheld: bool = False,
    include_unverified: bool = False,
    file_paths: Sequence[str] | None = None,
) -> list[DeadCodeFinding]:
    """Return dead code findings filtered by kind, confidence, and status.

    ``status=None`` reads every status, for a lookup by id that must still
    answer once a finding was resolved, dismissed or acknowledged, or its file
    left the index.

    Kinds the finding-type registry withholds are left out unless
    ``include_withheld``; naming a provisional ``kind`` is an explicit request.
    Files of a language the registry gates for dead code are left out unless
    ``include_unverified``, which also opts into every provisional kind.

    ``safe_to_delete`` and ``limit`` exist so a caller that wants a short
    preview does not have to load every open finding in the repository and
    then throw most of them away in Python. Overview does exactly that for a
    five-row list. ``file_paths`` scopes to a set of files (an empty sequence
    matches nothing), on the repository/path index.
    """
    q = select(DeadCodeFinding).where(
        DeadCodeFinding.repository_id == repository_id,
        DeadCodeFinding.confidence >= min_confidence,
    )
    if status is not None:
        q = q.where(DeadCodeFinding.status == status, finding_in_index(DeadCodeFinding))
    if kind is not None:
        q = q.where(DeadCodeFinding.kind == kind)
    if not include_withheld:
        q = q.where(
            shown(
                "dead_code",
                DeadCodeFinding.kind,
                DeadCodeFinding.file_path,
                requested=[kind] if kind else (),
                include_unverified=include_unverified,
            )
        )
    if safe_to_delete is not None:
        q = q.where(DeadCodeFinding.safe_to_delete.is_(safe_to_delete))
    q = q.order_by(DeadCodeFinding.confidence.desc())
    if limit is not None:
        q = q.limit(limit)
    found = await scalars_in(session, q, DeadCodeFinding.file_path, file_paths)
    if file_paths is None:
        return found
    # A scoped read runs in pieces, each ordered and capped on its own, so the
    # order and the cap are applied again over all of them.
    found.sort(key=lambda f: f.confidence, reverse=True)
    return found if limit is None else found[:limit]


async def update_dead_code_status(
    session: AsyncSession,
    finding_id: str,
    status: str,
    note: str | None = None,
) -> DeadCodeFinding | None:
    """Update the status (and optional note) of a dead code finding."""
    finding = await session.get(DeadCodeFinding, finding_id)
    if finding is None:
        return None
    finding.status = status
    if note is not None:
        finding.note = note
    await session.flush()
    return finding


async def finding_origins(
    session: AsyncSession, repository_id: str, findings: Sequence[Any]
) -> dict[str, str]:
    """The ``code_origin`` of each finding's path, for :func:`split_production`:
    :func:`~repowise.core.analysis.dead_code.serving.finding_origins_from` over
    the stored origins of the findings' files and of every file under a zombie
    package's folder."""
    from repowise.core.analysis.test_reach.db import stored_origins

    files = {field(f, "file_path") for f in findings if field(f, "kind") != "zombie_package"}
    stored = await stored_origins(session, repository_id, list(files)) if files else {}
    held: dict[str, list[str | None]] = {}
    # One read per zombie package; a repository has a handful at most.
    for folder in {field(f, "file_path") for f in findings} - files:
        rows = await session.execute(
            select(HealthFileMetric.code_origin).where(
                HealthFileMetric.repository_id == repository_id,
                HealthFileMetric.file_path.startswith(folder.rstrip("/") + "/", autoescape=True),
            )
        )
        held[folder] = list(rows.scalars())
    return finding_origins_from(findings, stored, held=held)


async def production_languages(session: AsyncSession, repository_id: str) -> dict[str, int]:
    """``{language: production files}``, most files first, for
    :func:`~repowise.core.analysis.dead_code.serving.coverage_line` and
    :func:`~repowise.core.analysis.dead_code.serving.judged_split`: the files
    every dead-code surface lists findings for. Empty when dead-code analysis
    never stored a result, so no surface says what it judged."""
    from repowise.core.analysis.test_reach.db import stored_origins
    from repowise.core.components.store import dead_code_ran

    if not await dead_code_ran(session, repository_id):
        return {}

    rows = await session.execute(
        select(GraphNode.node_id, GraphNode.language).where(
            GraphNode.repository_id == repository_id, GraphNode.node_type == "file"
        )
    )
    stored = await stored_origins(session, repository_id, None)
    return production_language_counts(rows.tuples(), stored)


def _shown_scope(repository_id: str, include_unverified: bool) -> tuple:
    return (
        DeadCodeFinding.repository_id == repository_id,
        DeadCodeFinding.status == "open",
        DeadCodeFinding.kind.not_in(excluded_types(include_provisional=include_unverified)),
    )


async def shown_production_findings(
    session: AsyncSession,
    repository_id: str,
    *,
    include_unverified: bool = False,
    lookup: CrossRepoLookup | None = None,
    alias: str | None = None,
    file_paths: Sequence[str] | None = None,
    kinds: Sequence[str] | None = None,
) -> tuple[list[ServedFinding], dict[str, int]]:
    """The open findings every dead-code count reads: ``(listed, {other origin: count})``.

    *listed* is the default list (:func:`split_listed`) in production code. The
    Dead code summary, the Ownership page's per-person dead lines, module
    and component rollups, architecture boxes, the Overview and repository
    figures, graph node signals and the chat ``dead_code`` dataset all count
    these, so their totals agree. In a workspace, *lookup* and *alias* apply
    the cross-repo cut first. ``file_paths`` scopes the read to those files and
    ``kinds`` keeps those finding kinds of the list, so a count of unused
    exports leaves out those a dead file's row covers, as the list does.
    """
    production, outside = await stored_production_findings(
        session,
        repository_id,
        include_unverified=include_unverified,
        lookup=lookup,
        alias=alias,
        file_paths=file_paths,
        kinds=_read_kinds(kinds),
    )
    listed = split_listed(production)[0]
    return [f for f in listed if kinds is None or f.kind in kinds], outside


def _read_kinds(kinds: Sequence[str] | None) -> list[str] | None:
    """*kinds*, and the unreachable files that may cover a symbol among them."""
    if kinds is None:
        return None
    covered = {"unreachable_file"} if SYMBOL_KINDS & set(kinds) else set()
    return sorted({*kinds, *covered})


async def stored_production_findings(
    session: AsyncSession,
    repository_id: str,
    *,
    include_unverified: bool = False,
    lookup: CrossRepoLookup | None = None,
    alias: str | None = None,
    file_paths: Sequence[str] | None = None,
    kinds: Sequence[str] | None = None,
) -> tuple[list[ServedFinding], dict[str, int]]:
    """:func:`shown_production_findings` before the split."""
    q = select(DeadCodeFinding).where(
        *_shown_scope(repository_id, include_unverified),
        ungated(
            "dead_code",
            DeadCodeFinding.file_path,
            DeadCodeFinding.kind,
            include_unverified=include_unverified,
        ),
    )
    if kinds is not None:
        q = q.where(DeadCodeFinding.kind.in_(list(kinds)))
    found = await scalars_in(session, q, DeadCodeFinding.file_path, file_paths)
    served = serve_findings(found, lookup, alias)
    return split_production(served, await finding_origins(session, repository_id, served))


async def production_counts_by_repo(
    session: AsyncSession,
    kinds: Sequence[str],
    *,
    cut_for: Callable[[str], Mapping[str, Any]] | None = None,
) -> dict[str, int]:
    """Per repository, how many of :func:`shown_production_findings` are of *kinds*.

    One query for every repository, for the multi-repo dashboard, which reads
    a fixed number of queries however many repositories it lists. *cut_for*
    gives a repository's ``lookup`` and ``alias`` for the cross-repo cut. *kinds* must
    not include ``zombie_package``: a package's origin is its folder's, which
    :func:`finding_origins` reads per package.
    """
    from repowise.core.code_origin import path_origin

    if "zombie_package" in kinds:
        raise ValueError("zombie_package origins need finding_origins")
    h = HealthFileMetric
    result = await session.execute(
        select(
            DeadCodeFinding.repository_id,
            DeadCodeFinding.file_path,
            DeadCodeFinding.kind,
            DeadCodeFinding.confidence,
            DeadCodeFinding.safe_to_delete,
            h.code_origin,
        )
        .outerjoin(
            h,
            (h.repository_id == DeadCodeFinding.repository_id)
            & (h.file_path == DeadCodeFinding.file_path),
        )
        .where(
            DeadCodeFinding.status == "open",
            DeadCodeFinding.kind.not_in(excluded_types(include_provisional=False)),
            DeadCodeFinding.kind.in_(_read_kinds(kinds)),
            ungated("dead_code", DeadCodeFinding.file_path, DeadCodeFinding.kind),
        )
    )
    by_repo: dict[str, list[Any]] = {}
    for row in result.all():
        if (row.code_origin or path_origin(row.file_path)) == PRODUCTION_ORIGIN:
            by_repo.setdefault(row.repository_id, []).append(row)
    counts: dict[str, int] = {}
    for repo_id, rows in by_repo.items():
        cut = cut_for(repo_id) if cut_for else {}
        listed, _rest = split_listed(serve_findings(rows, cut.get("lookup"), cut.get("alias")))
        counts[repo_id] = sum(1 for f in listed if f.kind in kinds)
    return counts


async def dead_file_paths(
    session: AsyncSession, repository_id: str, cut: Mapping[str, Any] | None = None
) -> set[str]:
    """Paths of the unreachable files the Dead code page counts, for box signals;
    *cut* is the cross-repo cut's ``lookup`` and ``alias``."""
    findings, _outside = await shown_production_findings(
        session, repository_id, kinds=("unreachable_file",), **(cut or {})
    )
    return {f.file_path for f in findings}


async def get_dead_code_summary(
    session: AsyncSession,
    repository_id: str,
    *,
    include_unverified: bool = False,
    lookup: CrossRepoLookup | None = None,
    alias: str | None = None,
    top: int = 0,
) -> dict:
    """Return aggregate dead code statistics over the default list
    (:func:`split_listed`) in production code. ``need_a_look`` counts the stored
    rest, which is the ``low`` tier of ``confidence_summary``, and
    ``outside_production`` the findings elsewhere, by origin.

    With *top*, ``top_files`` lists that many files holding the strongest
    candidates (:func:`~repowise.core.analysis.dead_code.serving.top_files`).

    ``gated`` counts the open findings a language gate held back, by language.
    ``judged_languages`` lists the production languages the passes judge and
    ``not_judged`` counts the production files of those no pass judges, so a
    zero over code never looked at reads as unresolved rather than clean.
    ``coverage`` says which kinds were judged there and what no pass judges.
    In a workspace, *lookup* and *alias* apply the cross-repo cut first, so the
    counts match the list (:func:`serve_findings`).
    """
    production, outside_production = await stored_production_findings(
        session, repository_id, include_unverified=include_unverified, lookup=lookup, alias=alias
    )
    findings, rest = split_listed(production)
    gated = await gated_counts(
        session,
        "dead_code",
        DeadCodeFinding,
        *_shown_scope(repository_id, include_unverified),
        kind_col=DeadCodeFinding.kind,
        include_unverified=include_unverified,
    )

    summary: dict[str, int] = {"high": 0, "medium": 0, "low": len(rest)}
    total_lines = 0
    by_kind: dict[str, int] = {}

    for f in findings:
        summary[tier_of(f.confidence)] += 1
        total_lines += f.lines or 0
        by_kind[f.kind] = by_kind.get(f.kind, 0) + 1

    # Re-derive effective safety from confidence + path risk factors rather
    # than trusting the persisted boolean alone, so findings written before the
    # risk-factor logic existed (or in a config/bootstrap/database/environment
    # file the allowlist missed) are not counted as deletion-ready.
    # Totals sum the known counts; an unknown (NULL) count adds nothing.
    deletable = [f for f in findings if is_safe(f)]
    deletable_lines = sum(f.lines or 0 for f in deletable)
    languages = await production_languages(session, repository_id)
    judged, not_judged = judged_split(languages)

    extra = {"top_files": top_files(findings, top)} if top else {}
    return {
        **extra,
        "total_findings": len(findings),
        "need_a_look": len(rest),
        "confidence_summary": summary,
        "deletable_lines": deletable_lines,
        "safe_to_delete_count": len(deletable),
        "total_lines": total_lines,
        "by_kind": by_kind,
        "gated": gated,
        "outside_production": outside_production,
        "judged_languages": judged,
        "not_judged": not_judged,
        "coverage": coverage_line(languages, private_listed=False, private_opt_in=None),
    }
