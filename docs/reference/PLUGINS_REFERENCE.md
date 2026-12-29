# Plugin reference

The details behind the [plugin guide](PLUGINS.md): how plugins load, what
`repowise plugins` reports, every seam's contract and failure rules, settings
and credentials, the sync runner, testing helpers and the API version policy.
Start with the guide if you are writing your first plugin.

## What a plugin can register

| Goal | Register with | Kind in `repowise plugins` |
|------|---------------|----------------------------|
| Add a CLI command | `register_command(cmd)` or `register_lazy_command(name, "module:attr")` | `cli-command` |
| Add an MCP tool | `mcp_tool_registry.register(default=False)(fn)` | `mcp-tool` |
| Run code before or after a pipeline phase | `register_hook(phase, callback, when="pre"\|"post")` | `pipeline-hook` |
| Add an LLM provider | `register_provider(name, factory)` | `llm-provider` |
| Add an embedding provider | `register_embedder(name, factory)` | `embedder` |
| Add or replace an implementation of a seam | `<seam registry>.register(name, impl)` | the seam name, for example `event-sink` |
| Create and change your own tables | `storage_migrations.register(StorageMigration(...))` | `storage-migration` |
| Declare settings and credentials | `register_settings(plugin_setting(...), ...)` | `setting` |

## Loading a plugin

A plugin's `register()` runs once per process, with no arguments. Its entry
point in the `repowise.plugins` group names a module (imported, nothing
called) or `module:callable` (imported, then called). For local work without
installing, list targets in `REPOWISE_PLUGINS` (comma-separated, same `module`
or `module:callable` form). The module must be importable, so put its source
directory on `PYTHONPATH`:

```bash
PYTHONPATH=src REPOWISE_PLUGINS=repowise_hello:register repowise plugins
```

| Source | Form | Read from |
|--------|------|-----------|
| Entry point | `name = "module"` or `name = "module:callable"` in group `repowise.plugins` | installed package metadata |
| `REPOWISE_PLUGINS` | `module` or `module:callable`, comma-separated | the process environment only, never a repository's `.repowise/.env` |

A target listed both ways loads once. Register inside `register()`, not at
module import time, so a test can import your module without side effects.

## Check it loaded

```bash
repowise plugins
repowise plugins --format json
```

