"""The three-entity vocabulary: episode, candidate, decision.

An *episode* is an evidenced event. A *candidate* is a possible durable choice
inferred from evidence. A *decision* is a constraint a person accepted. Only the
third governs, and nothing but an explicit acceptance produces one.

Pure: no I/O, no ORM, no provider. The persistence layer, the CLI, the manifest
writer and the migration all resolve the same words here so a review action
cannot mean one thing in the database and another on the wire.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

__all__ = [
    "ACCEPTANCE_ACTIONS",
    "ACCEPTER_KINDS",
    "ACCEPTER_SESSION_MAX",
    "AGENT_ACCEPTANCE_DISABLED_BLOCKER",
    "AGENT_ACCEPTANCE_REMEDY",
    "AGREEMENT_KIND",
    "AGREEMENT_SCOPE",
    "ARCHITECTURAL_KIND",
    "CANDIDATE_REVIEW_STATES",
    "DECISION_CURRENCIES",
    "DECISION_KINDS",
    "DECISION_STATUS_ORDER",
    "GRANTING_ACTIONS",
    "HISTORY_CURRENCIES",
    "MARK_ACTIONS",
    "NEEDS_REVIEW_STALENESS",
    "NO_ACCEPTANCE_IDENTITY_BLOCKER",
    "NO_DECISION_BLOCKER",
    "NO_EVIDENCE_BLOCKER",
    "NO_RATIONALE_BLOCKER",
    "PIN_ENDING_ACTIONS",
    "REVIEW_LANES",
    "RULE_DRIFTED",
    "RULE_HOLDS",
    "RULE_NOT_IN_CODE",
    "RULE_UNKNOWN",
    "SPLIT_MARKERS",
    "STORED_CURRENCIES",
    "UNRECORDED_ACCEPTER_KIND",
    "AcceptanceRequirement",
    "acceptance_blockers",
    "accepter_kind_blocker",
    "bundles_decisions",
    "currency_for_legacy_status",
    "effective_currency",
    "is_governing",
    "is_repo_wide",
    "legacy_status_for_currency",
    "machine_grant_blocker",
    "named_scope",
    "record_blockers",
    "record_evidence",
    "record_scope",
    "requirement",
    "rule_drift_reason",
    "status_rank",
]

#: The two nouns the store holds. An *architectural* decision is a claim about
#: the code, and a diff can violate it. An *agreement* is a claim about how the
#: work is conducted — the branch to commit on, what a pull request body may
#: say, which command never runs — and no diff can violate it, because it is
#: not about the code at all. They were one noun until now, which cost both:
#: an agreement could not be accepted, and it diluted the records that a diff
#: can be checked against.
ARCHITECTURAL_KIND = "architectural"
AGREEMENT_KIND = "agreement"
DECISION_KINDS: tuple[str, ...] = (ARCHITECTURAL_KIND, AGREEMENT_KIND)

#: The scope an agreement governs. An agreement names no file, but "no scope"
#: and "the whole repository" are different claims, and only the second is
#: true of it. Stating it keeps the acceptance contract's rule intact — nothing
#: is accepted without a scope — instead of carving an exemption out of it,
#: and it is what the ``scope_json`` CHECK on an acceptance row stores.
AGREEMENT_SCOPE = "<repository>"

#: What a decision's authority currently amounts to. Replaces the numeric
#: staleness threshold as the *product* answer; the score stays an internal
#: supporting fact that feeds ``needs_review``.
DECISION_CURRENCIES: tuple[str, ...] = (
    "active",  # accepted and still describes the code
    "needs_review",  # accepted, but the code it names has moved
    "uncheckable",  # accepted, but names nothing the repository can be asked about
    "stale",  # accepted, but nothing it names exists at HEAD any more
    "superseded",  # replaced by a later decision, via an explicit lineage edge
    "dismissed",  # authority withdrawn; kept for history
)

#: Where a candidate is in review. ``dismissed`` is a durable tombstone: it is
#: what stops re-extraction from re-proposing something already rejected.
CANDIDATE_REVIEW_STATES: tuple[str, ...] = (
    "open",
    "accepted",
    "merged",
    "needs_split",
    "dismissed",
)

#: Review states that close a candidate. ``accepted`` is absent: with no
#: acceptance row behind it, the record is a candidate again.
CLOSED_REVIEW_STATES: tuple[str, ...] = ("dismissed", "merged", "needs_split")

#: Punctuation that joins independent choices into one claim. A candidate
#: carrying any of them is flagged for review and never split by machine: a
#: wrong split files one decision under the other's evidence, which is a
#: harder mistake to see than a bundle nobody separated.
#:
#: Deliberately narrow, and measured that way over 357 records. The three
#: below flag 29; adding a bare ``" and "`` flags 194 of 357, which is 44% of
#: the store held out to catch one more bundle. The guard is partial on
#: purpose: the cost of a marker it misses is a merge a reviewer has to undo,
#: and the cost of one it invents is a decision that never merges at all.
SPLIT_MARKERS: tuple[str, ...] = ("; ", " and also ", " and, ")


def bundles_decisions(text: str) -> bool:
    """Whether *text* joins what look like two independent choices.

    A pure function of the claim, so both capture lanes can ask it, and both
    must: the flag is what stops evidence-keyed identity from folding a
    bundled claim together with the separate decisions it bundles.
    """
    low = text.lower()
    return any(marker in low for marker in SPLIT_MARKERS)


#: The currencies a person or artifact can *set*. ``needs_review``,
#: ``uncheckable`` and ``stale`` are also derived from the code by :func:`effective_currency`,
#: which is why the stored set is smaller than the vocabulary.
STORED_CURRENCIES: tuple[str, ...] = (
    "active",
    "needs_review",
    "superseded",
    "dismissed",
)

#: The one ranking of ``decision_records.status``, best first. A rule the team
#: stands behind, then a candidate, then history, then a tombstone. Four
#: independent copies of this ordering existed and two of them disagreed about
#: where ``superseded`` sat, so a list and the tool describing it ranked the
#: same rows differently.
DECISION_STATUS_ORDER: tuple[str, ...] = (
    "active",
    "proposed",
    "superseded",
    "deprecated",
    "dismissed",
)

_STATUS_RANK: dict[str, int] = {s: i for i, s in enumerate(DECISION_STATUS_ORDER)}


def status_rank(status: str) -> int:
    """Sort key for *status*. An unknown status sorts after every known one."""
    return _STATUS_RANK.get(status, len(DECISION_STATUS_ORDER))


#: The review lanes, which partition a repository: every record is in exactly
#: one, and the five sum to the total. ``candidates`` is the absence of an
#: acceptance; the other four are the currencies, with ``superseded``,
#: ``dismissed`` and ``stale`` folded into ``history`` because a reader working
#: a queue does not need those apart. ``governing`` is deliberately not here: it is the
#: roll-up of ``active`` and ``needs_review``, so it overlaps two lanes and
#: belongs in a filter rather than in a tab row.
REVIEW_LANES: tuple[str, ...] = (
    "active",
    "candidates",
    "needs_review",
    "uncheckable",
    "history",
)

#: The currencies the ``history`` lane holds: none of them binds new work.
HISTORY_CURRENCIES: frozenset[str] = frozenset({"superseded", "dismissed", "stale"})

#: What an acceptance row records having happened.
ACCEPTANCE_ACTIONS: tuple[str, ...] = (
    "accepted",
    "reaffirmed",
    "merged",
    "superseded",
    "dismissed",
    "returned_to_review",
    # A withdrawal like ``dismissed``, stored at the same currency; the action
    # is what tells a retired decision from a rejected one.
    "deprecated",
    # Marks, not authority: see :data:`MARK_ACTIONS`.
    "pinned",
    "unpinned",
)

#: Rows that mark a decision without changing its authority. A pin says a
#: person holds the decision as law; it restates the current row's currency,
#: scope and evidence so the log's contract holds, and every "which row is
#: current" read skips it, so pinning never changes who a decision reads as
#: accepted by or what it amounts to.
MARK_ACTIONS: frozenset[str] = frozenset({"pinned", "unpinned"})

#: Actions after which a decision is no longer pinned: an unpin, or the
#: decision leaving force. A later reaffirm or merge keeps the pin.
PIN_ENDING_ACTIONS: frozenset[str] = frozenset({"unpinned", "superseded", "dismissed", "deprecated"})

#: Actions that create or renew authority, against the ones that withdraw it.
GRANTING_ACTIONS: frozenset[str] = frozenset({"accepted", "reaffirmed", "merged"})
_GRANTING_ACTION_VERBS = {"accepted": "accept", "reaffirmed": "reaffirm", "merged": "merge"}

#: Who signed an acceptance. ``person`` is a human, ``agent`` a coding agent
#: or a pipeline stage, ``import`` a tracked artifact or manifest speaking for
#: whoever committed it. ``accepter`` alone cannot answer this: it is a free
#: string resolved from the repository's git identity, so a machine signing
#: reads as a person.
#:
#: Stored ``""`` is a row written before this column, never backfilled to
#: ``person``: "unrecorded" and "a human signed" are what this keeps apart.
ACCEPTER_KINDS: tuple[str, ...] = ("person", "agent", "import")
UNRECORDED_ACCEPTER_KIND = ""

#: Width of ``decision_acceptances.accepter_session``, so a caller can refuse
#: a longer id rather than hand Postgres a truncation error.
ACCEPTER_SESSION_MAX = 64

#: What fixes a :func:`machine_grant_blocker` refusal. The agent reading it
#: cannot fix it alone: the repository switched agent grants off on purpose.
AGENT_ACCEPTANCE_REMEDY = (
    "Agent acceptance is off for this repository. Ask a person to accept it, or to "
    "turn agent acceptance back on with `repowise decision config agent-acceptance --on`."
)

#: Stable blocker phrases shared with the CLI so remedy selection does not depend
#: on duplicating human-readable messages in another module.
AGENT_ACCEPTANCE_DISABLED_BLOCKER = "agent acceptance is off for this repository"
NO_RATIONALE_BLOCKER = "no rationale or explicit constraint reason"
NO_EVIDENCE_BLOCKER = "no evidence reference"


def accepter_kind_blocker(kind: str) -> str | None:
    """Why *kind* cannot be stamped on a new acceptance, or ``None``."""
    if kind in ACCEPTER_KINDS:
        return None
    if kind == UNRECORDED_ACCEPTER_KIND:
        return "no accepter kind: say whether a person, an agent or an import signed this"
    return f"unknown accepter kind {kind!r}: one of {', '.join(ACCEPTER_KINDS)}"


def machine_grant_blocker(kind: str, action: str, *, granted: bool) -> str | None:
    """Why an agent may not take *action*, or ``None``.

    Agents grant by default, signed as themselves. *granted* is ``False`` only
    where the repository turned agent acceptance off: then an agent still
    withdraws authority, since withdrawing narrows what a record claims and
    re-accepting undoes it, but granting waits for a person.
    """
    if kind != "agent" or action not in GRANTING_ACTIONS or granted:
        return None
    verb = _GRANTING_ACTION_VERBS[action]
    return f"an agent may not {verb} here: {AGENT_ACCEPTANCE_DISABLED_BLOCKER}"


#: The fraction of a decision's files that must have moved before the decision
#: is worth re-reading. Same 0.5 the staleness surfaces already use; the number
#: stays an internal supporting fact and the product word is what is shown.
NEEDS_REVIEW_STALENESS: float = 0.5

#: :mod:`.rule_check`'s verdicts on whether a record's rule still holds in the
#: code. ``unknown`` means the check could not tell, and the churn rule stands.
RULE_HOLDS = "holds"
RULE_DRIFTED = "drifted"
RULE_UNKNOWN = "unknown"
#: A ``drifted`` basis: what the rule names is in no code or test file.
RULE_NOT_IN_CODE = "not_in_code"


def rule_drift_reason(basis: str | None) -> str:
    """What went away from a ``drifted`` record's rule, in words, from its stored basis."""
    kind, _, what = (basis or "").partition(":")
    if kind == "quote_gone":
        return "the comment it came from was removed"
    if kind == "symbol_gone":
        return f"`{what}` no longer exists"
    if kind == "literal_gone":
        return f"`{what}` was removed from the code it names"
    if kind == RULE_NOT_IN_CODE:
        names = ", ".join(f"`{name}`" for name in what.split(", "))
        return f"no code or test file holds {names}"
    return basis or "its rule changed"

