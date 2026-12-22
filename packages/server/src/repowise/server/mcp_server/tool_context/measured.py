"""get_context's ``measured`` line: what a stored profile run measured here.

One short string on a symbol or file card, only when ``symbol_hotness`` has
a row for the symbol (or for a function in the file). No row means no
evidence, and then the key is absent: unknown is never written as cold.

The line always names its basis (workload class and name), the function's
self time (the cost it is ranked by: built-ins and libraries it called
included, waits excluded) with its interval when the run counted samples, how
much of the run went to repo code itself, and the age; ``ordering only`` for a
deterministic tracer. A ``unit_test`` run
reads "in tests". A ``production`` run also names the window it covers and
what was deployed (``evidence.status.window_claim``): ``in production "api"
over 2026-10-30 to 2026-11-26, deployed 1a2b3c4d5e6f``. Only production rows
cost that read; every other line is as it was. The ``lead_candidate`` tier is not worded as a claim until
its thresholds are calibrated: it reads as ranked.

Stale evidence (the body changed since the run) is flagged, never ranked: the
line says the measurement predates the body, so the agent knows to measure
again rather than trust an old rank. The line reads each workload's newest run:
a function that run no longer measures reads ``dropped: the newest run in
entry_point "cli build" does not measure it; an earlier one did (12% self+libraries,
9-15%), 8d old``, never the earlier run's rank.

A function's line then adds what its action row (``evidence.action_row``)
holds: ``why:`` when its next step fired on what the run measured inside it,
and ``driven by:`` with up to three production callers the run measured, each
with the share of the function's time it drove. Each part only with its data,
and never on a file's line or a stale one.
"""

from __future__ import annotations

import logging
from collections.abc import Collection, Mapping, Sequence
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Any

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from repowise.core.evidence.action_row import action_row, row_step, row_why_drivers
from repowise.core.evidence.hotness import SUPERSEDED
from repowise.core.evidence.next_step import STEP_CLASSES
from repowise.core.evidence.payloads import json_list
from repowise.core.ingestion.symbol_identity import file_of_symbol
from repowise.core.persistence.crud import (
    driven_through,
    hotness_for_symbols,
    measured_callers,
    production_window_claims,
    step_findings,
)
from repowise.core.utc import as_utc

_log = logging.getLogger("repowise.mcp.context")

#: Where a card's measured target waits between the card and the batched read.
#: Popped by :func:`attach_measured`, so it never reaches a response.
MEASURED_TARGET = "_measured_target"

#: Functions a file card's line names; the rest are counted.
MAX_NAMED_IN_FILE = 3

_RANKED = ("ranked", "lead_candidate")

_NOT_FRESH = ("stale", SUPERSEDED)

#: No production window known: every line reads as it did before windows.
_NO_WINDOWS: Mapping[str, str] = MappingProxyType({})


def mark_measured_target(
    data: dict[str, Any], target_type: str, file_path: str | None, symbol_id: str | None
) -> None:
    """Record what a symbol or file card's ``measured`` line would read."""
    if target_type == "symbol" and symbol_id:
        data[MEASURED_TARGET] = ("symbol", symbol_id)
    elif target_type == "file" and file_path:
        # Symbol ids carry forward slashes, whatever the caller typed.
        data[MEASURED_TARGET] = ("file", file_path.replace("\\", "/"))


async def attach_measured(
    session: AsyncSession,
    repository_id: str,
    cards: dict[str, dict[str, Any]],
    *,
    now: datetime | None = None,
) -> None:
    """Give each marked card its ``measured`` line, in one keyed read for the call.

    Best effort: a store without the table, or a failed read, leaves every
    card as it would be with no evidence. No savepoint: it would cost two
    statements on every call, so the caller runs this as the session's last
    read, where a failed statement cannot touch another read.
    """
    wanted = {
        name: card.pop(MEASURED_TARGET) for name, card in cards.items() if MEASURED_TARGET in card
    }
    if not wanted:
        return
    symbols = {key for kind, key in wanted.values() if kind == "symbol"}
    files = {key for kind, key in wanted.values() if kind == "file"}
    try:
        # Last read of the call on purpose: with no savepoint, a failed read
        # here must not affect any other read.
        rows = await hotness_for_symbols(session, repository_id, symbols, files=files)
    except SQLAlchemyError:
        # A store older than the table reads as no evidence; so does a failed read.
        _log.debug("get_context: measured read failed", exc_info=True)
        return
    if not rows:
        return
    now = now or datetime.now(UTC)
    extra = await _why_and_drivers(
        session,
        repository_id,
        [rows[k] for kind, k in wanted.values() if kind == "symbol" and k in rows],
    )
    windows = await _windows(session, repository_id, rows.values())
    for name, (kind, key) in wanted.items():
        line = _line_for(kind, key, rows, now, extra, windows)
        if line:
            cards[name]["measured"] = line


