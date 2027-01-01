"""Cursor as an agent target.

Good tier: it names a hook adapter (:mod:`repowise.cli.agent_adapters.cursor`,
the ``preToolUse`` rewrite in ``~/.cursor/hooks.json``, the one user-scope write)
but no transcript adapter, so :func:`derive_tier` cannot place it at Full.

Cursor is **not** a flag on the VS Code target despite the fork lineage. It does
not read ``.vscode/mcp.json``; it reads ``.cursor/mcp.json``, and the two files
disagree about their top-level key (``mcpServers`` against ``servers``). There is
also no provider API for an extension to register a server through, which is what
the VS Code extension uses.

Two host facts this target is built on, both re-checked against Cursor's own
documentation on 2026-08-12 rather than inherited:

* ``.cursor/mcp.json`` keys servers under ``mcpServers`` and **requires** a
  ``type`` field for stdio servers. That last part is the one worth pinning: it
  is the single difference between this file and the repo-shared ``.mcp.json``,
  and the shape most likely to be "simplified" back out.
* ``.cursor/rules/*.mdc`` takes YAML frontmatter, and ``alwaysApply: true`` loads
  the rule in every conversation with ``description`` and ``globs`` ignored. So
  the frontmatter here is one key, matching the host's own minimal example,
  rather than three of which two do nothing.

**The working-directory quirk, and why it costs us nothing.** Cursor launches MCP
subprocesses with a working directory that is not the workspace root, and does
not pass ``rootUri`` in the MCP ``initialize`` call. A server that resolves its
repo from ``cwd`` therefore looks at the wrong tree and reports "not indexed" on
every call. repowise is unaffected only because its registration already carries
the absolute repo path positionally (``repowise mcp <abs-path>``), which the
shared generator has always emitted. That is a load-bearing accident, so
``test_agent_targets`` pins it: if the generator ever drops the positional path,
this target breaks in a way that looks like an indexing bug.

**Project scope only, for MCP.** Cursor does read ``~/.cursor/mcp.json``, but one global
entry can only name one repo, and the workaround for that is a
``${workspaceFolder}`` token repowise cannot verify Cursor expands inside an
argument array. Writing a user-scope entry that silently points every workspace
at one repo is worse than not writing one, and ``print_config`` covers the person
who wants to paste it themselves.
"""

from __future__ import annotations

import contextlib
import json
from pathlib import Path

from repowise.core.agents import identity
from repowise.core.owned_paths import CURSOR_RULES_PREFIX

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

IDENTITY = identity.CURSOR
ID = IDENTITY.cli_target_id
DISPLAY_NAME = IDENTITY.display_name
DOCS_URL = "https://cursor.com/docs/context/mcp"

#: Config key gating this agent's managed rules file.
PROJECT_FILE_ID = "cursor_rules"

METHODS = (
    InstallMethod(
        id="direct",
        provides=frozenset({Capability.MCP, Capability.HOOKS, Capability.INSTRUCTIONS}),
        managed_by="repowise",
        preferred=True,
    ),
)

#: Frontmatter plus the note, written above the managed block when repowise
#: creates the file. One key, because ``alwaysApply: true`` makes the host ignore
#: ``description`` and ``globs``, and a key the host ignores is noise a reader has
#: to evaluate.
#:
#: Paired with ``marker_block.remove(delete_if_only=...)`` so install then
#: uninstall round-trips back to "no file" rather than leaving a stub carrying
#: nothing but our own frontmatter — which would still read as repowise-managed
#: to anyone who opened it. Defined in core, which strips it from a working-tree score.
RULES_PREFIX = CURSOR_RULES_PREFIX

#: The hosted entry lives beside the local one, in the workspace file, so it
#: serves this repo only. Cursor lists a remote server that needs OAuth with a
#: "Needs login" button.
HOSTED = HostedSupport(
    scope=Scope.PROJECT,
    next_step=(
        'Open Cursor Settings > MCP, click "Needs login" next to "{name}" and '
        "approve Repowise in the browser."
    ),
)


def mcp_config_path(repo_path: Path) -> Path:
    return repo_path / ".cursor" / "mcp.json"


