"""``repowise plugins``: list loaded plugins, the catalog's available ones and each seam's
implementation; ``add`` installs one from the catalog; ``check`` runs the seam contracts;
``new`` writes a plugin package."""

from __future__ import annotations

import importlib
import logging
import os
from dataclasses import asdict
from pathlib import Path

import click

from repowise.cli.output import emit_json, emit_refusal, format_option, notice_console

#: Modules that define a seam or register its built-in implementations. A seam
#: is only listed once its module is imported; a guard test keeps this complete.
BUILTIN_SEAM_MODULES = (
    "repowise.core.changes.outcomes",
    "repowise.core.changes.source",
    "repowise.core.events.sinks",
    "repowise.core.evidence.profile_formats",
    "repowise.core.evidence.sources",
    "repowise.core.ingestion.document_extractors",
    "repowise.core.issues.sources",
    "repowise.core.inventory.advisories",
    "repowise.core.ownership.directory",
    "repowise.core.pipeline.index_persistence",
    "repowise.core.report.first_look.sections",
    "repowise.core.report.remediation.seams",
    "repowise.core.report.sections",
    "repowise.core.report.render",
    "repowise.core.suspects",
    "repowise.server.auth",
    "repowise.server.chat_session",
    "repowise.server.chat_views",
    "repowise.server.chat_datasets",
)


def _import_builtin_seams() -> None:
    for name in BUILTIN_SEAM_MODULES:
        try:
            module = importlib.import_module(name)
            if name == "repowise.server.chat_datasets":
                module.dataset_names()  # imports the built-in dataset families
        except ModuleNotFoundError as exc:
            # Only a missing third-party package (server extras not installed)
            # leaves a seam unlisted; a broken repowise import must surface.
            missing = exc.name or ""
            if missing == "repowise" or missing.startswith("repowise."):
                raise


def _applied_here() -> dict[tuple[str, str], str] | None:
    """Applied storage revisions in the store here, read without creating it; None without one."""
    from sqlalchemy.exc import SQLAlchemyError

    from repowise.cli.helpers import get_db_url_for_repo, run_async
    from repowise.core.persistence.database import create_engine, has_db_store
    from repowise.core.registry.storage_migrations import applied_revisions

    root = Path.cwd()
    if not has_db_store(root):
        return None

    async def read() -> dict[tuple[str, str], str]:
        engine = create_engine(get_db_url_for_repo(root))
        try:
            async with engine.connect() as conn:
                return await applied_revisions(conn)
        finally:
            await engine.dispose()

    try:
        return run_async(read())
    except (SQLAlchemyError, OSError):
        return None


def _plugin_rows(records: list) -> list[dict]:
    """Each record as a dict, with its storage revisions applied and pending here."""
    from repowise.core.registry.storage_migrations import storage_migrations

    revisions = storage_migrations.revisions()
    found = _applied_here() if revisions else None
    rows = []
    for record in records:
        row = asdict(record)
        applied, pending, changed = [], [], []
        for m in revisions:
            if storage_migrations.owner(m.namespace) is not record:
                continue
            key = f"{m.namespace}:{m.revision}"
            recorded = (found or {}).get((m.namespace, m.revision))
            if recorded is None:
                pending.append(key)
            elif recorded == m.checksum:
                applied.append(key)
            else:
                changed.append(key)
        row["storage"] = {"applied": applied, "pending": pending}
        loaded = row["status"] == "loaded"
        if loaded and changed:  # every open of this store raises
            row["status"] = "failed"
            row["error"] = f"storage revision {changed[0]} changed after it was applied here"
        elif loaded and pending and found is not None:  # with no store, nothing is unready
            row["status"] = "pending"
            row["error"] = f"storage revision {pending[0]} not applied to this store"
        rows.append(row)
    return rows


