"""The reverse reach walks, one implementation for every graph source.

Each walk is a generator: it yields a :class:`~.maps.Need` per level and is sent
the rows back. :func:`reaching_by_tier` and :func:`reach_states` drive them from
:class:`~.maps.WalkMaps`; the database adapter drives the same generators from
its queries.
"""

from __future__ import annotations

import sys
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import replace
from pathlib import PurePosixPath
from typing import TypeVar

from repowise.core.analysis.dead_code.file_reachability import BARREL_FILENAMES
from repowise.core.analysis.test_selection import is_code_file, is_runnable_test
from repowise.core.ingestion.symbol_identity import file_of_symbol
from repowise.core.test_paths import names_test_for

from .hubs import HUB_MIN_FAN_IN
from .inline import inline_tests
from .maps import Need, Walk, WalkMaps, run
from .model import (
    DEFAULT_CALL_DEPTH,
    DEFAULT_MAX_DEPTH,
    MAX_TESTS_PER_TARGET,
    TRANSITIVE_HOPS,
    ReachDistance,
    ReachedBy,
    ReachRow,
    capped,
    chain_says_nothing,
    tests_named_for,
)
from .type_only import is_type_only

# The whole reverse-import closure: no depth limit, the walk ends when no node
# gains a new seed, so a cut-off can never drop a test.
CLOSURE_DEPTH = sys.maxsize

# Seeds one closure walk carries. Every node keeps the set of seeds it was
# reached from, so a walk's memory grows with seeds times files; more targets
# than this are walked in batches of it. Ceiling: the batches repeat the walk
# over shared ancestors.
CLOSURE_SEED_CAP = 200

# Seeds one walk carries as bits. A node's set is as wide as its highest seed, so
# without a bound many seeds with few shared callers would take memory squared.
SEEDS_PER_WALK = 2048

_V = TypeVar("_V")


def call_walk(
    seeds: list[str],
    test_files: Collection[str],
    max_depth: int,
    *,
    symbol_seeds: Mapping[str, Collection[str]] | None = None,
    avoid: Collection[str] = frozenset(),
    fan_in_cap: int | None = None,
    groups: Mapping[str, Collection[str]] | None = None,
) -> Walk[dict[str, dict[str, ReachDistance]]]:
    """Tests that can execute into each seed file, walking call edges backwards.

    Starts one layer below the other walk: the seeds are files and call edges
    join symbols, so the first need resolves each seed to the symbols it
    declares, and the walk carries the seed from there.

    Each test carries the fewest call hops it took and how many of its symbols
    made a call at that depth.

    *symbol_seeds* enters the named targets at exactly those symbol ids. *avoid*
    names files reach does not pass through, except into a target's own
    symbols. Each level carries what the one before it added, so a seed moves
    one hop per level: no test is reached past *max_depth*, and the answer
    depends neither on which other seeds share the walk nor on edge order.

    With *fan_in_cap*, a node with more callers than that carries nothing
    further: reach through a dispatcher every test calls says nothing.

    *groups* (:func:`_seed_nodes`) lets a seed stand for a set of files.
    Ceiling: *avoid* keeps only seeds named for the file itself, so a group's
    label carries nothing through an avoided file.
    """
    if len(seeds) > SEEDS_PER_WALK:
        found = {}
        for batch in _batched(seeds):
            found |= yield from call_walk(
                batch,
                test_files,
                max_depth,
                symbol_seeds=symbol_seeds,
                avoid=avoid,
                fan_in_cap=fan_in_cap,
                groups=groups,
            )
        return found
    origins = yield from _call_origins(seeds, symbol_seeds, groups)
    if not origins:
        return {}

    # A set of seeds is an int, one bit a seed. Every seed starts at distance 0
    # and each level moves it one hop, so the level a seed first arrives at a
    # node is its distance, and only what just arrived moves on.
    bits = _SeedBits(seeds)
    known = {node: bits.mask(held) for node, held in origins.items()}
    arrived = dict(known)
    met: dict[str, int] = {}
    found = {}
    for hops in range(1, max_depth + 1):
        if not arrived:
            break
        pairs = yield Need("callers", tuple(arrived))
        if fan_in_cap is not None:
            fan_in = Counter(callee for _, callee in pairs)
            arrived = {n: m for n, m in arrived.items() if fan_in[n] <= fan_in_cap}
        moved: dict[str, int] = {}
        for caller, callee in pairs:
            if carried := arrived.get(callee):
                moved[caller] = moved.get(caller, 0) | carried
        arrived = {}
        hits: dict[str, list[int]] = {}
        for caller, carried in moved.items():
            owner = file_of_symbol(caller)
            if owner in test_files:
                # A test is a leaf. Walking through one would let "test A calls
                # shared helper B" drag B's unrelated targets in.
                if fresh := carried & ~met.get(owner, 0):
                    hits.setdefault(owner, []).append(fresh)
                continue
            if owner in avoid:
                # A hub carries on only the seeds it declares itself.
                carried &= bits.owned_by(owner)
            if fresh := carried & ~known.get(caller, 0):
                known[caller] = known.get(caller, 0) | fresh
                arrived[caller] = fresh
        for test, masks in hits.items():
            callers = Counter(seed for mask in masks for seed in bits.seeds(mask))
            for seed, count in callers.items():
                found.setdefault(seed, {})[test] = ReachDistance(hops, count)
            for mask in masks:
                met[test] = met.get(test, 0) | mask
    return found