def _unreadable_mcp_config(repo_path: Path) -> Path | None:
    """The workspace MCP config when it exists but cannot be read as JSON.

    An empty or whitespace-only file registers nothing, so it is not
    unreadable: the not-wired message is accurate for it. Any other content
    that ``json.loads`` rejects may still carry a registration, so its path
    is returned and the caller reports the registration as unknown.
    """
    config_path = mcp_config_path(repo_path)
    if not config_path.exists():
        return None
    try:
        text = config_path.read_text(encoding="utf-8")
    except (OSError, ValueError):
        return config_path
    if not text.strip():
        return None
    try:
        json.loads(text)
    except ValueError:
        return config_path
    return None


def _not_wired_report(repo_path: Path | None) -> DoctorReport:
    """The row for an agent nobody wired up.

    Same distinction as Codex and OpenCode: an agent never wired up must not be
    reported as merely missing the rewrite hook. A workspace file that exists
    but cannot be parsed may still register repowise, so that case names the
    file and reports the registration as unknown instead of claiming Cursor is
    not wired at all.
    """
    unreadable = _unreadable_mcp_config(repo_path) if repo_path is not None else None
    if unreadable is not None:
        return DoctorReport(
            target_id=ID,
            status=DoctorStatus.NOT_INSTALLED,
            issues=(
                f"{unreadable} could not be read as strict JSON, so "
                "whether repowise is registered in it is unknown. "
                "Repair the file or add the entry with "
                "'repowise agents print-config cursor'.",
            ),
            fix_command="repowise agents print-config cursor",
        )
    return DoctorReport(
        target_id=ID,
        status=DoctorStatus.NOT_INSTALLED,
        issues=(
            "Cursor is not wired at user scope or in this repo."
            if repo_path is not None
            else "Cursor is not wired at user scope; workspace wiring is "
            "repo-local, so run this from a repo to check that half.",
        ),
        fix_command="repowise agents add --target=cursor",
    )


def rules_path(repo_path: Path) -> Path:
    return repo_path / ".cursor" / "rules" / "repowise.mdc"


def server_entry(repo_path: Path) -> dict:
    """The ``.cursor/mcp.json`` server entry.

    Command and args come from the shared generator, so this resolves the same
    server as the committed ``.mcp.json`` on every contributor's checkout. The
    ``type`` field is added because Cursor documents it as required for stdio
    servers; the repo-shared file does not carry one and does not need one.
    """
    from repowise.cli.mcp_config import generate_mcp_config

    entry = generate_mcp_config(repo_path)["mcpServers"]["repowise"]
    return {"type": "stdio", **entry}


def write_server(repo_path: Path, spec: ServerSpec) -> tuple[str, FileWrite]:
    """Merge *spec* (the local server or the hosted one) into ``.cursor/mcp.json``.

    Raises ``ValueError`` when the existing file is not strict JSON, so the
    caller can skip rather than destroy it. Cursor does not document comment
    support here, but the cost of being wrong is asymmetric: declining leaves a
    working config untouched and prints what to add, while rewriting a file we
    misparsed deletes whatever we could not read.

    A local write onto a remote ``repowise`` entry raises
    ``RemoteServerEntryError``; see ``formats.server_entry``.
    """
    from ..formats.server_entry import write_json_servers

    return write_json_servers(
        mcp_config_path(repo_path), "mcpServers", spec, local_type="stdio", keep_command=True
    )


def write_mcp_config(repo_path: Path) -> FileWrite:
    """Merge the local repowise server into ``.cursor/mcp.json``."""
    return write_server(repo_path, ServerSpec(server_entry(repo_path)))[1]