def _settings_state(rows: list[dict], config: dict, environ: dict[str, str]) -> None:
    """Add ``configured``, ``missing``, ``settings`` and ``next_command`` to each row.

    ``missing`` is each unset required setting and its fix; ``settings`` is
    every setting the plugin declares with whether it has a value, never the
    value. A plugin with no settings is configured.
    """
    from repowise.core.settings import get
    from repowise.core.settings.plugins import fix_command, is_set, source_values
    from repowise.core.settings.resolve import resolve

    for row in rows:
        keys = [entry.split(":", 1)[1] for entry in row["seams"] if entry.startswith("setting:")]
        declared = [get(k) for k in keys]
        _plain, _secrets, missing = source_values(declared, config, environ)
        row["configured"] = not missing
        row["missing"] = [{"key": s.key, "fix": fix_command(s)} for s in missing]
        row["settings"] = [
            {
                "key": s.key,
                "env": s.env.name if s.env else None,
                "secret": s.secret,
                "set": is_set(resolve(s, config, environ=environ).value),
            }
            for s in declared
        ]
        if row["status"] == "failed":
            row["next_command"] = "repowise plugins check"
        else:
            row["next_command"] = row["missing"][0]["fix"] if missing else None


def _add_metadata(rows: list[dict]) -> None:
    """Each entry-point plugin's installed ``version`` and its package ``description``."""
    from repowise.core.registry.plugins import plugin_distributions

    dists = plugin_distributions()
    for row in rows:
        dist = dists.get(row["name"]) if row["source"] == "entry point" else None
        row["version"] = dist.version if dist is not None else None
        row["description"] = (dist.metadata.get("Summary") or None) if dist is not None else None


def _last_sync(entry: object) -> dict | None:
    """A source's ledger entry as ``{at, state, stored_at, batches, message}``."""
    if not isinstance(entry, dict) or not entry.get("last_run_at"):
        return None
    return {
        "at": entry.get("last_run_at"),
        "state": entry.get("last_state"),
        "stored_at": entry.get("last_stored_at"),
        "batches": entry.get("last_batches"),
        "message": entry.get("last_message"),
    }


def _source_rows(rows: list[dict], config: dict, environ: dict[str, str]) -> list[dict]:
    """Every source on a fetching seam, with its plugin and how its last sync ended.

    ``plugin`` is ``None`` for a source built into repowise.
    """
    from repowise.core.source_sync import ledger_entry, not_configured, plan_sources, sync_command

    root = Path.cwd()
    owner = {seam: r["name"] for r in rows for seam in r["seams"]}
    out = []
    for p in plan_sources(config, environ, root=root):
        refusal = None if p.configured else not_configured(p)
        out.append(
            {
                "source": p.name,
                "seam": p.seam.name,
                "plugin": owner.get(f"{p.seam.name}:{p.name}"),
                "configured": p.configured,
                "message": refusal["message"] if refusal else None,
                "next_command": refusal["next_command"] if refusal else sync_command(p.name),
                "last_sync": _last_sync(ledger_entry(root, p) or None),
            }
        )
    return out


def _sources_or_none(rows: list[dict], config: dict, environ: dict[str, str]) -> list[dict]:
    """:func:`_source_rows`, or none when a source breaks the listing; the plugins still list."""
    try:
        return _source_rows(rows, config, environ)
    except Exception as exc:  # a broken source must not hide every plugin
        logging.getLogger("repowise.plugins").warning("sources not listed: %s", type(exc).__name__)
        return []


def _signals_here(root: Path) -> tuple[dict, bool]:
    """The catalog's signals for the repository at *root*, and whether an error run
    is stored, read from its store without creating one; none without a store."""
    from sqlalchemy.exc import SQLAlchemyError

    from repowise.cli.helpers import get_db_url_for_repo, run_async
    from repowise.core.persistence.database import create_engine, has_db_store

    if not has_db_store(root):
        return {}, False

    async def read() -> tuple[dict, bool]:
        from repowise.core.evidence.runtime_setup import errors_stored
        from repowise.core.persistence import create_session_factory, get_session
        from repowise.core.persistence.crud import get_repository_by_path
        from repowise.core.plugins.catalog import load_signals

        engine = create_engine(get_db_url_for_repo(root))
        try:
            async with get_session(create_session_factory(engine)) as session:
                repo = await get_repository_by_path(session, str(root))
                if repo is None:
                    return {}, False
                signals = await load_signals(session, repo.id, root)
                return signals, await errors_stored(session, repo.id)
        finally:
            await engine.dispose()

    try:
        return run_async(read())
    except (SQLAlchemyError, OSError):
        return {}, False


