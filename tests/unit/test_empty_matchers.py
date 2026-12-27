"""Which matchers of a rule file cover nothing, and what is said about them."""

from __future__ import annotations

import pytest

from repowise.core.empty_matchers import Matcher, check_matchers

NAMES = ["orders", "payments", "libs/ledger", "web-shop", "web-admin"]


def _check(*texts: str, items=NAMES, missing=None):
    matchers = [Matcher("Rule r", t, lambda name, t=t: name == t, NAMES) for t in texts]
    return check_matchers(matchers, items, noun="service", missing=missing)


def test_only_a_matcher_that_covers_nothing_is_named():
    check = _check("orders", "paymets")
    assert [one.text for one in check.empty] == ["paymets"]
    assert check.lines() == ["Rule r: 'paymets' matches no service. Did you mean 'payments'?"]
    assert _check("orders").lines() == []


@pytest.mark.parametrize(
    ("text", "meant"),
    [
        ("payment", "payments"),
        ("ledger", "libs/ledger"),  # the name gained a folder
        ("LEDGER", "libs/ledger"),
        ("web", ""),  # part of two longer names
        ("admin", ""),  # part of another thing's name
        ("zzz", ""),
        ("pay*", ""),  # a pattern is not a name
    ],
)
def test_a_name_is_suggested_only_when_one_is_clear(text, meant):
    assert _check(text).empty[0].suggestion == meant


@pytest.mark.parametrize(("items", "missing"), [([], None), (NAMES, "no index")])
def test_names_that_were_not_loaded_are_not_reported_missing(items, missing):
    check = _check("paymets", "zzz", items=items, missing=missing)
    assert check.empty == ()
    assert check.lines() == [
        "Not checked whether every rule name matches a service: "
        f"{missing or 'no service is known'}."
    ]
