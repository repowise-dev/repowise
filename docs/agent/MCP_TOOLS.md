# MCP Tools Reference

repowise serves your repo's dependency graph, git history and decisions to AI coding assistants (Claude Code, Codex, Cursor, Cline, Windsurf and any other [Model Context Protocol](https://modelcontextprotocol.io) client) as MCP tools. They answer from the index: dependency graph, git history, generated docs, decision records, health and dead-code analysis. No tool edits your code.

Two opt-in tools go further: `set_finding_status` records a triage verdict in the index, and `generate_refactoring_code` calls your LLM to draft a diff.

18 tools are registered in total. A single-repo server advertises 10 by default: exactly the canonical tools. Workspace mode adds the `list_repos` discovery utility, for 11. 7 specialist tools are opt-in where eligible. That default is what Claude Code is listed. Other clients, which load every schema up front, are listed the five core tools unless `mcp.tools` says otherwise ([Configuring the tool surface](#configuring-the-tool-surface)).

Ten is a deliberate ceiling: a small set of tools is easier for an agent to choose from.

This page says which tool to call and with what arguments. Response fields, the `_meta` envelope and truncation rules are in [MCP_RESPONSE_FIELDS.md](../reference/MCP_RESPONSE_FIELDS.md).

**Canonical tools (default in both modes, 10)**
[get_answer](#get_answer) &middot; [get_context](#get_context) &middot; [get_symbol](#get_symbol) &middot; [search_codebase](#search_codebase) &middot; [get_risk](#get_risk) &middot; [get_change_risk](#get_change_risk) &middot; [get_why](#get_why) &middot; [get_overview](#get_overview) &middot; [get_health](#get_health) &middot; [get_dead_code](#get_dead_code)

**Workspace discovery utility (default in workspace mode, 1)**
[list_repos](#list_repos)

**Opt-in specialists (7, workspace eligibility still applies)**
[get_dependency_path](#get_dependency_path) &middot; [get_execution_flows](#get_execution_flows) &middot; [generate_refactoring_code](#generate_refactoring_code) &middot; [set_finding_status](#set_finding_status) &middot; [get_blast_radius](#get_blast_radius) &middot; [get_architecture](#get_architecture) &middot; [get_conformance](#get_conformance)

---

## Starting the server

```bash
repowise mcp                              # stdio, for Claude Code, Codex, Cursor
repowise mcp --transport streamable-http  # HTTP on port 7338
repowise mcp --transport sse --port 7338  # legacy SSE transport
```

- `repowise init` registers the server with Claude Code and installs its hooks. `repowise init --codex` writes project-local Codex MCP config and hooks.
- `--no-editor-setup` (or `REPOWISE_SKIP_EDITOR_SETUP=1`) skips registration for a scratch clone, worktree or CI run.
- Each Claude config holds one `repowise` entry, so indexing a second repo repoints it. `init` prints a notice first.

---

## Configuring the tool surface

| Tool | Default | Mode |
|------|---------|------|
| `get_answer`, `get_context`, `get_symbol`, `search_codebase`, `get_risk`, `get_change_risk`, `get_why`, `get_overview`, `get_health`, `get_dead_code` | on | single-repo and workspace |
| `list_repos` | on | workspace only |
| `get_dependency_path`, `get_execution_flows`, `generate_refactoring_code`, `set_finding_status` | opt-in | single-repo and workspace |
| `get_blast_radius`, `get_architecture`, `get_conformance` | opt-in | workspace only |

- **Default (single-repo):** 10 tools, exactly the canonical intelligence set.
- **Default (workspace):** those 10 plus `list_repos`, the workspace discovery utility.

Claude Code loads a schema only when the model asks for that tool, so it gets the default set. Every other client sends every schema with every request, so it gets the `core` profile unless you change it.

**The `core` profile** is `get_answer`, `get_context`, `get_symbol`, `search_codebase` and `get_why`, plus `list_repos` in workspace mode: about 1,400 tokens of schema against about 3,300 for the standard set.

**The `lean` profile** is `get_answer`, `get_context`, `get_symbol`, `search_codebase`, `get_risk` and `get_why`, plus `list_repos` in workspace mode. With `mcp.tools` set to `lean` or `core`, `repowise init` skips the Claude Code tool-search recommendation.

**Always-load** (Claude Code, off by default): `repowise config set mcp.always_load true` keeps the four read tools (the core profile without `get_why`) loaded from the first turn, for about 2.5k more tokens a turn. Restart the agent after the change.

`repowise agents add` prints what each connected agent lists, and `repowise init --progress json` carries the same in `mcp_tools`. `repowise doctor` shows each agent's profile, tool count and any `--tools` pin, and warns when an agent loads repowise under two names at once, such as the plugin beside a project `.mcp.json` entry.

| Value | Lists |
|-------|-------|
| unset | each client's default: `standard` on Claude Code, `core` elsewhere |
| `core` | the core profile |
| `lean` | the lean profile |
| `standard` | the default set above, on every client |
| `all` | every tool usable in this mode |
| a profile, then `+name` / `-name` | that profile adjusted |
| `+name` / `-name` alone | each client's default adjusted |
| plain names | exactly those tools |

`config set` and `agents add --tools` refuse a name that is no profile or tool, and
`repowise doctor` reports one already saved. The server leaves such a name out; when
every name in a list is unknown, each client gets its default.

One setting, `mcp.tools`, sets it for every client:

```bash
repowise config set mcp.tools standard            # Claude Code's set on every client
repowise config set mcp.tools "core +get_health"  # core plus one specialist
repowise config reset mcp.tools                   # back to each client's default
repowise agents add --target cursor --tools core  # same setting, while wiring an agent
```

```yaml
mcp:
  tools: ["+get_execution_flows", "-get_dead_code"]   # adjust each client's default
# tools: ["core", "+get_health"]                       # a profile, adjusted
# tools: ["get_answer", "get_context"]                 # explicit allowlist
# tools: all                                           # every tool usable in this mode
```

`repowise mcp --tools` in one client's server entry pins that client alone and wins over the setting:

```bash
repowise mcp --tools "+get_execution_flows"   # each client's default plus one
repowise mcp --tools "get_answer,get_context"  # explicit allowlist
repowise mcp --tools lean                      # agent-lean profile
repowise mcp --all                             # every tool usable in this mode
```

- Restart the server, or the agent, after a change.
- Unknown names are ignored with a warning, as are workspace-only tools outside workspace mode.
- A tool left out only by a client's default still answers if the agent calls it. One the setting removes is not served at all.
- The dashboard's Agents settings write the same setting and show what each tool's schema costs. See [CONFIG.md](../reference/CONFIG.md#the-mcp-block).

---

## Reading a response

Every tool returns JSON with a `_meta` envelope ([fields](../reference/MCP_RESPONSE_FIELDS.md#the-_meta-envelope)). Check:

- `stale_warning`: the commit the facts describe and what differs from it. Read the files this response served from disk. Absent means current.
- `complete`: content verified against the live file. Do not re-read it.
- `degraded`: the parts of the server that failed for this call. A degraded empty result is a failed read, not an empty repository.
- `get_answer`'s top-level `confidence` is its one trust signal.
- Empty fields, `null` and a `false` status flag are not sent. Absence means nothing to report.
- Diagnostics (`timing_ms`, index commits and age, budget accounting) ride only on `get_overview`. `REPOWISE_MCP_DEBUG_META=1` restores them everywhere.

### Reversible truncation: `_meta.omitted`

Responses fit 24,000 characters (32,000 with a nonempty `include` for most tools). Cut content goes to the [omission store](DISTILL.md#the-omission-store). Restore a ref from `_meta.omitted` with `repowise expand <ref>` or `get_symbol("repowise#<ref>")`. A list that was cut carries `<key>_total`, its size before the cut. [Details](../reference/MCP_RESPONSE_FIELDS.md#truncation-and-recovery).

### Unrecognised arguments: `ignored_arguments`

A value outside a closed vocabulary (a misspelled `kind`, `include` key or `mode`) is dropped, never applied as a filter matching nothing, and named in `ignored_arguments` with the valid values. [Per-tool shapes](../reference/MCP_RESPONSE_FIELDS.md#ignored-arguments).

### Private files

The tools do not read these, in any folder:

- `.git/` and `.repowise/`
- `.env`, `.envrc`, `.env.*`, `.env-*`, `.env_*` and `*.env`
- `.npmrc`, `.pypirc`, `.netrc`, `.pgpass`, `.git-credentials`, `.htpasswd`, `.aws/credentials`, `.docker/config.json`, `.kube/config`
- `secret` and `secrets` with `.json`, `.toml`, `.yaml` or `.yml`, `service-account*.json`, `*.tfvars`
- `*.key`, `*.pem` and private SSH keys (`id_rsa` and the like)
- a copy of one (`id_rsa.bak`)

Asked for by path, they answer that the path is private. Line searches and `references` skip them, and say so in `not_searched` next to `complete`, whether there was a match or not. Decisions are not mined from them, and a stored one that was is not served. Read as any other file: templates (`.env.example`, `prod.tfvars.sample`, `secrets.template.yaml`), a Helm chart's `charts/<name>/templates/secret.yaml`, `*.schema.json`, and `.key` translations in a folder such as `locales/` or `i18n/`. The web UI's file view follows the same rule.

### Parameters accepted but not advertised

A parameter or `include` value marked "Accepted, not advertised" below is left out of the schema to save tokens. The server still validates and applies it when a call passes it.

---

## Which tool for which question

| Question | Tool |
|----------|------|
| How does X work? Where is Y? Why is Z like this? | `get_answer` |
| I am new to this repo. What is the shape of it? | `get_overview` |
| What is in this file, who calls this function, who owns it? | `get_context` |
| Show me this file's structure without reading all of it | `get_context(include=["skeleton"])` |
| Give me the body of this one symbol | Read the `path:start-end` a reply names; `get_symbol` for an omission ref |
| Find the symbol, file or page matching this name or topic | `search_codebase` |
| Is this file risky to touch? What has broken here before? | `get_risk` |
| What could my set of changed files break, and which tests should run? | `get_risk(changed_files=[...])` |
| What did this commit, range or uncommitted diff make worse? | `get_change_risk` |
| Why was it built this way? Is there a decision governing it? | `get_why` |
| What should we fix first? Which files are least healthy? | `get_health` |
| Is the file I just edited healthier or worse? | `get_health(targets=[...])` |
| What can we delete? | `get_dead_code` |
| Which repos does this server serve? | `list_repos` (workspace) |
| How are these two files connected? | `get_dependency_path` (opt-in) |
| What runs when this entry point is called? | `get_execution_flows` (opt-in) |
| Turn this refactoring plan into a diff | `generate_refactoring_code` (opt-in) |
| Record that a refactoring plan is a false positive | `set_finding_status` (opt-in) |
| Which services in other repos depend on this one? | `get_blast_radius` (workspace, opt-in) |
| How coupled is the whole system? | `get_architecture` (workspace, opt-in) |
| Does the system obey our declared dependency rules? | `get_conformance` (workspace, opt-in) |

Every `repo` parameter takes a workspace repo alias and defaults to the default repo. `"all"` support is in [Workspace mode](#workspace-mode).

---

## `get_answer`

Answers a how, where or why question in one call: hybrid retrieval over the wiki and symbol index, then a cited answer. Call it first for any question. Skip it when you know the exact file or symbol (use `get_context`, or read its line range).

| Parameter | Type | Default | Meaning |
|-----------|------|---------|---------|
| `question` | string | required | One specific question in plain language, naming the behaviour, input or error. Split a multi-part task |
| `scope` | string | none | Path prefix to restrict retrieval, e.g. `"src/auth/"` |
| `include` | list[string] | none | `evidence` (full evidence, larger budget, ignored without an LLM provider), `diagnostics` (adds `retrieval_quality`) |
| `identifiers` | list[string] | none | Fill it in on every call, guesses are fine: up to 12 code names (functions, classes, modules, config keys). They rank files as a retrieval leg of their own, beside the question's, and are never added to the question. A bare string is one name; blanks and exact repeats are dropped, and names past 12 or over 100 characters are counted in `_meta.ignored_arguments`. A name that stands only in files the reply does not list comes back with its line in `identifiers_elsewhere`, one that stands in no file in `identifiers_not_found` |
| `repo` | string | default repo | `"all"` not supported |

**Returns** `answer`, `confidence`, `citations`, `symbol_bodies`, `candidate_files`, `best_guesses` ([fields](../reference/MCP_RESPONSE_FIELDS.md#get_answer)). On `low`, read the named rows, then `candidate_files`, before searching again. Without a model set up for repowise it answers from retrieval, marked `degraded`; an API key only found in the environment is named in `unused_key`, not used.

A question about speed adds `measured`: up to 3 measured functions from stored runs, the same rows `get_health(include=["performance"])` lists. With nothing to rank, `measured` carries `status` (`no_runtime_data`, `no_program_run`, `stale`, `needs_update`, `ahead_of_index`, `not_ranked`) and the `command` to run.

A question about production failures on a repository with a stored error run adds `errors`: up to 3 error groups with where each was raised, its route and the tests covering it. A route, file, function or exception type the question names must match a group, or no block is added.

A why-question also cites the decisions in force ([`get_why`](#get_why)), with background records labelled as not binding. Fields: [MCP_RESPONSE_FIELDS.md](../reference/MCP_RESPONSE_FIELDS.md#get_answer).

```
get_answer(question="How does the authentication flow work?")
```

---

## `get_context`

A triage card per file, module or symbol: summary, symbols with signatures, hotspot and fix-history cues, ownership, decisions. Relationships, not source. Use it before reading or editing, batching every target in one call. Use `include=["skeleton"]` or read the file rather than one call per signature.

| Parameter | Type | Default | Meaning |
|-----------|------|---------|---------|
| `targets` | list[string] | required | Paths, module paths, `"path::Symbol"`, `"component:<name>"`, `"change:<id>"`, `"package:<name>"` |
| `include` | list[string] | none | `full_doc`, `ownership`, `last_change`, `callers`, `callees`, `references`, `decisions`, `skeleton`, `health`, `doc_drift`, `symbols`, `changes`, `suspects` (with `symptom`), `files`, `errors` ([what each adds](../reference/MCP_RESPONSE_FIELDS.md#context-opt-in-blocks)). Accepted, not advertised: `references+`, `skeleton+`, `metrics`, `community`, `facts`, `provenance` |
| `compact` | bool | `true` | `false` adds the structure block, imports and docstrings. Accepted, not advertised |
| `symptom` | string | none | Issue text, error or stack trace for `suspects` to rank against instead of path words; sent alone, it adds `suspects` |
| `rename_to` | string | none | New name for one symbol target: adds `references` with per-line `edits` to preview the rename. Nothing is written; an invalid name goes to `ignored_arguments` |
| `repo` | string | default repo | `"all"` returns an error |

Target kinds:

- `path::Symbol`: a miss falls back to the file's card.
- A directory: a module card built from the indexed files under it. `include=["files"]` lists every file with `has_test` and its covering tests, for "which files here have no test". `ownership` and `last_change` roll up per-file history ([fields](../reference/MCP_RESPONSE_FIELDS.md#files)).
- `component:<name>`: declared context and rolled-up facts, from [`.repowise/components.yaml`](../reference/CONFIG.md#repowisecomponentsyaml) or derived.
- `change:<id>` (`change:pr-123` or a commit sha): one [Change Record](../reference/CLI_REFERENCE.md#repowise-changes).
- `package:<name>` (`package:requests`, `package:npm:lodash`): where a package is imported ([PACKAGE_USAGE.md](../reference/PACKAGE_USAGE.md)).

**Returns** `targets` (one card each), plus `dropped_targets` and `recovery` when the budget forced targets out ([fields](../reference/MCP_RESPONSE_FIELDS.md#get_context)). A symbol row's line range is what to read for its body. Before concluding nothing calls a symbol, read the `*_basis` beside an empty `callers` list. `references` gives a rename's edit set.

```
get_context(targets=["src/auth/middleware.ts", "src/api/routes.ts"], include=["callers"])
get_context(targets=["src/big_module.py"], include=["skeleton"])
```

---

## `get_symbol`

Verified, line-numbered source for one symbol, a live line range, or an omission ref. A follow-up read, not an entry point: use it on an omission ref or an id another response gave you. A `path:start-end` a reply names (`next_actions`, a skeleton fold, a continuation) is a range to read with your own file tools. `get_answer` already ships `symbol_bodies`.

| Parameter | Type | Default | Meaning |
|-----------|------|---------|---------|
| `symbol_id` | string | none | `"path/file.py::Name"`, `"path/file.py:140-180"` (live range, 200 lines max), `"path/file.py:140"` (the symbol holding that line) or `"repowise#<ref>"`. A bare file path returns its top-level symbol names to pass back |
| `id` | string | none | Alias for `symbol_id` |
| `reference` | object | none | A `continuation_reference` or `fetch_reference` this tool emitted, unchanged. Accepted, not advertised |
| `context_lines` | int | `0` | Extra lines before and after, 0 to 50. Accepted, not advertised |
| `depth` | int | `1` | 2 or 3 adds the bodies it calls, transitively |
| `query` | string | none | Omission refs: keep lines matching this regex or substring. Read as `symbol_id` when none is given |
| `repo` | string | default repo | `"all"` not supported |

**Returns** `source` (about 600 lines max), bounds, `kind`, `facts`, `tests`, `truncated`, `candidates`, `callee_bodies`. A class comes back `outlined`, as its member signatures ([fields](../reference/MCP_RESPONSE_FIELDS.md#get_symbol)).

```
get_symbol(symbol_id="src/auth/service.py::login", depth=2)
get_symbol(symbol_id="repowise#a1b2c3d4e5f6", query="FAILED")
```

---

## `search_codebase`

Hybrid search routed by query shape: identifiers hit the symbol index, paths resolve files, prose runs wiki-semantic search, and a grep pattern (`a|b|c` or a regex such as `enqueue\(`) serves the lines it matches. A plain word (`routing`) with no symbol hits is answered from concept search, and `note` says so. A code-shaped miss (`foo_bar`) never falls back to pages. Use it for ranked hits, such as resolving an identifier to a `symbol_id`. For a question, use `get_answer`.

| Parameter | Type | Default | Meaning |
|-----------|------|---------|---------|
| `query` | string | `""` | Identifier, `a\|b` alternation, regex, path or natural language. Required unless `pattern` is given |
| `pattern` | string | none | Alias for `query`, which wins when both are given. Accepted, not advertised |
| `limit` | int | `5` | Max results (distinct files outside `symbol` mode), up to 20 |
| `mode` | string | `"auto"` | `auto`, `concept`, `symbol`, `path`, `hybrid`; unknown runs as `auto` |
| `kind` | string | none | `implementation`, `test`, `config` or `doc` (prose files and document sections). `code` is the first three together |
| `symbol_kind` | string | none | Symbol filter, e.g. `function`, `class`, `method` |
| `page_type` | string | none | One page type, usually `file_page` or `module_page`. Accepted, not advertised |
| `scope` | string | none | Path prefix to search under, e.g. `"packages/ui"`; several, comma-separated. With `repo="all"` it is read in every repo |
| `repo` | string | default repo | In a workspace, `"all"` searches every repo; a single-repo server does not advertise it and serves it as the one repo |

**Returns** `results`, `candidates` (openable file paths), and `lines` with `complete` for identifier, literal, alternation and regex queries ([fields](../reference/MCP_RESPONSE_FIELDS.md#search_codebase)). Before a Read, read `candidates`: some `results` are pages, not files.

```
search_codebase(query="GitIndexer index_repo")
search_codebase(query="login", mode="symbol", symbol_kind="method")
search_codebase(query="short_code|share_code|public_code")
search_codebase(query="useSession", scope="packages/auth, apps/web")
```

On an index with no embedder, `_meta.semantic_search: false` marks every reply, and rows are keyword matches.

---

## `get_risk`

What history says about touching a file: hotspot, bug-fix record, owners, co-change partners, dependents and security signals. With `changed_files` (PR mode) it leads with a `directive`: what may break and which tests to run. To review the diff itself, use `get_change_risk`.

| Parameter | Type | Default | Meaning |
|-----------|------|---------|---------|
| `targets` | list[string] | `changed_files` | File paths to assess |
| `changed_files` | list[string] | none | Files in a change; switches on PR mode |
| `include` | list[string] | none | `graph`, `owners`, `tests`, `blast` ([what each adds](../reference/MCP_RESPONSE_FIELDS.md#get_risk)). Accepted, not advertised: `churn`, `scales`, `changes` (the same block as `get_context` `changes`), `hotspots` (the repository's hotspots outside the targets) |
| `since` | string | none | `YYYY-MM-DD`, or `<N>d` back from the indexed commit. Limits `co_change_partners` to commits since then. Without it, partners span the indexed history, weighted toward recent commits |
| `repo` | string | default repo | `"all"` not supported |

**Returns** per-file `hotspot_score`, `health_score`, `dependents_count`, `co_change_partners`, `primary_owner`, `security_signals`, plus in PR mode `directive` with `may_break`, `tests_to_run`, `tests_to_update`, `reach` ([fields](../reference/MCP_RESPONSE_FIELDS.md#pr-mode-directive)). Dependent counts are a floor. `reach` is an uncalibrated band, not a probability.

```
get_risk(targets=["src/auth/middleware.ts"])
get_risk(changed_files=["src/api/routes.ts", "src/middleware/cors.ts"])
get_risk(targets=["src/auth/middleware.ts"], since="90d")
```

---

## `get_change_risk`

Reviews a commit, a range, or uncommitted work by comparing the two revisions directly, with no index refresh: what it made worse (defect, maintainability, performance), which tests cover the changed lines, and the files' fix record. Use it before merging. Use `get_risk` for an indexed file's history.

| Parameter | Type | Default | Meaning |
|-----------|------|---------|---------|
| `revspec` | string | uncommitted work | A commit, `base..head`, or `base...head` (from the merge-base). Pass `HEAD` when the tree is clean |
| `extensions` | list[string] | all | File suffixes to count, e.g. `[".py", ".ts"]` |
| `exclude_patterns` | list[string] | none | Gitignore-style paths to omit, plus a root `.riskignore` |
| `include_paths` | list[string] or string | all | Gitignore-style paths to keep, as a list or comma-separated string |
| `baseline` | int | `200` | Recent commits sampled for percentiles; `0` disables |
| `include` | list[string] | none | `findings`, `diagnostics`, `scales`, `tests`. Accepted, not advertised: `evidence` (the record `repowise changes show` prints) |
| `finding_id` | string | none | Expand one `health_delta` finding |
| `per_commit` | bool | `false` | With a range, one compact row per commit (up to 30) in place of the review |
| `repo` | string | default repo | `"all"` not supported |

`include_paths` and `exclude_patterns` scope the score and per-file blocks. `impacted_tests` always covers the whole change.

**Returns** `directive.status` (the verdict), `health_delta`, `impacted_tests`, `patch_coverage`, `fix_history`, `diff_shape` ([fields](../reference/MCP_RESPONSE_FIELDS.md#get_change_risk)). When the change pastes code that already exists elsewhere, `new_duplication` names up to 5 matching ranges to reuse instead. It never changes the verdict.

```
get_change_risk()
get_change_risk(revspec="main..HEAD", exclude_patterns=["tests/"])
get_change_risk(revspec="main..HEAD", finding_id="chf_27a13be11e7ee33f")
get_change_risk(revspec="main..HEAD", per_commit=True)
```

---

## `get_why`

Why code is shaped as it is: decision records, plus git archaeology and mined rationale comments with `include=["history"]` when no decision governs a path. Call it before a refactor or before diverging from a pattern.

| Parameter | Type | Default | Meaning |
|-----------|------|---------|---------|
| `query` | string | none | A question or a path. Omit for the decision health dashboard |
| `targets` | list[string] | none | Paths to anchor a question to, or to ask about alone |
| `id` | string | none | A decision id or `ev_...` evidence id from an earlier response |
| `reference` | object | none | An evidence reference this tool emitted, unchanged. Accepted, not advertised |
| `repo` | string | default repo | Or `"all"`, only with a `query` |

A question searches decisions. A path (or `targets` alone) returns the rules in force (`decisions`) and at most two background records (`candidates`, not binding). `include=["history"]` adds the origin story, withdrawn records, git archaeology and rationale comments. `id` resolves one record, and no arguments returns the dashboard (stale decisions, conflicts, ungoverned hotspots). With `decisions.mode: off`, every call returns `{"decisions": "off", ...}`. While no decision is in force, the first answer of a session carries `seed`, a note asking the agent to offer the user `repowise decision discover` once (not under `read_only`, and not before setup is done).

**Returns** `decisions` (binding), `candidates` (hints, not rules), `history`, `answer_basis` ([fields](../reference/MCP_RESPONSE_FIELDS.md#get_why)).

```
get_why(query="why JWT over sessions?")
get_why(query="src/payments/processor.ts")
get_why()
```

---

## `get_overview`

Orientation for an unfamiliar repo: summary, key modules, entry points, layers, code health, riskiest files and this week's top actions. Call it once, first. It does not change within a session.

| Parameter | Type | Default | Meaning |
|-----------|------|---------|---------|
| `include` | list[string] | none | `content` (full essay), `outline`, `tour`, `decisions`, `graph`, `ownership`, `components` (with file counts), `changes`, `actions` (the quarter too), `tools` (enabled tools, opt-ins, recipes), `scope` |
| `repo` | string | default repo | Or `"all"` for the cross-repo topology, where only `include=["tools"]` applies |

**Returns** `content_md`, `key_modules`, `entry_points`, `commands`, `architecture`, `code_health`, `git_health`, `next_actions`, `more` ([fields](../reference/MCP_RESPONSE_FIELDS.md#get_overview)).

```
get_overview()
get_overview(include=["outline", "content"])
```

---

## `get_health`

Code-health scores and findings from stored analysis, across defect risk, maintainability and performance. No `targets` gives a dashboard led by `fix_first`, one ranked queue. `targets` scores those files. It never recomputes (commit, then `repowise update`) and makes no LLM calls.

| Parameter | Type | Default | Meaning |
|-----------|------|---------|---------|
| `targets` | list[string] | none (dashboard) | File paths or `module:<name>`; misses go to `unresolved` |
| `include` | list[string] | none | Blocks: `biomarkers`, `refactoring`, `trend`, `coverage`, `accuracy`, `signals`, `churn_complexity`, `untested_complexity`, `doc_drift`, `semantics`, `unverified`, `recipe`, `what_if`, `errors` (with `suspects`, changes to read per group), `backlog` (Fix first's later items in place of its queue) ([what each adds](../reference/MCP_RESPONSE_FIELDS.md#opt-in-blocks)). Dimensions: `performance` (also adds `performance_measured`, what stored profiles ranked), `defect`, `maintainability`, `advisory` |
| `only` | list[string] | none | Keep these top-level keys; identity, totals and recovery always survive |
| `limit` | int | `20` | Rows per ranked list, max 50; `0` for none |
| `cursor` | int | `0` | Offset into a ranked list (or `fix_first` when named in `only`); `recovery` names the next call |
| `fix_id` | string | none | One `fix_first` item (`fix1_...`) or `next_actions` action (`act_...`) in full |
| `finding_id` | string | none | One finding |
| `plan_id` | string | none | One refactoring plan; `include=["recipe"]` adds its preconditions, ordered steps, postconditions and what it must not do |
| `opportunity_id` | string | none | `perf...` or `refop...` |
| `refactoring_view` | string | `"diversified"` | `diversified`, `canonical`, `file_spread` |
| `refactoring_scope` | string | `fix_first` without targets, `all` with | Which opportunities, and their plans, to list |
| `refactoring_type` | string | none | `break_cycle`, `extract_class`, `extract_helper`, `extract_method`, `move_method`, `split_file` |
| `refactoring_confidence` | string | none | `high`, `medium`, `low` |
| `refactoring_effort` | string | none | `S`, `M`, `L`, `XL` |
| `performance_view` | string | `detail` | `detail` or `summary` |
| `performance_context` | string | `production` | `production`, `tooling`, `test`, `unknown`, `all` |
| `performance_boundary` | string | none | `db`, `network`, `filesystem`, `subprocess`, `lock`, `none` |
| `performance_confidence` | string | none | `high`, `medium`, `low` |
| `performance_actionability` | string | none | `plan_ready`, `advisory`, `investigate`, `expected` |
| `performance_sort` | string | `rank` | `rank`, `leverage`, `observations` |
| `scope` | string | `"all"` | `production` drops test, tooling, vendored and generated files from every figure |
| `counts` | string | `"everything"` | `code_shape` drops the git-derived half of the score |
| `repo` | string | default repo | `"all"` not supported |

- Pass only one of `fix_id`, `finding_id`, `plan_id`, `opportunity_id`. Two return `mode: "conflict"`.
- `fix_first` shows five items unless `limit` comes with `only=["fix_first"]`, which pages up to 25. Its items are the due queue (`now`, `next`); `later` items are the backlog, listed by `include=["backlog"]` (`backlog_call`).
- Pair `include` with `only` to keep one block, e.g. `get_health(include=["refactoring"], only=["refactoring_opportunities"])`.

**Returns** `mode`, `fix_first`, `kpis`, `gap_analysis`, `worst_files`, `high_leverage_files`, `top_findings`, `unresolved` ([fields](../reference/MCP_RESPONSE_FIELDS.md#get_health)). A `fix_first` lead carries `first_step` and `verify`, so you can start it without a `fix_id` call.

```
get_health(only=["fix_first"], limit=25)
get_health(only=["fix_first"], limit=25, cursor=25)
get_health(fix_id="fix1_...")
get_health(fix_id="act_...")
get_health(include=["refactoring"], only=["refactoring_plans"], limit=15, refactoring_scope="all")
get_health(targets=["src/api/server.py"], include=["signals"])
get_health(include=["performance"], only=["performance_summary"])
get_health(include=["performance"], only=["performance_measured"], limit=10)
get_health(include=["coverage"], only=["coverage"])
```

---

## `get_dead_code`

Unreachable files, unused exports, unused internals and zombie packages, tiered by confidence. For a cleanup pass, not a targeted fix.

| Parameter | Type | Default | Meaning |
|-----------|------|---------|---------|
| `kind` | string | all | `unreachable_file`, `unused_export`, `unused_internal`, `unused_method`, `zombie_package` |
| `min_confidence` | float or string | `0.5` | Floor; or `"high"` (0.7), `"medium"` (0.5), `"low"` (everything stored, as `0.4`) |
| `tier` | string | all | `high` (0.7+), `medium` (0.5 to 0.7), `low` (needs a look: listed on request, counted in `summary.need_a_look`) |
| `safe_only` | bool | `false` | Only what is safe to delete: drops runtime-load risk such as dynamic imports and framework-registered functions |
| `limit` | int | `10` | Per tier, clamped to 25 |
| `directory` | string | none | Path-prefix filter |
| `owner` | string | none | Primary-owner filter |
| `group_by` | string | none | `directory` or `owner` rollup |
| `include_internals` | bool | `false` | Private symbols. Withheld for low precision, so they stay unlisted; `repowise dead-code --include-internals` lists them |
| `include_zombie_packages` | bool | `true` | Monorepo package findings |
| `no_unreachable` | bool | `false` | Skip unreachable-file findings |
| `no_unused_exports` | bool | `false` | Skip unused-export findings |
| `include_unverified` | bool | `false` | Also show provisional types and gated-language findings |
| `finding_id` | string | none | Open one finding, whatever its triage status, with every field |
| `repo` | string | default repo | Or `"all"` to aggregate across repos |

**Returns** `tiers`, `summary`, and `by_directory` or `by_owner` with `group_by` ([fields](../reference/MCP_RESPONSE_FIELDS.md#get_dead_code)).

```
get_dead_code()
get_dead_code(tier="high", safe_only=true)
get_dead_code(kind="unused_export", group_by="owner")
```

---

## `list_repos`

Lists the repos this server serves, to find the `repo` value for other tools. Default in workspace mode only (a single-repo server is bound to one repository). No parameters.

**Returns** `workspace`, `workspace_root`, `default_repo`, `repos` ([fields](../reference/MCP_RESPONSE_FIELDS.md#list_repos)).

```
list_repos()
```

---

## `get_dependency_path`

Opt-in (`mcp.tools: ["+get_dependency_path"]` or `--tools "+get_dependency_path"`, the same for every opt-in). The shortest dependency path between two files or modules, or, when none exists, context to debug the gap.

| Parameter | Type | Default | Meaning |
|-----------|------|---------|---------|
| `source` | string | required | Source file or module path |
| `target` | string | required | Target file or module path |
| `repo` | string | default repo | `"all"` not supported |

```
get_dependency_path(source="src/api/routes.py", target="src/db/models.py")
```

---

## `get_execution_flows`

Opt-in. The top-scored entry points with a breadth-first call trace from each, marking community-boundary crossings: what runs end to end.

| Parameter | Type | Default | Meaning |
|-----------|------|---------|---------|
| `top_n` | int | `10` | Entry points to trace, 1 to 50 |
| `max_depth` | int | `8` | Trace depth per flow, 1 to 20 |
| `entry_point` | string | none | Trace from this symbol, overriding `top_n` |
| `repo` | string | default repo | `"all"` not supported |

```
get_execution_flows(entry_point="src/cli/main.py::main", max_depth=4)
```

Naming an `entry_point` adds `effects`: what running it does outside the process. Each row is one of `requests` (HTTP, gRPC, socket), `sends` (a message or event), `reads`, `writes` or `runs` (a database function, or a statement whose verb the code does not show), with the function and line, the calls it took to get there, and how sure the weakest call link is. The rows are a floor. `stopped` counts what the walk met and did not follow, and `not_read` names what it could not see, so an empty list never means the entry point does nothing. Requests and messages come from the stored contracts: the workspace's, or the repo's own unless `contracts.in_repo` is off.

---

## `generate_refactoring_code`

Opt-in. Turns one plan from `get_health(include=["refactoring"])` into code and a unified diff, grounded on the plan and its source spans. Extract Class results include an LCOM4 before-and-after check. It calls the repo's LLM and caches by content hash, so an unchanged plan never regenerates. Adding it to the surface is the opt-in step. Generation also needs `refactoring.llm.enabled: true` in `.repowise/config.yaml` (off by default).

| Parameter | Type | Default | Meaning |
|-----------|------|---------|---------|
| `suggestion_id` | string | required | A plan `id` from `get_health` |
| `repo` | string | default repo | `"all"` not supported |

**Returns** the plan, code and diff, or `generation.available: false` with `reason: "disabled"`, or `error: "no_provider"` ([fields](../reference/MCP_RESPONSE_FIELDS.md#generate_refactoring_code)).

```
generate_refactoring_code(suggestion_id="a1b2c3d4")
```

---

## `set_finding_status`

Opt-in. Records a durable verdict on one refactoring plan, surviving later analysis runs. Returns the new status and its timestamp.

| Parameter | Type | Default | Meaning |
|-----------|------|---------|---------|
| `suggestion_id` | string | required | A plan `id` or `public_id` from `get_health` |
| `status` | string | required | `false_positive` (never re-emitted), `acknowledged` (seen, still listed), `resolved` (stays resolved if the detector still fires), `open` (resets) |
| `reason` | string | `"agent"` | Free-text audit note |
| `repo` | string | default repo | `"all"` not supported |

```
set_finding_status(suggestion_id="a1b2c3d4", status="false_positive", reason="the class is a DTO")
```

---

## `get_blast_radius`

*Workspace only, opt-in.* Services in other repos structurally reachable from a changed service, ranked by an uncalibrated 0 to 1 path weight (not a breakage probability). Structural edges (HTTP, gRPC, events, packages) outrank co-change.

| Parameter | Type | Default | Meaning |
|-----------|------|---------|---------|
| `targets` | list[string] | required | Node ids (`repo` or `repo::service/path`), repo aliases, or a published symbol's id |
| `max_depth` | int | `3` | Reachability depth, 1 to 8 |
| `include_behavioral` | bool | `true` | Include co-change edges |

**Returns** impacted services with `score` and `distance`, `impacted_repos`, `symbol_targets` with guarding tests ([fields](../reference/MCP_RESPONSE_FIELDS.md#get_blast_radius)).

```
get_blast_radius(targets=["backend"])
```

---

## `get_architecture`

*Workspace only, opt-in.* Whole-system structure from structural edges: propagation cost, the largest cyclic core, service roles, and a deterministic 1 to 10 score with what it covers. No parameters.

**Returns** `score`, `score_coverage`, `architecture_type`, `propagation_cost_pct`, `core_members`, `role_breakdown` ([fields](../reference/MCP_RESPONSE_FIELDS.md#get_architecture)).

```
get_architecture()
```

---

## `get_conformance`

*Workspace only, opt-in.* Cross-repo dependencies breaking the rules under `conformance:` in `.repowise-workspace.yaml`, plus circular service dependencies. Without opting in, the same findings reach `get_risk`'s PR directive as `conformance_violations` and `dependency_cycles`.

| Parameter | Type | Default | Meaning |
|-----------|------|---------|---------|
| `repo` | string | whole workspace | Limit to findings involving this repo |

**Returns** `violations`, `cycles`, `violation_count`, `rules_evaluated` ([fields](../reference/MCP_RESPONSE_FIELDS.md#get_conformance)).

```
get_conformance(repo="frontend")
```

---

## Workspace mode

A server started inside a [workspace](../scale/WORKSPACES.md) serves every repo from one process. `repowise mcp --no-workspace` forces single-repo mode for a nested repo. A `repo` parameter takes an alias, path or absolute path from `list_repos`. Omitted, it targets, in order:

1. The repo the streamable HTTP server URL names with `?repo=<alias or path>`. A value that names no repo, or one the credential may not read, is refused on every call, never ignored.
2. The repo the client's MCP roots name, skipping repos the credential may not read. A root in a git worktree is served like `repo=<that path>`.
3. The default repo. On a shared HTTP server with several repos, `_meta.default_repo_note` then names the repo that answered and why: no roots, no root in a repo the credential may read, roots unanswered, or roots spanning several repos, where the first wins.

A stdio server is launched per client, so its default is the repo it was started in. The client's roots still take precedence there, without a note.

| Tool | `repo="all"` |
|------|--------------|
| `search_codebase` | Yes: federated search, merged results |
| `get_overview` | Yes: cross-repo topology (co-changes, package dependencies, API contracts), no single-repo detail |
| `get_dead_code` | Yes: aggregated findings |
| `get_why` | Only with a `query`, not the dashboard or an `id` |
| `get_answer`, `get_context`, `get_symbol`, `get_risk`, `get_change_risk`, `get_health` | No |
| `get_dependency_path`, `get_execution_flows`, `generate_refactoring_code`, `set_finding_status` | No |
| `get_conformance` | No `"all"`; omitting `repo` covers the workspace |
| `get_blast_radius`, `get_architecture`, `list_repos` | No `repo` parameter; always the whole workspace |

A CLI command in a reply about a non-default repo names that repo, so it runs correctly from the workspace root.

A tool marked No returns an error naming the aliases for `repo="all"`. A `repo="all"` call queries 4 repos at a time with 60 seconds each (`REPOWISE_WORKSPACE_CONCURRENCY`, `REPOWISE_WORKSPACE_REPO_TIMEOUT_S`). Repos that failed are listed in `repos_failed`, and repos behind their checkout in `repos_stale`, while the rest answer.

### Routing without `repo`

- `get_context`, `get_symbol`, `get_risk` and `get_health` route each path or `path::Name` target: the default repo if the file is there, else the one other repo that has it. Routed results carry `repo`.
- `<alias>:<target>` (e.g. `web:src/app.ts::App`) names the repo outright.
- A path in several other repos returns `candidates`. A path in none gets a `hint` naming `search_codebase(repo="all")`.
- `get_context` takes a batch spanning repos. `get_risk` and `get_health` answer one repo per call and name the per-repo calls.
- `get_context` and `get_symbol` route a bare symbol name the same way, and a `repowise#<ref>` ref resolves in whichever repo holds it.

Single-repo tools also gain cross-repo evidence: `get_context` (`cross_repo`), `get_risk` PR mode (`will_break_consumers` and more), `get_change_risk` (`cross_repo`, with consumer-side tests), and `get_dead_code` (lower confidence on findings another repo imports). Fields: [MCP_RESPONSE_FIELDS.md](../reference/MCP_RESPONSE_FIELDS.md). Setup, contracts and the system graph: [WORKSPACES.md](../scale/WORKSPACES.md).

---

Hooks complement these tools with passive context: see [HOOKS.md](HOOKS.md) and [CODEX.md](CODEX.md).
