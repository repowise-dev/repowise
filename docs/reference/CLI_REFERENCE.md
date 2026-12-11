# CLI Reference

Every `repowise` command and flag. For a guided introduction, see the [Quickstart](../start/QUICKSTART.md).

Top-level commands (alphabetical): `agents`, `ask`, `attribution`, `augment`, `bot`, `changes`, `check`, `ci-summary`, `components`,
`config`, `context`, `corrections`, `costs`, `coverage`, `dead-code`, `decision`, `delete`, `distill`, `doc-drift`,
`doctor`, `events`, `evidence`, `expand`, `export`, `generate`, `generate-claude-md`, `grammars`, `health`, `hook`, `hosted`,
`impacted-tests`, `init`, `login`, `logout`, `mark`, `mcp`, `next`, `overlap`, `packages`, `pages`, `perf`, `plugins`, `publish`,
`reindex`, `report`, `restyle`, `risk`,
`saved`, `savings`, `search`, `security`, `serve`, `status`, `suspects`, `symbol`, `telemetry`, `uninstall`, `update`,
`watch`, `whats-new`, `whoami`, `why`, `wiki-styles`, `workspace`. `repowise --version` prints the version.
`repowise-augment` and `repowise-rewrite` are separate console scripts (hook entry points, not run by hand).

**Do you need an LLM key?** Usually not; most commands only read the index.

- `init` never needs one: it calls an LLM only with a resolvable provider or `--prose`, else renders from structure.
- LLM callers: `update` (unless `--index-only` or `--no-docs`), `generate`, `restyle`, `watch` (when it regenerates a page), `health --generate-code`, `workspace add --docs`.
- Index-only, no provider: everything else (`search`, `dead-code`, `doc-drift`, `health`, `risk`, `impacted-tests`, `decision`, `coverage`, `security`, `export`, `mcp`, `reindex`, `doctor`, ...).

## Contents

Grouped by task; `PATH` and flags are in each command's section.

