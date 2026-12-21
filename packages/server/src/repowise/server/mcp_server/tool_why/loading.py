"""Database reads the modes share: corpus, git metadata, evidence rows."""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, or_, select

from repowise.core.analysis.decisions.adr_presence import removed_here
from repowise.core.persistence.crud.authority import accepted_decision_ids, deprecation_notes
from repowise.core.persistence.database import get_session
from repowise.core.persistence.models import DecisionEvidence, GitMetadata, GraphNode, WikiSymbol
from repowise.server._test_flags import file_test_flags
from repowise.server.mcp_server._helpers import (
    LIKE_ESCAPE,
    _get_exclude_spec,
    _get_repo,
    _resolve_repo_context,
    decision_is_excluded,
    escape_like,
    is_excluded,
)
from repowise.server.mcp_server._query_shape import _WORD_CHAIN_RE, _identifier_shaped, path_tokens
from repowise.server.mcp_server._why_evidence import _decision_commits
from repowise.server.mcp_server.tool_why.caps import _DECISION_CORPUS_LIMIT
from repowise.server.mcp_server.tool_why.projection import bounded


async def _git_metadata_for(session: Any, repository_id: Any, file_path: str) -> Any | None:
    """One file's git metadata row, or ``None`` when git never indexed it."""
    git_res = await session.execute(
        select(GitMetadata).where(
            GitMetadata.repository_id == repository_id,
            GitMetadata.file_path == file_path,
        )
    )
    return git_res.scalar_one_or_none()


async def _named_file(query: str, repo: str | None) -> str | None:
    """The one indexed file a question names, by path or file name, or ``None``.

    An exact path wins; the first token naming one file wins. A name several
    files end with anchors nothing (ceiling: the question's words could pick one).
    """
    tokens = [t.replace("\\", "/").removeprefix("./") for t in path_tokens(query)]
    if not tokens:
        return None
    ctx = await _resolve_repo_context(repo)
    spec = _get_exclude_spec(ctx.path)
    node = func.lower(GraphNode.node_id)
    lows = [t.lower() for t in tokens]
    async with get_session(ctx.session_factory) as session:
        repository = await _get_repo(session)
        res = await session.execute(
            select(GraphNode.node_id).where(
                GraphNode.repository_id == repository.id,
                GraphNode.node_type == "file",
                or_(
                    *(
                        or_(node == low, node.like(f"%/{escape_like(low)}", escape=LIKE_ESCAPE))
                        for low in lows
                    )
                ),
            )
        )
        paths = {p for (p,) in res.all() if not is_excluded(p, spec)}
    for token, low in zip(tokens, lows, strict=True):
        if token in paths:
            return token
        found = [p for p in paths if (q := p.lower()) == low or q.endswith(f"/{low}")]
        if len(found) == 1:
            return found[0]
    return None


#: Defining files a refusal names. More than this and the names are too common to anchor on.
_MAX_DEFINING_FILES = 3


def _code_names(query: str) -> list[str]:
    """Identifier-shaped words of *query*, dotted paths split into their parts."""
    names = {
        c
        for tok in _WORD_CHAIN_RE.findall(query)
        for c in (tok, *tok.split("."))
        if _identifier_shaped(c)
    }
    return sorted(names)


async def _defining_files(ctx: Any, repository_id: Any, query: str) -> list[dict[str, Any]]:
    """``{name, path, line}`` for each code name in *query* the index defines once.

    For a question that named no file and found nothing: where the code it
    names lives, so the refusal can say which file to ask about. A name defined
    in several files anchors nothing; production files only.
    """
    names = _code_names(query)
    if not names:
        return []
    spec = _get_exclude_spec(ctx.path)
    async with get_session(ctx.session_factory) as session:
        res = await session.execute(
            select(WikiSymbol.name, WikiSymbol.file_path, WikiSymbol.start_line).where(
                WikiSymbol.repository_id == repository_id,
                WikiSymbol.name.in_(names),
            )
        )
        rows = [r for r in res.all() if not is_excluded(r[1], spec)]
        flags = await file_test_flags(session, repository_id, (r[1] for r in rows))
        rows = [r for r in rows if not flags.is_test_material(r[1])]
    out = _single_definitions(rows)
    return out if len({o["path"] for o in out}) <= _MAX_DEFINING_FILES else []


def _single_definitions(rows: list) -> list[dict[str, Any]]:
    """The first definition of each name that only one file defines."""
    paths_of: dict[str, set[str]] = {}
    for name, path, _ in rows:
        paths_of.setdefault(name, set()).add(path)
    out: dict[str, dict[str, Any]] = {}
    for name, path, line in sorted(rows, key=lambda r: (r[0], r[2] or 0)):
        if len(paths_of[name]) == 1:
            out.setdefault(name, {"name": name, "path": path, "line": line})
    return list(out.values())


async def _all_git_metadata(session: Any, repository_id: Any) -> list:
    """Every file's git metadata, for the archaeology cross-file search."""
    all_git_res = await session.execute(
        select(GitMetadata).where(
            GitMetadata.repository_id == repository_id,
        )
    )
    return all_git_res.scalars().all()


async def _load_target_git(
    session: Any, repository_id: Any, targets: list[str] | None
) -> dict[str, Any]:
    """Load per-target git metadata keyed by file path (only present ones)."""
    target_git: dict[str, Any] = {}
    if not targets:
        return target_git
    for t in targets:
        meta = await _git_metadata_for(session, repository_id, t)
        if meta:
            target_git[t] = meta
    return target_git


