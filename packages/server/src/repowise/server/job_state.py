"""The ``state.json`` / ``config.yaml`` baseline a server job leaves for the CLI.

Later ``repowise update`` runs and server jobs read these files, so every job
kind records the commit it synced and, for a first index, the full baseline
``repowise init`` would have written.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import structlog

from repowise.core.config_text import load_json
from repowise.core.docs_mode import DocsMode, docs_mode_state_fields, resolve_docs_mode

logger = structlog.get_logger(__name__)


def _read_head_sha(repo_path: Path) -> str | None:
    import subprocess as _sp

    try:
        result = _sp.run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(repo_path),
            capture_output=True,
            text=True,
            timeout=10,
        )
    except Exception:
        return None
    return result.stdout.strip() if result.returncode == 0 else None


def _load_state(repo_path: Path) -> dict:
    state_path = repo_path / ".repowise" / "state.json"
    if not state_path.is_file():
        return {}
    try:
        return load_json(state_path.read_text(encoding="utf-8"), state_path)
    except ValueError as exc:
        raise ValueError(f"Could not parse {state_path}: {exc}") from exc


def _save_state(repo_path: Path, state: dict) -> None:
    from repowise.core.workspace.update import read_state_commit, restamp_changed_sync_commit

    previous = read_state_commit(repo_path)
    state_path = repo_path / ".repowise" / "state.json"
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(state, indent=2), encoding="utf-8")
    # The job's persist never moves the row's head_commit; keep it on the sync commit.
    restamp_changed_sync_commit(repo_path, previous, state.get("last_sync_commit"))


def _stamp_last_sync_commit(
    repo_path: Path,
    head: str | None,
    *,
    health_rescored: bool | None = None,
    wiki_rewritten: bool = False,
) -> None:
    """Record *head*, read before the code was, so CLI incremental updates know the baseline.

    ``wiki_rewritten`` says the job wrote every page again, which settles any
    wiki rebuild an upgrade asked for.
    """
    if not head:
        return
    state = _load_state(repo_path)
    state["last_sync_commit"] = head
    if health_rescored is not None:
        _stamp_health_analyzer(state, health_rescored)
    if wiki_rewritten:
        _stamp_store_format(state, repo_path)
    _save_state(repo_path, state)


async def owed_wiki_rebuild(repo_path: Path, session_factory: Any) -> str | None:
    """What an upgrade still owes this wiki, or None. A sync never rewrites a whole wiki."""
    from repowise.core.persistence.page_key import store_is_shared
    from repowise.core.upgrade import pending_wiki_rebuilds

    try:
        state = _load_state(repo_path)
        async with session_factory.kw["bind"].connect() as conn:
            shared = await conn.run_sync(store_is_shared)
    except Exception:  # a notice must never fail the job
        logger.debug("owed_wiki_rebuild_unread", repo_path=str(repo_path), exc_info=True)
        return None
    owed = pending_wiki_rebuilds(state, shared_store=shared)
    return " ".join(m.summary for m in owed) or None


def _stamp_health_analyzer(state: dict, stored: bool) -> None:
    """Label the health rows a full index just wrote with this process's analyzer, or owe
    the next update a re-score when it could not write them."""
    from repowise.core.analysis.health import HEALTH_ANALYZER_VERSION

    state["health_analyzer_version"] = HEALTH_ANALYZER_VERSION if stored else 0


def stored_health_analyzer(repo_path: Path) -> int | None:
    """The analyzer version that wrote the repo's current health rows, or None when unrecorded."""
    try:
        stored = _load_state(repo_path).get("health_analyzer_version")
    except (OSError, ValueError):  # unreadable state: the version is unknown, not an error
        return None
    return stored if isinstance(stored, int) else None


def newer_health_analyzer(repo_path: Path) -> int | None:
    """The stored ``health_analyzer_version`` when it is newer than this process's.

    A server started before an upgrade still runs the old analyzer; its rows
    must not replace the ones a newer CLI already wrote.
    """
    from repowise.core.analysis.health import HEALTH_ANALYZER_VERSION

    stored = _load_state(repo_path).get("health_analyzer_version")
    if isinstance(stored, int) and stored > HEALTH_ANALYZER_VERSION:
        return stored
    return None


