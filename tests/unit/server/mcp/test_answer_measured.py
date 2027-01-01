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
        "Where does the time go in the export?",
        "Where is latency added on the search endpoint?",
        "Which code paths in tests/agent/test_x.py are relevant for profiling?",
        "What did the profiled run of the importer spend its time on?",
        "How do I profile the indexer?",
        "What does the CPU profile say about the parser?",
        "What statements are expensive on the department page in production?",
        "Which queries take the most time in production?",
        "What are the most expensive SQL queries?",
        "Show me the costliest statements in the window.",
        "Which functions are the most expensive in the export?",
        "Which slow queries does the dashboard send?",
        "Which query takes the longest?",
        "Can we profile the admin user page?",
        "Should we profile the http client.",
        "Why is the wall-clock time of the export so high?",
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
        "Where is the slow query log configured?",
        "How does the throughput metric get reported?",
        "Where is the latency histogram recorded?",
        "Where is the profile picture uploaded?",
        "How does the user profile get saved?",
        "How does user profiling for ads work?",
        "How does the profiling module parse speedscope files?",
        "How is the AWS profile selected?",
        "How do I edit my profile?",
        "Where do we redirect to profile after login?",
        "How should I profile users for fraud detection?",
        "How do I enable profiling for the worker?",
        "How does the profiling middleware get registered?",
        "Which runtime profiles does the Docker build use?",
        "How do I profile the customer for fraud detection?",
        "Where is the CPU profile parser registered?",
        "How are query parameters parsed?",
        "Where is the search query built?",
        "Which queries does the importer send?",
        "Which LLM calls are the most expensive?",
        "Is it expensive to maintain two caches?",
        "What does the query cost estimator do?",
        "Which SQL statements does the migration generate?",
        "What is the least expensive method to store secrets?",
        "Which code paths are most expensive to maintain?",
        "Which functions are most expensive to maintain?",
        "Which SQL statements use the most tables?",
        "Which query uses the most memory?",
        "Which queries take the most parameters?",
        "Which queries cost the most in BigQuery billing?",
        "Where is the flag for profiling?",
        "How do I profile the logged-in user?",
        "Where is the wall-clock profile parser?",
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
async def test_answer_names_the_wait_share_that_earned_the_rank(setup_mcp, session, materialized):
    await _seed(session, materialized, [_hot(LOGIN, self_share=0, wait_share=0.26)])
    reply = await _ask(SPEED)
    assert f"`{LOGIN}` waits 26% of `w-r1`" in reply["answer"]
    assert reply["measured"]["rows"][0]["wait_share"] == 0.26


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
async def test_other_questions_do_not_move_and_unmeasured_repos_get_a_hint(
    setup_mcp, session, materialized, monkeypatch
):
    # Every call computed afresh, so the replies compare whole.
    monkeypatch.setenv("REPOWISE_ANSWER_DISABLE_CACHE", "1")
    speed_before = await _ask(SPEED)
    other_before = await _ask(OTHER)
    assert "measured" not in other_before
    # No run stored: the speed answer says so and names the command that sets one up,
    # right after the answer, and the answer text itself does not move.
    hint = {"status": "no_runtime_data", "command": "repowise evidence setup --format json"}
    assert speed_before["measured"] == hint
    keys = list(speed_before)
    assert keys.index("measured") == keys.index("answer") + 1
    without = {k: v for k, v in speed_before.items() if k != "measured"}

    await _seed(session, materialized, [_hot(LOGIN), _hot("src/app.py::t", run="r3")])
    assert await _ask(OTHER) == other_before
    assert "rows" in (await _ask(SPEED))["measured"]

    # Only a unit-test run ranks while the program's runs are stored: nothing an answer
    # leads with, the stored reason says why (no command ranks thin evidence), and
    # nothing else moves.
    await _seed_tests_only(session, materialized)
    tests_only = await _ask(SPEED)
    assert tests_only["measured"] == {"status": "not_ranked"}
    assert {k: v for k, v in tests_only.items() if k != "measured"} == without


@pytest.mark.asyncio
async def test_the_hint_reads_what_is_stored(monkeypatch):
    from repowise.core.persistence import crud
    from repowise.server.mcp_server.tool_answer import measured

    stored = {"lead": False, "runs": 0, "reason": "measured", "note": None}

    async def lead(_s, _r):
        return stored["lead"]

    async def newest(_s, _r, **_kw):
        return stored["runs"], None

    async def reason(_s, _r):
        return stored["reason"]

    async def note(_s, _r, **kw):
        # A newer unit-test run does not speak for the program's runs.
        assert kw == {"lead_only": True}
        return stored["note"]

    for name, fn in (
        ("stores_lead_run", lead), ("newest_evidence_run", newest), ("unranked_reason", reason),
        ("newest_unranked_note", note),
    ):
        monkeypatch.setattr(crud, name, fn)
    setup = "repowise evidence setup --format json"
    assert await measured._no_lead_hint(None, "r") == {"status": "no_runtime_data", "command": setup}
    # Test or benchmark runs alone, ranking or not: a run of the program is what is missing.
    stored["runs"] = 2
    assert await measured._no_lead_hint(None, "r") == {"status": "no_program_run", "command": setup}
    # A run of the program is stored but leads nothing: the stored reason, as get_health gives it.
    stored["lead"] = True
    for token, command in (("not_ranked", None), ("needs_update", "repowise update"), ("stale", setup)):
        stored["reason"] = token
        expected = {"status": token, **({"command": command} if command else {})}
        assert await measured._no_lead_hint(None, "r") == expected
    # Nothing ranked and the newest run says why: the hint carries it.
    stored["reason"], stored["note"] = "not_ranked", "w: 38 samples, too few to rank any function"
    assert await measured._no_lead_hint(None, "r") == {"status": "not_ranked", "note": stored["note"]}
    stored["reason"] = "measured"
    assert await measured._no_lead_hint(None, "r") is None