def _available_row(row) -> dict:
    """A catalog row as ``repowise plugins --format json`` lists it under ``available``."""
    item, signal = row.entry, row.signal
    return {
        "id": item.id,
        "title": item.title,
        "package": item.package,
        "unlocks": item.unlocks,
        "state": row.state,
        "signal": {"detector": signal.detector, "evidence": signal.evidence} if signal else None,
        "missing": list(row.missing),
        "next_command": row.next_command,
        "verify": item.verify,
        "docs": item.docs,
        "mark": item.mark,
    }


def _available(root: Path, environ: dict[str, str]) -> list[dict]:
    """Every catalog entry and its first step left here, suggested ones first; none when
    the config or a source breaks the catalog, so the plugins still list."""
    from repowise.core.plugins.catalog import catalog_rows

    try:
        signals, errors_stored = _signals_here(root)
    except Exception as exc:  # a store it cannot read: list the catalog with no reasons
        logging.getLogger("repowise.plugins").warning("signals not read: %s", type(exc).__name__)
        signals, errors_stored = {}, False
    try:
        rows = catalog_rows(root, signals=signals, environ=environ, errors_stored=errors_stored)
    except Exception as exc:  # an unreadable config or a broken source
        logging.getLogger("repowise.plugins").warning("catalog not listed: %s", type(exc).__name__)
        return []
    return [_available_row(r) for r in rows]


def plugins_report() -> dict:
    """What ``repowise plugins --format json`` prints, for the repository in the current directory."""
    from repowise.core.ingestion.document_extractors import document_extractor_claims
    from repowise.core.registry.plugins import PLUGIN_API_VERSION, load_plugins, seams
    from repowise.core.repo_config import RepoConfigError, load_repo_config

    _import_builtin_seams()
    rows = _plugin_rows(load_plugins())
    from repowise.cli.ui import repo_environ

    try:
        config = load_repo_config(Path.cwd())
    except RepoConfigError:
        config = {}
    try:
        # The repo's own .env too, as `repowise sources sync` reads it.
        environ = repo_environ(Path.cwd())
    except RepoConfigError:
        environ = dict(os.environ)
    _add_metadata(rows)
    _settings_state(rows, config, environ)
    return {
        "api_version": PLUGIN_API_VERSION,
        "plugins": rows,
        "sources": _sources_or_none(rows, config, environ),
        "available": _available(Path.cwd(), environ),
        "seams": {
            name: {"default": registry.default, "implementations": registry.names}
            for name, registry in sorted(seams().items())
        },
        "document_extractors": document_extractor_claims(),
    }


@click.group("plugins", invoke_without_command=True)
@click.option(
    "--seams",
    "show_seams",
    is_flag=True,
    help="Also list each seam's implementations, each plugin's registrations and the "
    "document extractors.",
)
@format_option()
@click.pass_context
def plugins_command(ctx: click.Context, show_seams: bool, fmt: str) -> None:
    """List loaded plugins, their sources and the catalog of plugins to add.

    --seams adds the implementation each seam uses, and --format json always holds it.
    """
    if ctx.invoked_subcommand is None:
        _list_plugins(fmt, show_seams=show_seams)


def _list_plugins(fmt: str, *, show_seams: bool = False) -> None:
    from repowise.cli.helpers import console
    from repowise.core.registry.plugins import ENTRY_POINT_GROUP, ENV_VAR

    report = plugins_report()
    if fmt == "json":
        emit_json(report)
        return

    console.print(f"plugin API version {report['api_version']}")
    if not report["plugins"]:
        console.print(
            "No plugins loaded. Add one from the catalog below with "
            "[bold]repowise plugins add <id>[/bold], or build your own: a package with a "
            f"[bold]{ENTRY_POINT_GROUP}[/bold] entry point, or modules listed in "
            f"[bold]{ENV_VAR}[/bold]."
        )
    for r in report["plugins"]:
        _print_plugin_row(r, show_seams=show_seams)
    # A never-synced source whose catalog row names the same next step is said once, there.
    catalog_next = {r["id"]: r["next_command"] for r in report["available"]}
    for src in report["sources"]:
        said = src["source"] in catalog_next and catalog_next[src["source"]] == src["next_command"]
        if src["last_sync"] or not said:
            _print_source_row(src)
    _print_available(report["available"])
    _print_seams(report, show_seams=show_seams)


