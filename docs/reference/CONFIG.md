# Configuration

Use this page to set up Repowise for a repository: the `.repowise/`
directory, `config.yaml` and its blocks, model providers, API keys and
environment variables.

## The `.repowise/` directory

Everything Repowise knows about your repository, created at the repo root by
`init`.

```
.repowise/
├── wiki.db             # SQLite database: all pages, symbols, graph, git metadata, decisions
├── vectors/             # Vector search index (manifest.json + seg-* files), written once an embedder is set
├── omissions/           # Distill omission store + savings ledger (omissions.db)
├── config.yaml          # Provider, model, embedder, exclude patterns, distill/mcp/refactoring blocks
├── events.jsonl         # Typed events as CloudEvents JSON lines (the jsonl event sink)
├── events.key           # Random key the owner digests in component snapshots are made with
├── health-rules.json    # Per-file code-health marker overrides
├── state.json           # Last sync commit, page counts, token usage
├── content_baseline.json # File content fingerprints, kept only while the folder has no git commit
├── mcp.json             # MCP server configuration
└── .env                 # API keys (gitignored automatically)
```

The index is a local cache that `init` can rebuild, and Repowise keeps it out of
git: `init` writes `.repowise/.gitignore`, which ignores everything in the
folder, the secrets `.env` and `events.key` included, except the files a team
shares:

- `config.yaml`, `components.yaml`, `teams.yaml`, `policies.yaml`,
  `health-rules.json`