@pytest.mark.asyncio
async def test_a_program_run_outside_repo_code_leads_the_answer_with_why(
    setup_mcp, session, materialized
):
    from repowise.core.persistence.models import EvidenceRun

    await _seed(session, materialized, [_hot(LOGIN, tier="measured")])
    other_before = await _ask(OTHER)
    speed_before = await _ask(SPEED)
    assert speed_before["measured"] == {"status": "not_ranked"}
    # The newest program run (``r2``, a load test) held its time in libraries; the
    # newer unit-test run (``r3``) ranks nothing either but does not speak for it.
    missing_before = await _ask(SPEED, scope="src/no_such_dir")
    run = await session.get(EvidenceRun, "r2")
    run.repo_self_value, run.wait_value, run.library_value = 0.0, 0.0, 900.0
    await session.commit()

    reply = await _ask(SPEED)
    note = (
        "w-r2: most time is outside repo code (repo code itself 0%, waits 0%, libraries 90%), "
        "so no function ranks. Libraries hold 90%: calling them less (caching, batching, fewer "
        "queries) moves it"
    )
    assert reply["measured"] == {"status": "not_ranked", "note": note}
    assert list(reply)[list(reply).index("answer") + 1] == "measured"
    # The answer opens with the note's first sentence; ``measured`` keeps the rest.
    lead = (
        "Stored runtime evidence for w-r2: most time is outside repo code (repo code itself 0%, "
        "waits 0%, libraries 90%), so no function ranks."
    )
    assert reply["answer"] == f"{lead} {speed_before['answer']}"
    # A scope the index does not hold answers nothing, so nothing leads it.
    missing = await _ask(SPEED, scope="src/no_such_dir")
    assert missing["answer"] == missing_before["answer"]
    # Only the lead and the note are added (``_meta`` says the second read was cached).
    kept = ("answer", "measured", "_meta")
    assert {k: v for k, v in reply.items() if k not in kept} == {
        k: v for k, v in speed_before.items() if k not in kept
    }
    other = await _ask(OTHER)
    assert {k: v for k, v in other.items() if k != "_meta"} == {
        k: v for k, v in other_before.items() if k != "_meta"
    }

    # A program run too short to rank says so the same way.
    from repowise.core.persistence.models import EvidenceSymbolCost

    run.repo_self_value, run.library_value = 470.0, 120.0
    session.add(EvidenceSymbolCost(
        run_id="r2", symbol_id=LOGIN, repository_id=materialized, self_value=29.0, self_samples=29,
    ))
    await session.commit()
    short = await _ask(SPEED)
    assert short["answer"].startswith(
        "Stored runtime evidence for w-r2: 1,000 samples, too few to rank any function (the "
        "costliest holds 29, ranking needs >= 30): profile a longer run or repeat the workload. "
    )


async def _seed_tests_only(session, repo_id: str) -> None:
    from repowise.core.persistence.crud import replace_workload_hotness

    await replace_workload_hotness(session, repo_id, [_hot("src/app.py::t", run="r3")])
    await session.commit()


@pytest.mark.asyncio
async def test_a_function_the_question_names_leads(setup_mcp, session, materialized):
    rows = [_hot(f"src/app.py::f{i}", rank=i + 1) for i in range(3)]
    rows += [_hot(LOGIN, rank=4, self_share=0.05)]
    await _seed(session, materialized, rows)

    reply = await _ask("Why is login slow?")
    assert [r["symbol_id"] for r in reply["measured"]["rows"]] == [
        LOGIN,
        "src/app.py::f0",
        "src/app.py::f1",
    ]


@pytest.mark.asyncio
async def test_a_file_the_question_names_keeps_its_row_in_share_order(
    setup_mcp, session, materialized
):
    put_char = "src/glk/objects.py::TextBufferWindow::put_char"
    cli = "src/cli.py::<module>"
    step = "src/machine.py::Machine::step"
    rows = [
        _hot(put_char, rank=1, self_share=0.085),
        _hot(cli, rank=2, self_share=0.065),
        _hot("src/app.py::f", rank=3, self_share=0.05),
        _hot(step, rank=4, self_share=0.039),
    ]
    await _seed(session, materialized, rows)

    # "CLI" and "Z-machine" name files by their stem: both rows stay in the
    # three, and the rank-1 row still leads.
    reply = await _ask("What is slow in the CLI when it runs Z-machine games?")
    assert [r["symbol_id"] for r in reply["measured"]["rows"]] == [put_char, cli, step]
    assert reply["answer"].startswith(
        f"Measured by stored runtime evidence: `{put_char}` 8%, `{cli}` 6%, `{step}` 4% of"
    )


@pytest.mark.asyncio
async def test_rows_from_two_runs_keep_their_run(setup_mcp, session, materialized):
    await _seed(session, materialized, [_hot(LOGIN, run="r2"), _hot(SHARED, rank=2)])

    reply = await _ask(SPEED)
    # Each row keeps its run id beside rows of another run.
    assert [(r["symbol_id"], r["run_id"]) for r in reply["measured"]["rows"]] == [
        (LOGIN, "r2"),
        (SHARED, "r1"),
    ]
    assert [(run["run_id"], run["workload"]) for run in reply["measured"]["runs"]] == [
        ("r2", "w-r2"),
        ("r1", "w-r1"),
    ]
    assert f"`{LOGIN}` 10% of `w-r2`, `{SHARED}` 10% of `w-r1` (rows" in reply["answer"]


def test_two_runs_of_one_workload_name_it_once():
    from repowise.server.mcp_server.tool_answer.measured import _lead_sentence

    # A route window and a profile of the same load: the rows keep their run
    # ids, the sentence names the workload once.
    block = {
        "rows": [
            {"symbol_id": "a.py::route", "share": 0.65, "run_id": "r1"},
            {"symbol_id": "b.py::hot", "share": 0.3, "run_id": "r2"},
        ],
        "runs": [
            {"workload": "production api", "run_id": "r1"},
            {"workload": "production api", "run_id": "r2"},
        ],
    }
    assert _lead_sentence(block) == (
        "Measured by stored runtime evidence: `a.py::route` 65%, `b.py::hot` 30% "
        "of `production api` (rows in `measured`)."
    )


@pytest.mark.asyncio
async def test_rows_of_two_runs_name_them_by_a_short_id(
    setup_mcp, session, materialized, monkeypatch
):
    # Stored ids are 32 hex; these two share their first 10 characters.
    one, two = "0123456789" + "a" * 22, "0123456789" + "b" * 22
    monkeypatch.setattr(_costs, "RUNS", {one: "entry_point", two: "load_test"})
    await _seed(session, materialized, [_hot(LOGIN, run=two), _hot(SHARED, run=one, rank=2)])

    block = (await _ask(SPEED))["measured"]
    # Past what the two share, both by the same number of characters.
    assert [r["run_id"] for r in block["rows"]] == [two[:11], one[:11]]
    assert [run["run_id"] for run in block["runs"]] == [two[:11], one[:11]]
    # Each starts exactly one run_id get_health lists, where the full id is.
    listed = [run["run_id"] for run in (await _costs._measured())["runs"]]
    for full in (two, one):
        assert [i for i in listed if i.startswith(full[:11])] == [full]


def test_a_short_run_id_is_eight_characters_unless_two_share_them():
    from repowise.server.mcp_server.tool_answer.measured import _short_run_ids

    def shorten(*ids, listed=()):
        block = {
            "rows": [{"symbol_id": "a.py::f", "run_id": i} for i in ids],
            "runs": [{"workload": "w", "run_id": i} for i in ids],
        }
        _short_run_ids(block, listed)
        assert [r["run_id"] for r in block["rows"]] == [r["run_id"] for r in block["runs"]]
        return [r["run_id"] for r in block["runs"]]

    assert shorten("a" * 32, "b" * 32) == ["a" * 8, "b" * 8]
    assert shorten("ab", "cd") == ["ab", "cd"]
    # A third id sharing 12 characters with one lengthens every id in the reply.
    a, b, c = "f" * 32, "0" * 32, "f" * 12 + "e" * 20
    assert shorten(a, b, c) == [a[:13], b[:13], c[:13]]
    # A run the reader lists but the reply does not show counts too: on
    # get_health the short id must still start one run's id.
    assert shorten(a, b, listed=[a, b, "f" * 9 + "1" * 23]) == [a[:10], b[:10]]
    # One run names no id.
    block = {"rows": [{"symbol_id": "a.py::f"}], "runs": [{"workload": "w"}]}
    _short_run_ids(block)
    assert block == {"rows": [{"symbol_id": "a.py::f"}], "runs": [{"workload": "w"}]}


