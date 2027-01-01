"""Deleted-file prune shared by every update writer."""

from __future__ import annotations

import json
from collections.abc import Callable, Collection, Iterable
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any

from repowise.core.pipeline.phase_timing import PhaseTimings, timed

from ._common import LogFn

if TYPE_CHECKING:
    from repowise.core.pipeline.persist import HeldPrune

PRUNE_REFUSED_AT = "prune_refused_at"
#: Beside ``state.json``: the files and the commit the last refusal was judged on.
HOLD_EVIDENCE_FILENAME = "prune-hold.json"
PRUNE_REFUSAL_STEP = "Deleted-file prune (refused)"
PRUNE_RECOVERY = (
    "Many indexed files are missing from this checkout, and no commit deleted them. "
    "If they should be there, restore them. If you deleted them, commit the deletion. "
    "Then run `repowise update` again. To drop them from the index as they are, run "
    "`repowise init --no-workspace` in this repo (not `--resume`)."
)
PRUNE_HOLD_MESSAGE = f"Sync pointers held, the index stays at its last commit. {PRUNE_RECOVERY}"
PRUNE_FAILURE_STEP = "Deleted-file prune"
SYNTHETIC_PRUNE_STEP = "Synthetic graph node prune"


REQUIRED_PRUNE_RETRY_STEPS = frozenset({
    "Config scope reconciliation", "Git persist", "Commit capture", "Graph nodes persist",
    "Graph edges persist", PRUNE_FAILURE_STEP,
})


class PruneHoldError(RuntimeError):
    """Abort a write that cannot bring a refused prune to a consistent sync."""

    def __init__(
        self,
        failed_steps: Iterable[str] = (),
        *,
        held: HeldPrune | None = None,
    ) -> None:
        self.failed_steps = tuple(failed_steps)
        #: Set when files were refused, for :func:`save_hold_evidence`.
        self.held = held
        # Without a refusal the last step is what stopped the retry, not missing files.
        super().__init__(
            PRUNE_HOLD_MESSAGE
            if held is not None or not self.failed_steps
            else "Sync pointers held, the index stays at its last commit: an earlier update "
            f"held back a deletion, and the retry failed at '{self.failed_steps[-1]}'. "
            "Run `repowise update` again."
        )


def record_prune_refusal(state: dict, failed_steps: Iterable[str] = ()) -> None:
    """Keep the hold and the oldest repair range, including other failed steps."""
    state[PRUNE_REFUSED_AT] = state.get("last_sync_commit")
    marker = state.get("pending_repair")
    prior = marker if isinstance(marker, dict) else {}
    base = prior.get("from_commit") or state.get("last_sync_commit")
    if base:
        steps = prior.get("steps")
        prior_steps = steps if isinstance(steps, list) else []
        state["pending_repair"] = {
            "from_commit": base,
            "steps": sorted({*prior_steps, *failed_steps, PRUNE_REFUSAL_STEP}),
        }


def _hold_context(repo_path: Path) -> dict[str, str]:
    """What else decides a refusal: with another of these it may be judged differently."""
    from repowise.core import __version__
    from repowise.core.repo_config import config_fingerprint

    return {"config": config_fingerprint(repo_path), "version": __version__}


def save_hold_evidence(repo_path: Path, held: HeldPrune | None) -> None:
    """Record what a refusal was judged on, for :func:`standing_hold`.

    A cache: without it the next update judges the whole deletion again. A run
    that refused no files, *held* ``None``, leaves it as it is: it still belongs
    to the open hold, since :func:`clear_prune_refusal` takes it away.
    """
    from repowise.core.fsutils import atomic_write_text
    from repowise.core.git_refs import is_shallow, resolve, tracked_paths_at

    if held is None:
        return
    path = repo_path / ".repowise" / HOLD_EVIDENCE_FILENAME
    head = resolve(str(repo_path), "HEAD")
    try:
        # A shallow clone may get the commit that deleted the files with its next fetch.
        if not (held.missing and held.certain and head) or is_shallow(str(repo_path)):
            path.unlink(missing_ok=True)
            return
        evidence = {
            "head": head,
            "missing": sorted(held.missing),
            # HEAD's file count from which the missing files are no longer most of the index.
            "until_files": len(tracked_paths_at(str(repo_path), head)) + (held.room or 0),
            **_hold_context(repo_path),
        }
        atomic_write_text(path, json.dumps(evidence))
    except OSError:
        return


