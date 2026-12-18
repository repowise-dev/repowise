"""Unit predicates the backlog reads, the ``dep.tests_first`` test units, and the dependency edges.

Pure functions over unit and package dicts of the document shape in
:mod:`.model`. Nothing here reads the index.
"""

from __future__ import annotations

import copy
from collections import defaultdict
from collections.abc import Container, Iterable, Iterator, Mapping
from typing import Any

from repowise.core.report.remediation.model import DEPENDENCY_RULES, Dependency, Unit, unit_id

#: Themes whose untested target function gets a characterization-test unit first.
TESTS_FIRST_THEMES = ("complexity", "structure")
#: Basis paths are capped per function, as the sizing method caps CCN.
MAX_BASIS_PATHS = 20
#: A characterization unit of up to this many basis paths is bucket S, else M.
_S_BASIS_PATHS = 5
#: Plan kinds that act on a whole file and wait for a cycle in it to be broken.
SPLIT_KINDS = ("split_file", "extract_class")
BREAK_CYCLE = "break_cycle"

_Edge = tuple[str, str, str]  # (from package, to package, rule)


# ---------------------------------------------------------------------------
# Unit predicates
# ---------------------------------------------------------------------------


def target(unit: Unit) -> tuple[str, str | None]:
    """The unit's first location as ``(path, symbol)``."""
    loc = (unit.get("locations") or [{}])[0]
    return loc.get("path") or "", loc.get("symbol")


def extra(unit: Unit) -> dict[str, Any]:
    return unit["facts"].get("extra") or {}


def is_open(unit: Unit) -> bool:
    """Only open units are sold. A marked unit stays in the document, counted."""
    return unit.get("status", "open") == "open"


def is_live_secret(unit: Unit) -> bool:
    """A secret unit (sized by distinct secrets), as opposed to a security code kind."""
    return unit["theme"] == "security" and (
        unit["size"].get("driver") == "secrets" or "secrets" in extra(unit)
    )


def is_tested(unit: Unit) -> bool:
    """A test reaches the unit: a reaching test file, a count, or measured coverage."""
    facts = unit["facts"]
    coverage = facts.get("coverage") or {}
    measured = coverage.get("basis") == "measured" and (coverage.get("pct") or 0) > 0
    return bool(
        (unit.get("tests") or {}).get("reaching") or facts.get("reaching_tests") or measured
    )


def _untested(unit: Unit) -> bool:
    tests = unit.get("tests") or {}
    if "missing" in tests:
        return bool(tests["missing"])
    return not is_tested(unit)


# ---------------------------------------------------------------------------
# dep.tests_first: characterization-test units
# ---------------------------------------------------------------------------


def _basis_paths(facts: dict[str, Any]) -> int:
    return min(max(int(facts.get("ccn") or 1), 1), MAX_BASIS_PATHS)


def _test_notes(source: Unit, name: str) -> tuple[str, str]:
    """The risk line and first step of a characterization unit for *source*."""
    coverage = source["facts"].get("coverage") or {}
    how = "measured coverage" if coverage.get("basis") == "measured" else "graph"
    nearest = (source.get("tests") or {}).get("nearest_test_file")
    step = f"Write tests that pin the current behaviour of {name}"
    return f"No test reaches {name} ({how})", step + (f" in {nearest}" if nearest else "")