@pytest.mark.asyncio
async def test_rows_of_two_runs_are_never_sorted_by_share_across_them(
    setup_mcp, session, materialized
):
    # Each run's share is of its own run: 60% of w-r1 does not outrank w-r2's row,
    # and the file stem "shared" keeps its row without moving it first.
    await _seed(session, materialized, [_hot(LOGIN, run="r2"), _hot(SHARED, self_share=0.6)])

    reply = await _ask("Why is the shared loader slow?")
    assert [r["symbol_id"] for r in reply["measured"]["rows"]] == [LOGIN, SHARED]


@pytest.mark.asyncio
async def test_a_named_function_is_not_crowded_out_by_a_named_file(
    setup_mcp, session, materialized
):
    rows = [_hot(f"src/cli.py::f{i}", rank=i + 1) for i in range(3)]
    rows += [_hot(LOGIN, rank=4, self_share=0.05)]
    await _seed(session, materialized, rows)

    reply = await _ask("Why is login slow when the cli runs it?")
    assert [r["symbol_id"] for r in reply["measured"]["rows"]] == [
        LOGIN,
        "src/cli.py::f0",
        "src/cli.py::f1",
    ]


@pytest.mark.asyncio
async def test_scope_keeps_its_own_rows(setup_mcp, session, materialized):
    await _seed(session, materialized, [_hot(SHARED), _hot(LOGIN, rank=2)])

    scoped = await _ask(SPEED, scope="src/auth")
    assert [r["symbol_id"] for r in scoped["measured"]["rows"]] == [LOGIN]

    elsewhere = await _ask(SPEED, scope="src/auth/missing_dir")
    assert "measured" not in elsewhere

    # "." is unscoped, as get_answer reads it (login leads: the question names it).
    whole = await _ask(SPEED, scope=".")
    assert [r["symbol_id"] for r in whole["measured"]["rows"]] == [LOGIN, SHARED]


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


def test_rows_of_an_older_run_name_the_newer_run_that_ranks_nothing():
    """The workload's newest run ranks nothing (its time is in libraries); the
    older run's rows still lead, and their run says a newer one exists, when
    and why, so the agent reads them as the older run's."""
    from repowise.server.mcp_server.tool_answer.measured import measured_block

    note = "most time is outside repo code (repo code itself 0%), so no function ranks"
    run = {
        "run_id": "r1", "workload_class": "entry_point", "workload_name": "python run.py",
        "age_days": 3, "newer_run": None,
    }
    row = {"symbol_id": LOGIN, "run_id": "r1", "share": 0.6}
    plain = measured_block({"measured": {"runs": [run], "rows": [row]}})
    assert "newer_run" not in plain["runs"][0]
    newer = {
        "run_id": "r2", "commit": "d" * 40, "measured_at": "2026-11-16T09:30:00+00:00",
        "reason": "not_ranked", "note": note,
    }
    named = measured_block({"measured": {"runs": [{**run, "newer_run": newer}], "rows": [row]}})
    assert named["runs"][0]["newer_run"] == {
        "commit": "d" * 12, "measured_on": "2026-11-16", "reason": "not_ranked", "note": note,
    }
    assert named["rows"] == plain["rows"]


def test_a_speed_question_reads_an_http_verb_before_a_path_as_the_route():
    from repowise.server.mcp_server.tool_answer.measured import route_verbs

    assert route_verbs("Why is GET /api/v1/products slow in production?") == {"GET"}
    assert route_verbs("What is slow for POST /orders and GET /orders/{id}?") == {"POST", "GET"}
    # Not a speed question, or no path after the verb: identifiers stay as asked
    # (a Next.js route handler is a function named GET).
    assert route_verbs("Where is GET /api/v1/products handled?") == set()
    assert route_verbs("Why is the GET handler slow?") == set()


def test_the_verify_step_points_at_the_top_measured_row_not_a_guessed_file():
    from repowise.server.mcp_server.tool_answer.measured import _lead_with

    guessed = "Verify by reading `main` at scripts/production_preflight.py:12; if that falls short, search_codebase."
    payload = {
        "answer": f"No synthesis (no-llm-provider), weak retrieval: best_guesses ranks the likeliest files. {guessed}",
        "next_action_hint": guessed,
    }
    block = {
        "rows": [{"symbol_id": "app/api/public.py::products", "share": 0.38}],
        "runs": [{"workload": "production"}],
        "more": 'get_health(include=["performance"])',
    }
    _lead_with(payload, block)
    step = (
        "Verify by reading `products` at app/api/public.py; if that falls short, search_codebase."
    )
    assert payload["answer"].endswith(f"likeliest files. {step}")
    assert payload["next_action_hint"] == step
    assert "production_preflight" not in json.dumps(payload)


def test_a_verify_step_already_on_the_measured_file_stays():
    from repowise.server.mcp_server.tool_answer.measured import _lead_with

    own = "Verify by reading `products` at app/api/public.py:40; if that falls short, search_codebase."
    payload = {"answer": "It pages products.", "next_action_hint": own}
    block = {
        "rows": [{"symbol_id": "app/api/public.py::products", "share": 0.38}],
        "runs": [{"workload": "production"}],
        "more": 'get_health(include=["performance"])',
    }
    _lead_with(payload, block)
    assert payload["next_action_hint"] == own

    # Another function of the same file is not the row: the step moves to the row.
    other = "Verify by reading `api` at app/api/public.py:36; if that falls short, search_codebase."
    payload = {"answer": f"x. {other}", "next_action_hint": other}
    _lead_with(payload, block)
    assert payload["next_action_hint"] == (
        "Verify by reading `products` at app/api/public.py; if that falls short, search_codebase."
    )
    assert "`api`" not in payload["answer"]

    # A module's import-time row is the file; an overload is read by its name.
    for symbol_id, kept in (
        (
            "src/cli.py::<module>",
            "Verify by reading src/cli.py; if that falls short, search_codebase.",
        ),
        (
            "src/cache.cs::Cache::Read#1(Int32)",
            "Verify by reading `Cache.Read` at src/cache.cs:40; if that falls short, search_codebase.",
        ),
    ):
        payload = {"answer": f"x. {kept}", "next_action_hint": kept}
        _lead_with(payload, {**block, "rows": [{"symbol_id": symbol_id, "share": 0.4}]})
        assert payload["next_action_hint"] == kept