def _batched(seeds: list[str]) -> Iterable[list[str]]:
    return (seeds[i : i + SEEDS_PER_WALK] for i in range(0, len(seeds), SEEDS_PER_WALK))


class _SeedBits:
    """Sets of one walk's seeds as ints. Many nodes hold the same set, so each is
    unpacked once."""

    def __init__(self, seeds: Collection[str]) -> None:
        self._seeds = tuple(dict.fromkeys(seeds))
        self._bit = {seed: 1 << i for i, seed in enumerate(self._seeds)}
        self._unpacked: dict[int, tuple[str, ...]] = {}
        self._by_file: dict[str, int] | None = None

    def mask(self, seeds: Iterable[str]) -> int:
        out = 0
        for seed in seeds:
            out |= self._bit[seed]
        return out

    def seeds(self, mask: int) -> tuple[str, ...]:
        held = self._unpacked.get(mask)
        if held is None:
            found, left = [], mask
            while left:
                low = left & -left
                found.append(self._seeds[low.bit_length() - 1])
                left ^= low
            held = self._unpacked[mask] = tuple(found)
        return held

    def owned_by(self, file: str) -> int:
        """The seeds named for *file* or a symbol of it."""
        if self._by_file is None:
            self._by_file = {}
            for seed, bit in self._bit.items():
                owner = file_of_symbol(seed)
                self._by_file[owner] = self._by_file.get(owner, 0) | bit
        return self._by_file.get(file, 0)


def _call_origins(
    seeds: list[str],
    symbol_seeds: Mapping[str, Collection[str]] | None,
    groups: Mapping[str, Collection[str]] | None = None,
) -> Walk[dict[str, set[str]]]:
    """The symbols each seed enters the call walk at, with the seeds entering there."""
    origins: dict[str, set[str]] = {}
    # A caller that knows which symbol in the file it cares about enters there,
    # so a test reaching an unrelated symbol in the same file does not count.
    # An empty entry names no symbol, so that file is unseeded and keeps the
    # ``defines`` lookup; treating it as seeded would silence the file entirely.
    seeded = {seed: symbol_seeds[seed] for seed in seeds if symbol_seeds and symbol_seeds.get(seed)}
    for seed, symbol_ids in seeded.items():
        for symbol in symbol_ids:
            origins.setdefault(symbol, set()).add(seed)
    files = _seed_nodes([seed for seed in seeds if seed not in seeded], groups)
    if files:
        for file, symbol in (yield Need("declared", tuple(files))):
            origins.setdefault(symbol, set()).update(files[file])
    return origins


def _seed_nodes(
    seeds: list[str], groups: Mapping[str, Collection[str]] | None
) -> dict[str, set[str]]:
    """``{graph node: the seeds it carries}``.

    A seed is its own node unless *groups* names it: then it is a label for
    those files, walked as one unit and answered once for all of them. A walk
    cost grows with seeds per node, so a package's thousand files walked as
    one label cost one seed, not a thousand.
    """
    nodes: dict[str, set[str]] = {}
    for seed in seeds:
        for node in (groups or {}).get(seed, (seed,)):
            nodes.setdefault(node, set()).add(seed)
    return nodes


