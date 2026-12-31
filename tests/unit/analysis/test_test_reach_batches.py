"""Many seeds in one walk get the answers each has alone, by the definition of a hop."""

from __future__ import annotations

import random

import pytest

from repowise.core.analysis.test_reach import walk
from repowise.core.analysis.test_reach.maps import ImportGraph, WalkMaps, run
from repowise.core.analysis.test_reach.walk import call_walk, import_walk
from repowise.core.ingestion.symbol_identity import file_of_symbol


def _reversed(edges):
    into: dict[str, list[str]] = {}
    for source, target in edges:
        into.setdefault(target, []).append(source)
    return {target: tuple(sources) for target, sources in into.items()}


def _random_maps(rng: random.Random) -> WalkMaps:
    files = [f"src/m{i}.py" for i in range(rng.randint(2, 8))]
    tests = [f"tests/test_{i}.py" for i in range(rng.randint(1, 4))]
    symbols = [f"{f}::{name}" for f in files + tests for name in "abc"[: rng.randint(1, 3)]]
    calls = {(rng.choice(symbols), rng.choice(symbols)) for _ in range(rng.randint(4, 40))}
    imports = {(rng.choice(files + tests), rng.choice(files + tests)) for _ in range(20)}
    declares: dict[str, tuple[str, ...]] = {}
    for symbol in symbols:
        declares[file_of_symbol(symbol)] = (*declares.get(file_of_symbol(symbol), ()), symbol)
    return WalkMaps(
        declares,
        _reversed(calls),
        ImportGraph(_reversed(imports)),
        frozenset(files + tests),
        frozenset(tests),
    )


def _calls_by_definition(maps: WalkMaps, seed: str, start: set[str], depth: int, avoid, cap):
    """``{test: (fewest hops, distinct callers at that distance)}`` for one seed entering
    at the symbols of *start*."""
    found: dict[str, tuple[int, int]] = {}
    level = seen = start
    for hops in range(1, depth + 1):
        into = [maps.callers.get(node, ()) for node in level]
        callers = {c for who in into if cap is None or len(who) <= cap for c in who}
        at_tests: dict[str, int] = {}
        for caller in callers:
            if (owner := file_of_symbol(caller)) in maps.test_files:
                at_tests[owner] = at_tests.get(owner, 0) + 1
        found = {test: (hops, count) for test, count in at_tests.items()} | found
        level = {
            caller
            for caller in callers - seen
            if (owner := file_of_symbol(caller)) not in maps.test_files
            and (owner not in avoid or owner == seed)
        }
        seen = seen | level
    return found


@pytest.mark.parametrize("per_walk", [2, 2048])
def test_a_batch_of_seeds_gets_what_each_seed_gets_alone(monkeypatch, per_walk: int) -> None:
    """Also when the seeds are more than one walk carries."""
    monkeypatch.setattr(walk, "SEEDS_PER_WALK", per_walk)
    met = 0
    for number in range(200):
        rng = random.Random(number)
        maps = _random_maps(rng)
        seeds = sorted(maps.files)
        depth = rng.randint(1, 5)
        avoid = set(rng.sample(seeds, 1)) if number % 2 else set()
        cap = rng.choice([None, 1, 2])
        # A label standing for two files, and a file entered at one of its symbols.
        groups = {"group": rng.sample(seeds, 2)}
        named = rng.choice(seeds)
        symbol_seeds = {named: maps.declares[named][:1]} if number % 3 else None
        start = {seed: set(maps.declares[seed]) for seed in seeds}
        start |= {seed: set(ids) for seed, ids in (symbol_seeds or {}).items()}
        start["group"] = {s for file in groups["group"] for s in maps.declares[file]}

        batch = run(
            call_walk(
                [*seeds, "group"],
                maps.test_files,
                depth,
                symbol_seeds=symbol_seeds,
                avoid=avoid,
                fan_in_cap=cap,
                groups=groups,
            ),
            maps,
        )
        by_definition = {
            seed: found
            for seed, symbols in start.items()
            if (found := _calls_by_definition(maps, seed, symbols, depth, avoid, cap))
        }
        assert {
            seed: {test: (d.hops, d.callers) for test, d in tests.items()}
            for seed, tests in batch.items()
        } == by_definition

        imported, entries = run(import_walk(seeds, maps.test_files, depth), maps)
        alone = {seed: run(import_walk([seed], maps.test_files, depth), maps) for seed in seeds}
        assert imported == {s: found[s] for s, (found, _) in alone.items() if s in found}
        assert entries == {s: via[s] for s, (_, via) in alone.items() if s in via}
        met += len(batch) + len(imported)
    assert met


def test_a_package_init_reaches_every_module_under_it_but_not_itself() -> None:
    graph = ImportGraph(
        {
            "pkg/a/b.py": ("tests/test_b.py",),
            "pkg/__init__.py": ("pkg/a/b.py",),
            "pkg/a/__init__.py": ("app.py",),
            "pkg/core.py": ("pkg/__init__.py",),
        }
    )
    wide = graph.with_package_inits()
    assert wide.importers["pkg/__init__.py"] == ("pkg/a/__init__.py", "pkg/a/b.py", "pkg/core.py")
    assert wide.importers["pkg/a/__init__.py"] == ("app.py", "pkg/a/b.py")
    assert wide.importers["pkg/a/b.py"] == graph.importers["pkg/a/b.py"]