def test_the_route_a_speed_question_names_leads_the_measured_rows():
    from repowise.server.mcp_server.tool_answer.measured import measured_block

    def route_row(symbol_id, route, share):
        return {
            "symbol_id": symbol_id,
            "run_id": "w",
            "share": share,
            "routes": {"routes": [route], "requests": 100},
        }

    view = {
        "routes": {
            "rows": [
                route_row("app/users.py::get", "GET /users", 0.5),
                route_row("app/orders.py::get", "GET /orders/{id}", 0.3),
                route_row("app/products.py::get", "GET /products", 0.2),
            ],
            "runs": [{"run_id": "w", "workload_name": "production"}],
        }
    }
    asked = measured_block(view, (), "Why is GET /products/ slow in production?")
    # The route's row alone: another route's row is not where its time goes.
    assert [r["symbol_id"] for r in asked["rows"]] == ["app/products.py::get"]
    # Naming another route's handler (or its file) never admits that route's row.
    named = measured_block(view, (), "Why is GET /products slow, and is get in users.py?")
    assert [r["symbol_id"] for r in named["rows"]] == ["app/products.py::get"]
    # A parameter reads alike whatever its spelling.
    by_param = measured_block(view, (), "What is slow for GET /orders/<int:order_id>?")
    assert by_param["rows"][0]["symbol_id"] == "app/orders.py::get"
    # No route in the question: the measured order holds.
    plain = measured_block(view, (), "What is slow in production?")
    assert [r["symbol_id"] for r in plain["rows"]] == [
        "app/users.py::get",
        "app/orders.py::get",
        "app/products.py::get",
    ]


def test_the_rows_an_asked_route_drives_follow_its_row():
    from repowise.server.mcp_server.tool_answer.measured import measured_block

    def row(symbol_id, run, share, route=None):
        out = {"symbol_id": symbol_id, "run_id": run, "share": share}
        if route:
            out["routes"] = {"routes": [route], "requests": 100}
        return out

    view = {
        "measured": {
            "rows": [
                row("app/plugins.py::get_plugins", "p", 0.3),
                row("app/models.py::search", "p", 0.05),
                row("app/models.py::sorted_versions", "p", 0.18),
            ],
            "runs": [{"run_id": "p", "workload_name": "production api"}],
        },
        "routes": {
            "rows": [
                row("app/api.py::api_projects", "w", 0.65, "GET /api/projects"),
                row("app/v2.py::ProjectsResource::get", "w", 0.13, "GET /api/v2/projects/"),
                row("app/v2.py::PackagesResource::get", "w", 0.04, "GET /api/v2/packages/"),
            ],
            "runs": [{"run_id": "w", "workload_name": "production api"}],
        },
    }
    question = "What is slow in GET /api/projects with pattern and distro?"
    driven = {("p", "app/plugins.py::get_plugins"), ("p", "app/models.py::sorted_versions")}

    block = measured_block(view, (), question, driven)

    assert [r["symbol_id"] for r in block["rows"]] == [
        "app/api.py::api_projects",
        "app/plugins.py::get_plugins",
        "app/models.py::sorted_versions",
    ]
    # A scope that leaves the route's handler out keeps the reader's order.
    scoped = measured_block(view, ("app/models.py", "app/plugins.py"), question, driven)
    assert [r["symbol_id"] for r in scoped["rows"]] == [
        "app/plugins.py::get_plugins",
        "app/models.py::search",
        "app/models.py::sorted_versions",
    ]
    # Nothing under it: its row alone, never the run's other rows, and the
    # verb names no ``get`` method.
    plain = measured_block(view, (), question)
    assert [r["symbol_id"] for r in plain["rows"]] == ["app/api.py::api_projects"]
    # A function the question names stays beside the route's rows.
    named = measured_block(view, (), f"{question} And search?")
    assert [r["symbol_id"] for r in named["rows"]] == [
        "app/api.py::api_projects",
        "app/models.py::search",
    ]


def test_the_path_of_an_asked_route_names_no_function():
    from repowise.server.mcp_server.tool_answer.measured import measured_block

    view = {
        "measured": {
            "rows": [
                {"symbol_id": "app/render.py::render", "run_id": "p", "share": 0.4},
                {"symbol_id": "app/jobs.py::projects", "run_id": "p", "share": 0.1},
                {"symbol_id": "app/api.py::Resource::get", "run_id": "p", "share": 0.05},
                {"symbol_id": "app/x.py::other", "run_id": "p", "share": 0.04},
            ],
            "runs": [{"run_id": "p", "workload_name": "api"}],
        }
    }

    def ids(question):
        return [r["symbol_id"] for r in measured_block(view, ("app",), question)["rows"]]

    # Unscoped, no row is the route's: the run's rows never stand in for it.
    assert measured_block(view, (), "What is slow in GET /api/projects?") is None

    assert ids("What is slow in GET /api/projects?") == [
        "app/render.py::render", "app/jobs.py::projects", "app/api.py::Resource::get"
    ][:3]
    assert ids("What is slow in GET /api/x?")[0] == "app/render.py::render"
    # A ``get`` written on its own still names the method.
    assert ids("What is slow in GET /api/x, and in the get method?")[0] == "app/api.py::Resource::get"


def test_a_verb_also_written_on_its_own_stays_an_identifier():
    from repowise.server.mcp_server.tool_answer.measured import route_verbs

    assert route_verbs("Why is GET /products slow, and what does the GET handler do?") == set()


def test_a_verify_step_on_another_file_with_the_same_name_is_replaced():
    from repowise.server.mcp_server.tool_answer.measured import _lead_with

    payload = {
        "answer": "x",
        "next_action_hint": "Verify by reading scripts/app.py; if that falls short, search_codebase.",
    }
    block = {
        "rows": [{"symbol_id": "app.py::handler", "share": 0.4}],
        "runs": [{"workload": "production"}],
        "more": 'get_health(include=["performance"])',
    }
    _lead_with(payload, block)
    assert payload["next_action_hint"].startswith("Verify by reading `handler` at app.py;")


async def test_the_handlers_own_profile_row_is_not_read_as_under_its_route(monkeypatch):
    import repowise.core.persistence.crud as crud
    from repowise.server.mcp_server.tool_answer.measured import _driven_rows

    asked = []

    async def fake(session, rows, callers):
        asked.append((list(rows), set(callers)))
        return set()

    monkeypatch.setattr(crud, "rows_driven_by", fake, raising=False)
    view = {
        "measured": {"rows": [
            {"symbol_id": "app/api.py::api_projects", "run_id": "p", "share": 0.4},
            {"symbol_id": "app/plugins.py::get_plugins", "run_id": "p", "share": 0.3},
        ]},
        "routes": {"rows": [{"symbol_id": "app/api.py::api_projects", "run_id": "w", "share": 0.6,
                             "routes": {"routes": ["GET /api/projects"]}}]},
    }

    assert await _driven_rows(None, view, "Why is GET /api/projects slow?") == set()
    assert asked == [([("p", "app/plugins.py::get_plugins")], {"app/api.py::api_projects"})]
    # No route in the question: nothing is read.
    assert await _driven_rows(None, view, "Why is the API slow?") == set()
    assert len(asked) == 1


