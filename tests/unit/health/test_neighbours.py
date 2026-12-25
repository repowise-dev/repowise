"""When an unchanged file's clone answer counts as moved."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from repowise.core.analysis.health.duplication.detector import ClonePair
from repowise.core.analysis.health.neighbours import (
    StoredFile,
    StoredSignals,
    _moved_markers,
)

_PATH = "src/a.py"
_DETAILS = {"worst_clone_co_change": 3}


def _evaluator(*, pairs: list, pct: float | None) -> SimpleNamespace:
    return SimpleNamespace(
        clones=lambda _path: (pairs, pct),
        run=SimpleNamespace(file_disabled=lambda _path: frozenset()),
        git_meta={},
    )


def _moved(was: StoredFile, *, pairs: list, is_test: bool = False, known: bool = False) -> set[str]:
    file = SimpleNamespace(
        file_info=SimpleNamespace(path=_PATH, language="python", is_test=is_test)
    )
    evaluator = SimpleNamespace(
        clones=lambda _path: (pairs, was.duplication_pct),
        paired_tests={_PATH},
        run=SimpleNamespace(file_disabled=lambda _path: frozenset()),
    )
    stored = StoredSignals({_PATH: was, "src/same.py": was}, co_change_known=known)
    return set(_moved_markers(evaluator, stored, file, was, compared=True))


def _pair(partner: str) -> ClonePair:
    return ClonePair(_PATH, partner, 1, 40, 1, 40, 200, 40)


@pytest.mark.parametrize(
    ("triaged", "moved"),
    [
        pytest.param(False, {"dry_violation"}, id="an open finding goes with its clone"),
        pytest.param(True, set(), id="a triaged one stays, and is not moved on every update"),
    ],
)
def test_the_finding_of_a_clone_that_is_gone(triaged: bool, moved: set[str]) -> None:
    assert _moved(StoredFile(True, None, _DETAILS, triaged), pairs=[]) == moved


@pytest.mark.parametrize(("known", "moved"), [(True, {"dry_violation"}), (False, set())])
def test_a_weighted_clone_is_only_judged_with_its_co_change_history(
    known: bool, moved: set[str]
) -> None:
    was = StoredFile(True, 10.0, _DETAILS)
    assert _moved(was, pairs=[_pair("src/same.py")], known=known) == moved


@pytest.mark.parametrize(
    ("before", "now", "moved"),
    [
        ("src/same.py", "src/same.py", set()),
        ("src/same.py", "src/edited.py", {"duplicated_assertion_block"}),
        ("src/edited.py", "src/same.py", {"duplicated_assertion_block"}),
    ],
)
def test_assertion_blocks_follow_an_edited_partner_past_or_present(
    before: str, now: str, moved: set[str]
) -> None:
    was = StoredFile(True, 5.0, assertion_partners=frozenset({before}))
    assert _moved(was, pairs=[_pair(now)], is_test=True) - {"dry_violation"} == moved
