"""Index (and optionally document) a repo just added to the workspace."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

from rich.markup import escape

from repowise.cli.helpers import (
    console,
    find_workspace_root,
    resolve_reasoning,
    run_async,
    warn,
)
from repowise.core.docs_mode import DocsMode, resolve_docs_mode
from repowise.core.index_scope import fast_to_full_command
from repowise.core.redaction import redact_secrets

if TYPE_CHECKING:
    from repowise.core.workspace.config import WorkspaceConfig


def _resolve_docs_flag(
    *, run_docs: bool | None, provider_name: str | None
) -> tuple[DocsMode, str | None]:
    """The docs mode ``workspace add`` runs, and why there are none when off.

    ``--no-docs`` indexes only. ``--docs`` or ``--provider`` writes the
    documentation with a model. Otherwise it is built from code: a configured
    provider or a key in the environment is never a reason to spend unasked.
    """
    if run_docs is False:
        return "none", "--no-docs flag"
    if run_docs or provider_name is not None:
        return "llm", None
    return "deterministic", None


def _inherit_distill_verdict(repo_path: Path, primary_cfg: dict) -> None:
    """Copy the primary repo's explicit distill rewrite-hook verdict.

    ``repowise init`` records ``distill.commands.enabled`` in every repo it
    asks about; a repo added later would otherwise default to enabled (with
    the ``allow`` posture) the moment ``.repowise/`` exists — even after a
    workspace-wide decline. No explicit verdict on the primary → leave the
    new repo's config untouched.
    """
    distill = primary_cfg.get("distill")
    commands = distill.get("commands") if isinstance(distill, dict) else None
    enabled = commands.get("enabled") if isinstance(commands, dict) else None
    if not isinstance(enabled, bool):
        return
    import contextlib

    from repowise.cli.helpers import save_distill_commands_enabled

    # Inheritance is best-effort; never fail an add over it.
    with contextlib.suppress(Exception):
        save_distill_commands_enabled(repo_path, enabled=enabled)


def inherit_workspace_distill_verdict(repo_path: Path) -> None:
    """Best-effort backfill of a workspace member's distill verdict.

    Repos that get ``.repowise/`` outside the init flow (``workspace add
    --no-index`` followed by an update, or first-time indexing via
    ``repowise update``) never recorded a ``distill.commands.enabled``
    verdict, so a globally installed rewrite hook would treat them as
    enabled. Copies the primary repo's explicit verdict when the member has
    none of its own. No-op when the repo has no ``.repowise/`` yet, sits
    outside a workspace, is itself the primary, already holds a verdict, or
    the primary never recorded one.
    """
    import contextlib

    with contextlib.suppress(Exception):
        if not (repo_path / ".repowise").is_dir():
            return
        from repowise.cli.helpers import load_config
        from repowise.core.workspace.config import WorkspaceConfig

        cfg = load_config(repo_path)
        distill = cfg.get("distill")
        commands = distill.get("commands") if isinstance(distill, dict) else None
        if isinstance(commands, dict) and isinstance(commands.get("enabled"), bool):
            return  # repo already has its own verdict
        ws_root = find_workspace_root(repo_path)
        if ws_root is None:
            return
        primary = WorkspaceConfig.load(ws_root).get_primary()
        if primary is None:
            return
        primary_path = (ws_root / primary.path).resolve()
        if primary_path == repo_path.resolve():
            return
        _inherit_distill_verdict(repo_path, load_config(primary_path))


def _run_index_for_repo(
    repo_path: Path,
    alias: str,
    ws_root: Path,
    ws_config: WorkspaceConfig,  # type: ignore[name-defined]
    *,
    docs_mode: DocsMode = "none",
    provider_name: str | None = None,
    model: str | None = None,
    concurrency: int = 10,
    docs_skip_reason: str | None = None,
    save_key: bool = True,
) -> None:
    """Run the ingestion pipeline on a single repo, then build its documentation.

    *docs_mode* ``llm`` writes it with a model, ``deterministic`` builds it
    from code, ``none`` skips it.

    Updates the workspace config entry, persists results to the per-repo
    DB, writes ``.repowise/state.json`` (so ``repowise update`` knows the
    base commit), saves provider/model into ``config.yaml`` when docs ran,
    and re-runs cross-repo hooks so contracts/co-changes are fresh.
    """
    from repowise.cli.commands._index_outcome import refresh_read_snapshots
    from repowise.cli.commands.init_cmd.workspace import _save_repo_config
    from repowise.cli.helpers import ensure_repowise_dir, load_config, save_config_partial
    from repowise.core.pipeline.held_files import tree_of_result

    console.print(f"  Indexing [cyan]{alias}[/cyan]…")

    # Reuse the primary repo's provider/embedder/exclude settings when the
    # caller hasn't overridden them.
    primary_cfg = _load_primary_config(ws_root, ws_config)
    # ``provider`` is None exactly when no model runs.
    provider = None
    if docs_mode == "llm":
        provider = _resolve_docs_provider(repo_path, primary_cfg, provider_name, model)
        docs_mode = "llm" if provider is not None else "deterministic"

    ensure_repowise_dir(repo_path)
    _inherit_distill_verdict(repo_path, primary_cfg)

    ctx = _added_repo_ctx(
        repo_path, provider, ws_config, primary_cfg, concurrency=concurrency, save_key=save_key
    )
    indexed = _index_added_repo(SimpleNamespace(path=repo_path, alias=alias), ctx, docs_mode)
    if indexed is None:
        return
    index, docs, warnings = indexed
    docs.skip_reason = docs.skip_reason or docs_skip_reason
    refresh_read_snapshots(repo_path, tree_of_result(index.result))
    # Pages are not embedded here, so the config names what `update` embeds with: the
    # primary's embedder for a model run, else the one the repo already had.
    _save_repo_config(
        repo_path,
        replace(ctx, embedder_name_resolved=primary_cfg.get("embedder", "mock")),
        replace(docs, det_embedder=load_config(repo_path).get("embedder") or docs.det_embedder),
    )
    # Whatever became of the pages: the next update must read the files this index read.
    save_config_partial(
        repo_path,
        exclude_patterns=ctx.exclude_patterns or None,
        commit_limit=ctx.resolved_commit_limit,
        follow_renames=ctx.follow_renames or None,
    )
    state = _save_added_repo_state(repo_path, ctx, index, docs, warnings)
    _record_in_workspace(ws_root, ws_config, alias, index.indexed_commit, repo_path)
    _note_missing_docs(alias, state, docs.skip_reason)


def _document_added_repo(repo: Any, ctx: Any, index: Any, docs_mode: DocsMode) -> Any:
    """Build the documentation as workspace init does, into the index result; never raises."""
    from repowise.cli.commands.init_cmd.workspace import _generate_repo_docs, _RepoDocs

    if docs_mode == "none":
        return _RepoDocs()
    try:
        # The provider only here: the state must not say a model read the decisions.
        docs = _generate_repo_docs(repo, ctx, replace(index, provider=ctx.provider))
    except Exception as exc:
        console.print(f"  [yellow]Documentation failed: {escape(str(exc))}[/yellow]")
        docs = _RepoDocs(skip_reason=f"generation error: {exc}")
    if docs.skip_reason and ctx.provider is not None:
        # A model run keeps its provider state so `update --docs` retries it.
        docs.docs_mode = "llm"
    return docs


def _note_missing_docs(alias: str, state: dict, skip_reason: str | None) -> None:
    """Honest completion notice, with the exact command, when no docs were built."""
    if resolve_docs_mode(state) != "none":
        return
    reason = skip_reason or "docs disabled"
    console.print(f"\n[yellow]Note:[/yellow] '{alias}' indexed without docs ({reason}).")
    console.print(f"  Run [bold]{fast_to_full_command(alias)}[/bold] to build its documentation.")


def _load_primary_config(
    ws_root: Path,
    ws_config: WorkspaceConfig,  # type: ignore[name-defined]
) -> dict:
    """The primary repo's ``config.yaml``, with its ``.env`` loaded, or ``{}``."""
    primary = ws_config.get_primary()
    if primary is None:
        return {}
    from repowise.cli.helpers import load_config as _load_cfg
    from repowise.cli.ui import load_dotenv

    primary_path = (ws_root / primary.path).resolve()
    primary_cfg = _load_cfg(primary_path)
    # The provider settings are inherited from the primary repo, so the
    # credential that goes with them lives in the primary's ``.env`` —
    # the new repo has none yet. Same call `init`'s workspace flow makes.
    load_dotenv(primary_path)
    return primary_cfg