- **Indexing:** [`init`](#repowise-init-path), [`update`](#repowise-update-path), [`generate`](#repowise-generate-path),
  [`restyle`](#repowise-restyle-style-path), [`wiki-styles`](#repowise-wiki-styles-path),
  [`watch`](#repowise-watch-path), [`reindex`](#repowise-reindex-path)
- **Querying:** [`search`](#repowise-search-query-path), [`ask`](#repowise-ask-question),
  [`context`](#repowise-context-targets), [`symbol`](#repowise-symbol-symbol_id), [`why`](#repowise-why-query), [shared
  `ask`/`context`/`symbol`/`why` options](#shared-options-ask-context-symbol-why), [`status`](#repowise-status-path),
  [`next`](#repowise-next-path), [`mark`](#repowise-mark-id-status), [`pages retired`](#repowise-pages-retired)
- **Health and risk:** [`health`](#repowise-health-path), [`health check`](#repowise-health-check-revspec),
  [`risk`](#repowise-risk-revspec), [`overlap`](#repowise-overlap), [`dead-code`](#repowise-dead-code-path),
  [`doc-drift`](#repowise-doc-drift-path), [`security`](#repowise-security), [`check`](#repowise-check-revspec), [`ci-summary`](#repowise-ci-summary-dir),
  [`impacted-tests`](#repowise-impacted-tests-revspec), [`coverage`](#repowise-coverage),
  [`evidence`](#repowise-evidence), [`perf profile`](#repowise-perf-profile----command), [`perf measure`](#repowise-perf-measure----command), [`perf check`](#repowise-perf-check),
  [`components`](#repowise-components), [`packages`](#repowise-packages), [`changes`](#repowise-changes),
  [`suspects`](#repowise-suspects), [`events`](#repowise-events), [`report
  assessment`](#repowise-report-assessment-path), [`report estate`](#repowise-report-estate-path)
- **Decisions:** [`decision`](#repowise-decision)
- **Agent wiring:** [`agents`](#repowise-agents), [`generate-claude-md`](#repowise-generate-claude-md-path), [`AGENTS.md`](#agentsmd), [`attribution`](#repowise-attribution)
- **Hooks and distill:** [`distill`](#repowise-distill-command), [`expand`](#repowise-expand-ref),
  [`saved`](#repowise-saved-path), [`savings sync`](#repowise-savings-sync-path),
  [`corrections`](#repowise-corrections-path), [`hook install`](#repowise-hook-install), [`hook
  status`](#repowise-hook-status), [`hook uninstall`](#repowise-hook-uninstall), [`hook stats`](#repowise-hook-stats),
  [`hook backfill`](#repowise-hook-backfill), [`hook rewrite`](#repowise-hook-rewrite-installuninstallstatus), [`hook
  read-skeleton|search-digest|read-reread`](#repowise-hook-read-skeletonsearch-digestread-reread),
  [`hook health-gate`](#repowise-hook-health-gate-installuninstallstatus), [`augment`](#repowise-augment)
- **Server:** [`serve`](#repowise-serve), [`mcp`](#repowise-mcp-path)
- **Workspace:** [`workspace list`](#repowise-workspace-list), [`workspace add`](#repowise-workspace-add-path),
  [`workspace remove`](#repowise-workspace-remove-alias), [`workspace scan`](#repowise-workspace-scan-path), [`workspace update`](#repowise-workspace-update), [`workspace
  set-default`](#repowise-workspace-set-default-alias), [`workspace diagnostics`](#repowise-workspace-diagnostics),
  [`workspace check`](#repowise-workspace-check), [`workspace metrics`](#repowise-workspace-metrics-path), [`workspace
  impacted-tests`](#repowise-workspace-impacted-tests-repopath)
- **Maintenance:** [`doctor`](#repowise-doctor-path), [`grammars fetch`](#repowise-grammars-fetch-dir), [`whats-new`](#repowise-whats-new),
  [`telemetry`](#repowise-telemetry), [`plugins`](#repowise-plugins), [`config`](#repowise-config), [`config hints`](#repowise-config-hints-onoff),
  [`login`](#repowise-login), [`logout`](#repowise-logout), [`whoami`](#repowise-whoami),
  [`hosted`](#repowise-hosted), [`bot`](#repowise-bot),
  [`publish`](#repowise-publish-path), [`delete`](#repowise-delete-repo_id), [`uninstall`](#repowise-uninstall-path),
  [`costs`](#repowise-costs), [`export`](#repowise-export-path)

---

## Workspace auto-detect (cross-cutting)

Most commands detect a workspace root and route to it, with a one-line `[workspace] …` notice.
A command that reads one repo (`health`, `dead-code`, `events`, `next`, `doc-drift`, `coverage`,
`decision`, `impacted-tests`, `costs` without `--all`) names it: `[workspace] health reads one repo:
carts (primary) of 5 in sockshop; pass --repo <alias> for another`.

| Flag | What it does | Default |
|------|--------------|---------|
| `--workspace` / `-w` | Force workspace mode; errors without `.repowise-workspace.yaml`. | auto-detect |
| `--no-workspace` | Force single-repo mode. | auto-detect |
| `--repo <alias>` | Scope to one repo, where sensible. | all repos or primary, per command |
| `--all` | Fan out across every repo (`costs`, `search`). | off |

- `--workspace`: `update`, `status`, `watch`, `doctor`, `generate-claude-md`, `hook` (install, status, uninstall,
  rewrite, read-skeleton, search-digest, read-reread), `report assessment`/`inventory`/`changes`.
- `--no-workspace`: those, plus `search`, `dead-code`, `doc-drift`, `costs`, `health`, `next`, `mcp`, `ask`, `context`, `symbol`, `why`.
- `--repo`: `update`, `report`, and the `--no-workspace` extras except `mcp`.

---

## Core Commands

### `repowise init [PATH]`

Index a codebase and generate its wiki; the starting point.

```bash
repowise init                                        # interactive
repowise init --provider codex_cli --codex --yes     # authenticated Codex CLI
repowise init --no-prose -x vendor/ -x "*.gen.go"    # free, wiki from structure
repowise init --provider openai --yes --no-save-key  # CI: key never on disk
repowise init . --yes --repos api,web                # workspace dir, two of its repos
```

**Phases.** (1) Ingestion: tree-sitter ASTs, file and symbol dependency graph, git history (churn, hotspots, ownership,
bus factor). (2) Analysis: dead code, decisions (inline markers, READMEs, git), Leiden communities, execution flows. (3)
Generation: file, module, repo pages (LLM, or structure with `--no-prose`). (4) Persistence: `.repowise/wiki.db`, search
indexes, editor files, MCP server, hooks.

Workspaces add repo scanning, per-repo indexing, cross-repo analysis (co-changes, contracts, package deps), workspace CLAUDE.md.

**The finish panel** gives the result (a keyless run reads `N pages built from code, not written by a model`), one
**Next** step (the one `repowise next` opens on: connect your agent, then documentation a model writes, priced first
by `repowise generate --dry-run`, then `repowise next`) and one **Also** line for `repowise serve`.

**Model, content and scope**

| Flag | What it does | Default |
|------|--------------|---------|
| `--provider` | `anthropic`, `openai`, `openrouter`, `gemini`, `deepseek`, `kimi`, `ollama`, `litellm`, `codex_cli`, `copilot_cli`, `claude_cli`, `opencode`, `edenai`, `mock`. Terminals prompt for a missing key (`openai`: plus optional compatible base URL). | from environment |
| `--model` | Model (e.g. `claude-sonnet-5-5`). | provider default |
| `--embedder` | `gemini`, `openai`, `openrouter`, `ollama`, `fastembed`, `edenai`, `mock`. | auto-detect |
| `--prose` / `--no-prose` | The one LLM-spend knob; see notes. | prose when a key exists |
| `--index-only` | Deprecated hidden alias of `--no-prose`. | |
| `--docs` | Deprecated hidden alias: `llm` = `--prose`, `deterministic` = `--no-prose`. | |
| `--mode` | `standard`, or `fast` (graph and essential git; no per-file blame, co-change or LLM docs; for very large repos; upgrade with `update --full`). | `standard` |
| `--reasoning` | `auto`, `off`/`none`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max` (supported providers). | `auto` |
| `--concurrency` | Max concurrent LLM calls. | `10` |
| `--wiki-style` | `comprehensive`, `caveman` (token-condensed, AI-first), `reference` (API manual), `tutorial` (beginner). Saved for `update`. [WIKI.md](../layers/WIKI.md#styles). | `comprehensive`; interactive full runs prompt |
| `--language` | `en`, `ar`, `de`, `es`, `fr`, `hi`, `it`, `ja`, `ko`, `nl`, `pl`, `pt`, `ru`, `tr`, `zh`. Saved for `update`. Code, paths, symbols untranslated. Advanced mode asks. Switch: `init --force`. | `en` |
| `--onboarding` / `--no-onboarding` | Onboarding collection (up to 8 pages); see notes. | on |
| `--max-file-pages` | File-page cap by importance; `0`: no cap, a page per eligible file. Saved to `config.yaml`. | size policy (Page volume) |
| `--folder-coverage` | `GLOB=PCT` file-page floor for a folder, repeatable: `src/core=1.0` gives every eligible file under `src/core` a page whatever the cap. Adds pages, never displaces. Saved as `folder_coverage` in `config.yaml`. | none |
| `--test-run` | Model docs for top 10 files by PageRank. Not with `--no-prose` or `--mode fast`. | off |
| `--dry-run` | Plan and cost estimate; no wiki. | off |
| `--exclude` / `-x` | Gitignore-style pattern. Repeatable. | |
| `--skip-tests` | No docs for test files. | off |
| `--skip-infra` | No docs for infra (Dockerfiles, Makefiles, Terraform). | off |
| `--include-submodules` | Include git submodules. | excluded |
| `--coverage-report` | LCOV, Cobertura, Clover, repowise JSON, JaCoCo, Go coverprofile, DelphiCodeCoverage XML, Salesforce Apex JSON. Repeatable. Feeds code health only; every code file is documented regardless. | auto-discovered |
| `--commit-limit` | Newest commits read for file history and co-change. Above the commit count reads the full history. Saved. | `5000` |
| `--follow-renames` | Track renames via `git log --follow` (slower, more accurate). Saved. | off |
| `--resume` | Continue a previous run; see notes. | off |
| `--force` | Regenerate all pages; see notes. | off |
| `--seed-from` | Explicit base checkout to seed from; rarely needed (linked worktrees auto-seed). [WORKTREES.md](../scale/WORKTREES.md). | auto-detected base |
| `--no-seed` | Full init even in a linked worktree. | seeding on |

**Agent wiring and running**

| Flag | What it does | Default |
|------|--------------|---------|
| `--no-claude-md` | Skip `CLAUDE.md`; saves `editor_files.claude_md: false`. | generated |
| `--agents` / `--no-agents` | Managed Codex `AGENTS.md`. Persists. | config, else on |
| `--codex` / `--no-codex` | Project-local Codex MCP and hooks. Required for non-interactive runs. | off; the plan screen's `e` checklist offers it when Codex is installed |
| `--distill-hook` / `--no-distill-hook` | Distill hooks (Claude Code PreToolUse) compacting what the agent sees; notes, [DISTILL.md](../agent/DISTILL.md). | on; interactive prompt (default Yes) |
| `--hook` / `--no-hook` | Post-commit `repowise update` hook; see notes. | on |
| `--editor-setup` / `--no-editor-setup` | Editor wiring; see notes. | on |
| `--save-key` / `--no-save-key` | Save the run's key to `.repowise/.env` (git-ignored, owner-only); see notes. | on |
| `--yes` / `-y` | No plan screen, all defaults; see notes. | off |
| `--all` | Folder of repos: index all (as do `--yes` and piped stdin, printing the repos taken). | picker |
| `--repos` | Folder of repos: only these (`api,web`); see notes. | picker |
| `--no-workspace` | Index only PATH from a workspace root. | auto-detect |
| `--progress` | `rich`: live checklist (TTY), else one line per step (max 100 columns). `json`: JSON event lines on stdout, ending in a summary. | `rich` |
| `--no-cost-tracking` | Skip DB-backed LLM cost tracking. | tracking on |
| `-v`, `--verbose` | Per-phase internals, debug logs (else debug and info logs are suppressed). | off |

**Flag notes**

- **`--prose` / `--no-prose`.** File, symbol, cycle (SCC), API, infra pages: always from structure, free.
  - Model set: subsystem (concept) tree, repo overview, architecture diagram, onboarding. `--prose` writes it (key needed); `--no-prose` leaves stubs.
  - `--no-prose` makes no model calls even with a key, so decision extraction from PRs, commits and comments waits; [`repowise generate`](#repowise-generate-path) fills both later.
  - Full-text search always; semantic search needs an embedder.
- **`--onboarding`.** Slots: Project Overview, Getting Started, How It Works, Active Landscape; thin ones skipped.
- **`--resume`.** No-op when fully indexed. Skips done phases (indexing, analysis), keeps the git tier, writes only
  missing pages, never paying twice: for interrupted runs or failed pages (outage, rate limits). Per-page matching
  survives provider switches.
- **`--force`.** Re-indexes from scratch in the invoked mode, skipping worktree seeding. Never calls a model (`--force --no-prose` re-renders free); `repowise update --full` does.
- **`--distill-hook`.** One consent, four behaviours: noisy commands (tests, builds, git, searches) run through
  `repowise distill`; whole-file Reads return a skeleton (`hooks.read_skeleton`); many-file greps a per-file digest
  (`hooks.search_digest`); re-reads of unchanged, unedited files a pointer (`hooks.read_reread`). Asked
  interactively; `--yes` and non-interactive runs install it, printing the undo. A repo that already opted out (or
  switched one surface off) keeps that. `--no-distill-hook` also gates the repo off in config, keeping a global hook
  inert.
- **`--hook`.** Asked interactively; `--yes` and non-interactive runs install it, printing the undo (`repowise hook uninstall`).
- **Workspace.** `--distill-hook` and `--hook` apply to every selected repo.
- **`--editor-setup`.** Machine-wide: Claude Code (`~/.claude.json`) and Claude Desktop MCP entry, Claude Code
  PostToolUse/SessionStart hooks (`~/.claude/settings.json`). Repo: `.mcp.json`, `.claude/CLAUDE.md`, `.vscode/mcp.json`, `.vscode/extensions.json`.
  - Repo-shared MCP entries use the bare `repowise` when it is on PATH, else the absolute path of the running install (also when only an activated virtualenv puts it on PATH).
  - The finish panel names as connected only the agents found on this machine; with none, it says so and gives `repowise agents add --target=<id> --yes`.
- **`--no-editor-setup`.** Writes only `.repowise/` (scratch checkouts, throwaway venvs, worktrees, CI); skips the post-commit hook (git hooks dir) and `--distill-hook` offer (user-level hook).
  - One `repowise` MCP key per config, so a second `init` repoints it; `repowise agents print-config <agent>` prints config for manual setup.
  - `--no-distill-hook`, `--no-claude-md`, `--no-agents` still save to repo config: they mean "never".
  - `REPOWISE_SKIP_EDITOR_SETUP=1`: same switch, beats `--editor-setup`.
- **`--save-key`.** On so scripted `init` leaves an answering MCP server (env keys die with their shell). Read by
  `repowise mcp`, `serve`, `update`; without it `get_answer` degrades to `no-llm-provider` (retrieval-only).
  - `--no-save-key` or `REPOWISE_NO_SAVE_KEY=1` for per-process keys (CI secrets, shared machines); a No at the key prompt also wins.
  - Adds a `.gitignore` line, so use `--no-save-key` for `--no-editor-setup`'s nothing-in-the-repo guarantee.
- **`--yes`.** Model docs only with a configured provider (key in env or `.repowise/.env`), else from code; logged-in
  Claude Code, Codex or OpenCode needs `--provider`; `--no-prose` guarantees no model calls.
  - Accepts the cost prompt; advanced defaults (standard mode at any size, comprehensive style); writes Claude Code and VS Code config (Codex with `--codex`, other agents with `repowise agents add`); adds the global MCP entry when absent or when its repo is gone, never moving one that serves another repo.
  - Installs the post-commit hook and the distill rewrite hook, each printing its undo. With `--no-prose`, replaces model-written docs unasked.
- **`--repos`.** Alias, directory name, or relative path (for duplicates). First listed is a new workspace's primary; existing ones keep theirs. Unknown names stop the run, listing options.

**Plan screen.** TTY runs without `--provider`, `--no-prose`, `--mode fast`, `--resume` or `--yes` show scan, ETA, plan,
and an opt-in model line (adds, costs). EOF (agent-piped stdin): notice, then defaults; a later `[Y/n]` question that reads
EOF takes the shown default. `Connect` lists the agents Enter writes; detected agents it leaves out (Codex without `--codex`,
Cursor and the rest) are listed under `Also installed` with their `repowise agents add` command. Keys:

- Enter: free run (docs from code). `m`: pick a model. `s`: skip the global MCP entry. `q`: quit.
- `e`: edit plan (advanced options, agent checklist, post-commit hook, `.git/info/exclude` for machine-specific files, off).
- `r`: folder of repos (listed): pick repos and primary.

**Page volume.** File pages cost no tokens; caps cut wiki size, embeddings, retrieval noise. Thresholds from real repos:

- Over **2,000** documentable files (p95): the `e` step offers the top 2,000 by importance, in pages and MB. No automatic cap.
- Over **4,500** file pages (~40 MB, near p99): every run caps at 4,500 and says so; beyond it a wiki may not publish.
- `--max-file-pages` sets `max_file_pages` in `config.yaml`, honoured by `update --full` and `generate`; hosted or scripted callers set it directly.

**Cost gate.** Confirms the estimate before spending (Yes up to $25, No above). No TTY: declines unprompted, keeps the index, renders the structural wiki.

**Exit codes.**

- `0` ready; `130` interrupted (`repowise init --resume`); other non-zero: failure.
- `2`: gaps, all saved; the last line names the gap and fix (e.g. docs from code as the cost prompt needed a terminal: re-run with `--yes`). Also usage errors, before running.
- Real-embedder vector-write failure (e.g. an unreadable vector store): pages and full-text kept, index scope gets `search.semantic:
  unavailable`, exit `2` names the fix (reinstall, `repowise reindex`). Keyless `mock` never fails so.
- Workspace `init` exits `2` after saving every repo, naming those with gaps. `update` exits `1` on a failed embed.

<details><summary>Driving init from an agent or script</summary>

`repowise init --yes --no-prose --progress json`: JSON lines on stdout, human text on stderr.

- Each line: `v` (schema, `1`), `event` (`stage`, `phase`, `warning`, last `summary`). `phase`: `state` (`start`/`done`/`failed`), `completed`, `total`, `unit`, `elapsed_s`.
- `summary`: `status` (`ready`/`degraded`/`interrupted`/`failed` = exit `0`/`2`/`130`/other), `mode` (`key` from index
  scope, `label`, `run_mode`), `restart_required` (true when any agent must restart to load the tools), `restart_hosts` (`id`, `name` of each), `spend` (`tokens`, `usd`),
  `warnings`, `files_written`, `next` (commands in order, a long-running one last), `long_running` (commands in `next` that do not return: run them in the background), `first_prompt` (the first question to ask the agent once its tools load), `mcp_tools` (per wired agent: `id`,
  `name`, `profile`, `adjustments`, `tool_count`, `tools`, `change_command`, `always_load` with `enabled`, `tools`,
  `cost`, `command`, or null for a client that loads every schema up front), `connect` (installed agents init did not wire:
  `id`, `name`, `command`), `onboarding` (the step the finish panel leads with: `stage`, `rung`, `title`, `impact`, `command`, the fields `repowise next --format json` serves as `onboarding`; past the onboarding steps it is stage `explore`, rung null, command `repowise next`; null when the run ended before the panel), `steps` (the hand-off in order: `{"do": "restart", "hosts"}` when a restart is needed,
  `{"do": "run", "command", "background"}` per `next` command that returns, `{"do": "ask", "prompt"}`, then the
  long-running commands).

</details>

**Documentation output limit.** `max_tokens` in `.repowise/config.yaml` (not a flag) caps each model page for `init`,
`update`, `generate`, `restyle`, workspace and server generation. See [Configuration](CONFIG.md#configyaml).

---

### `repowise update [PATH]`

Refresh the index for files changed since the last sync, plus affected wiki pages in docs mode.

```bash
repowise update                        # diff since last sync
repowise update --since v1.0.0 --working-tree
repowise update --workspace --docs     # every stale repo, docs forced
repowise update --repo backend         # one workspace repo
repowise update --no-workspace --index-only --defer-docs   # facts now, docs later
repowise update --no-workspace --index-only --defer-docs --refresh-git   # recover Git rows
repowise update --full                 # leave nothing stale (fast index: upgrade to full)
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--provider` / `--model` | Override for this run. | persisted choice |
| `--reasoning` | Same choices as `init`. | |
| `--since` | Git ref to diff from (overrides `state.json`). | last sync |
| `--cascade-budget` | Max pages to regenerate. | auto-scaled |
| `--concurrency` | Max concurrent LLM calls. | `10` |
| `--yes` / `-y` | Skip the `--full` cost prompt. | off |
| `--dry-run` | Preview only. | off |
| `--docs` / `--no-docs` | This run: `--docs` LLM-regenerates changed pages (even if indexed without docs); `--no-docs` = `--index-only`. | `docs_mode` in `.repowise/state.json` (from `init`) |
| `--index-only` | Skip model regeneration; template wikis still render. In a workspace, applies to every stale repo. | off |
| `--defer-docs` | With `--index-only` or `--no-docs`, persist facts and mark affected docs stale without rendering or embedding. Single repo only. | off |
| `--refresh-git` | Re-read Git history at the current tier and commit cap, even at an unchanged HEAD. Requires `--index-only --defer-docs`; single repo only; not with `--full`. | off |
| `--working-tree` | Also index staged, unstaged, untracked work; see notes. | off |
| `--full` | Leave nothing stale: catch a full index up, or upgrade a fast one (below). One repo at a time (`--repo <alias>` in a workspace). | off |
| `--workspace` / `-w` | All stale workspace repos plus cross-repo analysis; see notes. | auto-detect |
| `--repo` | One workspace repo by alias (implies `--workspace`). | |
| `--no-cost-tracking` | Don't record spend; see notes. | tracking on |
| `--agents` / `--no-agents` | Managed `AGENTS.md` after update. Persists. | refresh an existing one only |
| `-v`, `--verbose` | Changed-file list, per-phase internals (cascade budget, decision-marker and evolution counts, best-effort skip warnings, generation report), debug logs. | compact summary |
| `--progress` | `rich` bar, or `json` events on stdout for another process. | `rich` |

**What it refreshes.** Graph, git metadata, health, dead code; on graph-shape changes, the knowledge graph (layers, guided tour, entry points) and `knowledge-graph.json`.

- Index-only runs reuse stored layer names and node summaries (no LLM call). Docs mode saves pages as they finish; reruns skip them by prompt hash.
- Failed best-effort steps (git metadata, decisions, dead code, ...) still exit 0, listed in the completion panel and `done` event's `degraded` array (`--progress json`); the next update retries.
- Unindexed linked worktrees seed from the base checkout first ([WORKTREES.md](../scale/WORKTREES.md)).
- After updating a single repo, `update` runs [`repowise sources sync`](#repowise-sources-sync) for its configured
  plugin sources. It prints one line for each source that fails and still exits 0.

**Flag notes**

- **`--working-tree`.** Uncommitted renames reach the graph. Off so hooks and plain runs stay commit-anchored. Workspace: uncommitted changes make a repo stale. `repowise watch` always does this.
- **`--refresh-git`.** Requires `--index-only --defer-docs` to recover missing Git rows without rendering or embedding existing pages. It keeps the configured history scope and history-version stamp. The next ordinary update remains incremental. `--dry-run` previews the refresh without store writes. Use `--full` separately when the Git tier needs upgrading.
- **`--defer-docs`.** Pass a repo path and `--no-workspace`. Existing page bodies and surviving vectors stay in place; deleted sources still follow the normal tombstone cleanup. Renderer changes mark every template page stale and retain the old renderer fingerprint. Generation config changes retain their old fingerprints until a rendering run completes. `status` reports `stale_pages`; the JSON `done` event also includes `docs_deferred: true` and `stale_pages` (null if the count is unreadable). Run `update --index-only` without this flag to render the pending template pages. Model-written stale pages wait for `update --full`. This flag cannot be combined with `--docs` or `--full`, and does not force a Git history walk when its existing stamps say current.
- **`--workspace`.** Each repo's `docs_mode` (`docs_enabled` beside it) plus `--docs` / `--no-docs` / `--index-only`
  picks docs or index-only. `--docs` needs each repo's provider and key (or `--provider`).
  - Docs repos run the full single-repo docs path (pages, diagrams, decisions); others the fast parallel index-only path.
  - Entries without `.repowise/` get first-time indexing (index-only, free, `state.json` marker); docs follow on a later `--docs` run or `docs_enabled`.
- **`--no-cost-tracking`.** No second `wiki.db` engine contending with generation; live readout stays, `repowise costs` history is skipped. Also `REPOWISE_NO_COST_TRACKING`.

**Session decisions.** Docs-mode updates (and `init`) can mine local agent transcripts for user corrections, reasoned
choices, failed approaches replaced by working ones. Past deterministic gates and a verbatim-quote grounding check, 2+
sessions (or one direct correction) promote a decision (`source: session`). Local only; **off by default**: `repowise
decision source set session --on` ([CONFIG.md](CONFIG.md)).

**Catching up a full index (`--full`).** On a repo a model documented, `update --full` leaves `repowise status` with no stale pages:

- Brings the new commits in like a plain update, with no cascade cap for this run, so every dependent structural page (file, cycle, pages from an older renderer, files with no page yet) is rendered. Its model calls are the ones a plain update makes.
- Has the model rewrite every stale page it wrote, through `generate --stale`'s planner with `--cascade full`: one cost preview for the rewrite, skipped by `--yes`. A stale page the code no longer yields is retired.
- Renders any structural page still marked stale, then reports what is left.
- `--dry-run` prints the update plan and the priced rewrite of the pages stale now, writing nothing.

**Upgrading a fast index to full (`--full`).** A `--mode fast` index has the full graph and metrics, but *essential* git
only (last commits, no per-file blame or co-change) and no model docs. `update --full` upgrades **incrementally**:

- Backfills git to FULL from a resumable checkpoint, reuses the graph, builds missing docs, rebuilds full-text search, embeds pages if possible, recomputes health on FULL history.
- Records the transition first and checkpoints each stage: failure leaves the prior scope truthful and retryable, never marked full early.
- Reuses valid persisted provider, model, embedder; overrides explicit; shows model cost before paid generation. Unavailable embedding is stated in the scope with the fix, `repowise reindex`.
- No key needed: without a model, docs come from code (no spend), embedder stays free unless chosen; else the model writes them. One repo at a time (`--repo <alias>` in a workspace).

<details><summary>Index scope and its MCP projection</summary>

**Index scope (`state.json:index_scope`).** Canonical index description for `status --format json`, `/api/repos`, agent guidance, MCP `_meta.index_scope`.

- Run mode, content provenance (`none`, `template`, `model`), Git tier, configured commit cap, achieved Git coverage,
  configured/effective file-page caps, eligible/generated/omitted file-page counts, unavailable or skipped analysis,
  search availability, provider choices, upgrade state.
- Older indexes show `unknown`/`null`. Caps never count as achieved coverage, nor missing analysis as clean.

**Index scope over MCP.** A **compact projection**: run mode, provenance, Git tier, `status`, degraded analyses, canonical-object `fingerprint`.

- `status`: `complete` (evidence exists and is clean), `partial`, `degraded`, `upgrading`, `unknown` (coverage never recorded).
- `get_overview(include=["scope"])`: full object plus `fingerprint`, so held copies check against later digests.
- Since `_meta` contract 3 a `complete` digest is omitted; only gaps ride.
- `REPOWISE_MCP_INDEX_SCOPE=full` always sends the full object, as builds before `_meta.contract_version` 2 did.

</details>

---

### `repowise generate [PATH]`

Write subsystem (concept) pages with a model: the upgrade path for a `--no-prose` repo.

```bash
repowise generate                 # write the unwritten subsystem pages
repowise generate --path src/api
repowise generate --page module_page:src/api --cascade none   # one page, nothing else
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--unwritten` | Pages still on a stub ("finish writing the wiki"). | on, non-interactive |
| `--all` | Every page; rewrites written prose. | off |
| `--stale` | Pages whose code changed since written. | off |
| `--path <glob>` | Pages under a prefix or glob. Repeatable. | |
| `--page <id>` | One page id. Repeatable; structural ids error. | |
| `--cascade none\|dependents\|full` | Dependent-page policy, below. | `dependents` |
| `--provider` / `--model` / `--reasoning` | LLM overrides. | |
| `--concurrency` | Max concurrent LLM calls. | `12` |
| `--dry-run` | Print plan and cost estimate only. | off |
| `--yes` / `-y` | Skip cost confirm and chooser. | off |
| `--verbose` / `-v` | Pipeline debug logs. | off |

- Selection flags combine as a union.
- **Cascade** (priced in the estimate). A rewritten page makes its layer page, overview, architecture and onboarding
  pages drift. `none`: dependents marked stale (truthful, free, instant). `dependents`: also regenerate summarizing
  overview / layer pages; rest stale. `full`: regenerate all; nothing stale.
- **Writes** only model pages: the numbered concept tree above file level, overview, architecture diagram, onboarding.
  Structural pages (file, symbol, API, infra, cycle) refresh on `repowise update`, never an LLM re-render.
- **Reuses the index** like `update --full` and `restyle`: graph and git metadata rehydrate from SQL. No provider: an error naming the key-setup path.
- **Chooser.** No selection flag on a terminal: shows written / unwritten / stale, asks about cascade only if it changes
  the pages, then confirms cost. Piped, `--yes` or flagged runs just use `--unwritten`.

<details><summary>Skipped decisions and embedding</summary>

A keyless or `--no-prose` index cannot read decisions from PRs, git history or code comments. The first `generate` (or
`update --full`) with a model runs those lanes once, priced on their own line; `repowise status` shows a Decisions row
until then.

`generate` embeds what it writes. Over `embedder: mock` in `config.yaml` it resolves a real embedder from the
environment and prints `Embedder: openai (was mock, index-only's default)`. The new vector width rebuilds the store: the
whole wiki re-embeds (no LLM) and `config.yaml` records the embedder for later `update` runs.

</details>

---

### `repowise restyle [STYLE] [PATH]`

Switch a repo's wiki **style** and regenerate every page in the new voice.

```bash
repowise restyle                       # show current style + options
repowise restyle caveman               # condensed, AI-first
repowise restyle reference --yes       # API-manual, skip the confirm
repowise restyle tutorial
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--provider` / `--model` | LLM overrides. | |
| `--concurrency` | Max concurrent LLM calls. | `12` |
| `--reasoning` | Reasoning mode, supported providers. | |
| `--verbose` / `-v` | Pipeline debug logs. | off |
| `--yes` / `-y` | Skip the confirmation. | off |

- Needs a provider and a wiki; rehydrates graph and git metadata from SQL (no re-resolution, no re-blame).
- On an `--index-only` (template) repo it upgrades every page after a spend warning; for part, or the same style, use [`repowise generate`](#repowise-generate-path).
- Styles change voice and density, not headings, so search, table of contents and cross-links work. See [WIKI.md](../layers/WIKI.md#styles).

> Editing `wiki_style` in `config.yaml` and running `update` does **not**
> regenerate pages (it only re-scores health). Use `restyle`.

---

### `repowise wiki-styles [PATH]`

List wiki styles (built-ins plus custom ones under `.repowise/styles/`) and the current one. No flags.

```bash
repowise wiki-styles
```

---

### `repowise serve`

Start the API server and web UI.

```bash
repowise serve --port 8080 --ui-port 8081
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--port` | API port. Env `REPOWISE_PORT`. | `7337` |
| `--host` | Bind host. | `127.0.0.1` |
| `--workers` | Uvicorn workers. | `1` |
| `--ui-port` | Web UI port. | `3000` |
| `--no-ui` | API only. | off |
| `--no-open` | Don't open the UI in a browser. It opens only in an interactive terminal outside CI, once the UI answers. Env `REPOWISE_NO_OPEN`. | off |
| `--refresh-ui` | Re-download the UI tarball (skips sources 1 and 2). | off |

The UI needs Node >= 20, else API-only. UI sources, in precedence:

1. **Local build** at `packages/web/.next/standalone/...` in a checkout; `npm run build` (if `npm` exists) when `packages/web/`, `packages/ui/src/` or `packages/types/src/` is newer. Each npm step prints a line, then the time the build took.
2. **Cached download** at `~/.repowise/web/`, keyed by CLI version in `.version`.
3. **Fresh download** of `repowise-web.tar.gz` from the matching GitHub release.

---

### `repowise watch [PATH]`

Watch for file changes and auto-update wiki pages. `Ctrl+C` stops.

```bash
repowise watch --debounce 5000           # 5s debounce
repowise watch --workspace --index-only
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--provider` / `--model` | LLM overrides. | |
| `--debounce` | Ms after the last change. | `2000` |
| `--workspace` / `-w` | All workspace repos. | auto-detect |
| `--no-workspace` | Single-repo mode. | auto-detect |
| `--index-only` | No LLM page regeneration per trigger (workspace mode always). | off |
| `--verbose` / `-v` | Pipeline and update debug logs. | off |

- Unlike the post-commit hook, indexes staged, unstaged and untracked files.
- Writes in `.repowise/`, `.git/`, `node_modules/`, build output, `CLAUDE.md`, `AGENTS.md`, `.mcp.json` never trigger.
- With docs each trigger calls a model; `--index-only` keeps index, graph and health current free, prose waits for `repowise update`.

---

## Query Commands

### `repowise search QUERY [PATH]`

Search wiki pages by keyword, meaning, or symbol name.

```bash
repowise search "how are errors handled" --mode semantic
repowise search "AuthService" --mode symbol
repowise search "rate limit" --all              # workspace, fan-out
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--mode` | `fulltext`, `semantic`, `symbol`, `auto`, `concept`, `path`, `hybrid`. | `auto` |
| `--limit` | Max results. | `5` |
| `--all` | Every workspace repo, merged. | off |

Plus `--repo`, `--no-workspace`, `--format` and `--full` as in the [shared options](#shared-options-ask-context-symbol-why).

- `search_codebase` retrieval: full-text and vector fused, excludes and tombstones honoured, decision / test pages demoted unless asked for.
- `fulltext` and `semantic` both run the fused `concept` search; without an embedder the vector leg drops and `--mode
  semantic` says so. `auto` routes identifier to symbol, path to files, prose to concept, mixed to `hybrid`.
- Hits: `score`, `title`, `page_type`, `path`, `snippet`, plus `candidates` (openable files). Symbol hits carry `name`,
  `kind`, `path`, `line`, `symbol_id` and no `score` (their order is the rank). Synthesized answers: `repowise ask`.

---

### `repowise ask QUESTION`

Answer a question about the codebase, with citations.

```bash
repowise ask "how is width resolved?" --scope packages/cli/
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--scope` | Restrict retrieval to a path prefix. | whole repo |

Plus the [shared options](#shared-options-ask-context-symbol-why).

- `get_answer` synthesis (hybrid retrieval, then LLM): the one query command that costs an LLM call.
- `confidence: high` is content-grounded, citable directly. Low confidence returns `best_guesses` (a file plus why) instead of nothing.
- A speed question with stored runtime evidence prints the `measured` rows its answer names (function, share of the run, next step or verdict) and the run's verify line; `--format json` keeps the block whole.

---

### `repowise context TARGETS...`

Triage card for files, modules or symbols: relationships and risk signals, not source bytes. Batch targets in one call.

```bash
repowise context src/api/routes.py src/api/auth.py
repowise context src/api/routes.py::login --include callers --include metrics
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--include` | Opt-in block, repeatable; values below. | |
| `--no-compact` | Add structure, imports, docstrings. | off |
| `--symptom` | Issue text, error or stack trace to rank suspects against; adds `--include suspects`. | |

Plus the [shared options](#shared-options-ask-context-symbol-why).

**`--include` values:** `full_doc`, `ownership`, `last_change`, `callers`, `callees`, `references`, `metrics`,
`community`, `decisions`, `health`, `skeleton`, `skeleton+`, `doc_drift`, `symbols`, `changes`, `provenance`,
`suspects`, `files` (on a directory: every file and its tests), `facts` (a symbol's fact row and tests).

- Card: title, summary, layer, signatures with lines, hotspot and bug-fix history, doc freshness, skeleton shape.
  `--include skeleton` adds the file body-elided and line-verified; `--full` only then carries one.

---

### `repowise symbol SYMBOL_ID`

Read one function, class or constant with live-verified line bounds.

```bash
repowise symbol "src/api/routes.py::login"
repowise symbol "src/api/routes.py:140-180"     # live range read
repowise symbol "repowise#a1b2c3d4e5f6"          # a distill omission ref
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--context-lines` | Extra lines around the body (0-50). | `0` |
| `--query` | Omission refs: regex or substring filter on restored lines. | |

Plus the [shared options](#shared-options-ask-context-symbol-why).

- `source` is line-numbered like a file read; `verified: true` means bounds checked against the live file.
- An ambiguous id (overloads, re-exports) returns every body. A truncated body carries a `continuation` to pass back.

---

### `repowise why [QUERY]`

Why the code is shaped this way (decisions, rationale, git archaeology); run before a refactor or pattern divergence.

```bash
repowise why "why the retry cap?" --target src/api/client.py
repowise why src/api/auth.py                     # governing decisions, else its history and rationale comments
repowise why                                     # decision health dashboard
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--target` | File to anchor the search. Repeatable. | |

Plus the [shared options](#shared-options-ask-context-symbol-why). A path without decisions falls back to git archaeology, so it is never empty.

---

### Shared options: `ask`, `context`, `symbol`, `why`

Thin adapters over the same-named MCP tools.

| Flag | What it does | Default |
|------|--------------|---------|
| `--path` | Repo or workspace root (a flag, since `context`'s variadic targets would swallow a trailing `[PATH]`). | cwd |
| `--repo` | Workspace repo alias. | |
| `--no-workspace` | Single-repo mode inside a workspace. | auto-detect |
| `--format` | `table` or `json`. | `table` |
| `--full` | Raw tool payload, as an MCP client gets it (implies `--format json`). | off |

`--format json` is a **trimmed CLI projection** (see each module's `project()`). Errors, not-founds, did-you-mean lists,
truncation markers, continuation tokens and ambiguity signals always survive. `ask` names omitted blocks in
`dropped_blocks`.

<details><summary>Measured sizes on this repository</summary>

Trimmed / `--full`: `ask` 3.4 / 19.5 KB; `context` (one file) 0.9 / 12.4 KB; `why` (question) 10.4 / 20.9 KB; `why`
(path) 10.4 / 28.5 KB; `symbol` 0.7 / 1.0 KB; `search` (8 hits) 4.9 / 6.8 KB; `search --mode symbol` 4.2 / 5.7 KB; `risk
--target` (one file) 4.5 / 5.3 KB.

`symbol` drops only the envelope; `search` and `risk --target` drop ranking internals, so `--full` there means exactness, not size.

</details>

---

### `repowise status [PATH]`

Show wiki sync state, page statistics, and coverage.

```bash
repowise status --workspace --format json
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--workspace` / `-w` | All workspace repos. | auto-detect |
| `--no-workspace` | Single-repo mode. | auto-detect |
| `--format` | `table` or `json`. | `table` |

- **Workspace:** a **Docs** column (page count) and per-repo **Docs status** with skip reasons (e.g. `cost gate declined`) and fix command.
- **Single repo:** an **Update lock** row (JSON `stuck_update_lock`) when a live update has held the lock for more than 30 minutes.
- **Single repo:** a **Next** block: count worth doing this week (or quarter if quiet) and the first; JSON `next_actions`; `repowise next` lists them.
- **Single repo:** while no agent has called the index, one line says so with `repowise agents add`; when an agent's config already loads the server, it names the agent to restart and ask about the repo. Once one has called, the line counts the calls and the first. A **Running system** line follows: `connected`, or the first step `repowise next` lists for it. The suggested-settings line shows once 10 commits have synced since the first index, as the `repowise next` row does (`doctor` too).
- **JSON `evidence_freshness`:** `reference_commit` (HEAD) and, for `coverage` and `runtime`, `present`, `commit_sha`,
  `ingested_at`, `age_days` and `freshness` (`current`, `stale` or `unknown`); `runtime.runs` counts stored runs. The
  same block `doctor`'s evidence rows read. `null` without a store; `{"error", "fix"}` when the store cannot be read
  (`fix` is `repowise update` for a store an older repowise wrote).

---

### `repowise next [PATH]`

The few things worth doing next, ranked from the index.

```bash
repowise next --horizon quarter --all
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--horizon` | `week` or `quarter` (90 days). | week, or quarter if the week holds no work |
| `--all` | Up to 20 rows instead of 5, every setup row listed. | off |
| `--repo` | Workspace: one repo by alias. | |
| `--no-workspace` | Single-repo mode. | auto-detect |
| `--prompt setup` | Print the one prompt that hands every setup step to your agent. From a workspace root, the workspace form: the indexed members whose last setup answer has steps left, one after another (with `--repo`, that member; named in full when run from elsewhere). | |
| `--dismiss setup` | Stop offering the setup pass here; the steps stay in this list. | |
| `--undismiss setup` | Offer the setup pass here again after `--dismiss setup`. | |
| `--format` | `table` or `json` (whole stored view, plus `onboarding`). Hidden alias `--json`. | `table` |

- Same stored actions as the web overview and MCP `get_overview` (`next_actions`).
- Opens with **Finish setup first** while a step is left, named: the step `init` ends on (connect your agent until
  one has called the index, or, when `init` already connected one, restart it and ask it about the repo; then `repowise update --full` for an Index only repo, or `repowise generate --dry-run`
  for documentation built from code, which shows the pages and the cost before anything runs; once the plan was
  shown, priced or with no model to price it, writing them is your call and the step moves on), else the first
  **Improve what Repowise can see** row. While the post-commit hook is missing, that row (sync) leads before the docs step.
- Setup rows list in one order on every surface (this list, Do next, the Setup page, the agent's setup pass),
  the setup ladder's: 1 the map (sync), 2 your agent (the onboarding step, no row), 3 written answers (docs with
  a model: a key, a local model, or an agent CLI signed in on a paid plan, such as Claude Code; with none of those
  and no provider set, one row offers answers that explain how and why: `repowise config set provider <provider>`,
  listed by `repowise config explain provider`), 4 coverage, 5 the
  running system (runtime evidence, error trackers, plugin sources), 6 team (hosted), 7 depth (settings, always-load,
  distill, decisions). The decisions row counts as done once
  `repowise decision discover` ran, and the settings row once `repowise config list --suggested` ran, until
  more records or a new setting appear.
  That row is not listed again below. JSON carries the onboarding step as `onboarding` (`stage`, `rung`, `title`,
  `impact`, `command`; `null` once past it), and each row its `rung` and `view`, the web view its payoff
  shows on (`repo.tests`, `repo.production`, ...; both `null` off the ladder, `view` also where no one view
  shows it), and `payoff`, the one short line that view's step band says (`null` without a view; `impact`
  keeps the full account).
- Setup completes per rung. A rung is reached once a read with every fact sees no row left or snoozed on it
  (the running system also needs an evidence run or a synced source stored), and stays reached
  (`setup.rungs_reached`). JSON `setup.rungs_done` lists the rungs done now: reached, with no step open on them,
  and the agent rung only once an agent has called. `setup.rungs_open` lists the rungs with a step left, and
  `setup.completed` holds while every rung with a row is reached.
  A row on a rung not reached yet (a plugin for the running system, say) offers the agent pass again once, unless
  it was dismissed; one on a reached rung (coverage once enough files need it) shows without a new offer. `setup.agent` says whether an agent reaches the index: `state` `called` (an MCP call is
  recorded, the one meaning of connected), `configured` (an agent's config names the server, no call yet) or
  `none`, with `first_call_at` and the `configured` agent names. The same answer is kept in
  `.repowise/setup.json` for the SessionStart hook and the MCP handshake.
- The setup count is rungs, not rows: `setup.open`, the list's "N setup steps to finish", the SessionStart line
  and `get_overview` all count the ladder rungs 1-5 with a step left (the agent rung until an agent has called),
  as the web Setup page counts them. Team and depth are not counted.
- Groups **Now**, **Worth planning**, **Improve what Repowise can see**; rows give impact, facts, done-when, and any command.
  Setup rows sit under their rung in plain words (Map the code, Written answers, Test coverage, Connect the running
  system, Tune). The default list keeps the top 5 rows as ranked and adds the first row of every other rung with a
  step left, so a running-system step never hides behind other work. Depth rows fold into one line
  (`N ways to tune it: repowise next --all`) and never lead the list; `--all` lists them.
- `--prompt setup` hands the agent the `--format json` loop: while no agent has called it connects one first
  (`repowise agents add`, or the server in `.repowise/mcp.json` added to the client's MCP config, then a restart),
  it builds the pages from code first when that step
  is open and no model is set up (no spend), then works the setup rows in order. It asks you once before anything that spends,
  sends code to a model or installs a plugin, fills a `<value>` only with what you give it, and hands you each
  `repowise config set-secret` command to run in your own terminal, never asking for the token in chat.
- **Improve what Repowise can see** asks for evidence: a coverage report when none is stored (or a refresh once
  the stored one is from an earlier commit and 14 days older than the latest), and runtime evidence when the index
  holds an entry point, benchmark or test suite to profile and no run is stored (or the newest run is that stale).
  Each row's command is the setup that prints the exact run and ingest lines: `repowise coverage setup` or
  `repowise evidence setup`, with the `--format json` form under `commands` for an agent.
- On the running system rung, one row per first-party plugin this repository gives a reason for and has not
  connected (`plugin_suggested`): Sentry or OpenTelemetry when production code reports errors to it, Postgres for a
  driver or PostgREST calls, GitHub or GitLab issues for a forge remote, in that order. Each row names the evidence
  ("sentry-sdk in requirements.txt") and what connecting gives, and its command is the first step left: install
  the plugin where repowise runs, each missing setting (you save a secret yourself with `repowise config set-secret`), then the
  first sync. Every remaining step is under `commands`, and JSON carries the catalog id as `plugin`. Settings
  resolve as `repowise sources sync` reads them, `.repowise/.env` included. An error tracker's row leaves once a
  production error run is stored; a source a plugin row covers is not listed again as unsynced.
- An index predating a store names it and suggests `repowise update`. Under five commits, history-ranked rows are dropped and JSON sets `context.history_too_short`.

---

### `repowise mark ID STATUS`

Records an answer to one repo report item. `ID` is the item's `fl_` id from
`repowise report --format json`; `STATUS` is `done`, `ack`, `false-positive` or `snooze`.

```bash
repowise mark fl_3a91c0d2e4f1 done
repowise mark fl_7be0c1d2a3f4 ack --reason "kept for the plugin API"
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--reason` | Why. Required for `ack` and `false-positive`. | |
| `--days` | With `snooze`: how many days, 1 to 365. | 14 |
| `--path` | Repo path. | cwd |
| `--json` | The result as JSON: `{id, store, status, reason, until}` (`reason` and `until` null when absent). An error is `{"error": {"code", "message"}}` on stderr. | off |

- The answer goes to every row the item stands for (a grouped item has several), in the stores the web app
  and `repowise next` read: next actions, dead-code, health finding and refactoring statuses, each with the
  reason. An item no store holds keeps its answer under its own id; so does a snooze on a finding item.
- `repowise report` shows each item's status and reason; an answered item stays listed after the index drops it.
- A security finding is never marked `false-positive` here: put a `repowise-security-ignore` comment on its
  line, or accept it in a baseline with `repowise security check --write-baseline FILE`.
- Errors exit 1 with a code: `unknown_item` (ids are `fl_` and 12 hex characters), `reason_required`,
  `security_use_ignore`, `bad_status`, `no_index`.

---

### `repowise pages retired`

List retired page identities, or read one complete captured body and its version
history. Retired records are separate from ordinary search and live page queries.

```bash
repowise pages retired --path . --json
repowise pages retired --path . --page-id 'module_page:src/old' --json
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--path` | Exact repository-local or configured store to read. | current directory |
| `--page-id` | Read complete retired prose, notes and all versions. | list identities |
| `--archive-id` | Select a specific retirement when an old identity was reused; requires `--page-id`. | latest retirement |
| `--limit` | Maximum identities to list, from 1 to 5,000. | 100 |
| `--offset` | Nonnegative listing offset. | 0 |
| `--json` | Machine-readable retirement metadata or complete detail. | human-readable |

Each retirement names its reason and any live same-repository successor. Notes
carry over to a regrouping successor with origin attribution, without overwriting
the successor's own notes. A reused live page ID starts fresh; its old history
belongs to the distinct archive identity. Archives older than 90 days are purged
by the existing retired-page sweep. Reading does not restore a page as live or
create a missing index; the normal native reader may reconcile an older schema.

---

## Analysis Commands

### `repowise dead-code [PATH]`

Detect dead and unused code.

```bash
repowise dead-code --safe-only --min-confidence 0.8 --repo backend
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--min-confidence` | Minimum confidence. | `0.4` |
| `--safe-only` | Only safe-to-delete findings. | off |
| `--kind` | `unreachable_file`, `unused_export`, `unused_internal`, `zombie_package`. | all |
| `--format` | `table`, `json`, `md`. | `table` |
| `--include-internals` / `--no-include-internals` | Private/underscore symbols. | off |
| `--include-zombie-packages` / `--no-include-zombie-packages` | Unused declared packages. | on |
| `--no-unreachable` | Skip unreachable files. | off |
| `--no-unused-exports` | Skip unused exports. | off |
| `--repo` | Workspace repo. | primary |
| `--no-workspace` | Force single-repo mode. | auto-detect |
| `-v`, `--verbose` | Live-analysis debug logs (table only). | off |

---

### `repowise doc-drift [PATH]`

Docs the tree does not satisfy: a missing named path, a link to a renamed heading, a `make` target the manifest lacks.

```bash
repowise doc-drift --check --format sarif > drift.sarif
repowise doc-drift --check --baseline .doc-drift-baseline.json --since auto
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--min-confidence` | Hide findings below this. | show everything stored |
| `--kind` | `path`, `link`, `anchor`, `command`, `symbol`. Repeatable. | all |
| `--document` | Only this document. Repeatable. | all |
| `--check` | CI gate on the working tree, no index; non-zero on failure. `--kind symbol` needs an index (else 2). | off |
| `--fail-on-confidence` | With `--check`: fail at or above this. | `0.7` |
| `--baseline` | With `--check`: accept findings in this file; new ones fail. | |
| `--write-baseline` | With `--check`: record findings to this file, exit 0. | |
| `--fail-on-baseline-growth` | With `--baseline`: as in `security check`; base is `--since`, else the CI target branch. | off |
| `--since` | With `--check`: gate only drift this change answers for; see notes. | |
| `--format` | `table`, `json`, `markdown`, `github` (annotations; markdown to `$GITHUB_STEP_SUMMARY` if set), `sarif`, `gitlab` (GitLab Code Quality report). | `table` |
| `--repo` | Workspace repo. | primary |
| `--no-workspace` | Force single-repo mode. | auto-detect |

- **`--since`**: gates edited documents and anchors into them, documents naming deleted or renamed files, edited
  manifests' commands, symbols whose file is edited or removed. Bare ref: `REF...HEAD` plus uncommitted; `auto`: CI
  target branch.
- Without `--check`: reads what `init` / `update` stored, as `get_health(include=["doc_drift"])` does.
- Checks only resolvable references (most are uncheckable by design); clean does not mean every sentence is true.
- Suggested fixes (never applied): module turned package, git rename, close heading or build target, renamed symbol.

**Exit codes.** Without `--check`: non-zero for no readable index or one predating drift storage (JSON names why; no
empty list). `--check`: `0` passed; `1` failed; `2` not evaluable (no git repository, unreadable baseline, undiffable
`--since` revision).

---

### `repowise risk [REVSPEC]`

Score a commit or range with code-health's calibrated signals: pure git + learned constants, no LLM, no `repowise init`. Model: [`docs/layers/CHANGE_RISK.md`](../layers/CHANGE_RISK.md).

```bash
repowise risk main..HEAD -x 'tests/' -x '*.spec.ts'
repowise risk --fail-above-percentile 95 --format github
```

**REVSPEC.** None: uncommitted work, else `HEAD`. `HEAD`: last commit. `base..head`: a branch as one change; once `base` has moved past the fork it is read as `base...head`, with a note on stderr, in every command that takes a REVSPEC. `base...head`: from the merge-base, excluding commits landed on `base`.

| Flag | What it does | Default |
|------|--------------|---------|
| `--path` | Git repository. | cwd |
| `--ext` | Comma-separated suffixes (`.py`, `.ts,.tsx`). | all |
| `--exclude` / `-x` | Gitignore-style pattern omitted from change and baseline; repeatable; root `.riskignore` too. | |
| `--baseline` | Recent commits sampled for the percentile; `0`: absolute model-score band only. | `200` |
| `--target` / `-t` | History for these **files**, not a change (`get_risk`); repeatable. | |
| `--changed-file` | With `--target`: PR mode; a directive leads: what may break, missing co-changes and tests, what to run. | |
| `--fail-above-percentile` | CI size gate (0-100); see notes. | off |
| `--format` | `table`, `json`, `markdown`, `github` (`::error::` on gate failure, else `::notice::`; markdown to `$GITHUB_STEP_SUMMARY`). Last two: not for `--target`; no `REVSPEC` means the CI change. | `table` |
| `--full` | With `--target`: full payload as JSON (implies `--format json`). | off |

- **`--fail-above-percentile`**: exit `1` above this percentile of recent commits (`risk_percentile`, not the 0-10
  score), `2` with none (`--baseline 0`, under 8 commits). No `REVSPEC`: CI target branch `...HEAD`. JSON: `"gate":
  {"fail_above_percentile": P, "percentile": <unrounded>, "status": "pass" | "fail"}`. About (100 - P)% fail by design;
  answer with a split or second reviewer, not a fix (no baseline).
- Unreadable revspec: exit `2` even ungated; JSON `{"error", "message"}`.
- With an index holding runtime evidence, a change that edits a measured function lists it with the command to run before and after (`measured` in JSON); see [RUNTIME_EVIDENCE.md](../layers/RUNTIME_EVIDENCE.md).
- **Headline**: live percentile by size and spread among recent repo commits (size, not danger), then touched files'
  bug-fix record. Raw 0-10 score: secondary, corpus-anchored, high where commits run large. Drivers: versus the model's
  baseline commit.
- **`--target`**: bug-fix pressure, churn trend, dependents, co-change partners, ownership; needs `repowise init`; `--path` is the repository.

**[Independent changes](../layers/CHANGE_RISK.md#independent-changes).** With an index, says if the diff is one change
or several, linking files by indexed imports, calls, type references, co-change pairs and, for `base..head`, shared
commits (the author's grouping).

- Groups indexed non-test source files a resolver links; docs, config, data, tests list under `Left out of the grouping:` (first ten).
- Each group lists files and those alone holding it together; `Basis:` names what was checked (a shared commit only if commits existed).
- Silent for one change; no score; JSON `independent_changes`.

---

### `repowise overlap`

Other open branches editing the files this change edits.

```bash
repowise overlap --base main
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--base` | Base ref for both sides. | trunk from `origin/HEAD`, else `main` or `master` |
| `--branch` | The change. | `HEAD` |
| `--path` | Git repository. | cwd |
| `--limit` | Branches diffed, newest committer date first. | `50` |
| `--format` | `table` or `json`. | `table` |

- Pure git (fresh clones work); an index orders shared files, adds history pairs.
- Rows give a basis (`same file`, `co-change pair, N of M commits`), never a score.
- Skips stacked branches (either way), noise paths, dependency manifests; no shared file, no row.
- Reports branches scanned of existing; one line if no overlap. [Branch overlap](../layers/CHANGE_RISK.md#branch-overlap).

---

### `repowise security`

`scan` walks **full git history** for leaked secrets and risky patterns later removed; `check` gates a change in CI. `init` / `update` scan the working tree.

**`security scan`**

```bash
repowise security scan --history --since v1.0.0 --to HEAD
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--history` | Required; else a hint and exit (no working-tree rescan). | off |
| `--since <rev>` | Lower bound (exclusive). | all history |
| `--to <rev>` | Upper bound (inclusive). | HEAD / all history |
| `--path <dir>` | Repo path. | cwd / workspace primary |
| `--all-patterns` | Code smells (`eval`, `os.system`, weak hashes, …) besides leaked secrets (credential assignments, vendor key shapes). | off |
| `--format` | `table` or `json`; deprecated alias `--output` wins. | `table` |

Findings land in `security_findings` (idempotent; local server security API / UI); the command prints counts.

#### `repowise security check [REVSPEC]`

Gate a change on security findings it adds.

```bash
repowise security check origin/main...HEAD --format github --baseline .security-baseline.json
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--fail-on` | Exit 1 at this or above: `high`, `med`, `low` (secrets on test, fixture, spec, mock, example paths). | `high` |
| `--baseline` | Accept findings in this file; new ones fail. | |
| `--write-baseline` | Add the change's findings to this file (keeping its and `--baseline`'s); exit 0. | |
| `--fail-on-baseline-growth` | With `--baseline`: exit 1 on findings the file lacks at the change's base (re-saving hides nothing); new baselines pass. | off |
| `--path` | Path inside the repository. | cwd |
| `--staged` | Staged lines from the index (pre-commit hook): no history scan or REVSPEC; working-tree `security.patterns`. | off |
| `--format` | `table`, `json`, `markdown`, `github`, `sarif`, `gitlab` (GitLab Code Quality report). | `table` |

- **CI-ready:** git only (no index, database, API key); stores nothing. Keeps findings on changed lines of touched files
  at head; checks secrets per commit (added then deleted still fails). Snippets masked.
- **REVSPEC:** `origin/main...HEAD` (pull-request view), `base..head`, or a commit; else base from CI pull-request variables (GitHub, GitLab, Jenkins, Bitbucket) or the remote default branch.
- Custom secrets: [`security.patterns`](CONFIG.md#the-security-block). Turn a built-in kind off with
  [`security.ignore_kinds`](CONFIG.md#the-security-block) (listed as suppressed, never failing). Use `fetch-depth: 0`. Scoping, GitHub Actions SARIF recipe: [In CI](../layers/SECURITY.md#in-ci-repowise-security-check).

<details><summary>Silencing a finding</summary>

A `repowise-security-ignore` comment silences a finding from any line it spans, or from a line after it that only closes
the statement (`)`, `});`). `repowise-security-ignore-next-line` silences the line below. Exact and case-sensitive, with no
whole-file form.

- Bare: every kind; `: kind, kind`: those (`custom:<name>` for custom patterns); free text: nothing.
- A secret from an earlier commit stays silenced only if that commit has the marker (squash or rotate).
- Silenced: never fail or enter `--write-baseline`. JSON: `gate.suppressed` (no matched text, `source` is
  `marker` or `ignore_kinds`, with a `reason`), `gate.suppressed_count`; SARIF: `inSource` (`external` for `security.ignore_kinds`); table,
  markdown, `github`: counted; GitLab: omitted, count logged.
- Dismissed in `.repowise/security-dismissals.yaml` ([`security dismiss`](#repowise-security-dismiss-id)): the same,
  plus `source: dismissal`, `reason` and `dismissal` (`id`, `note`, `by`, `at`, `expires`) in JSON, and an `external`
  SARIF suppression whose `justification` carries them. An expired entry stops applying, and the finding's message
  says so.

</details>

**Exit codes.** `0` passed; `1` failed; `2` not evaluable: no git repository, unknown revision, shallow clone missing
the merge-base or a change commit, unreadable baseline, invalid `security.patterns`, `security.ignore_kinds` or
`.repowise/security-dismissals.yaml`, internal error, REVSPEC with `--staged`.

#### `repowise security dismiss [ID]`

Dismiss a finding in `.repowise/security-dismissals.yaml`, with a reason, a note, your git identity, today's date and
an expiry. Commit the file with the change.

```bash
repowise security dismiss c4e2a810 --reason false_positive --note "Input is a constant table."
repowise security dismiss --paths "examples/**" --kinds sql_fstring --reason accepted_risk --note "Samples." --expires 180d
```

| Flag | What it does | Default |
|------|--------------|---------|
| `ID` | The id `security check` prints (a unique prefix of the fingerprint). | |
| `--reason` | `false_positive`, `test_fixture`, `accepted_risk`, `revoked`. | required |
| `--note` | Why, at most 500 characters. Required for a high finding. | |
| `--expires` | `YYYY-MM-DD` or a number of days (`90d`). Required for `accepted_risk`, at most a year out. | none |
| `--paths`, `--kinds` | Instead of ID: these kinds under these globs (repeatable). Not for provider keys or `*`. | |
| `--kind`, `--file` | With a full fingerprint: a secret only in the change's history, gone from the working tree. | |
| `--path` | Path inside the repository. | cwd |

- A provider key format can only be `false_positive` or `revoked`. `revoked` is for secrets. `test_fixture` on a
  production path prints a warning.
- Under a coding agent the entry is a proposal (`proposed_by: agent:<name>`) and silences nothing until confirmed.
- Refusals exit 1 and write nothing.

#### `repowise security dismissals`

| Subcommand | What it does |
|------|--------------|
| (none), `list` | Every entry: id, scope, reason, by, at, expires, state (`active`, `expired`, `proposed`). `--format json`. |
| `check` | Exit 1 when an entry has expired, 2 when the file is invalid. For a scheduled CI job. `--format json`. |
| `prune` | Remove expired entries. |
| `confirm ID` | Confirm an agent's proposal, signed with your git identity. Refused under a coding agent (exit 3). |

---

### `repowise impacted-tests [REVSPEC]`

Tests a change exercises, so CI runs "these 40 tests, not all 4,000".

```bash
repowise impacted-tests main..HEAD --format list | xargs pytest
repowise impacted-tests main...HEAD --format args --runner pytest --prioritize
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--path` | Repo path. | cwd / workspace primary |
| `--staged` | Staged changes (`git diff --cached`). | on with no range outside CI (in CI: the pull request's change) |
| `--format` | `table`, `json` (report + selection), `list` (an id per line; none, with the reason on stderr, when every test must run), `args` (runner arguments or `:all`; reasons on stderr). | `table` |
| `--runner` | For `args`: `auto` (`files` when mixed), `pytest` (node ids or files), `go` (package dirs), `jest` (files; use `--runTestsByPath`), `files`. | `auto` |
| `--explain` | Test file or node id: why (not) selected (changed file, evidence, import route, or rule), run-order place; JSON `explain`. | |
| `--prioritize` | With `args`, `list`, `json`: whole suite, selected first; skips nothing; orders full runs. | off |

**REVSPEC**: `base...head` (since the fork, as a pull request), `base..head`, or a commit; none: staged. Looks up
changed lines (no LLM, no network) in the per-test map from [`repowise coverage add`](#repowise-coverage), naming the
path that fired:

- per-test coverage: covering tests (`via: coverage`);
- a test file: itself (`via: changed-test`);
- no coverage rows, reached in the import graph: those tests (`via: import-graph`), under "NOT coverage-backed";
- else a name match (`via: filename-pattern`), same table;
- nothing: "unknown, run the full suite" (never "no tests needed");
- no map: a prompt to `repowise coverage add` a report with contexts, plus graph guesses.

Only `coverage` proves lines ran; passing others clears nothing. The map needs per-test contexts (coverage.py `.coverage` with dynamic contexts, per-test lcov); score at the ingested `head`.

**Exit codes.** `--format args`: `0` for a subset or all; `2` for an unreadable change (unknown revision, missing
history) or `tests.*` config. Full runs: [CI](../start/CI.md#selecting-the-tests-a-change-needs).

<details><summary>JSON fields and run order</summary>

- `indexed_commit`, `map_current` (map measured at the change's base or head), `matched_by_file` (changed files whose
  covering tests are matched by file, not by changed line, [why](../architecture/test-intelligence.md#matching-changed-lines)); per-file `selected.basis`: `full-run`, `no-tests-needed`, `test-tree`,
  `test-package`, `conftest`, `helper-importers`, `deleted-test`, `coverage`, `changed-test`, `call-graph`,
  `import-graph`, `filename-pattern`, `unknown`, `none` (no index).
- Per-test `selected.why`: first changed file and evidence, or why it always runs.
- `selected.broadcast`: test file -> the conftest or test-package `__init__.py` on a route keeping every test under it
  (sole reason to run). `selected.import_closure`: test file reached only via imports, over one file away, no call path
  -> distance. Agent views count both apart.

Run order (`args`, `json`; `list` keeps report order unless `--prioritize`), likeliest failure first:

- Tiers: edited by the change; map hits a changed line, then file; calls, fixtures or direct import reach it; reached via other files; runs with every subset.
- In a tier: failed last local pytest run (`.pytest_cache`, repo-root ids), fewer hops (if measured), more co-changes with changed files, more changed files reached, path.
- JSON `order`: `tier`, `hops`, `co_change`, `failed_last_run`. `--prioritize` runs a file selected by some node ids whole.

</details>

---

### `repowise health [PATH]`

Per-file scores from 59 deterministic detectors, pure Python over tree-sitter + git; no LLM by default.

```bash
repowise health                     # KPIs + lowest-scoring files
repowise coverage add coverage.lcov && repowise health --recompute  # or wait for the next update
```

Detectors: McCabe complexity, nesting, brain methods, LCOM4 cohesion, god classes, native clones, untested hotspots,
coverage gradient, function/ownership/churn/change-entropy organizational risk, test-quality smells, more. Guide:
[`docs/layers/CODE_HEALTH.md`](../layers/CODE_HEALTH.md); internals:
[`docs/architecture/code-health.md`](../architecture/code-health.md).

| Flag | What it does | Default |
|------|--------------|---------|
| `--file <path>` | One file in depth (relative path). | |
| `--module <prefix>` | Files under this path prefix. | all |
| `--scope` | `all` or `production`: files every figure covers (`production` leaves out tests, tooling, build, vendored, generated and docs example files, which tend to score higher, so it scores lower with no defect). | `all` |
| `--counts` | `everything` or `code_shape` (drops the git-derived half, which rises as a file is worked on: is the code itself improving?). | `everything` |
| `--refactoring-targets` | Stored queue: per file, graph-aware plans (Extract Class / Helper / Method, Move Method, Split File) as ordered steps, Break Cycle advisory; MCP and web UI order. Needs `repowise init`; [REFACTORING.md](../layers/REFACTORING.md). | off |
| `--recompute` | Analyze the working tree in-process (slow on large repos; needed without an index); see notes. | off |
| `--score <path>` | Score on-disk files pre-update or PR; repeatable. Bytes give structure, the index the rest (history, coverage, test pairing, dependents, clone partners), as the next update would, so an unedited file scores what the index stores; no index: code shape. JSON: `files`, `score_change`, `clone_source`, `clone_coverage` (files the index's clone state holds and left unread, by code origin, when it scored clones against the index). | |
| `--against <rev>` | With `--score`: before, after, change, nloc-weighted average at `<rev>`. | |
| `--generate-code <selector>` | Patch for one `path::symbol` target; the only LLM flag (needs a provider). | |
| `--plan <id>` | Stored plan as an agent prompt; JSON: recipe (preconditions, steps, postconditions). Reads the index. | |
| `--trend` | Last 10 snapshots + alerts (declining / predicted decline). | off |
| `--badge` | shields.io badge URL/JSON. | off |
| `--format` | `table`, `json`, `md`. | `table` |
| `--repo` | Workspace repo. | primary |
| `--no-workspace` | Force single-repo mode. | auto-detect |
| `--verbose`, `-v` | Pipeline debug logs. | off |

- **`--recompute`**: whole-repo `table` runs write scores, findings, trend snapshot to the index; `json`, `md`, `--file`/`--module` never do. Applies `--scope`/`--counts` to `--refactoring-targets`.
- **Default**: reads, never writes, what `init` / `update` stored (MCP and web UI rows, with `repowise coverage add`
  coverage). `repowise status`: `Health: 7.4 (avg) · 6.2 (hotspots) · 2.1 (worst: <path>)`.
- **Runtime evidence**: with none stored, the report ends with one line saying performance is code shape only and
  pointing at `repowise evidence setup`, which prints the profile and ingest commands for this repository. With
  evidence stored that ranks no function, a `Measured (ranks no function, status <status>)` block says why, as
  `get_health` does: the `status` token, for `not_ranked` the newest run's `note` (most time outside repo code, or
  too few samples), and the `command` that moves it on. `--format json` carries the same `{status, note, command}`
  as `measured_costs` (keys without a value left out); with ranked rows it is the measured view, unchanged.
- **Preview languages**: a dim line per layer and language, e.g. `Refactoring on Java: preview, measured 22% precision
  on 55 judged plans from 2 Java repos, 2026-10-15` (`repowise dead-code` too). Previews: refactoring, performance,
  dead code on Java, C#, C, C++ (dead code also Kotlin, Swift); none held back.

#### `repowise health check [REVSPEC]`

Gate a change on code-health findings it introduces.

```bash
repowise health check origin/main...HEAD --format sarif > health.sarif
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--fail-on` | `introduced` or `worsened`. | `introduced` |
| `--fail-at` | Lowest failing severity: `medium`, `high`, `critical`. | `high` |
| `--diff-risk` | `warn`, `error`, `off`; `LEVEL` for all three rules, `RULE=LEVEL` for one; repeatable. | `warn` |
| `--path` | Path inside the repository. | cwd |
| `--format` | `table`, `json`, `markdown`, `github`, `sarif`, `gitlab` (GitLab Code Quality report). | `table` |

Git only (no index, database, API key); matches changed files' base and head findings by file, marker, symbol, never line:

- Introduced on changed lines, at `--fail-at` or above: fails.
- Worsened, at `--fail-at` or above: warns; fails with `--fail-on worsened`.
- Either below `--fail-at`, or in a test file: warns.
- Moved or renamed with its code, off changed lines, or not code shape (performance, history, coverage): context only.

**Diff-risk rules** read changed text in any supported language; markers moved with their code to another file are ignored.

- `added-suppression`: new lint, type-check, coverage or repowise suppression comment or attribute, or biomarker newly disabled in `.repowise/health-rules.json`.
- `weakened-tests`: new unconditional skip or focus marker, fewer test cases or assertions, looser coverage threshold.
- `test-only-branch`: new test-environment check in production code.

**REVSPEC** as for [`security check`](#repowise-security-check-revspec). Both sides use the base's
`.repowise/health-rules.json`; a change cannot loosen its gate. An unread code file (unparsable, over 1.5 MB) warns;
touching no readable file passes with a note.

**Exit codes.** `0` passed (warnings included); `1` failed; `2` not evaluable: no git repository, unknown revision, no
merge-base in a shallow clone, invalid `health-rules.json` at the base, over 300 changed code files, no readable changed
code file, internal error.

---

### `repowise decision`

Record, read and govern architectural decisions. A decision an agent records
comes into force when the commit it cites lands on the default branch; mined
records are background until someone puts them in force.

```bash
repowise decision list
repowise decision show ID
repowise decision add                   # interactive
repowise decision add --title T --decision D  # no prompts, lands as background
repowise decision add --agent SLUG --decision D --rationale R --affects PATH  # an agent's own record
repowise decision candidates            # the background records; these govern nothing
repowise decision discover              # a prompt for your agent: check the background records on the busiest files
repowise decision discover --agreements # a prompt that moves working agreements into CLAUDE.md
repowise decision confirm ID...         # put in force
repowise decision reaffirm ID...        # renew an accepted decision after re-reading it
repowise decision pin ID...             # hold a decision in force as law: agents ask before replacing it
repowise decision unpin ID...           # it stays in force; agents may replace it again
repowise decision dismiss ID...         # tombstone (sticky; never re-proposed)
repowise decision merge ID INTO_ID      # fold into a decision in force (--agent signs)
repowise decision dedupe                # fold duplicate background records (dry run unless --apply)
repowise decision split ID              # flag as bundling two choices; never splits it
repowise decision deprecate ID          # optionally naming its successor
repowise decision health
repowise decision status                # what capture did and cost, and what came into force this week
repowise decision export                # decisions in force to .repowise/decisions.yaml
repowise decision import                # reconcile the store to that file
repowise decision import --force        # re-accept despite a stale base token
repowise decision push                  # decisions recorded here, to this repo on repowise.dev
repowise decision pull                  # decisions in force there that this store lacks
repowise decision migrate               # classify pre-split rows (dry run unless --apply)
repowise decision config show                   # resolved policy
repowise decision config mode off|read-only|full  # the one switch for the layer (full)
repowise decision config preset NAME            # default | off | local_only | balanced | full
repowise decision config discovery              # broad discovery call budget
repowise decision config agent-acceptance --on|--off  # may an agent grant authority? (on)
repowise decision config approval --on|--off          # new decisions wait for a person (off)
repowise decision config capture-prompt --on|--off    # agent records what it committed (on);
                                                      # --on installs the shell hook
repowise decision config upkeep-prompt --on|--off     # after a commit, settle the decisions
                                                      # its files are under (off)
repowise decision config session-start --on|--off     # decisions at session start (off)
repowise decision config update-mining --on|--off     # update mines new history with a model (off)
repowise decision config sync --on|--off              # push and pull during update (off)
repowise decision source list                   # source registry and state
repowise decision source set SRC --on|--off     # switch one source
repowise decision source set SRC --llm|--no-llm # switch only its model stage
repowise decision llm --on|--off                # all decision-extraction model calls
```

Every subcommand takes `--format` (`table` default, or `json`) and an optional `[PATH]` last.

`export` writes a per-entry `base_token`. Keep it when editing: `import` skips
conflicting edits if the store changed after export and lists them in its
summary. Entries without tokens keep the previous import behaviour.
`import --dry-run` previews the result; `import --force` bypasses only the token
check, preserving alias, duplicate and superseded-entry skips.

**`add`**

| Flag | What it does | Default |
|------|--------------|---------|
| `--title` | Short title. With `--agent`, defaults to the decision's opening words. | |
| `--decision` | What was chosen. | |
| `--context` | What forced it. | |
| `--rationale` | Why. | |
| `--alternative` | Rejected alternative. Repeatable. | |
| `--consequence` | Accepted tradeoff. Repeatable. | |
| `--affects` | File or module governed. Repeatable. | |
| `--tag` | Tag. Repeatable. | |
| `--evidence-commit` | Commit it was made in. Repeatable. | |
| `--kind` | `architectural` governs code; `agreement` governs how work is done (no files, never checked against code). | `architectural` |
| `--agent` | Record as this agent's (source `agent`, e.g. `claude_code`); acceptance then needs evidence. | |
| `--session` | The agent session recording it. Needs `--agent`. | |

- `--title` plus `--decision` (or `--decision` with `--agent`): no prompts, prints the new id. Any flag, or `--format json`, without them is refused.
- Flag-driven records land as background (`proposed`), interactive ones in force (`active`); `repowise decision confirm <id>` puts one in force. An `--agent` record citing `--evidence-commit` comes into force when that commit lands on the default branch (merge, squash or rebase), unless `config approval` is on or the mode is not `full`.

**`candidates`**

| Flag | What it does | Default |
|------|--------------|---------|
| `--state` | `open`, `accepted`, `merged`, `needs_split`, `dismissed`, `all`. | `open` |
| `--lane` | Extraction source: `pr`, `session`, `session_discovery`, `comment`, `git_archaeology`, `adr`, `inline_marker`, `conventions`, `cli`. Not the Decisions page sections. | all lanes |
| `--limit` | Max listed. | `30` |

**`confirm`, `reaffirm`, `pin`, `unpin`, `dismiss`, `deprecate`, `merge`, `split`**

| Flag | What it does | Default |
|------|--------------|---------|
| `--reason TEXT` | `confirm`: rationale, or why a constraint needs none; corrects the record. `reaffirm`: why it still holds. `pin`, `unpin`, `dismiss`, `deprecate`: why. `split`: what the two choices are. | |
| `--scope PATH` | `confirm`: file or module governed. Repeatable; replaces the proposed scope. | proposed scope |
| `--evidence REF` | `confirm`, `reaffirm`: commit, file or link. Repeatable. | |
| `--as NAME` | `confirm`: accepter other than git identity. | git identity |
| `--superseded-by ID` | `deprecate`: lineage edge to the replacement; deprecated id keeps resolving. | |
| `--force` | `dismiss`, `deprecate`: retire a pinned decision. A person's flag: refused with `--agent`. | off |
| `--agent SLUG` | Sign as an agent (e.g. `claude_code`). Granting is refused only under `agent-acceptance --off`. | |
| `--session ID` | Signing agent session. | |
| `--yes` / `-y` | `dismiss`: skip the prompt (as does `--format json`). | off |
| `--preview` | Not `split`: report each id's outcome, write nothing. | off |

- `confirm` puts a background record in force; on a decision already in force it refuses and points at `reaffirm`. `reaffirm` refuses a background record.
- `merge` needs a target in force: confirm the target first, or merge the other way.
- `pin` takes only a decision in force. A pinned decision is refused to `dismiss`, `deprecate` and `deprecate --superseded-by` from an agent, which is told to ask a person; a person passes `--force`, or unpins it first. Pinning never changes who the decision reads as accepted by.
- A dismissed or deprecated background record records its signer on its review row.
- With `--format json`, every verb but `split` returns `{action, preview, results, succeeded, failed}`, even for one id.

**`dedupe`, `migrate`, `export`, `import`**

| Flag | What it does | Default |
|------|--------------|---------|
| `--apply` | `dedupe`, `migrate`: write the plan; else report only. | off |
| `--tau` | `dedupe`: cosine fold threshold, `0.5` to `1.0`. | `0.83` |
| `--limit` | `dedupe`: clusters listed. `migrate`: reasons listed. | `10` |
| `--force` | `export`: overwrite a committed manifest from a store that accepted nothing. | off |
| `--dry-run` | `import`: write nothing. | off |

- `migrate` and `import` first delete the inert supersede pointers an older version left, and list each one as `stale`. `migrate` also lists each pointer it leaves `unplaced`, which resolves to nothing. With `--format json`, both return the repairs as `repaired`; only `migrate` also returns `unplaced`.
- Once `.repowise/decisions.yaml` exists, `update` rewrites it as `export` would when the store changes, and leaves it alone when it holds edits the store has not read. `update` never creates it.

**`push`** / **`pull`**

| Flag | What it does | Default |
|------|--------------|---------|
| `--dry-run` | `push`: list each record and its payload; nothing sent, no sign-in. | off |

- Both need `decisions.sync` on, `repowise login`, and a GitHub `origin`; otherwise they refuse with the reason.
- `push` sends decisions in force whose source is `agent` or `session`, each once, with its evidence references and one verbatim quote. Per record: `created`, `duplicate`, `refused` with the reason, `skipped`, or `not_sent`. Exit 1 when any record was refused or not sent.
- `pull` takes decisions recorded on repowise.dev, not ones its index found. Reports `received`, `updated`, `retired`, `unchanged`, `skipped`. A server without the route reports that nothing is available.

**`list`**

| Flag | What it does | Default |
|------|--------------|---------|
| `--status` | `active`, `proposed`, `deprecated`, `superseded`, `dismissed`, `all`. | `all` |
| `--source` | `adr`, `agent`, `cli`, `comment`, `commit`, `conventions`, `git_archaeology`, `inline_marker`, `llm_inferred`, `pr`, `pr_review`, `session`, `all`. | `all` |
| `--proposed` | `--status proposed`. | off |
| `--stale-only` | Only accepted decisions at `needs_review`, the set `decision health` counts as stale. | off |
| `--limit` | Max rows listed. | `100` |
| `--all` | Every matching row; overrides `--limit`. | off |

- The table ends with `Showing N of M decisions` when rows were cut, else `M decisions.`; JSON carries `total` (rows matching the filters) and `truncated`.

**Capture control**

| Flag | What it does | Default |
|------|--------------|---------|
| `--dry-run` | Every `config` subcommand but `show`, `source set`, `llm`: print the change, write nothing. | off |
| `--format` | `json` returns the full source registry. | `table` |
| `--max-sessions` | `config discovery`: session deltas one broad call reads (1-24). | `12` |
| `--max-input-tokens` | `config discovery`: input-token ceiling per broad call (2000-60000). | `30000` |

- `config discovery` without budget flags prints the resolved policy. Broad discovery is the `session_discovery` source: off in `default`, on in `balanced` and `full`.
- `config mode` sets the layer's one switch and resets the finer switches to that mode's defaults. `full` records and shows decisions; `read-only` shows what the repository holds and records nothing (no mining, no capture prompt, no agent putting a decision in force, `push` refused, `pull` allowed); `off` shows and records nothing, and `get_why` answers only that decisions are off. A finer switch set afterwards wins, except under `off`. See [CONFIG.md](CONFIG.md#mode).
- `config preset` keeps the mode and every switch; it changes which sources `init` mines.

**Putting in force.** A decision is in force once it has an acceptance: `confirm`, an agent's record whose commit landed on the default branch, a committed ADR marked accepted, or `import`. Extraction, recurrence across sessions and confidence stop at background (`proposed`).

- `confirm` needs a reason, a scope and an evidence reference (flags supply what is missing), else refuses. JSON refusal: `{"error": "acceptance_refused", "blockers": [...]}`, exit 1 (not a crash).
- `candidates` lists first what the contract would accept at the last index; `Acceptable` reads `yes` or `confirm`'s blockers (JSON: `blockers`).
- `list --status` filters a status column kept for older readers, not what is in force; `candidates` is the
  authoritative background list. The Decisions page shows In force, Recent, Background and History over the acceptance join.
- `confirm` and `dismiss` take many ids, each applied independently: a refused id commits the rest and exits 1. `--preview` runs the contract, then rolls back.
- JSON: one id emits `{"id", "status", "action"}`; several, or `--preview`, emit `action`, `preview`, `succeeded`,
  `failed` and `results[]` (`given`, `id`, `title`, `ok`, then `action` / `status` or `error` / `blockers`, e.g. `"no
  scope: name the files or modules it governs"`).

**`status`.** Mode, policy, preset; per source: state, why no call, what it captured and when; the In force count
and the other sections, the pinned count, backlog acceptable today versus blocked, its age; staging queues; decision-extraction model spend; and
**recent**: the decisions put in force in the last 7 days, newest first, each with who put it in force (an agent, or a
person) and the commit it landed in (the table shows 10, `--format json` lists them all under `recent.decisions`). No
run ledger: spend is all-time with the last call named; a queue the store predates reads absent, not zero.

```
repowise decision status

  Decision capture

    Mode full  ·  Decision capture on  ·  LLM extraction on  ·  preset default

  Source             Status               Records  Accepted  Last seen   Why
  inline_marker      enabled              4        2         2026-08-31  Runs with model structuring.
  pr                 skipped_no_provider  213      0         2026-08-31  No LLM provider is configured.
  session_discovery  disabled             0        0         -           This source is switched off.
```

**Scripting.** Unknown id: `confirm`, `dismiss`, `deprecate`, `show` exit non-zero with `{"error": "decision_not_found",
"decision_id": "..."}`. JSON `list` gives full ids (table: 8-character prefixes); JSON `show` / `health` skip display
caps.

---

### `repowise coverage`

Ingest coverage reports and gate a change on patch coverage in CI.

```bash
repowise coverage setup                 # how to write a report here (`evidence setup`, coverage part)
repowise coverage add [PATHS...]        # ingest (+ per-test map when contexts exist)
repowise coverage status                # ingested coverage, production files it leaves out, "Test-to-code map" counts
repowise coverage export [REPORT] [-o FILE]  # the per-test map as gzipped JSON, for upload from CI
repowise coverage check [REVSPEC]       # gate a change on patch coverage (CI)
repowise coverage suggest-gates
repowise coverage add web.lcov api.lcov          # merged, hit wins
repowise coverage add 'artifacts/**/lcov.info'   # every shard
repowise coverage add web/coverage/lcov.info=web # paths relative to web/
pytest --cov=<package> --cov-context=test        # .coverage with contexts (needs pytest-cov)
repowise coverage add .coverage                  # per-test map
```

`init` / `update` auto-ingest; `add` is the manual path. Per-file line/branch coverage clears `untested_hotspot` for tested files wherever their tests live.

| Flag | What it does | Default |
|------|--------------|---------|
| `--path` | Repo path. | `add`: cwd / workspace primary; `status`: cwd |
| `--format` | `add`: force a parser (`lcov`, `cobertura`, `clover`, `repowise-json`, `go-coverprofile`, `jacoco`, `apex`, `delphi-codecoverage`). `status`: `table` or `json`. | `add`: auto-detect; `status`: `table` |
| `--strict` | `add`: also exit non-zero when some report files do not map. | off |
| `--allow-partial` | `add`: store even when over half does not map; rows flagged partial. | off |
| `--verbose` / `-v` | `add`: debug logs. | off |

- `PATH`: report path or quoted glob, relative to cwd, as in `check --report`; read as `PATH=PREFIX` (like `path_prefix`
  in `coverage.paths`) only when it matches nothing. No match exits 2. Success syncs the opt-in hook
  `hooks.coverage_reingest`.
- `add` ends with one `Next: <title>: <command>` line: the step `repowise next` leads with (connect your agent,
  the docs), else `repowise next` for the list. `evidence add` and `sources sync` end the same way, and their
  JSON carries it as `next` (`title`, `impact`, `command`; `command` is null when the step is to restart a
  configured agent and ask it, which the line then says; `evidence add` carries it only on a stored run).
- Over half unmapped: stores nothing, exits `1`, suggests a `coverage.strip_prefix` or `coverage.path_prefix`. `init` /
  `update` keep nothing from it, so their re-read clears an `--allow-partial` fragment.
- Formats: LCOV, Cobertura, Clover, JaCoCo XML, Go coverprofile (`go test -coverprofile`), DelphiCodeCoverage XML, Salesforce Apex JSON. With no path, discovers
  `coverage/lcov.info`, `.coverage`, `coverage.out`, `target/site/jacoco/jacoco.xml` and similar.
- *Test-to-code map* (which test covers which lines: "which tests exercise this change"): from a context-recorded
  `.coverage` or per-test lcov; without contexts, per-file only. Separate from the per-file aggregate and `health`.
  `.coverage` lacks executable lines, so gives only this map; `coverage lcov` exports per-file data.
- `export`: writes the stored map, or with `REPORT` (a `.coverage` with contexts or a per-test lcov) that report's
  map with no index needed, to `-o` (default `per-test-map.json.gz`) in the stored layout, format
  `repowise-test-map-v1`: a few MB where the raw `.coverage` is too big to send. Exits 1 when there is no map.

#### `repowise coverage check [REVSPEC]`

Gate a change on its **patch coverage**: the share of changed executable lines the tests ran.

```bash
repowise coverage check origin/main...HEAD --report coverage/lcov.info --fail-under 80
repowise coverage check origin/main...HEAD --report 'artifacts/**/lcov.info' --min-coverable-lines 5
```

Needs only git and a report (no index, no LLM key). Paths resolve against `git ls-files`, added files included.

| Flag | What it does | Default |
|------|--------------|---------|
| `--report` | Path or glob, relative to cwd; `PATH=PREFIX` as in `add`. Repeatable, merged hit-wins. | `coverage.paths`, else discovery |
| `--report-format` | Force a parser (as `add --format`). | auto-detect |
| `--fail-under` | Exit 1 below this % (0-100). Unset anywhere: no gating. | `coverage.fail_under` |
| `--min-coverable-lines` | Fewer changed measured executable lines: reported, never fails (`too_small`). | `coverage.min_coverable_lines` |
| `--fail-under-risky` | Exit 1 when risky files' % is below this. | `coverage.fail_under_risky` |
| `--fail-under-branches` | Exit 1 when branches taken on changed lines are below this % (0-100); never blended. | `coverage.fail_under_branches` |
| `--base-report` | Report at the base (merge-base for `A...B`), read like `--report`, repeatable. Adds `project`. | |
| `--max-drop` | Exit 1 when project coverage drops over this many points (0-100). Needs `--base-report` or an index ingest at the base. | `coverage.max_drop` |
| `--path` | Path inside the repo. | cwd |
| `--format` | `table`, `json`, `markdown`, `github`. | `table` |

- `--report`: `**` skips dependency, cache, build dirs; `=` splits on the last one.
- Risky: index hotspots or bug magnets, else the top bug-fix quartile. No risky or no branching changed line: `no_data`, exit `0`.
- REVSPEC: `base...head` (since the fork, the PR view), `base..head`, or one commit; explicit in CI. Omitted:
  `<base>...HEAD`, base from `GITHUB_BASE_REF`, `CI_MERGE_REQUEST_TARGET_BRANCH_NAME`, `CHANGE_TARGET` or
  `BITBUCKET_PR_DESTINATION_BRANCH` (as `origin/<name>`), else `origin/HEAD`, local `main` / `master`, `origin/main` /
  `origin/master`; else exit 2.
- Reports: `--report`, else `coverage.paths` in `.repowise/config.yaml`, else (with `coverage.auto_discover`)
  `coverage/lcov.info`, `coverage.xml`, `coverage.out`, `**/target/site/jacoco*/jacoco.xml`, root-module
  `build/reports/jacoco/**/*.xml`; nested Gradle modules need `--report`. Config is read at the git toplevel, even with
  `--path`.
- Export `.coverage` with `coverage lcov` or `coverage xml`. A new untested file must still be in the report; see [Coverage reports per language](../start/CI.md#coverage-reports-per-language).

**File statuses.** Changed comment or blank lines count as neither.

| Status | Meaning | Counts toward the % |
|--------|---------|---------------------|
| `measured` | Named; some changed lines executable | Yes |
| `no_coverable_changes` | Named; no changed line executable | No |
| `not_in_report` | Measured extension, not named (e.g. new untested file) | No, listed "not in report", never 0% |
| `no_line_data` | Named without an executable-line set | No |

- Out of scope, only counted: changed tests, unmeasured types (docs, config). Left out, counted as ignored: `coverage.ignore` (gitignore syntax) matches.
- Go coverprofile paths under a `go.mod` module path map to its directory, unless a per-report prefix or `coverage.path_prefix` is set.
- Percentages floor to one decimal (79.99% shows 79.9%); the gate uses the unrounded value.

**Risk and hints.** Risk per file: git bug-fix history, plus hotspot, bug-magnet and dependent counts with an index (a
missing one never fails). Risky files first; worded "Risk" column. With an index, each uncovered range names a test to
extend ("Extend" column, annotation suffix, JSON `hints`): "extend tests/test_auth.py (inferred: calls reach `login`)",
"(measured: runs other lines of `login`)", "(inferred: imports this file)", "no test reaches this; add one". Hints never
change the verdict.

**Path-scoped gates.** Each `coverage.gates` entry (`name`, `paths` as gitignore-style globs from the repo root,
optional `fail_under` 0-100 and `informational`) judges its matching measured changed files like the whole change; a
file can count in several.

- The whole change's small-change tolerance applies: every gate (risky too) reads `too_small` under it.
- Matched unmeasured files: `unmeasured_file_count`, outside the %.
- A failing non-informational gate makes `gate` `fail` and leads the headline with its counts.
- Table lists every gate; markdown up to 10, failing first. See [Path-scoped gates](../start/CI.md#path-scoped-gates) and `repowise coverage suggest-gates`.

**`github` format**, in order: up to 10 `::warning` annotations (riskiest file, then largest range; risky ones titled
"Uncovered change in a risky file") plus a `::notice` counting the rest; `::error::` per failing gate (whole,
non-informational path, risky, branch); `::notice::` per informational gate below threshold, tolerance-exempted gate, or
set but unapplied branch gate; "Partly taken branch" `::warning` per partly taken range (same cap); markdown to
`$GITHUB_STEP_SUMMARY` when set. Markdown and `github` also list files that lost coverage outside the change.

<details><summary><code>json</code> fields</summary>

- Top: `patch_coverage_pct`, `covered_line_count`, `coverable_line_count`, `threshold`, `min_coverable_lines`, `gate` (`pass`, `fail`, `no_data`, `not_set`, `too_small`; `fail` if any gate fails).
- `file_counts`: `measured`, `not_in_report`, `no_line_data`, `no_coverable_changes`, `stale_file` (stored coverage only, always 0 here), `out_of_scope`.
- `files[]`: `file_path`, `status`, `changed_line_count`, `coverable_line_count`, `covered_line_count`,
  `patch_coverage_pct`, `uncovered_ranges`, `branch_taken`, `branch_total`, `partial_ranges` (0/empty without branch
  data); `risk` (`fix_pressure`, `dependents`, `hotspot`, `bug_magnet`, `basis`, `risky`, `reasons`); `hints` (null
  without index; per range: `range`, `symbol`, `tests`, `basis` `per_test`/`call_graph`/`import_graph`/`none`, `total`).
- `scope`: `label`, `source_formats`, `reports`, `report_path_count`, `unmatched_report_path_count`, `ignored_file_count`, `config_errors`, `branch_data` (`per_line`, `none`, `stored_before`).
- `path_gates[]`: `name`, `paths`, `informational`, `measured_file_count`, `unmeasured_file_count`; `risky`:
  `file_count`. Both also carry `covered_line_count`, `coverable_line_count`, `patch_coverage_pct`, `threshold`, `gate`.
- `project` (null without base): `basis` (`base_report`, `history`), `base_commit`, `head_commit`, `base` / `head`
  (`covered_line_count`, `coverable_line_count`, `coverage_pct`), `delta_pct` (points), `max_drop`, `gate`,
  `incomparable` reasons, `outside_change_note`, `outside_change[]` (null on history basis or when most files do not
  line up: `file_path`, `status` `changed`/`no_longer_measured`, `newly_uncovered_ranges`, `newly_uncovered_line_count`,
  `newly_covered_line_count`, `base_pct`, `head_pct`, `causes` (`kind`
  `test_deleted`/`test_modified`/`dependent_changed`, `path`, `basis` `per_test`/`graph`/`name`)).
- `branches` (null with no branch data and no branch gate): `branch_taken`, `branch_total`, `branch_coverage_pct`, `partial_line_count`, `threshold`, `gate`.

</details>

**Exit codes.** `0` pass or nothing to judge (no threshold, no measurable lines, under tolerance). `1` a gate fails
(`--fail-under`, non-informational path gate, `--fail-under-risky`, `--fail-under-branches`, `--max-drop`). `2` could
not run:

<details><summary>Exit 2 cases</summary>

- No report, a `--report` matching nothing, none readable or matching a repo file, all in `coverage.ignore`; unknown
  revision, no merge-base (shallow clone), single commit at a shallow boundary, not a git repo.
- Malformed `coverage.fail_under` / `coverage.min_coverable_lines` / `coverage.fail_under_risky` / `coverage.fail_under_branches`, or an unusable `coverage.gates` entry (named).
- `--fail-under-risky` on a shallow clone or a measured file with unreadable risk, unless the flat, a path or the branch gate already failed (then `1`).
- `--fail-under-branches` without per-line branch data (`no_branch_data`); from config alone, a note, exit `0`.
- `--max-drop` / `--base-report` with a base missing, incomparable, or with no coverable line on a side (same exception); from `coverage.max_drop` alone, a note, exit `0`.

</details>

**Shallow clones.** Shallow CI clones lack the merge-base (exit 2); fetch full history. Action, GitLab template, recipes: [Repowise in CI](../start/CI.md).

#### `repowise coverage suggest-gates`

Propose path-scoped gates for `coverage.gates`.

```bash
repowise coverage suggest-gates --format json
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--path` | Path inside the repo. | cwd |
| `--format` | `yaml` (paste below `coverage:`) or `json`: `{"sources": [{"source", "detail", "gates": [{"name", "paths"}]}]}`. | `yaml` |

**Sources**, in order, each labelled in a comment:

- **CODEOWNERS:** first of `.github/CODEOWNERS`, `CODEOWNERS`, `docs/CODEOWNERS`, `.gitlab/CODEOWNERS`; a gate per
  owner. A later, possibly overlapping pattern not theirs (owner-less too) becomes a `!` exclusion; `*` drops earlier
  gates, makes none; a fully overridden owner gets none. Handles escaped spaces, tab-separated comments, GitLab
  `[Section] @owners` defaults.
- **Top-level packages from `git ls-files`:** each directory under `packages/`, `apps/`, `services/`, `libs/` with a non-test source file, else each top-level source directory.
- **Graph communities** (indexed): 3+ source files, over their directories, named by common directory; 10 largest, minus
  package-gate glob duplicates. Comment names the indexed commit, or no index, unreadable, no communities.

**Output.** First two sources need no index. Writes nothing, sets no `fail_under`. Pastes below `coverage:`; repeated names get `-2`, so it is valid config as printed.

### `repowise evidence`

Ingest runtime evidence: a profile, benchmark results, test timings or query counts, as one
[`repowise-evidence-v1`](../architecture/runtime-evidence.md#the-repowise-evidence-v1-document) file per run, or a
profile in the profiler's own format ([Speedscope JSON, Go pprof, V8 `.cpuprofile`, `jfr print`
text, collapsed stacks or Python cProfile/pstats](../architecture/runtime-evidence.md#profiles-as-the-profiler-wrote-them)) or benchmark results in the
runner's ([pytest-benchmark, Google Benchmark, hyperfine or Vitest benchmark JSON, Criterion estimates, or `go test -bench` output](../architecture/runtime-evidence.md#benchmark-results-as-the-runner-wrote-them)),
a test run's [JUnit XML or `go test -json`](../architecture/runtime-evidence.md#test-reports-as-the-runner-wrote-them),
or a [`pg_stat_statements` CSV](../architecture/runtime-evidence.md#statement-statistics-from-pg_stat_statements), converted first. Several profiles of one run (a parent process and its workers, or a directory
holding one file per process) merge into one run, and so do JUnit XML reports (a Maven or Gradle
report directory, other files in it left out).

```bash
repowise evidence add prof.json --workload "cli build" --class entry_point --commit $(git rev-parse HEAD)
repowise evidence add prof.speedscope.json --workload "cli build" --class entry_point --commit $(git rev-parse HEAD)
repowise evidence add app.prof --workload "cli run" --class entry_point --commit $(git rev-parse HEAD)
repowise evidence add stacks.txt --workload "api" --class load_test --value-kind cpu --commit $(git rev-parse HEAD)
repowise evidence add cpu.pprof --workload "go test ./pkg" --class unit_test --commit $(git rev-parse HEAD)
repowise evidence add app.cpuprofile --workload "node app.js" --class entry_point --commit $(git rev-parse HEAD)
repowise evidence add bench.json --workload "pytest bench" --class benchmark --commit $(git rev-parse HEAD)
repowise evidence add bench.json --workload "go bench" --class benchmark --format json
repowise evidence add parent.json worker-1.json worker-2.json --workload "build" --class entry_point --commit $(git rev-parse HEAD)
repowise evidence add .repowise/node-app --workload "node app" --class entry_point --commit $(git rev-parse HEAD)   # every file in the directory
repowise evidence add target/surefire-reports --workload "maven tests" --class unit_test --commit $(git rev-parse HEAD)
repowise evidence add statements.csv --workload "prod db"   # psql --csv over pg_stat_statements: production
repowise evidence status --format json   # newest run of each workload
repowise evidence tests                  # groups of tests that make the suite slow, and the slowest tests
repowise evidence setup --format json    # what to run here, per unit, and how to ingest it
```

`repowise evidence setup --write` also writes a CI file, one job per build unit that runs its tests
with coverage and JUnit XML on pull requests and default-branch pushes and keeps the report and test <!-- repowise-drift-ignore -->
results as artifacts: `.github/workflows/repowise-evidence.yml`, or `.gitlab/repowise-evidence.yml`
(include it from `.gitlab-ci.yml`) when the repository has a `.gitlab-ci.yml` and no GitHub workflows.
`--ci github|gitlab` picks one; GitLab skips a unit whose command needs its GitHub Actions step
(Gradle without the JaCoCo plugin) and says so. A different file already at that path is left alone, and a repository
with no unit repowise has a test command for gets no file; both exit `1`. Without `--write`, setup
writes nothing.

| Flag | What it does | Default |
|------|--------------|---------|
| `--workload` | What ran, e.g. `cli build`. Required. | |
| `--command` | The command line that ran it, e.g. `black src`: one program and its arguments, one line of up to 1,000 characters, no shell syntax (`;`, `&`, `|`, `$`, backticks, `<`, `>`, brackets, `!`) outside quotes. A single-quoted argument holds any of them (`jq -c '.[] | select(.a)' data.json`); inside double quotes `$`, backticks and `!` are still refused. The verify line that prints it assumes sh, bash or PowerShell quoting, not cmd.exe's. An entry point's `verify` reruns it under `perf measure`; without it, a name that does not read as a command gets `<command that runs NAME>`. The `evidence setup` ingest line passes it for an entry point of a unit at the repository root. | the script a pyinstrument Speedscope file names (`python <script> [<arg>]`, a script run with at most one argument), else none |
| `--class` | `unit_test`, `benchmark`, `entry_point` or `load_test`. Required, except for a test report (JUnit XML, `go test -json`), stored as `unit_test` unless a class is named, and a `route_latency` or `statement_stats` file, which is production by its kind and refuses a class. `production` is refused: only a verified source or a production kind sets it. | |
| `--commit` | The full SHA measured. Required when the file has no `commit_sha` and for a converted file, except a production file (its window spans deploys); must agree with the file's commit otherwise. | the file's `commit_sha` |
| `--checkout-root` | The checkout the run used. | the repository root |
| `--dirty` / `--clean` | Whether the tree had uncommitted changes when measured. | the file's `dirty`, else the working tree when the commit is HEAD |
| `--environment` | Where it ran, one word of up to 32 characters. | the OS and whether this is a CI job: `linux-ci`, `macos-local`, `windows-local`; `production` for a production file |
| `--input-format` | Read FILE as `repowise-evidence-v1`, `speedscope`, `pprof`, `cpuprofile`, `pstats`, `pytest-benchmark`, `google-benchmark`, `go-test-json`, `jest-json`, `go-bench`, `hyperfine`, `vitest-bench`, `criterion`, `junit`, `pg-stat-statements`, `micrometer-prometheus`, `jfr`, `collapsed`, `errors-export`, `sentry-issues`, `sentry-event`, `otlp-json` or a format a plugin registers. | detected from the content |
| `--value-kind` | `cpu` or `wall`: the clock a converted profile sampled. Required when the profiler's output does not say (collapsed stacks, py-spy). | the profile's own: pyinstrument and cProfile `wall`, pprof `cpu`, `.cpuprofile` `wall` |
| `--allow-partial` | Store the run even when over half its entries do not map; flagged partial. | off |
| `--measured-at` | When the run was measured: ISO 8601 with its UTC offset (wins over the file's), or `now` (used when the file records none). | the time the file records: pprof `time_nanos`, `go test -json` event times, a JUnit `timestamp` with its offset, pytest-benchmark `datetime`, Google Benchmark `context.date` with its offset, a v1 window's end; else unknown |
| `--window START/END` | The wall-clock window the run covers, two ISO 8601 times with their UTC offsets, START first (`2026-12-05T09:00:00Z/2026-12-05T09:02:00Z`), for a file that states none: a profile recorded while a production window ran. Stored with the run as a v1 file's `window` is, and its end dates a run whose file records no time. Refused for a file that states its own window; adding the same run again with another window corrects it. | none |
| `--path` | Repo path. | cwd, or the workspace primary |
| `--format` | `table` or `json`. | `table` |

- Entries join to indexed functions by exact path and qualified name (the start line settles
  overloads). Anything else is skipped and counted by reason: `unknown_file`, `unknown_symbol`,
  `ambiguous_symbol`, `generated` or `vendored` code, `dirty_file` (edited since the commit,
  checked when the commit is HEAD), `duplicate`, and the file's own reasons such as `outside_repo`.
  A benchmark or test is kept without its function instead, counted under `unlinked` (a JUnit test
  whose dotted name leads to no single indexed file as `unplaced`).
- A converted profile joins frames only under `--checkout-root`, each checked by a second signal,
  and prints where the run's time went (production repo code itself, waits such as event-loop
  selects, joins and sleeps, and libraries, then `managed code running` for a `dotnet-trace` export, and the idle
  threads left out of the run's total when there are any: Python threads parked waiting for work in a
  lock, queue or sleep, or in a thread's own loop with nothing under it, or .NET threads blocked in a
  wait, with no repo frame on them, in none of the three and named as a share of all the time
  recorded) and the share of repo frame
  time skipped, by reason. An installed Python environment inside the checkout (`.venv`, `venv`)
  is outside the repo, never skipped repo frame time; vendored and generated files under the
  checkout (a `node_modules` beside the code) are named apart, left out of the printed skip rate
  and charged to their callers (the JSON `skip_rate` and `skipped_share_by_reason` still count
  them, as `vendored` and `generated`). A library holding 10% or more of the run on stacks with no repo frame
  at all (work it resumes after an `await`) is named by package, up to three: `prettier 46% of
  the run, with no repo function on its stacks`. Functions are stored and
  ranked by self time, waits excluded. The JSON payload carries the same under `conversion`
  (`idle_share` only when some thread idled, `managed_share` only for a `dotnet-trace` export,
  `unowned_libraries` only when a library is named).
- When a quarter or more of a run that spent under 10% in the checkout's code ran two or more of
  this repository's production modules from `site-packages` (a non-editable install), a warning says to
  install it editable or run it from the checkout (`code: installed_copy` under `warnings`).
- Several FILE arguments are one run: profiles of one format, unit, tool and clock, merged before
  the join and stored, ranked and superseded as one run (`profiles` in the JSON payload says how
  many). Mixed formats, units, tools or clocks, the same file twice, and v1 files or benchmark
  results given together are refused with the reason. A directory stands for the files directly in
  it.
- A single profile that spent at least 1% of its time starting or waiting on other processes
  (Python multiprocessing, process pools and subprocess; Go `os/exec`; Node `child_process`,
  `cluster` and worker threads) is stored with a warning that their work is not in it, also under
  `warnings` in the JSON payload (`code: unprofiled_child_processes`). A run in which no sampled
  frame is in the checkout (a prefork server's master such as gunicorn's arbiter, profiled
  without its workers) gets the same warning, and its "Ranks no function" line says to re-record
  with `py-spy record --subprocesses` or profile the worker processes.
- Evidence from another commit than the indexed one is stored with its commit and is never
  re-mapped. A frame joins only a function whose body reads the same at both commits (comments and
  layout aside), and that row's freshness is `body_unchanged` (`get_context` reads `earlier commit, same body`). The rest count as
  `changed_since_profile`. The JSON result says `commit_checked` (true, or false with the warning
  `profile_commit_unchecked` when git cannot read that commit here). The same file added again with
  the same flags against the same index restamps the stored run; after `repowise update`, or after an
  upgrade that joins entries differently, it is joined afresh and stored as a new run.
- Caps come from the [`evidence:` block](CONFIG.md#the-evidence-block): file size, functions per
  profile, rows per run, runs kept per workload and per kind.
- A profile with no frame in repo code is stored with no rows when its time ran outside repo code
  (libraries, waits, the runtime), so its split still answers "is the time in my code?". A profile
  whose repo frames did not resolve, or that ran another checkout of this repository, is still
  refused. A stored profile run that ranks no function prints why ("Ranks no function: ...", and
  `unranked` in the JSON): most time outside repo code with the split, or
  `N samples, too few to rank any function (the costliest holds M, ranking needs >= 30)`.
- Exits `1` when nothing was stored (no index, an invalid or oversized file, nothing matched, over
  half unmapped without `--allow-partial`), `2` on a usage error. With `--format json`, stdout is
  one document either way.
- `status` lists the newest run of each workload (kind, name, environment) and how many runs each
  kind keeps. Each run says its freshness against the indexed commit (`current`, `stale`, or
  `unknown` when either commit is missing), where its time went (`repo_self_share`,
  `wait_share`, `library_share`; unknown for a run stored before they were recorded, or with no
  total), and its counts. A profile run that ranks no function says why (`unranked`). `--compare` adds what got slower: each workload's newest run against a band
  of up to 5 earlier runs at other commits, and the commits in between that changed a function the
  slower workload ran ([rules](../architecture/runtime-evidence.md#evidence-status)).
- `tests` reads the JUnit XML timings `evidence add` stored (the newest run of each test workload) and says
  where to start: up to 3 groups of tests that run the same production files and take the most time over
  the rest's pace, each with the fixture its tests share when they ask for one, then the slowest tests. A
  suite under a minute, or with no group 5 s over the rest, gets one line. Groups need the per-test coverage
  map; without it the output is how concentrated the time is
  ([rules](../architecture/runtime-evidence.md#evidence-tests)). Timing orders work; it never gates. `--limit` sets how many tests to list (default 20,
  1 to 500). Takes `--path` and `--format`.
- `setup` runs nothing and writes nothing. Per build unit it prints the stack (`unknown` when
  repowise is not sure, with the reason), the test command with coverage (run from the unit's
  `root`), its `prerequisites`, the report paths, reports already `found` on disk, and the exact
  `ingest` line (run from the repository root). Then its `runtime` targets: entry points
  (console scripts, `python -m` packages, a FastAPI or Starlette app served under uvicorn, Go
  `package main`, `package.json` `bin`), benchmarks
  (Go `Benchmark*`, profiled and, as `go bench results`, their printed results with allocations
  per op; pytest-benchmark) and the unit-test suite, in that order, each with a profiler
  command that needs no privileges (pyinstrument in process, `go test -cpuprofile`,
  `node --cpu-prof`), the profile path under `.repowise/`, and the exact `evidence add` line with
  `--workload`, `--class` and `--commit` filled in. A Java unit gets a JDK Flight Recorder run and a
  .NET unit a `dotnet-trace` run, both for the agent to start on the program under load: shown with
  their ingest line in `reason`, never a step. Each unit whose runner repowise knows also has
  `test_timings`: the `flag` that makes its test command write JUnit XML (`-json > go-test.json`
  for Go; `null` for Maven and Gradle, which write it by default), the `env` that command needs as
  name to value (`null` unless the runner reads its report options from the environment, as
  jest-junit does; a Jest unit's `prerequisites` then install `jest-junit` when the package lacks
  it), the `report` path, the `command` (the coverage command with the flag), the `workload` the
  timings are stored under and the `ingest` line. `next_call`'s test step runs that `command` and
  ingests both the coverage report and the timings; a step that needs environment variables
  carries them under `env`, and the unit's `coverage.env` names what its coverage command needs
  (`COVERAGE_CORE=ctrace` for pytest with per-test contexts). Workload names and profile files of a unit below
  the root start with its root (`tools: go bench .`). A Python target's `prerequisites` are the
  unit's own test install plus the profiler, and a JavaScript `bin` target's start with the
  package's install (`npm ci`); the text output prints a target's install steps beside it
  (`needs:`), each once per unit; a Python run that fails writes no profile, and the
  pytest-benchmark and Go steps first remove an older profile, so a failed run's `evidence add`
  stores nothing. An entry point's `command` ends in `<args>`: replace it with the
  arguments of a representative run, since a bare run measures only the usage screen; a served app
  waits for representative requests instead, then Ctrl-C. A target with
  no `command`, no `ingest`, or something left to fill says why in `reason`. A Go `package main`
  of a module that starts a server is recorded under load through net/http/pprof, with the file
  that serves it for the run when it does not import it, and its ingest line. A Go `package main`
  that serves nothing takes no profiler flag. TypeScript a compiler ran has positions in its
  output, and the reason gives the recipe that works (`perf profile -- bun <script>.ts`, or
  `node <script>.ts` on Node 22.18 or later). A recipe whose output this build cannot read says so,
  and an entry point says `<args>` is left to fill. Only a target with an `ingest` line and no `reason`
  enters `next_call`. `next_call` lists the steps to run next, each with its `cwd`: ingest a coverage
  report on disk first, else profile the best runtime target, else run a unit's tests with
  coverage. Until a run that may lead a speed answer is stored (an entry point, a load test or
  production), an entry point waiting for `<args>` leads instead (at the repository root and outside uv,
  as the unit's installs and one [`perf profile`](#repowise-perf-profile----command) step), with `fallback`
  holding what to run when the program cannot run here. What is already stored for the checkout's commit (coverage, a workload's run) is not
  asked for again; once nothing is left, `next_call` is `null` and `reason` says so, so an agent
  that reruns `setup` after each step stops. Before the repository is indexed, the steps are `repowise init --yes --no-prose` and
  `setup` again; no store is created. `coverage setup` prints the coverage part only. Takes
  `--path` and `--format`.

### `repowise sources sync`

Fetch and store evidence from the sources plugins register (an `evidence-source`), the way `evidence add` stores a
file. A source is configured when every setting it declares without a default has a value. For each source the
command reports what it stored, or why it did not, then the next command to run.

```bash
repowise sources sync                          # every configured source
repowise sources sync --source postgres --format json
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--source NAME` | Only this source. | every source |
| `--path` | Repo path. | cwd |
| `--format` | `table` or `json`. | `table` |

- JSON: one row per source with `source`, `seam`, `state` (`stored`, `not_due`, `busy`, `unavailable`, `refused`,
  `failed`, `not_configured`), `batches`, `message`, `next_command` and `missing` (each unset setting with the command
  that sets it). Text output says a source on two seams that ended the same way (Sentry's errors and issues
  missing one token) on one line. Top level `next` (`title`, `impact`, `command`) is where setup goes next, as the closing `Next:` line says.
- `not_due`: the source has nothing to read yet (`repowise-postgres` stores windows at least
  `min_window_hours` long). It keeps its cursor and prints one quiet line, such as
  `next window due in 7 h, after 2026-12-05 18:00 UTC`, with no next command.
- `busy`: another sync of the same source (a cron job, `repowise update`) held it for 15 seconds, so this one
  skipped it and wrote nothing. Each source syncs under a lock in `.repowise/sources/` from reading its cursor to
  saving the new one, so two syncs at once never store the same window twice. A sync that waits reads the cursor
  the first one saved.
- Each source's cursor and last sync are saved in its own file under `.repowise/sources/` (a cursor 0.63 kept in
  `.repowise/state.json` is read until the next sync). Credentials are never saved.
- The built-in `forge` issue source (GitHub and GitLab issues) is always listed and runs once
  `REPOWISE_PLUGIN_FORGE_TOKEN` is set. See [the plugin reference](PLUGINS_REFERENCE.md#issues-from-github-and-gitlab).
- Exits non-zero only when `--source` names an unknown source or one that did not store. `not_due` and `busy`
  exit 0.
- `repowise update` runs the same sync for configured sources after its own work. A failing source prints one line
  and never fails the update. With none configured, update syncs nothing.

### `repowise perf profile -- <command>`

Profile a command once, store what it measured, print the measured rows of that run, and save a
`perf measure` baseline of the same command, so a fix can be checked with `perf measure --against`.
Runs only the command typed after `--` (under its profiler), its baseline runs and `--check`.

```bash
repowise perf profile -- python app.py build
repowise perf profile --check "pytest tests/test_build.py" -- mytool build
repowise perf profile --class entry_point -- go test -run TestEndToEnd ./app
repowise perf profile -- node bin/cli.js build
repowise perf profile -- bun scripts/bench.ts
repowise perf profile -- java -cp build/libs/app.jar com.acme.Main build
repowise perf profile -- cargo run --release -- build
repowise perf profile -- dotnet bin/Release/net10.0/App.dll build
repowise perf profile --duration 60 -- gunicorn app:app   # send it requests while it runs
# after the fix:
repowise perf measure --against before -- mytool build
```

| Command | Profiler | Clock |
|---|---|---|
| `python script.py ...`, `python -m module ...`, a console script the repository declares (`[project.scripts]` in `pyproject.toml`, else `console_scripts` in `setup.cfg`; also behind `uv run`, `poetry run`, `pdm run`, `hatch run`, `pipenv run`), or a program on `PATH` whose shebang runs Python (aws-cli's `aws`, run by that interpreter) | pyinstrument in process, the recipe `evidence setup` prints, in the interpreter that runs the program | `wall` |
| Any other Python command (`pytest`, `python -c`, a Windows `.exe` launcher) | `py-spy record --subprocesses`, with the program's exit code recorded beside it (py-spy exits 0 whatever the program did) | `cpu` |
| `go test ...` (one package) | `-cpuprofile` and `-o` under `.repowise/` | `cpu` |
| `node ...` | `node --cpu-prof`, every process and worker into one directory, merged into one run | `wall` |
| `bun [run] <script>` (`.ts`, `.js` and their kin) | `bun --cpu-prof` into one directory. Bun runs TypeScript itself; `evidence add` joins its positions after the run's functions agree with the index. `bun test` (it writes no profile) and package scripts are refused | `wall` |
| `java ...` (a main class, `-jar`, `-m` or a source file) | async-profiler as an agent (`event=cpu`, collapsed stacks with method signatures) when its `asprof` is on `PATH`; else JDK Flight Recorder (`-XX:StartFlightRecording`, `settings=profile`), printed with `jfr print --events jdk.ExecutionSample` | `cpu` |
| `cargo run`, `cargo test`, `cargo bench`, or a binary under the checkout's `target/` (Linux) | `perf record -e cpu-clock -F 250 --call-graph dwarf`, then `perf script` with each frame's source line, folded into collapsed stacks | `cpu` |
| A C or C++ binary the checkout built (an ELF file no Go or Rust toolchain linked; Linux) | gperftools: `libprofiler.so` preloaded into the program at 100 Hz, then `pprof -proto -symbolize=local` with the binary. Needs no `perf_event_open`; build with `-g -fno-omit-frame-pointer` | `cpu` |
| `dotnet <app>.dll ...` or `dotnet exec <app>.dll ...` | `dotnet-trace collect --format Speedscope --show-child-io`, launching the program; the speedscope export beside the trace is stored, read as thread time (1 ms samples, idle threads left out) | `wall` |

| Flag | What it does | Default |
|------|--------------|---------|
| `--class` | `entry_point`, `load_test`, `benchmark` or `unit_test`. Only an entry point or load test gets verdicts and leads a speed answer. | `unit_test` for `pytest`, `python -m pytest` or `unittest`, `manage.py test`, `node --test`, `go test` and `cargo test`; `benchmark` for `go test -bench`, `cargo bench` and `pytest --benchmark-only`; else `entry_point` |
| `--workload` | The workload name. | the program and up to two subcommand words after it (`app build`, `python app.py build`, `node bin/cli.js build`; `go test ./pkg`, `go bench ./pkg`; `java app.jar build` or `java com.acme.Main build`; `cargo run app build` with `--bin app`, `cargo test parse`) |
| `--profiler` | `pyinstrument` or `py-spy`, for a Python command. | by the command, as in the table |
| `--save NAME` | The baseline name; an existing baseline of that name is replaced. | `before`, kept when it timed the same command; when `before` holds another command, `before-<the command>-<8 hex of it>`, named from the command alone, so profiling commands in turn keeps each one's baseline |
| `--no-baseline` | Profile and store only. | off |
| `--runs` | Timed runs for the baseline, 4 to 1000. | `10` |
| `--timeout` | Seconds one run may take; the run's process tree is killed after it. | `600` |
| `--duration` | Stop the run after this many seconds, as Ctrl-C would, and store what it profiled: for a server you send requests to while it runs. Must be shorter than `--timeout`. Refused on Windows (stop the run with Ctrl-C there). | |
| `--check CMD` | A behaviour check run once before profiling; a failing one stops everything. Stored with the baseline, so `--against` reruns it. | |
| `--format` | `table` or `json`. | `table` |

- The profiler follows the command's shape, never what is installed, so one workload's runs keep one clock. A
  missing profiler is named with its install line (`python -m pip install pyinstrument` where the program
  runs, `python -m pip install py-spy`, `sudo apt-get install linux-perf` and its Ubuntu and Fedora lines for
  Rust, a JDK 11 or later for `jfr`, `dotnet tool install --global dotnet-trace` for .NET) and nothing runs; nothing is ever installed. On macOS py-spy needs
  root: run it with `sudo`, or use `--profiler pyinstrument`. Rust is profiled on Linux only (perf); elsewhere
  the refusal points to an in-process pprof profile and `evidence add`.
- Refused before anything runs: no index (`repowise init --yes --no-prose`), not a git checkout, one quoted
  command holding a pipe, chain or redirect, `go test ./...` (a CPU profile covers one package), a
  `-cpuprofile`, `-o` or `--cpu-prof` of your own, `go run` or a built Go binary (no profiler flag: profile
  it through a test that runs its real work, or a server through `evidence setup`'s net/http/pprof recipe), `npm`, `npx`, `pnpm`, `yarn` and other launchers (profile the
  `node` command they run; Node 22.18 and later and Bun run a TypeScript script as it is), `mvn`, `gradle`, `sbt` and `kotlin` (profile the `java` command they run, or
  take `evidence setup`'s JDK Flight Recorder recipe), a `-XX:StartFlightRecording` or async-profiler agent
  of your own, `cargo build` and other cargo commands that run no code of yours, `dotnet run`, `dotnet
  test` and other `dotnet` commands that start the program in a child process (build it and profile
  `dotnet <bin>/<app>.dll`; for a server, `evidence setup` prints the `dotnet-trace` line that attaches
  to it), and other languages (record a profile with their own profiler; `evidence add` stores it).
- pytest-xdist runs tests in worker processes, which the in-process recipe (pyinstrument, for `python -m
  pytest`) never sees. There, a `-n` in the root pytest config's `addopts` (`pytest.toml`, `pytest.ini`,
  `pyproject.toml`, `tox.ini`, `setup.cfg`) gets `-n0` (before any `--`) for the profiled run and the baseline,
  with a note, and a `-n` typed in the command is refused with the line to run instead. `-n0`, `-p no:xdist`,
  `--collect-only` or a config of the command's own (`-c`) leave it as typed; py-spy (bare `pytest`) follows
  the workers with `--subprocesses` and runs it as typed.
- A run that does not end by itself (a server) is stopped with Ctrl-C, SIGTERM or `--duration`. The command
  runs in a session of its own, so the first Ctrl-C reaches repowise alone, which sends SIGINT to the
  command's process group, as Ctrl-C in its own terminal would; py-spy, `perf record` and JDK
  Flight Recorder write their profile then. The run is stored as it stands: its exit code is not checked, no
  command is stored for a verify line, it is not run again (no 1 ms or every-thread re-run) and no baseline
  is timed, since a stopped run has no end to time. Without `--class`, a stopped run that would be an
  entry point is stored as a `load_test`: its rows are checked by sending the load again. A program still running when `--timeout` ends is killed
  and nothing is stored. A second Ctrl-C aborts at once and stores nothing. A profiler that writes only when
  the program exits on its own (`node --cpu-prof`, `go test -cpuprofile`, gperftools) needs a program that
  exits cleanly on SIGINT (Node: `process.on('SIGINT', () => process.exit())`), else nothing is stored. On
  Windows the console already sends Ctrl-C to the program too, so repowise waits for it to exit; `--duration`
  is refused there.
- The run must exit 0: a failed or timed-out run, a py-spy run that never recorded the program's exit (a
  program that ends before py-spy attaches), or one that moved HEAD stores nothing. Tests that fail fail the
  run, where the `evidence setup` suite recipe keeps them.
- A short pyinstrument run is sampled again. pyinstrument samples every 10 ms, so a CLI's 0.5 s start holds
  about 50 samples, fewer than one function needs to rank (`evidence.rank_min_samples`, 30). A run of 10 s or
  less whose profile holds under 600 samples (where a function with 5% of the run, about what the fifth row
  holds, falls under 30) runs again, sampled every 1 ms, until those runs hold 3,000 samples, at most 20 runs
  while they fit in about 30 s. A run that already holds 600 samples keeps its 10 ms profile: pyinstrument's
  1 ms hook weighs on functions that make many calls, so a re-sample reorders near-tied rows. The stored
  profile merges those runs as one average
  run: every sample counts toward each share and its interval, and times read as one run's. The notes say how
  many runs were merged. When any repeat fails (or runs past 30 s, where it is stopped), the 10 ms profile is
  stored and the notes say why. The repeats run with `--no-baseline` too, so profile a command that does the
  same work each time it runs, as the baseline needs anyway. The rank floor is never lowered. py-spy and the
  other profilers run once.
- pyinstrument samples the main thread alone. When a tenth or more of its run waits in an event loop's select,
  on a result in flight elsewhere (a future, a join, a new thread's start: `asyncio.to_thread`, an executor), or
  starts and waits on other processes (forked workers), the command runs once more under
  `py-spy record --idle --subprocesses` (every thread of every process at every tick, `wall`), and that
  profile is stored instead of the short-run re-sample, with a note: py-spy's wrapper process is left out, the
  threads and processes fold into one run, threads parked waiting for work count as idle, and a wait on work
  another sampled thread or process ran counts in no bucket. When the first run held under 600 samples, py-spy
  samples every 1 ms with `--nonblocking` (not pausing the program, which every 1 ms slows it several times). When no thread but the main one ran
  work, py-spy is missing (or needs root on macOS), or its run fails, the pyinstrument profile is stored and
  the note says why. `--profiler pyinstrument` keeps the main-thread profile.
- A JFR recording or `perf.data` is converted after the run (`jfr print`, `perf script`) and removed; the
  text it becomes is the stored profile. `perf record` follows every process the command starts, so a process
  none of whose frames lies in the checkout (cargo before it starts the program, the compiler) and a build script are left out of the profile and named in
  the notes. A Rust binary built without line tables names no file in any frame, so nothing is stored and
  the refusal names the setting: `debug = "line-tables-only"` under `[profile.release]`, or
  `CARGO_PROFILE_RELEASE_DEBUG=line-tables-only` in the environment of the run and of the baseline.
- The profile is stored as `evidence add` stores it, at HEAD, under the workload and class, with the command
  without the profiler (`--command`) when a verify line can print it as one program. The run's rows are then
  printed as `repowise health` prints them: the run's basis and notes, where to start, and up to 5 rows with
  their next step, why, verdict and verify line. When the run ranks more, one line says how many and where they
  are (`repowise health`, or `get_health(include=["performance"], limit=10)`).
- The baseline times the command without the profiler, as `perf measure --save` does. For `go test` it adds
  `-count=1` (the test cache would time a cached result) and, for a benchmark, `-benchtime=10x`, so the
  after-fix line prints that command. A baseline the profiled run says would take over 15 minutes is not
  started; the output gives its `perf measure --save` line instead.
- Exits `0` when stored (the baseline saved, kept or left for you), `1` when the profile was read and nothing
  was stored, `2` when nothing could run (a usage error, no index, a missing profiler, a failed run) or the
  baseline could not be saved. With `--format json`, stdout is one document: `status` (`profiled`,
  `not_stored`, or the refusal: `usage`, `no_index`, `unsupported`, `profiler_missing`, `command_failed`,
  `timed_out`, `profiler_failed`, `convert_failed`, `no_profile`, `head_moved`), `command`, `workload`, `class`,
  `class_inferred`, `language`, `profiler`, `profile`, `evidence` (`stored`, `run_id`, `matched`, `skipped`,
  `unranked`, `remedy`, the run's split), `measured` (the run's block as `repowise health --format json`
  gives it), `baseline` (`name`, `kept`, `command`, `check`, `median_s`, `runs`, `too_cheap`), `next_call`
  (`purpose`, `steps` of `cwd` and `run`) and `notes`; a refusal carries `message` and, when a profiler is
  missing, `install`.

### `repowise perf measure -- <command>`

Time a command and say whether a change made it faster or slower. Runs only the command typed
after `--`, as `distill` does.

```bash
repowise perf measure --save base -- pytest tests/test_parse.py      # before the edit
repowise perf measure --against base -- pytest tests/test_parse.py   # after it
repowise perf measure --base-dir ../main-checkout -- python -m mypkg build
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--save NAME` | Run the command and store the runs as baseline `NAME` in `.repowise/perf/NAME.json`, with the commit, whether the tree was dirty, CPU time per run, a CPU probe time per run, the start-up cost of an empty shell and the machine (OS, architecture, logical CPUs, CPU model, Python version, host). | |
| `--against NAME` | Run the same command again and compare with baseline `NAME`, unpaired: runs from two different sessions. A different command, or a baseline from other hardware, is refused. | |
| `--base-dir DIR` | Run paired rounds between `DIR` (base) and the current directory (head) in one session, each with an A/A control. The stronger mode. Put `DIR` beside the head (`../main`). | |
| `--runs` | Timed runs per side, 4 to 1000; with `--base-dir`, rounds (a result on the band's edge grows to twice this). | `10` |
| `--warmup` | Untimed runs per side before the timed ones. | `1` |
| `--timeout` | Seconds one run may take; the run's whole process tree is killed after it. | `600` |
| `--check CMD` | A behaviour check (the tests covering the change) run once on each side before timing. `--save` stores it and `--against` reruns it; any other check, or one for a baseline saved without a check, is refused. | |
| `--format` | `table` or `json`. | `table` |

- Pass exactly one of `--save`, `--against` and `--base-dir`.
- With `--check`, a base that fails its check is refused (exit `2`). A head that fails it is
  checked again; failing twice, it gets no speed verdict: the verdict is `behaviour_changed`,
  nothing is timed, the check's last output is printed and the exit code is `1`. A head check
  that times out, or fails and then passes (flaky), measures nothing (exit `2`). The JSON `check` is `{"command", "base", "head"}` (`passed`,
  `failed`, or `null` for a side not checked), `null` without a check. A measured row's `verify`
  names the row's tests as the check when all of them are pytest tests and none holds a character a
  shell would expand.
- The verdict is `faster`, `slower`, `noise` or `too_cheap`, always printed with the ratio (head over
  base) and its 95% bootstrap interval. It is `faster` only when the whole interval sits below
  `1 - band` and `slower` only when it sits above `1 + band`; anything else is `noise`.
- `--base-dir` (paired): each round runs the base, the head and an A/A control. Each pair of rounds
  runs a random order, then the same order with head and base swapped, so whatever a slot does to a
  run lands on head and base equally and a load that recurs with the rounds cannot line up with the
  order. The control repeats the base in even rounds and the head in odd ones, so both checkouts run
  equally often and a cache one checkout warms run by run favours neither. The speed is the median
  of the per-round head/base ratios, shown with their Q1 and Q3; the interval resamples whole rounds and carries the run-to-run
  noise. The band is the A/A band: how far the median ratio of each control to the run it repeats
  sits from 1, at least 2%, the lean this machine gives the same code. More `--runs` narrow the
  interval, so a change that reads `noise` may clear it with more rounds. Machine drift during the
  session lands on all three runs of a round, so the per-round ratios cancel it.
- `--base-dir` needs base and head side by side: the two run directories at the same depth,
  differing in one path component (`/work/base` and `/work/head`, or `/w/a/pkg` and `/w/b/pkg`),
  on one filesystem. The A/A control repeats a checkout in its own directory, so it cannot see what
  the directory itself does to a run (another filesystem or image layer, a deeper path that module
  lookups walk). Measured on a Node CLI: an identical, unpatched copy made at run time in `/work`
  against its install in an image layer under `/usr/lib` ran about 2% apart (head/base 0.978,
  95% interval 0.959 to 0.981, over 40 rounds) while the control's median read 1.000; on another
  machine the same kind of comparison read `slower` (1.023, interval 1.022 to 1.046). Placed
  apart, the verdict is `noise` whatever the interval says (`too_cheap` still comes first), the
  result is never extended, a warning before the runs and a `placed` line after them (not under
  `too_cheap`) say where to put the base, and the JSON carries `placed_apart` (the reason).
  Siblings written differently (one in an image layer, one copied at run time) are taken as
  equal: give both sides the same history, such as two copies made the same way.
- A paired `noise` whose estimate sits past the band while its interval does not clear it runs more
  rounds by itself, in pairs, up to twice `--runs` or 300 seconds of extra runs, whichever comes
  first (a pair starts only when it fits at the pace so far), and is decided once more over every
  round. That second look uses a 97.5% interval, so it adds about one false verdict in 200 sessions
  of unchanged code. A noise whose estimate sits inside the band, and any clear verdict, stop at
  `--runs`. The output says how many rounds ran.
- `--save` then `--against` (unpaired): the two sides run in different sessions, and the output says
  so. The speed is the ratio of the two medians, each side resampled on its own. Before every timed
  run each session times a fixed pure-Python loop (about 20 ms), the same code in both sessions: how
  far its median moved between the sessions is the machine drift. The band is that drift plus the
  larger split-half lean (each side's later half of runs against its earlier half), never narrower
  than twice that split-half noise, at least 5%, so a steady probe never narrows it.
  On simulated sessions where the machine moves 11% between them, unchanged code read `faster` or
  `slower` in 2 of 200 (twice the split-half alone: about 1 in 4). The probe sees CPU speed and
  load; a command slowed by something it does not share (disk, network) can still drift past the
  band, which `--base-dir` avoids.
- An unpaired `noise` with a band of 10% or more prints a hint saying the two sessions cannot call a
  smaller change and pointing to `--base-dir`; `--save` warns when its own runs moved 10% or more
  between their first and second half. A baseline saved before the probe existed, or under another
  Python version (the probe is Python bytecode), falls back to twice the larger split-half noise, at
  least 5%, and the hint says why.
- A baseline whose OS, architecture, logical CPU count or CPU model differs from this machine is
  refused; another host with the same hardware, or a baseline that does not record its machine,
  prints a warning.
- Too cheap to time: each session times an empty shell (`exit 0`) 5 times. When a base run takes
  under twice that, the run is mostly process start-up and its noise, so there is no speed verdict:
  the verdict is `too_cheap` and the output asks for a larger workload. This is checked before
  `slower` or `faster`. `--save` says so too.
- CPU time (user plus system, every child process included) is shown next to wall time per side,
  with the head/base CPU ratio. When runs use 1.5 CPU seconds or more per wall second the output
  says they run in parallel, where CPU time can drop while wall time holds. The verdict is on wall
  time. POSIX counts children once they are waited for; Windows counts the whole process tree
  through a Job Object.
- Wall time runs from spawn until the process is reaped, on a monotonic clock. On POSIX the run
  blocks in `wait()` and a watchdog thread enforces `--timeout`, so the end of a run is seen when
  it happens rather than at the next poll (`Popen.wait(timeout=)` polls in steps of up to 50 ms).
  A baseline in format version 1 is refused with "save it again": its POSIX run times ended at a
  poll and would read as a speedup next to a run timed this way.
- Every run must exit 0. A failing or timed-out run stops the measurement with that run's last
  output lines; it is never reported as a timing.
- Exits `0` when saved, faster, noise or too cheap, `1` when slower or behaviour changed, `2` when
  nothing could be measured (a run failed, a missing or unreadable baseline, a baseline from other
  hardware, a base that fails its check, a usage error). With `--format json`, stdout is one document either way: `mode`, `verdict`, `paired`,
  `base`, `control` (paired only) and `head` (runs, `median_s`, `samples_s`, `noise`,
  `cpu_median_s`, `commit`, `dirty`, `cwd`), `ratio` (`estimate`, `low`, `high`,
  `q1`, `q3`, `confidence`, `method`), `control_ratio` (`median`, `q1`, `q3`), `rounds` (`used`,
  `planned`, `extended`; paired only), `placed_apart` (paired, only when base and head are not side
  by side), `threshold`, `threshold_rule`
  (`aa_band`, `machine_drift` or `split_noise`), `too_cheap`, `spawn_s`, `cpu` (`base_median_s`, `head_median_s`,
  `ratio`, `cpu_per_wall`, `parallel`), `command`, `baseline`, `machine`, `measured_at`,
  `baseline_machine` and `baseline_measured_at`; unpaired only, `machine_drift` (`base_probe_s`,
  `head_probe_s`, `ratio`, or `null` without a probe on both sides) and `hint` (a string or `null`);
  an error is `{"error", "message"}`.
- Wall time is noisy evidence. The exit code is informational, for an agent to branch on; do not
  gate CI on it.
- `--base-dir` must name another checkout. An editable install can load one checkout's code for
  both sides; run each side with its own environment when that applies.

### `repowise perf check`

Gate a change on exact runtime evidence: allocations per operation from stored benchmark results
(`go test -bench -benchmem` output ingested with `evidence add`). Runs nothing. Timing never gates.

```bash
repowise perf check --save base      # before the edit, after ingesting the benchmark results
<edit, run the benchmarks again, repowise evidence add the results>
repowise perf check --against base   # exit 1 when a benchmark allocates more per operation
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--save NAME` | Store the newest benchmark run of each workload and its allocations per operation as `.repowise/perf/exact/NAME.json`, beside a `perf measure` baseline of the same name and never in place of it. | |
| `--against NAME` | Compare the newest benchmark run of each workload now with baseline `NAME`. | |
| `--workload` | Only this workload's runs. With `--save`, only this workload's entry is replaced; the baseline's other workloads are kept. | every workload |
| `--path` | Repo path. | cwd / workspace primary |
| `--format` | `table` or `json`. | `table` |

- Pass exactly one of `--save` and `--against`.
- A benchmark regresses when it allocates more per operation than in the baseline. Time per
  operation is stored with the results but never compared: use `perf measure` for wall time.
- The newest run of each workload counts, whatever its environment. A workload whose newest run is
  still the saved one, not ingested since, was not run again and is not judged (`not_rerun`); one
  with no stored run now is `missing`. A benchmark the baseline has and the run now lacks is listed
  under `dropped`, not judged.
- Exits `0` when saved or when no exact value grew, `1` when a benchmark allocates more per
  operation, `2` when nothing could be judged (no index, no exact value on both sides, no workload
  run again, a missing or unreadable baseline) or on a usage error. With `--format json`, stdout is
  one document: `verdict` (`passed` or `regressed`), `metrics`, `compared`, `regressed` and
  `improved` (each `workload`, `benchmark`, `metric`, `base`, `head`), `not_rerun`, `missing`,
  `dropped` and `baseline`; an error is `{"error", "message"}`.

---

### `repowise components`

Validate, list and audit ownership of declared components.

```bash
repowise components check --format json
repowise components ownership
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--path` | Repo path. | cwd |
| `--format` | `table` or `json`. | `table` |

- **`check`**: validates `.repowise/components.yaml` and a repo-root `catalog-info.yaml` (Backstage, see
  [CONFIG.md](CONFIG.md#repowisecomponentsyaml)) against git-tracked files. Exits 1 on any error (CI-ready).
- **`list`**: declared and derived components with file counts.
- **`ownership`**: declared owners (catalog `spec.owner`, CODEOWNERS,
  [`.repowise/teams.yaml`](CONFIG.md#repowiseteamsyaml)) against indexed commits of the last 90 days. Flags a high or
  critical component with no active declared owner or bus factor 1, an owner with no recent changes, a catalog entry
  claiming no files.

<details><summary>Ownership matching</summary>

- An owner with no identity in indexed history is unknown, never inactive; `critical_no_active_owner` does not fire when every declared owner is unknown.
- Individuals match only by exact git email or forge noreply login. A bare `@name` outside `.github/CODEOWNERS` naming no declared team stays unresolved (on GitLab it may be a group).
- Findings name components and teams; individuals are counted, never named.

</details>

---

### `repowise packages`

Find third-party package imports; export or join package data. See [PACKAGE_USAGE.md](PACKAGE_USAGE.md).

```bash
repowise packages where requests
repowise packages export -o usage.cdx.json
repowise packages import sbom.json
repowise packages vulns --fail-on package_called
repowise packages check pypi:requests@2.31.0
```

| Flag | Subcommands | What it does | Default |
|------|-------------|--------------|---------|
| `--path` | all | Repo path. | cwd |
| `--format` | all | `text` or `json`; `export`: `cyclonedx`; `vulns`: also `sarif`. | `text`; `export`: `cyclonedx` |
| `--output` / `-o` | `export` | Output file. | stdout |
| `--tier` | `vulns` | `package_called` or `imported` (with `unknown`): list only advisories at this tier or stronger. | all |
| `--fail-on` | `vulns` | `package_called`, `imported` (with `unknown`) or `never`: exit 1 when an advisory sits at this tier or stronger. | `package_called` |

- **`where NAME`** (name or `ecosystem:name`): importing files with import line, component, owner teams and reachability, each with basis.
- **`export`**: declared packages and import sites as CycloneDX 1.6 JSON (`evidence.occurrences`). Not an SBOM.
- **`import FILE`**: joins your Syft, SPDX, CycloneDX or OSV JSON to usage by package name and stores it as the repository's advisory data. Fetches nothing.
- **`vulns`**: each stored advisory with its tier (`package_called`, `imported`, `unknown`; see [package advisories](PACKAGE_USAGE.md#advisories-and-tiers)) and the call or import sites behind it. Exits 2 when no document was imported.
- **`check TARGET`** (`[ecosystem:]name[@version]`): whether the stored document lists an advisory for that package at that version (`ok`, `has_advisories`, `unknown_no_source`), and where the repository already declares and imports it. Exits 1 on `has_advisories`.

---

### `repowise changes`

List, show and export merged changes read from git at each index and update.

```bash
repowise changes list --needs-attention
repowise changes show pr-123 --format in-toto
```

A change is one first-parent commit, identified by the Perforce changelist a git-p4 or p4-fusion mirror wrote into its
message, then its PR or MR number, then Gerrit `Change-Id`, then merge or commit sha. A merge lands its branch's commits; rebase merges give one change per commit.

| Flag | Subcommand | What it does | Default |
|------|-----|--------------|---------|
| `REF` | `show` | Id (`pr-123`), a changelist number (`12345`) or any sha the change landed. | |
| `--path` | all | Repo path. | cwd |
| `--category` | `list` | Category (feature, fix, ...). | |
| `--shape` | `list` | `merge`, `squash` or `commit`. | |
| `--grep` | `list` | Substring of title, id or a file path. | |
| `--needs-attention` | `list` | Kept checklist flags an item. Builds none, so unopened, unexported changes are skipped. | off |
| `--limit` / `--offset` | `list` | Page size / skip. | `30` / `0` |
| `--since` / `--until` | `export` | Merged on or after / before (UTC, `--until` exclusive). | |
| `--format` | all | `table`, `json` (`show`: versioned record); `show` adds `in-toto` (Statement v1, commits as subjects); `export` is `json` (JSON Lines) or `csv` (row per change and item). | `table`; `export`: `json` |
| `--evidence` / `--no-evidence` | `show` | Print the checklist. | on |
| `--refresh` | `show`, `export` | Rebuild checklists. | off |

**Evidence checklist**: components touched, declared owners, suggested reviewers, reaching tests, contracts, consumers
in other repos, decisions crossed, health delta, AI provenance, diff size rank. Items carry a status (`ok`, `attention`,
`unknown`) and basis. Built on first read and kept; `export` streams each change with it, building a missing one in a
few seconds.

<details><summary>Outcomes item</summary>

The last item, `outcomes`, is reread whenever HEAD moves. It quotes reverts naming the change and later descendant
commits naming it as their fix's cause (`Fixes: <sha>`, "regression from/in/since", "caused by", "broken by"). It also
counts the change's files that got fix commits within 30 days (`changes.outcome_fix_days` in `.repowise/config.yaml`):
where fixes landed, never that the change caused them.

</details>

---

### `repowise suspects`

Rank changes merged in a window against a symptom: where to start reading.

```bash
repowise suspects --symptom "TypeError in checkout" --trace trace.txt
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--symptom` | Issue text or error message; first 20,000 characters read. | |
| `--files` | A file involved. Repeatable, up to 50. | |
| `--trace` | Stack trace file. | |
| `--since` | Merged on or after (UTC). | 14 days before `--until` |
| `--until` | Merged before (UTC); when the symptom was seen. | now |
| `--limit` | Changes ranked. | `10` |
| `--path` | Repo path. | cwd |
| `--format` | `table` or `json`. | `table` |

- Rows list fired signals (text match, import distance, co-change, recency, trace hits) with evidence. Order is where to read first, never a cause; `git bisect run` confirms one.
- Text match dominates and most regressions surface after 14 days, so an unlisted change is not cleared: widen `--since`. Results and bisect recipe: [CHANGES.md](../layers/CHANGES.md#suspects).

---

### `repowise check [REVSPEC]`

Evaluate `.repowise/policies.yaml` (see [CONFIG.md](CONFIG.md#repowisepoliciesyaml)) against a change.

```bash
repowise check origin/main..HEAD --sarif-file check.sarif
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--path` | A path inside the repository. | cwd |
| `--policies` | Policy file. | `.repowise/policies.yaml` |
| `--sarif-file` | Also write SARIF 2.1.0 (code scanning, reviewdog). | |
| `--junit-file` | Also write JUnit from the same run. | |
| `--format` | `table`, `json`, `sarif` or `junit`. | `table` |

- Evaluates components touched, tags, git-marker provenance; with an index also reaching tests, decisions crossed, bus factor.
- Gate rules run `security check`, `coverage check` or `doc-drift --check` exactly as alone; with no policy file gates run as alone and `check` reports nothing to evaluate.
- Exit `0` no `fail` rule fired; `1` one did; `2` invalid policy or an unevaluable `fail` gate.
- **OPA.** `evidence` from `--format json` is OPA `input`: one checklist item per kind (`components_touched`,
  `provenance`, `reaching_tests`, `decisions_crossed`, `contracts`) with status, basis, per-file details. `opa eval
  --input check.json --data policy.rego 'data.repowise.deny'` runs Rego over `input.evidence.items`, beside or instead
  of `policies.yaml`.

---

### `repowise ci-summary DIR`

Combines the gates a CI job ran into one verdict table, appended to the GitHub job summary, and prints the combined verdict (`pass`, `warn` or `fail`). Each gate run with `--format github` or `--format markdown` while `REPOWISE_GATE_SUMMARY_DIR` names a directory leaves its result there, and each `--gate NAME=EXIT_CODE` reconciles one with its exit code; a gate that left nothing reads as could not evaluate. `--comment-file` writes a pull-request comment that also lists each gate's findings, `--previous` (the comment it replaces) adds how many findings were resolved since, and `--comment-key` keeps one comment per working directory. In a GitLab merge request pipeline, `--gitlab-note` posts that comment as one merge-request note, edited in place by later pipelines, using `REPOWISE_GITLAB_TOKEN`, `CI_API_V4_URL`, `CI_PROJECT_ID` and `CI_MERGE_REQUEST_IID`; elsewhere it posts nothing and says so on stderr.

```bash
repowise ci-summary DIR --gate NAME=EXIT_CODE... [--comment-file FILE] [--previous FILE] [--comment-key KEY]
```

---

### `repowise events`

List typed events recorded between consecutive index runs, oldest first.

```bash
repowise events --since 7d --kind bus_factor_drop
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--path` | Repo path. | cwd |
| `--repo` | One workspace repo (implies workspace mode). | primary repo |
| `--no-workspace` | Force single-repo mode. | auto-detect |
| `--since` | `7d`, `12h` or ISO date. | |
| `--kind` | Only this kind. Repeatable. | all kinds |
| `--limit` | 1 to 10000. | `200` |
| `--format` | `table`, `json` or `jsonl`. | `table` |

**Kinds**: `ownership_shift`, `owner_inactive`, `bus_factor_drop` (critical components), `new_hotspot` (off by default),
`contract_added`, `contract_broken`, `decision_stale`, `dead_code_growth`, `test_reach_drop`.

- Each `init` and `update` snapshots every component (ownership counts, bus factor, hotspots, dead code, governing decisions, provided contracts, test reach) under its analyzer and parser stamp.
- Same stamp as the previous run: what moved becomes an event. A stamp change, or a run after one with no snapshot
  (events off, snapshot failed), starts a baseline. Already snapshotted commits (even `--working-tree`) are skipped.
- Stored as CloudEvents JSON lines in `.repowise/events.jsonl`.

<details><summary>Contract kinds (workspace only)</summary>

- Measured after the cross-repo pass extracts contracts at the run's commit; outside a workspace they never fire.
- Index-only `update` (post-commit hook) skips that pass, leaving contracts unavailable; contract kinds compare with the last earlier measured run, passing over those.
- Known limit: consumer counts are read at the provider's runs, so a consumer-only change moves no event.
- Known limit: past `compact_after_days`, one run per week is kept; the comparison run can be dropped, falling back to an older measured run or none.

</details>

**Config**: `events:` in `.repowise/config.yaml`.

| Key | What it sets | Default |
|-----|--------------|---------|
| `enabled` | On or off. | |
| `retention_days` | Days kept. | `365` |
| `compact_after_days` | Age after which runs keep one per week. | `30` |
| `kinds` | Per-kind switches. | |
| `sinks` | `jsonl`, or `stdout` for CI. | `jsonl` |

**Web UI**: Commits page Events view, newest first; `GET /api/repos/{id}/events` adds `snapshot_runs`, `empty_reason`
(`baseline_only` before two snapshots, `nothing_moved`, `no_match`) and `empty_note` (this command's empty-list
sentence).

---

### `repowise report assessment [PATH]`

One hand-off document for a repo or every workspace repo.

```bash
repowise report assessment --format html --out assessment.html
repowise report inventory --format csv
repowise report changes --since all --no-build
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--sections` | Comma-separated section ids. | all |
| `--format` | `json`, `markdown`, `html`, `csv`, or a plugin renderer. | `markdown` |
| `--out` | Output file. | stdout |
| `--workspace` / `--no-workspace` | Every workspace repo / force single repo. | auto-detect |
| `--repo` | Workspace repo alias. | |

- Items keep OpenSSF Scorecard keys (`name`, `score` 0 to 10 or -1 inconclusive, `reason`, `details`, `documentation`)
  plus `method` and `basis`. Counts and lists have `score: null`; missing or held-back evidence is -1, never a low
  score; basis `unresolved` means missing.
- Owners are counted, never ranked or named. Local paths removed.
- JSON is canonical (`schema_version: 1`). HTML is one file, inline CSS, no scripts, all fetches blocked: opens offline, prints as is.

<details><summary>Sections</summary>

| Section | Measures | Basis |
|---|---|---|
| `components` | NLOC-weighted health, catalog facts, `components ownership` findings | `measured`; `gated` where language health is held back |
| `inventory` | Owner teams, languages, entry points, imported packages ([package usage](PACKAGE_USAGE.md)) | `measured`; owners `declared` |
| `hotspots` | High recent churn files | `measured` |
| `bus-factor` | Fewest primary owners holding over half of owned files; 1 or 2 named in summary unless the catalog marks them | `measured`; `inferred` under five owned files |
| `dead-code` | Open findings by tier; no `safe_to_delete` | `inferred`; `gated` for held-back languages |
| `test-reach` | Ingested line coverage and test-reached production files, separate items | `measured`, `inferred` |
| `contracts` | Provided contracts and other-repo consumers | `measured` when workspace store matches the indexed commit |
| `decisions` | Accepted governing decisions, and stale ones | `declared` |
| `outcomes` | Changes later reverted or named as a fix's cause; from checklists kept on Change Records, omitted when none | `declared` |
| `provenance` | Commits in the last 90 indexed days with known source (count, not score); agents and models listed, not counted | `measured`, `declared`; `unresolved` with no markers |
| `trend` | Moves since a same-stamp snapshot 90+ days older, by `events` rules, for enabled kinds | `measured` |

Per-component sections open with a summary row counting components by outcome. A component gets its own item only for an
ownership finding, bus factor 2 or less where the catalog gives criticality or tags, hotspots, a stale decision,
provided contracts, or unresolved or gated evidence; the rest are named in the summary and JSON `data` keeps all
figures.

**Extending.** Sections are `Section`s on `SeamRegistry("report-section")`, one per module in
`repowise/core/report/sections/`; plugins register the same way. Absent data returns `None` and omits the section (like
`outcomes` before any checklist is opened). Renderers live on `SeamRegistry("report-renderer")`, chosen by `--format`.
No modernization candidates: no signal measures them.

</details>

**`repowise report inventory [PATH]`** renders `inventory` alone, for software inventory review (PCI DSS 6.3.2). Same
flags as `assessment` minus `--sections`. JSON `data` keeps all owner teams, languages, entry points and packages; text
lists components with no owner team.

**`repowise report changes [PATH]`**: change-management audit evidence (SOC 2 CC8.1, ISO 27001 A.8.32, PCI DSS 6.5).

| Flag | What it does | Default |
|------|--------------|---------|
| `--since` | Merged on or after (UTC); `all` for every change. | 90 days before newest indexed commit (or `--until`, when earlier) |
| `--until` | Merged before (UTC). | |
| `--format`, `--out`, `--workspace` / `--no-workspace` / `--repo` | As `assessment`. | |
| `--refresh` | Rebuild every checklist in the period. | off |
| `--no-build` | Use kept checklists only; rest count unknown. | off |

- Per change: components and owning teams, review record ("not recorded in git" unless `Approved-by` trailers or a
  `change-metadata` source supply one), measured and inferred reaching tests, policy verdict (condition rules of
  `.repowise/policies.yaml`, else "no policy configured"; gates not re-run), provenance, later revert or fix-cause
  naming.
- A period summary and a method appendix (what git alone cannot attest) both state the window. Unknown counts apart, never as failure; people counted, never named.
- Shares the `changes export` evidence pass: missing checklists are built and stored a few at a time, after stderr says how many and how long.

**`repowise report repo [PATH]`** (alias `repowise report first-look`; bare `repowise report` runs it on the current
directory with the same flags): the repo report `init` writes after the first index. What Repowise found, most
urgent first, in plain language: every item has its path and line, a link into the app and a "Fix with your agent"
prompt. Renders the first look, the stored baseline (`.repowise/reports/first-look.json`, written from the index when
there is none: no model, free), as the index has it now: each item with its status from [`repowise mark`](#repowise-mark-id-status), the
items new since, and the items resolved since the first look.

| Flag | What it does | Default |
|------|--------------|---------|
| `--format` | `html` (written to `.repowise/reports/repo-report.html` and opened, with each listed item's prompt), `md` (its top section, headline, a summary that names where to start and "Do these first" with places, reads on its own), or `json` (for agents, below). Markdown and JSON carry no prompt. | `html` |
| `--out` | Output file. | stdout for `md` and `json` |
| `--since-last` | What was fixed, changed or found new since the report was written, from the index now (text, or JSON with `--format json`). | off |
| `--prompt` | Print the whole-report agent prompt (the web page's "Hand to agent"): the open items with their ids and the `repowise mark` commands. | off |
| `--llm` | Write a new report at HEAD whose prose one call to the configured model writes. Prints the cost first and asks. | off |
| `--yes`, `-y` | With `--llm`, skip the cost question. | off |

```bash
repowise report --format json && repowise mark fl_3a91c0d2e4f1 done --json
```

- JSON: each item in `sections[].items[]` has `id`, `section`, `rule`, `status` (`open`, `done`, `acknowledged`,
  `false_positive`, `snoozed`), `status_reason`, `status_until`, `change` (`new`, `changed` or `resolved` against the
  first look, else null), `locations` (`path`, `line`, `symbol`), `effort` and `confidence`; `baseline.resolved[]` lists
  the first look's items the index no longer finds; `prose_source` is `{writer, written_at, cost_usd}` (`writer` is
  `template` or the model id).

- Sections, in order: Security, Performance, Code health, Tests and coverage, Dead code, Docs, Decisions, Repo hygiene,
  Ownership.
  An empty section is left out, except Security, which says "No live secrets in tracked files".
- Only the precision tiers `repowise next` acts on are listed; a section shows 12 items (Decisions 5), then a count of the rest.
- "Do these first" holds work someone can finish, at most one per section, picked from open items only: marking one
  done, acknowledged or not an issue moves the next one up. Standing conditions (components that rest on one person,
  decisions to review) stay in their own sections.
- A secret shows its place only, never its value. Owners are counted, never named.
- Links point into the app while `repowise serve` runs, else items show plain `path:line`.
- `init` writes it once (`report.first_look.enabled`); a later `init` keeps it, and the finish panel names it on one line.
- With a provider and prose on, `init` lets one model call write the prose (`report.first_look.llm`, model `report.first_look.model`) and shows its cost in the plan before the run. Keyless and `--no-prose` runs never call a model.
- Model text is plain text checked against the facts: links, paths and prompts come from the items, never from the model. A sentence that names a number, path or secret-shaped value the facts do not hold keeps the template text.

---

### `repowise report estate [PATH]`

One document for a whole workspace, read from what `repowise update --workspace` stored; nothing is extracted again.

```bash
repowise report estate --format html --out estate.html
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--sections`, `--format`, `--out` | As `assessment`. | all, `markdown`, stdout |

| Section | Holds | Basis |
|---|---|---|
| `estate-summary` | Repos configured, indexed, read and in the graph; contracts read at an older commit than the index; services; the graph's evidence state with its reasons | `measured`; services `inferred`; `unresolved` when evidence is insufficient |
| `estate-map` | Service dependency edges by kind with strategy and confidence; architecture score, propagation cost, core, cycles, roles | `inferred`; score `unresolved` when evidence is insufficient, and named partial beside it when partial |
| `estate-contracts` | Providers, consumers and links by type and repo pair; HTTP calls read, located but unresolved, and files calling out through code no extractor reads; each consumer that matched no provider in another service (consumer, file, target, contract id), capped with a count of the rest; calls to public hosts counted apart | `measured` |
| `estate-health` | Per repo: average file health from the workspace store's newest snapshot; churn hotspots (recent commit churn, not defects) and bug magnets from each index, with their top files; a repo with fewer than 2 commits indexed is listed as not measured | `measured`; `unresolved` without the store or any history |
| `estate-seams` | Service pairs joined by an edge, ranked by link confidence x reach x (1 + co-change no contract explains), every input shown per pair; a fixed heuristic, not a calibrated risk | `inferred`; `unresolved` when evidence is insufficient |
| `estate-start` | Services ranked by how many others a change to them reaches; per repo, the most central production files with the least written documentation | `inferred` |

Outside a workspace it exits 1. A member with no index is listed as not indexed; one whose index was
written by an older repowise is listed as behind (run `repowise update` there), and one whose index
cannot be opened as unreadable. A section is a `Section(scope="workspace", report="estate")` in
`repowise/core/report/sections/`; it runs once with a `WorkspaceReportContext`.

The local server returns the same document as JSON at `GET /api/workspace/estate`, and the web UI
shows it on the workspace **Estate report** page. Both call `report/estate.py::build_estate_document`.

---

### `repowise distill <command>`

Run a command and print a compact, reversible rendering of its output. Guide: [DISTILL.md](../agent/DISTILL.md).

```bash
repowise distill pytest -x
repowise distill git status
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--source` | Hidden ledger surface label; the rewrite hook sets `hook-bash` / `hook-powershell`. On Windows, `hook-bash` runs POSIX syntax in a POSIX shell, not cmd.exe. | `cli` |

- Drops noise (pass parades, progress spam, boilerplate); errors, failures, summaries and exit code survive.
- Dropped content goes to `.repowise/omissions/` behind an inline `[repowise#<ref>: ...]` marker. Any filter problem prints raw output.
- Honors `distill:` in `.repowise/config.yaml` (master switch, disabled filters, omission-store sizing).

---

### `repowise expand REF`

Restore the output behind a `[repowise#<ref>: ...]` omission marker.

```bash
repowise expand a1b2c3d4e5f6 -q "FAILED"
```

| Flag | What it does | Default |
|------|--------------|---------|
| `REF` | 12-hex ref or a whole pasted marker. | |
| `--query` / `-q` | Only lines matching this regex (or substring). | all lines |

Checks the repo's store, then the user-level fallback store.

---

### `repowise saved [PATH]`

Input tokens your coding agent never had to read, and their worth.

```bash
repowise saved --by surface
repowise saved --missed
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--by` | `operation`, `surface`, `agent`, `model`, `day`. | `operation` |
| `--since` | ISO date; rounded up to whole days, that day included. | |
| `--model` | Prices `--missed` estimates only. | latest agent session model, else `claude-sonnet-4-6` |
| `--missed` | Distillable-looking commands not rewritten. | off |
| `--missed-days` | `--missed` window. | `7.0` |
| `--format` | `table` or `json` (table, net and advisories in one document). | `table` |

- Same ledger and report service as the savings endpoint and dashboard overview. Covers `repowise distill`, tool-result hooks, MCP calls.
- *Measured* (known before and after) and *inferred* (exploration replaced) savings are the two parts of the total, shown with it.
- Each event uses its recorded rate; rateless savings count as unpriced, never valued at today's model.

---

### `repowise savings sync [PATH]`

Record savings agents were shown but the ledger never banked.

```bash
repowise savings sync --dry-run
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--dry-run` | Report, write nothing. | off |
| `--budget` | Seconds of transcript reading; raise for a big backlog. | `20.0` |
| `--format` | `table` or `json`. | `table` |

Reads only transcript text appended since the last run. Non-zero `deferred` means the budget ran out; run again.

---

### `repowise corrections [PATH]`

Mine local agent transcripts for recurring command fumbles. See [DISTILL.md](../agent/DISTILL.md#repowise-corrections-recurring-command-fumbles).

```bash
repowise corrections --write
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--days` | Transcript window. | `30` |
| `--write` | Opt-in: maintain the "Known command corrections" block in `.claude/CLAUDE.md` / `AGENTS.md`. | off |
| `--min-count` | Occurrences a rule needs for `--write`. | `2` |
| `--format` | `table` or `json`. | `table` |

A fumble: same base command run consecutively, first failing, a later variant succeeding (wrong tool, path, unknown flag, missing argument). Local, report-only by default.

---

### `repowise costs`

Show LLM spend tracking.

```bash
repowise costs --all --by model
```

| Flag | What it does | Default |
|------|--------------|---------|
| `PATH` / `--repo-path` | Repository path. | cwd |
| `--since` | ISO date. | |
| `--by` | `operation`, `model`, `day`. | `operation` |
| `--repo` | One workspace repo (implies workspace mode). | primary repo |
| `--all` | Every workspace repo. | off |
| `--no-workspace` | Force single repo. | auto-detect |
| `--format` | `table` or `json`. | `table` |

---

### `repowise export [PATH]`

Export wiki pages to files, or the architecture model as Structurizr DSL.

```bash
repowise export --format html -o ./wiki/
repowise export --format structurizr --standalone -o arch/
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--format` | `markdown`, `html`, `json`, `structurizr`. | `markdown` |
| `--output` / `-o` | Output directory; for `structurizr`, a `.dsl` path names the file. | `.repowise/export` |
| `--full` | JSON: add decisions, dead code, hotspots, provenance. | off |
| `--standalone` | `structurizr`: full workspace with default views (renders alone), not a fragment. | off |
| `--components` | `structurizr`: component level, one box per directory. | off |
| `--no-externals` | `structurizr`: omit third-party dependencies. | externals included |
| `--force` | `structurizr`: overwrite a file Repowise did not write (`--standalone` writes `workspace.dsl`, maybe yours). | off |

`structurizr` writes one file (`repowise-model.dsl` by default), not pages. See [Structurizr DSL export](../architecture/structurizr-export.md).

---

## Workspace Commands

Full multi-repo guide: [Workspaces](../scale/WORKSPACES.md).

### `repowise workspace list`

Show workspace repos and their index status.

```bash
repowise workspace list
```

### `repowise workspace add <path>`

Add a repo to the workspace and index it.

```bash
repowise workspace add ../new-service --alias api-gateway
repowise workspace add ../shared --no-index           # register only
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--alias` | Short name. | directory name |
| `--index` / `--no-index` | Run the index pipeline; `--no-index` only registers. | on |
| `--docs` / `--no-docs` | Model writes docs / index only. Ignored with `--no-index`. | docs built from code, no model calls |
| `--provider` / `--model` | Override (`--provider` also means model docs). | primary repo's |
| `--concurrency` | Max concurrent LLM calls. | `10` |
| `--save-key` / `--no-save-key` | Save this run's provider key to the repo's git-ignored `.repowise/.env`, so its MCP server can answer. As in `init`. | on |
| `--verbose`, `-v` | Debug logs. | off |

- Provider, model, embedder and excludes inherit from the primary repo's `.repowise/config.yaml`.
- To make it the default: [`repowise workspace set-default`](#repowise-workspace-set-default-alias).

### `repowise workspace remove <alias>`

Remove a repo from the workspace; files stay.

```bash
repowise workspace remove api-gateway
```

### `repowise workspace scan [PATH]`

Find repos in the workspace directory not yet added.

```bash
repowise workspace scan --yes
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--yes` / `-y` | Add all without prompting. | off |
| `--exclude` | Skip paths matching this glob, relative to the workspace root (e.g. `'test-repos/*'`). Repeatable. | |
| `--verbose`, `-v` | Debug logs. | off |

### `repowise workspace update`

The same command as `repowise update --workspace`, with the same flags. It updates the stale repos, then re-runs the cross-repo analysis when a repo changed or the `contracts:` or `conformance:` settings did.

```bash
repowise workspace update --index-only
```

### `repowise workspace set-default <alias>`

Set the default repo for MCP queries.

```bash
repowise workspace set-default api-gateway
```

### `repowise workspace diagnostics`

Explain the cross-repo contract link count: per-repo provider/consumer counts, unmatched consumers by reason, orphan providers (never consumed).

```bash
repowise workspace diagnostics --repo api --format json
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--repo` | One repo alias. | all |
| `--format` | `table` or `json` (`--json` deprecated alias). | `table` |

### `repowise workspace check`

Architecture lint: declared `conformance:` rules and dependency cycles over the system graph. Exits 1 on any finding (CI gate).

```bash
repowise workspace check --format json
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--breaking` / `--no-breaking` | Also fail on breaking contract changes (a removed endpoint or retyped field another repo still calls), read from the last `repowise update --workspace` report; nothing to declare. `--no-breaking`: your rules only. | on |
| `--format` | `table` or `json` (`--json` deprecated alias). | `table` |

### `repowise workspace metrics [PATH]`

Architecture-complexity metrics over the system graph; run `repowise update --workspace` first.

```bash
repowise workspace metrics --format json
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--format` | `table` or `json` (`--json` deprecated alias). | `table` |

Reports propagation cost (system coupling), the cyclic core (services in circular groups) and a deterministic 1-10
score, from structural edges only (no co-change), with declared conformance violations folded in.

### `repowise workspace impacted-tests <repo:path>...`

List consumer-repo tests worth running for changed provider files.

```bash
repowise workspace impacted-tests backend:app/routers/users.py --target-repo frontend --format list
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--path` | Workspace root. | auto-detect from cwd |
| `--call-depth` | Call graph depth, 1-8. | `3` |
| `--import-depth` | Import fallback depth, 1-3. | `1` |
| `--no-measured` / `--no-inferred` | Drop coverage-backed / graph-inferred picks. | off |
| `--min-confidence` | Min contract link confidence, 0.0-1.0. | `0.0` |
| `--target-repo` | Consumer aliases. Repeatable. | all |
| `--format` | `table`, `json`, or `list` (`repo:test-file` lines). `--json` deprecated alias. | `table` |

Each consumer call site is measured, inferred, none or unresolved; see [Cross-repo test impact](../scale/WORKSPACES.md#cross-repo-test-impact).

## Auto-Sync Commands

All sync methods (hooks, file watcher, webhooks, polling): [Auto-Sync](../scale/AUTO_SYNC.md). `hook install`, `status`
and `uninstall` take an optional `PATH` plus `--workspace`/`-w` (every workspace repo) or `--no-workspace` (single
repo); default auto-detect.

### `repowise hook install`

Install the `post-commit`, `post-merge` and `post-rewrite` hooks that run `repowise update` in the background after a commit, pull, merge or rebase. A repo that has only the `post-commit` hook gains the other two.

```bash
repowise hook install --workspace --security
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--security` | Add a marked pre-commit block running `repowise security check --staged`: exit 1 (finding at `high`+) blocks, exit 2 or no `repowise` passes. Skip once: `git commit --no-verify`. | off |

### `repowise hook status`

Report whether the sync hooks and `--security` block are installed. A `post-commit` hook without its `post-merge` and `post-rewrite` siblings reports `installed` and names the missing ones; `repowise doctor` warns on it.

```bash
repowise hook status
```

### `repowise hook uninstall`

Remove the sync hooks (`post-commit`, `post-merge`, `post-rewrite`) and any `--security` block.

```bash
repowise hook uninstall
```

### `repowise hook stats`

Per surface: what the Claude Code agent hooks said, whether the agent acted, invocation counts and wall time, from `.repowise/sessions/sessions.db`.

```bash
repowise hook stats --format json
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--format` | `table` or `json` (raw per-surface rows). | `table` |

Notices that ask nothing (stale-read, silent read-after-served) show `n/a`, not a rate.

### `repowise hook backfill`

Replay Claude Code transcripts into the ledger so `hook stats` has pre-upgrade history. Local, single-pass, re-runnable
(firings keyed by text hash); usually one-time, as `repowise update` classifies recent sessions.

```bash
repowise hook backfill --days 30
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--all-projects` | Include this repo's worktrees. | this checkout |
| `--days` | Transcripts modified in the last N days. | all |
| `--reset` | Clear hook-surface rows (never decisions) first; once, after upgrading from a release keyed by hook input, not emitted text. | off |

### `repowise hook rewrite install|uninstall|status`

Manage the Distill command-rewrite hooks (Claude Code + Codex PreToolUse): noisy commands (tests, builds, git
status/log/diff, searches, listings) run as `repowise distill <command>` (errors-first) with no prompt by default
(`permission: allow`). The Claude Code hook is on by default: `repowise init` installs it (see `--distill-hook`) and
the Claude Code plugin ships it. These commands add or remove it by hand.

```bash
repowise hook rewrite install        # writes ~/.claude/settings.json (idempotent)
repowise hook rewrite uninstall      # removes only the repowise entries
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--workspace` / `-w`, `--no-workspace` | Every workspace repo / single repo (all three). | auto-detect |
| `--allow-rule` / `--no-allow-rule` | `install`: seed a `Bash(repowise distill:*)` / `PowerShell(repowise distill:*)` allow rule for the agent's own `repowise distill` calls. Rewrites follow your rules for the command as written and do not need it. | off |

- `install` takes an optional `PATH` and re-enables `distill.commands` where an `init` opt-out turned it off.
- `uninstall` removes the global entries and the AGENTS.md awareness section; repo config stays. Posture (`permission:
  ask | allow`, per-family overrides): `distill.commands` in `.repowise/config.yaml`, see
  [DISTILL.md](../agent/DISTILL.md#configuration).
- **Codex** (`~/.codex` exists): also writes `~/.codex/hooks.json` (Codex ≥ 0.137 only; older versions cannot apply a rewrite) and a hook-free "Output Distillation"
  section in `AGENTS.md`. Codex cannot approve a rewrite, so only `allow` families rewrite; `ask` passes through.
  `status` shows what your build supports
  ([DISTILL.md](../agent/DISTILL.md#3-the-command-rewrite-hook-claude-code--codex)).

### `repowise hook read-skeleton|search-digest|read-reread`

Toggle the Claude Code read and search surfaces per repo. Each has `install`, `uninstall`, `status`, optional `PATH`, `-w`/`--no-workspace`.

```bash
repowise hook read-reread status -w
```

| Group | Config key | What `install` turns on |
|-------|------------|-------------------------|
| `read-skeleton` | `hooks.read_skeleton` | Unbounded Read of a large indexed file returns signatures, bodies elided with the line range to read each; a second Read returns it whole. |
| `search-digest` | `hooks.search_digest` | A grep over many files returns per-file match counts and anchor lines plus a dropped-tail count; single-file `-C`/`-A`/`-B` untouched. |
| `read-reread` | `hooks.read_reread` | Re-reading an unchanged, unedited file returns a notice naming the earlier read; changed content comes in full, flagged; reading again returns content. |

- No hook to install: `init`'s PostToolUse hook carries all three; these set the verdict in `.repowise/config.yaml` (`init` sets it from `--distill-hook`).
- `uninstall` returns whole results, with nothing added. `status` says on/off and, when off, points to `repowise saved`. With no `.repowise/` it asks for `repowise init`.

### `repowise hook health-gate install|uninstall|status`

Opt-in, off by default: Claude Code's `git commit` and `git push` in this repo run
[`repowise health check`](#repowise-health-check-revspec) first and are denied when the gate fails (exit 1). Optional
`PATH`, `-w`/`--no-workspace`.

- `install` sets `hooks.health_gate: true` in `.repowise/config.yaml` and adds a PreToolUse entry to the repo's
  `.claude/settings.local.json`; `uninstall` (and `hook uninstall`) removes both. `init` and `upgrade` never write either.
- A commit is checked on the staged change, including `git add` earlier in the same command and `-a`; a push on
  `@{u}...HEAD`, else the default branch's merge-base. `--amend`, pathspecs, merges in progress, other branches, tags,
  `--delete`, and a `git add` after another command in the chain pass
  unchecked, as does anything that keeps the check from finishing within 20 s.

## Utility Commands

### `repowise mcp [PATH]`

Start the MCP server. Without `PATH`, walks up from cwd to the nearest `.repowise` repo (so Codex config can use `args = ["mcp"]` with `cwd` at the repo root).

```bash
repowise mcp --transport sse --port 7338
repowise mcp --tools "+get_dependency_path,-get_dead_code"
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--transport` | `stdio` (editors), `streamable-http` (HTTP clients), or `sse` (legacy). | `stdio` |
| `--port` | HTTP/SSE port. | `7338` |
| `--host` | HTTP/SSE bind; `0.0.0.0` without `REPOWISE_API_KEY` warns that every tool is unauthenticated and network-accessible. | `REPOWISE_HOST`, else `127.0.0.1` |
| `--tools` | A profile (`core`, `lean`, `standard`, `all`) optionally followed by `+name`/`-name`; `+`/`-` alone adjust the client's default; comma list = allowlist. Overrides config. | `mcp.tools`, else `standard` on Claude Code and `core` on other clients |
| `--all` | Every tool, including opt-in and workspace. | off |
| `--no-workspace` | Nested repo ignores the enclosing workspace's default. | auto-detect |

Tool list: [MCP Tools](../agent/MCP_TOOLS.md).

### `repowise generate-claude-md [PATH]`

Generate `CLAUDE.md`; `init` writes it and `update` keeps an existing one current (it never creates one). Text above the Repowise markers is kept; between them updates from the index.

```bash
repowise generate-claude-md --stdout
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--output` | Custom path. | `.claude/CLAUDE.md` |
| `--stdout` | Print, don't write. | off |
| `--workspace` / `-w`, `--no-workspace` | Workspace file at the root (contracts, co-changes, per-repo summaries) / single repo. | auto-detect |
| `--verbose` / `-v` | Debug logs. | off |

### `AGENTS.md`

`repowise init --codex` writes a managed `AGENTS.md`; `repowise update` refreshes an existing Repowise section and creates the file only with `--agents`. Text outside the markers is kept.

### `repowise agents`

Wire agents after `init`: Claude Code, Codex, VS Code, Cursor, OpenCode, Hermes, GitHub Copilot CLI, Kiro, Windsurf,
and any host via `print-config`. With no subcommand, lists each agent for the cwd repo: tier, installed or not, every wiring.

```bash
repowise agents --format json
repowise agents add [PATH] --target=opencode --scope=project
repowise agents remove [PATH] --target=hermes --scope=user
repowise agents refresh [PATH]
repowise agents print-config claude-code [PATH]
repowise agents add --hosted --target=auto --yes --format json
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--format` | Listing and `add`/`remove`/`refresh`: `table` or `json` (writes: every file and outcome). | `table` |
| `--target` | `add`/`remove`: comma-separated ids or `auto`/`all`/`none`. Required for `remove` (destructive). | `add`: prompts, installed pre-ticked |
| `--scope` | `add`/`remove`/`refresh`: `project` (repo), `user` (machine), `both`. | `both` |
| `--yes` / `-y` | `add`: never prompt. | off |
| `--hosted` | `add`: write the hosted server for this repo instead of the local one (see below). `--scope` is ignored. | off |
| `--repo` | `add --hosted`: `owner/name` on repowise.dev. | the GitHub `origin` |
| `--tools` | `add`: which MCP tools the local server lists, saved as this repo's `mcp.tools` (see [MCP Tools](../agent/MCP_TOOLS.md#configuring-the-tool-surface)). Each wired agent's row says how many tools it lists and under which profile, and for Claude Code whether always-load is on; JSON carries the same as `tool_surface` (keys as in init's `mcp_tools`). | `standard` on Claude Code, `core` on other clients |
| `print-config --scope` | `project` or `user` snippet. | `project` |
| `print-config --format` | `table`: bare paste-ready snippet; `json`: with target, scope, repo, docs URL. | `table` |

- `add` (local) ends the way `init` does: `Restart <agents>` for each agent whose config it wrote or changed (an instruction file alone needs none), then the first question to ask. JSON carries the same as init's summary: `restart_hosts` (`id`, `name`) and `first_prompt` (null when no agent is wired).
- `refresh` only repoints wired agents (after an upgrade or repo move), never adds, so `repowise doctor --repair` calls it.
- `print-config` prints the MCP entry, writing nothing, for hosts like Cline, Zed, Gemini CLI.

**`agents add --hosted`** writes `https://api.repowise.dev/mcp/<owner>/<name>` as a remote entry: a URL only, no
key, signed in with OAuth the first time the client connects. `--target=auto` (or no `--target`) picks the clients
that look installed. The server is named `repowise`, or `repowise-hosted` when a local `repowise` server is already
configured; a local entry is never overwritten, and a re-run changes nothing.

| Client | Where the entry goes | Shape | Then a person |
|--------|----------------------|-------|---------------|
| Claude Code | `~/.claude.json`, this repo's local scope (as `claude mcp add` writes it) | `type: http`, `url` | restarts, runs `/mcp`, authenticates |
| Cursor | `.cursor/mcp.json` | `url` | clicks "Needs login" in Settings > MCP |
| VS Code | `.vscode/mcp.json` | `type: http`, `url` | clicks Start above the server |
| Codex CLI | `.codex/config.toml` | `[mcp_servers.<name>] url` | runs `codex mcp login <name>` |
| OpenCode | `opencode.json` | `type: remote`, `url` | runs `opencode mcp auth <name>` |
| Windsurf | `~/.codeium/windsurf/mcp_config.json` | `serverUrl` | approves it in Cascade's MCP servers |

Hermes, GitHub Copilot CLI and Kiro are reported as skipped with the URL to add by hand. `--format json` lists, per
client, every file and its outcome, the `server_name` used and the `next_step` for a person.

`init` never converts a remote `repowise` entry it finds; it leaves it and suggests renaming it `repowise-hosted` so
the local server can take the name.

Support matrix: [Agent integrations](../agent/INTEGRATIONS.md).

### `repowise reindex [PATH]`

Re-embed all wiki pages into `.repowise/vectors`; embedding calls only, no LLM. A full run with a real embedder marks semantic search available again, clearing a failed `init`/`update` record. It is also the fix when a vector store from an earlier version cannot be converted (conversion itself runs on first use and makes no calls).

```bash
repowise reindex --embedder gemini --batch-size 50
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--embedder` | `gemini`, `openai`, `openrouter`, `ollama`, `fastembed`, `edenai`, `mock`, `auto`. | `auto` |
| `--batch-size` | Batch size. | `32` |

### `repowise doctor [PATH]`

Check the install, the index and every agent's wiring: the git repo and `.repowise/`, settings, the database and its
sync with the vector and full-text stores, providers, the post-commit and agent hooks, the Claude Code MCP server
(started once unless `--quick`) and each agent's MCP entry. A `fail` exits 1; a `warn` does not.

```bash
repowise doctor --workspace --repair
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--repair` | Reset `config.yaml` values repowise cannot use, rebuild FTS, re-embed missing pages, sync workspace drift, drop dead workspace entries. | off |
| `--workspace` / `-w`, `--no-workspace` | Workspace table (dir exists, git repo, state.json ↔ config drift) then per-repo checks / single repo. | auto-detect |
| `--format` | `table` or `json`. | `table` |
| `--quick` | Skip the slow checks: starting the MCP server (`mcp-responds`) and reconciling the vector and full-text stores (`vector-store-sync`, `fts-index-sync`, `coordinator-drift`). Not with `--repair`. | off |

- **`--format json`** prints `{"ok": bool, "checks": [...]}`. Each check carries a stable `id` (kebab case, such as
  `post-commit-hook` or `mcp-responds`), a display `name`, a `level` (`ok`, `warn` or `fail`), `ok` (false only for
  `fail`), a `detail` and a `fix`: the exact command that resolves it, or `null`. Match on `id`; names can change.
  A `warn` never changes the exit code. With `--workspace`, ids repeat once per repo and `name` starts with the
  repo's alias.
- **Settings** checks `.repowise/config.yaml` and the environment variables repowise reads against the settings
  registry, resolving each value the way the code does. A clean repo shows one `settings` row. Otherwise each
  finding is its own row, `setting-<key or variable>`: a value repowise cannot use fails, naming the key, the value,
  what it accepts and the fix (`repowise config reset <key>`, or `repowise config set <key> <value>`); an invalid
  variable fails with the same detail and no fix command; a key no setting reads, or a block written as one value,
  warns with the closest real key; a key repowise has retired is an `ok` row saying it is safe to remove
  (`--repair` removes it); a variable that overrides the file, or is set but loses to it, is an `ok` row
  saying so. `--repair` resets invalid file values to their defaults, except `decisions.*` and the provider
  selection, whose writers rewrite their whole block (run the row's fix for those); it never touches the environment.
- **Index data** (`index-data`, also under `--quick`) warns when the index is incomplete or the next `repowise update`
  would redo stored work: git history written by older rules, health or security results from an older analyzer or
  scanner, pages from an older page renderer, or empty git, graph, symbol or health tables. The detail names each
  problem and the row's fix is one command: `repowise init` when any table set is empty (an update at an unchanged
  HEAD does not refill them), `repowise update` when model-written pages need re-rendering, otherwise
  `repowise update --index-only` (no model calls).
- **Evidence** (`coverage-evidence`, `runtime-evidence`, also under `--quick`): whether coverage and runtime evidence
  are stored, the commit each measured, its age, and `current` or `stale` against HEAD; `data` carries the same
  fields. Never a warning: evidence goes stale with every commit. A row with nothing stored or a stale measurement
  names its setup command as the fix (`repowise coverage setup`, `repowise evidence setup`).
- **Plugins** (`plugin-<id>`, not under `--quick`): one row per first-party plugin the repository gives a reason for
  (a Sentry SDK, a Postgres driver, a GitHub or GitLab remote) or has installed, with that reason, its state
  (`connected`, a setting it needs, not installed, no sync yet) and the next command as the fix; `data` carries
  `state` and `signal`. Only an installed plugin that did not load warns.
- The table ends on `Next: repowise next`, with the setup steps the last read left.
- **Index freshness** (`index-freshness`) compares `last_sync_commit` with HEAD, read from the ref files: a warn
  with `repowise update` when HEAD has moved on, or with `repowise update --since <ref>` when the commit is not in
  the repository's history. **Update lock** (`update-lock`) appears only when a live `repowise update` has held
  `.repowise/.update.lock` for more than 30 minutes, and says what `update` says about it; `status` shows it too.
- **wiki.db free space** (`wiki-db-free-space`, also under `--quick`) appears only when more than a quarter of
  `.repowise/wiki.db` is free pages (left by deletes; SQLite reuses them but never shrinks the file). It warns with
  the one-line `VACUUM` to run as its fix. Doctor never runs it: a VACUUM rewrites the whole file, needs free disk the
  size of the file, and blocks every other writer, so close MCP sessions, `serve` and any update first.
- **Vector store** fails when `.repowise/vectors` won't open, naming the error. An index whose only vectors are in a
  `.repowise/lancedb` folder from before 0.63 fails here with `repowise reindex` as the fix. Once `.repowise/vectors`
  replaced that folder, doctor reports it and `--repair` removes it. An open store with no indexable pages
  reports all missing; `--repair` won't re-embed it with a paid embedder, it prints the count and points to `repowise
  reindex`.
- **`CLI version`** (best-effort, vs PyPI): upgrade command (`uv tool upgrade repowise`, `pipx upgrade repowise`,
  `python -m pip install -U repowise`), the `repowise` on `PATH` and the launching command. Never updates, never fails
  offline. After upgrading, **restart Claude/Codex/Cursor or any MCP client**. Warns when `repowise` is not on `PATH`,
  with the fix for the running install: `uv tool update-shell` (uv tool), `pipx ensurepath` (pipx), activate the
  virtual environment or add its scripts directory (venv), or add the scripts directory (anything else). The
  rewrite-hook and hook-script rows give the same fix.
- **Agent calls** (`agent-calls`): whether an agent has called this index. A `warn` until one has: with no agent configured its fix is `repowise agents add`; when an agent's config loads the server and it has not called, the detail names it to restart and ask one question. `data` is the agent fact `setup.json` keeps (`state` `called`, `configured` or `none`, `first_call_at`, `configured`).
- **Agents** (`agent-<id>`, one row per agent): the agent's own health, plus whether each repowise MCP entry it loads
  can start. An entry whose `command` is a bare name not on `PATH`, or a pinned path that is missing or cannot run,
  is a `warn` naming the config file and the fix (the `PATH` fix above, or `repowise agents refresh` to repoint a
  missing path in a repo file). The command is looked up on doctor's own `PATH`, which can differ from
  the one a GUI editor sees. Disabled and remote entries, relative paths and host variables such as
  `${workspaceFolder}` are not judged. Nothing is launched.
- **Distill:** validates `distill:` (unknown keys, bad permission values, unknown filters, non-positive store sizing);
  shows omission store size vs cap and whether the rewrite hook is installed (absence passes).

### `repowise grammars fetch DIR`

Download the grammars that otherwise download on first use (COBOL, Apex) into `DIR`, printing each with its cache
state. Exits 1 if any fails. Copy `DIR` to the offline machine and set `REPOWISE_GRAMMAR_DIR` to it.

```bash
repowise grammars fetch ./grammars
```

### `repowise whats-new`

Release notes since you last looked, then marks the current version seen. Offline, from the bundled changelog.

```bash
repowise whats-new --version 0.21.0
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--version X.Y.Z` | One release. | unseen releases |
| `--all` | Full history. | off |
| `--format` | `table` or `json` (`summary`, `highlights`, `stats` per release). | `table` |

- Each release: highlights and a "By the numbers" line (pull requests, contributors, files and lines changed). The panel caps at 5 releases, 8 bullets each.
- `repowise update` shows a short panel after an upgrade; `update` and `serve` print a non-blocking line when PyPI is newer. See [docs/reference/UPGRADING.md](UPGRADING.md).

### `repowise telemetry`

Inspect and control anonymous, opt-out usage telemetry.

```bash
repowise telemetry status                # enabled or not, and why
repowise telemetry disable               # or: enable
```

### `repowise plugins`

List plugins from `repowise.plugins` entry points and `REPOWISE_PLUGINS`: loaded or why not, then the catalog
below. `--seams` adds what each plugin registered, the implementation per seam and the document extractors; the
default text ends with one line counting the seams, and `--format json` always holds them. Plugin commands load only for an unknown command name or a command listing. Each plugin
also says whether it is configured and, for each required setting it declares that has no value, the command that
sets it (`configured` and `missing` in JSON). The JSON also lists each plugin's declared `settings` (set or not, never
the value), its `next_command`, `version` and package `description`, and every fetching source under `sources` with
its `last_sync`. A source that never synced and whose catalog row names the same next step is listed once, in the
catalog.

An Available section follows: each plugin in the catalog of first-party plugins and built-in sources (Sentry,
OpenTelemetry, Postgres, Linear, GitHub or GitLab issues), the ones this repository gives a reason for first with that
reason ("sentry-sdk in requirements.txt", "remote on github.com"), what connecting it gives, how far it got and the
next command. The JSON carries it as `available` (fields in the
[plugin reference](PLUGINS_REFERENCE.md#check-it-loaded)). Reasons come from the index, so a folder with none
suggests nothing.

```bash
repowise plugins --format json
repowise plugins add <id> [--yes] [--format json]   # install a catalog plugin where repowise runs
repowise plugins check [--format json]   # each plugin's implementations against their seam contracts
repowise plugins new <seam> [--name NAME] [--dir PATH] [--format json]   # write a starter plugin package
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--seams` | Also list each plugin's registrations, the implementation per seam and the document extractors. | off |
| `--format` | `table` or `json`. | `table` |

`check` prints a status for each registration and, for a failure, the rule that broke and how to fix it. It
exits 1 if a check fails or a plugin fails to load. See the [plugin reference](PLUGINS_REFERENCE.md#check-the-contracts).

`new` writes an installable plugin package for `issue-source`, `evidence-source` or `authorizer` into `--dir`
(default `./repowise-<name>`, which must be empty or absent): a `pyproject.toml` with the entry point and the
`repowise-plugin` keyword, a module whose stub passes `check`, a contract test, a README and an `AGENTS.md` with the
steps to finish, install, verify and configure it. `AGENTS.md` holds the seam's contract as the installed repowise
defines it, and for a source it ends with `repowise update` and the command that shows the result. The command ends
with the next three commands to run; `--format json` lists the files written and those commands. An unknown seam is
refused with the supported list.

#### `repowise plugins add <id>`

Installs a catalog plugin into the environment repowise runs from, then lists what is left to connect it.

```bash
repowise plugins add sentry          # asks first, in a terminal
repowise plugins add sentry --yes    # installs without asking
repowise plugins add sentry --format json   # the plan only: method and command, nothing installed
```

- The installer follows how repowise was installed. A virtualenv, conda, pipx or a writable system Python:
  `<python> -m pip install repowise-<id>` with repowise's own interpreter (`uv pip install --python <python>` when
  the environment has no pip, `pipx inject` when a pipx venv has neither), so `pipx upgrade` keeps it. uv tool:
  `uv pip install --python <python> repowise-<id>`, added in place, plus the `uv tool install ... --with
  repowise-<id>` line that keeps it across `uv tool upgrade`. That line is rebuilt from the tool's own receipt with
  every `--with` and every plugin added in place before, since it replaces the tool's list.
- Where it does not install (a source checkout, a system-managed Python, an environment you cannot write to, no pip
  and no uv), it prints the command for a person to run and exits 3. In a source checkout that holds
  `plugins/repowise-<id>`, the command installs that copy (`-e <path>`), since the checkout may need a release not
  on PyPI yet. When the checkout's own version is older than the plugin's repowise pin (before a release), that copy
  goes in with `--no-deps` after a first command that installs the plugin's other dependencies (`first_command` in
  JSON); `--format json` prints
  `{"status": "needs_human", "plugin", "package", "method", "command", "why"}`.
- `--format json` without `--yes` prints `{"status": "plan", "plugin", "package", "method", "command",
  "next_command"}` (plus `keep_command` for a uv tool) and installs nothing. Text output with no terminal prints the
  same plan.
- After installing, it checks the plugin's `repowise.plugins` entry point is there, then prints the settings still
  missing (each with its command, `repowise config set-secret VAR` for a token), the verify command
  (`repowise sources sync --source <id>`) and "Restart your agent's MCP server so it loads the plugin." The JSON is
  `{"status": "installed", "plugin", "package", "version", "unlocks", "state", "missing", "next_command",
  "verify", "docs", "restart_mcp": true, "method", "command"}`.
- An installed plugin answers `already_installed` with the same steps. A source built into repowise (`forge`,
  `opentelemetry`) answers `built_in`: nothing to install, its steps and docs link. An id outside the catalog is
  refused as `unknown_plugin` with the catalog ids, and a failed install as `install_failed` with the installer's
  last lines; both exit 1. `repowise-<id>` is taken as `<id>`.

### `repowise attribution`

Inspect and clear AI attribution. Settings: [CONFIG.md](CONFIG.md#the-attribution-block) `attribution:`.

```bash
repowise attribution status [PATH] [--format json]   # what is on, capture per agent, coverage, last backfill
repowise attribution backfill [PATH] --agent claude-code,codex [--format json]
repowise attribution purge [PATH] [--yes]
```

- **`backfill`** (on request; agents both `capture` and `agents` allow): hashes lines of edits to this repo (worktrees
  too) from local Claude Code/Codex transcripts, binds them to commits within 14 days after, prints commits scanned,
  bound, coverage before/after. The next `update` re-reads git history once to label them. First run reads all
  transcripts (about 4 minutes for 7 GB on a laptop), later runs only new ones.
- **`purge`** deletes index labels, `.repowise/attribution/` and git-ai notes Repowise wrote; history, trailers and others' notes stay.

### `repowise config`

Find, explain and change settings. Seven subcommands: `list`, `explain`, `get`, `set`, `reset`, `set-secret`,
`hints`. Every setting is described in [CONFIG.md](CONFIG.md).

```bash
repowise config list --area mcp           # settings in one area, with values and where each came from
repowise config list --suggested          # settings worth changing here, with why and the command
repowise config explain mcp.tools         # what one setting does, what it accepts, how to change it
repowise config get mcp.tools             # its value and where it came from
repowise config set mcp.tools standard    # change it; prints what changed, its effect and the undo command
repowise config reset mcp.tools           # back to the default
repowise config set-secret REPOWISE_PLUGIN_SENTRY_TOKEN   # asks for a token without showing it, saves it git-ignored
```

| Subcommand | What it does |
|------------|--------------|
| `list` | Settings by area, with their values and where each came from. `--area` keeps one area (`account`, `attribution`, `decisions`, `distill`, `editor`, `events`, `evidence`, `generation`, `health`, `hooks`, `indexing`, `mcp`, `performance`, `providers`, `report`, `server`); `--changed` keeps settings not at their default; `--suggested` keeps settings worth changing in this repository, with why and the command; `--all` adds debug and test settings. |
| `explain KEY` | What one setting does, what it accepts, and how to change it. |
| `get KEY` | One setting's value and where it came from. |
| `set KEY VALUE` | Change one setting; prints what changed, its effect, and the undo command. `VALUE` is read as the setting's type: `true` or `false` for a switch, a number, `a,b` or `[a, b]` for a list (`[a, b]` when an item holds a comma). A value that is a whole `<...>` placeholder copied from a printed command (`<value>`) is refused as `invalid_value`. |
| `reset KEY` | Put one setting back to its default. |
| `set-secret VAR` | Save a plugin secret or a provider API key in the repository's git-ignored `.repowise/.env` (below). |
| `hints on\|off` | The repowise.dev tip (below). |

`list`, `explain`, `get`, `set`, `reset` and `set-secret` take `--path` (a path inside the repository, default the
current directory) and `--format` (`table` or `json`, default `table`).

#### `repowise config set-secret VAR`

Saves a token once, so every later run, shell and agent session in the repository has it.

```bash
repowise config set-secret REPOWISE_PLUGIN_SENTRY_TOKEN             # a hidden prompt in a terminal
gh auth token | repowise config set-secret REPOWISE_PLUGIN_FORGE_TOKEN   # or piped in on stdin
```

- The value comes from a hidden prompt when stdin is a console, else from stdin (surrounding whitespace dropped).
  `--stdin` reads stdin and never prompts. It is never an argument, so it stays out of shell history, and it is
  never printed, logged or put in JSON. On Windows `NUL` counts as no console, so `< NUL` never opens a prompt.
- `--format json` never prompts and reads stdin only with `--stdin`: without it the answer is `needs_human` at once
  (exit 3), so an agent whose stdin is a pipe left open never waits.
- `VAR` is a plugin secret (`secret=True`, such as `REPOWISE_PLUGIN_SENTRY_TOKEN`) or an LLM or embedding provider
  API key (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GEMINI_API_KEY`, ...). A destination setting such as
  `REPOWISE_PLUGIN_FORGE_API_URL` is refused (`env_only`) with its `export` line, since only the process environment
  may say where a token is sent. Anything else is refused (`not_a_repo_secret`) with the list it accepts.
- The file is written through the same writer `repowise init` uses for provider keys, so `.repowise/.gitignore`
  covers it before the value is on disk. An existing line for `VAR` is replaced in place.
- When `VAR` is also set in the environment, the output says so, since that value wins over the file.
- On success it prints the command that checks the value works: its plugin's sync for a catalog plugin token
  (`repowise sources sync --source sentry`), `repowise doctor` for a provider key, else `repowise plugins`. It names
  the repository when `--path` was given.
- `--format json` prints `{"status": "saved", "variable", "file", "replaced", "environment_wins",
  "verify_command"}`. With no value (nothing on stdin and no terminal) it exits 3, and `--format json` prints
  `{"status": "needs_human", "command", "why"}`. A value with a line break or a ` #` (which the file would cut
  short) is refused as `unreadable_value`, a `.repowise/.env` that git already tracks as `env_tracked`, a `VAR`
  that is not a plain variable name (such as a pasted `NAME=value`, never quoted back, or a dotted setting key such
  as `plugins.sentry.org`, which names `repowise config set <key>` instead) as `not_a_variable_name`, and a file that cannot be written as `env_unwritable`. Each refusal exits 1 and leaves the file as it was. The
  `needs_human` command carries `--path` when one was given, so the person saves it in the same repository.

An agent hands this command to the person to run in their own terminal. It never pipes in a secret it holds.
`repowise plugins`, `repowise sources sync`, `repowise config explain` and `repowise config set` name this command
for every plugin secret.

#### `repowise config hints on|off`

Toggle the repowise.dev hint: one dim stderr line with a link at a helpful moment (finished `init`, slow `update`); max
one per run, each once a week. Never with `--format json`, in CI, non-terminal stderr, signed in, or from `mcp`,
`serve`, `watch`, hooks.

```bash
repowise config hints off       # also: REPOWISE_NO_HINTS=1 or DO_NOT_TRACK=1
```

### `repowise login`

Sign in to repowise.dev (browser OAuth with PKCE; tokens in `~/.repowise/credentials.json`). Not an LLM key; adds hosted
repos, reindex from local tools and account status in `doctor`. Local features never need it.

```bash
repowise login --device
repowise login --with-token
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--device` | No browser here (SSH, container, cloud agent): prints a code to approve at `repowise.dev/device` from any device, then waits. Tokens are stored as with the browser sign-in and never printed. | off (browser) |
| `--with-token` | Paste an API key (`rw_live_...`): stdin when piped, else prompt. For SSH/headless. | off (browser) |
| `--device-name` | Machine label in connected apps. | hostname |

`--device` polls at the interval the server asks for (slower on `slow_down`), stops when the code is denied or
expires (10 minutes), and starts over once with a fresh code if the server no longer accepts the first. Approve a
code only if you started the sign-in yourself, on a machine you control.

### `repowise logout`

Sign out here: best-effort server revocation, local credentials always removed.

```bash
repowise logout
```

### `repowise whoami`

Show the signed-in account.

```bash
repowise whoami
```

### `repowise hosted`

Your repowise.dev account, from the terminal. Needs `repowise login`.

```bash
repowise hosted status --format json
repowise hosted reviews on --repo acme/api
repowise hosted coverage-pr --format json
```

| Command | What it does |
|---------|--------------|
| `status` | What is set up for a repo on repowise.dev (index, agent connection, PR bot, coverage) and what is left, with who does each step and its link. Reads only. |
| `reviews on` | Turns on PR reviews for a repo the Repowise bot is installed on. |
| `coverage-pr` | Has the bot open a draft PR adding the coverage upload workflow. Merging it is yours. |

| Flag | What it does | Default |
|------|--------------|---------|
| `--repo` | `owner/name`. | the GitHub `origin`; for `status` without one, the most recently active repo |
| `--format` | `table` or `json`. `status --format json` prints the platform's payload as it came. | `table` |

Signed out, `status` reports `{"account": {"signed_in": false}, "error": "signed_out"}` and exits 0. Every other
failure exits 1 with an `error` code: `offline`, `unsupported` (an older server), `not_installed` (the bot does not
cover the repo; the message links the install), `needs_plan` (a private repo below a paid plan),
`forbidden` (usually a sign-in without write access: sign in again), `permission_needed` (the bot needs a GitHub permission
approved), `pending` (the bot is still working; run it again).

### `repowise bot`

The Repowise PR bot on a GitHub repo: its state, and AI review on or off. Needs `repowise login`. Built for agents:
run `status`; when `next.who` is `agent`, run its `action`; when it is `human`, hand the person its `action` text and
`url`, then run `status` again.

```bash
repowise bot status --format json
repowise bot ai on --depth deep --repo acme/api
repowise bot ai off
```

| Command | What it does |
|---------|--------------|
| `status` | The bot's part of the repo's setup status (the same read as `hosted status`): `bot` (install and claim, reviews, `ai` on or off with a `code` saying why, `credit`, `last_review` with its `check_url`, `coverage_received`), `plan`, `effective_tier`, `coverage`, the bot's `steps`, and `next`: the one next step as `{code, who, action, url, optional}`, or null. `complete` is true once PR reviews are on. Reads only. |
| `ai on\|off` | Sets the repo's review mode: AI review, or the free signal checks only. Then reports the new state (`status` in the JSON, the same object as `bot status`) and anything still in the way. |

| Flag | What it does | Default |
|------|--------------|---------|
| `--repo` | `owner/name`. | the GitHub `origin` |
| `--depth` | `ai on`: `light`, `auto` or `deep`. | as set (`auto`) |
| `--format` | `table` or `json`. Every outcome, error or not, is one JSON object. | `table` |

Exit codes: `0` nothing waits on a person; `3` a person's step is next (`signed_out`, `not_installed`, `needs_plan`,
`forbidden`, `permission_needed`, `locked` by the organization's bot policy, or a required `next` step whose `who` is
`human`); `1` any other error (`offline`, `unsupported`, `http_<status>`, `no_repo`, `bad_usage`). An optional person's step, such as
merging the coverage setup PR, is named in `next` but exits 0. `ai on|off` exits `2` when the change was made but the state after it could not be read.

### `repowise publish [PATH]`

Have repowise.dev index the GitHub `origin` (nothing uploads: pushed work only; no GitHub remote, no publish). Signs in
first if needed. About 10 minutes; prints (and opens) the indexing page, plus the repo page and MCP address for
Claude.ai or ChatGPT.

```bash
repowise publish --ref release --no-open
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--ref` | GitHub branch or tag. | current branch if pushed, else default |
| `--no-open` | Don't open the browser. | off |
| `--format` | `table` or `json` (one object, never a browser sign-in; signed out = `signed_out`). | `table` |

Refusals say why and link the fix: private repo on free → repo page (Pro trial, 10 days free, card required, plus GitHub
App install); paid without the App → install link; free 2-repo limit → trial checkout.

### `repowise delete [REPO_ID]`

Delete a repo's index and stored intelligence (wiki, graph, embeddings, git metadata); source files untouched. Works on a shared `REPOWISE_DB_URL` database with no local `.repowise/wiki.db`.

```bash
repowise delete --path /workspace/api -f
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--force` / `-f` | No confirmation. | prompts |
| `--path` / `-p` | Pick the repo whose stored `local_path` matches (no numbered choice on shared PostgreSQL). | list all, prompt |

### `repowise uninstall [PATH]`

Remove what repowise wrote; report what stays and why. Wider than `delete` (index rows only). Terminal, no flags: shows the inventory and asks. The four groups are chosen independently; without a terminal, name what to remove (`--all`, `--keep-index`).

```bash
repowise uninstall --keep-index          # drop the wiring, keep the index
repowise uninstall --all --dry-run --format json
```

| Group | What it covers |
|------|-------------|
| `agents` | Every wired agent, both scopes, via each target's uninstall |
| `repo-files` | Managed blocks in `.claude/CLAUDE.md`, `AGENTS.md` |
| `index` | The repo's `.repowise/` |
| `global` | `~/.repowise/`: login, caches, telemetry preference |

| Flag | What it does | Default |
|------|--------------|---------|
| `--all` | Everything, including index and machine-wide state. | off |
| `--keep-index` | Reinstall case: wiring and generated blocks only. | off |
| `--dry-run` | Plan only. | off |
| `--format table\|json` | `json`: plan, every path, outcome. | `table` |

- **No `--yes`:** a partial uninstall is no safe default. No terminal and no scope: prints inventory, removes nothing, exits non-zero.
- **Never pre-selected:** the index (costly to rebuild), `~/.repowise/` (shared by every repo). **Never touched:** the
  package (pip, uv, pipx) and Claude Code plugin (`/plugin uninstall`); it prints each command.
- One agent only: [`repowise agents remove --target=<id>`](../agent/INTEGRATIONS.md).

**Exit codes** (each refusal prints its reason on the row):

| Code | Meaning |
|------|---------|
| `0` | All selected removed. |
| `1` | A removal failed. |
| `3` | A removal was refused; something remains. |
| `4` | No scope and nobody to ask. |

### `repowise augment`

Context enrichment run by `init`'s Claude Code and Codex hooks, not by hand.

```bash
repowise augment --client codex          # payload on stdin
```

| Flag | Meaning | Default |
|---|---|---|
| `--client` | `codex` or `cursor`, passed by those hooks. | Claude Code |
| `--coverage-only` | Only the shell-tool coverage re-ingest (repo-local hook). | off |
| `--verbose`, `-v` | Debug logs. | off |

- **Claude Code:** search enrichment, stale-wiki checks, decisions: relevant standing decisions at session start
  (ranked, hard token cap, silent below the floor), one "governed by" line per decision per session on editing a
  governed file.
- **Codex:** `SessionStart` and `PostToolUse` guidance.
- Shown decisions land in `.repowise/sessions/sessions.db`; the next `update` judges followed or contradicted and adjusts staleness.

### `repowise-augment` / `repowise-rewrite`

Console scripts installed with the CLI, not subcommands, not run by hand: `repowise-augment` is the import-isolated augment hook entry; `repowise-rewrite` backs `repowise hook rewrite install`. Per-user hook config names them by the installing environment's absolute path, with PATH as the fallback.
