"""``symbol_hotness``: which production functions the stored profile runs measured, and how firmly.

Rebuilt whole from the stored profile runs after every profile ingest and at
the end of every index and update, so it always describes the current code.
One row per current production function any run measured; the numbers come
from one basis run. No row means unknown, never cold.

Per run (thresholds from the ``evidence.*`` settings, :class:`HotnessRules`):

- *Split*: where the run's time went, stored by the ingest
  (``evidence.status.time_split``): production repo code itself, waits,
  libraries.
- *Cost*: a function's self time as the converter charges it
  (``evidence.profile_convert``): its own body and the built-ins and
  libraries it called, never time blocked in a wait. Inclusive time is kept
  as context and never ranks: a function that only calls things is on every
  stack and costs nothing itself.
- ``ranked``: among the run's production functions with at least
  ``rank_min_samples`` self samples, in the top ``rank_top_n`` by cost. A
  function under the floor takes no place, so the places a run lists run
  1, 2, 3 with no gap. A run that counted no samples (a traced or an evented
  profile) cannot be checked against the floor and ranks by its order alone.
  Otherwise the row is ``measured``: not enough samples in repo code, or
  outside the top.
- *Wait owners*: a wait is no function's self time, so a run whose time is
  blocked in one function would rank nothing there. Each function whose own
  waits (blocked directly below it: ``inside`` items of kind ``wait``) hold
  :data:`~.status.HOLDS` of the run and :data:`WAIT_OWNER_OWN` of its own
  time takes a place after the self-ranked rows, most waits first
  (:func:`_rank_wait_owners`). It stays ``ranked``, never a lead: its row's
  verdict or step says the time is a wait (``evidence.verdict``), and the
  queue's measured cost stays self time.
- *Share*: the function's self time over the run's time, with an interval
  around that same number (:func:`_share_interval`).
- ``lead_candidate``: ranked, and either the function's self share of the
  run's time is at least ``lead_min_share`` with the interval's lower bound
  at least ``lead_min_lower_bound``, or, in a workload class that may lead,
  it is ranked in ``lead_min_runs`` or more such runs, each the run of its
  workload that still decides (:func:`_newest_per_workload`). A ``unit_test`` run
  clears the share rule like any other, and its readers keep it apart as
  measured in tests. No surface words the tier as a claim, which is why it is
  not named for one; the performance queue reads it as a measured cost
  (``analysis.health.worth.lead_reason``).
- A deterministic tracer (a run whose rows carry call counts) orders
  functions within the run only: rank, never a share, never a lead.
- *Freshness*: ``current`` at the indexed commit, unless an uncommitted change
  removed the function since; ``body_unchanged`` from an
  older commit whose function body is unchanged since (the digest stored at
  ingest equals the indexed one); otherwise ``stale``: kept, flagged, not
  ranked. A row measured under another symbol id follows its lineage to the
  current id; evidence is never re-mapped by line or name. ``superseded`` is
  set on the stored row only (see ``symbol_hotness`` below).

A ``benchmark`` run gets no rows at all: a run gives each benchmark about the
same time, so a function's share of it tracks how many benchmarks target the
function, not what it costs the product. Benchmarks speak through their own
results (``evidence.benchmarks``).

Only ``production`` code (``code_origin``) gets rows: test, tooling and
generated code stays in the evidence tables and is never listed; each row
counts how many such functions its run measured (``run_unlisted``). A
``unit_test`` workload is ranked like any other; readers list it apart.

Two read models come out of one derivation (:class:`Hotness`):

- ``symbol_hotness``: one row per function, from its basis run, for readers
  that ask about a function (``get_context``). The basis is chosen among the
  rows of each workload's newest run that ranks any function, so an older
  run's rank never outlives a newer run of the same workload
  (:func:`_newest_per_workload`). A function that newest run does not hold
  keeps one row, ``superseded``: the older run's numbers as history, with no
  place, tier or step (``stale`` when that row is stale). A dirty run (uncommitted changes, whose changed code
  is not joined) decides only for the functions it holds;
- ``workload_hotness``: the ranked functions of each workload's newest run
  that ranks any (by workload name and environment, as ``evidence status``
  groups them), one row per run and function, for readers that list what
  each workload measured. A newer run that ranks nothing (measured ahead of
  the index, too few samples, no production frame) leaves the one before it
  listed, and readers name the newer one beside it
  (:func:`commit_position`). A function two workloads both rank is listed
  under each, so no workload hides behind another's basis, and a superseded
  run that ranks is never listed.
"""

