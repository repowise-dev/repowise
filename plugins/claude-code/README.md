# Repowise Plugin for Claude Code

Gives Claude Code deep understanding of your codebase — architecture, ownership,
hotspots, dependencies, architectural decisions, and a defect-validated
code-health score. Claude answers *"why does auth work this way?"* instead of
*"here's what `auth.ts` contains"* — with fewer greps, fewer file reads, and
lower cost per query.

## Install

### From the marketplace

```shell
/plugin marketplace add repowise-dev/repowise
/plugin install repowise@repowise
```

### Local development

```shell
claude --plugin-dir ./plugins/claude-code
```

## Quick start

After installing the plugin, run:

```
/repowise:init
```

Claude walks you through everything: installing repowise, choosing a mode,
configuring your LLM provider, and indexing your codebase. Once indexed, the
MCP tools and skills activate automatically.

## What you get

### Five intelligence layers

Graph (tree-sitter dependency graph, 31 languages) · Git (hotspots, ownership,
co-change, bus factor) · Docs (LLM-generated wiki + semantic search) · Decisions
(architectural rationale mined from five sources) · Code Health (1–10
defect-validated score from deterministic markers).

### Slash commands

| Command | What it does |
|---------|-------------|
| `/repowise:init` | Interactive setup — installs repowise, asks your preferences, indexes your codebase |
| `/repowise:status` | Health check — sync state, page counts, provider info |
| `/repowise:update` | Incremental update — sync the index with recent code changes |
| `/repowise:search` | Search the codebase wiki (fulltext, semantic, or symbol) |
| `/repowise:ask` | Cited, synthesised answer to a codebase question (LLM call) |
| `/repowise:context` | Triage card for files/modules/symbols (layer, hotspot, freshness) |
| `/repowise:symbol` | Read one symbol body with live-verified line bounds |
| `/repowise:reindex` | Rebuild the vector store (re-embed; no LLM calls) |
| `/repowise:health` | Code-health KPIs, lowest-scoring files, refactoring targets, trends |
| `/repowise:coverage` | Ingest or inspect coverage reports (lights up untested hotspots + per-test map) |
| `/repowise:impacted-tests` | Tests whose coverage intersects a change (commit / range / staged) |
| `/repowise:risk` | Repo-relative review priority plus a supporting diff-shape score |
| `/repowise:security` | Full-history secret scan (`repowise security scan --history`) |
| `/repowise:dead-code` | Unreachable files, unused exports, zombie packages by confidence |
| `/repowise:export` | Export wiki pages or a Structurizr architecture model |
| `/repowise:decision` | List, inspect, add, or confirm architectural decisions |
| `/repowise:why` | Why the code is shaped this way (decisions + archaeology) |
| `/repowise:doctor` | Diagnose (and optionally repair) the setup, keys, and index drift |

### Automatic skills

Claude uses these when relevant — no slash command needed:

- **Codebase exploration** — sends exact names to Grep, Glob and Read, and questions about how code works, its callers, impact and history to `get_answer` / `get_context` / `get_risk` / `get_why` / `search_codebase`.
- **Pre-modification check** — calls `get_risk` (and `get_health` for refactors) before editing to assess blast radius.
- **Change review** — for a PR / branch / working-tree diff, combines `get_change_risk` (whole-change score) with `get_risk`'s per-file `directive` block (will-break / missing co-changes / missing tests).
- **Code health** — answers quality / complexity / "what to refactor" via `get_health`.
- **Architectural decisions** — queries `get_why` for the *why* before architectural changes.
- **Dead-code cleanup** — uses `get_dead_code`, conservatively, during cleanup.
- **Settings** — lists, explains and (after asking you) changes Repowise settings with `repowise config`.

### MCP tools (10 flagship, `list_repos` in a workspace)

Registered automatically when the plugin is enabled. Claude Code's default
single-repo surface is the ten flagship tools below; a workspace adds
`list_repos` (see
[MCP_TOOLS.md](../../docs/agent/MCP_TOOLS.md)):

| Tool | What it answers |
|------|-----------------|
| `get_overview` | Architecture summary, module map, entry points, git health |
| `get_answer` | Cited, synthesised answer to a code question + a calibrated confidence |
| `get_context` | Triage card (docs, signatures, hotspot bit, callers, decisions) for files/modules/symbols |
| `get_symbol` | Restores an omission ref (`repowise#<hex>`); for a `path:start-end` a reply names, Read the range |
| `search_codebase` | Hybrid code search — `mode="auto"` routes identifiers to indexed symbols, paths to files, prose to semantic wiki search |
| `get_risk` | Per-file hotspot, dependents, co-changes, owners; PR `directive` block with `changed_files` |
| `get_change_risk` | Health delta of a change, its size-and-spread percentile and the touched files' bug-fix record |
| `get_why` | Architectural decisions — search, path-anchored, or health dashboard |
| `get_dead_code` | Unused/unreachable findings tiered by confidence |
| `get_health` | 1–10 code-health score and marker findings per file |

