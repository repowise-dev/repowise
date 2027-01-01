"""Repo-wide co-change accumulation + change entropy (FULL-tier signals).

A single ``git log --name-status`` walk feeds two history signals at once:

* **Co-change** — decay-weighted co-occurrence pairs across tracked files,
  each carrying its raw shared-commit count and both files' commit totals.
* **Change entropy** — Hassan's History Complexity Metric (2009), capturing
  how scattered each file's changes are over time.

Both are derived from the same commit iteration so the FULL tier (and the
backfill worker) pay for only one ``git log`` subprocess. The ESSENTIAL tier
defers the whole walk; absent fields are treated as "no signal" downstream.
"""

from __future__ import annotations

import heapq
import json
import math
import subprocess
import time
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import structlog

from ...analysis.git_cli import run_git
from ...co_change import canonical_pair
from ._constants import (
    _CO_CHANGE_COMMIT_DECAY_TAU,
    _CO_CHANGE_DECAY_TAU,
    _DEFAULT_CO_CHANGE_COMMIT_LIMIT,
    _MAX_FILES_PER_COMMIT_FOR_COCHANGE,
    _MAX_FILES_PER_COMMIT_FOR_ENTROPY,
    _MAX_PARTNERS_PER_FILE,
    _MIN_CO_CHANGE_SUPPORT,
)
from .records import RenameTrail, name_status_path

logger = structlog.get_logger(__name__)

__all__ = ["CoChangeWalk", "compute_co_changes_and_entropy", "windowed_partners"]


@dataclass
class CoChangeWalk:
    """Everything one ``git log --name-status`` walk yields, keyed by file path.

    A record rather than a tuple, like ``PriorDefects`` and ``FixWalk`` in the
    orchestrator that consumes this, because the walk keeps acquiring signals.

    ``partners`` is the truncated top-``max_partners`` list that reaches
    ``co_change_partners_json``; its length is a storage cap, not a quantity.
    ``partner_count`` and ``partner_mass`` are measured over every qualifying
    partner before that truncation — the count for a human to read, the decayed
    mass for ranking, since only the mass can fall again.

    ``ran`` is False when git could not be read or the tier leaves the walk out: a file
    absent from the maps is then unknown, not a measured zero.
    """

    partners: dict[str, list[dict]] = field(default_factory=dict)
    entropy: dict[str, float] = field(default_factory=dict)
    partner_count: dict[str, int] = field(default_factory=dict)
    partner_mass: dict[str, float] = field(default_factory=dict)
    ran: bool = False

    def row_fields(self, path: str) -> dict[str, Any]:
        """The ``git_metadata`` fields this walk measured for *path*; none if it did not run."""
        if not self.ran:
            return {}
        return {
            "co_change_partners_json": json.dumps(self.partners.get(path, [])),
            "co_change_partner_count": self.partner_count.get(path, 0),
            "co_change_mass": self.partner_mass.get(path, 0.0),
            "change_entropy": self.entropy.get(path, 0.0),
        }


def _partner_records(
    kept: dict[str, list[tuple[float, str]]],
    pair_support: dict[tuple[str, str], int],
    pair_focused: dict[tuple[str, str], int],
    pair_last_date: dict[tuple[str, str], int],
    file_commits: dict[str, int],
) -> dict[str, list[dict]]:
    """The persisted partner list per file, strongest first, equal weights by path.

    Ordered by the exact weight, because decay moves which weights are equal
    once rounded, and the order of those would change with every commit.
    ``self_commits`` / ``partner_commits`` are each file's commit total over
    this same walk, so a reader can state a directional confidence without
    borrowing a denominator computed over a different window.
    ``focused_frequency`` is ``frequency`` without the sweep commits change
    entropy also drops, for a reader that treats a pair as evidence.
    """
    out: dict[str, list[dict]] = {}
    for owner, heap in kept.items():
        records = []
        for score, other in sorted(heap, key=lambda partner: (-partner[0], partner[1])):
            pair = canonical_pair(owner, other)
            last_ts = pair_last_date.get(pair, 0)
            records.append(
                {
                    "file_path": other,
                    "co_change_count": round(score, 4),
                    "frequency": pair_support[pair],
                    "focused_frequency": pair_focused.get(pair, 0),
                    "self_commits": file_commits[owner],
                    "partner_commits": file_commits[other],
                    "last_co_change": (
                        datetime.fromtimestamp(last_ts, tz=UTC).strftime("%Y-%m-%d")
                        if last_ts > 0
                        else None
                    ),
                }
            )
        out[owner] = records
    return out