#: Currencies that still bind future work. ``needs_review`` deliberately does:
#: a decision whose code moved is a decision to re-read, not one to ignore.
_GOVERNING: frozenset[str] = frozenset({"active", "needs_review"})

#: Statuses that record a retirement somebody performed. The migration keeps
#: them: reclassifying one as an open candidate would undo the retirement.
RETIRED_STATUSES: frozenset[str] = frozenset({"dismissed", "deprecated", "superseded"})

#: Retirements that leave nothing in the decision's place, and so govern no
#: path. A record at one of these keeps its files and its place in a lookup by
#: id and links no code, because the graph is what "what governs this path" is
#: answered from.
#:
#: ``superseded`` is deliberately *not* here even though it is retired: it has
#: a successor, it still governs the path, and ``get_risk``'s
#: ``superseded_decision`` directive finds it through those very links to tell
#: a reviewer their change is governed by a decision that has been replaced.
#: ``proposed`` is absent because a candidate is not retired at all, and the
#: candidate lane delivers on its links.
WITHDRAWN_STATUSES: frozenset[str] = frozenset({"dismissed", "deprecated"})


def is_retired(status: str) -> bool:
    """Whether *status* records a retirement somebody performed."""
    return status in RETIRED_STATUSES


def is_withdrawn(status: str) -> bool:
    """Whether *status* leaves nothing in the decision's place, so governs no path."""
    return status in WITHDRAWN_STATUSES


