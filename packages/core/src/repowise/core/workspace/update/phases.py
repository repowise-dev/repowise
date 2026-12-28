"""Cross-repo hooks run after a workspace update, one timed phase at a time."""

from __future__ import annotations

import asyncio
import json as _json
import logging
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ...pipeline.phase_timing import PhaseTimingRecorder
from ..config import WorkspaceConfig

if TYPE_CHECKING:
    from repowise.core.build_units.services import RepoServices
    from repowise.core.workspace.contracts import ContractStore
    from repowise.core.workspace.cross_repo import CrossRepoOverlay
    from repowise.core.workspace.repo_index import WorkspaceIndex
    from repowise.core.workspace.system_graph import SystemGraph

_log = logging.getLogger("repowise.workspace.update")

#: Which ``contracts:`` and ``conformance:`` settings the last cross-repo
#: analysis ran with and which formats it wrote, in ``.repowise-workspace/``.
ANALYSIS_CONFIG_FILENAME = "analysis_config.json"


def _log_phase(timings: PhaseTimingRecorder, phase: str, **counts: int) -> None:
    """Emit one structured line for a finished cross-repo phase.

    Duration *and* the counts the phase produced. A timer alone cannot tell a
    genuine speed-up from a phase that got faster by doing less work, which is
    the specific regression workspace mode has already had once — so the counts
    are not optional decoration.
    """
    detail = ", ".join(f"{k}={v}" for k, v in counts.items())
    _log.info(
        "workspace phase %s: %.2fs%s",
        phase,
        timings.timings.get(phase, 0.0),
        f" ({detail})" if detail else "",
    )


async def run_cross_repo_hooks(
    ws_config: WorkspaceConfig,
    workspace_root: Path,
    changed_repos: list[str],
) -> None:
    """Run cross-repo analysis after workspace repos are updated.

    Detects cross-repo co-changes (files committed by the same author within
    a time window across repos) and package/manifest dependencies. Results are
    persisted to ``.repowise-workspace/cross_repo_edges.json`` and loaded by
    the MCP server's :class:`CrossRepoEnricher` at startup. Ends by refreshing
    the workspace store (:mod:`.store`).
    """
    if len(ws_config.repos) < 2:
        from ..contracts import pending_contract_store_path

        pending = pending_contract_store_path(workspace_root)
        if pending.exists():
            _stamp_path(workspace_root).unlink(missing_ok=True)
            pending.unlink(missing_ok=True)
        return

    from ..repo_index import WorkspaceIndex, open_workspace_index

    timings = PhaseTimingRecorder()
    owed = analysis_config_changed(ws_config, workspace_root)

    # The symbol indexes contract extraction reads, one connection per repo, opened
    # only when HTTP or code contracts are on. The services phase opens each
    # member's store on its own. Deferred: extraction opens only the repos it
    # re-extracts and the packages they import, so a run with one repo changed
    # loads one repo's symbols.
    contracts = ws_config.contracts
    workspace_index = (
        await open_workspace_index(ws_config, workspace_root, deferred=True)
        if contracts.detect_http or contracts.detect_code_api
        else WorkspaceIndex({})
    )
    try:
        settled, consumers_moved = await _run_phases(
            ws_config, workspace_root, changed_repos, timings, workspace_index
        )
    finally:
        await workspace_index.close()

    if owed:
        # Another release can read routes differently, and a member with no new
        # commit is not updated on its own.
        for entry in ws_config.repos:
            if entry.alias not in changed_repos:
                read = await _refresh_member_routes((workspace_root / entry.path).resolve())
                settled = settled and read

    from ..store import refresh_workspace_store

    timings.on_phase_start("workspace_store", None)
    try:
        await refresh_workspace_store(ws_config, workspace_root)
    except Exception:
        settled = False
        _log.warning("Workspace store refresh failed", exc_info=True)
    timings.on_phase_done("workspace_store")
    _log_phase(timings, "workspace_store")

    # A run that failed anywhere is retried on the next update: not stamped as
    # done, nor left with the stamp of the run before it.
    if settled:
        stamp_analysis_config(ws_config, workspace_root)
    else:
        _stamp_path(workspace_root).unlink(missing_ok=True)

    # Each updated repo snapshotted its components before contracts were
    # extracted at its new commit; measure them now. An unchanged provider
    # whose cross-repo consumers moved is measured too; no other member's
    # store is opened.
    for alias in dict.fromkeys([*changed_repos, *sorted(consumers_moved)]):
        entry = ws_config.get_repo(alias)
        if entry is not None:
            await _refresh_contract_facts((workspace_root / entry.path).resolve())