## Setup modes

| Mode | What you get | Requirements |
|------|-------------|-------------|
| **Default (keyless)** | Graph + Git + Code Health + Dead Code + a full wiki rendered from structure | Nothing |
| **Model-written wiki** | Same, with LLM-written pages and decision mining | Provider key |
| **Local (Ollama)** | Model-written wiki, fully offline | Ollama running |

The keyless default makes zero LLM calls and still produces a complete wiki; a
provider key changes who writes the pages, not whether you get them, and that
layer can continue in the background. Run `/repowise:init` and Claude helps
you choose.

## Proactive context (hooks)

The main hooks the plugin registers to run `repowise-augment`:

- **`SessionStart`** (`startup|resume|clear`) — emits live index-freshness /
  trust context at session start.
- **`SubagentStart`** — gives each subagent in an indexed repo the
  call-repowise-first steer, since subagents never get `SessionStart`.
- **`PostToolUse`** after
  `Grep|Glob|Read|Edit|Write|mcp__.*[Rr]epowise.*__.*` —
  stays silent unless it has something asymmetric to add (rescuing a
  zero-result grep with the closest indexed symbol, ranking a flood of
  matches by graph centrality, flagging a stale read, or recording
  read-after-served MCP traffic).

A `PreToolUse` hook on `Bash|PowerShell` runs `repowise-rewrite`, which wraps a
recognized noisy command (tests, builds, git, searches) in `repowise distill`
so the agent sees errors first and a short summary. It follows your Claude Code
rules for the command as written: a command your deny or ask rules match is
left alone, and one your allow rules cover runs without a prompt. With no rule,
read-only commands (git status/log/diff, searches, listings) run without a
prompt and the rest ask. A rewrite never prompts more than your permission
mode, so in `auto` and `dontAsk` a command that would ask passes through
unchanged. There, a `PostToolUse` hook on `Bash|PowerShell` shortens a long
output after the command ran, in a repo that said yes to the `repowise init`
question. Allow a test or build command (for example
`Bash(pytest:*)`) to keep it distilled without a prompt. A repo turns it off with
`repowise hook rewrite uninstall` or `distill.commands.enabled: false` in
`.repowise/config.yaml`.

No LLM, no network. (`repowise init` installs the same hooks in
`~/.claude/settings.json`; running both is safe — duplicate enrichment is
de-duplicated.)

## Requirements

- Python 3.11+
- Git (for the git-intelligence layer)
- The `repowise` CLI on PATH (`/repowise:init` installs it)

## Troubleshooting

**MCP tools not connecting:** run `/repowise:init` — the plugin auto-registers the
MCP server, but the `repowise` binary must be installed and on PATH.

**`pip install` fails on Windows:** try `python -m pip install repowise`.

**Semantic search / `get_answer` returns nothing:** the wiki may be
template-rendered (no embeddings). Run `/repowise:reindex`, or `repowise generate`
to upgrade pages with a model.

**Stale results after code changes:** run `/repowise:update`.

## What this plugin runs and sends

The plugin itself is Markdown (commands and skills), a `hooks.json` and an
`.mcp.json`. Everything it runs comes from the `repowise` CLI you install with
pip:

- **MCP server:** `.mcp.json` starts `repowise mcp`, which reads the index in
  your repo's `.repowise/` folder.
- **Hooks:** the three hooks run `repowise-augment` when it is on PATH and do
  nothing otherwise. They read the local index only.

Network traffic from the `repowise` CLI and MCP server:

- **Anonymous usage telemetry** to `https://api.repowise.dev/telemetry/events`:
  command and tool names, coarse counts and timings, and an anonymous install
  id. Never source code, file paths, repo or symbol names, or query text. Turn
  it off with `DO_NOT_TRACK=1` or `REPOWISE_TELEMETRY_DISABLED=1`; details in
  [docs/reference/TELEMETRY.md](https://github.com/repowise-dev/repowise/blob/main/docs/reference/TELEMETRY.md).
- **Your model and embedding provider**, only if you configure one: page
  generation in `init` and `update`, and `get_answer`, send code excerpts and
  your question to that provider. With no provider configured nothing is sent,
  and `get_answer` answers from local retrieval.
- **Version checks and downloads:** the CLI reads the latest version from PyPI,
  and `repowise serve` downloads its web UI from the project's GitHub release.
- **repowise.dev**, only when you run an account command yourself
  (`repowise login`, `repowise publish`, or sending feedback).

## License

AGPL-3.0, same as repowise. See the [repository](https://github.com/repowise-dev/repowise).