The listing shows each plugin with its source, target, status (`loaded`,
`failed` with the error, `skipped` for a duplicate, or `pending` when a
[storage revision](#storage-revisions) it registered is not applied to the
index in the current directory) and everything it registered as
`"<kind>:<name>"` strings, followed by its storage revisions applied and
pending. It then lists every seam with the
implementation `get()` picks and all registered names. The JSON form carries
the same data:

```json
{
  "api_version": 1,
  "plugins": [
    {
      "name": "hello",
      "source": "entry point",
      "target": "repowise_hello:register",
      "status": "loaded",
      "error": null,
      "seams": ["cli-command:hello", "mcp-tool:hello_greet", "event-sink:hello-stderr", "report-section:hello"],
      "storage": {"applied": [], "pending": []}
    }
  ],
  "seams": {
    "event-sink": {"default": "jsonl", "implementations": ["jsonl", "stdout", "hello-stderr"]}
  }
}
```

`api_version` is `PLUGIN_API_VERSION` from `repowise.core.registry`. A
plugin that relies on a contract added in a later API version declares the
lowest version it works with in its module, next to `register`:

```python
MIN_PLUGIN_API_VERSION = 1
```

If the installed repowise has a lower `PLUGIN_API_VERSION`, the plugin is
marked `failed`, `register()` is skipped, and the error shows both versions.
repowise reads the attribute after importing your module, so import newer
repowise APIs inside `register()`, or an older install reports the import
error instead of the mismatch. An exception from `register()` or at import
also marks the plugin `failed`, and repowise carries on without it.

Each plugin row also carries:

| Field | Meaning |
|-------|---------|
| `configured`, `missing` | Whether every required [setting](#settings-for-a-plugin) has a value, and the command that sets each one that does not |
| `settings` | Every setting the plugin declares, with `set` true or false (never the value) |
| `next_command` | The one command to run next |
| `version`, `description` | The installed package version and its one-line summary |

A top-level `sources` list holds each source on a fetching seam with its
`plugin` (`null` when built in), `configured`, and `last_sync` (`at`, `state`,
`stored_at`, `batches`, `message`) from its last [sync](#syncing-a-source).

A top-level `available` list holds the catalog of first-party plugins and
built-in sources, the ones this repository gives a reason for first. Each has
`id`, `title`, `package`, `unlocks`, `state` (`not_installed`, `not_loaded`,
`needs_settings`, `not_applicable`, `not_synced` or `synced`), `signal` (what
suggests it, such as `"sentry-sdk in requirements.txt"`, or `null`),
`missing`, `next_command`, `verify`, `docs` and `mark` (a brand icon slug). A
`not_installed` entry's `next_command` is
[`repowise plugins add <id>`](CLI_REFERENCE.md#repowise-plugins-add-id).

The web UI shows the same listing on the repository's Settings > Plugins page,
with a Sync now button for each configured source. The page reads
`GET /api/repos/{id}/plugins`, which an agent can call too.
`POST /api/repos/{id}/plugins/sync` with `{"source": "<name>"}` (or `{}` for
every configured source) starts a sync and answers `202`. An unknown name gets
`404` with the names that exist. The server caches the listing for a minute,
so a change made in a terminal can take that long to show.

## Check the contracts

```bash
repowise plugins check
repowise plugins check --format json
```

`repowise plugins check` loads your plugins and inspects each seam
implementation they registered: every protocol method and attribute is there,
takes the parameters repowise passes, and is `async` when the protocol is. For
a seam built from a repowise class, such as `Section`, it checks the type. The
checks never call your methods, so they need no service or credentials.

A failure shows the rule that broke and how to fix it. The command exits 1 if
any check fails or any plugin fails to load. `cli-command` registrations
show as `skipped`, since they are validated when they register. An `mcp-tool`
must be an `async def` with a docstring, which is the description an agent
reads.

```json
{
  "api_version": 1,
  "ok": false,
  "checks": [
    {
      "plugin": "repowise_hello:register",
      "kind": "event-sink",
      "name": "hello-stderr",
      "status": "fail",
      "failures": [
        {"seam": "event-sink", "name": "hello-stderr", "rule": "deliver is not async", "fix": "make `deliver` an `async def`"}
      ]
    }
  ]
}
```

## Settings for a plugin

A plugin declares its settings with `plugin_setting` and adds them from
`register()`. They join the settings registry in the `plugins` area, so
`repowise config list`, `config explain`, `config set`, `repowise doctor` and
the settings page show them like any other setting while the plugin is
installed.

```python
from repowise.core.settings.plugins import plugin_setting, register_settings

TEAMS = plugin_setting("linear", "teams", "list", [], "Linear team keys to read issues from.")
TOKEN = plugin_setting("linear", "token", "str", None, "Linear API key.", secret=True)


def register():
    register_settings(TEAMS, TOKEN)
```

| Kind | Key | Where its value comes from |
|------|-----|----------------------------|
| Plain | `plugins.<plugin>.<name>` | `.repowise/config.yaml`, or `REPOWISE_PLUGIN_<PLUGIN>_<NAME>` when the file is unset |
| Secret (`secret=True`) | `REPOWISE_PLUGIN_<PLUGIN>_<NAME>` | that environment variable, or the repository's git-ignored `.repowise/.env` where `repowise config set-secret` saves it; listings show it as set, never its value |
| Destination (`destination=True`) | `REPOWISE_PLUGIN_<PLUGIN>_<NAME>` | that variable in the process environment only, never the repository's config or `.repowise/.env` |

Declare any URL or host a secret is sent to as a destination. A repository can
commit its own `.repowise/config.yaml` and `.repowise/.env`, so a plain
setting there could send the user's token to a host the repository names.
`.repowise/.env` lines that set a destination are skipped with a warning.

The person using the plugin then sets them like any other setting:

```bash
repowise config set plugins.linear.teams '["ENG"]'
repowise config set-secret REPOWISE_PLUGIN_LINEAR_TOKEN
```

`config set-secret` asks for the value without showing it (or reads stdin) and
saves it in the git-ignored `.repowise/.env`. An exported variable wins over
the file. `repowise plugins` and `repowise sources sync` name this command for
each missing secret. An agent hands the command to the person and never pipes
in a secret itself. In a workspace each member reads its own `.env`.

A setting with no default (`None`) is required. A key or variable already in
use makes `register_settings` raise `ValueError`, and the plugin is marked
`failed`. A `plugins.<plugin>.*` key for a plugin that is not installed is
reported as an unknown key by `config` and `doctor`.

## When plugins load

Plugins load once per process, the first time repowise needs them:

| Moment | What triggers loading |
|--------|-----------------------|
| CLI | an unknown command name or a command listing (`repowise --help`); a built-in command runs without loading plugins until it opens the index |
| Opening the index | `init_db`, and the read path's check for a store that is behind, so the store sees every [storage revision](#storage-revisions) |
| MCP server | server start, before tools attach |
| `repowise serve` | app creation |
| Index and update | each pipeline run, before hooks are wrapped |
| A seam | `get()` or `all()` on any seam |
| A provider | a lookup of an LLM provider or embedder name that is not built in |

## Extension points catalog

"One" means repowise uses a single selected implementation. "Every" means
repowise runs each registered implementation in registration order.

### Registries

| Kind | Register with | One or every | When it runs | On failure | Defined in |
|------|---------------|--------------|--------------|------------|------------|
| `cli-command` | `register_command(cmd, parent=None)`, `register_lazy_command(name, "module:attr", parent=None)` from `repowise.core.registry` | every | when the command is invoked | a plugin command whose name a built-in already holds is ignored with a warning | `packages/core/src/repowise/core/registry/cli_registry.py` |
| `mcp-tool` | `mcp_tool_registry.register(...)` from `repowise.core.registry` | every, filtered by tool selection | when an MCP client calls the tool | invalid `tier`/`safety` metadata raises `ValueError`, and the plugin is `failed` | `packages/core/src/repowise/core/registry/mcp_tool_registry.py` |
| `pipeline-hook` | `register_hook(phase, callback, when=...)` from `repowise.core.registry` | every | before (`pre`) or after (`post`) the named phase of `repowise init` and `repowise update` | an exception is logged and the pipeline continues | `packages/core/src/repowise/core/registry/pipeline_hooks.py` |
| `llm-provider` | `register_provider(name, factory)` from `repowise.core.providers.llm` | one, by name | when that provider name is selected | a name that a built-in provider holds raises `ValueError` | `packages/core/src/repowise/core/providers/llm/registry.py` |
| `embedder` | `register_embedder(name, factory)` from `repowise.core.providers.embedding` | one, by name | when that embedder name is selected | a name that a built-in embedder holds raises `ValueError` | `packages/core/src/repowise/core/providers/embedding/registry.py` |
| `storage-migration` | `storage_migrations.register(StorageMigration(...))` from `repowise.core.registry.storage_migrations` | every, in registration order within a namespace | when the index is opened, after the core schema, once per store | `StorageMigrationError` naming the plugin, namespace and revision; on a store that cannot take the write the plugin is `pending` instead | `packages/core/src/repowise/core/registry/storage_migrations.py` |

`parent=` attaches a command under an existing Click group instead of the
root. For `register_lazy_command`, `name` must equal the Click command's own
name: the CLI lists it before importing the module.

Register a plugin MCP tool with `default=False` (opt-in). Users enable it with
`repowise mcp --tools "+your_tool"` or `mcp: {tools: ["+your_tool"]}` in
`.repowise/config.yaml`. A tool registered with `default=True` joins every
default surface, which costs every agent context.

This tool reads an internal service whose address comes from a destination
setting (`repowise plugins new mcp-tool` writes it). It returns an error as
data, so the agent reads what went wrong:

```python
import asyncio
import json
import os
import urllib.error
import urllib.parse
import urllib.request

from repowise.core.registry import mcp_tool_registry
from repowise.core.settings.plugins import plugin_setting, register_settings

URL = plugin_setting(
    "catalog", "url", "str", None, "Internal service base URL.", destination=True
)


async def catalog_lookup(name: str) -> dict:
    """What the internal catalog knows about one service: its owner, tier and status.

    Args:
        name: The service name, as the catalog spells it.
    """
    base = os.environ.get(URL.key)
    if not base:
        return {"error": f"{URL.key} is not set where repowise runs"}
    url = f"{base}/api/services/{urllib.parse.quote(name, safe='')}"
    try:
        return await asyncio.to_thread(_get, url)
    except urllib.error.HTTPError as exc:
        return {"error": f"the catalog answered {exc.code}"}
    except OSError:
        return {"error": "the catalog did not answer"}
    except ValueError:
        return {"error": "the catalog did not answer with JSON"}


def _get(url):
    with urllib.request.urlopen(url, timeout=30) as resp:
        return json.load(resp)


def register():
    register_settings(URL)
    mcp_tool_registry.register(default=False)(catalog_lookup)
```

Phase names a hook can target include `traverse`, `parse`, `graph.metrics`,
`git`, `co_change`, `dead_code`, `decisions`, `health`, `doc_drift`,
`generation` and `embedding`. A phase that a run skips fires no hooks. The
callback is a plain synchronous function that receives the phase name. An
`async def` callback never runs its body.

```python
from repowise.core.registry import register_hook


def after_parse(phase: str) -> None:
    print(f"{phase} finished")


def register() -> None:
    register_hook("parse", after_parse, when="post")
```

An LLM provider factory receives the keyword arguments repowise builds for it
(`model`, plus `api_key` or `base_url` when set) and returns a
`BaseProvider` (`repowise.core.providers.llm.base`). An embedder factory
returns an `Embedder` (`repowise.core.providers.embedding.base`). Users select a
registered provider by name like a built-in one, for example
`REPOWISE_PROVIDER=<name>` or `REPOWISE_EMBEDDER=<name>`.

### Storage revisions

A plugin that keeps its own tables, such as the records an
`index-persistence` implementation writes, registers a revision for each
change to them. Registering touches no database:

```python
import hashlib
from pathlib import Path

from repowise.core.registry.storage_migrations import StorageMigration, storage_migrations

from . import v1  # one module per revision, with `async def apply(connection)`


def register() -> None:
    checksum = hashlib.sha256(Path(v1.__file__).read_bytes()).hexdigest()
    storage_migrations.register(StorageMigration("example.plugin", "v1", checksum, v1.apply))
```

Opening an index applies each revision not yet applied there, after the core
schema, each in its own transaction under the writer lock, recorded in
`plugin_storage_revisions`. `apply` receives the `AsyncConnection` and must not
commit or roll back. Revisions apply in the order a namespace registers them,
and namespaces are independent. Alembic never sees them. A failure raises
`StorageMigrationError` naming the plugin, namespace and revision.

- A changed checksum fails every open and lists the plugin as `failed`. Add a
  new revision instead of editing one. The checksum above hashes the module's
  bytes, so even a line-ending or comment change to an applied revision fails.
  Keep its file byte-stable, or hash a normalised string.
- An index that cannot take the write (read-only, or a SQLite store another
  writer holds) still opens. The revision stays pending there and the plugin
  is `pending` until a later open in the same process applies it.
- A pending plugin's seam implementations are unready: `all()` leaves them out
  and `get()` raises `KeyError` naming the plugin and revision. Its MCP tools,
  CLI commands and pipeline hooks stay registered.

### Seams

Each seam is a `SeamRegistry` instance (`repowise.core.registry.plugins`). Import the registry object from the
module in the last column and call `.register(name, impl)`, for example
`from repowise.core.events.sinks import event_sinks`.

| Seam | Registry object | One or every | When it runs | On failure | Defined in |
|------|-----------------|--------------|--------------|------------|------------|
| `event-sink` | `event_sinks` | every sink named in `events.sinks` (default: the seam default, `jsonl`) | after an index run stores its events, and after `evidence add` stores a new production error group | logged; the events stay in the store | `packages/core/src/repowise/core/events/sinks.py` |
| `index-persistence` | `index_persistence` | every | `apply` inside each index write's transaction, before commit (mode `checkpoint` for init's checkpoint). `publish` after the commit, except after the checkpoint | an `apply` failure rolls back and propagates (in the checkpoint it is logged and the final write applies). A `publish` failure propagates and the commit stays | `packages/core/src/repowise/core/pipeline/index_persistence.py` |
| `report-section` | `report_sections` | every | `repowise report` builds a document | the section becomes one inconclusive item marked `failed`; other sections run | `packages/core/src/repowise/core/report/model.py` |
| `first-look-section` | `first_look_sections` | every | `repowise report repo` collects its sections | `UnavailableError` marks the section unavailable with its message; any other exception is logged and the section reads "Could not be read from this index."; other sections run | `packages/core/src/repowise/core/report/first_look/model.py` |
| `report-renderer` | `report_renderers` | one, chosen by `repowise report assessment --format` | when a report is written | propagates | `packages/core/src/repowise/core/report/render.py` |
| `change-outcome` | `change_outcome_providers` | every | when a change record's outcomes are read | `OutcomeUnknownError` marks the outcome unknown; any other exception propagates, and in `repowise report` it marks the outcomes item unavailable | `packages/core/src/repowise/core/changes/outcomes.py` |
| `change-metadata` | `change_metadata_sources` | one | when change records are stored, and by the `changes` report section | a failing plugin source falls back to the built-in `git` source (logged as `change_metadata_failed`). An unregistered configured name stores no new records (`changes_refresh_failed`) | `packages/core/src/repowise/core/changes/source.py` |
| `profile-format` | `profile_formats` | every, sniffed in registration order (built-in formats first); `evidence add --input-format` picks one | `repowise evidence add` reads a profile or benchmark results that are not `repowise-evidence-v1` | `EvidenceFormatError` refuses the file with its hint. Any other exception, including from `sniff`, propagates. A format gives `read` (a profile run) or `to_v1` (a v1 document of another kind, with the checkout when `needs_checkout=True`) | `packages/core/src/repowise/core/evidence/profile_formats/__init__.py` |
| `evidence-source` | `evidence_sources` | every source that declares `settings`, once the required ones have values | `repowise sources sync`, the end of `repowise update`, or a host calling `run_fetch` | see [the rules](#writing-an-evidence-source). Batches stored before a failure stay | `packages/core/src/repowise/core/evidence/sources.py` |
| `issue-source` | `issue_sources` | every source that declares `settings`, once the required ones have values (built in: [`forge`](#issues-from-github-and-gitlab)) | `repowise sources sync`, `repowise init` before its first index, the start of `repowise update`, or a host calling `run_issue_fetch` | see [the rules](#writing-an-issue-source). Links read before a failure are stored | `packages/core/src/repowise/core/issues/sources.py` |
| `suspect-signal` | `suspect_signals` | every | `repowise suspects` ranks candidate changes | that signal does not fire; the others still rank | `packages/core/src/repowise/core/suspects/rank.py` |
| `advisory-source` | `advisory_sources` | one | `repowise packages import` reads an advisory file | propagates | `packages/core/src/repowise/core/inventory/advisories.py` |
| `document-extractors` | `document_extractors` | every; a later claim on an extension wins | traversal and source reads of a claimed extension | indexing fails, naming the plugin and the original path | `packages/core/src/repowise/core/ingestion/document_extractors.py` |
| `team-directory` | `team_directories` | one | when components and declared owners load | propagates | `packages/core/src/repowise/core/ownership/directory.py` |
| `authenticator` | `authenticators` | one | each `repowise serve` request and MCP HTTP request | propagates | `packages/server/src/repowise/server/auth.py` |
| `authorizer` | `authorizers` | one | each repository or tool access check in `repowise serve`, MCP over HTTP and chat | propagates | `packages/server/src/repowise/server/auth.py` |
| `chat-tools` | `tool_backends` | one | each chat turn builds its tool backend | propagates | `packages/server/src/repowise/server/chat_seams.py` |
| `chat-store` | `conversation_stores` | one | each chat request opens its conversation store | propagates | `packages/server/src/repowise/server/chat_seams.py` |
| `chat-hooks` | `turn_hooks` | one | each chat turn (preflight, usage, events) | a `preflight`, `on_usage` or `on_event` failure is logged and ends the turn with an error event | `packages/server/src/repowise/server/chat_seams.py` |
| `chat-dataset` | `datasets` | every | the chat `chart` tool lists or loads a dataset | returned to the model as a tool error; the turn continues | `packages/server/src/repowise/server/chat_datasets/__init__.py` |
| `chat-view` | `view_builders` | every | chat builds a view of a tool result | logged and returned to the model as a tool error; the turn continues | `packages/server/src/repowise/server/chat_views.py` |

An `event-sink` receives each event as CloudEvents JSON. Its `type` is
`dev.repowise.<subject>.<predicate>.0.1.0` and `data["repowise.kind"]` names
the kind: the component kinds, plus `security_finding_introduced`,
`health_regression` and `new_error_group`, each with the file or function in
`data.evidence` ([every kind](CLI_REFERENCE.md#repowise-events)). A band
drop fires `health_regression` at Needs work or worse unless the repository
sets [`events.health_regression_band`](CONFIG.md#the-events-block).

"Propagates" means the command, request or chat turn fails with the
exception. `get(name)` with an unknown name raises `KeyError` listing the
registered names, and never falls back to the local default.

Each module defines the protocol its implementations follow next to the
registry, for example `EventSink.deliver` in `events/sinks.py`, `Section` and
`check()` in `report/model.py`, `TeamDirectory` in `ownership/directory.py`.
Read that protocol before you write an implementation. The
`chat-dataset` and `chat-view` seams have decorators,
`register_dataset(...)` and `register_view_builder(...)`, in the same modules.

An event sink posts each delivery as a CloudEvents batch. It raises on a
failure, and the events stay in the store (`repowise plugins new event-sink`
writes this one):

```python
import asyncio
import json
import os
import urllib.request

from repowise.core.events import to_cloudevent
from repowise.core.events.sinks import event_sinks
from repowise.core.settings.plugins import plugin_setting, register_settings

URL = plugin_setting(
    "alerts", "url", "str", None, "Where events are posted.", destination=True
)


class PostSink:
    async def deliver(self, events, *, repo_root):
        url = os.environ.get(URL.key)
        if not url:
            raise RuntimeError(f"set {URL.key} to deliver events")
        body = json.dumps([to_cloudevent(e) for e in events]).encode()
        await asyncio.to_thread(self._post, url, body)

    def _post(self, url, body):
        req = urllib.request.Request(
            url, data=body, method="POST",
            headers={"Content-Type": "application/cloudevents-batch+json"},
        )
        with urllib.request.urlopen(req, timeout=30):
            pass


def register():
    register_settings(URL)
    event_sinks.register("alerts", PostSink())
```

A repository turns it on with `events: {sinks: [jsonl, "alerts"]}` in
`.repowise/config.yaml`.

A report section returns its items built with `check()`, or `None` when it
does not apply. `collect` is an `async def` (`repowise plugins new
report-section` writes this one):

```python
from pathlib import Path

from repowise.core.report.model import Section, check, report_sections

REQUIRED = ("SECURITY.md", "CODEOWNERS")
PLACES = ("", ".github", "docs")


async def collect(ctx):
    root = Path(ctx.repo_root)
    missing = [
        name for name in REQUIRED if not any((root / d / name).is_file() for d in PLACES)
    ]
    return [
        check(
            "policy:required-files",
            reason=f"missing {', '.join(missing)}" if missing else "every required file is there",
            method=f"looks for {', '.join(REQUIRED)} at the root, in .github and in docs",
            basis="measured",
            score=10 * (len(REQUIRED) - len(missing)) / len(REQUIRED),
            details=missing,
        )
    ]


def register():
    report_sections.register(
        "policy",
        Section(
            title="Policy files",
            summary="Whether the repository has the files our policy requires.",
            collect=collect,
            order=900,
        ),
    )
```

### Writing an evidence source

A `profile-format` reads a file someone hands over. An `evidence-source`
fetches a window of measurements from a service (a database's statement
statistics, a continuous profiler) and can return several runs per fetch.
The protocol, `EvidenceSource`, is in
`packages/core/src/repowise/core/evidence/sources.py`:

```python
from repowise.core.evidence.sources import SourceBatch, SourceRequest, evidence_sources


class StatementSource:
    name = "postgres-statements"
    kinds = ("statement_stats",)

    def fetch(self, request: SourceRequest):
        rows, cursor = read_statements(request.credentials, after=request.cursor)
        yield SourceBatch(
            kind="statement_stats", workload="prod db", workload_class=None,
            commit=None, environment="production",
            entries=rows, document={"window": {"start": ..., "end": ...}},
            next_cursor=cursor,
        )


def register():
    evidence_sources.register(StatementSource.name, StatementSource())
```

| `SourceRequest` field | Meaning |
|-----------------------|---------|
| `repository_id`, `repository_name` | The repository the runs are for |
| `since`, `until` | The window to read; `None` leaves the bound to the source |
| `cursor` | What the last stored batch returned as `next_cursor`; `None` on the first fetch |
| `settings` | Plain settings such as a database or service name. Never secrets |
| `credentials` | The host's credentials object, passed through untouched and left out of `repr` |
| `deadline` | A `time.monotonic()` value after which the host stops waiting, or `None`. A source that sends many requests raises `SourceUnavailable` once it passes, so the cursor stays |

| `SourceBatch` field | Meaning |
|---------------------|---------|
| `kind`, `workload`, `workload_class`, `environment` | The run header, as `evidence add` takes it. With no `environment`, a production run reads as `production` and any other as `unknown` |
| `commit` | The full commit SHA measured. `None` only for a production-only kind (`route_latency`, `statement_stats`) whose deployed commit is unknown |
| `measured_at` | When the run was measured (for a window, its end) |
| `entries` and `document` | `repowise-evidence-v1` entries of `kind`, and the document's other fields (`value_kind`, `unit`, totals, `tool`, `window`, `base_commit_sha`) |
| `data` and `format` | Or a file's bytes in a registered `profile-format`, such as pprof from a profiler service. The bytes must read as a run of `kind` |
| `window` | `(start, end)`, the window `data` covers when its format states none (what `evidence add --window` sets). Not set together with a `window` in `document` |
| `next_cursor` | Where the next fetch resumes once this batch is stored. `None` keeps the cursor |
| `note` | One sentence about the run that `sources sync` prints, such as that it is a baseline. Never a credential |

The rules a source follows, checked by the contract tests in
`tests/unit/evidence/test_sources.py`:

- **Credentials stay with the host.** repowise never stores, logs or prints
  `credentials`. Do not copy it, or anything derived from it, into a batch or
  an exception message.
- **Cursor.** The cursor is opaque and only moves past a batch once that batch
  is stored, so return batches oldest first, each with the cursor that resumes
  after it. Fetching again from an old cursor is safe: an unchanged batch is
  the same run and stores nothing new.
- **Commit.** A measured run names the full commit it measured. Only a
  production-only kind whose deployed commit is unknown leaves it `None`.
- **Class.** A source is trusted by the host that installed it, so its batches
  may carry `production` where the kind allows it. `evidence add --class
  production` stays refused.
- **Not due.** Raise `SourceNotDue` when there is nothing to read yet, such as
  a window shorter than the source's minimum. Pass `due_at` (a timezone-aware
  `datetime`) and repowise prints when the next window is due. The cursor
  stays, `sources sync --source` exits 0 and `repowise update` prints no
  warning. It subclasses `SourceUnavailable`.
- **Failure.** Raise `SourceUnavailable` when the far side is down, times out
  or rate limits: the fetch stops, keeps what it stored and keeps the cursor
  to retry from. Raise `SourceRefused` when it refuses the credentials or
  settings, and the user sees its message. Pass `reauth=True` when the
  credential itself was rejected, so the host asks for a new one. Anything
  else fails that fetch, as does a batch repowise refuses (a missing commit,
  a class the kind does not take). A batch is stored whole or not at all.

A host runs a fetch with `run_fetch(source, request, store)`, where `store`
stores one batch. Against a repowise index, `store` is
`repowise.core.evidence.add.ingest_batch`, which stores the batch exactly as
`evidence add` stores a file. A host with no checkout passes a `repo_path`
that does not exist: entries are stored, profile bytes are refused. `fetch` is
a plain iterable that blocks while it reads, so a server runs `run_fetch` in
its own task or worker.

[`repowise-postgres`](../../plugins/repowise-postgres/) is a complete source
built this way: it reads cumulative counters, keeps them in its cursor, and
stores the difference since the last sync as each run's window.

#### Syncing a source

Give a source a `settings` attribute and repowise runs it for you. List the
[plugin settings](#settings-for-a-plugin) it reads. This source reads a
service that returns `statement_stats` entries already in the
`repowise-evidence-v1` shape, one page per fetch:

```python
import json
import urllib.error
import urllib.parse
import urllib.request

from repowise.core.evidence.sources import (
    SourceBatch, SourceRefused, SourceUnavailable, evidence_sources,
)
from repowise.core.settings.plugins import plugin_setting, register_settings

URL = plugin_setting(
    "statements", "url", "str", None, "Statistics service base URL.", destination=True
)
TOKEN = plugin_setting("statements", "token", "str", None, "Statistics API token.", secret=True)


class StatementSource:
    name = "statements"
    kinds = ("statement_stats",)
    settings = (URL, TOKEN)

    def fetch(self, request):
        base, token = request.settings[URL.key], request.credentials[TOKEN.key]
        query = urllib.parse.urlencode({"after": request.cursor or ""})
        page = self._get(f"{base}/api/statements?{query}", token)
        if page["entries"]:
            yield SourceBatch(
                kind="statement_stats", workload="prod db", workload_class=None,
                commit=None, environment="production",
                entries=page["entries"], document={"window": page["window"]},
                next_cursor=page["cursor"],
            )

    def _get(self, url, token):
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.load(resp)
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                raise SourceRefused("the service refused the token") from None
            raise SourceUnavailable(f"the service answered {exc.code}") from None
        except OSError:
            raise SourceUnavailable("the service did not answer") from None


def register():
    register_settings(URL, TOKEN)
    evidence_sources.register(StatementSource.name, StatementSource())
```

`repowise sources sync` runs each source once all its required settings have
a value. Plain values arrive in `request.settings` and secrets in
`request.credentials`, both keyed by setting key. `credentials` is `None` when
the source declares no secret.

Each source's cursor is kept in its own file under `.repowise/sources/`. Each
source prints one line saying what it stored, such as `stored 1 run` or
`stored 3 issue links (1 to a bug or incident)`, and `--format json` puts the
same numbers in `counts`. Secrets and destinations are read as described in
[Settings for a plugin](#settings-for-a-plugin). A sync never writes them to a
log, its output or the cursor file (the cursor is stored as given, so keep
secrets out of it), and a secret in a failure message is printed as `***`.

`repowise update` runs the same sync after its own work. A failing source
prints one line and the update carries on.

Each source syncs under its own lock. A second sync of the same source at once
(a cron job and `repowise update`) waits up to 15 seconds, then reads the
cursor the first one saved, or skips the source as `busy`. So a source never
stores one window twice. A host calling `run_fetch` itself keeps its own
cursors and serialises its own syncs.

A source can also define `not_applicable(repo_path)`, returning
`(why, next_command)` when it has nothing to read in that repository, or
`None`. Such a source is listed as not configured with that reason and
command, and `repowise update` skips it. `sources sync --source <name>` still
runs it, so its own error explains the problem.

A source with `settings = ()` runs on every sync and every update. A source
with no `settings` attribute is never run by repowise, only by a host that
calls `run_fetch` with its own credentials.

#### Example: Pyroscope

This source stores every window of a Pyroscope service as `production`, with
its window and deployed commit on each row. `production` comes from a source
you install, never from `--class`. To add one window by hand instead, see
[Continuous profilers](../layers/RUNTIME_EVIDENCE.md#continuous-profilers).
Save this as `pyroscope_source.py`:

```python
"""Pyroscope as an evidence source: each sync stores the merged CPU profile since the last one."""

import os
import subprocess
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

from repowise.core.evidence.sources import SourceBatch, SourceNotDue, SourceRefused, evidence_sources

SERVICE = os.environ.get("PYROSCOPE_SERVICE", "api")
PROFILE_TYPE = "process_cpu:cpu:nanoseconds:cpu:nanoseconds"


class PyroscopeSource:
    name = f"pyroscope-{SERVICE}"  # one source, and one cursor, per service
    kinds = ("profile",)
    settings = ()  # profilecli reads PROFILECLI_URL and its credentials itself

    def fetch(self, request):
        if not os.environ.get("DEPLOYED_SHA"):
            raise SourceRefused("set DEPLOYED_SHA to the full commit SHA deployed")
        until = datetime.now(UTC).replace(microsecond=0)
        since = datetime.fromisoformat(request.cursor) if request.cursor else until - timedelta(hours=1)
        if until - since < timedelta(minutes=15):
            raise SourceNotDue("windows are 15 minutes or more", due_at=since + timedelta(minutes=15))
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp, "window.pprof")
            subprocess.run(
                ["profilecli", "query", "profile", f"--profile-type={PROFILE_TYPE}",
                 f'--query={{service_name="{SERVICE}"}}',
                 f"--from={since.isoformat()}", f"--to={until.isoformat()}",
                 f"--output=pprof={out}"],
                check=True,
            )
            data = out.read_bytes()
        yield SourceBatch(
            kind="profile", workload=f"pyroscope:{SERVICE}", workload_class="production",
            commit=os.environ["DEPLOYED_SHA"], measured_at=until, window=(since, until),
            data=data, format="pprof", runtime_root=os.environ.get("RUNTIME_ROOT"),
            next_cursor=until.isoformat(),
        )


def register():
    evidence_sources.register(PyroscopeSource.name, PyroscopeSource())
```

Then load it as a plugin and sync, by hand or from cron:

```bash
export REPOWISE_PLUGINS=pyroscope_source PYTHONPATH=/path/to/its/folder
export PYROSCOPE_SERVICE=api DEPLOYED_SHA=<deployed sha> RUNTIME_ROOT=/app
repowise sources sync --source pyroscope-api
```

Each sync stores the window since the last one, and `repowise update` syncs it
too while the variables are set. A window is stored against `DEPLOYED_SHA`, so
keep it to one deploy. Add Pyroscope's `service_git_ref` label to the query
when the service sets it, or sync right before each deploy and then set the
new `DEPLOYED_SHA`. Run it once per service, each with its own
`PYROSCOPE_SERVICE`. For wall time, use the service's wall-clock profile type.
The pprof reader takes CPU and wall time samples, not allocations.

### Issues from GitHub and GitLab

repowise ships one issue source, `forge`. It reads the issues of the
repository's own GitHub or GitLab project, so you need no plugin when your
bugs live there. It runs once you give it a token that can read the
repository's pull or merge requests and issues:

```bash
gh auth token | repowise config set-secret REPOWISE_PLUGIN_FORGE_TOKEN   # or a GitLab token with read_api
repowise sources sync --source forge
```

A GitHub App or fine-grained token needs Issues: read and Pull requests: read
as well as Contents: read. A token missing one is refused with a message
naming the permission, and stored links stay as they are.

For each commit in the defect window it finds the merged pull or merge
request the commit came from, then the issues that request closes. A commit
message that closes an issue itself (`Fixes #12`) counts too. A bare `#12`
does not.

An issue counts as a `bug` or `incident` only when its own type says so
(GitHub issue types, GitLab's incident type) or, for an issue with no type,
when it carries a label from `plugins.forge.bug_labels`. The default list is
`bug`, `type: bug`, `type/bug`, `type::bug`, `kind/bug` and `incident`;
setting the key replaces it:

```bash
repowise config set plugins.forge.bug_labels '["bug", "regression"]'
```

An issue is linked only to the oldest change in the window that closes it,
and a pull request, merge request or commit message that closes 5 issues or
more is treated as a release rollup and gives no links. Every commit of a
linked pull request gets the link, and the issue counts once per file whose
diff is a code change.

The project comes from the `origin` remote. The token goes to github.com and
gitlab.com, or to a self-managed host you declare in the environment with
`REPOWISE_FORGE_HOSTS` (`export REPOWISE_FORGE_HOSTS=git.corp.com=gitlab`, see
[self-managed hosts](../start/GIT_HOSTS.md#self-managed-hosts)). A
`forges.hosts` entry in a committed `.repowise/config.yaml` still reads clone
URLs and links but never receives the token. When the host's API is not at
`https://<host>/api/graphql` or `https://<host>/api/v4`, set
`REPOWISE_PLUGIN_FORGE_API_URL` in your environment (https, on the remote's
host or its `api.` host). Neither variable is read from `.repowise/.env`.
Other hosts (Azure DevOps, Bitbucket) are refused with a message naming the
host.

A repository with no remote, or one on an undeclared host, lists `forge` as
not configured with the command that helps (`git remote add origin <url>`, a
`REPOWISE_FORGE_HOSTS` declaration, or `repowise plugins new issue-source`),
even with the token set, and `repowise update` does not run it.

A rate limit stops the sync with the time to try again, and the next
`repowise update` picks it up.

### Writing an issue source

An `issue-source` tells repowise which tracker issue each commit belongs to.
Use one when your team files bugs in a tracker and commit messages often do
not say "fix". A commit like `Handle empty carts (ENG-42)` reads as a feature
to repowise, but if ENG-42 is a Bug in your tracker, that commit is a fix.

Once a source is configured, a commit linked to a `bug` or `incident` issue
counts as a fix everywhere repowise counts fixes: prior defects and the health
markers built on them, the fix history `get_context`, `get_risk` and
`get_change_risk` show, a change's category and its "files later received
fixes" outcome. Fix histories and change records quote the issue, for example
`ENG-42 (bug): Checkout fails on an empty cart`. One issue counts once per
file. A link can only add a fix, never remove one the commit message names.

Here is a complete source for a tracker with a JSON API. It declares its
settings, so `repowise sources sync` and `repowise update` run it:

```python
import json
import urllib.error
import urllib.request

from repowise.core.issues import (
    IssueLink, SourceRefused, SourceUnavailable, issue_sources, tracker_keys,
)
from repowise.core.settings.plugins import plugin_setting, register_settings

URL = plugin_setting(
    "mytracker", "url", "str", None, "Tracker base URL.", destination=True
)
TOKEN = plugin_setting("mytracker", "token", "str", None, "Tracker API token.", secret=True)
TYPES = {"Bug": "bug", "Incident": "incident", "Story": "feature", "Task": "task"}


class TrackerIssues:
    name = "mytracker"
    settings = (URL, TOKEN)

    def fetch(self, request):
        base, token = request.settings[URL.key], request.credentials[TOKEN.key]
        for commit in request.commits:
            for key in tracker_keys(f"{commit.subject}\n{commit.body}"):
                issue = self._issue(base, key, token)
                if issue is not None:
                    yield IssueLink(
                        key=key, type=TYPES.get(issue["type"], "other"), sha=commit.sha,
                        status=issue["status"], title=issue["title"],
                        url=f"{base}/browse/{key}", basis=f"message names {key}",
                    )

    def _issue(self, base, key, token):
        req = urllib.request.Request(
            f"{base}/api/issue/{key}", headers={"Authorization": f"Bearer {token}"}
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.load(resp)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            if exc.code in (401, 403):
                raise SourceRefused("the tracker refused the token") from None
            raise SourceUnavailable(f"the tracker answered {exc.code}") from None
        except OSError:
            raise SourceUnavailable("the tracker did not answer") from None


def register():
    register_settings(URL, TOKEN)
    issue_sources.register(TrackerIssues.name, TrackerIssues())
```

Then configure it and sync:

```bash
export REPOWISE_PLUGIN_MYTRACKER_URL=https://tracker.example.com
repowise config set-secret REPOWISE_PLUGIN_MYTRACKER_TOKEN
repowise sources sync
```

For a full source to read next, see the first-party
[`plugins/repowise-linear`](../../plugins/repowise-linear/). It batches its
lookups, links the issues a pull request closes, and tests against answers
recorded from Linear.

What a source gets, in `IssueRequest`:

| Field | Meaning |
|-------|---------|
| `repository_id`, `repository_name` | The repository the commits belong to |
| `commits` | Every commit in the defect window, each with `sha`, `subject`, `body` and `change` (the PR or MR number its message names, or `None`) |
| `remote` | The repository's remote as a `RemoteRef` (forge, host, namespace, repo), read with `forges.hosts`, or `None` without one |
| `settings` | Plain setting values, keyed by setting key |
| `credentials` | Secret values, keyed by setting key. Never printed or stored |
| `deadline` | A `time.monotonic()` value after which the host stops waiting, or `None`. Raise `SourceUnavailable` once it passes |

What it returns, one `IssueLink` per commit and issue:

| Field | Meaning |
|-------|---------|
| `key` | The issue key as the tracker shows it, up to 64 characters |
| `type` | `bug`, `incident`, `feature`, `task` or `other`. Map the tracker's own types onto these |
| `sha` or `change` | The commit: one of the request's full shas, or a change number, which links every requested commit with that number |
| `title` | Quoted next to the key in fix history, cut at 80 characters there |
| `status`, `url` | Shown with the issue on decisions and changes |
| `basis` | How the commit names the issue, such as `message names ENG-42` or `PR #12 closes #40` |

`repowise plugins check` confirms a source has a `name` and a `fetch` method. When a sync runs, repowise also checks each link it returns. `tests/unit/issues/test_issue_sources.py` covers these rules:

- Each tracker writes keys its own way, so the source finds them.
  `tracker_keys(text, projects=None)` finds `ENG-42` keys (pass your project
  keys to skip look-alikes like `UTF-8`), and `number_refs(text)` finds `#42`.
  Standards such as `RFC-7231` are skipped unless you pass their prefix as a
  project key.
- Keep credentials out of links and exception messages. A secret that still
  shows up in a failure message is printed as `***`.
- Raise `SourceUnavailable` when the tracker is down or rate limits, and
  `SourceRefused` when it rejects the token or settings. The user sees your
  message as written. Any other exception fails the fetch, and so does a link
  with an unknown type, a sha the request did not include, or both or neither
  of `sha` and `change`.
- Links read before a failure are kept. Only a fetch that finished removes
  links the tracker no longer returns. When two sources return the same key
  for the same commit, the later sync wins.
- To say something about the fetch, yield an `IssueNote("...")` among the
  links. `repowise sources sync` prints it (cut at 300 characters).
- A tracker that forgets old issues while their fixes stay fixes (Sentry
  deletes issues past its retention) sets `keeps_links = True`. Its fetches
  then only add links.

`repowise update` syncs issue sources before it reads git history, so a new
commit is counted with its issue in the same update. `repowise init` does the
same before its first index (not on `--dry-run`). A failing source prints one
line and the run carries on. When a sync changes a bug link on an indexed
commit, the next update reads git history again once.

Stored links also show on decisions and changes: `get_why`,
`repowise decision show` and the decision page list linked issues, and a
change card, `repowise changes show` and the change page print
`ENG-42 (bug, Done): Checkout fails` in place of the bare key.

A host with no checkout can store links itself with
`repowise.core.persistence.crud.issue_links.store_issue_links`. A host
indexing a checkout fetches with `repowise.core.issues.sync.fetch_issue_links`
(the token in `credentials`, keyed by setting key) and passes the result to
`run_pipeline(issue_links=...)` for a first index, or to
`store_fetched_issue_links` for an existing one. Indexing and scoring never
fetch on their own.

### Authenticator and authorizer

An `Authenticator` turns a bearer token or a request into a `Principal`. An
`Authorizer` decides what that principal may reach. Both live in
`repowise.server.auth`.

| `Principal` field | Meaning |
|-------------------|---------|
| `id`, `kind` | Who is calling. `kind` is free text for your own principals, such as `"sso"` |
| `repo_scope`, `tool_scope` | Built-in scopes. `None` means unrestricted |
| `claims` | Your own data about the caller (roles, groups, tenant). repowise never reads it. It survives the MCP HTTP token round trip, so keep it JSON-serializable |

| Authorizer method | Arguments |
|-------------------|-----------|
| `can_access_repo(principal, identifiers, action=Action.READ)` | `identifiers` are the forms one repo is known by (id, stored name, workspace alias), any of which may be `None`. An empty tuple is a server-wide route that names no repo: decide from `action` alone |
| `can_use_tool(principal, tool, action=Action.READ)` | `action` is `WRITE` for a tool registered with `safety="mutating"`, or a tool the registry does not know |

`action` is `Action.READ` or `Action.WRITE`. A REST route's action follows its
HTTP method (GET, HEAD and OPTIONS read, anything else writes), except POST
routes that only read, such as chat, which declare `@read_route`. Webhook
deliveries are writes.

A route that takes an object's own id and no repo (a page, job, symbol or
dead-code finding) asks twice: first with an empty tuple, then, once the object
is loaded, with the repo that owns it. A `False` to the second is a 404.
A route whose JSON body names the repo asks the same way, and a `False` to the
second is a 403. The job list and search, called without `repo_id`, ask about
each repo and return only what the allowed ones hold.
Four routes ask about every repo the server holds, and one `False` is a 403:
`POST /api/workspace/sync`, `DELETE /api/workspace/repos/{alias}`,
`DELETE /api/providers/{provider_id}/key`, and `POST /api/repos` for a path
that is already registered. The `GET /api/workspace` routes, and a chat session
over the workspace, ask about every member the same way, as they answer from all.

An authorizer whose `can_access_repo` accepts an `action` keyword (or
`**kwargs`) is asked on every call, for every principal, including routes that
name no repo. One that does not is called without `action`, and asked about
repos only for a principal with a `repo_scope`. Both satisfy the `Authorizer`
protocol.

On MCP, `repo="all"` needs access to every repo it expands to. In a workspace, a tool with no `repo` parameter counts as `repo="all"`, so
give a tool that reads one repository a `repo` parameter. A REST route declares
its repository as `repo_id`, in the path or the query.

A read-only role, with repos chosen by id:

```python
from repowise.server.auth import Action, authorizers


class RoleAuthorizer:
    def can_access_repo(self, principal, identifiers, action=Action.READ):
        roles = principal.claims.get("roles", ())
        if action is Action.WRITE and "writer" not in roles:
            return False
        allowed = principal.claims.get("repo_ids")
        ids = [i for i in identifiers if i]
        return allowed is None or not ids or any(i in allowed for i in ids)

    def can_use_tool(self, principal, tool, action=Action.READ):
        return action is Action.READ or "writer" in principal.claims.get("roles", ())


def register():
    authorizers.register("roles", RoleAuthorizer())
```

Pair it with an authenticator that returns
`Principal(id=..., kind="sso", claims={"roles": [...], "repo_ids": [...]})`,
then select both with `REPOWISE_SEAM_AUTHENTICATOR` and
`REPOWISE_SEAM_AUTHORIZER`.

### Document extractors

A `document-extractors` plugin claims lower-case extensions that Repowise does
not already process and returns Markdown from `extract(path, data)`.
Registration requires a non-empty set of single-suffix extensions (`.pptx`,
not `.drawio.xml`), a non-empty string `version`, and a callable `extract`.
Supported language extensions and files whose bytes identify a supported
language (including shebang scripts) cannot be claimed.

For PDF and Word files, install the first-party
[repowise-documents](PLUGINS.md#pdf-and-word-documents) extractor
(`repowise plugins add documents`).

Repowise keeps the original path and owns discovery, exclusions, size checks,
change detection and deletion. Working-tree files and historical Git blobs are
both converted with the extractor installed now. Extracted Markdown is cached
under `.repowise/document-cache/`, keyed by path, source bytes, extractor name
and version, with no automatic eviction (deleting the directory only causes
reconversion). The Markdown also yields `documents` edges to the repository
files it links to or names ([edge types](../layers/GRAPH.md#edge-types)).

Bump `version` when extraction behaviour changes. Each index records which
extractor name and version handled each claimed extension, and
`repowise update` compares that record with the installed set. When an
extractor is installed, its extensions' tracked files are indexed. When one
is removed, their rows and document sections are dropped as if the files had
been deleted. When the owner or `version` of an extension changes, its files
are extracted again. No commit is needed, and an unchanged set costs the
update nothing. Untracked files follow `--working-tree`, as for any other
change. `repowise plugins` shows which extractor owns a claimed extension.

Size limits for claimed documents:

| Limit | Default | Notes |
|-------|---------|-------|
| Source file | 500 KB, the limit for any file with no parser | Set `max_source_bytes` (a positive `int`) on the extractor to change it for the extensions it claims. Registration rejects any other value |
| Source file, hard ceiling | 100 MiB | A larger `max_source_bytes` is clamped to it. The parent process reads the whole file and sends it to a worker |
| Extracted Markdown | 8 MB, the limit for parseable source files | Fixed |

The source limit is checked before the extractor runs. A document whose
Markdown is over 8 MB is not indexed, and the run reports it with the other
skipped files as
`Not indexed: <path> (<size> KB, extracted Markdown over the 8,192 KB limit)`.
An indexed document that crosses either limit is removed on the next update.

Extraction runs in the spawned parse-worker pool with the
`REPOWISE_PARSE_TIMEOUT_S` per-file deadline (60 seconds by default, `0`
disables it) and the `REPOWISE_PARSE_WORKER_MEMORY_MB` memory cap (2048 MiB by
default, `0` disables it, applied where the platform supports it). A timeout,
worker crash or extractor exception fails the indexing run, with no retry.
Because workers use `spawn`, the plugin must be importable there: install its
entry point, or list it in `REPOWISE_PLUGINS` in the worker's environment. A
registration made only in the parent process is not enough. Crash recovery
may retry in-flight work, so `extract` must tolerate repeated calls.

## Choosing an implementation

For a "one" seam, `get()` picks, first match wins:

| Order | Source | Example |
|-------|--------|---------|
| 1 | a name the caller passes, such as `--format html` | `report_renderers.get("html")` |
| 2 | `REPOWISE_SEAM_<NAME>` (seam name upper-cased, `-` becomes `_`) | `REPOWISE_SEAM_TEAM_DIRECTORY=backstage` |
| 3 | the last implementation registered with `default=True` | `team_directories.register("backstage", impl, default=True)` |
| 4 | the first implementation registered | the local default |

`REPOWISE_SEAM_<NAME>` is read from the process environment only, never from a
repository's `.repowise/.env`, so a cloned repository cannot choose code to
run. Register with `default=True` only when installing your package should
switch the seam on by itself.

For an "every" seam, registering is enough: `SeamRegistry.all()` returns every
`(name, impl)` pair in registration order. Registering a name that already
exists replaces that implementation.

```python
from repowise.core.report.model import report_sections

for name, section in report_sections.all():
    print(name, section.title)
```

## Testing a plugin

Test your implementations directly, then add one test that loads the plugin
the way repowise does and checks it against every seam contract. Pass your
plugin's `module:register` target to `assert_plugin_passes`; it runs the same
checks as `repowise plugins check`:

```python
from repowise.core.plugin_testing import assert_plugin_passes


def test_plugin_meets_every_contract(monkeypatch):
    monkeypatch.syspath_prepend("src")  # not needed once the package is installed
    assert_plugin_passes("repowise_hello:register")
```

`assert_plugin_passes` raises `AssertionError` listing each failure with its
fix. `check_plugin(target)` returns the same results as `SeamCheck` objects,
and `check_implementation(seam, impl)` checks one object before you register
it, returning a list of `ContractFailure` (`seam`, `name`, `rule`, `fix`).

| Need | Use |
|------|-----|
| A registry with nothing in it | `CLIRegistry()`, `MCPToolRegistry()`, `PipelineHookRegistry()` from `repowise.core.registry` |
| Load plugins again | `repowise.core.registry.plugins.reset()`, then `load_plugins()` |
| Load only your plugin | set `REPOWISE_PLUGINS` with `monkeypatch.setenv` and patch `importlib.metadata.entry_points` to return `[]` |
| What loaded | the `PluginRecord` list from `load_plugins()`: `status`, `error`, `seams` |
| Contract checks | `assert_plugin_passes`, `check_plugin`, `check_implementation` from `repowise.core.plugin_testing` |

```python
import importlib.metadata

from repowise.core.registry import plugins


def test_plugin_loads(monkeypatch):
    monkeypatch.syspath_prepend("src")  # not needed once the package is installed
    monkeypatch.setenv(plugins.ENV_VAR, "repowise_hello:register")
    monkeypatch.setattr(importlib.metadata, "entry_points", lambda **kw: [])
    plugins.reset()
    try:
        [record] = plugins.load_plugins()
        assert record.status == "loaded", record.error
        assert "report-section:hello" in record.seams
    finally:
        plugins.reset()
```

Seams are process-wide: a section or sink your test registers stays registered
for later tests in the same process. The repository's own test for the example,
[`tests/unit/registry/test_example_plugin.py`](../../tests/unit/registry/test_example_plugin.py),
shows how to restore each registry afterwards.

## Stability

These contracts hold for every 0.64.x patch release. A plugin built against
0.64.0 keeps working on any later 0.64.x:

- the `evidence-source` seam ([Writing an evidence source](#writing-an-evidence-source)):
  `EvidenceSource`, `SourceRequest`, `SourceBatch`, `SourceNotDue`,
  `SourceUnavailable`, `SourceRefused`, and the cursor, commit and class rules
- the `issue-source` seam ([Writing an issue source](#writing-an-issue-source))
- the [`repowise-evidence-v1`](../architecture/runtime-evidence.md#the-repowise-evidence-v1-document)
  document: its kinds, fields and units
- the [error export formats](../architecture/runtime-evidence.md#error-files-as-the-tracker-wrote-them)
  `evidence add` reads, such as the `repowise-sentry` export
  (`"repowise_sentry_export": 1`), Sentry event JSON and OTLP/JSON traces and logs
- [plugin settings](#settings-for-a-plugin): `plugin_setting`,
  `register_settings`, and the `plugins.<plugin>.<name>` keys and
  `REPOWISE_PLUGIN_<PLUGIN>_<NAME>` variables they read

A patch release adds to them only: a new optional `SourceBatch` field, a new
evidence kind, a new optional v1 field. Additive changes (a new seam, a new
optional field) never change `PLUGIN_API_VERSION`.

A breaking change waits for a minor release, bumps `PLUGIN_API_VERSION` (1 in
0.64) and is named in [CHANGELOG.md](../CHANGELOG.md). Breaking means adding,
removing or renaming a protocol method or required attribute, changing a
method's parameters or a field's meaning, refusing a well-formed document that
read before, and changing which exceptions reach the caller. This holds for
every registry and seam, not only the contracts listed above.

Set `MIN_PLUGIN_API_VERSION` to the oldest API version your plugin works
with. repowise refuses a plugin whose minimum is newer than its own API. To
keep a plugin off an API it was not built for, bound the repowise version in
its package metadata (`repowise>=0.64,<0.65`), which pip enforces at install.
After upgrading repowise, run `repowise plugins check` to confirm each
implementation still matches its seam.

## Proposing a new seam

When the point you need to extend has no seam, open an issue before any code.
Describe:

- the contract: the protocol or callable an implementation provides,
- when it runs and whether repowise uses one implementation or every one,
- what a failure does: propagate, log and continue, or mark a result unknown,
- the local default that ships in core.

Core contributors add seams following
[pluggable-storage.md](../architecture/pluggable-storage.md#adding-a-new-seam).