def write_rules_file(repo_path: Path) -> FileWrite:
    """Upsert the managed block into ``.cursor/rules/repowise.mdc``.

    The first caller of the marker-block helper against a file repowise creates
    *outright*, frontmatter and all, rather than one the user already owns. The
    helper covers that with ``new_file_prefix``, so the only thing this adds is
    the directory: ``atomic_write_text`` deliberately creates no parents, and
    ``.cursor/rules/`` will not exist on a machine that has never written a rule.
    """
    from ..formats import marker_block
    from ..instructions import DISTILL_MARKER_END, DISTILL_MARKER_START, DISTILL_SECTION

    config_path = rules_path(repo_path)
    config_path.parent.mkdir(parents=True, exist_ok=True)
    action = marker_block.upsert(
        config_path,
        f"\n{DISTILL_SECTION}\n",
        DISTILL_MARKER_START,
        DISTILL_MARKER_END,
        new_file_prefix=RULES_PREFIX,
    )
    return FileWrite(path=config_path, action=action)


def _remove_server_entry(config_path: Path) -> tuple[Path, FileAction, str | None]:
    """Drop ``mcpServers.repowise``, preserving sibling servers."""
    from ..formats.json_merge import load_json_object_or_value_error, write_json_config

    if not config_path.exists():
        return config_path, FileAction.NOT_FOUND, None
    try:
        existing = load_json_object_or_value_error(config_path, "mcp.json")
    except ValueError:
        # Same reason install declines: rewriting a file we could not parse
        # destroys whatever we failed to read.
        return (
            config_path,
            FileAction.KEPT,
            "not strict JSON, so removing our entry would drop comments",
        )

    servers = existing.get("mcpServers")
    if not isinstance(servers, dict) or "repowise" not in servers:
        return config_path, FileAction.NOT_FOUND, None
    servers.pop("repowise")

    # Drop the wrapper once it is empty, and the file once *it* is empty, so an
    # install followed by an uninstall leaves no trace. A `.cursor/mcp.json`
    # holding `{"mcpServers": {}}` is a file we created, that the user did not
    # ask for, and that still reads as repowise having been here.
    if not servers:
        existing.pop("mcpServers", None)
    if not existing:
        try:
            config_path.unlink()
        except OSError:
            # Suppressing this reported REMOVED for a file still holding our
            # entry, which is a false success on the destructive verb and one
            # a read-only bit is enough to cause. Falling through to the
            # rewrite keeps the loud failure the previous code had, from the
            # same `os.replace` it used.
            write_json_config(config_path, existing)
        return config_path, FileAction.REMOVED, None

    write_json_config(config_path, existing)
    return config_path, FileAction.REMOVED, None


def _remove_rules_file(repo_path: Path) -> tuple[Path, FileAction, str | None]:
    """Strip the managed block, deleting the file if it held nothing else."""
    from ..formats import marker_block
    from ..formats.marker_block import BlockState
    from ..instructions import DISTILL_MARKER_END, DISTILL_MARKER_START

    config_path = rules_path(repo_path)
    if marker_block.remove(
        config_path,
        DISTILL_MARKER_START,
        DISTILL_MARKER_END,
        delete_if_only=RULES_PREFIX,
    ):
        return config_path, FileAction.REMOVED, None

    # ``remove`` returns False for four different reasons, and they do not mean
    # the same thing to a reader of the output. "There was nothing of ours here"
    # is not-found; "there is a file we deliberately did not touch" is kept.
    # Asking ``exists()`` conflates them, because a rules file with none of our
    # markers in it exists and is not ours.
    state = marker_block.inspect(config_path, DISTILL_MARKER_START, DISTILL_MARKER_END).state
    if state in (BlockState.ABSENT_FILE, BlockState.ABSENT):
        return config_path, FileAction.NOT_FOUND, None
    if state is BlockState.PRESENT:
        # Still exactly where it was, so the write failed rather than us
        # declining. This target has no shared-ownership case, so there is no
        # other way to reach PRESENT here.
        return config_path, FileAction.FAILED, marker_block.refusal_reason(state)
    return config_path, FileAction.KEPT, marker_block.refusal_reason(state)


def _rules_refusal_reason(config_path: Path) -> str:
    """Why the rules file was left alone, in the words needed to unpick it."""
    from ..formats import marker_block
    from ..instructions import DISTILL_MARKER_END, DISTILL_MARKER_START

    state = marker_block.inspect(config_path, DISTILL_MARKER_START, DISTILL_MARKER_END).state
    return marker_block.refusal_reason(state)