def import_walk(
    seeds: list[str],
    test_files: Collection[str],
    max_depth: int,
    groups: Mapping[str, Collection[str]] | None = None,
) -> Walk[tuple[dict[str, set[str]], dict[str, dict[str, set[str]]]]]:
    """Tests that import each seed file, directly or within *max_depth* hops.

    Also ``{seed: {test: the files it imports on a route to the seed}}``.
    *groups* lets a seed stand for a set of files (:func:`_seed_nodes`).
    """
    entries: dict[str, dict[str, set[str]]] = {}
    if len(seeds) > SEEDS_PER_WALK:
        for batch in _batched(seeds):
            entries |= (yield from import_walk(batch, test_files, max_depth, groups))[1]
        return {seed: set(tests) for seed, tests in entries.items()}, entries
    # Sets of seeds as ints, as in :func:`call_walk`: only what just arrived moves on.
    bits = _SeedBits(seeds)
    known = {node: bits.mask(held) for node, held in _seed_nodes(seeds, groups).items()}
    arrived = dict(known)
    # (test, file it imports) -> seeds carried in; split per seed once the walk ends.
    reached: dict[tuple[str, str], int] = {}
    for _ in range(max_depth):
        if not arrived:
            break
        moved: dict[str, int] = {}
        for dependent, dependency in (yield Need("importers", tuple(arrived))):
            carried = arrived.get(dependency)
            if not carried:
                continue
            if dependent in test_files:
                route = (dependent, dependency)
                reached[route] = reached.get(route, 0) | carried
            else:
                # Another seed is an ordinary node here: a route through it must
                # reach the same tests a one-seed walk would.
                moved[dependent] = moved.get(dependent, 0) | carried
        arrived = {}
        for node, carried in moved.items():
            # Nothing new: without this, a diamond in the import graph re-walks
            # the whole subtree once per path into it.
            if fresh := carried & ~known.get(node, 0):
                known[node] = known.get(node, 0) | fresh
                arrived[node] = fresh
    for (test, dependency), carried in reached.items():
        for seed in bits.seeds(carried):
            entries.setdefault(seed, {}).setdefault(test, set()).add(dependency)
    return {seed: set(tests) for seed, tests in entries.items()}, entries


def helper_walk(
    targets: list[str],
    test_files: Collection[str],
    *,
    rank: bool = True,
) -> Walk[dict[str, ReachedBy]]:
    """Tests that import a file only tests import, or a barrel, which imports the target.

    A second import hop, kept off hubs: a blanket second hop was measured and
    rejected (see Depth), but a module nothing outside the test suite imports
    is test support whatever its name (``attempt.spawn-workspace.test-support.ts``
    loading ``attempt.ts`` for 30-odd tests), so walking through it claims
    nothing a hub would. A barrel (``index.ts``, ``__init__.py``) passes on
    what it imports even when source imports it too: a package's tests import
    its entry, not each module behind it.
    """
    middles: dict[str, set[str]] = {}
    for dependent, target in (yield Need("importers", tuple(targets))):
        if dependent not in test_files:
            middles.setdefault(dependent, set()).add(target)
    importers: dict[str, set[str]] = {}
    for dependent, middle in (yield Need("importers", tuple(sorted(middles)))):
        importers.setdefault(middle, set()).add(dependent)
    reached: dict[str, set[str]] = {}
    all_tests = frozenset(test_files)
    for middle, who in importers.items():
        # Test support is code. A manifest a test reads (``package.json``,
        # whose ``exports`` point at every entry of the package) runs nothing.
        if not is_code_file(middle):
            continue
        tests = who & all_tests
        if tests and (tests == who or PurePosixPath(middle).name in BARREL_FILENAMES):
            for target in middles[middle]:
                reached.setdefault(target, set()).update(tests)
    edited = frozenset(file_of_symbol(c) for c in targets)
    return {
        target: capped(target, tests, "import-graph", changed=targets, edited=edited, rank=rank)
        for target, tests in reached.items()
    }