from __future__ import annotations

import json
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from repowise.core.analysis.health.coverage.freshness import coverage_freshness
from repowise.core.ingestion.symbol_identity import file_of_symbol
from repowise.core.stats import Interval, wilson_interval
from repowise.core.utc import as_utc

from .status import HOLDS, run_share, time_split

#: Tier values, weakest first. None is user copy: a surface words its own claim.
TIERS = ("measured", "ranked", "lead_candidate")
#: Workload classes whose evidence may lead the queue (``unit_test`` never does).
LEAD_CLASSES = frozenset({"entry_point", "load_test", "production"})
#: The class whose profiles never rank: what it measured is benchmark results.
BENCHMARK_CLASS = "benchmark"
#: Least share of its own time a wait owner spends blocked, so its row reads as
#: a wait (``evidence.next_step.DOMINANT``, the share a callee family needs).
WAIT_OWNER_OWN = 0.5


@dataclass(frozen=True)
class HotnessRules:
    """The ``evidence.*`` thresholds the derivation applies."""

    top_n: int
    min_samples: int
    lead_min_share: float
    lead_min_lower_bound: float
    lead_min_runs: int


def hotness_rules(config: Mapping[str, Any] | None) -> HotnessRules:
    """The rules from a repo's ``config.yaml`` mapping, defaults where unset or invalid.

    ``hotness_rules(None)`` is the default set (the ``evidence.*`` settings'
    defaults): what a host with no repository config derives with.
    """
    from repowise.core.settings import resolve

    def value(key: str) -> Any:
        return resolve(f"evidence.{key}", config).value

    return HotnessRules(
        top_n=value("rank_top_n"),
        min_samples=value("rank_min_samples"),
        lead_min_share=value("lead_min_share"),
        lead_min_lower_bound=value("lead_min_lower_bound"),
        lead_min_runs=value("lead_min_runs"),
    )


def rank_floor(repo_path: Any) -> int:
    """``evidence.rank_min_samples`` for the repository at *repo_path*: the
    default with no path or a config that does not parse."""
    from repowise.core.repo_config import RepoConfigError, load_repo_config

    try:
        config = load_repo_config(repo_path) if repo_path else None
    except RepoConfigError:
        config = None
    return hotness_rules(config).min_samples


@dataclass(frozen=True)
class RunFacts:
    """The ``evidence_runs`` columns the derivation reads, for one profile run."""

    id: str
    workload_name: str
    workload_class: str
    value_kind: str | None
    unit: str | None
    commit_sha: str | None
    measured_at: datetime | None
    total_value: float | None
    explained_value: float | None
    total_samples: int | None
    #: Rows outside production code counted at ingest, before the cap.
    unlisted_symbols: int | None = None
    #: The run's split (``evidence.status.time_split``); None when not recorded.
    repo_self_value: float | None = None
    wait_value: float | None = None
    library_value: float | None = None
    environment: str = "unknown"
    #: The tree had uncommitted changes: frames in changed code were not joined.
    dirty: bool | None = None
    #: Rows the per-run cap dropped (``units_truncated``).
    truncated: int | None = None
    #: The command line that ran the workload, when stored with the run.
    workload_command: str | None = None
    #: When the run was added: orders a run stored without ``measured_at``, never
    #: shown as when it ran.
    ingested_at: datetime | None = None


@dataclass(frozen=True)
class CostFacts:
    """The ``evidence_symbol_costs`` columns the derivation reads, for one row."""

    symbol_id: str
    lineage_id: str | None
    body_digest: str | None
    total_value: float | None
    self_value: float | None
    total_samples: int | None
    call_count: int | None
    self_samples: int | None = None
    #: What the function's time went to and what drove it (JSON, as stored).
    inside_json: str | None = None
    drivers_json: str | None = None


