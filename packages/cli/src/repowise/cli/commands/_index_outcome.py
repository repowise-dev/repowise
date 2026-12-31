"""Steps every outcome of ``repowise init`` and ``repowise update`` shares.

The telemetry outcome both commands attach to ``command_run``, and the stored
read views both refresh once every store is final. A workspace update is the
exception for the views: a member whose fingerprint has not moved since its
last refresh skips them until it moves or the UTC day changes
(``update_cmd/member_refresh.py``).
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

import structlog

from repowise.cli.helpers import console, run_async

if TYPE_CHECKING:
    from repowise.core.workspace.repo_contracts import WalkedTree
    from repowise.core.workspace.repo_index import StoredSymbols

log = structlog.get_logger(__name__)


def record_index_outcome(
    *,
    index_only: bool,
    provider: Any,
    docs_mode: str,
    pages: list | None,
    buckets: dict[str, int] | None = None,
    fields: dict[str, Any] | None = None,
) -> None:
    """Attach an anonymous index-shape outcome to the ``command_run`` event.

    Coarse buckets + enums only: each ``buckets`` count is reported as
    ``<name>_bucket``, ``fields`` as given. Provider and model are named only
    for a docs run. No repo names, paths, or exact counts. Best-effort: never
    let telemetry break the command's happy path.
    """
    try:
        from repowise.cli.platform import telemetry

        outcome: dict[str, Any] = {
            "outcome": "success",
            "index_only": bool(index_only),
            "docs_mode": docs_mode,
            **(fields or {}),
        }
        for name, count in (buckets or {}).items():
            outcome[f"{name}_bucket"] = telemetry.bucket_count(count)
        if not index_only and provider is not None:
            outcome["provider"] = getattr(provider, "provider_name", None)
            outcome["model"] = getattr(provider, "model_name", None)
        if pages:
            outcome["pages_bucket"] = telemetry.bucket_count(len(pages))
        telemetry.add_command_outcome(**{k: v for k, v in outcome.items() if v is not None})
    except Exception:
        return


def refresh_read_snapshots(repo_path: Any, walked: WalkedTree | None = None) -> bool:
    """Store the Fix first queue and the next-actions view for the next reader.

    A named step at every outcome of ``repowise update`` and at the end of
    ``repowise init`` (a workspace update skips unchanged members, see the
    module docstring), once every store is final, so ``repowise next``, the
    overview and the dashboard read one row instead of rebuilding in each new
    process. A view no write has invalidated since is left as it is, so the
    "already up to date" path costs one primary-key read per view.
    Best-effort: without a snapshot a reader builds live, as before. A
    snapshot that is not written is named with its error, here rather than in
    the core log, which an update keeps at ERROR. Returns whether the views
    were written: ``False`` on a failure and when the store could not be opened
    or holds no repository row, so a caller that skips unchanged repos retries.
    *walked* is the files the run read, for a view that needs their text.
    """
    from repowise.cli.helpers import repo_index_session
    from repowise.core.persistence.crud.analysis.actions import write_read_snapshots

    async def _run() -> list[tuple[str, Exception]] | None:
        async with repo_index_session(Path(repo_path)) as opened:
            held = walked.files if walked else None
            return None if opened is None else await write_read_snapshots(*opened, held)

    try:
        failed = run_async(_run())
    except Exception as exc:
        failed = [("read snapshots", exc)]
    if failed is None:  # no store to write to; silent, as before
        return False
    try:
        for name, exc in failed:
            log.debug("read_snapshot_not_written", snapshot=name, error=repr(exc))
            console.print(f"[yellow]Snapshot not written: {_short_error(name, exc)}[/yellow]")
    except Exception:  # reporting must never fail the update
        log.debug("read_snapshot_report_failed", exc_info=True)
    return not failed


def _short_error(name: str, exc: BaseException) -> str:
    """``<snapshot>: <ErrorType>: <first line>``, cut to one line and escaped
    for Rich: an error text can hold markup brackets or a whole traceback."""
    from rich.markup import escape

    first = (str(exc).strip().splitlines() or [""])[0]
    if len(first) > 160:
        first = first[:159] + "…"
    return escape(f"{name}: {type(exc).__name__}" + (f": {first}" if first else ""))


def refresh_stale_tables(repo_path: Any) -> None:
    """Fill the route table and the statement sites when other extractors read the stored ones.

    Every update outcome runs this, the "already up to date" one included, so
    an index written before a table (or by an older repowise) gets its rows
    without waiting for a commit that touches one. When the stamps match it
    costs a read of the build units and two primary-key reads. Best-effort.
    """
    from repowise.cli.helpers import repo_index_session
    from repowise.core.workspace.repo_routes import refresh_route_table
    from repowise.core.workspace.statement_sites import refresh_statement_sites

    root = Path(repo_path)

    async def _run(refresh: Any) -> int | None:
        async with repo_index_session(root) as opened:
            if opened is None:
                return None
            session, repo_id = opened
            return await refresh(session, repo_id, root, changed_paths=())

    for table, refresh in (
        ("http_routes", refresh_route_table),
        ("statement_sites", refresh_statement_sites),
    ):
        try:
            written = run_async(_run(refresh))
        except Exception as exc:
            log.debug("stored_table_not_refreshed", table=table, error=repr(exc))
            continue
        if written is not None:
            log.info("stored_table_refreshed", table=table, rows=written)


def refresh_repo_contracts(
    repo_path: Any,
    walked: WalkedTree | None = None,
    symbols: StoredSymbols | None = None,
) -> None:
    """Re-read the repo's own contracts into ``.repowise/contracts.json``.

    Where :func:`in_repo_contracts` says no it is silent and removes what an
    earlier run stored. A repo without a route, call or topic prints nothing
    either. Best-effort: a failure is named and the previous file is left as it
    was; it never fails the index. *walked* is the files the command already
    walked, read in place of a second walk, and *symbols* the stored ones it read.
    """
    import time

    from repowise.core.workspace.config import in_repo_contracts
    from repowise.core.workspace.repo_contracts import (
        drop_repo_contracts,
        run_repo_contract_extraction,
    )

    root = Path(repo_path)
    keeps = in_repo_contracts(root)
    if not keeps:
        try:
            if keeps is False:
                drop_repo_contracts(root)
        except OSError as exc:  # readers ask the setting, so a file left behind is not shown
            log.warning("repo_contracts_not_removed", error=repr(exc))
        return

    start = time.monotonic()
    try:
        result = run_async(run_repo_contract_extraction(root, walked, symbols))
    except Exception as exc:
        log.warning("repo_contracts_failed", error=repr(exc))
        try:
            console.print(
                f"[yellow]Contracts not refreshed: {_short_error('contracts', exc)}[/yellow]"
            )
        except Exception:  # reporting must never fail the index
            log.debug("repo_contracts_report_failed", exc_info=True)
        return
    log.info(
        "repo_contracts",
        extracted=result.extracted,
        contracts=result.contracts,
        links=result.links,
        service_links=result.service_links,
        seconds=round(time.monotonic() - start, 3),
    )
    found = result.contracts or result.links or result.service_links
    if not found and not (result.previous and result.previous.contracts):
        return
    # Links inside the repo (calls to its routes, a gateway to its services) and
    # links to another repo known only by its host are named apart, so a 0 in one
    # is never read as the other.
    counts = (
        f"Contracts: {result.contracts} found, {result.links} linked in this repo, "
        f"{result.service_links} to other repos"
    )
    if not result.extracted:
        console.print(f"  [dim]{counts} (unchanged)[/dim]")
        return
    console.print(f"  [dim]{counts} ({time.monotonic() - start:.1f}s)[/dim]")
    _print_routes_left_out(result)
    try:
        _print_contract_change(result)
    except Exception:  # the diff is a report; it never fails the index
        log.warning("repo_contracts_diff_failed", exc_info=True)


def _print_routes_left_out(result: Any) -> None:
    """One line when routes were found whose served path the code does not settle."""
    from repowise.core.workspace.contracts import ROUTES_UNRESOLVED_STAT

    stats = result.current.extraction_stats.values() if result.current is not None else ()
    left_out = sum(s.get(ROUTES_UNRESOLVED_STAT, 0) for s in stats)
    if left_out:
        console.print(
            f"  [dim]{left_out} route(s) left out: the code does not settle the path they "
            "are served at, such as a prefix read from the environment[/dim]"
        )


#: Breaking changes named under the change line; the rest are counted.
_BREAKING_DETAIL_LINES = 3


def _print_contract_change(result: Any) -> None:
    """One line on how this run moved the repo's contracts, then each break.

    Silent on a first run, on a reuse, and when no contract end moved. A break
    names the provider's service and the other services that call it, the
    single-repo form of ``update --workspace``'s breaking-change line.
    """
    if result.previous is None or result.current is None:
        return
    from repowise.core.workspace.repo_contracts import diff_repo_contracts

    change = diff_repo_contracts(result.previous, result.current)
    if not change.changed:
        return
    if not change.breaking:
        console.print(
            f"  [dim]{change.changed} contract change(s); none breaks another service.[/dim]"
        )
        return
    console.print(
        f"  [yellow]![/yellow] {change.changed} contract change(s); "
        f"{len(change.breaking)} break another service:"
    )
    for brk in change.breaking[:_BREAKING_DETAIL_LINES]:
        console.print(_breaking_line(brk))
    if len(change.breaking) > _BREAKING_DETAIL_LINES:
        console.print(f"    [dim]and {len(change.breaking) - _BREAKING_DETAIL_LINES} more[/dim]")


def _breaking_line(brk: Any) -> str:
    """``<contract> (<kind>)  <provider service> -> <calling services>``, escaped."""
    from rich.markup import escape

    from repowise.core.workspace.breaking_change import consumers_outside_service

    callers = sorted({ic.service or ic.repo for ic in consumers_outside_service(brk)})
    return (
        f"    {escape(brk.contract_id)} [dim]({brk.kind.replace('_', ' ')})[/dim]  "
        f"{escape(brk.provider_service or brk.provider_repo)} -> {escape(', '.join(callers))}"
    )