def is_governing(currency: str) -> bool:
    """Whether a decision at *currency* still constrains new work."""
    return currency in _GOVERNING


def effective_currency(
    stored: str,
    *,
    has_scope: bool,
    staleness: float,
    repo_wide: bool = False,
    artifacts_gone: bool = False,
    rule_check: str | None = None,
) -> str:
    """The currency to show for a decision stored at *stored*.

    ``superseded``, ``dismissed`` and an explicit ``needs_review`` are authority
    states a person set, and the code cannot argue with them. An ``active``
    decision is re-read against the repository: one that names nothing cannot be
    checked at all, and one whose files have moved is worth looking at again.

    Neither question can be put to an agreement. *repo_wide* says so: it names
    no file, which makes ``uncheckable`` a complaint about it being what it is,
    and it has no files that can move, which makes ``needs_review`` a reading of
    a staleness score measured over nothing.

    *artifacts_gone* says every file and path the record names is absent at
    HEAD, renames followed: it describes code that no longer exists, so it is
    ``stale`` history. Never ``superseded``, which needs a successor.

    *rule_check* is :mod:`.rule_check`'s reading of the rule itself, which
    outranks file churn when it has one: ``holds`` is ``active`` however much
    the files moved, ``drifted`` is ``needs_review`` however little. Anything
    else (``unknown``, or ``None`` before the first check) keeps the churn rule.
    """
    if stored != "active":
        return stored if stored in DECISION_CURRENCIES else "active"
    if repo_wide:
        return "active"
    if not has_scope:
        return "uncheckable"
    if artifacts_gone:
        return "stale"
    if rule_check == RULE_HOLDS:
        return "active"
    if rule_check == RULE_DRIFTED or staleness >= NEEDS_REVIEW_STALENESS:
        return "needs_review"
    return "active"


