# The dashboard

Use this page to find the dashboard view that answers your question.
`repowise serve` starts the API on `http://localhost:7337` and the local web
dashboard on `http://localhost:3000`. Both read the same `.repowise/wiki.db`
the CLI and MCP server read. Nothing leaves your machine, and no view calls an
LLM unless you click something that says it will (Chat, refactoring code
generation, doc regeneration).

```bash
repowise serve                       # API on :7337, dashboard on :3000
repowise serve --port 8080           # move the API
repowise serve --ui-port 3001        # move the dashboard
repowise serve --no-ui               # API only
```

The dashboard needs Node >= 20. Without it, `serve` falls back to API-only.

The URL shape is `/repos/<repo-id>/<view>`. Every view, including its tab
state, is directly linkable.

## Two modes, and what changes between them

Without a model, `repowise init --no-prose` builds the documentation from
code. Everything derived from the AST, the dependency graph, and git history
works either way. The views that read written pages are the difference:

| Needs a model or an embedder | Works on any indexed repo |
|---|---|
| Chat (needs a provider), semantic Search (needs an embedder) | Docs, Doc freshness, Present mode, Overview, Architecture, Knowledge Graph, Code Health, Refactoring, Production, Review, Tests, Security, Files, Symbols, Commits, Ownership, Decisions, Stats, Usage, Settings, all Workspace views |

`repowise generate` adds written documentation and
`repowise reindex --embedder <name>` adds semantic search. An Index only repo
(`init --mode fast`) has no documentation until `repowise update --full`
builds it. Every upgrade works in place.

## Overview

`/repos/<id>/overview`

**Answers:** what is this repo, and what should I look at first?

The landing view. It opens on the health score and band, hotspot health,
security findings, test coverage, single-author files and documentation pages,
each linking to its page, and one line on what moved in the last 7 days. While
an essential setup step is open, a compact card names it. Then come **Since you
looked**, **Do next** with its top three items, each opening to why it is
listed and a "Copy prompt" button, and the ask box. When Do next holds something marked "Now", such as a
live credential in the code, it comes first.