def package_walk(
    targets: list[str],
    test_files: Collection[str],
    *,
    rank: bool = True,
) -> Walk[dict[str, ReachedBy]]:
    """Tests that load each target through the target's own package.

    A reverse import walk with no depth limit whose every step stays inside
    the package: a module in the target's directory, or the barrel
    (``__init__.py``, ``index.ts``) of that directory or of its parent. A test
    importing ``tool_why`` runs its ``__init__``, which imports ``tool.py``,
    which imports and calls ``workspace.py``; a registry beside the detectors
    it imports is how tests run each detector. A blanket second import hop
    misses the first and is not needed for the second, and neither route
    leaves the package, so the rest of the repository cannot carry a test in.

    A module with more than ``HUB_MIN_FAN_IN`` importers passes on only
    itself: a hub inside the package reaches the target the way every test
    importing the hub does, which says nothing about this file.

    Targets are files: import edges join files, so a symbol id finds nothing.
    """
    seeds = [t for t in dict.fromkeys(targets) if t]
    tests = frozenset(test_files)
    home = {s: _directory(s) for s in seeds}
    origins: dict[str, set[str]] = {s: {s} for s in seeds}
    reached: dict[str, set[str]] = {}
    frontier = list(seeds)
    while frontier:
        start = {f: frozenset(origins[f]) for f in frontier}
        importers: dict[str, list[str]] = {}
        for dependent, dependency in (yield Need("importers", tuple(frontier))):
            importers.setdefault(dependency, []).append(dependent)
        queued: dict[str, None] = {}
        for node, who in importers.items():
            carried = start.get(node, frozenset())
            if len(who) > HUB_MIN_FAN_IN:
                carried &= {node}
            for dependent in who:
                if dependent in tests:
                    _record_tests(reached, carried, dependent)
                elif _carry_in_package(dependent, carried, home, origins):
                    queued[dependent] = None
        frontier = list(queued)
    edited = frozenset(file_of_symbol(c) for c in seeds)
    return {
        target: capped(target, found, "import-graph", changed=seeds, edited=edited, rank=rank)
        for target, found in reached.items()
    }


def use_walk(
    targets: list[str],
    test_files: Collection[str],
    *,
    rank: bool = True,
) -> Walk[dict[str, ReachedBy]]:
    """Tests that reach code which calls into each target, from any package.

    Two legs, each bounded by ``DEFAULT_CALL_DEPTH``. First the call edges are
    walked back from the target's symbols to the functions that call into it
    from other files (:func:`_join_symbols`). Then a test counts when it
    reaches one of those functions by the call graph, or loads that
    function's file by a direct import or through its own package. A test is credited
    only through code that calls a symbol the target defines: one that merely
    imports something which imports the target, or a component held in a
    registry nothing calls, gains nothing.

    A symbol with more than ``HUB_MIN_FAN_IN`` callers is neither walked
    through nor joined at: every test reaching a dispatcher would otherwise
    reach everything it dispatches to.
    """
    seeds = sorted({t for t in targets if t})
    joins = yield from _join_symbols(seeds, test_files, DEFAULT_CALL_DEPTH)
    if not joins:
        return {}
    symbols = sorted({s for by_seed in joins.values() for s in by_seed})
    found = yield from call_walk(
        symbols,
        test_files,
        DEFAULT_CALL_DEPTH,
        symbol_seeds={s: (s,) for s in symbols},
        fan_in_cap=HUB_MIN_FAN_IN,
    )
    loaded = yield from _loading_tests(sorted({file_of_symbol(s) for s in symbols}), test_files)
    reached: dict[str, set[str]] = {}
    for seed, by_symbol in joins.items():
        for symbol in by_symbol:
            tests = set(found.get(symbol, ())) | loaded.get(file_of_symbol(symbol), set())
            if tests:
                reached.setdefault(seed, set()).update(tests)
    edited = frozenset(file_of_symbol(c) for c in seeds)
    return {
        seed: capped(seed, tests, "call-graph", changed=seeds, edited=edited, rank=rank)
        for seed, tests in reached.items()
    }


def _join_symbols(
    seeds: list[str], test_files: Collection[str], max_depth: int
) -> Walk[dict[str, set[str]]]:
    """``{seed: symbols in other files that call into it within max_depth hops}``.

    A seed that is a symbol id enters at that symbol; a file enters at every
    symbol it declares. Callers in test files are left out: the call tier
    already looked for those. The walk reads one level past *max_depth*, so
    every join's own fan-in is known and a hub join can be dropped.
    """
    origins = yield from _seed_symbols(seeds)
    joins: dict[str, set[str]] = {}
    hubs: set[str] = set()
    frontier = sorted(origins)
    for level in range(max_depth + 1):
        if not frontier:
            break
        callers = yield from _callers_of(frontier)
        hubs.update(c for c, who in callers.items() if _is_hub(who, test_files))
        if level == max_depth:
            break
        frontier = _carry_to_callers(callers, origins, joins, test_files)
    return {
        seed: {s for s in symbols if s not in hubs}
        for seed, symbols in joins.items()
        if any(s not in hubs for s in symbols)
    }


def _is_hub(callers: list[str], test_files: Collection[str]) -> bool:
    """More than ``HUB_MIN_FAN_IN`` callers in code: tests calling a function make it tested, not a hub."""
    return sum(file_of_symbol(c) not in test_files for c in callers) > HUB_MIN_FAN_IN


