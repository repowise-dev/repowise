# Upgrading repowise

Upgrade the package and run `repowise update`. Your existing index keeps working, and this page lists the few releases that ask anything more of you.

## The short version

```bash
pipx upgrade repowise      # or: uv tool upgrade repowise / pip install -U repowise
cd your-repo
repowise update            # picks up the new version against your existing index
```

No reindex is needed in the normal case.

## What happens on upgrade

When you run `repowise update` (or `repowise serve`) after upgrading, repowise:

1. **Reads your store's format version** and compares it to the running build.
2. **Applies automatic adjustments in place.** Database migrations run, new columns are back-filled, and vectors are re-embedded if your embedding model changed (no LLM calls).
3. **Keeps your parse cache warm.** Ordinary releases do not invalidate cached work.
4. **Shows you what changed.** A short "what's new" summary lists the highlights of the versions you crossed and links to the [changes that may need you](#behaviour-changes-worth-knowing-about). `repowise whats-new` shows the notes themselves any time. The web UI shows a dismissible "update available" banner, and after an upgrade it opens What's new once.

When a release recomputes stored results (health scores, security scans, git history, contracts), the first `update` does it once on its own and takes longer than usual. You do not run anything.

## When a reindex is recommended

Rarely, a release changes the store format in a way an in-place migration cannot cover. repowise then keeps your existing index working and shows the exact command, for example:

```
Reindex recommended: repowise init --force
```

It is a recommendation, not a requirement. Nothing is wiped until you run it.

## Behaviour changes worth knowing about

### 0.66.0: `init --yes` no longer uses a key it only finds

A script that ran `repowise init --yes` and relied on an API key in the environment to write the documentation now gets documentation built from code. Add `--prose` to use the key, or `--provider <id>` to name the provider. A provider in the repository's `config.yaml`, the global default and `REPOWISE_PROVIDER` work as before. `repowise update --full` with `--yes` or no terminal follows the same rule and takes `--provider`. An ordinary `repowise update` of documentation a model wrote still uses such a key. Work in the background (change summaries, briefing texts, the server's sync jobs) uses such a key only when that provider already wrote the documentation.

0.65 saved the provider it found in the repository's `.repowise/config.yaml`, and that counts as a choice. There `init --yes` keeps using it. To stop that, remove `provider` and `model` from the file: `init --yes` then leaves the written pages as they are. Or run `repowise init --yes --no-prose`, which replaces the written pages with ones built from code. The file keeps the provider, so pass `--no-prose` each time.

### 0.66.0: a provider address in a repository's files is confirmed once

