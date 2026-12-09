"""Codex setup integration."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from repowise.cli.agent_targets.targets import codex as codex_target
from repowise.cli.editor_setup import EditorSetupOptions
from repowise.cli.ui.glyphs import glyph


class CodexSetup:
    """Project-local Codex setup integration.

    The ``init``/``update`` half of the integration; the descriptor in
    ``agent_targets.targets.codex`` owns the writes and everything else.
    """

    #: Read from the descriptor rather than restated, so the ids have one home.
    integration_id = codex_target.ID
    project_file_id = codex_target.PROJECT_FILE_ID
    #: Writes nothing unless ``--codex`` or the checklist asks; the plan screen reads this.
    opt_in = True

    def write_project_files(
        self,
        console_obj: Any,
        repo_path: Path,
        options: EditorSetupOptions,
    ) -> list[Path]:
        from repowise.cli.mcp_config import (
            is_codex_cli_installed,
            is_codex_logged_in,
            save_codex_hooks_config,
            save_codex_mcp_config,
        )
        from repowise.cli.ui.brand import OK, WARN

        setup_override = options.integration_overrides.get(self.integration_id)
        agents_override = options.project_file_overrides.get(self.project_file_id)
        agents_override_present = self.project_file_id in options.project_file_overrides
        agents_disabled = self.project_file_id in options.disabled_project_files
        # Codex is opt-in, and stays that way. It is the one integration that
        # already got this right — nothing is written unless --codex or the
        # checklist asked for it — which is why #1499 names the other two.
        if setup_override is None or setup_override is False:
            if agents_override_present and not agents_disabled:
                agents_path = maybe_generate_agents_md(
                    console_obj, repo_path, agents_md=agents_override
                )
                return [agents_path] if agents_path is not None else []
            return []

        installed = is_codex_cli_installed()
        logged_in = is_codex_logged_in() if installed else False

        from repowise.cli.agent_targets.formats.server_entry import (
            RENAME_HINT,
            RemoteServerEntryError,
        )

        written: list[Path] = []
        try:
            config_path = save_codex_mcp_config(repo_path)
        except RemoteServerEntryError:
            console_obj.print(f"  [{WARN}].codex/config.toml left unchanged: {RENAME_HINT}.[/]")
        else:
            console_obj.print(f"  [{OK}]{glyph('ok')}[/] Codex MCP registered ({config_path})")
            written.append(Path(config_path))
        hooks_path = save_codex_hooks_config(repo_path)
        console_obj.print(f"  [{OK}]{glyph('ok')}[/] Codex hooks registered ({hooks_path})")
        written.append(Path(hooks_path))
        if not agents_disabled:
            agents_path = maybe_generate_agents_md(
                console_obj,
                repo_path,
                agents_md=True if agents_override is None else agents_override,
            )
            if agents_path is not None:
                written.append(agents_path)

        if not installed:
            console_obj.print(
                f"  [{WARN}]Codex CLI was not detected; install with "
                "'npm install -g @openai/codex' before using this config.[/]"
            )
        elif not logged_in:
            console_obj.print(
                f"  [{WARN}]Codex CLI is not logged in; run 'codex login' "
                "before using this config.[/]"
            )
        return written

    def register_client(self, console_obj: Any, repo_path: Path) -> None:
        """Codex setup is project-local and does not require global registration."""

        return None

    def refresh_project_files(
        self,
        console_obj: Any,
        repo_path: Path,
        options: EditorSetupOptions,
    ) -> None:
        if self.project_file_id in options.disabled_project_files:
            return
        from repowise.core.generation.editor_files import AgentsMdGenerator

        # A refresh keeps a section it wrote before current (otherwise its
        # "Last indexed" stamp freezes at that run) and never creates one, even
        # when config says ``agents_md: true``. Only this run's own
        # ``--agents-md`` asks for a new AGENTS.md.
        override = options.project_file_overrides.get(self.project_file_id)
        if override is None and not AgentsMdGenerator().has_managed_section(repo_path):
            return
        maybe_generate_agents_md(console_obj, repo_path, agents_md=override)


def maybe_generate_agents_md(
    console_obj: Any,
    repo_path: Path,
    *,
    agents_md: bool | None = None,
    default: bool = True,
) -> Path | None:
    """Generate AGENTS.md if enabled in config and not opted out.

    Returns the path written, or ``None`` for every path that does not write —
    same contract as ``maybe_generate_claude_md``, so the completion panel's
    manifest never claims a file the run failed to produce.
    """

    from repowise.cli.editor_files import should_generate_editor_file
    from repowise.cli.helpers import run_async
    from repowise.cli.ui.brand import OK, WARN
    from repowise.cli.ui.mascot import owl_status

    if not should_generate_editor_file(
        repo_path,
        "agents_md",
        default=default,
        override=agents_md,
    ):
        return None
    from repowise.cli.editor_files import file_bytes

    target = repo_path / "AGENTS.md"
    before = file_bytes(target)
    try:
        with owl_status(console_obj, f"  Generating AGENTS.md{glyph('ellipsis')}"):
            run_async(_write_agents_md_async(repo_path))
        # Said only when the file changed: a sync that brings nothing new stays quiet.
        if file_bytes(target) != before:
            console_obj.print(f"  [{OK}]{glyph('ok')}[/] AGENTS.md updated")
    except Exception as exc:
        console_obj.print(f"  [{WARN}]AGENTS.md skipped: {exc}[/]")
        return None
    return target


async def _write_agents_md_async(repo_path: Path) -> None:
    """Fetch indexed repo data and write AGENTS.md."""

    from repowise.cli.editor_files import write_agents_md

    await write_agents_md(repo_path)