def _persist_initial_index_state(
    repo_path: Path,
    *,
    head: str | None,
    llm_client: Any,
    docs_mode: DocsMode,
    docs_skip_reason: str | None,
    total_pages: int,
    wiki_style: str,
    exclude_patterns: list[str],
    health_rescored: bool | None = None,
) -> None:
    """Write the ``repowise init`` baseline after a first API-driven index.

    Mirrors what the CLI persists at the end of ``init``: a complete
    ``state.json`` (sync baseline, docs flags, run mode, store-format stamp,
    config fingerprint) and a ``config.yaml`` recording the style the run
    used, and its provider/model when they are the repo's own rather than
    the shared default, so later CLI ``update`` runs and server jobs resolve
    the same configuration. *head* is HEAD as read before the code was: a
    commit made during the job is left for the next update.
    """
    from repowise.core.ingestion.git_indexer import GIT_HISTORY_VERSION, GIT_HISTORY_VERSION_KEY
    from repowise.core.providers.llm.inherited_pin import PIN_REVIEWED_KEY
    from repowise.core.repo_config import config_fingerprint

    # config.yaml is written first: the fingerprint below covers it.
    _write_initial_repo_config(
        repo_path,
        llm_client=llm_client,
        wiki_style=wiki_style,
        exclude_patterns=exclude_patterns,
    )

    # ---- state.json ----
    state = _load_state(repo_path)
    if head:
        state["last_sync_commit"] = head
    state.update(docs_mode_state_fields(docs_mode))
    if docs_skip_reason and docs_mode == "none":
        state["docs_skip_reason"] = docs_skip_reason
    state["run_mode"] = "standard"
    state["git_tier"] = "full"
    # The full index just walked git under the current history rules.
    state[GIT_HISTORY_VERSION_KEY] = GIT_HISTORY_VERSION
    state["include_submodules"] = False
    state["total_pages"] = total_pages
    if llm_client is not None:
        state["provider"] = getattr(llm_client, "provider_name", "")
        state["model"] = getattr(llm_client, "model_name", "")
    # Written by an index that records only a provider the repo chose.
    state[PIN_REVIEWED_KEY] = True
    _stamp_store_format(state, repo_path)
    if health_rescored is not None:
        _stamp_health_analyzer(state, health_rescored)
    state["config_fingerprint"] = config_fingerprint(repo_path)
    _save_state(repo_path, state)


def _write_initial_repo_config(
    repo_path: Path, *, llm_client: Any, wiki_style: str, exclude_patterns: list[str]
) -> None:
    """Record the style and excludes the first index used, and its own provider.

    The provider/model are recorded only when they are not the shared default
    (the Settings default or ``REPOWISE_PROVIDER``): a repo that inherited
    that default keeps following it when it changes. Values the repo's
    config.yaml already sets are kept; a write failure is logged, not fatal.
    """
    from repowise.core.generation.styles import DEFAULT_STYLE
    from repowise.core.providers.llm.resolve import record_index_selection
    from repowise.core.repo_config import load_repo_config, save_repo_config

    config = load_repo_config(repo_path)
    provider = getattr(llm_client, "provider_name", "") if llm_client is not None else ""
    if provider:
        record_index_selection(
            config, repo_path, provider, getattr(llm_client, "model_name", "") or None
        )
    if wiki_style and wiki_style != DEFAULT_STYLE and not config.get("wiki_style"):
        config["wiki_style"] = wiki_style
    if exclude_patterns and not config.get("exclude_patterns"):
        config["exclude_patterns"] = exclude_patterns
    try:
        save_repo_config(repo_path, config)
    except Exception:
        logger.debug("config_yaml_write_failed", repo_path=str(repo_path), exc_info=True)


def _stamp_store_format(state: dict, repo_path: Path) -> None:
    """Stamp the store-format version onto ``state``; best effort."""
    try:
        from importlib.metadata import version as _dist_version

        from repowise.core.upgrade import stamp as _stamp_store_version

        try:
            _pkg_version: str | None = _dist_version("repowise")
        except Exception:
            _pkg_version = None
        # This is the full-index persist (concept tree included), so stamp the
        # terminal store-format version rather than clamping at the reindex gate.
        _stamp_store_version(state, package_version=_pkg_version, full_index=True)
        from repowise.core.ingestion.extractor_claims import stamp_extractor_claims

        # The full pipeline read every file with the installed extractors.
        stamp_extractor_claims(state)
    except Exception:
        logger.debug("store_version_stamp_failed", repo_path=str(repo_path), exc_info=True)


def _persist_generate_job_state(
    repo_path: Path,
    *,
    total_pages: int,
    remaining_templates: int,
    pages_generated: int,
) -> None:
    """Refresh page metadata while preserving the code index's sync baseline."""
    state = _load_state(repo_path)
    state["total_pages"] = total_pages
    if remaining_templates == 0 and pages_generated and resolve_docs_mode(state) != "llm":
        state.update(docs_mode_state_fields("llm"))
    _save_state(repo_path, state)
