# MCP Response Fields

The field dictionary for every repowise MCP tool response. [MCP_TOOLS.md](../agent/MCP_TOOLS.md) says which tool to call and with what arguments; this page says what comes back.

## Contents

- [The `_meta` envelope](#the-_meta-envelope)
- [On the wire](#on-the-wire)
- [Truncation and recovery](#truncation-and-recovery)
- [Ignored arguments](#ignored-arguments)
- [Next-call shape](#next-call-shape)
- [Workspace routing](#workspace-routing)
- Per tool: [get_answer](#get_answer) · [get_context](#get_context) · [get_symbol](#get_symbol) · [search_codebase](#search_codebase) · [get_risk](#get_risk) · [get_change_risk](#get_change_risk) · [get_why](#get_why) · [get_overview](#get_overview) · [get_health](#get_health) · [get_dead_code](#get_dead_code) · [list_repos](#list_repos) · [workspace tools](#workspace-tools)

---

## The `_meta` envelope

Every response carries `_meta`. A field is present only when it carries a signal; absence means "nothing to report", never an error. The same rule holds across the payload: empty strings, empty lists, `null` and a `false` status flag (`*_degraded`, `*_truncated`, `*_capped`, `*_partial`) are not sent. A `false` that is itself the answer (`test_gap`, `is_hotspot`, `verified`, `complete`) stays.

Routine responses carry a lean envelope. `get_overview` (called once per session) carries the whole one: `contract_version`, `timing_ms`, `response_budget`, `completeness`, `state` and the freshness detail. `REPOWISE_MCP_DEBUG_META=1` restores it on every tool, plus `tokens_saved` and `replaced_tokens`; it is read per call, so no restart is needed.

| Field | When present | Meaning |
|-------|--------------|---------|
| `hint` | Sometimes | A short follow-up suggestion |
| `cached` | Only when `true` | The response came from cache |
| `stale_warning` | Only on a real signal | One fact: the commit the facts below describe, and what differs from it for this response |
| `index_scope` | Recorded, and `status` not `complete` | How the index was built: run mode, provenance, git tier, whether it is whole |
| `degraded` | A part of the server failed for this call | Reasons, e.g. `["embedder"]` or `["retrieval:vector"]` |
| `embedder_warning` | Embedder fell back, or the semantic index could not open | Why |
| `semantic_search` | Only when `false` | Retrieval is full-text only (keyless install or degraded embedder) |
| `newer_release` | Once per server process | A newer repowise is published; restart the server after upgrading |
| `server_stale` | Every response, once repowise's code changed on disk after the server started | The server mixes old and new code (after a pull or an upgrade) until it restarts |
| `keyless_note` | Keyless `get_answer`; `get_overview` until a model writes the prose; the first natural-language `search_codebase` with rows on an index with no embedder | The command that adds answers and docs; on search, that rows are keyword matches only |
| `omitted` | Content was cut | `refs`, `tokens`, `restore`; see [Truncation and recovery](#truncation-and-recovery) |
| `recovery_unavailable` | The omission store could not be written | The storage failure; cut rows cannot be restored |
| `complete` | Whole units were served | Verified symbol bodies or whole files. Do not re-read them |

Debug envelope only (`get_overview`, or `REPOWISE_MCP_DEBUG_META=1`):

| Field | Meaning |
|-------|---------|
| `contract_version` | Response contract version (currently 4); the version of record even when not emitted |
| `timing_ms` | Tool wall time |
| `block_timing_ms` | `get_change_risk` only: wall ms per block (`score`, `impacted_tests`, `patch_coverage`, `prior_fixes`, `measured`, `cross_repo`, `in_repo_contracts`, `branch_overlap`, `health_delta`). Some blocks overlap, so they need not sum to `timing_ms` |
| `index_age_days` | Whole days since the index last synced, the same time `repowise status` reports |
| `indexed_commit`, `live_head` | Short SHAs of the index and of the checkout. A lean reply keeps `indexed_commit` when the index is behind HEAD or more than 7 days old and no `stale_warning` names it |
| `index_behind` | `true` if HEAD moved to a different tree, `false` if not (or if only the commit changed and the files are identical); absent if the comparison could not run |
| `checkout_borrowed` | `true` when the call came from another checkout (a git worktree) that reads this checkout's index; `index_behind` then compares against that checkout's HEAD |
| `working_tree_dirty` | Served targets with uncommitted edits no `repowise update --working-tree` has indexed |
| `embedder_degraded`, `embedder` | The embedder state behind `degraded` |
| `response_budget` | `limit_chars`, `tier` (`default` or `expanded`), `serialized_chars`; `enforcement_error` when the protected fields could not fit |
| `completeness` | `capped`, `shown`, `total`, `reason`: the collections a reducing pass counted |
| `floor` | Fields whose values are lower bounds |
| `state` | Roll-up of `degraded` (with `degraded_reasons`), `partial` and `truncated` |

Notes:

- **`hint`:** on a `get_answer` graded `low` while the index is behind HEAD and no file it cites changed, it says so.
- **`stale_warning`:** HEAD moved and changed files this response serves; a served file has unseen uncommitted edits, or was indexed from edits since reverted; or the index is very old and git is unreachable. HEAD moving without touching what was served sends nothing. It is a fact, never a command: `Facts below describe <indexed sha>; a file this response serves differs at HEAD <sha>.` (or `differs in the working tree`, or, for a call from another checkout, `differs in <checkout> at <sha>`). `repowise update` (`--working-tree` for uncommitted edits) brings the index up to date.
- **`index_scope`:** the whole object comes with `get_overview(include=["scope"])`, or everywhere with `REPOWISE_MCP_INDEX_SCOPE=full`.
- **`keyless_note`:** on every `get_answer` that degrades with `no-llm-provider`, and on `get_overview` while no model has written the prose. One line: set a provider key, run `repowise generate` (one command, no re-index; `repowise update --full` on an Index only repo), then restart the MCP server. With model-written prose, `get_answer` names only the key and the restart.
- **`complete`:** sliced bodies and partial ranges never count.
- **Counts from the graph are floors:** `dependents_count`, `co_change_partners_total` and similar counts walk resolved edges, so an unresolved edge is uncounted, not proven absent.
- **No freshness fields** on `list_repos`, `get_architecture`, `get_blast_radius`, `get_conformance`, `get_dependency_path`, or a `repo="all"` call (no single commit to compare). `repo="all"` names stale repos in a top-level `repos_stale`.

---

## On the wire

- `structuredContent` is `{"result": <payload>}`. Tools advertise no `outputSchema`.
- The text block is the same payload as compact JSON, so clients that forward it send fewer tokens.
- `REPOWISE_MCP_PRETTY_JSON=1` restores indented text.

---

## Truncation and recovery

Responses fit 24,000 serialized characters, or 32,000 with an expansion argument (a nonempty `include` for most tools; `include=["evidence"]` for `get_answer`). Cut content goes to the repo's [omission store](../agent/DISTILL.md#the-omission-store):

```jsonc
"_meta": {
  "omitted": {
    "refs": ["a1b2c3d4e5f6"],
    "tokens": 5840,
    "restore": "`repowise expand <ref>`, or get_symbol(\"repowise#<ref>\", query=...)"
  }
}
```

- A truncated skeleton block becomes a `[repowise#<ref>: ...]` marker in place. Other cut content goes into one document per response.
- A response still over budget sheds whole blocks in a per-tool order, cheapest loss first, and reports `truncated: true`.
- A list that was cut carries `<key>_total`, the size before the cut. A list served whole carries no count.
- Restore with `repowise expand <ref>` or `get_symbol(symbol_id="repowise#<ref>")`; `query` filters the lines.
- Include-gated blocks you did not ask for are not reported as cut.

---

## Ignored arguments

A value outside a closed vocabulary is dropped, so the response is the one you would get without it, and the tool names it. Absent when every argument was understood; one entry per argument.

```jsonc
"ignored_arguments": [
  { "argument": "kind",
    "values": ["unused_exports"],
    "valid": ["unreachable_file", "unused_export", "unused_internal", "zombie_package"] }
]
```

| Tool | Arguments checked | Shape |
|------|-------------------|-------|
| `get_dead_code` | `kind`, `tier`, `min_confidence` | Top-level list |
| `get_context`, `get_risk`, `get_change_risk`, `get_overview` | `include` | Top-level list |
| `search_codebase` | `kind`, `mode`, `pattern` when `query` is also given, `limit` over 20 | Top-level list |
| `get_answer` | `include` | `_meta.ignored_arguments` list |
| `get_health` | `refactoring_*`, `performance_*`, `scope`, `counts` | Top-level map, e.g. `{"counts": "code-shape"}` |

- **`get_risk`:** `include` values `tests` and `blast` without `changed_files` land in one entry with `"requires": "changed_files"`, since only PR mode builds them.
- **`get_answer`:** a keyless reply names `include=["evidence"]` in its own entry with `requires`, the same shape.
- **`search_codebase`:** an unknown `mode` runs as `auto`; a `pattern` entry carries `"superseded_by": "query"`; a `limit` entry carries `"clamped_to": 20`, the value the call ran with.
- **`get_health`:** a value meant for the other control (`scope="code_shape"`) adds `ignored_arguments_hint`, except on a detail lookup. A misspelled `only` key lands in `unknown_only_keys`; a detail lookup (`finding_id`, `plan_id`, `opportunity_id`) lists `scope` and `counts` there too, since they cannot act on one row.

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

## Workspace routing

In workspace mode, `get_context`, `get_symbol`, `get_risk` and `get_health` serve a path (or `alias:path`) from the repo that has it when no `repo` is passed.

| Field | Meaning |
|-------|---------|
| `repo` | The alias that answered, when routed away from the default repo (per card in `get_context`, top level elsewhere) |
| `candidates` | A target in several repos: their aliases, beside an `error` naming the `alias:path` form. Nothing is guessed |
| `routes` | Refusal from a one-repo tool whose targets span repos: per target `{"repo": alias}` or `{"candidates": [...]}`; `error` names the per-repo calls |
| `hint` | A target no repo has: points at `search_codebase(query=..., repo="all")` |

---

## `get_answer`

| Field | Meaning |
|-------|---------|
| `answer`, `citations` | The answer, with file and symbol citations |
| `confidence` | `high`, `medium` or `low`: the one trust signal. Cite `high` directly |
| `retrieval_quality` | With `include=["diagnostics"]`: `high`, `partial` or `weak`, rating retrieval alone |
| `symbol_bodies` | Live bodies of symbols the answer names. Read before calling `get_symbol` |
| `retrieval` | Evidence rows: one text (`excerpt` where served, else `summary`) and key symbols; shrinks as confidence rises |
| `candidate_files` | Ranked paths not already in `citations`: up to 3 at `high`, else 5. Navigation, not evidence |
| `candidates` | With `include=["evidence"]`: the top 5 files as `{path, lines?, defines?}` |
| `best_guesses`, `fallback_targets` | On low confidence: where to look, each with a reason |
| `episodes` | Dated facts about this checkout; `still_true` says how current |
| `fix_history` | When the question names a file and asks why or how often it breaks or changes: per file `{path, fix_count, window, last_fix_days_ago, bug_magnet?, top_symbols}`, the defect profile `get_risk` reports |
| `degraded` | Synthesis could not run (no provider, or the call failed) |
| `grounding` | No-synthesis answers: `exact_symbol`, `extracted` or `git_history` |
| `origin` | When the question asks which change introduced a named symbol or file (or when, or who added it): `{subject, commit, author, date, resolved_from?, change?}`, the oldest commit whose diff adds it, and the id of the change record that landed it. `date` is the day that change reached the branch (the merge, or the squash or rebased commit), or the commit's own date when git cannot tell in time; the answer adds the commit's authored date when it is more than a day earlier. `resolved_from: "question"` when the question described a behaviour and `subject` is the symbol it resolved to |
| `measured` | When the question asks about speed (what is slow, what to make faster, a hot path, a bottleneck, latency, where the time goes, profiling it, expensive statements, queries, loops or functions) and a stored run ranks a function: up to 3 rows `{symbol_id, share, next?, verdict?, run_id?}` from the runs `get_health(include=["performance"])` reads in that order (a run's rows by share), a function the question names first and a file it names kept among the 3 (a question that names a stored profile workload, by its whole name or command (or a script's command as its installed program runs it, not a plain word) or else a test file the command runs, and writes no route gets that workload's rows only, unit-test runs included, the words naming it naming no function or file, or its run's `not_ranked` note, never another workload's rows), the `runs` they came from (`workload`, `age_days`, `verify` (on a named unit-test run, `perf measure` over its command), `note?`, `changed_since?`, `newer_run?`: a newer run of the workload that ranks nothing, as `get_health` names it; `run_id` only when rows come from several runs: the first 8 characters of the `run_id` `get_health(include=["performance"])` lists, longer on every run of the reply when another listed run's id starts the same, so each starts one id there) and `more` naming that call. When the question writes a route (`GET /api/recipes`) with a row, the rows are that route's row, the rows its handler drives and a function the question names, never another route's or the run's other rows. When no row is for it, `measured` is `{asked_route, more}`: one clause saying why (it joined no handler because no route the index read matches it, several handlers serve it, its handler is inline, or it joined none when its window was stored; no stored route window holds it; or it joined a handler whose row is not among the rows read; two routes at most, the rest counted), ending "so no measured row is known to be under it", and `answer` opens with it (with a `scope` that leaves the handler out, the scope's rows follow and the clause ends "so the rows are the scope's"). `answer` leads with the rows by name and share, naming the workload once when every row's run shares it; on a question about one route with its row, one sentence follows: ``In profile run `<run_id>`, named rows explain about N% of this route's handler time``, then `other functions under it hold about M% more` when 5% or more (else `the rest is not attributed to a function named here` when 5% or more is left), read from one profile run's stored costs of the route window's workload (the handler's self time and the self time of the functions it drives whole, listed or not, over its time with callees), and nothing when that is not known soundly. Read per call, with or without a model. With no row to lead with, a speed question gets `{status, command?}` instead: `no_runtime_data` (nothing stored) or `no_program_run` (only test or benchmark runs), both with `command: repowise evidence setup --format json`; otherwise the reason `get_health` gives (`stale`, `needs_update`, `ahead_of_index`, `not_ranked`), with `command` only when one changes it, and with `not_ranked` a `note` when the newest entry-point, load-test or production run says why (most of its time outside repo code, or too few samples), as `get_health` gives it. With a `note`, `answer` opens with its first sentence, `Stored runtime evidence for <workload>: <why it ranks nothing>.` (not on a `scope` the index does not hold); otherwise `answer` does not change |
| `errors` | When the question asks about production failures (what fails, crashes or went wrong in production or for real users, a crash signal such as `SIGSEGV` seen in production, why a route such as `GET /api/users/42` returns 500 or fails, what a named function throws or raises) and a stored production error run holds a group that answers it: up to 3 `groups` (see [errors](#errors) under `get_health`), most users first, the `runs` they come from and `more` naming `get_health(include=["errors"])`; `note` when a shown group placed no frame because its sample's release was unknown or unreadable. Every subject the question names must match: a route the sample's route (as written first, so `/project/<int:id>` is not `/project/<name>`; any verb case or none; a concrete path matches a stored template), a file (a path or a bare file name), a directory or a package or module named in words (`the billing package`) the file of the function it was raised in (not its handler's), an exception type the group's (a word written exactly as a stored type, such as `SIGABRT`, counts whatever its shape), an identifier or a word written as code the function it was raised in or its handler (a qualified name by every part it writes), or the class it was raised in; one named and matched by none adds nothing. A question about tests, CI, staging or a local run is not one, nor a route question without a failure (`how does GET /x handle errors`). `answer` opens with ``Stored production errors over <window>: `KeyError` raised in `<symbol_id>` (812 events, 97 users) on `GET /x`; ... (groups in `errors`).`` Read per call |
| `submodules_note` | When the question names a git submodule the index skipped (its path, or its directory name of 3 or more characters as a whole word): one line naming up to 3 with their URLs, `vendor/libfoo (https://...) is a git submodule that this index does not include.` Read per call; absent otherwise |
| `note`, `next_action_hint` | How the answer was built; on weak retrieval, which `best_guesses` row to start from |
| `next_actions` | Up to 3 `get_symbol('<id>')` calls for functions the answer names whose bodies it does not serve; with a `flow_path`, the first is `get_symbol('<id>', depth=2)`, which also returns the bodies it calls |
| `call_path`, `call_path_from` | Keyless, when the question asks how a call travels (reach, dispatch, end up, what happens when) and names a symbol: up to 12 hops out of that symbol, or into it when the question names it as the destination, one row each as `caller file:call line -> callee file:definition line`, shipped code only. When it names both ends ("how does X reach Y", "how does X call Y"), the shortest route from X to Y instead, with `call_path_from` naming both; with no such route, the hops around the named symbol, and `call_path_from` says no route was found. Served in place of that symbol's body and `code_rationale` |

Notes:

- **`answer`:** a quoted code block found in a cited file carries that file's line range in its citation (`(src/compose.ts:50-60)`).
- **`confidence`:** `high` is content-grounded on a top hit covering the question, or states the value on the verified definition line of a constant the question names, wherever that line ranked. A why-answer whose mechanism is absent from the source drops to `medium`.
- **`retrieval_quality`:** `weak` when the top hit leaves out most of the question.
- **`candidate_files`:** served at every confidence; absent when retrieval resolved no file, or when the reply is not found (below).
- **Not found:** when a word the question asks about is in nothing retrieved and the synthesized reply uses none of the retrieved text (no file, name, word or number from it), the reply is `low` with an `answer` saying so, and no `citations`, `fallback_targets` or `candidate_files`.
- **`best_guesses`:** at `low` or `degraded` a row swaps its `excerpt` for `functions` (up to 3 `{name, line}`), `lines` and `size_bytes`; on a keyed reply `include=["evidence"]` restores it.
- **`degraded`:** built from retrieval and mined rationale with no LLM; `confidence` is `medium` on a dominant covering top hit, else `low`, never `high`. With `weak` retrieval too, the reply is `best_guesses`, `candidate_files` and one guidance line, with no `citations`.
- **`grounding`:** `exact_symbol` serves the bodies of an exactly named symbol; `extracted` quotes a live source line verbatim; `git_history` answers an origin question from git.
- **Origin questions:** "which PR introduced X", "who added X", "when was X added". The answer names the oldest commit whose diff adds X to the files that define it (`git log -S`, or the commit that added a named file), with the PR and title from its change record. When the question asks about a change inside X ("which PR added retries to X"), or git cannot tell, the reply is `low`, says the origin is not known, and `next_action_hint` names the `git log` command that reads it. A question that describes a behaviour ("when did we start limiting content codings") resolves to a symbol only when one production symbol's whole name is spelled by the question's words (`MAX_CONTENT_CODINGS`), with `MAX` standing for a limit the question describes, and no other name matches as well; the answer names that symbol. Otherwise the usual answer stands and `next_action_hint` names the `git log -S` command to run on the identifier that implements it.
- **Keyless replies** (`degraded: no-llm-provider`) have one shape: `include=["evidence"]` is listed under `_meta.ignored_arguments` with `"requires": "an LLM provider; Read candidate_files"`, and no recovery is offered.
- **Evidence by grade** (`include=["evidence"]` skips this): `high` keeps one quote, plus one body when not already grounded; `medium` one body, two quotes, top two rows; `low` two bodies, top three rows.
- **Retrieval** fuses full-text and vector search over wiki pages with the symbol index (keyed on the question's content words) by reciprocal rank. The symbol leg reaches private helpers a page's symbol table omits.

---

## `get_context`

Per target, under `targets`:

| Field | Meaning |
|-------|---------|
| title, summary, symbols | Docs summary and symbols with signatures and lines; a file page's generated `File: <path>` title is not sent |
| `symbols_truncated`, `symbols_total` | Compact card: `{shown, total, hint}` and the full count |
| `hotspot` | Churn flag |
| `parent_page` | The concept page above this target: `title`, `target_path` |
| `freshness` | Only when the page is stale or the file has uncommitted edits: `freshness_status`, `is_stale`, `confidence_score`, `working_tree` |
| `hotspot_files` | Directory card: hotspot files under it, absent at zero |
| `fix_history` | Files with counted bug fixes: `fix_count` over `window` (6 months), age, `bug_magnet`, and `linked_issues` (up to 3, `"ENG-42 (bug): title"`) when a tracker issue backs a fix. A cue to call `get_risk`. Counted per file: on a symbol card it carries `scope: "file"` |
| `episodes` | Count of dated records; `get_why` serves them |
| `measured` | Symbol or file a stored profile run measured: one line with rank among repo code, workload class and name (`in tests` for a unit-test run; a production run adds its window and deploy, `in production "api" over 2026-10-30 to 2026-11-26, deployed 1a2b3c4d5e6f`), self share of samples (libraries it calls included, waits excluded) with its interval (`ordering only` for a tracer), how much of the run repo code explains, and age. A file names up to 3 functions from one run and counts the rest, with other runs and stale ones counted apart. A function's line then adds `why: ...` when its run measured what the time is and a rule names it (the action row's `next_step.why`), and `driven by: <symbol_id> 60%, ...` with up to 3 production callers the call graph lists that the run measured calling it, each with the share of the function's time it drove (a caller on one path with the function, driving 90% or more of it with 90% or more of its own time there, adds `(in turn driven by <symbol_id> 99% through <symbol_id>, ...)`, each driver naming the callers on one path it was reached past); each part only with its data, never on a file's or a stale line. `stale:` when the body changed since the run. The line reads each workload's newest run that ranks any function: `dropped: the newest run in entry_point "cli build" does not measure it; an earlier one did (12% self+libraries, 9-15%), 8d old` when that run no longer measures the function (no rank, no `why`), and a file line counts such functions as `dropped from newer runs`. A run with uncommitted changes decides only for the functions it holds. Rows are per function, so a class card has none. Absent with no runtime evidence |
| `errors` | Symbol or file a stored production error group was raised in, or whose route it handles: one line, `raised here: KeyError (812 events, 97 users); ValueError (3 events); 1 more; handles GET /api/users/{id}: TimeoutError in fetch (40 events); production "sentry:sentry.io/acme/api" over 2026-12-05 to 2026-12-06; include=["errors"] lists them`. A file names the function each was raised in. Each error workload's newest run is read; several are counted (`across 2 error workloads`). Beside `measured` on a function both cover: different runs, never merged. Absent with no group |
| decisions | Titles; with `include=["decisions"]` the lanes `decisions`, `candidates` (max 3), `history` (max 2) |
| `file_preview` | File with no symbols: `lines`, `chars`, and `heading_count` + 3 `headings` (markdown, reST) or 3 lines as `head` |
| `resolved_to`, `note` | A `path::Name` miss answered with the file's card |
| `did_you_mean` | Symbol miss: up to 5 closest ids, in that file or repo-wide |
| `error` (submodule) | A miss at, under or named by the directory name of a git submodule the index skipped: `"<path> is a git submodule (<url>) that is not indexed"`, with no `suggestions` or `did_you_mean` |
| `cross_repo` | Workspace: `co_changes_with` in other repos, contract `consumers` / `providers` |
| `in_repo_contracts` | With `contracts.in_repo` on: one line. On a file or handler serving routes, how many routes are called from how many places in this repo, naming up to 3 as `file:line`; on a client file or function, the routes it calls and the handler file and line of up to 3. Exact links only, and absent when a file has none; a candidate link shows only in the rows, labelled. `include=["callers"]` adds `in_repo_callers` (route, `file`, `line`, `symbol_id`, the far end's `origin`, `match_type` when not exact), `include=["callees"]` adds `in_repo_routes`, each up to 20 with `_total`. Absent on a card with workspace contract rows |
| `*_basis` | Beside an empty `callers`, `callees` or `used_by`: language, resolved call edges, guess share |

Top level: `targets`, `_meta`, `ignored_arguments`, `suspects` when asked, and `dropped_targets` with `recovery` when the budget dropped targets.

- **symbols:** compact cards list the top 15: types (classes, interfaces, structs, traits, enums, type aliases, impls, modules), then functions and methods, then the rest, each by centrality. A budget trim below 15 keeps symbols by kind and name match. `include=["symbols"]` lists all.
- **`symbol_id`:** absent means `path::name`; methods and overloads carry theirs.
- **`fix_history`:** age is measured to the indexed commit.
- **`measured`:** absence means unknown, never fast. Rank orders functions within one run; it is not a claim that the function is slow.
- **`*_basis`:** an empty list means no resolved edge, not proof of none.

### Context opt-in blocks

| `include` | Adds |
|-----------|------|
| `full_doc` | `content_md`, plus `digest_md` (questions answered, concept index, public API, git signals); dropped first over budget |
| `ownership` | Primary owner, bus factor, contributor count; on a directory, `owners_by_files` (top 3, `owners_total` beyond) and `basis` |
| `last_change`, `community` | Newest change: `date`, `days_ago`, and `author` only when a stored author's own newest commit is that change. `date` is the day the change landed: a stored change's merge when one touching the file landed after its newest commit was made (a merged branch). On a symbol: the newest commit that edited its lines (a `git log -L` walk at the indexed commit) with `author`, and `ref` when a stored change landed it, dated by that change's merge or else the first-parent commit that brought it in, with `authored`, the commit's author day, when it is more than a day earlier; the file's with `scope: "file"` when git cannot walk them; community |
| `callers`, `callees` | Call-graph neighbours |
| `references` | Symbol edit set; see [references](#references) |
| `metrics` | PageRank, betweenness, percentiles |
| `decisions` | The three decision lanes |
| `skeleton` / `skeleton+` | Bodies elided; `skeleton+` keeps all non-function code and elides every body. Both asked renders `skeleton+` |
| `health`, `doc_drift` | Health scores and biomarkers; documents naming the file |
| `symbols` | Every symbol of a file |
| `facts` | Symbol card: `facts` and `tests` in `docs`, as `get_symbol` sends them; see [symbol facts](#symbol-facts) |
| `errors` | `error_groups`: up to 5 of the card's groups in the shape [errors](#errors) lists them, `error_groups_total` past 5 |
| `changes`, `provenance`, `suspects`, `files` | See below |

`docs` and `freshness` are always on and legal to pass; `freshness` is sent only on drift.

### references

Every live line naming a symbol target, as `{path, line, kind, text}` with kind `definition`, `import`, `call`, `reference` or `string` (a string holding only the name or a dotted path to it, such as a mock patch target, a `getattr` name or an `__all__` entry; a rename edits it, a caller list skips it). A `call` line is one the graph binds to the symbol; for a method it is also a call of it on any receiver in code (`db.name(...)`), in languages whose comments and strings are read, outside files whose own class defines that member. An `import` line inside a wrapped import statement adds `from`, the module that statement names. A `complete` list is the whole rename edit set; otherwise `reasons` says why, and `hint` gives the `search_codebase` regex query that lists the live lines naming the symbol (left out when the only reason is the response budget, which names where the rest are). Three more kinds follow the code sites:

- `reexport`: a barrel that hands the symbol on without naming it (`export * from`, `from module import *`)
- `same_name`: the definition of another symbol with the same name, such as a mirrored constant; listed when at most 5 exist
- `doc`: the first line of each document naming the symbol, with `mentions` counting them when there are more; release notes are skipped

In get_context each file maps kinds to line numbers, plus, in production files, `in`: the indexed symbol (`Owner.member`) holding each listed line other than a `definition`, `same_name` or `doc` line. Module-level lines are in no symbol and not listed there. Names come from the index, lines from live files.

With `rename_to="newName"` (which adds `references` on its own) each served file also has `edits`, one `{line, old, new}` per listed line: `old` is the whole raw line, indentation kept, and `new` is it with each spelling of the name replaced. A `doc` line has every whole-word match replaced, so where the name is also an English word, read those edits before applying them. Apply an edit only while the line still reads `old`. `alias`, `same_name` and `reexport` lines get none, since they do not spell the symbol's name; `prose` lines get one only under `references+`; files cut by the budget get none, and a served file whose `edits` do not fit the room left gets none: those paths are in `edits_omitted` and their edits under `_meta.omitted`, and `complete` is unchanged. A spelling inside the definition file's own module path (`pkg.name.x`, `pkg/name`, `./name`, `name.py`, `name.name`; a package's folder for `__init__`/`index`), or in any import's module, is kept, since the file is not renamed. A new name that is not an identifier, or is a Python keyword on a Python or bare-name target, goes to `ignored_arguments` with no edits (a Ruby `?`, `!` or `=` suffix passes on any target); other languages' reserved words and whether the name is free in scope are not checked: `complete` and `reasons` speak for the edit set, not for the new name.

Never complete for:

- languages other than Python, TypeScript and JavaScript (same-package use needs no import)
- over 200 sites, a stale call line, an unreadable file, or an uncommitted edit outside the scanned files
- a rename on import, export or destructure, a default export, or a CommonJS export
- a dynamic use the graph recorded; string-built access is otherwise unseen
- a file that hands on, as a whole value, a module holding the symbol (`return mod`, `m = mod`, `const m = ns`) and uses the name on an object no import binds
- over 50 documents naming it
- over 3 plain `reference` or `string` sites in one file of a set over 20 sites: the rest go to `sites_omitted_by_file`, recoverable from `_meta.omitted`. A set of 20 sites or fewer is served whole.

### changes

`recent_changes`: the newest five Change Records touching the file, each `{id, ref, title, merged_at, category, provenance}`; `recent_changes_total` when more exist.

On a symbol target the rows are the changes that edited the symbol's lines (a `git log -L` walk over its indexed lines at the indexed commit), with `changes_scope: "symbol"`. When that walk cannot run (no line range, no indexed commit, no git history under the repo root, or a timeout) the file's changes are served with `changes_scope: "file"` and `changes_scope_reason` (`no_line_range`, `no_indexed_commit` or `git_history_unavailable`).

- `ref` is the forge number (`#123`, `!12`), absent for an unnamed change.
- `provenance` is `{label, coverage}`, label `agent`, `human_attested` or `unknown`; absent when stored without a label, when coverage is below 30% (where the file and overview shares are withheld too), or when attribution is off.
- Only the newest 500 changes are read and a change stores its first 1,000 files, so a file past either limit can be missing.

### provenance

`agent_commits`, `human_attested_commits`, `unknown_commits`, `coverage` (known over all), `agent_share` (agent over known), `summary`.

- Below 30% coverage `agent_share` is null with `suppressed_reason: "coverage_below_floor"`, and the agent and human-attested counts are dropped.
- Unknown never counts as human. Attribution off: `{"unavailable": "attribution_off"}`.

### files

On a directory or module card: every indexed file under it (git rows and graph file nodes), recursively, code files first, then other files, then tests, each group by path, with the test evidence `get_risk` reads for its test gaps.

- `total`, `complete`, `listed_counts` (the listed rows per state, not the whole directory: `tested`, `untested`, `type_only`, `test`, `not_code`), `rows`, `basis`.
- Over 100 files: the first 100, `complete: false`, `omitted` and a `hint`. A cap cuts test files first; name a subdirectory as a target for the rest.
- A code row is `{path, has_test}` plus, when found, `named_tests` (test files with its file name, or with that name plus a qualifier such as `test_analyzer_golden.py` in its folder or under a folder of the same name (only its own folder when that folder is `src`), nearest directory first; a test that mirrors the directories of another file with that name goes to that file), `reached_by` (other tests reaching it through calls or imports) and `covered_by` (per-test coverage rows from `repowise coverage add`), 3 each with `*_total` beyond.
- `has_test: false` means none of the three exists. `type_only: true` marks a file that declares only types and needs no test.
- A test file is `{path, is_test: true}`; a file that is not code is `{path, code: false}`.
- `note` appears when the index holds no test files, so `has_test: false` is not evidence there.
- On a file or symbol target the block is `files_basis: "directory targets only"`.

### suspects

One top-level block: `window` (`since`, `until`), `candidates` (changes merged in the last 14 days), `candidates_capped`, `texts_missing` (unreadable changes, ranked on title and files), `symptom_files` (targets mapped to files at HEAD), `note`, and `suspects`.

- The window is fixed at the 14 days before the call. `repowise suspects --since <date>` reads further back.
- `candidates_capped: true` means the window holds at least `commit_limit` changes, so older changes in it may not be indexed. It is left out when false.
- `note` says the order is where to start reading, never a cause.
- An empty window returns `window`, `candidates`, `suspects` and `note` only.

- `suspects`: at most 5 rows of `{id, ref, title, merged_at, category, head_sha, files_changed, rank, signals}`, ranked against the targets' files and path words, or the `symptom` text.
- `signals` maps each fired signal (`text`, `graph`, `co-change`, `recency`, `trace`) to its `rank` and `evidence`. A `trace` row reads `frame <symbol id>` when a Python frame resolved to the indexed function it ran in (its file sits under the checkout and matches the indexed commit) and the change edited that function; other frames give `frame file <path>` and `frame function <name>`.
- A reading order, never a cause: no score or probability.

### Component targets

`component:<name>`: declared context (owner, system, criticality, tags) and `facts` over its files: health, hotspots, bus factor, test reach, dead code, each with a `basis` (`measured`, `inferred`, `unavailable`).

- Components come from [`.repowise/components.yaml`](CONFIG.md#repowisecomponentsyaml) or the index.
- Health and dead code skip gated-language files and say how many.
- Only `include=["ownership"]` applies. It adds declared teams with 90-day activity, a count of individual owners, and findings `critical_no_active_owner`, `declared_owner_inactive`, `critical_bus_factor_one`, `catalog_entry_no_code`.
- An owner with no identity in history is `unknown` and raises nothing, so `critical_no_active_owner` never fires when every owner is unknown. Individuals match only by exact git email or forge noreply login.

### Change targets

`change:<id>` (`pr-123` or a commit sha the change landed): `type: "change"`, `id`, `ref`, `title`, `merged_at`, `category`, `shape` (`merge`, `squash`, `commit`), `head_sha`, `commit_count`, `files_changed`, `lines_added`, `lines_deleted`, `files` (first 25, then `files_total` and an omission ref), `linked_issues` when messages close any or an [issue source](PLUGINS_REFERENCE.md#writing-an-issue-source) linked one of its commits, `provenance`. An entry is the bare key (`#12`), or `"ENG-42 (bug, Done): title"` when the issue is stored; issues stored on the change's commits that no message names follow, up to 5.

- `provenance` is `{label, agent_commits, human_attested_commits, unknown_commits, coverage}`, or `{"unavailable": "attribution_off"}`, or `{"unavailable": "not_recorded"}` for a change stored with attribution off.
- An unknown id returns `error` naming the id forms; an ambiguous short sha returns `error` with ids as `candidates`.

### Package targets

`package:<name>` (`package:requests`, `package:npm:lodash`): manifest declarations, a summary, components and owner teams, and up to 25 import sites with line, `mapping` (`declared`, `inferred`) and `reachability` (`reachable`, `unreachable`, `test`, `unknown`, with a basis). After `repowise packages import`, a package with a stored advisory also carries `advisories` (up to 5: `id`, `tier` (`package_called`, `imported`, `unknown`), `severity`, `fix`, `affected: null` when no exact version decided the range, and `sites` as `path:line`); `package:<eco>:<name>@<version>` adds a `check` of that version (`verdict`: `ok`, `has_advisories`, `unknown_no_source`), only when a version is asked for. A package with no stored advisory carries no `advisories`. See [PACKAGE_USAGE.md](PACKAGE_USAGE.md).

### Skeleton

Cut from stored symbol bounds, no parsing at query time: every signature, the imports, and the bodies of top symbols by centrality, hotspot and query match. Elisions carry 1-indexed line ranges, and `fold_hint` gives the `get_symbol('<path>:<start>-<end>')` call that reads one.

A file with no symbol bounds is served whole (`mode: "raw"`). A Markdown or reStructuredText document over the skeleton budget is served as its headings with line numbers (`mode: "outline"`). `_meta.complete` counts only files whose whole source survived the response budget.

### doc_drift

- `references`: documents naming this file that still resolve to it.
- `documents_with_drift`: a listed document has some stale assertion somewhere, not necessarily about this file. Do not merge the two claims.
- `mentions`: live documentation lines naming the file by basename or `folder/stem`, which `references` cannot resolve. `mentions_basis` says to check each. These are unresolved text hits, unrelated to the graph's `documents` edge.
- `references_basis` states the limits; `references_excluded` counts documents dropped by exclude rules.
- Refusals: `{"unavailable": "not_computed"}` (pass not run), `"index_predates_doc_drift"`, `"drift_read_failed"`.

### Several targets under one budget

Each target gets an equal share; unused share passes on. Over its share, a target drops symbols, then optional blocks largest first (`dropped_blocks`). Miss `suggestions`, `did_you_mean` and ambiguity `candidates` are never shed. If identity cards still do not fit, whole targets go, and the response leads with `dropped_targets` and a narrowed `recovery` call.

---

## `get_symbol`

| Field | Meaning |
|-------|---------|
| source | Up to about 600 lines (200 for a range), line-numbered in `Read` format |
| start and end lines, `kind` | Exact bounds of what was served; `symbol_start_line` / `symbol_end_line` give the whole symbol only when a slice was served |
| `truncated` | Body cut; carries a continuation to pass back as `reference` |
| `ambiguous`, `candidates` | Several matches (overloads, re-exports, conditional definitions); every body returned, none chosen |
| `callee_bodies` | `depth` 2 or 3: each callee's `depth`, source, `verified`; each once, at its shallowest depth |
| `not_rendered` | Bodies past the budget, each with a `fetch_with` range read |
| `facts`, `tests` | Function and symbol facts; see [symbol facts](#symbol-facts) |
| `outlined`, `members`, `more_members`, `members_total` | A class or other container, served as its members |
| fallback lines | On a miss, closest matches from a live grep |
| `kind: "file"`, `symbols`, `symbols_total` | A bare file path: its top-level symbol names in source order (15 max; `symbols_total` when there are more), no source |
| `symbols` on a range | Served with no checkout: the ids of the indexed symbols the lines overlap (15 max), each one `get_symbol` call |
| `source`, `created_at`, `original_tokens`, `lines_total` | Omission ref: where the stored content came from (`lines_total` only when the query matched nothing) |

`outlined: true` puts the header in `source` and `members` (each `name`, `signature`, `lines`, docstring `summary`; `kind` when not a method; `symbol_id` when it is not the container's id plus `::<name>`) in place of the body, with no `_meta.complete`. Past a budget the rest are named with their first line in `more_members`; `members_total` counts any beyond that. A container whose body is no larger than its outline is served whole.

### Symbol facts

`get_symbol` carries these, and the `get_context` symbol card does with `include=["facts"]`, when there is something true to say; an empty store adds nothing, so a missing key never means "none".

| Field | Meaning |
|-------|---------|
| `facts` | One line: `awaits`, `generator`, `assigns fields a, b`, `complexity N` (cyclomatic), and `N resolved callers, M in tests`, counted over the call edges whose resolution measured reliable (same file, scoped import, `self`, typed receiver, module alias, return type); test callers are judged by the file's code origin |
| `tests` | Up to 3 tests that run the function: `run` is the selector to pass a test runner (a pytest node id, or a JS/TS test file). A test that calls it directly comes first; one that reaches it through one function carries that function in `via`. Tests further out are not listed |

---

## `search_codebase`

| Field | Meaning |
|-------|---------|
| `results` | Ranked symbol, file and concept rows |
| `candidates` | Up to `limit` distinct openable file paths, best first. Read these before a Read. Absent when it would only repeat the `results` paths in order |
| `lines` | Identifier, literal, alternation or regex query: `{path, line, kind, text}`, definitions first, max 50; an `a\|b` query serves one group per alternative, in query order, sharing the 50 |
| `matched_as` | `alternation` or `regex`: how a grep-shaped query was read |
| `unmatched` | Alternatives with no line; with `complete: true` they occur nowhere |
| `complete`, `reasons` | Whether `lines` is every match, and why not; a scan stopped by its budget names the top directories it did not read |

| Row | Fields |
|-----|--------|
| Symbol | `type: "symbol"`, `symbol_id`, `name`, `kind`, `path`, `start_line`, `end_line`, `signature`; `source` (and `truncated`) on an exact definition |
| File | `type: "file"`, `page_id`, `path`, `title`, `score`; an indexed file with no page (config, data, tests) has no `page_id` or `title`. When a path search finds one file: `symbols`, `symbols_total` |
| Concept | `page_type`, `path` if the page names a file, `symbol_id` on a symbol page, `relevance_score`, `snippet`, `sources` |

Row notes:

- **`path`:** the openable repo-relative file; absent when the row names no file (module group key, onboarding slot, overview), never a page id. There is no `file` key.
- **`page_id`, `title`:** dropped where rebuildable: id `{page_type}:{symbol_id or path}`, title `File: <path>` / `Symbol: <symbol_id>` in the page language. Prose titles stay.
- **`target_path`:** kept only where it differs from `path` (a page's group key, slot or repo name).
- **`symbols`:** on a symbol hit outside `symbol` mode, up to 5 other matches in the file as `name:line`, then `+N more`. On a page row, up to 3 query-matching `name:line` (`Owner.member`). On the one file row a path search finds, its callables and types in source order (30 max; `symbols_total` when there are more).
- **`matched_lines`:** on the first three page rows with a match, up to 3 live `{line, text}` sharing the most query words, code before comments and imports. Never every match.
- **`snippet`:** omitted when it only restates the row: a license header, or the page's structural summary (`x.py` defines / imports / is imported by).
- **`sources`:** `fts`, `vector`, `symbol`, or a mix; omitted when `["fts"]` and `_meta.semantic_search` is `false`.
- **`signature`:** omitted where `lines` holds the symbol's live definition line with its whole parameter list.
- **`source`:** the live numbered body of the one indexed definition the query names: for an identifier in `symbol` mode, and for each name of an `a|b|c` query (3 bodies and about 6,000 characters per reply). A one-line declaration beside it (a C prototype) is not a second definition. A body of at most 80 lines is served whole and counted in `_meta.complete` (recounted if the response budget cuts its row), which makes a `get_symbol` call for it unnecessary; a longer one serves its first 40 lines with `truncated: true`, `start_line`/`end_line` still spanning the whole symbol. It replaces `signature`. Two multi-line definitions of the name (overloads included) or a workspace-wide search serve none.

`lines` notes:

- The `get_context` [references](#references) of one to three exact symbols, else a live token scan (kind `definition` or `match`).
- `in` names the indexed symbol (`Owner.member`) a non-definition row in a production file sits in, on the first row of each run in one file and one symbol; the rows after it in the same file without `in` are in the same symbol. A module-level row after such a run says `<module>`. Each `in` comes with `in_lines`, that symbol's `[start, end]`: the range to Read for the row's context. The names come from the index, the lines from live files.
- When those references are not complete for a reason other than a cut that names `_meta.omitted`, `hint` gives the regex query whose live scan lists every line naming the symbol.
- Past 3 plain `reference` or `string` lines per file in a set over 20 lines, or 50 total, rows are counted in `lines_omitted` and recoverable from `_meta.omitted`. A set of 20 lines or fewer is served whole (a multi-word query still stops at 15). Shipped code sorts first, test files last.
- A multi-word query caps `lines` at 15 (definitions, calls, imports).
- An identifier, literal, alternation or regex query shows 12 lines (shared across alternation groups): definitions first, then use sites, imports and strings last, one line per file before a second, in reading order. The rest are counted in `lines_omitted` and recoverable from `_meta.omitted`, and `complete` is `false`.
- When `lines` holds a definition, result pages are dropped and counted in `pages_omitted`: every page for an identifier, alternation or regex query, only pages labelled `related, not the named symbol` for a multi-word question. Symbol rows stay.
- An alternation or regex group with a line in shipped code leaves out its test lines, after the shared cap; `lines_omitted` counts them.

Ranking:

- Outside `mode="symbol"`, `limit` counts distinct files: one row per file (a file page and its `symbol_spotlight` page included), freed slots go to the next pages, then symbols. `symbol` mode keeps one row per symbol, so overloads in one file each list.
- Symbols rank by exact and qualified name, query-token coverage, then centrality; non-test first unless `kind="test"`. A `symbol_spotlight` id is `file.py::Symbol` with `path` the file.
- Some pages are not files (a `module_page` group key, an `scc_page` hash). `candidates` maps symbol pages to files, merges same-file symbols, skips fileless pages, and backfills.
- A hybrid query drops fileless pages (module, onboarding, overview, decision) without refilling, unless `page_type` or `kind="doc"` asks for pages; concept mode keeps them. Decisions rank below file pages unless the query is why-shaped.

---

## `get_risk`

Per file:

| Field | Meaning |
|-------|---------|
| `defect_profile` | Files with counted fixes: `fix_count` over `window` (6 months), `last_fix_days_ago` (to the indexed commit), `bug_magnet`, `top_symbols` |
| `hotspot_score` | 0 to 1 churn percentile |
| `health_score` | 0 to 10 |
| `dependents_count` | Direct structural dependents; a floor |
| `co_change_partners` | `file_path`, `support` (shared commits, when known), `conf_ab` (share of the target's commits touching the partner, when known), `has_import_link`. Shipped code first (`code_origin`), then other non-test files, then tests; within each, by recency-decayed weight. Correlation only |
| `co_change_window` | Only with `since`: `since` (the date counted from) and `target_commits` (the file's commits since then), and `support` is then the shared commits in that window, by count. `applied: false` with a `reason` when no checkout could be walked; the partners then span the indexed history |
| `primary_owner` | Always, with the owner clause in `risk_summary` |
| `cross_repo_impact` | Workspace, only when another repo has a concrete link to the file: a contract on either side, or a package import that reaches it (the imported module or subpath, or a file its re-exports forward to). `affected_repos`, the overlay's `status` (and `reason` when not available), and contract consumer and provider rows. Co-change alone is history, not a link: it stays in `cross_repo_links` |
| test gaps, `security_signals` | Coverage gaps and security findings |
| `advisory_call` | Only when a production function calls, from this file, a package with a stored advisory (tier `package_called`): one line naming the advisory and the call's `path:line`. Absent otherwise |
| `resolved`, `unresolved_reason` | No indexed file: `unsupported_target_kind` (`module:` id), `directory`, `not_indexed`, `no_such_path`; counts omitted, not zeroed |
| `signal_tier`, `signal_tier_reason` | `"history"` for docs, config, query and other non-code files |

- **`signal_tier`:** the card keeps commit counts, `last_commit_at`, `trend`, owner and `security_signals`, and omits hotspot, co-change, dependents and classification.
- `co_change_partners` lists the top three; `co_change_partners_total` counts them all. Floats have 4 significant digits. Direct rows' `structural_score` is in pagerank-weighted hotspot units, not comparable to `get_change_risk`.

| `include` | Adds |
|-----------|------|
| `owners` | `owner_pct`, `owner_line_pct`, `recent_owner`, `recent_owner_pct`, `bus_factor`, `contributor_count` |
| `changes` | `recent_changes`, `recent_changes_total`, as in [get_context](#changes) |
| `tests` | Typed `test_recommendations` |
| `blast` | `pr_blast_radius`: transitive files, co-change warnings, test gaps, structural score; reviewers stay in the directive |
| `graph` | `dependents` (direct vs transitive), `consumers` (typed contract consumers), `cross_repo_links` (contract rows carry `strategy` and `origin`, see [cross-repo link rows](#cross-repo-link-rows)), `impact_surface`, `direct_risks`, `relationship_analysis` (empty vs unavailable or partial) |
| `churn` | `change_magnitude`, `risk_type`, `change_pattern` |
| `hotspots` | `global_hotspots`: up to five hotspots outside the targets, ranked on bug-fix history, then churn |
| `scales` | Unit, range and calibration per scalar; identical every call |

### PR mode directive

With `changed_files`, the response leads with `directive`:

| Field | Meaning |
|-------|---------|
| `may_break` | Production files in reverse-import reach: review candidates, not proven breakage |
| `missing_cochanges` | Co-change partners absent from the change |
| `unresolved_files` | Changed paths in neither the checkout nor the index, left out of test selection; absent when every path resolves. A path the index knows and the checkout lacks reads as deleted |
| `tests_to_run` | The `repowise impacted-tests` selection, max 10, in [run order](CLI_REFERENCE.md#repowise-impacted-tests-revspec) |
| `tests_to_run_basis` | `measured` (coverage decided a file), `inferred` (graph or rule), `none` |
| `tests_to_run_why` | Per listed file: changed file and evidence |
| `tests_run_all`, `tests_run_all_reasons` | No subset can be vouched for, or the selection holds over half of a suite of 10+ test files (`selection_covers_most_of_suite: <n> of <total> test files.`); the list is what to run first |
| `tests_broadcast_total`, `tests_import_closure_total`, `tests_always_run_total` | Tests left out of the list that still run (`always_run`: run with every subset, nothing links them to the change) |
| `tests_status`, `tests_status_reason` | Failed selection; names nothing |
| `tests_to_update` | Up to 3 test files to edit, `{path, reason}` |
| `missing_tests`, `files_without_measured_tests` | Changed files with no measured test |
| `coverage` | Which coverage evidence was available |
| `test_recommendations` | `include=["tests"]`: rows with `basis` `measured` (per-test map) or `inferred` (structural) |
| `recommended_reviewers` | Up to 5 primary owners of affected files |
| `reach` | `localized` (<4), `moderate` (4 to <7, or over 25 `may_break` files), `broad` (7+, or over 200), or `null` |
| `next_calls` | `get_change_risk()`, then `get_context` on the first `may_break` files |

Notes:

- **`tests_broadcast_total`:** run only because a conftest on a route keeps every test under it. **`tests_import_closure_total`:** reached only through imports over one file away, with no call path.
- **`tests_to_update`:** reasons in order `imports` (its own code imports a changed file; conftest or setup reach does not count), `name_pair` (named for a changed file no test imports), `co_change`. Tests the selection runs for a changed file and a runner collects, plus a JS or TS test file that imports a changed file when its runner config names tests the name rule does not (jest `testMatch`). Edit, not run; a file can be in both lists.
- **`missing_tests`:** absent when coverage is unavailable or stale, since empty would read as no gaps.
- **`coverage`:** `{status, reason}` with no per-test map; with stored line coverage, `reason` is `no_per_test_map_aggregate_available` and `coverage.aggregate` gives file count and freshness. With a map, `coverage_analysis`, `test_analysis`, `test_inference_analysis` say if each source was available, stale, partial or degraded.
- **Measured `test_recommendations`** match a changed file, not its lines (`evidence[].match: "file"`); a test file gone or changed since measurement carries `stale: true` and `stale_reason`.
- **`reach`:** bands an uncalibrated 0 to 10 heuristic that never sees the diff, floored by the `may_break` total so it never reads `localized` beside a wide blast; not a probability. The raw `pr_blast_radius.structural_impact_score` needs `include=["blast", "scales"]`.

In workspace mode the directive adds `will_break_consumers` (structural reach only), `missing_cross_repo_cochanges`, `breaking_changes` (provider incompatibilities since the last index with impacted consumers; a link does not prove field use), `conformance_violations` and `dependency_cycles`; dropped when no workspace is loaded. `cross_repo_relationship_analysis` carries `graph_evidence` and this repo's `http_calls`.

---

## `get_change_risk`

| Field | Meaning |
|-------|---------|
| `directive` | `status` (`review_required`, `review_recommended`, `clear_in_analyzed_scope`, `unknown`): the verdict. Plus headline, reasons, next actions |
| `health_delta` | What the change newly made worse; see [health_delta](#health_delta) |
| `new_duplication` | Only when the change introduces clones of code that exists elsewhere in the repo. Lists up to 5 `pairs` (`new_file`, `new_lines`, `existing_file`, `existing_lines`, `shared_lines`) matched against the whole clone index, with `pairs_total`. It never changes the verdict or `health_delta`. `coverage` appears when the clone index is partial |
| `risk_percentile` | Diff size and spread against recent commits. Size, not a verdict |
| `diff_shape` | One sentence on size and spread. The rank is a diff-size statistic: it barely beats churn alone and cannot rank danger |
| `is_fix` | Only when the change is a bug fix. A range carries `contains_fix` instead, when any commit in it is a fix |
| `exclude_patterns` | Only when something was excluded: request patterns plus `.riskignore`, less repowise's own output (always excluded) |
| `working_tree` | Only without `revspec`: uncommitted work scored, or clean tree fell back to `HEAD` |
| `fix_history` | Recency-weighted fix record of touched files (no manifests or lockfiles), with `overlap` |
| `impacted_tests` | Tests the change needs |
| `patch_coverage` | Share of changed executable lines the stored coverage ran |
| `measured` | Only when the change edits a function runtime evidence measured; see [measured](#measured) |
| `branch_overlap` | Other branches editing the same files |
| `independent_changes` | The diff is several unrelated changes |
| `cross_repo` | Workspace: consumers and breaking changes |
| `in_repo_contracts` | With `contracts.in_repo` on, only when the change stops serving a route that callers in this repo call (removed, or its path or method changed): one line naming the route and up to 3 callers as `file:line`. Callers in files the change also edits are not counted. `include=["findings"]` adds `in_repo_breaks` (up to 5 routes: `contract_id`, `provider_file`, up to 5 `callers`, `callers_total`, `callers_edited_in_change`) |
| `status` | `"nothing_to_score"` on an empty diff |

- **`next_actions`** names only what the diff needs: inspect a finding at `path:line`, run the selected tests, cover changed lines. Skipped files read in `reasons` and `health_delta.skipped`, a missing test map in `impacted_tests.status`, and coverage measured before the change in `patch_coverage.freshness` with `file_counts.stale_file`.
- **Directive order:** gating findings (high or critical, not performance) lead the reasons, inspect actions and `top_findings`; the count reads "N of M" when others are lower. The headline ends with the code's health on both sides.
- **`include=["scales"]`** adds each field's unit and calibration, and the `review_priority` tercile with `classification` (`Below-typical`, `Typical`, `Above-typical diff size`).
- **`include=["diagnostics"]`** adds `score` (raw 0 to 10), `fallback_band`, `risk_authority`, `score_measures`, `score_unit`, `baseline_sample_size`, `features` (`la`/`ld` count shipped lines; `lines_set_aside` names the lines left out, by kind), `drivers`, `fix_history` `density` and `percentile`, and `health_delta.analyzer` (rules fingerprint; `context` is `index_dependents` when centrality gates read the index's dependents counts on both sides, `changed_files` with no index), `.base`, `.head` (resolved revisions), `.limits`.
- **`include=["findings"]`** lists every finding with its expand call as `inspect`, and `health_delta.changed_symbols`: each symbol the diff touched, finding or not, with `path`, `symbol` (`Class::method`), `change` (`added`, `edited`, `deleted`, `moved`), `lines` as `[start, end]` (base side for `deleted`) and `moved_from` (`path` and the bare `symbol` name), up to 50, with `changed_symbols_total`; both are absent when nothing was touched. An edit names the innermost symbol only. `evidence` adds the evidence checklist; `tests` adds `impacted_tests.why` and `basis_by_file`.
- **`per_commit=true`** (a range only) replaces the review with `commits`: one row per non-merge commit, oldest first, up to 30, each with `sha`, `subject`, `files`, `lines`, `risk_percentile` (or `fallback_band`), up to two `drivers` that raised it, `fix_prone` files and `is_fix`. Every row ranks against the same history (`ranked_against`, read at the range's merge-base), so a row can differ slightly from that commit scored alone. `review` names the full-review calls, `merges_skipped` counts merge commits, and `more` carries the call for the commits past the cap (on a range with merged branches it can repeat a few rows, and it ranks against its own start). `include=["diagnostics"]` adds each row's `score`.

### health_delta

Both revisions are analysed from their own content; a head finding is reported only when the diff explains it.

| Field | Meaning |
|-------|---------|
| `scope` | Changed, eligible, analysed, skipped, failed counts |
| `status` | `available`, `partial` or `unavailable`; `partial` is never a clean bill |
| `introduced`, `worsened`, `resolved` | Totals |
| `top_findings`, `findings_total` | Three most actionable, and the count |
| `files`, `files_total` | Up to 10 files, largest structure move first |
| `score_basis`, `score_change` | `structure_only` (code shape of the changed bytes, no coverage); nloc-weighted score change |

Skips:

- Docs and config (Markdown, JSON, YAML, TOML and similar): `not_code`, never `partial`. A change of only these reads `clear_in_analyzed_scope` with a headline saying health does not cover them.
- Tree-sitter queries (`.scm` under `queries`) and templates (`.j2`, `.jinja`, `.jinja2`, `.tmpl`, `.tpl`, `.hbs`, `.mustache`, `.ejs`, `.njk`): `not_analyzable_data`, never `partial`; alone they read `clear_in_analyzed_scope` with their own headline, since they can change behaviour.
- HTML, schema and other files with no health dialect make a run `partial`.

Findings name `dimension`, `biomarker`, `severity`, `path`, `symbol`, head-side `lines`, `reason` and `attribution` (`basis` `added_lines`, `changed_symbol`, `changed_call_edge`, `new_file`, `file_change`, `context_change` or `unknown`, plus `confidence`).

- Identity ignores line numbers, so moved code introduces nothing. Ids are bound to the two revisions; pass one as `finding_id` to expand it.
- A match to a stored finding carries `health_reference` for `get_health(finding_id=...)`. Performance findings carry `opportunity_id`, ordered by opportunity rank.

Files rows: `base_score`, `head_score`, `nloc_base`, `nloc_head` (null on a missing side); `base_structure`/`head_structure` with diagnostics. Each score is 10 minus the structure deduction of the changed files' bytes, from passes reading no history or coverage. It can differ from `get_health(counts="code_shape")`, whose structure half also counts coverage markers and clones with unchanged files. A deleted file has a base-only row, with `moved_to` when split.

`score_change` (base-nloc weighted, so a growing improved file keeps its gain): `base`, `head`, `delta` (two decimals), `structure_delta` (moves even at the 1.0 floor), `files_compared`.

### impacted_tests

The `repowise impacted-tests` selection over every touched path, ignoring the score's filters, less repowise output (the index, and managed files changed only in repowise's block), which the CLI reads when tracked.

| Field | Meaning |
|-------|---------|
| `status` | `selected`, `run_all`, `degraded`, or a nothing-selected reason |
| `run_all`, `reasons`, `reasons_total` | No subset can be vouched for, or the selection holds over half of a suite of 10+ test files (`selection_covers_most_of_suite`, as on `get_risk`; a lagging index reads `degraded` instead); up to 3 reasons |
| `tests_to_run`, `total`, `truncated` | Max 10: first the tests that call an edited function directly (pytest node ids or JS/TS test files), then the rest in [run order](CLI_REFERENCE.md#repowise-impacted-tests-revspec). A listed id stands for its file, and the list takes no more characters than the first ten files would. Tests that run with every subset are counted in `total` and `always_run_total`, never listed |
| `broadcast_total`, `import_closure_total` | Left out of the list and `total`, still run (as in `get_risk`) |
| `tests_to_run_kind` | `test_id` when a coverage node id is listed, else `test_file` |
| `basis` | `measured`, `inferred` or `none`, as in `get_risk` |
| `why`, `basis_by_file` | `include=["tests"]`: per-file reason and evidence |
| `map_present`, `line_coverage` | With a coverage map |

- **Nothing-selected statuses:** `no_index`, `unknown`, `config_invalid`, `timeout` (over 30 seconds), `busy` (another selection running), `no_source_line_changes`; each sets `run_all`, and `repowise impacted-tests` gives the answer.
- **`degraded`:** the index predates files changed outside the change and the selection holds over half the tests. The list stands, `summary` says so, and the directive asks for every test.
- With `run_all` the list is what to run first. When most of the suite runs anyway, the tail is not stored for recovery.
- **`basis_by_file`** values: `coverage`, `changed-test`, `call-graph`, `import-graph`, `conftest`, `full-run`, `no-tests-needed`, ...
- **`line_coverage`** buckets changed lines (matched on the side the map was measured at, else by file): `untested_changes`, `stale_test_candidates` (covered lines whose test is absent from the diff), `covered`, `no_coverage_data`. Build the map with `pytest --cov=<package> --cov-context=test` (pytest-cov) and `repowise coverage add`.

### patch_coverage

Present when coverage is stored. With a gate set and coverage measured at head, it is the computation and JSON `repowise coverage check --format json` gates on. Otherwise: `status` (`measured`, `not_measured`), `freshness`, nonzero `file_counts`, and totals and `files` when a changed file was measured; diagnostics keep the full shape.

- `patch_coverage_pct` is null when no changed line is executable. Unnamed files read `not_in_report`.
- `scope.freshness` `stale`: measured at another commit; files changed since read `stale_file` with no figures.
- `path_gates` judges the path-scoped gates in `coverage.gates`.
- File rows carry `risk` (`fix_pressure`, `dependents`, `hotspot`, `bug_magnet`, `risky`, `reasons`, `basis`) and up to 8 `hints` per uncovered range: `range`, `symbol`, up to 3 `tests` to extend, `basis` `per_test` (measured), `call_graph` or `import_graph` (inferred).
- Without `revspec` it covers what a push would bring, from the merge-base with the default branch.

### fix_history

- `is_fix` is a keyword rule on the subject, not the conventional-commit type.
- `overlap` (needs an index), per file: `fix_count`, `overlapping_lines` (`approximate`: past ranges use their own parent, so read "this area was patched before"), `last_fix_days_ago`, `changed_lines`, `share_of_change`, and `linked_issues` (up to 3, `"ENG-42 (bug): title"`) when an [issue source](PLUGINS_REFERENCE.md#writing-an-issue-source) linked a counted fix to a bug or incident.
- `concentration` names a file holding at least half the changed lines.
- Never names the commit that introduced a bug; absent without fix history.

### measured

Present only when the change edits a production function that an entry-point, load-test or production run ranks, or that a benchmark with stored results calls or ran (a unit-test run never counts). Function level: a change beside a measured function in the same file adds nothing. `summary`, then up to five `functions[]`: `fn` (symbol id), `measured` (`rank N in <class> "<workload>"`, or `benchmark`) and `verify`, the one command to run before and after the change (the benchmark rerun when one measures it, else the workload's rerun). `total` only when more were cut. Never moves the score or the verdict. Changed lines are read against the indexed spans, so a change far ahead of the index can miss a function that moved.

### branch_overlap

Git-only, no index needed. Up to three `branches[]`: `ahead`, `behind`, `last_commit`, up to five `files[]`, each with a `basis` (`same file` or a co-change pair with its `partner`). A branch of a remote other than `origin` is measured from that remote's default branch. Default branches, including the local copy of the base, are not listed. Scans the newest 50 branches; `scanned`, `total`, `truncated` describe the scan. Absent when no branch shares a file, or on scan timeout.

### independent_changes

Groups changed files over index edges, co-change pairs and (for a range) shared commits; docs, config, data and tests are never grouped. `groups[]` has `files` and `bridging_files`; `ungrouped_files` and `summary` say what was left out and why; `basis` says what was checked. Absent when the diff is one change.

### cross_repo

- `consumers[]`: `provider_file`, consumer `repo`, `file`, `contract_id`, `contract_type`, `match_type`, `strategy`, `origin`, and `tests` (`state` `measured`, `inferred`, `none` or `unresolved`; up to 5 `tests_to_run`).
- `breaking_changes[]`: `contract_id`, `kind`, `severity`, `detail`, `impacted_repos`. `breaking_changes_available` says whether detection ran, so empty is not an all-clear.
- `graph_evidence` and `http_calls` for the changed repo, as in [workspace tools](#workspace-tools).
- Absent outside workspace mode or when no published file changed.

---

## `get_why`

| Field | Meaning |
|-------|---------|
| `decisions` | Accepted in a recorded event. Treat as constraints |
| `candidates` | Inferred, never accepted: hints, not rules (`candidates_note`). Max 3 |
| `history` | Accepted, then withdrawn. Max 2 |
| `answer_basis` | Strongest lane: `decision`, `episode`, `rationale`, `archaeology`, `documentation`, `candidate`. Only `decision` rules |
| `authority` | Per row: `accepted` or `candidate` |
| `currency` | Accepted rows: `active`, `needs_review` (files moved, still binds), `uncheckable` (names nothing), `superseded`, `dismissed`. Candidates: `review_state: "open"` |
| `alignment` | Path mode: `governing_count` (accepted records still binding), `active_count`, `deprecated_count`, `uncheckable_count`, `candidate_count` (the last four sum to the records naming the path); `score` from `active_count` |
| `git_archaeology` | No decision governs the path; `git_log` keeps its 5 newest rows, rest via the omission marker |
| `provenance`, `evidence_refs` | Self-contained evidence refs. Matching ids mean shared evidence, not corroboration |
| `linked_issues` | Per decision row, when an [issue source](PLUGINS_REFERENCE.md#writing-an-issue-source) linked one of its evidence commits: `key`, `type`, `status`, `title`, `url` (empty ones left out), up to 3, then `linked_issues_total`. Display only: it never changes authority, ranking or staleness |

- **A question no decision answers** (no top-level decision, no rule or candidate on a named file) gets a compact verdict: `reason`, at most 3 `code_rationale` rows (`path`, `lines`, `comment`), at most 2 `key_commits` (`sha`, `date`, `message`, `pr_number`; commits the question singled out first, then the file's key commits carrying its terms), and `more`, the `get_why(targets=[...])` call for the full file history. `repowise why --full` keeps the whole card.
- `body_excerpt` on a commit row: up to 280 characters of the commit's body, the paragraph that best matches the question. On a squash or merge commit that body is usually the PR description, cited by `pr_number`. It comes from the indexed commit or the local clone, never the network, and the compact verdict carries one.
- Commit rows under `git_archaeology` and `origin_story.key_commits` inherit the block's `provenance`.
- Read the lane, not `status`: `status: "active"` can lack acceptance. Only `repowise decision confirm` or a committed ADR marked accepted accepts.
- `candidates` and `history` shed first under budget, so an absent lane may mean a tight budget.
- The dashboard (no arguments): stale decisions, conflicts, ungoverned hotspots, `retired_decisions`, `unscoped_decisions`, five rows each, sizes in `counts`. A stale row adds `commits_since`, the commits touching the files it governs since its anchor (its date, the commit that landed its evidence, or its latest reviewed acceptance, whichever is latest), and `moved_files`, the listed files no longer at that path. Each key is absent when git cannot answer.

---

## `get_overview`

| Field | Meaning |
|-------|---------|
| `title`, `content_md` | Summary section; full essay with `include=["content"]` |
| `key_modules` | Up to 12 topmost module pages in outline order: name, path, section, `package`, `pages` |
| `entry_points` | Detected entry points, build and CI tooling set aside, grouped by package |
| `architecture` | Layers in stack order (names, file counts, `root`), no test layer, plus `dependencies` |
| `commands` | Build, test, lint, dev, format, typecheck from manifests: `"."` plus packages naming a task the root lacks |
| `code_health` | Score, band, `production_average`, hotspot health, worst file, open findings, `code_files`, `files_scored`, `files_by_band` |
| `git_health` | Hotspot count, churn trend, `riskiest_files` (5: bug magnets, then fix mass, then churn) |
| `next_actions` | First 3 actions for the week (or quarter), the setup slots given to the first row of each open rung before a second row of any one: `id`, `tier`, `title`, `impact`, `target`, `command` on a setup row (`improve_signal`) that has one, `plugin` (catalog id) on a suggested-plugin row, plus each horizon's `total`; `setup.open` counts the rungs with a step left |
| `submodules_not_indexed` | Git submodules the last index skipped (`.gitmodules` entries, without `--include-submodules`): up to 10 `{path, url}`, then `submodules_not_indexed_total`. Absent when there are none |
| `more`, `workspace` | Opt-in block names; workspace footer |

- **`dependencies`:** the ten heaviest package edges (`from`, `to`, `verb`, `weight`), `edges_total` when more; absent in a single-package repo.
- **`code_health`:** `production_average` when tests, tooling, vendored or generated files are in the reading; `files_scored` when some files have no score.
- **`next_actions`:** `include=["actions"]` serves both horizons with `done_when`, `by_tier` and every row's `command` (and `plugin` where set), and every setup row in the lead horizon; `get_health(fix_id="act_...")` opens one. `unavailable` names inputs the list was built without and `unavailable_reasons` gives each one's reason; both are absent when every input was read.
- **`repo="all"`:** each repo has `summary` (essay's first sentence), `code_files` (its `code_health.code_files`, or graph code files before health runs) and `symbol_count`; `total_code_files` sums them.

Opt-in blocks, computed only when named: `outline` (page tree, two levels), `tour` (`guided_tour`, `reading_order`), `decisions` (`key_decisions`), `graph` (`community_summary`), `ownership` (`knowledge_map`), `components`, `changes`, `actions`, `tools` (`tool_surface`), `scope` (whole `_meta.index_scope`).

**changes:** Change Records in a 90-day `window` (`since`, `until`) ending at the newest merge: `total`, `by_category` (largest first), `by_week` (`{week, changes}`, Monday weeks, zeros included), and `provenance` (`agent_changes`, `human_attested_changes`, `unknown_changes`, `coverage`, `agent_share`, `summary`).

- Below 30% coverage `agent_share` is null with `suppressed_reason` and agent and human-attested counts are dropped. Unlabelled changes count as unknown.
- `{"total": 0}` with no records; `provenance` is `{"unavailable": "attribution_off"}` with attribution off. Never grouped by person.

---

## `get_health`

### Modes and identity

| `mode` | When |
|--------|------|
| `dashboard` | No targets |
| `targets` | With `targets` |
| `fix_item`, `action` | `fix_id` `fix1_...`; `act_...` (the Do next action, with `details`, `commands`) |
| `finding`, `refactoring_plan`, `refactoring_opportunity`, `performance_opportunity` | An id lookup |
| `refactoring_evidence`, `performance_evidence` | Paging an opportunity's evidence |
| `conflict` | Two selectors passed |

- `unresolved` reasons: `not_indexed`, `no_such_path` (with `removed_by_commit` and `moved_to` when git explains it), `excluded`, `not_measured`, `out_of_scope` (indexed, but `scope="production"` leaves it out), `no_such_module` (with `known_modules`).
- `mode`, `_meta`, `unresolved`, `known_modules` and every kept list's `*_total` survive `only`. `scope` and `counts` are echoed.
- `_meta.health_analysis`: stored analysis, not recomputed; `status` `available`, `provenance_unknown` (no row recorded the commit) or `unavailable`, with `reason` and `refresh` when not `available`, `analyzer_version`, and `duplication` (`off: ...`) only while `health.duplication.enabled` is false, so a missing DRY violation finding means duplication was not looked for. `_meta.health_analyzed_at` / `_commit` date the pass, which can lag indexing; `_meta.health_analyzed_commits_distinct` when rows span passes.

### fix_first

One ranked queue across refactoring, performance and code-shape work, the same object `repowise health` renders.

| Field | Meaning |
|-------|---------|
| `lead` | The queue's first item on any page, with `next_call` |
| `items` | Up to 5: `id`, `tier`, `kind`, `title`, `target`, `why`, `gain`, `effort`, `confidence` |
| `items_total`, `cursor` | Eligible items, and the page start |
| `counts` | The funnel; see below |
| `tier` | `now` (safe to start), `next` (needs judgment), `later`. The REST queue also labels a measured hotspot with no next step `investigate`; `get_health` leaves those out |
| `kind` | `refactor` (one file's composed refactoring), `perf_fix` (one intervention and its sinks), `finding` (code-shape, no plan) |
| `totals` | `candidates`, `eligible`, `shown`, `dormant` (functions kept out as `gated_off`) |
| `by_improves`, `detail_call` | Rollup; call that opens the lead |
| `order` | The sort key in one line: value band, then tier, then worth x confidence / effort. `gain` is the target file's health delta, not the key, so it need not fall down the list |

- **Paging:** with `only=["fix_first"]`, `items` pages from `cursor` (`recovery.fix_first` names the next page) and `limit` sets the size, up to 25.
- **Due items:** a `now`/`next` lead carries `first_step` when it has one (`action`, `line`, `file` if not the target's) and `verify` (`command`, or `prerequisite` when no test reaches it); with `only=["fix_first"]`, so do due items among the page's first five. `get_health(fix_id=...)` returns one in full.
- **`counts`:** `inventory` (all units), `in_scope` (minus `test`, `tooling`, `generated`, `vendored`, `docs_example`), `eligible`, `due` (`now` or `next`), `shown`, `excluded` (non-zero, by reason: `gated_off` for a same-file constant flag switching it off, `unreachable` for sure dead code, `history_only`), `gated` (counted in `inventory` only; always 0, since Fix first applies no gate).
- Lists named in `only` carry the same count object: `top_findings_counts`, `performance_opportunities_counts`, `refactoring_plans_counts`, matching the CLI and dashboard.
- `top_findings_counts` judges scoring findings as queue units (not performance or zero-impact); `top_findings` ranks every open production finding, so `top_findings_total` can exceed `in_scope` and `shown` can exceed `eligible`.
- Ordered by value, then tier. History markers (churn, ownership, co-change, prior fixes) never create or lead an item; they ride under `context`. Always production code, whatever `scope`; `limit` never changes the lead. Analysed commit: `_meta.health_analysis`.

### Dashboard and metric rows

| Field | Meaning |
|-------|---------|
| `kpis` | Averages and worst-file pointers |
| `kpis.band`, `kpis.analysed_share` | Band (`null` under half analysed); scored share when some left out |
| `unanalysed_file_count` | Files with no health dialect, unscored and excluded; absent when none |
| `import_cycles` | Stored import cycles in scope, every size (`total`; the first-look report lists only those of 2 to 4 files), and `static_only`: Python cycles made only of `import b` edges whose name no module-level code reads, unlikely to fail at import; absent when none |
| `gap_analysis` | Recovery to 8.0: points, files below, `files_to_reach_target`, `files_for_half_gap`, `weighted_gap_points`, `weighted_gross_gap_points`. An average already at 8.0 carries `target_met: true` with `files_below_target` and `weighted_gross_gap_points` only |
| `worst_files`, `test_worst_files` | Lowest raw scores, production and test |
| `high_leverage_files` | By `weighted_deficit`, with `share_of_repo_gap_pct` |
| `top_findings` / `findings`, `test_findings` | Production and test; totals sum to the open set |
| metric row | One file's scores and deductions |

- **`kpis`:** hotspot health, `average_health` (NLOC-weighted), `average_health_unweighted`, `average_health_weighting`, pillar averages, `production_average` (the files `worst_performer_path` is picked from, while tests, tooling, vendored or generated files are in the average), `worst_performer_path`, `worst_test_path`, `performance_causes` (`now`, `production`, `all`, `per_10k_loc`; see [PERFORMANCE.md](../layers/PERFORMANCE.md#the-default-queue)). `get_overview` reports bands the same way.
- **Metric row:** `score` (defect, headline), `maintainability_score`, `performance_score`, `weighted_deficit` = (8 - score) x NLOC, `is_test`, `has_test_file`, `primary_biomarker`, `total_deduction`, `structure_deduction`, `history_deduction`, `withheld_deduction`, `history: "short"` (under 5 commits, so most history markers cannot fire).
- Score = 10 minus structure and history deductions, floored at 1.0; history is 0.0 under `counts="code_shape"`. Deficit and gap fields share score points x NLOC and compare only with each other.
- `primary_biomarker` prefers a discrete finding over `coverage_gradient`. `details.actions` (agent prompt, silencing rule) appear only with `finding_id=...`.
- Each finding has a `dimension`. `advisory` findings (`assertion_free_test`, `mock_saturated_test`, `hidden_coupling`, `brain_method`, `repeated_nesting`, `low_cohesion`, `untested_complexity`, the `apex_*` markers, `cobol_unstructured_flow`, and a marker in a language where it does not score, such as `dry_violation` outside TypeScript or `error_handling` outside Python) never deduct and need `include=["advisory"]`. `mode: "targets"` is not split by test.

### Held-back findings

- **Provisional types:** only with `include=["unverified"]`, marked `verification: "unverified"`.
- **Withheld types:** never listed but still deduct; rows show `withheld_deduction` and `_meta.withheld` names type, count and reason.
- **Language gates:** per layer and language, gated, preview or ungated (no row), in `finding_registry.py`. Gated rows are stored, addressable by id, counted in `_meta.gated`, listed with `include=["unverified"]`. Preview rows are served; `_meta.preview` gives `{layer: {language: note}}` with the measurement (e.g. `preview, measured 22% precision on 55 judged plans from 2 Java repos, 2026-10-15`).
- Nothing is gated. Health is ungated on Java, C#, C and C++; refactoring, performance and dead code are preview on Java, C#, C, C++ (dead code also Kotlin, Swift).
- **Vendored and generated files:** findings held back in every language (changed upstream or by a generator), counted in `_meta.gated.health` under `vendored` and `generated`; `_meta.gated.reasons` explains once when nothing is listed. Scores, KPIs and worst-file order still count them.
- **History markers** (ownership, churn, change entropy, co-change, other git kinds): on tests, held back under `test_history` (code-shape findings still list); elsewhere, held from finding lists under `history`, though they order hotspots and Fix first and `get_risk` lists them.
- **`findings`** (targeted mode): the five highest-impact open findings unless `limit` is passed; `findings_total` and `recovery.findings` name the rest.
- **`findings_hidden`** (targeted mode): one line beside `findings` when a file or row hold kept findings off it, with their count by hold and the points they still deduct. Absent when nothing is held.

### Opt-in blocks

| `include` | Adds |
|-----------|------|
| `biomarkers` | Findings in dashboard mode |
| `refactoring` | `refactoring_opportunities`, `suggestion_legend` |
| `trend` | Snapshot diff; declining or predicted-decline alerts |
| `coverage` | Coverage rows and summary; see [Coverage](#coverage) |
| `accuracy` | `defect_accuracy`: precision@K of least-healthy files recently bug-fixed vs base rate, `lift`; `null` with little history |
| `signals` | Targeted: prior defects, change scatter, 90-day churn, owners, graph degree; `null` per missing field |
| `churn_complexity` | Recently changed files: commits, max CCN, NLOC, score, churn percentile |
| `untested_complexity` | Functions by CRAP: `crap`, `ccn`, `coverage_basis`, and `coverage_pct` (measured) or `coverage_tier` (`direct`, `reached`, `none`) |
| `doc_drift` | `findings` (document, line, wrong `target`, `reason`, `kind`, `confidence`, `suggestion`), `findings_total`, `documents`, `basis` |
| `errors` | Stored production error groups; see [errors](#errors) |
| `semantics` | `_meta.health_semantics`: legend for deficit points and percentiles |
| `what_if` | Up to 10 worst files (or targets) with `ceiling` and fixes |
| `unverified`, `recipe` | Provisional and gated findings; `plan.recipe` with `plan_id` |
| `performance`, `defect`, `maintainability`, `advisory` | One dimension; `performance` adds the queue |

- **`untested_complexity`:** estimated tiers only with `include=["unverified"]`; never both measures.
- **`doc_drift`:** evidence to check, not a proven defect.
- **`what_if`:** `ceiling` is the score with no structure deduction (history's cap shrinking with it); `target_out_of_reach` when below 8.0; `fix_all_structure` gains, top 3 `findings`, and `top_fixes` across files. Each fix has `points` (upper bound when its category is capped) and `gain` (`file`, `average`, `hotspot`). `structure_deduction` may include withheld types no fix covers.
- **`only` aliases:** `biomarkers` -> `findings`, `accuracy` -> `defect_accuracy`, `refactoring` -> `refactoring_plans`. Dimension names land in `unknown_only_keys` with `unknown_only_keys_hint`, which names the `include` a missing include-gated key needs; in targeted mode it names the keys that call has (for `signals`, name `metrics`).

### Refactoring

`refactoring_opportunities`: one unit per file with `lead_biomarker`, `addresses_primary_problem` (`true`, `false`, `null` without a dominant finding), ordered `steps` (`mechanical` or `judgment`) and evidence counts.

- Without targets it lists what Fix first takes (`refactoring_scope: fix_first`); `refactoring_opportunities_hidden` counts the rest by reason, `refactoring_opportunities_scope` names the scope.
- A step with `relocated_by` names a symbol an earlier step moves: locate it again.
- `refactoring_summary` rolls up by type, effort, confidence and lifecycle.

- `opportunity_id="refop..."` returns full steps, member plans, validation profile, `next_actions`, `found`, and `status` (`open`, `acknowledged`, `resolved`, `false_positive`). `only=["refactoring_evidence"]` + `cursor` pages evidence.
- `refactoring_plans` (only when named in `only`): the queue's plans in order, steps together, same scope, filters and view, up to 25 a page. Row: `id` (for `plan_id`, `generate_refactoring_code`), `refactoring_type`, `file_path`, `target_symbol`, `line_start`, `line_end`, `effort_bucket`, `confidence`, `impact_delta`, `source_biomarker`, `opportunity_id`, `classification`, `relocated_by`, and `relocates` on a Split File plan (ids it stands for).
- `refactoring_plans_total` and the cursor count plans, so a Split File page can show fewer rows. Also `refactoring_plans_opportunities_total`, `refactoring_plans_scope`, `refactoring_plans_hidden` (by reason). Empty: `refactoring_plans_status.reason` `no_applicable_findings`, `plan_analysis_indeterminate`, `no_eligible_targets` or `analysis_unavailable`.
- `plan_id=...` returns the full plan: detector detail (cohesion `groups`, `cut_edges`), `evidence`, `blast_radius`, validation, and `payoff` when resolved. Performance plans live in `performance_opportunities`. See [REFACTORING.md](../layers/REFACTORING.md).

### Performance

Findings carry `health_impact: 0` and never blend into the score. `perf_rank` is an integer ordering key weighing the marker (superlinear > per-iteration crossings > in-loop CPU), the boundary (`details.boundary_kind`: subprocess, network or database, lock, filesystem) and `details.cross_function`.

- Bare `get_health()` ranks them in `fix_first` as `perf_fix`. `opportunity_id="perf..."` adds `plan_steps`, `validation`, `siblings`; `only=["performance_evidence"]` + `cursor` pages evidence; rows carry a public `finding_id`.
- Ids are stable per model version; older ones resolve to `model_state.state: "stale_model"` with `refresh_required`. `lifecycle_status` is `open` or `resolved`.
- `performance_opportunities` holds `cost_proof` `proven` causes. `unproven` (loop size unknown) never sets `may_lead` and no list shows it; counted in `performance_summary.default_queue.excluded.unmeasured_cost`, `performance_summary.proof` and the `proof` facet. REST lists them with `proof=unproven` on `/api/repos/{id}/health/performance-opportunities`.
- The `growth_source` facet (`loop`, `registry`, `cold_path`, `none`, `n/a`) names the loop showing growth. `fix_first`, Do next and `performance_summary.lead` take only `plan_ready` causes with `loop` (or per-call causes an entry point reaches); `fix_first.totals.excluded.unconfirmed_cost` counts the rest.
- `performance_measured` (dashboard only) lists what each workload's newest stored profile run that ranks any function measured (a newer run that ranks nothing leaves the run before it listed), ranked by self time: what a function costs itself, built-ins and libraries it calls included, time blocked in waits (event-loop selects, joins, queue gets, sleeps) excluded. `basis: "measured"`: `rows` (workload classes that may lead) and `in_tests` (`unit_test` runs, never leading) list each function in its run's rank order as the compact action row: `symbol_id`, `run_id`, `share` (its self time), `next` (what to do, when the run measured what its time went to), `verify` (only when a benchmark measures the function: the command to run before and after a fix), `slower` (when a slower comparison names it: its measure that got worse and the commits that changed it), `verdict` (on a row of a leading run with no `next`: `covered`, `waits`, `expected` or `investigate` and the reason, as one string) with `via` (the row it comes from: the caller or covering function that covers it, or the helper whose wait it inherits), `label` (what a row is when its function's name would mislead: a module body's import time, a template line, or time that ran in a closure the function defines) and, when an open static cause with production evidence sits on it, `on_static_findings` (cause ids for `get_health(opportunity_id=...)`). Why and the callers that drive it are on `get_context`'s `measured` line for the function; interval, every caller, owner and tests are in `repowise health --format json` and the REST `measured` route. A function two workloads rank is listed under each. `runs` gives each row's basis: `workload_class`, `workload_name`, `commit`, `age_days` (days since the run was measured; `null` when it stored no measurement time, since the day it was added is not the day it ran), `samples`, `verify` (how a row without its own `verify` checks a fix: the workload rerun for an entry point or load test, the next window for production; left out for a unit-test run), where the run's time went (`repo_self_share` in production repo code itself, `wait_share`, `library_share`; `null` for a run stored before they were recorded), `outside_production` (functions counted, not listed) and, for a tracer's run only, `ordering_only: true` (order, no share), for a `production` run only, `window` (its rows' claim: "in production over 2026-10-30 to 2026-11-26, deployed commit unknown", the deployed commits when the source named them), for a run listed in place of a newer one that ranks nothing, `newer_run` (`commit`, `measured_on`: the day it ran, UTC, left out when the run stored no measurement time, `reason`: `ahead_of_index`, `not_ranked` or `stale`, and with `not_ranked` a `note` when the run says why: most of its time outside repo code, or too few samples), for an entry-point, load-test or production run, `note` (with under 10% of its time in repo code itself, why faster repo code moves it little and where to look instead; for a run that stored no call inside or into any function it measured, why its rows have no `next` or `verdict` and the setup recipe that records them; both joined by `; `), and, when functions it measured changed since, `changed_since` (up to 3 `{symbol_id, share}`, costliest first: no longer ranked until the workload runs again), and, when a function holds the run's time through one helper other callers share while ranking for none of it, `covering` (`{symbol_id, share, through, reason}`: its inclusive share and the helper; act there before the rows under it). Three rows per run, `limit` up to 10. Without ranked evidence (read from the entry-point, load-test and production runs when one is stored, so stale unit-test rows never read `stale` over them, and a workload whose newest run is at the indexed commit reads `not_ranked`, not `stale`, when only an older run's rows are stale): `basis: "unknown"` and `status` `no_runtime_data` or `stale` (both with `command`, the setup call), `needs_update` (an index from before the per-workload view; `command` is `repowise update`), `ahead_of_index` (the newest run was added after the indexed commit's run and ranks once the index reaches its commit; `command` is `repowise update`), or `not_ranked` (no function ranks: too few samples in production code, or most of the time outside it), with `note` when the newest profile run says why: "<workload>: most time is outside repo code (<split>), so no function ranks. ..." or "<workload>: N samples, too few to rank any function (the costliest holds M, ranking needs >= 30): profile a longer run or repeat the workload". A benchmark profile ranks nothing; with benchmark results stored, `benchmarks` lists each workload's newest run per result (`benchmark`, `measures`: the production function it measures, left out when its name and direct calls do not say; `time` and `unit` per operation; `allocs_per_op`; `run_id`, its run listed in `runs` with `workload_class`, `workload_name`, `commit` and `age_days`) beside `benchmarks_total`, three per run, `limit` up to 10. With a production statement run stored (a `statement_stats` source), `statements` lists the functions that issue each statement workload's newest window, by statement time, beside `statements_total`: `symbol_id`, `run_id`, `share` (of the window's stored statement time), `calls`, `mean_ms` and `on_static_findings` as above (a statement only an ORM relationship's own lazy load sends gets a row of its own, after the function rows: `symbol_id` is the relationship's key `<file>::<Owner>::<attr>`, with `relationship` (`Owner.attr`), `defined` (`file:line`) and `read_from`, up to 3 functions whose code reads the attribute, `read_from_total` when there are more; context, not the sender); its run in `runs` carries `workload_class`, `workload_name`, `commit`, `age_days`, `verify` (the next window) and `unattributed` (the share of the window on no single function, by what the statement join found: `ambiguous`, `database_schedule`, `unjoined`). A window that joined no function lists its run the same way with no rows; when nothing else is measured the block reads `basis: "unknown"`, `status: "not_ranked"` beside those `runs`. Statement rows never lead here; one whose N+1 step confirms its database loop cause makes that cause a Fix first item (`docs/layers/PERFORMANCE.md` rule 3). With a production route run whose routes the route table joined (a `route_latency` source), `routes` lists the handlers of each route workload's newest window, by request time, beside `routes_total`: `symbol_id`, `run_id`, `share` (of the window's stored request time), `route` (its costliest, `METHOD template`), `requests`, `mean_ms`, `p95_ms` and `on_static_findings`; its run in `runs` carries the same fields as a statement run, with `unattributed.unjoined` the share on no handler. Route rows never lead.
- With the queue in the same response, `performance_summary` drops its `next_call` (it would return that queue).

### Coverage

Per-file `covered_line_count`, `total_coverable_lines` (targeted adds `covered_lines`) and a `summary`.

- `freshness.status`: `current` (at the indexed commit), `stale`, `unknown`. `source_formats` lists merged formats.
- `report_paths`: ingest mapping `total`, `matched`, `unmatched`, `ambiguous`, `unmatched_sample`.
- `unreported_file_count`, `unreported_files` (first five): indexed production files with code lines, of a type the report measured, that the report has no row for.
- Dashboard `history`: one point per complete ingest, newest 10.
- Targeted `decay`: `confirmed_lines`, `invalidated_lines` (unknown, not uncovered), `drifted` once a fifth has moved.

### errors

`include=["errors"]`, never by default. `{"status": "no_error_runs"}` when no production error run is stored, with `connect` when the production code declares an error tracker: `plugin` (its catalog id, `sentry` or `opentelemetry`), `unlocks` (what connecting it gives) and `command` (the first step left: install, a setting, or the first sync or ingest, such as `repowise evidence add traces.json` for OpenTelemetry). When that step cannot be read, or the tracker reads synced, `unlocks` is left out and `command` is `repowise evidence setup --format json`, which plans connecting it. Otherwise:

- `runs`: each error workload's newest run (per workload and environment): `workload`, `environment`, `window`, `groups`, `placed` (groups that name the function they were raised in) and `unplaced` by reason.
- `groups`: 5 most users first (unknown users last), or `limit` up to 25 from `cursor`, with `groups_total` and `next_cursor` while more remain. A targeted call lists the groups raised in, or handled by, a function of its files. Each group: `type`, `events` and `users` (totals over the run's window), `unhandled` when the SDK said so, `raised_in` (the innermost repository frame of the reported exception) with `line`, or `raised_in: null` with `reason` (`release_unknown`, `release_unreadable`, `changed_since_release`, `library`, `no_app_frame`, ...; the frame above is never named instead), `route` and `handler` from the sample event, `release` (the sample's commit, 12 characters), `on_stack` (up to 3 other repository functions on the sample stack, `on_stack_more` past 3), `tests` with `tests_basis` (the tests that ran the function it was raised in, else its nearest by call graph), and `workload` when several runs are listed.
- `note`: how to set the release when a listed group placed no frame for want of one.
- With `include=["errors", "suspects"]`, each listed group adds `suspects`: changes merged before it was first seen, ranked on the files of its stack, with suspects' own `note`. A ranking of changes to read, never a claim that one caused it.

Counts of different windows are listed side by side, never summed, and a route's `error_count` from a route latency window is never added to them. No message, user, request or URL is stored, so none is served.

---

## `get_dead_code`

| Field | Meaning |
|-------|---------|
| `headline` | What is shown, of how many match, and how many were withheld and of which kind |
| `coverage` | When the tiers list every match: the languages the kinds were judged for, and what no pass judges (methods and fields, constants outside TS/JS, other private symbols while withheld). Absent when a tier is cut by `limit` |
| `tiers` | `high` (0.7+), `medium` (0.4 to 0.7), `low`, 10 per tier by default: path, symbol, kind, confidence, reason, lines, `safe_to_delete`, `last_commit_at`, owner, stable `id`; an empty tier has no `description` |
| `finding` | With `finding_id`, at any triage status: the listed fields plus `status`, triage `note`, `repository`, `symbol_kind`, `start_line`, `end_line`, `commit_count_90d`, `age_days` (the file's age), `last_meaningful_change`, and `ran` (the run that saw the code run, only on a finding stored runtime evidence contradicts) |
| `summary` | Totals over all open findings in production code; `filtered_findings`, `filters` (non-default), `scope` |
| `summary.outside_production` | Open findings outside production code (docs examples, samples, tests, tooling), counted by `code_origin`, not listed |
| `summary.withheld_types` | Provisional types; ask with `kind=` to see them, marked unverified |
| `summary.gated` | Gated-language findings per language; `include_unverified=true` shows them |
| `summary.call_resolution_basis` | Resolved call edges and guessed share for each language whose share is 0.1 or more; absent when no language qualifies. Unbound call sites are never counted (stated in the tool description) |
| `by_directory`, `by_owner` | Rollups with `group_by` |
| `limit_note` | A `limit` over 25 was clamped |
| `error` | `directory` names no indexed file |

- No language is gated; dead code on Java, C#, C, C++, Kotlin and Swift is preview, labelled in `_meta.preview`.
- In workspace mode a finding another repo may use is never `safe_to_delete`, and a contract link to its file also lowers its confidence.
- The 0.7 and 0.4 floors are shared by the CLI, web UI and this tool. See [DEAD_CODE.md](../layers/DEAD_CODE.md).

---

## `list_repos`

| Field | Meaning |
|-------|---------|
| `workspace`, `workspace_root`, `default_repo` | Mode, root, default alias |
| `repos` | `alias`, `path` (config-relative), `absolute_path`, `is_default`; workspace adds `indexed_at`, `last_commit_at_index` |
| `hint` | How to use `repo` here |

Any of `alias`, `path`, `absolute_path` passes unchanged as `repo`. Single-repo mode: `workspace: false`, `workspace_root: null`, `default_repo: "default"`.

---

## Workspace tools

### `get_blast_radius`

Impacted services with `score` (0 to 1 relative path weight, uncalibrated), `distance` (hops), `structural` (real dependency vs co-change only) and edge kinds; `impact_score_semantics`, `impacted_repos`, `structural_count`, `behavioral_count`, `total_impacted`, unresolved targets. `symbol_targets[].consumers[]` names consuming symbols per contract link, with `strategy` and `origin`, each with a `get_change_risk`-shaped `tests` block. `evidence` is the graph's evidence state.

### `get_architecture`

`score` (1 to 10; higher is lower coupling, smaller core), `architecture_type` (`core-periphery`, `hierarchical`), `propagation_cost_pct` (share of other services the average service reaches), `core_size`, `core_ratio`, `core_members`, `cycle_count`, `cycle_count_capped` (true when the enumeration budget stopped the count, so `cycle_count` is a floor), `conformance_violations`, `role_breakdown` (Core, Shared, Control, Peripheral), `evidence`, `http_calls`, `summary`.

### Cross-repo link rows

A `package_dependency` row appears only when the dependent's imports reach the file; `granularity` is `file` when the workspace recorded which files they reach, `repository` on an overlay written before that (every file inside the package directory counts). A contract link row carries `strategy`, the rule that matched it (`exact_id`, `unique_path`, `gateway_route`, `host_only` and the rest of `LinkStrategy`), and `origin`, how the contract at the row's far end was read (`route_registration`, `client_call`, `sql_string` and the rest of `ContractOrigin`). Both are omitted on an artifact written before they were stored. `match_type` derives from `strategy`, so a `unique_path` or `gateway_route` link still reads `exact` there. Values are in [WORKSPACE_CONTRACTS.md](WORKSPACE_CONTRACTS.md).

`graph_evidence` is `{state, reason}`, present only when the state is `partial` or `insufficient`; `reason` lists the evidence reason codes (`isolated_services`, `repos_without_contracts` and the rest of `graph_evidence`). `http_calls` counts HTTP calls `read`, `not_linked` and `in_service`, workspace wide on `get_architecture` (which adds `linked`) and for the changed repo on `get_risk` and `get_change_risk`; calls served inside their own service are counted apart, never as not linked. The counts are separate figures, not a partition of `read`.

### `get_conformance`

`violations` (`source`, `target`, `rule_source` / `rule_target`, `edge_kind`), `cycles` (`nodes`, `length`), `violation_count`, `cycle_count`, `total_cycles`, `total_capped` (true when `total_cycles` is "at least"), `rules_evaluated`. A report that never ran says so, not zero counts.

### `get_dependency_path`

The path, or else nearest common ancestors, shared neighbours, community analysis and bridge suggestions.

### `get_execution_flows`

Scored entry points, each with a breadth-first call trace and whether it crosses community boundaries.

### `generate_refactoring_code`

`suggestion_id`, `plan`, generated code and unified diff; or `generation: {available: false, reason: "disabled"}`; or `error: "no_provider"`.

### `set_finding_status`

The new status and its timestamp.
