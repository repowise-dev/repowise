"""VS Code as an agent target.

Good tier, and the descriptor makes that structural rather than editorial: it
names neither a hook adapter nor a transcript adapter, so :func:`derive_tier`
cannot place it at Full however many files it writes. VS Code gets the MCP
server, an extension recommendation and the managed instructions block in
``.github/copilot-instructions.md``; it has no hook protocol for repowise to
intercept tool calls through, and no transcript format to mine.

Copilot Chat reads ``.github/copilot-instructions.md`` in every chat request:
https://code.visualstudio.com/docs/copilot/customization/custom-instructions
Copilot CLI reads the same file, so the ``copilot`` target shares this block
rather than writing a second one, and uninstall asks before stripping it.

The distinguishing quirk is that both files it writes may legally contain
comments — VS Code accepts JSONC throughout ``.vscode/``. So this target is the
one that *declines* rather than repairs: a file it cannot parse is far more
likely to be a commented config than a damaged one, and rewriting it would
silently delete the user's comments. Both writers raise ``ValueError`` and the
caller reports what to add by hand.

Worth recording for Phase 5: Cursor does **not** read ``.vscode/mcp.json``. It
uses ``.cursor/mcp.json`` and exposes no provider API, so it is a separate
target rather than a flag on this one.
"""

from __future__ import annotations

import json
from pathlib import Path

from repowise.core.agents import identity

# Defined in core: change risk tells this recommendation from a user's edit.
from repowise.core.owned_paths import EXTENSION_ID

from ..formats.server_entry import (
    RENAME_HINT,
    RemoteServerEntryError,
    ServerSpec,
    agents_remove_command,
    read_servers,
)
from ..types import (
    Capability,
    DoctorReport,
    DoctorStatus,
    FileAction,
    FileWrite,
    HostedSupport,
    InstallMethod,
    InstallOptions,
    Registration,
    Scope,
    ServerMap,
    WriteResult,
)

IDENTITY = identity.VSCODE
ID = IDENTITY.cli_target_id
DISPLAY_NAME = IDENTITY.display_name
DOCS_URL = "https://code.visualstudio.com/docs/copilot/chat/mcp-servers"


#: Config key gating this agent's managed project files.
PROJECT_FILE_ID = "vscode_mcp"

METHODS = (
    InstallMethod(
        id="direct",
        provides=frozenset({Capability.MCP, Capability.INSTRUCTIONS}),
        managed_by="repowise",
        preferred=True,
    ),
)

#: The hosted entry is ``"type": "http"`` in the workspace file. VS Code shows
#: a Start action above it and runs the OAuth sign-in on first start.
HOSTED = HostedSupport(
    scope=Scope.PROJECT,
    next_step=(
        'Open .vscode/mcp.json in VS Code, click Start above "{name}" and allow '
        "Repowise in the browser."
    ),
)


def mcp_config_path(repo_path: Path) -> Path:
    return repo_path / ".vscode" / "mcp.json"


def written_command(repo_path: Path) -> object:
    """The ``servers.repowise.command`` currently stored in the workspace file."""
    entry = read_servers(mcp_config_path(repo_path), "servers").get("repowise")
    return entry.get("command") if isinstance(entry, dict) else None


def venv_warning(repo_path: Path) -> str | None:
    """One line for a workspace config pinned to a virtualenv, else None."""
    from ..formats.server_entry import pinned_in_venv

    command = written_command(repo_path)
    if not pinned_in_venv(command):
        return None
    return (
        f".vscode/mcp.json pins an absolute path into a virtualenv: {command}. "
        "If that venv is temporary, the MCP server will not start once it is removed."
    )


def extensions_config_path(repo_path: Path) -> Path:
    return repo_path / ".vscode" / "extensions.json"


def instructions_path(repo_path: Path) -> Path:
    return repo_path / ".github" / "copilot-instructions.md"


def server_entry(repo_path: Path) -> dict:
    """The ``.vscode/mcp.json`` server entry.

    VS Code keys stdio servers under a top-level ``servers`` map and expects a
    ``type`` field. Command and path convention mirror the repo-shared
    ``.mcp.json`` exactly, so a committed workspace config resolves the same
    server on every contributor's checkout.
    """
    from repowise.cli.mcp_config import generate_mcp_config

    entry = generate_mcp_config(repo_path)["mcpServers"]["repowise"]
    return {"type": "stdio", **entry}