def _seed_symbols(seeds: list[str]) -> Walk[dict[str, set[str]]]:
    """``{symbol: seeds}``: a symbol-id seed enters at itself, a file at every symbol it declares."""
    origins: dict[str, set[str]] = {s: {s} for s in seeds if "::" in s}
    files = tuple(s for s in seeds if "::" not in s)
    if files:
        for seed, symbol in (yield Need("declared", files)):
            origins.setdefault(symbol, set()).add(seed)
    return origins


def _callers_of(symbols: list[str]) -> Walk[dict[str, list[str]]]:
    callers: dict[str, list[str]] = {}
    for caller, callee in (yield Need("callers", tuple(symbols))):
        callers.setdefault(callee, []).append(caller)
    return callers


def _carry_to_callers(
    callers: Mapping[str, list[str]],
    origins: dict[str, set[str]],
    joins: dict[str, set[str]],
    test_files: Collection[str],
) -> list[str]:
    """Carry each callee's seeds to its callers, recording joins; the next frontier."""
    start = {callee: frozenset(origins.get(callee, ())) for callee in callers}
    queued: dict[str, None] = {}
    for callee, who in callers.items():
        if _is_hub(who, test_files):
            continue
        for caller in who:
            owner = file_of_symbol(caller)
            fresh = start[callee] - origins.get(caller, set())
            if owner in test_files or not fresh:
                continue
            origins.setdefault(caller, set()).update(fresh)
            queued[caller] = None
            # A caller in another file than the seed is where its tests may join.
            for seed in (s for s in fresh if owner != file_of_symbol(s)):
                joins.setdefault(seed, set()).add(caller)
    return list(queued)


def _loading_tests(files: list[str], test_files: Collection[str]) -> Walk[dict[str, set[str]]]:
    """``{file: tests}``: tests importing each file, or loading it through its own package.

    Only tests a runner collects: a ``conftest.py`` that builds the app loads
    every router, which says nothing about which routes a test calls. No helper
    hop: an entry module only its smoke test imports (``extension.ts``) reads as
    test support there, and would credit everything it registers.
    """
    if not files:
        return {}
    runnable = frozenset(t for t in test_files if is_runnable_test(t, is_test=True))
    direct, _ = yield from import_walk(files, runnable, DEFAULT_MAX_DEPTH)
    out = {f: set(t) for f, t in direct.items()}
    rest = [f for f in files if f not in out]
    if rest:
        for f, by in (yield from package_walk(rest, runnable, rank=False)).items():
            out[f] = set(by.all_tests or by.tests)
    return out


def _record_tests(reached: dict[str, set[str]], seeds: Collection[str], test: str) -> None:
    for seed in seeds:
        reached.setdefault(seed, set()).add(test)


def _carry_in_package(
    node: str,
    carried: Collection[str],
    home: Mapping[str, str],
    origins: dict[str, set[str]],
) -> bool:
    """Give *node* the carried seeds whose package it is in; True when it gained any.

    In a seed's package: beside it, or the barrel of its directory or its parent's.
    """
    if not is_code_file(node):
        return False
    where = _directory(node)
    barrel = PurePosixPath(node).name in BARREL_FILENAMES
    fresh = {s for s in carried if home[s] == where or (barrel and _directory(home[s]) == where)}
    fresh -= origins.get(node, set())
    if fresh:
        origins.setdefault(node, set()).update(fresh)
    return bool(fresh)


def _directory(path: str) -> str:
    """The directory part of a file path or a directory, ``""`` at the root."""
    return file_of_symbol(path).rpartition("/")[0]