@dataclass(frozen=True)
class CurrentFunctions:
    """The indexed functions: id -> body digest, and lineage -> current id."""

    digest: Mapping[str, str | None]
    by_lineage: Mapping[str, str]

    @classmethod
    def from_bodies(cls, bodies: Iterable[Any]) -> CurrentFunctions:
        """From ``crud.analysis.function_facts.stored_bodies`` rows."""
        digest: dict[str, str | None] = {}
        lineages: dict[str, list[str]] = {}
        for body in bodies:
            digest[body.symbol_id] = body.digest
            if body.lineage_id:
                lineages.setdefault(body.lineage_id, []).append(body.symbol_id)
        # A lineage names one function; two ids under one would be a guess.
        by_lineage = {lineage: ids[0] for lineage, ids in lineages.items() if len(ids) == 1}
        return cls(digest, by_lineage)

    def current_id(self, cost: CostFacts) -> str:
        """*cost*'s symbol now: its own id while indexed, else where its lineage went."""
        if cost.symbol_id in self.digest or not cost.lineage_id:
            return cost.symbol_id
        return self.by_lineage.get(cost.lineage_id, cost.symbol_id)


@dataclass
class _Row:
    run: RunFacts
    cost: CostFacts
    symbol_id: str
    freshness: str
    ordering_only: bool
    rank: int | None = None
    samples: int | None = None
    tier: str = "measured"
    share: Any = None
    lineage_id: str | None = None
    #: Functions the run measured outside production code.
    unlisted: int = 0
    #: Blocked time that earned this row its place, in run units. Never a lead.
    waits: float | None = None


@dataclass(frozen=True)
class Hotness:
    """The rows of both read models, without ``repository_id``."""

    #: ``symbol_hotness``: one per function, from its basis run.
    symbols: list[dict[str, Any]]
    #: ``workload_hotness``: the ranked functions of each workload's newest
    #: run that ranks any.
    workloads: list[dict[str, Any]]


def derive_hotness(
    runs: Sequence[RunFacts],
    costs: Mapping[str, Sequence[CostFacts]],
    current: CurrentFunctions,
    origins: Mapping[str, str],
    *,
    head_commit: str | None,
    rules: HotnessRules,
) -> Hotness:
    """Both read models for *runs*.

    *costs* holds each run's cost rows by run id, *origins* the
    ``code_origin`` of every current symbol's file and *head_commit* the
    indexed commit. A ``benchmark`` run is skipped. Pure, so the rules are
    tested without a store.
    """
    rows_by_symbol: dict[str, list[_Row]] = {}
    for run in runs:
        if run.workload_class == BENCHMARK_CLASS:
            continue
        for row in _run_rows(run, costs.get(run.id, ()), current, origins, head_commit, rules):
            rows_by_symbol.setdefault(row.symbol_id, []).append(row)

    listed = [r for rows in rows_by_symbol.values() for r in rows if r.tier != "measured"]
    ranking = _ranking_runs({r.run.id: r.run for r in listed}.values())
    symbols: list[dict[str, Any]] = []
    for symbol_id in sorted(rows_by_symbol):
        rows = rows_by_symbol[symbol_id]
        kept, dropped = _newest_per_workload(rows, ranking)
        # Only runs that still decide count toward the runs rule: an older run
        # of a workload whose newer run ranks the function differently is history.
        leading = [r for r in kept if r.tier != "measured" and _may_lead(r)]
        if len({r.run.id for r in leading}) >= rules.lead_min_runs:
            for r in leading:
                r.tier = "lead_candidate"
        basis = min(kept or dropped, key=_basis_order)
        stored = _stored(basis, run_count=len({r.run.id for r in rows}))
        if not kept and basis.freshness != "stale":
            # A stale row already ranks nothing and says why; only a fresh one
            # could outlive the newer run with its old rank.
            stored.update(_SUPERSEDED)
        stored["drivers_json"] = _current_drivers(stored["drivers_json"], current)
        symbols.append(stored)
    # A newer run that ranks nothing never hides the run before it that does.
    newest = newest_runs({r.run.id: r.run for r in listed}.values())
    workloads = [_workload_row(r) for r in listed if r.run.id in newest]
    workloads.sort(key=lambda w: (w["run_id"], w["rank"], w["symbol_id"]))
    return Hotness(symbols, workloads)


#: The freshness of a function only older runs of its workloads measured.
SUPERSEDED = "superseded"
#: What such a function's row stores over its basis row: no place, no tier, no
#: step; the numbers stay as that run's history.
_SUPERSEDED: Mapping[str, Any] = {
    "freshness": SUPERSEDED,
    "own_wait_share": None,
    "tier": "measured",
    "rank": None,
    "inside_json": None,
    "drivers_json": None,
}


