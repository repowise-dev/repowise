"""An update after a commit that reaches files it does not touch stores a fresh index.

``update_parity/scenarios.py`` has the commits, ``update_parity/known_differences.py`` what
may differ and the ``FINDINGS``: differences that are bugs, whose commits fail as expected.
"""

from __future__ import annotations

import pytest

from .update_parity.fixture_repo import branch, build
from .update_parity.known_differences import FINDINGS, IN_SCENARIOS, KNOWN, matches
from .update_parity.replays import PYTEST_TIMEOUT, Replayed, replay, shown
from .update_parity.scenarios import BASE, SCENARIOS

# The replay runs inside the first test that asks for it.
pytestmark = pytest.mark.timeout(PYTEST_TIMEOUT)

_COMMITS = {commit.name: commit for scenario in SCENARIOS for commit in scenario}


def _findings(name: str) -> list[str]:
    return [known.reason for known in FINDINGS if name in (known.steps or ())]


def _marked(name: str):
    reasons = _findings(name)
    marks = [pytest.mark.xfail(strict=True, reason="; ".join(reasons))] if reasons else []
    return pytest.param(name, marks=marks, id=name)


@pytest.fixture(scope="module")
def replays(request, tmp_path_factory: pytest.TempPathFactory) -> dict[str, Replayed]:
    """Only the scenarios of the selected tests, so ``-k`` runs one in about a minute."""
    asked = set()
    for item in request.session.items:
        if item.path == request.path:
            # A test without a commit of its own reads them all.
            asked |= {item.callspec.params["name"]} if hasattr(item, "callspec") else set(_COMMITS)
    out = tmp_path_factory.mktemp("update_scenarios")
    first = build(out / "source", BASE)[-1]
    chains = []
    for scenario in SCENARIOS:
        if asked.isdisjoint(commit.name for commit in scenario):
            continue
        made = branch(out / "source", first, [(commit.edit, commit.drops) for commit in scenario])
        steps = [(c.name, sha, c.killed_at) for c, sha in zip(scenario, made, strict=True)]
        chains.append((first, steps))
    return replay(out, chains)


_KNOWN = (*KNOWN, *IN_SCENARIOS)


@pytest.mark.parametrize("name", _COMMITS)
def test_the_commit_moves_a_file_it_does_not_touch(replays, name: str) -> None:
    replayed, commit = replays[name], _COMMITS[name]
    for label, path in commit.moves:
        assert path not in replayed.changed
        assert any(
            matches(label, d.label) and path in d.row for d in replayed.moved
        ), f"{label} of {path} stays. What {name} moves:\n{shown(replayed.moved)}"


@pytest.mark.parametrize("name", [_marked(name) for name in _COMMITS])
def test_an_update_stores_what_a_fresh_index_stores(replays, name: str) -> None:
    new = replays[name].unlisted(_KNOWN)
    assert not new, f"{len(new)} new differences after {name}:\n{shown(new)}"


@pytest.mark.parametrize("name", [name for name in _COMMITS if _findings(name)])
def test_a_commit_with_a_finding_differs_in_nothing_else(replays, name: str) -> None:
    labels = [p for k in FINDINGS if name in (k.steps or ()) for p in k.labels]
    new = replays[name].unlisted(_KNOWN)
    more = [d for d in new if not any(matches(p, d.label) for p in labels)]
    assert not more, f"{len(more)} new differences after {name}:\n{shown(more)}"
    gone = [p for p in labels if not any(matches(p, d.label) for d in new)]
    assert not gone, f"Fixed? Take {name} off these in FINDINGS: {gone}"


def test_every_difference_of_the_scenarios_still_occurs(replays) -> None:
    gone = [
        pattern
        for known in IN_SCENARIOS
        for pattern in known.labels
        if not any(
            matches(pattern, found.label) and known.covers(found, name, replays[name].stores)
            for name in _COMMITS
            for found in replays[name].compared[0]
        )
    ]
    assert not gone, f"Fixed? Take these off known_differences.py: {gone}"