def tier_walk(
    targets: list[str],
    test_files: Collection[str],
    *,
    call_depth: int = DEFAULT_CALL_DEPTH,
    import_depth: int = DEFAULT_MAX_DEPTH,
    symbol_seeds: Mapping[str, Collection[str]] | None = None,
    avoid: Collection[str] = frozenset(),
    helpers: bool = False,
    hubs: Collection[str] = frozenset(),
    rank: bool = True,
    groups: Mapping[str, Collection[str]] | None = None,
    masks: Mapping[str, Collection[str]] | None = None,
    mocked: dict[str, set[str]] | None = None,
) -> Walk[dict[str, ReachedBy]]:
    """The call walk, the import walk for what it left, then (*helpers*) the helper and package hops.

    Each tier is seeded with only the targets the stronger ones left
    unanswered, so a weaker tier never speaks over a stronger one. The targets
    are usually a change's files, so a test among them leads every list.

    With *hubs*, a call-tier test is tagged ``transitive`` when it reaches the
    target only through a hub (:func:`transitive_tests`). A listing passes
    them; a selection does not, since a tagged test still runs the target.

    *groups* names targets that are labels for a set of files, each walked as
    one unit by the call and import walks (:func:`_seed_nodes`). Like any
    target, a label one of its files' calls answers skips the import tier; a
    caller wanting every importer too runs the import walk itself
    (``test_collection._tier_picks``). Ceiling: *hubs* and *helpers* still
    treat a label as a file.

    With *masks* (``{test: files it replaces}``), a test that replaces the
    target is no answer: it goes to *mocked*, and a target left with none is
    asked of the next tier.
    """
    mocked = {} if mocked is None else mocked
    seeds = sorted({t for t in targets if t})
    if not seeds or not test_files:
        return {}
    out: dict[str, ReachedBy] = {}
    edited = frozenset(file_of_symbol(c) for c in seeds)
    if call_depth >= 1:
        found = yield from call_walk(
            seeds, test_files, call_depth, symbol_seeds=symbol_seeds, avoid=avoid, groups=groups
        )
        tagged: dict[str, set[str]] = {}
        if hubs:
            tagged = yield from transitive_tests(
                found, test_files, call_depth, symbol_seeds=symbol_seeds, avoid=avoid, hubs=hubs
            )
        for seed, reach in found.items():
            out[seed] = capped(
                seed,
                reach,
                "call-graph",
                reach=reach,
                changed=seeds,
                edited=edited,
                transitive=tagged.get(seed, ()),
                rank=rank,
            )
        out = _unmasked(out, masks, mocked)
    unanswered = [seed for seed in seeds if seed not in out]
    if unanswered and import_depth >= 1:
        found, entries = yield from import_walk(unanswered, test_files, import_depth, groups)
        imported: dict[str, ReachedBy] = {}
        for seed, tests in found.items():
            file = file_of_symbol(seed)
            by_test = {t: frozenset(via) for t, via in entries[seed].items()}
            # A test importing the target itself, not a file on the way to it.
            direct = {t for t, via in by_test.items() if file in via}
            imported[seed] = capped(
                seed,
                tests,
                "import-graph",
                direct=direct,
                changed=seeds,
                edited=edited,
                entries=by_test,
                rank=rank,
            )
        out |= _unmasked(imported, masks, mocked)
    for hop in (helper_walk, package_walk, use_walk) if helpers else ():
        unanswered = [seed for seed in seeds if seed not in out]
        if not unanswered:
            break
        out |= _unmasked((yield from hop(unanswered, test_files, rank=rank)), masks, mocked)
    return out


def transitive_tests(
    found: Mapping[str, Mapping[str, ReachDistance]],
    test_files: Collection[str],
    max_depth: int,
    *,
    symbol_seeds: Mapping[str, Collection[str]] | None = None,
    avoid: Collection[str] = frozenset(),
    hubs: Collection[str],
) -> Walk[dict[str, set[str]]]:
    """``{seed: tests reaching it only through a hub}``, among *found*'s far, single-caller tests.

    A candidate is ``TRANSITIVE_HOPS`` or more calls out from one test
    function. The call walk runs again for the seeds with candidates, with
    *hubs* added to *avoid*; a candidate it no longer finds had no route that
    skips a hub. A target that is a hub itself still carries its own seeds.
    """
    candidates = {
        seed: {t for t, d in reach.items() if d.hops >= TRANSITIVE_HOPS and d.callers == 1}
        for seed, reach in found.items()
    }
    candidates = {seed: tests for seed, tests in candidates.items() if tests}
    if not candidates:
        return {}
    around = yield from call_walk(
        sorted(candidates),
        test_files,
        max_depth,
        symbol_seeds=symbol_seeds,
        avoid={*avoid, *hubs},
    )
    tagged = {seed: tests - set(around.get(seed, ())) for seed, tests in candidates.items()}
    return {seed: tests for seed, tests in tagged.items() if tests}


