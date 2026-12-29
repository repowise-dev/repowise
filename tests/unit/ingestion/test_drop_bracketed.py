"""``drop_bracketed`` gives what stripping one nesting level at a time gives."""

from __future__ import annotations

import random
import re

import pytest

from repowise.core.ingestion.source_mask import drop_bracketed


def _level_by_level(text: str, opening: str, closing: str) -> str:
    inner = re.compile(rf"\{opening}[^\{opening}\{closing}]*\{closing}")
    while (shorter := inner.sub("", text)) != text:
        text = shorter
    return text


@pytest.mark.parametrize("pair", ["{}", "()", "<>"])
def test_it_matches_the_level_by_level_result(pair: str) -> None:
    rng = random.Random(7)
    for _ in range(5_000):
        text = "".join(rng.choices(pair + "a,-\n ({<", k=rng.randrange(24)))
        assert drop_bracketed(text, *pair) == _level_by_level(text, *pair), text


@pytest.mark.parametrize(
    ("text", "left"),
    [
        ("a: 1, b: { c: { d: 2 } }, e", "a: 1, b: , e"),
        ("}a{b}c{", "}ac{"),
        ("{{a}", "{"),
        ("no brackets", "no brackets"),
        ("", ""),
    ],
)
def test_a_bracket_without_a_partner_stays(text: str, left: str) -> None:
    assert drop_bracketed(text, "{", "}") == left


def test_a_deep_nesting_is_read() -> None:
    deep = 200_000
    assert drop_bracketed("x" + "{" * deep + "a" + "}" * deep + "y", "{", "}") == "xy"