@dataclass
class _WalkTally:
    """Per-pair and per-file accumulators of one ``git log`` walk."""

    now_ts: float
    pair_scores: defaultdict[tuple[str, str], float] = field(
        default_factory=lambda: defaultdict(float)
    )
    pair_support: defaultdict[tuple[str, str], int] = field(
        default_factory=lambda: defaultdict(int)
    )
    pair_focused: defaultdict[tuple[str, str], int] = field(
        default_factory=lambda: defaultdict(int)
    )
    pair_last_date: dict[tuple[str, str], int] = field(default_factory=dict)  # latest Unix ts
    file_commits: defaultdict[str, int] = field(default_factory=lambda: defaultdict(int))
    entropy_scores: defaultdict[str, float] = field(default_factory=lambda: defaultdict(float))

    def add_commit(self, current: set[str], current_ts: int, current_ordinal: int) -> None:
        """Fold one commit's tracked files into the tallies."""
        n = len(current)
        # Counted before the pair guard: a commit where a file changed alone is
        # still one of its commits, and it is the denominator that decides
        # whether the file ever changes without its partner.
        for path in current:
            self.file_commits[path] += 1
        if n < 2:
            return
        age_days = max((self.now_ts - current_ts) / 86400.0, 0.0)
        # Calendar clock, for change entropy only.
        weight = math.exp(-age_days / _CO_CHANGE_DECAY_TAU)
        # Commit clock, for the co-change pair mass.
        pair_decay = math.exp(-current_ordinal / _CO_CHANGE_COMMIT_DECAY_TAU)

        # Change entropy (Hassan HCM). The commit-as-period entropy is
        # ``log2(n)``; each of its files gets the uniform ``1/n`` share, so the
        # per-file contribution is ``weight * log2(n) / n``. Wide mass-edit
        # commits are excluded with a tighter cap than co-change.
        if n <= _MAX_FILES_PER_COMMIT_FOR_ENTROPY:
            contribution = weight * math.log2(n) / n
            for path in current:
                self.entropy_scores[path] += contribution

        if n > _MAX_FILES_PER_COMMIT_FOR_COCHANGE:
            # Mass-edit commit: no pairs (see the constant's docstring).
            logger.debug(
                "co_change_skip_oversized_commit",
                files_in_commit=n,
                threshold=_MAX_FILES_PER_COMMIT_FOR_COCHANGE,
            )
            return
        # Split the commit's weight across the files it touched, so a pair from
        # a two-file commit outweighs one from a fifty-file commit.
        self._add_pairs(
            sorted(current),
            current_ts,
            pair_decay / (n - 1),
            n <= _MAX_FILES_PER_COMMIT_FOR_ENTROPY,
        )

    def _add_pairs(
        self, sorted_files: list[str], current_ts: int, pair_weight: float, focused: bool
    ) -> None:
        for i in range(len(sorted_files)):
            for j in range(i + 1, len(sorted_files)):
                pair = (sorted_files[i], sorted_files[j])
                self.pair_scores[pair] += pair_weight
                self.pair_support[pair] += 1
                if focused:
                    self.pair_focused[pair] += 1
                if pair not in self.pair_last_date or current_ts > self.pair_last_date[pair]:
                    self.pair_last_date[pair] = current_ts