def _resolve_docs_provider(
    repo_path: Path, primary_cfg: dict, provider_name: str | None, model: str | None
) -> object | None:
    """The model provider, or None (with a notice) when it does not resolve.

    An unset *provider_name* or *model* falls back to the primary repo's. On
    None the caller builds the documentation from code rather than leave the
    repo with none.
    """
    from repowise.cli.helpers import resolve_provider

    try:
        provider = resolve_provider(
            provider_name or primary_cfg.get("provider"),
            model or primary_cfg.get("model"),
            repo_path=repo_path,
        )
    except Exception as exc:
        console.print(
            f"  [yellow]Provider unavailable ({escape(redact_secrets(str(exc)))}); building documentation from code.[/yellow]",
            soft_wrap=True,
        )
        return None
    console.print(
        f"  Provider: [cyan]{provider.provider_name}[/cyan] / "
        f"Model: [cyan]{provider.model_name}[/cyan]"
    )
    return provider


def _index_added_repo(repo: Any, ctx: Any, docs_mode: DocsMode) -> tuple[Any, Any, list[str]] | None:
    """Index, document and store the repo with workspace init's own steps.

    Returns ``(index, docs, warnings)``, None (warned) on failure. No model
    mines decisions here, so the index carries no provider.
    """
    from repowise.cli.commands.init_cmd.workspace import _index_repo, _persist_repo_index
    from repowise.cli.state_persistence import save_knowledge_graph_json

    try:
        index = _index_repo(repo, ctx, None)
        docs = _document_added_repo(repo, ctx, index, docs_mode)
        warnings = _persist_repo_index(repo.path, index)
        kg = getattr(index.result, "knowledge_graph_result", None)
        if kg is not None:
            save_knowledge_graph_json(repo.path, kg)
    except Exception as exc:
        warn(f"Indexing failed for '{repo.alias}': {exc}")
        return None
    return index, docs, warnings