def test_a_relationships_row_leads_the_answer_by_the_relationships_name():
    """A statement row an ORM relationship's own load sent names that
    relationship, where it is declared and who reads it, in the lead too."""
    from repowise.server.mcp_server.tool_answer.measured import _lead_sentence, measured_block

    key = "app/models.py::Project::versions"
    row = {
        "symbol_id": key,
        "run_id": "w",
        "share": 0.3,
        "statements": {"calls": 9000, "total_ms": 900.0, "mean_ms": 0.1, "statements": 1},
        "relationship": {
            "name": "Project.versions",
            "defined": "app/models.py:42",
            "read_from": ["app/views.py::a", "app/views.py::b", "app/views.py::c", "app/x.py::d"],
        },
    }
    view = {"statements": {"rows": [row], "runs": [{"run_id": "w", "workload_name": "db"}]}}
    block = measured_block(view, (), "What is slow in production?")
    (shown,) = block["rows"]
    assert shown == {
        "symbol_id": key,
        "share": 0.3,
        "calls": 9000,
        "mean_ms": 0.1,
        "relationship": "Project.versions",
        "defined": "app/models.py:42",
        "read_from": ["app/views.py::a", "app/views.py::b", "app/views.py::c"],
        "read_from_total": 4,
    }
    assert _lead_sentence(block) == (
        "Measured by stored runtime evidence: relationship `Project.versions` 30% of `db` "
        "(rows in `measured`)."
    )


@pytest.mark.asyncio
async def test_a_question_naming_a_workload_is_answered_from_its_runs(
    setup_mcp, session, materialized
):

    rows = [_hot(LOGIN, self_share=0.6), _hot("src/app.py::f", rank=2)]
    rows += [_hot("src/app.py::g", run="r2", self_share=0.2)]
    rows += [_hot("src/app.py::t", run="r3", self_share=0.3)]
    rows += [_hot("src/app.py::u", run="r3", rank=2, self_share=0.05)]
    await _seed(session, materialized, rows)

    # Unscoped, the program's runs lead and the unit-test run never does.
    unscoped = await _ask("Why is the service slow?")
    assert {r["workload"] for r in unscoped["measured"]["runs"]} == {"w-r1", "w-r2"}
    assert "src/app.py::t" not in json.dumps(unscoped["measured"])

    # Naming the unit-test workload answers from its run alone.
    tests = await _ask("Why is w-r3 slow?")
    assert [r["symbol_id"] for r in tests["measured"]["rows"]] == ["src/app.py::t", "src/app.py::u"]
    assert [r["workload"] for r in tests["measured"]["runs"]] == ["w-r3"]
    assert tests["answer"].startswith(
        "Measured by stored runtime evidence: `src/app.py::t` 30%, `src/app.py::u` 5% of `w-r3` "
        "(rows in `measured`). "
    )
    # Naming another program run: its row only, never the costlier run's.
    load = await _ask("Why is w-r2 slow?")
    assert [r["symbol_id"] for r in load["measured"]["rows"]] == ["src/app.py::g"]


@pytest.mark.asyncio
async def test_a_named_unit_test_run_verifies_with_its_stored_command(
    setup_mcp, session, materialized
):
    from repowise.core.persistence.models import EvidenceRun

    await _seed(session, materialized, [_hot("src/app.py::t", run="r3", self_share=0.3)])
    before = await _costs._measured()
    # ``w-r3`` reads as no command: no rerun is offered.
    assert "verify" not in (await _ask("Why is w-r3 slow?"))["measured"]["runs"][0]
    run = await session.get(EvidenceRun, "r3")
    run.workload_command = "python -m pytest -q tests/test_app.py"
    await session.commit()
    (shown,) = (await _ask("Why is w-r3 slow?"))["measured"]["runs"]
    assert shown["verify"] == (
        "repowise perf measure --save before -- python -m pytest -q tests/test_app.py\n"
        "repowise perf measure --against before -- python -m pytest -q tests/test_app.py"
    )
    # get_health lists the test run as before.
    assert await _costs._measured() == before


def test_a_named_workloads_words_name_no_file_and_its_unit_test_run_says_how_to_verify():
    from repowise.server.mcp_server.tool_answer.measured import measured_block

    claw = "node claw.mjs config get"
    shares = {"src/entry.ts::main": 0.1, "src/entry.ts::fail": 0.09, "src/db.ts::open": 0.08}
    shares["claw.mjs::tryImport"] = 0.02
    tests = "pytest tests/x.py"
    view = {
        "measured": {
            "runs": [{"run_id": "r1", "workload_name": claw, "workload_class": "entry_point"}],
            "rows": [{"symbol_id": s, "run_id": "r1", "share": v} for s, v in shares.items()],
        },
        "measured_in_tests": {
            "runs": [{"run_id": "t1", "workload_name": tests, "workload_class": "unit_test"}],
            "rows": [{"symbol_id": "src/db.ts::open", "run_id": "t1", "share": 0.3}],
        },
    }
    # ``claw`` names the program, not the file ``claw.mjs``: the run's top three lead.
    block = measured_block(view, (), "why is claw config get slow?", (), {claw: ()})
    assert [r["symbol_id"] for r in block["rows"]] == list(shares)[:3]
    # A function the question names outside the workload's words still leads.
    named_fn = measured_block(view, (), "why is tryImport slow in claw config get?", (), {claw: ()})
    assert named_fn["rows"][0]["symbol_id"] == "claw.mjs::tryImport"
    # So does one written apart from a mention of the workload, and a label
    # is cut out by its stored command.
    label = {"cli baseline": {claw}}
    view["measured"]["runs"][0]["workload_name"] = "cli baseline"
    view["measured"]["rows"].append({"symbol_id": "src/s.ts::get", "run_id": "r1", "share": 0.01})
    get = measured_block(view, (), "why is get slow in claw config get?", (), label)
    assert get["rows"][0]["symbol_id"] == "src/s.ts::get"
    plain = measured_block(view, (), "why is claw config get slow?", (), label)
    assert [r["symbol_id"] for r in plain["rows"]] == list(shares)[:3]
    # A question naming the unit-test run reruns its tests to verify; unnamed, it never leads.
    named = measured_block(view, (), f"Why is {tests} slow?", (), {tests: ()})
    assert named["runs"][0]["verify"].startswith("repowise perf measure --save before -- pytest")
    assert [r["workload"] for r in measured_block(view, (), "Why is it slow?")["runs"]] == ["cli baseline"]


def test_what_names_a_workload():
    from repowise.server.mcp_server.tool_answer.measured import _asked_workloads

    stored = {
        "pytest": {"python -m pytest -q tests/agent/test_x.py"},
        "cli": {"node cli.js"},
        "cli --version": set(),
        "python": {"python -c pass"},
        "serve": {"python manage.py runserver"},
        "w-r1": set(),
    }

    def asked(question):
        return set(_asked_workloads(question, stored))

    # A test file the command runs, by path or by name; a sentence's full stop may follow.
    assert asked("Why is tests/agent/test_x.py slow?") == {"pytest"}
    assert asked("why is test_x.py so slow.") == {"pytest"}
    assert asked("Why is src/test_x.py slow?") == set()
    # The whole name or command; a name inside a longer one, or before an extension, is not.
    assert asked("Why is cli --version slow?") == {"cli --version"}
    assert asked("Why is node cli.js slow?") == {"cli"}
    assert asked("Why is cli.js slow?") == set()
    assert asked("Why is w-r1 slow?") == {"w-r1"}
    # A script's command as its installed program runs it.
    stored["claw config get"] = {"node claw.mjs config get gateway.port"}
    stored["claw agents"] = {"node claw.mjs agents --help"}
    assert asked("why is claw config get slow?") == {"claw config get"}
    assert asked("Why is claw agents --help slow?") == {"claw agents"}
    assert asked("Why is claw slow to start?") == set()
    # A plain word, and a script that is not a test, name nothing.
    assert asked("Why is this Python code slow?") == set()
    assert asked("Why is manage.py slow?") == set()
    assert asked("What is slow here?") == set()


