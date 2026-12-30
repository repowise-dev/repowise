# Changelog

All notable changes to the Repowise Claude Code plugin are documented here.

## 0.66.0

### Added
- `/repowise:dead-code` takes "methods" (`--kind unused_method`, C# only) and "all" (`--min-confidence 0.4`), and the dead-code cleanup skill lists `kind="unused_method"` (#8042, #8818).

### Changed
- `/repowise:init` builds the documentation from code unless a provider is chosen or configured. A key that is only found is named, not used (#8225).
- `/repowise:dead-code` and the cleanup skill use the 0.5 default, read a finding's evidence in place of the date of its last commit, and take whole files last, since those are never marked safe to delete (#8818).
- `/repowise:doctor` says that `--repair` brings an index behind HEAD up to date without paid calls (#8497).

## 0.65.0

### Changed
- The codebase-exploration skill, `/repowise:context` and the README read the `path:start-end` a reply names instead of calling `get_symbol`, which stays for restoring an omission ref (#7711).
- `/repowise:decision` and the architectural-decisions skill run the discovery pass: records with the best evidence first (at most 10), no code edits in that run, and up to 5 rules the busiest files clearly follow while few decisions are in force (#7719).
- `/repowise:init` and `/repowise:reindex` list the `litellm` embedder, with `LITELLM_EMBEDDING_MODEL` and the cloud's credentials for Bedrock, Azure OpenAI or Vertex (#7397).

## 0.64.0

### Added
- A `SubagentStart` hook steers each Claude Code subagent to repowise, once per subagent (#7099).
- `/repowise:init` closes by offering the rest of setup once, through `repowise next --prompt setup`, and runs `repowise next --dismiss setup` when you decline (#7236, #7277).
- The code-health skill covers `get_health(include=["errors"])`, the production error groups with the function each was raised in, and `"suspects"` for the changes to read (#7141).

### Changed
- The rewrite hook follows your Claude Code rules and permission mode. A read-only command is rewritten and allowed, a command your rules allow is rewritten and allowed, and anything else asks in the default mode (#7219, #7225, #7281).
- The plugin description says what Claude gets, this repo's dependency graph, git history and recorded decisions (#7256).
- The settings skill lists the evidence, performance, plugins and report areas (#7236).
- `/repowise:reindex` names reindexing as the fix for an index whose only vectors are in a LanceDB store from before 0.63 (#7294).
- `/repowise:search` lists the `concept`, `path` and `hybrid` modes, `--format json`, `--full` and the workspace flags. `/repowise:status` covers the workspace table, `--no-workspace` and `--format json`. `/repowise:dead-code` says what to do when the last index run did not finish the dead-code pass.

## 0.63.0

### Changed
- `/repowise:init` installs with `python3 -m pip install repowise` (`python -m pip` on Windows), says LiteLLM is the `repowise[litellm]` extra, lists `copilot_cli` among the agents and names the project files `init` writes, with `.mcp.json` only when no user-level entry or plugin already serves it (#6508, #6765, #6768).
- `/repowise:reindex` describes the vector store as `.repowise/vectors`, and reindexing as the fix when an old LanceDB store could not be converted (#6737).

### Removed
- Lens is no longer part of the plugin: the `hooks/lens/` mod, its `modules` entry in `hooks.json` and its six `lens_*` settings are gone. Its source moved to [repowise-dev/claude-lens](https://github.com/repowise-dev/claude-lens), an experimental project you can build and load yourself. The commands, skills, hooks and MCP server are unchanged.

## 0.62.0

### Added
- `/repowise:coverage` routes "setup" to `repowise coverage setup`, which prints the test command with coverage per build unit and the exact `coverage add` line, and "export" to `repowise coverage export` (#5830, #5924).
- `/repowise:reindex` and `/repowise:init` list the `fastembed` embedder: in-process semantic search with no key, after `pip install "repowise[local-embed]"` on Python 3.11 and 3.12 (#6168).

### Changed
- The `CLAUDE.md` block `repowise init` writes, and the session-start line, lead with a scoped "call Repowise first" rule: for a how, where or why question, or which files a task involves, call a Repowise tool before Grep or reading files, pass the rule to subagents and use what it returned (#6170).
- `/repowise:init` asks only what a step needs (install, an optional docs model, the cost, the restart) and ends on who to restart and what to ask first (#5921, #5960).
- `/repowise:search` describes `auto` as the default mode and the limit as the `search_codebase` default (#5898).

### Fixed
- The Lens bundle reads a savings report that carries no figures as zero (#5954).

## 0.61.0

### Added
- A settings skill points the agent at `repowise config list`, `explain`, `set` and `reset`, and asks the user before changing a setting (#5522).
- `/repowise:decision` and the architectural-decisions skill cover the decisions digest: decisions come into force when their commit lands, mined records are background, `repowise decision discover` hands them to the agent, pin, veto and `decisions.mode` (#5499, #5502, #5506, #5508, #5517).
- `/repowise:init` mentions the discovery pass after indexing and full git history for large repositories (#5506, #5529).

### Changed
- Slash commands carry `disable-model-invocation: true`, so Claude Code lists them to people, not the model; `init` stays listed. Skills are trimmed to what the agent acts on (#5590).
- The shell `PostToolUse` hook passes `git pull`, `merge`, `rebase` and `cherry-pick` to the stale-wiki check, not only `git commit` (#5382).
- `/repowise:health` names every origin `--scope production` leaves out: tests, tooling, build, vendored, generated and docs examples (#5450).
- `/repowise:impacted-tests` explains that `--format list` prints nothing when every test must run (#5619).

### Fixed
- The pre-modification skill's name matches its directory, and the generator enforces it (#5323).
- The codebase-exploration skill reads search trust from each hit's `sources` (`fts`, `symbol`, `vector`), the field `search_codebase` returns.
- The README and developer notes give Claude Code's default surface as ten tools, with `list_repos` added in a workspace.

## 0.60.0

### Added
- A `PreToolUse` hook on shell commands runs `repowise-rewrite`, which wraps
  noisy commands (tests, builds, git, searches) in `repowise distill` so the
  agent sees errors first (#5082). It does nothing when `repowise-rewrite` is
  not installed.

### Changed
- `/repowise:decision` shows the signed forms an agent uses to record
  (`--agent <slug> --evidence-commit`) and accept (`--agent <slug> --evidence`)
  decisions, and the architectural-decisions skill matches (#5015).
- `/repowise:init` describes the MCP entry as one that serves whichever repo
  Claude Code starts in, written to `~/.claude.json`, and never moved off
  another repo (#5094, #5145).
- The codebase-exploration skill routes an exact identifier, string or file
  name to Grep, Glob and Read, and flow, callers, impact, rationale and change
  review each to one named Repowise tool, matching the generated CLAUDE.md
  (#5168).
- The Lens panel reads the leaner MCP replies, so staleness, completeness and
  degraded reasons still show (#4981).

## 0.59.0

### Added
- Agents record the decision a commit made by default: a `git commit` hook
  asks for one, and `repowise decision add --agent <slug>` records it signed
  as the agent (#4689, #4672).
- The architectural-decisions skill and `/repowise:decision` show how an agent
  records and accepts decisions as itself, each acceptance carrying its
  decision text (#4688).

### Changed
- `/repowise:health` and `/repowise:coverage` explain that a `.coverage` file
  builds only the per-test map, with the export command for per-file numbers
  (#4320).
- `/repowise:coverage` reads Apex coverage reports (#4413).

## 0.58.0

### Changed
- `/repowise:init` follows the CLI's plan screen: one set of mode names (Built
  from code, Written by a model, Index only), a logged-in Claude Code, Codex or
  OpenCode offered but never used unasked, `--repos` for a folder of repos,
  `--progress json` for agents, and an existing `.repowise/` upgraded with
  `repowise update --full` (#4255).
- `/repowise:update` maps "full" to `repowise update --full`, and
  `/repowise:reindex` names `--embedder <name>` (#4255).
- `/repowise:search` says what to try next when a query returns nothing (#4255).
- `/repowise:coverage` recommends a per-test coverage command that exists (#3676).
- Lens reads the folder health map's area filter (#4135, #4157).

## 0.57.0

### Changed
- `/repowise:risk` and the change-review skill lead with the change's size
  percentile ("size and spread, not a bug predictor"), then the touched files'
  bug-fix record (#3664).
- The codebase-exploration skill reads `confidence` as whether the top hit
  covers the question, with `retrieval_quality` behind
  `include=["diagnostics"]` (#3716).

## 0.56.0

### Changed
- The change-review skill reads the tests a change needs from the same
  selection `repowise impacted-tests` makes: `tests_to_run_why` gives each
  test's reason, and `tests_run_all` with `tests_run_all_reasons` says when no
  smaller set can be vouched for (#3296). `pr_blast_radius` now needs
  `include=["blast"]` (#3118), and detailed owner metrics leave the default
  `get_risk` card (#3139).
- `/repowise:health` and the code-health skill say that bare `repowise health`
  reads the stored analysis, and point at `repowise health --recompute` for an
  in-process run (#3280).
- Lens follows the trimmed `get_risk` and `get_change_risk` replies (#3139,
  #3152), names the tests a change needs in its review (#3296), and picks up
  the shared loader and state styling (#3304).
- Lens no longer approves its own MCP lookups. It registers no `tool.check`
  hook, so `get_context`, `get_change_risk`, `get_why` and `get_answer` calls
  from Lens ask Claude Code's permission like any other MCP call. The README's
  Permissions section lists the four allow rules that let them run without a
  prompt.
- Each command's `allowed-tools` now names the exact `repowise` commands it
  runs (for example `Bash(repowise health:*)`) in place of any Bash command.
  `/repowise:init` no longer pre-approves `Write`, and asks with
  `AskUserQuestion`.
- `/repowise:init` no longer reads provider key variables from the
  environment; `repowise init` detects a configured key itself.
- The plugin README lists what Lens runs, reads, fetches and submits, and the
  manifest carries the directory listing fields and an icon.

## 0.55.0

### Added
- Lens, a Claude Code mod that ships in the plugin (`hooks/lens/lens.js`,
  registered through the `modules` entry in `hooks.json`). It shows the index
  to the person at the keyboard: setup, freshness and savings rows above the
  prompt, the file's caller and contributor counts in the spinner, margin notes
  under Edit and Write repeating what the augment hook flagged, a row under
  Bash output `repowise distill` shortened, a `get_change_risk` review beneath
  Claude's answer after a turn that edits files (with `Run tests`, `Why` and
  `Details` buttons), and a `/lens` pane with Flow (a dashboard of each turn
  with Repowise), a map of the repo lit by Claude's turn with its story under
  it, an Ask tab (`get_why` or `get_answer`) and a session recap. After a compaction it offers
  a `Brief Claude` button. In the desktop app the map draws as SVG.
- Six `userConfig` toggles: `lens_margin`, `lens_squeeze`, `lens_review` and
  `lens_flow` (on by default), and `lens_pane_autoopen` and `lens_map_health`
  (off).
- Lens needs Claude Code 2.1.287 or later. Older versions, and sessions where
  mods are switched off, load the rest of the plugin unchanged. Lens never
  denies, holds or rewrites Claude's tool calls. It approves only its own
  read-only calls to this plugin's MCP server (`get_context`,
  `get_change_risk`, `get_why`, `get_answer`), and sends Claude nothing
  without a button press. Ask questions that do not start with "why" go to
  `get_answer`, which may use the model your repo configures. See
  [the Lens guide](https://github.com/repowise-dev/claude-lens/blob/main/docs/GUIDE.md) and its
  [footprint](https://github.com/repowise-dev/claude-lens/blob/main/docs/GUIDE.md#footprint).

### Changed
- The `code-health` skill leads a "what should I refactor?" answer with the
  `fix_first` queue and opens an item with `get_health(fix_id=...)` for its
  steps and the tests to run.
- The `ask` command follows the `candidate_files` that `get_answer` now
  returns at every confidence. The `context` command and the
  `codebase-exploration` skill note that a symbol row without a `symbol_id` is
  addressed as `path::name`.
- No MCP tool was added, removed or renamed, and `hooks.json` still mirrors the
  augment matcher in `claude_config.py`.

### Fixed
- The `security` command passed `--output json` to history scans; the flag is
  `--format json`.

## 0.54.0

### Changed
- The `coverage` command documents gating a change in CI with
  `repowise coverage check`: the report, threshold and output-format options,
  and the report formats the parser reads (Go cover profiles, JaCoCo and
  repowise JSON joined LCOV, Cobertura, Clover and coverage.py).
- The `impacted-tests` command documents `--format args` and `--runner`, and
  that the selection answers `:all` whenever it is not certain.
- No MCP tool was added, removed or renamed, and `hooks.json` still mirrors the
  global augment matcher. The new coverage re-ingest hook is opt-in and
  repository-local, written by the CLI, so the plugin does not ship it.

## 0.53.0

### Changed
- Version bump only. No command, skill or hook changed this cycle: the server
  still lists the same 18 tools, every tool named in a command or skill is one
  of them, no CLI flag a command documents changed, and `hooks.json` still
  mirrors the augment matcher in `claude_config.py`.

## 0.52.0

### Changed
- The `decision` command reflects what acceptance now requires. A record whose
  body only restates its own title can no longer be confirmed, so the command
  tells the caller to state a reason rather than leaving it to be discovered at
  `confirm` time. It documents `--kind agreement` for a working agreement — a
  rule about how the work is conducted, which names no file and is not checked
  against the code — and `--evidence-commit`, which ties a record to the commit
  the choice was made in and is what stops the same commit being asked about
  twice.
- The command no longer claims a fixed source count. Capture sources are
  individually switchable and transcript mining is now off unless a repository
  turns it on, so it points at `repowise decision source list` instead.
- No tool-surface change this cycle: the server still lists the same 18 tools,
  every tool named in a command or skill is one of them, and `hooks.json` still
  mirrors the shared augment matcher in `claude_config.py`. The shell
  `PostToolUse` entry the new decision capture prompt needs is installed by
  `repowise decision config capture-prompt --on`, deliberately not by the
  plugin, so the measured narrowing of the shared matcher is not reversed.

## 0.51.0

### Fixed
- The `reindex` command documented `--batch-size` as defaulting to 20. The CLI
  default is 32, and the flag now rejects values below 1 rather than accepting
  them and failing later.

### Changed
- No tool-surface change this cycle: every tool named in a command or skill is
  one the server still lists, and `hooks.json` still mirrors `claude_config.py`.
  `set_finding_status` remains live and deliberately unreferenced, since it
  mutates.

## 0.50.0

### Changed
- The `health` command documents `--scope all|production` and
  `--counts everything|code_shape`, the two controls that say what a score is
  counting, and names the five absolute bands (Excellent / Good / Fair / Needs
  work / At risk) so a summary uses the product's words rather than its own. It
  also says that roughly half a score is change history, and that a
  `history_drag` decline is not a regression in the code.
- The `init` command documents `--hook / --no-hook`. The post-commit hook is
  installed by default now, and `--no-editor-setup` keeps it off along with
  every other write outside `.repowise/`.
- No hook change this cycle: `hooks.json` still mirrors `claude_config.py`, and
  every tool named in a command or skill is one the server lists.
  `set_finding_status` is live and deliberately unreferenced: it mutates, so it
  is opt-in rather than part of the default surface.

## 0.49.0

### Changed
- Version bump only. No command, skill or doc change this cycle.

## 0.48.0

### Changed
- Version bump only. No command, skill or doc change this cycle: the CLI flags
  each command names are unchanged, `hooks.json` still mirrors
  `claude_config.py`, and every tool named in a command or skill is one the
  server lists. `generate_refactoring_code` is live and deliberately unreferenced.

## 0.47.0

### Changed
- The `change-review` skill leads with `get_change_risk`'s `directive` and
  `health_delta` — what the change made worse — before the percentile and the
  diff-shape drivers, matching the reordered response (#1980). It also names
  `directive.status: unknown` alongside `warning` as the "matched no files"
  signal, and distinguishes the per-change directive from `get_risk`'s per-file
  one.
- No hook change this cycle: `hooks.json` still mirrors `claude_config.py`, and
  every tool named in a command or skill is one the server lists.

## 0.46.0

### Changed
- The `change-review` skill reads `directive.may_break` and
  `directive.may_break_tests`. `get_risk` renamed both fields: the old names
  asserted a certainty the structural heuristic behind them does not have
  (#1892).
- `/repowise:risk`, `/repowise:impacted-tests`, `/repowise:security` and the
  plugin README state the public risk scale the way the tool now reports it,
  and describe fix density as ranked against commits rather than against
  individual files (#1891, #1914).
- No hook change this cycle: `hooks.json` still mirrors `claude_config.py`, and
  every tool named in a command or skill is one the server lists.

## 0.45.0

### Changed
- `/repowise:impacted-tests` and the `change-review` skill describe the map as
  it now works: with no coverage ingested the candidates come from the call
  graph, with the import graph filling in only where it is silent, and every
  candidate carries the `via` marker saying which tier answered. Only
  `via: coverage` proves a test executed the change (#1749, #1755, #1757).
- `/repowise:init` and `/repowise:reindex` list the embedders the CLI actually
  accepts - `gemini`, `openai`, `openrouter`, `ollama`, `edenai` - rather than
  the three-name set they had drifted to, and name the keys that resolve them
  (#705, #1820).
- No hook or MCP tool surface change this cycle: `hooks.json` still mirrors
  `claude_config.py` and every tool named in a command or skill is one the
  server lists.

## 0.44.0

### Changed
- Version bump to track the 0.44.0 release. No command, skill, hook or MCP tool
  surface changed this cycle: the live `list_tools()` set is unchanged, no
  `@click.option` moved on any documented command, and `hooks.json` still
  mirrors `claude_config.py`.

## 0.43.0

### Changed
- `/repowise:risk` documents what the command now leads with: the bug-fix
  history of the files a change touches, with the 0-10 score reported beside it
  as a measure of diff size and spread rather than a verdict on danger. Also
  records that omitting the revspec scores uncommitted work when the tree is
  dirty, and adds `--baseline` and `-t/--target` (#1583, #1593).
- `/repowise:init` describes `--no-editor-setup` as what it now does: it skips
  the four project-local files (`.mcp.json`, `.claude/CLAUDE.md`,
  `.vscode/mcp.json`, `.vscode/extensions.json`) as well as the machine-wide
  registration, so only `.repowise/` is touched. Adds `--save-key` /
  `--no-save-key` (#1572, #1595).
- `/repowise:decision` documents the flag-driven form of `decision add`, which
  records without prompting once `--title` and `--decision` are both present and
  is the form to use with no terminal (#1566).
- `/repowise:why` documents that `--target` with no question now answers about
  those files instead of falling through to the health dashboard, and that a
  question the store cannot answer returns a redirect rather than the closest
  records (#1558, #1566).

## 0.42.0

### Changed
- The six skills now render from a source shared with the Codex plugin rather
  than being maintained as two hand-kept copies that had already drifted in
  wording, headings and one directory name. A drift report fails when the two
  hosts diverge (#1450).

## 0.41.0

### Added
- `/repowise:ask`, `/repowise:context`, `/repowise:symbol`, `/repowise:why` and
  `/repowise:export`: slash commands for the remaining CLI adapters, so Claude
  can synthesise answers, pull triage cards, read live-verified symbol bodies,
  query decisions and archaeology, and export the wiki or a Structurizr model
  without an MCP-only flow (#1428).

## 0.40.0

### Added
- `/repowise:security` runs the full-history secret scan. Working-tree scanning
  already happens during `init` and `update`; this command is for walking git
  history to find secrets that were later removed. No model call, and re-runs
  are idempotent (#1107).

### Changed
- The `PostToolUse` matcher no longer selects `Bash` or `PowerShell`. Across one
  287-session corpus those were 51% of all hook invocations and 0.7% of the
  emissions, and the cost is process start, paid before repowise reads the
  payload. An installed machine narrows itself on the next CLI invocation
  without a re-init (#1382).
- A `PostToolUseFailure` entry is registered, matching
  `Read|Edit|Write|Grep|Glob|NotebookEdit`. When a failed path's basename
  resolves to exactly one indexed file still on disk, repowise names it (#1336).
- Version bump to track the repowise 0.40.0 release. The MCP tool surface is
  unchanged; the CLI flags the commands document still match the shipped CLI.

## 0.39.0

### Changed
- Version bump to track the repowise 0.39.0 release. The MCP tool surface, the
  CLI flags the commands document and the hook matchers in `hooks/hooks.json`
  are unchanged this cycle; the parity check found no drift. `get_answer`
  gained a field in its response payload (#1306), which no command or skill
  documents.

## 0.38.0

### Changed
- Version bump to track the repowise 0.38.0 release. The MCP tool surface, the
  CLI flags the commands document and the hook matchers in `hooks/hooks.json`
  are unchanged this cycle; the parity check found no drift.

## 0.37.0

### Added
- `/repowise:init` documents `--no-editor-setup` (and the matching
  `REPOWISE_SKIP_EDITOR_SETUP=1`), which skips global MCP and hook
  registration. The codebase-exploration skill points at it for scratch
  clones, fixtures and worktrees (#1086).

### Changed
- Version bump to track the repowise 0.37.0 release.
- The augment hook command in `hooks/hooks.json` guards on the console script
  being present, so a shell that cannot find `repowise-augment` stays silent
  instead of reporting a failure on every matched tool call (#1141).
- `/repowise:dead-code` re-synced with the CLI's `--min-confidence` default,
  now anchored to `RISK_CAP_CONFIDENCE` (#1087).
- The code-health skill reflects the `get_health` response surface: targets
  that cannot be resolved are reported rather than dropped, and the response
  no longer repeats itself (#1142).
- `DEVELOPER.md` covers the no-editor-setup path.

## 0.36.0

### Changed
- Version bump to track the repowise 0.36.0 release.
- `/repowise:health` dropped `--safe-only`, which never did anything on
  `health`. The flag remains live on `dead-code` (#1027).

## 0.35.0

### Changed
- Version bump to track the repowise 0.35.0 release.
- `init`, `status` and the reader docs follow the one-renderer wiki model:
  `--prose` / `--no-prose` is the single wiki-spend switch, `init` can start
  keyless from structure, and any page upgrades to model prose later with
  `repowise generate`. The deprecated `--index-only` / `--docs` aliases are no
  longer written into new guidance.
- MCP tool surface and hooks docs re-synced with the server (#1017).

## 0.34.1

### Added
- `/repowise:coverage` — ingest or inspect coverage reports (`coverage add` /
  `coverage status`).
- `/repowise:impacted-tests` — map a commit / range / staged diff to the tests
  that exercise changed lines.

## 0.34.0

### Changed
- Plugin docs: MCP tool surface is the **ten flagship tools** (including
  `get_change_risk`) plus `list_repos`; hooks docs now match bundled
  `SessionStart` + full `PostToolUse` matcher.
- Version bump to track the repowise 0.34.0 release.
- `pre-modification` skill reads the new `defect_profile` block on `get_risk`
  (fix count, last fix age, `bug_magnet`, `top_symbols`) and leads with it.
- `init`, `update`, and `health` commands document `-v, --verbose`; `init` and
  `update` are now quiet by default.

## 0.33.0

### Added
- `change-review` skill for reviewing a change against the risk and blast-radius
  tools (shipped for both the Claude Code and Codex plugins).

### Changed
- Version bump to track the repowise 0.33.0 release.
- `risk` command documents the new `-x/--exclude` flag and `.riskignore` support.

## 0.32.0

### Changed
- Version bump to track the repowise 0.32.0 release. No command, skill, or MCP
  tool-surface changes this cycle.

## 0.31.0

### Changed
- Version bump to track the repowise 0.31.0 release. No command, skill, or MCP
  tool-surface changes this cycle.

## 0.30.0

### Added
- Bundled `SessionStart` hook (`repowise-augment`, matcher `startup|resume|clear`):
  injects a short context block at session start with live index freshness
  (current / behind with a changed-file count / update in progress) and the
  core-tool trust rule, matching the CLI-installed hook.

## 0.27.0

### Changed
- Version bump to track the repowise 0.27.0 release. No command, skill, or MCP
  tool-surface changes this cycle.

## 0.26.0

### Changed
- Version bump to track the repowise 0.26.0 release. No command, skill, or MCP
  tool-surface changes this cycle.

## 0.25.0

### Changed
- Version bump to track the repowise 0.25.0 release.
- Renamed the user-facing "biomarker" term to "marker" across the README and the
  code-health / pre-modification skills, matching the Code Health UI copy change.
  No MCP tool-surface or command-flag changes this cycle.

## 0.24.1

### Changed
- Version bump to track the repowise 0.24.1 release. No command, skill, or MCP
  tool-surface changes this cycle.

## 0.24.0

### Changed
- Version bump to track the repowise 0.24.0 release. No command, skill, or MCP
  tool-surface changes this cycle.

## 0.23.0

### Changed
- Version bump to track the repowise 0.23.0 release. No command, skill, or MCP
  tool-surface changes this cycle.

## 0.22.0

### Changed
- Updated the `search_codebase` skill docs to describe hybrid symbol/path search:
  the new `mode` parameter (`auto`/`concept`/`symbol`/`path`/`hybrid`) and
  identifier/path query routing into structural-index results.

## 0.21.0

### Changed
- Reconciled the documented MCP tool surface to the consolidated, configurable
  set: ten tools in single-repo mode, three more added automatically in
  workspace mode (`get_blast_radius`, `get_conformance`, `get_architecture`),
  and two opt-in tools (`get_dependency_path`, `get_execution_flows`). The six
  removed redundant tools no longer appear in any command or skill.

## 0.20.0

Version bump to track the repowise 0.20.0 release. No changes to the plugin's
commands, skills, hooks, or MCP tool surface this cycle.

## 0.19.1

Version bump to track the repowise 0.19.1 release. No changes to the plugin's
commands, skills, hooks, or MCP tool surface this cycle.

## 0.19.0

Version bump to track the repowise 0.19.0 release. No changes to the plugin's
commands, skills, hooks, or MCP tool surface this cycle.

## 0.18.0

Version bump to track the repowise 0.18.0 release. No changes to the plugin's
commands, skills, hooks, or MCP tool surface this cycle.

## 0.17.0

### Changed
- Widened the bundled `PostToolUse` hook matcher to include `PowerShell`
  (the Windows Claude Code shell tool), matching the CLI-installed augment
  hook.

## 0.16.0

First release distributed through the marketplace at the repo root
(`/plugin marketplace add repowise-dev/repowise`).

### Added
- Marketplace manifest at the repo root pointing at `plugins/claude-code`.
- Bundled `PostToolUse` hook (`repowise-augment`) so proactive context
  enrichment works as soon as the plugin is installed.
- Commands: `/repowise:health`, `/repowise:risk`, `/repowise:dead-code`,
  `/repowise:decision`, `/repowise:doctor`.
- Skills: `code-health` and `change-review` (PR / branch / working-tree review
  combining the whole-change `repowise risk` score with `get_risk`'s per-file
  `directive` block).

### Changed
- Corrected the MCP tool surface to the **9 exposed tools**: `get_overview`,
  `get_answer`, `get_context`, `get_symbol`, `search_codebase`, `get_risk`,
  `get_why`, `get_dead_code`, `get_health`.
- Refreshed `codebase-exploration` to route across all 9 tools with explicit
  trust signals, and tightened `pre-modification`, `architectural-decisions`,
  and `dead-code-cleanup`.
- Documented the fifth layer (Code Health) throughout commands and docs;
  `init` now notes code health is built in index-only mode.

### Removed
- References to `get_dependency_path` and `get_architecture_diagram` (present in
  the server but not exposed as MCP tools).
- The standalone-repo distribution model and the install-time estimate from the
  setup-mode docs.