def _ranking_runs(runs: Iterable[RunFacts]) -> dict[tuple[str, str], list[RunFacts]]:
    """Each workload's runs that rank any function, newest first (by name and
    environment, as :func:`newest_runs` groups them)."""
    out: dict[tuple[str, str], list[RunFacts]] = {}
    for run in runs:
        out.setdefault((run.workload_name, run.environment), []).append(run)
    for group in out.values():
        group.sort(key=run_age_key, reverse=True)
    return out


def _newest_per_workload(
    rows: list[_Row], ranking: Mapping[tuple[str, str], list[RunFacts]]
) -> tuple[list[_Row], list[_Row]]:
    """*rows* (one function's) split into those that may be its basis and the
    history its workloads' newer runs replaced.

    Per workload, the newest run that ranks any function decides: its row is
    kept, and the rows of that workload's older runs are history. A function
    that run does not hold has dropped out of the workload, unless the run
    could have left it out: a dirty run (frames in changed code are not
    joined) or one the per-run cap cut. Then its silence says nothing and the
    next run back decides. A row from a run newer than the decider (one that
    ranks nothing) stays a candidate, as before; so do all rows of a workload
    none of whose runs ranks anything.
    """
    by_workload: dict[tuple[str, str], list[_Row]] = {}
    for row in rows:
        by_workload.setdefault((row.run.workload_name, row.run.environment), []).append(row)
    kept: list[_Row] = []
    dropped: list[_Row] = []
    for key, group in by_workload.items():
        held = {row.run.id: row for row in group}
        decider = next(
            (run for run in ranking.get(key, ()) if run.id in held or _complete(run)),
            None,
        )
        if decider is None:
            kept += group
            continue
        older = [
            r for r in group if r.run.id != decider.id and run_age_key(r.run) < run_age_key(decider)
        ]
        kept += [r for r in group if not any(r is o for o in older)]
        dropped += older
    return kept, dropped


def _complete(run: RunFacts) -> bool:
    """A run whose silence on a function means it did not measure it: clean
    (or not known to be dirty) and not cut by the per-run cap."""
    return run.dirty is not True and not run.truncated


def newest_runs(runs: Iterable[Any]) -> set[str]:
    """The id of each workload's newest run, by name and environment.

    *runs* carry ``id``, ``workload_name``, ``environment`` and
    ``measured_at``; a run that did not say when it was measured counts from
    its ``ingested_at`` when it carries one.
    """
    newest: dict[tuple[str, str], Any] = {}
    for run in runs:
        key = (run.workload_name, run.environment)
        if key not in newest or run_age_key(run) > run_age_key(newest[key]):
            newest[key] = run
    return {run.id for run in newest.values()}


def commit_position(run: Any, runs: Iterable[Any], head_commit: str | None) -> str:
    """Where *run*'s commit sits against the indexed *head_commit*.

    ``indexed`` at it; ``ahead`` when added after the newest of *runs* of the
    same history (kind, workload, environment) at the indexed commit,
    ``older`` when added before it; ``other`` when no such run is at the
    indexed commit to compare with, or either commit is unknown. Another
    workload's run never places it: a test run added late says nothing about
    where a profile sits.
    Ingest order (measurement time for a run stored without one), the rule
    the UI's ``commitPosition`` reads from the runs list, so the two agree.
    Ceiling: ingest order is commit order for runs a CI job adds on each
    push; an old commit added late reads as ahead. Git order needs a
    checkout, which a host's read path does not have.
    """
    if not run.commit_sha or not head_commit:
        return "other"
    if run.commit_sha == head_commit:
        return "indexed"
    history = _history(run)
    anchors = [
        _ingest_time(r) for r in runs if r.commit_sha == head_commit and _history(r) == history
    ]
    if not anchors:
        return "other"
    return "ahead" if _ingest_time(run) > max(anchors) else "older"


def _history(run: Any) -> tuple[Any, ...]:
    return (getattr(run, "kind", None), run.workload_name, run.environment)


def _ingest_time(run: Any) -> float:
    """When *run* was stored (its measured time only when that is unknown): the
    commit-position estimate of :func:`commit_position`, not the run's age."""
    at = as_utc(getattr(run, "ingested_at", None) or run.measured_at)
    return at.timestamp() if at else 0.0


def run_age_key(run: Any) -> tuple[float, float, str]:
    """Sort key for "newest run": when it was measured, else when it was stored;
    then when it was stored, so of two runs measured at the same time the one
    added later is newer; then its id.

    The one precedence between ``measured_at`` and ``ingested_at``; a reader
    ordering runs by age sorts by this, never by its own pick of the two.
    """
    stored = as_utc(getattr(run, "ingested_at", None))
    at = as_utc(run.measured_at) or stored
    return (at.timestamp() if at else 0.0, stored.timestamp() if stored else 0.0, run.id)