def reaching_by_tier(
    maps: WalkMaps,
    targets: Collection[str],
    *,
    call_depth: int = DEFAULT_CALL_DEPTH,
    import_depth: int = DEFAULT_MAX_DEPTH,
    symbol_seeds: Mapping[str, Collection[str]] | None = None,
    avoid: Collection[str] = frozenset(),
    helpers: bool = True,
    hubs: Collection[str] = frozenset(),
) -> dict[str, ReachedBy]:
    """Test files reaching each of *targets*, and which tier found them: :func:`tier_walk`.

    Targets nothing reaches are absent; that absence is a weak signal, not a
    claim (:func:`reach_states` makes the claim). A target may be a symbol id
    (``path::name``); its tests are ranked against the file part.
    """
    return run(
        tier_walk(
            list(targets),
            maps.test_files,
            call_depth=call_depth,
            import_depth=import_depth,
            symbol_seeds=symbol_seeds,
            avoid=avoid,
            helpers=helpers,
            hubs=hubs,
        ),
        maps,
    )


def closure_walk(
    targets: list[str], test_files: Collection[str]
) -> Walk[dict[str, ReachedBy]]:
    """Tests anywhere up the import closure of each target, in batches of ``CLOSURE_SEED_CAP``."""
    out: dict[str, ReachedBy] = {}
    for start in range(0, len(targets), CLOSURE_SEED_CAP):
        batch = targets[start : start + CLOSURE_SEED_CAP]
        found, _entries = yield from import_walk(batch, test_files, CLOSURE_DEPTH)
        for seed, tests in found.items():
            out[seed] = capped(seed, tests, "import-graph", rank=False)
    return out


def states_walk(
    paths: list[str],
    test_files: Collection[str],
    *,
    changed_tests: Collection[str] = frozenset(),
    contents: Mapping[str, str | bytes] | None = None,
    masks: Mapping[str, Collection[str]] | None = None,
    rank: bool = True,
    origins: Mapping[str, str | None] | None = None,
    named: Callable[[list[str]], Mapping[str, ReachedBy]] | None = None,
) -> Walk[dict[str, ReachRow]]:
    """A :class:`~.model.ReachRow` per path, the negative claim made only when it holds.

    In order: ``not_applicable`` when *origins* is given and the path owes no
    test (:func:`~repowise.core.code_origin.owes_a_test`; a path *origins*
    lacks is judged by its path; test files are never gated); ``type_only`` (from *contents*); ``reached`` by a test the change
    adds or edits (*changed_tests*) that is named for the path or imports it
    and does not replace it, then by the path's own inline tests; ``new`` for
    a path the index lacks; ``no_signal`` when the index holds no test; ``reached`` by the call walk,
    the import walk, the helper and barrel hop or the package walk, or by a test
    named for it (*named*, asked only for the paths left); ``cannot_tell`` when only the
    import closure connects a test to it (:func:`~.model.chain_says_nothing`);
    ``mocked_only`` when every test those found replaces the
    path (*masks*, ``{test: files it replaces}``, :func:`~.mocks.replaced_files`);
    else ``unreached``.
    """
    contents = contents or {}
    mocked: dict[str, set[str]] = {}
    rows: dict[str, ReachRow] = {}
    rest: list[str] = []
    # Grouped once by directory, so each Go file scans only its own folder's tests.
    go_tests: dict[str, list[str]] = {}
    for t in test_files:
        if t.endswith("_test.go"):
            go_tests.setdefault(str(PurePosixPath(t).parent), []).append(t)
    # Only a test a runner collects is evidence; a touched conftest or helper is not.
    touched = sorted(
        t for t in set(changed_tests) if is_runnable_test(t, is_test=(t in test_files) or None)
    )
    imported_by = yield from _touched_imports(paths, touched)
    for path in dict.fromkeys(paths):
        if origins is not None and path not in test_files and _owes_no_test(path, origins):
            rows[path] = ReachRow("not_applicable")
            continue
        content = contents.get(path)
        if content is not None and is_type_only(
            path, content, is_test=(path in test_files) or None
        ):
            rows[path] = ReachRow("type_only")
            continue
        ours = [t for t in touched if t in imported_by.get(path, ()) or names_test_for(t, path)]
        replacing = [t for t in ours if masks and path in masks.get(t, ())]
        if replacing:
            mocked.setdefault(path, set()).update(replacing)
            ours = [t for t in ours if t not in replacing]
        if ours:
            rows[path] = ReachRow(
                "reached", capped(path, ours, "changed-test", changed=ours, rank=rank)
            )
            continue
        own = inline_tests(path, content, go_tests.get(str(PurePosixPath(path).parent), ()))
        if own:
            rows[path] = ReachRow("reached", capped(path, own, "inline", rank=rank))
            continue
        rest.append(path)
    known = (yield Need("known", tuple(rest))) if rest else set()
    for path in rest:
        if path not in known:
            rows[path] = ReachRow("new")
        elif not test_files:
            rows[path] = ReachRow("no_signal")
    rest = [p for p in rest if p not in rows]
    found = yield from tier_walk(
        rest, test_files, helpers=True, rank=rank, masks=masks, mocked=mocked
    )
    if named and (unnamed := [p for p in rest if p not in found]):
        found |= _unmasked(dict(named(unnamed)), masks, mocked)
    left = [p for p in rest if p not in found and chain_says_nothing(p)]
    chained = set((yield Need("chained", tuple(left)))) if left else set()
    # Where some test replaces the file, it matters which tests the chain starts at.
    replaceable = chained & set().union(*masks.values()) if masks else set()
    chained -= replaceable
    exact = yield from closure_walk(sorted(replaceable), test_files)
    chained |= _unmasked(exact, masks, mocked).keys()
    for path in rest:
        if path in found:
            rows[path] = ReachRow("reached", found[path])
        elif path in chained:
            rows[path] = ReachRow("cannot_tell")
        elif path in mocked:
            rows[path] = ReachRow("mocked_only", mocked_by=tuple(sorted(mocked[path])))
        else:
            rows[path] = ReachRow("unreached")
    return {path: rows[path] for path in dict.fromkeys(paths)}


