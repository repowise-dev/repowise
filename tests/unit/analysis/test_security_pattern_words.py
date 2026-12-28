"""The word lookup in front of the security patterns never hides a match.

``matches_any_pattern`` skips a pattern when the source holds none of its words,
so every string a pattern can match must hold one. That is read from the
compiled pattern, not from examples: a new or changed pattern whose words no
longer cover it fails here.
"""

from __future__ import annotations

import re
import sys
from re import _constants as sre
from re import _parser as sre_parser

import pytest

from repowise.core.analysis.security import patterns
from repowise.core.analysis.security.patterns import (
    _ANY_PATTERN,
    _CALL_KINDS,
    _KIND_WORDS,
    _PATTERNS,
    matches_any_pattern,
)
from tests.unit.analysis.test_security_scan_golden import CASES

_SEARCHED = [(p, kind) for p, kind, _ in _PATTERNS if kind not in _CALL_KINDS]
_ANYTHING = "\0"  # stands for text the pattern leaves open
_FOUND = "\1"  # stands for a string that already holds a word


def _shapes(tree, words: tuple[str, ...]) -> set[str]:
    """Every shape a match of *tree* can take, lowercase, with open parts as ``_ANYTHING``."""
    shapes = {""}
    for op, arg in tree:
        shapes = {_cut(a + b, words) for a in shapes for b in _parts(op, arg, words)}
    return shapes


def _cut(shape: str, words: tuple[str, ...]) -> str:
    return _FOUND if _FOUND in shape or any(word in shape for word in words) else shape


def _parts(op, arg, words: tuple[str, ...]) -> set[str]:
    if op is sre.LITERAL:
        return {chr(arg).lower()}
    if op is sre.IN and len(arg) <= 8 and all(o is sre.LITERAL for o, _ in arg):
        return {chr(c).lower() for _, c in arg}
    if op is sre.BRANCH:
        return set().union(*(_shapes(branch, words) for branch in arg[1]))
    if op is sre.SUBPATTERN:
        return _shapes(arg[-1], words)
    if op in (sre.MAX_REPEAT, sre.MIN_REPEAT):
        low, high, item = arg
        some = _shapes(item, words) if (low, high) in ((0, 1), (1, 1)) else {_ANYTHING}
        return some | {""} if low == 0 else some
    if op in (sre.AT, sre.ASSERT, sre.ASSERT_NOT):
        return {""}
    return {_ANYTHING}


@pytest.mark.parametrize(("pattern", "kind"), _SEARCHED, ids=[k for _, k in _SEARCHED])
def test_every_match_of_a_pattern_holds_one_of_its_words(pattern: re.Pattern, kind: str):
    words = _KIND_WORDS.get(kind)
    assert words, f"{kind} has no words, so every file is searched for it"
    assert all(word == word.lower() and word.isascii() and word.isprintable() for word in words)
    # The proof reads the pattern's text alone, as ``_ANY_PATTERN`` does.
    assert pattern.flags == re.UNICODE
    assert not {_ANYTHING, _FOUND} & set(pattern.pattern)
    assert _shapes(sre_parser.parse(pattern.pattern), words) == {_FOUND}


def test_the_check_sees_a_match_without_a_word():
    tree = sre_parser.parse(r"(?i:api_?key|secret)\s*=")
    assert _shapes(tree, ("api_key", "secret")) == {_FOUND, "apikey" + _ANYTHING + "=", "apikey="}


def test_words_belong_to_searched_kinds():
    assert set(_KIND_WORDS) <= {kind for _, kind in _SEARCHED}


def test_a_kind_without_words_is_always_searched(monkeypatch):
    monkeypatch.delitem(patterns._KIND_WORDS, "os_system")
    assert matches_any_pattern("os.system(x)")


def test_the_odd_case_letters_are_all_there_are():
    odd = {
        ch
        for ch in map(chr, range(128, sys.maxunicode + 1))
        if re.match("(?i:[a-z0-9])", ch) and not re.match("[a-z0-9]$", ch.lower())
    }
    assert odd == set(patterns._ODD_CASE_LETTERS)


@pytest.mark.parametrize("name", CASES)
def test_the_lookup_answers_as_the_joined_pattern(name: str):
    source = CASES[name][1]
    variants = [source, source.upper(), source.lower(), source.swapcase(), source.strip()]
    variants += [source.replace("s", "\u017f"), source.replace("i", "\u0131"), "\ufeff" + source]
    for text in variants:
        assert matches_any_pattern(text) == bool(_ANY_PATTERN.search(text))
