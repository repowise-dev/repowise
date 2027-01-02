# MCP Response Fields

Use this page to read what a repowise MCP tool returned and pick your next call. [MCP_TOOLS.md](../agent/MCP_TOOLS.md) says which tool to call and with what arguments.

## Contents

- [The `_meta` envelope](#the-_meta-envelope)
- [On the wire](#on-the-wire)
- [Truncation and recovery](#truncation-and-recovery)
- [Ignored arguments](#ignored-arguments)
- [Next-call shape](#next-call-shape)
- [Guessed calls](#guessed-calls)
- [Workspace routing](#workspace-routing)
- Per tool: [get_answer](#get_answer) · [get_context](#get_context) · [get_symbol](#get_symbol) · [search_codebase](#search_codebase) · [get_risk](#get_risk) · [get_change_risk](#get_change_risk) · [get_why](#get_why) · [get_overview](#get_overview) · [get_health](#get_health) · [get_dead_code](#get_dead_code) · [list_repos](#list_repos) · [workspace tools](#workspace-tools)

---

## The `_meta` envelope

Every response carries `_meta`. A field is present only when it carries a signal, so absence means "nothing to report", never an error. The same rule holds across the payload. Empty strings, empty lists, `null` and a `false` status flag (`*_degraded`, `*_truncated`, `*_capped`, `*_partial`) are not sent. A `false` that is itself the answer (`test_gap`, whose absence means the graph cannot tell, `is_hotspot`, `verified`, `complete`) stays.

Routine responses carry a lean envelope. `get_overview` (called once per session) carries the whole one. `REPOWISE_MCP_DEBUG_META=1` restores it on every tool, plus `tokens_saved` and `replaced_tokens`. It is read per call, so no restart is needed.

| Field | When present | Meaning |
|-------|--------------|---------|
| `hint` | Sometimes | A short follow-up suggestion. On a `low` `get_answer` while the index is behind HEAD and no cited file changed, it says so |
| `cached` | Only when `true` | The response came from cache |
| `stale_warning` | A file this response serves changed at HEAD or in the working tree since indexing | One fact, never a command, e.g. `Facts below describe <indexed sha>; a file this response serves differs at HEAD <sha>.` Run `repowise update` (`--working-tree` for uncommitted edits) |
| `index_scope` | Recorded, and `status` not `complete` | How the index was built. The whole object comes with `get_overview(include=["scope"])`, or everywhere with `REPOWISE_MCP_INDEX_SCOPE=full` |
| `degraded` | A part of the server failed for this call | Reasons, e.g. `["embedder"]` or `["retrieval:vector"]` |
| `embedder_warning` | Embedder fell back, or the semantic index could not open | Why |
| `semantic_search` | Only when `false` | Retrieval is full-text only (keyless install or degraded embedder) |
| `newer_release` | Once per server process | A newer repowise is published. Restart the server after upgrading |
| `default_repo_note` | A call without `repo` on a shared HTTP server with 2+ repos fell back to the default, or the client's roots spanned several repos | Which repo answered, why, and how to pick one (`repo=` or the URL's `?repo=`). See [Workspace mode](../agent/MCP_TOOLS.md#workspace-mode) |
| `server_stale` | Every response, once repowise's code changed on disk after the server started | The server mixes old and new code until it restarts |
| `keyless_note` | Keyless `get_answer`, `get_overview` until a model writes the prose, the first natural-language `search_codebase` with rows on an index with no embedder | How to add answers and docs: set a provider and its key, run `repowise generate` (`repowise update --full` on an Index only repo), restart the MCP server. On search, that rows are keyword matches only |
| `omitted` | Content was cut | `refs`, `tokens`, `restore`. See [Truncation and recovery](#truncation-and-recovery) |
| `recovery_unavailable` | The omission store could not be written | Cut rows cannot be restored |
| `complete` | Whole units were served | Verified symbol bodies or whole files. Do not re-read them. Slices never count |

Debug envelope only (`get_overview`, or `REPOWISE_MCP_DEBUG_META=1`):

| Field | Meaning |
|-------|---------|
| `contract_version` | Response contract version (currently 4) |
| `timing_ms`, `block_timing_ms` | Tool wall time, and on `get_change_risk` wall ms per block |
| `index_age_days` | Whole days since the index last synced |
| `indexed_commit`, `live_head`, `index_behind` | Short SHAs of the index and the checkout, and whether HEAD moved to a different tree. A lean reply keeps `indexed_commit` when the index is behind or over 7 days old |
| `checkout_borrowed` | `true` when the call came from a git worktree that reads this checkout's index |
| `working_tree_dirty` | Served targets with uncommitted edits no `repowise update --working-tree` has indexed |
| `embedder_degraded`, `embedder` | The embedder state behind `degraded` |
| `response_budget` | `limit_chars`, `tier` (`default` or `expanded`), `serialized_chars`, and `enforcement_error` when the protected fields could not fit |
| `completeness`, `floor`, `state` | What a reducing pass capped (`capped`, `shown`, `total`, `reason`), fields that are lower bounds, and a roll-up of `degraded` (with `degraded_reasons`), `partial` and `truncated` |

Notes:

- **Counts from the graph are floors.** `dependents_count`, `co_change_partners_total` and similar counts walk resolved edges, so an unresolved edge is uncounted, not proven absent.
- **No freshness fields** on `list_repos`, `get_architecture`, `get_blast_radius`, `get_conformance`, `get_dependency_path`, or a `repo="all"` call. `repo="all"` names stale repos in a top-level `repos_stale`.

---

## On the wire

- `structuredContent` is `{"result": <payload>}`. Tools advertise no `outputSchema`.
- The text block is the same payload as compact JSON, so clients that forward it send fewer tokens.
- `REPOWISE_MCP_PRETTY_JSON=1` restores indented text.

---

## Truncation and recovery

Responses fit 24,000 serialized characters, or 32,000 with an expansion argument (a nonempty `include` for most tools, `include=["evidence"]` for `get_answer`). Cut content goes to the repo's [omission store](../agent/DISTILL.md#the-omission-store):

```jsonc
"_meta": {
  "omitted": {
    "refs": ["a1b2c3d4e5f6"],
    "tokens": 5840,
    "restore": "`repowise expand <ref>`, or get_symbol(\"repowise#<ref>\", query=...)"
  }
}
```

- A truncated skeleton block becomes a `[repowise#<ref>: ...]` marker in place.
- A response still over budget sheds whole blocks, cheapest loss first, and reports `truncated: true`.
- A list that was cut carries `<key>_total`, its size before the cut. A list served whole carries no count.
- Restore with `repowise expand <ref>` or `get_symbol(symbol_id="repowise#<ref>")`. `query` filters the lines.
- Include-gated blocks you did not ask for are not reported as cut.

---

## Ignored arguments

A value outside a closed vocabulary is dropped, so the response is the one you would get without it, and the tool names it. One entry per argument, absent when every argument was understood.

```jsonc
"ignored_arguments": [
  { "argument": "kind",
    "values": ["unused_exports"],
    "valid": ["unreachable_file", "unused_export", "unused_internal", "unused_method", "zombie_package"] }
]
```

| Tool | Arguments checked | Shape |
|------|-------------------|-------|
| `get_dead_code` | `kind`, `tier`, `min_confidence` | Top-level list |
| `get_context`, `get_risk`, `get_change_risk`, `get_overview` | `include` | Top-level list |
| `search_codebase` | `kind`, `mode`, `pattern` when `query` is also given, `limit` over 20 | Top-level list |
| `get_answer` | `include`, `identifiers` (past 12 names or over 100 characters: `{"argument": "identifiers", "dropped": N, "takes": "..."}`) | `_meta.ignored_arguments` list |
| `get_health` | `refactoring_*`, `performance_*`, `scope`, `counts` | Top-level map, e.g. `{"counts": "code-shape"}` |

An entry may add `requires` (`get_risk` `tests` and `blast` need `changed_files`), `superseded_by` or `clamped_to`. An unknown `search_codebase` `mode` runs as `auto`. A misspelled `get_health` `only` key lands in `unknown_only_keys`, and a value meant for the other control (`scope="code_shape"`) adds `ignored_arguments_hint`.

---

## Next-call shape

Every suggested follow-up (`get_health`'s `fix_first.lead.next_call`, the refactoring and performance summaries' `next_call`, `get_risk`'s `directive.next_calls`) has one shape:

| Field | Meaning |
|-------|---------|
| `purpose` | Why to make the call |
| `mcp` | The call as text, e.g. `get_health(opportunity_id="refop3_...")` |
| `cli` | The equivalent terminal command, or null |
| `tool`, `arguments` | The same call, structured |

---

## Guessed calls

Some calls are linked only because the names match: one symbol of the repo has that name, or the receiver's type was found by its name alone. Such a link is a guess, and the tools that show one say so.

| Mark | Where |
|------|-------|
| `guess: true` | A caller, callee, neighbour, path hop, `callee_bodies` row or test link of the [symbol facts](#symbol-facts). A row that reaches its target through a wrapper is a guess when either call is |
| `matched by name with no import or scope to confirm it` | The same fact in a sentence, in the `reasons` of an incomplete `references` set, or at the end of a `call_path` hop or of a `flow_path` step between functions. A `flow_path` between files follows imports and calls and carries no mark |
| `used_by_guessed` | `get_context`: how many files of `docs.used_by` are there by guesses alone. They are the last ones of the list |
| `guessed_calls` | `get_context` callers of a file: how many of that file's `calls` and `interface_calls` are guesses |
| `guessed_hops` | `get_execution_flows`: positions in `trace_via` that are guesses |
| `guessed_callers` | Measured rows: how many of `callers_total` are guesses the run did not measure either. `changed_symbols` rows of `get_change_risk`: how many of `callers_total` are guesses |

`via` keeps naming the exact strategy that made a link. The strategies and what each is worth are in [language support](../architecture/language-support.md).

## Workspace routing

In workspace mode, `get_context`, `get_symbol`, `get_risk` and `get_health` serve a path (or `alias:path`) from the repo that has it when no `repo` is passed.

| Field | Meaning |
|-------|---------|
| `repo` | The alias that answered, when routed away from the default repo (per card in `get_context`, top level elsewhere) |
| `candidates` | A target in several repos: their aliases, beside an `error` naming the `alias:path` form. Nothing is guessed |
| `routes` | Refusal from a one-repo tool whose targets span repos: per target `{"repo": alias}` or `{"candidates": [...]}`, and `error` names the per-repo calls |
| `hint` | A target no repo has: points at `search_codebase(query=..., repo="all")` |

---

## `get_answer`

| Field | Meaning |
|-------|---------|
| `answer`, `citations` | The answer, with file and symbol citations. A quoted code block carries its file's line range |
| `confidence` | `high`, `medium` or `low`: the one trust signal. Cite `high` directly |
| `retrieval_quality` | With `include=["diagnostics"]`: `high`, `partial` or `weak`, rating retrieval alone |
| `symbol_bodies` | Live bodies of symbols the answer names. A cut body's `continuation` is the `path:start-end` still to read |
| `retrieval` | Evidence rows (one excerpt or summary each, plus key symbols). Shrinks as confidence rises |
| `candidate_files` | Ranked paths not already in `citations`: up to 3 at `high`, else 5. Navigation, not evidence |
| `candidates` | With `include=["evidence"]`: the top 5 files as `{path, lines?, defines?}` |
| `best_guesses`, `fallback_targets` | On low confidence: where to look, each with a reason |
| `episodes` | Dated facts about this checkout. `still_true` says how current |
| `fix_history` | When the question asks why or how often a named file breaks or changes: per file `{path, fix_count, window, last_fix_days_ago, bug_magnet?, top_symbols}`, as `get_risk` reports |
| `covering_tests` | When the question asks which tests cover one named function: up to 3 tests that call it, with file and line, how many are stored, and the `get_context` call for more. Keyless, `answer` opens with it instead |
| `degraded` | Synthesis could not run (no provider, or the call failed) |
| `unused_key` | With `degraded: no-llm-provider`, when an API key was found that is not set up for repowise: the key's variable, that it was not used, and the command that turns it on |
| `grounding` | No-synthesis answers: `exact_symbol` (bodies of an exactly named symbol), `extracted` (a live source line quoted verbatim) or `git_history` (an origin question answered from git) |
| `origin` | When the question asks which change introduced a named symbol or file, when, or who added it: `{subject, commit, author, date, resolved_from?, change?}`, the oldest commit whose diff adds it and the change record that landed it. `resolved_from: "question"` when the question described a behaviour and `subject` is the symbol it resolved to |
| `measured` | When the question is about speed and a stored run ranks functions: up to 3 rows `{symbol_id, share, next?, verdict?}`, the route or function the question names first, with the `runs` they came from and `more` naming the `get_health(include=["performance"])` call when the session lists `get_health`. A question naming a route with no measured row under it gets `{asked_route, more}` saying why. With nothing to rank, `{status, command?}` says why and what to run (`status`: `no_runtime_data`, `no_program_run`, `stale`, `needs_update`, `ahead_of_index`, `not_ranked`) |
| `errors` | When the question asks about production failures (what crashes in production, why a route returns 500, what a function raises) and a stored production error group matches every subject it names: up to 3 `groups` shaped as in [errors](#errors), most users first, their `runs`, and `more` naming `get_health(include=["errors"])` when the session lists `get_health`. `note` says how to set the release when a group placed no frame |
| `submodules_note` | When the question names a git submodule the index skipped: one line naming up to 3 with their URLs |
| `note`, `next_action_hint` | How the answer was built. On weak retrieval, which `best_guesses` row to start from |
| `next_actions` | Up to 3 `read <path>:<start>-<end> (<name>)` steps for functions the answer names without serving their bodies, the range checked against the live file. A function the live file cannot place gets `get_symbol('<id>')` instead. With a `flow_path`, the function the question names comes first. A function already in `anchors` is not repeated |
| `anchors` | Code names the reply writes (in `answer`, `code_rationale` or `best_guesses`) without a line: up to 12 as `{name: "path:start-end"}`, each checked against the live file. A name gets one only when it has exactly one definition in the reply's files, or, written as a call, qualified or capitalised, exactly one production definition in the repo |
| `identifiers_elsewhere` | With `identifiers`: names that stand in none of the files the reply names, as `{name: "path:line"}`, a definition before a use. At most 2 files, never generated or vendored ones. Production files are counted first and tests only when none of them writes the name (the other way round for a test's name), and a name in more than 3 files of that kind is left out. It does not change the order of the listed files |
| `identifiers_not_found` | With `identifiers`: code-shaped names that stand in no file of the live checkout (tracked or untracked, ignored files aside), unless the reply already says so. A name the lookup could not settle (no git, out of time, only outside `scope`) is in neither field |
| `call_path`, `call_path_from` | Keyless, when the question asks how a call travels and names a symbol: up to 12 hops as `caller file:call line -> callee file:definition line`, shipped code only. Naming both ends ("how does X reach Y") gives the shortest route, and `call_path_from` says whether one was found |

Notes:

- **Not found:** when a word the question asks about is in nothing retrieved, the reply is `low` and says so, with no `citations` or `candidate_files`.
- **`best_guesses`:** at `low` or `degraded` a row carries `functions` (up to 3 `{name, line}`), `lines` and `size_bytes` instead of an `excerpt`.
- **`degraded`:** built from retrieval with no LLM, so `confidence` is never `high`. Keyless replies (`degraded: no-llm-provider`) cannot take `include=["evidence"]`. Read `candidate_files`.
- **Origin unknown:** when git cannot tell, the reply is `low` and `next_action_hint` names the `git log` command to run.

---

## `get_context`

Per target, under `targets`:

| Field | Meaning |
|-------|---------|
| title, summary, symbols | Docs summary and symbols with signatures and lines |
| `symbols_truncated`, `symbols_total` | Compact card: `{shown, total, hint}` and the full count |
| `hotspot` | Churn flag |
| `parent_page` | The concept page above this target: `title`, `target_path` |
| `freshness` | Only when the page is stale or the file has uncommitted edits: `freshness_status`, `is_stale`, `confidence_score`, `working_tree` |
| `hotspot_files` | Directory card: hotspot files under it |
| `fix_history` | Files with counted bug fixes: `fix_count` over `window` (6 months), age to the indexed commit, `bug_magnet`, and up to 3 `linked_issues`. A cue to call `get_risk`. On a symbol card it carries `scope: "file"` |
| `episodes` | Count of dated records. `get_why` serves them |
| `measured` | A function or file a stored profile run measured: one line with its rank among repo code, the workload, its self share with interval, and age. A function's line adds `why:` and `driven by:` (up to 3 measured callers with their share) when the run recorded them, `stale:` when the body changed since the run, and `dropped:` when the workload's newest run no longer measures it. A file names up to 3 functions. Absent with no runtime evidence, and absence never means fast |
| `errors` | A function or file a stored production error group was raised in or whose route it handles: one line, e.g. `raised here: KeyError (812 events, 97 users); ... include=["errors"] lists them`. Kept apart from `measured` |
| decisions | Titles. With `include=["decisions"]` the lanes `decisions`, `candidates` (max 3), `history` (max 2) |
| `file_preview` | File with no symbols: `lines`, `chars`, and 3 `headings` (markdown, reST) or 3 lines as `head` |
| `resolved_to`, `note` | A `path::Name` miss answered with the file's card |
| `did_you_mean` | Symbol miss: up to 5 closest ids |
| `error` (submodule) | A target inside a git submodule the index skipped: `"<path> is a git submodule (<url>) that is not indexed"` |
| `cross_repo` | Workspace: `co_changes_with` in other repos, contract `consumers` / `providers` |
| `in_repo_contracts` | Unless `contracts.in_repo` is off: one line naming the routes this file serves or calls and up to 3 sites as `file:line`. `include=["callers"]` adds `in_repo_callers`, `include=["callees"]` adds `in_repo_routes` (up to 20 each, with `_total`) |
| `*_basis` | Beside an empty `callers`, `callees` or `used_by`: language, resolved call edges, guess share. An empty list means no resolved edge, not proof of none. Under `callers` for a symbol, `unresolved_call_sites` is the number of places (functions, or a file's module code) that call its name where the resolver could not decide what runs. Names collide, so it is not a count of callers. `null` means the index has no answer: it recorded no such calls, it resolved no call in this language, or it found none while the calls of some files were not read in full |

Top level: `targets`, `_meta`, `ignored_arguments`, `suspects` when asked, and `dropped_targets` with `recovery` when the budget dropped targets.

- **symbols:** compact cards list the top 15, types first, then functions and methods, each by centrality. `include=["symbols"]` lists all.
- **`symbol_id`:** absent means `path::name`. Methods and overloads carry theirs.
- **`measured`:** rank orders functions within one run. It is not a claim that the function is slow.

### Context opt-in blocks

| `include` | Adds |
|-----------|------|
| `full_doc` | `content_md`, plus `digest_md` (questions answered, concept index, public API, git signals). Dropped first over budget |
| `ownership` | Primary owner, bus factor, contributor count. On a directory, `owners_by_files` (top 3) and `basis` |
| `last_change`, `community` | Newest change: `date` (the day it landed), `days_ago`, `author`. On a symbol, the newest commit that edited its lines, with `ref` when a stored change landed it and `authored` when the commit is older. `scope: "file"` when git cannot walk the lines |
| `callers`, `callees` | Call-graph neighbours, up to 50. Where production code calls the symbol and more than ten of the callers are in tests, five of those are listed and `callers_in_tests` counts them all. A caller's `call_line` is its first call; `call_lines_total` counts the lines where it calls on several, and `include=["references"]` lists them. See [guessed calls](#guessed-calls) |
| `references` | Symbol edit set. See [references](#references) |
| `metrics` | PageRank, betweenness, percentiles |
| `decisions` | The three decision lanes |
| `skeleton` / `skeleton+` | Bodies elided. `skeleton+` keeps all non-function code and elides every body |
| `health`, `doc_drift` | Health scores and biomarkers. Documents naming the file |
| `symbols` | Every symbol of a file |
| `facts` | Symbol card: `facts` and `tests`, as `get_symbol` sends them. See [symbol facts](#symbol-facts) |
| `errors` | `error_groups`: up to 5 of the card's groups shaped as in [errors](#errors), `error_groups_total` past 5 |
| `changes`, `provenance`, `suspects`, `files` | See below |

`docs` and `freshness` are always on and legal to pass. `freshness` is sent only on drift.

### references

Every live line naming a symbol target, as `{path, line, kind, text}` with kind `definition`, `import`, `call`, `reference` or `string` (a string holding only the name, such as a mock patch target). A `complete` list is the whole rename edit set, apart from the private files `not_searched` names. Otherwise `reasons` says why, and `hint` gives the `search_codebase` regex query that lists every live line naming the symbol. Three more kinds follow the code sites:

- `reexport`: a barrel that hands the symbol on without naming it (`export * from`, `from module import *`)
- `same_name`: another symbol with the same name, listed when at most 5 exist
- `doc`: the first line of each document naming the symbol, with `mentions` counting the rest

Each file maps kinds to line numbers, plus `in`, the indexed symbol (`Owner.member`) holding each listed line in production files.

With `rename_to="newName"` (which adds `references` on its own), each served file also has `edits`, one `{line, old, new}` per listed line. Apply an edit only while the line still reads `old`, and read `doc` edits first, since every whole-word match is replaced. Files whose edits did not fit are in `edits_omitted`, with the edits under `_meta.omitted`. A new name that is not an identifier goes to `ignored_arguments`.

Lists outside Python, TypeScript and JavaScript are never complete. In a set over 20 sites, plain `reference` and `string` lines past 3 per file go to `sites_omitted_by_file`, recoverable from `_meta.omitted`.

### changes

`recent_changes`: the newest five Change Records touching the file, each `{id, ref, title, merged_at, category, provenance}`, with `recent_changes_total` when more exist. A change with a model-written summary carries `headline` in place of `title` when the headline, key included, takes no more bytes than the title, so a row has one of the two and never grows.

- On a symbol target the rows are the changes that edited its lines (`changes_scope: "symbol"`), or the file's changes with `changes_scope: "file"` and `changes_scope_reason` (`no_line_range`, `no_indexed_commit`, `git_history_unavailable`) when git cannot walk them.
- `ref` is the forge number (`#123`, `!12`). `provenance` label is `agent`, `human_attested` or `unknown`, absent below 30% coverage.
- Only the newest 500 changes are read, so an older change can be missing.

### provenance

`agent_commits`, `human_attested_commits`, `unknown_commits`, `coverage` (known over all), `agent_share` (agent over known), `summary`.

- Below 30% coverage `agent_share` is null with `suppressed_reason: "coverage_below_floor"`, and the agent and human-attested counts are dropped.
- Unknown never counts as human. Attribution off: `{"unavailable": "attribution_off"}`.

### files

On a directory or module card: every indexed file under it, recursively, code files first, then other files, then tests, with the test evidence `get_risk` reads for its test gaps.

- `total`, `complete`, `listed_counts` (`tested`, `cannot_tell`, `untested`, `type_only`, `test`, `not_code`), `rows`, `basis`. Over 100 files, the first 100 with `complete: false`, `omitted` and a `hint`. Name a subdirectory for the rest. On a file or symbol target the block is `files_basis: "directory targets only"`.
- A code row is `{path, has_test}` plus `named_tests`, `reached_by` (tests reaching it through calls or imports) and `covered_by` (from `repowise coverage add`). `has_test: false` means none of the three exists. `cannot_tell: true` replaces it when only a longer chain of imports links a test to the file, so it may be tested. `type_only: true` marks a types-only file that needs no test.
- A test file is `{path, is_test: true}`, a non-code file `{path, code: false}`. `note` appears when the index holds no test files, so `has_test: false` is not evidence there.

### suspects

One top-level block: `window` (`since`, `until`, the 14 days before the call), `candidates` (changes merged in it), `candidates_capped` (the window may hold unindexed older changes), `texts_missing`, `symptom_files`, `note`, and `suspects`. `repowise suspects --since <date>` reads further back.

- `suspects`: at most 5 rows of `{id, ref, title, merged_at, category, head_sha, files_changed, rank, signals}`, ranked against the targets' files or the `symptom` text.
- `signals` maps each fired signal (`text`, `graph`, `co-change`, `recency`, `trace`) to its `rank` and `evidence`.
- A reading order, never a cause: no score or probability.

### Component targets

`component:<name>`: declared context (owner, system, criticality, tags) and `facts` over its files: health, hotspots, bus factor, test reach, dead code, each with a `basis` (`measured`, `inferred`, `unavailable`).

Components come from [`.repowise/components.yaml`](CONFIG.md#repowisecomponentsyaml) or the index. Only `include=["ownership"]` applies. It adds declared teams with 90-day activity and findings `critical_no_active_owner`, `declared_owner_inactive`, `critical_bus_factor_one`, `catalog_entry_no_code`.

### Change targets

`change:<id>` (`pr-123` or a commit sha the change landed): `type: "change"`, `id`, `ref`, `title` (or `headline`, as in [changes](#changes)), `merged_at`, `category`, `shape` (`merge`, `squash`, `commit`), `head_sha`, `commit_count`, `files_changed`, `lines_added`, `lines_deleted`, `files` (first 25, then `files_total`), `linked_issues` (from commit messages or an [issue source](PLUGINS_REFERENCE.md#writing-an-issue-source)), `provenance`.

`include=["full_doc"]` adds `summary`, the whole model-written summary (`headline`, `before_after`, `mechanism`, `architecture`, `watch`), when the change has one.

`provenance` is `{label, agent_commits, human_attested_commits, unknown_commits, coverage}`, or `{"unavailable": "attribution_off"}` / `{"unavailable": "not_recorded"}`. An unknown id returns `error` naming the id forms. An ambiguous short sha returns `error` with ids as `candidates`.

### Package targets

`package:<name>` (`package:requests`, `package:npm:lodash`): manifest declarations, a summary, components and owner teams, and up to 25 import sites with line, `mapping` (`declared`, `inferred`) and `reachability` (`reachable`, `unreachable`, `test`, `unknown`). After `repowise packages import`, a package with a stored advisory carries `advisories` (up to 5: `id`, `tier` (`package_called`, `imported`, `unknown`), `severity`, `fix`, `affected`, `sites`). `package:<eco>:<name>@<version>` adds a `check` of that version (`verdict`: `ok`, `has_advisories`, `unknown_no_source`). See [PACKAGE_USAGE.md](PACKAGE_USAGE.md).

### Skeleton

The imports, the signatures of the top 20 symbols by PageRank, and the bodies of the most central ones. Elisions carry 1-indexed line ranges, and `fold_hint` names the `<path>:<start>-<end>` that reads one. A file with more than 20 symbols shows signatures only and adds `more`, the count left in the elided ranges; `include=["skeleton+"]` keeps every line outside function bodies. A file with no symbol bounds is served whole (`mode: "raw"`). A long Markdown or reST document is served as its headings (`mode: "outline"`).

### doc_drift

`references` lists documents that resolve to this file. `documents_with_drift` flags a document with some stale assertion, not necessarily about this file. `mentions` are unresolved text hits naming the file, to check each (`mentions_basis`). `references_basis` states the limits and `references_excluded` counts excluded documents. Refusals: `{"unavailable": "not_computed"}`, `"index_predates_doc_drift"`, `"drift_read_failed"`.

### Several targets under one budget

Each target gets an equal share of the budget. Over its share, a target drops symbols, then optional blocks largest first (`dropped_blocks`). Miss `suggestions`, `did_you_mean` and ambiguity `candidates` are never shed. If identity cards still do not fit, whole targets go, and the response leads with `dropped_targets` and a narrowed `recovery` call.

---

## `get_symbol`

| Field | Meaning |
|-------|---------|
| source | Up to about 600 lines (200 for a range), line-numbered in `Read` format |
| start and end lines, `kind` | Exact bounds of what was served. `symbol_start_line` / `symbol_end_line` give the whole symbol when a slice was served |
| `truncated` | Body cut. Carries a continuation to pass back as `reference` |
| `ambiguous`, `candidates` | Several matches (overloads, re-exports, conditional definitions). Every body returned, none chosen |
| `callee_bodies` | `depth` 2 or 3: each callee's `depth`, source, `verified`, and `guess: true` when only a chain with a [guessed call](#guessed-calls) reaches it |
| `not_rendered` | Bodies past the budget, each with a `fetch_with` range read |
| `facts`, `tests` | See [symbol facts](#symbol-facts) |
| `outlined`, `members`, `more_members`, `members_total` | A class or other container, served as its member signatures (`name`, `signature`, `lines`, `summary`) instead of the body |
| fallback lines | On a miss, closest matches from a live grep |
| `kind: "file"`, `symbols`, `symbols_total` | A bare file path: its top-level symbol names (15 max), no source |
| `symbols` on a range | Served with no checkout: the ids of the indexed symbols the lines overlap (15 max) |
| `source`, `created_at`, `original_tokens`, `lines_total` | Omission ref: where the stored content came from |

### Symbol facts

`get_symbol` carries these, and the `get_context` symbol card does with `include=["facts"]`, when there is something true to say. A missing key never means "none".

| Field | Meaning |
|-------|---------|
| `facts` | One line: `awaits`, `generator`, `assigns fields a, b`, `complexity N` (cyclomatic), and `N resolved callers, M in tests` over reliably resolved call edges |
| `tests` | Up to 3 tests that run the function. `run` is the selector to pass a test runner (a pytest node id, or a JS/TS test file). A test that reaches it through one function names that function in `via` |

---

## `search_codebase`

| Field | Meaning |
|-------|---------|
| `results` | Ranked symbol, file and concept rows |
| `candidates` | Up to `limit` distinct openable file paths, best first. Read these before a Read |
| `mode` | `symbol`, `path` or `hybrid`, and `concept` with `fallback: true` when a plain word had no symbol hits and concept search answered instead. Absent on a plain concept search |
| `exact_match`, `note` | Whether an indexed symbol has the name asked for. When none has, `note` says so and what the results are instead |
| `lines` | Identifier, literal, alternation or regex query: `{path, line, kind, text}`, definitions first, max 50. An `a\|b` query serves one group per alternative |
| `matched_as` | `alternation` or `regex`: how a grep-shaped query was read |
| `unmatched` | Alternatives with no line. With `complete: true` they occur nowhere |
| `complete`, `reasons` | Whether `lines` is every match (in `scope`, when one is given), and why not |
| `not_searched` | Always there beside `complete`: the [private files](../agent/MCP_TOOLS.md#private-files) no search reads |
| `scope_note`, `scope_suggestions` | The prefixes of `scope` no indexed file lives under. With none left nothing is searched, `note` says so and the suggestions are the nearest directories. A scoped search that finds nothing names where it looked |

| Row | Fields |
|-----|--------|
| Symbol | `type: "symbol"`, `symbol_id`, `name`, `kind`, `path`, `start_line`, `end_line`, `signature`, and `source` on a unique exact hit |
| File | `type: "file"`, `page_id`, `path`, `title`, `score`. An indexed file with no page has no `page_id` or `title` |
| Concept | `page_type`, `path` if the page names a file, `symbol_id` on a symbol page, `relevance_score`, `snippet`, `sources` |
| Document section | A concept row with `page_type: "document_section"`, `path` (the document), `section_id` (`path#section`) and `heading_trail` |

- **Rows:** `path` is the openable repo-relative file (there is no `file` key). `symbols` lists other matches in the file as `name:line`. `matched_lines` gives up to 3 live lines on the first three page rows. `sources` is `fts`, `vector`, `symbol` or a mix.
- **`source`** on a symbol row is the live body of a uniquely named symbol of at most 20 lines and 4,000 characters. It sets `_meta.complete`, so no `get_symbol` call is needed.
- **`lines`** for one to three exact symbols is their `get_context` [references](#references), else a live token scan. A quoted token (`"cls"`) matches as a string in any quote style, or as a whole word when no string holds it. `in` names the symbol a row sits in. `lines` match case and `results` do not, so a name spelled in another case returns the symbol, no lines and `complete: false`. `hint` gives the regex query that lists every line when the set is not complete. Cut rows are counted in `lines_omitted` and pages dropped beside a definition in `pages_omitted`. A multi-word query caps `lines` at 15.
- Outside `mode="symbol"`, `limit` counts distinct files. Non-test symbols rank first unless `kind="test"`.
- **Document sections** are the heading sections of Markdown files and extracted documents (PDF, Office), written at index time with no model call. When code rows are present, a section never ranks above the first three code rows and at most two are served. `kind="doc"` lifts both limits.

---

## `get_risk`

Per file:

| Field | Meaning |
|-------|---------|
| `defect_profile` | Files with counted fixes: `fix_count` over `window` (6 months), `last_fix_days_ago`, `bug_magnet`, `top_symbols` |
| `hotspot_score` | 0 to 1 churn percentile |
| `health_score` | 0 to 10 |
| `dependents_count` | Direct structural dependents. A floor |
| `dependents_of` | Go and Swift files only: `package` or `module`. An import there names that and not the file, so the dependent counts and lists are its, and the file's own are not known |
| `co_change_partners` | Top three: `file_path`, `support` (shared commits), `conf_ab`, `has_import_link`. Shipped code first. `co_change_partners_total` counts all. Correlation only |
| `co_change_window` | Only with `since`: `since` and `target_commits`, and `support` counts that window. `applied: false` with a `reason` when no checkout could be walked |
| `primary_owner` | Always, with the owner clause in `risk_summary` |
| `cross_repo_impact` | Workspace, when another repo has a contract or package-import link to the file: `affected_repos`, `status`, and contract consumer and provider rows |
| test gaps, `security_signals` | Coverage gaps and security findings |
| `advisory_call` | When a production function in this file calls a package with a stored advisory: one line naming the advisory and the call's `path:line` |
| `resolved`, `unresolved_reason` | No indexed file: `unsupported_target_kind` (`module:` id), `directory`, `not_indexed`, `no_such_path`. Counts omitted, not zeroed |
| `signal_tier`, `signal_tier_reason` | `"history"` for docs, config, query and other non-code files: commit counts, `last_commit_at`, `trend`, owner and `security_signals` only |

| `include` | Adds |
|-----------|------|
| `owners` | `owner_pct`, `owner_line_pct`, `recent_owner`, `recent_owner_pct`, `bus_factor`, `contributor_count` |
| `changes` | `recent_changes`, `recent_changes_total`, as in [get_context](#changes) |
| `tests` | Typed `test_recommendations` |
| `blast` | `pr_blast_radius`: transitive files, co-change warnings, test gaps, structural score |
| `graph` | `dependents` (direct vs transitive), `consumers`, `cross_repo_links` (see [cross-repo link rows](#cross-repo-link-rows)), `impact_surface`, `direct_risks`, `relationship_analysis` |
| `churn` | `change_magnitude`, `risk_type`, `change_pattern` |
| `hotspots` | `global_hotspots`: up to five hotspots outside the targets |
| `scales` | Unit, range and calibration per scalar |

### PR mode directive

With `changed_files`, the response leads with `directive`:

| Field | Meaning |
|-------|---------|
| `may_break` | Production files in reverse-import reach: review candidates, not proven breakage |
| `missing_cochanges` | Co-change partners absent from the change |
| `unresolved_files` | Changed paths in neither the checkout nor the index, left out of test selection |
| `tests_to_run` | The `repowise impacted-tests` selection, max 10, in [run order](CLI_REFERENCE.md#repowise-impacted-tests-revspec) |
| `tests_to_run_basis`, `tests_to_run_why` | `measured` (coverage decided a file), `inferred` (graph or rule) or `none`, and per file the evidence |
| `tests_run_all`, `tests_run_all_reasons` | No subset can be vouched for, or the selection holds over half of a suite of 10+ test files (`selection_covers_most_of_suite`). The list is what to run first |
| `tests_broadcast_total`, `tests_import_closure_total`, `tests_always_run_total` | Tests left out of the list that still run |
| `tests_status`, `tests_status_reason` | The selection failed and names nothing |
| `tests_to_update` | Up to 3 test files to edit, `{path, reason}` with reason `imports`, `name_pair` or `co_change` |
| `missing_tests`, `files_without_measured_tests` | Changed files with no measured test. Absent when coverage is unavailable or stale |
| `coverage` | Which coverage evidence was available |
| `test_recommendations` | `include=["tests"]`: rows with `basis` `measured` (per-test map) or `inferred` (structural). A stale measured row carries `stale: true` |
| `recommended_reviewers` | Up to 5 primary owners of affected files |
| `reach` | `localized` (<4), `moderate` (4 to <7, or over 25 `may_break` files), `broad` (7+, or over 200), or `null`. An uncalibrated band, not a probability |
| `next_calls` | `get_change_risk()`, then `get_context` on the first `may_break` files |

In workspace mode the directive adds `will_break_consumers`, `missing_cross_repo_cochanges`, `breaking_changes` (provider incompatibilities with impacted consumers), `conformance_violations` and `dependency_cycles`. `cross_repo_relationship_analysis` carries `graph_evidence` and this repo's `http_calls`.

---

## `get_change_risk`

| Field | Meaning |
|-------|---------|
| `directive` | `status` (`review_required`, `review_recommended`, `clear_in_analyzed_scope`, `unknown`): the verdict. Plus headline, reasons, next actions |
| `health_delta` | What the change newly made worse. See [health_delta](#health_delta) |
| `new_duplication` | Only when the change adds clones of existing code: up to 5 `pairs` (`new_file`, `new_lines`, `existing_file`, `existing_lines`, `shared_lines`), `pairs_total`. Never changes the verdict |
| `risk_percentile` | Diff size and spread against recent commits. Size, not a verdict |
| `diff_shape` | One sentence on size and spread |
| `is_fix` | Only when the change is a bug fix. A range carries `contains_fix` instead |
| `exclude_patterns` | Only when something was excluded: request patterns plus `.riskignore` |
| `working_tree` | Only without `revspec`: uncommitted work scored, or clean tree fell back to `HEAD` |
| `fix_history` | Recency-weighted fix record of touched files, with `overlap` |
| `impacted_tests` | Tests the change needs |
| `patch_coverage` | Share of changed executable lines the stored coverage ran |
| `measured` | Only when the change edits a function runtime evidence measured. See [measured](#measured) |
| `branch_overlap` | Other branches editing the same files |
| `independent_changes` | The diff is several unrelated changes |
| `cross_repo` | Workspace: consumers and breaking changes |
| `in_repo_contracts` | Unless `contracts.in_repo` is off, when the change stops serving a route callers in this repo call: one line naming the route and up to 3 callers. `include=["findings"]` adds `in_repo_breaks` |
| `status` | `"nothing_to_score"` on an empty diff |

- **`next_actions`** names only what the diff needs: inspect a finding at `path:line`, run the selected tests, cover changed lines. With `run_all`, it points to `impacted_tests`, which holds the tests to run first and why every test must run.
- **`include=["scales"]`** adds each field's unit and the `review_priority` tercile (`Below-typical`, `Typical`, `Above-typical diff size`).
- **`include=["diagnostics"]`** adds the raw `score` (0 to 10), `fallback_band`, `risk_authority`, `score_measures`, `score_unit`, `baseline_sample_size`, `features`, `drivers`, fix-history `density` and `percentile`, and `health_delta.analyzer`, `.base`, `.head`, `.limits`.
- **`include=["findings"]`** lists every finding with its expand call as `inspect`, and `health_delta.changed_symbols` (up to 50, with `changed_symbols_total`): `path`, `symbol`, `change` (`added`, `edited`, `deleted`, `moved`), `lines`, `moved_from`. A function or method that was there before also names what uses it in production code outside the change:
  - `callers`: up to 5, the surest first. Each has a `symbol_id`, and `via` when it is not a plain call: `interface` (a call to a base method it answers for), `constructs Foo` (for a Python `__init__`), `reference` (named without a call) or `framework` (bound by a framework). `guess: true` marks a [guessed call](#guessed-calls).
  - `callers_total`, and `guessed_callers` when some are guesses.
  - `unresolved_call_sites`: functions outside the change that call its name where the resolver could not decide what runs, a listed caller included when it holds such a call. Absent when the index cannot vouch for a zero.
  - A row without these fields says nothing about callers: the symbol is new, not in the index, not called (a class, a property, a constant), in a language whose calls the index does not resolve, or a method used with no call the index links to it (a TypeScript, JavaScript or PHP constructor, a Python `__new__`).
  - `callers_total: 0` is stated only when the index read the calls of every file, and never for a method that may be used unseen (`__len__`, or a TypeScript, JavaScript, Dart or Ruby method, which may be an accessor). Such a row has only `unresolved_call_sites` when there are any.
- `evidence` adds the evidence checklist. `tests` adds `impacted_tests.why` and `basis_by_file`.
- **`per_commit=true`** (a range only) replaces the review with `commits`: one row per non-merge commit, oldest first, up to 30, each with `sha`, `subject`, `files`, `lines`, `risk_percentile`, `drivers`, `fix_prone` files and `is_fix`, ranked against one history (`ranked_against`). `review` names the full-review calls, `merges_skipped` counts merge commits, and `more` carries the call for the rest.

### health_delta

Both revisions are analysed from their own content. A head finding is reported only when the diff explains it.

| Field | Meaning |
|-------|---------|
| `scope` | Changed, eligible, analysed, skipped, failed counts |
| `status` | `available`, `partial` or `unavailable`. `partial` is never a clean bill |
| `introduced`, `worsened`, `resolved` | Totals |
| `top_findings`, `findings_total` | Three most actionable, and the count |
| `files`, `files_total` | Up to 10 files with `base_score`, `head_score`, `nloc_base`, `nloc_head`. A deleted file has a base-only row, with `moved_to` when split |
| `score_basis`, `score_change` | `structure_only` (code shape of the changed bytes, no coverage). `score_change` has `base`, `head`, `delta`, `structure_delta`, `files_compared` |

- Docs and config (`not_code`) and queries and templates (`not_analyzable_data`) are skipped, never `partial`. Other files with no health dialect make a run `partial`.
- Findings name `dimension`, `biomarker`, `severity`, `path`, `symbol`, `lines`, `reason` and `attribution`. Moved code introduces nothing. Pass an id as `finding_id` to expand it, or a stored match's `health_reference` to `get_health(finding_id=...)`.

### impacted_tests

The `repowise impacted-tests` selection over every touched path.

| Field | Meaning |
|-------|---------|
| `status` | `selected`, `run_all`, `degraded`, or a nothing-selected reason |
| `run_all`, `reasons`, `reasons_total` | No subset can be vouched for, or the selection covers most of the suite. Up to 3 reasons |
| `tests_to_run`, `total`, `truncated` | Max 10: tests the change edits first (at most five ahead of the next group), then tests that call an edited function directly, then the rest in [run order](CLI_REFERENCE.md#repowise-impacted-tests-revspec). Tests that run with every subset are counted in `total` and `always_run_total`, never listed. When every other test the change reaches is listed, the places left name tests counted apart, below: those of an import chain, then those of a conftest. The list can then be longer than `total`, and `truncated` does not count them |
| `broadcast_total`, `import_closure_total` | Tests a conftest or a chain of imports keeps, left out of `total`, still run |
| `tests_to_run_kind` | `test_id` when a coverage node id is listed, else `test_file` |
| `basis` | `measured`, `inferred` or `none` |
| `why`, `basis_by_file` | `include=["tests"]`: per-file reason and evidence (`coverage`, `changed-test`, `call-graph`, `import-graph`, `conftest`, `full-run`, `no-tests-needed`, ...) |
| `map_present`, `line_coverage` | With a coverage map. `line_coverage` buckets changed lines as `untested_changes`, `stale_test_candidates`, `covered`, and counts files with no data in `no_coverage_data_total` (absent at zero). `include=["diagnostics"]` lists them as `no_coverage_data` instead |

- **Nothing-selected statuses:** `no_index`, `unknown`, `config_invalid`, `timeout` (over 30 seconds), `busy`. Each sets `run_all`, and `repowise impacted-tests` gives the answer.
- **`degraded`:** the index lags the change and the selection holds over half the tests. The directive asks for the listed tests first, then every other one.
- Build a per-test map with `pytest --cov=<package> --cov-context=test` (pytest-cov) and `repowise coverage add`.

### patch_coverage

Present when coverage is stored. With a gate set and coverage measured at head, it is the JSON `repowise coverage check --format json` gates on. Otherwise: `status` (`measured`, `not_measured`), `freshness`, nonzero `file_counts`, and totals and `files` when a changed file was measured.

- `patch_coverage_pct` is null when no changed line is executable. `scope.freshness` `stale` means measured at another commit, and files changed since read `stale_file`.
- `path_gates` judges the path-scoped gates in `coverage.gates`. File rows carry `risk` and `hints` per uncovered range (`range`, `symbol`, up to 3 `tests` to extend, `basis` `per_test`, `call_graph` or `import_graph`).
- Without `revspec` it covers what a push would bring, from the merge-base with the default branch.

### fix_history

- `is_fix` is a keyword rule on the subject.
- `overlap` (needs an index), per file: `fix_count`, `overlapping_lines` (approximate: "this area was patched before"), `last_fix_days_ago`, `changed_lines`, `share_of_change`, and up to 3 `linked_issues`.
- `concentration` names a file holding at least half the changed lines.
- Never names the commit that introduced a bug. Absent without fix history.

### measured

Present when the change edits a production function that an entry-point, load-test or production run ranks, or that a benchmark measures (unit-test runs never count). `summary`, then up to five `functions[]`: `fn` (symbol id), `measured` (`rank N in <class> "<workload>"`, or `benchmark`) and `verify`, the command to run before and after the change. `total` only when more were cut. Never moves the score or the verdict.

### branch_overlap

Git-only. Up to three `branches[]`: `ahead`, `behind`, `last_commit`, up to five `files[]`, each with a `basis` (`same file` or a co-change pair with its `partner`). Scans the newest 50 branches. `scanned`, `total`, `truncated` describe the scan. Absent when no branch shares a file, or on scan timeout.

### independent_changes

Groups changed files over index edges, co-change pairs and shared commits. Docs, config, data and tests are never grouped. `groups[]` has `files` and `bridging_files`. `ungrouped_files`, `summary` and `basis` say what was left out and what was checked. Absent when the diff is one change.

### cross_repo

- `consumers[]`: `provider_file`, consumer `repo`, `file`, `contract_id`, `contract_type`, `match_type`, `strategy`, `origin`, and `tests` (`state` `measured`, `inferred`, `none` or `unresolved`, up to 5 `tests_to_run`).
- `breaking_changes[]`: `contract_id`, `kind`, `severity`, `detail`, `impacted_repos`. `breaking_changes_available` says whether detection ran, so empty is not an all-clear.
- `graph_evidence` and `http_calls` for the changed repo, as in [workspace tools](#workspace-tools).
- Absent outside workspace mode or when no published file changed.

---

## `get_why`

| Field | Meaning |
|-------|---------|
| `decisions` | Accepted in a recorded event. Treat as constraints |
| `candidates` | Inferred, never accepted, still open: hints, not rules (`candidates_note`). A dismissed, merged or retired candidate is not served on a path. Max 3 |
| `history` | Accepted, then withdrawn. Max 2 |
| `answer_basis` | Strongest lane: `decision`, `episode`, `rationale`, `archaeology`, `documentation`, `candidate`. Only `decision` rules |
| `authority` | Per row, in every mode and with `repo="all"`: `accepted` (in force), `withdrawn` (accepted, since retired) or `candidate` |
| `superseded_by` | Only on a replaced record: the id of the record that replaced it, served just before it in search |
| `currency` | Accepted rows: `active`, `needs_review` (files moved, still binds), `uncheckable`, `superseded`, `dismissed`. Candidates: `review_state: "open"` |
| `rule_changed` | Only on an accepted row whose rule no longer matches the code: what went away, or which names it states no code or test file holds. Replaces `still_true` on that row |
| `alignment` | Path mode: `governing_count`, `active_count`, `deprecated_count`, `uncheckable_count`, `candidate_count`, and `score` |
| `git_archaeology` | No decision governs the path. `git_log` keeps its 5 newest rows |
| `provenance`, `evidence_refs` | Evidence refs. Matching ids mean shared evidence, not corroboration |
| `linked_issues` | Per decision row, up to 3 linked tracker issues (`key`, `type`, `status`, `title`, `url`), then `linked_issues_total`. Display only |
| `seed` | Once per MCP session, while no decision is in force in the repository: an agent note to offer the user `repowise decision discover`. Not under `decisions.mode: read_only`, not while setup is unfinished, not with `repo="all"` |

- **A search row whose title and tags share no word with the question** is served by title alone: it names the question's words only in passing, so it is not the answer and does not make `answer_basis` `decision`.
- **A question no decision answers** gets a compact verdict: `reason`, up to 3 `code_rationale` rows, up to 2 `key_commits` (`sha`, `date`, `message`, `pr_number`, `body_excerpt`), and `more`, the `get_why(targets=[...], include=["history"])` call for the full history. When a decision does answer, a question's file cards leave out `origin` and keep up to 2 `key_commits` and `more`.
- Read the lane, not `status`. Only `repowise decision confirm` or a committed ADR marked accepted accepts a decision.
- `candidates` and `history` shed first under budget, so an absent lane may mean a tight budget.
- The dashboard (no arguments): stale decisions, conflicts, ungoverned hotspots, `retired_decisions`, `unscoped_decisions`, five rows each, sizes in `counts`. A stale row adds `commits_since` and `moved_files`.

---

## `get_overview`

| Field | Meaning |
|-------|---------|
| `title`, `content_md` | Summary section. Full essay with `include=["content"]` |
| `key_modules` | Up to 12 top module pages: name, path, section, `package`, `pages` |
| `entry_points` | Detected entry points, grouped by package |
| `architecture` | Layers in stack order (names, file counts, `root`), plus `dependencies` (the ten heaviest package edges) |
| `commands` | Build, test, lint, dev, format, typecheck from manifests |
| `code_health` | Score, band, `production_average`, hotspot health, worst file, open findings, `code_files`, `files_scored`, `files_by_band` |
| `git_health` | Hotspot count, churn trend, `riskiest_files` (5) |
| `next_actions` | First 3 actions for the week: `id`, `tier`, `title`, `impact`, `target`, `command` on a setup row, `plugin` on a suggested-plugin row, plus each horizon's `total`. `setup.open` counts the setup rungs with a step left |
| `submodules_not_indexed` | Git submodules the last index skipped (indexed without `--include-submodules`): up to 10 `{path, url}`, then `submodules_not_indexed_total` |
| `more`, `workspace` | Opt-in block names. Workspace footer |

- **`next_actions`:** `include=["actions"]` serves both horizons with `done_when`, `by_tier` and every row's `command`. `get_health(fix_id="act_...")` opens one. `unavailable` and `unavailable_reasons` name inputs the list was built without.
- **`repo="all"`:** each repo has `summary`, `code_files` and `symbol_count`. `total_code_files` sums them.

Opt-in blocks, computed only when named: `outline` (page tree), `tour` (`guided_tour`, `reading_order`), `decisions` (`key_decisions`), `graph` (`community_summary`), `ownership` (`knowledge_map`), `components`, `changes`, `actions`, `tools` (`tool_surface`), `scope` (whole `_meta.index_scope`).

**changes:** Change Records in a 90-day `window` (`since`, `until`): `total`, `by_category`, `by_week` (`{week, changes}`), and `provenance` (`agent_changes`, `human_attested_changes`, `unknown_changes`, `coverage`, `agent_share`, `summary`). Below 30% coverage `agent_share` is null with `suppressed_reason`. `{"total": 0}` with no records. Never grouped by person. `briefing` is what changed in the 7 days to the newest change, components ranked against each other: `window` (`kind`, `since`, `until`, `changes`, `production_changes`, `components_touched`), `stories` (up to 3 areas the changes worked on, largest first, by the scope their titles declare, else by folder: `title`, `change_count`, `change_ids` for 5 of them, those whose titles share a phrase first, `paths`, the folders; empty when none stands out or the window has under 10 changes), `themes` (up to 5: `component`, `root`, `signals`, `changes` as `{id, title}`, the title being the summary headline when there is one), `might_break` (up to 8 public API rows, measured first: `change_id`, `component`, `symbol_id`, `change`, `reason`, and `uncertain: true` when the effect on callers is not measured; `might_break_total` and, for the 5 components with most, `might_break_groups` when there are more), `shape` (`files` counts, `dependencies`, `links` count), and `coverage` (`api_checked` of `api_eligible` production changes had their interfaces compared, `complete`; `structure_pending` and `structure_failed` when above 0, pending counting changes still being read when the 5-second wait ran out). No prose: the model's write-up is for people, on the dashboard and CLI.

---

## `get_health`

### Modes and identity

| `mode` | When |
|--------|------|
| `dashboard` | No targets |
| `targets` | With `targets` |
| `fix_item`, `action` | `fix_id` `fix1_...`, or `act_...` (the Do next action, with `details`, `commands`) |
| `finding`, `refactoring_plan`, `refactoring_opportunity`, `performance_opportunity` | An id lookup |
| `refactoring_evidence`, `performance_evidence` | Paging an opportunity's evidence |
| `conflict` | Two selectors passed |

- `unresolved` reasons: `not_indexed`, `no_such_path` (with `removed_by_commit` and `moved_to` when git explains it), `excluded`, `not_measured`, `out_of_scope` (`scope="production"` leaves it out), `no_such_module` (with `known_modules`).
- `mode`, `_meta`, `unresolved`, `known_modules` and every kept list's `*_total` survive `only`. `scope` and `counts` are echoed.
- `_meta.health_analysis`: the stored analysis, with `status` `available`, `provenance_unknown` or `unavailable` (with `reason` and `refresh`), `analyzer_version`, and `duplication` while `health.duplication.enabled` is false. `_meta.health_analyzed_at` / `_commit` date the pass.

### fix_first

One ranked queue across refactoring, performance and code-shape work, the same object `repowise health` renders.

| Field | Meaning |
|-------|---------|
| `lead` | The queue's first due item, with `next_call`; `null` when nothing is due |
| `items` | Up to 5 due items (`now`, `next`): `id`, `tier`, `kind`, `title`, `target`, `why`, `gain`, `effort`, `confidence` |
| `items_total`, `cursor` | Items in the list paged (due items, or the backlog), and the page start |
| `backlog_call` | The call that lists the backlog (`later` and `investigate` items), on a page the due items do not fill. Never mixed into `items` |
| `list` | `backlog` on a page of the backlog (`include=["backlog"]`) |
| `counts` | The funnel. See below |
| `tier` | `now` (safe to start), `next` (needs judgment), `later` |
| `kind` | `refactor` (one file's composed refactoring), `perf_fix` (one intervention and its sinks), `finding` (code-shape, no plan) |
| `totals` | `candidates`, `eligible`, `shown`, `dormant` |
| `by_improves`, `detail_call` | Rollup. Call that opens the lead |
| `order` | The sort key in one line. `gain` is not the key |

- **Paging:** with `only=["fix_first"]`, `items` pages from `cursor` (`recovery.fix_first` names the next page), `limit` up to 25. Add `include=["backlog"]` to page the backlog instead.
- **Due items:** a `now`/`next` lead carries `first_step` (`action`, `line`, `file`) and `verify` (`command`, or `prerequisite` when no test is found for it). `get_health(fix_id=...)` returns one in full.
- **`counts`:** `inventory`, `in_scope`, `eligible`, `due`, `shown`, `excluded` (by reason: `gated_off`, `unreachable`, `history_only`), `gated` (always 0). Lists named in `only` carry the same object as `top_findings_counts`, `performance_opportunities_counts`, `refactoring_plans_counts`.
- Always production code, whatever `scope`. `limit` never changes the lead.

### Dashboard and metric rows

| Field | Meaning |
|-------|---------|
| `kpis` | Averages and worst-file pointers |
| `kpis.band`, `kpis.analysed_share` | Band (`null` under half analysed). Scored share when some are left out |
| `unanalysed_file_count` | Files with no health dialect, unscored and excluded |
| `import_cycles` | Stored import cycles of production files in scope (`total`) |
| `gap_analysis` | Recovery to 8.0: points, files below, `files_to_reach_target`, `files_for_half_gap`, `weighted_gap_points`, `weighted_gross_gap_points`. `target_met: true` once the average reaches 8.0 |
| `worst_files`, `test_worst_files` | Lowest raw scores, production and test |
| `high_leverage_files` | By `weighted_deficit`, with `share_of_repo_gap_pct` |
| `top_findings` / `findings`, `test_findings` | Production and test |
| metric row | One file's scores and deductions |

- **`kpis`:** hotspot health, `average_health` (NLOC-weighted), `average_health_unweighted`, `average_health_weighting`, pillar averages, `production_average`, `worst_performer_path`, `worst_test_path`, `performance_causes` (`now`, `production`, `all`, `per_10k_loc`, see [PERFORMANCE.md](../layers/PERFORMANCE.md#the-default-queue)).
- **Metric row:** `score` (defect, headline), `maintainability_score`, `performance_score`, `weighted_deficit` = (8 - score) x NLOC, `is_test`, `has_test_file`, `primary_biomarker`, `total_deduction`, `structure_deduction`, `history_deduction`, `withheld_deduction`, `history: "short"` (under 5 commits). The primary marker is the main reason for the lost points. It can be a held-back finding that `findings` does not list, and is null when no finding cost points or only a withheld type did.
- Score = 10 minus structure and history deductions, floored at 1.0. History is 0.0 under `counts="code_shape"`.
- `details.actions` (agent prompt, silencing rule) appear only with `finding_id=...`.
- Each finding has a `dimension`. `advisory` findings never deduct and need `include=["advisory"]`.

### Held-back findings

- **Provisional types:** only with `include=["unverified"]`, marked `verification: "unverified"`.
- **Withheld types:** never listed but still deduct. Rows show `withheld_deduction` and `_meta.withheld` names type, count and reason.
- **Language gates:** gated rows are counted in `_meta.gated` and listed with `include=["unverified"]`. Preview rows are served and labelled in `_meta.preview`.
- Nothing is gated. Health is ungated on Java, C#, C and C++. Refactoring, performance and dead code are preview on Java, C#, C, C++ (dead code also Kotlin, Swift).
- **Vendored and generated files:** findings held back, counted in `_meta.gated.health` under `vendored` and `generated`. Scores still count them.
- **History markers** (ownership, churn, co-change and other git kinds): held from finding lists, though they order hotspots and Fix first and `get_risk` lists them.
- **`findings`** (targeted mode): the five highest-impact open findings unless `limit` is passed. `findings_total` and `recovery.findings` name the rest.
- **`findings_hidden`** (targeted mode): one line counting what `findings` leaves out: held-back findings, by hold, with the points they still deduct, and findings that cost no points, by dimension, with the `include` that lists them.

### Opt-in blocks

| `include` | Adds |
|-----------|------|
| `biomarkers` | Findings in dashboard mode |
| `refactoring` | `refactoring_opportunities`, `suggestion_legend` |
| `trend` | Snapshot diff. Declining or predicted-decline alerts |
| `coverage` | Coverage rows and summary. See [Coverage](#coverage) |
| `accuracy` | `defect_accuracy`: precision@K of least-healthy files recently bug-fixed vs base rate, `lift`. `null` with little history |
| `signals` | Targeted: prior defects, change scatter, 90-day churn, owners, graph degree |
| `churn_complexity` | Recently changed files: commits, max CCN, NLOC, score, churn percentile |
| `untested_complexity` | Functions by CRAP: `crap`, `ccn`, `coverage_basis`, and `coverage_pct` (measured) or `coverage_tier` (`direct`, `reached`, `none`, with `include=["unverified"]`) |
| `doc_drift` | `findings` (document, line, wrong `target`, `reason`, `kind`, `confidence`, `suggestion`), `findings_total`, `documents`, `basis`. Evidence to check, not a proven defect |
| `errors` | Stored production error groups. See [errors](#errors) |
| `backlog` | `fix_first` pages its backlog (`later`, `investigate`) in place of its due queue, labelled `list: "backlog"` |
| `semantics` | `_meta.health_semantics`: legend for deficit points and percentiles |
| `what_if` | Up to 10 worst files (or targets) with `ceiling` (score with no structure deduction), `target_out_of_reach`, `fix_all_structure` gains, top 3 `findings` and `top_fixes`, each with `points` and `gain` |
| `unverified`, `recipe` | Provisional and gated findings. `plan.recipe` with `plan_id` |
| `performance`, `defect`, `maintainability`, `advisory` | One dimension. `performance` adds the queue and `performance_measured` |

**`only` aliases:** `biomarkers` -> `findings`, `accuracy` -> `defect_accuracy`, `refactoring` -> `refactoring_plans`. An unknown key lands in `unknown_only_keys`, with `unknown_only_keys_hint` naming the `include` it needs.

### Refactoring

`refactoring_opportunities`: one unit per file with `lead_biomarker`, `addresses_primary_problem` (`true`, `false`, `null`), ordered `steps` (`mechanical` or `judgment`) and evidence counts.

- Without targets it lists what Fix first takes. `refactoring_opportunities_hidden` counts the rest by reason.
- A step with `relocated_by` names a symbol an earlier step moves, so locate it again.
- `refactoring_summary` rolls up by type, effort, confidence and lifecycle.
- `opportunity_id="refop..."` returns full steps, member plans, validation, `next_actions`, `found`, and `status` (`open`, `acknowledged`, `resolved`, `false_positive`). `only=["refactoring_evidence"]` + `cursor` pages evidence.
- `refactoring_plans` (only when named in `only`): up to 25 a page. Row: `id` (for `plan_id` and `generate_refactoring_code`), `refactoring_type`, `file_path`, `target_symbol`, `line_start`, `line_end`, `effort_bucket`, `confidence`, `impact_delta`, `source_biomarker`, `opportunity_id`, `classification`, `relocated_by`, `relocates`. Empty: `refactoring_plans_status.reason` `no_applicable_findings`, `plan_analysis_indeterminate`, `no_eligible_targets` or `analysis_unavailable`.
- `plan_id=...` returns the full plan with `evidence`, `blast_radius`, validation, and `payoff` when resolved. See [REFACTORING.md](../layers/REFACTORING.md).

### Performance

Static performance findings carry `health_impact: 0` and never blend into the score. `perf_rank` orders them.

- Bare `get_health()` ranks them in `fix_first` as `perf_fix`. `opportunity_id="perf..."` adds `plan_steps`, `validation`, `siblings`. `only=["performance_evidence"]` + `cursor` pages evidence.
- An id from an older model resolves to `model_state.state: "stale_model"` with `refresh_required`. `lifecycle_status` is `open` or `resolved`.
- `performance_opportunities` holds causes with `cost_proof` `proven`. `unproven` causes are counted in `performance_summary.proof`, not listed. REST lists them with `proof=unproven` on `/api/repos/{id}/health/performance-opportunities`.
- The `growth_source` facet (`loop`, `registry`, `cold_path`, `none`, `n/a`) names the loop showing growth.
- With the queue in the same response, `performance_summary` drops its `next_call`.

`performance_measured` (dashboard) lists what each workload's newest stored profile run ranked, by self time:

- **`basis: "measured"`:** `rows` (workloads that may lead) and `in_tests` (unit-test runs, never leading), three per run, `limit` up to 10. A row: `symbol_id`, `run_id`, `share`, `next` (what to do), `verify` (a benchmark command to run before and after a fix), `slower`, `verdict` (`covered`, `waits`, `expected` or `investigate`, with the reason) with `via`, `label`, and `on_static_findings` (ids for `get_health(opportunity_id=...)`).
- **`runs`:** each run's `workload_class`, `workload_name`, `commit`, `age_days`, `samples`, `verify`, and where its time went (`repo_self_share`, `wait_share`, `library_share`), `outside_production`. When they apply: `ordering_only` (a tracer), `window` (production), `newer_run` (a newer run that ranks nothing: `commit`, `measured_on`, `reason`, `note`), `note`, `changed_since` (measured functions that changed, unranked until the workload runs again), and `covering` (`{symbol_id, share, through, reason}`, a function holding the run's time through a shared helper: act there first).
- **`basis: "unknown"`** with `status`: `no_runtime_data` or `stale` (with `command`, the setup call), `needs_update` or `ahead_of_index` (`command` is `repowise update`), or `not_ranked` (with `note` when the run says why: most time outside repo code, or too few samples).
- **`benchmarks`** (with `benchmarks_total`): each benchmark's newest result, `benchmark`, `measures`, `time`, `unit`, `allocs_per_op`, `run_id`.
- **`statements`** (with `statements_total`): functions issuing a production statement window's queries, `symbol_id`, `run_id`, `share`, `calls`, `mean_ms`, `on_static_findings`. An ORM lazy load gets its own row with `relationship`, `defined` and `read_from`. The run carries `unattributed`.
- **`routes`** (with `routes_total`): handlers of a production route window, `symbol_id`, `run_id`, `share`, `route`, `requests`, `mean_ms`, `p95_ms`, `on_static_findings`.
- Statement and route rows never lead.

Why a function costs and which callers drive it are on `get_context`'s `measured` line. Every caller, owner and tests are in `repowise health --format json`.

### Coverage

Per-file `covered_line_count`, `total_coverable_lines` (targeted adds `covered_lines`) and a `summary`.

- `freshness.status`: `current` (at the indexed commit), `stale`, `unknown`. `source_formats` lists merged formats.
- `report_paths`: ingest mapping `total`, `matched`, `unmatched`, `ambiguous`, `unmatched_sample`.
- `unreported_file_count`, `unreported_files` (first five): production files the report has no row for.
- Dashboard `history`: one point per complete ingest, newest 10.
- Targeted `decay`: `confirmed_lines`, `invalidated_lines` (unknown, not uncovered), `drifted`.

### errors

`include=["errors"]`, never by default. With no production error run stored: `{"status": "no_error_runs"}`, plus `connect` when the code declares an error tracker: `plugin` (`sentry` or `opentelemetry`), `unlocks`, and `command`, the first step left (e.g. `repowise evidence add traces.json`, or `repowise evidence setup --format json`). Otherwise:

- `runs`: each error workload's newest run: `workload`, `environment`, `window`, `groups`, `placed` and `unplaced` by reason.
- `groups`: 5 most users first, or `limit` up to 25 from `cursor`, with `groups_total` and `next_cursor`. A targeted call lists the groups raised in, or handled by, its files. Each group: `type`, `events`, `users`, `unhandled`, `raised_in` with `line` (or `null` with `reason`: `release_unknown`, `release_unreadable`, `changed_since_release`, `library`, `no_app_frame`, ...), `route`, `handler`, `release`, `on_stack` (up to 3 other repo functions), `tests` with `tests_basis`, and `workload` when several runs are listed.
- `note`: how to set the release when a group placed no frame for want of one.
- With `include=["errors", "suspects"]`, each group adds `suspects`: changes merged before it was first seen, ranked on its stack's files. A reading order, never a cause.

Counts of different windows are listed side by side, never summed. No message, user, request or URL is stored, so none is served.

---

## `get_dead_code`

| Field | Meaning |
|-------|---------|
| `headline` | What is shown, of how many match, how many were withheld, how many less certain ones are for review, and the production languages no pass judges with their file counts |
| `coverage` | When the tiers list every match: the languages judged, what no pass judges, and the languages not judged at all |
| `tiers` | `high` (0.7+), `medium` (0.5 to 0.7), `low`, 10 per tier by default: path, symbol, kind, confidence, reason, lines, `safe_to_delete`, `last_commit_at`, owner, stable `id` |
| `finding` | With `finding_id`: the listed fields plus `status`, triage `note`, `repository`, `symbol_kind`, `start_line`, `end_line`, `commit_count_90d`, `age_days`, `last_meaningful_change`, and `ran` when stored runtime evidence saw the code run |
| `summary` | Totals over the listed open findings in production code: `filtered_findings`, `filters`, `scope` |
| `summary.need_a_look` | Stored findings under 0.5, counted and not listed. `min_confidence=0.4` lists them. Absent at zero |
| `summary.outside_production` | Open findings outside production code, counted by `code_origin`, not listed |
| `summary.withheld_types` | Finding types held back, with their count. `kind=` shows a provisional one, marked unverified; a hidden one (`unused_internal`) stays out |
| `summary.gated` | Gated-language findings per language. `include_unverified=true` shows them |
| `summary.not_judged` | Production files per language no pass judges (`dead_code_exempt`, such as COBOL), when there are any. Their zero is no clean bill |
| `summary.call_resolution_basis` | Resolved call edges and guessed share per language where the share is 0.1 or more |
| `by_directory`, `by_owner` | Rollups with `group_by` |
| `limit_note` | A `limit` over 25 was clamped |
| `error` | `directory` names no indexed file |

No language is gated. Dead code on Java, C#, C, C++, Kotlin and Swift is preview, labelled in `_meta.preview`. In workspace mode a finding another repo may use is never `safe_to_delete`. See [DEAD_CODE.md](../layers/DEAD_CODE.md).

---

## `list_repos`

| Field | Meaning |
|-------|---------|
| `workspace`, `workspace_root`, `default_repo` | Mode, root, default alias |
| `repos` | `alias`, `path` (config-relative), `absolute_path`, `is_default`. Workspace adds `indexed_at`, `last_commit_at_index` |
| `hint` | How to use `repo` here |

Any of `alias`, `path`, `absolute_path` passes unchanged as `repo`. Single-repo mode: `workspace: false`, `workspace_root: null`, `default_repo: "default"`.

---

## Workspace tools

### `get_blast_radius`

Impacted services with `score` (0 to 1 relative path weight, uncalibrated), `distance` (hops), `structural` (real dependency vs co-change only) and edge kinds. Also `impact_score_semantics`, `impacted_repos`, `structural_count`, `behavioral_count`, `total_impacted`, unresolved targets, and `evidence`. `symbol_targets[].relation` is `registers` when the symbol registers one or more of the routes and no symbol is known to handle those. `symbol_targets[].consumers[]` names consuming symbols per contract link, each with a `get_change_risk`-shaped `tests` block.

### `get_architecture`

`score` (1 to 10, higher is lower coupling), `score_coverage` (how many services the score has evidence for, in words), `architecture_type` (`core-periphery`, `hierarchical`), `propagation_cost_pct`, `core_size`, `core_ratio`, `core_members`, `cycle_count`, `cycle_count_capped` (the count is a floor), `conformance_violations`, `role_breakdown` (Core, Shared, Control, Peripheral), `evidence`, `http_calls`, `summary`.

### Cross-repo link rows

A `package_dependency` row appears only when the dependent's imports reach the file, with `granularity` `file` or `repository`. A contract link row carries `strategy`, the rule that matched it (`exact_id`, `unique_path`, `gateway_route`, `host_only`, ...), and `origin`, how the far-end contract was read (`route_registration`, `client_call`, `sql_string`, ...). Values are in [WORKSPACE_CONTRACTS.md](WORKSPACE_CONTRACTS.md). A file has one row per contract. Where a row has a `symbol_id` (`get_blast_radius`, `get_change_risk`, breaking changes), it is the first function that makes the call, and `more_symbol_ids` holds the others, when there are any.

`graph_evidence` is `{state, reason}`, present only when the state is `partial` or `insufficient`. `http_calls` counts HTTP calls `read`, `not_linked` and `in_service` (`get_architecture` adds `linked`). The counts are separate figures, not a partition of `read`.

### `get_conformance`

`violations` (`source`, `target`, `rule_source` / `rule_target`, `edge_kind`), `cycles` (`nodes`, `length`), `violation_count`, `cycle_count`, `total_cycles`, `total_capped` (`total_cycles` is "at least"), `rules_evaluated`, `empty_matchers` (`where`, `matcher`, `suggestion`: rule names that match no service, only when there are any), `renamed_matchers` (`where`, `matcher`, `suggestion`, `covers`, `message`: rules that use a name a service had before, `suggestion` is its name now. `covers` is `earlier` when the rule keeps to that service. When nothing stored says which service the name means, it is `both` for a rule that forbids and `neither` for one that allows). A report that never ran says so, not zero counts.

### `get_dependency_path`

The path, or else nearest common ancestors, shared neighbours, community analysis and bridge suggestions. A hop that is a [guess](#guessed-calls) has `guess: true`, and `explanation` names it (for a reverse path, its `note`).

### `get_execution_flows`

Scored entry points, each with a breadth-first call trace and whether it crosses community boundaries. `guessed_hops` lists the positions in `trace_via` that are [guesses](#guessed-calls).

With `entry_point`, the flow also has `effects`:

| Field | Meaning |
|-------|---------|
| `rows` | Up to 30 effects, nearest first: `effect`, `ref` (a contract id, `data::<table>` or `function::<name>`), `line`, `read_from`; `in`, `hops` and `link` (`proven`, `unmeasured`) when it is not in the entry point itself; `more_places` when others do the same |
| `total`, `functions_walked` | All effects found, and how many functions were read |
| `stopped` | Counts of what was met and not followed: `beyond_max_depth`, `beyond_function_cap`, `guessed_links`, `test_example_or_excluded`, `statements_without_a_table`; and `packages_called`, the database and network packages the walked functions call |
| `not_read` | What no count covers, and any input that is missing |

### `generate_refactoring_code`

`suggestion_id`, `plan`, generated code and unified diff. Or `generation: {available: false, reason: "disabled"}`, or `error: "no_provider"`.

### `set_finding_status`

The new status and its timestamp.