async def _why_and_drivers(
    session: AsyncSession, repository_id: str, rows: list[Any]
) -> dict[str, list[str]]:
    """``{symbol id: [why, driven by]}`` from each fresh row's action row,
    reading only for rows whose run measured inside or calling the function.

    Best effort like the line itself: any failure (a failed read, a stored
    finding or row that does not parse) leaves every line without them. The
    reads run after the line's own, as the call's last; a failed statement
    here leaves the session unusable for any read added after this one.
    """
    fresh = [r for r in rows if r.freshness not in _NOT_FRESH and (r.inside_json or r.drivers_json)]
    if not fresh:
        return {}
    try:
        # A step reads static findings only for a class it can fire on.
        findings = await step_findings(
            session,
            repository_id,
            [r for r in fresh if r.inside_json and r.workload_class in STEP_CLASSES],
        )
        constructs: dict[str, set[str]] = {}
        callers = await measured_callers(session, repository_id, fresh, constructs)
        through = await driven_through(
            session, repository_id, {(r.run_id, r.symbol_id) for r in fresh if r.run_id}
        )
        held = {
            r.symbol_id: _why_drivers_of(
                r,
                findings,
                callers,
                through.get((r.run_id, r.symbol_id)),
                constructs.get(r.symbol_id, ()),
            )
            for r in fresh
        }
    except Exception:  # Optional parts: the measured line stands without them.
        _log.debug("get_context: measured why/drivers failed", exc_info=True)
        return {}
    return {sid: parts for sid, parts in held.items() if parts}


async def _windows(session: AsyncSession, repository_id: str, rows: Any) -> dict[str, str]:
    """``{run id: window claim}`` for the production rows' runs; no read for
    any other row, so a line without one costs and reads as before.

    Best effort, and the call's last read: a failure leaves every line
    without its window.
    """
    run_ids = {r.run_id for r in rows if r.workload_class == "production" and r.run_id}
    if not run_ids:
        return {}
    try:
        return await production_window_claims(session, repository_id, run_ids)
    except Exception:  # Optional part: a failed read or a stored time that does not parse.
        _log.debug("get_context: production window read failed", exc_info=True)
        return {}


def _why_drivers_of(
    r: Any,
    findings: list[dict[str, Any]],
    callers: dict[str, list[str]],
    through: dict[str, dict[str, Any]] | None = None,
    constructors: Collection[str] = (),
) -> list[str]:
    step = row_step(
        r.symbol_id,
        json_list(r.inside_json),
        json_list(r.drivers_json),
        r.workload_name,
        r.workload_class,
        findings,
        run_id=r.run_id,
    )
    row = action_row(
        r,
        workload_name=r.workload_name,
        workload_class=r.workload_class,
        next_step=step,
        callers=callers.get(r.symbol_id, ()),
        drivers_json=r.drivers_json,
        driven_through=through,
        constructors=constructors,
        inside_json=r.inside_json,
    )
    return row_why_drivers(row.as_dict())


def _line_for(
    kind: str,
    key: str,
    rows: dict[str, Any],
    now: datetime,
    extra: dict[str, list[str]],
    windows: Mapping[str, str],
) -> str | None:
    if kind == "symbol":
        return symbol_line(rows[key], now, extra.get(key, ()), windows) if key in rows else None
    return file_line([r for sid, r in rows.items() if file_of_symbol(sid) == key], now, windows)


def symbol_line(
    row: Any, now: datetime, extra: Sequence[str] = (), windows: Mapping[str, str] = _NO_WINDOWS
) -> str:
    """One symbol's line, e.g. ``rank 3 of repo code in entry_point "cli build"
    (12% self+libraries, 9-15%; repo code itself 40%), 2d old``, then *extra* (its
    ``why:`` and ``driven by:``), each after ``; ``. *windows* holds the
    production runs' window claims (:func:`_basis`)."""
    if row.freshness == SUPERSEDED:
        # The row's run is the earlier one: its window and deploy are not the newest run's.
        share = _share(row)
        earlier = f"an earlier one did ({share})" if share else "an earlier one did"
        return f"dropped: the newest run {_basis(row)} does not measure it; {earlier}, {_age(row, now)}"
    basis = _basis(row, windows)
    if row.freshness == "stale":
        return f"stale: measured {basis} before the body changed, {_age(row, now)}"
    details = "; ".join(d for d in (_share(row), _repo_self(row)) if d)
    paren = f" ({details})" if details else ""
    line = f"{_place(row)} {basis}{paren}, {_age(row, now)}{_earlier(row)}"
    return "; ".join((line, *extra))


