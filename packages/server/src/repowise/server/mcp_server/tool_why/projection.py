"""Decision rows as get_why serves them: authority, ordering, projection."""

from __future__ import annotations

import json
from collections.abc import Collection, Mapping
from typing import Any

from repowise.core.analysis.decisions.lifecycle import RULE_DRIFTED, rule_drift_reason, status_rank
from repowise.server.mcp_server._budget import (
    OmissionCollector,
    cap_collection,
)
from repowise.server.mcp_server._helpers import (
    _decision_body,
)
from repowise.server.mcp_server._why_relevance import question_terms
from repowise.server.mcp_server.tool_why.caps import _MAX_AFFECTED_FILES


def _authority_of(decision_id: str, authority: Mapping[str, str]) -> str:
    """``accepted`` while an acceptance binds, ``withdrawn`` once it no longer does, else ``candidate``.

    Read from the acceptance log (``loading.authority_by_id``), never ``status``
    (see :func:`~repowise.core.persistence.crud.authority.decision_currencies`).
    Stamped on every emitted row so a ruling reads apart from a guess, and a
    retired ruling apart from one nobody signed.
    """
    return authority.get(decision_id, "candidate")


def successor(decision: Any) -> dict:
    """``superseded_by`` naming what replaced *decision*, on a retired record; else nothing.

    Set only where true, so every other row is served in the same bytes.
    """
    return {"superseded_by": decision.superseded_by} if getattr(decision, "superseded_by", None) else {}


def rule_changed(decision: object) -> dict:
    """``rule_changed`` naming what the code lacks, on a record whose rule drifted; else nothing.

    Set only where true, so a row whose rule holds is served in the same bytes.
    """
    if getattr(decision, "rule_check", None) != RULE_DRIFTED:
        return {}
    return {"rule_changed": rule_drift_reason(decision.rule_check_basis)}


def _path_decision_sort_key(d: Any) -> tuple[int, float, float]:
    return (
        status_rank(d.status),
        -(d.confidence or 0.0),
        d.staleness_score or 0.0,
    )


def _governing_decision_entry(
    d: Any,
    affected_files: list,
    lineage: list[dict],
    collector: OmissionCollector | None = None,
    authority: Mapping[str, str] | None = None,
) -> dict:
    """Serialize a decision that governs a path, including its lineage chain."""
    entry = {
        "id": d.id,
        "title": d.title,
        "status": d.status,
        "authority": _authority_of(d.id, authority or {}),
        "context": d.context,
        "decision": _decision_body(d),
        "rationale": d.rationale,
        "alternatives": json.loads(d.alternatives_json),
        "consequences": json.loads(d.consequences_json),
        "affected_files": affected_files[:_MAX_AFFECTED_FILES],
        "source": d.source,
        "confidence": d.confidence,
        "staleness_score": d.staleness_score,
        "lineage": lineage if len(lineage) > 1 else [],
        **rule_changed(d),
        **successor(d),
    }
    _cap_affected_files(entry, d.id, affected_files, collector)
    return entry


def _cap_affected_files(
    entry: dict,
    decision_id: str,
    affected_files: list,
    collector: OmissionCollector | None,
) -> None:
    """Bank the paths past the head *entry* serves, and count them on it."""
    if len(affected_files) > _MAX_AFFECTED_FILES:
        cap_collection(
            entry,
            "affected_files",
            affected_files,
            _MAX_AFFECTED_FILES,
            collector,
            label=f"decision {decision_id} :: affected_files beyond cap={_MAX_AFFECTED_FILES}",
        )


def _merge_decisions(
    keyword_matches: list[tuple[Any, list[str]]],
    lineage_by_id: dict[str, list[dict]],
    collector: OmissionCollector | None = None,
    authority: Mapping[str, str] | None = None,
) -> list[dict]:
    """Project collapsed keyword hits, best-first.

    *keyword_matches* arrives from :func:`_collapse_restatements`, so the folded
    ids ride along on ``restates``: nothing becomes unaddressable and the store
    is untouched.
    """
    seen_ids: set[str] = set()
    merged_decisions: list[dict] = []
    for d, folded in keyword_matches:
        if d.id in seen_ids:
            continue
        seen_ids.update([d.id, *folded])
        affected_files = json.loads(d.affected_files_json)
        entry = {
            "id": d.id,
            "title": d.title,
            "status": d.status,
            "authority": _authority_of(d.id, authority or {}),
            "decision": _decision_body(d),
            "rationale": d.rationale,
            "context": d.context,
            "consequences": json.loads(d.consequences_json),
            # A head plus a total; see ``_MAX_AFFECTED_FILES``.
            "affected_files": affected_files[:_MAX_AFFECTED_FILES],
            "source": d.source,
            "confidence": d.confidence,
            "lineage": lineage_by_id.get(d.id, []),
            **rule_changed(d),
            **successor(d),
        }
        _cap_affected_files(entry, d.id, affected_files, collector)
        if folded:
            entry["restates"] = folded
        merged_decisions.append(entry)
    return merged_decisions