**Since you looked** says what changed. It opens on the
repository model's summary once it is written. Without one it shows up to three
groups of related changes, or the largest changes, then what might break per
component with how many changes were checked. The components that changed most
and the shape of the code are folded under **Explore by component**
(see [Since you looked](../layers/CHANGES.md#since-you-looked)). Pick the
window (since last visit, 7 days, 30 days) and Plain or Technical. The browser
keeps, per repository, how far the changes had got when it last showed you a
briefing. On a return visit the panel opens on the changes indexed since, in
place of the 7-day line, including ones merged earlier that arrived later (a
release branch merged in).

## Review

`/repos/<id>/review`

**Answers:** what does this change reach, and where should I look first?

Pick uncommitted work, a branch or a commit. A map shows the modules it reaches, one
column per import step: thicker lines carry more files, and red dots are files in poor
health. Pick a module to list its files. Under the map are the tests to run, the files
to look at first and who to ask. **Copy review prompt** and **Copy test prompt** hand
the work to your agent, and the health check is under **More**.

Reference: [Change risk](../layers/CHANGE_RISK.md).

## Docs

`/repos/<id>/docs`

**Answers:** how does this system work, in prose someone can read?

<img src="../../.github/assets/dashboard/docs-page.png" alt="Repowise docs reader: page tree on the left, the generated repository overview in the center, with its outline and related pages on the right" width="100%" />

The generated wiki, with a page tree, mermaid diagrams, code blocks that link
into the file views, confidence and freshness badges, backlinks, and a
regenerate action for one page. `⌘K` / `Ctrl+K` jumps between pages. The
**Reference** tab above a module page shows the material written for search
and agents. Human notes you attach to a page survive regeneration.

### Present mode (the hidden one)

**Present** in the docs **More** menu turns the wiki you already have
into a short full-screen deck, with no LLM call. It appears when the repo has a
`repo_overview` page, and `?present=deck` in the URL makes the deck shareable.
The deck runs from the title and architecture diagram, through one slide per
major part (up to six), to one end-to-end flow and where to start reading.
Every slide links back to its page with "Open in docs". The keys are listed
under [Keyboard](#keyboard).

### Doc freshness

`/repos/<id>/docs/coverage`

**Answers:** which docs still describe the code, and which have drifted?

A coverage donut, a drift banner when pages fall behind the code, a per-page
freshness table, and a confidence-by-freshness matrix. Use it to decide what
to regenerate.

## Architecture

`/repos/<id>/architecture`

**Answers:** what talks to what?

<img src="../../.github/assets/dashboard/architecture-page.png" alt="Repowise architecture map: every file grouped into the communities it depends on most, with a band for each strong link between communities" width="100%" />

Four tabs, with the view in `?view=`:

- **Map** (default): the dependency graph. `?view=files` (default) draws
  each file grouped into its community and `?view=tree` lists the same files
  as an outline. `?signal=dead` or `?signal=hot` lights dead code or hot
  files, and `?module=` or `?community=` narrows the file graph. Select a file
  to see what it imports and what imports it.
- **Coupling** (`?view=coupling`): files that keep changing together without
  an import edge between them.
- **Third-party** (`?view=packages`): the declared third-party dependency
  registry.
- **Symbols** (`?view=symbols`): the symbol index, covered below.

All of it is computed from the parse and git history.

## Knowledge Graph

`/repos/<id>/knowledge-graph`

**Answers:** where does this file or symbol sit in the whole system?

A continuous-zoom canvas over the full graph, from the repo down through
modules and files to symbols. `?focus=<node>` lands zoomed on one node.
Click a folder, a layer or the repo to open its panel. It names up to eight entry
point files inside and counts the rest. Each opens the walkthrough that starts in it,
or its file page when there is none.

A repository whose deploy files start several connected services opens on **Services**
first: what the files start, the queues and stores between, and the outside systems, on
the same page as the workspace System Map. **Code** switches to the canvas
(`?view=code`). A repository that opens on the canvas has the same switch when two of its
parts are connected, such as a web app that calls a server beside it
(`?view=services`). With [`contracts.in_repo`](../reference/CONFIG.md#the-contracts-block)
off, the page is the canvas alone. In a workspace, each repository's page shows its
own services only, and links to the System Map for callers in other repositories.

The **Since you looked** switch lights the components that changed most in a
window (at most 7, never more than half of those touched) and keeps every
other card faint. Their layers and folders stay at full strength, so you can
zoom toward them. A panel lists the lit components. Selecting a lit card shows
its changes and what might break in it. The Overview's component links open
this mode (`?since=true&window=7d&component=<name>`).

## Code Health

`/repos/<id>/code-health`

**Answers:** which files have the strongest defect indicators, and why?

<img src="../../.github/assets/dashboard/code-health.png" alt="Repowise code health: the overall score, how it ranks against real bug-fix history, and KPI cards for files, maintainability, performance and hotspot health" width="100%" />

Tabs behind `?tab=` (the label shown, then the id):

- **Map** (`map`, default): the defect score, then the code health map, which
  a lens switcher recolors by health, maintainability, performance or churn.
  Below sit the ranked hotspot table (sortable by bus factor, filterable to
  single-owner files) and the score trend.
- **Findings** (`findings`): the fix-next queue of marker findings, filterable
  by dimension and severity, with function-level panels.
- **Dead code** (`dead-code`): unreachable files, unused exports, and zombie
  packages, tiered by confidence.

Two header controls filter the Map and Findings tabs: scope (all code or
production only) and what the score counts (everything, or code shape only).

Clicking a file opens the health drawer with its markers, owners, churn,
dependents, score trend and **bug history** (see
[Bug History](../layers/BUG_HISTORY.md)). The scoring model is in
[Code Health](../layers/CODE_HEALTH.md).

## Refactoring

`/repos/<id>/refactoring`

**Answers:** given that this file is in trouble, what exactly do I change?

A board of structured plans (Extract Class, Extract Method, Extract Helper,
Move Method, Break Cycle, Split File, Performance Fix), each card with its
evidence, impact, effort and blast radius. Filter by type with `?type=`.
**copy-to-agent** gives a prompt for a coding agent, and **Generate code** is
an opt-in LLM expansion into code plus a diff. Everything else is
deterministic.

Reference: [Refactoring](../layers/REFACTORING.md).

## Production

`/repos/<id>/production`

**Answers:** what does this code do when it runs, and what is worth fixing
because of it?

Error groups placed on the function that raised them, slow routes and
statements, stored profiles ranked by self time, and the ranked performance
causes they confirm, each with its evidence. The open cause is in the URL as
`?opportunity=`. With nothing stored from a running system, the page shows the
causes found from code shape and a card for each suggested plugin or profile
step, with its agent prompt and command.

Reference: [Performance](../layers/PERFORMANCE.md) and
[Runtime evidence](../layers/RUNTIME_EVIDENCE.md).

## Tests

`/repos/<id>/tests`

**Answers:** which risky code do my tests miss?

Coverage from your report, or worked out from the graph when you have none. Files that
change often with no test reaching them come with a prompt for your agent.

Reference: [Test intelligence](../layers/TEST_INTELLIGENCE.md).

## Security

`/repos/<id>/security`

**Answers:** are there secrets or dangerous calls in this code?

Counts by severity and place, then every finding with a prompt for your agent.
**Re-scan** runs the scan again.

Reference: [Security](../layers/SECURITY.md).

## Files

`/repos/<id>/files`, `/repos/<id>/files/<path>`

**Answers:** what is in this file, and should I be careful with it?

A treemap of the repo sized by code volume and colored by health band. Drill
into a file for its overview, doc page, health, coverage, graph neighborhood
and history. `/repos/<id>/modules/<path>` is the same idea one
level up.

## Symbols

`/repos/<id>/architecture?view=symbols`, `/repos/<id>/symbols/<symbolId>`

**Answers:** where is this function defined, who calls it, and how often has it
been broken?

The symbol index, filterable by kind, hot files and **Bug-fixed**. The detail
page shows the signature, the call graph around it, how often it changed and a
**Bug fixes** tile for how often it broke.

## Search

`/repos/<id>/search`

Full-text, symbol, and semantic search over the index, scoped to one repo or
the whole workspace. Semantic results need generated pages; symbol and
full-text search work index-only. `⌘K` opens the same thing as a palette from
anywhere.

## Commits

`/repos/<id>/commits`

**Answers:** what has been happening in this repo, and which changes deserve review?

The commit table led by each commit's health delta, with size and spread,
a code-evolution chart, category breakdowns, and AI-agent provenance badges
with their trend (see [AI attribution](../layers/ATTRIBUTION.md)). The risk
model is in [Change Risk](../layers/CHANGE_RISK.md).

## Changes

`/repos/<id>/commits?view=changes`, `/repos/<id>/changes/<changeId>`

**Answers:** what landed, from which commits, touching which files, and what
its evidence checklist flags?

The "By change" view lists merged pull requests, merge requests and commits,
newest first, filterable by category or "Needs attention". The detail page
lists one Change Record's commits, files, provenance and evidence checklist.
See [Changes](../layers/CHANGES.md).

<a id="contributors"></a>

## Ownership

`/repos/<id>/owners`, `/repos/<id>/owners/<owner>`

**Answers:** who knows this code?

A contributor directory with ownership distribution, bus factor, and a
per-person profile of what they own.

## Decisions

`/repos/<id>/decisions`, `/repos/<id>/decisions/<id>`

**Answers:** why is this code shaped this way?

Architectural decisions with their evidence and a decision graph. Decisions
are mined from history and PR discussion and can be confirmed, edited or added
by hand. Lineage shows successors recorded with
`repowise decision deprecate --superseded-by` and commit reversals (see
[Decisions](../layers/DECISIONS.md)).

## Chat

`/repos/<id>/chat`

<img src="../../.github/assets/dashboard/chat-page.png" alt="Repowise chat: asked which files are riskiest to change, it answers with a table of files and the reason each is risky" width="100%" />

Ask questions against the indexed repo. Answers cite the pages and files they
came from, and you can pick the model. This view always costs LLM tokens and
needs generated pages.

## Stats

`/repos/<id>/stats`

Activity trend, a commit punch card, size class against comparable repos,
and superlatives such as the largest and most-changed file.

## Usage & savings

`/repos/<id>/costs`

**Answers:** what has indexing cost, and what has it saved?

Daily LLM spend, a cost heatmap, provider comparison, and the savings attributed
to `repowise distill` compressing command output before it reaches an agent's
context window.

## Setup

`/repos/<id>/settings/setup`

**Answers:** what is connected, and what could I add next?

The steps in the order `repowise next` takes them: map the code (the index and
the sync hook), connect your agent, written answers, test coverage, and the
running system, with a row for each plugin this repo gives a reason for.
Tuning rows and index maintenance sit below. A keyless index counts as set
up: written answers read as done with the pages built from code, and
connecting a model stays there as an optional upgrade the count never waits
on. Every row has a "Copy prompt for
your agent". A plugin's secret is set in your terminal with
`repowise config set-secret`, so it never passes through the browser.
`/settings/setup` opens the one repository's Setup, or lists each repository
when there are several.

## Settings

`/repos/<id>/settings` for the repo (exclusions, generation options, sync),
`/settings` globally (server connection, LLM provider and keys, webhook, MCP
server config and tool toggles, display preferences).

## Plugins

`/repos/<id>/settings/plugins`

**Answers:** which plugins are installed, are they set up, and when did each
source last sync?

Each plugin shows its state (ready, failed with the error, or not configured
with the command that finishes setup) and its settings. A secret shows only
whether it is set. Each source shows its last sync and a Sync now button,
which runs `repowise sources sync --source <name>`. With no plugin installed,
the page links the [plugin guide](../reference/PLUGINS.md).

## Workspace views

These appear only when repowise is running over a multi-repo workspace. See
[Workspaces](../scale/WORKSPACES.md) for setup.

- `/workspace`: what the workspace is, what changed since your last visit, three
  next steps, and each repo with its health.
- `/workspace/system-map`: search for a service and see who calls it, what it
  calls, its data and queues, and what a change to it can affect, with the file
  and line behind each link.
- `/workspace/conformance`: the architecture score, broken dependency rules,
  rules that match no service, and cycles between services.
- `/workspace/contracts`: API contracts extracted on the producer side matched
  against their consumers, so a breaking change is visible before it ships.
- `/workspace/co-changes`: files in different repos that keep changing in the
  same window.
- `/workspace/report`: the last seven days on one page, to copy or save as a PDF.
- `/workspace/setup`: the setup steps of each repo.

## Keyboard

| Key | Does |
|---|---|
| `⌘K` / `Ctrl+K` | Command palette (jump to a page, file, or symbol) |
| `→` `Space` `PageDown` | Present mode: next slide |
| `←` `PageUp` | Present mode: previous |
| `Home` `End` | Present mode: first / last |
| `Esc` | Close Present mode or the open drawer |

## See also

- [Quickstart](QUICKSTART.md): getting to a first index.
- [User Guide](USER_GUIDE.md): how the CLI, agent and dashboard fit together.
- [MCP Tools](../agent/MCP_TOOLS.md): the same data, for agents.
- [CLI Reference](../reference/CLI_REFERENCE.md): every
  command, including `serve` flags.