@pytest.mark.asyncio
async def test_a_named_workload_that_ranks_nothing_never_borrows_another_workloads_rows(
    setup_mcp, session, materialized
):
    from repowise.core.persistence.models import EvidenceRun

    await _seed(session, materialized, [_hot(LOGIN, self_share=0.6)])
    no_note = await _ask("Why is w-r2 slow?")
    # ``w-r2`` ranks nothing and says no reason: no rows of ``w-r1`` stand in for it.
    assert "measured" not in no_note
    assert "Measured by stored runtime evidence" not in no_note["answer"]

    run = await session.get(EvidenceRun, "r2")
    run.repo_self_value, run.wait_value, run.library_value = 0.0, 0.0, 900.0
    await session.commit()
    reply = await _ask("Why is w-r2 slow?")
    assert reply["measured"]["status"] == "not_ranked"
    assert reply["measured"]["note"].startswith("w-r2: most time is outside repo code")
    assert reply["answer"].startswith("Stored runtime evidence for w-r2: most time is outside")
    # A route the question writes names its own rows: no workload is read from it.
    route = await _ask("Why is GET /api slow in w-r2?")
    assert "note" not in route.get("measured", {})


async def test_the_statements_an_asked_routes_requests_send_sit_under_its_row(monkeypatch):
    import repowise.core.persistence.crud as crud
    from repowise.server.mcp_server.tool_answer.measured import _driven_rows, measured_block

    key = "app/models.py::Department::incidents"
    template = "app/templates/list.html::<template>:27"
    asked = []

    async def fake(session, rows, callers):
        asked.append(sorted(rows))
        return {("p", template), ("p", "app/queries.py::page")}

    monkeypatch.setattr(crud, "rows_driven_by", fake, raising=False)

    def stmt(symbol_id, share, relationship=None):
        out = {"symbol_id": symbol_id, "run_id": "s", "share": share, "statements": {"calls": 9}}
        return out | ({"relationship": {"name": relationship}} if relationship else {})

    view = {
        "measured": {
            "rows": [
                {"symbol_id": "app/other.py::slow", "run_id": "p", "share": 0.5},
                {
                    "symbol_id": template,
                    "run_id": "p",
                    "share": 0.34,
                    "verdict": {"kind": "investigate", "reason": "x", "symbol": key},
                },
                {"symbol_id": "app/views.py::list_officer", "run_id": "p", "share": 0.08},
            ],
            "runs": [{"run_id": "p", "workload_name": "production api"}],
        },
        "routes": {
            "rows": [
                {"symbol_id": "app/views.py::list_officer", "run_id": "w", "share": 0.8,
                 "routes": {"routes": ["GET /departments/<int:id>"], "requests": 199}},
            ],
            "runs": [{"run_id": "w", "workload_name": "production api"}],
        },
        "statements": {
            "rows": [
                stmt("app/models.py::Incident::officers", 0.18, "Incident.officers"),
                stmt("app/jobs.py::nightly", 0.1),
                stmt(key, 0.07, "Department.incidents"),
                stmt("app/queries.py::page", 0.05),
            ],
            "runs": [{"run_id": "s", "workload_name": "production database"}],
        },
    }
    question = "Why is GET /departments/<int:id> slow in production?"

    driven = await _driven_rows(None, view, question)

    # Statement rows are never read as profile rows; their functions are asked in the profile run.
    assert asked == [sorted([
        ("p", "app/other.py::slow"), ("p", template),
        ("p", "app/jobs.py::nightly"), ("p", "app/queries.py::page"),
    ])]  # fmt: skip
    # The relationship the driven template line reads through to, and the function it drives;
    # never another relationship's or a function nothing here drives.
    assert ("s", key) in driven and ("s", "app/queries.py::page") in driven
    assert ("s", "app/models.py::Incident::officers") not in driven
    assert ("s", "app/jobs.py::nightly") not in driven
    block = measured_block(view, (), question, driven)
    assert [r["symbol_id"] for r in block["rows"]] == [
        "app/views.py::list_officer", template, key
    ]


async def test_statements_stay_out_from_under_a_route_that_may_not_send_them(monkeypatch):
    import repowise.core.persistence.crud as crud
    from repowise.server.mcp_server.tool_answer.measured import _driven_rows

    async def fake(session, rows, callers):
        return {("p", "app/queries.py::page")}

    monkeypatch.setattr(crud, "rows_driven_by", fake, raising=False)

    def view(routes, windows=("s",)):
        return {
            "measured": {"rows": [{"symbol_id": "app/x.py::y", "run_id": "p", "share": 0.3}]},
            "routes": {"rows": [{"symbol_id": "app/views.py::page", "run_id": "w", "share": 0.8,
                                 "routes": {"routes": routes}}], "runs": [{"run_id": "w"}]},
            "statements": {"runs": [{"run_id": w} for w in windows], "rows": [
                {"symbol_id": "app/queries.py::page", "run_id": w, "share": 0.1,
                 "statements": {"calls": 3}}
                for w in windows
            ]},
        }  # fmt: skip

    question = "Why is GET /public slow?"
    assert ("s", "app/queries.py::page") in await _driven_rows(None, view(["GET /public"]), question)
    # The handler also serves a route the question does not write.
    both = await _driven_rows(None, view(["GET /public", "GET /admin"]), question)
    assert not {k for k in both if k[0] == "s"}
    # Two statement windows list the function: which one the route reached is unknown.
    two = await _driven_rows(None, view(["GET /public"], ("s", "t")), question)
    assert not {k for k in two if k[0] in ("s", "t")}


