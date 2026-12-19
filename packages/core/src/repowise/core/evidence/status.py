"""What runtime evidence is stored, where each run's time went, and how fresh it is."""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from typing import Any

from repowise.core.analysis.health.coverage.freshness import coverage_freshness
from repowise.core.utc import as_utc


def profile_timing(run: Any) -> dict[str, int | float | None]:
    """Timing metadata shared by a parsed ProfileRun and its stored EvidenceRun."""
    if run is None or run.profile_count is None:
        return {}
    return {"profile_count": run.profile_count, "longest_profile_span": run.longest_profile_span}


def run_share(total: float | None, value: float | None) -> float | None:
    """*value*'s share of a run's *total*, rounded; ``None`` when either is unknown."""
    if total is None or value is None or total <= 0:
        return None
    return round(min(value / total, 1.0), 4)


def time_split(run: Any) -> dict[str, float | None]:
    """Where a stored profile run's time went: production repo code itself (waits
    and libraries excluded), waits, and libraries. ``None`` for a run stored
    before the split was recorded, or one whose file did not carry it."""
    total = run.total_value
    return {
        "repo_self_share": run_share(total, run.repo_self_value),
        "wait_share": run_share(total, run.wait_value),
        "library_share": run_share(total, run.library_value),
    }


def unattributed_share(run: Any) -> float | None:
    """The share of a stored profile run's time in none of :func:`time_split`'s
    buckets: test or tooling code, module bodies, unresolved frames, and
    stacks that run only the runtime (``evidence.profile_convert``). ``None``
    when the run did not record the split."""
    parts = (run.repo_self_value, run.wait_value, run.library_value)
    if run.total_value is None or any(v is None for v in parts):
        return None
    return run_share(run.total_value, max(run.total_value - sum(parts), 0.0))


#: Exporters whose speedscope file holds no samples because it was pruned:
#: pyinstrument's ``-r speedscope`` renderer drops frames under 1% of the run
#: and leaves their time on the caller. The sampled profile the ``evidence
#: setup`` recipe writes from pyinstrument counts its samples, so it is never
#: read as pruned.
_PRUNING_EXPORTERS = frozenset({"pyinstrument"})


def low_signal(run: Any) -> str | None:
    """Why a profile run (stored, or an ingested document) cannot rank with
    confidence, as one token; ``None`` for a run that counted its samples and
    for every other kind.

    ``pruned_1pct``: no sample counts, from an exporter that prunes small
    frames, so self times are inflated and small functions are missing.
    ``no_samples``: no sample counts otherwise, so no share has an interval.
    A deterministic tracer counts calls, not samples, and also reads
    ``no_samples``; its measured rows say ``ordering_only``.
    """
    if run.kind != "profile" or run.total_samples is not None:
        return None
    if (run.tool_name or "").lower() in _PRUNING_EXPORTERS:
        return "pruned_1pct"
    return "no_samples"


#: What fixes each :func:`low_signal` token, as ``evidence status`` and ``add`` print it.
LOW_SIGNAL_FIX = {
    "pruned_1pct": (
        "no sample counts, and frames under 1% of the run were pruned by the "
        "speedscope export; profile with the recipe `repowise evidence setup` prints "
        "(or py-spy) for counted samples"
    ),
    "no_samples": (
        "no sample counts, so no share has an interval; a sampling profiler "
        "(the recipe `repowise evidence setup` prints) records them"
    ),
}


def split_words(shares: Mapping[str, float | None]) -> str | None:
    """The split in words, repo code first: ``repo code itself 47%, waits 30%,
    libraries 12%``. ``None`` when the run did not record it."""
    repo = shares.get("repo_self_share")
    if repo is None:
        return None
    parts = [f"repo code itself {repo:.0%}"]
    for key, word in (("wait_share", "waits"), ("library_share", "libraries")):
        if shares.get(key) is not None:
            parts.append(f"{word} {shares[key]:.0%}")
    return ", ".join(parts)


#: Under this share of a run's time in repo code itself, faster repo code
#: moves the run little. Set on fourteen real profiles: runs bound by a
#: database, a framework or imports sat at 0.01% to 5.7% repo code, and the
#: lowest run whose own code held its hot functions sat at 16.7%.
REPO_BOUND = 0.10
#: The share waits or libraries must hold for the note to name them as where the time is.
HOLDS = 0.25
#: Run classes that sample a server, whose threads idle between requests: the
#: run stores no idle share, so the time no bucket names may be theirs.
_SERVER_CLASSES = frozenset({"load_test", "production"})