def _print_seams(report: dict, *, show_seams: bool) -> None:
    """Each seam's implementations and the document extractors, else one line counting the seams."""
    from rich.markup import escape

    from repowise.cli.helpers import console

    if not show_seams:
        console.print(
            f"[dim]{len(report['seams'])} seams: "
            "repowise plugins --seams lists each one's implementations.[/dim]"
        )
        return
    for name, row in report["seams"].items():
        others = ", ".join(row["implementations"])
        console.print(
            f"seam [bold]{escape(name)}[/bold]: {escape(str(row['default']))}  ({escape(others)})"
        )
    for extension, name in sorted(report["document_extractors"].items()):
        console.print(f"document extractor [bold]{escape(extension)}[/bold]: {escape(name)}")


#: Each catalog state as the listing says it.
_STATE_WORDS = {
    "not_installed": "not installed",
    "not_loaded": "installed, did not load",
    "needs_settings": "needs settings",
    "not_applicable": "nothing to read here",
    "not_synced": "ready, never synced",
    "synced": "connected",
}


def _print_available(rows: list[dict]) -> None:
    """The catalog: per entry its reason here, its state and next command, then what it gives."""
    from rich.markup import escape

    from repowise.cli.helpers import console

    if not rows:
        return
    first = " (suggested for this repository first)" if rows[0]["signal"] else ""
    console.print(f"[bold]Available[/bold]{first}:")
    for r in rows:
        why = f" (suggested: {escape(r['signal']['evidence'])})" if r["signal"] else ""
        state = _STATE_WORDS.get(r["state"], r["state"])
        nxt = f". Next: [cyan]{escape(r['next_command'])}[/cyan]" if r["next_command"] else ""
        console.print(f"  [bold]{escape(r['title'])}[/bold]{why}: {escape(state)}{nxt}")
        console.print(f"    [dim]{escape(r['unlocks'])}[/dim]")


def _print_source_row(src: dict) -> None:
    from rich.markup import escape

    from repowise.cli.helpers import console

    last = src["last_sync"]
    when = f"last sync {last['state']} at {last['at']}" if last else "never synced"
    console.print(
        f"source [bold]{escape(src['source'])}[/bold] ({escape(src['seam'])}): {escape(when)}. "
        f"Next: [cyan]{escape(src['next_command'])}[/cyan]"
    )


def _print_plugin_row(r: dict, *, show_seams: bool = False) -> None:
    from rich.markup import escape

    from repowise.cli.helpers import console

    colors = {"loaded": "green", "failed": "red", "skipped": "yellow", "pending": "yellow"}
    color = colors.get(r["status"], "red")
    status = f"[{color}]{r['status']}[/{color}]"
    if r["error"]:
        status += f": {escape(r['error'])}"
    console.print(
        f"[bold]{escape(r['name'])}[/bold]  {r['source']}  {escape(r['target'])}  {status}"
    )
    if r.get("description"):
        console.print(f"  [dim]{escape(r['description'])}[/dim]")
    if show_seams and r["seams"]:
        console.print(f"  registered: {escape(', '.join(r['seams']))}")
    for m in r.get("missing", ()):
        console.print(
            f"  [yellow]not configured[/yellow]: {escape(m['key'])} is not set. "
            f"Next: [cyan]{escape(m['fix'])}[/cyan]"
        )
    if r["storage"]["applied"] or r["storage"]["pending"]:
        applied = ", ".join(r["storage"]["applied"]) or "none"
        pending = ", ".join(r["storage"]["pending"]) or "none"
        console.print(escape(f"  storage: applied {applied}; pending {pending}"))