def _workload_row(row: _Row) -> dict[str, Any]:
    """One ranked function of one run (``workload_hotness``)."""
    run, cost = row.run, row.cost
    shares = not row.ordering_only
    return {
        "run_id": run.id,
        "symbol_id": row.symbol_id,
        "rank": row.rank,
        "tier": row.tier,
        "total_share": _share(cost.total_value, run.total_value) if shares else None,
        "self_share": _share(cost.self_value, run.total_value) if shares else None,
        "wait_share": _share(row.waits, run.total_value),
        "share_low": row.share.low if row.share is not None else None,
        "share_high": row.share.high if row.share is not None else None,
        "samples": row.samples,
        "freshness": row.freshness,
        "ordering_only": row.ordering_only,
    }


def _run_rows(
    run: RunFacts,
    costs: Sequence[CostFacts],
    current: CurrentFunctions,
    origins: Mapping[str, str],
    head_commit: str | None,
    rules: HotnessRules,
) -> list[_Row]:
    """One run's production rows, ranked and tiered within the run."""
    ordering_only = any(c.call_count is not None for c in costs)
    at_head = coverage_freshness(run.commit_sha, head_commit) == "current"
    rows: list[_Row] = []
    for cost in costs:
        symbol_id = current.current_id(cost)
        if origins.get(file_of_symbol(symbol_id)) != "production":
            continue
        # A digest was stored, so the function was indexed when the run was added.
        removed = cost.body_digest is not None and symbol_id not in current.digest
        rows.append(
            _Row(
                run,
                cost,
                symbol_id,
                freshness=_freshness(at_head and not removed, cost.body_digest, current.digest.get(symbol_id)),
                ordering_only=ordering_only,
                samples=_samples(run, cost),
                lineage_id=cost.lineage_id,
                unlisted=len(costs),
            )
        )
    # Ingest counted before the cap; a run stored without that count falls
    # back to the rows kept.
    for row in rows:
        row.unlisted = (
            run.unlisted_symbols if run.unlisted_symbols is not None else row.unlisted - len(rows)
        )
    kept = _one_per_symbol(rows)
    _rank(kept, run_samples(run), rules)
    return kept


def _one_per_symbol(rows: list[_Row]) -> list[_Row]:
    """Costliest first (self, then inclusive), stale rows last; a symbol reached twice
    (two old ids, one now) keeps the first."""
    rows = sorted(
        rows,
        key=lambda r: (
            r.freshness == "stale",
            -(r.cost.self_value or 0.0),
            -(r.cost.total_value or 0.0),
            r.cost.symbol_id,
        ),
    )
    seen: set[str] = set()
    kept: list[_Row] = []
    for row in rows:
        if row.symbol_id not in seen:
            seen.add(row.symbol_id)
            kept.append(row)
    return kept


def _rank(rows: list[_Row], n: int | None, rules: HotnessRules) -> None:
    """Place, tier and interval for *rows* (costliest first).

    Stale rows take no place, and neither does a row that cost nothing itself
    (a function that only calls others): it stays measured, never ranked, even
    in a run with fewer costly functions than the top, nor a row under the
    sample floor, so the places listed never skip a number. A tracer's rows
    order by what the tracer gave and are exempt. The run's wait owners, when
    it has any, take the next places (:func:`_rank_wait_owners`).
    """
    place = 0
    for row in rows:
        if not _takes_place(row):
            continue
        counted = row.samples is not None
        if not row.ordering_only and n is not None and counted and row.samples <= n:
            row.share = _share_interval(row, n)
        if counted and row.samples < rules.min_samples:
            continue
        place += 1
        row.rank = place
        if place <= rules.top_n:
            row.tier = "ranked"
        if row.tier == "ranked" and _measures_cost(row) and _clears_share_rule(row, rules):
            row.tier = "lead_candidate"
    _rank_wait_owners(rows, n, rules, place)


