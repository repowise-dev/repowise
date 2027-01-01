# CLI Reference

Look up any `repowise` command, its flags, defaults and exit codes here. For a guided introduction, see the [Quickstart](../start/QUICKSTART.md).

Top-level commands (alphabetical): `agents`, `ask`, `attribution`, `augment`, `bot`, `changes`, `check`, `ci-summary`, `components`,
`config`, `context`, `corrections`, `costs`, `coverage`, `dead-code`, `decision`, `delete`, `distill`, `doc-drift`,
`doctor`, `events`, `evidence`, `expand`, `export`, `generate`, `generate-claude-md`, `grammars`, `health`, `hook`, `hosted`,
`impacted-tests`, `init`, `login`, `logout`, `mark`, `mcp`, `next`, `offline`, `overlap`, `packages`, `pages`, `perf`, `plugins`, `publish`,
`reindex`, `report`, `restyle`, `risk`,
`saved`, `savings`, `search`, `security`, `serve`, `status`, `suspects`, `symbol`, `telemetry`, `uninstall`, `update`,
`watch`, `whats-new`, `whoami`, `why`, `wiki-styles`, `workspace`. `repowise --version` prints the version.
`repowise-augment` and `repowise-rewrite` are separate console scripts (hook entry points, not run by hand).

**Do you need an LLM key?** Usually not. Most commands only read the index.

- `init` never needs one. It calls an LLM only when you chose one (on the plan screen, with `--provider`, `--model` or `--prose`, or in the config), else it renders from structure.
- LLM callers: `update` (unless `--index-only` or `--no-docs`), `generate`, `restyle`, `watch` (when it regenerates a page), `health --generate-code`, `workspace add --docs`.
- Index-only, no provider: everything else (`search`, `dead-code`, `doc-drift`, `health`, `risk`, `impacted-tests`, `decision`, `coverage`, `security`, `export`, `mcp`, `reindex`, `doctor`, ...).

## Contents