@plugins_command.command("add")
@click.argument("plugin_id", metavar="ID")
@click.option("--yes", "-y", is_flag=True, help="Install without asking first.")
@format_option()
def add_command(plugin_id: str, yes: bool, fmt: str) -> None:
    """Install the catalog plugin ID where repowise runs, then say what is left to connect it.

    ID is one `repowise plugins` lists under Available, such as sentry or
    postgres. The installer follows how repowise was installed (uv tool, pipx,
    a virtualenv, conda). It asks before installing unless --yes, and
    `--format json` without --yes prints the plan and installs nothing. When it
    cannot install here (a source checkout, a system Python) it prints the
    command for a person to run and exits 3.
    """
    from repowise.core import extras
    from repowise.core.plugins.catalog import entry
    from repowise.core.registry.plugins import plugin_distributions

    item = entry(plugin_id.removeprefix("repowise-"))
    if item is None:
        _refuse_unknown_plugin(plugin_id, fmt)
        return
    if item.package is None:
        _report_added(item, "built_in", fmt)
        return
    dist = plugin_distributions().get(item.id)
    if dist is not None and extras.is_distribution(dist, item.package):
        _report_added(item, "already_installed", fmt, version=dist.version)
        return
    plan = extras.plan_plugin(item.package)
    if not plan.runnable:
        _hand_over(item, plan, fmt)
    if not yes and not _confirmed(item, plan, fmt):
        return
    version = _install_plugin(item, plan, fmt)
    _record_added(item, "installed")
    _report_added(item, "installed", fmt, version=version, plan=plan)


def _record_added(item, status: str) -> None:
    """Where an install ends, once per plugin: ``installed``, ``failed`` or ``declined``."""
    from repowise.cli.platform.telemetry import record_plugin_added

    record_plugin_added(item.id, status)


def _refuse_unknown_plugin(plugin_id: str, fmt: str) -> None:
    from repowise.core.plugins.catalog import CATALOG

    known = [item.id for item in CATALOG]
    emit_refusal(
        "unknown_plugin",
        f"No plugin named {plugin_id} is in the catalog.",
        fmt,
        remedy=f"Add one of: {', '.join(known)}. `repowise plugins` says what each one gives.",
        known=known,
        next_command="repowise plugins",
    )


def _plan_payload(item, plan) -> dict:
    payload = {"plugin": item.id, "package": item.package, "method": plan.method}
    if plan.first:
        payload["first_command"] = plan.first
    payload["command"] = plan.command
    if plan.keep:
        payload["keep_command"] = plan.keep
    return payload


def _hand_over(item, plan, fmt: str) -> None:
    """Print the command for a person to run, and exit with the needs-human code."""
    from rich.markup import escape

    from repowise.cli.errors import failed_exit
    from repowise.cli.exit_codes import EXIT_NEEDS_HUMAN

    why = f"repowise does not install {item.package} here, since {plan.reason}."
    if fmt == "json":
        emit_json({"status": "needs_human", **_plan_payload(item, plan), "why": why})
    else:
        notices = notice_console(fmt)
        notices.print(f"[yellow]{escape(why)}[/yellow] Run it yourself:")
        for line in (plan.first, plan.command):
            if line:
                notices.print(f"  [bold]{escape(line)}[/bold]")
        notices.print(
            f"[dim]Then run repowise plugins add {escape(item.id)} again for the steps left.[/dim]"
        )
    raise failed_exit("needs_human", EXIT_NEEDS_HUMAN)


def _confirmed(item, plan, fmt: str) -> bool:
    """Whether to install now: asks in a terminal; elsewhere prints the plan and says no."""
    from rich.markup import escape

    from repowise.cli.helpers import console

    again = f"repowise plugins add {item.id} --yes"
    if fmt == "json":
        emit_json({"status": "plan", **_plan_payload(item, plan), "next_command": again})
        return False
    if not _interactive():
        console.print(f"Installs {escape(item.package)} with: [bold]{escape(plan.command)}[/bold]")
        console.print(f"Next: [cyan]{escape(again)}[/cyan]")
        return False
    if click.confirm(f"Install {item.package} with `{plan.command}`?", default=True):
        return True
    _record_added(item, "declined")
    console.print(f"Not installed. Later: [cyan]{escape(again)}[/cyan]")
    return False


def _interactive() -> bool:
    from repowise.cli._stdio import stdin_is_console

    return stdin_is_console()


