"""The one verify line a get_answer reply carries: what it rests on, by path:line."""

from __future__ import annotations

from repowise.server.mcp_server._meta import answer_hint
from repowise.server.mcp_server.tool_answer.projection import project_answer_payload
from repowise.server.mcp_server.tool_answer.verify import (
    NOT_FOUND_STEP,
    Anchor,
    _same_word,
    answer_anchor,
    verify_line,
)

_GUESS = {
    "file": "src/foreman/test_summary.py",
    "why_relevant": "`test_summary.py` defines `PytestSummary`.",
    "score": 4.6,
    "functions": [
        {"name": "PytestSummary", "line": 19},
        {"name": "parse_pytest_summaries", "line": 96},
    ],
}
_OTHER = {
    "file": "src/foreman/runtime.py",
    "why_relevant": "",
    "score": 3.2,
    "functions": [{"name": "FactoryRuntime", "line": 59}],
}


def _keyless(**extra) -> dict:
    return {
        "answer": "",
        "confidence": "low",
        "degraded": "no-llm-provider",
        "retrieval_quality": "weak",
        "best_guesses": [dict(_GUESS), dict(_OTHER)],
        "_meta": {"hint": answer_hint("low", degraded="no-llm-provider", retrieval_quality="weak")},
        **extra,
    }


def test_anchor_takes_the_symbol_the_question_is_about_not_the_files_first():
    anchor = answer_anchor(
        _keyless(), "Which function parses pytest summaries out of worker output?"
    )
    assert anchor == Anchor("src/foreman/test_summary.py", "parse_pytest_summaries", 96)


def test_anchor_gives_no_line_when_no_listed_symbol_is_about_the_question():
    anchor = answer_anchor(_keyless(), "Where are retries counted?")
    assert anchor == Anchor("src/foreman/test_summary.py")


def test_anchor_prefers_a_served_body_with_its_span():
    raw = _keyless(
        symbol_bodies=[{"path": "src/a.py", "name": "run", "lines": [10, 30], "source": "x"}]
    )
    assert answer_anchor(raw, "how does run work") == Anchor("src/a.py", "run", 10, 30)


def test_a_written_answer_rests_on_its_first_citation():
    raw = {
        "answer": "It is built in `build_steering_message` (src/steering.py).",
        "confidence": "medium",
        "citations": ["src/steering.py::build_steering_message", "src/runtime.py"],
        "best_guesses": [{"file": "src/runtime.py", "functions": [{"name": "apply", "line": 4}]}],
        "retrieval": [
            {
                "path": "src/steering.py",
                "key_symbols": [{"name": "build_steering_message", "start_line": 7}],
            }
        ],
    }
    assert answer_anchor(raw, "where is the steering text built") == Anchor(
        "src/steering.py", "build_steering_message", 7
    )


def test_verify_line_by_grade():
    at = Anchor("src/a.py", "run", 12)
    assert verify_line(at, "high") == "Use the answer directly; it rests on `run` at src/a.py:12."
    low = verify_line(at, "low")
    assert low.startswith("Verify by reading `run` at src/a.py:12;")
    assert "search_codebase" in low and "rather" not in low
    served = verify_line(Anchor("src/a.py", "run", 12, 40), "medium")
    assert "symbol_bodies serves `run` (src/a.py:12-40)" in served


def test_ranked_keyless_reply_names_the_line_in_place_of_refine():
    out = project_answer_payload(_keyless(), question="Which function parses pytest summaries?")
    assert "src/foreman/test_summary.py:96" in out["answer"]
    assert "refine with search_codebase" not in out["answer"]
    assert "next_action_hint" not in out and "hint" not in out.get("_meta", {})


def test_verify_line_replaces_the_generic_low_hint_on_a_written_answer():
    raw = {
        "answer": "Steering text comes from `build_steering_message`.",
        "confidence": "low",
        "citations": ["src/steering.py"],
        "retrieval": [
            {
                "path": "src/steering.py",
                "key_symbols": [{"name": "build_steering_message", "start_line": 7}],
            }
        ],
        "_meta": {"hint": answer_hint("low")},
    }
    out = project_answer_payload(raw, question="where is the steering message built")
    assert out["next_action_hint"].startswith(
        "Verify by reading `build_steering_message` at src/steering.py:7;"
    )
    assert "hint" not in out["_meta"]


def test_a_specific_hint_is_kept():
    raw = {
        "answer": "x",
        "confidence": "medium",
        "citations": ["src/a.py"],
        "next_action_hint": "call get_symbol id='src/a.py::run' for the withheld body",
        "_meta": {"hint": answer_hint("low")},
    }
    out = project_answer_payload(raw, question="how does run work")
    assert out["next_action_hint"] == "call get_symbol id='src/a.py::run' for the withheld body"
    # One next step: the generic hint does not sit beside the specific one.
    assert "hint" not in out.get("_meta", {})


def test_reply_naming_no_file_keeps_the_generic_step():
    out = project_answer_payload({"answer": "x", "confidence": "high"}, question="q")
    assert out["next_action_hint"] == "Use the answer and citations directly."


def test_string_rows_name_the_file_without_a_line():
    anchor = answer_anchor({"best_guesses": ["a.py"], "degraded": "x"}, "how does a work")
    assert anchor == Anchor("a.py")


def test_unrelated_words_sharing_a_prefix_do_not_match():
    assert _same_word("parses", "parse") and _same_word("summaries", "summary")
    assert not _same_word("retries", "retrieve")