def _unbucketed(workload_class: Any) -> str:
    """What the time no bucket names may be: idle threads too for a server run."""
    idle = "idle threads, " if workload_class in _SERVER_CLASSES else ""
    return f"{idle}start-up, imports, frames outside indexed code"


def run_note(shares: Mapping[str, float | None], *, window_evidence: bool = False) -> str | None:
    """Why fixing repo code moves a run little, and where to look instead, for a
    run under :data:`REPO_BOUND` repo code itself; ``None`` otherwise or when
    the run did not record its split. The share itself is on the run already,
    so the note does not repeat it. Waits or libraries are named only when they
    hold :data:`HOLDS` of the run; otherwise the time is in what no bucket
    names (start-up, imports, frames outside indexed code, and idle threads in
    a server run: ``workload_class`` load_test or production). *window_evidence*:
    production statement or route rows are listed beside this production run."""
    if not outside_repo_code(shares):
        return None
    where = _where(shares, window_evidence) or (
        "most of its time is outside repo code and its libraries "
        f"({_unbucketed(shares.get('workload_class'))})"
    )
    return f"faster code of its own moves this run little: {where}"


def outside_repo_code(shares: Mapping[str, float | None]) -> bool:
    """Whether a run recorded its split and holds under :data:`REPO_BOUND` of
    its time in repo code itself."""
    repo = shares.get("repo_self_share")
    return repo is not None and repo < REPO_BOUND


def _where(shares: Mapping[str, float | None], window_evidence: bool) -> str | None:
    """Waits or libraries as where a run's time is, with what moves it, when
    either holds :data:`HOLDS` of the run; ``None`` otherwise."""
    wait, library = shares.get("wait_share") or 0.0, shares.get("library_share") or 0.0
    if max(wait, library) < HOLDS:
        return None
    if wait >= library:
        where = f"waits hold {wait:.0%}: fewer round-trips and queries, batched or cached, move it"
        if window_evidence:
            where += " (see the production statements and routes listed)"
        return where
    return (
        f"libraries hold {library:.0%}: calling them less (caching, batching, fewer "
        "queries) moves it"
    )


#: Why a profile with no frame in repo code has none, and how to get one:
#: the process sampled runs none of it (a server's master, a launcher) while
#: the processes it starts do.
NO_REPO_CODE_STEP = (
    "It sampled a process that runs none of it, such as a prefork server's master "
    "(gunicorn, uvicorn --workers, celery prefork) or a launcher: re-record with "
    "py-spy record --subprocesses, or profile the worker processes"
)


def sampled_no_repo_code(skipped: Mapping[str, int], matched: int | None) -> bool:
    """Whether a profile sampled no frame in the checkout: nothing matched and
    every entry it left out ran outside the repository (``outside_repo``).

    Read from what a run stores (``units_matched``, ``skipped_json``) and what
    ``evidence add`` reports (``matched``, ``skipped``). A frame in a generated
    or vendored file, or one that did not resolve, is in the checkout, so such
    a run is not one. Ceiling: a master that imported the app before forking
    (gunicorn ``--preload``) sampled the app's module bodies, so it reads as
    a run that did run repo code."""
    return not matched and set(skipped) == {"outside_repo"} and skipped["outside_repo"] > 0


def unranked_note(
    run: Any, *, top_samples: int | None, min_samples: int
) -> str | None:
    """Why a stored profile *run* that ranks no function ranks none, in one
    sentence; ``None`` when neither reason below holds (it is stale, say, or
    not a profile).

    Most of its time outside repo code (:func:`outside_repo_code`) comes
    first, with the split and where the time is. Otherwise a run that counted
    its samples whose costliest function holds *top_samples* self samples,
    under *min_samples* (``evidence.rank_min_samples``), was too short to
    rank. When a function clears the floor neither reason is why, so ``None``.
    The caller says the run ranks nothing; this does not check.
    """
    from .hotness import run_samples

    if run.kind != "profile":
        return None
    if top_samples is not None and top_samples >= min_samples:
        # A function clears the floor, so something else (staleness, say) keeps it unranked.
        return None
    shares = time_split(run)
    if outside_repo_code(shares) and sampled_no_repo_code(
        json.loads(run.skipped_json) if run.skipped_json else {}, run.units_matched
    ):
        # No repo code called the libraries, so calling them less is no step.
        return (
            f"no sampled frame is in repo code ({split_words(shares)}), so no function ranks. "
            f"{NO_REPO_CODE_STEP}"
        )
    if outside_repo_code(shares):
        where = _where(shares, False) or "it is in start-up, imports and frames outside indexed code"
        return (
            f"most time is outside repo code ({split_words(shares)}), so no function ranks. "
            f"{where[0].upper()}{where[1:]}"
        )
    samples = run_samples(run)
    if samples is None or top_samples is None or top_samples >= min_samples:
        return None
    return (
        f"{samples:,} samples, too few to rank any function (the costliest holds "
        f"{top_samples:,}, ranking needs >= {min_samples}): profile a longer run or repeat "
        "the workload"
    )