A provider address on another machine is used only after you confirm it, once per repository on each machine. This covers `<provider>.base_url` in `.repowise/config.yaml` and `OPENAI_BASE_URL` (or another provider's `*_BASE_URL`, or `LITELLM_API_BASE`) in `.repowise/.env`, for chat and embeddings. It now applies also when the key is in the same repository's `.repowise/.env`, and to an `OLLAMA_BASE_URL`, which takes no key. A local server, the provider's own API and an address you confirmed before work as they did.

- **If you wrote an address into one of these files by hand, or typed one into `init` before 0.66:** run the `repowise config set <provider>.base_url <url>` command that repowise prints, once, in a terminal. `init`, `update` and `generate` also ask in a terminal about the address of the model they write with, and Settings has **Trust this URL**. For an address only the embedder uses, they print the command and go on without semantic search until you run it. `repowise doctor` names the model's address and the command too, and so does `repowise ask` when it would use that model.
- **In CI:** set the same address as an environment variable of the job, such as `OPENAI_BASE_URL`. Until then `repowise update` refreshes the code index, sends nothing to that address, prints the command and exits 1.
- **`init` no longer confirms an address by itself.** With `--yes` it prints the command and builds the documentation from code, or stops if you passed `--provider`.

Addresses only LiteLLM or a provider SDK reads, such as `AZURE_API_BASE`, now have to be exported in your shell. In a workspace, a member's own address and key now win over the primary repo's, so a member's address may need confirming too. If you set both LiteLLM variables to different values, the embedder now uses `LITELLM_BASE_URL`, as chat does.

### 0.66.0: `ask` and `get_answer` no longer use a key they only find

If your answers came from an API key that is only in your environment, `repowise ask` and the MCP tool `get_answer` now return the ranked evidence without a model, plus one line that names the key. Run `repowise config set provider <name>` once in the repository, or set `REPOWISE_PROVIDER` for every repository, to get written answers again. Nothing changes with a provider already set in either place, a key saved in `.repowise/.env` or in the server's Settings, `REPOWISE_DOC_MODEL`, or documentation that provider wrote. `OLLAMA_BASE_URL` alone follows the same rule.

### 0.66.0: an API key in a `.env` at the root of a repository

A provider key kept only in a `.env` at the root of a repository is no longer picked up. Put it in your shell or in the repository's `.repowise/.env`.

### 0.66.0: upgrade every copy that shares an index

- **Upgrade every machine that uses the same index**, a shared PostgreSQL database included, and restart running servers and MCP clients. The first 0.66 command moves the database to a new page layout, and 0.65 does not fully work on it: its `update` reports errors, fails, or rebuilds few pages. The next 0.66 `update` of each repo completes them.
- **Repositories that share a PostgreSQL database each rebuild their wiki once**, on their first 0.66 `update`. Pages built from code are free. For pages a model writes, `update` shows the price first and runs without asking up to 2 USD. Above that it asks, or without a terminal keeps the current pages until you run `repowise update --yes`.
- If an older version did write to a SQLite index, run `repowise update` and then `repowise doctor --repair` with 0.66, which puts every page back into full-text search.

### 0.66.0: the secret scan reads more, so a CI gate can fail

`repowise security check` also finds a secret on a line that names a type (`token: str = "..."`, `const token: string = "..."`, and the same in Go, Rust, Kotlin, Swift, Scala, Pascal and VB). The gate and the pre-commit hook can fail on such a line when a change adds or edits it. Move the value out of the code, or accept the finding with `--write-baseline`.

An accepted baseline entry or a dismissal on a typed line may need accepting again, because the stored line now hides the value. Plain error messages, class paths and SQL statements are no longer reported as secrets, and findings in example folders and Rust test code rate lower.

### 0.66.0: dead code lists what it is sure enough about

`repowise dead-code`, `get_dead_code`, the API and the dashboard list findings from 0.5 confidence up, not 0.4, and every total counts that list, so totals drop. The rest is counted beside it: `N less certain, for review`, and `need_a_look` in the summaries.

Confidence also means something new. The date of the last commit no longer counts. A finding goes to 0.4 when something speaks against it, such as its name or path written in another file, and to 0.6 for a weaker doubt. Its evidence says which. Check scripts that pass a number:

- **`--min-confidence 0.7` and up, or `tier="high"`, no longer lists whole files.** An unreachable file has 0.6 at most. Pass `0.5` to list files.
- **`--min-confidence 0.4`** (`min_confidence=0.4` in the API and MCP) lists everything stored, as the default did before.
- **`--safe-only` works as before:** unused exports from 0.7 up. The new scoring makes nothing safe that was not. Findings in PHP, Ruby and Swift, and code with an attribute, annotation or decorator repowise does not know, are no longer marked safe.

### 0.66.0: one refresh on update

- Run `repowise update` once. The first one takes about 1 to 2 times as long as an `init` of the same repository. Later ones are fast again.
- Health scores can move with no change in your code. Files in folders named `examples`, `samples` or `demos` now count as examples, not production code, which can lower the production average a little. A finding marked as a false positive no longer counts, which raises its file.
- Duplicate code, dead code and security findings can change too, as the first update reads every file again.
- Some things wait for more than an `update`. Function hotspots are judged against the old bar until the next full index (`repowise init --force`, which writes every page again). A page keeps its old text and layout until its files change or `repowise update --full`, which can call the model.
- If `update` had left pages out of semantic search, the first one embeds them. A page that changed only after its first 2,000 characters needs one `repowise reindex` (embedding calls).

### 0.66.0: workspaces

- **The first `repowise update --workspace` takes longer, once.** It rebuilds the graph of every repo, also of one with no new commit, and says so. In a test before the release, six public repos (10,373 files) took 11 minutes and the update after that 5 seconds. An update you stop goes on with the repos that are left.
- **A service goes by its package name**, not its folder. A dependency rule in `.repowise-workspace.yaml` written with the folder name still applies. Run `repowise workspace check` to see the name to write. When an old name could mean two services, a rule with `allow` covers neither until you name one ([how rules follow a name](../scale/WORKSPACES.md#architecture-conformance)).
- **A listed repo outside the workspace folder that has no index is skipped** until you run `repowise init <path>` once. Such a repo with an index updates as before.
- **A repo outside a workspace reads its own contracts by default**, without a model. A workspace already links those of its members. Set `contracts.in_repo: false` to turn them off ([CONFIG.md](CONFIG.md#the-contracts-block)).

### 0.66.0: allow rules for the hook that shortens command output

An `allow` rule in your Claude Code settings now counts only for the tool it names. Codex and Cursor on Windows read the `PowerShell(...)` rules, so add one there for each command only a `Bash(...)` rule allowed. Read-only commands inside the repository need no rule.

### 0.66.0: a new default OpenAI model

- **`openai` defaults to `gpt-6-luna`.** A config that names a model keeps it. Without one, `repowise update --full` or a new `repowise init` writes the model-written pages again once. Set `model: gpt-5.6-luna` to stay.

### 0.66.0: smaller behaviour changes

- **`repowise doctor --repair` exits by the state after the repair.** It checks again, shows what moved or still fails, and exits 1 only when a check still fails or the update of the index did not finish. Stale pages are a warning and no longer make `doctor` exit 1. Scripts can read the `stale-pages` row of `--format json`.
- **`repowise status --format json`** leaves document sections out of `page_total`, `pages_by_type` and `page_tokens`, so the numbers can drop. The sections are counted in the new `document_sections`.
- **A workspace `repowise init --no-prose` asks before it replaces pages a model wrote.** Without a terminal it stops and changes nothing, unless you pass `--yes` or `--force`.
- **Unknown names fail.** `security scan --history` with a revision git does not have exits 2. `workspace diagnostics --repo` and `workspace impacted-tests` with an unknown alias exit 1. `config set mcp.tools` and `agents add --tools` refuse a name that is no profile or tool.
- **`.repowise/.gitignore` keeps the index out of git.** The next `init` or `update` writes it. `config.yaml`, `decisions.yaml` and the other files a team shares stay visible to git, and what git already tracks stays tracked.
- **A link to a file outside the repository is not indexed.** `.repowise/skipped_files.txt` names it. Add the folder it points to as its own repository in a [workspace](../scale/WORKSPACES.md).
- **Webhooks without a secret.** On a server with an API key or a tokens file, such a delivery sends the key, or a token without `tools`. Webhooks with a secret work as before.
- **`repowise serve` uses a local web build only when repowise runs from its source checkout.** Every other install uses the released web UI.
- **Saved references to a Swift overload** (decisions, notes, bookmarks) need the new symbol id, since each overload now has its own.

### 0.66.0: for integrators

- **Page routes in a database several repositories share.** Pass `repo_id` with a page id. Without it, an id that several repositories hold answers `409` and lists them. A named repository that does not hold the page answers `404`, or `410` with the archive link when the page is retired.
- **Authorizer plugins** are asked about every repository a request concerns: the one that owns a page, job, symbol or finding, one named in a request body, and every member for a workspace view or change. Check that yours answers for each ([PLUGINS_REFERENCE.md](PLUGINS_REFERENCE.md)).
- **Tools that carry `.repowise` caches between machines** also carry `.repowise/site_reads.pkl`. Without it the next update reads every file for database queries again.
- **`@repowise-dev/ui`:** render `SystemPage` in place of `SystemMap`, from the same `workspace/system-map` path. The blast radius tables are removed.

### 0.65.0: one refresh on update

- Run `repowise update` once. No re-indexing is needed, and the refresh itself calls no model. It re-scores health, rescans security, re-walks git history, re-parses each file and re-extracts routes, and contracts where they are on.
- Health scores move where copied, generated, build or test-helper code stops counting as production. Its findings leave production health and Fix first.

### 0.65.0: smaller behaviour changes

- **`repowise health` lists git-history markers as context.** They still count in the score and the total. In `--format json`, `findings` holds code-shape findings and `history_context` holds the history markers, with the same row shape.
- **Change summaries.** With a configured model, `update` summarises the newest 50 changes once, in the background. Set `changes.summaries: false` to send nothing.
- **A repository-limited token reads only its repositories.** Routes and MCP tools that read the whole server or workspace (`repo="all"`, workspace chat, workspace-wide tools) need a token that covers every member. Adding or removing a provider API key needs a token without a repository limit.
- **A keyless server keeps its web UI on this machine.** `repowise serve --host 0.0.0.0` with no API key keeps the web UI on 127.0.0.1, and a keyless server answers only requests that name it as `localhost` or an IP address. Keyless `repowise mcp` over HTTP serves this machine only. Set `REPOWISE_API_KEY` for remote use.
- **Confirm a keyless endpoint from a repository's config once per machine.** A non-loopback `<provider>.base_url` in a repository's `.repowise/config.yaml` is used only once it is confirmed on that machine, for keyless providers such as Ollama and for the embedder too. Confirm it with `repowise config set <provider>.base_url <url>` in a terminal, in `repowise init` or in the web UI's settings. Endpoints set in the shell are unaffected.

### 0.64.0: one refresh on update

- Run `repowise update` once. It re-scores health, rescans security, re-extracts contracts and routes, and re-parses each file. No re-indexing is needed.

### 0.64.0: rewritten commands follow your Claude Code permission rules

- The command-rewrite hook applies your Claude Code rules to the command as written. A command your deny or ask rules match is not rewritten, and one your allow rules cover is rewritten and allowed.
- With no rule, read-only commands (git status/log/diff, searches, listings, file reads) are rewritten and allowed, and tests, lints, builds and installs are rewritten and ask. In `auto` and `dontAsk` a command that would ask passes through unchanged, and in `bypassPermissions` it is rewritten and allowed.
- An `allow` in a repo's `.repowise/config.yaml` is ignored, and `repowise doctor` says so.
- To keep tests and builds distilled without a prompt, allow them in `~/.claude/settings.json`:

```jsonc
"permissions": {
  "allow": ["Bash(pytest:*)", "Bash(npm run build:*)"]
}
```

- Under Codex and Cursor, a rewrite that would ask passes through unchanged. See [DISTILL.md](../agent/DISTILL.md#permissions).

### 0.64.0: lancedb and pyarrow leave the install

- An index that 0.63 opened needs nothing.
- An index last opened by 0.62 or earlier with a real embedder needs one reindex. Until then semantic search is off and full-text search keeps working. `update`, `status`, `doctor` and the MCP tools say so once.

```bash
repowise reindex           # embedding calls only, no LLM
repowise doctor --repair   # then removes the old .repowise/lancedb folder
```

- A keyless index needs nothing.

### 0.64.0: smaller behaviour changes

- **`perf measure` verdicts** read `faster`, `slower` or `noise` (exit codes unchanged). Run `repowise perf measure --save` again to replace a baseline saved by an older version.
- **A keyless `repowise serve` answers browsers only from its own UI.** Without `REPOWISE_API_KEY`, a browser request from any other page gets `403`. List other browser origins in `REPOWISE_CORS_ORIGINS`. The CLI, the VS Code extension and scripts are unaffected.
- **Forge settings move to the environment.** Replace `plugins.forge.api_url` with `REPOWISE_PLUGIN_FORGE_API_URL`. A self-managed GitHub or GitLab host needs `REPOWISE_FORGE_HOSTS=<host>=<forge>` before the `forge` source sends it a token. A repository's `.repowise/config.yaml` or `.repowise/.env` never sets either.
- **Move proxy and TLS variables to your shell profile.** `.repowise/.env` does not set `*_PROXY`, `SSL_CERT_FILE`, `REQUESTS_CA_BUNDLE`, `CURL_CA_BUNDLE`, `PATH`, `GIT_*`, `PYTHON*` and similar process variables. repowise prints one line naming any it skipped.
- **Git hooks follow a pull, merge or rebase.** `repowise hook install` writes `post-merge` and `post-rewrite` beside `post-commit`, and your next `repowise update` adds them to an existing setup.
- **A commit graph in `.git`.** `repowise init` may keep blame's commit graph in `.git/objects/info/commit-graphs`. Set `commit_graph: false` in `.repowise/config.yaml` to keep `.git` untouched.
- **`update` and `evidence add` never create agent files.** Use `repowise init` or `update --agents` to create them.
- **Source cursors live in `.repowise/sources/<id>.json`.** Nothing syncs twice.
- **`get_dead_code` replies drop** `summary.call_resolution_note` and `unresolved_call_sites`.

### 0.63.0: one refresh on update, a new vector store, and litellm installs separately

- Run `repowise update` once. It re-scores health, refreshes the parse cache, re-walks git history and rescans security. No re-indexing is needed.
- Semantic search moves to `.repowise/vectors/`. An existing `.repowise/lancedb/` store converts once on first use, with no embedding calls. `repowise doctor --repair` removes the old folder. After going back to 0.62 and forward again, or when two versions share one repository, run `repowise reindex`.
- Saved references (decisions, notes, bookmarks) to C++ template overloads, const and `#if` twins, and C# generic and explicit-interface twins need the new symbol id.
- Commits a coding agent authored under its own identity are credited to the person behind them, so ownership can move.
- Only `REPOWISE_OFFLINE` and `DO_NOT_TRACK` turn off the upgrade check. `REPOWISE_TELEMETRY_DISABLED` does not hide upgrade notices.
- **If your provider is `litellm`,** install the `repowise[litellm]` extra. The first command that needs a model offers to install it, and `repowise doctor` shows the exact command.

```bash
uv tool install "repowise[litellm]"     # uv tool: later upgrades keep it
pipx inject repowise litellm            # pipx: later upgrades keep it
pip install -U "repowise[litellm]"      # pip
```

### 0.62.0: health, the parse cache and ownership refresh once

- Run `repowise update` once. Until then, performance counts read 0 with `stale_model`.
- Contributor counts can go down: bot accounts leave ownership, and one person counts once across names and emails.
- Data files read by path get the origin `data` and leave dead code, the queues, the area map and security headlines.
- `repowise search` defaults to auto mode.
- Runtime evidence is opt in. Run `repowise evidence setup` to see what can be collected.

### 0.61.0: decision mining and the MCP tool list are opt in

- `repowise update` makes no decision model calls unless `decisions.update_mining` is on, and session start lists decisions only with `decisions.session_start` on. `repowise decision config` sets both.
- MCP clients other than Claude Code get the core tool list. Run `repowise config set mcp.tools standard` (or any list) for the wider set.
- `mcp.always_load` is off. Run `repowise config set mcp.always_load true` to turn it on for Claude Code.
- `low_cohesion` is advisory everywhere, `dry_violation` scores only in TypeScript and `error_handling` only in Python, so some scores can rise.

### 0.60.0: the wiki rebuilds once in its new shape

- Your first `update` rebuilds the wiki once. It is free for a wiki built from code, priced and confirmed for a model-written wiki, and deferred to `repowise update --yes` when there is no terminal.
- Key Concepts and Glossary pages are removed. Their config keys warn and are ignored.
- A Claude Code MCP entry moves to `~/.claude.json` the next time `init`, `agents refresh` or `doctor --repair` runs.
- Use `repowise mcp --transport streamable-http`. `--transport sse` prints a deprecation notice.
- `repeated_nesting` is advisory, with no deduction.

### 0.59.0: health and security refresh once, and decision prompts are on

- For Claude Code, a prompt to record a commit's decision fires on `git commit`. Run `repowise decision config capture-prompt --off` to turn it off per repository.
- Agents can accept decision candidates. Run `repowise decision config agent-acceptance --off` to keep acceptance for people.
- Accepting a decision requires text. Pass it with `repowise decision confirm --decision TEXT`.
- `repowise serve` opens the web UI in your browser. Pass `--no-open` or set `REPOWISE_NO_OPEN=1` to turn it off.
- `repowise coverage add` stores nothing from a report that mostly does not map unless you pass `--allow-partial`.
- Excluded paths and wiki style live in `.repowise/config.yaml`.

### 0.58.0: health scoring saturates per category

- Scores move on your first `update`.
- `bumpy_road` is `repeated_nesting`. The old id keeps working in `health-rules.json`, findings and filters.
- `brain_method` is listed without a deduction.
- Run `repowise update --full` to take a fast index to a full one.

<details>
<summary>0.57.0 and older</summary>

### 0.57.0: a wider git window and one provider order

- Git history reads the newest 5,000 commits by default. An existing index keeps the `commit_limit` its `.repowise/config.yaml` records. Set `commit_limit: 5000` there to read the wider window.
- Provider, model and base URL resolve as flag or UI choice, then `.repowise/config.yaml`, then the web UI's global default, then `REPOWISE_PROVIDER` / `REPOWISE_MODEL`. A base URL in `config.yaml` takes precedence over `OPENAI_BASE_URL` and the other `*_BASE_URL` variables.
- DeepSeek defaults to `deepseek-flash` and LiteLLM to `groq/openai/gpt-oss-120b`.
- Read `get_answer`'s `retrieval_quality` through `include=["diagnostics"]`. `/commits/agent-trend` returns `coverage_pct` and `agent_pct_of_covered` in place of `agent_pct`, and `get_context` ownership carries `agent_share` in place of `agent_authored_pct`.

### 0.56.0: git history is re-read once, and `search_codebase` drops `file`

- Read `path` from `search_codebase` rows. `file` is removed.
- `anthropic` and `claude_cli` default to `claude-haiku-5-5`. Pass `--model` to keep another model.
- Request `get_risk`'s `pr_blast_radius` with `include=["blast"]` and owner metrics with `include=["owners"]`. `structural_impact_score`, `overall_risk_score` and `may_break_tests` are dropped by default.
- Bare `repowise health` reads the stored analysis. Pass `--recompute` to run the analysis in process.
- Import cycles count only imports that run, so cycle counts can drop.

### 0.55.0: leaner MCP replies, and unanalysed files carry no score

- MCP results are compact JSON with a lean `_meta`. Set `REPOWISE_MCP_DEBUG_META=1` for the diagnostics and `REPOWISE_MCP_PRETTY_JSON=1` for indented text.
- Request `get_risk` owner metrics (`owner_pct`, `owner_line_pct`, `recent_owner`, `recent_owner_pct`, `bus_factor`, `contributor_count`) with `include=["owners"]`.
- Files in languages health cannot analyse store no score and leave averages, so a repository average can move.
- `repowise dead-code` and `health --refactoring-targets` read stored results when the index is at HEAD. Pass `--recompute` for live refactoring targets.

### 0.54.0: health re-scores once, and some git numbers move

- History windows are measured from the indexed commit. Set `REPOWISE_GIT_WINDOW_ANCHOR=now` to measure from the wall clock.
- Commit and contributor counts can go down, as merge commits are left out and one person's addresses merge.
- `hidden_coupling` is listed but does not lower the score.
- The entry-point list and dependent dead-code findings can shift.

### 0.53.0: health re-scores once, and workspace contracts re-extract

- Your first `update` re-scores every file, and `repowise update --workspace` rebuilds the stored contract maps once.

### 0.52.0: decision capture is stricter, and health re-scores once

- Transcript mining is off by default. Turn it on with `repowise decision source set session --on`.
- `repowise decision confirm` refuses a record whose body only restates its title. Add a reason with `repowise decision add --rationale`, or re-record it.

</details>

### Git history is re-read once when its rules change

When a release changes how git history becomes stored rows, the first `update` re-reads the full history once, with no page generation and no model calls. See [GIT_HOSTS.md](../start/GIT_HOSTS.md#upgrading).

### `health-rules.json` globs match like `.gitignore`

- A single `*` in a per-path rule stops at a path segment. Change `src/legacy/*` to `src/legacy/**` to cover the whole subtree:

```diff
- {"path": "src/legacy/*",  "disabled_biomarkers": ["complex_method"]}
+ {"path": "src/legacy/**", "disabled_biomarkers": ["complex_method"]}
```

- An affected pattern logs `health_rules_glob_narrowed` with the pattern when the file is loaded. Patterns without a `/`, patterns using `**`, and directory prefixes like `vendor/` are unaffected.

## Checking your version

- CLI: `repowise --version`, or `repowise doctor` for an update check with the upgrade command for your install method. `repowise next` in a terminal prints the same line when a newer release is out.
- Claude Code: a session start shows a one-line message when a newer release is out, at most once a day.
- Web UI: the version is shown in the sidebar footer, with a dot when a newer release is available.

## See also

- [CHANGELOG.md](../CHANGELOG.md) for full release notes.