def test_rows_naming_their_file_by_source_path_anchor_like_path_rows():
    by_path = {
        "answer": "x",
        "citations": [{"path": "src/a.py"}],
        "retrieval": [{"path": "src/a.py", "key_symbols": [{"name": "run", "start_line": 10}]}],
    }
    by_source = {
        "answer": "x",
        "citations": [{"source_path": "src/a.py"}],
        "retrieval": [
            {"source_path": "src/a.py", "key_symbols": [{"name": "run", "start_line": 10}]}
        ],
    }
    expected = Anchor("src/a.py", "run", 10)
    assert answer_anchor(by_path, "how does run work") == expected
    assert answer_anchor(by_source, "how does run work") == expected


def test_a_written_answer_rests_on_the_cited_file_it_writes_first():
    # Retrieval ranked the attribution file first; the answer leads with the solver
    # and says the other file only attributes the result.
    raw = {
        "answer": (
            "The plan comes from `Solver.solve` in `src/opt/solver.py`. "
            "`attribute` in `src/report/attribution.py` only splits the result per device."
        ),
        "confidence": "low",
        "citations": ["src/report/attribution.py", "src/opt/solver.py"],
    }
    assert answer_anchor(raw, "how is the plan computed") == Anchor("src/opt/solver.py")


def test_a_directory_counts_only_where_it_is_written_whole():
    raw = {
        "answer": "Providers live in `src/plugins/host.rs`; the trait is in `src/core.rs`.",
        "citations": ["src/core.rs", "src/plugins"],
    }
    assert answer_anchor(raw, "where are providers") == Anchor("src/core.rs")


def test_ids_that_are_not_paths_never_lead():
    raw = {
        "answer": "Covered by the overview (`myrepo`) and `src/a.py`.",
        "citations": ["decision:3cd782f3", "myrepo", "src/a.py"],
    }
    assert answer_anchor(raw, "how does a work") == Anchor("src/a.py")


def test_a_not_found_answer_names_no_file_to_verify():
    raw = {
        "answer": "This was not found in the evidence. The retrieved files cover `src/cli/schema.py`.",
        "confidence": "low",
        "citations": ["src/cli/schema.py"],
        "_meta": {"hint": answer_hint("low")},
    }
    assert answer_anchor(raw, "how are subscriptions handled") is None
    out = project_answer_payload(raw, question="how are subscriptions handled")
    assert out["next_action_hint"] == NOT_FOUND_STEP
    assert "hint" not in out.get("_meta", {})
    assert "src/cli/schema.py" not in out["next_action_hint"]


def test_a_gap_in_an_answer_that_goes_on_is_not_a_not_found():
    raw = {
        "answer": "`BOOT_MACRO` was not found in the evidence. The mode starts in `src/mode.cpp`.",
        "citations": ["src/mode.cpp"],
    }
    assert answer_anchor(raw, "where does the mode start") == Anchor("src/mode.cpp")


def test_a_not_found_opener_that_names_a_file_still_answers():
    for answer in (
        "Not found: the function is in `src/a.py`.",
        "None of the retrieved files define it, however src/a.py does.",
    ):
        raw = {"answer": answer, "citations": ["src/b.py", "src/a.py"]}
        assert answer_anchor(raw, "where is it") == Anchor("src/a.py")


def test_a_file_written_by_its_name_alone_counts_when_no_other_row_shares_it():
    raw = {
        "answer": "The plan is computed in `solver.py` and logged by `src/report.py`.",
        "citations": ["src/report.py", "src/opt/solver.py"],
    }
    assert answer_anchor(raw, "how is the plan computed") == Anchor("src/opt/solver.py")


def test_a_not_found_naming_only_a_symbol_or_in_markdown_is_still_not_found():
    for answer in (
        "Not found in the evidence for `Worker.run`.",
        "**Not found** in the evidence.",
    ):
        raw = {"answer": answer, "citations": ["src/worker.py"]}
        assert answer_anchor(raw, "how does the worker retry") is None


def test_an_extensionless_cited_file_still_anchors():
    raw = {"answer": "The targets are in the Makefile.", "citations": ["decision:12", "Makefile"]}
    assert answer_anchor(raw, "which targets build it") == Anchor("Makefile")


def test_none_of_the_retrieved_files_is_a_not_found_unless_it_names_one():
    miss = {
        "answer": "None of the retrieved files contain the retry policy.",
        "citations": ["src/report.py"],
    }
    assert answer_anchor(miss, "where is the retry policy") is None
    told = {
        "answer": "None of the retrieved workers retry by default. See `src/solver.py`.",
        "citations": ["src/solver.py"],
    }
    assert answer_anchor(told, "do workers retry") == Anchor("src/solver.py")


def test_two_rows_of_one_file_keep_its_name_unique():
    raw = {
        "answer": "Start in solver.py, check src/report.py, then return to src/solver.py.",
        "citations": ["src/report.py", "src/solver.py::solve", "src/solver.py::retry"],
    }
    assert answer_anchor(raw, "how is it solved").path == "src/solver.py"


def test_a_bold_not_found_ends_its_sentence_inside_the_markers():
    raw = {
        "answer": "**Not found.** The retrieved files cover `src/cli/schema.py`.",
        "citations": ["src/cli/schema.py"],
    }
    assert answer_anchor(raw, "how are subscriptions handled") is None


def test_a_page_id_in_a_not_found_sentence_is_not_a_file():
    raw = {
        "answer": "Not found in onboarding/active_landscape or the files retrieved.",
        "citations": ["onboarding/active_landscape", "src/app.py"],
    }
    assert answer_anchor(raw, "how are subscriptions handled") is None