def _characterization_unit(source: Unit) -> Unit:
    path, symbol = target(source)
    name = symbol or path
    identity = f"{path}::{symbol}" if symbol else path
    facts = source["facts"]
    paths = _basis_paths(facts)
    coverage = facts.get("coverage") or {"pct": None, "basis": "none"}
    risk, step = _test_notes(source, name)
    same = ("ccn", "language", "origin", "hotspot", "fix_count_6m", "churn_90d")
    kept = {k: facts[k] for k in same if k in facts}
    return {
        "id": unit_id(source["repo"], "tests", "characterization", identity),
        "repo": source["repo"],
        "component": source.get("component"),
        "theme": "tests",
        "kind": "characterization",
        "rule": "dep.tests_first",
        "layer": "coverage",
        "identity": identity,
        "title": f"Characterization tests for {name}",
        "locations": [dict((source.get("locations") or [{"path": path}])[0])],
        "facts": {**kept, "coverage": coverage, "extra": {"basis_paths": paths}},
        "basis": "inferred",
        "confidence": source["confidence"],
        "size": {
            "driver": "basis_paths",
            "value": paths,
            "bucket": "S" if paths <= _S_BASIS_PATHS else "M",
        },
        "effort": None,
        "risk_if_not_done": [risk],
        "tests": {
            "reaching": [],
            "basis": coverage.get("basis") or "none",
            "missing": True,
            "nearest_test_file": (source.get("tests") or {}).get("nearest_test_file"),
        },
        "plan": None,
        "first_step": step,
        "safe_to_delete": False,
        "status": "open",
    }


def _needs_tests_first(unit: Unit) -> bool:
    return (
        unit["theme"] in TESTS_FIRST_THEMES
        and is_open(unit)
        and bool(target(unit)[0])
        and _untested(unit)
    )


def _tests_by_target(units: list[Unit]) -> dict[tuple[str, str, str | None], Unit]:
    """The tests unit per ``(repo, path, symbol)``, an open one before a marked one."""
    out: dict[tuple[str, str, str | None], Unit] = {}
    for unit in sorted(units, key=lambda u: (not is_open(u), u["id"])):
        if unit["theme"] == "tests":
            out.setdefault((unit["repo"], *target(unit)), unit)
    return out


def link_tests_first(units: Iterable[Unit]) -> list[Unit]:
    """Copies of *units*, plus one characterization-test unit per untested target function.

    A ``complexity`` or ``structure`` unit no test reaches gets a ``tests``
    unit for the same function (reused when the source layer already has
    one for it), and records its id in ``facts.extra["tests_unit"]``. A sizer
    reads that key to count the test work once (``m_tests`` 1.0). Idempotent:
    a second call adds nothing. Run it before sizing so the sizer sees the
    links; :func:`~.backlog.plan_backlog` runs it again either way.

    A target whose tests unit a reviewer marked (``ack``, ``false_positive``)
    gets no link and no new unit: the test work is not funded, so the sizer
    keeps the untested multiplier. The result is ordered by unit id.
    """
    out = sorted((copy.deepcopy(u) for u in units), key=lambda u: u["id"])
    by_target = _tests_by_target(out)
    for unit in [u for u in out if _needs_tests_first(u)]:
        key = (unit["repo"], *target(unit))
        test_unit = by_target.get(key)
        if test_unit is None:
            test_unit = by_target[key] = _characterization_unit(unit)
            out.append(test_unit)
        elif not is_open(test_unit):
            continue
        facts = unit["facts"]
        facts["extra"] = {**(facts.get("extra") or {}), "tests_unit": test_unit["id"]}
    return sorted(out, key=lambda u: u["id"])


# ---------------------------------------------------------------------------
# Dependency edges
# ---------------------------------------------------------------------------


def _tests_first(units: list[Unit], pkg: Mapping[str, str]) -> Iterator[_Edge]:
    for unit in units:
        test_id = extra(unit).get("tests_unit")
        if unit["theme"] in TESTS_FIRST_THEMES and test_id in pkg:
            yield pkg[unit["id"]], pkg[test_id], "dep.tests_first"


def _dead_first(units: list[Unit], pkg: Mapping[str, str]) -> Iterator[_Edge]:
    dead: dict[tuple[str, str | None], set[str]] = defaultdict(set)
    for unit in units:
        if unit["theme"] == "dead-code":
            dead[(unit["repo"], unit.get("component") or None)].add(pkg[unit["id"]])
    for unit in units:
        if unit["theme"] in TESTS_FIRST_THEMES:
            for to in dead.get((unit["repo"], unit.get("component") or None), ()):
                yield pkg[unit["id"]], to, "dep.dead_first"