def _added_repo_ctx(
    repo_path: Path,
    provider: object | None,
    ws_config: WorkspaceConfig,  # type: ignore[name-defined]
    primary_cfg: dict,
    *,
    concurrency: int,
    save_key: bool,
) -> Any:
    """Workspace init's run settings for this one repo, so its state is init's.

    What the added repo's own config sets wins; excludes, commit limit and rename
    following it does not set come from the primary repo, as the reasoning does.
    """
    from repowise.cli.commands.init_cmd.workspace import _WorkspaceCtx
    from repowise.cli.helpers import load_config
    from repowise.core.generation.styles import DEFAULT_STYLE
    from repowise.core.ingestion.git_indexer._constants import clamp_commit_limit
    from repowise.core.settings.model import flag

    repo_cfg = load_config(repo_path)
    indexing = {**primary_cfg, **repo_cfg}
    return _WorkspaceCtx(
        provider=provider,
        ws_config=ws_config,
        editor_options=None,
        index_only=provider is None,
        dry_run=False,
        force=False,
        follow_renames=flag(indexing.get("follow_renames"), False),
        include_submodules=False,
        exclude_patterns=list(indexing.get("exclude_patterns") or []),
        skip_tests=False,
        skip_infra=False,
        concurrency=concurrency,
        test_run=False,
        yes=False,
        resume=False,
        onboarding=True,
        wiki_style=repo_cfg.get("wiki_style", DEFAULT_STYLE),
        language=repo_cfg.get("language", "en"),
        resolved_reasoning=resolve_reasoning(config=primary_cfg),
        # Pages go to full-text search only; none are embedded.
        embedder_name_resolved="mock",
        embedder_was_requested=False,
        resolved_commit_limit=clamp_commit_limit(indexing.get("commit_limit")),
        save_key=save_key,
        # --docs or --provider asked for the model.
        approve_spend=True,
    )


def _save_added_repo_state(
    repo_path: Path, ctx: Any, index: Any, docs: Any, warnings: list[str]
) -> dict:
    """Write and return the state workspace init writes for a repo.

    Called after the add's config writes, which the config fingerprint reads.
    """
    from repowise.cli.commands.init_cmd.persistence import (
        save_kept_documentation_state,
        stamp_fresh_index,
    )
    from repowise.cli.commands.init_cmd.workspace import _repo_state
    from repowise.cli.helpers import load_state, save_state

    prior = load_state(repo_path)
    state = _repo_state(repo_path, ctx, index, docs, warnings)
    stamp_fresh_index(state, repo_path, index.result)
    if docs.kept:
        save_kept_documentation_state(repo_path, state, prior)
        return state
    # Freshly full-indexed, so stamp the terminal store format.
    save_state(repo_path, state, full_index=True)
    return state


def _record_in_workspace(
    ws_root: Path,
    ws_config: WorkspaceConfig,  # type: ignore[name-defined]
    alias: str,
    head: str | None,
    repo_path: Path,
) -> None:
    """Stamp the workspace entry and refresh cross-repo hooks (best effort)."""
    from repowise.core.workspace.update import run_cross_repo_hooks, stamp_workspace_entry

    from ._shared import print_pattern_changes

    entry = ws_config.get_repo(alias)
    if entry is not None:
        stamp_workspace_entry(entry, repo_path, head)
    ws_config.save(ws_root)

    # Cross-repo hooks — best effort; never fail the add command.
    try:
        run_async(run_cross_repo_hooks(ws_config, ws_root, [alias]))
        print_pattern_changes(ws_root)
    except Exception as exc:
        console.print(f"[yellow]Cross-repo hook update skipped: {exc}[/yellow]")