def _rank_wait_owners(rows: list[_Row], n: int | None, rules: HotnessRules, place: int) -> None:
    """The places after *place* (the self-ranked rows) for the run's wait
    owners (module docstring), most waits first.

    A function's waits are its time blocked directly below it, as its run's
    ``inside`` names them (a subprocess, a lock, a sleep, an event loop it
    started): the function issuing the wait, which no self rank can name.
    Each one holding :data:`~.status.HOLDS` of the run is named, so at most
    four are, and two that share a run's waits (a ``git status`` here, an update
    check there) are both named. In a run whose unit is ``samples`` (each
    sample one tick of a rate sampler) its share of the run's samples must
    reach :data:`HotnessRules.min_samples`, as a self rank must. A run in a
    time unit is held to it as a whole run, not in its waits: such a sampler (a
    pyinstrument profile) charges each sample the time since the last, so a
    blocking call is one or two samples carrying its measured length, but a
    run of fewer samples than one function needs to rank ranks no wait owner
    either: ``pre-commit run`` holds 27 samples, ``browser-use --help`` 9, and
    neither says which of its calls are typical. Ceiling: a wait two
    calls below it, under another repo function, is that function's. A
    function the per-run cap dropped cannot own one. A time-unit run that
    counted no samples is not held to the floor.
    """
    run = rows[0].run if rows else None
    if run is None or not run.total_value or not run.wait_value:
        return
    owners = [(waits, row) for row in rows if (waits := _owned_waits(row, n, rules))]
    owners.sort(key=lambda o: (-o[0], o[1].symbol_id))
    for waits, row in owners:
        place += 1
        row.rank, row.waits = place, waits
        if place <= rules.top_n:
            row.tier = "ranked"


def _owned_waits(row: _Row, n: int | None, rules: HotnessRules) -> float:
    """*row*'s own waits when they make it a wait owner (:func:`_rank_wait_owners`), else 0."""
    run = row.run
    if row.rank is not None or row.ordering_only or row.freshness == "stale":
        return 0.0
    # Never more than the run's waits: a wait on work the run sampled on another
    # thread or process is in no bucket (``profile_convert``), but its caller's
    # ``inside`` still names it a wait.
    waits = min(_own_waits(row.cost), run.wait_value or 0.0)
    share = waits / run.total_value if run.total_value else 0.0
    held = share >= HOLDS and waits >= WAIT_OWNER_OWN * (row.cost.total_value or 0.0)
    return waits if held and _wait_floor(run, share, n, rules.min_samples) else 0.0


def _wait_floor(run: RunFacts, share: float, n: int | None, floor: int) -> bool:
    """A run in ticks (unit ``samples``) holds *floor* of them in the waits; a
    run in a time unit that counted its samples holds *floor* in all, the bar
    under which the whole run is too short to rank (``evidence add`` warns)."""
    if n is None:
        return True
    return share * n >= floor if run.unit == "samples" else n >= floor


def _own_waits(cost: CostFacts) -> float:
    """*cost*'s time blocked directly below it, at least: its inclusive time
    times the share of each ``inside`` item of kind ``wait`` whose stacks end
    in a wait frame (its ``leaf``, the heaviest place the item's stacks end).
    An item is named by the kind most of its time has, so its whole share may
    hold active work too, and the leaf's share is the part known to block. An
    item with no leaf of its own is left out."""
    if not cost.inside_json or not cost.total_value:
        return 0.0
    try:
        inside = json.loads(cost.inside_json)
    except ValueError:
        return 0.0
    items = inside if isinstance(inside, list) else ()
    return cost.total_value * min(sum(_blocked(item) for item in items), 1.0)


def _blocked(item: Any) -> float:
    """The share of one ``inside`` item of kind ``wait`` whose stacks end in a wait frame."""
    if not isinstance(item, Mapping) or item.get("kind") != "wait":
        return 0.0
    leaf = item.get("leaf")
    if isinstance(leaf, Mapping) and leaf.get("kind") == "wait":
        return float(leaf.get("share") or 0.0)
    return 0.0


def _share_interval(row: _Row, n: int) -> Interval:
    """The function's self share of the run's time, with an interval around it.

    The share is a share of time (``self_value / total_value``) and the
    interval comes from the sample counts (Wilson on ``samples`` of *n*). The
    two differ whenever samples carry unequal time, which a sampler's do (each
    sample is charged the time since the last, so a sample inside a blocking
    call weighs more): on one real run a function held 3.6% of the time and
    4.0% of the samples, and the raw count interval (3.8% to 4.2%) left out
    the share it was printed beside. The counts still say how firm the share
    is, so their interval is scaled by the time-to-count ratio: the relative
    width stays, the bounds bracket the share that is shown and ranked.
    A run without a time total keeps the count interval.
    """
    counts = wilson_interval(row.samples or 0, n)
    share = _share(row.cost.self_value, row.run.total_value)
    if share is None:
        return counts
    if counts.estimate <= 0:
        return Interval(share, 0.0, max(counts.high, share), n, counts.method, counts.confidence)
    scale = share / counts.estimate
    return Interval(
        share,
        min(counts.low * scale, share),
        max(min(counts.high * scale, 1.0), share),
        n,
        counts.method,
        counts.confidence,
    )