async def test_a_route_that_joined_no_handler_says_so_before_the_runs_rows(monkeypatch):
    import repowise.core.persistence.crud as crud
    from repowise.server.mcp_server.tool_answer.measured import _lead_with, _unjoined_routes

    asked = []

    async def status(session, repo_id, keys):
        asked.append(set(keys))
        return {"GET /api/recipes": "unknown_route"}

    monkeypatch.setattr(crud, "route_join_status", status, raising=False)
    view = {
        "measured": {
            "rows": [{"symbol_id": "app/repo.py::get_one", "run_id": "p", "share": 0.14}],
            "runs": [{"run_id": "p", "workload_name": "production api"}],
        },
        "routes": {
            "rows": [{"symbol_id": "app/api.py::about", "run_id": "w", "share": 0.1,
                      "routes": {"routes": ["GET /api/about"]}}],
        },
    }  # fmt: skip
    clause = await _unjoined_routes(None, "r", view, "What is slow on GET /api/recipes?")
    assert clause == "`GET /api/recipes` joined no handler (no route the index read matches it)"
    assert asked == [{"GET /api/recipes"}]
    # A route its window put on a handler whose row the reader did not rank.
    ranked = await _unjoined_routes(None, "r", view, "What is slow on GET /api/recipes and GET /x?")
    assert ranked == (
        "`GET /api/recipes` joined no handler (no route the index read matches it); "
        "`GET /x` joined a handler whose row is not among the rows read"
    )
    del asked[1:]
    # A route a row is for, or no route at all: nothing to say, nothing read.
    assert await _unjoined_routes(None, "r", view, "What is slow on GET /api/about?") is None
    assert await _unjoined_routes(None, "r", view, "What is slow in production?") is None
    assert len(asked) == 1

    payload = {"answer": "x"}
    block = {
        "asked_route": clause,
        "rows": [{"symbol_id": "app/repo.py::get_one", "share": 0.14}],
        "runs": [{"workload": "production api"}],
        "more": 'get_health(include=["performance"])',
    }
    _lead_with(payload, block)
    assert payload["answer"].startswith(f"{clause}. Measured by stored runtime evidence:")
    assert list(payload["measured"]) == ["asked_route", "rows", "runs", "more"]



async def test_a_route_with_no_row_of_its_own_gets_no_other_rows(monkeypatch):
    """The run's rows are not an unjoined route's: the clause answers alone."""
    import repowise.server.mcp_server.tool_answer.measured as measured

    view = {
        "measured": {
            "rows": [{"symbol_id": "app/repo.py::get_one", "run_id": "p", "share": 0.14}],
            "runs": [{"run_id": "p", "workload_name": "production api"}],
        }
    }
    why = "`GET /api/recipes` joined no handler (no route the index read matches it)"

    async def fake_view(repo, scope, question):
        return view, (), None, True, set(), frozenset(), why

    monkeypatch.setattr(measured, "_measured_view", fake_view)
    payload = {"answer": "x", "confidence": "low"}
    await measured.attach_measured(payload, None, "Why is GET /api/recipes slow?", None)

    clause = f"{why}, so no measured row is known to be under it"
    assert payload["answer"] == f"{clause}. x"
    assert payload["measured"] == {"asked_route": clause, "more": measured._MORE}
    assert list(payload) == ["answer", "measured", "confidence"]

    # A scope's rows still answer, and say whose they are.
    async def scoped_view(repo, scope, question):
        return view, ("app",), None, True, set(), frozenset(), why

    monkeypatch.setattr(measured, "_measured_view", scoped_view)
    scoped = {"answer": "x"}
    await measured.attach_measured(scoped, None, "Why is GET /api/recipes slow?", "app")
    assert scoped["measured"]["asked_route"] == f"{why}, so the rows are the scope's"
    assert [r["symbol_id"] for r in scoped["measured"]["rows"]] == ["app/repo.py::get_one"]


async def test_a_route_question_with_nothing_leading_keeps_the_hint(monkeypatch):
    """Only unit-test rows: the setup hint answers, not the route clause."""
    import repowise.server.mcp_server.tool_answer.measured as measured

    hint = {"status": "no_program_run", "command": "repowise evidence setup --format json"}

    async def fake_view(repo, scope, question):
        return {}, (), hint, True, set(), frozenset(), "`GET /x` is in no stored route window"

    monkeypatch.setattr(measured, "_measured_view", fake_view)
    payload = {"answer": "x"}
    await measured.attach_measured(payload, None, "Why is GET /x slow?", None)
    assert payload == {"answer": "x", "measured": hint}


def _route_and_profile_view(*, served=("GET /departments/{param}",), drives=1.0, inclusive=0.43):
    """r3's shape: a route window row for the handler, and a profile run where
    the handler (self 8%, with callees *inclusive*) drives a template line."""
    handler = "app/views.py::list_officer"
    return {
        "measured": {
            "rows": [
                {
                    "symbol_id": "app/list_officer.html::<template>:27",
                    "run_id": "p",
                    "share": 0.34,
                    "inclusive": 0.34,
                    "caller_shares": {handler: drives},
                },
                {"symbol_id": handler, "run_id": "p", "share": 0.08, "inclusive": inclusive},
                {
                    "symbol_id": "app/db.py::by_state",
                    "run_id": "p",
                    "share": 0.04,
                    "inclusive": 0.04,
                    "caller_shares": {"app/views.py::index": 0.5},
                },
            ],
            "runs": [{"run_id": "p", "workload_name": "production api"}],
        },
        "routes": {
            "rows": [
                {
                    "symbol_id": handler,
                    "run_id": "w",
                    "share": 0.82,
                    "routes": {"routes": list(served), "requests": 199},
                }
            ],
            "runs": [{"run_id": "w", "workload_name": "production api"}],
        },
    }


def _stored_from(view):
    """The costs each profile run of *view* stores, read off its ranked rows."""
    rows = view["measured"]["rows"]
    out = {}
    for own in rows:
        if own.get("inclusive") is None:
            continue
        driven = {
            r["symbol_id"]: r["share"]
            for r in rows
            if r["run_id"] == own["run_id"]
            and (r.get("caller_shares") or {}).get(own["symbol_id"], 0) >= 0.999
        }
        out[(own["run_id"], own["symbol_id"])] = (own["share"], own["inclusive"], driven)
    return out


async def _route_answer(
    monkeypatch, view, driven, question="Why is GET /departments/<int:id> slow?", stored=None
):
    """The answer over *view*; *stored* is ``{(run id, symbol id): (self, inclusive,
    driven)}``, the costs a run stores for the handler and the functions it
    drives whole (``{symbol id: self}``). By default the view's own profile
    rows are what the run stores."""
    import repowise.server.mcp_server.tool_answer.measured as measured

    if stored is None:
        stored = _stored_from(view)

    async def fake_view(repo, scope, q):
        return view, (), None, True, driven, frozenset(), None

    async def fake_cost(repo, run_id, handler):
        found = stored.get((run_id, handler))
        return found and {"share": found[0], "inclusive": found[1], "driven": found[2]}

    monkeypatch.setattr(measured, "_measured_view", fake_view)
    monkeypatch.setattr(measured, "_handler_cost", fake_cost)
    payload = {"answer": "x"}
    await measured.attach_measured(payload, None, question, None)
    return payload


async def test_a_route_with_a_wait_row_omits_the_self_only_explanation(monkeypatch):
    view = _route_and_profile_view(inclusive=0.8)
    row = view["measured"]["rows"][0]
    row.update(share=0.0, wait_share=0.6534, inclusive=0.66)
    payload = await _route_answer(monkeypatch, view, {("p", row["symbol_id"])})
    assert "waits 65%" in payload["answer"]
    assert "named rows explain" not in payload["answer"]
    assert payload["measured"]["rows"][1]["wait_share"] == 0.6534