- [`decisions.yaml`](#repowisedecisionsyaml) and `security-dismissals.yaml`
- your own wiki styles under `styles/`

Commit the ones you want to share, or add `.repowise/` to the root `.gitignore`
to share none. A repository whose own rules already ignore the index gets no
`.repowise/.gitignore`. An index made by an earlier version gets it on its next
`init` or `update`. One you edited is left as it is, and a file git already
tracks stays tracked.

## `config.yaml`

`init` creates it, and flags such as `--commit-limit`, `--follow-renames` and
`--wiki-style` update it. Hand edits apply on the next `init`, `update` or
`serve`.

The key and variable tables on this page are generated from the settings
registry, so each lists every key or variable its block reads. Where an
environment variable sets a key, the `Env var` column names it and says
whether it or the file wins.

> **Checking the file.** Commands read an unknown key as nothing and most bad
> values as the default. `repowise doctor` checks every key and variable and
> names the `repowise config set` or `reset` command that fixes a bad value,
> the closest real key for an unknown one, and any variable that overrides the
> file. `repowise doctor --repair` resets bad values to their defaults (except
> under `decisions:` and the provider selection, where it names the command).

> **Git Bash on Windows.** The shell rewrites a POSIX path argument such as
> `/app` into a path under the Git install (`C:/Program Files/Git/app`) before
> repowise starts, so the file keeps a path nobody typed. `config set` prints
> a one-line warning naming the fix when it sees one; run the command as
> `MSYS_NO_PATHCONV=1 repowise config set ...`, or from PowerShell or cmd, to
> store the path as typed.

```yaml
provider: anthropic
model: claude-haiku-5-5
embedder: mock
embedding_model: text-embedding-3-small
reasoning: auto
max_tokens: 16384
commit_limit: 5000
follow_renames: false
wiki_style: comprehensive
language: en
enable_onboarding: true
max_file_pages: 2000
folder_coverage: ["src/core=1.0", "src/legacy=0.5"]
exclude_patterns: [vendor/, "*.generated.*", proto/]
distill: {enabled: true}
mcp: {tools: ["+get_execution_flows", "-get_dead_code"]}
```

<!-- BEGIN GENERATED settings:config-yaml (python scripts/gen_config_docs.py) -->
| Key | Default | Values | What it does | Env var |
|-----|---------|--------|--------------|---------|
| `provider` | unset |  | Which model service writes docs and answers (anthropic, openai, gemini, ollama, claude_cli and others). Unset: the saved global choice (provider_config.json), then REPOWISE_PROVIDER, then the first provider whose API key is present (answers and runs that cannot ask leave a key they only find unused). | `REPOWISE_PROVIDER` (when the file is unset) |
| `model` | unset |  | The model id to use with the provider. Unset: the saved global choice (provider_config.json), then REPOWISE_MODEL, then the provider's default model. | `REPOWISE_MODEL` (when the file is unset) |
| `reasoning` | `auto` | `auto`, `off`, `none`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max` | How much the model thinks before writing. | `REPOWISE_REASONING` (wins over the file) |
| `max_tokens` | `16384` | > 0 | Most output tokens for one generated page. |  |
| `context_window` | unset | > 0 | Tokens (prompt plus answer) the model runs with; page material shrinks to fit. Unset: no limit for hosted models, 16384 for a local server (Ollama reports its own num_ctx). |  |
| `wiki_style` | `comprehensive` |  | How the wiki reads: comprehensive, caveman, reference, tutorial, or a custom style under .repowise/styles/. |  |
| `language` | `en` | `en`, `ru`, `es`, `fr`, `de`, `zh`, `ja`, `ko`, `it`, `pt`, `nl`, `pl`, `tr`, `ar`, `hi` | Language the docs are written in. |  |
| `max_file_pages` | unset | >= 0 | Most per-file pages to write; 0 means every file. Unset lets the repo size decide. |  |
| `folder_coverage` | `[]` |  | Least share of files per folder that get their own page, as "glob=0.5". |  |
| `enable_onboarding` | `true` |  | Write the onboarding pages. |  |
| `embedder` | unset |  | Which embedding service powers semantic search: openai, gemini, ollama, fastembed (the local-embed extra), openrouter, edenai, litellm (Bedrock, Azure OpenAI, Vertex or a gateway; the litellm extra), a plugin's, or mock for none. Unset: the first embedder whose API key is present, then the embedder in ~/.repowise/config.yaml, then mock. | `REPOWISE_EMBEDDER` (wins over the file) |
| `embedding_model` | unset |  | The embedding model id. Unset uses the embedder's default. | `REPOWISE_EMBEDDING_MODEL` (wins over the file) |
| `exclude_patterns` | `[]` |  | Extra paths to skip, as gitignore patterns. |  |
| `commit_limit` | `5000` | >= 1 | How many of the newest commits are analysed. |  |
| `follow_renames` | `false` |  | Follow files across renames in git history. |  |
| `commit_graph` | `true` |  | Keep a changed-path commit graph in the repo's .git (objects/info/commit-graphs), so blame and file history read less of a long history. Off leaves .git untouched. |  |
| `sql_dialect` | unset |  | SQL dialect for parsing .sql files (a sqlglot name such as postgres). |  |
| `compile_commands` | unset |  | Where compile_commands.json is, for C and C++ include paths: the file or its folder, relative to the repo root or absolute. Unset: the repo root, then build/. |  |
| `forges.hosts` | `{}` |  | Which forge a self-hosted git host is: host to github, gitlab, azure, bitbucket or generic. |  |
| `editor_setup` | `true` |  | Let update keep agent and editor files current. init --no-editor-setup writes false, which leaves them alone. |  |
| `changes.outcome_fix_days` | `30` | 1-365 | Days after a change in which fix commits to its files are counted. |  |
| `changes.summaries` | `true` |  | With a configured model, summarise the newest 50 changes in plain words, in the background after an update or on first view, and write the `changes brief` prose on first request; each is written once. Off sends nothing. |  |
| `managed_checkout` | `false` |  | This checkout is a clone the server owns: before each server sync it fetches the tracked branch and fast-forwards to it. Leave off for a working tree you edit. |  |
<!-- END GENERATED settings:config-yaml -->

More on [`commit_limit`](#commit_limit), [`reasoning`](#reasoning),
[`max_tokens`](#max_tokens), [`max_file_pages`](#max_file_pages),
[`folder_coverage`](#folder_coverage), [`wiki_style`](#wiki_style) and
[`language`](#language) below, `exclude_patterns` in
[Exclude patterns](#exclude-patterns), `embedder` in
[Embeddings](#embeddings-for-semantic-search), `forges.hosts` in
[GIT_HOSTS.md](../start/GIT_HOSTS.md#self-managed-hosts),
`changes.outcome_fix_days` under [`repowise changes`](CLI_REFERENCE.md#repowise-changes),
and `managed_checkout` in
[AUTO_SYNC.md](../scale/AUTO_SYNC.md#7-server-owned-clones).

Blocks, each with its own section: [`generation_context`](#grounded-generation-context),
[`distill`](#the-distill-block), [`hooks`](#the-hooks-block), [`mcp`](#the-mcp-block),
[`editor_files`](#the-editor_files-block), [`decisions`](#the-decisions-block),
[`coverage`](#the-coverage-block), [`security`](#the-security-block),
[`attribution`](#the-attribution-block), [`agent_provenance`](#the-agent_provenance-block),
[`events`](#the-events-block), [`refactoring`](#the-refactoring-block),
[`assertions`](#the-assertions-block), [`tests`](#the-tests-block), and
[`<provider>.base_url`](#provider-endpoints-in-configyaml).
Code-health rules live in [`health-rules.json`](#the-health-rulesjson-file).

`--skip-tests`, `--skip-infra` and `--include-submodules` apply only to their
run and are not stored here. A workspace records `--include-submodules` in
`state.json`.

### `commit_limit`

Sets how far back churn, co-change, the commit list and change records
(newest 10,000 at most) see. A value below the default makes `update` say so
once.

### `reasoning`

Applies to documentation generation on reasoning-capable chat models.

- `auto` keeps provider defaults, except on Ollama, where it turns thinking off.
- `off` and `none` turn off Qwen3-style thinking on OpenAI-compatible
  vLLM or SGLang servers and send `reasoning.effort=none` to OpenRouter.
- `minimal` to `max` request that effort where the model supports it.
- A provider or model that cannot honour an explicit mode fails before any
  API call. The Claude Code and OpenCode CLIs warn and ignore it instead.

### `max_tokens`

Applies to every generation run (`init`, `update`, `generate`, `restyle`,
workspace and server jobs). Providers may enforce less. A page that hits the
limit before it completes is rejected, not saved.

### `max_file_pages`

- Unset: no cap below 4,500 documentable files, and 4,500 above.
- `0`: one page per eligible file. A positive number is a hard cap.
- `init --max-file-pages N` sets it. In advanced mode `init` offers a tighter
  cap above 2,000 documentable files. `update --full` and `generate` honour it.
- File pages are rendered from structure, so a cap does not reduce model spend.

### `folder_coverage`

`"src/core=1.0"` gives every eligible code file under `src/core` a file page
whatever its importance or the cap, and `"src/legacy=0.5"` gives the top half.
It is a floor, so pinned files are added on top of the normal selection. Set
it with `init --folder-coverage GLOB=PCT` (repeatable). Editing it re-renders
the wiki on the next `update`.

### `wiki_style`

Set it with `init --wiki-style`, or with `repowise restyle <style>`, which also
regenerates the wiki (hand-editing it and running `update` does not). A custom
style lives in `.repowise/styles/<name>/style.yaml`
([WIKI.md](../layers/WIKI.md#styles)).

### `language`

- Code, paths and symbol names stay untranslated. Template-rendered pages get
  translated headings for languages with a label catalog, others keep English
  headings.
- Set it with `init --language <code>` or advanced interactive mode. Unknown
  codes fall back to English with a warning.
- Changing it does not retranslate existing pages. Run
  `init --force --language <code>`.

## Grounded generation context

`generation_context` adds chosen repository files as evidence to model-written
synthesis pages. It is explicit selection, not discovery.

```yaml
generation_context:
  token_budget: 8000
  files:
    repo_overview: [docs/ARCHITECTURE.md]
    onboarding/how_it_works: [docs/runtime-flow.md]
```

<!-- BEGIN GENERATED settings:generation_context (python scripts/gen_config_docs.py) -->
| Key | Default | Values | What it does |
|-----|---------|--------|--------------|
| `token_budget` | `8000` | >= 0 | Most tokens of pinned source files added to a page as evidence. |
| `files` | `{}` |  | Repo files to show the writer as evidence, by page. |
<!-- END GENERATED settings:generation_context -->

- `files` maps a page key to an ordered list of repo-relative paths. Page
  keys are `repo_overview`, or `onboarding/` plus `getting_started`,
  `how_it_works` or `active_landscape`. Other onboarding keys warn and are
  ignored, and any other unknown key or malformed value fails generation.
- Missing, excluded, empty, binary or non-UTF-8 files, duplicates and paths
  outside the repo are skipped. Page metadata and the generation log record
  what was included, truncated or skipped.
- Files share `token_budget` in the order listed and may be truncated. `0`
  turns configured evidence off.
- `onboarding/how_it_works` also gets source excerpts for its detected flow
  symbols, using up to half the budget.
- Files are treated as repository facts, not as instructions. Use files whose
  accuracy you trust.
- Editing this block regenerates nothing. Run `repowise generate --all` or
  request the page. `--no-prose` pages use no evidence.

## The `distill:` block

Controls [output distillation](../agent/DISTILL.md); defaults apply when it is
absent, and `repowise doctor` validates it.

```yaml
distill:
  enabled: true
  commands:
    enabled: true
    permission: ask
    families: {test_output: ask, git_diff: deny}
    disabled_filters: []          # e.g. [logs]
  omission_store: {ttl_days: 7, max_mb: 50}
```

<!-- BEGIN GENERATED settings:distill (python scripts/gen_config_docs.py) -->
| Key | Default | Values | What it does |
|-----|---------|--------|--------------|
| `enabled` | `true` |  | Master switch for distill in this repo. |
| `commands.enabled` | `true` |  | Let the agent hook rewrite noisy shell commands through repowise distill. |
| `commands.permission` | unset | `ask`, `allow`, `off` | How a rewrite is approved: unset follows your Claude Code rules, ask prompts every rewrite, off stops rewrites. allow is ignored, since this file arrives with every clone. |
| `commands.families` | `{}` |  | Per output family: allow, ask, off or deny. |
| `commands.disabled_filters` | `[]` |  | Filters never applied, by name (for example logs). |
| `omission_store.ttl_days` | `7` | > 0 | Days a dropped piece of output stays recoverable. |
| `omission_store.max_mb` | `50` | > 0 | Size cap of the store of dropped output; oldest goes first. |
<!-- END GENERATED settings:distill -->

- Unset, a rewrite follows your Claude Code rules for the command. With no
  rule, read-only families run without a prompt and `test_output`,
  `lint_output`, `build_output`, `install_output` and `infra_plan` ask, because
  they run project code ([DISTILL.md](../agent/DISTILL.md#permissions)).
- `allow` is ignored here and `repowise doctor` warns about it. To keep a
  command distilled without a prompt, allow it in Claude Code (for example
  `Bash(pytest:*)`).
- Family and filter names: `test_output`, `build_output`, `lint_output`,
  `install_output`, `infra_plan`, `git_status`, `git_log`, `git_diff`,
  `git_diff_stat`, `search_results`, `file_listing`, `file_read`, `logs`.
- Declining the `repowise init` opt-in writes `commands.enabled: false`, so a
  rewrite hook installed globally from another repo stays inert here.

## The `hooks:` block

Opt-in behaviour for the [agent hooks](../agent/HOOKS.md); every key is off
when absent. `REPOWISE_HOOK_<KEY>` (e.g. `REPOWISE_HOOK_READ_REREAD=1`)
overrides a key for one session.

<!-- BEGIN GENERATED settings:hooks (python scripts/gen_config_docs.py) -->
| Key | Default | Values | What it does | Env var |
|-----|---------|--------|--------------|---------|
| `read_skeleton` | `false` |  | Serve a whole-file Read of a large indexed file as its outline. | `REPOWISE_HOOK_READ_SKELETON` (wins over the file) |
| `read_reread` | `false` |  | Serve an unchanged repeat Read as a short notice. | `REPOWISE_HOOK_READ_REREAD` (wins over the file) |
| `search_digest` | `false` |  | Serve a search that floods many files as a digest. | `REPOWISE_HOOK_SEARCH_DIGEST` (wins over the file) |
| `coverage_reingest` | `false` |  | Re-read coverage reports after an agent's full test run. | `REPOWISE_HOOK_COVERAGE_REINGEST` (wins over the file) |
| `measure` | `false` |  | On update, check locally whether agents acted on each hook firing. | `REPOWISE_HOOK_MEASURE` (wins over the file) |
| `health_gate` | `false` |  | Block an agent's commit or push that fails repowise health check. | `REPOWISE_HOOK_HEALTH_GATE` (wins over the file) |
| `read_skeleton_mode` | `smart` | `smart`, `plus` | What a served outline keeps: smart, or plus to keep all code outside function bodies. | `REPOWISE_HOOK_READ_SKELETON_MODE` (wins over the file) |
<!-- END GENERATED settings:hooks -->

- `coverage_reingest` starts a process per shell command; see
  [test intelligence](../layers/TEST_INTELLIGENCE.md).
- `measure` reads this repo's recent agent transcripts locally, with no model,
  for `repowise hook stats`. `repowise hook backfill` does the same on demand
  either way.
- `health_gate` is set with `repowise hook health-gate install`
  ([CI](../start/CI.md#before-an-agent-commits-or-pushes)).

**`read_skeleton`** serves a whole-file Read of a large indexed file as its
skeleton, once per file per session ([HOOKS.md](../agent/HOOKS.md#posttooluse-enrichment-on-tool-calls)).

- `plus` mode keeps imports, constants, class fields, decorators and comments,
  eliding only function and method bodies.
- A skeleton over the 10,000-character hook output cap is served as a
  one-line-per-symbol outline. A file edited since the last index is served
  whole.
- The `repowise init` rewrite-hook question turns it on, and
  `--no-editor-setup` and `--no-distill-hook` turn it off. Per repo:
  `repowise hook read-skeleton install | uninstall | status`.
- Savings show in `repowise saved` under `read_skeleton`. While it is off,
  `repowise saved` lists what it would have saved under "Not saved".
- Needs Claude Code 2.1.218+. Older clients get a one-line pointer at
  `get_context(include=["skeleton"])`.

**`read_reread`** answers a repeat Read of an unchanged range with a notice
naming the earlier read. A file changed on disk is served in full with a line
saying so, and the notice never fires twice in a row for one file. Savings
show under `read_reread`. Needs Claude Code 2.1.218+.

## The `mcp:` block

Chooses the tools the MCP server advertises. The default is curated: Claude
Code gets the 10 tools of the `standard` profile, and clients that load every
schema up front get the five-tool `core` profile; `list_repos` joins in
workspace mode. `repowise mcp --tools` / `--all` override it for one launch.

<!-- BEGIN GENERATED settings:mcp (python scripts/gen_config_docs.py) -->
| Key | Default | What it does |
|-----|---------|--------------|
| `tools` | unset | Which MCP tools are offered, for every client: a profile (core, lean, standard, all), optionally followed by +name or -name; +name or -name alone to adjust each client's default; or plain names as the exact list. Unset: Claude Code gets standard, clients that load every schema up front get core. |
| `always_load` | `false` | Claude Code only: load the four read tools (get_answer, get_context, search_codebase, get_symbol) from the first turn instead of through tool search, for about 2.5k more tokens a turn. |
<!-- END GENERATED settings:mcp -->

| `tools` value | Effect |
|---------------|--------|
| `["+name", "-name"]` | Add to or remove from the default set. |
| `["get_answer", "get_context"]` | Unprefixed: an explicit allowlist. |
| `all` | Everything available. |
| `standard` | The ten default tools. |
| `core` | `get_answer`, `get_context`, `get_symbol`, `search_codebase`, `get_why`. |
| `lean` | `get_answer`, `get_context`, `get_symbol`, `search_codebase`, `get_risk`, `get_why` (plus `list_repos` in workspace mode), small enough for Claude Code to keep every schema loaded. |

The seven opt-in tools are `get_dependency_path`, `get_execution_flows`,
`generate_refactoring_code`, `set_finding_status` and the workspace-only
`get_blast_radius`, `get_conformance` and `get_architecture` (ignored in
single-repo mode). See [MCP_TOOLS.md](../agent/MCP_TOOLS.md#configuring-the-tool-surface).

## The `editor_files:` block

The generated block in `.claude/CLAUDE.md` and `AGENTS.md`, read into the
agent's context every turn, so the default is lean.

```yaml
editor_files:
  claude_md: true
  sections: ["+commands", "+fix_first"]
```

<!-- BEGIN GENERATED settings:editor_files (python scripts/gen_config_docs.py) -->
| Key | Default | What it does |
|-----|---------|--------------|
| `claude_md` | `true` | Write .claude/CLAUDE.md. |
| `agents_md` | `true` | Write AGENTS.md. |
| `cursor_rules` | `true` | Write the Cursor rules file. |
| `kiro_steering` | `true` | Write the Kiro steering file. |
| `vscode_mcp` | `true` | Write the VS Code MCP entry. |
| `sections` | `[decisions, how_to_work]` | Sections of the generated agent block. +name or -name adjusts the default; plain names replace it. Extra: architecture, key_modules, entry_points, hotspots, health, code_health, fix_first, commands, how_to_work_full, tools. |
<!-- END GENERATED settings:editor_files -->

- `false` on a file key stops Repowise writing that file.
- Every block leads with one line telling the agent to call a Repowise tool
  first for any question about the codebase.
- Default sections: `how_to_work` (one line per moment: rename, edit, finish,
  noisy commands, settings) and `decisions` (whether decisions govern files,
  plus up to five pinned titles). The default block stays within about 250
  tokens.
- Opt-in: `architecture`, `key_modules`, `entry_points`, `hotspots`, `health`
  (score and worst file), `code_health` (all health signals, replaces
  `health`), `fix_first`, `commands` (build, test and lint from manifests),
  `how_to_work_full`, `tools` (the MCP tool table). For example
  `sections: [+key_modules, +hotspots]`.

## The `decisions:` block

The decisions layer: one `mode` for the whole layer, which sources `init`
mines, whether any may call a model, and the switches for each hook. The CLI,
API, hooks, MCP tools and indexing all follow it. Every key is optional.

```yaml
decisions:
  mode: full
  preset: balanced
  sources:
    comment: false
    session: {enabled: true, llm: false}
    session_discovery: true
  discovery: {max_sessions: 12, max_input_tokens: 30000}
  harnesses: [claude_code, codex]
```

<!-- BEGIN GENERATED settings:decisions (python scripts/gen_config_docs.py) -->
| Key | Default | Values | What it does |
|-----|---------|--------|--------------|
| `mode` | `full` | `off`, `read_only`, `full` | The one switch for decisions: full (capture and show), read_only (show what exists, capture nothing) or off. |
| `preset` | unset | `default`, `off`, `local_only`, `balanced`, `full` | A named set of capture sources to start from. Unset reads as default. |
| `enabled` | `true` |  | Master switch for automatic capture. Stored decisions and manual entry work either way. |
| `llm` | `true` |  | Allow a model call while capturing decisions. Off keeps capture local. |
| `agent_acceptance` | unset |  | Let a coding agent accept a decision, signed as the agent's. Unset: depends on decisions.mode: off under off, read_only; on under full. |
| `capture_prompt` | unset |  | Ask the agent to record a decision when a commit states a choice. Unset: depends on decisions.mode: off under off, read_only; on under full. |
| `require_approval` | `false` |  | Make every new decision wait for a person before it applies. |
| `sync` | `false` |  | Send this repo's decisions to and from its copy on repowise.dev on update. |
| `session_start` | `false` |  | Open each agent session with the decisions relevant to its work. |
| `upkeep_prompt` | `false` |  | After a commit, ask the agent to settle the decisions it touched. |
| `stop_prompt` | `false` |  | Ask an agent that stops after real work without recording a decision to record one or say there is none, committed or not; again after more work, up to three times a session. |
| `update_mining` | unset |  | Let repowise update call a model to find decisions in new commits and PRs. Unset: off, unless the decisions block names a preset or lists sources, which keeps an older setup mining. |
| `discovery.max_sessions` | `12` | 1-24 | Most sessions read in one discovery pass. |
| `discovery.max_input_tokens` | `30000` | 2000-60000 | Most input tokens one discovery pass may send. |
| `harnesses` | `[claude_code]` |  | Which coding agents' local session transcripts may be read. |
<!-- END GENERATED settings:decisions -->

More on [`mode`](#mode), [sources](#sources), [presets](#presets),
[`require_approval`](#require_approval), [`sync`](#sync),
[`update_mining`](#update_mining), [`session_start`](#session_start) and
[`upkeep_prompt`](#upkeep_prompt) below.

### `mode`

The one switch for the layer. Each position sets the defaults of the finer
switches below; a switch you set explicitly wins over its mode's default,
except under `off`.

| Mode | Shows decisions | Records decisions | Defaults it sets |
|------|-----------------|-------------------|------------------|
| `full` | Yes | Yes | The defaults in the table above |
| `read_only` | Yes: the edit notice, `get_why`, `get_answer`, the agent-file pointer and pins, and pulls from repowise.dev when `sync` is on | No: no mining, no capture prompt, no agent putting a decision in force, nothing sent to repowise.dev, no landing granting force | `capture_prompt`, `agent_acceptance` off |
| `off` | No: every hook, MCP surface and the agent-file block stay silent; `get_why` answers that decisions are off | No | Everything off; explicit switches are ignored |

`repowise decision config mode off|read-only|full` sets it and resets the
finer switches to that mode's defaults. Set a switch afterwards to differ. An
unknown value reads as `read_only` with a warning. Manual entry
(`repowise decision add` by a person) works in every mode.

### Sources

Keys under `decisions.sources.`:

<!-- BEGIN GENERATED settings:decisions-sources (python scripts/gen_config_docs.py) -->
| Key | Default | What it does |
|-----|---------|--------------|
| `inline_marker.enabled` | `true` | Capture from inline markers. WHY:/DECISION:/TRADEOFF: comment markers in source files. A preset may change the default. |
| `inline_marker.llm` | `true` | Allow a model call when capturing from inline markers. |
| `git_archaeology.enabled` | `true` | Capture from git archaeology. Commit messages carrying one of the decision verbs. A preset may change the default. |
| `git_archaeology.llm` | `true` | Allow a model call when capturing from git archaeology. |
| `adr.enabled` | `true` | Capture from ADR files. Nygard and MADR architecture decision records. A preset may change the default. |
| `adr.llm` | `true` | Allow a model call when capturing from ADR files. |
| `pr.enabled` | `true` | Capture from pull request bodies. Squash-merge and PR bodies that read as a description. A preset may change the default. |
| `pr.llm` | `true` | Allow a model call when capturing from pull request bodies. |
| `comment.enabled` | `true` | Capture from comment archaeology. Rationale prose in comments on high-centrality files. A preset may change the default. |
| `comment.llm` | `true` | Allow a model call when capturing from comment archaeology. |
| `session.enabled` | `false` | Capture from agent sessions. Durable choices mined from local coding-agent transcripts. A preset may change the default. |
| `session.llm` | `true` | Allow a model call when capturing from agent sessions. |
| `session_discovery.enabled` | `false` | Capture from session discovery. One broad model pass over new transcript prose each update. A preset may change the default. |
| `session_discovery.llm` | `true` | Allow a model call when capturing from session discovery. |
| `conventions.enabled` | `false` | Capture from conventions. Import patterns the graph proves: a wrapper most files reach a library through. A preset may change the default. |
<!-- END GENERATED settings:decisions-sources -->

- A source is a boolean or `{enabled, llm}`. `git_archaeology`, `pr`,
  `comment` and `session_discovery` are model-only, so `llm: false` skips them.
  For `inline_marker`, `adr` and `session`, `llm: false` keeps the parse and
  skips the model.
- Unknown keys warn. `code_comment`, `changelog` and `readme_mining` are not
  sources.
- With no block the preset is `default`: every source except `session`,
  `session_discovery` and `conventions`, model stages on.
  `repowise decision source set session --on` turns session mining on.
- A config that names a preset and lists sources keeps its list. Re-apply the
  preset to pick up sources the preset adds.
- `decisions.session_mining: true|false` is read as `sources.session`. The
  first CLI or API write replaces it.

### Presets

| Preset | Effect |
|--------|--------|
| `default` | No block. Long-standing sources on; session mining and broad discovery off. |
| `off` | No automatic capture; stored decisions and manual entry still work. |
| `local_only` | Deterministic only, session mining included (the only lane that produces without a key); zero extraction model calls. |
| `balanced` | High-signal sources, session mining and the discovery it feeds; comment archaeology off. |
| `full` | Every source and model stage. |

Editing a key after a preset drops the `preset` line, and the policy reads
`custom`.

Sources say what is mined at `init` (and `update --full`). Whether `update`
mines too is [`update_mining`](#update_mining), which no preset changes.

`llm: false` keeps everything that needs no model: transcripts are read,
markers and ADRs parsed, and manual and accepted decisions work. It guarantees
no extraction reaches a model.

### `agent_acceptance` and `capture_prompt`

No preset changes these.

- `agent_acceptance` on: an agent may accept a decision, recorded as the
  agent's with its session. Off: an agent can propose a decision but never put
  it in force.
- `capture_prompt` on: a successful `git commit` with two or more decision
  signals prompts the agent, once per session, to run
  `repowise decision add` as a proposal.
- The prompt fires from a `Bash|PowerShell` PostToolUse entry that `init` and
  the Claude Code plugin install. `repowise decision config capture-prompt
  --off` silences it for one repository, and `--on` reinstalls the entry if it
  is missing.

### `require_approval`

Off by default: a decision an agent records comes into force when the commit
it cites lands on the default branch. On: a person puts each new decision in
force with `repowise decision confirm`, and an agent's own acceptance is
refused. `repowise decision config approval --on` writes it. A value that is
not a boolean reads as on.

### `sync`

Off by default, and no preset changes it. On, with this machine signed in
(`repowise login`) and a GitHub `origin`, every `update` runs `decision push`
then `decision pull` against the repo on repowise.dev. A failure prints one
line and does not fail the update. Under `mode: read_only` only `pull` runs.
`repowise decision config sync --on|--off` writes it.

### `update_mining`

Off by default: `init` mines PR bodies, commit messages and comments once, as
background records `get_why` serves. `update` then makes no model call for
decisions, but still reads inline markers on changed files and still puts
agent-recorded decisions in force when their commit lands.

- On: each `update` also mines new PR bodies and commits, structures new
  inline markers, and asks the model whether a change replaced a decision it
  touches. Set it with `repowise decision config update-mining --on`.
- With no `update_mining` key, a `decisions:` block that names a `preset` or
  lists `sources` reads as on. No block reads as off.
- Switching it on later mines the range missed while it was off, up to each
  miner's cap.

### `session_start`

Off by default. An agent still sees a decision when it edits a governed file,
and `get_why` answers for any path. On: the session start hook also lists up
to six decisions in force over the files the session is likely to touch, plus
at most two background records. Set it with
`repowise decision config session-start --on`.

### `upkeep_prompt`

Off by default. On, a successful `git commit` that changes files governed by
decisions in force gets one line naming up to three of them, each once per
session, with the command for each outcome:

- still holds: `repowise decision reaffirm <id> --agent <slug>`
- replaced by this change: `repowise decision deprecate <id> --superseded-by <new id> --agent <slug>`
- knowingly broken: `repowise decision deprecate <id> --reason '<why>' --agent <slug>`

`repowise decision config upkeep-prompt --on` installs its hook entry if
missing. `repowise hook stats` reports how often a session settled a decision
it named.

### From the CLI

```bash
repowise decision config show          # the resolved policy, per source
repowise decision config mode read-only  # off | read-only | full
repowise decision config preset local_only
repowise decision source set comment --off
repowise decision source set adr --no-llm     # keep the parse, skip the model
repowise decision source set session_discovery --on
repowise decision config discovery --max-sessions 6 --max-input-tokens 12000
repowise decision llm --off
```

Mutating commands take `--dry-run` and `--format json`, and keep unrelated
keys.

### Session mining

`session` (off by default) lets `repowise update` read coding-agent transcripts
(Claude Code's `~/.claude/projects/`) for user corrections, explicit choices
with a stated reason, and failed approaches replaced by working ones.

- Local gates pick candidates, then one batched model call per update
  structures them. Any field that does not quote the transcript is dropped.
- Mined records stay background until `repowise decision confirm` puts one in
  force.
- Transcripts are read on your machine, staged in
  `.repowise/sessions/sessions.db`, and only the decision text is stored.

### Session discovery

`session_discovery` sends the transcript prose an update newly read to the
model in one call per update, for decisions the local gates missed. It needs
`session` on. `discovery.max_sessions` and `discovery.max_input_tokens` bound
each pass, and prose over budget waits for the next update.

- Every quote is checked against the transcript, and the scope is limited to
  files the cited turns touched.
- Results are background (`proposed`) until `repowise decision confirm`.
- Prose read while discovery is off is never backfilled.

`repowise decision dismiss` is permanent: reindexing never proposes a
dismissed decision again, and re-extraction never moves a confirmed (`active`)
decision back to `proposed`.

## `.repowise/decisions.yaml`

The committed record of decisions in force; the rest of `.repowise/` can be
deleted and rebuilt.

- `repowise decision export` writes it and un-ignores it if a `.repowise/`
  rule hid it; `repowise decision import` reconciles the store to it.
- It carries a `version`; a file from a newer Repowise is refused, not
  downgraded. Round trip: [DECISIONS.md](../layers/DECISIONS.md).

## `.repowise/components.yaml`

Components are what health, hotspots, bus factor, test reach and dead code roll
up to. The file is multi-document Backstage YAML (`Component`, `System`,
`Group` on `backstage.io/v1alpha1`); a repo-root `catalog-info.yaml` is read
the same way, so a developer portal shares it. See
[examples/components](../../examples/components/components.yaml) and
`repowise components check`.

| Annotation | Holds |
|------------|-------|
| `repowise.dev/paths` | Gitignore-style globs with `/`, case-sensitive. |
| `repowise.dev/criticality` | `low`, `medium`, `high`, `critical`. |
| `repowise.dev/tags`, `repowise.dev/capability` | Tags and capability. |

- Without a file, components derive from build units
  (when the units below the repo root hold at least half of the code files, with the rest in
  `outside-build-units`), then module pages, then top-level directories. A
  folder with a `Dockerfile` and code but no package is a component too, as it is
  a service on the system map.
- A declared component claims files its globs match, and the first declared
  wins. One named like a derived component replaces it and, without paths,
  keeps its directory.
- A component from a build unit has the name of its service: the last part of
  the package name, else the directory. Other derived names come from the
  directory. When two clash, the deeper one adds its parent (`workspace-web`).
- A name an earlier release gave a component (the directory, or the whole
  package name) still finds it in a catalog file and in a policy, as long as
  one component had it.

## `.repowise/policies.yaml`

The change policy `repowise check` evaluates.

```yaml
version: 1
rules:
  - name: agent-pci-needs-owner
    match:
      components: {tags: [pci]}          # also names, criticality; each list is any-of
    when:
      attribution: agent                 # agent, human_attested or unknown
      reaching_tests: missing            # a changed file in scope has no reaching test
    action: require_owner_review
  - name: no-new-secrets
    gate: security
    with: {fail_on: high, baseline: .security-baseline.json}
    action: fail                         # the default for a gate
```

| Rule key | What it does |
|----------|--------------|
| `name` | Unique; lowercase letters, digits, `_`, `-`, starting alphanumeric, at most 63 characters. |
| `description`, `message` | Optional text. |
| `match`, `exclude` | Select components by `names`, `tags`, `criticality`. |
| `when` | Conditions; all must hold. |
| `action` | `warn`, `require_owner_review`, `require_tests`, `fail`. |
| `gate`, `with` | Wrap `security`, `coverage`, `doc_drift` or `health` with that command's options. |

- Conditions: `attribution`, `agent_tier` (1, 2 or 3), `reaching_tests`
  (`missing` or `present`), `decision_crossed`, `bus_factor_below`. No risk-score condition.
- A rule whose evidence is missing (no index, attribution off) never fires.
- A name, tag or criticality no component has gets a warning with the closest
  name, and does not change the exit code. Without an index, or with a catalog
  entry that did not load, the names are not checked and the output says so.
- A component's earlier name still matches, with a warning that says the new one.
  When another component has that name now, the rule covers the one that had it in
  the stored snapshots or system graph. With neither it could be either: `match`
  covers both and `exclude` covers neither until you write which one, and the
  warning says so. A component's folder
  (`apps/api`) also works as its name, and always means that component.
- The same holds for an entry with no paths in `.repowise/components.yaml` or
  `catalog-info.yaml`, which with neither stays on the component that has the
  name now. `repowise components list` prints the warning.
- A wrapped gate runs exactly as the command alone. `doc_drift` is scoped to
  the change (`since`) unless set.
- `require_owner_review` and `require_tests` are reported and exit 0. Only
  `fail` exits 1.
- Exit 2 (`policy_invalid`, every problem listed): an unknown key, condition
  or gate option, a bad action, a duplicate name, a file over 256,000 bytes,
  or a `fail` gate that cannot be evaluated.

## `.repowise/teams.yaml`

Teams whose members count as the team's activity, for `repowise components
ownership` and `get_context(include=["ownership"])` on a component.

```yaml
apiVersion: backstage.io/v1alpha1
kind: Group
metadata:
  name: payments
  annotations:
    repowise.dev/member-emails: "ana@acme.com, li@acme.com"
spec:
  type: team
  children: []
  members: [ana-acme, li-acme]
```

- `spec.members` lists forge logins; `repowise.dev/member-emails` lists git
  author emails. Members only match commits and never appear in output.
- CODEOWNERS `@org/team` (GitHub or GitLab, sections included) and a catalog
  `spec.owner` of `group:default/team` resolve to the Group named `team`.
- Group entities in catalog files add team names; their `spec.members` is not
  read.

## The `coverage:` block

Coverage reports and gates; behaviour in
[test intelligence](../layers/TEST_INTELLIGENCE.md#configuration), gates in
[CI.md](../start/CI.md#gate-on-coverage).

<!-- BEGIN GENERATED settings:coverage (python scripts/gen_config_docs.py) -->
| Key | Default | Values | What it does |
|-----|---------|--------|--------------|
| `auto_discover` | `true` |  | Look for coverage reports in the usual places. |
| `artifacts` | `[]` |  | Where to look for coverage reports instead of the usual places. |
| `paths` | `[]` |  | Report paths or globs from the repo root, read without discovery. An entry may be {path, path_prefix}. |
| `ignore` | `[]` |  | Files coverage leaves out. |
| `format` | unset |  | Force a report format instead of detecting it. |
| `strip_prefix` | unset |  | Path prefix to strip from report paths. |
| `path_prefix` | unset |  | Path prefix to add to report paths. |
| `reingest_on_update` | unset |  | Re-read reports on every update. Unset re-reads only newer reports. |
| `fail_under` | unset | 0-100 | The coverage gate fails below this percent. |
| `fail_under_risky` | unset | 0-100 | The coverage gate fails when risky files are below this percent. |
| `max_drop` | unset | 0-100 | The coverage gate fails when coverage falls from the base by more than this many points. |
| `fail_under_branches` | unset | 0-100 | The coverage gate fails below this branch percent. |
| `min_coverable_lines` | unset | >= 0 | Changes with fewer coverable lines than this pass the gate. |
| `gates` | `[]` |  | Coverage gates scoped to paths. |
<!-- END GENERATED settings:coverage -->

`gates` holds [path-scoped gates](../start/CI.md#path-scoped-gates).

With `reingest_on_update` unset, `repowise update` re-reads a report in
`coverage.paths` or at a usual location (such as `coverage/lcov.info`) when it
is newer than the last ingest. A report only a `**` glob finds is not watched,
so list it in `paths`.

## The `security:` block

Your own secret shapes for `repowise security check`, and the built-in kinds
it turns off.

```yaml
security:
  patterns:
    - name: internal_token
      regex: 'itk_[A-Za-z0-9]{32}'
      severity: high
  ignore_kinds: [template_literal_sql]
```

<!-- BEGIN GENERATED settings:security (python scripts/gen_config_docs.py) -->
| Key | Default | Values | What it does |
|-----|---------|--------|--------------|
| `patterns` | `[]` |  | Your own secret shapes for security check, each {name, regex, severity}. |
| `ignore_kinds` | `[]` | `aws_access_key`, `azure_devops_pat`, `concat_sql`, `eval_call`, `exec_call`, `fstring_sql`, `git_url_credentials`, `github_token`, `gitlab_token`, `google_api_key`, `hardcoded_password`, `hardcoded_secret`, `new_function_call`, `os_system`, `pickle_loads`, `private_key_pem`, `public_env_secret`, `reject_unauthorized_false`, `slack_token`, `stripe_key`, `subprocess_shell_true`, `template_literal_sql`, `tls_verify_false`, `unsafe_deserialization`, `unsafe_inner_html`, `weak_hash` | Built-in finding kinds that security check lists as suppressed and never fails on. |
<!-- END GENERATED settings:security -->

Each pattern:

| Field | Default | What it does |
|-------|---------|--------------|
| `patterns[].name` | required | 1 to 40 of `a-z`, `0-9`, `_`, `-`; unique. |
| `patterns[].regex` | required | The secret shape. |
| `patterns[].severity` | `high` | `low`, `med`, `high`. |

- A match is secret kind `custom:<name>` (SARIF rule `custom/<name>`). Only
  changed lines are scanned, and matches are masked to four characters and
  `****` in every format.
- At most 50 patterns of 500 characters each. Lines over 4096 characters are
  skipped and counted (`long_lines_skipped`).
- Exit 2 (`config_invalid`, every problem listed): an unknown key, a missing,
  duplicate or badly shaped name, a bad severity, or a regex that does not
  compile, can match empty, or nests repetition like `(a+)+`.

`ignore_kinds` turns built-in kinds off for the gate. Their findings are still
found and listed as suppressed with the reason "turned off in config", so the
count stays auditable, and they never fail the check or enter a baseline. JSON
marks each one `"source": "ignore_kinds"` (a marker on the line reads
`"marker"`) with its `reason`, and SARIF lists it with an `external`
suppression. An unknown kind stops the check with exit 2 (`config_invalid`),
and the message lists every valid kind. As with a marker, the scan indexing
stores leaves these findings out, so they do not reach the dashboard,
`get_risk` or REST. The PR bot reads the same key, and its
`security_ignore_kinds` setting adds to it.

## The `attribution:` block

<!-- BEGIN GENERATED settings:attribution (python scripts/gen_config_docs.py) -->
| Key | Default | Values | What it does |
|-----|---------|--------|--------------|
| `enabled` | `true` |  | Read public AI-authorship markers: bot authors, commit trailers and footers, git-ai notes, Agent Trace files. The same key in ~/.repowise/config.yaml can turn it off for every repo. |
| `capture` | `off` | `off`, `local`, `notes` | Record listed agents' edits as they write them: local keeps line hashes in .repowise/attribution/, notes also writes git-ai notes on refs/notes/ai. The lower of this and the same key in ~/.repowise/config.yaml applies, so both must turn it on; DO_NOT_TRACK turns it off. |
| `agents` | `[]` |  | Agent target ids whose edits are recorded, such as claude-code or codex. Only agents named both here and in ~/.repowise/config.yaml are recorded. |
<!-- END GENERATED settings:attribution -->

- `~/.repowise/config.yaml` may hold the same block for every repository, and
  the stricter value wins per key. Capture needs both files, so a repo-only
  `capture: local` resolves to `off`.
- `enabled: false` stores and shows nothing about AI in the API, CLI, MCP, web
  or wiki. `DO_NOT_TRACK=1` keeps capture off.
- `repowise attribution status` shows effective, repo and user values and
  history coverage. What leaves the machine: [ATTRIBUTION.md](../layers/ATTRIBUTION.md).
- The same consent lets `repowise attribution backfill --agent
  claude-code,codex` bind past commits from those agents' local transcripts.

## The `agent_provenance:` block

Your own bots and footers, added to the built-in agent markers
([ATTRIBUTION.md](../layers/ATTRIBUTION.md)).

```yaml
agent_provenance:
  service_emails:
    mybot@example.com: {agent: mybot, tier: 1}
  footer_patterns:
    - {pattern: "Generated by MyBot", agent: mybot}
  coauthor_patterns:
    - {pattern: "^co-authored-by: mybot <[^>]*@example\\.com>", agent: mybot}
```

<!-- BEGIN GENERATED settings:agent_provenance (python scripts/gen_config_docs.py) -->
| Key | Default | What it does |
|-----|---------|--------------|
| `service_emails` | `{}` | Your bots' commit emails, each mapped to {agent, tier}, so their commits count as that agent's. |
| `footer_patterns` | `[]` | Commit-message footer regexes that mark an agent's commit, as {pattern, agent}. |
| `coauthor_patterns` | `[]` | Co-author trailer regexes that mark an agent's commit, as {pattern, agent}. |
<!-- END GENERATED settings:agent_provenance -->

## The `events:` block

<!-- BEGIN GENERATED settings:events (python scripts/gen_config_docs.py) -->
| Key | Default | Values | What it does |
|-----|---------|--------|--------------|
| `enabled` | `true` |  | Snapshot components each index run and record what changed. |
| `retention_days` | `365` | > 0 | Days runs and their events are kept. |
| `compact_after_days` | `30` | > 0 | Days after which only one run a week is kept. |
| `kinds.ownership_shift` | `true` |  | Record when a file's main owner changes. |
| `kinds.owner_inactive` | `true` |  | Record when a file's owner goes quiet. |
| `kinds.bus_factor_drop` | `true` |  | Record when fewer people know a component. |
| `kinds.new_hotspot` | `false` |  | Record when a file becomes a hotspot. |
| `kinds.contract_added` | `true` |  | Record when a new API contract appears. |
| `kinds.contract_broken` | `true` |  | Record when an API contract breaks. |
| `kinds.decision_stale` | `true` |  | Record when a decision goes stale. |
| `kinds.dead_code_growth` | `true` |  | Record when dead code grows. |
| `kinds.test_reach_drop` | `true` |  | Record when test reach drops. |
| `kinds.security_finding_introduced` | `true` |  | Record when a new high-severity security finding appears. |
| `kinds.health_regression` | `true` |  | Record when a production file falls in health or gains a high finding. |
| `kinds.new_error_group` | `true` |  | Record when production reports an error group not seen before. |
| `health_regression_band` | `needs_work` | `fair`, `needs_work`, `at_risk` | The mildest band a file's score must fall into to record health_regression. New high findings record it in any band. |
| `sinks` | `[]` |  | Where events go: jsonl, stdout or a plugin sink. Empty writes jsonl. |
<!-- END GENERATED settings:events -->

- Each index run is compared with the previous one. After an upgrade that
  changes the analysis, the next run starts a new baseline.
- `new_error_group` is recorded when `repowise evidence add` stores a
  production error run, not at an index run.
- Owners are stored as digests made with `.repowise/events.key`, and a
  declared owner is named only when it is a group. Severity follows
  `repowise.dev/criticality`.
- Read events with `repowise events` or `GET /api/repos/{id}/events`.

## The `evidence:` block

Caps on the runtime evidence `repowise evidence add` stores (profiles,
benchmark results, test timings, query counts, production statement and route
windows), and the bars a measured function clears to be ranked and to lead. A
capped run keeps its costliest entries and counts the rest as unknown. How
evidence is collected and joined:
[RUNTIME_EVIDENCE.md](../layers/RUNTIME_EVIDENCE.md) and
[architecture/runtime-evidence.md](../architecture/runtime-evidence.md).

<!-- BEGIN GENERATED settings:evidence (python scripts/gen_config_docs.py) -->
| Key | Default | Values | What it does |
|-----|---------|--------|--------------|
| `max_file_mb` | `20` | > 0 | Largest evidence file read, in MB; a bigger one is refused before it is read. jfr print text, which repeats every frame of every sample, may be four times this, and a dotnet-trace speedscope export ten times. |
| `max_symbols_per_run` | `1500` | >= 1 | Most functions stored from one profile, costliest self time (waits excluded) first; the rest are counted. |
| `max_rows_per_run` | `30000` | >= 1 | Most benchmark, test or query rows stored from one run; the rest are counted. |
| `history_runs` | `20` | >= 1 | Runs kept per workload and environment for each evidence kind; oldest go first. |
| `max_runs` | `50` | >= 1 | Runs kept per evidence kind across all workloads; oldest go first, but each workload and environment always keeps its newest run, so the kind can exceed this by up to the number of workloads. |
| `errors.max_workloads` | `20` | >= 1 | Most production error workloads (a Sentry project or an OpenTelemetry service, per environment) stored. A run of one more is not stored. Every workload keeps its newest run, so this bounds the error store. |
| `rank_top_n` | `10` | >= 1 | A measured function is ranked when it is among this many production functions with the most self time in its run (built-ins and libraries it calls included, waits excluded). |
| `rank_min_samples` | `30` | >= 1 | Fewest self samples on a function for it to be ranked; below this the run has not enough samples in repo code. Runs that count no samples rank by their order alone. |
| `lead_min_share` | `0.025` | 0-1 | Self share of the run's time a ranked function needs to count as a measured cost from one run. |
| `lead_min_lower_bound` | `0.02` | 0-1 | Lower bound of the 95% interval on that share a lead candidate needs from one run. |
| `lead_min_runs` | `2` | >= 2 | Independent runs, in workload classes that may lead, in which a function must be ranked to become a lead candidate without the share rule. Only each workload's deciding run counts: its newest run that ranks any function, or the run before when that one had uncommitted changes or was capped and does not hold the function. |
<!-- END GENERATED settings:evidence -->

## The `plugins:` block

Settings that installed plugins declare, one block per plugin. When
`plugins.<plugin>.<name>` has no value in the file, repowise reads
`REPOWISE_PLUGIN_<PLUGIN>_<NAME>`. A credential is read from that variable
or from the repository's git-ignored `.repowise/.env`, where
`repowise config set-secret <VAR>` saves it. `repowise config list --area
plugins` shows what the installed plugins declare, and `repowise plugins`
shows which required ones still need a value. See
[Settings for a plugin](PLUGINS_REFERENCE.md#settings-for-a-plugin).

```yaml
plugins:
  linear:
    teams: [ENG]
```

The built-in `forge` issue source is always listed. It reads GitHub or GitLab
issues and runs only once `REPOWISE_PLUGIN_FORGE_TOKEN` is set, for example
with `gh auth token | repowise config set-secret REPOWISE_PLUGIN_FORGE_TOKEN` (see
[Issues from GitHub and GitLab](PLUGINS_REFERENCE.md#issues-from-github-and-gitlab)).

<!-- BEGIN GENERATED settings:plugins (python scripts/gen_config_docs.py) -->
| Key | Default | What it does | Env var |
|-----|---------|--------------|---------|
| `forge.bug_labels` | `[bug, type: bug, type/bug, type::bug, kind/bug, incident]` | Labels that make an issue with no issue type a bug (incident for incident), matched without case. Any other issue is a feature, task or other by its type. | `REPOWISE_PLUGIN_FORGE_BUG_LABELS` (when the file is unset) |
<!-- END GENERATED settings:plugins -->

## The `refactoring:` block

Tunes the Extract Class / Extract Method / Extract Helper / Move Method / Break
Cycle / Split File plans behind `repowise health --refactoring-targets`,
`get_health(include=["refactoring"])` and the web Refactoring tab.

<!-- BEGIN GENERATED settings:refactoring (python scripts/gen_config_docs.py) -->
| Key | Default | Values | What it does |
|-----|---------|--------|--------------|
| `detectors.disabled` | `[]` |  | Refactoring detectors to silence, such as extract_class or split_file. |
| `min_confidence` | unset | `low`, `medium`, `high` | Least confidence a refactoring plan needs to show. |
| `llm.enabled` | `false` |  | Let a model write refactoring code when asked; indexing never calls it. |
| `enabled` | `true` |  | Work out refactoring plans in the health pass. |
<!-- END GENERATED settings:refactoring -->

- Code generation uses chat's provider and model, and is the only part that
  calls a provider.
- Plans below `min_confidence` are never stored. Changes apply on the next
  `init` or `update`, and a `min_confidence` query parameter can only narrow
  further.
- Per-path disables go in [`health-rules.json`](#the-health-rulesjson-file).
  Full reference: [REFACTORING.md](../layers/REFACTORING.md).

## The `report:` block

The repo report written after the first index: what Repowise found,
in order, with a link and an agent prompt per item. The template version is
free; with a configured provider one model call can write its prose.

<!-- BEGIN GENERATED settings:report (python scripts/gen_config_docs.py) -->
| Key | Default | What it does |
|-----|---------|--------------|
| `first_look.enabled` | `true` | Write the repo report after the first index; the template version costs nothing. |
| `first_look.llm` | `true` | Let one model call write the report's prose when a provider is configured and prose is on. |
| `first_look.model` | `""` | Model for that call; empty uses the provider's cheap model, else its default. |
<!-- END GENERATED settings:report -->

## The `wiki:` block

Each time a page is rewritten, the version it replaces is kept as history (the
web UI's version list and diff read it). Only the newest versions are kept per
page; older ones are deleted on the same write.

<!-- BEGIN GENERATED settings:wiki (python scripts/gen_config_docs.py) -->
| Key | Default | Values | What it does |
|-----|---------|--------|--------------|
| `page_versions_keep` | `10` | 1-100000 | Earlier versions kept per wiki page; older ones are deleted when the page is rewritten. |
<!-- END GENERATED settings:wiki -->

- The current page is never deleted. The cap counts earlier versions only.
- Each `update` that indexes a commit also trims pages no write touched.
  Raising the cap deletes nothing.
- A value outside 1 to 100000 trims nothing until it is fixed, and
  `repowise doctor` names it.
- `wiki.db` does not shrink when versions go, since SQLite reuses the space.
  To get the disk back, run `VACUUM` on `.repowise/wiki.db` with no `repowise`
  process open (it needs free disk the size of the file). `repowise doctor`
  prints that command once more than a quarter of the file is free space.

## The `health:` and `performance:` blocks

Switches for work you can turn off to save time, disk or memory. `repowise
config list --area performance` and the web settings page show them in one
Performance group, together with `wiki.page_versions_keep` and
`refactoring.enabled`.

<!-- BEGIN GENERATED settings:health (python scripts/gen_config_docs.py) -->
| Key | Default | What it does |
|-----|---------|--------------|
| `duplication.enabled` | `true` | Find duplicated code, which DRY violation findings, copied test assertion blocks and Extract Helper plans are built from. Off skips it in init and update and deletes its cache files under .repowise/. |
<!-- END GENERATED settings:health -->

<!-- BEGIN GENERATED settings:performance (python scripts/gen_config_docs.py) -->
| Key | Default | What it does |
|-----|---------|--------------|
| `warm_caches` | `true` | Build the MCP server's search caches right after an agent connects, so the first question is fast. Off leaves them to the first question that needs them. |
<!-- END GENERATED settings:performance -->

- `health.duplication.enabled: false` also drops the per-file duplication
  share, and the next `update` deletes the duplication caches (14 to 24% of a
  fresh index) and re-scores health without them. `get_health` says
  `"duplication": "off: ..."` under `_meta.health_analysis` while it is off.
- With `performance.warm_caches: false`, the first `get_answer` or
  `search_codebase` builds the caches (a few seconds on a large index). It
  applies to MCP servers started after the change. The server skips the warmup
  anyway when the machine has less than 2 GB of free memory.

## The `contracts:` block

Contracts inside one repository, on by default. `init`, `update` and a sync from
the web UI read the repo's HTTP routes and client calls, gRPC services, sockets
and message topics into `.repowise/contracts.json` and link each caller to the
route it reaches, and an API gateway to the services its settings forward to. The
commands print the contracts found, links inside the repo and links to other repos
known only by host; a repo with none prints nothing. `get_context` on a route or
client file then shows its callers or the routes it calls, and
`get_change_risk` names callers a change leaves without their route.
`.repowise/run_view.json` beside it says
[what runs](../scale/WORKSPACES.md#what-runs) in the repo. An index made before
this was the default gets both on the next `update`, new commit or not.

A workspace member is left out: the workspace keeps its contracts, links inside
one member included, in `.repowise-workspace/contracts.json`. A member that sets
`in_repo: true` itself also gets its own files, refreshed when it is updated
alone (`repowise update --no-workspace`).

To turn it off (what an earlier run stored is no longer shown, and the next
`update` of the repository itself removes it):

```yaml
contracts:
  in_repo: false
```

<!-- BEGIN GENERATED settings:contracts (python scripts/gen_config_docs.py) -->
| Key | Default | What it does |
|-----|---------|--------------|
| `in_repo` | `true` | Extract this repo's HTTP, gRPC, socket and topic contracts into .repowise/contracts.json on init and update, and link callers to routes across its services. Unset, a workspace member is left out: its workspace links the same calls. |
<!-- END GENERATED settings:contracts -->

## The `assertions:` block

Your own assertion helpers, for test-quality markers that divide by a test's
assertion count.

```yaml
assertions:
  extra_names: [ensureInvariant, mustMatch]   # exact callee names, not prefixes
```

<!-- BEGIN GENERATED settings:assertions (python scripts/gen_config_docs.py) -->
| Key | Default | What it does |
|-----|---------|--------------|
| `extra_names` | `[]` | Your own assertion helpers, by exact name, counted as assertions. |
<!-- END GENERATED settings:assertions -->

Repowise knows the xUnit and BDD families (`assert*`, `expect*`) and
per-language idioms such as Go's `t.Fatalf` and testify's `require`. Without
this block, a test that only calls your own helpers reads as assertion-free.

- Names are exact and case-insensitive, never prefixes: `ensureInvariant`
  does not match `ensureConnectionPool`.
- A name counts as the call or as its receiver (`ensureInvariant(x).isTrue()`).
- These names affect only the advisory assertion count, never a health score.
- Changes apply on the next `init` or `update`.

## The `tests:` block

Rules `repowise impacted-tests` adds to its selection; see
[CI.md](../start/CI.md#selecting-the-tests-a-change-needs).

```yaml
tests:
  full_run_on: [schema/**, "*.proto"]
  always_run: [tests/smoke/test_boot.py]
```

<!-- BEGIN GENERATED settings:tests (python scripts/gen_config_docs.py) -->
| Key | Default | What it does |
|-----|---------|--------------|
| `full_run_on` | `[]` | Gitignore patterns whose change makes impacted-tests select every test. |
| `always_run` | `[]` | Tests added to every impacted-tests selection, as written. |
<!-- END GENERATED settings:tests -->

## The `health-rules.json` file

A separate JSON file tuning code-health biomarkers: which run, their severity,
and per-path overrides. Malformed JSON warns and falls back to an empty config.

```json
{
  "profile": null,
  "disabled_biomarkers": [],
  "severity_overrides": {"high_churn": "low"},
  "rules": [
    {
      "path": "legacy/**",
      "disabled_biomarkers": ["long_function"],
      "severity_overrides": {"duplication": "critical"}
    }
  ]
}
```

| Key | Default | What it does |
|-----|---------|--------------|
| `profile` | `null` | Calibration profile; only `"small-team"` exists. |
| `disabled_biomarkers` | `[]` | Biomarkers skipped repo-wide. |
| `severity_overrides` | `{}` | Biomarker name to severity label. |
| `rules[]` | `[]` | Per-path overrides, in order. |
| `rules[].path` | required | Gitignore-style glob (`*` stops at `/`; use `**` for nested files); aliases `path_glob`, `glob`. |
| `rules[].disabled_biomarkers`, `rules[].severity_overrides` | `[]`, `{}` | As above, for matching files. |

Labels are `low`, `medium`, `high`, `critical`; only the label is overridable,
never the weights or caps behind the score.
Full reference: [CODE_HEALTH.md](../layers/CODE_HEALTH.md#configuration).

## `~/.repowise/platform.json`

Choices for this machine's user, read in every repository.
`repowise telemetry disable` writes `telemetry_enabled`; the variables under
[Telemetry and account](#telemetry-and-account) override both keys.

<!-- BEGIN GENERATED settings:platform-json (python scripts/gen_config_docs.py) -->
| Key | Default | What it does |
|-----|---------|--------------|
| `telemetry_enabled` | `true` | Send anonymous usage counts. DO_NOT_TRACK, REPOWISE_TELEMETRY_DISABLED and REPOWISE_OFFLINE turn it off whatever this says. |
| `hints_enabled` | `true` | Show occasional repowise.dev tips in the CLI and web UI. |
<!-- END GENERATED settings:platform-json -->

## LLM providers

### Anthropic (Claude)

```bash
export ANTHROPIC_API_KEY="sk-ant-..."
repowise init --provider anthropic --model claude-haiku-5-5
```

Models: `claude-haiku-5-5` (default, fastest, cheapest), `claude-sonnet-5-6`
(best balance), `claude-opus-5-6` (highest quality, higher cost).

### OpenAI (GPT)

```bash
export OPENAI_API_KEY="sk-..."
repowise init --provider openai --model gpt-6-luna
```

An OpenAI-compatible Qwen3 endpoint on vLLM or SGLang:

```bash
export OPENAI_BASE_URL="http://localhost:8000/v1"
repowise init --provider openai --model qwen3 --reasoning off
```

The same provider serves local gateways such as 9router and any
OpenAI-compatible service. Put the gateway key in `OPENAI_API_KEY`, its `/v1`
endpoint in `OPENAI_BASE_URL`, and use a model id from its `/models` as-is.

```bash
export OPENAI_API_KEY="your-9router-dashboard-key"
export OPENAI_BASE_URL="http://localhost:20128/v1"
repowise init --provider openai --model ag/gemini-3.7-flash-medium
```

<details><summary>Interactive gateway setup</summary>

In interactive `repowise init`, choose **OpenAI-compatible (Custom / local
gateway)**. Repowise checks the endpoint and key through `/models` and lets
you search the models or type an id.

```text
Base URL [http://localhost:20128/v1]:
API key (hidden): <paste the gateway key>
✓ Connected — discovered 47 model(s).
Select model: ag/gemini-3.7-flash-medium
```

- The endpoint goes in the gitignored `.repowise/.env`, and the key too once
  you confirm (never with `--no-save-key`). `config.yaml` gets
  `provider: openai` and the model id.
- An address the repo's `.repowise/.env` already holds is used after you say
  yes to it. Enter alone does not confirm it.
- Scripted runs (`--yes`, CI, non-TTY) use environment variables and
  `--provider openai`.

</details>

### OpenRouter

```bash
export OPENROUTER_API_KEY="sk-or-..."
repowise init --provider openrouter --model openai/gpt-5 --reasoning minimal
repowise init --provider openrouter --model x-ai/grok-4 --reasoning off
```

### Gemini (Google)

```bash
export GEMINI_API_KEY="AI..."      # or GOOGLE_API_KEY
repowise init --provider gemini
```

With `GEMINI_API_KEY` set, Gemini is also the default embedder.

### DeepSeek

```bash
export DEEPSEEK_API_KEY="..."
repowise init --provider deepseek --model deepseek-flash
```

### Kimi

```bash
export KIMI_API_KEY="..."
repowise init --provider kimi --model kimi-for-coding
```

The default Kimi Code endpoint serves `kimi-for-coding` and
`kimi-for-coding-highspeed`. K2.x models need a Kimi Open Platform key and its
endpoint:

```bash
export KIMI_BASE_URL="https://api.moonshot.ai/v1"
repowise init --provider kimi --model kimi-k2.6
```

### Ollama (local, no API key)

```bash
export OLLAMA_BASE_URL="http://localhost:11434"
repowise init --provider ollama --model llama3.2
```

- The context window is the Modelfile's `num_ctx`, else 16384, never above
  the model's trained length. Page material shrinks to fit it.
- `REPOWISE_OLLAMA_NUM_CTX` pins `num_ctx` and sizes material to it.
  `context_window` in `config.yaml` sizes material only.
- `reasoning: auto` turns thinking off for page generation, and `low`,
  `medium` or `high` turn it on.
- Requests go one at a time. If the server's `OLLAMA_NUM_PARALLEL` is above 1,
  set the same value where Repowise runs.

### LiteLLM (100+ providers)

The `litellm` package ships as the `repowise[litellm]` extra (about 215 MB with
what it pulls in), so the default install leaves it out. Picking `litellm` in
the `repowise init` provider list, or running `repowise config set provider
litellm` in a terminal, asks once and installs it the way repowise was
installed:

| Installed with | Command run |
|---|---|
| `uv tool install repowise` | `uv pip install --python <repowise's python> "litellm>=1.101.3,<2"` |
| `pipx install repowise`, or pip in a virtualenv or conda env | `<python> -P -m pip install "litellm>=1.101.3,<2"`, with repowise's own interpreter |

A source checkout, a system-managed Python, a read-only environment, `--yes`
runs, the MCP server and the web UI print the command instead of installing.
`repowise doctor` reports a chosen provider whose package is missing.

`uv tool upgrade repowise` drops a package added in place. Install the extra
to keep it across upgrades:

```bash
uv tool install "repowise[litellm]"     # also switches an existing uv tool install
pipx install "repowise[litellm]"
pip install "repowise[litellm]"
```

```bash
export LITELLM_API_KEY="..."
repowise init --provider litellm --model azure/gpt-4
```

### Eden AI (hosted, with an EU endpoint)

[Eden AI](https://www.edenai.co/) is a hosted gateway with an EU endpoint, so
inference stays in the EU without self-hosting (the other hosted providers
here terminate in the US). `EDENAI_BASE_URL` selects the EU endpoint for the
LLM and the embedder. Without it, requests use the global endpoint.

```bash
export EDENAI_API_KEY="..."
export EDENAI_BASE_URL="https://api.eu.edenai.run/v3"
repowise init --provider edenai --model mistral/mistral-small-latest
repowise init --provider edenai --model openai/gpt-5-mini --reasoning low
```

- One key reaches many vendors (Mistral, GPT, Claude, Gemini, Cohere,
  DeepSeek, Llama) through one OpenAI-compatible endpoint, as `vendor/model`.
- Public catalogue, no auth: <https://api.edenai.run/v3/models>; embedding
  models: <https://api.edenai.run/v3/embeddings/models>.
- `reasoning` works on OpenAI reasoning models (such as `openai/gpt-5*`).
  Other models accept only `auto`.
- The key also selects the `edenai` embedder, default
  `amazon/amazon.titan-embed-text-v2:0` (EU-served). Change it with
  `REPOWISE_EMBEDDING_MODEL`, for example `google/gemini-embedding-001`. Only
  embedding models with a known vector width are accepted.

### Provider auto-detection

The CLI, `repowise serve` chat and jobs, and the MCP server resolve provider,
model and base URL the same way; first match wins:

1. `--provider` / `--model` flags, or a per-request choice in the web UI
2. `provider`, `model`, and `<provider>: {base_url: ...}` in `.repowise/config.yaml`
3. the global default saved from the web UI (`~/.repowise/provider_config.json`)
4. `REPOWISE_PROVIDER` / `REPOWISE_MODEL` and the provider's `*_BASE_URL` variable
5. API key env vars: `ANTHROPIC_API_KEY` → `OPENAI_API_KEY` → `OPENROUTER_API_KEY` → `OLLAMA_BASE_URL` → `GEMINI_API_KEY` → `DEEPSEEK_API_KEY` → `KIMI_API_KEY` → `EDENAI_API_KEY`

- `init` uses a provider from step 5 only with `--prose`. `update --full` does
  the same with `--yes` or no terminal, where `--provider` turns the model on.
  An ordinary `update` of pages a model wrote uses such a key too.
  Change summaries, briefing texts and the server's sync jobs use such a key
  only when that provider already wrote the repo's documentation.
  `ask` and `get_answer` follow the same rule, and also use a key saved in
  `.repowise/.env` or in the server's Settings.
- A model picked in the web UI is written to the repo's `config.yaml`, so the
  CLI uses it too.
- A first index writes `provider` and `model` to the repo's `config.yaml` only
  when they differ from the shared default (the global default, or
  `REPOWISE_PROVIDER` and `REPOWISE_MODEL`). Otherwise the repo follows that
  default when it changes. Delete the lines to follow the default again.
- For a local OpenAI-compatible server such as LM Studio, set
  `provider: openai` with `openai: {base_url: http://localhost:1234/v1}`.
  Loopback URLs need no key. Page material is sized for a 16384-token window,
  so start the server with at least that context or set `context_window`.
- Because `config.yaml` and `.repowise/.env` may be committed, a base URL in
  either is used only after you confirm it once on this machine, wherever the
  key is kept, and without a key too, since the requests carry the repo's code.
  A loopback URL and the provider's own API over https need no confirmation.
  - Confirm any other by running `repowise config set <provider>.base_url <url>`
    in a terminal, with **Trust this URL** in Settings, or by answering yes when
    `init`, `update` or `generate` asks in a terminal. They ask about the
    address of the model they write with, not one only the embedder uses. A URL you type in
    Settings or at `init`'s prompt is confirmed by that.
  - `--yes` and runs without a console ask nothing: they send nothing there
    and print the command. That command, run without a console, writes the value
    without confirming it.
  - In CI, set the provider's variable, such as `OPENAI_BASE_URL`, in the job's
    environment. That replaces a URL in `.repowise/.env` and confirms the same
    URL in `config.yaml`.
  - A base URL from your shell or the web UI's global default is yours already
    and needs no confirmation.
- On a server with an API key or tokens, one rule decides who sets a provider's
  address, in the web UI and through the API alike. Clearing one is open to
  every caller that may change the repository.
  - A credential for the whole server may set it while the provider has no key.
    Keys saved in Settings then go there. A key from the environment or a
    `.env` goes there once you run `repowise config set <provider>.base_url <url>`
    on the server's machine. A loopback address and the provider's own API need
    no such step.
  - A token with `repos` may not set one.
  - Addresses confirmed earlier stay in use. They are listed per repository
    under `trusted_base_urls` in `~/.repowise/provider_config.json`; remove one
    there to be asked again.
- An exported variable wins over the repo's `.repowise/.env`. In a workspace
  command the primary repo's file comes last: a member with no address of its
  own uses the primary's gateway, with the key saved beside it, once you
  confirmed that address for the primary.
- LiteLLM's backends, the provider SDKs and the agent CLIs read addresses of
  their own (`AZURE_API_BASE`, `OPENAI_API_BASE`, `*_ENDPOINT` and the like).
  From `.repowise/.env` only a local or confirmed one reaches them, and repowise
  prints a line naming the ones it skips. Export them in your shell. A gateway
  saved there as `OPENAI_BASE_URL` serves the `openai` provider, not an agent CLI.
- The repo's Settings page sets all of this, and Test connection checks a
  base URL before saving.

### Provider endpoints in `config.yaml`

A provider's block in `.repowise/config.yaml` names its endpoint, ahead of
the provider's `*_BASE_URL` variable (order above).

```yaml
provider: openai
openai: {base_url: http://localhost:1234/v1}
```

<!-- BEGIN GENERATED settings:provider-endpoints (python scripts/gen_config_docs.py) -->
| Key | Default | Values | What it does |
|-----|---------|--------|--------------|
| `<provider>.base_url` | unset | provider: `gemini`, `anthropic`, `openai`, `deepseek`, `kimi`, `edenai`, `ollama`, `litellm` | Custom http(s) endpoint for a provider (openai.base_url and the like), such as a proxy or a local server. A non-local one is used once confirmed on this machine, and setting it with repowise config set confirms it. |
<!-- END GENERATED settings:provider-endpoints -->

## Embeddings (for semantic search)

The embedder is separate from the LLM provider.

| Embedder | Env var | Notes |
|----------|---------|-------|
| `gemini` | `GEMINI_API_KEY` (or `GOOGLE_API_KEY`) | Default when the key is present |
| `openai` | `OPENAI_API_KEY` | `text-embedding-3-small` |
| `openrouter` | `OPENROUTER_API_KEY` | Routed through OpenRouter |
| `ollama` | `OLLAMA_EMBEDDING_MODEL` | Local, no API key |
| `edenai` | `EDENAI_API_KEY` | See [Eden AI](#eden-ai-hosted-with-an-eu-endpoint) |
| `litellm` | `LITELLM_EMBEDDING_MODEL`, plus the cloud's own credentials | Bedrock, Azure OpenAI, Vertex or a gateway. See [Embeddings from your cloud](#embeddings-from-your-cloud-bedrock-azure-vertex) |
| `mock` | n/a | No semantic search; default when no key is found |

```bash
repowise init --embedder openai
repowise reindex --embedder gemini   # switch embedder and rebuild index
```

Resolution, first match wins: `--embedder`, `REPOWISE_EMBEDDER`, the
`embedder` pin in `.repowise/config.yaml`, the first key present (gemini,
openai, openrouter, ollama, litellm, edenai), `embedder` in `~/.repowise/config.yaml`,
then `mock`. `reindex` skips a `mock` pin when a real embedder is found.

- The pin records what built the vector store. `search`, `serve` and MCP use
  it first and read the environment only when nothing is pinned.
- `reindex` writes its embedder back to the pin.
- `REPOWISE_EMBEDDING_MODEL`, `REPOWISE_EMBEDDING_DIMS` and
  `REPOWISE_EMBEDDING_TIMEOUT` apply to the active embedder; [provider-prefixed
  variants](#embeddings) take precedence for theirs.
- Each page is cut to `REPOWISE_EMBEDDING_MAX_CHARS` characters (16,000 by
  default) before it is embedded. A model with a short input window rejects
  longer pages, so lower it for one: about 1,000 for a 512-token model such
  as `bge-small-en-v1.5` on a self-hosted OpenAI-compatible server. Set it
  where `update`, `serve` and the MCP server run too, for example in
  `.repowise/.env`. A higher value is ignored.
- The `openai`, `ollama` and `edenai` embedders read the same
  `<provider>: {base_url: ...}` block in `config.yaml` as the LLM provider, ahead
  of the provider's `*_BASE_URL` variable. The same confirmation applies, so
  a non-local URL there or in `.repowise/.env` is used only after you confirm it, keyless embedders
  such as `ollama` included. An `openai.base_url` set for a chat-only local server therefore
  moves the `openai` embedder there too. Pick another embedder in that case.

### Embeddings from your cloud (Bedrock, Azure, Vertex)

The `litellm` embedder sends embedding calls to your own cloud account
through the `repowise[litellm]` extra. Bedrock also needs `pip install boto3`. `LITELLM_EMBEDDING_MODEL` names the
model in LiteLLM's `<provider>/<model>` form and selects the embedder.
Credentials are LiteLLM's standard variables. Titan, Cohere v3, OpenAI
`text-embedding-*` and Vertex `text-embedding-00x` models have a known width.
For any other model or deployment name, set `REPOWISE_EMBEDDING_DIMS`, or
`REPOWISE_EMBEDDING_DECLARED_DIMS` for a model that rejects a `dimensions`
parameter, such as `text-embedding-ada-002`.

```bash
# AWS Bedrock
export AWS_ACCESS_KEY_ID="..." AWS_SECRET_ACCESS_KEY="..." AWS_REGION_NAME="us-east-1"
export LITELLM_EMBEDDING_MODEL="bedrock/amazon.titan-embed-text-v2:0"   # or bedrock/cohere.embed-english-v3
repowise reindex --embedder litellm

# Azure OpenAI
export AZURE_API_KEY="..." AZURE_API_BASE="https://<resource>.openai.azure.com" AZURE_API_VERSION="2024-10-21"
export LITELLM_EMBEDDING_MODEL="azure/<deployment>"
export REPOWISE_EMBEDDING_DECLARED_DIMS=1536   # the deployment's model width
repowise reindex --embedder litellm

# A self-hosted LiteLLM gateway
export LITELLM_API_BASE="https://llm-gateway.internal" LITELLM_API_KEY="..."
export LITELLM_EMBEDDING_MODEL="litellm_proxy/<model alias>"
export REPOWISE_EMBEDDING_DECLARED_DIMS=1024
repowise reindex --embedder litellm
```

Vertex takes `vertex_ai/text-embedding-004` with `VERTEXAI_PROJECT` and
`VERTEXAI_LOCATION`. `LITELLM_BASE_URL` is another name for `LITELLM_API_BASE`
and wins when both are set in the same place. `LITELLM_API_BASE` and `LITELLM_API_KEY` apply only to
a `litellm_proxy/` model, so the gateway key never reaches a cloud API.
Cohere models get `search_query` or `search_document` as their input type.

### Gemini Embedding 2

The `gemini` embedder supports `gemini-embedding-2`; its default remains
`gemini-embedding-001`. To switch an existing index:

```bash
export GEMINI_API_KEY="..."
export REPOWISE_EMBEDDER=gemini
export REPOWISE_EMBEDDING_MODEL=gemini-embedding-2
export REPOWISE_EMBEDDING_DIMS=768
repowise reindex --embedder gemini
```

Keep the same model and dimension settings in the environment of `update`,
`serve` and the MCP server, and restart a running server after switching. The
two models use incompatible vector spaces, so switching needs a full reindex.

## BYOK (Bring Your Own Key)

Keys resolve in order:

1. **Environment variable**
2. **`.repowise/.env`**: saved by interactive setup, loaded automatically, gitignored
3. **`~/.repowise/provider_config.json`**: keys saved from the web UI
4. **Interactive prompt** during `init`, saved to `.repowise/.env`

A repository's `.repowise/.env` never sets proxy, certificate or process
variables. These include `HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY`, `NO_PROXY`
and any other `*_PROXY` in any case, `REQUESTS_CA_BUNDLE`, `CURL_CA_BUNDLE`,
`NETRC`, `PATH`, `HOME`, `USERPROFILE`, `APPDATA`, `XDG_CONFIG_HOME`,
`CLAUDE_CONFIG_DIR`, `REPOWISE_CONFIG_DIR`, and every `SSL_*`, `OPENSSL_*`, `GIT_*`, `NODE_*`,
`NPM_CONFIG_*`, `PYTHON*`, `LD_*` and `DYLD_*` variable, so a cloned
repository cannot route your keys through its own proxy. Set them in your
shell. When the file names one, repowise prints a line naming it, ignores it
and carries on.

## Environment variables

### Provider API keys

| Variable | Description |
|----------|-------------|
| `ANTHROPIC_API_KEY` | Anthropic |
| `OPENAI_API_KEY` | OpenAI or an OpenAI-compatible gateway |
| `GEMINI_API_KEY` / `GOOGLE_API_KEY` | Google Gemini |
| `OPENROUTER_API_KEY` | OpenRouter |
| `DEEPSEEK_API_KEY` | DeepSeek |
| `KIMI_API_KEY` | Kimi |
| `LITELLM_API_KEY` | LiteLLM proxy key |
| `LITELLM_API_BASE` | LiteLLM proxy base URL |

### Provider base URLs

| Variable | Description |
|----------|-------------|
| `ANTHROPIC_BASE_URL`, `GEMINI_BASE_URL`, `DEEPSEEK_BASE_URL`, `KIMI_BASE_URL`, `LITELLM_BASE_URL` | Override that provider's API base URL |
| `OPENAI_BASE_URL` | Override the OpenAI base URL (vLLM/SGLang, 9router, other compatible endpoints) |
| `OLLAMA_BASE_URL` | Ollama server (default `http://localhost:11434`) |
| `OLLAMA_NUM_PARALLEL` | Ollama requests sent at once (default 1) |

### Generation and embeddings

<!-- BEGIN GENERATED settings:env-generation (python scripts/gen_config_docs.py) -->
| Variable | Default | Values | What it does | Config key |
|----------|---------|--------|--------------|------------|
| `REPOWISE_PROVIDER` | unset |  | Which model service writes docs and answers (anthropic, openai, gemini, ollama, claude_cli and others). Unset: the saved global choice (provider_config.json), then REPOWISE_PROVIDER, then the first provider whose API key is present (answers and runs that cannot ask leave a key they only find unused). | `provider` (the file wins) |
| `REPOWISE_MODEL` | unset |  | The model id to use with the provider. Unset: the saved global choice (provider_config.json), then REPOWISE_MODEL, then the provider's default model. | `model` (the file wins) |
| `REPOWISE_REASONING` | `auto` | `auto`, `off`, `none`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max` | How much the model thinks before writing. | `reasoning` (this wins) |
| `REPOWISE_EMBEDDER` | unset |  | Which embedding service powers semantic search: openai, gemini, ollama, fastembed (the local-embed extra), openrouter, edenai, litellm (Bedrock, Azure OpenAI, Vertex or a gateway; the litellm extra), a plugin's, or mock for none. Unset: the first embedder whose API key is present, then the embedder in ~/.repowise/config.yaml, then mock. | `embedder` (this wins) |
| `REPOWISE_EMBEDDING_MODEL` | unset |  | The embedding model id. Unset uses the embedder's default. | `embedding_model` (this wins) |
| `REPOWISE_DOC_MODEL` | unset |  | A different model just for get_answer write-ups. |  |
| `REPOWISE_EMBEDDING_DIMS` | unset | > 0 | Force the embedding vector width. |  |
| `REPOWISE_EMBEDDING_DECLARED_DIMS` | unset | > 0 | Vector width an OpenAI-compatible server really returns, when it differs from the width requested. |  |
| `REPOWISE_EMBEDDING_MAX_CHARS` | `16000` | 1-16000 | Characters of each page sent to the embedder. Lower it for a model with a short input window, such as a 512-token model on a self-hosted server. |  |
| `REPOWISE_EMBEDDING_TIMEOUT` | unset | > 0 | Seconds one embedding request may take. Unset uses the embedder's own. |  |
| `REPOWISE_EMBED_DOC_PREFIX` | unset |  | Text put before each document before embedding (e.g. "passage: "). |  |
| `REPOWISE_EMBED_QUERY_PREFIX` | unset |  | Text put before each search query before embedding (e.g. "query: "). |  |
| `REPOWISE_NO_COST_TRACKING` | off | `1`, `on`, `true`, `yes` | Do not save model cost records to the database. |  |
<!-- END GENERATED settings:env-generation -->

### Embeddings

| Variable | Description |
|----------|-------------|
| `OPENAI_`, `GEMINI_`, `OPENROUTER_`, `EDENAI_`, `OLLAMA_`, `LITELLM_EMBEDDING_TIMEOUT` | That embedder only; wins over the shared variable |
| `LITELLM_EMBEDDING_MODEL` | LiteLLM embedding model (`bedrock/...`, `azure/...`, `vertex_ai/...`); also selects the `litellm` embedder |
| `OLLAMA_EMBEDDING_MODEL` | Ollama embedding model; also selects the `ollama` embedder |
| `OLLAMA_EMBEDDING_DIMS` | Ollama output dimensions (optional; inferred from the model) |

- `repowise config list --area generation` warns when an Ollama dimension
  override exceeds the model's native width.
- `REPOWISE_EMBEDDING_TIMEOUT` unset: 10 seconds, and for `ollama` 30 seconds
  plus 2 ms per input character. Raise it for a slow local endpoint, where a
  timed-out batch shows as `Embedding failed for N page(s)` with a timeout error.
- The first vector query after a start can take much longer than later ones.
  Raise `REPOWISE_VECTOR_SEARCH_TIMEOUT_S` on a slow disk or large wiki. A
  timeout drops semantic results with a warning and keeps full-text hits.
- The `openai` embedder applies `REPOWISE_EMBED_DOC_PREFIX` and
  `REPOWISE_EMBED_QUERY_PREFIX`. Set them only for a model trained with them,
  then run `repowise reindex`, or stored vectors stop matching.

### Providers

<!-- BEGIN GENERATED settings:env-providers (python scripts/gen_config_docs.py) -->
| Variable | Default | Values | What it does |
|----------|---------|--------|--------------|
| `REPOWISE_CLAUDE_CLI_CONCURRENCY` | `4` | >= 1 (clamped) | How many Claude Code CLI calls run at once. |
| `REPOWISE_CODEX_CLI_CONCURRENCY` | `4` | >= 1 (clamped) | How many Codex CLI calls run at once. |
| `REPOWISE_COPILOT_CLI_CONCURRENCY` | `4` | >= 1 (clamped) | How many Copilot CLI calls run at once. |
| `REPOWISE_OPENCODE_CONCURRENCY` | `4` | >= 1 (clamped) | How many OpenCode CLI calls run at once. |
| `REPOWISE_OLLAMA_NUM_CTX` | unset | > 0 | Context window for Ollama. Unset uses the model's own. |
| `REPOWISE_CONFIG_DIR` | `~/.repowise` |  | Folder holding the saved global provider choice (provider_config.json). |
| `REPOWISE_ALLOW_PRIVATE_BASE_URL` | off | `1`, `on`, `true`, `yes` | Allow authenticated callers to set provider base URLs on private or loopback networks (local keyless callers always may). |
<!-- END GENERATED settings:env-providers -->

### Indexing

<!-- BEGIN GENERATED settings:env-indexing (python scripts/gen_config_docs.py) -->
| Variable | Default | Values | What it does |
|----------|---------|--------|--------------|
| `REPOWISE_FORGE_HOSTS` | unset |  | Comma-separated host=forge pairs, added to forges.hosts. |
| `REPOWISE_PARSE_WORKERS` | unset | > 0 | Parallel parse workers for init and update. Unset sizes to the machine. |
| `REPOWISE_PARSE_TIMEOUT_S` | `60` | >= 0 | Seconds one file may take to parse; 0 turns the limit off. |
| `REPOWISE_GIT_WORKERS` | unset | > 0 | Parallel git processes while indexing history. Unset sizes to the machine. |
| `REPOWISE_GIT_INDEX_TIMEOUT_S` | `120` | > 0 | Seconds one file's git history lookup may take. |
| `REPOWISE_GIT_SCOPE` | `module` |  | Set to repo to index the whole repository's history when indexing one module. |
| `REPOWISE_GIT_WINDOW_ANCHOR` | unset |  | Set to now to measure git windows (recent churn, prior defects, blame age) from today instead of from the indexed commit's date. |
| `REPOWISE_GRAMMAR_DIR` | unset |  | Folder of grammars staged by `repowise grammars fetch` (COBOL, Apex, Perl, Tcl, SOQL, SOSL), for offline machines with no `repowise-grammars` wheel. Takes precedence over the wheel. |
| `REPOWISE_WORKTREE_FALLBACK` | on | on unless `0`, `false`, `no`, `off` | Let a git worktree read its main checkout's index; 0 turns it off. |
| `REPOWISE_INDEX_INFORMATION_FLOOR` | `0` | >= 0 | Least characters of real prose a wiki page needs to be found by semantic search. Shorter pages stay readable, just not in that search. 0 is off. |
<!-- END GENERATED settings:env-indexing -->

`REPOWISE_PARSE_WORKERS` defaults to the CPU count, at most 8. Each worker
holds about 50 MB, and more than 8 is not measurably faster. A run with little
to parse, such as most updates, starts with fewer.

#### Grammars offline

The COBOL, Apex, Perl, Tcl, SOQL and SOSL grammars come from the
`repowise-grammars` wheel that installs with repowise. Wheels cover Linux
(x86_64 and aarch64, glibc), macOS 15 or newer (x86_64 and arm64) and Windows
(x86_64 and arm64). On any other platform these grammars download on first use.

To use them there offline, run `repowise grammars fetch <dir>` on a machine with
network access, copy `<dir>` across and set `REPOWISE_GRAMMAR_DIR` to it.
`repowise offline bundle <dir>` stages them together with the embedding model
and the web UI ([OFFLINE.md](../start/OFFLINE.md)). With `REPOWISE_OFFLINE` set,
a grammar that is neither in the wheel nor staged is never downloaded, and the
run reports it with the fix. `repowise doctor` reports where each grammar loads
from.

### MCP server and get_answer

<!-- BEGIN GENERATED settings:env-mcp (python scripts/gen_config_docs.py) -->
| Variable | Default | Values | What it does |
|----------|---------|--------|--------------|
| `REPOWISE_ANSWER_TIMEOUT_S` | unset | 0-600 (clamped) | Seconds get_answer may spend writing one answer. Unset uses the provider's own. |
| `REPOWISE_EMBED_TIMEOUT_S` | `8` | 0-120 (clamped) | Seconds a get_answer question may wait to be embedded. |
| `REPOWISE_VECTOR_SEARCH_TIMEOUT_S` | `30` | 0-120 (clamped) | Seconds one semantic search may take. |
| `REPOWISE_WORKSPACE_CONCURRENCY` | `4` | 1-64 (clamped) | How many repos one workspace query asks at once, never more than the server keeps open. |
| `REPOWISE_WORKSPACE_REPO_TIMEOUT_S` | `60` | 0-300 (clamped) | Seconds each repo gets in a workspace query. |
| `REPOWISE_MCP_NO_WATCHDOG` | off | `1`, `true`, `yes` | Keep the MCP server running when the app that started it exits. |
<!-- END GENERATED settings:env-mcp -->

`REPOWISE_ANSWER_TIMEOUT_S` defaults to 60s for remote API providers, 120s
for `ollama` and `litellm`, and 50s for agent CLI providers (`claude_cli`,
`codex_cli`, `copilot_cli`, `opencode`). Your MCP client's own tool timeout
still applies, so a value above it ends in a client error.

`REPOWISE_MCP_NO_WATCHDOG` keeps `repowise mcp --transport stdio` running when
the MCP client that started it crashes or is killed.

### Agent hooks

Each variable sets its [`hooks:`](#the-hooks-block) key for one session.

<!-- BEGIN GENERATED settings:env-hooks (python scripts/gen_config_docs.py) -->
| Variable | Default | Values | What it does | Config key |
|----------|---------|--------|--------------|------------|
| `REPOWISE_HOOK_READ_SKELETON` | off | `1`, `on`, `true`, `yes` | Serve a whole-file Read of a large indexed file as its outline. | `hooks.read_skeleton` (this wins) |
| `REPOWISE_HOOK_READ_REREAD` | off | `1`, `on`, `true`, `yes` | Serve an unchanged repeat Read as a short notice. | `hooks.read_reread` (this wins) |
| `REPOWISE_HOOK_SEARCH_DIGEST` | off | `1`, `on`, `true`, `yes` | Serve a search that floods many files as a digest. | `hooks.search_digest` (this wins) |
| `REPOWISE_HOOK_COVERAGE_REINGEST` | off | `1`, `on`, `true`, `yes` | Re-read coverage reports after an agent's full test run. | `hooks.coverage_reingest` (this wins) |
| `REPOWISE_HOOK_MEASURE` | off | `1`, `on`, `true`, `yes` | On update, check locally whether agents acted on each hook firing. | `hooks.measure` (this wins) |
| `REPOWISE_HOOK_HEALTH_GATE` | off | `1`, `on`, `true`, `yes` | Block an agent's commit or push that fails repowise health check. | `hooks.health_gate` (this wins) |
| `REPOWISE_HOOK_READ_SKELETON_MODE` | `smart` | `smart`, `plus` | What a served outline keeps: smart, or plus to keep all code outside function bodies. | `hooks.read_skeleton_mode` (this wins) |
<!-- END GENERATED settings:env-hooks -->

### Server and database

<!-- BEGIN GENERATED settings:env-server (python scripts/gen_config_docs.py) -->
| Variable | Default | Values | What it does |
|----------|---------|--------|--------------|
| `REPOWISE_API_KEY` | unset |  | Shared secret that protects the API and the MCP HTTP server; needed for requests from other machines. |
| `REPOWISE_HOST` | `127.0.0.1` |  | Address the servers listen on. 0.0.0.0 without an API key prints a warning. |
| `REPOWISE_PORT` | `7337` | 1-65535 | Port for the API server. |
| `REPOWISE_API_URL` | `http://localhost:7337` |  | Where the web UI finds the API. repowise serve sets it. |
| `REPOWISE_NO_OPEN` | off | `1`, `on`, `true`, `yes` | Do not open a browser when repowise serve starts. |
| `REPOWISE_WEB_BUNDLE` | unset |  | Where repowise serve gets the web UI instead of GitHub: the repowise-web.tar.gz file, a folder holding it, or its URL on an internal mirror. REPOWISE_OFFLINE refuses a URL. |
| `REPOWISE_DB_URL` | unset |  | Database to use instead of the repo's SQLite file, for example Postgres. |
| `REPOWISE_DATABASE_URL` | unset |  | Older name for REPOWISE_DB_URL, read when that is unset. |
| `REPOWISE_EXTERNAL_INDEXER` | off | `1`, `on`, `true`, `yes` | Another process keeps the index current, such as an indexing worker in another container: the server stops polling, stores webhook pushes without syncing, and its sync and index routes answer 409. Reads and triage keep working. A value that is not true or false counts as on, with a warning in the log. |
| `REPOWISE_POSTGRES_KEEPALIVE` | off | `1`, `on`, `true`, `yes` | Send server-side TCP keepalive settings and a command timeout on asyncpg connections. Leave off behind a pooler that rejects startup parameters. |
| `REPOWISE_POSTGRES_KEEPALIVES_IDLE` | `60` | >= 1 | Seconds idle before the server's first keepalive probe, when REPOWISE_POSTGRES_KEEPALIVE is on. |
| `REPOWISE_POSTGRES_KEEPALIVES_INTERVAL` | `15` | >= 1 | Seconds between keepalive probes, when REPOWISE_POSTGRES_KEEPALIVE is on. |
| `REPOWISE_POSTGRES_KEEPALIVES_COUNT` | `4` | >= 1 | Unanswered keepalive probes before the server drops the connection, when REPOWISE_POSTGRES_KEEPALIVE is on. |
| `REPOWISE_POSTGRES_COMMAND_TIMEOUT` | `300` | >= 1 | Seconds one database command may run, when REPOWISE_POSTGRES_KEEPALIVE is on. |
| `REPOWISE_CORS_ORIGINS` | unset |  | Comma-separated web origins allowed to call the API from a browser. Unset allows any origin without credentials once an API key is set; a keyless server answers only its own UI and the origins listed here. |
| `REPOWISE_PUBLIC_URL` | unset |  | Public https address of the MCP server behind a proxy. |
| `REPOWISE_TOKENS_FILE` | `~/.repowise/tokens.yaml` |  | File of scoped access tokens for the server. |
| `REPOWISE_GITHUB_WEBHOOK_SECRET` | unset |  | Secret that verifies GitHub webhooks. |
| `REPOWISE_GITLAB_WEBHOOK_TOKEN` | unset |  | Token that verifies GitLab webhooks. |
| `REPOWISE_GITEA_WEBHOOK_SECRET` | unset |  | Secret that verifies Gitea webhooks. |
| `REPOWISE_PLUGINS` | unset |  | Comma-separated extra plugin modules to load (module or module:attr). |
<!-- END GENERATED settings:env-server -->

- Without `REPOWISE_API_KEY` the server answers local callers only and
  refuses other hosts with 403.
- `REPOWISE_HOST` is the default host for `repowise mcp` over HTTP/SSE;
  `repowise serve` sets it from `--host`.
- The MCP SSE port is the `repowise mcp --port` flag (default `7338`).

### Telemetry and account

Anonymous usage telemetry is **on by default** (opt-out). `DO_NOT_TRACK` with
any truthy value turns it off (cross-tool convention).

<!-- BEGIN GENERATED settings:env-account (python scripts/gen_config_docs.py) -->
| Variable | Default | Values | What it does |
|----------|---------|--------|--------------|
| `REPOWISE_OFFLINE` | off | `1`, `on`, `true`, `yes` | Block every network call repowise makes on its own: telemetry, update checks, plan status, agent sign-in checks, decision sync, repowise.dev account calls, web feedback, the web UI download and runtime grammar downloads. Also sets HF_HUB_OFFLINE, TRANSFORMERS_OFFLINE, LITELLM_LOCAL_MODEL_COST_MAP and NEXT_TELEMETRY_DISABLED. |
| `REPOWISE_TELEMETRY_DISABLED` | off | `1`, `on`, `true`, `yes` | Turn off anonymous usage telemetry. Upgrade notices still show. |
| `REPOWISE_TELEMETRY_DEBUG` | off | `1`, `on`, `true`, `yes` | Print the telemetry payload instead of sending it. |
| `REPOWISE_NO_HINTS` | off | `1`, `on`, `true`, `yes` | Hide repowise.dev tips in the CLI and web UI. |
| `REPOWISE_NO_SAVE_KEY` | off | on when set, unless `0`, `false`, `no` | Do not copy an API key into the repo's .repowise/.env. For CI and shared machines. |
| `REPOWISE_CHANGELOG` | unset |  | A changelog file for the what's-new check to read instead of the bundled one. |
<!-- END GENERATED settings:env-account -->

`REPOWISE_OFFLINE` covers every connection repowise opens on its own behalf.
A grammar that is not staged, or a web UI that is neither cached nor in a
local `REPOWISE_WEB_BUNDLE`, fails at once with the fix instead of downloading. The libraries under it (fastembed's
HuggingFace hub, litellm's price map, Next.js) are told to stay local. What
you point repowise at still connects: model and embedding providers, evidence
sources, the git remote of a checkout the server manages, and commands run to
fetch something (`grammars fetch`, `login`, plugin installs). `DO_NOT_TRACK` also turns off the PyPI
release check and the `init` probe of signed-in agent CLIs.
`REPOWISE_TELEMETRY_DISABLED` turns off the agent-CLI probe but not the release
check, so upgrade notices still show with telemetry off.

### Editor setup

<!-- BEGIN GENERATED settings:env-editor (python scripts/gen_config_docs.py) -->
| Variable | Default | Values | What it does |
|----------|---------|--------|--------------|
| `REPOWISE_NO_CALL_FIRST` | off | `1`, `on`, `true`, `yes` | Omit the call-first instruction from project AGENTS.md blocks and startup hooks. |
| `REPOWISE_SKIP_EDITOR_SETUP` | off | on when set, unless `0`, `false`, `no` | Do not register repowise in editors' and agents' global config. |
| `REPOWISE_CLAUDE_PLUGIN_INSTALLED` | off | on when set, unless `0`, `false`, `no` | Treat the Claude Code plugin as installed when repowise cannot see it. |
<!-- END GENERATED settings:env-editor -->

By default, Repowise tells agents to call a Repowise tool first. If your
integration chooses its own tools, pass `REPOWISE_NO_CALL_FIRST=1` to its
project file writers and to each `repowise-augment` invocation. For example,
to refresh the Hermes block in an indexed project:

```sh
REPOWISE_NO_CALL_FIRST=1 repowise agents add --target hermes --scope project -y
```

If `AGENTS.md` also has a generated “Codebase Intelligence” section, refresh
it with `REPOWISE_NO_CALL_FIRST=1 repowise update --agents --index-only`.
The file is shared by all its readers. Both blocks keep their other guidance,
including `distill` and `expand`. `SessionStart` keeps freshness, setup and
decision context. `SubagentStart` has nothing else to say and emits no output.
This does not change `CLAUDE.md`, other editors' rules or the Codex startup hook.

The switch is process-only, not read from `.repowise/.env`. Pass it on
later refreshes too. To restore the
instruction, unset it for the hooks and rerun the same file commands without it.

`REPOWISE_SKIP_EDITOR_SETUP` makes `init` skip machine-wide editor config
(the Claude Code and Claude Desktop MCP entry, Claude Code hooks, the distill
rewrite-hook offer), like `init --no-editor-setup`
([CLI_REFERENCE.md](CLI_REFERENCE.md#repowise-init-path)). Use it for CI,
sandboxes and benchmark runs. Project files (`.repowise/mcp.json`,
`CLAUDE.md`, Codex config) are still written.

`REPOWISE_CLAUDE_PLUGIN_INSTALLED` is for a plugin that Claude Code loads
without listing it in `installed_plugins.json`, such as one delivered by the
Claude desktop app. With it set, `init` and `doctor --repair` add no repowise
MCP entry to `~/.claude.json` or the repo's `.mcp.json`, and other editor
setup runs as usual.

### CI gates

<!-- BEGIN GENERATED settings:env-health (python scripts/gen_config_docs.py) -->
| Variable | Default | What it does |
|----------|---------|--------------|
| `REPOWISE_GITLAB_TOKEN` | unset | GitLab access token (api scope) that posts the CI summary as a merge-request note. |
| `REPOWISE_AZURE_TOKEN` | unset | Azure DevOps personal access token (Code, read and write) that posts the CI summary as a pull-request thread. Unset, the pipeline's System.AccessToken is used. |
| `REPOWISE_BITBUCKET_TOKEN` | unset | Bitbucket access token (pull requests, read and write) that posts the CI summary as a pull-request comment on Bitbucket Cloud or Data Center. |
| `REPOWISE_BITBUCKET_USER` | unset | Account the Bitbucket token belongs to (its email for a Cloud API token), sent with Basic auth. Unset, the token is sent as a Bearer token, as access tokens need. |
| `REPOWISE_BITBUCKET_PR_URL` | unset | Web address of the Bitbucket pull request the CI summary comment goes to, outside Bitbucket Pipelines. Unset, Jenkins' CHANGE_URL is read. |
<!-- END GENERATED settings:env-health -->

`REPOWISE_GITLAB_TOKEN` is read by `repowise ci-summary --gitlab-note`; set it
as a masked CI/CD variable ([CI.md](../start/CI.md#gitlab)).
`REPOWISE_AZURE_TOKEN` is read by `repowise ci-summary --azure-thread`; set it
as a secret pipeline variable ([CI.md](../start/CI.md#azure-devops)).
The `REPOWISE_BITBUCKET_*` variables are read by `repowise ci-summary
--bitbucket-comment` ([CI.md](../start/CI.md#bitbucket)).

### Issue links

<!-- BEGIN GENERATED settings:env-plugins (python scripts/gen_config_docs.py) -->
| Variable | Default | What it does | Config key |
|----------|---------|--------------|------------|
| `REPOWISE_PLUGIN_FORGE_TOKEN` | unset | GitHub or GitLab token that can read this repository's pull or merge requests and issues. Setting it turns on the built-in forge issue source. |  |
| `REPOWISE_PLUGIN_FORGE_API_URL` | unset | API endpoint of a self-managed host: GitHub's GraphQL URL (https://ghe.example.com/api/graphql) or GitLab's API root (https://git.example.com/api/v4), https on the remote's host. Empty reads it from the remote. The token goes there, so it is read from the process environment only, never from the repository's config or .repowise/.env. |  |
| `REPOWISE_PLUGIN_FORGE_BUG_LABELS` | `[bug, type: bug, type/bug, type::bug, kind/bug, incident]` | Labels that make an issue with no issue type a bug (incident for incident), matched without case. Any other issue is a feature, task or other by its type. | `plugins.forge.bug_labels` (the file wins) |
<!-- END GENERATED settings:env-plugins -->

The token is read from the environment or from the repository's git-ignored
`.repowise/.env`, where `repowise config set-secret REPOWISE_PLUGIN_FORGE_TOKEN`
saves it. In CI, set it as a masked variable where `repowise update` runs.

### BLAS thread pool

repowise caps the BLAS thread pool to 1 thread, which saves about 32 MB of
memory per thread and costs no speed. A value you set yourself always wins:

```bash
OPENBLAS_NUM_THREADS=4 repowise init   # 4 BLAS threads instead of 1
```

| Variable | Applies to | Default |
|----------|-----------|---------|
| `OPENBLAS_NUM_THREADS` | OpenBLAS | `1` unless set |
| `MKL_NUM_THREADS` | Intel MKL | `1` unless set |
| `NUMEXPR_NUM_THREADS` | NumExpr | `1` unless set |
| `VECLIB_MAXIMUM_THREADS` | Apple Accelerate | `1` unless set |

`OMP_NUM_THREADS` is left alone, since graph community detection uses it.

### Cache integrity key

repowise integrity-checks its on-disk caches with a machine-local key. Both
variables are read from the process environment only, never from a `.env` file.

| Variable | Description |
|----------|-------------|
| `REPOWISE_CACHE_HMAC_KEY` | Hex-encoded key (at least 32 hex characters, 16 bytes) used instead of the key file. For CI and tests where the home directory is ephemeral or shared |
| `REPOWISE_CACHE_KEY_PATH` | Path to the key file. Default `$XDG_CONFIG_HOME/repowise/cache_hmac_key`, or `~/.config/repowise/cache_hmac_key` when `XDG_CONFIG_HOME` is unset |

## Exclude patterns

Repowise honours `.gitignore` (git's `gitwildmatch` format), including nested
`.gitignore` files, so a monorepo or workspace package's own build exclusions
(`dist/`, `coverage/`, generated bundles) apply without repeating them at the
root.

```bash
repowise init -x vendor/ -x "*.generated.ts" -x proto/ -x "**/*.pb.go"
```

- `--exclude` / `-x` patterns are saved to `exclude_patterns` and reused by
  `update`.
- A `.repowiseIgnore` file (gitignore syntax) at the root or in any
  subdirectory excludes without touching `.gitignore`.
- Always excluded: `.git/`, `.repowise/`, `node_modules/`, `__pycache__/`,
  `*.pyc`, `.venv/`, binary files, lockfiles, minified assets.
- `--skip-tests` (test files) and `--skip-infra` (Dockerfiles, Makefiles,
  shell scripts) apply only to their run; pass them again each time.

## Submodules

Submodule directories are excluded by default; Repowise finds them in
`.gitmodules`.

```bash
repowise init --include-submodules
```

The flag is not written to `config.yaml`; a workspace records it in
`state.json`.

## PostgreSQL

For team deployments or larger repos:

```bash
export REPOWISE_DB_URL="postgresql+asyncpg://user:pass@localhost:5432/repowise"
repowise init
```

`REPOWISE_DATABASE_URL` is an older alias. Repowise creates the tables on first
use and updates them at startup, so no migration job is needed.

### Alembic migrations (optional)

Beyond what startup creates, the migrations in `packages/core/alembic` add the
`vector` extension, a `wiki_pages.embedding` column and some secondary indexes.
A database that startup created has no Alembic history, so `alembic upgrade`
stops before the first migration. If the message names another schema, correct the job's
`DATABASE_URL` or `search_path` first. To bring the database under Alembic:

1. Start your installed version once so the tables are current, then stop it and
   back up the database, for example with `pg_dump -Fc`.
2. Add what the first migration would have added:

   ```sql
   CREATE EXTENSION IF NOT EXISTS vector;
   ALTER TABLE wiki_pages ADD COLUMN IF NOT EXISTS embedding vector(1536);
   ```

3. Check out the tag of your installed version and record its revision. A newer
   checkout would mark migrations as done that never ran.

   ```bash
   git checkout v<installed version>
   cd packages/core
   export DATABASE_URL="postgresql+asyncpg://user:pass@localhost:5432/repowise"
   alembic stamp head
   alembic upgrade head   # changes nothing
   ```

Stamping skips the data migrations. One matters: findings stored before 0.53 can
hold unmasked credentials, so clear them with the `UPDATE` in
[`0077_clear_unmasked_credential_snippets.py`](../../packages/core/alembic/versions/0077_clear_unmasked_credential_snippets.py).
The secondary indexes are optional and listed in
[#3066](https://github.com/repowise-dev/repowise/issues/3066#issuecomment-6030852018).

### Keepalive and command timeout (opt-in)

For a direct PostgreSQL connection through asyncpg, `REPOWISE_POSTGRES_KEEPALIVE=1`
turns on server keepalive probes and a per-command timeout, tuned by the
`REPOWISE_POSTGRES_KEEPALIVES_*` and `REPOWISE_POSTGRES_COMMAND_TIMEOUT`
variables in [Server and database](#server-and-database).

```bash
export REPOWISE_POSTGRES_KEEPALIVE=1
export REPOWISE_POSTGRES_COMMAND_TIMEOUT=600   # optional, seconds
```

- Values must be positive integers. An invalid value fails with an error
  naming the variable. SQLite and drivers other than asyncpg ignore them.
- With the defaults, the server detects a dead connection in about two
  minutes. The probes are the server's, so an SSH tunnel needs its own
  keepalive.
- **Leave this off behind PgBouncer or a hosted pooler** unless it accepts
  these startup parameters (for example with PgBouncer's
  `ignore_startup_parameters`). Repowise does not detect poolers.

### One database for a workspace

On a server, every repo of a [workspace](../scale/WORKSPACES.md) can live in one database. With `REPOWISE_DB_URL` set, the workspace MCP server reads every member from that database instead of each repo's `.repowise/wiki.db`, matched by checkout path. A member not indexed yet answers "not indexed" until its first index lands, with no restart. Repositories with the same file paths each keep their own pages, versions and notes.

Put the workspace file in a directory above the checkouts, index each checkout with the same `REPOWISE_DB_URL`, and start the server in the default repo:

```yaml
# /srv/repowise/.repowise-workspace.yaml
version: 1
default_repo: app
repos:
  - {path: repos/app, alias: app}
  - {path: docs-mirror, alias: docs}
```

```bash
export REPOWISE_DB_URL=postgresql+asyncpg://repowise:secret@db:5432/repowise
repowise init /srv/repowise/repos/app --no-prose --yes --no-editor-setup
repowise init /srv/repowise/docs-mirror --no-prose --yes --no-editor-setup
repowise mcp /srv/repowise/repos/app --transport streamable-http --host 0.0.0.0
```

A running server picks up what `repowise update --workspace` writes from another process or container, with no restart. Restart it after you add a repository to the workspace.

Scoped tokens hold per repo. A token whose `repos` lists `app` reaches `app`, is refused on `docs`, and gets answers that leave out other members' files. `repo="all"`, workspace chat, the workspace-wide MCP tools, the workspace pages and the `GET /api/workspace` routes need a token that lists every member. Syncing or removing a member through `/api/workspace` needs a token without `repos`. What happens when members
change is in [architecture/workspace.md](../architecture/workspace.md#serving-a-workspace-that-another-process-updates).

## Workspace config (`.repowise-workspace.yaml`)

A multi-repo [workspace](../scale/WORKSPACES.md) is configured at its root.
Beside the repo list it takes `repos[].tags`, `conformance:`, and a
`contracts:` block that tunes cross-repo contract detection ([every key](WORKSPACE_CONTRACTS.md#the-contracts-settings)).

For explicit cross-repo dependencies, including a C/C++ repo using sibling headers, see [manual links](../scale/WORKSPACES.md#manual-links) and their [contract type to edge kind mapping](WORKSPACE_CONTRACTS.md#how-a-contract-and-a-link-were-made).

### `repos[].tags`

Free-form tags that group services in conformance rules:

```yaml
repos:
  - path: web
    alias: frontend
    tags: [ui, edge]
  - path: services/db
    alias: db
    tags: [data]
```

### The `conformance:` block

Allow/deny dependency rules checked by `repowise workspace check` and the
Conformance view ([Architecture Conformance](../scale/WORKSPACES.md#architecture-conformance)).

```yaml
conformance:
  rules:
    - source: frontend
      target: db
      allow: false
      description: "..."
    - source: "tag:ui"
      target: "tag:data"
    - source: "*"
      target: legacy-payments
```

| Field | Default | Meaning |
|-------|---------|---------|
| `source` | required | Dependent side: `*` (any service), `tag:<name>` (repos with that tag), or a glob over node id / repo alias / display name |
| `target` | required | Depended-upon side, same forms |
| `allow` | `false` | `false` denies (a match is a violation); `true` whitelists an otherwise-denied edge |
| `description` | `""` | Rationale shown in reports |

Rules apply only to structural edges (HTTP, gRPC, socket, event, package, db),
never to behavioral co-change. A `source` or `target` that matches no service
gets a warning with the closest name, on the Conformance view too, and does not
change the exit code. One
that uses a service's folder name from 0.65 still applies to
that service, with the new name in the warning
([more](../scale/WORKSPACES.md#architecture-conformance)). While the last workspace update left a repo unread, no name is called missing and the
output says which repo.

## Deprecated / legacy aliases

| Old name | Current name | Notes |
|----------|--------------|-------|
| `max_pages_pct` | `coverage_pct` | Internal alias, still read |
| `REPOWISE_DATABASE_URL` | `REPOWISE_DB_URL` | Read when `REPOWISE_DB_URL` is unset |