def _takes_place(row: _Row) -> bool:
    """Fresh, and a cost of its own (a tracer's rows order by what it gave)."""
    if row.freshness == "stale":
        return False
    return row.ordering_only or (row.cost.self_value or 0.0) > 0


def _freshness(at_head: bool, measured_digest: str | None, current_digest: str | None) -> str:
    """Not at the indexed commit (or either commit unknown): the stored body decides."""
    if at_head:
        return "current"
    if measured_digest and measured_digest == current_digest:
        return "body_unchanged"
    return "stale"


def _samples(run: RunFacts, cost: CostFacts) -> int | None:
    """Self samples on the function (the cost it is ranked by): counted, or its
    self value when the unit is samples."""
    if cost.self_samples is not None:
        return cost.self_samples
    if run.unit == "samples" and cost.self_value is not None:
        return round(cost.self_value)
    return None


def run_samples(run: RunFacts) -> int | None:
    """Samples in the whole run: counted, or its total when the unit is samples."""
    if run.total_samples is not None:
        return run.total_samples
    if run.unit == "samples" and run.total_value is not None:
        return round(run.total_value)
    return None


def _measures_cost(row: _Row) -> bool:
    """A sampled share at the current body: what the share rule can read, in any class."""
    return not row.ordering_only and row.freshness != "stale"


def _may_lead(row: _Row) -> bool:
    """A sampled, fresh row of a class that may lead, ranked for its own time (not its waits)."""
    return (
        row.run.workload_class in LEAD_CLASSES
        and not row.ordering_only
        and row.freshness != "stale"
        and row.waits is None
    )


def _clears_share_rule(row: _Row, rules: HotnessRules) -> bool:
    """The share rule, on the self share of the run's time: a run with no time
    total has no share to show, so it never clears it."""
    share = row.share
    return (
        share is not None
        and _share(row.cost.self_value, row.run.total_value) is not None
        and share.estimate >= rules.lead_min_share
        and share.low >= rules.lead_min_lower_bound
    )


def _basis_order(row: _Row) -> tuple[Any, ...]:
    """Fresh first, then the strongest tier, a class that may lead, the best rank, the newest.

    A run in a class that may not lead counts as ``ranked`` at best here, so a
    unit-test run never becomes the basis over a leading run that ranks the
    function.
    """
    measured, stored, _ = run_age_key(row.run)
    tier = TIERS.index(row.tier)
    if row.run.workload_class not in LEAD_CLASSES:
        tier = min(tier, TIERS.index("ranked"))
    return (
        row.freshness == "stale",
        -tier,
        row.run.workload_class not in LEAD_CLASSES,
        row.rank if row.rank is not None else float("inf"),
        -measured,
        -stored,
        row.run.id,
    )


def _share(value: float | None, total: float | None) -> float | None:
    if value is None or total is None or total <= 0:
        return None
    return min(value / total, 1.0)


def _current_drivers(drivers_json: str | None, current: CurrentFunctions) -> str | None:
    """*drivers_json* with each caller's ``symbol`` checked against the index: one
    the index no longer holds (renamed, moved, deleted) keeps only its file, as a
    caller that never joined does. The caller's own lineage is not stored, so it
    is never followed. With no indexed bodies to check against, kept as stored."""
    if not drivers_json or not current.digest:
        return drivers_json
    drivers = json.loads(drivers_json)
    for driver in drivers:
        symbol = driver.get("symbol")
        if symbol is not None and symbol not in current.digest:
            del driver["symbol"]
            driver["path"] = file_of_symbol(symbol)
    return json.dumps(drivers, sort_keys=True)