def _walk_commits(
    raw: str,
    all_files: set[str],
    tally: _WalkTally,
    on_commit_done: Callable[[], None] | None,
) -> None:
    """Feed every commit block of *raw* to *tally*, filing renamed paths under HEAD's name."""
    current: set[str] = set()
    moved: list[tuple[str, str]] = []
    renames = RenameTrail()
    current_ts: int = 0
    # Position in the newest-first walk (0 is HEAD): the pair decay's clock.
    current_ordinal: int = 0
    commits_seen: int = 0

    for line in raw.split("\n"):
        if line == "\x00" or line.startswith("\x00"):
            # Commit boundary — flush previous, parse timestamp.
            tally.add_commit(current, current_ts, current_ordinal)
            for old_path, new_path in moved:
                renames.record(old_path, new_path)
            current = set()
            moved = []
            ts_part = line.lstrip("\x00").strip()
            try:
                current_ts = int(ts_part)
            except (ValueError, TypeError):
                current_ts = 0
            current_ordinal = commits_seen
            commits_seen += 1
            if on_commit_done is not None:
                on_commit_done()
        elif line.strip():
            path, renamed_from = name_status_path(line)
            if renamed_from:
                moved.append((renamed_from, path))
            path = renames.resolve(path)
            if path in all_files:
                current.add(path)

    tally.add_commit(current, current_ts, current_ordinal)  # final commit


def _strongest_partners(
    tally: _WalkTally, max_partners: int
) -> tuple[dict[str, list[tuple[float, str]]], dict[str, int], dict[str, float]]:
    """Each file's ``max_partners`` strongest partners, plus breadth over every partner.

    A bounded min-heap per file keeps the persisted column linear in the file
    count. Returns ``(kept, partner_count, partner_mass)``.
    """
    kept: defaultdict[str, list[tuple[float, str]]] = defaultdict(list)
    partner_count: defaultdict[str, int] = defaultdict(int)
    partner_mass: defaultdict[str, float] = defaultdict(float)

    def _offer(owner: str, other: str, score: float) -> None:
        heap = kept[owner]
        if len(heap) < max_partners:
            heapq.heappush(heap, (score, other))
        elif score > heap[0][0]:
            heapq.heapreplace(heap, (score, other))

    for pair, score in tally.pair_scores.items():
        if tally.pair_support[pair] < _MIN_CO_CHANGE_SUPPORT:
            continue
        a, b = pair
        # Past the support filter, before the heap: breadth over every partner.
        partner_count[a] += 1
        partner_count[b] += 1
        partner_mass[a] += score
        partner_mass[b] += score
        _offer(a, b, score)
        _offer(b, a, score)
    return kept, partner_count, partner_mass


