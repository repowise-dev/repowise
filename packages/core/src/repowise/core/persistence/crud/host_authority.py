"""Decision authority a host supplies in place of the store's own log.

A host that keeps people's decision actions in its own database serves the
engine over a published store whose ``decision_acceptances`` predates them.
Inside :func:`using_authority` every authority read takes the host's log
instead of the stored table: the acceptance join, pins, grant times and recent
decisions all read :func:`acceptances`. The records' legacy ``status`` column
is projected from the same log, the way the engine's own writers keep it in
step: a record loaded through the ORM carries the projected value, and SQL
that filters on status uses :func:`record_status`.

The host's log replaces the stored one for the block, it does not merge with
it: a decision the host has no row for is a candidate, as it would be in a
store whose log the host wrote.

A grant the store has not seen also re-reads the record the way the engine's
grant does (staleness counted from the grant, the rule verdict cleared): build
the authority with :meth:`DecisionAuthority.build` to get that, since it reads
the store's git rows.

The store's decision graph links are not re-synced: a record the host
withdrew is dropped from link lookups, but one the store withdrew and the host
re-accepted has no links to be found through until the next index.

The block is meant to hold the sessions it reads through, as each tool call
opens its own: a record loaded before the block keeps the stored values, and
one loaded inside keeps the projected ones after it.

Nothing injected, nothing changes: :func:`acceptances` is the mapped class and
:func:`record_status` the stored column, so every query compiles as before.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from functools import cached_property
from typing import TYPE_CHECKING, Any

from sqlalchemy import String, cast, event, false, func, null, select, values
from sqlalchemy.orm import aliased
from sqlalchemy.orm.attributes import set_committed_value
from sqlalchemy.sql import column

from repowise.core.analysis.decisions.lifecycle import (
    GRANTING_ACTIONS,
    MARK_ACTIONS,
    legacy_status_for_currency,
)

from ..models import DecisionAcceptance, DecisionRecord

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

__all__ = [
    "DecisionAuthority",
    "acceptances",
    "current_authority",
    "record_status",
    "regranted_fields",
    "using_authority",
]

_COLUMNS = tuple(DecisionAcceptance.__table__.columns)

#: Defaults for the columns a host row may leave out. ``id`` and
#: ``repository_id`` are filled from the row's place in the log instead.
_DEFAULTS: dict[str, Any] = {
    "action": "accepted",
    "currency": "active",
    "reason": "",
    "scope_json": "[]",
    "evidence_json": "[]",
    "accepter": "",
    "artifact": "",
    "accepter_kind": "",
    "accepter_session": "",
    "note": "",
    "created_at": None,
}

#: The record fields an engine grant rewrites (``rescore_decision_staleness``).
_RULE_CHECK_FIELDS = ("rule_check", "rule_check_basis", "rule_checked_commit")


@dataclass(frozen=True, eq=False)
class DecisionAuthority:
    """One repository's decision log, as the host holds it.

    *acceptances* are rows of the engine's ``decision_acceptances`` keyed by
    its column names (``decision_id`` and ``seq`` required; ``scope_json`` and
    ``evidence_json`` may be lists; ``created_at`` a datetime or ISO string),
    every action included, pin marks too, with ``decision_id`` already the
    live id. *dismissed* are candidates a reviewer tombstoned without
    accepting. Unknown keys are ignored. *regranted* holds, per decision id,
    the record fields a grant rewrote; :meth:`build` fills it.
    """

    repository_id: str
    acceptances: Sequence[Mapping[str, Any]] = ()
    dismissed: frozenset[str] = field(default_factory=frozenset)
    regranted: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)

    @classmethod
    async def build(
        cls,
        session: AsyncSession,
        repository_id: str,
        acceptances: Sequence[Mapping[str, Any]] = (),
        dismissed: frozenset[str] = frozenset(),
        *,
        granted_after: datetime | None = None,
    ) -> DecisionAuthority:
        """The authority, with each record re-read as of its latest reviewed grant.

        *session* reads the served store. *granted_after* is when the store
        was built: a grant at or before it is in the stored values already.
        """
        from .decision_staleness import _REVIEWING_KINDS, regranted_score

        authority = cls(repository_id, acceptances, dismissed)
        floor = _utc(granted_after) if granted_after is not None else None
        grants: dict[str, datetime] = {}
        for row in authority.rows:
            at = row["created_at"]
            if (
                row["action"] in GRANTING_ACTIONS
                and row["accepter_kind"] in _REVIEWING_KINDS
                and at is not None
                and (floor is None or at > floor)
            ):
                did = row["decision_id"]
                grants[did] = max(at, grants.get(did, at))
        if not grants:
            return authority
        records = await session.scalars(
            select(DecisionRecord).where(DecisionRecord.id.in_(sorted(grants)))
        )
        regranted: dict[str, dict[str, Any]] = {}
        for record in records:
            # Conventions write their own conformance share, as the engine's grant skips them.
            if not json.loads(record.affected_files_json or "[]") or record.source == "conventions":
                continue
            fields: dict[str, Any] = dict.fromkeys(_RULE_CHECK_FIELDS)
            score = await regranted_score(session, record, grants[record.id])
            if score is not None:
                fields["staleness_score"] = score
            regranted[record.id] = fields
        return replace(authority, regranted=regranted)

    @cached_property
    def rows(self) -> list[dict[str, Any]]:
        """Every log row with all the table's columns, as the store would hold it."""
        return [self._row(raw) for raw in self.acceptances]

    def _row(self, raw: Mapping[str, Any]) -> dict[str, Any]:
        row = {name: raw.get(name, default) for name, default in _DEFAULTS.items()}
        row["decision_id"] = str(raw["decision_id"])
        row["seq"] = int(raw["seq"])
        row["repository_id"] = self.repository_id
        # Namespaced so a host row never shares a primary key with a stored
        # row the session may already hold: the identity map would hand back
        # the stored instance in place of the host's.
        row["id"] = f"host:{raw.get('id') or row['decision_id'] + ':' + str(row['seq'])}"
        for key in ("scope_json", "evidence_json"):
            if not isinstance(row[key], str):
                row[key] = json.dumps(list(row[key] or []))
        if isinstance(row["created_at"], str):
            row["created_at"] = datetime.fromisoformat(row["created_at"].replace("Z", "+00:00"))
        if row["created_at"] is not None:
            row["created_at"] = _utc(row["created_at"])
        return row

    @cached_property
    def entity(self) -> Any:
        """The log as an ORM alias of ``DecisionAcceptance``, for any read to select from.

        The rows render as literals, not bound parameters, so a log of any
        size stays clear of SQLite's 32,766-parameter limit; each statement
        that reads authority carries the whole log, which is human-sized (a
        row exists only where somebody acted on a decision).
        """
        cte = _literal_cte(
            "host_decision_acceptances",
            [column(c.name, c.type) for c in _COLUMNS],
            [tuple(row[c.name] for c in _COLUMNS) for row in self.rows],
        )
        return aliased(DecisionAcceptance, cte, adapt_on_names=True)

    @cached_property
    def status_source(self) -> Any:
        """The projected statuses as a ``(decision_id, status)`` CTE."""
        return _literal_cte(
            "host_decision_status",
            [column("decision_id", String), column("status", String)],
            sorted(self.statuses.items()),
        )

    @cached_property
    def statuses(self) -> dict[str, str]:
        """The ``decision_records.status`` the engine's writers would have left, by id.

        A decision's current authority row projects its currency, as
        ``record_acceptance`` writes it; a dismissal writes ``dismissed`` over
        that, as ``dismiss_candidate`` does, whether the log says so with its
        ``dismissed`` action or the id is a dismissed candidate. Ids absent
        here keep the stored value.
        """
        current: dict[str, dict[str, Any]] = {}
        for row in self.rows:
            if row["action"] in MARK_ACTIONS:
                continue
            held = current.get(row["decision_id"])
            if held is None or row["seq"] > held["seq"]:
                current[row["decision_id"]] = row
        out = {
            did: "dismissed"
            if row["action"] == "dismissed"
            else legacy_status_for_currency(row["currency"])
            for did, row in current.items()
        }
        for did in self.dismissed:
            row = current.get(did)
            if row is None or row["currency"] == "dismissed":
                out[did] = "dismissed"
        return out