def _prune_empty_dirs(repo_path: Path) -> None:
    """Remove ``.cursor/rules`` and ``.cursor`` when uninstall emptied them.

    ``write_rules_file`` creates both, so leaving them is the directory-shaped
    version of the stub file ``delete_if_only`` exists to prevent. It also has a
    second-order effect worth naming: :meth:`CursorTarget.is_present` reads
    ``.cursor/`` as evidence the user has Cursor, so our own leftovers would
    keep the agent pre-ticked in every later listing and checklist, for a repo
    it had just been removed from.

    **Only called when uninstall actually removed a file**, which is the part
    that is not optional. "``rmdir`` refuses a non-empty directory, so an empty
    one must be ours" is the same shape of wrong assumption this module keeps
    meeting: a user who made ``.cursor/`` by hand and left it empty would have
    had it deleted by a remove that found nothing of ours to remove.

    The symlink guard is the second half. ``rmdir`` does refuse a non-empty
    *directory*, and a Windows directory junction is not one: it is a reparse
    point, so ``rmdir`` unlinks it happily however full the target is. The
    target survives and the link does not, which is a repo whose ``.cursor``
    stopped resolving.
    """
    for candidate in (rules_path(repo_path).parent, repo_path / ".cursor"):
        if candidate.is_symlink():
            continue
        with contextlib.suppress(OSError):
            candidate.rmdir()


def _install_rewrite_hook(result: WriteResult) -> WriteResult:
    """Merge the rewrite entry into ``~/.cursor/hooks.json``, observed not assumed."""
    from repowise.cli.agent_adapters.cursor import install_cursor_rewrite_hook, user_hooks_path

    from ..formats.observe import observed_action, read_bytes

    hooks_path = user_hooks_path()
    before = read_bytes(hooks_path)
    if install_cursor_rewrite_hook():
        result.record(hooks_path, observed_action(before, read_bytes(hooks_path)))
    else:
        result.record(hooks_path, FileAction.KEPT, "not valid JSON, or could not be written")
        result.note(f"{hooks_path} left unchanged; fix it by hand and re-run.")
    return result


def user_opted_into_capture() -> bool:
    """Whether the user config captures Cursor's edits (``attribution`` block).

    Read from the user layer because the hook file is per user; each repo still
    has to opt in before an edit there is recorded.
    """
    from repowise.core.attribution import load_attribution_settings

    settings = load_attribution_settings(None)
    user = settings.user
    return (
        not settings.do_not_track
        and user.enabled is not False
        and user.capture in ("local", "notes")
        and ID in (user.agents or ())
    )


def _install_capture_hook(result: WriteResult) -> WriteResult:
    """Add the ``afterFileEdit`` capture entry, only for a user who opted in."""
    from repowise.cli.agent_adapters.cursor import install_cursor_capture_hook, user_hooks_path

    from ..formats.observe import observed_action, read_bytes

    if not user_opted_into_capture():
        return result
    hooks_path = user_hooks_path()
    before = read_bytes(hooks_path)
    if install_cursor_capture_hook():
        result.record(hooks_path, observed_action(before, read_bytes(hooks_path)))
    else:
        result.record(hooks_path, FileAction.KEPT, "not valid JSON, or could not be written")
    return result


def cursor_rewrite_hook_present() -> bool:
    """Our entry is registered, or the file is unreadable and still names it."""
    from repowise.cli.agent_adapters.cursor import cursor_rewrite_hook_matcher, user_hooks_path

    from ..formats.json_merge import is_damaged

    if cursor_rewrite_hook_matcher() is not None:
        return True
    path = user_hooks_path()
    try:
        return is_damaged(path) and b"repowise-rewrite" in path.read_bytes()
    except OSError:
        return False