def compute_co_changes_and_entropy(
    repo: Any,
    all_files: set[str],
    commit_limit: int = _DEFAULT_CO_CHANGE_COMMIT_LIMIT,
    max_partners: int = _MAX_PARTNERS_PER_FILE,
    on_commit_done: Callable[[], None] | None = None,
    on_co_change_start: Callable[[int], None] | None = None,
    as_of_ts: float | None = None,
) -> CoChangeWalk:
    """Walk recent commits once, returning every history signal it yields.

    Uses a single ``git log --name-status`` call instead of spawning one
    ``git diff`` subprocess per commit — O(1) processes vs O(commit_limit).
    Its rename rows file each older commit under the path at HEAD, so a file
    keeps its co-change partners and entropy across a rename, like its churn.

    **Co-change** applies exponential decay so recent co-changes weigh more
    than ancient ones, and divides each commit's weight by ``n - 1`` so a pair
    carries the same mass whether it was seen alone or alongside a hundred
    other files. Without that, a commit contributes ``O(n^2)`` pairs at full
    weight and wide commits drown the signal.

    That decay is measured in COMMITS, not days: the exponent is the commit's
    position in this newest-first walk (see ``CO_CHANGE_COMMIT_DECAY_TAU``).
    Change entropy keeps the calendar clock it was calibrated on, because its
    consumer gates on a percentile that a near-uniform haircut barely reorders.

    ``partner_count`` and ``partner_mass`` are accumulated over every pair that
    clears ``_MIN_CO_CHANGE_SUPPORT``, BEFORE the ``max_partners`` truncation.

    Each pair also keeps ``frequency`` (shared commits, undecayed) and both
    files' commit totals from this same walk, so a caller can state a
    directional confidence without borrowing a denominator computed over a
    different window. Pairs below ``_MIN_CO_CHANGE_SUPPORT`` shared commits are
    dropped, then each file keeps its ``max_partners`` strongest — both
    scale-free, unlike a cutoff on the weight, which shifts whenever the
    weighting does.

    ``on_co_change_start(total)`` is called once with the actual number of
    commits found; ``on_commit_done()`` after each commit block. Both run from a
    thread-pool thread; callers must ensure thread safety.

    **Change entropy** adapts Hassan's History Complexity Metric: each commit is
    a one-period window whose entropy is ``log2(|F|)`` (``|F|`` = tracked files
    it touched), distributed uniformly (``1/|F|`` each) across those files with
    the same temporal decay. A file only ever changed alone (``|F| == 1``, so
    ``log2(1) == 0``) accrues no entropy; a file repeatedly caught in wide,
    scattered commits accrues a lot. Commits touching more than
    ``_MAX_FILES_PER_COMMIT_FOR_ENTROPY`` files are dropped as noise. The return
    value maps ``file_path → decayed HCM sum`` (only files with a positive sum).
    """
    # Decay is anchored to the repo's newest commit when the orchestrator passes
    # it, so it is deterministic and correct on a historical checkout.
    tally = _WalkTally(now_ts=as_of_ts if as_of_ts is not None else time.time())

    try:
        # %x00 = commit separator, %ct = committer timestamp (Unix epoch).
        # ``-M`` explicitly, so the rename rows survive ``diff.renames=false``.
        raw = repo.git.log(
            f"-{commit_limit}",
            "-M",
            "--name-status",
            "--no-merges",
            "--format=%x00%ct",
        )
    except Exception:
        return CoChangeWalk()

    actual_commits = raw.count("\x00")
    if on_co_change_start is not None:
        on_co_change_start(actual_commits)

    _walk_commits(raw, all_files, tally, on_commit_done)
    kept, partner_count, partner_mass = _strongest_partners(tally, max_partners)

    result = _partner_records(
        kept, tally.pair_support, tally.pair_focused, tally.pair_last_date, tally.file_commits
    )

    entropy = {fp: round(score, 6) for fp, score in tally.entropy_scores.items() if score > 0.0}

    logger.debug(
        "co_change_computed",
        commits=actual_commits,
        tracked_files=len(all_files),
        pairs_considered=len(tally.pair_scores),
        pairs_above_support=sum(
            1 for c in tally.pair_support.values() if c >= _MIN_CO_CHANGE_SUPPORT
        ),
        files_with_partners=len(result),
        files_with_entropy=len(entropy),
        # Logged so the truncation is visible rather than silent.
        files_at_partner_cap=sum(1 for recs in result.values() if len(recs) >= max_partners),
        min_support=_MIN_CO_CHANGE_SUPPORT,
        max_partners=max_partners,
        commit_limit=commit_limit,
    )

    return CoChangeWalk(
        partners=result,
        entropy=entropy,
        partner_count=dict(partner_count),
        partner_mass={fp: round(mass, 6) for fp, mass in partner_mass.items()},
        ran=True,
    )


# A query-time walk serves one tool call: a git that takes longer than this is
# stuck, not slow, on any repository this has been run against.
_WINDOW_GIT_TIMEOUT_SECONDS = 20.0


def _git_log(repo_root: str, args: list[str]) -> str | None:
    """One ``git log``'s stdout, or ``None`` when git could not run it."""
    try:
        proc = run_git(args, repo_root, timeout=_WINDOW_GIT_TIMEOUT_SECONDS)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return proc.stdout if proc.returncode == 0 else None


def _commit_blocks(raw: str) -> list[tuple[int, str]]:
    """``(timestamp, block)`` per commit of a ``%x00%ct`` log, in its order."""
    blocks = []
    for chunk in raw.split("\x00")[1:]:
        stamp = chunk.split("\n", 1)[0].strip()
        blocks.append((int(stamp) if stamp.isdigit() else 0, "\x00" + chunk))
    return blocks