_authority: ContextVar[DecisionAuthority | None] = ContextVar(
    "repowise_decision_authority", default=None
)


@contextmanager
def using_authority(authority: DecisionAuthority | None) -> Iterator[None]:
    """Read decision authority from *authority* inside the block; ``None`` reads the store."""
    token = _authority.set(authority)
    try:
        yield
    finally:
        _authority.reset(token)


def current_authority() -> DecisionAuthority | None:
    """The authority this context reads, or ``None`` for the store's own log."""
    return _authority.get()


def acceptances() -> Any:
    """What an authority read selects from: the stored table, or the host's log."""
    authority = _authority.get()
    return DecisionAcceptance if authority is None else authority.entity


def record_status() -> Any:
    """``DecisionRecord.status`` for a SQL filter, projected from the host's log when one is set."""
    authority = _authority.get()
    if authority is None or not authority.statuses:
        return DecisionRecord.status
    s = authority.status_source
    projected = select(s.c.status).where(s.c.decision_id == DecisionRecord.id).scalar_subquery()
    return func.coalesce(projected, DecisionRecord.status)


def regranted_fields(decision_id: str) -> Mapping[str, Any]:
    """The record fields a host grant rewrote for *decision_id*, empty when none did."""
    authority = _authority.get()
    return {} if authority is None else authority.regranted.get(decision_id, {})


def _project_record(target: DecisionRecord, *_args: Any) -> None:
    """Give a record loaded inside :func:`using_authority` what its host log projects."""
    authority = _authority.get()
    if authority is None:
        return
    fields = dict(authority.regranted.get(target.id, {}))
    status = authority.statuses.get(target.id)
    if status is not None:
        fields["status"] = status
    for name, value in fields.items():
        # Only a column this load or refresh filled: reading an unloaded one
        # would lazy-load, which an async session refuses.
        if name in target.__dict__ and target.__dict__[name] != value:
            # Committed, not set: the record must not read as dirty, since a
            # flush would write the host's projection into the store.
            set_committed_value(target, name, value)


def _utc(at: datetime) -> datetime:
    return at.replace(tzinfo=UTC) if at.tzinfo is None else at.astimezone(UTC)


def _literal_cte(name: str, cols: list[Any], rows: list[tuple[Any, ...]]) -> Any:
    """*rows* as a CTE named *name*; an empty one when there are none."""
    if rows:
        return values(*cols, name=name, literal_binds=True).data(rows).cte(name)
    empty = [cast(null(), c.type).label(c.name) for c in cols]
    return select(*empty).where(false()).cte(name)


event.listen(DecisionRecord, "load", _project_record)
event.listen(DecisionRecord, "refresh", _project_record)