Grouped by task. `PATH` and flags are in each command's section.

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
  [`evidence`](#repowise-evidence), [`sources sync`](#repowise-sources-sync), [`perf profile`](#repowise-perf-profile----command), [`perf measure`](#repowise-perf-measure----command), [`perf check`](#repowise-perf-check),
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
- **Maintenance:** [`doctor`](#repowise-doctor-path), [`grammars fetch`](#repowise-grammars-fetch-dir), [`offline bundle`](#repowise-offline-bundle-dir), [`whats-new`](#repowise-whats-new),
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
| `--workspace` / `-w` | Force workspace mode. Errors without `.repowise-workspace.yaml`. | auto-detect |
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

Index a codebase and generate its wiki. This is the starting point.

```bash
repowise init                                        # interactive
repowise init --provider codex_cli --codex --yes     # authenticated Codex CLI
repowise init --no-prose -x vendor/ -x "*.gen.go"    # free, wiki from structure
repowise init --provider openai --yes --no-save-key  # CI: key never on disk
repowise init . --yes --repos api,web                # workspace dir, two of its repos
```

`init` parses the code, reads git history, runs the analyses (dead code, decisions, communities, execution flows),
writes the wiki pages and stores everything in `.repowise/`, then wires your editor, MCP server and hooks. In a
folder of repos it also runs the cross-repo analysis. The finish panel gives the result, one **Next** step (the one
`repowise next` opens on) and one **Also** line for `repowise serve`. On a terminal, the question about the Claude Code
hooks (`--distill-hook`) comes after it.

**Model, content and scope**

| Flag | What it does | Default |
|------|--------------|---------|
| `--provider` | `anthropic`, `openai`, `openrouter`, `gemini`, `deepseek`, `kimi`, `ollama`, `litellm`, `codex_cli`, `copilot_cli`, `claude_cli`, `opencode`, `edenai`, `mock`. A terminal prompts for a missing key. | configured provider, else none |
| `--model` | Model (e.g. `claude-sonnet-5-6`). | provider default |
| `--embedder` | `gemini`, `openai`, `openrouter`, `ollama`, `fastembed`, `edenai`, `litellm`, `mock`. | auto-detect |
| `--prose` / `--no-prose` | Whether a model writes the overview, architecture, subsystem and onboarding pages. File, symbol, API and infra pages always come from structure, free. `--prose` uses the configured provider, or the key it finds. `--no-prose` makes no model calls even with a key. | prose when a provider is chosen or configured |
| `--index-only` | Deprecated hidden alias of `--no-prose`. | |
| `--docs` | Deprecated hidden alias: `llm` = `--prose`, `deterministic` = `--no-prose`. | |
| `--mode` | `standard`, or `fast` for very large repos (graph and essential git only, no model docs). Upgrade later with `update --full`. | `standard` |
| `--reasoning` | `auto`, `off`/`none`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max` (supported providers). | `auto` |
| `--concurrency` | Max concurrent LLM calls. | `10` |
| `--wiki-style` | `comprehensive`, `caveman` (token-condensed, AI-first), `reference` (API manual), `tutorial` (beginner). Saved for `update`. See [WIKI.md](../layers/WIKI.md#styles). | `comprehensive`; interactive full runs prompt |
| `--language` | `en`, `ar`, `de`, `es`, `fr`, `hi`, `it`, `ja`, `ko`, `nl`, `pl`, `pt`, `ru`, `tr`, `zh`. Saved for `update`. Code, paths and symbols stay untranslated. Switch with `init --force`. | `en` |
| `--onboarding` / `--no-onboarding` | Onboarding pages (up to 8: Project Overview, Getting Started, How It Works, Active Landscape). | on |
| `--max-file-pages` | File-page cap by importance. `0` gives every eligible file a page. Saved to `config.yaml`. | size policy (Page volume) |
| `--folder-coverage` | `GLOB=PCT` file-page floor for a folder, repeatable (`src/core=1.0` gives every eligible file there a page). Saved as `folder_coverage`. | none |
| `--test-run` | Model docs for the top 10 files by PageRank. Not with `--no-prose` or `--mode fast`. | off |
| `--dry-run` | Plan and cost estimate, no wiki and no model call. | off |
| `--exclude` / `-x` | Gitignore-style pattern. Repeatable. | |
| `--skip-tests` | No docs for test files. | off |
| `--skip-infra` | No docs for infra (Dockerfiles, Makefiles, Terraform). | off |
| `--include-submodules` | Include git submodules. | excluded |
| `--coverage-report` | LCOV, Cobertura, Clover, repowise JSON, JaCoCo, Go coverprofile, DelphiCodeCoverage XML, Salesforce Apex JSON. Repeatable. Feeds code health only. | auto-discovered |
| `--commit-limit` | Newest commits read for file history and co-change. Saved. | `5000` |
| `--follow-renames` | Track renames via `git log --follow` (slower, more accurate). Saved. | off |
| `--resume` | Continue an interrupted run: skips finished phases and writes only missing pages, never paying twice. | off |
| `--force` | Re-index from scratch in the invoked mode. It does not turn a model on by itself; with one chosen, every written page and decision is made again. | off |
| `--seed-from` | Explicit base checkout to seed from. Linked worktrees auto-seed, see [WORKTREES.md](../scale/WORKTREES.md). | auto-detected base |
| `--no-seed` | Full init even in a linked worktree. | seeding on |

**Agent wiring and running**

| Flag | What it does | Default |
|------|--------------|---------|
| `--no-claude-md` | Skip `CLAUDE.md`. Saves `editor_files.claude_md: false`. | generated |
| `--agents` / `--no-agents` | Managed Codex `AGENTS.md`. Persists. | config, else on |
| `--codex` / `--no-codex` | Project-local Codex MCP and hooks. Required for non-interactive runs. | off; the plan screen offers it when Codex is installed |
| `--distill-hook` / `--no-distill-hook` | Claude Code hooks that compact what the agent sees: noisy commands run through `repowise distill`, and whole-file reads, many-file greps and re-reads come back shorter. See [DISTILL.md](../agent/DISTILL.md). `--no-distill-hook` also turns the repo off in config. | on |
| `--hook` / `--no-hook` | Post-commit `repowise update` hook. Undo with `repowise hook uninstall`. | on |
| `--editor-setup` / `--no-editor-setup` | Editor wiring: the Claude Code and Claude Desktop MCP entry and hooks, plus `.mcp.json`, `.claude/CLAUDE.md`, `.vscode/mcp.json`, `.vscode/extensions.json`. `--no-editor-setup` writes only `.repowise/` (CI, scratch checkouts). `REPOWISE_SKIP_EDITOR_SETUP=1` does the same and wins. A run with no terminal writes the user-level entry and hooks only with `--yes`. | on |
| `--save-key` / `--no-save-key` | Save the run's key to `.repowise/.env` (git-ignored, owner-only), so the MCP server, `serve` and `update` can call the model later. Off with `REPOWISE_NO_SAVE_KEY=1`. It adds a `.gitignore` line, so pair `--no-editor-setup` with `--no-save-key` to leave the repo untouched. | on |
| `--yes` / `-y` | No plan screen, all defaults: accepts the cost prompt, writes Claude Code and VS Code config, installs the post-commit and distill hooks (each printing its undo). Model docs only with `--provider`, `--model`, `--prose` or a configured provider. A key or login it only finds is named, not used. With `--no-prose` it replaces model-written docs unasked. | off |
| `--all` | Folder of repos: index all (as do `--yes` and piped stdin). | picker |
| `--repos` | Folder of repos: only these (`api,web`), by alias, directory name or relative path. The first is a new workspace's primary. | picker |
| `--no-workspace` | Index only PATH from a workspace root. | auto-detect |
| `--progress` | `rich` (live checklist), or `json` (JSON event lines on stdout, ending in a summary). | `rich` |
| `--no-cost-tracking` | Skip DB-backed LLM cost tracking. | tracking on |
| `-v`, `--verbose` | Per-phase internals and debug logs. | off |

- `--no-prose` leaves the model-written pages as stubs and skips decision extraction from PRs, commits and comments. [`repowise generate`](#repowise-generate-path) fills both later. Semantic search needs an embedder.
- With a model, the plan prices the written pages and the decisions a model reads (PRs, history, comments, code markers) together. Both start after the price is shown, and after your yes when it is over $2. Before that, the only model call is a check of the connection: a few tokens, not made by `--dry-run`.
- Running `init` again reads decisions with the model again only when their commits, PR texts, comments, markers or ADRs changed, or with `--force`. The plan then shows the price.
- `--no-distill-hook`, `--no-claude-md` and `--no-agents` save to repo config, so they mean "never".
- In a workspace, `--distill-hook` and `--hook` apply to every selected repo.

**Plan screen.** A terminal run without `--provider`, `--no-prose`, `--mode fast`, `--resume` or `--yes` shows the scan, ETA, plan and an
opt-in model line. Keys:

- On a finished index, the plan screen and the run header say "Already indexed" and name `repowise update`. Going on indexes it again. `--force` and `--resume` leave the line out. A workspace says it when every picked repo is a finished member.
- Enter: free run (docs from code). `m`: pick a model. `s`: skip the global MCP entry. `q`: quit.
- `e`: edit plan (advanced options, agent checklist, post-commit hook, `.git/info/exclude` for machine-specific files).
- `r`: folder of repos: pick repos and primary.

Piped stdin takes the defaults.

**A found key is not a choice.** A run that cannot ask (`--yes`, no terminal, `--progress json`, `--resume`) uses a model
only with `--provider`, `--model` or `--prose`, or when a provider is configured: in the repo's `config.yaml`, as the
global default, or in `REPOWISE_PROVIDER`. An API key it only finds gets one line with the command that uses it.
`update --full` follows the same rule with `--yes` or no terminal.

**Written pages stay.** Documentation a model already wrote is left as it is by every run that ends up without a model:
a key that is only found, no provider, a declined cost. `--no-prose` asks before it replaces them, in a workspace once for all its repos. A run that cannot
ask stops there and changes nothing: pass `--yes` or `--force` to confirm. It does not ask in a new linked worktree, which gets its own copy of the
base checkout's index: the base keeps its pages.

**In a workspace** both are decided per repo. A repo whose `config.yaml` names a provider is written with it. One beside
it with no provider keeps the pages a model already wrote, or gets documentation built from code. `--provider`, `--model`
and the choice on the first screen count for every repo. With `--prose` each repo uses its own provider, or else the key
it finds.

**Page volume.** File pages cost no tokens. Over **2,000** documentable files the `e` step offers the top 2,000 by
importance. Over **4,500** file pages every run caps at 4,500 and says so. `--max-file-pages` sets `max_file_pages` in
`config.yaml`, which `update --full` and `generate` honour.

**Cost gate.** Confirms the estimate before spending (Yes up to $25, No above). With no terminal it declines, keeps
the index and renders the structural wiki, unless a model already wrote one.

**Exit codes.**

- `0` ready. `130` interrupted (resume with `repowise init --resume`). Other non-zero: failure.
- `2`: finished with gaps, all saved. The last line names the gap and the fix (for example re-run with `--yes`, or `repowise reindex` when vectors could not be written). Also usage errors. A workspace `init` exits `2` after saving every repo, naming those with gaps.

<details><summary>Driving init from an agent or script</summary>

`repowise init --yes --no-prose --progress json` writes JSON lines on stdout and human text on stderr.

- Each line has `v` (schema, `1`) and `event` (`stage`, `phase`, `warning`, and a last `summary`).
- `summary.status` is `ready`, `degraded`, `interrupted` or `failed` (exit `0`, `2`, `130`, other). It also carries
  `restart_required` and `restart_hosts`, `spend`, `warnings`, `files_written`, `next` and `long_running` (run those in
  the background). `files_written` holds the repo's editor files and git hooks, and client config in the home folder with
  its full path. Also `first_prompt`, `mcp_tools` per wired agent, `connect` (installed agents init did not wire),
  `onboarding` (the step the finish panel leads with), and `steps`, the hand-off in order (`restart`, `run`, `ask`).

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
| `--docs` / `--no-docs` | This run only: `--docs` has the model regenerate changed pages, `--no-docs` equals `--index-only`. | `docs_mode` in `.repowise/state.json` (from `init`) |
| `--index-only` | Skip model regeneration. Template pages still render. In a workspace, applies to every stale repo. | off |
| `--defer-docs` | With `--index-only` or `--no-docs`, store the facts and mark affected docs stale without rendering or embedding. Single repo only (pass a path and `--no-workspace`). Not with `--docs` or `--full`. | off |
| `--refresh-git` | Re-read Git history at the current tier and commit cap, even at an unchanged HEAD. Requires `--index-only --defer-docs`. Not with `--full`. | off |
| `--working-tree` | Also index staged, unstaged and untracked work. `repowise watch` always does. | off |
| `--full` | Leave nothing stale: catch a full index up, or upgrade a fast one. One repo at a time (`--repo <alias>` in a workspace). | off |
| `--workspace` / `-w` | All stale workspace repos plus cross-repo analysis. Each repo keeps its own docs mode unless a flag overrides it. | auto-detect |
| `--repo` | One workspace repo by alias (implies `--workspace`). | |
| `--no-cost-tracking` | Don't record spend for `repowise costs`. Also `REPOWISE_NO_COST_TRACKING`. | tracking on |
| `--agents` / `--no-agents` | Managed `AGENTS.md` after update. Persists. | refresh an existing one only |
| `-v`, `--verbose` | Changed-file list, per-phase internals, debug logs. | compact summary |
| `--progress` | `rich` bar, or `json` events on stdout. | `rich` |

- It refreshes the graph, git metadata, health, dead code and, when the graph changes shape, the knowledge graph.
- A failed best-effort step (git metadata, decisions, dead code, ...) still exits 0. It is listed in the completion panel and the JSON `done` event's `degraded` array, and the next update retries it.
- When the embedder fails, the pages and the sync are stored and the run exits 1. The next update embeds what is missing, also when no file changed. A page whose text the embedder refuses is named in a warning, stays in full-text search, and is sent again only when its text or the embedder changes, or by `repowise reindex`.
- When the embedder cannot be set up (its key or its package is missing), the update still refreshes the index and exits 0. The stored vectors stay as they are and one line says so. Full-text search finds the new text at once; a semantic search that can reach the embedder ranks those pages by their old text until the next update with a working embedder embeds them. When the config names another embedding model that is out of reach, the pages of a model-written wiki wait for it too. An index-only update whose `REPOWISE_EMBEDDER` names another model than the stored vectors' leaves them alone as well, and names `repowise reindex` to switch.
- When the commit the index was built at is no longer in the git history (a rebase, a force push, a shallow or new clone), the update rebuilds the index from the current files and says so. It makes no model or embedding call and never fetches. Pages written by a model are kept: the ones whose code changed are marked stale, and the next update catches up. Decisions, coverage and triage stay. `--dry-run` only says that it would rebuild. A `--since` ref that git does not have still stops the run.
- When a release adds support for new source-code extensions compared to `supported_extensions` in `.repowise/state.json`, `update` automatically indexes the newly covered tracked files with a short notice (no `--full`, provider, or prompt required) and records the updated extension set so repeat updates are a no-op. Existing indexes created before this key was recorded infer any missing supported extensions once and backfill the key.
- In a workspace, a repo that fails to update does not stop the others. It is named with the reason, the run exits `2`, and the JSON `done` event has `ok: false` and `outcome: "members_failed"`.
- After a single repo, `update` runs [`repowise sources sync`](#repowise-sources-sync) for its configured plugin sources. A failing source prints one line and the update still exits 0.
- With `--defer-docs`, `status` reports `stale_pages`. Run `update --index-only` to render the template pages, and `update --full` for the model-written ones.
- A workspace repo without `.repowise/` gets first-time indexing (index-only, free).

**Session decisions.** Docs-mode updates (and `init`) can mine local agent transcripts for decisions. This is
**off by default**: turn it on with `repowise decision source set session --on` ([CONFIG.md](CONFIG.md)). The files are read
on your machine, and the model you configured gets short quotes from them ([details](../layers/DECISIONS.md)).

**`--full` on a full index.** Brings the new commits in with no cascade cap, has the model rewrite every stale page it
wrote (one cost preview, skipped by `--yes`), renders any structural page still stale, then reports what is left.
`--dry-run` prints the plan and the priced rewrite.

**`--full` on a fast index.** Indexes the commits since the last sync, then upgrades incrementally: backfills git to full history from a resumable checkpoint, builds
missing docs, rebuilds search, embeds pages and recomputes health. A failure leaves the index truthful and retryable. No
key is needed: without a model the docs come from code.

The index scope (run mode, docs provenance, git tier, coverage, search availability) is in `repowise status --format json`
and the MCP `_meta.index_scope`. `REPOWISE_MCP_INDEX_SCOPE=full` makes MCP send the full object every time.

---

### `repowise generate [PATH]`

Write subsystem (concept) pages with a model. This is the upgrade path for a `--no-prose` repo.

```bash
repowise generate                 # write the unwritten subsystem pages
repowise generate --path src/api
repowise generate --page module_page:src/api --cascade none   # one page, nothing else
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--unwritten` | Pages still on a stub ("finish writing the wiki"). | on, non-interactive |
| `--all` | Every page. Rewrites written prose. | off |
| `--stale` | Pages whose code changed since written. | off |
| `--path <glob>` | Pages under a prefix or glob, matched like `.gitignore`: `*` stays within one directory (`src/*.py` skips `src/a/b.py`), `**` crosses directories, a name without a slash also matches deeper down (`/src` pins it to the root). Repeatable. | |
| `--page <id>` | One page id. Repeatable. Structural ids error. | |
| `--cascade none\|dependents\|full` | What happens to pages that summarize the rewritten ones: `none` marks them stale, `dependents` also regenerates the overview and layer pages, `full` regenerates all. Priced in the estimate. | `dependents` |
| `--provider` / `--model` / `--reasoning` | LLM overrides. | |
| `--concurrency` | Max concurrent LLM calls. | `12` |
| `--dry-run` | Print plan and cost estimate only. | off |
| `--yes` / `-y` | Skip cost confirm and chooser. | off |
| `--verbose` / `-v` | Pipeline debug logs. | off |

- Selection flags combine as a union. With none on a terminal, a chooser shows written, unwritten and stale pages, then confirms cost.
- It writes only model pages (concept tree, overview, architecture diagram, onboarding). Structural pages refresh on `repowise update`.
- The first `generate` on a keyless or `--no-prose` index also reads decisions from PRs, git history and comments, priced on its own line.
- Once there is something to write and the cost is accepted, one tiny model call checks the key, as `init` does. A refused key stops the run before any page is touched.
- When every page fails, the run exits 1, records no model and `status` keeps saying "Built from code".
- It writes from the files as they are and reuses the stored graph. Commits made since the last sync stay for the next `repowise update`.
- Over `embedder: mock` it picks a real embedder from the environment and re-embeds the whole wiki (no LLM).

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

- Needs a provider and a wiki.
- Commits made since the last sync stay for the next `repowise update`, as with `generate`.
- On an `--index-only` (template) repo it upgrades every page after a spend warning. For part of the wiki, use [`repowise generate`](#repowise-generate-path).
- Styles change voice and density, not headings, so search and cross-links keep working. See [WIKI.md](../layers/WIKI.md#styles).

> Editing `wiki_style` in `config.yaml` and running `update` does **not**
> regenerate pages. Use `restyle`.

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
| `--no-open` | Don't open the UI in a browser. It opens only in an interactive terminal outside CI. Env `REPOWISE_NO_OPEN`. | off |
| `--refresh-ui` | Re-download the UI tarball. | off |

The UI needs Node >= 20, else the server runs API-only. When repowise itself runs from its source checkout
(`uv run repowise serve`), the UI is that checkout's build (`packages/web/.next/standalone/`), made with npm when it is
missing or older than its sources. Without npm, when the build fails, and in every other install, it is a cached download
in `~/.repowise/web/`, else a fresh copy of `repowise-web.tar.gz`. `REPOWISE_WEB_BUNDLE` names where that copy comes from (the tarball, a folder holding
it, or its URL on an internal mirror). Unset, it is the matching GitHub release. With `REPOWISE_OFFLINE` set, only a local
tarball or folder is used.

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

- Unlike the post-commit hook, it indexes staged, unstaged and untracked files.
- Writes in `.repowise/`, `.git/`, `node_modules/`, build output, `CLAUDE.md`, `AGENTS.md`, `.mcp.json` never trigger.
- With docs, each trigger calls a model. `--index-only` keeps the index, graph and health current for free.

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
| `--mode` | `fulltext`, `semantic`, `symbol`, `auto`, `concept`, `path`, `hybrid`. `auto` routes an identifier to symbol, a path to files, prose to concept and mixed text to `hybrid`. A plain word with no symbol hits is answered from concept search. | `auto` |
| `--limit` | Max results. | `5` |
| `--all` | Every workspace repo, merged. | off |

Plus `--repo`, `--no-workspace`, `--format` and `--full` as in the [shared options](#shared-options-ask-context-symbol-why).

- Same retrieval as MCP `search_codebase`. Without an embedder the vector half drops and `--mode semantic` says so.
- Hits carry `score`, `title`, `page_type`, `path`, `snippet` and `candidates` (openable files). Symbol hits carry `name`, `kind`, `path`, `line`, `symbol_id`. For a synthesized answer use `repowise ask`.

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

- Same as MCP `get_answer`. With a model set up for repowise it costs one LLM call, the only query command that does. Without one it prints the ranked evidence and calls no model.
- **Set up** means: a provider in the repo's `config.yaml` (`repowise config set provider <name>`), as the global default or in `REPOWISE_PROVIDER`; a key saved in `.repowise/.env` or in the server's Settings; `REPOWISE_DOC_MODEL`; or documentation that provider already wrote here. An API key (or `OLLAMA_BASE_URL`) only found in the environment is not used: one line names it and the command that turns it on.
- `confidence: high` is grounded in the content and citable directly. Low confidence returns `best_guesses` (a file plus why).
- A speed question with stored runtime evidence also prints the measured rows the answer names and the run's verify line.

---

### `repowise context TARGETS...`

Triage card for files, modules or symbols: relationships and risk signals, not source bytes. Batch targets in one call.

```bash
repowise context src/api/routes.py src/api/auth.py
repowise context src/api/routes.py::login --include callers --include metrics
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--include` | Opt-in block, repeatable. Values below. | |
| `--no-compact` | Add structure, imports, docstrings. | off |
| `--symptom` | Issue text, error or stack trace to rank suspects against. Adds `--include suspects`. | |

Plus the [shared options](#shared-options-ask-context-symbol-why).

**`--include` values:** `full_doc`, `ownership`, `last_change`, `callers`, `callees`, `references`, `metrics`,
`community`, `decisions`, `health`, `skeleton`, `skeleton+`, `doc_drift`, `symbols`, `changes`, `provenance`,
`suspects`, `files` (on a directory: every file and its tests), `facts` (a symbol's fact row and tests).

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

- `verified: true` means the bounds were checked against the live file.
- An ambiguous id (overloads, re-exports) returns every body. A truncated body carries a `continuation` to pass back.

---

### `repowise why [QUERY]`

Why the code is shaped this way (decisions, rationale, git archaeology). Run it before a refactor or a pattern change.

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

These commands are thin adapters over the same-named MCP tools.

| Flag | What it does | Default |
|------|--------------|---------|
| `--path` | Repo or workspace root. | cwd |
| `--repo` | Workspace repo alias. | |
| `--no-workspace` | Single-repo mode inside a workspace. | auto-detect |
| `--format` | `table` or `json`. | `table` |
| `--full` | Raw tool payload, as an MCP client gets it (implies `--format json`). | off |

`--format json` is a trimmed projection of the tool payload. Errors, not-founds, did-you-mean lists, truncation markers,
continuation tokens and ambiguity signals always survive, and `ask` names omitted blocks in `dropped_blocks`.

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

- **Workspace:** a **Docs** column and per-repo **Docs status** with skip reasons (e.g. `cost gate declined`) and the fix command.
- **Single repo:** a **Next** block (JSON `next_actions`), whether an agent has called the index yet, a **Running system** line, and an **Update lock** row (JSON `stuck_update_lock`) when an update has held the lock for over 30 minutes.
- **Unfinished update:** a row (JSON `unfinished_update`, `null` otherwise) when an update could not store everything, or is on hold, with the command to run. A workspace names each such repo under the table.
- **Pages:** the same number `init` and `doctor` give. Document sections (headings of Markdown files and extracted documents) serve search only and are named on their own line (JSON `document_sections`).
- **JSON `evidence_freshness`:** for `coverage` and `runtime`, whether evidence is `present`, the commit it measured, its age and `freshness` (`current`, `stale` or `unknown`). `doctor` reads the same block.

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
| `--prompt setup` | Print the one prompt that hands every setup step to your agent. From a workspace root it covers each indexed member with steps left (`--repo` for one). | |
| `--dismiss setup` | Stop offering the setup pass here. The steps stay in this list. | |
| `--undismiss setup` | Offer the setup pass again. | |
| `--dismiss decisions` | Stop agents offering to seed decisions here: drops that line from `CLAUDE.md` / `AGENTS.md` at once. `repowise decision discover` still works. | |
| `--undismiss decisions` | Offer it again while no decision is in force. | |
| `--format` | `table` or `json` (the whole stored view, plus `onboarding`). Hidden alias `--json`. | `table` |

- Same stored actions as the web overview and MCP `get_overview` (`next_actions`).
- Within a group, the work on the file bug fixes land in hardest leads (bug fixes, changes, importers and health score), then the Fix first lead, then value and confidence per unit of effort.
- While a setup step is left, the list opens with **Finish setup first**: connect your agent (or restart it and ask about the repo), then the docs step (`repowise update --full` or `repowise generate --dry-run`).
- Setup rows follow one ladder on every surface: 1 the map (sync), 2 your agent, 3 written answers (docs with a model), 4 coverage, 5 the running system (runtime evidence, error trackers, plugin sources), 6 team (hosted), 7 depth (settings, always-load, distill, decisions). The setup count (`setup.open`) counts rungs 1-5 with a step left. A keyless index is set up. The model rows (`docs_model_ready`, `provider_missing`, `provider_none`) and the onboarding `write_docs` stage stand on the depth rung, so they never hold the count open or lead the list. Rung 3 keeps `build_docs`: an index with no pages yet builds them from code, with no key.
- Groups: **Now**, **Worth planning**, **Improve what Repowise can see**. Each row gives impact, facts, done-when and a command. Depth rows fold into one line that `--all` expands.
- **Improve what Repowise can see** asks for a coverage report or runtime evidence when none is stored or it went stale. Its command is `repowise coverage setup` or `repowise evidence setup`.
- On the running-system rung, a row per first-party plugin the repo gives a reason for (Sentry or OpenTelemetry, Postgres, GitHub or GitLab issues) names the evidence and the first step left. JSON carries the catalog id as `plugin`.
- `--prompt setup` makes the agent connect itself first, then work the setup rows in order. It asks you before anything that spends, sends code to a model or installs a plugin, and hands you each `repowise config set-secret` command to run yourself.
- JSON: `onboarding` (`stage`, `rung`, `title`, `impact`, `command`), each row's `rung`, `view` and `payoff`, and `setup` (`rungs_reached`, `rungs_done`, `rungs_open`, `completed`, and `agent.state`: `called`, `configured` or `none`). Under five commits, history-ranked rows are dropped and `context.history_too_short` is set.

---

### `repowise mark ID STATUS`

Records an answer to one repo report item. `ID` is the item's `fl_` id from
`repowise report --format json`, or a remediation unit's `ru_` id. `STATUS` is
`done`, `ack`, `false-positive` or `snooze`. An `fl_` id is scoped to its repository
(its remote, else its name), so two repositories never share one. Each item also
carries `key`, its unscoped id, which `mark` accepts and under which an item's own
answer is kept, so an id from an older report (schema 1) still finds its item and
answers survive a remote being added or renamed.

```bash
repowise mark fl_3a91c0d2e4f1 done
repowise mark fl_7be0c1d2a3f4 ack --reason "kept for the plugin API"
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--reason` | Why. Required for `ack` and `false-positive`. | |
| `--days` | With `snooze`: how many days, 1 to 365. | 14 |
| `--path` | Repo path. | cwd |
| `--json` | The result as `{id, store, status, reason, until}`. An error is `{"error": {"code", "message"}}` on stderr. | off |

- The answer reaches every row the item stands for, in the stores the web app and `repowise next` read.
- A security finding is never marked `false-positive` here. Put a `repowise-security-ignore` comment on its line, or accept it with `repowise security check --write-baseline FILE`.
- Errors exit 1 with a code: `unknown_item`, `reason_required`, `security_use_ignore`, `bad_status`, `no_index`.

---

### `repowise pages retired`

List retired page identities, or read one retired page's full body and version history. Retired pages stay out of
ordinary search.

```bash
repowise pages retired --path . --json
repowise pages retired --path . --page-id 'module_page:src/old' --json
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--path` | Repository or configured store to read. | current directory |
| `--page-id` | Read complete retired prose, notes and all versions. | list identities |
| `--archive-id` | Pick one retirement when an old identity was reused. Requires `--page-id`. | latest retirement |
| `--limit` | Maximum identities to list, from 1 to 5,000. | 100 |
| `--offset` | Nonnegative listing offset. | 0 |
| `--json` | Machine-readable output. | human-readable |

Each retirement names its reason and any live successor. Archives older than 90 days are purged. Reading never
restores a page. Internals: [retired-page-archive.md](../architecture/retired-page-archive.md).

---

## Analysis Commands

### `repowise dead-code [PATH]`

Detect dead and unused code.

```bash
repowise dead-code --safe-only --min-confidence 0.8 --repo backend
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--min-confidence` | Minimum confidence to list. `0.4` adds the findings that need a look. | `0.5` |
| `--safe-only` | Only safe-to-delete findings. | off |
| `--kind` | `unreachable_file`, `unused_export`, `unused_internal`, `unused_method`, `zombie_package`. | all |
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
| `--check` | CI gate on the working tree, no index needed. `--kind symbol` needs an index (else exit 2). | off |
| `--fail-on-confidence` | With `--check`: fail at or above this. | `0.7` |
| `--baseline` | With `--check`: accept findings in this file. New ones fail. | |
| `--write-baseline` | With `--check`: record findings to this file, exit 0. | |
| `--fail-on-baseline-growth` | With `--baseline`: fail on findings the baseline lacked at the base (`--since`, else the CI target branch). | off |
| `--since` | With `--check`: gate only drift this change answers for. A ref means `REF...HEAD` plus uncommitted work. `auto` means the CI target branch. | |
| `--format` | `table`, `json`, `markdown`, `github` (annotations, plus markdown to `$GITHUB_STEP_SUMMARY`), `sarif`, `gitlab` (GitLab Code Quality report). | `table` |
| `--repo` | Workspace repo. | primary |
| `--no-workspace` | Force single-repo mode. | auto-detect |

- Without `--check` it reads what `init` / `update` stored, as `get_health(include=["doc_drift"])` does.
- It checks only resolvable references, so clean does not mean every sentence is true. Suggested fixes are never applied.

**Exit codes.** Without `--check`: non-zero when there is no readable index or it predates drift storage. `--check`:
`0` passed, `1` failed, `2` not evaluable (no git repository, unreadable baseline, undiffable `--since` revision).

---

### `repowise risk [REVSPEC]`

Score a commit or range with code-health's calibrated signals: pure git plus learned constants, no LLM, no `repowise init`. Model: [`docs/layers/CHANGE_RISK.md`](../layers/CHANGE_RISK.md).

```bash
repowise risk main..HEAD -x 'tests/' -x '*.spec.ts'
repowise risk --fail-above-percentile 95 --format github
```

**REVSPEC.** None: uncommitted work, else `HEAD`. `HEAD`: the last commit. `base..head`: a branch as one change (read as `base...head` once `base` has moved past the fork, with a note on stderr, in every command that takes a REVSPEC). `base...head`: from the merge-base.

| Flag | What it does | Default |
|------|--------------|---------|
| `--path` | Git repository. | cwd |
| `--ext` | Comma-separated suffixes (`.py`, `.ts,.tsx`). | all |
| `--exclude` / `-x` | Gitignore-style pattern left out of the change and the baseline. Repeatable. A root `.riskignore` works too. | |
| `--baseline` | Recent commits sampled for the percentile. `0` gives the model-score band only. | `200` |
| `--target` / `-t` | History for these **files**, not a change (as `get_risk`). Repeatable. Needs `repowise init`. | |
| `--changed-file` | With `--target`: PR mode, leading with what may break, missing co-changes and tests, and what to run. | |
| `--fail-above-percentile` | CI size gate (0-100). Exits `1` above this percentile of recent commits and `2` with no baseline. | off |
| `--format` | `table`, `json`, `markdown`, `github` (`::error::` on gate failure, else `::notice::`, plus markdown to `$GITHUB_STEP_SUMMARY`). The last two are not for `--target`. | `table` |
| `--full` | With `--target`: full payload as JSON (implies `--format json`). | off |

- The headline is the change's percentile by size among recent repo commits (size, not danger), then the touched files' bug-fix record. The raw 0-10 score comes second.
- With no `REVSPEC` the gate reads the CI target branch `...HEAD`. About (100 - P)% of commits fail it by design, so answer a failure with a split or a second reviewer. JSON: `"gate": {"fail_above_percentile", "percentile", "status"}`.
- An unreadable revspec exits `2`, with JSON `{"error", "message"}`.
- A change that edits a function with stored runtime evidence lists it with the command to run before and after (`measured` in JSON). See [RUNTIME_EVIDENCE.md](../layers/RUNTIME_EVIDENCE.md).
- With an index it also says whether the diff is one change or several ([independent changes](../layers/CHANGE_RISK.md#independent-changes)), in JSON `independent_changes`.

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

- Pure git, so fresh clones work. An index orders shared files and adds co-change pairs.
- Rows give a basis (`same file`, `co-change pair, N of M commits`), never a score. Stacked branches, noise paths and dependency manifests are skipped. See [Branch overlap](../layers/CHANGE_RISK.md#branch-overlap).

---

### `repowise security`

`scan` walks **full git history** for leaked secrets and risky patterns later removed. `check` gates a change in CI. `init` / `update` scan the working tree.

**`security scan`**

```bash
repowise security scan --history --since v1.0.0 --to HEAD
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--history` | Required. Without it the command prints a hint and exits. | off |
| `--since <rev>` | Lower bound (exclusive). | all history |
| `--to <rev>` | Upper bound (inclusive). | HEAD / all history |
| `--path <dir>` | Repo path. | cwd / workspace primary |
| `--all-patterns` | Also code smells (`eval`, `os.system`, weak hashes, …), besides leaked secrets. | off |
| `--format` | `table` or `json`. Deprecated alias `--output` wins. | `table` |

Findings land in the index (shown by the local server's security view). The command prints counts. A revision git does not have, or a folder outside git, exits 2 and scans nothing.

#### `repowise security check [REVSPEC]`

Gate a change on security findings it adds.

```bash
repowise security check origin/main...HEAD --format github --baseline .security-baseline.json
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--fail-on` | Exit 1 at this severity or above: `high`, `med`, `low` (`low` covers secrets on test, fixture, spec, mock and example paths). | `high` |
| `--baseline` | Accept findings in this file. New ones fail. | |
| `--write-baseline` | Add the change's findings to this file, keeping what it and `--baseline` held. Exit 0. | |
| `--fail-on-baseline-growth` | With `--baseline`: exit 1 on findings the file lacked at the change's base, so re-saving the baseline hides nothing. | off |
| `--path` | Path inside the repository. | cwd |
| `--staged` | Check staged lines only (pre-commit hook). No REVSPEC. | off |
| `--format` | `table`, `json`, `markdown`, `github`, `sarif`, `gitlab` (GitLab Code Quality report). | `table` |

- Git only (no index, database or API key), stores nothing. It checks changed lines of touched files, and secrets per commit, so a secret added then deleted still fails. Snippets are masked.
- **REVSPEC:** `origin/main...HEAD`, `base..head`, or a commit. Omitted, the base comes from CI pull-request variables (GitHub, GitLab, Jenkins, Bitbucket) or the remote default branch.
- Use `fetch-depth: 0`. Custom secrets: [`security.patterns`](CONFIG.md#the-security-block). Turn a built-in kind off with [`security.ignore_kinds`](CONFIG.md#the-security-block). Its findings are listed as suppressed and never fail. GitHub Actions SARIF recipe: [In CI](../layers/SECURITY.md#in-ci-repowise-security-check).
- A `repowise-security-ignore` comment silences a finding from any line it spans, or from a line after it that only closes the statement (`)`, `});`). `repowise-security-ignore-next-line` silences the line below. Bare, it covers every kind. `repowise-security-ignore: kind, kind` covers those (`custom:<name>` for custom patterns). A secret from an earlier commit stays silenced only if that commit carries the marker.
- Silenced findings never fail or enter `--write-baseline`. JSON lists them in `gate.suppressed` with a `source` (`marker`, `ignore_kinds` or `dismissal`) and a `reason`. SARIF marks them `inSource`, or `external` for `security.ignore_kinds` and a dismissal.
- A finding dismissed in `.repowise/security-dismissals.yaml` ([`security dismiss`](#repowise-security-dismiss-id)) also carries a `dismissal` block (`id`, `note`, `by`, `at`, `expires`), which SARIF gives as the suppression's `justification`. An expired entry stops applying, and the finding's message says so.

**Exit codes.** `0` passed. `1` failed. `2` not evaluable: no git repository, unknown revision, shallow clone missing
the merge-base or a change commit, unreadable baseline, invalid `security.patterns`, `security.ignore_kinds` or
`.repowise/security-dismissals.yaml`, internal error, REVSPEC with `--staged`.

#### `repowise security dismiss [ID]`

Dismiss a finding in `.repowise/security-dismissals.yaml`, with a reason, a note, your git identity, today's date and
an expiry. Commit the file with the change.

```bash
repowise security dismiss c4e2a810 --reason false_positive --note "Input is a constant table."
repowise security dismiss --paths "examples/**" --kinds fstring_sql --reason accepted_risk --note "Samples." --expires 180d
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
| `--format` | `table`, `json` (report plus selection), `list` (one id per line, empty with the reason on stderr when every test must run), `args` (runner arguments, or `:all`). | `table` |
| `--runner` | For `args`: `auto` (`files` when mixed), `pytest`, `go` (package dirs), `jest` (files, use `--runTestsByPath`), `files`. | `auto` |
| `--explain` | A test file or node id: why it was or was not selected, and its place in the run order. | |
| `--prioritize` | With `args`, `list`, `json`: the whole suite, selected tests first. Skips nothing. | off |

**REVSPEC**: `base...head`, `base..head`, or a commit. None means staged changes. No LLM, no network.

- Each selected test names the path that fired: `coverage` (the per-test map from [`repowise coverage add`](#repowise-coverage) covers a changed line), `changed-test`, `import-graph` or `filename-pattern`. Only `coverage` proves the lines ran.
- Nothing matched reads "unknown, run the full suite", never "no tests needed".
- With no per-test map it prompts to `repowise coverage add` a report recorded with per-test contexts.
- The run order puts the likeliest failures first (tests the change edits, then direct coverage hits, then reach through calls and imports, with last run's failures first in a tier). JSON `order` carries `tier`, `hops`, `co_change`, `failed_last_run`.

**Exit codes.** `--format args`: `0` for a subset or all. `2` for an unreadable change (unknown revision, missing
history) or invalid `tests.*` config. Full runs: [CI](../start/CI.md#selecting-the-tests-a-change-needs). JSON fields
and matching rules: [test-intelligence.md](../architecture/test-intelligence.md#the-impacted_tests-payload).

---

### `repowise health [PATH]`

Per-file scores from 59 deterministic detectors, pure Python over tree-sitter + git; no LLM by default.

```bash
repowise health                     # KPIs + lowest-scoring files
repowise coverage add coverage.lcov && repowise health --recompute  # or wait for the next update
```

Detectors include complexity, nesting, brain methods, cohesion, god classes, clones, untested hotspots, organizational
risk and test-quality smells. Guide: [`docs/layers/CODE_HEALTH.md`](../layers/CODE_HEALTH.md). Internals:
[`docs/architecture/code-health.md`](../architecture/code-health.md).

| Flag | What it does | Default |
|------|--------------|---------|
| `--file <path>` | One file in depth (relative path). | |
| `--module <prefix>` | Files under this path prefix. | all |
| `--scope` | `all`, or `production` to leave out tests, tooling, build, vendored, generated and docs example files. | `all` |
| `--counts` | `everything`, or `code_shape` to drop the git-derived half (is the code itself improving?). | `everything` |
| `--refactoring-targets` | The stored refactoring queue, with per-file plans as ordered steps. Needs `repowise init`. See [REFACTORING.md](../layers/REFACTORING.md). | off |
| `--recompute` | Analyze the working tree in-process (slow on large repos, needed without an index). A whole-repo `table` run writes the results to the index. | off |
| `--score <path>` | Score on-disk files before an update or PR. Repeatable. Without an index it scores code shape only. | |
| `--against <rev>` | With `--score`: before, after and change against `<rev>`. | |
| `--generate-code <selector>` | Patch for one `path::symbol` target. The only LLM flag (needs a provider). | |
| `--plan <id>` | A stored plan as an agent prompt. JSON gives the recipe (preconditions, steps, postconditions). | |
| `--trend` | Last 10 snapshots plus alerts (declining, predicted decline). | off |
| `--badge` | shields.io badge URL/JSON. | off |
| `--format` | `table`, `json`, `md`. | `table` |
| `--repo` | Workspace repo. | primary |
| `--no-workspace` | Force single-repo mode. | auto-detect |
| `--verbose`, `-v` | Pipeline debug logs. | off |

- By default it reads what `init` / `update` stored and writes nothing. `repowise status` shows `Health: 7.4 (avg) · 6.2 (hotspots) · 2.1 (worst: <path>)`.
- History markers (change entropy, co-change scatter, code age volatility, prior defects, many authors, hidden coupling and the rest read from git) are never rows in the findings list: the table counts them in its total and names them on one `History context` line (with `--file` or `--module`, by row), and JSON lists them under `history_context`, beside `findings`. MCP `get_health` and the web findings list hold them the same way.
- With no runtime evidence stored, the report ends with a line pointing at `repowise evidence setup`. With evidence that ranks no function, a `Measured (ranks no function, status <status>)` block says why and what to run (JSON `measured_costs`: `{status, note, command}`).
- Languages in preview for a layer get a dim line with the measured precision (refactoring, performance and dead code on Java, C#, C, C++, and dead code on Kotlin and Swift).

#### `repowise health check [REVSPEC]`

Gate a change on code-health findings it introduces.

```bash
repowise health check origin/main...HEAD --format sarif > health.sarif
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--fail-on` | `introduced`, or `worsened` to also fail on findings the change made worse. | `introduced` |
| `--fail-at` | Lowest failing severity: `medium`, `high`, `critical`. | `high` |
| `--diff-risk` | `warn`, `error`, `off`. `LEVEL` sets all three rules, `RULE=LEVEL` one. Repeatable. | `warn` |
| `--path` | Path inside the repository. | cwd |
| `--format` | `table`, `json`, `markdown`, `github`, `sarif`, `gitlab` (GitLab Code Quality report). | `table` |

Git only (no index, database or API key). A finding introduced on changed lines at `--fail-at` or above fails. A
worsened one warns (fails with `--fail-on worsened`). Findings below `--fail-at` or in a test file warn. Moved code and
findings that are not code shape are context only.

**Diff-risk rules:**

- `added-suppression`: a new lint, type-check, coverage or repowise suppression, or a detector newly disabled in `.repowise/health-rules.json`.
- `weakened-tests`: a new unconditional skip or focus marker, fewer test cases or assertions, a looser coverage threshold.
- `test-only-branch`: a new test-environment check in production code.

**REVSPEC** as for [`security check`](#repowise-security-check-revspec). Both sides use the base's
`.repowise/health-rules.json`, so a change cannot loosen its own gate.

**Exit codes.** `0` passed (warnings included). `1` failed. `2` not evaluable: no git repository, unknown revision, no
merge-base in a shallow clone, invalid `health-rules.json` at the base, over 300 changed code files, no readable changed
code file, internal error.

---

### `repowise decision`

Record, read and govern architectural decisions. A decision an agent records
comes into force when the commit it cites lands on the default branch. Mined
records stay in the background until someone puts them in force. Guide:
[DECISIONS.md](../layers/DECISIONS.md). Internals: [decisions.md](../architecture/decisions.md).

```bash
repowise decision list
repowise decision show ID
repowise decision add                   # interactive
repowise decision add --title T --decision D  # no prompts, lands as background
repowise decision add --agent SLUG --decision D --rationale R --affects PATH  # an agent's own record
repowise decision candidates            # the background records; these govern nothing
repowise decision discover              # a prompt for your agent: check the background records with the best evidence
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
| `--kind` | `architectural` governs code. `agreement` governs how work is done (no files, never checked against code). | `architectural` |
| `--agent` | Record as this agent's (source `agent`, e.g. `claude_code`). | |
| `--session` | The agent session recording it. Needs `--agent`. | |

- `--title` plus `--decision` (or `--decision` with `--agent`) runs without prompts and prints the new id.
- Flag-driven records land in the background (`proposed`), interactive ones in force (`active`). An `--agent` record citing `--evidence-commit` comes into force when that commit lands on the default branch, unless `config approval` is on or the mode is not `full`.

**`candidates`**

| Flag | What it does | Default |
|------|--------------|---------|
| `--state` | `open`, `accepted`, `merged`, `needs_split`, `dismissed`, `all`. | `open` |
| `--lane` | Extraction source: `pr`, `session`, `session_discovery`, `comment`, `git_archaeology`, `adr`, `inline_marker`, `conventions`, `cli`. | all lanes |
| `--limit` | Max listed. | `30` |

`candidates` lists first what `confirm` would accept today. Its `Acceptable` column reads `yes` or the blockers (JSON `blockers`).

**`confirm`, `reaffirm`, `pin`, `unpin`, `dismiss`, `deprecate`, `merge`, `split`**

| Flag | What it does | Default |
|------|--------------|---------|
| `--reason TEXT` | Why. For `confirm`, the rationale. For `split`, what the two choices are. | |
| `--scope PATH` | `confirm`: file or module governed. Repeatable. Replaces the proposed scope. | proposed scope |
| `--evidence REF` | `confirm`, `reaffirm`: commit, file or link. Repeatable. | |
| `--as NAME` | `confirm`: accepter other than the git identity. | git identity |
| `--superseded-by ID` | `deprecate`: the replacement. The deprecated id keeps resolving. | |
| `--force` | `dismiss`, `deprecate`: retire a pinned decision. A person's flag, refused with `--agent`. | off |
| `--agent SLUG` | Sign as an agent (e.g. `claude_code`). Refused only under `agent-acceptance --off`. | |
| `--session ID` | Signing agent session. | |
| `--yes` / `-y` | `dismiss`: skip the prompt (as does `--format json`). | off |
| `--preview` | Not `split`: report each id's outcome, write nothing. | off |

- `confirm` puts a background record in force. It needs a reason, a scope and an evidence reference, else it refuses with `{"error": "acceptance_refused", "blockers": [...]}` and exit 1. On a decision already in force, use `reaffirm`.
- `merge` needs a target in force. `pin` takes only a decision in force, and an agent asked to dismiss or deprecate a pinned decision is told to ask a person.
- Verbs that take many ids apply each one independently. A refused id still commits the rest and exits 1. With `--format json`, every verb but `split` returns `{action, preview, results, succeeded, failed}`.

**`dedupe`, `migrate`, `export`, `import`**

| Flag | What it does | Default |
|------|--------------|---------|
| `--apply` | `dedupe`, `migrate`: write the plan. Else report only. | off |
| `--tau` | `dedupe`: cosine fold threshold, `0.5` to `1.0`. | `0.83` |
| `--limit` | `dedupe`: clusters listed. `migrate`: reasons listed. | `10` |
| `--force` | `export`: overwrite a committed manifest from a store that accepted nothing. `import`: re-accept despite a stale `base_token`. | off |
| `--dry-run` | `import`: write nothing. | off |

- Keep each entry's `base_token` when you edit `.repowise/decisions.yaml`. `import` skips an edit whose token no longer matches the store and lists it. See [Tracked manifest](../architecture/decisions.md#tracked-manifest).
- Once `.repowise/decisions.yaml` exists, `update` rewrites it when the store changes. `update` never creates it.

**`push`** / **`pull`**

| Flag | What it does | Default |
|------|--------------|---------|
| `--dry-run` | `push`: list each record and its payload. Nothing sent, no sign-in. | off |

- Both need `decisions.sync` on, `repowise login`, and a GitHub `origin`.
- `push` sends decisions in force whose source is `agent` or `session`. Per record: `created`, `duplicate`, `refused`, `skipped` or `not_sent`. Exit 1 when any was refused or not sent.
- `pull` takes decisions recorded on repowise.dev and reports `received`, `updated`, `retired`, `unchanged`, `skipped`.

**`list`**

| Flag | What it does | Default |
|------|--------------|---------|
| `--status` | `active`, `proposed`, `deprecated`, `superseded`, `dismissed`, `all`. | `all` |
| `--source` | `adr`, `agent`, `cli`, `comment`, `commit`, `conventions`, `git_archaeology`, `inline_marker`, `llm_inferred`, `pr`, `pr_review`, `session`, `all`. | `all` |
| `--proposed` | `--status proposed`. | off |
| `--stale-only` | Only accepted decisions at `needs_review`, the set `decision health` counts as stale. | off |
| `--limit` | Max rows listed. | `100` |
| `--all` | Every matching row. Overrides `--limit`. | off |

`candidates` is the authoritative background list. JSON `list` carries `total` and `truncated` and gives full ids.

**Capture control**

| Flag | What it does | Default |
|------|--------------|---------|
| `--dry-run` | Every `config` subcommand but `show`, `source set`, `llm`: print the change, write nothing. | off |
| `--format` | `json` returns the full source registry. | `table` |
| `--max-sessions` | `config discovery`: session deltas one broad call reads (1-24). | `12` |
| `--max-input-tokens` | `config discovery`: input-token ceiling per broad call (2000-60000). | `30000` |

- `config mode` is the layer's one switch and resets the finer switches to that mode's defaults. `full` records and shows decisions. `read-only` shows them and records nothing (`push` refused, `pull` allowed). `off` shows and records nothing. See [CONFIG.md](CONFIG.md#mode).
- `config preset` keeps the mode and every switch and changes which sources `init` mines. Broad discovery (`session_discovery`) is off in `default`, on in `balanced` and `full`.

**`status`** shows the mode, policy and preset, each source's state and what it captured, the In force and backlog
counts, decision-extraction model spend (all-time), and the decisions put in force in the last 7 days with who did it
(the table shows 10, JSON lists all under `recent.decisions`).

```
repowise decision status

  Decision capture

    Mode full  ·  Decision capture on  ·  LLM extraction on  ·  preset default

  Source             Status               Records  Accepted  Last seen   Why
  inline_marker      enabled              4        2         2026-08-31  Runs with model structuring.
  pr                 skipped_no_provider  213      0         2026-08-31  No LLM provider is configured.
  session_discovery  disabled             0        0         -           This source is switched off.
```

**Scripting.** An unknown id makes `confirm`, `dismiss`, `deprecate` and `show` exit non-zero with `{"error":
"decision_not_found", "decision_id": "..."}`.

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

`init` / `update` ingest reports automatically. `add` is the manual path. Per-file line and branch coverage clears `untested_hotspot` for tested files wherever their tests live.

| Flag | What it does | Default |
|------|--------------|---------|
| `--path` | Repo path. | `add`: cwd / workspace primary; `status`: cwd |
| `--format` | `add`: force a parser (`lcov`, `cobertura`, `clover`, `repowise-json`, `go-coverprofile`, `jacoco`, `apex`, `delphi-codecoverage`). `status`: `table` or `json`. | `add`: auto-detect; `status`: `table` |
| `--strict` | `add`: also exit non-zero when some report files do not map. | off |
| `--allow-partial` | `add`: store even when over half the report does not map. Rows are flagged partial. | off |
| `--verbose` / `-v` | `add`: debug logs. | off |

- `PATH` is a report path or quoted glob, relative to cwd. `PATH=PREFIX` maps the report's paths under `PREFIX`. No match exits 2.
- Over half unmapped: nothing is stored, exit `1`, with a suggested `coverage.strip_prefix` or `coverage.path_prefix`.
- With no path it discovers `coverage/lcov.info`, `.coverage`, `coverage.out`, `target/site/jacoco/jacoco.xml` and similar ([formats and discovery](../architecture/test-intelligence.md#report-formats-and-discovery)).
- The *test-to-code map* (which test covers which lines) needs a context-recorded `.coverage` or per-test lcov. A `.coverage` gives only this map, so export per-file data with `coverage lcov`.
- `add` ends with one `Next: <title>: <command>` line, the step `repowise next` leads with (JSON `next`). `evidence add` and `sources sync` end the same way.
- `export` writes the stored map, or with `REPORT` that report's map with no index needed, to `-o` (default `per-test-map.json.gz`) in format `repowise-test-map-v1`. Exits 1 when there is no map.

#### `repowise coverage check [REVSPEC]`

Gate a change on its **patch coverage**: the share of changed executable lines the tests ran.

```bash
repowise coverage check origin/main...HEAD --report coverage/lcov.info --fail-under 80
repowise coverage check origin/main...HEAD --report 'artifacts/**/lcov.info' --min-coverable-lines 5
```

Needs only git and a report (no index, no LLM key).

| Flag | What it does | Default |
|------|--------------|---------|
| `--report` | Path or glob, relative to cwd, `PATH=PREFIX` as in `add`. Repeatable, merged hit-wins. | `coverage.paths`, else discovery |
| `--report-format` | Force a parser (as `add --format`). | auto-detect |
| `--fail-under` | Exit 1 below this % (0-100). Unset anywhere means no gating. | `coverage.fail_under` |
| `--min-coverable-lines` | A change with fewer measured executable lines is reported, never failed (`too_small`). | `coverage.min_coverable_lines` |
| `--fail-under-risky` | Exit 1 when risky files' % is below this. | `coverage.fail_under_risky` |
| `--fail-under-branches` | Exit 1 when branches taken on changed lines are below this % (0-100). | `coverage.fail_under_branches` |
| `--base-report` | Report at the base, read like `--report`. Repeatable. Adds the `project` result. | |
| `--max-drop` | Exit 1 when project coverage drops more than this many points (0-100). Needs `--base-report` or an index ingest at the base. | `coverage.max_drop` |
| `--path` | Path inside the repo. | cwd |
| `--format` | `table`, `json`, `markdown`, `github`. | `table` |

- REVSPEC: `base...head` (the PR view), `base..head`, or one commit. Pass it explicitly in CI. Omitted, the base comes from the CI target branch or the default branch.
- Risky files come first, with a "Risk" column. With an index, each uncovered range names a test to extend. Neither changes the verdict.
- `coverage.gates` entries add path-scoped gates. See [Path-scoped gates](../start/CI.md#path-scoped-gates) and `repowise coverage suggest-gates`.
- A new untested file must still be in the report. See [Coverage reports per language](../start/CI.md#coverage-reports-per-language).
- Percentages floor to one decimal (79.99% shows 79.9%). The gate uses the unrounded value.
- Report and base resolution, risk rules, `github` annotations and every JSON field: [Patch coverage check details](../architecture/test-intelligence.md#patch-coverage-check-details).

**File statuses.** Changed comment or blank lines count as neither covered nor uncovered.

| Status | Meaning | Counts toward the % |
|--------|---------|---------------------|
| `measured` | Named; some changed lines executable | Yes |
| `no_coverable_changes` | Named; no changed line executable | No |
| `not_in_report` | Measured extension, not named (e.g. new untested file) | No, listed "not in report", never 0% |
| `no_line_data` | Named without an executable-line set | No |

Changed tests and unmeasured file types (docs, config) are out of scope and only counted. Files matching `coverage.ignore` are counted as ignored.

**Exit codes.** `0` pass or nothing to judge (no threshold, no measurable lines, under tolerance). `1` a gate fails
(`--fail-under`, a non-informational path gate, `--fail-under-risky`, `--fail-under-branches`, `--max-drop`). `2` could
not run: no usable report, an unknown revision or missing merge-base (fetch full history in shallow CI clones), invalid
`coverage.*` config, or a gate whose data is missing (no branch data, no comparable base). Action, GitLab template and
recipes: [Repowise in CI](../start/CI.md).

#### `repowise coverage suggest-gates`

Propose path-scoped gates for `coverage.gates`.

```bash
repowise coverage suggest-gates --format json
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--path` | Path inside the repo. | cwd |
| `--format` | `yaml` (paste below `coverage:`) or `json`: `{"sources": [{"source", "detail", "gates": [{"name", "paths"}]}]}`. | `yaml` |

Gates come from CODEOWNERS (one per owner), top-level packages from `git ls-files`, and, when indexed, graph
communities, each labelled in a comment ([rules](../architecture/test-intelligence.md#patch-coverage-check-details)).
The first two need no index. It writes nothing and sets no `fail_under`. Repeated names get `-2`, so the output is
valid config as printed.

---

### `repowise evidence`

Ingest runtime evidence: profiles, benchmark results, test timings, query statistics or production files. Each
supported format is read as the tool wrote it, or as one [`repowise-evidence-v1`](../architecture/runtime-evidence.md#the-repowise-evidence-v1-document)
document per run. Formats: [profiles](../architecture/runtime-evidence.md#profiles-as-the-profiler-wrote-them),
[benchmark results](../architecture/runtime-evidence.md#benchmark-results-as-the-runner-wrote-them),
[test reports](../architecture/runtime-evidence.md#test-reports-as-the-runner-wrote-them),
[`pg_stat_statements`](../architecture/runtime-evidence.md#statement-statistics-from-pg_stat_statements) and
[production files](../architecture/runtime-evidence.md#production-files). Guide:
[RUNTIME_EVIDENCE.md](../layers/RUNTIME_EVIDENCE.md).

```bash
repowise evidence setup --format json    # what to run here, per unit, and how to ingest it
repowise evidence add prof.json --workload "cli build" --class entry_point --commit $(git rev-parse HEAD)
repowise evidence add stacks.txt --workload "api" --class load_test --value-kind cpu --commit $(git rev-parse HEAD)
repowise evidence add cpu.pprof --workload "go test ./pkg" --class unit_test --commit $(git rev-parse HEAD)
repowise evidence add bench.json --workload "pytest bench" --class benchmark --commit $(git rev-parse HEAD)
repowise evidence add parent.json worker-1.json worker-2.json --workload "build" --class entry_point --commit $(git rev-parse HEAD)
repowise evidence add target/surefire-reports --workload "maven tests" --class unit_test --commit $(git rev-parse HEAD)
repowise evidence add statements.csv --workload "prod db"   # psql --csv over pg_stat_statements: production
repowise evidence status --format json   # newest run of each workload
repowise evidence tests                  # groups of tests that make the suite slow, and the slowest tests
```

**`evidence add FILE...`**

| Flag | What it does | Default |
|------|--------------|---------|
| `--workload` | What ran, e.g. `cli build`. Required. | |
| `--command` | The command line that ran it, e.g. `black src`, so an entry point's verify line can rerun it under `perf measure`. One program and its arguments on one line (up to 1,000 characters), with no shell syntax outside quotes (single quotes may hold any). | the script a pyinstrument Speedscope file names, else none |
| `--class` | `unit_test`, `benchmark`, `entry_point` or `load_test`. Required, except for a test report (stored as `unit_test`) and a production file (which refuses a class). `production` is never passed by hand. | |
| `--commit` | The full SHA measured. Required when the file names no commit, except for a production file. | the file's `commit_sha` |
| `--checkout-root` | The checkout the run used. | the repository root |
| `--dirty` / `--clean` | Whether the tree had uncommitted changes when measured. | the file's `dirty`, else the working tree when the commit is HEAD |
| `--environment` | Where it ran, one word of up to 32 characters. | the OS and whether this is a CI job (`linux-ci`, `macos-local`, `windows-local`); `production` for a production file |
| `--input-format` | Force a reader: `repowise-evidence-v1`, `speedscope`, `pprof`, `cpuprofile`, `pstats`, `pytest-benchmark`, `google-benchmark`, `go-test-json`, `jest-json`, `go-bench`, `hyperfine`, `vitest-bench`, `criterion`, `benchmarkdotnet`, `junit`, `pg-stat-statements`, `micrometer-prometheus`, `jfr`, `collapsed`, `errors-export`, `sentry-issues`, `sentry-event`, `otlp-json`, or a format a plugin registers. | detected from the content |
| `--value-kind` | `cpu` or `wall`, the clock a profile sampled. Required when the file does not say (collapsed stacks, py-spy). | the profile's own |
| `--allow-partial` | Store the run even when over half its entries do not map. Flagged partial. | off |
| `--measured-at` | When the run was measured: ISO 8601 with its UTC offset, or `now`. | the time the file records, else unknown |
| `--window START/END` | The wall-clock window the run covers, two ISO 8601 times with UTC offsets (`2026-12-05T09:00:00Z/2026-12-05T09:02:00Z`). For a profile recorded during a production window. Refused when the file states its own window. Details: [`evidence add` flag details](../architecture/runtime-evidence.md#evidence-add-flag-details). | none |
| `--path` | Repo path. | cwd, or the workspace primary |
| `--format` | `table` or `json`. | `table` |

- Entries join to indexed functions by path and qualified name. Anything that does not join is skipped and counted by reason (`unknown_file`, `unknown_symbol`, `dirty_file`, ...). See [How entries join to code](../architecture/runtime-evidence.md#how-entries-join-to-code).
- A profile prints where the run's time went (repo code, waits, libraries) and the share of repo time skipped. A run that ranks no function says why. See [Where the time went](../architecture/runtime-evidence.md#where-the-time-went).
- Several FILE arguments, or a directory, are one run (a parent process and its workers, a JUnit report directory). Mixed formats or clocks are refused. See [Several profiles of one run](../architecture/runtime-evidence.md#several-profiles-of-one-run).
- Warnings flag a profile that missed child processes (`unprofiled_child_processes`) or ran an installed copy of the repo instead of the checkout (`installed_copy`).
- Evidence from another commit keeps that commit and joins only functions whose body is unchanged since. See [Another commit than the indexed one](../architecture/runtime-evidence.md#another-commit-than-the-indexed-one).
- Caps come from the [`evidence:` block](CONFIG.md#the-evidence-block).
- Exits `1` when nothing was stored (no index, an invalid or oversized file, nothing matched, over half unmapped without `--allow-partial`) and `2` on a usage error. With `--format json`, stdout is one document either way.

**`evidence status`** lists the newest run of each workload, its freshness against the indexed commit (`current`,
`stale` or `unknown`), where its time went and its counts. `--compare` adds what got slower against earlier runs at
other commits ([rules](../architecture/runtime-evidence.md#evidence-status)).

**`evidence tests`** reads stored test timings and names up to 3 groups of tests that make the suite slow, then the
slowest tests. Groups need the per-test coverage map ([rules](../architecture/runtime-evidence.md#evidence-tests)).
Timing orders work and never gates. `--limit` sets how many tests to list (default 20, 1 to 500).

**`evidence setup`** runs nothing. Per build unit it prints the test command with coverage, its prerequisites, the
report paths and the exact `ingest` line, then the runtime targets (entry points, benchmarks, the test suite), each
with a profiler command and its `evidence add` line, and `test_timings` for writing JUnit XML. `next_call` lists the
steps to run next, each with its `cwd`, and is `null` once nothing is left, so an agent can rerun `setup` after each
step. Before the repository is indexed, the steps are `repowise init --yes --no-prose` and `setup` again. Details:
[`evidence setup` and the steps it prints](../architecture/runtime-evidence.md#evidence-setup-and-the-steps-it-prints).
`repowise coverage setup` prints the coverage part only.

`evidence setup --write` also writes a CI workflow that runs each unit's tests with coverage and JUnit XML and keeps <!-- repowise-drift-ignore -->
the reports as artifacts: `.github/workflows/repowise-evidence.yml`, or `.gitlab/repowise-evidence.yml` when the
repository uses GitLab CI and no GitHub workflows. `--ci github|gitlab` picks one. A different file already at that
path is left alone, and a repository with no unit that has a test command gets no file. Both exit `1`.

`status`, `tests` and `setup` take `--path` and `--format`.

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
  that sets it). Top-level `next` is where setup goes next.
- `not_due`: the source has nothing new to read yet (for example the next Postgres window is not due).
- `busy`: another sync of the same source held it for 15 seconds, so this one skipped it. Syncs of one source never store the same window twice.
- Each source's cursor and last sync are saved under `.repowise/sources/`. Credentials are never saved.
- The built-in `forge` issue source (GitHub and GitLab issues) is always listed and runs once
  `REPOWISE_PLUGIN_FORGE_TOKEN` is set. See [the plugin reference](PLUGINS_REFERENCE.md#issues-from-github-and-gitlab).
- Exits non-zero only when `--source` names an unknown source or one that did not store. `not_due` and `busy` exit 0.
- `repowise update` runs the same sync for configured sources after its own work. A failing source prints one line and never fails the update.

### `repowise perf profile -- <command>`

Profile a command once, store what it measured, print the measured rows of that run, and save a `perf measure`
baseline of the same command, so a fix can be checked with `perf measure --against`. It runs only the command typed
after `--`. How it works: [`perf profile`](../architecture/runtime-evidence.md#perf-profile).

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
| `python script.py ...`, `python -m module ...`, a console script the repository declares (also behind `uv run`, `poetry run`, `pdm run`, `hatch run`, `pipenv run`), or a program on `PATH` whose shebang runs Python | pyinstrument in process | `wall` |
| Any other Python command (`pytest`, `python -c`, a Windows `.exe` launcher) | `py-spy record --subprocesses` | `cpu` |
| `go test ...` (one package) | `-cpuprofile` under `.repowise/` | `cpu` |
| `node ...` | `node --cpu-prof`, every process and worker merged into one run | `wall` |
| `bun [run] <script>` | `bun --cpu-prof` (`bun test` and package scripts are refused) | `wall` |
| `java ...` (a main class, `-jar`, `-m` or a source file) | async-profiler when `asprof` is on `PATH`, else JDK Flight Recorder | `cpu` |
| `cargo run`, `cargo test`, `cargo bench`, or a binary under `target/` (Linux) | Linux `perf record` | `cpu` |
| A C or C++ binary the checkout built (Linux) | gperftools `libprofiler.so`. Build with `-g -fno-omit-frame-pointer` | `cpu` |
| `dotnet <app>.dll ...` or `dotnet exec <app>.dll ...` | `dotnet-trace collect` | `wall` |

| Flag | What it does | Default |
|------|--------------|---------|
| `--class` | `entry_point`, `load_test`, `benchmark` or `unit_test`. Only an entry point or load test gets verdicts and leads a speed answer. | `unit_test` for test runners, `benchmark` for `go test -bench`, `cargo bench` and `pytest --benchmark-only`, else `entry_point` |
| `--workload` | The workload name. | the program and up to two subcommand words (`app build`, `go test ./pkg`) |
| `--profiler` | `pyinstrument` or `py-spy`, for a Python command. | by the command, as in the table |
| `--save NAME` | The baseline name. An existing baseline of that name is replaced. | `before` (or `before-<command>-<hash>` when `before` holds another command) |
| `--no-baseline` | Profile and store only. | off |
| `--runs` | Timed runs for the baseline, 4 to 1000. | `10` |
| `--timeout` | Seconds one run may take. The run's process tree is killed after it. | `600` |
| `--duration` | Stop the run after this many seconds, as Ctrl-C would, and store what it profiled (for a server you send requests to). Shorter than `--timeout`. Refused on Windows. | |
| `--check CMD` | A behaviour check run once before profiling. A failing one stops everything. Stored with the baseline, so `--against` reruns it. | |
| `--format` | `table` or `json`. | `table` |

- A missing profiler is named with its install line and nothing runs. Nothing is ever installed. On macOS py-spy needs `sudo`, or use `--profiler pyinstrument`.
- Refused before anything runs: no index (`repowise init --yes --no-prose`), not a git checkout, a quoted command holding a pipe, chain or redirect, `go test ./...`, profiler flags of your own, and launchers (`npm`, `npx`, `mvn`, `gradle`, `dotnet run`, `cargo build`, ...). The refusal says which command to profile instead.
- A server runs until Ctrl-C, SIGTERM or `--duration`. The run is stored as it stands, with no baseline, as a `load_test` unless `--class` says otherwise. A program still running at `--timeout` is killed and nothing is stored.
- The run must exit 0. A failed or timed-out run, or one that moved HEAD, stores nothing.
- A run too short to rank is sampled again and stored as one average run. A Python run that mostly waits on other threads or processes is re-recorded with py-spy across all of them. The notes say so.
- A Rust binary needs line tables: set `debug = "line-tables-only"` under `[profile.release]`, or `CARGO_PROFILE_RELEASE_DEBUG=line-tables-only` for the run and the baseline.
- After storing, it prints the run's rows as `repowise health` does (up to 5, then where the rest are) and times the baseline without the profiler. A baseline that would take over 15 minutes is not started, and the output gives its `perf measure --save` line.
- Exits `0` when stored, `1` when the profile was read and nothing was stored, `2` when nothing could run or the baseline could not be saved. JSON `status`: `profiled`, `not_stored`, or the refusal (`usage`, `no_index`, `unsupported`, `profiler_missing`, `command_failed`, `timed_out`, `profiler_failed`, `convert_failed`, `no_profile`, `head_moved`). It also carries `evidence`, `measured`, `baseline`, `next_call` and `notes`, and `install` when a profiler is missing.

### `repowise perf measure -- <command>`

Time a command and say whether a change made it faster or slower. It runs only the command typed after `--`, as
`distill` does. How it works: [`perf measure`](../architecture/runtime-evidence.md#perf-measure).

```bash
repowise perf measure --save base -- pytest tests/test_parse.py      # before the edit
repowise perf measure --against base -- pytest tests/test_parse.py   # after it
repowise perf measure --base-dir ../main-checkout -- python -m mypkg build
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--save NAME` | Run the command and store the runs as baseline `NAME` in `.repowise/perf/NAME.json`, with the commit and the machine. | |
| `--against NAME` | Run the same command again and compare with baseline `NAME` (two sessions, unpaired). A different command, or a baseline from other hardware, is refused. | |
| `--base-dir DIR` | Run paired rounds of `DIR` (base) and the current directory (head) in one session, each with an A/A control. The stronger mode. Put `DIR` beside the head (`../main`). | |
| `--runs` | Timed runs per side, 4 to 1000. With `--base-dir`, rounds. | `10` |
| `--warmup` | Untimed runs per side before the timed ones. | `1` |
| `--timeout` | Seconds one run may take. The run's whole process tree is killed after it. | `600` |
| `--check CMD` | A behaviour check (the tests covering the change) run once on each side before timing. `--save` stores it and `--against` reruns it. | |
| `--format` | `table` or `json`. | `table` |

- Pass exactly one of `--save`, `--against` and `--base-dir`.
- The verdict is `faster`, `slower`, `noise` or `too_cheap`, printed with the head/base ratio and its 95% interval. A change counts only when the whole interval clears the noise band this machine measured. `too_cheap` means a run is mostly process start-up, so use a larger workload.
- With `--check`, a head that fails the check twice gets `behaviour_changed` and is not timed. A base that fails is refused.
- `--base-dir` needs base and head side by side on one filesystem (`/work/base` and `/work/head`). Placed apart, the verdict is `noise` and the output says where to put the base.
- An unpaired `noise` with a wide band prints a hint pointing to `--base-dir`.
- CPU time (children included) is shown beside wall time. The verdict is on wall time.
- Every run must exit 0. A failing or timed-out run stops the measurement.
- Exits `0` when saved, faster, noise or too cheap, `1` when slower or behaviour changed, `2` when nothing could be measured. With `--format json`, stdout is one document: `mode`, `verdict`, `paired`, `base`, `control`, `head`, `ratio`, `threshold`, `too_cheap`, `cpu`, `command`, `baseline`, `machine` and more. An error is `{"error", "message"}`.
- Wall time is noisy evidence. The exit code is for an agent to branch on, so do not gate CI on it.
- `--base-dir` must name another checkout. An editable install can load one checkout's code for both sides, so run each side with its own environment when that applies.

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
| `--save NAME` | Store the newest benchmark run of each workload as `.repowise/perf/exact/NAME.json`, beside any `perf measure` baseline of the same name. | |
| `--against NAME` | Compare the newest benchmark run of each workload with baseline `NAME`. | |
| `--workload` | Only this workload. With `--save`, the baseline's other workloads are kept. | every workload |
| `--path` | Repo path. | cwd / workspace primary |
| `--format` | `table` or `json`. | `table` |

- Pass exactly one of `--save` and `--against`.
- A benchmark regresses when it allocates more per operation than in the baseline. Time per operation is never compared.
- A workload not ingested again since the save is `not_rerun`, one with no stored run is `missing`, and a benchmark the run now lacks is listed under `dropped`. None of these is judged.
- Exits `0` when saved or when nothing grew, `1` when a benchmark allocates more, `2` when nothing could be judged or on a usage error. JSON: `verdict` (`passed` or `regressed`), `metrics`, `compared`, `regressed`, `improved`, `not_rerun`, `missing`, `dropped`, `baseline`. An error is `{"error", "message"}`.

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
  critical component with no active declared owner or bus factor 1, an owner with no recent changes, and a catalog entry
  claiming no files. An owner with no identity in indexed history is unknown, never inactive. Individuals are counted, never named.

---

### `repowise packages`

Find third-party package imports, and export or join package data. See [PACKAGE_USAGE.md](PACKAGE_USAGE.md).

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
| `--format` | all | `text` or `json`. `export`: `cyclonedx`. `vulns`: also `sarif`. | `text`; `export`: `cyclonedx` |
| `--output` / `-o` | `export` | Output file. | stdout |
| `--tier` | `vulns` | `package_called` or `imported` (with `unknown`): list only advisories at this tier or stronger. | all |
| `--fail-on` | `vulns` | `package_called`, `imported` (with `unknown`) or `never`: exit 1 when an advisory sits at this tier or stronger. | `package_called` |

- **`where NAME`** (name or `ecosystem:name`): importing files with import line, component, owner teams and reachability.
- **`export`**: declared packages and import sites as CycloneDX 1.6 JSON. Not an SBOM.
- **`import FILE`**: joins your Syft, SPDX, CycloneDX or OSV JSON to usage and stores it as the repository's advisory data. Fetches nothing.
- **`vulns`**: each stored advisory with its tier (`package_called`, `imported`, `unknown`, see [package advisories](PACKAGE_USAGE.md#advisories-and-tiers)) and the sites behind it. Exits 2 when no document was imported.
- **`check TARGET`** (`[ecosystem:]name[@version]`): whether the stored document lists an advisory for that package and version (`ok`, `has_advisories`, `unknown_no_source`), and where the repository uses it. Exits 1 on `has_advisories`.

---

### `repowise changes`

List, show and export merged changes read from git at each index and update, and say what changed in a window.

```bash
repowise changes list --needs-attention
repowise changes show pr-123 --format in-toto
repowise changes brief --window 30d --depth technical
```

A change is one first-parent commit, identified by its Perforce changelist (from a git-p4 or p4-fusion mirror), PR or
MR number, Gerrit `Change-Id`, or sha, in that order.

| Flag | Subcommand | What it does | Default |
|------|-----|--------------|---------|
| `REF` | `show` | Id (`pr-123`), a changelist number (`12345`) or any sha the change landed. | |
| `--path` | all | Repo path. | cwd |
| `--category` | `list` | Category (feature, fix, ...). | |
| `--shape` | `list` | `merge`, `squash` or `commit`. | |
| `--grep` | `list` | Substring of title, id or a file path. | |
| `--needs-attention` | `list` | Changes whose kept checklist flags an item. Changes never opened or exported have no checklist and are skipped. | off |
| `--limit` / `--offset` | `list` | Page size / skip. | `30` / `0` |
| `--since` / `--until` | `export` | Merged on or after / before (UTC, `--until` exclusive). | |
| `--window` | `brief` | `7d` or `30d` back from the newest change. | `7d` |
| `--since` | `brief` | Changes merged since this time (UTC); overrides `--window`. | |
| `--depth` | `brief` | `plain` or `technical`: who the model's prose is for. | `plain` |
| `--format` | all | `table` or `json`. `show` adds `in-toto` (Statement v1). `export` is `json` (JSON Lines) or `csv`. | `table`; `export`: `json` |
| `--evidence` / `--no-evidence` | `show` | Print the checklist. | on |
| `--refresh` | `show`, `export` | Rebuild checklists. | off |

**Evidence checklist**: components touched, declared owners, suggested reviewers, reaching tests, contracts, consumers
in other repos, decisions crossed, health delta, AI provenance, diff size rank, and `outcomes` (later reverts or fixes
naming the change, and fix commits on its files within `changes.outcome_fix_days`, default 30). Items carry a status
(`ok`, `attention`, `unknown`) and basis. The checklist is built on first read and kept.

---

### `repowise suspects`

Rank changes merged in a window against a symptom: where to start reading.

```bash
repowise suspects --symptom "TypeError in checkout" --trace trace.txt
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--symptom` | Issue text or error message. The first 20,000 characters are read. | |
| `--files` | A file involved. Repeatable, up to 50. | |
| `--trace` | Stack trace file. | |
| `--since` | Merged on or after (UTC). | 14 days before `--until` |
| `--until` | Merged before (UTC), when the symptom was seen. | now |
| `--limit` | Changes ranked. | `10` |
| `--path` | Repo path. | cwd |
| `--format` | `table` or `json`. | `table` |

- Rows list the signals that fired (text match, import distance, co-change, recency, trace hits) with evidence. Order is where to read first, never a cause. `git bisect run` confirms one.
- An unlisted change is not cleared, so widen `--since` when nothing fits. See [CHANGES.md](../layers/CHANGES.md#suspects).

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

- Policies see components touched, tags and provenance, and with an index also reaching tests, decisions crossed and bus factor.
- Gate rules run `security check`, `coverage check` or `doc-drift --check` exactly as they run alone.
- Exit `0` when no `fail` rule fired, `1` when one did, `2` for an invalid policy or an unevaluable `fail` gate.
- **OPA.** `evidence` in `--format json` output works as OPA `input`: `opa eval --input check.json --data policy.rego 'data.repowise.deny'` runs Rego over `input.evidence.items`.

---

### `repowise ci-summary DIR`

Combine the gates a CI job ran into one verdict table, appended to the GitHub job summary, and print the combined
verdict (`pass`, `warn` or `fail`).

```bash
repowise ci-summary DIR --gate NAME=EXIT_CODE... [--comment-file FILE] [--previous FILE] [--comment-key KEY]
                      [--gitlab-note] [--azure-thread] [--bitbucket-comment]
```

- Each gate run with `--format github` or `--format markdown` while `REPOWISE_GATE_SUMMARY_DIR` names `DIR` leaves its result there. Each `--gate NAME=EXIT_CODE` reconciles one with its exit code. A gate that left nothing reads as could not evaluate.
- `--comment-file` writes a pull-request comment that lists each gate's findings. `--previous` (the comment it replaces) adds how many were resolved since. `--comment-key` keeps one comment per working directory.
- `--gitlab-note` posts that comment as one merge-request note, edited in place by later pipelines. It needs `REPOWISE_GITLAB_TOKEN`, `CI_API_V4_URL`, `CI_PROJECT_ID` and `CI_MERGE_REQUEST_IID`, and outside a merge request pipeline it posts nothing and says so on stderr.
- `--azure-thread` posts that comment as one Azure Repos pull-request thread, edited in place by later runs. It needs `REPOWISE_AZURE_TOKEN` or `SYSTEM_ACCESSTOKEN`, and reads the pull request from `SYSTEM_COLLECTIONURI`, `SYSTEM_TEAMPROJECT`, `BUILD_REPOSITORY_ID` and `SYSTEM_PULLREQUEST_PULLREQUESTID`. Outside an Azure Repos pull-request build it posts nothing and says so on stderr.
- `--bitbucket-comment` posts that comment as one Bitbucket pull-request comment, edited in place by later builds. It needs `REPOWISE_BITBUCKET_TOKEN` (and `REPOWISE_BITBUCKET_USER` for an account token). On Bitbucket Cloud it reads `BITBUCKET_PR_ID` and `BITBUCKET_REPO_FULL_NAME`. On Data Center it reads the pull request's address from `REPOWISE_BITBUCKET_PR_URL`, else Jenkins' `CHANGE_URL`. Without a pull request it posts nothing and says so on stderr.
- Posting never changes the exit code or the printed verdict. A refused token or an unreachable host is reported on stderr.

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
`contract_added`, `contract_broken` (workspace only), `decision_stale`, `dead_code_growth`, `test_reach_drop`,
`security_finding_introduced`, `health_regression`, `new_error_group`.

| Kind | Fires when | Evidence |
|------|------------|----------|
| `security_finding_introduced` | A high-severity security finding appears in the working tree. | Finding kind, severity, file and line, never the matched text. |
| `health_regression` | A production file drops a band into Needs work or At risk (`events.health_regression_band` sets the mildest band that fires), or gains a high or critical finding that the default fix queue keeps. History-only markers never fire. | File, bands and scores, or the finding's id, marker and function. |
| `new_error_group` | `evidence add` stores a production error group the workload never had before (the alert rule). | Function, route, counts, workload and environment, never the message, users or request. |

- Each `init` and `update` snapshots every component and the repository's high findings. What moved since the previous run becomes an event. An analyzer or scanner upgrade starts a fresh baseline.
- A finding in a file that git reports as renamed between the two runs is not a new one, and the file's score is compared with the one at its old path.
- Test, generated and vendored code never fires `health_regression`. Security findings there are already rated low unless they are a real provider key.
- `repowise check` and the CI gates record no events: they run without an index or a database, and the CI run reports their verdict.
- Stored as CloudEvents JSON lines in `.repowise/events.jsonl`. The web UI shows them on the Commits page. `GET /api/repos/{id}/events` adds `snapshot_runs`, `empty_reason` (`baseline_only`, `nothing_moved`, `no_match`) and `empty_note`.

**Config**: `events:` in `.repowise/config.yaml`.

| Key | What it sets | Default |
|-----|--------------|---------|
| `enabled` | On or off. | |
| `retention_days` | Days kept. | `365` |
| `compact_after_days` | Age after which runs keep one per week. | `30` |
| `kinds` | Per-kind switches. | |
| `sinks` | `jsonl`, or `stdout` for CI. | `jsonl` |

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

- Items keep OpenSSF Scorecard keys (`name`, `score` 0 to 10 or -1 inconclusive, `reason`, `details`, `documentation`) plus `method` and `basis` (`measured`, `inferred`, `declared`, `unresolved`, `gated`). Missing or held-back evidence scores -1, never low.
- Owners are counted, never ranked or named. Local paths are removed.
- JSON is canonical (`schema_version: 1`). HTML is one offline file with no scripts.

| Section | Measures | Basis |
|---|---|---|
| `components` | NLOC-weighted health, catalog facts, `components ownership` findings | `measured`; `gated` where language health is held back |
| `inventory` | Owner teams, languages, entry points, imported packages ([package usage](PACKAGE_USAGE.md)) | `measured`; owners `declared` |
| `hotspots` | High recent churn files | `measured` |
| `bus-factor` | Fewest primary owners holding over half of owned files | `measured`; `inferred` under five owned files |
| `dead-code` | Open findings by tier | `inferred`; `gated` for held-back languages |
| `test-reach` | Ingested line coverage and test-reached production files | `measured`, `inferred` |
| `contracts` | Provided contracts and other-repo consumers | `measured` |
| `decisions` | Accepted governing decisions, and stale ones | `declared` |
| `outcomes` | Changes later reverted or named as a fix's cause (omitted when none) | `declared` |
| `provenance` | Commits in the last 90 indexed days with a known source | `measured`, `declared`; `unresolved` with no markers |
| `trend` | Moves since a snapshot 90+ days older, by `events` rules | `measured` |

Plugins can add sections and renderers ([`report-section`](PLUGINS_REFERENCE.md)).

**`repowise report inventory [PATH]`** renders `inventory` alone, for software inventory review (PCI DSS 6.3.2). Same
flags as `assessment` minus `--sections`.

**`repowise report changes [PATH]`**: change-management audit evidence (SOC 2 CC8.1, ISO 27001 A.8.32, PCI DSS 6.5).

| Flag | What it does | Default |
|------|--------------|---------|
| `--since` | Merged on or after (UTC). `all` for every change. | 90 days before newest indexed commit (or `--until`, when earlier) |
| `--until` | Merged before (UTC). | |
| `--format`, `--out`, `--workspace` / `--no-workspace` / `--repo` | As `assessment`. | |
| `--refresh` | Rebuild every checklist in the period. | off |
| `--no-build` | Use kept checklists only. The rest count as unknown. | off |

Per change it lists components and owning teams, the review record, reaching tests, the policy verdict, provenance and
later reverts. A summary and a method appendix state the window. Missing checklists are built first, after stderr says
how many and how long.

**`repowise report repo [PATH]`** (alias `repowise report first-look`, and bare `repowise report`): the repo report `init`
writes after the first index. What Repowise found, most urgent first, each item with its path and line, a link into the
app and a "Fix with your agent" prompt, plus its status from [`repowise mark`](#repowise-mark-id-status), what is new and
what was resolved since the first look.

| Flag | What it does | Default |
|------|--------------|---------|
| `--format` | `html` (written to `.repowise/reports/repo-report.html` and opened), `md` (the top section, reads on its own), or `json` (for agents). Markdown and JSON carry no prompt. | `html` |
| `--out` | Output file. | stdout for `md` and `json` |
| `--since-last` | What was fixed, changed or found new since the report was written. | off |
| `--prompt` | Print the whole-report agent prompt: the open items each section shows, with their ids, places and one-line text, how many more are open, and the `repowise mark` commands. Standing conditions (bus factor) stay out. | off |
| `--llm` | Write a new report at HEAD whose prose one model call writes. Prints the cost first and asks. | off |
| `--yes`, `-y` | With `--llm`, skip the cost question. | off |

```bash
repowise report --format json && repowise mark fl_3a91c0d2e4f1 done --json
```

- JSON items (`sections[].items[]`) carry `id`, `section`, `rule`, `status` (`open`, `done`, `acknowledged`, `false_positive`, `snoozed`), `status_reason`, `status_until`, `change` (`new`, `changed`, `resolved` or null), `locations`, `effort` and `confidence`. `baseline.resolved[]` lists items the index no longer finds.
- Sections, in order: Security, Performance, Code health, Tests and coverage, Dead code, Docs, Decisions, Repo hygiene, Ownership. Each shows 12 items (Decisions 5), then a count of the rest. "Do these first" follows Do next's order (`repowise next`), at most one open item per section and per file. Code health lists the files bug fixes keep landing in, then Fix first, then the lowest-scoring files, and a row that names a function shows that function's CCN and lines.
- A secret shows its place only, never its value. Links point into the app while `repowise serve` runs.
- `init` writes it once (`report.first_look.enabled`). With a provider and prose on, one model call writes its prose (`report.first_look.llm`, `report.first_look.model`), priced in the plan. Model text is checked against the facts.

---

### `repowise report estate [PATH]`

The written Workspace report: one document for a whole workspace, read from what `repowise update --workspace` stored. Nothing is extracted again.

```bash
repowise report estate --format html --out estate.html
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--sections`, `--format`, `--out` | As `assessment`. | all, `markdown`, stdout |

| Section | Holds | Basis |
|---|---|---|
| `estate-summary` | Repos configured, indexed and in the graph, services, and the graph's evidence state | `measured`; services `inferred` |
| `estate-map` | Service dependency edges by kind, architecture score, propagation cost, core, cycles, roles | `inferred` |
| `estate-contracts` | Providers, consumers and links by type and repo pair, and consumers that matched no provider | `measured` |
| `estate-health` | Per repo: average file health, churn hotspots and bug magnets with their top files | `measured` |
| `estate-seams` | Service pairs ranked by link confidence, reach and unexplained co-change (a fixed heuristic, not a calibrated risk) | `inferred` |
| `estate-start` | Services ranked by how many others a change reaches, and central files with the least documentation | `inferred` |

A section reads `unresolved` when its evidence is insufficient.

Outside a workspace it exits 1. A member with no index, an index from an older repowise, or an unreadable index is
listed as such. The local server returns the same document at `GET /api/workspace/estate`. The web UI's **Workspace
report** page is a shorter one, to read at a glance and pass on: health, the last seven days and what to do next.

---

### `repowise distill <command>`

Run a command and print a compact, reversible rendering of its output. Guide: [DISTILL.md](../agent/DISTILL.md).

```bash
repowise distill pytest -x
repowise distill git status
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--source` | Hidden ledger label. The rewrite hook sets `hook-bash` / `hook-powershell`. On Windows, `hook-bash` runs POSIX syntax in a POSIX shell. | `cli` |

- Drops noise (pass parades, progress spam, boilerplate). Errors, failures, summaries and the exit code survive.
- Dropped content goes to `.repowise/omissions/` behind an inline `[repowise#<ref>: ...]` marker. Any filter problem prints the raw output.
- Honors `distill:` in `.repowise/config.yaml`.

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
| `--since` | Include events at or after this ISO date or timestamp. Dates start at local midnight. A timestamp without an offset uses local time. | |
| `--model` | Prices `--missed` estimates only. | latest agent session model, else `claude-sonnet-4-6` |
| `--missed` | Distillable-looking commands that were not rewritten. | off |
| `--missed-days` | `--missed` window. | `7.0` |
| `--format` | `table` or `json`. | `table` |

- Covers `repowise distill`, tool-result hooks and MCP calls, from the same ledger as the dashboard.
- The total has two parts: *measured* savings (known before and after) and *inferred* savings (exploration replaced). Each event is priced at its recorded rate. See [savings-accounting.md](../architecture/savings-accounting.md).

---

### `repowise savings sync [PATH]`

Record savings agents were shown but the ledger never banked.

```bash
repowise savings sync --dry-run
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--dry-run` | Report, write nothing. | off |
| `--budget` | Seconds of transcript reading. Raise it for a big backlog. | `20.0` |
| `--format` | `table` or `json`. | `table` |

It reads only transcript text appended since the last run. A non-zero `deferred` means the budget ran out, so run it again.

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

A fumble is the same base command run twice in a row, the first failing and a later variant succeeding (wrong tool, path, unknown flag, missing argument). Local and report-only by default.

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
| `--output` / `-o` | Output directory. For `structurizr`, a `.dsl` path names the file. | `.repowise/export` |
| `--full` | JSON: add decisions, dead code, hotspots, provenance. | off |
| `--standalone` | `structurizr`: full workspace with default views (renders alone), not a fragment. | off |
| `--components` | `structurizr`: component level, one box per directory. | off |
| `--no-externals` | `structurizr`: omit third-party dependencies. | externals included |
| `--force` | `structurizr`: overwrite a file Repowise did not write (`--standalone` writes `workspace.dsl`). | off |

`structurizr` writes one file (`repowise-model.dsl` by default). See [Structurizr DSL export](../architecture/structurizr-export.md).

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
| `--index` / `--no-index` | Run the index pipeline. `--no-index` only registers. | on |
| `--docs` / `--no-docs` | Model writes docs / index only. Ignored with `--no-index`. | docs built from code, no model calls |
| `--provider` / `--model` | Override (`--provider` also means model docs). | primary repo's |
| `--concurrency` | Max concurrent LLM calls. | `10` |
| `--save-key` / `--no-save-key` | Save this run's provider key to the repo's git-ignored `.repowise/.env`, so its MCP server can answer. As in `init`. | on |
| `--verbose`, `-v` | Debug logs. | off |

- Provider, model and embedder inherit from the primary repo's `.repowise/config.yaml`. So do excludes, the commit limit and `follow_renames`, unless the added repo's own config sets them.
- To make it the default: [`repowise workspace set-default`](#repowise-workspace-set-default-alias).
- With `--no-index`, a repo outside the workspace folder is skipped until you run `repowise init <path>` ([why](../scale/WORKSPACES.md#repos-outside-the-workspace-folder)).

### `repowise workspace remove <alias>`

Remove a repo from the workspace. Its files stay.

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
| `--exclude` | Skip paths matching this glob, matched like `.gitignore`: `*` stays within one directory, `**` crosses directories, and a slash at the start or in the middle (e.g. `'/legacy'`, `'test-repos/*'`) ties the pattern to the workspace root. A trailing slash only means "directory": `legacy` and `legacy/` both match at any depth. **Changed:** before, `--exclude legacy` skipped only the top-level `legacy`; it now also skips nested repos of that name such as `svc/legacy`. Write `/legacy` to keep the old, top-level-only scope. Repeatable. | |
| `--verbose`, `-v` | Debug logs. | off |

### `repowise workspace update`

The same command as `repowise update --workspace`, with the same flags. It updates the stale repos and scores again a repo that `coverage add` gave new coverage, then re-runs the cross-repo analysis when a repo changed or the `contracts:` or `conformance:` settings did.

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

An alias the workspace does not have exits 1.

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

Architecture-complexity metrics over the system graph. Run `repowise update --workspace` first.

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

An alias the workspace does not have, in a changed file or `--target-repo`, exits 1.

Each consumer call site is measured, inferred, none or unresolved. See [Cross-repo test impact](../scale/WORKSPACES.md#cross-repo-test-impact).

## Auto-Sync Commands

All sync methods (hooks, file watcher, webhooks, polling): [Auto-Sync](../scale/AUTO_SYNC.md). `hook install`, `status`
and `uninstall` take an optional `PATH` plus `--workspace`/`-w` (every workspace repo) or `--no-workspace` (single
repo). The default is auto-detect.

### `repowise hook install`

Install the `post-commit`, `post-merge` and `post-rewrite` hooks that run `repowise update` in the background after a commit, pull, merge or rebase. A repo that has only the `post-commit` hook gains the other two.

```bash
repowise hook install --workspace --security
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--security` | Add a marked pre-commit block running `repowise security check --staged`: exit 1 (finding at `high`+) blocks, exit 2 or no `repowise` passes. Skip once: `git commit --no-verify`. | off |

### `repowise hook status`

Report whether the sync hooks and `--security` block are installed. A `post-commit` hook without its `post-merge` and `post-rewrite` siblings reports `installed` and names the missing ones, and `repowise doctor` warns on it.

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

Notices that ask nothing show `n/a`, not a rate.

### `repowise hook backfill`

Replay Claude Code transcripts into the ledger so `hook stats` has older history. Local and safe to re-run. Usually
one-time, since `repowise update` classifies recent sessions.

```bash
repowise hook backfill --days 30
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--all-projects` | Include this repo's worktrees. | this checkout |
| `--days` | Transcripts modified in the last N days. | all |
| `--reset` | Clear hook-surface rows (never decisions) first. | off |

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
- `uninstall` removes the global entries and the AGENTS.md awareness section. Repo config stays. Posture (`permission:
  ask | allow`, per-family overrides): `distill.commands` in `.repowise/config.yaml`, see
  [DISTILL.md](../agent/DISTILL.md#configuration).
- **Codex** (`~/.codex` exists): also writes `~/.codex/hooks.json` (Codex 0.137 or later, since older versions cannot apply a rewrite) and a hook-free "Output Distillation"
  section in `AGENTS.md`. Codex cannot approve a rewrite, so only `allow` families rewrite and `ask` passes through.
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

- No hook to install. `init`'s PostToolUse hook carries all three, and these commands set the switch in `.repowise/config.yaml` (`init` sets it from `--distill-hook`).
- `uninstall` returns whole results, with nothing added. `status` says on/off and, when off, points to `repowise saved`. With no `.repowise/` it asks for `repowise init`.

### `repowise hook health-gate install|uninstall|status`

Opt-in, off by default: Claude Code's `git commit` and `git push` in this repo run
[`repowise health check`](#repowise-health-check-revspec) first and are denied when the gate fails (exit 1). Optional
`PATH`, `-w`/`--no-workspace`.

- `install` sets `hooks.health_gate: true` in `.repowise/config.yaml` and adds a PreToolUse entry to the repo's
  `.claude/settings.local.json`. `uninstall` (and `hook uninstall`) removes both. `init` and `upgrade` never write either.
- A commit is checked on the staged change (including `-a` and a `git add` earlier in the same command), a push on
  `@{u}...HEAD`, else the default branch's merge-base. `--amend`, pathspecs, merges in progress, other branches, tags
  and `--delete` pass unchecked, as does anything that keeps the check from finishing within 20 s.


## Utility Commands

### `repowise mcp [PATH]`

Start the MCP server. Without `PATH`, it walks up from cwd to the nearest `.repowise` repo (so Codex config can use `args = ["mcp"]` with `cwd` at the repo root).

```bash
repowise mcp --transport sse --port 7338
repowise mcp --tools "+get_dependency_path,-get_dead_code"
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--transport` | `stdio` (editors), `streamable-http` (HTTP clients), or `sse` (legacy). | `stdio` |
| `--port` | HTTP/SSE port. | `7338` |
| `--host` | HTTP/SSE bind. `0.0.0.0` without `REPOWISE_API_KEY` warns, and requests from other machines are refused with `403`. | `REPOWISE_HOST`, else `127.0.0.1` |
| `--tools` | A profile (`core`, `lean`, `standard`, `all`) optionally followed by `+name`/`-name`. `+`/`-` alone adjust the client's default, and a comma list is an allowlist. Overrides config. | `mcp.tools`, else `standard` on Claude Code and `core` on other clients |
| `--all` | Every tool, including opt-in and workspace. | off |
| `--no-workspace` | Nested repo ignores the enclosing workspace's default. | auto-detect |

Tool list: [MCP Tools](../agent/MCP_TOOLS.md).

### `repowise generate-claude-md [PATH]`

Generate `CLAUDE.md`. `init` writes it and `update` keeps an existing one current (it never creates one). Text above the Repowise markers is kept, and the part between them updates from the index.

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

`repowise init --codex` writes a managed `AGENTS.md`. `repowise update` refreshes an existing Repowise section and creates the file only with `--agents`. Text outside the markers is kept.

### `repowise agents`

Wire agents after `init`: Claude Code, Codex, VS Code, Cursor, OpenCode, Hermes, GitHub Copilot CLI, Kiro, Windsurf,
and any host via `print-config`. With no subcommand, it lists each agent for the cwd repo: tier, installed or not, and every wiring.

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
| `--format` | Listing and `add`/`remove`/`refresh`: `table` or `json` (writes list every file and outcome). | `table` |
| `--target` | `add`/`remove`: comma-separated ids or `auto`/`all`/`none`. Required for `remove`. | `add`: prompts, installed pre-ticked |
| `--scope` | `add`/`remove`/`refresh`: `project` (repo), `user` (machine), `both`. | `both` |
| `--yes` / `-y` | `add`: never prompt. | off |
| `--hosted` | `add`: write the hosted server for this repo instead of the local one. `--scope` is ignored. | off |
| `--repo` | `add --hosted`: `owner/name` on repowise.dev. | the GitHub `origin` |
| `--tools` | `add`: which MCP tools the local server lists, saved as this repo's `mcp.tools` (see [MCP Tools](../agent/MCP_TOOLS.md#configuring-the-tool-surface)). JSON reports each agent's `tool_surface`. | `standard` on Claude Code, `core` on other clients |
| `print-config --scope` | `project` or `user` snippet. | `project` |
| `print-config --format` | `table`: bare paste-ready snippet. `json`: with target, scope, repo, docs URL. | `table` |

- `add` ends as `init` does: `Restart <agents>` for each agent whose config changed, then the first question to ask, the one a single-repo `init` asks (JSON `restart_hosts`, `first_prompt`).
- `refresh` only repoints wired agents (after an upgrade or a repo move) and never adds, so `repowise doctor --repair` calls it.
- `print-config` prints the MCP entry and writes nothing, for hosts like Cline, Zed and Gemini CLI.

**`agents add --hosted`** writes `https://api.repowise.dev/mcp/<owner>/<name>` as a remote entry: a URL only, no
key, signed in with OAuth the first time the client connects. `--target=auto` (or no `--target`) picks the clients
that look installed. The server is named `repowise`, or `repowise-hosted` when a local `repowise` server is already
configured. A local entry is never overwritten.

| Client | Where the entry goes | Shape | Then a person |
|--------|----------------------|-------|---------------|
| Claude Code | `~/.claude.json`, this repo's local scope (as `claude mcp add` writes it) | `type: http`, `url` | restarts, runs `/mcp`, authenticates |
| Cursor | `.cursor/mcp.json` | `url` | clicks "Needs login" in Settings > MCP |
| VS Code | `.vscode/mcp.json` | `type: http`, `url` | clicks Start above the server |
| Codex CLI | `.codex/config.toml` | `[mcp_servers.<name>] url` | runs `codex mcp login <name>` |
| OpenCode | `opencode.json` | `type: remote`, `url` | runs `opencode mcp auth <name>` |
| Windsurf | `~/.codeium/windsurf/mcp_config.json` | `serverUrl` | approves it in Cascade's MCP servers |

Hermes, GitHub Copilot CLI and Kiro are reported as skipped, with the URL to add by hand. `init` never converts a
remote `repowise` entry it finds. It suggests renaming it `repowise-hosted` so the local server can take the name.

Support matrix: [Agent integrations](../agent/INTEGRATIONS.md).

### `repowise reindex [PATH]`

Re-embed all wiki pages into `.repowise/vectors`, with embedding calls only, no LLM. A full run with a real embedder marks semantic search available again. It is also the fix when an older vector store cannot be converted.

```bash
repowise reindex --embedder gemini --batch-size 50
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--embedder` | `gemini`, `openai`, `openrouter`, `ollama`, `fastembed`, `edenai`, `litellm`, `mock`, `auto`. | `auto` |
| `--batch-size` | Batch size. | `32` |

### `repowise doctor [PATH]`

Check the install, the index and every agent's wiring: the git repo and `.repowise/`, settings, the database and its
sync with the vector and full-text stores, providers, the post-commit and agent hooks, the Claude Code MCP server
(started once unless `--quick`, and again when `--repair` moved its entry) and each agent's MCP entry. A `fail` exits 1. A `warn` does not. After `--repair`, doctor checks again, shows the rows that changed or still fail, and exits by that result.

```bash
repowise doctor --workspace --repair
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--repair` | Reset `config.yaml` values repowise cannot use, bring an index behind HEAD up to date, rebuild full-text search, re-embed missing pages, sync workspace drift, drop dead workspace entries. | off |
| `--workspace` / `-w`, `--no-workspace` | Workspace table (dir exists, git repo, state and config drift) then per-repo checks / single repo. | auto-detect |
| `--format` | `table` or `json`. | `table` |
| `--quick` | Skip the slow checks: starting the MCP server (`mcp-responds`) and reconciling the vector and full-text stores (`vector-store-sync`, `fts-index-sync`, `coordinator-drift`). Not with `--repair`. | off |

- **`--format json`** prints `{"ok": bool, "checks": [...]}`. Each check has a stable `id` (such as `post-commit-hook`), a `name`, a `level` (`ok`, `warn` or `fail`), `ok`, a `detail` and a `fix` (the command that resolves it, or `null`). Match on `id`. With `--workspace`, `name` starts with the repo's alias.
- **Settings** (`settings`, or one `setting-<key>` row per finding): an unusable value fails with the fix (`repowise config reset <key>` or `repowise config set <key> <value>`), an unknown key warns with the closest real one, and a retired key is safe to remove (`--repair` removes it). `--repair` never touches the environment, `decisions.*` or the provider selection.
- **Index data** (`index-data`) warns when the index is incomplete or the next update would redo stored work, with one fix: `repowise init`, `repowise update`, or `repowise update --index-only`.
- **Index freshness** (`index-freshness`) warns with `repowise update` when HEAD has moved on or the indexed commit left the history. `--repair` runs `repowise update --index-only` for it, before it compares the search stores, and exits 1 if that update does not finish or another run holds the index and it stays behind. It calls no model and no paid embedder: with a paid embedder the pages wait for the next `repowise update`. **Update lock** (`update-lock`) appears when an update has held the lock for over 30 minutes. **Unfinished update** (`unfinished-update`) warns when an update could not store everything or is on hold, with the command to run.
- **Stale pages** (`stale-pages`) warns with the count and the command that rewrites them. An update leaves some pages stale by design, so this is never a failure.
- **Evidence** (`coverage-evidence`, `runtime-evidence`) reports what is stored and whether it is `current` or `stale`. It never warns, and its fix is `repowise coverage setup` or `repowise evidence setup`.
- **Plugins** (`plugin-<id>`) gives one row per first-party plugin the repo gives a reason for or has installed, with its state and next command. Only an installed plugin that did not load warns.
- **Vector store** fails when `.repowise/vectors` won't open, and for an index whose vectors are only in an old `.repowise/lancedb` folder (fix `repowise reindex`). `--repair` removes that folder once it is replaced. It never re-embeds with a paid embedder.
- **wiki.db free space** (`wiki-db-free-space`) warns when over a quarter of `.repowise/wiki.db` is free pages and gives the `VACUUM` to run. Doctor never runs it, since it rewrites the whole file and blocks other writers.
- **CLI version** compares with PyPI and gives the upgrade command (`uv tool upgrade repowise`, `pipx upgrade repowise`, `python -m pip install -U repowise`). It warns when `repowise` is not on `PATH`, with the fix (`uv tool update-shell`, `pipx ensurepath`, or add the scripts directory). After upgrading, restart every MCP client.
- **Agent calls** (`agent-calls`) warns until an agent has called this index, with `repowise agents add` or the agent to restart.
- **Agents** (`agent-<id>`) checks each agent and whether each repowise MCP entry it loads can start. A missing command warns with the fix (`repowise agents refresh` for a moved path). Nothing is launched.
- **Distill** validates the `distill:` block and shows the omission store size.
- The table ends on `Next: repowise next`.

### `repowise grammars fetch DIR`

Download the COBOL, Apex, Perl, Tcl, SOQL and SOSL grammars into `DIR`, printing each with its cache state. Exits 1
if any fails. Copy `DIR` to the offline machine and set `REPOWISE_GRAMMAR_DIR` to it. Only a platform with no
`repowise-grammars` wheel needs this: everywhere else the wheel ships these grammars.

```bash
repowise grammars fetch ./grammars
```

### `repowise offline bundle DIR`

Stage everything an air-gapped machine needs into `DIR`: the grammars that download on first use, the fastembed
model (when the `local-embed` extra is installed, or with `--embed-model NAME`), and the web UI for this version (with
its version in `web/VERSION`).
`--wheels` adds a wheelhouse from `pip download` (`--extras`, `--platform`, `--python-version`), which reads
`PIP_INDEX_URL`. Run it on a machine with the target's operating system, architecture and Python version, since
pip reads dependency markers for the machine it runs on. `manylinux_2_N` also takes wheels built for older glibc versions. It
writes `MANIFEST` with a sha256 per file and prints the variables to set on the target. Exits 1 if
any part fails.

```bash
repowise offline bundle ./bundle --wheels --extras local-embed --platform manylinux_2_34_x86_64 --python-version 3.12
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

- Each release shows highlights and a "By the numbers" line. The panel caps at 5 releases, 8 bullets each.
- `repowise update` shows a short panel after an upgrade. `update` and `serve` print a line when PyPI is newer. See [UPGRADING.md](UPGRADING.md).

### `repowise telemetry`

Inspect and control anonymous, opt-out usage telemetry.

```bash
repowise telemetry status                # enabled or not, and why
repowise telemetry disable               # or: enable
```

### `repowise plugins`

List plugins from `repowise.plugins` entry points and `REPOWISE_PLUGINS`: loaded or why not, whether each is
configured, and the command that sets each missing required setting. An **Available** section follows: the catalog
of first-party plugins and built-in sources (Sentry, OpenTelemetry, Postgres, Linear, GitHub or GitLab issues), the
ones this repository gives a reason for first ("sentry-sdk in requirements.txt"), with what connecting gives and the
next command. JSON fields: [plugin reference](PLUGINS_REFERENCE.md#check-it-loaded).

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

- `check` prints a status for each registration and, for a failure, the rule that broke and how to fix it. It exits 1 if a check fails or a plugin fails to load. See the [plugin reference](PLUGINS_REFERENCE.md#check-the-contracts).
- `new` writes an installable plugin package for `authorizer`, `event-sink`, `evidence-source`, `issue-source`, `mcp-tool` or `report-section` into `--dir` (default `./repowise-<name>`, empty or absent): a `pyproject.toml` with the entry point, a stub that passes `check`, a contract test, a README and an `AGENTS.md` with the steps to finish it. An unknown seam is refused with the supported list.

#### `repowise plugins add <id>`

Installs a catalog plugin into the environment repowise runs from, then lists what is left to connect it.

```bash
repowise plugins add sentry          # asks first, in a terminal
repowise plugins add sentry --yes    # installs without asking
repowise plugins add sentry --format json   # the plan only: method and command, nothing installed
```

- The installer follows how repowise was installed (pip in a virtualenv, conda or pipx, or `uv pip` into a uv tool, which also prints the `uv tool install ... --with repowise-<id>` line that survives `uv tool upgrade`).
- Where it cannot install (a source checkout, a system-managed Python, an unwritable environment), it prints the command for a person to run and exits 3 (JSON `status: needs_human`).
- `--format json` without `--yes` prints the plan (`status: plan`) and installs nothing. So does text output with no terminal.
- After installing, it prints the settings still missing (`repowise config set-secret VAR` for a token), the verify command (`repowise sources sync --source <id>`) and a reminder to restart your agent's MCP server (JSON `status: installed`).
- Other answers: `already_installed`, `built_in` (`forge`, `opentelemetry`: nothing to install), `unknown_plugin` and `install_failed` (both exit 1). `repowise-<id>` is taken as `<id>`.

### `repowise attribution`

Inspect and clear AI attribution. Settings: [CONFIG.md](CONFIG.md#the-attribution-block) `attribution:`.

```bash
repowise attribution status [PATH] [--format json]   # what is on, capture per agent, coverage, last backfill
repowise attribution backfill [PATH] --agent claude-code,codex [--format json]
repowise attribution purge [PATH] [--yes]
```

- **`backfill`** (on request, for agents both `capture` and `agents` allow) matches edits in local Claude Code and Codex transcripts to the commits that landed them within 14 days, and prints commits scanned, bound, and coverage before and after. The next `update` labels them. The first run reads all transcripts (minutes for many GB), later runs only new ones.
- **`purge`** deletes index labels, `.repowise/attribution/` and the git-ai notes Repowise wrote. History, trailers and others' notes stay.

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
| `list` | Settings by area, with their values and where each came from. `--area` keeps one area (`account`, `attribution`, `decisions`, `distill`, `editor`, `events`, `evidence`, `generation`, `health`, `hooks`, `indexing`, `mcp`, `performance`, `providers`, `report`, `server`). `--changed` keeps settings not at their default, `--suggested` settings worth changing here, and `--all` adds debug and test settings. |
| `explain KEY` | What one setting does, what it accepts, and how to change it. |
| `get KEY` | One setting's value and where it came from. |
| `set KEY VALUE` | Change one setting and print what changed, its effect, and the undo command. `VALUE` is read as the setting's type (`true`/`false`, a number, `a,b` or `[a, b]` for a list). A copied `<value>` placeholder is refused as `invalid_value`. |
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

- The value comes from a hidden prompt in a terminal, else from stdin. `--stdin` reads stdin and never prompts. The value never appears as an argument, in output, logs or JSON.
- `VAR` is a plugin secret (such as `REPOWISE_PLUGIN_SENTRY_TOKEN`) or a provider API key (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GEMINI_API_KEY`, ...). A destination setting such as `REPOWISE_PLUGIN_FORGE_API_URL` is refused (`env_only`), since only the environment may say where a token is sent. Anything else is refused (`not_a_repo_secret`).
- An existing line for `VAR` is replaced. When `VAR` is also set in the environment, the output says that value wins.
- On success it prints the command that checks the value works (`repowise sources sync --source sentry`, `repowise doctor`, or `repowise plugins`). JSON: `{"status": "saved", "variable", "file", "replaced", "environment_wins", "verify_command"}`.
- With no value (no terminal, nothing on stdin), or `--format json` without `--stdin`, it exits 3 with `{"status": "needs_human", "command", "why"}`, so an agent never waits.
- Refusals exit 1 and leave the file as it was: `unreadable_value` (a line break or ` #`), `env_tracked` (git tracks `.repowise/.env`), `not_a_variable_name` (a pasted `NAME=value` or a dotted setting key), `env_unwritable`.

An agent hands this command to the person to run in their own terminal and never pipes in a secret it holds.

#### `repowise config hints on|off`

Toggle the repowise.dev hint: one dim stderr line with a link at a helpful moment (finished `init`, slow `update`), at
most one per run and each once a week. Never with `--format json`, in CI, with non-terminal stderr, when signed in, or from `mcp`,
`serve`, `watch` and hooks.

```bash
repowise config hints off       # also: REPOWISE_NO_HINTS=1 or DO_NOT_TRACK=1
```

### `repowise login`

Sign in to repowise.dev (browser OAuth with PKCE, tokens in `~/.repowise/credentials.json`). This is not an LLM key. It
adds hosted repos, reindexing from local tools and account status in `doctor`. Local features never need it.

```bash
repowise login --device
repowise login --with-token
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--device` | No browser here (SSH, container, cloud agent): prints a code to approve at `repowise.dev/device` from any device, then waits. The code expires after 10 minutes. | off (browser) |
| `--with-token` | Paste an API key (`rw_live_...`), from stdin when piped, else a prompt. | off (browser) |
| `--device-name` | Machine label in connected apps. | hostname |

Approve a device code only if you started the sign-in yourself, on a machine you control.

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
| `--format` | `table` or `json`. | `table` |

Signed out, `status` reports `{"account": {"signed_in": false}, "error": "signed_out"}` and exits 0. Every other
failure exits 1 with an `error` code: `offline`, `unsupported` (an older server), `not_installed` (the bot does not
cover the repo), `needs_plan` (a private repo below a paid plan), `forbidden` (sign in again), `permission_needed`
(the bot needs a GitHub permission approved), `pending` (the bot is still working, so run it again).

### `repowise bot`

The Repowise PR bot on a GitHub repo: its state, and AI review on or off. Needs `repowise login`. For agents: run
`status`. When `next.who` is `agent`, run its `action`. When it is `human`, hand the person its `action` text and
`url`, then run `status` again.

```bash
repowise bot status --format json
repowise bot ai on --depth deep --repo acme/api
repowise bot ai off
```

| Command | What it does |
|---------|--------------|
| `status` | The bot's part of the repo's setup (the same read as `hosted status`): install, reviews, AI review, credit, last review, coverage, and `next`, the one next step as `{code, who, action, url, optional}`. `complete` is true once PR reviews are on. Reads only. |
| `ai on\|off` | Sets the repo's review mode, AI review or the free signal checks only, then reports the new state. |

| Flag | What it does | Default |
|------|--------------|---------|
| `--repo` | `owner/name`. | the GitHub `origin` |
| `--depth` | `ai on`: `light`, `auto` or `deep`. | as set (`auto`) |
| `--format` | `table` or `json`. Every outcome, error or not, is one JSON object. | `table` |

**Exit codes.** `0` nothing waits on a person (an optional person's step may still be named in `next`). `3` a person's
step is next (`signed_out`, `not_installed`, `needs_plan`, `forbidden`, `permission_needed`, `locked` by the
organization's bot policy, or a required `next` step whose `who` is `human`). `1` any other error (`offline`,
`unsupported`, `http_<status>`, `no_repo`, `bad_usage`). `ai on|off` exits `2` when the change was made but the state
after it could not be read.

### `repowise publish [PATH]`

Have repowise.dev index the GitHub `origin`. Nothing uploads, so only pushed work counts, and a repo with no GitHub
remote cannot publish. Signs in first if needed. Takes about 10 minutes, then prints (and opens) the indexing page,
the repo page and the MCP address for Claude.ai or ChatGPT.

```bash
repowise publish --ref release --no-open
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--ref` | GitHub branch or tag. | current branch if pushed, else default |
| `--no-open` | Don't open the browser. | off |
| `--format` | `table` or `json` (one object, never a browser sign-in. Signed out = `signed_out`). | `table` |

A refusal says why and links the fix: a private repo on the free plan, a paid plan without the GitHub App, or the free
2-repo limit.

### `repowise delete [REPO_ID]`

Delete a repo's index and stored intelligence (wiki, graph, embeddings, git metadata). Source files are untouched. Works on a shared `REPOWISE_DB_URL` database with no local `.repowise/wiki.db`.

```bash
repowise delete --path /workspace/api -f
```

| Flag | What it does | Default |
|------|--------------|---------|
| `--force` / `-f` | No confirmation. | prompts |
| `--path` / `-p` | Pick the repo whose stored `local_path` matches. | list all, prompt |

### `repowise uninstall [PATH]`

Remove what repowise wrote, and report what stays and why. Wider than `delete` (index rows only). In a terminal with no flags it shows the inventory and asks. The four groups are chosen independently. Without a terminal, name what to remove (`--all`, `--keep-index`).

```bash
repowise uninstall --keep-index          # drop the wiring, keep the index
repowise uninstall --all --dry-run --format json
```

| Group | What it covers |
|------|-------------|
| `agents` | Every wired agent, both scopes, via each target's uninstall |
| `repo-files` | Managed blocks in `.claude/CLAUDE.md`, `AGENTS.md`; the auto-sync and security git hooks |
| `index` | The repo's `.repowise/` |
| `global` | `~/.repowise/`: login, caches, telemetry preference |

| Flag | What it does | Default |
|------|--------------|---------|
| `--all` | Everything, including index and machine-wide state. | off |
| `--keep-index` | Reinstall case: wiring and generated blocks only. | off |
| `--dry-run` | Plan only. | off |
| `--format table\|json` | `json`: plan, every path, outcome. | `table` |

- **No `--yes`:** a partial uninstall has no safe default. With no terminal and no scope it prints the inventory, removes nothing and exits non-zero.
- **Never pre-selected:** the index (costly to rebuild) and `~/.repowise/` (shared by every repo). **Never touched:** the package (pip, uv, pipx) and the Claude Code plugin (`/plugin uninstall`). It prints each command.
- **Background jobs:** before it removes the index it stops this repo's own background scan and change summaries. If one does not stop in 20 seconds, the index stays and the row says so.
- One agent only: [`repowise agents remove --target=<id>`](../agent/INTEGRATIONS.md).

**Exit codes** (each refusal prints its reason on the row):

| Code | Meaning |
|------|---------|
| `0` | All selected removed. |
| `1` | A removal failed. |
| `3` | A removal was refused. Something remains. |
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

- **Claude Code:** search enrichment, stale-wiki checks, and decisions: the relevant standing decisions at session start, and one "governed by" line per decision per session when a governed file is edited.
- **Codex:** `SessionStart` and `PostToolUse` guidance.
- Shown decisions are recorded, and the next `update` judges whether they were followed.

### `repowise-augment` / `repowise-rewrite`

Console scripts installed with the CLI, not subcommands, not run by hand. `repowise-augment` is the import-isolated augment hook entry, and `repowise-rewrite` backs `repowise hook rewrite install`. Per-user hook config names them by the installing environment's absolute path, with PATH as the fallback.
