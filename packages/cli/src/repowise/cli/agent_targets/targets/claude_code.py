"""Claude Code (and Claude Desktop) as an agent target.

Reaches Full tier through two different routes, which is why the method axis
exists at all:

* **plugin** — the host owns the artifact. It ships MCP, hooks, skills and
  slash commands together, and repowise cannot rewrite it; only ``/plugin
  update`` can. A version skew here is something to *report*, never to repair
  by writing.
* **direct** — repowise owns the files. ``init`` writes the user-scope MCP
  registration into ``~/.claude.json`` (the only place Claude Code reads user
  MCP servers from), the augment hooks into ``~/.claude/settings.json``, and a
  repo-local ``.mcp.json`` when no user-scope entry serves the repo. No skills,
  no commands.

Both routes register ``mcpServers.repowise`` and the same augment hook
commands, and Claude Code merges them without complaint, so a user on both
paths pays two process spawns per matched tool call and carries duplicate tool
schemas. That is a cost problem rather than a correctness one — the emission
dedup in ``augment_cmd`` means the agent still sees one notice — which is
exactly why :meth:`ClaudeCodeTarget.detect` reports every registration it finds
instead of collapsing them into a boolean.

The hook writing itself is *not* reimplemented here. ``editor_integrations.claude_config``
owns the settings.json hook merge and its legacy-matcher migrations, which
encode several years of shape changes; this module names it and calls it.
"""

from __future__ import annotations

import contextlib
import json
from pathlib import Path

from repowise.core.agents import identity