def write_server(repo_path: Path, spec: ServerSpec) -> tuple[str, FileWrite]:
    """Merge *spec* (the local server or the hosted one) into ``.vscode/mcp.json``.

    Raises ``ValueError`` when the existing file is not strict JSON or is not
    shaped as expected, so the caller can skip rather than destroy a JSONC file.
    VS Code documents ``"type": "http"`` in this file, so a hand-wired remote
    repowise server is a shape that really turns up: a local write onto it
    raises ``RemoteServerEntryError`` (see ``formats.server_entry``).
    """
    from ..formats.server_entry import write_json_servers

    return write_json_servers(
        mcp_config_path(repo_path), "servers", spec, local_type="stdio", keep_command=True
    )


def write_mcp_config(repo_path: Path) -> FileWrite:
    """Merge the local repowise server into ``.vscode/mcp.json``."""
    return write_server(repo_path, ServerSpec(server_entry(repo_path)))[1]


def write_extensions_config(repo_path: Path) -> FileWrite:
    """Recommend the repowise extension, preserving existing entries."""
    from ..formats.json_merge import load_json_object_or_value_error, write_json_config

    config_path = extensions_config_path(repo_path)

    if config_path.exists():
        existing = load_json_object_or_value_error(config_path, "extensions.json")
        recommendations = existing.get("recommendations", [])
        if not isinstance(recommendations, list):
            raise ValueError("extensions.json 'recommendations' must be a JSON array")
        recommendations = list(recommendations)
        if EXTENSION_ID not in recommendations:
            recommendations.append(EXTENSION_ID)
        existing["recommendations"] = recommendations
        merged = existing
    else:
        config_path.parent.mkdir(parents=True, exist_ok=True)
        merged = {"recommendations": [EXTENSION_ID]}

    return FileWrite(path=config_path, action=write_json_config(config_path, merged))


