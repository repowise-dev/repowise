"""The next step for a production statement row: one pure rule, precision first.

A statement row (``crud.measured_costs``'s ``statements`` group) is one function
and the statements it sends in a production window. :func:`statement_step` reads
the function's costliest statement and names a step only when the window and
the code agree that it is an N+1: the statement is the one site in the function
that sends it (``evidence_statement_stats.site_line``), that line sits in an open
``io_in_loop`` or ``nested_loop_with_io`` finding with a database boundary, one
call names one item (``batched`` False: no row list, ``IN``, ``= ANY`` or
multi-row ``VALUES``), and the window counted at least :data:`MIN_CALLS` calls.

Silence everywhere else. Measured on a labelled prod snapshot (118 statements,
two labellers), a slow statement alone does not say what to do: a mean of 20 ms
or more over 100 or more calls was as often a chunked delete, a page of a large
table or a background copy as a missing index, and the time inside a database
function as often inherent as fixable, so neither reads into a step. A
PostgREST statement's ``rows`` is its one response row per call, so rows per
call says nothing about over-fetching there.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any, NamedTuple

from .next_step import DOMINANT, NextStep, verify_command
from .statement_join import statement_shape

#: The rule a step from :func:`statement_step` carries.
PER_ITEM = "statement_per_item"
#: Calls the window must count before a loop around the site reads as an N+1.
MIN_CALLS = 100
#: Static findings whose loop sends the statement once per item.
LOOP_KINDS = frozenset({"io_in_loop", "nested_loop_with_io"})


class StatementFacts(NamedTuple):
    """One statement a function sends, as its run stored it."""

    calls: int
    total_ms: float | None
    #: The stored text, cut short and masked (``format_v1.statement_text``).
    query_text: str | None
    site_line: int | None
    batched: bool | None


def statement_step(
    statements: Sequence[StatementFacts],
    loops: Iterable[Mapping[str, Any]],
    workload_name: str | None,
    workload_class: str | None,
) -> NextStep | None:
    """The step for one function's statements in one window, or None.

    *loops* are the open loop findings in the function's file
    (``{"kind", "line_start", "line_end"}``, a database boundary each).
    """
    picked = _per_item(statements)
    if picked is None:
        return None
    top, share = picked
    loop = _loop_at(loops, top.site_line)
    shape = statement_shape(top.query_text)
    if loop is None or shape is None or shape.verb not in _NEXT:
        return None
    mean = (top.total_ms or 0.0) / top.calls
    return NextStep(
        rule=PER_ITEM,
        why=(
            f"its {shape.verb} on {shape.name} at line {top.site_line} runs once per item of a loop: "
            f"{top.calls:,} calls in the window, {mean:.3g} ms each"
        ),
        next=f"N+1: {_NEXT[shape.verb]}",
        verify=verify_command(workload_name, workload_class),
        callee=f"{shape.verb} {shape.name}",
        share=share,
        static=str(loop["kind"]),
    )


def _per_item(statements: Sequence[StatementFacts]) -> tuple[StatementFacts, float] | None:
    """The costliest statement and its share of the function's statement time,
    when it dominates, repeats and names one item from one known site."""
    led = _dominant(statements)
    if led is None:
        return None
    top, share = led
    if top.calls < MIN_CALLS or top.batched is not False or top.site_line is None:
        return None
    return top, share


def _dominant(statements: Sequence[StatementFacts]) -> tuple[StatementFacts, float] | None:
    """The one costliest statement with its share, when it holds
    :data:`DOMINANT` of the time; a tie for costliest names none."""
    costs = [s.total_ms or 0.0 for s in statements]
    whole = sum(costs)
    if whole <= 0:
        return None
    top = max(costs)
    if costs.count(top) > 1 or top / whole < DOMINANT:
        return None
    return statements[costs.index(top)], top / whole


def _loop_at(loops: Iterable[Mapping[str, Any]], line: int | None) -> Mapping[str, Any] | None:
    """The loop finding whose lines hold *line*, if any."""
    if line is None:
        return None
    return next(
        (
            f
            for f in loops
            if f.get("kind") in LOOP_KINDS
            and (f.get("line_start") or 0) <= line <= (f.get("line_end") or 0)
        ),
        None,
    )


_NEXT = {
    "select": "load the rows for all items in one query before the loop (an in_ filter on their keys)",
    "insert": "collect the rows and send one insert with the list",
    "update": (
        "send one update for all items (an in_ filter on their ids) when they get the same "
        "values; when the values differ, one UPDATE ... FROM a list of (id, values) keeps it "
        "update-only"
    ),
    "delete": "send one delete for all items (an in_ filter on their ids)",
}


__all__ = ["LOOP_KINDS", "MIN_CALLS", "PER_ITEM", "StatementFacts", "statement_step"]