def _install_plugin(item, plan, fmt: str) -> str:
    """Run *plan* and return the installed version; refuses with the reason when it fails."""
    from contextlib import nullcontext

    from repowise.cli.helpers import console
    from repowise.core import extras

    spinner = nullcontext() if fmt == "json" else console.status(f"Installing {item.package}...")
    try:
        with spinner:
            return extras.install_plugin(item.id, item.package, plan=plan)
    except extras.ExtraInstallError as exc:
        _record_added(item, "failed")
        emit_refusal(
            "install_failed",
            str(exc),
            fmt,
            remedy=f"Fix what it says, or run it yourself: {plan.command}",
            **_plan_payload(item, plan),
        )
        raise AssertionError("unreachable") from None


def _catalog_row(item):
    """*item*'s catalog row for the repository here; None when the config or a source breaks it."""
    from repowise.cli.ui import repo_environ
    from repowise.core.plugins.catalog import catalog_rows

    root = Path.cwd()
    try:
        rows = catalog_rows(root, signals={}, environ=repo_environ(root))
    except Exception as exc:  # an unreadable config or a broken source
        logging.getLogger("repowise.plugins").warning("catalog not read: %s", type(exc).__name__)
        return None
    return next((r for r in rows if r.entry.id == item.id), None)


def _report_added(item, status: str, fmt: str, *, version: str | None = None, plan=None) -> None:
    """The outcome and the steps left: settings, the verify command, the MCP restart."""
    row = _catalog_row(item)
    if status == "installed" and row is not None and row.state == "not_installed":
        # Plugins loaded in this process before the install: its row cannot see
        # the new one, and the verify command, a new process, names what is left.
        row = None
    payload = {
        "status": status,
        "plugin": item.id,
        "package": item.package,
        "version": version,
        "unlocks": item.unlocks,
        "state": row.state if row else None,
        "missing": list(row.missing) if row else [],
        "next_command": row.next_command if row else item.verify,
        "verify": item.verify,
        "docs": item.docs,
        # A running MCP server read its plugins when it started.
        "restart_mcp": item.package is not None,
    }
    if plan is not None:
        payload.update(_plan_payload(item, plan))
    if fmt == "json":
        emit_json(payload)
        return
    _print_added(item, payload)


def _print_added(item, payload: dict) -> None:
    from rich.markup import escape

    from repowise.cli.helpers import console
    from repowise.cli.ui.brand import OK

    status = payload["status"]
    if status == "built_in":
        console.print(f"{escape(item.title)} is built into repowise, nothing to install.")
    else:
        done = "installed" if status == "installed" else "is already installed"
        console.print(
            f"[{OK}]✓[/] {escape(item.package)} {escape(payload['version'] or '')} {done}."
        )
    console.print(f"  {escape(item.unlocks)}")
    if payload.get("keep_command"):
        keep = escape(payload["keep_command"])
        console.print(f"  [dim]To keep it across uv tool upgrades: {keep}[/dim]")
    elif payload.get("method") == "uv tool":
        console.print(
            f"  [dim]To keep it across uv tool upgrades, add --with {escape(item.package)} "
            "to the uv tool install line repowise was installed with.[/dim]"
        )
    _print_steps(item, payload)


def _print_steps(item, payload: dict) -> None:
    from rich.markup import escape

    from repowise.cli.helpers import console

    for m in payload["missing"]:
        console.print(f"  Set {escape(m['key'])}: [cyan]{escape(m['fix'])}[/cyan]")
    nxt = payload["next_command"]
    if payload["state"] == "not_loaded":
        console.print("  It did not load. [cyan]repowise plugins[/cyan] says why.")
    elif not payload["missing"] and nxt and nxt != item.verify:
        console.print(f"  Next: [cyan]{escape(nxt)}[/cyan]")
    if payload["state"] == "synced":
        console.print(f"  Connected. Sync again: [cyan]{escape(item.verify)}[/cyan]")
    else:
        console.print(f"  Then verify: [cyan]{escape(item.verify)}[/cyan]")
    if payload["status"] == "built_in":
        console.print(f"  [dim]How to connect it: {escape(item.docs)}[/dim]")
    elif payload["status"] == "installed":
        console.print("  Restart your agent's MCP server so it loads the plugin.")
    else:
        console.print(
            "  Restart your agent's MCP server if it started before the install, "
            "so it loads the plugin."
        )