def _stored(row: _Row, *, run_count: int) -> dict[str, Any]:
    run, cost = row.run, row.cost
    shares = not row.ordering_only
    return {
        "symbol_id": row.symbol_id,
        "lineage_id": row.lineage_id,
        "tier": row.tier,
        "total_share": _share(cost.total_value, run.total_value) if shares else None,
        "self_share": _share(cost.self_value, run.total_value) if shares else None,
        "share_low": row.share.low if row.share is not None else None,
        "share_high": row.share.high if row.share is not None else None,
        "samples": row.samples,
        "own_wait_share": _share(row.waits, run.total_value),
        "run_samples": run_samples(run),
        "rank": row.rank,
        "explained_share": run_share(run.total_value, run.explained_value),
        **time_split(run),
        "run_unlisted": row.unlisted,
        "workload_name": run.workload_name,
        "workload_command": run.workload_command,
        "workload_class": run.workload_class,
        "value_kind": run.value_kind,
        "ordering_only": row.ordering_only,
        "freshness": row.freshness,
        "run_id": run.id,
        "run_count": run_count,
        "evidence_commit_sha": run.commit_sha,
        "measured_at": run.measured_at,
        "inside_json": cost.inside_json,
        "drivers_json": cost.drivers_json,
    }


async def rebuild_symbol_hotness(
    session: Any,
    repository_id: str,
    *,
    head_commit: str | None,
    rules: HotnessRules,
    gone: Collection[str] = (),
) -> int | None:
    """Rebuild the repository's ``symbol_hotness`` and ``workload_hotness``
    from its stored profile runs.

    Returns the ``symbol_hotness`` rows written, or ``None`` when no profile
    run is stored: then nothing is read past one indexed lookup and one delete
    per table on the key prefix clears any rows left, so an index without
    evidence pays next to nothing.
    Partial runs are not a basis. *gone* names files whose functions are still stored
    but left the code: an update rebuilds before it prunes them.
    """
    from repowise.core.persistence.crud import (
        hotness_inputs,
        replace_symbol_hotness,
        replace_workload_hotness,
        stored_bodies,
    )

    from .ingest import load_origins

    inputs = await hotness_inputs(session, repository_id)
    if inputs is None:
        # One delete on the key prefix: rows left from runs no longer stored go.
        await replace_symbol_hotness(session, repository_id, [])
        await replace_workload_hotness(session, repository_id, [])
        return None
    runs, costs = inputs
    bodies = await stored_bodies(session, repository_id, None, indexed=True)
    current = CurrentFunctions.from_bodies(
        body for body in bodies if file_of_symbol(body.symbol_id) not in gone
    )
    paths = {
        file_of_symbol(current.current_id(cost)) for rows in costs.values() for cost in rows
    }
    origins = await load_origins(session, repository_id, paths)
    hotness = derive_hotness(runs, costs, current, origins, head_commit=head_commit, rules=rules)
    await replace_symbol_hotness(session, repository_id, hotness.symbols)
    await replace_workload_hotness(session, repository_id, hotness.workloads)
    return len(hotness.symbols)


async def refresh_symbol_hotness(
    session: Any,
    repository_id: str,
    *,
    head_commit: str | None,
    repo_path: Any,
    gone: Collection[str] = (),
) -> None:
    """:func:`rebuild_symbol_hotness` for an index or update run, with the repo's rules.

    In its own savepoint and best effort: a failure keeps the rows already
    stored and never fails the run that called it.
    """
    import structlog

    from repowise.core.repo_config import load_repo_config

    try:
        rules = hotness_rules(load_repo_config(repo_path) if repo_path is not None else None)
        async with session.begin_nested():
            await rebuild_symbol_hotness(
                session, repository_id, head_commit=head_commit, rules=rules, gone=gone
            )
    except Exception as exc:
        structlog.get_logger(__name__).warning("symbol_hotness_skipped", error=str(exc))
    # A function the rebuilt rows say ran is no dead-code cleanup candidate.
    from repowise.core.persistence.crud import refresh_ran_findings

    await refresh_ran_findings(session, repository_id)


__all__ = [
    "BENCHMARK_CLASS",
    "LEAD_CLASSES",
    "SUPERSEDED",
    "TIERS",
    "WAIT_OWNER_OWN",
    "CostFacts",
    "CurrentFunctions",
    "Hotness",
    "HotnessRules",
    "RunFacts",
    "commit_position",
    "derive_hotness",
    "hotness_rules",
    "newest_runs",
    "rank_floor",
    "rebuild_symbol_hotness",
    "refresh_symbol_hotness",
    "run_samples",
]
