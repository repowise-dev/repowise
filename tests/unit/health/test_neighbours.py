"""When an unchanged file's clone answer counts as moved."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from repowise.core.analysis.health.neighbours import (
    StoredFile,
    StoredSignals,
    _clones_moved,
    _weight_known,
)

_PATH = "src/a.py"
_FILE = SimpleNamespace(file_info=SimpleNamespace(path=_PATH, language="python", is_test=False))
_DETAILS = {"worst_clone_co_change": 3}


def _evaluator(*, pairs: list, pct: float | None) -> SimpleNamespace:
    return SimpleNamespace(
        clones=lambda _path: (pairs, pct),
        run=SimpleNamespace(file_disabled=lambda _path: frozenset()),
        git_meta={},
    )


@pytest.mark.parametrize(
    ("triaged", "moved"),
    [
        pytest.param(False, True, id="an open finding goes with its clone"),
        pytest.param(True, False, id="a triaged one stays, and is not moved on every update"),
    ],
)
def test_the_finding_of_a_clone_that_is_gone(triaged: bool, moved: bool) -> None:
    was = StoredFile(False, None, _DETAILS, triaged)
    gone = _evaluator(pairs=[], pct=None)
    assert _clones_moved(gone, StoredSignals({_PATH: was}), _FILE, was) is moved


@pytest.mark.parametrize(
    ("known", "pairs", "answer"),
    [(True, ["pair"], True), (False, ["pair"], False), (False, [], True)],
)
def test_a_weighted_clone_is_only_judged_with_its_co_change_history(
    known: bool, pairs: list, answer: bool
) -> None:
    was = StoredFile(False, 10.0, _DETAILS)
    stored = StoredSignals({_PATH: was}, co_change_known=known)
    assert _weight_known(_evaluator(pairs=pairs, pct=10.0), stored, _FILE, was) is answer