@dataclass(frozen=True, slots=True)
class AcceptanceRequirement:
    """The evidence an acceptance has to carry to be storable."""

    reason: str
    scope: Sequence[str]
    evidence: Sequence[str]
    accepter: str = ""
    artifact: str = ""
    #: The accepter wrote the record rather than reviewing something a machine
    #: inferred. Then the entry itself is the provenance, and demanding a
    #: separate reference would make manual capture impossible.
    self_authored: bool = False
    #: What was chosen. ``None`` when the action grants nothing new, so a
    #: record with no text can still be withdrawn or carried over by an import.
    #: A self-authored record needs it too: a title names the choice, it does
    #: not state it.
    decision: str | None = None


#: Named because the review row's ``scope_unresolved`` flag is this exact
#: verdict, and re-deriving it would be a second opinion about scope.
NO_SCOPE_BLOCKER = "no scope: name the files or modules it governs"

NO_DECISION_BLOCKER = "no decision text: state what was chosen"
NO_ACCEPTANCE_IDENTITY_BLOCKER = "no accepter or tracked-artifact identity"


def acceptance_blockers(req: AcceptanceRequirement) -> list[str]:
    """Return the reasons *req* cannot become an acceptance, empty if it can.

    Reason, scope, evidence and identity are the checks the
    ``decision_acceptances`` CHECK constraints enforce, stated once in prose so
    a caller can explain a refusal instead of surfacing an IntegrityError. The
    decision-text check is enforced here only: a fresh grant of a mined record
    needs it, because one that never says what was chosen binds nobody to it,
    whether it was mined or typed.
    """
    blockers: list[str] = []
    if req.decision is not None and not req.decision.strip():
        blockers.append(NO_DECISION_BLOCKER)
    if not req.reason.strip():
        blockers.append(NO_RATIONALE_BLOCKER)
    if not [s for s in req.scope if s and s.strip()]:
        blockers.append(NO_SCOPE_BLOCKER)
    if not req.self_authored and not [e for e in req.evidence if e and e.strip()]:
        blockers.append(NO_EVIDENCE_BLOCKER)
    if not req.accepter.strip() and not req.artifact.strip():
        blockers.append(NO_ACCEPTANCE_IDENTITY_BLOCKER)
    return blockers


