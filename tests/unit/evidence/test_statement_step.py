"""A statement row's next step: a per-item statement a loop sends, and silence elsewhere."""

from __future__ import annotations

import pytest

from repowise.core.evidence.statement_step import (
    MIN_CALLS,
    PER_ITEM,
    StatementFacts,
    statement_step,
)

_UPDATE = (
    'WITH pgrst_source AS (UPDATE "public"."secret_findings" SET "state" = "pgrst_body"."state"'
)
_INSERT = (
    'WITH pgrst_source AS (INSERT INTO "public"."signal_rows"("a", "b") SELECT "pgrst_body"."a"'
)
_SELECT = 'SELECT "id", "name" FROM "public"."repos" WHERE "id" = $1'
_DELETE = 'DELETE FROM "public"."tokens" WHERE "id" = $1'
_RPC = 'WITH pgrst_source AS (SELECT "pgrst_call".* FROM "public"."bands"() pgrst_call) SELECT $1'

LOOP = {"kind": "io_in_loop", "line_start": 40, "line_end": 40}


def _facts(
    text: str = _UPDATE,
    *,
    calls: int = 500,
    ms: float = 250.0,
    line: int | None = 40,
    batched: bool | None = False,
) -> StatementFacts:
    return StatementFacts(calls, ms, text, line, batched)  # fmt: skip


def _step(statements, loops=(LOOP,)):
    return statement_step(statements, loops, "prod db", "production")


def test_a_per_item_update_in_a_loop_names_one_statement_for_all_items() -> None:
    step = _step([_facts()])
    assert step is not None and step.rule == PER_ITEM
    assert step.why == (
        "its update on secret_findings at line 40 runs once per item of a loop: "
        "500 calls in the window, 0.5 ms each"
    )
    assert step.next.startswith("N+1: send one update for all items")
    assert "update-only" in step.next and "upsert" not in step.next
    assert (step.callee, step.share, step.static) == ("update secret_findings", 1.0, "io_in_loop")
    assert step.verify == "compare this row in the next prod db window"


@pytest.mark.parametrize(
    ("text", "words"),
    [
        (_INSERT, "collect the rows and send one insert with the list"),
        (_SELECT, "load the rows for all items in one query before the loop"),
        (_DELETE, "send one delete for all items"),
    ],
)
def test_each_verb_says_its_own_batch(text: str, words: str) -> None:
    step = _step([_facts(text)])
    assert step is not None and words in step.next


def test_a_nested_loop_finding_spanning_the_line_counts() -> None:
    nested = {"kind": "nested_loop_with_io", "line_start": 38, "line_end": 42}
    step = _step([_facts()], [nested])
    assert step is not None and step.static == "nested_loop_with_io"


@pytest.mark.parametrize(
    "facts",
    [
        _facts(calls=MIN_CALLS - 1),  # too few calls to say it repeats
        _facts(batched=True),  # each call already carries a list: a chunked loop
        _facts(batched=None),  # stored before the shape was read: unknown
        _facts(line=None),  # the function holds several sites: which one is unknown
        _facts(line=41),  # the loop finding is on another line
        _facts(_RPC),  # a database function: what its body does is not this rule's
        _facts("SELECT"),  # text that reads as no statement
        _facts(ms=0.0),  # no time to rank
    ],
)
def test_silence_when_any_fact_is_missing(facts: StatementFacts) -> None:
    assert _step([facts]) is None


def test_silence_without_a_loop_finding() -> None:
    assert _step([_facts()], []) is None
    assert (
        _step([_facts()], [{"kind": "membership_test_in_loop", "line_start": 40, "line_end": 40}])
        is None
    )


def test_the_costliest_statement_must_hold_half_the_functions_time() -> None:
    other = _facts(_SELECT, ms=260.0, line=None, batched=True)
    assert _step([_facts(ms=250.0), other]) is None
    step = _step([_facts(ms=250.0), _facts(_SELECT, ms=240.0, line=None, batched=True)])
    assert step is not None and step.share == pytest.approx(250 / 490)


def test_two_statements_tied_for_costliest_say_nothing() -> None:
    tie = _facts(_SELECT, ms=250.0, line=None, batched=True)
    assert _step([_facts(ms=250.0), tie]) is None