async def _decision_corpus(session: Any, repository_id: str, exclude_spec: Any) -> list:
    """The rankable decision records of one repository.

    Records anchored entirely in excluded paths, and dismissed ones, are
    filtered out. Shared with workspace search so every mode ranks the same
    corpus. Takes a session so a caller can share one.
    """
    from repowise.core.persistence.crud import list_decisions as _list_decisions

    records = await _list_decisions(
        session, repository_id, include_proposed=True, limit=_DECISION_CORPUS_LIMIT
    )
    return [d for d in records if not decision_is_excluded(d, exclude_spec)]


async def _attach_decision_evidence(session: Any, records: list) -> None:
    """Attach all persisted provenance rows with one bounded query.

    The child rows are the canonical evidence behind each ``DecisionRecord``
    and must travel with it when trust metadata is projected.
    """
    if not records:
        return
    ids = [record.id for record in records]
    rows = list(
        (
            await session.execute(
                select(DecisionEvidence)
                .where(DecisionEvidence.decision_id.in_(ids))
                .order_by(
                    DecisionEvidence.source_rank.desc(),
                    DecisionEvidence.created_at.asc(),
                    DecisionEvidence.id.asc(),
                )
            )
        )
        .scalars()
        .all()
    )
    by_decision: dict[str, list[DecisionEvidence]] = {}
    for row in rows:
        by_decision.setdefault(row.decision_id, []).append(row)
    for record in records:
        record._why_evidence_rows = by_decision.get(record.id, [])
    await _attach_linked_issues(session, records)


async def _attach_linked_issues(session: Any, records: list) -> None:
    """Give each record the tracker issues its evidence commits link to.

    Display only: read by the evidence annotation, never by ranking,
    authority or staleness.
    """
    from repowise.core.persistence.crud.issue_links import decision_issues

    by_repo: dict[str, dict[str, list]] = {}
    for record in records:
        by_repo.setdefault(record.repository_id, {})[record.id] = _decision_commits(record)
    found: dict[str, list] = {}
    for repository_id, commits in by_repo.items():
        found.update(await decision_issues(session, repository_id, commits))
    for record in records:
        record._why_linked_issues = found.get(record.id, [])


async def _attach_response_decision_evidence(
    session: Any, result: dict[str, Any], records: list
) -> None:
    """Hydrate the decision rows *result* currently carries.

    Search mode calls it before its cap on purpose: rows the cap sheds go to
    the omission store and must carry their evidence by then.
    """
    ids: set[str] = set()

    def visit(value: object) -> None:
        if isinstance(value, dict):
            candidate = value.get("id") or value.get("decision_id")
            if isinstance(candidate, str):
                ids.add(candidate)
            for child in value.values():
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)

    visit(result)
    served = [record for record in records if record.id in ids]
    await _attach_decision_evidence(session, served)
    await _label_removed_adrs(session, result, served)


async def _label_removed_adrs(session: Any, result: dict[str, Any], records: list) -> None:
    """Say on each served row whose ADR file was deleted which commit removed it.

    The row is history, so its decision text is bounded as background is: the
    label replaces detail rather than adding to it.
    """
    retired = [r.id for r in records if r.source == "adr" and r.status == "deprecated"]
    if not retired:
        return
    notes = {
        did: note[0].removeprefix("removed ")
        for did, note in (await deprecation_notes(session, retired)).items()
        if removed_here(note)
    }

    def visit(value: object) -> None:
        if isinstance(value, dict):
            did = value.get("id")
            label = notes.get(did) if isinstance(did, str) and "title" in value else None
            if label:
                value["removed"] = label
                if isinstance(value.get("decision"), str):
                    value["decision"] = bounded(value["decision"])
            for child in value.values():
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)

    if notes:
        visit(result)


async def _hydrate_response_decision_evidence(
    ctx: Any, result: dict[str, Any], records: list
) -> None:
    async with get_session(ctx.session_factory) as session:
        await _attach_response_decision_evidence(session, result, records)


async def authority_by_id(session: Any, repository_id: str) -> dict[str, str]:
    """``{id: "accepted" | "withdrawn"}`` for every decision ever accepted.

    ``accepted`` is what still binds (``governing_only``); ``withdrawn`` was
    accepted once and has since left force. A candidate is absent, so
    :func:`~.projection._authority_of` labels it by default.
    """
    governing = await accepted_decision_ids(session, repository_id, governing_only=True)
    ever = await accepted_decision_ids(session, repository_id)
    return {did: "accepted" if did in governing else "withdrawn" for did in ever}


def in_force(authority: dict[str, str]) -> set[str]:
    """The ids of *authority* that still bind."""
    return {did for did, label in authority.items() if label == "accepted"}


async def _load_corpus(repo: str | None, targets: list[str] | None) -> tuple:
    """Repo context, corpus, git metadata for targets, and each record's authority.

    The prologue both target-aware modes open with, so both answer from the
    same filtered corpus. The authority map is :func:`authority_by_id`.
    """
    ctx = await _resolve_repo_context(repo)
    async with get_session(ctx.session_factory) as session:
        repository = await _get_repo(session)
        all_decisions = await _decision_corpus(session, repository.id, _get_exclude_spec(ctx.path))
        authority = await authority_by_id(session, repository.id)
        # Load git metadata for targets (for origin context in results)
        target_git = await _load_target_git(session, repository.id, targets)
    return ctx, repository, all_decisions, target_git, authority