#: What a row keeps when it only names the question's words in passing.
_TITLE_ROW_KEYS = frozenset(
    {"repo", "id", "title", "status", "authority", "source", "confidence", "restates", "superseded_by"}
)


def names_the_subject(record: Any, terms: list[str]) -> bool:
    """Whether *record*'s title or tags carry one of the question's *terms*.

    A record that cleared the floor on words its body names in passing (a
    dead-code rule that mentions SQLite and PostgreSQL) is not why the store
    uses SQLite. Presence is the substring test the floor itself uses, and a
    question with no content terms passes everything.
    """
    topic = " ".join([record.title, *json.loads(record.tags_json)]).lower()
    return not terms or any(t in topic for t in terms)


def title_only_off_topic(
    rows: list[dict], query: str, all_decisions: list, keep: Collection[str] = ()
) -> None:
    """Serve by title alone each row that does not name the question's subject, in place.

    See :func:`names_the_subject`. The row stays listed, under its id, but
    without its decision text it does not read as the answer
    (``basis._answers``), so a question nothing on record answers is not
    stamped as ruled. Ids in *keep* are served whole.
    """
    terms = question_terms(query)
    by_id = {d.id: d for d in all_decisions}
    for row in rows:
        record = by_id.get(row["id"])
        if record is None or row["id"] in keep or names_the_subject(record, terms):
            continue
        for key in [k for k in row if k not in _TITLE_ROW_KEYS]:
            del row[key]


#: A quoted rule or background claim. Enough for the ruling; the rest is one id call away.
_QUOTED_DECISION_CHARS = 300

#: What a background row leaves out: it is context, not a rule, so it stays small.
_BACKGROUND_DETAIL_FIELDS = (
    "context",
    "consequences",
    "alternatives",
    "staleness_score",
    "review_state",
)


def bounded(text: str) -> str:
    """*text* cut to :data:`_QUOTED_DECISION_CHARS`, marked when cut."""
    if len(text) > _QUOTED_DECISION_CHARS:
        return text[: _QUOTED_DECISION_CHARS - 3].rstrip() + "..."
    return text


def trim_background(rows: list[dict]) -> None:
    """Drop the detail fields from every row not in force, in place."""
    for row in rows:
        if isinstance(row, dict) and row.get("authority") != "accepted":
            for key in _BACKGROUND_DETAIL_FIELDS:
                row.pop(key, None)


#: The lanes whose rows are decision records.
_DECISION_LANES = (
    "decisions",
    "candidates",
    "history",
    "governing_decisions",
    "candidate_decisions",
    "stale_decisions",
    "proposed_awaiting_review",
)

#: What a served evidence ref keeps; ``get_why(id=...)`` returns the full one.
_REF_KEYS = ("id", "kind", "commit", "commit_prefix", "path", "range", "line", "verification")


def lean_response(value: Any, *, keep_repository: bool = False) -> Any:
    """Drop empty decision fields and shorten evidence refs and commits, in place.

    A ref keeps ``provenance`` and ``source`` only where they differ from its
    row's, and ``repository`` only where several repositories are served.
    """
    if isinstance(value, list):
        for item in value:
            lean_response(item, keep_repository=keep_repository)
    elif isinstance(value, dict):
        _lean_row(value, keep_repository)
        for key, child in value.items():
            if key in _DECISION_LANES and isinstance(child, list):
                _drop_empty_fields(child)
            if key != "evidence_refs":
                lean_response(child, keep_repository=keep_repository)
    return value


def _lean_row(value: dict, keep_repository: bool) -> None:
    refs = value.get("evidence_refs")
    if isinstance(refs, list):
        value["evidence_refs"] = [_lean_ref(r, value, keep_repository) for r in refs]
    if isinstance(value.get("commit"), str):
        value["commit"] = value["commit"][:12]


def _lean_ref(ref: Any, row: dict, keep_repository: bool) -> Any:
    if not isinstance(ref, dict):
        return ref
    keys = (*_REF_KEYS, "repository") if keep_repository else _REF_KEYS
    out = {k: ref[k] for k in keys if k in ref}
    # Only where a row cites several kinds of evidence.
    for k in ("provenance", "source"):
        if row.get(k) is not None and ref.get(k) not in (None, row[k]):
            out[k] = ref[k]
    if isinstance(out.get("commit"), str):
        out["commit"] = out["commit"][:12]
    return out


def _drop_empty_fields(rows: list) -> None:
    for row in rows:
        if isinstance(row, dict):
            for key in [k for k, v in row.items() if v in ("", None) or v == [] or v == {}]:
                del row[key]