def _owes_no_test(path: str, origins: Mapping[str, str | None]) -> bool:
    """Generated, vendored, build, tooling, docs example or migration code; test code is not gated."""
    from repowise.core.code_origin import owes_a_test, path_origin

    origin = origins.get(path) or path_origin(path)
    return origin != "test" and not owes_a_test(path, origin)


def _unmasked(
    found: dict[str, ReachedBy],
    masks: Mapping[str, Collection[str]] | None,
    mocked: dict[str, set[str]],
) -> dict[str, ReachedBy]:
    """*found* without the tests that replace each target; *mocked* gains the ones dropped.

    A target every test of which replaces it is left out. The rest keep their
    rank order, so the cap still keeps the closest tests.
    """
    if not masks:
        return found
    out: dict[str, ReachedBy] = {}
    for target, by in found.items():
        tests = by.all_tests if by.all_tests is not None else tuple(by.tests)
        replaced = [t for t in tests if target in masks.get(t, ())]
        if not replaced:
            out[target] = by
            continue
        mocked.setdefault(target, set()).update(replaced)
        kept = tuple(t for t in tests if t not in replaced)
        if kept:
            out[target] = replace(
                by,
                tests=list(kept[:MAX_TESTS_PER_TARGET]),
                total=len(kept),
                all_tests=kept,
                reach=_only(by.reach, kept),
                entries=_only(by.entries, kept),
                transitive=by.transitive - set(replaced),
            )
    return out


def _touched_imports(paths: list[str], touched: list[str]) -> Walk[dict[str, set[str]]]:
    """``{path: the touched tests importing it}``, one hop; nothing to ask without touched tests."""
    if not touched or not paths:
        return {}
    wanted = set(touched)
    out: dict[str, set[str]] = {}
    for dependent, dependency in (yield Need("importers", tuple(paths))):
        if dependent in wanted:
            out.setdefault(dependency, set()).add(dependent)
    return out


def _only(by_test: Mapping[str, _V] | None, tests: Collection[str]) -> dict[str, _V] | None:
    return None if by_test is None else {t: v for t, v in by_test.items() if t in tests}


def reach_states(
    maps: WalkMaps,
    paths: Collection[str],
    *,
    changed_tests: Collection[str] = frozenset(),
    contents: Mapping[str, str | bytes] | None = None,
    masks: Mapping[str, Collection[str]] | None = None,
    rank: bool = True,
    origins: Mapping[str, str | None] | None = None,
) -> dict[str, ReachRow]:
    """:func:`states_walk` over *maps*: whether tests reach each path, as a typed claim.

    *changed_tests* are test files the change adds or edits, indexed or not.
    *contents* maps a path to its bytes, for the type-only and Rust inline
    checks; a path without them skips both. *masks* maps a test to the files
    it replaces outright (:func:`~.mocks.replaced_files`). *origins* (stored
    ``code_origin`` per path) turns on the origin gate: code that owes no test
    reads ``not_applicable``, never ``unreached``.
    """
    return run(
        states_walk(
            list(paths),
            maps.test_files,
            changed_tests=changed_tests,
            contents=contents,
            masks=masks,
            rank=rank,
            origins=origins,
            named=lambda left: tests_named_for(left, maps.test_files, maps.files),
        ),
        maps,
    )