# The readers below take a mapping keyed ``affected_files``, ``affected_modules``,
# ``kind``, ``rationale``, ``context``, ``decision``, ``source``, ``evidence_commits``,
# ``evidence_file``; list fields may be stored JSON text. ORM rows go through
# ``crud.authority.decision_fields``.


def _str_list(value: Any) -> list[str]:
    if isinstance(value, str):
        try:
            parsed = json.loads(value or "[]")
        except (TypeError, ValueError):
            return []
        return [str(v) for v in parsed] if isinstance(parsed, list) else []
    return [str(v) for v in (value or [])]


def _non_blank(values: list[str]) -> list[str]:
    return [v for v in values if v and v.strip()]


def _first_non_blank(*values: str | None) -> str:
    return next((v for v in values if v and v.strip()), "")


def named_scope(rec: Mapping[str, Any]) -> list[str]:
    """The files or modules *rec* actually names, blanks dropped."""
    # Blank entries fall through to the modules rather than short-circuiting on
    # them, so this agrees with the TypeScript mirror about a whitespace path.
    return _non_blank(_str_list(rec.get("affected_files"))) or _non_blank(
        _str_list(rec.get("affected_modules"))
    )


def is_repo_wide(rec: Mapping[str, Any]) -> bool:
    """Whether *rec* governs the repository as a whole rather than part of it.

    Both halves are needed. An agreement that names files has been given a real
    scope by something, and the ordinary rules apply to it: the noun says the
    record is *allowed* to name nothing, not that anything it does name should
    be ignored. Keying this off the kind alone would take a record with real
    files out of staleness checking for good, and the classifier is a regex
    with a measured false-positive rate.
    """
    return rec.get("kind") == AGREEMENT_KIND and not named_scope(rec)