def write_instructions(repo_path: Path) -> FileWrite:
    """Upsert the managed block into ``.github/copilot-instructions.md``.

    A file users write in, so no prefix: install appends to what is there and
    uninstall deletes the file only when our block was all it held.
    """
    from ..formats import marker_block
    from ..instructions import DISTILL_MARKER_END, DISTILL_MARKER_START, DISTILL_SECTION

    path = instructions_path(repo_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    action = marker_block.upsert(
        path, f"\n{DISTILL_SECTION}\n", DISTILL_MARKER_START, DISTILL_MARKER_END
    )
    return FileWrite(path=path, action=action)


def remove_instructions(repo_path: Path, *, exclude: str) -> tuple[Path, FileAction, str | None]:
    """Strip the managed block unless another wired target still reads it.

    Shared with the ``copilot`` target, which passes its own id as *exclude*.
    Same guard as ``AGENTS.md`` in ``opencode.py``: see
    :func:`..registry.other_managers_of`.
    """
    from ..formats import marker_block
    from ..formats.marker_block import BlockState
    from ..instructions import DISTILL_MARKER_END, DISTILL_MARKER_START
    from ..registry import other_managers_of

    path = instructions_path(repo_path)
    state = marker_block.inspect(path, DISTILL_MARKER_START, DISTILL_MARKER_END).state
    if state is BlockState.PRESENT:
        owners = other_managers_of(path, exclude=exclude, scope=Scope.PROJECT, repo_path=repo_path)
        if owners:
            from ..registry import all_targets

            ids = ",".join(t.id for t in all_targets() if t.display_name in owners)
            return path, FileAction.KEPT, (
                f"{' and '.join(owners)} still reads the same managed block; to remove "
                f"it too, run 'repowise agents remove --target={ids}'"
            )
    if marker_block.remove(path, DISTILL_MARKER_START, DISTILL_MARKER_END):
        return path, FileAction.REMOVED, None
    if state in (BlockState.ABSENT_FILE, BlockState.ABSENT):
        return path, FileAction.NOT_FOUND, None
    # PRESENT with no other owner means the write failed rather than a refusal.
    action = FileAction.FAILED if state is BlockState.PRESENT else FileAction.KEPT
    return path, action, marker_block.refusal_reason(state)


def _remove_server_entry(config_path: Path) -> tuple[Path, FileAction, str | None]:
    """Drop ``servers.repowise``, preserving sibling servers."""
    from ..formats.json_merge import load_json_object_or_value_error, write_json_config

    if not config_path.exists():
        return config_path, FileAction.NOT_FOUND, None
    try:
        existing = load_json_object_or_value_error(config_path, "mcp.json")
    except ValueError:
        # Same reason install declines: it is far more likely to be JSONC than
        # damaged, and rewriting it would silently delete the user's comments.
        return config_path, FileAction.KEPT, "not strict JSON, so removing our entry would drop comments"

    servers = existing.get("servers")
    if not isinstance(servers, dict) or "repowise" not in servers:
        return config_path, FileAction.NOT_FOUND, None
    servers.pop("repowise")

    # Prune the wrapper and then the file, matching Cursor. Deleting on an empty
    # *parse* is only sound because the parse above is strict JSON: a file that
    # got here cannot have held comments, so an empty object really is an empty
    # file. The YAML and TOML targets must not copy this shortcut, and do not.
    if not servers:
        existing.pop("servers", None)
    if not existing:
        try:
            config_path.unlink()
        except OSError:
            # Swallowing this would report REMOVED over a file that still holds
            # our entry. Fall through to the rewrite so the failure stays loud,
            # from the same os.replace the previous code used.
            write_json_config(config_path, existing)
        return config_path, FileAction.REMOVED, None

    write_json_config(config_path, existing)
    return config_path, FileAction.REMOVED, None


def _remove_extension_recommendation(config_path: Path) -> tuple[Path, FileAction, str | None]:
    """Drop our id from ``recommendations``, preserving everyone else's."""
    from ..formats.json_merge import load_json_object_or_value_error, write_json_config

    if not config_path.exists():
        return config_path, FileAction.NOT_FOUND, None
    try:
        existing = load_json_object_or_value_error(config_path, "extensions.json")
    except ValueError:
        return (
            config_path,
            FileAction.KEPT,
            "not strict JSON, so removing our entry would drop comments",
        )

    recommendations = existing.get("recommendations")
    if not isinstance(recommendations, list) or EXTENSION_ID not in recommendations:
        return config_path, FileAction.NOT_FOUND, None
    remaining = [r for r in recommendations if r != EXTENSION_ID]

    # Same prune, same justification. `extensions.json` holding an empty
    # recommendations array is a file we created and the user never asked for.
    if remaining:
        existing["recommendations"] = remaining
    else:
        existing.pop("recommendations", None)
    if not existing:
        try:
            config_path.unlink()
        except OSError:
            write_json_config(config_path, existing)
        return config_path, FileAction.REMOVED, None

    write_json_config(config_path, existing)
    return config_path, FileAction.REMOVED, None


def _prune_project_dir(repo_path: Path) -> None:
    """Remove ``.vscode/`` and ``.github/`` once uninstall emptied them, never otherwise.

    ``rmdir`` rather than a recursive delete, so a directory still holding
    anything at all, ours or the user's ``settings.json``, is left exactly as it
    is. The symlink guard is Cursor's: following a junction to delete something
    outside the repo is not a risk worth a tidy directory.
    """
    for directory in (mcp_config_path(repo_path).parent, instructions_path(repo_path).parent):
        if directory.is_symlink() or not directory.is_dir():
            continue
        try:
            directory.rmdir()
        except OSError:
            continue


def detect(repo_path: Path | None = None) -> list[Registration]:
    """Whether the workspace MCP config names repowise.

    Project scope only: VS Code reads the workspace file, and repowise writes
    nothing user-level for it.
    """
    if repo_path is None:
        return []
    config_path = mcp_config_path(repo_path)
    if not config_path.exists():
        return []
    try:
        data = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        # A JSONC workspace file is unparseable here but may well be wired up.
        # Reporting "not configured" would be a guess, so report nothing.
        #
        # ``ValueError`` rather than ``json.JSONDecodeError`` so a file that is
        # not UTF-8 lands here too. It is a ``UnicodeDecodeError``, which is a
        # ``ValueError`` and not a ``JSONDecodeError``, so it used to escape a
        # probe contracted never to raise.
        return []
    servers = data.get("servers")
    if not isinstance(servers, dict) or "repowise" not in servers:
        return []
    return [Registration(method="direct", scope=Scope.PROJECT, config_path=config_path)]


class VSCodeTarget:
    """Descriptor for VS Code. See the module docstring."""

    id = ID
    display_name = DISPLAY_NAME
    docs_url = DOCS_URL
    hook_adapter = IDENTITY.hook_adapter
    session_adapter = IDENTITY.session_adapter
    capture_adapter = IDENTITY.capture_adapter
    methods = METHODS
    project_file_id = PROJECT_FILE_ID
    hosted = HOSTED

    def supports_scope(self, scope: Scope) -> bool:
        """Project scope only — there is no user-level file repowise writes."""
        return scope is Scope.PROJECT

    def is_present(self, repo_path: Path | None = None) -> bool:
        """``code`` on PATH, a user data directory, or a ``.vscode/`` in the repo.

        The repo-local check earns its place: a workspace with ``.vscode/`` in
        it is worth configuring even from a machine where the ``code`` shim was
        never installed, because the file is committed and read by whoever
        opens the repo next. A ``.vscode/`` holding only files repowise writes
        there is repowise's own and does not count.
        """
        if repo_path is not None:
            ours = {mcp_config_path(repo_path).name, extensions_config_path(repo_path).name}
            try:
                names = {e.name for e in (repo_path / ".vscode").iterdir()}
                if not names or names - ours:
                    return True
            except OSError:
                pass
        if IDENTITY.is_installed():
            return True
        home = Path.home()
        return any((home / candidate).is_dir() for candidate in (".vscode", ".vscode-server"))

    def detect(self, repo_path: Path | None = None) -> list[Registration]:
        return detect(repo_path)

    def install(
        self,
        scope: Scope,
        options: object = None,
        *,
        repo_path: Path | None = None,
    ) -> WriteResult:
        result = WriteResult()
        if scope is not Scope.PROJECT:
            return result
        if repo_path is None:
            raise ValueError("project-scope install needs a repo_path")
        hosted_url = options.hosted_url if isinstance(options, InstallOptions) else None
        if hosted_url:
            from ..formats.server_entry import install_hosted

            return install_hosted(
                mcp_config_path(repo_path),
                lambda spec: write_server(repo_path, spec),
                {"type": "http", "url": hosted_url},
            )

        # ``OSError`` alongside ``ValueError`` because the read and the parent
        # ``mkdir`` both live inside these writers, and neither failure is
        # exotic: ``.vscode`` can be a plain file, and a config in a shared
        # checkout can be unreadable. Nothing wraps ``install`` — ``agents
        # add``, ``agents refresh`` and ``doctor --repair`` all call it bare —
        # so an escape aborts the run after other agents' configs have already
        # been written, and prints a traceback instead of the summary naming
        # them.
        try:
            written = write_mcp_config(repo_path)
            result.record(written.path, written.action)
            if written.action in (FileAction.CREATED, FileAction.UPDATED):
                warning = venv_warning(repo_path)
                if warning:
                    result.note(warning)
        except RemoteServerEntryError:
            # Before the broader handler below, which it would otherwise reach
            # as a ``ValueError`` and be described as an unreadable file. It is
            # a perfectly readable file holding a deliberate choice.
            result.record(mcp_config_path(repo_path), FileAction.KEPT, RENAME_HINT)
            result.note(f".vscode/mcp.json left unchanged: {RENAME_HINT}.")
        except (ValueError, OSError):
            result.record(
                mcp_config_path(repo_path),
                FileAction.KEPT,
                "unreadable, or not strict JSON, so rewriting it would lose text",
            )
            result.note(
                ".vscode/mcp.json left unchanged (unreadable, or not valid JSON; it "
                'may contain comments). Add a "repowise" server under "servers" manually.'
            )
        try:
            written = write_extensions_config(repo_path)
            result.record(written.path, written.action)
        except (ValueError, OSError):
            result.record(
                extensions_config_path(repo_path),
                FileAction.KEPT,
                "unreadable, or not strict JSON, so rewriting it would lose text",
            )
            result.note(
                ".vscode/extensions.json left unchanged (unreadable, or not valid JSON; "
                f'it may contain comments). Add "{EXTENSION_ID}" to "recommendations" '
                "manually."
            )
        try:
            written = write_instructions(repo_path)
        except (ValueError, OSError) as exc:
            result.record(instructions_path(repo_path), FileAction.KEPT, f"could not be written ({exc})")
            result.note(f".github/copilot-instructions.md could not be written ({exc}).")
        else:
            reason = None
            if written.action is FileAction.KEPT:
                from ..formats import marker_block
                from ..instructions import DISTILL_MARKER_END, DISTILL_MARKER_START

                state = marker_block.inspect(
                    written.path, DISTILL_MARKER_START, DISTILL_MARKER_END
                ).state
                reason = marker_block.refusal_reason(state)
                result.note(f"{written.path} left unchanged: {reason}.")
            result.record(written.path, written.action, reason)
        return result

    def uninstall(self, scope: Scope, *, repo_path: Path | None = None) -> WriteResult:
        """Remove the server entry, the extension recommendation and our block.

        Every file, because :meth:`install` writes each and
        :meth:`describe_paths` names each. Leaving the recommendation behind
        meant ``agents remove --target=vscode`` still had the editor prompting
        every contributor to install an extension for an integration that was
        just removed — and said nothing about the file it had skipped.
        """
        result = WriteResult()
        if scope is not Scope.PROJECT or repo_path is None:
            return result
        result.record(*_remove_server_entry(mcp_config_path(repo_path)))
        result.record(*_remove_extension_recommendation(extensions_config_path(repo_path)))
        path, action, reason = remove_instructions(repo_path, exclude=ID)
        result.record(path, action, reason)
        if action is FileAction.KEPT:
            result.note(f"{path} kept: {reason}.")
        # Only when something of ours actually went, matching Cursor. Pruning
        # unconditionally deleted a `.vscode/` that happened to be empty and
        # that this uninstall had just reported finding nothing in.
        if any(written.action is FileAction.REMOVED for written in result.files):
            _prune_project_dir(repo_path)
        return result

    def print_config(self, scope: Scope, *, repo_path: Path | None = None) -> str:
        return json.dumps({"servers": {"repowise": server_entry(repo_path or Path.cwd())}}, indent=2)

    def describe_paths(self, scope: Scope, *, repo_path: Path | None = None) -> list[str]:
        if scope is not Scope.PROJECT:
            return []
        repo = repo_path or Path.cwd()
        return [
            str(mcp_config_path(repo)),
            str(extensions_config_path(repo)),
            str(instructions_path(repo)),
        ]

    def server_maps(self, repo_path: Path | None = None) -> list[ServerMap]:
        """The workspace ``.vscode/mcp.json`` (``servers``), the one file repowise writes.

        A user-profile ``mcp.json`` is not read: its location depends on the
        VS Code profile, so a second copy there goes uncounted.
        """
        if repo_path is None:
            return []
        project = mcp_config_path(repo_path)
        return [
            ServerMap(
                project,
                Scope.PROJECT,
                read_servers(project, "servers"),
                remove_command=agents_remove_command(ID, "project"),
            )
        ]

    def doctor(self, repo_path: Path | None = None) -> DoctorReport:
        """Health is repo-scoped, so only a call with *repo_path* can say OK.

        Without a repo path there is nothing user-level to inspect. Reporting
        ``OK`` would be a claim we have not checked, so this reports
        not-installed with the command that would wire it.
        """
        if repo_path is not None and detect(repo_path):
            return DoctorReport(target_id=ID, status=DoctorStatus.OK)
        issue = (
            "VS Code is not wired in this repo."
            if repo_path is not None
            else "VS Code wiring is workspace-local; run this from a repo to check it."
        )
        return DoctorReport(
            target_id=ID,
            status=DoctorStatus.NOT_INSTALLED,
            issues=(issue,),
            fix_command="repowise init",
        )


TARGET = VSCodeTarget()