def standing_hold(repo_path: Path, state: dict) -> bool:
    """Whether a retry of the recorded hold would refuse the same files again.

    Lets a background run stop before it rebuilds an index it would throw away,
    on every commit. False on any doubt, which costs a full retry: a missing file
    came back, a commit deleted or added one, enough other files were added to
    outweigh them, another branch was checked out, or the config or version
    changed. Ceiling: a missing file added and deleted again between two runs is
    seen by a run in a terminal only.
    """
    if PRUNE_REFUSED_AT not in state:
        return False
    from repowise.core.git_refs import (
        held_by_commit,
        is_ancestor,
        tracked_paths,
        tracked_paths_at,
    )

    try:
        evidence = json.loads(
            (repo_path / ".repowise" / HOLD_EVIDENCE_FILENAME).read_text(encoding="utf-8")
        )
        missing, head = set(evidence["missing"]), str(evidence["head"])
        until_files = int(evidence["until_files"])
        if not missing or any(evidence[k] != v for k, v in _hold_context(repo_path).items()):
            return False
        if any((repo_path / path).exists() for path in missing):
            return False
    except (OSError, ValueError, KeyError, TypeError):
        return False
    root = str(repo_path)
    before, now = (held_by_commit(root, rev, missing) for rev in (head, "HEAD"))
    if before is None or before != now or missing & tracked_paths(root):
        return False
    if not is_ancestor(root, head, "HEAD"):
        return False
    # An empty listing is git failing, not a small repo.
    return 0 < len(tracked_paths_at(root, "HEAD")) < until_files


def clear_prune_refusal(state: dict, repo_path: Path) -> None:
    """A successful prune or authoritative rebuild resolves only the prune debt."""
    # A later hold must not be judged on the files of this one.
    with suppress(OSError):
        (repo_path / ".repowise" / HOLD_EVIDENCE_FILENAME).unlink(missing_ok=True)
    state.pop(PRUNE_REFUSED_AT, None)
    marker = state.get("pending_repair")
    steps = marker.get("steps") if isinstance(marker, dict) else None
    if isinstance(steps, list) and PRUNE_REFUSAL_STEP in steps:
        remaining = [step for step in steps if step != PRUNE_REFUSAL_STEP]
        if remaining:
            state["pending_repair"] = {**marker, "steps": remaining}
        else:
            state.pop("pending_repair")


