"""Synthesis sees each served body's line range, and citing it is not a value claim.

Without the range no provider can cite lines, and agents re-read whole files to
get them. Once answers cite "(line 27)", the number-grounding gate must read
that as a citation, or every value answer that cites its line grades low.
"""

from __future__ import annotations

import pytest

from repowise.server.mcp_server._answer_context import build_context_block
from repowise.server.mcp_server.tool_answer.confidence import (
    _asserted_numbers,
    _ungrounded_numbers,
)


def _hit(start_line: int, source: str) -> dict:
    return {
        "target_path": "pkg/client.py",
        "title": "client",
        "summary": "",
        "symbols": [
            {
                "name": "redirect",
                "kind": "function",
                "signature": "def redirect(url)",
                "start_line": start_line,
                "end_line": start_line + source.count("\n"),
                "source_excerpt": source,
            }
        ],
    }


def test_served_body_carries_its_line_range() -> None:
    src = "def redirect(url):\n    limit = 20\n    return url"
    prompt = build_context_block([_hit(40, src)])
    assert "source (lines 40-42):" in prompt


def test_body_without_a_start_line_has_no_range() -> None:
    hit = _hit(40, "def redirect(url):\n    return url")
    hit["symbols"][0]["start_line"] = 0
    assert "          source:" in build_context_block([hit])


@pytest.mark.parametrize(
    "text",
    [
        "It is defined in `client.py` (line 27).",
        "See lines 26-27.",
        "It reads the flag (`cobra.go`, lines 46 and 55).",
        "Lines 10 to 12 build it.",
        "Defined at answer.py lines 218, 224 and 231.",
        "It is read in `answer.py` (lines 218-224, 230, L240-L242, and 250).",
        "See lines 218, 224, 231.",
        "In a.py, lines 218, 224 and 231 define it.",
        "See lines 55 and 46.",
        "See lines 40 and 52 of a.py.",
        "Lines 40 and 52 set it.",
        "See line 40 and 52 of a.py.",
        "See line 40 and L52 for it.",
        "The body (L40-L52) reads it.",
        "In client.py:27-29 it is set.",
        "In client.py:27–29 it is set.",
    ],
)
def test_line_citations_are_not_asserted_values(text: str) -> None:
    assert _asserted_numbers(text) == set()


def test_values_next_to_citations_are_still_asserted() -> None:
    text = "The limit is 20 (line 41); the line length stays 120."
    assert _asserted_numbers(text) == {"20", "120"}


@pytest.mark.parametrize(
    ("text", "values"),
    [
        ("It reads max lines 500.", {"500"}),
        ("The cursor is set to line 30.", {"30"}),
        ("It waits between lines 10 and 30 seconds.", {"10", "30"}),
        ("Set in client.py (lines 26-27, 50 retries).", {"50"}),
        ("See lines 26-27, and 5 retries follow.", {"5"}),
        ("See lines 26-27 and 50 retries follow.", {"50"}),
        ("See lines 26-27 and 3 retries follow.", {"3"}),
        ("See line 40 and 3 retries follow.", {"3"}),
        ("In a.py, lines 10-12 and 14, and 3 attempts are made.", {"3"}),
        ("The cap is defined in a.py (line 40, 200).", {"200"}),
        ("See lines 26, 27, 1.5 is the default.", {"1.5"}),
    ],
)
def test_a_number_after_line_outside_a_citation_is_asserted(text: str, values: set) -> None:
    assert _asserted_numbers(text) == values


def test_a_cited_value_answer_is_grounded_by_the_body() -> None:
    src = "def redirect(url):\n    limit = 20\n    return url"
    answer = "`limit` is 20, set in `client.py` (line 41)."
    # 41 is only in the prompt's range header, never in the grounding corpus.
    assert _ungrounded_numbers(answer, [_hit(40, src)]) == []
    assert _ungrounded_numbers("`limit` is 30 (line 41).", [_hit(40, src)]) == ["30"]


def test_list_counters_are_not_asserted_values() -> None:
    text = (
        "## 1. Override\n\n"
        "1. **Env:** read it.\n"
        "2) Else the provider default.\n"
        "> 3. Else a fallback."
    )
    assert _asserted_numbers(text) == set()


@pytest.mark.parametrize(
    ("text", "values"),
    [
        ("1. The default is 3.\n2. Else 5.", {"3", "5"}),
        ("The default is\n30 seconds.", {"30"}),
        ("The default timeout is\n30. After that it retries.", {"30"}),
        ("The timeout is set at config.py:12 — 30 seconds by default.", {"30"}),
        ("The limit (client.py:40 - 500 ms) applies.", {"500"}),
        ("3.5 seconds is the default.", {"3.5"}),
    ],
)
def test_values_on_a_numbered_line_are_still_asserted(text: str, values: set) -> None:
    assert _asserted_numbers(text) == values
