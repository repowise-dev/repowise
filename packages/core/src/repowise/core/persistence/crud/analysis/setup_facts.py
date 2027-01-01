"""Gather :class:`SetupFacts`: a few counts from the index, the rest from the checkout.

Every read is its own: one that fails is named in ``unavailable`` and costs
only its step, never the list. The checkout reads (git, the report and
profile walks, the ledger, the settings) are blocking and run in one worker
thread.

The rewrite hook lives in the agent's own settings, which only the CLI reads;
a caller that knows its state passes it, and without it the distill step is
reported unavailable.

A caller that serves these facts per request (the web server) passes its own
*checkout* reader to keep the blocking reads off the request: see
:func:`checkout_facts`.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from repowise.core.analysis.actions.setup import (
    DECISIONS_SEED_STATE_ID,
    NAMED_FILES,
    SETUP_STATE_ID,
    SYNCED_COMMITS_UNLOCK,
    FoundFile,
    SetupFacts,
    agent_usage,
    stored_rungs_done,
)

from ...models import ActionState, CoverageFile, EvidenceRun, GitCommit, Repository
from .actions import set_action_state
from .index_presence import on_indexed_file

logger = logging.getLogger(__name__)


async def load_setup_facts(
    session: AsyncSession,
    repo_id: str,
    root: str | Path,
    *,
    rewrite_hook: bool | None = None,
    checkout: Callable[[dict[str, Any]], Awaitable[tuple[dict[str, Any], dict[str, str]]]]
    | None = None,
    configured_agents: Callable[[], Sequence[str]] | None = None,
) -> SetupFacts:
    """The live setup facts for *repo_id*, whose checkout is *root*.

    *checkout* answers the checkout's facts from the index facts already read;
    without it :func:`checkout_facts` runs in a worker thread.
    *configured_agents* names the agents whose config loads the repowise
    server; it is asked only while no agent has called, and without it the
    last stored answer stands.
    """
    root = Path(root)
    values: dict[str, Any] = {}
    unavailable: dict[str, str] = {}

    async def read(name: str, reader: Any) -> None:
        try:
            async with session.begin_nested():
                values.update(await reader())
        except Exception as exc:  # one fact must not cost the list
            logger.warning("setup: %s unavailable: %s", name, exc)
            unavailable[name] = "Could not be read from this index."

    await read("coverage", lambda: _coverage_ingested(session, repo_id))
    await read("runtime", lambda: _runtime_stored(session, repo_id))
    await read("plugins", lambda: _plugin_signals(session, repo_id, root))
    await read("decisions", lambda: _background_records(session, repo_id))
    await read("history", lambda: _synced_commits(session, repo_id))
    if checkout is None:
        local, missing = await asyncio.to_thread(checkout_facts, root, values)
    else:
        local, missing = await checkout(values)
    unavailable.update(missing)
    from repowise.core.setup_state import read_setup_state, steps_ran

    state = read_setup_state(root)
    return SetupFacts(
        root=str(root),
        rewrite_hook=rewrite_hook,
        rungs_done=stored_rungs_done(state),
        configured_agents=_configured(state, local.get("agent_calls"), configured_agents),
        ran=steps_ran(root),
        unavailable=unavailable,
        **values,
        **local,
    )


def _configured(
    state: dict[str, Any], calls: int | None, probe: Callable[[], Sequence[str]] | None
) -> tuple[str, ...]:
    """The agents a config names: probed while none has called, else the last answer."""
    if probe is not None and not calls:
        try:
            return tuple(probe())
        except Exception as exc:  # one fact must not cost the list
            logger.warning("setup: agent configs unavailable: %s", exc)
    agent = state.get("agent")
    last = agent.get("configured") if isinstance(agent, dict) else None
    return tuple(n for n in last if isinstance(n, str)) if isinstance(last, list) else ()


async def dismiss_setup(session: AsyncSession, repo_id: str, *, dismissed: bool = True) -> None:
    """Record that the person declined the finish-setup pass, or (*dismissed*
    false) clear that answer so the pass is offered again."""
    await set_action_state(
        session, repo_id, SETUP_STATE_ID, state="dismissed" if dismissed else None
    )


async def dismiss_decisions_seed(
    session: AsyncSession, repo_id: str, *, dismissed: bool = True
) -> None:
    """Record that the person declined seeding decisions, or (*dismissed*
    false) clear that answer so agents offer it again while none is in force."""
    await set_action_state(
        session, repo_id, DECISIONS_SEED_STATE_ID, state="dismissed" if dismissed else None
    )


async def decisions_seed_declined(session: AsyncSession, repo_id: str) -> bool:
    """Whether the person declined seeding decisions here: one keyed read."""
    row = await session.execute(
        select(ActionState.id).where(
            ActionState.repository_id == repo_id,
            ActionState.action_id == DECISIONS_SEED_STATE_ID,
            ActionState.state == "dismissed",
        )
    )
    return row.first() is not None


# -- the index ----------------------------------------------------------------


async def _coverage_ingested(session: AsyncSession, repo_id: str) -> dict[str, Any]:
    row = await session.execute(
        select(CoverageFile.id)
        .where(CoverageFile.repository_id == repo_id, on_indexed_file(CoverageFile))
        .limit(1)
    )
    return {"coverage_ingested": row.first() is not None}


async def _runtime_stored(session: AsyncSession, repo_id: str) -> dict[str, Any]:
    row = await session.execute(
        select(EvidenceRun.id).where(EvidenceRun.repository_id == repo_id).limit(1)
    )
    return {"runtime_stored": row.first() is not None}


async def _plugin_signals(session: AsyncSession, repo_id: str, root: Path) -> dict[str, Any]:
    """Why the repository suggests each catalog entry, and whether an error run is stored.

    The catalog rows themselves read the checkout (:func:`_plugins`).
    """
    from repowise.core.evidence.runtime_setup import errors_stored
    from repowise.core.plugins.catalog import load_signals

    return {
        "errors_stored": await errors_stored(session, repo_id),
        "plugin_signals": await load_signals(session, repo_id, root),
    }


async def _background_records(session: AsyncSession, repo_id: str) -> dict[str, Any]:
    from ..decision_discovery import background_records

    return {"background_records": len(await background_records(session, repo_id))}


async def _synced_commits(session: AsyncSession, repo_id: str) -> dict[str, Any]:
    """Indexed commits made after the index was first built: usage, not age."""
    created = (
        await session.execute(select(Repository.created_at).where(Repository.id == repo_id))
    ).scalar_one_or_none()
    if created is None:
        return {"synced_commits": 0}
    count = (
        await session.execute(
            select(func.count())
            .select_from(GitCommit)
            .where(GitCommit.repository_id == repo_id, GitCommit.committed_at > created)
        )
    ).scalar_one()
    return {"synced_commits": int(count)}


# -- the checkout and the machine ---------------------------------------------------


#: ``(root, globs) -> report paths``: :func:`discover_artifacts`, or a caller's cached answer.
FindReports = Callable[[Path, tuple[str, ...] | None], list[Path]]
#: ``root -> (path, format)``: :func:`discover_evidence`, or a caller's cached answer.
FindEvidence = Callable[[Path], list[tuple[Path, str]]]


def checkout_facts(
    root: Path,
    known: dict[str, Any],
    *,
    find_reports: FindReports | None = None,
    find_evidence: FindEvidence | None = None,
) -> tuple[dict[str, Any], dict[str, str]]:
    """The facts read from the checkout and the machine, and the ones that failed.

    Blocking: git, the report and profile walks, the ledger, the settings.
    *known* is the index facts already read. *find_reports* and
    *find_evidence* replace the two discovery walks for a caller that keeps
    their answers.
    """
    out: dict[str, Any] = {}
    missing: dict[str, str] = {}
    readers = (
        ("sync_hook", lambda: _sync(root)),
        (
            "coverage",
            lambda: _reports(root, find_reports) if known.get("coverage_ingested") is False else {},
        ),
        (
            "runtime",
            lambda: _evidence(root, find_evidence) if known.get("runtime_stored") is False else {},
        ),
        ("ledger", lambda: agent_usage(root)),
        # A failed history read leaves suggestions unread; settings_suggested
        # then reports the history as unavailable.
        ("settings", lambda: _settings(root, known.get("synced_commits") or 0)),
        ("model", lambda: _model(root)),
        ("sources", lambda: _sources(root)),
        ("plugins", lambda: _plugins(root, known)),
    )
    for name, reader in readers:
        try:
            out.update(reader())
        except Exception as exc:  # one fact must not cost the list
            logger.warning("setup: %s unavailable: %s", name, exc)
            missing[name] = "Could not be read on this machine."
    return out, missing


def _sync(root: Path) -> dict[str, Any]:
    from repowise.core.git_head import read_head_commit
    from repowise.core.git_hooks import shadowed_sync_hook_reason, sync_hook_installed
    from repowise.core.workspace.update.state import count_commits_between, read_state_commit

    installed = sync_hook_installed(root)
    synced, head = read_state_commit(root), read_head_commit(str(root))
    behind = None
    if synced and head:
        behind = 0 if synced == head else count_commits_between(root, synced, head)
    shadowed = shadowed_sync_hook_reason(root)
    return {"sync_hook": installed, "unsynced_commits": behind, "sync_hook_shadowed": shadowed}


def _sources(root: Path) -> dict[str, Any]:
    from repowise.core.source_sync import sources_by_sync

    unsynced, synced = sources_by_sync(root)
    return {"unsynced_sources": unsynced, "source_synced": bool(synced)}


def _plugins(root: Path, known: dict[str, Any]) -> dict[str, Any]:
    """The catalog rows the index's signals suggest, each at its first missing step.

    Nothing when the signals could not be read: that read is already named
    unavailable, and the step reports it so.
    """
    from repowise.core.plugins.catalog import catalog_rows

    signals = known.get("plugin_signals")
    if signals is None:
        return {}
    rows = catalog_rows(root, signals=signals, errors_stored=bool(known.get("errors_stored")))
    return {"plugins": tuple(r for r in rows if r.signal is not None)}


def _found(
    root: Path, paths: list[Path], kinds: list[str], cap: int | None = NAMED_FILES
) -> tuple[FoundFile, ...]:
    now = time.time()
    found = []
    for path, kind in zip(paths[:cap], kinds, strict=False):
        try:
            age = max(0, int((now - path.stat().st_mtime) // 86_400))
        except OSError:
            continue
        found.append(FoundFile(path.relative_to(root).as_posix(), age, kind))
    return tuple(found)


def _reports(root: Path, find: FindReports | None = None) -> dict[str, Any]:
    from repowise.core.analysis.health.coverage import CoverageConfig, discover_artifacts
    from repowise.core.repo_config import load_repo_config

    cfg = CoverageConfig.from_repo_config(load_repo_config(root))
    if not cfg.auto_discover and not cfg.artifacts:
        return {"coverage_reports": ()}
    # Every report, not the first few: the step counts and ingests them all.
    # The discovery walk is bounded on its own.
    globs = cfg.artifacts or None
    paths = find(root, globs) if find else discover_artifacts(root, globs=globs)
    return {"coverage_reports": _found(root, paths, [""] * len(paths), cap=None)}


def _evidence(root: Path, find: FindEvidence | None = None) -> dict[str, Any]:
    from repowise.core.evidence.found import discover_evidence

    found = (find or discover_evidence)(root)
    return {"evidence_files": _found(root, [p for p, _ in found], [k for _, k in found])}


def _settings(root: Path, synced: int) -> dict[str, Any]:
    from repowise.core.repo_config import load_repo_config
    from repowise.core.settings import resolve

    config = load_repo_config(root)
    out: dict[str, Any] = {
        "always_load": bool(resolve("mcp.always_load", config).value),
        "distill_declined": _distill_declined(config),
    }
    # Read only once unlocked: the suggestions read several stores.
    if synced >= SYNCED_COMMITS_UNLOCK:
        from repowise.core.settings.suggest import suggestions

        out["suggested_settings"] = tuple(s.key for s in suggestions(root))
    return out


def _distill_declined(config: Any) -> bool:
    """``distill.enabled`` or ``distill.commands.enabled`` is off: init records a decline there."""
    from repowise.core.settings.model import flag

    distill = config.get("distill") if isinstance(config, dict) else None
    if not isinstance(distill, dict):
        return False
    commands = distill.get("commands")
    on = flag(distill.get("enabled"), True)
    if isinstance(commands, dict):
        on = on and flag(commands.get("enabled"), True)
    return not on


def _model(root: Path) -> dict[str, Any]:
    from repowise.core.index_scope import load_index_scope, model_command, model_free
    from repowise.core.providers.llm.subscription import detect_free_route, keyed_model_source

    scope = load_index_scope(root)
    if not model_free(scope):
        # Model-written docs but no provider set: answers stay code-only until
        # one is. Docs written from code get the docs step instead. Cached:
        # get_overview and the Setup page read these facts per request.
        route = detect_free_route(root, cached=True)
        if route is None:
            return _missing_model(root)
        return {
            "model_source": None,
            "free_route": (route.provider, route.cli_name, route.uses(timed=False)),
        }
    source = keyed_model_source(root)
    if source is None:
        # A signed-in agent CLI on a paid plan writes the docs with no key.
        # Cached: get_overview and the Setup page read these facts per request.
        route = detect_free_route(root, cached=True)
        if route is not None:
            uses = route.uses(timed=False)
            source = (route.provider, uses[0].upper() + uses[1:])
    if source is None:
        return _missing_model(root)
    provider, line = source
    return {"model_source": (provider, line, f"{model_command(scope)} --provider {provider}")}


def _missing_model(root: Path) -> dict[str, Any]:
    """Why no model can answer: nothing configured, or the configured one has no key.

    Reads the config, the environment, ``.repowise/.env`` and stored keys;
    no probe of its own.
    """
    from repowise.core.providers.llm.resolve import provider_ready, resolve_llm
    from repowise.core.providers.llm.subscription import keyed_model_source

    configured = resolve_llm(root, autodetect=False).provider
    if configured is None:
        return {
            "model_source": None,
            "provider_none": keyed_model_source(root) is None,
            "provider_unkeyed": None,
        }
    return {
        "model_source": None,
        "provider_none": False,
        "provider_unkeyed": None if provider_ready(configured, root) else configured,
    }


#: The time of the first call this process answered, per checkout, until the
#: ledger records one: every response before then names the same time.
_FIRST_CALL: dict[str, str] = {}


def with_current_call(facts: SetupFacts) -> SetupFacts:
    """*facts* as an agent's call sees them: that call is a call, ledger or not.

    The ledger records a call after it answers, so the first call finds none:
    it is the first call, made now, and ``setup.agent`` never reads called
    with no time. The time is kept for the process, so two answers given
    before the ledger catches up do not differ.
    """
    first = facts.first_call_at
    if first is None:
        from datetime import UTC, datetime

        from repowise.core.savings.contracts import utc_text

        first = _FIRST_CALL.setdefault(facts.root, utc_text(datetime.now(UTC)))
    return replace(facts, agent_calls=max(facts.agent_calls or 0, 1), first_call_at=first)


__all__ = ["checkout_facts", "dismiss_setup", "load_setup_facts", "with_current_call"]
