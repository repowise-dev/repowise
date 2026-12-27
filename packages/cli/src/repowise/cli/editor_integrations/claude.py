"""Claude Code/Desktop setup integration."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from repowise.cli.agent_targets.targets import claude_code as claude_target
from repowise.cli.editor_setup import EditorSetupOptions
from repowise.cli.helpers import get_db_url_for_repo, load_config, run_async
from repowise.cli.ui.glyphs import glyph


class ClaudeCodeSetup:
    """Claude Code/Desktop setup integration preserving existing init behavior.

    The ``init``/``update`` half of the integration. Detection, uninstall,
    ``print_config`` and ``doctor`` live on the descriptor in
    ``agent_targets.targets.claude_code``, along with every config write this
    class drives.
    """

    #: Read from the descriptor rather than restated, so the ids have one home.
    integration_id = claude_target.ID
    project_file_id = claude_target.PROJECT_FILE_ID

    def write_project_files(
        self,
        console_obj: Any,
        repo_path: Path,
        options: EditorSetupOptions,
    ) -> list[Path]:
        written = _sync_project_mcp(console_obj, repo_path)
        claude_md = maybe_generate_claude_md(
            console_obj,
            repo_path,
            no_claude_md=self.project_file_id in options.disabled_project_files,
        )
        if claude_md is not None:
            written.append(claude_md)
        return written

    def register_client(self, console_obj: Any, repo_path: Path) -> list[Path]:
        from repowise.cli.editor_integrations.claude_config import (
            _claude_code_user_config_path,
            _resolve_mcp_target,
            claude_code_entry_pending,
            enable_tool_search_in_claude_code,
            install_claude_code_hooks,
            register_with_claude_code,
            register_with_claude_desktop,
        )
        from repowise.cli.ui.brand import OK

        # Callers ask first (global_mcp.confirm_global_mcp). An entry serving
        # another repo is kept, and these return None for it.
        desktop = register_with_claude_desktop(repo_path)
        if desktop:
            console_obj.print(
                f"  [{OK}]{glyph('ok')}[/] Claude Desktop MCP registered for "
                f"{_resolve_mcp_target(repo_path)} ({desktop})"
            )

        code = register_with_claude_code(repo_path)
        if code:
            console_obj.print(f"  [{OK}]{glyph('ok')}[/] Claude Code MCP registered ({code})")
        elif claude_code_entry_pending(repo_path):
            # The write was refused (a sandbox that denies the home folder, or a
            # file that does not parse); the project's .mcp.json serves the repo.
            console_obj.print(
                f"  [dim]Could not write {_claude_code_user_config_path()}; "
                "this repo's .mcp.json covers it.[/dim]"
            )
        _suggest_hosted_rename(console_obj, repo_path)

        hooks = install_claude_code_hooks()
        if hooks:
            console_obj.print(f"  [{OK}]{glyph('ok')}[/] Claude Code hooks registered")

        if _uses_lean_tool_surface(repo_path):
            console_obj.print(
                "  [dim]Small MCP tool surface configured; skipping tool-search"
                " deferral so the core schemas stay always loaded.[/dim]"
            )
        elif enable_tool_search_in_claude_code():
            console_obj.print(
                f"  [{OK}]{glyph('ok')}[/] Claude Code tool-search enabled (defers MCP tool schemas)"
            )
        # The hooks and tool-search share one settings file, and the hooks always write it.
        return [path for path in (desktop, code, hooks) if path]

    def refresh_project_files(
        self,
        console_obj: Any,
        repo_path: Path,
        options: EditorSetupOptions,
    ) -> None:
        if self.project_file_id in options.disabled_project_files:
            return
        if not _claude_md_enabled(repo_path):
            return
        from repowise.core.generation.editor_files import ClaudeMdGenerator

        # A refresh keeps the section setup wrote current; it never creates
        # one. Setup decides which agent files a repo has, so a repo whose
        # init skipped Claude Code gets no .claude/CLAUDE.md from an update.
        if not ClaudeMdGenerator().has_managed_section(repo_path / ".claude"):
            return
        run_async(_write_claude_md_async(repo_path))


def _suggest_hosted_rename(console_obj: Any, repo_path: Path) -> None:
    """One line when a ``repowise`` entry Claude Code loads here is a remote server.

    Two places: the user-scope entry, which ``register_with_claude_code``
    keeps (it is not ours to convert), so the local server is left without
    its name; and this repo's local scope, which wins over user scope for the
    same name and so hides the local server. Suggested, never done: renaming
    someone's server is their call.
    """
    import click

    from repowise.cli.agent_targets.formats.server_entry import (
        LOCAL_NAME,
        RENAME_HINT,
        is_remote_entry,
    )
    from repowise.cli.editor_integrations.claude_config import _stored_repowise_entry

    path = claude_target.user_mcp_config_path()
    user_entry = _stored_repowise_entry(path)
    try:
        local_entry = claude_target.local_scope_servers(repo_path)[1].get(LOCAL_NAME)
    except click.ClickException:
        local_entry = None
    for entry in (user_entry, local_entry):
        if isinstance(entry, dict) and is_remote_entry(entry, local_type="stdio"):
            console_obj.print(f"  [dim]{path}: {RENAME_HINT}.[/dim]")
            return


def _sync_project_mcp(console_obj: Any, repo_path: Path) -> list[Path]:
    """Write ``.mcp.json`` unless a user-scope entry serves the repo; the manifest rows."""
    from repowise.cli.agent_targets.types import FileAction

    result = claude_target.sync_project_mcp_config(repo_path)
    if result.action is FileAction.REMOVED:
        console_obj.print(
            "  [dim]Removed repowise from .mcp.json: Claude Code already loads it "
            "for this repo from user scope.[/dim]"
        )
    elif result.action is FileAction.KEPT and result.reason:
        console_obj.print(f"  [dim].mcp.json left as is: {result.reason}.[/dim]")
    # Only a file that holds our entry is reported; a removed, absent or
    # deliberately untouched one is not something setup put in the tree.
    if result.action in (FileAction.CREATED, FileAction.UPDATED, FileAction.UNCHANGED):
        return [result.path]
    return []


def _uses_lean_tool_surface(repo_path: Path) -> bool:
    """True when the repo's ``mcp.tools`` config selects the lean or core profile.

    Those surfaces (under 2k tokens of schema) are cheap enough to keep always
    loaded, so init skips the tool-search (schema deferral) recommendation for
    them; deferral would reintroduce the schema-load round trip the profiles
    exist to remove. Read via the lightweight config loader so init does not
    import the server stack.
    """
    from repowise.core.registry.tool_selection import (
        CORE,
        LEAN,
        normalize_override,
        split_profile,
    )

    try:
        from repowise.core.repo_config import load_repo_config

        mcp_cfg = load_repo_config(str(repo_path)).get("mcp") or {}
        tools = mcp_cfg.get("tools") if isinstance(mcp_cfg, dict) else None
        profile, rest = split_profile(normalize_override(tools))
    except Exception:
        return False
    return profile in (LEAN, CORE) and not rest


def _claude_md_enabled(repo_path: Path) -> bool:
    from repowise.core.settings.model import flag

    editor_files = load_config(repo_path).get("editor_files")
    return flag(editor_files.get("claude_md") if isinstance(editor_files, dict) else None, True)


def maybe_generate_claude_md(
    console_obj: Any,
    repo_path: Path,
    *,
    no_claude_md: bool = False,
) -> Path | None:
    """Generate CLAUDE.md if enabled in config and not opted out.

    Returns the path written, or ``None`` for every path that does not write:
    opted out, disabled in config, or the generator raising. The completion
    panel's manifest is built from these, so "we tried and it failed" has to
    read as "not written" rather than being reported to the user as a file that
    is now in their tree.
    """

    if no_claude_md:
        # Persist opt-out so 'repowise update' respects it.
        import click

        from repowise.cli.editor_files import set_editor_file_enabled

        try:
            set_editor_file_enabled(repo_path, "claude_md", False)
        except click.ClickException as exc:
            # Late in init: the index is built, so say the opt-out was not
            # recorded rather than fail the run over it.
            console_obj.print(f"[yellow]{exc.format_message()}[/yellow]")
        return None
    if not _claude_md_enabled(repo_path):
        return None

    from repowise.cli.editor_files import file_bytes
    from repowise.cli.ui.brand import OK, WARN
    from repowise.cli.ui.mascot import owl_status

    before = file_bytes(repo_path / ".claude" / "CLAUDE.md")
    try:
        with owl_status(console_obj, f"  Generating .claude/CLAUDE.md{glyph('ellipsis')}"):
            written = run_async(_write_claude_md_async(repo_path))
    except Exception as exc:
        console_obj.print(f"  [{WARN}].claude/CLAUDE.md skipped: {exc}[/]")
        return None
    if written is None:
        # The repo is not in the database yet, so the generator had nothing to
        # write from and returned without touching disk. Silent before, which
        # is how a run could print no error and produce no file.
        console_obj.print(f"  [{WARN}].claude/CLAUDE.md skipped: repo not indexed yet[/]")
        return None
    if file_bytes(written) != before:
        console_obj.print(f"  [{OK}]{glyph('ok')}[/] .claude/CLAUDE.md updated")
    return written


async def _write_claude_md_async(repo_path: Path) -> Path | None:
    """Fetch indexed repo data and write CLAUDE.md, returning the path.

    ``None`` when the repository is not in the database, which is the one path
    here that returns without writing. The caller reports it, because a
    manifest that lists a file nobody wrote is worse than one that lists none.
    """

    from repowise.core.generation.editor_files import ClaudeMdGenerator, EditorFileDataFetcher
    from repowise.core.persistence import (
        create_engine,
        create_session_factory,
        get_session,
        init_db,
    )
    from repowise.core.persistence.crud import get_repository_by_path

    url = get_db_url_for_repo(repo_path)
    engine = create_engine(url)
    await init_db(engine)
    sf = create_session_factory(engine)
    try:
        async with get_session(sf) as session:
            repo = await get_repository_by_path(session, str(repo_path))
            if repo is None:
                return None
            fetcher = EditorFileDataFetcher(session, repo.id, repo_path)
            data = await fetcher.fetch()
    finally:
        await engine.dispose()
    return ClaudeMdGenerator().write(repo_path, data)
