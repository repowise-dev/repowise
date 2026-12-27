"""The first-party plugin catalog: what each plugin gives, the repository signal
that suggests it, and how far this repository got connecting it.

One entry per plugin maintained in this repository, or source built into
repowise, that connects the running system (rung 5 of the setup ladder), plus
the plugins that read file types repowise skips (``documents``). Every
surface that names one reads :data:`CATALOG`, so its payoff line and commands
are written once. A host may append entries of its own with the same fields.

* :func:`load_signals`: which entries this repository gives a reason for, from
  detectors that already exist (no parsing of its own).
* :func:`catalog_rows`: per entry, the first step still missing (install,
  settings, a first sync), from :func:`~repowise.core.source_sync.plan_sources`
  and the source ledger.

Settings are not copied from the plugins: :attr:`CatalogEntry.settings` names
only the keys a person is asked for before the plugin is installed. Once it is,
the plugin's own declarations answer, and a unit test holds the two together.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

__all__ = [
    "CATALOG",
    "CatalogEntry",
    "CatalogRow",
    "Signal",
    "catalog_rows",
    "entry",
    "load_signals",
    "missing_settings",
    "row_steps",
]

_DOCS = "https://docs.repowise.dev"
_PLUGINS_DOCS = f"{_DOCS}/plugins#plugins-from-this-repository"


@dataclass(frozen=True)
class CatalogEntry:
    """One first-party plugin, or a source built into repowise."""

    #: The source's name, as ``repowise sources sync --source <id>`` takes it.
    id: str
    #: The PyPI package that installs it; None for one built into repowise.
    package: str | None
    title: str
    #: What the person or agent gets once it is connected: one sentence, every surface's copy.
    unlocks: str
    #: What it stores: evidence kinds (``error_event``, ``statement_stats``) or ``issue_link``.
    kinds: tuple[str, ...]
    #: The detector whose finding suggests it (:func:`load_signals`); None: never suggested.
    signal: str | None
    #: The command that runs it and shows what it stored.
    verify: str
    #: Its page on the docs site.
    docs: str
    #: Its brand mark, a simple-icons slug a surface renders from icons it ships.
    #: Never an image URL: nothing is fetched to draw it.
    mark: str
    #: Setting keys asked for before install: the ones the plugin requires (no default),
    #: so the steps read the same before and after the install.
    settings: tuple[str, ...] = ()
    #: The web view its payoff lands on (a telemetry view id): Production for what the
    #: running system reports, Commits for issue history, which marks commits as fixes.
    view: str = "repo.production"
    #: The payoff in one short line, said where :attr:`view` shows it (a setup row's
    #: ``payoff``); empty: the plugin rule's line.
    payoff: str = ""
    #: Its rung on the setup ladder.
    rung: int = 5


#: Every entry, in the order a rung lists them: error trackers, the database,
#: the issue tracker, the forge token, then the document reader.
CATALOG: tuple[CatalogEntry, ...] = (
    CatalogEntry(
        id="sentry",
        package="repowise-sentry",
        title="Sentry",
        unlocks=(
            "Each production error names the function it was raised in, the route it broke "
            "and the tests that cover it."
        ),
        payoff="Connect Sentry to see each production error at the function it hit.",
        kinds=("error_event", "issue_link"),
        signal="error_reporter:sentry",
        verify="repowise sources sync --source sentry",
        docs=_PLUGINS_DOCS,
        mark="sentry",
        settings=(
            "REPOWISE_PLUGIN_SENTRY_TOKEN",
            "plugins.sentry.org",
            "plugins.sentry.projects",
        ),
    ),
    # Built in: the Collector's file exporter writes OTLP/JSON that
    # `repowise evidence add` reads. No source runs it, so nothing to install or set.
    CatalogEntry(
        id="opentelemetry",
        package=None,
        title="OpenTelemetry",
        unlocks=(
            "Each production error your services report names the function it was raised in "
            "and the route it broke."
        ),
        payoff="Store your traces to see each production error at the function it hit.",
        kinds=("error_event",),
        signal="error_reporter:opentelemetry",
        verify="repowise evidence add traces.json",
        docs=f"{_DOCS}/intelligence/runtime-evidence#connect-it",
        mark="opentelemetry",
    ),
    CatalogEntry(
        id="postgres",
        package="repowise-postgres",
        title="Postgres",
        unlocks=(
            "Each function shows the database time it costs in production, and a query run "
            "once per item in a loop is named as N+1."
        ),
        payoff="Connect Postgres to see the database time each function costs.",
        kinds=("statement_stats",),
        signal="postgres_driver",
        verify="repowise sources sync --source postgres",
        docs=_PLUGINS_DOCS,
        mark="postgresql",
        settings=("REPOWISE_PLUGIN_POSTGRES_URL",),
    ),
    # No signal: nothing the index stores names a Linear workspace yet (the
    # issue-link pass keeps keys like ENG-42, which any tracker uses). Upgrade
    # path: keep the linear.app hosts the history pass sees, and suggest on those.
    CatalogEntry(
        id="linear",
        package="repowise-linear",
        title="Linear",
        unlocks=(
            "A commit tied to a Linear bug counts as a fix in prior defects, change risk and "
            "health, even when its message never says fix."
        ),
        payoff="Connect Linear so commits tied to a bug count as fixes in change risk.",
        kinds=("issue_link",),
        signal=None,
        verify="repowise sources sync --source linear",
        docs=_PLUGINS_DOCS,
        mark="linear",
        settings=("REPOWISE_PLUGIN_LINEAR_TOKEN",),
        view="repo.commits",
    ),
    CatalogEntry(
        id="forge",
        package=None,
        title="GitHub or GitLab issues",
        unlocks=(
            "A commit linked to a bug or incident issue counts as a fix in prior defects, "
            "change risk and health."
        ),
        payoff="Connect issues so commits tied to a bug count as fixes in change risk.",
        kinds=("issue_link",),
        signal="forge_remote",
        verify="repowise sources sync --source forge",
        docs=f"{_DOCS}/plugins#github-and-gitlab-issues-built-in",
        mark="github",
        settings=("REPOWISE_PLUGIN_FORGE_TOKEN",),
        view="repo.commits",
    ),
    # Not a source: once installed, the next update reads PDF and Word files. No
    # signal yet. Upgrade path: suggest it when traversal skips .pdf or .docx files.
    CatalogEntry(
        id="documents",
        package="repowise-documents",
        title="PDF and Word documents",
        unlocks=(
            "Search and answers read the text of PDF and Word files, a section per page "
            "or heading, cited by the file's path."
        ),
        payoff="Add PDF and Word files so search and answers read their text.",
        kinds=("document_section",),
        signal=None,
        verify="repowise update",
        docs=f"{_DOCS}/plugins#pdf-and-word-documents",
        mark="documents",
        view="repo.files",
    ),
)

_BY_ID = {item.id: item for item in CATALOG}


def entry(entry_id: str) -> CatalogEntry | None:
    """The catalog entry named *entry_id*, None for any other name."""
    return _BY_ID.get(entry_id)


@dataclass(frozen=True)
class Signal:
    """Why this repository suggests a catalog entry."""

    #: The entry's id.
    id: str
    #: The detector that found it (``error_reporter:sentry``, ``statement_sites:postgrest``).
    detector: str
    #: What it found, for a person: ``sentry-sdk in requirements.txt``.
    evidence: str


async def load_signals(session: Any, repository_id: str, root: Path) -> dict[str, Signal]:
    """The catalog entries the repository at *root* gives a reason for, by id.

    Error trackers and Postgres drivers from the stored runtime dependencies of
    production code
    (:func:`~repowise.core.evidence.runtime_setup.production_dependencies`), else
    PostgREST calls in production code for Postgres; the forge from a GitHub or
    GitLab remote. A signal says the repository has a reason, not that a step is
    left: :func:`catalog_rows` says that (a set forge token, a stored sync).
    """
    from repowise.core.evidence.runtime_setup import production_dependencies
    from repowise.core.ingestion.external_systems.classifier import (
        error_reporter,
        postgres_driver,
    )

    def label(name: str, ecosystem: str) -> str | None:
        return error_reporter(name, ecosystem) or postgres_driver(name, ecosystem)

    found: dict[str, Signal] = {}
    for named, package, manifest in await production_dependencies(session, repository_id, label):
        detector = _BY_ID[named].signal or named
        found.setdefault(named, Signal(named, detector, f"{package} in {manifest}"))
    if "postgres" not in found and (calls := await _postgrest_calls(session, repository_id)):
        noun = "call" if calls == 1 else "calls"
        found["postgres"] = Signal(
            "postgres", "statement_sites:postgrest", f"{calls} PostgREST {noun} in production code"
        )
    forge = _forge_signal(root)
    if forge is not None:
        found["forge"] = forge
    return found


async def _postgrest_calls(session: Any, repository_id: str) -> int:
    """Stored PostgREST statement sites (a Supabase client's queries) in production files."""
    from sqlalchemy import func, select

    from repowise.core.persistence.models import HealthFileMetric, StatementSiteRow

    query = (
        select(func.count())
        .select_from(StatementSiteRow)
        .join(
            HealthFileMetric,
            (HealthFileMetric.repository_id == StatementSiteRow.repository_id)
            & (HealthFileMetric.file_path == StatementSiteRow.file_path),
        )
        .where(
            StatementSiteRow.repository_id == repository_id,
            StatementSiteRow.channel == "postgrest",
            HealthFileMetric.code_origin == "production",
        )
    )
    return int((await session.execute(query)).scalar_one())


def _forge_signal(root: Path) -> Signal | None:
    """A remote the built-in forge source reads (GitHub or GitLab), else None."""
    from repowise.core.forges.detect import read_remote_ref
    from repowise.core.issues.forge import ForgeIssues

    if ForgeIssues().not_applicable(root) is not None:
        return None
    remote = read_remote_ref(root)
    where = f" on {remote.host}" if remote is not None else ""
    return Signal("forge", "forge_remote", f"remote{where}")


@dataclass(frozen=True)
class CatalogRow:
    """One catalog entry and the first step this repository has left for it."""

    entry: CatalogEntry
    #: ``not_installed`` (no plugin of its name is installed), ``not_loaded``
    #: (installed, it failed to load or waits on its storage), ``needs_settings`` (a
    #: required setting has no value), ``not_applicable`` (it has nothing to read
    #: here: the forge with no GitHub or GitLab remote), ``not_synced`` (ready, no
    #: sync stored yet) or ``synced`` (also a loaded plugin with no source, which
    #: has nothing left to connect).
    state: str
    #: Why this repository suggests it; None when nothing does.
    signal: Signal | None = None
    #: Each required setting with no value, ``{"key", "env", "fix"}``, as a sync reports it.
    missing: tuple[dict[str, Any], ...] = ()
    #: The first missing step; None once synced.
    next_command: str | None = None


def catalog_rows(
    root: Path,
    *,
    signals: Mapping[str, Signal],
    environ: Mapping[str, str] | None = None,
    errors_stored: bool = False,
) -> list[CatalogRow]:
    """One row per catalog entry: suggested ones (a signal in *signals*) first,
    then catalog order.

    *environ* is what plugin settings resolve from; None reads what a command
    run in *root* sees, ``.repowise/.env`` included, as
    :func:`~repowise.core.source_sync.plan_sources` does.
    *errors_stored* says the index holds an ``error_event`` run: OpenTelemetry
    has no source of its own, so it reads as synced once any production error
    run is stored. Raises
    :class:`~repowise.core.repo_config.RepoConfigError` for an unreadable config.
    """
    from repowise.core.repo_config import load_repo_config
    from repowise.core.source_sync import plan_sources

    planned = plan_sources(load_repo_config(root), environ, root=root)
    rows = [
        _row(
            root,
            item,
            [p for p in planned if p.name == item.id],
            signals.get(item.id),
            stored=errors_stored and "error_event" in item.kinds,
        )
        for item in CATALOG
    ]
    return sorted(rows, key=lambda row: row.signal is None)


def _row(
    root: Path, item: CatalogEntry, planned: list[Any], signal: Signal | None, *, stored: bool
) -> CatalogRow:
    """*item*'s row from its registered sources (*planned*, both seams' for Sentry).

    *stored*: what a built-in with no source stores is in the index.
    """
    from repowise.core.source_sync import ledger_entry, not_configured, sync_command

    if not planned:
        return _unregistered(item, signal, stored=stored)
    blocked = next((p for p in planned if not p.configured), None)
    if blocked is not None:
        result = not_configured(blocked)
        inapplicable = blocked.declared and blocked.inapplicable is not None
        return CatalogRow(
            item,
            "not_applicable" if inapplicable else "needs_settings",
            signal,
            missing=tuple(result["missing"]),
            next_command=result["next_command"],
        )
    # Every source of its name, as `sources_by_sync` counts them: Sentry's issue
    # pass can store an empty batch without reaching Sentry, so one stored seam
    # says nothing about the connection.
    if all(ledger_entry(root, p).get("last_stored_at") for p in planned):
        return CatalogRow(item, "synced", signal)
    return CatalogRow(item, "not_synced", signal, next_command=sync_command(item.id))


def _unregistered(item: CatalogEntry, signal: Signal | None, *, stored: bool) -> CatalogRow:
    """*item*'s row when no source of its name is ready to run."""
    from repowise.core.registry.plugins import load_plugins

    if item.package is None:  # built in with no source: its verify command is the step
        if stored:
            return CatalogRow(item, "synced", signal)
        return CatalogRow(item, "not_synced", signal, next_command=item.verify)
    statuses = {r.status for r in load_plugins() if r.name == item.id}
    # Installed, yet it failed to load or waits on its storage: installing again
    # changes nothing, and `repowise plugins` names the reason.
    if statuses - {"loaded"}:
        return CatalogRow(item, "not_loaded", signal, next_command="repowise plugins")
    # Loaded with no source of its name (a document reader): nothing left to connect.
    if statuses:
        return CatalogRow(item, "synced", signal)
    return CatalogRow(item, "not_installed", signal, next_command=_install_command(item))


def missing_settings(row: CatalogRow) -> list[dict[str, Any]]:
    """The settings *row* still needs, each ``{"key", "fix", "secret"}``: before
    install the keys the catalog says the plugin asks for, after it the plugin's
    own answer. ``secret`` marks one read from the environment alone, keyed by
    its variable, which only the person has."""
    from repowise.core.settings.plugins import set_secret_command
    from repowise.core.settings.views import set_command

    if row.state == "not_installed":
        fixes = [
            {
                "key": k,
                "fix": set_command(k, "<value>")
                if k.startswith("plugins.")
                else set_secret_command(k),
            }
            for k in row.entry.settings
        ]
    else:
        fixes = [{"key": m["key"], "fix": m["fix"]} for m in row.missing]
    return [{**m, "secret": not m["key"].startswith("plugins.")} for m in fixes]


def row_steps(row: CatalogRow) -> list[dict[str, Any]]:
    """The steps *row* has left, in order, each ``{"purpose", "command", "secret"}``:
    install, the settings (a secret, which only the person can give, after the
    rest), then the first sync. Empty once synced or where it does not apply."""
    item = row.entry
    if row.state in ("synced", "not_applicable"):
        return []
    if row.state == "not_loaded":
        return [_step("Why the installed plugin did not load", row.next_command)]
    steps = []
    if row.state == "not_installed":
        steps.append(_step(f"Install {item.package} where repowise runs", row.next_command))
    for m in sorted(missing_settings(row), key=lambda m: m["secret"]):
        purpose = (
            f"Only the person has {m['key']}, so they run this in their own terminal"
            if m["secret"]
            else f"Set {m['key']}, asking the person for its value once"
        )
        steps.append(_step(purpose, m["fix"], secret=m["secret"]))
    steps.append(_step("The first sync, which says what it stored", item.verify))
    return steps


def _step(purpose: str, command: str | None, *, secret: bool = False) -> dict[str, Any]:
    return {"purpose": purpose, "command": command, "secret": secret}


def _install_command(item: CatalogEntry) -> str:
    """The command that installs *item*'s package where this repowise runs.

    ``repowise plugins add`` picks the installer by how repowise was installed,
    asks before running it, and ends with the steps still left.
    """
    return f"repowise plugins add {item.id}"