def record_scope(rec: Mapping[str, Any]) -> list[str]:
    """What *rec* claims to govern, for every reader of the contract.

    An agreement naming no file governs the repository rather than part of it,
    so it reports that scope instead of an empty one. The acceptance contract,
    the review flag and the currency all read this, and those three disagreeing
    about what an agreement governs is the failure this exists to prevent.
    """
    return named_scope(rec) or (
        [AGREEMENT_SCOPE] if rec.get("kind") == AGREEMENT_KIND else []
    )


def record_evidence(rec: Mapping[str, Any]) -> list[str]:
    """The evidence references *rec* already carries."""
    evidence = _str_list(rec.get("evidence_commits"))
    if rec.get("evidence_file"):
        evidence.append(rec["evidence_file"])
    return evidence


def requirement(
    rec: Mapping[str, Any],
    *,
    reason: str = "",
    scope: list[str] | None = None,
    evidence: list[str] | None = None,
    accepter: str = "",
    artifact: str = "",
    grant: bool = False,
) -> AcceptanceRequirement:
    """What the acceptance contract would be asked to take for *rec*.

    *grant* asks for the decision text too: it is what a new acceptance binds.
    """
    # A record somebody typed is its own provenance: the accepter did not read
    # an inference, they wrote the claim. Everything mined from a transcript, a
    # commit or a document still has to say what it rests on.
    self_authored = rec.get("source") == "cli" and bool(accepter.strip())
    resolved_evidence = evidence if evidence is not None else record_evidence(rec)
    if not resolved_evidence and self_authored:
        resolved_evidence = [f"accepted by {accepter}"]
    # The why comes from `rationale` or `context` ("what forced this decision?"),
    # never from `decision`, which is the what.
    return AcceptanceRequirement(
        reason=_first_non_blank(reason, rec.get("rationale"), rec.get("context")),
        scope=scope if scope is not None else record_scope(rec),
        evidence=resolved_evidence,
        accepter=accepter,
        artifact=artifact,
        self_authored=self_authored,
        decision=(rec.get("decision") or "") if grant else None,
    )


def record_blockers(rec: Mapping[str, Any]) -> list[str]:
    """Why the contract would refuse *rec* as it stands, empty if it would not.

    The accepter and artifact are what a reviewer supplies at the moment they
    act, so this asks with an identity in hand: what is left is what a person
    has to go and fill in first.
    """
    return acceptance_blockers(requirement(rec, accepter="reviewer", grant=True))


#: How the pre-split ``decision_records.status`` column maps onto currency, and
#: back. The column survives as a denormalized projection so unmigrated readers
#: keep working; the acceptance row is the authority.
_LEGACY_TO_CURRENCY: dict[str, str] = {
    "active": "active",
    "deprecated": "dismissed",
    "superseded": "superseded",
    "dismissed": "dismissed",
}

_CURRENCY_TO_LEGACY: dict[str, str] = {
    "active": "active",
    "needs_review": "active",
    "uncheckable": "active",
    "stale": "active",
    "superseded": "superseded",
    "dismissed": "deprecated",
}


def currency_for_legacy_status(status: str) -> str | None:
    """Currency for a legacy status, or ``None`` if it is not a decision at all."""
    return _LEGACY_TO_CURRENCY.get(status)


def legacy_status_for_currency(currency: str) -> str:
    """The ``decision_records.status`` value that projects *currency*."""
    return _CURRENCY_TO_LEGACY.get(currency, "active")
