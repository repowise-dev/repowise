"""A speed question's ``get_answer`` reply leads with what stored runs measured.

With ranked runtime evidence, a question about what is slow, what to make
faster or where time goes carries the rows ``get_health(include=["performance"])``
ranks, keyed or keyless. Any other question, or the same question without
evidence, gets the reply it always did.
"""

from __future__ import annotations

import json

import pytest

from repowise.server.mcp_server.tool_answer.measured import MEASURED_ANSWER_ROWS, wants_measured
from tests.unit.server.mcp import test_health_measured_costs as _costs
from tests.unit.server.mcp.test_health_measured_costs import LOGIN, SHARED, _hot, _seed

#: Five callers behind one shared helper, materialized into the queue.
materialized = _costs.materialized

SPEED = "Why is login slow, and where are its hot loops?"
OTHER = "How does login check the password?"


@pytest.mark.parametrize(
    "question",
    [
        "How does compiler.py compile the raw input into the wiki output, and what are its hot loops?",
        "Why is the build_graph step slow on large inputs?",
        "Where does this workload spend most of its CPU time?",
        "How can I make the parser faster?",
        "What is the bottleneck when indexing a big repository?",
        "How do I speed the export up?",
        "Is there a performance regression in the tokenizer?",
        "Why does status take so long on a large index?",
    ],
)
def test_speed_questions_route(question):
    assert wants_measured(question)


@pytest.mark.parametrize(
    "question",
    [
        "How does compiler.py process input directories and produce the output?",
        "Which files are hotspots by churn in the last 90 days?",
        "What does the performance score in get_health mean?",
        "Where is slow_query_log configured?",
        "How does fast-forward merge detection work?",
        "Where is the user profile page rendered?",
        "How does the optimizer pass fold constants?",
        "Where is the hot_path_sync_io finding produced, and how do hot-path proxies rank?",
        "How does faster-whisper get loaded, and where is slow-start configured?",
        "",
    ],
)
def test_other_questions_do_not_route(question):
    assert not wants_measured(question)


async def _ask(question: str, **kw) -> dict:
    from repowise.server.mcp_server import get_answer

    result = await get_answer(question=question, **kw)
    result.get("_meta", {}).pop("timing_ms", None)
    return result


@pytest.mark.asyncio
async def test_a_speed_question_leads_with_the_measured_rows(setup_mcp, session, materialized):
    rows = [_hot(LOGIN, self_share=0.6)]
    rows += [_hot(f"src/app.py::f{i}", rank=i + 2) for i in range(3)]
    # A unit-test run never leads, as on get_health.
    rows += [_hot("src/app.py::t", run="r3", rank=1)]
    await _seed(session, materialized, rows)

    reply = await _ask(SPEED)
    block = reply["measured"]
    assert len(block["rows"]) == MEASURED_ANSWER_ROWS
    # One run names its workload once, on the run.
    assert block["rows"][0] == {"symbol_id": LOGIN, "share": 0.6}
    assert "src/app.py::t" not in json.dumps(block)
    # The run once, with how to verify a fix.
    (run,) = block["runs"]
    assert run["workload"] == "w-r1"
    assert run["verify"].startswith("repowise perf measure --save before")
    assert block["more"] == 'get_health(include=["performance"])'
    # Led by name and share, and placed right after the answer.
    assert reply["answer"].startswith(
        f"Measured by stored runtime evidence: `{LOGIN}` 60%, `src/app.py::f0` 10%, "
        "`src/app.py::f1` 10% of `w-r1` (rows in `measured`). "
    )
    keys = list(reply)
    assert keys.index("measured") == keys.index("answer") + 1


@pytest.mark.asyncio
async def test_other_questions_and_unmeasured_repos_do_not_move(setup_mcp, session, materialized):
    before_speed = await _ask(SPEED + " (no evidence yet)")
    assert "measured" not in before_speed
    assert not before_speed["answer"].startswith("Measured")

    await _seed(session, materialized, [_hot(LOGIN)])
    other = await _ask(OTHER)
    assert "measured" not in other
    assert not other["answer"].startswith("Measured")


@pytest.mark.asyncio
async def test_rows_from_two_runs_name_their_workload(setup_mcp, session, materialized):
    await _seed(session, materialized, [_hot(LOGIN, run="r2"), _hot(SHARED, rank=2)])

    reply = await _ask(SPEED)
    assert [(r["symbol_id"], r["workload"]) for r in reply["measured"]["rows"]] == [
        (LOGIN, "w-r2"),
        (SHARED, "w-r1"),
    ]
    assert [run["workload"] for run in reply["measured"]["runs"]] == ["w-r2", "w-r1"]
    assert f"`{LOGIN}` 10% of `w-r2`, `{SHARED}` 10% of `w-r1` (rows" in reply["answer"]


@pytest.mark.asyncio
async def test_scope_keeps_its_own_rows(setup_mcp, session, materialized):
    await _seed(session, materialized, [_hot(SHARED), _hot(LOGIN, rank=2)])

    scoped = await _ask(SPEED, scope="src/auth")
    assert [r["symbol_id"] for r in scoped["measured"]["rows"]] == [LOGIN]

    elsewhere = await _ask(SPEED, scope="src/auth/missing_dir")
    assert "measured" not in elsewhere

    # "." is unscoped, as get_answer reads it.
    whole = await _ask(SPEED, scope=".")
    assert [r["symbol_id"] for r in whole["measured"]["rows"]] == [SHARED, LOGIN]


@pytest.mark.asyncio
async def test_an_origin_reply_keeps_its_own_answer():
    from repowise.server.mcp_server.tool_answer.measured import attach_measured

    payload = {"answer": "abc123 added it.", "grounding": "git_history"}
    await attach_measured(payload, None, "Which commit made login slower?", None)
    assert payload == {"answer": "abc123 added it.", "grounding": "git_history"}


def test_a_speed_answer_leads_only_with_rows_it_can_show():
    from repowise.core.evidence.payloads import view_leads

    assert not view_leads(None)
    assert not view_leads({"measured_in_tests": {"rows": [{}]}, "benchmarks": {"rows": [{}]}})
    assert view_leads({"routes": {"rows": [{}]}})