def _interleave(touched: str, renames: str) -> str:
    """Both logs as one newest-first stream.

    On a tie the touching commit goes first, so a commit in both logs resolves
    its own paths before its renames are recorded (``RenameTrail``). A
    rename-only block never touches the target, so the tally skips it.
    """
    merged = sorted(
        [(-ts, 0, i, b) for i, (ts, b) in enumerate(_commit_blocks(touched))]
        + [(-ts, 1, i, b) for i, (ts, b) in enumerate(_commit_blocks(renames))]
    )
    return "".join(b if b.endswith("\n") else b + "\n" for *_, b in merged)


@dataclass
class _TargetTally(_WalkTally):
    """A tally that folds only the commits touching ``target``."""

    target: str = ""

    def add_commit(self, current: set[str], current_ts: int, current_ordinal: int) -> None:
        if self.target in current:
            super().add_commit(current, current_ts, current_ordinal)


def windowed_partners(
    repo_root: str, target: str, since: str, all_files: set[str]
) -> tuple[list[dict], int] | None:
    """Co-change partners of *target* over the commits since *since*, counted plainly.

    The stored partners are a recency-decayed mass over the whole indexed walk,
    which cannot be cut back to a window. This walks the commits that touched
    *target* since the git date *since*, with every file each one changed
    (``--full-diff``), under the indexer's rules: merges skipped, renamed paths
    filed under HEAD's name, mass-edit commits dropped, and pairs below
    ``MIN_CO_CHANGE_SUPPORT`` shared commits left out. The window's renames are
    read in a second, rename-only walk and interleaved newest first, so a
    partner renamed in a commit that does not touch *target* still has its
    older commits filed under its name at HEAD.

    The pathspec keeps git's history simplification: a change merged in from
    side branches (backports) counts once, as on the mainline, not once per
    branch. It names *target* at HEAD, so *target*'s own commits from before
    a rename of it inside the window are not walked.

    Records have the persisted shape, so :func:`~repowise.core.co_change.parse_partners`
    reads them. ``co_change_count`` and ``frequency`` are both the plain number
    of shared commits in the window, so the strongest partner is the one that
    changed with *target* most often there; ties go to the more recent pair.
    ``partner_commits`` is left out: this walk sees only *target*'s commits.

    Returns ``(records, target_commits)``, or ``None`` when git cannot walk
    (no checkout, no git binary, a bad date, a timeout).
    """
    # Paths relative to the checkout the index names, which can sit below the
    # git top level (``git_cli.checkout_relative``).
    base = ["log", f"--since={since}", "-M", "--name-status", "--no-merges", "--relative"]
    touched = _git_log(
        repo_root, [*base, "--full-diff", "--format=%x00%ct", "--", f":(literal){target}"]
    )
    renames = _git_log(repo_root, [*base, "--diff-filter=R", "--format=%x00%ct"])
    if touched is None or renames is None:
        return None

    tally = _TargetTally(now_ts=0.0, target=target)
    _walk_commits(_interleave(touched, renames), all_files | {target}, tally, None)
    target_commits = tally.file_commits.get(target, 0)

    ranked: list[tuple[int, int, str, dict]] = []
    for pair, support in tally.pair_support.items():
        if target not in pair or support < _MIN_CO_CHANGE_SUPPORT:
            continue
        other = pair[1] if pair[0] == target else pair[0]
        last_ts = tally.pair_last_date.get(pair, 0)
        record = {
            "file_path": other,
            "co_change_count": float(support),
            "frequency": support,
            "focused_frequency": tally.pair_focused.get(pair, 0),
            "self_commits": target_commits,
            "last_co_change": (
                datetime.fromtimestamp(last_ts, tz=UTC).strftime("%Y-%m-%d")
                if last_ts > 0
                else None
            ),
        }
        ranked.append((-support, -last_ts, other, record))
    ranked.sort(key=lambda r: r[:3])
    return [r[3] for r in ranked], target_commits