@plugins_command.command("check")
@format_option()
def check_command(fmt: str) -> None:
    """Check every loaded plugin against the contract of each seam it registered.

    Exits 1 when a plugin failed to load or an implementation breaks a contract.
    """
    from rich.markup import escape

    from repowise.cli.helpers import console
    from repowise.core.plugin_testing import check_record
    from repowise.core.registry.plugins import PLUGIN_API_VERSION, load_plugins

    _import_builtin_seams()
    checks = [c for record in load_plugins() for c in check_record(record)]
    failed = any(c.status == "fail" for c in checks)
    if fmt == "json":
        emit_json(
            {
                "api_version": PLUGIN_API_VERSION,
                "ok": not failed,
                "checks": [asdict(c) for c in checks],
            }
        )
    else:
        if not checks:
            console.print("No plugins loaded, nothing to check.")
        colors = {"pass": "green", "fail": "red", "skipped": "dim"}
        for c in checks:
            color = colors[c.status]
            console.print(
                f"[{color}]{c.status}[/{color}]  {escape(c.plugin)}  {escape(c.kind)}:{escape(c.name)}"
            )
            for f in c.failures:
                console.print(f"  {escape(f.rule)}. Fix: {escape(f.fix)}")
    if failed:
        raise SystemExit(1)


@plugins_command.command("new")
@click.argument("seam")
@click.option("--name", default=None, help="Plugin name: lowercase letters, digits, - and _.")
@click.option(
    "--dir",
    "dest",
    default=None,
    help="Directory to write into (default: ./repowise-<name>). Must be empty or absent.",
)
@format_option()
def new_command(seam: str, name: str | None, dest: str | None, fmt: str) -> None:
    """Write a plugin package for SEAM that installs and passes `repowise plugins check`.

    The package holds the pyproject.toml with the entry point, a module with
    register() and a working stub, a contract test, a README and an AGENTS.md
    that tells a coding agent how to finish and verify it.
    """
    import os
    from pathlib import Path

    from rich.markup import escape

    from repowise.cli.helpers import console
    from repowise.cli.output import emit_refusal
    from repowise.cli.plugin_scaffold import SEAMS, dist_name, next_commands, scaffold, valid_name

    supported = ", ".join(sorted(SEAMS))
    if seam not in SEAMS:
        emit_refusal(
            "unknown_seam",
            f"repowise plugins new has no template for {seam!r}. Supported seams: {supported}.",
            fmt,
            remedy=f"Run `repowise plugins new <seam>` with one of: {supported}.",
            supported=sorted(SEAMS),
        )
    name = name or SEAMS[seam].default_name
    if name.startswith(("repowise-", "repowise_")):
        name = name[len("repowise-") :]
    if not valid_name(name):
        emit_refusal(
            "bad_name",
            f"{name!r} is not a plugin name: use lowercase letters, digits, - and _.",
            fmt,
            remedy="Pass --name with a name such as `linear` or `my-tracker`.",
        )
    shown = dest or dist_name(name)
    target = Path(shown).resolve()
    try:
        written = scaffold(seam, name, target)
    except FileExistsError:
        emit_refusal(
            "dir_not_empty",
            f"{shown} already exists and is not an empty directory.",
            fmt,
            remedy="Pass --dir with a new directory, or remove that one.",
        )
    except OSError as exc:
        emit_refusal(
            "write_failed",
            f"Could not write to {shown}: {exc.strerror or exc}.",
            fmt,
            remedy="Pass --dir with a directory you can write to.",
        )
    if " " in shown:
        shown = f'"{shown}"'
    commands = next_commands(seam, name, shown)
    files = [os.path.relpath(p, target).replace(os.sep, "/") for p in written]
    if fmt == "json":
        emit_json(
            {
                "seam": seam,
                "name": name,
                "dir": str(target),
                "files": files,
                "next_commands": commands,
            }
        )
        return
    console.print(
        f"Wrote the {escape(seam)} plugin [bold]{escape(name)}[/bold] to {escape(str(target))}:"
    )
    for f in files:
        console.print(f"  {escape(f)}")
    console.print("AGENTS.md says how to finish the stub. Next:")
    for c in commands:
        console.print(f"  [cyan]{escape(c)}[/cyan]")