async def prune_deleted_files(
    session: Any,
    repo_id: str,
    repo_path: Any,
    graph_builder: Any,
    live_paths: Iterable[str],
    *,
    health_report: Any,
    skip: Callable[[str, Exception], None],
    log: LogFn,
    degraded: list[str] | None,
    prune_refusals: list[str] | None = None,
    timings: PhaseTimings | None,
    pruned: set[str] | None = None,
    left_index: set[str] | None = None,
    outside_links: set[str] | None = None,
    held: HeldPrune | None = None,
    unpaired: Collection[str] = (),
    compose_queue: bool = True,
) -> None:
    """Drop file-scoped rows for deleted files, then rebuild the queues built from them.

    Without *compose_queue* the caller composes the refactoring queue after this, when
    *pruned* holds a file.

    Shared by every update writer. Liveness is asked of disk and git, never of
    this run's parse (see prune_deleted_file_rows).

    Call it after every step that upserts rows by path: the git step indexes
    deleted paths too, so an earlier prune would be undone.

    The graph's file nodes join *live_paths* because resolver passes mint
    file-shaped nodes that name no file (`external:`, `framework:`, Spring SPI
    sources); they fail every liveness test, and edges deleted with them are
    not rebuilt afterwards. A graph that cannot be read skips the prune.

    *left_index*, *outside_links*, *held* and *unpaired* are passed through: see prune_deleted_file_rows.
    """
    pruned_count = 0
    # Each part in a savepoint: a failed one leaves no half-pruned tables, and on Postgres
    # its failed statement does not fail every later one.
    try:
        from repowise.core.pipeline.persist import prune_deleted_file_rows

        live_hint = set(live_paths) | {
            node
            for node, data in graph_builder.graph().nodes(data=True)
            if data.get("node_type", "file") == "file"
        }
        with timed(timings, "persist.prune"):
            async with session.begin_nested():
                pruned_count, refusals = await prune_deleted_file_rows(
                    session,
                    repo_id,
                    repo_path,
                    live_hint=live_hint,
                    pruned=pruned,
                    left_index=left_index,
                    outside_links=outside_links,
                    held=held,
                    unpaired=unpaired,
                )
        if pruned_count:
            log(f"Pruned rows for [cyan]{pruned_count}[/cyan] deleted file(s)")
        for refusal in refusals:
            log(f"[yellow]{refusal}[/yellow]")
            if degraded is not None:
                degraded.append(refusal)
            if prune_refusals is not None:
                # A refusal is not a failure to try: the prune ran and decided
                # the change looked like a broken run rather than a commit. It
                # is a stopped prune, which is exactly the case the sync
                # pointer must not advance past (#5410).
                prune_refusals.append(refusal)
    except Exception as exc:
        skip(PRUNE_FAILURE_STEP, exc)

    # The liveness prune above never judges `external:` / `framework:` nodes;
    # the rebuilt graph does.
    try:
        from repowise.core.pipeline.persist import prune_absent_synthetic_nodes

        with timed(timings, "persist.prune"):
            async with session.begin_nested():
                await prune_absent_synthetic_nodes(session, repo_id, graph_builder)
    except Exception as exc:
        skip(SYNTHETIC_PRUNE_STEP, exc)

    if not pruned_count:
        return
    # The git step ranks the table without the files this range deleted; a row the
    # prune removed on other evidence moves the ranks again, and the
    # percentile-gated history markers with them. Both or neither, so the findings match
    # the ranks.
    try:
        from repowise.core.persistence.crud import recompute_git_percentiles

        from .health import refresh_unchanged_history

        with timed(timings, "persist.health.history"):
            async with session.begin_nested():
                await recompute_git_percentiles(session, repo_id)
                await refresh_unchanged_history(session, repo_id, repo_path, skip_paths=set())
    except Exception as exc:
        skip("Git ranks after prune", exc)
    # The performance and refactoring queues are materialized from the health
    # findings the prune just deleted; without this they keep serving a cause
    # whose evidence is gone, on a file the store no longer claims exists.
    try:
        from repowise.core.analysis.test_collection import one_test_lookup
        from repowise.core.persistence.crud import (
            finalize_performance_opportunities,
            finalize_refactoring_opportunities,
        )
        from repowise.core.pipeline.persist import _analyzed_commit

        async with session.begin_nested():
            analyzed_commit = await _analyzed_commit(session, repo_id)
            with one_test_lookup(session):
                await finalize_performance_opportunities(
                    session,
                    repo_id,
                    analyzed_commit=analyzed_commit,
                    plan_policy=getattr(health_report, "performance_plan_policy", None),
                    execution_roles=getattr(health_report, "execution_roles", None),
                )
                if compose_queue:
                    await finalize_refactoring_opportunities(
                        session, repo_id, analyzed_commit=analyzed_commit
                    )
    except Exception as exc:
        skip("Queue rebuild after prune", exc)