#: The ``note`` of a leading run that recorded no calls inside or into any
#: function it measured: one stored before calls were recorded, or a
#: ``repowise-evidence-v1`` file without ``inside`` and ``drivers`` (or whose
#: only ones sat on entries the join or the per-run cap left out). Its rows
#: take no next step and no verdict (``evidence.verdict``), which this says,
#: with how to get them, rather than leaving a top row silent.
NO_CALLS_NOTE = (
    "no calls inside or into its functions are stored for it, so no row gets a next step "
    "or verdict; a profile taken with the recipe that repowise evidence setup prints "
    "records them"
)


def window_claim(
    start: datetime | None,
    end: datetime | None,
    commit: str | None,
    base_commit: str | None,
    *,
    per_sample: bool = False,
) -> str:
    """What a production run's rows claim, in words: ``in production over
    2026-10-30 to 2026-11-26, deployed 1a2b3c4d5e6f``. A window inside one
    day names its hours (UTC); a commit the source did not name is
    ``deployed commit unknown``, and a window that spans deploys names the
    oldest commit it covered and the newest. An error run (*per_sample*) the
    source named no commit for names none: it reads each sample at the release
    the sample names, if any."""
    if start is not None and end is not None:
        if start.date() == end.date():
            span = f"{start:%Y-%m-%d %H:%M} to {end:%H:%M} UTC"
        else:
            span = f"{start:%Y-%m-%d} to {end:%Y-%m-%d}"
        words = f"in production over {span}"
    else:
        words = "in production, window unknown"
    if commit is None and per_sample:
        return f"{words}, each sample read at the release it names"
    if commit is None:
        if base_commit:
            return f"{words}, deployed from {base_commit[:12]}, newest commit unknown"
        return f"{words}, deployed commit unknown"
    if base_commit and base_commit != commit:
        return f"{words}, deployed {base_commit[:12]} to {commit[:12]}"
    return f"{words}, deployed {commit[:12]}"


def production_window(run: Any) -> dict[str, Any] | None:
    """The window a stored production run covers, the oldest commit it
    covered (``base_commit``, when the source knows) and :func:`window_claim`.
    ``None`` for every other class: their payloads carry no ``window`` key,
    so they do not grow."""
    if run.workload_class != "production":
        return None
    start, end = as_utc(run.window_start), as_utc(run.window_end)
    return {
        "start": start.isoformat() if start else None,
        "end": end.isoformat() if end else None,
        "base_commit": run.base_commit_sha,
        "claim": window_claim(
            start, end, run.commit_sha, run.base_commit_sha, per_sample=run.kind == "error_event"
        ),
    }


def run_status(run: Any, reference_commit: str | None) -> dict[str, Any]:
    """One stored run as the status view shows it.

    *reference_commit* is the indexed commit: a run measured there is
    ``current``, at any other commit ``stale``, and ``unknown`` without one.
    A production run also names its ``window`` (:func:`production_window`).
    """
    out = {
        "run_id": run.id,
        "kind": run.kind,
        "workload": run.workload_name,
        "class": run.workload_class,
        "environment": run.environment,
        "value_kind": run.value_kind,
        "unit": run.unit,
        "tool": run.tool_name,
        "tool_version": run.tool_version,
        "commit_sha": run.commit_sha,
        "freshness": coverage_freshness(run.commit_sha, reference_commit),
        "dirty": run.dirty,
        "ingested_at": _iso(run.ingested_at),
        "units": {
            "total": run.units_total,
            "matched": run.units_matched,
            "skipped": run.units_skipped,
            "outside_repo": run.units_outside_repo,
            "truncated": run.units_truncated,
        },
        "skipped": json.loads(run.skipped_json) if run.skipped_json else None,
        "total_value": run.total_value,
        **time_split(run),
        "unattributed_share": unattributed_share(run),
        "total_samples": run.total_samples,
        "low_signal": low_signal(run),
        "mapping_partial": bool(run.mapping_partial),
        "tests_failed": run.tests_failed,
    }
    window = production_window(run)
    if window is not None:
        out["window"] = window
    return out


