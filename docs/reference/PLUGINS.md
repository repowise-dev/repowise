# Plugins

This page helps you connect repowise to the systems your code runs in and is
tracked in (an error tracker, the production database, an issue tracker), so
your agent sees what the code does in production and which changes fixed real
bugs. It also shows how to build your own plugins on repowise.

This page is about Python plugins. The agent plugins for Claude Code,
Codex and Cursor, which add slash commands, skills and hooks to your agent,
are in [Agent integrations](../agent/INTEGRATIONS.md) and
[Claude Code slash commands](../agent/CLAUDE_CODE_COMMANDS.md).

## Build on Repowise

A plugin is a Python package that repowise imports at startup. With one you
add your own integrations, agent tools, report sections and access rules, and
ship them as a package, without forking repowise. Plugins run inside the
repowise process with its full privileges, so install only plugins you trust.

### Seams

A seam is a named point where repowise uses an implementation you register.
For a "one" seam you choose the implementation with `REPOWISE_SEAM_<NAME>`.
For an "every" seam, registering is enough. The
[extension points catalog](PLUGINS_REFERENCE.md#extension-points-catalog) has
each seam's registry, timing, failure rule and source file.

| Seam | Use it to |
|------|-----------|
| `cli-command`, `mcp-tool`, `pipeline-hook`, `llm-provider`, `embedder` | Add commands, agent tools, phase callbacks and model providers ([registries](PLUGINS_REFERENCE.md#registries)) |
| `storage-migration` | Create and change your own tables ([storage revisions](PLUGINS_REFERENCE.md#storage-revisions)) |
| `event-sink` | Deliver events (component moves, new high security findings, health regressions, new production errors) |
| `index-persistence` | Write your own records inside each index write's transaction |
| `report-section`, `report-renderer` | Add a section to `repowise report`, or write it in another format |
| `first-look-section` | Add a section to `repowise report repo` |
| `change-outcome`, `change-metadata` | Supply outcomes and metadata for change records |
| `profile-format` | Read a profile or benchmark file format in `repowise evidence add` |
| `evidence-source` | Fetch runtime evidence from a service ([guide](PLUGINS_REFERENCE.md#writing-an-evidence-source)) |
| `issue-source` | Link commits to tracker issues ([guide](PLUGINS_REFERENCE.md#writing-an-issue-source)) |
| `suspect-signal` | Add a signal to `repowise suspects` |
| `advisory-source` | Read an advisory file for `repowise packages import` |
| `document-extractors` | Turn an unsupported file type into Markdown ([rules](PLUGINS_REFERENCE.md#document-extractors)) |
| `team-directory` | Read team membership for declared owners |
| `authenticator`, `authorizer` | Sign in callers of `repowise serve` and decide what they reach ([guide](PLUGINS_REFERENCE.md#authenticator-and-authorizer)) |
| `chat-tools`, `chat-store`, `chat-hooks`, `chat-dataset`, `chat-view` | Change chat's tools, storage, turn hooks, datasets and views |

### Start

```bash
repowise plugins new event-sink --name alerts
pip install -e repowise-alerts
```

`repowise plugins new` writes a package for `authorizer`, `event-sink`,
`evidence-source`, `issue-source`, `mcp-tool` or `report-section`. It has a
working stub, a contract test, a README and an `AGENTS.md` that walks you (or
a coding agent) through finishing it, with the seam's contract copied from the
repowise you have installed. For another seam, start from
[`examples/plugins/hello`](../../examples/plugins/hello/) and the
[reference](PLUGINS_REFERENCE.md).

### Test

```bash
repowise plugins check
pytest
```

`repowise plugins check` checks every registration of every loaded plugin
against its seam's contract without calling it, so it needs no service or
credentials. It prints each broken rule with its fix and exits 1 on a failure.
The generated test runs the same checks through `assert_plugin_passes`. See
[Check the contracts](PLUGINS_REFERENCE.md#check-the-contracts) and
[Testing a plugin](PLUGINS_REFERENCE.md#testing-a-plugin).

### Ship

Build a wheel and publish it to any package index, PyPI or your own private
index. Users install it into the environment repowise runs from, and repowise
finds it through its `repowise.plugins` entry point with no other setup.

```bash
python -m build
python -m twine upload dist/*    # add --repository-url for a private index
pip install --index-url https://pypi.example.com/simple repowise-alerts
```

The wheel file installs directly too. Naming and listing your plugin are in
[Publishing](#publishing).

### Stability

`PLUGIN_API_VERSION` (1 in 0.64) is the version of the plugin API. Within a
minor release, such as every 0.64.x, a seam or registry only gains things, so
a plugin built on 0.64.0 keeps working. The evidence-source and issue-source
seams, the `repowise-evidence-v1` document, the error export formats and
plugin settings are guaranteed contracts for the whole minor. A breaking
change waits for the next minor, bumps `PLUGIN_API_VERSION` and is named in
[CHANGELOG.md](../CHANGELOG.md). Set `MIN_PLUGIN_API_VERSION` in your module
to the oldest API your plugin works with, and run `repowise plugins check`
after each upgrade. [The version policy](PLUGINS_REFERENCE.md#stability) says
what counts as breaking.

Need a seam that does not exist yet? See
[Proposing a new seam](PLUGINS_REFERENCE.md#proposing-a-new-seam).

## Connect your running system

Connected to production, repowise also shows what your code does when it
runs, and your agent answers with it. `repowise plugins` lists these under
Available, the ones this repository gives a reason for first, with the reason
(`sentry-sdk in requirements.txt`). `repowise next`, the dashboard's Setup and
Settings > Plugins pages, and the setup pass (`repowise next --prompt setup`)
suggest the same ones with their commands.

| Connect | What you get | Suggested when | Install |
|---|---|---|---|
| [Sentry](#sentry) | Each production error names the function it was raised in, the route it broke and the tests that cover it. | Production code declares a Sentry SDK | `repowise plugins add sentry` |
| [OpenTelemetry](#opentelemetry-built-in) | Each production error your services report names the function it was raised in and the route it broke. | Production code declares an OpenTelemetry SDK | Built in |
| [Postgres](#postgres) | Each function shows the database time it costs in production, and a query run once per item in a loop is named as N+1. | Production code declares a Postgres driver, or calls PostgREST | `repowise plugins add postgres` |
| [Linear](#linear) | A commit tied to a Linear bug counts as a fix in prior defects, change risk and health, even when its message never says fix. | Add it when your bugs live in Linear | `repowise plugins add linear` |
| [GitHub or GitLab issues](#github-and-gitlab-issues-built-in) | A commit linked to a bug or incident issue counts as a fix in prior defects, change risk and health. | The repository has a GitHub or GitLab remote | Built in |

Each plugin from this repository connects in three steps. Install it, save its token with
`repowise config set-secret`, then run its first sync, which says what it
stored. Restart your agent's MCP server after an install, since it reads
plugins when it starts.

### Plugins from this repository

Maintained here, under [`plugins/`](../../plugins/), each on its own version
line and tested against every change to repowise. repowise-postgres,
repowise-sentry and repowise-documents need repowise 0.64 or later.

#### Sentry

[repowise-sentry](../../plugins/repowise-sentry/) reads a Sentry project's
unresolved issues and each one's latest event, and stores each window since
the last sync as a production `error_event` run, every group placed on the
function that raises it. With the same settings, a commit Sentry records as
resolving an error counts as a fix in prior defects, change risk and health.

```bash
repowise plugins add sentry
repowise config set plugins.sentry.org acme
repowise config set plugins.sentry.projects api
repowise config set-secret REPOWISE_PLUGIN_SENTRY_TOKEN   # an internal-integration token with org:read, project:read, event:read
repowise sources sync --source sentry
```

Set `plugins.sentry.runtime_root` when the deployed code lives outside the
checkout (a container's `/app`). The token's scopes, setting the release to
the commit SHA and the EU region are in its
[README](../../plugins/repowise-sentry/README.md).

#### Postgres

[repowise-postgres](../../plugins/repowise-postgres/) reads
`pg_stat_statements` through a read-only role and stores each window since the
last sync as a production `statement_stats` run, joined to the function that
issues each statement.

```bash
repowise plugins add postgres
repowise config set-secret REPOWISE_PLUGIN_POSTGRES_URL   # the read-only role's postgresql:// URL
repowise sources sync --source postgres
```

Creating the role and loading `pg_stat_statements` are in its
[README](../../plugins/repowise-postgres/README.md). This plugin reads your
production database. The `repowise[postgres]` extra is a different thing,
which keeps repowise's own index in PostgreSQL
([Large monorepos](../scale/LARGE_MONOREPOS.md#2-choose-the-database)).

#### Linear

[repowise-linear](../../plugins/repowise-linear/) links commits to Linear
issues, by the identifier in the message or the pull request Linear's GitHub
or GitLab integration attached. Labels decide which issues are bugs.

```bash
repowise plugins add linear
repowise config set-secret REPOWISE_PLUGIN_LINEAR_TOKEN   # a personal API key with read access
repowise config set plugins.linear.teams '["ENG"]'        # optional: the team keys commits name
repowise sources sync --source linear
```

Settings and how bugs are decided: its
[README](../../plugins/repowise-linear/README.md).

#### PDF and Word documents

[repowise-documents](../../plugins/repowise-documents/) reads the text of
`.pdf` and `.docx` files, so search and answers reach it with a section per
PDF page or Word heading, cited by the original path (`docs/spec.pdf#page-2`).
Without it those files are skipped. It needs no settings.

```bash
repowise plugins add documents
repowise init      # index again, so the files already in the repository are read
```

After that, `repowise update` reads a PDF or Word file when it changes.
Installing it is the opt-in: repowise reads no PDF or Word file until it is
installed. To leave some out, exclude them (`*.pdf` in `exclude_patterns`),
which applies before any text is read. A PDF is read up to its first 500
pages, and a file over 10 MiB is skipped. A file that cannot be read gives an
empty document and a warning naming it, and the run carries on. Scanned PDFs
have no text layer and come out empty. The output format is in its
[README](../../plugins/repowise-documents/README.md).

### GitHub and GitLab issues, built in

repowise ships one issue source, `forge`, so you need no plugin when your bugs
live in the repository's own GitHub or GitLab project. Give it a token that can
read pull or merge requests and issues, then sync:

```bash
gh auth token | repowise config set-secret REPOWISE_PLUGIN_FORGE_TOKEN   # or a GitLab token with read_api
repowise sources sync --source forge
```

A commit linked to a `bug` or `incident` issue then counts as a fix in prior
defects, change risk and health, once per issue per file. How commits are matched to issues, which
labels count as bugs, and how to point it at a self-managed host are in
[Issues from GitHub and GitLab](PLUGINS_REFERENCE.md#issues-from-github-and-gitlab).

### OpenTelemetry, built in

repowise reads the OTLP/JSON the Collector's `file` exporter writes, so there
is nothing to install. Add `file` to the exporters your traces pipeline lists,
then store what it wrote:

```bash
repowise evidence add traces.json --runtime-root /app
```

The Collector snippet, traces already in Grafana Tempo, and setting the
service version to the commit SHA are in
[Connect your error tracker](../layers/RUNTIME_EVIDENCE.md#connect-your-error-tracker).

### Install and configure a plugin

`repowise plugins add` installs a plugin into the environment repowise runs
from (uv tool, pipx, a virtualenv or conda), then lists the settings it still
needs and the command that verifies it. Installing by hand works too, as long
as it lands where repowise runs (`pip install repowise-linear` in repowise's
own environment).

```bash
repowise plugins add linear
repowise plugins
```

Each plugin shows its status, such as `loaded` or `failed` with the error,
and lists any missing settings with the command that sets each. Plain settings
go in `.repowise/config.yaml`. A secret such as a token is saved by
`repowise config set-secret`, which asks for it without showing it and keeps it
in the git-ignored `.repowise/.env`. An agent hands that command to you to run
in your own terminal. A URL a token is sent to (a destination setting) is read
only from the variable you export, never from the repository's files.

A source that fetches from another system (an issue tracker, a metrics
service) runs once its required settings have a value. Run it by hand, or let
`repowise update` run it for you. `repowise init` runs the issue sources before
its first index, so with a source configured before init the first index counts
linked bugs:

```bash
repowise sources sync
repowise sources sync --source linear
```

A failing source prints one line and the init or update carries on. The web
UI's Settings > Plugins page shows the same listing, with a Sync now button
for each configured source.

More detail: [settings for a plugin](PLUGINS_REFERENCE.md#settings-for-a-plugin),
[the listing and its JSON](PLUGINS_REFERENCE.md#check-it-loaded), and
[syncing a source](PLUGINS_REFERENCE.md#syncing-a-source).

### Community plugins

Plugins built and maintained outside this repository. Each is owned by its
author, so read its README for install steps and supported versions.

| Plugin | Uses | What it does |
|--------|------|--------------|
| [repowise-markitdown-plugin](https://github.com/digimangos/repowise-markitdown-plugin) | `document-extractors` | Indexes PDFs through Microsoft's MarkItDown, with results cited by the original PDF path |

To list yours, open a pull request that adds a row here. To find others,
search GitHub for the `repowise-plugin` topic or PyPI for the
`repowise-plugin` keyword.

## Write your own plugin

Ideas for a first plugin, and the smallest one written by hand.

### What a plugin can do

| Idea | Uses | What it does |
|------|------|--------------|
| Slack or Teams notifier | `event-sink` | Posts events (a new secret, a health regression, a new production error, an ownership shift) to a channel |
| Webhook or SIEM forwarder | `event-sink` | Sends each event as CloudEvents JSON to an HTTP endpoint or a log pipeline |
| Self-hosted model gateway | `llm-provider` | Routes wiki generation and chat through your own model gateway |
| Local embedding model | `embedder` | Embeds pages with a model that runs on your machines |
| LDAP or Okta teams | `team-directory` | Reads team membership from your directory for declared ownership |
| SSO for `repowise serve` | `authenticator` | Accepts your identity provider's tokens on the HTTP API |
| Jira or another tracker's issues | `issue-source` | Links commits to your tracker's issues (GitHub and GitLab issues are built in, Linear is [`repowise-linear`](#linear)), so a commit tied to a Bug counts as a fix in prior defects, change risk and health, and decisions and changes show the issue |
| Internal vulnerability feed | `advisory-source` | Reads advisories from your own feed for `repowise packages import` |
| Compliance report section or format | `report-section`, `report-renderer` | Adds evidence your auditors ask for, or writes the report in their text format |
| Internal API as an agent tool | `mcp-tool` | Gives agents a read-only tool that queries an internal service |
| Team shortcut command | `cli-command` | Wraps a repowise workflow your team runs often in one command |
| Phase timings | `pipeline-hook` | Records when each index phase starts and ends and sends the timings to your metrics system |
| Database statement statistics | `evidence-source` | Reads a database's statement statistics on a schedule and stores them as production `statement_stats` runs. For Postgres, use [`repowise-postgres`](#postgres) |
| Production errors | `evidence-source` | Reads an error tracker's issues on a schedule and stores them as production `error_event` runs, each placed on the function that raised it. For Sentry, use [`repowise-sentry`](#sentry) |
| Extract an unsupported document type | `document-extractors` | Converts another file type (slides, spreadsheets, diagrams) to Markdown for the existing ingestion path. For PDF and Word, use [`repowise-documents`](#pdf-and-word-documents) |

### A complete example

The smallest plugin adds one CLI command. The same package is in
[`examples/plugins/hello`](../../examples/plugins/hello/), with an MCP tool,
an event sink and a report section on top.

1. Write a module with a `register()` function. repowise calls it once per
   process, with no arguments.

   ```python
   # src/repowise_hello/__init__.py
   import click

   from repowise.core.registry import register_command


   @click.command("hello")
   def hello_command() -> None:
       """Say hello."""
       click.echo("hello")


   def register() -> None:
       register_command(hello_command)
   ```

2. Declare an entry point in the `repowise.plugins` group. The value is a
   module (imported, nothing called) or `module:callable` (imported, then
   called).

   ```toml
   # pyproject.toml
   [project]
   name = "repowise-hello"
   version = "0.1.0"
   dependencies = ["repowise>=0.59"]

   [project.entry-points."repowise.plugins"]
   hello = "repowise_hello:register"
   ```

3. Install it and check it loaded.

   ```bash
   pip install -e .
   repowise plugins
   repowise hello
   ```

Register inside `register()`, not at module import time, so a test can import
your module without side effects. To try a module without installing it, see
[Loading a plugin](PLUGINS_REFERENCE.md#loading-a-plugin).

### Publishing

1. Name the distribution `repowise-<thing>` (for example `repowise-backstage`)
   and the import package `repowise_<thing>`, so users find it and it does not
   collide with repowise's own `repowise` namespace.
2. Depend on `repowise` with a lower bound on the version you tested against.
3. Build and upload it as in [Ship](#ship).
4. In your README, give the install line, the seam names or commands you add,
   and any `REPOWISE_SEAM_<NAME>` value a user sets.
5. Add the `repowise-plugin` keyword to your `pyproject.toml` and the
   `repowise-plugin` topic to your GitHub repository, so people searching for
   plugins find it. A package from `repowise plugins new` already has the
   keyword.