async def test_a_route_answer_says_how_much_of_the_route_its_rows_explain(monkeypatch):
    """One clause, from one profile run: the handler's self time and the rows it
    drives over its own time with callees. The block itself does not grow."""
    driven = {("p", "app/list_officer.html::<template>:27")}
    payload = await _route_answer(monkeypatch, _route_and_profile_view(inclusive=0.84), driven)
    assert (
        "In profile run `p`, named rows explain about 50% of this route's handler time; the rest is not attributed "
        "to a function named here." in payload["answer"]
    )
    assert set(payload["measured"]) == {"rows", "runs", "more"}
    # Explained in whole: no remainder to name.
    whole = await _route_answer(monkeypatch, _route_and_profile_view(), driven)
    assert (
        "In profile run `p`, named rows explain about 98% of this route's handler time. x"
        in whole["answer"]
    )
    # Only the route's row listed: the handler's own self time over its whole,
    # and the function it drives whole, not listed, is counted apart.
    alone = await _route_answer(monkeypatch, _route_and_profile_view(inclusive=0.84), set())
    assert (
        "In profile run `p`, named rows explain about 10% of this route's handler time; "
        "other functions under it hold about 40% more. x" in alone["answer"]
    )


async def test_no_explained_clause_when_the_share_is_not_sound(monkeypatch):
    """Nothing is said when the denominator is not the asked route's in one run."""
    from repowise.server.mcp_server.tool_answer import measured

    driven = {("p", "app/list_officer.html::<template>:27")}
    # The handler also serves a route not asked: its time is not this route's.
    other = _route_and_profile_view(served=("GET /departments/{param}", "GET /officers"))
    # The handler is not known to drive the listed row.
    undriven = _route_and_profile_view()
    undriven["measured"]["rows"][0]["caller_shares"] = {}
    # No profile row of the handler's own (it ranked below the rows read).
    no_own = _route_and_profile_view()
    del no_own["measured"]["rows"][1]
    # Rows from two profile runs: two wholes.
    two_runs = _route_and_profile_view()
    two_runs["measured"]["rows"][1]["run_id"] = "q"
    # Driven in part: a driver's share is of the row's inclusive time, so the
    # part of its self time under the handler is not known.
    part = _route_and_profile_view(drives=0.5)
    # A statement window's row listed: another window's whole.
    statements = _route_and_profile_view()
    statements["measured"]["rows"][0]["statements"] = {"calls": 9}
    # A profile of another load than the route window's.
    other_load = _route_and_profile_view()
    other_load["measured"]["runs"][0]["workload_name"] = "nightly batch"
    for view in (other, undriven, no_own, two_runs, part, statements, other_load):
        payload = await _route_answer(monkeypatch, view, driven)
        assert "named rows explain" not in payload["answer"]
    # No cost stored for the handler in the run either: nothing to divide by.
    payload = await _route_answer(monkeypatch, no_own, driven, stored={})
    assert "named rows explain" not in payload["answer"]
    # A scope that leaves the route's row out names no handler.
    view = _route_and_profile_view()
    picked = [(view["measured"]["rows"][0], {})]
    assert measured._explained_target(picked, view, {"GET /departments/{param}"}) is None
    # Listed rows from two profile runs, the handler's own in one of them.
    mixed = _route_and_profile_view()
    mixed["measured"]["rows"].append(
        {
            "symbol_id": "app/helpers.py::load",
            "run_id": "q",
            "share": 0.1,
            "caller_shares": {"app/views.py::list_officer": 1.0},
        }
    )
    mixed["measured"]["runs"].append({"run_id": "q", "workload_name": "production api"})
    both = {*driven, ("q", "app/helpers.py::load")}
    payload = await _route_answer(monkeypatch, mixed, both)
    assert "app/helpers.py::load" in payload["answer"]
    assert "named rows explain" not in payload["answer"]
    # One handler serving both asked routes: no one route's time.
    two = _route_and_profile_view(served=("GET /departments/{param}", "GET /officers"))
    payload = await _route_answer(
        monkeypatch, two, driven, "Why are GET /departments/<int:id> and GET /officers slow?"
    )
    assert "named rows explain" not in payload["answer"]
    # Two routes asked, one with a row: "this route" is not one route.
    payload = await _route_answer(
        monkeypatch,
        _route_and_profile_view(),
        driven,
        "Why are GET /departments/<int:id> and GET /officers slow?",
    )
    assert "named rows explain" not in payload["answer"]
    # No route in the question: never.
    payload = await _route_answer(monkeypatch, _route_and_profile_view(), driven, "Why is it slow?")
    assert "named rows explain" not in payload["answer"]
    assert measured._explained_target([], _route_and_profile_view(), {"GET /x"}) is None


def test_the_explained_share_names_its_run_apart_from_every_listed_run():
    """A profile run the block does not list is cut wide enough to name one run."""
    from repowise.server.mcp_server.tool_answer.measured import _shown_run_id

    view = {"measured": {"runs": [{"run_id": "abcdefgh1"}, {"run_id": "abcdefgh2"}]}}
    assert _shown_run_id("abcdefgh1", {"runs": [{"run_id": "w"}]}, view) == "abcdefgh1"
    assert _shown_run_id("abcdefgh1", {"runs": [{"run_id": "abcdefgh1"[:9]}]}, view) == "abcdefgh1"
    assert _shown_run_id("abcdefgh1", {"runs": [{"workload": "x"}]}, {}) == "abcdefgh"


async def test_a_handler_ranked_below_the_rows_read_is_read_from_its_runs_costs(monkeypatch):
    """The handler's shares in the listed rows' run, and the functions it drives
    there, are read from the run's stored costs, ranked or not."""
    handler = "app/views.py::list_officer"
    line = "app/list_officer.html::<template>:27"
    driven = {("p", line)}
    view = _route_and_profile_view()
    del view["measured"]["rows"][1]
    # Two template lines it drives whole that rank nowhere (one through the other).
    costs = {line: 0.34, "app/a.html::<template>:3": 0.2, "app/b.py::count": 0.1}
    stored = {("p", handler): (0.08, 0.84, costs)}
    payload = await _route_answer(monkeypatch, view, driven, stored=stored)
    assert (
        "In profile run `p`, named rows explain about 50% of this route's handler time; "
        "other functions under it hold about 36% more." in payload["answer"]
    )
    # Nothing listed under the route: the one profile run of its workload.
    alone = await _route_answer(monkeypatch, view, set(), stored=stored)
    assert "named rows explain about 10% of this route's handler time; other functions" in (
        alone["answer"]
    )
    # The cost of another run (two wholes) is never read for the listed rows' run.
    other = await _route_answer(monkeypatch, view, driven, stored={("q", handler): stored[("p", handler)]})
    assert "named rows explain" not in other["answer"]
    # Two profile runs of the route's workload and nothing listed: which run is not known.
    view["measured"]["runs"].append({"run_id": "q", "workload_name": "production api"})
    two = await _route_answer(monkeypatch, view, set(), stored=stored)
    assert "named rows explain" not in two["answer"]