def analysis_config_changed(ws_config: WorkspaceConfig, workspace_root: Path) -> bool:
    """Whether the last analysis ran with other settings, or wrote other formats.

    With the formats, an upgrade takes effect without waiting for a commit. No
    stamp counts as changed: the analysis never ran, or ran before stamps
    existed, and one run settles it. A workspace with fewer than two members
    can still have a pending comparison to discard.
    """
    from ..contracts import pending_contract_store_path

    if pending_contract_store_path(workspace_root).exists():
        return True
    if len(ws_config.repos) < 2:
        return False
    try:
        stamp = _json.loads(_stamp_path(workspace_root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return True
    return stamp != _analysis_stamp(ws_config, workspace_root)


def _analysis_stamp(ws_config: WorkspaceConfig, workspace_root: Path) -> dict[str, Any]:
    """The settings an analysis run now would use and the formats it would write.

    Each version is read where its format is defined, so a bump there is enough.
    """
    from ..breaking_change import BREAKING_CHANGES_VERSION
    from ..conformance import ConformanceReport
    from ..contracts import CONTRACTS_VERSION
    from ..cross_repo import CrossRepoOverlay
    from ..repo_routes import ROUTE_TABLE_VERSION
    from ..run_view import RUN_VIEW_VERSION
    from ..store import SCHEMA_VERSION
    from ..system_graph import SYSTEM_GRAPH_VERSION

    return {
        "fingerprint": ws_config.analysis_fingerprint(workspace_root),
        "formats": {
            "breaking_changes": BREAKING_CHANGES_VERSION,
            "conformance": ConformanceReport().version,
            "contracts": CONTRACTS_VERSION,
            "cross_repo_edges": CrossRepoOverlay().version,
            "routes": ROUTE_TABLE_VERSION,
            "run_view": RUN_VIEW_VERSION,
            "system_graph": SYSTEM_GRAPH_VERSION,
            "workspace_store": SCHEMA_VERSION,
        },
    }


def stamp_analysis_config(ws_config: WorkspaceConfig, workspace_root: Path) -> None:
    """Record the settings this analysis ran with and the formats it wrote. Best-effort."""
    from ...fsutils import atomic_write_text
    from ..config import WORKSPACE_DATA_DIR

    try:
        (workspace_root / WORKSPACE_DATA_DIR).mkdir(parents=True, exist_ok=True)
        atomic_write_text(
            _stamp_path(workspace_root),
            _json.dumps(_analysis_stamp(ws_config, workspace_root)),
        )
    except OSError:
        _log.warning("Could not stamp the cross-repo analysis config", exc_info=True)


def _stamp_path(workspace_root: Path) -> Path:
    from ..config import WORKSPACE_DATA_DIR

    return workspace_root / WORKSPACE_DATA_DIR / ANALYSIS_CONFIG_FILENAME


async def _refresh_contract_facts(repo_path: Path) -> None:
    """Best-effort: a failure leaves the run's contracts unavailable."""
    from ...events.store import refresh_contract_facts

    await _in_member_store(repo_path, "Contract facts", refresh_contract_facts)


async def _refresh_member_routes(repo_path: Path) -> bool:
    """Read a member's routes again if other extractors read them; False on a failure."""
    from ...persistence.crud.http_routes import stored_routes_fingerprint
    from ..repo_routes import refresh_route_table

    async def refresh(session: Any, repo_id: str) -> bool:
        await refresh_route_table(session, repo_id, repo_path, changed_paths=())
        # A failed read raises nothing: it clears the stamp of the rows it kept.
        return await stored_routes_fingerprint(session, repo_id) is not None

    return await _in_member_store(repo_path, "Routes", refresh)


async def _in_member_store(
    repo_path: Path, what: str, refresh: Callable[[Any, str], Awaitable[Any]]
) -> bool:
    """Run *refresh* on the store of the member at *repo_path*; False, and logged, on a failure."""
    from ...persistence import create_engine, create_session_factory, get_session
    from ...persistence.crud import get_repository_by_path
    from ...persistence.database import has_db_store, resolve_db_url

    if not has_db_store(repo_path):
        return True
    engine = create_engine(resolve_db_url(repo_path))
    try:
        async with get_session(create_session_factory(engine)) as session:
            repo = await get_repository_by_path(session, str(repo_path))
            return repo is None or await refresh(session, repo.id) is not False
    except Exception:
        _log.warning("%s not refreshed for %s", what, repo_path, exc_info=True)
        return False
    finally:
        await engine.dispose()


async def _run_phases(
    ws_config: WorkspaceConfig,
    workspace_root: Path,
    changed_repos: list[str],
    timings: PhaseTimingRecorder,
    workspace_index: WorkspaceIndex,
) -> tuple[bool, set[str]]:
    """The cross-repo phases, over an already-open workspace index.

    Returns whether every phase succeeded, and the repos whose provided contracts
    or their cross-repo consumer links differ from the previous extraction.
    """
    from ..contracts import ContractStore, load_contract_store
    from ..system_graph import load_system_graph

    services_by_repo = await _services_phase(ws_config, workspace_root, timings)

    previous_store = load_contract_store(workspace_root) or ContractStore()

    overlay, store, analysis_ok, extraction_ok = await _analysis_and_extraction_phases(
        ws_config,
        workspace_root,
        changed_repos,
        timings,
        workspace_index,
        services_by_repo,
        previous_store,
    )
    # Read before the build writes over it.
    last_graph = load_system_graph(workspace_root) if ws_config.conformance.rules else None
    system_graph = await _system_graph_phase(
        ws_config, workspace_root, timings, store, overlay, services_by_repo
    )
    view_ok = await _run_view_phase(
        ws_config, workspace_root, timings, store, services_by_repo, system_graph
    )
    breaking_ok = _breaking_change_phase(
        workspace_root, timings, previous_store, store, extraction_ok
    )

    # Conformance + cycles — check declared dependency rules and detect circular
    # service dependencies over the freshly-built system graph.
    conformance_ok = system_graph is not None and _conformance_phase(
        ws_config, workspace_root, timings, system_graph, last_graph
    )

    _log.info("Cross-repo phase timings (seconds): %s", timings.timings)
    moved = _contract_counts_moved(previous_store, store) if extraction_ok else set()
    phases_ok = analysis_ok and extraction_ok and view_ok and breaking_ok and conformance_ok
    return phases_ok, moved


def _contract_counts_moved(previous: ContractStore, store: ContractStore) -> set[str]:
    """Repos whose provided contracts or consumer-link counts differ between the stores.

    Exactly what each repo's component snapshot measures
    (:func:`~repowise.core.events.snapshot.contract_consumer_counts`), so a
    member outside this set has nothing to re-measure.
    """
    from ...events.snapshot import contract_consumer_counts

    before, after = contract_consumer_counts(previous), contract_consumer_counts(store)
    return {alias for alias in {*before, *after} if before.get(alias) != after.get(alias)}


async def _services_phase(
    ws_config: WorkspaceConfig,
    workspace_root: Path,
    timings: PhaseTimingRecorder,
) -> dict[str, RepoServices]:
    """Each repo's services, loaded once for contract extraction and the system graph."""
    from ..contracts import _indexed_repo_paths
    from ..repo_index import load_services_by_repo

    timings.on_phase_start("services", None)
    services_by_repo = await load_services_by_repo(_indexed_repo_paths(ws_config, workspace_root))
    timings.on_phase_done("services")
    _log_phase(
        timings,
        "services",
        repos=len(services_by_repo),
        services=sum(len(s.paths) for s in services_by_repo.values()),
    )
    return services_by_repo


async def _analysis_and_extraction_phases(
    ws_config: WorkspaceConfig,
    workspace_root: Path,
    changed_repos: list[str],
    timings: PhaseTimingRecorder,
    workspace_index: WorkspaceIndex,
    services_by_repo: dict[str, RepoServices],
    previous_store: ContractStore,
) -> tuple[CrossRepoOverlay, ContractStore, bool, bool]:
    """Run cross-repo analysis and contract extraction together.

    Returns ``(overlay, store, analysis_ok, extraction_ok)``. A failed analysis yields an
    empty overlay; a failed extraction yields *previous_store*, so the system
    graph keeps the contracts still on disk.
    """
    from ..contracts import run_contract_extraction
    from ..cross_repo import CrossRepoOverlay, run_cross_repo_analysis

    # Phases 1 and 2 are independent: they read disjoint inputs (git history and
    # manifests vs source files and the symbol index) and share no mutable state —
    # services_by_repo is computed above and passed in read-only. Both push
    # their blocking work through asyncio.to_thread, so gather genuinely
    # overlaps them rather than interleaving two synchronous bodies.
    # Each coroutine times itself, so running them together does not cost the
    # ability to say which one dominates — the question this instrumentation
    # exists to answer, and one a single duration for the pair would destroy.
    async def _timed(phase: str, coro: Awaitable[Any]) -> Any:
        timings.on_phase_start(phase, None)
        try:
            return await coro
        finally:
            timings.on_phase_done(phase)

    overlay_result, store_result = await asyncio.gather(
        _timed(
            "cross_repo_analysis", run_cross_repo_analysis(ws_config, workspace_root, changed_repos)
        ),
        _timed(
            "contract_extraction",
            run_contract_extraction(
                ws_config,
                workspace_root,
                changed_repos,
                services_by_repo,
                previous_store,
                workspace_index,
                stage_for_comparison=True,
            ),
        ),
        return_exceptions=True,
    )

    # Cancellation and interpreter-level exits are not phase failures — the old
    # `except Exception` let them propagate by construction, and gather's
    # return_exceptions=True does not. Re-raise them before anything downstream
    # treats a cancelled run as a completed one.
    for result in (overlay_result, store_result):
        if isinstance(result, BaseException) and not isinstance(result, Exception):
            raise result

    overlay = CrossRepoOverlay()
    if isinstance(overlay_result, Exception):
        _log.warning("Cross-repo analysis failed", exc_info=overlay_result)
    else:
        overlay = overlay_result

    store = previous_store
    extraction_ok = not isinstance(store_result, Exception)
    if isinstance(store_result, Exception):
        _log.warning("Contract extraction failed", exc_info=store_result)
    else:
        store = store_result

    _log_phase(
        timings,
        "cross_repo_analysis",
        co_changes=len(overlay.co_changes),
        package_deps=len(overlay.package_deps),
    )
    _log_phase(
        timings,
        "contract_extraction",
        contracts=len(store.contracts),
        links=len(store.contract_links),
        # Repos actually walked this run — the number that separates a real
        # speed-up from a phase that got faster by doing less than it claims.
        # Derived from the stamp rather than summing extraction_stats, which
        # also carries the counters of the repos this run skipped.
        repos_extracted=sum(
            1 for p in store.repo_provenance.values() if p.get("extracted_at") == store.generated_at
        ),
        repos_reused=sum(
            1 for p in store.repo_provenance.values() if p.get("extracted_at") != store.generated_at
        ),
    )
    return overlay, store, not isinstance(overlay_result, Exception), extraction_ok


async def _system_graph_phase(
    ws_config: WorkspaceConfig,
    workspace_root: Path,
    timings: PhaseTimingRecorder,
    store: ContractStore,
    overlay: CrossRepoOverlay,
    services_by_repo: dict[str, RepoServices],
) -> SystemGraph | None:
    """Build the system graph, the service-granular structure every workspace view reads.

    Built after extraction so it folds in the contracts and overlay.
    """
    from ..system_graph import run_system_graph_build

    system_graph: SystemGraph | None = None
    timings.on_phase_start("system_graph", None)
    try:
        system_graph = await run_system_graph_build(
            ws_config, workspace_root, store, overlay, services_by_repo
        )
    except Exception:
        _log.warning("System graph build failed", exc_info=True)
    timings.on_phase_done("system_graph")
    _log_phase(
        timings,
        "system_graph",
        nodes=len(system_graph.nodes) if system_graph else 0,
        edges=len(system_graph.edges) if system_graph else 0,
    )
    return system_graph


async def _run_view_phase(
    ws_config: WorkspaceConfig,
    workspace_root: Path,
    timings: PhaseTimingRecorder,
    store: ContractStore,
    services_by_repo: dict[str, RepoServices],
    system_graph: SystemGraph | None,
) -> bool:
    """What runs and what it talks to, from the freshly extracted contracts; False when not built."""
    from ..config import WORKSPACE_DATA_DIR
    from ..run_view import write_run_view
    from ..system_graph import services_from_nodes

    timings.on_phase_start("run_view", None)
    view = await write_run_view(
        store,
        services_by_repo,
        {r.alias: (workspace_root / r.path).resolve() for r in ws_config.repos},
        workspace_root / WORKSPACE_DATA_DIR,
        services_from_nodes(n.to_dict() for n in system_graph.known_nodes)
        if system_graph
        else None,
    )
    timings.on_phase_done("run_view")
    _log_phase(
        timings,
        "run_view",
        nodes=len(view["nodes"]) if view else 0,
        edges=len(view["edges"]) if view else 0,
    )
    # A repo whose libraries could not be read is noted in the view and read again next time.
    return view is not None and all(n["code"] != "libraries_not_read" for n in view["notes"])


def _breaking_change_phase(
    workspace_root: Path,
    timings: PhaseTimingRecorder,
    previous_store: ContractStore,
    store: ContractStore,
    extraction_ok: bool,
) -> bool:
    """Diff the previous (on-disk) contracts against the fresh set and persist the report.

    False when that failed.

    Skipped when extraction read no repo at all: it raised, or it returned an
    empty store because fewer than two repos are indexed. That says nothing
    about the baseline, so the last report stands. A single repo that was not
    read is left out by the comparison itself.
    """
    from ..breaking_change import run_breaking_change_detection
    from ..contracts import publish_pending_contract_store

    if extraction_ok and (store.repo_provenance or not previous_store.contracts):
        report = None
        timings.on_phase_start("breaking_change", None)
        try:
            report = run_breaking_change_detection(workspace_root, previous_store, store)
            if store.generated_at and report is not None:
                publish_pending_contract_store(workspace_root)
        except Exception:
            report = None
            _log.warning(
                "Failed to publish the breaking change report and contracts", exc_info=True
            )
        timings.on_phase_done("breaking_change")
        _log_phase(
            timings,
            "breaking_change",
            breaking=len(report.changes) if report else 0,
        )
        return report is not None
    else:
        _log.warning(
            "Skipping breaking-change detection: extraction read no repo "
            "(ok=%s) while the previous artifact holds %d contract(s)",
            extraction_ok,
            len(previous_store.contracts),
        )
    return True


def _conformance_phase(
    ws_config: WorkspaceConfig,
    workspace_root: Path,
    timings: PhaseTimingRecorder,
    system_graph: SystemGraph,
    last_graph: SystemGraph | None,
) -> bool:
    """Check declared rules and service cycles over the system graph; False when that failed."""
    from ..conformance import run_conformance_check

    conformance = None
    timings.on_phase_start("conformance", None)
    try:
        conformance = run_conformance_check(
            ws_config, workspace_root, system_graph, last=last_graph
        )
    except Exception:
        _log.warning("Conformance check failed", exc_info=True)
    timings.on_phase_done("conformance")
    _log_phase(
        timings,
        "conformance",
        rules=conformance.rules_evaluated if conformance else 0,
        violations=len(conformance.violations) if conformance else 0,
        # The true total, not the capped list — a workspace with 500 cycles
        # must not report the same number as one with 50.
        cycles=conformance.total_cycles if conformance else 0,
        cycles_capped=conformance.total_capped if conformance else False,
    )
    return conformance is not None