def evidence_status(runs: Iterable[Any], reference_commit: str | None) -> dict[str, Any]:
    """The newest run of every workload (kind, name, environment), in the
    order of *runs* (newest ingest first), and how many runs each kind keeps.

    Newest is :func:`evidence.hotness.newest_runs`, the run the measured views
    rank: by measurement time, not ingest time, so re-adding an old profile
    does not make it the workload's newest here while the ranking keeps
    another. A partially mapped run is never a basis for ranking, so it is a
    workload's newest only when the workload has no complete run; it still
    counts as stored."""
    from .hotness import newest_runs

    runs = list(runs)
    by_kind: dict[str, list[Any]] = {}
    for run in runs:
        by_kind.setdefault(run.kind, []).append(run)
    newest: set[str] = set()
    for kind_runs in by_kind.values():
        complete = [r for r in kind_runs if not r.mapping_partial]
        newest |= newest_runs(complete)
        covered = {(r.workload_name, r.environment) for r in complete}
        newest |= newest_runs(
            r for r in kind_runs if (r.workload_name, r.environment) not in covered
        )
    return {
        "reference_commit": reference_commit,
        "runs_stored": {kind: len(kind_runs) for kind, kind_runs in sorted(by_kind.items())},
        "workloads": [run_status(run, reference_commit) for run in runs if run.id in newest],
    }


def _iso(when: datetime | None) -> str | None:
    at = as_utc(when)
    return at.isoformat() if at else None


def freshness_entry(
    commit_sha: str | None,
    ingested_at: datetime | None,
    reference_commit: str | None,
    now: datetime,
) -> dict[str, Any]:
    """One stored measurement: the commit it measured, when it was ingested,
    its age in whole days, and ``current``/``stale``/``unknown`` against
    *reference_commit* (``coverage_freshness``)."""
    at = as_utc(ingested_at)
    return {
        "present": True,
        "commit_sha": commit_sha,
        "ingested_at": at.isoformat() if at else None,
        "age_days": max((now - at).days, 0) if at else None,
        "freshness": coverage_freshness(commit_sha, reference_commit),
    }


#: Nothing stored: no commit, no age; freshness is unknown, never current.
ABSENT: dict[str, Any] = {
    "present": False,
    "commit_sha": None,
    "ingested_at": None,
    "age_days": None,
    "freshness": "unknown",
}


async def load_evidence_freshness(
    session: Any, repository_id: str, reference_commit: str | None, *, now: datetime | None = None
) -> dict[str, Any]:
    """How fresh the stored coverage and runtime evidence are against
    *reference_commit*: the newest coverage ingest, and the newest runtime
    run with how many runs are stored. One keyed read per store."""
    from ..persistence.crud.analysis.coverage import load_newest_ingest
    from ..persistence.crud.analysis.evidence import newest_evidence_run

    now = now or datetime.now(UTC)
    ingest = await load_newest_ingest(session, repository_id)
    coverage = (
        freshness_entry(ingest.ingested_commit_sha, ingest.ingested_at, reference_commit, now)
        if ingest is not None
        else dict(ABSENT)
    )
    runs, newest = await newest_evidence_run(
        session, repository_id, prefer_commit=reference_commit
    )
    runtime = (
        freshness_entry(newest.commit_sha, newest.ingested_at, reference_commit, now)
        if newest is not None
        else dict(ABSENT)
    )
    runtime["runs"] = runs
    return {"reference_commit": reference_commit, "coverage": coverage, "runtime": runtime}


__all__ = [
    "ABSENT",
    "HOLDS",
    "LOW_SIGNAL_FIX",
    "NO_CALLS_NOTE",
    "REPO_BOUND",
    "evidence_status",
    "freshness_entry",
    "load_evidence_freshness",
    "low_signal",
    "outside_repo_code",
    "run_note",
    "run_share",
    "run_status",
    "split_words",
    "time_split",
    "unattributed_share",
    "unranked_note",
]