def detect(repo_path: Path | None = None) -> list[Registration]:
    """The user-scope rewrite hook, and whether the workspace MCP config names repowise.

    Returning nothing for an unparseable file is deliberate: it may well be
    wired up, and reporting "not configured" would be a guess.
    """
    from repowise.cli.agent_adapters.cursor import cursor_rewrite_hook_matcher, user_hooks_path

    found: list[Registration] = []
    if cursor_rewrite_hook_matcher() is not None:
        found.append(Registration(method="direct", scope=Scope.USER, config_path=user_hooks_path()))
    if repo_path is None:
        return found
    config_path = mcp_config_path(repo_path)
    if not config_path.exists():
        return found
    try:
        data = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        # ``ValueError`` covers ``json.JSONDecodeError`` and, separately,
        # ``UnicodeDecodeError`` from a file that is not UTF-8. Naming
        # JSONDecodeError alone let the decode failure escape a probe whose
        # whole contract is that it never raises, and detection runs on paths
        # (``resolve_target_flag``) that do not catch for it.
        return found
    servers = data.get("mcpServers")
    if not isinstance(servers, dict) or "repowise" not in servers:
        return found
    found.append(Registration(method="direct", scope=Scope.PROJECT, config_path=config_path))
    return found


class CursorTarget:
    """Descriptor for Cursor. See the module docstring."""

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
        """Both: user scope writes only the rewrite hook. See the module docstring."""
        return True

    def is_present(self, repo_path: Path | None = None) -> bool:
        """A ``.cursor/`` in the repo, the ``cursor`` shim on PATH, or ``~/.cursor``.

        The repo-local check earns its place for the same reason VS Code's does:
        ``.cursor/`` is committed and read by whoever opens the repo next, so a
        workspace carrying one is worth configuring even from a machine where
        the editor was never installed.
        """
        if repo_path is not None and (repo_path / ".cursor").is_dir():
            return True
        if IDENTITY.is_installed():
            return True
        return (Path.home() / ".cursor").is_dir()

    def detect(self, repo_path: Path | None = None) -> list[Registration]:
        return detect(repo_path)

    def install(
        self,
        scope: Scope,
        options: object = None,
        *,
        repo_path: Path | None = None,
    ) -> WriteResult:
        hosted_url = options.hosted_url if isinstance(options, InstallOptions) else None
        if hosted_url:
            from ..formats.server_entry import install_hosted

            if repo_path is None:
                raise ValueError("the hosted entry needs a repo_path")
            return install_hosted(
                mcp_config_path(repo_path),
                lambda spec: write_server(repo_path, spec),
                {"url": hosted_url},
            )
        result = WriteResult()
        if scope is Scope.USER:
            return _install_capture_hook(_install_rewrite_hook(result))
        if repo_path is None:
            raise ValueError("project-scope install needs a repo_path")

        try:
            written = write_mcp_config(repo_path)
            result.record(written.path, written.action)
        except RemoteServerEntryError:
            result.record(mcp_config_path(repo_path), FileAction.KEPT, RENAME_HINT)
            result.note(f".cursor/mcp.json left unchanged: {RENAME_HINT}.")
        # ``OSError`` alongside ``ValueError`` because the read and the parent
        # ``mkdir`` both live in there, and neither is exotic: ``.cursor`` can be
        # a plain file, and a config in a shared checkout can be unreadable.
        # Nothing wraps ``install`` — ``agents add``, ``agents refresh`` and
        # ``doctor --repair`` all call it bare — so an escape here aborts the run
        # after other agents' configs have already been written, and prints a
        # traceback instead of the summary that would have said so.
        except (ValueError, OSError) as exc:
            result.record(
                mcp_config_path(repo_path), FileAction.KEPT, f"could not be rewritten ({exc})"
            )
            # The reason is carried rather than asserted. This guard is wide
            # enough to catch things that are not a bad config file at all: the
            # generated entry is built inside the guarded call, so an OSError
            # resolving the repo path lands here too, and a note that flatly
            # says "not valid JSON" would send the user to inspect a file that
            # is fine.
            result.note(
                f".cursor/mcp.json left unchanged ({exc}). Add a "
                '"repowise" server under "mcpServers" manually.'
            )

        try:
            written = write_rules_file(repo_path)
            result.record(
                written.path,
                written.action,
                _rules_refusal_reason(written.path) if written.action is FileAction.KEPT else None,
            )
            if written.action is FileAction.KEPT:
                # The helper refuses an orphaned or duplicated marker pair rather
                # than guessing at a repair that could swallow the user's text,
                # so say which file needs unpicking instead of reporting a write.
                result.note(
                    f"{rules_path(repo_path).name} left unchanged: its Repowise markers are "
                    "unpaired or duplicated, or the file could not be read. Fix it by "
                    "hand and re-run."
                )
        except (OSError, ValueError):
            result.record(rules_path(repo_path), FileAction.KEPT, "could not be written")
            result.note(".cursor/rules/repowise.mdc could not be written.")

        return result

    def uninstall(self, scope: Scope, *, repo_path: Path | None = None) -> WriteResult:
        """Remove what install wrote at *scope*: the hook, or the server entry and rules."""
        result = WriteResult()
        if scope is Scope.USER:
            from repowise.cli.agent_adapters.cursor import (
                uninstall_cursor_capture_hook,
                uninstall_cursor_rewrite_hook,
                user_hooks_path,
            )

            uninstall_cursor_capture_hook()
            removed = uninstall_cursor_rewrite_hook()
            # Asked of the file, not the boolean, which is also False for "could
            # not parse" and "write failed".
            if cursor_rewrite_hook_present():
                result.record(user_hooks_path(), FileAction.KEPT, "our rewrite hook is still there")
            else:
                result.record(
                    user_hooks_path(), FileAction.REMOVED if removed else FileAction.NOT_FOUND
                )
            return result
        if repo_path is None:
            return result
        result.record(*_remove_server_entry(mcp_config_path(repo_path)))
        result.record(*_remove_rules_file(repo_path))
        if any(written.action is FileAction.REMOVED for written in result.files):
            _prune_empty_dirs(repo_path)
        return result

    def print_config(self, scope: Scope, *, repo_path: Path | None = None) -> str:
        return json.dumps(
            {"mcpServers": {"repowise": server_entry(repo_path or Path.cwd())}}, indent=2
        )

    def describe_paths(self, scope: Scope, *, repo_path: Path | None = None) -> list[str]:
        if scope is Scope.USER:
            from repowise.cli.agent_adapters.cursor import user_hooks_path

            return [str(user_hooks_path())]
        repo = repo_path or Path.cwd()
        return [str(mcp_config_path(repo)), str(rules_path(repo))]

    def server_maps(self, repo_path: Path | None = None) -> list[ServerMap]:
        """``~/.cursor/mcp.json`` (never written here, still loaded) and the workspace's."""
        user = Path.home() / ".cursor" / "mcp.json"
        maps = [ServerMap(user, Scope.USER, read_servers(user, "mcpServers"))]
        if repo_path is not None:
            project = mcp_config_path(repo_path)
            maps.append(
                ServerMap(
                    project,
                    Scope.PROJECT,
                    read_servers(project, "mcpServers"),
                    remove_command=agents_remove_command(ID, "project"),
                )
            )
        return maps

    def doctor(self, repo_path: Path | None = None) -> DoctorReport:
        """Health of the one user-level surface, the rewrite hook.

        The MCP config and rules file are workspace-local, so they are not
        judged here.
        """
        from repowise.cli.agent_adapters.cursor import cursor_rewrite_hook_matcher, user_hooks_path

        from ..formats.json_merge import is_damaged

        hooks = user_hooks_path()
        fix = "repowise agents add --target=cursor --scope=user"
        if is_damaged(hooks):
            return DoctorReport(
                target_id=ID,
                status=DoctorStatus.BROKEN,
                issues=(f"{hooks} is not valid JSON, so Cursor loads none of its hooks.",),
                fix_command=fix,
                repairable=False,
            )
        if cursor_rewrite_hook_matcher() is None:
            if not detect(repo_path):
                return _not_wired_report(repo_path)
            return DoctorReport(
                target_id=ID,
                status=DoctorStatus.NOT_INSTALLED,
                issues=("The distill rewrite hook is not installed for Cursor.",),
                fix_command=fix,
            )
        return DoctorReport(target_id=ID, status=DoctorStatus.OK)


TARGET = CursorTarget()