def _secrets_first(units: list[Unit], pkg: Mapping[str, str]) -> Iterator[_Edge]:
    secret_pkgs: dict[str, set[str]] = defaultdict(set)
    for unit in units:
        if is_live_secret(unit):
            secret_pkgs[unit["repo"]].add(pkg[unit["id"]])
    holders = set().union(*secret_pkgs.values()) if secret_pkgs else set()
    for unit in units:
        frm = pkg[unit["id"]]
        if frm not in holders:
            for to in secret_pkgs.get(unit["repo"], ()):
                yield frm, to, "dep.secrets_first"


def _breakers(units: list[Unit], pkg: Mapping[str, str]) -> dict[str, dict[str, set[str]]]:
    """Per repo, each Break Cycle package and the files its units touch."""
    out: dict[str, dict[str, set[str]]] = defaultdict(dict)
    for unit in units:
        if unit["kind"] == BREAK_CYCLE:
            paths = {loc.get("path") or "" for loc in unit.get("locations") or ()}
            out[unit["repo"]].setdefault(pkg[unit["id"]], set()).update(paths)
    return out


def _cycle_before_split(
    units: list[Unit], pkg: Mapping[str, str], cycle_files: Mapping[str, frozenset[str]]
) -> Iterator[_Edge]:
    breakers = _breakers(units, pkg)
    for unit in units:
        path = target(unit)[0]
        if unit["kind"] not in SPLIT_KINDS or path not in cycle_files.get(unit["repo"], ()):
            continue
        for to, paths in breakers.get(unit["repo"], {}).items():
            if path in paths:
                yield pkg[unit["id"]], to, "dep.cycle_before_split"


def _reaches(edges: Mapping[str, Mapping[str, str]], start: str, goal: str) -> bool:
    """Whether *goal* is reachable from *start* over *edges*."""
    seen, stack = {start}, [start]
    while stack:
        node = stack.pop()
        if node == goal:
            return True
        for nxt in edges.get(node, {}):
            if nxt not in seen:
                seen.add(nxt)
                stack.append(nxt)
    return False


def dependency_edges(
    units: list[Unit],
    pkg: Mapping[str, str],
    cycle_files: Mapping[str, frozenset[str]],
    *,
    sources: Container[str] | None = None,
) -> dict[str, list[Dependency]]:
    """``package id -> depends_on`` over the packaged *units* (``pkg``: unit id to package id).

    One edge per target package, with the first rule in :data:`DEPENDENCY_RULES`
    order that put it there. Self edges are dropped, and so is an edge that
    would close a loop (two packages each holding the other's prerequisite):
    the earlier rule, then the earlier package id, wins. *sources* limits the
    packages that get edges (a re-run's new ones: a frozen package keeps its own,
    so an edge it will not get must not close a loop).
    """
    sold = [u for u in units if u["id"] in pkg]
    # Sorted inside each rule: the loop guard keeps the first edge it sees.
    edges = [
        *sorted(_tests_first(sold, pkg)),
        *sorted(_dead_first(sold, pkg)),
        *sorted(_secrets_first(sold, pkg)),
        *sorted(_cycle_before_split(sold, pkg, cycle_files)),
    ]
    chosen: dict[str, dict[str, Any]] = defaultdict(dict)
    for frm, to, rule in edges:
        if sources is not None and frm not in sources:
            continue
        if frm != to and to not in chosen[frm] and not _reaches(chosen, to, frm):
            chosen[frm][to] = rule
    rank = {rule: i for i, rule in enumerate(DEPENDENCY_RULES)}
    return {
        frm: [
            Dependency(package=to, rule=rule)
            for to, rule in sorted(targets.items(), key=lambda kv: (rank[kv[1]], kv[0]))
        ]
        for frm, targets in chosen.items()
    }