def file_line(
    rows: list[Any], now: datetime, windows: Mapping[str, str] = _NO_WINDOWS
) -> str | None:
    """A file's line: the basis once, then up to :data:`MAX_NAMED_IN_FILE` of
    its functions from that run, strongest first; the rest are counted."""
    if not rows:
        return None
    fresh = sorted((r for r in rows if r.freshness not in _NOT_FRESH), key=_strongest)
    dropped = sum(r.freshness == SUPERSEDED for r in rows)
    if not fresh:
        return _unranked_file(len(rows) - dropped, dropped)
    lead = fresh[0]
    in_lead = [r for r in fresh if r.run_id == lead.run_id]
    named = in_lead[:MAX_NAMED_IN_FILE]
    items = "; ".join(_file_item(r) for r in named)
    repo_self = _repo_self(lead)
    paren = f" ({repo_self})" if repo_self else ""
    line = f"{_basis(lead, windows)}{paren}, {_age(lead, now)}{_earlier(lead)}: {items}"
    # Counted apart, so nothing from another run reads as measured in this one.
    for count, label in (
        (len(in_lead) - len(named), "more measured"),
        (len(fresh) - len(in_lead), "in other runs"),
        (len(rows) - len(fresh) - dropped, "stale"),
        (dropped, "dropped from newer runs"),
    ):
        if count:
            line += f"; {count} {label}"
    return line


def _unranked_file(stale: int, dropped: int) -> str:
    """A file none of whose measured functions is fresh: what each count is."""
    parts = []
    if stale == 1:
        parts.append("stale: 1 function measured before its body changed")
    elif stale:
        parts.append(f"stale: {stale} functions measured before their bodies changed")
    if dropped:
        noun = "function" if dropped == 1 else "functions"
        parts.append(f"dropped: {dropped} {noun} the newest runs do not measure")
    return "; ".join(parts)


def _strongest(row: Any) -> tuple[Any, ...]:
    return (
        row.tier not in _RANKED,
        row.rank if row.rank is not None else float("inf"),
        row.symbol_id,
    )


def _file_item(row: Any) -> str:
    name = row.symbol_id.split("::", 1)[-1]
    share = _share(row)
    place = f"rank {row.rank}" if row.tier in _RANKED and row.rank else "not ranked"
    return f"{name} {place}" + (f" ({share})" if share else "")


def _place(row: Any) -> str:
    if row.tier in _RANKED and row.rank:
        return f"rank {row.rank} of repo code"
    if row.samples is not None:
        return f"measured, not ranked ({row.samples} samples)"
    return "measured, not ranked"


def _basis(row: Any, windows: Mapping[str, str] = _NO_WINDOWS) -> str:
    name = row.workload_name or "unnamed"
    if row.workload_class == "unit_test":
        return f'in tests "{name}"'
    if not row.workload_class:
        return f'in "{name}"'
    basis = f'in {row.workload_class} "{name}"'
    claim = windows.get(row.run_id) if row.workload_class == "production" else None
    if claim:
        # "in production over <window>, deployed <sha>": the workload goes after its class.
        rest = claim.removeprefix("in production")
        return f"{basis}{rest}" if rest != claim else f"{basis}, {claim}"
    return basis


def _share(row: Any) -> str | None:
    """The wait share or self share with its interval. A tracer gives neither."""
    if row.ordering_only:
        return "ordering only"
    if (waits := getattr(row, "own_wait_share", None)) is not None:
        return f"waits {_pct(waits)}"
    if row.self_share is not None and row.share_low is not None and row.share_high is not None:
        return f"{_pct(row.self_share)} self+libraries, {_low(row.share_low)}-{_pct(row.share_high)}"
    if row.self_share is not None:
        return f"{_pct(row.self_share)} self+libraries"
    return None


def _repo_self(row: Any) -> str | None:
    """How much of the run went to repo code itself; absent for a run stored without it."""
    if row.repo_self_share is None:
        return None
    return f"repo code itself {_pct(row.repo_self_share)}"


def _age(row: Any, now: datetime) -> str:
    at = as_utc(row.measured_at)
    if at is None:
        return "age unknown"
    return f"{max(0, (now - at).days)}d old"


def _earlier(row: Any) -> str:
    return ", earlier commit, same body" if row.freshness == "body_unchanged" else ""


def _low(value: float) -> str:
    """An interval's lower end without its sign, never rounded up past the estimate."""
    # Rounded first: 0.57 * 100 is 56.99999999999999 in binary floating point.
    return str(int(round(value * 100, 6)))


def _pct(value: float) -> str:
    pct = value * 100
    if 0 < pct < 1:
        return "<1%"
    return f"{round(pct)}%"