from ..formats.server_entry import (
    LOCAL_NAME,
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

IDENTITY = identity.CLAUDE_CODE
ID = IDENTITY.cli_target_id
DISPLAY_NAME = IDENTITY.display_name
DOCS_URL = "https://docs.claude.com/en/docs/claude-code"

#: Name the plugin registers itself under in the host's plugin manifest.
PLUGIN_KEY = "repowise@repowise"

#: Config key for this agent's managed instruction file, under
#: ``editor_files`` in ``.repowise/config.yaml``. Owned here so the CLI flag
#: mapping can look it up rather than restate it per agent.
PROJECT_FILE_ID = "claude_md"

METHODS = (
    InstallMethod(
        id="plugin",
        provides=frozenset(
            {
                Capability.MCP,
                Capability.HOOKS,
                Capability.SKILLS,
                Capability.COMMANDS,
            }
        ),
        managed_by="host",
        preferred=True,
    ),
    InstallMethod(
        id="direct",
        provides=frozenset({Capability.MCP, Capability.HOOKS, Capability.INSTRUCTIONS}),
        managed_by="repowise",
    ),
)

#: The hosted entry is written at Claude Code's *local* scope: under this repo's
#: key in ``~/.claude.json`` ``projects``, the file ``claude mcp add --scope
#: local`` writes. The hosted URL names one repo, so a user-scope entry would
#: serve it in every project, and ``.mcp.json`` is shared with the team. The
#: install still runs at user scope, because that is the file it edits.
HOSTED = HostedSupport(
    scope=Scope.USER,
    next_step=(
        'Restart Claude Code in this repo, run /mcp, select "{name}" and '
        "authenticate in the browser."
    ),
)

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------


def settings_path() -> Path:
    """The user-level Claude Code settings file."""
    from repowise.cli.editor_integrations.claude_config import _claude_code_settings_path

    return _claude_code_settings_path()


def user_mcp_config_path() -> Path:
    """The file holding Claude Code's user-scope MCP servers (``~/.claude.json``)."""
    from repowise.cli.editor_integrations.claude_config import _claude_code_user_config_path

    return _claude_code_user_config_path()


def desktop_config_path() -> Path | None:
    """Claude Desktop's config file, or None where the platform has none."""
    from repowise.cli.editor_integrations.claude_config import _claude_desktop_config_path

    return _claude_desktop_config_path()


def project_mcp_config_path(repo_path: Path) -> Path:
    """The repo-root ``.mcp.json`` MCP clients discover."""
    return repo_path / ".mcp.json"


def plugin_manifest_path() -> Path:
    """Where the host records which plugins are installed."""
    from repowise.cli.editor_integrations.claude_config import _claude_config_dir

    return _claude_config_dir() / "plugins" / "installed_plugins.json"


# ---------------------------------------------------------------------------
# Writes
# ---------------------------------------------------------------------------


def write_project_mcp_config(repo_path: Path) -> FileWrite:
    """Merge the repowise server into the repo-root ``.mcp.json``.

    Repo-shared and frequently committed, so it keeps the bare ``repowise``
    command whenever that launches (see ``repo_shared_repowise_command``).
    Other servers the user configured are preserved.

    The merge is a *minimal edit* (``merge_json_object_member``): only the
    ``mcpServers.repowise`` value is touched, so unrelated servers and the
    file's own formatting stay byte-identical. Re-rendering the whole document
    from a dict would reformat pre-existing entries (issue #1603).
    """
    from repowise.cli.editor_integrations.claude_config import _stored_repowise_entry
    from repowise.cli.mcp_config import generate_mcp_config

    from ..formats.json_merge import (
        merge_json_object_member,
        write_json_config,
    )
    from ..formats.server_entry import RENAME_HINT, is_remote_entry

    config_path = project_mcp_config_path(repo_path)
    new_entry = generate_mcp_config(repo_path)["mcpServers"]["repowise"]

    stored = _stored_repowise_entry(config_path)
    if stored is not None and is_remote_entry(stored, local_type="stdio"):
        # See ``formats.server_entry``: merging ``command`` and ``args`` into a
        # remote entry leaves one that is neither.
        return FileWrite(path=config_path, action=FileAction.KEPT, reason=RENAME_HINT)

    if config_path.exists():
        # Surgical, minimal-edit write. ``KEPT`` means the file's shape is one we
        # cannot edit safely (``mcpServers`` present but not an object, or the
        # insertion point unresolvable), and it is not a licence to re-render.
        # Re-rendering from a dict would replace the whole document, dropping
        # every other server the user configured: a ``.mcp.json`` holding
        # ``"mcpServers": null`` or ``[]`` is exactly the case ``KEPT`` exists
        # for, and the old fallback here destroyed it instead of reporting it.
        action = merge_json_object_member(
            config_path, "mcpServers", "repowise", new_entry, keep_command=True
        )
    else:
        action = write_json_config(config_path, {"mcpServers": {"repowise": new_entry}})

    if action is FileAction.KEPT:
        return FileWrite(
            path=config_path,
            action=FileAction.KEPT,
            reason=(
                "the existing mcpServers entry is not an object, so adding "
                "repowise would rewrite the file and drop the other servers in "
                "it; make mcpServers an object or add the repowise entry by hand"
            ),
        )

    return FileWrite(path=config_path, action=action)


def _project_key(projects: object, repo_path: Path) -> str:
    """The key Claude Code files *repo_path* under in ``~/.claude.json`` ``projects``.

    The key Claude Code already uses when it has opened this repo, compared as
    paths (keys have been written with either slash on Windows). Otherwise the
    forward-slash absolute path, the spelling current Claude Code writes.
    """
    from repowise.cli._helpers.paths import _same_path

    if isinstance(projects, dict):
        for key in projects:
            if isinstance(key, str) and _same_path(Path(key), repo_path):
                return key
    return repo_path.absolute().as_posix()


def _local_server_loaded(repo_path: Path) -> bool:
    """Whether Claude Code loads a local repowise server in *repo_path* already.

    The plugin, or a ``repowise`` entry that launches a command at user scope
    or in ``.mcp.json``. A hosted entry beside any of them takes the
    ``repowise-hosted`` name, so the two never shadow each other.
    """
    from repowise.cli.editor_integrations.claude_config import (
        _stored_repowise_entry,
        claude_code_plugin_installed,
    )

    from ..formats.server_entry import is_remote_entry

    if claude_code_plugin_installed(repo_path):
        return True
    for path in (user_mcp_config_path(), project_mcp_config_path(repo_path)):
        stored = _stored_repowise_entry(path)
        if stored is not None and not is_remote_entry(stored, local_type="stdio"):
            return True
    return False


def local_scope_servers(repo_path: Path) -> tuple[str, dict]:
    """``(project key, servers)`` of this repo's local scope in ``~/.claude.json``.

    Raises like :func:`~..formats.json_merge.load_json_object` on a file that
    is not strict JSON. ``servers`` is ``{}`` when there are none.
    """
    from repowise.cli.mcp_config import load_existing_config

    config_path = user_mcp_config_path()
    existing = load_existing_config(config_path) if config_path.exists() else {}
    projects = existing.get("projects")
    key = _project_key(projects, repo_path)
    project = projects.get(key) if isinstance(projects, dict) else None
    servers = project.get("mcpServers") if isinstance(project, dict) else None
    return key, servers if isinstance(servers, dict) else {}


def write_local_scope_server(repo_path: Path, spec: ServerSpec) -> tuple[str, FileWrite]:
    """Merge *spec* into this repo's local-scope servers in ``~/.claude.json``.

    A minimal edit, the same one the user-scope entry gets: Claude Code owns
    this file and rewrites it often, so only our one member moves. Raises like
    :func:`~..formats.json_merge.load_json_object` on a file that is not strict
    JSON; ``KEPT`` when a key on the path is not an object.
    """
    from ..formats.json_merge import merge_json_object_member

    config_path = user_mcp_config_path()
    key, servers = local_scope_servers(repo_path)
    name = spec.name_in(
        servers, local_type="stdio", local_elsewhere=_local_server_loaded(repo_path)
    )
    config_path.parent.mkdir(parents=True, exist_ok=True)
    action = merge_json_object_member(
        config_path,
        ("projects", key, "mcpServers"),
        name,
        spec.entry,
        keep_command=False,
    )
    reason = spec.repointed_from(servers.get(name))
    if action is FileAction.KEPT:
        reason = "a key on the projects path is not an object"
    return name, FileWrite(path=config_path, action=action, reason=reason)


def _remove_project_mcp_entry(config_path: Path) -> tuple[Path, FileAction, str | None]:
    """Drop ``mcpServers.repowise`` from the repo-root ``.mcp.json``.

    The file is repo-shared and usually committed, which cuts both ways: other
    contributors' servers must survive, and a stub left behind lands in everyone
    else's diff. So the wrapper goes when it empties and the file goes with it.

    Deleting on an empty parse is sound here only because the parse is strict
    JSON: a file carrying comments raises above and is kept untouched, so
    anything reaching the prune genuinely held nothing but our entry.
    """
    from ..formats.json_merge import load_json_object_or_value_error, write_json_config

    if not config_path.exists():
        return config_path, FileAction.NOT_FOUND, None
    try:
        existing = load_json_object_or_value_error(config_path, ".mcp.json")
    except ValueError:
        return (
            config_path,
            FileAction.KEPT,
            "not strict JSON, so removing our entry would drop comments",
        )

    servers = existing.get("mcpServers")
    if not isinstance(servers, dict) or "repowise" not in servers:
        return config_path, FileAction.NOT_FOUND, None
    servers.pop("repowise")
    if not servers:
        existing.pop("mcpServers", None)
    if not existing:
        try:
            config_path.unlink()
        except OSError:
            write_json_config(config_path, existing)
        return config_path, FileAction.REMOVED, None

    write_json_config(config_path, existing)
    return config_path, FileAction.REMOVED, None


def sync_project_mcp_config(repo_path: Path) -> FileWrite:
    """The ``.mcp.json`` write for ``init`` and ``agents refresh``.

    Skipped when Claude Code already loads a user-scope repowise server here
    (the ``~/.claude.json`` entry or the plugin): the two scopes share the
    ``repowise`` name and Claude Code reports them as conflicting. An entry an
    older release wrote is then retired. Written as before otherwise, so a
    declined or failed user-scope write still leaves the repo connected.
    """
    from repowise.cli.editor_integrations.claude_config import claude_code_user_scope_serves

    if claude_code_user_scope_serves(repo_path):
        return retire_project_mcp_entry(repo_path)
    return write_project_mcp_config(repo_path)


def retire_project_mcp_entry(repo_path: Path) -> FileWrite:
    """Drop the ``.mcp.json`` entry init wrote, when a user-scope entry serves the repo.

    Only our own ``repowise`` key goes, as a minimal edit; other servers and
    the file's formatting stay. The file goes only when nothing else is left.
    A file git tracks is left alone: it is shared, and contributors without
    the user-scope entry rely on it. A file that is not strict JSON, or a
    hand-shaped entry, is left alone too.
    """
    from repowise.cli.editor_integrations.claude_config import (
        _is_our_entry,
        _stored_repowise_entry,
    )
    from repowise.cli.git_exclude import is_tracked

    from ..formats.json_merge import load_json_object_or_value_error, remove_json_object_member

    config_path = project_mcp_config_path(repo_path)
    entry = _stored_repowise_entry(config_path)
    if entry is None:
        return FileWrite(path=config_path, action=FileAction.NOT_FOUND)
    if not _is_our_entry(entry):
        return FileWrite(config_path, FileAction.KEPT, "the repowise entry is hand-shaped")
    if is_tracked(repo_path, config_path.name):
        return FileWrite(
            config_path,
            FileAction.KEPT,
            "tracked in git, so contributors without the user-scope entry rely on it",
        )
    try:
        remove_json_object_member(config_path, "mcpServers", "repowise")
    except (OSError, ValueError) as exc:
        return FileWrite(config_path, FileAction.KEPT, f"could not edit it: {exc}")
    # The entry is gone; failing to drop a now-empty file leaves it in place.
    with contextlib.suppress(OSError, ValueError):
        if load_json_object_or_value_error(config_path, ".mcp.json") == {"mcpServers": {}}:
            config_path.unlink()
    return FileWrite(path=config_path, action=FileAction.REMOVED)


# ---------------------------------------------------------------------------
# Detection
# ---------------------------------------------------------------------------


def _plugin_installs(repo_path: Path | None = None) -> list[dict]:
    """Records the host holds for the enabled repowise plugin, or an empty list.

    Reads the host's own manifest (``installed_plugins.json``, schema version 2:
    a ``plugins`` map from ``"<plugin>@<marketplace>"`` to a list of installs,
    each carrying ``scope``, ``installPath`` and ``version``). Every failure
    mode degrades to "no plugin": a manifest we cannot read is not evidence of
    absence, but treating it as presence would make us report a registration
    that may not exist.

    A plugin the user turned off (``enabledPlugins`` false in settings.json)
    loads nothing, so it has no installs. With *repo_path*, an install pinned
    to a project (its ``projectPath``) counts only for that project.
    """
    manifest = plugin_manifest_path()
    if not manifest.exists():
        return []
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    plugins = data.get("plugins")
    if not isinstance(plugins, dict):
        return []
    installs = plugins.get(PLUGIN_KEY)
    if not isinstance(installs, list):
        return []
    if _plugin_turned_off():
        return []
    return [
        entry
        for entry in installs
        if isinstance(entry, dict) and (repo_path is None or _install_serves(entry, repo_path))
    ]


def _plugin_turned_off() -> bool:
    """Whether settings.json sets the plugin to false in ``enabledPlugins``."""
    import click

    from repowise.cli.mcp_config import load_existing_config

    try:
        enabled = load_existing_config(settings_path()).get("enabledPlugins")
    except click.ClickException:  # absent or unreadable settings: no opt-out
        return False
    return isinstance(enabled, dict) and enabled.get(PLUGIN_KEY) is False


def _install_serves(entry: dict, repo_path: Path) -> bool:
    """Whether a plugin install loads in *repo_path*: user-wide, or pinned to it."""
    from repowise.cli._helpers.paths import _same_path

    pinned = entry.get("projectPath")
    return not isinstance(pinned, str) or not pinned or _same_path(Path(pinned), repo_path)


#: What the host, not repowise, has to run to update the plugin.
PLUGIN_UPDATE_COMMAND = "/plugin update repowise@repowise"
#: And what it has to run to drop the plugin's copy of a double registration.
PLUGIN_UNINSTALL_COMMAND = "/plugin uninstall repowise@repowise"


def plugin_version_skew() -> list[str]:
    """Installed plugin versions that are not this CLI's version, sorted.

    The plugin is the one artifact the CLI cannot rewrite. ``pip install -U
    repowise`` upgrades the MCP server and every command, and leaves the plugin's
    skills and slash commands exactly where they were, so the two drift apart
    silently, and silence is the worst of the available behaviours. Measured on a
    real machine: an 0.16.0 plugin installed months earlier against a 0.41.0 CLI,
    which is why five slash commands the CLI had shipped did not exist in the
    session.

    Reads the host's own manifest through :func:`_plugin_installs` rather than a
    second parser. An entry with no ``version`` is skipped: it cannot be compared,
    and a report the user cannot act on is noise.

    Compared through :func:`release_key`, so ``0.41``, ``0.41.0`` and ``v0.41.0``
    are one release. Spelling drift is not drift, and reporting it produces a row
    no command can ever clear.
    """
    from repowise.cli import __version__

    current = release_key(__version__)
    return sorted(
        {
            str(entry["version"])
            for entry in _plugin_installs()
            if entry.get("version") and not _same_release(str(entry["version"]), current)
        }
    )


def release_key(version: str) -> tuple[int, ...] | None:
    """*version* as a comparable tuple, or None when it is not a plain release.

    Deliberately **not** ``core.upgrade.release.parse_release``, which answers a
    different question. That one exists to decide "is there a newer release", so
    it drops everything after the first non-digit: it reads ``0.41.0rc1`` and
    ``0.41.0.post1`` as plain ``0.41.0``, which is right for an upgrade prompt and
    wrong here: a release candidate is not the release. It also returns None for
    a leading ``v``, which is the single most likely way for a plugin manifest to
    spell a version.

    So: strip one leading ``v``, require every remaining part to be digits, and
    drop trailing zeros so ``0.41`` and ``0.41.0`` land on the same key. Anything
    with a suffix returns None and falls back to exact string comparison, which
    reports it, the conservative direction for a version we cannot reason about.
    """
    text = version.strip()
    if text[:1] in ("v", "V"):
        text = text[1:]
    parts = text.split(".")
    if not text or not all(part.isdigit() for part in parts):
        return None
    numbers = [int(part) for part in parts]
    while numbers and numbers[-1] == 0:
        numbers.pop()
    return tuple(numbers)


def _same_release(version: str, current: tuple[int, ...] | None) -> bool:
    installed = release_key(version)
    if installed is None or current is None:
        from repowise.cli import __version__

        return version == __version__
    return installed == current


def _has_repowise_server(config_path: Path) -> bool:
    try:
        data = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    servers = data.get("mcpServers") if isinstance(data, dict) else None
    return isinstance(servers, dict) and "repowise" in servers


def detect(repo_path: Path | None = None) -> list[Registration]:
    """Every place Claude Code is currently wired to repowise.

    Deliberately a list. A machine carrying both the plugin and a direct
    ``init`` has two MCP registrations for one product, and the only way to
    tell the user that is to have counted them.
    """
    found: list[Registration] = []

    for entry in _plugin_installs(repo_path):
        scope = Scope.USER if entry.get("scope") != "project" else Scope.PROJECT
        found.append(
            Registration(
                method="plugin",
                scope=scope,
                config_path=plugin_manifest_path(),
                version=entry.get("version"),
                detail=entry.get("installPath"),
            )
        )

    # settings.json too: older releases wrote the entry there, and refresh and
    # uninstall must still find it to move or remove it.
    user_config, legacy = user_mcp_config_path(), settings_path()
    if user_config.exists() and _has_repowise_server(user_config):
        found.append(Registration(method="direct", scope=Scope.USER, config_path=user_config))
    if legacy.exists() and _has_repowise_server(legacy):
        found.append(
            Registration(method="direct", scope=Scope.USER, config_path=legacy, detail="legacy")
        )

    desktop = desktop_config_path()
    if desktop is not None and desktop.exists() and _has_repowise_server(desktop):
        found.append(
            Registration(method="direct", scope=Scope.USER, config_path=desktop, detail="desktop"),
        )

    if repo_path is not None:
        project = project_mcp_config_path(repo_path)
        if project.exists() and _has_repowise_server(project):
            found.append(
                Registration(method="direct", scope=Scope.PROJECT, config_path=project),
            )

    return found


def _uninstall_user_mcp_entry(result: WriteResult) -> None:
    """Drop the user-scope entry from ~/.claude.json and record it as that file's own row."""
    from repowise.cli.editor_integrations.claude_config import (
        claude_code_user_config_leftover_reason,
        uninstall_claude_code_mcp_entry,
    )

    removed = uninstall_claude_code_mcp_entry()
    leftover = claude_code_user_config_leftover_reason()
    if leftover is not None:
        result.record(user_mcp_config_path(), FileAction.KEPT, leftover)
    elif removed:
        result.record(user_mcp_config_path(), FileAction.REMOVED)


class ClaudeCodeTarget:
    """Descriptor for Claude Code. See the module docstring."""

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
        return True

    def is_present(self, repo_path: Path | None = None) -> bool:
        """``claude`` on PATH, a ``~/.claude`` Claude Code wrote, or Claude Desktop's folder.

        Claude Code creates ``~/.claude`` on first run and never removes it, so
        its presence is the cheapest honest signal. ``init`` creates that folder
        too, for the hooks in ``settings.json`` (and ``.claude.json`` under
        ``$CLAUDE_CONFIG_DIR``), so a folder holding only those is repowise's
        own and does not count: on a machine with no agent
        it made every later run report Claude Code as installed. Claude Desktop
        is checked separately because it is a different product with the same
        brand and a user can have either.
        """
        from repowise.cli.editor_integrations.claude_config import _claude_config_dir

        if IDENTITY.is_installed():
            return True
        config_dir = _claude_config_dir()
        try:
            ours = {"settings.json", ".claude.json"}
            if any(entry.name not in ours for entry in config_dir.iterdir()):
                return True
        except OSError:
            pass
        desktop = desktop_config_path()
        return desktop is not None and desktop.parent.is_dir()

    def detect(self, repo_path: Path | None = None) -> list[Registration]:
        return detect(repo_path)

    def install(
        self,
        scope: Scope,
        options: object = None,
        *,
        repo_path: Path | None = None,
    ) -> WriteResult:
        """Wire Claude Code up at *scope*.

        The direct method only. The plugin is host-managed by definition, so
        there is nothing here to write for it — when :meth:`detect` finds it,
        the caller is the one that decides whether to skip the direct write.
        """
        from repowise.cli.editor_integrations.claude_config import (
            enable_tool_search_in_claude_code,
            install_claude_code_hooks,
            register_with_claude_code,
            register_with_claude_desktop,
        )

        hosted_url = options.hosted_url if isinstance(options, InstallOptions) else None
        if hosted_url:
            from ..formats.server_entry import install_hosted

            if repo_path is None:
                raise ValueError("the hosted entry needs a repo_path")
            return install_hosted(
                user_mcp_config_path(),
                lambda spec: write_local_scope_server(repo_path, spec),
                {"type": "http", "url": hosted_url},
            )
        result = WriteResult()
        retarget = isinstance(options, InstallOptions) and options.retarget
        if scope is Scope.PROJECT:
            if repo_path is None:
                raise ValueError("project-scope install needs a repo_path")
            # An explicit `agents add` writes the entry it was asked for;
            # `refresh` (and doctor --repair) follow init's rule.
            write = write_project_mcp_config if retarget else sync_project_mcp_config
            written = write(repo_path)
            result.record(written.path, written.action, written.reason)
            return result

        if repo_path is None:
            raise ValueError("user-scope registration needs a repo_path to point at")

        from ..formats.observe import observed_action, read_bytes

        settings = settings_path()
        user_config = user_mcp_config_path()
        desktop_path = desktop_config_path()
        settings_before = read_bytes(settings)
        user_config_before = read_bytes(user_config)
        desktop_before = read_bytes(desktop_path) if desktop_path is not None else None

        register_with_claude_desktop(repo_path, retarget=retarget)
        register_with_claude_code(repo_path, retarget=retarget)
        install_claude_code_hooks()
        enable_tool_search_in_claude_code()

        # One entry per file, not one per call: three of the four calls above
        # write settings.json, and reporting it three times says nothing a
        # reader can act on.
        result.record(settings, observed_action(settings_before, read_bytes(settings)))
        user_config_after = read_bytes(user_config)
        if not (user_config_before is None and user_config_after is None):
            result.record(user_config, observed_action(user_config_before, user_config_after))
        if desktop_path is not None:
            after = read_bytes(desktop_path)
            if not (desktop_before is None and after is None):
                result.record(desktop_path, observed_action(desktop_before, after))
        return result

    def uninstall(self, scope: Scope, *, repo_path: Path | None = None) -> WriteResult:
        """Remove everything the direct install path wrote, and nothing else.

        Three things, where this used to remove one. The rewrite hook, the
        augment hooks and the MCP registration were all written by ``install``
        and all survived ``uninstall``, so removing this target left Claude Code
        launching our server and spawning our hooks for a repo it had just been
        unwired from. At project scope it left ``.mcp.json`` untouched entirely
        and reported ``KEPT`` about a file it had never looked at.

        What stays out of reach is the plugin. ``~/.claude/plugins`` is
        host-owned, documented at the top of this module as ours to read and
        never to write, and only ``/plugin uninstall`` can remove it. The
        caller surfaces that line rather than us writing the manifest.
        """
        from repowise.cli.editor_integrations.claude_config import (
            claude_code_leftover_reason,
            claude_desktop_leftover_reason,
            remove_tool_search_from_claude_code,
            uninstall_claude_code_augment_hooks,
            uninstall_claude_code_distill_allow_rules,
            uninstall_claude_code_rewrite_hook,
            uninstall_claude_code_settings_mcp_entry,
            uninstall_claude_desktop_mcp_entry,
        )

        result = WriteResult()
        if scope is not Scope.USER:
            if repo_path is None:
                raise ValueError("project-scope uninstall needs a repo_path")
            result.record(*_remove_project_mcp_entry(project_mcp_config_path(repo_path)))
            from repowise.cli.editor_integrations.claude_config import (
                claude_code_local_settings_path,
                set_repo_coverage_hook,
                set_repo_health_gate_hook,
            )

            # The coverage re-ingest entries `coverage add` / init / update wrote,
            # and the health-gate entry `hook health-gate install` wrote.
            coverage = set_repo_coverage_hook(repo_path, False)
            if (set_repo_health_gate_hook(repo_path, False) or coverage) is not None:
                result.record(claude_code_local_settings_path(repo_path), FileAction.REMOVED)
            return result

        settings = settings_path()
        # Each returns True only when it changed the file, so the aggregate is a
        # real answer rather than "we tried three things". Not short-circuited:
        # `or` would skip the later removals whenever an earlier one succeeded.
        removed = uninstall_claude_code_rewrite_hook()
        removed = uninstall_claude_code_augment_hooks() or removed
        removed = uninstall_claude_code_distill_allow_rules() or removed
        removed = uninstall_claude_code_settings_mcp_entry() or removed
        tool_search_removed, tool_search_note = remove_tool_search_from_claude_code()
        removed = tool_search_removed or removed
        if tool_search_note is not None:
            result.notes.append(tool_search_note)
        _uninstall_user_mcp_entry(result)
        # The Desktop config too, because `install` writes it and `detect` reads
        # it. Leaving it made a removed Claude Code still look wired, so the
        # next `doctor --repair` reinstalled everything this had just removed.
        #
        # Its own row, with its own probe. Folding its reason into the
        # settings.json row named one file and described another.
        desktop_removed = uninstall_claude_desktop_mcp_entry()
        desktop = desktop_config_path()
        if desktop is not None:
            desktop_leftover = claude_desktop_leftover_reason()
            if desktop_leftover is not None:
                result.record(desktop, FileAction.KEPT, desktop_leftover)
            elif desktop_removed:
                result.record(desktop, FileAction.REMOVED)
        # Deliberately not folded into `removed`. That accumulator feeds the
        # settings.json row below, so once the Desktop config got its own row a
        # Desktop-only removal reported settings.json as `removed` too, over a
        # file that in the common case does not even exist.

        # Asked of the file, not inferred from the three booleans. Each of them
        # returns False for "nothing of ours was here", "could not parse" and
        # "the write failed" alike, and reporting the last two as not-found is a
        # claim that we looked and the file was clean.
        leftover = claude_code_leftover_reason()
        if leftover is not None:
            result.record(settings, FileAction.KEPT, leftover)
        else:
            result.record(settings, FileAction.REMOVED if removed else FileAction.NOT_FOUND)
        return result

    def print_config(self, scope: Scope, *, repo_path: Path | None = None) -> str:
        """The MCP snippet to paste. Touches nothing."""
        from repowise.cli.mcp_config import generate_mcp_config

        target = repo_path or Path.cwd()
        return json.dumps(generate_mcp_config(target), indent=2)

    def describe_paths(self, scope: Scope, *, repo_path: Path | None = None) -> list[str]:
        if scope is Scope.PROJECT:
            from repowise.cli.editor_integrations.claude_config import (
                claude_code_local_settings_path,
            )

            root = repo_path or Path.cwd()
            return [
                str(project_mcp_config_path(root)),
                str(claude_code_local_settings_path(root)),
            ]
        paths = [str(settings_path()), str(user_mcp_config_path())]
        desktop = desktop_config_path()
        if desktop is not None:
            paths.append(str(desktop))
        return paths

    def server_maps(self, repo_path: Path | None = None) -> list[ServerMap]:
        """``~/.claude.json`` (user, and this repo's local scope), ``.mcp.json``, the plugin.

        Not Claude Desktop's config (a separate app) and not ``settings.json``
        (never read for servers). The plugin's servers are namespaced
        ``plugin:repowise:``, which is why it loads beside a direct entry.
        """
        user_config = user_mcp_config_path()
        maps = [
            ServerMap(
                user_config,
                Scope.USER,
                read_servers(user_config, "mcpServers"),
                remove_command=agents_remove_command(ID, "user"),
            )
        ]
        if repo_path is not None:
            try:
                _, local = local_scope_servers(repo_path)
            except Exception:  # not strict JSON: contributes nothing, never raises
                local = {}
            maps.append(ServerMap(user_config, Scope.PROJECT, local))
            project = project_mcp_config_path(repo_path)
            maps.append(
                ServerMap(
                    project,
                    Scope.PROJECT,
                    read_servers(project, "mcpServers"),
                    remove_command=agents_remove_command(ID, "project"),
                )
            )
        for install in _plugin_installs(repo_path):
            path = install.get("installPath")
            servers = read_servers(Path(path) / ".mcp.json", "mcpServers") if path else {}
            # Every plugin release ships the server; an unreadable cache still loads it.
            maps.append(
                ServerMap(
                    plugin_manifest_path(),
                    Scope.USER,
                    servers or {LOCAL_NAME: {"command": "repowise", "args": ["mcp"]}},
                    name_prefix="plugin:repowise:",
                    remove_command=PLUGIN_UNINSTALL_COMMAND,
                )
            )
        return maps

    def doctor(self, repo_path: Path | None = None) -> DoctorReport:
        """Health of the Claude Code wiring, with one command to fix it.

        Reports a stale rewrite-hook matcher explicitly. An entry whose matcher
        names a tool the host has since renamed is installed, parses, and will
        never fire — which is indistinguishable from working unless something
        says so out loud. This is also the surface that keeps the
        ``REPOWISE_SKIP_EDITOR_SETUP`` decision honest: someone who exports that
        var permanently never gets hook migrations, so the staleness has to be
        visible somewhere.
        """
        from repowise.cli.agent_adapters.claude_code import SHELL_TOOL_MATCHER
        from repowise.cli.editor_integrations.claude_config import (
            claude_code_rewrite_hook_matcher,
        )

        from ..formats.json_merge import is_damaged

        # Checked before detection, because detection cannot tell an absent
        # registration from one inside a file it could not parse — and
        # reporting "not installed" for a settings file with a trailing comma
        # sends the user to run an install that refuses for the same reason.
        damaged = [p for p in (settings_path(), user_mcp_config_path()) if is_damaged(p)]
        if damaged:
            return DoctorReport(
                target_id=ID,
                status=DoctorStatus.BROKEN,
                issues=(
                    f"{damaged[0]} is not valid JSON, so Claude Code ignores all of it. "
                    "Fix or remove it, then re-register.",
                ),
                # `add`, not `refresh`. A file this damaged makes detection
                # find nothing, and refresh only touches what it detects — so
                # it would skip this target entirely and report success. Which
                # is exactly why this is not repairable: `--repair` runs that
                # same refresh, so letting it try buys the skip and the false
                # success this comment was written about.
                fix_command="repowise agents add --target=claude-code",
                repairable=False,
            )

        # With the repository: the project ``.mcp.json`` that `repowise init`
        # writes is the registration most often doubled by the plugin.
        registrations = detect(repo_path)
        if not registrations:
            return DoctorReport(
                target_id=ID,
                status=DoctorStatus.NOT_INSTALLED,
                issues=("repowise is not registered with Claude Code.",),
                fix_command="repowise init",
            )

        issues: list[str] = []
        matcher = claude_code_rewrite_hook_matcher()
        # The one issue here that `agents refresh` genuinely rewrites, so it is
        # the one that decides `repairable`. Tracked separately from the issue
        # list because the two questions (what is wrong, and can the repair
        # pass fix it) have different answers per issue.
        matcher_stale = matcher is not None and matcher != SHELL_TOOL_MATCHER
        if matcher_stale:
            issues.append(
                f"The distill rewrite hook matches {matcher!r}, but Claude Code now "
                f"names its shell tools {SHELL_TOOL_MATCHER!r}. The hook is installed "
                "and will never fire."
            )

        # A double registration (plugin beside a direct entry) is the shared
        # check in ``registry.diagnose``, read from :meth:`server_maps`.

        # Reported last and fixed first: an out-of-date plugin ships its own
        # copy of the hooks, so updating it can resolve the matcher issue above
        # as a side effect, where repairing the matcher does nothing for it.
        fix_command = "repowise hook rewrite install"
        skew = plugin_version_skew()
        if skew:
            from repowise.cli import __version__

            versions = ", ".join(skew)
            current = release_key(__version__)
            # Ahead of the CLI is the same drift running the other way, and
            # telling someone to update an already-newer plugin is a dead end.
            # A version we cannot parse falls to the plugin side: an odd string
            # in a plugin manifest is far likelier than an odd CLI version.
            ahead = current is not None and all(
                (key := release_key(version)) is not None and key > current for version in skew
            )
            issues.append(
                f"The Claude Code plugin is at {versions} but this CLI is {__version__}. "
                "Its skills and slash commands are the plugin's, not the CLI's, and "
                "`pip install -U repowise` does not touch them."
            )
            fix_command = "pip install -U repowise" if ahead else PLUGIN_UPDATE_COMMAND

        # Only the stale matcher. The plugin is host-managed, so on its own
        # `--repair` would write global config for a problem it cannot touch
        # and then report success. But a *skewed plugin alongside* a stale
        # matcher must stay repairable: the matcher is still broken, still
        # rewritable, and the first cut of this let the skew suppress its repair.
        repairable = matcher_stale

        if not issues:
            return DoctorReport(target_id=ID, status=DoctorStatus.OK)
        return DoctorReport(
            target_id=ID,
            status=DoctorStatus.STALE,
            issues=tuple(issues),
            fix_command=fix_command,
            repairable=repairable,
        )


TARGET = ClaudeCodeTarget()
