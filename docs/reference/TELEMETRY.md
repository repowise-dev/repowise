# Telemetry

Repowise collects anonymous usage telemetry to help us decide what to build
and fix. Events carry a random install id and fixed labels: which command,
MCP tool or web view ran, which client ran it, how it went, and coarse
environment facts. There are no usernames, no IP addresses, no file paths, no
repository names and no source content anywhere in what we send.

Telemetry is **on by default** (anonymous, opt-out). Any one of four switches
turns it off: `repowise telemetry disable`, `REPOWISE_TELEMETRY_DISABLED=1`,
`DO_NOT_TRACK=1` or `REPOWISE_OFFLINE=1` ([details](#how-to-opt-out)).

This page documents exactly what is collected, what is never collected, how to
verify it yourself, and how to turn it off.

## Why we collect it

A tiny amount of anonymous data answers questions we otherwise have to guess at:

- Which commands do people actually run? (where to invest)
- Which CLI versions and Python versions are in use? (what we can drop support for)
- What share of runs fail, and on which command? (where the bugs are)
- Which OSes matter? (what to test on)
- Which MCP tools do coding agents reach for, and how often do answers come
  back stale? (where the retrieval work pays off)

That is the whole purpose. We do not sell it, and we do not use it to identify
anyone.

## What is collected

Every event, whatever its type, carries the same anonymous envelope:

| Field | Example | Purpose |
|---|---|---|
| `event` | `command_run` / `mcp_tool_call` / `view_opened` / `update_notice_shown` | Event type |
| `anon_id` | `194639…d48a` | Random per-install id (see below) |
| `session_id` | `e2ecb2…1158` | Random per-process id, groups one run |
| `cli_version` | `0.62.0` | Version adoption |
| `os` | `darwin` / `linux` / `windows` | Platform priorities |
| `arch` | `arm64` / `x86_64` | Architecture priorities |
| `python_version` | `3.12` | **major.minor only** |
| `is_ci` | `true` / `false` | Separate automation from humans |

Every event's `properties.client` names the host that ran repowise, as one
fixed label: `vscode_ext`, `claude_code`, `codex`, `cursor`, `vscode`, `ci` or
`terminal`. `vscode_ext` marks a run the VS Code extension started: it sets
`REPOWISE_CLIENT=vscode_ext`, and only a known label in that variable counts.
Otherwise the label comes from which host-specific environment variables are
set (never their values), from a hook's `--client` flag, or for an MCP tool call from the name
the client announces when it connects, which can also name another supported
agent such as `opencode` (`unknown` when nothing matches).

### `command_run` - once per CLI invocation

| Field | Example | Purpose |
|---|---|---|
| `properties.command` | `init`, `update`, `health` | Which command ran |
| `properties.subcommand` | `decision.add`, `telemetry.status` | A known subcommand name only |
| `properties.flags` | `["--resume", "--provider"]` | Option **names only**, never values, and only names the command declares; nothing after a bare `--` (the command `perf measure` or `perf profile` runs) |
| `properties.status` | `ok` / `error` / `usage_error` / `interrupted` / `degraded` / `check_failed` | Success, failure, a mis-invocation (bad/unknown flag), user-cancelled (Ctrl-C), finished with gaps (`init` exit 2), or a check failed (`doctor` exit 1, a `perf measure` Slower or Behaviour changed verdict, a `perf check` regression) |
| `properties.error_type` | `LLMProviderError` | Exception **class name only** |
| `properties.duration_ms` | `71840` | Performance in the wild |
| `properties.failure_reason` | `no_sync_base` | A fixed reason code for a known failure, never the message |
| `properties.update_notice_shown` | `true` | The run printed the "newer release available" line (`serve`, `update`, `doctor`) |

`failure_reason` codes include `store_open_failed`, `db_url_unreachable`,
`workspace_default_failed` and `missing_dependency` for `mcp`, and `no_index`, `no_sync_base`,
`no_provider_configured` and `embed_failed` for `update`. A refused or missing
option reports `invalid_<option>` or `missing_<option>`, named by the option as
the command declares it (`invalid_runs`, `missing_workload`, `missing_class`),
never by what was typed; an unknown option reports no reason. A refusal that
prints a JSON `error` code reports that code (`no_index`, `invalid_evidence`,
`ci_file_exists`). `evidence add` and `perf profile` report why nothing was
stored (`nothing_matched`, `mostly_unmapped`, `max_workloads`) and `perf
profile` why nothing ran (`profiler_missing`, `not_a_checkout`, `timed_out`,
`baseline_failed`, among others). A `perf` verdict reports `slower`,
`behaviour_changed` or `regressed` with `status: check_failed`. An `mcp` run also
reports `served_no_index` (`true` when it serves a directory with no index),
and an `update` that defers to one already running reports `outcome: deferred`.

`init` exiting 2 reports `gap_kinds`, the fixed labels of what it left undone
(`pages_failed`, `embed_failed`, `cost_unconfirmed`, `docs_failed`,
`index_warnings`, `repos_failed`, `other`). With `index_warnings` it also
reports `warning_kinds`, the fixed labels of the indexing steps that warned
(`git`, `git_partial_clone`, `parse_skipped`, `grammar_missing`,
`grammar_queries`, `graph_resolve`, `graph_step`, `graph_frameworks`,
`manifests`, `api_contracts`, `flows`, `dead_code`, `doc_drift`, `coverage`, `health`, `decisions`,
`checkpoint`, `other`). An `init` refused because an update holds the repo
reports `failure_reason: update_running`. A `distill` whose wrapped command
exits non-zero reports `status: ok` with `child_exit_nonzero: true`. Any
command whose output reader closed early (`repowise status | head`) reports
`status: ok` with `pipe_closed: true`.

`coverage add` reports how the ingest ended as `outcome`. Coverage was stored
for `ingested` and `partial` (a fragment kept with `--allow-partial`). Nothing
was stored for `no_report` (none found), `no_index`, `mostly_unmapped` (more
than half of the report, or all of it, did not map to the repo tree),
`misaligned`, `unreadable` and `unmapped` (no file mapped). `strict_unmapped`
is a `--strict` failure, after any coverage that mapped was stored. It also
reports `files_matched_bucket`, a range of the indexed files the reports
mapped to, never the files themselves.

For `init` and `update`, a few coarse **buckets and enums** describe the shape
of the run so we can see the size of repos people index and whether docs
generation is used. Never exact counts, never repo or file names:

| Field | Example | Purpose |
|---|---|---|
| `properties.file_count_bucket` | `500-999` | Repo size distribution (a range, not a count) |
| `properties.top_language` | `python` | Which languages to prioritise |
| `properties.docs_mode` | `none` / `deterministic` / `llm` | How the wiki was produced: not at all, from templates, or by a model. Sent as `true` / `false` by versions before template wikis existed |
| `properties.provider` / `properties.model` | `anthropic` / `claude-opus` | Which models generate docs |
| `properties.embedder` | `openai` | Which embedders are in use |
| `properties.pages_bucket` | `100-499` | Docs volume (a range) |
| `properties.symbol_count_bucket` / `properties.deterministic_pages_bucket` | `1k-5k` | Symbols indexed and template-written pages (`init`, ranges) |
| `properties.changed_files_bucket` | `1-9` | Files an `update` processed (a range) |
| `properties.outcome` / `properties.index_only` / `properties.run_mode` | `success` / `true` / `fast` | How the run ended, whether it skipped docs, and which run mode `init` used (`fast` or `standard`) |
| `properties.interactive` / `properties.instruction_source` | `false` / `setup_doc` | Whether `init` ran with prompts, and which setup instructions started it (a fixed label, else `other`) |

A few other commands add fixed labels, booleans or ranges of their own:

| Field | Sent by | Meaning |
|---|---|---|
| `properties.outcome`, `properties.refusal_reason`, `properties.pages_written_bucket`, `properties.provider`, `properties.provider_kind` | `generate` | How the run ended (`generated`, `partial`, `failed`, `dry_run`, `refused`), why it refused (`declined`, `no_documentation`, `nothing_selected`), a range of pages written, the provider name and how it runs |
| `properties.outcome` | `publish` | How the publish ended, a fixed label |
| `properties.transport`, `properties.transport_outcome` | `mcp` | The MCP transport (`stdio`, `streamable-http`, `sse`) and how the session ended |
| `properties.link_anon_status`, `properties.already_signed_in` | `login` | The HTTP status of the install-id link (see below) and whether a session already existed |
| `properties.client` | Codex and Cursor hooks (`augment`) | The same `client` field as above, set to `codex` or `cursor` from the hook's `--client` flag instead of the environment |
| `properties.subscription_cli_detected` | commands that check for signed-in agent CLIs, such as `init` | Whether a signed-in agent CLI was found, a boolean |
| `properties.hint_shown` | any command | The fixed id of a one-line hint the command printed |
| `properties.error_leaves`, `properties.error_leaf_count` | any command that crashes | Exception class names when several failures ended the run together, and how many |

### `mcp_tool_call` - once per MCP tool call

Emitted by the MCP server (`repowise mcp` / `repowise serve`) so we can see
which tools coding agents actually use and how often answers come back stale or
degraded. Only the tool name, coarse enums/booleans, and the size of the
response, **never the question, query, results, paths, or repo/symbol names**:

| Field | Example | Purpose |
|---|---|---|
| `properties.tool` | `get_answer`, `search_codebase` | Which tool was called |
| `properties.status` | `ok` / `error` | Tool error rate |
| `properties.error_reason` | `not_found` / `invalid_args` / `no_index` / `index_behind` / `server_stale` / `internal` / `git_unavailable` / `no_repository` / `timeout` / `no_provider` / `other` | Why an `error` call failed, a fixed code |
| `properties.duration_ms` | `820` | Tool latency in the wild |
| `properties.confidence` | `high` / `medium` / `low` | Answer confidence distribution |
| `properties.retrieval_quality` | `high` / `partial` / `weak` | Retrieval quality distribution; sent only when the call asked for `include=["diagnostics"]` |
| `properties.results_bucket` | `1-3`, `4-10` | Result count for searches (a range) |
| `properties.index_behind` | `true` / `false` | How often served content is stale: HEAD moved to a different tree since the last sync. Not sent on a call from another checkout |
| `properties.checkout_borrowed` | `true` | The call came from a git worktree reading the main checkout's index, so its staleness is not lag `repowise update` would clear |
| `properties.embedder_degraded` | `true` / `false` | How often search runs on mock vectors |
| `properties.grounding` | `symbol_body` / `extracted` | What a confident answer rests on |
| `properties.degraded` | `no-llm-provider` / `synthesis-failed` | Why an answer carries no synthesised prose |
| `properties.grade_reason` | `dominant` / `not_dominant` / `admitted_gap` / `hedge_unserved` / `weak_retrieval` | What set a `get_answer` confidence, a fixed code: where the grade started, or the check that lowered it. Sent only when the call graded the answer, not on a cached reply |
| `properties.semantic_search` | `true` / `false` | Whether retrieval had a vector leg |
| `properties.response_chars` | `10979` | Serialised size of the response, a count only |
| `properties.response_tokens` | `2744` | The same size as the budget's token estimate |
| `properties.include` | `["callers", "skeleton"]` | Which `include` blocks the call asked for, by the tool's own block names; any other value is sent as `other` |
| `properties.error_source` | `tool` / `exception` | Where an `error` call's reason came from: the tool's own error payload, or an exception the server caught |
| `properties.cold_start` | `true` / `false` | Whether this was the first tool call since the MCP server started, so start-up cost can be told apart |
| `properties.index_mode` | `none` / `template` / `model` / `mixed` | Who wrote the served index's pages; absent when the server has no index to read |
| `properties.provider_kind` | `none` / `subscription_cli` / `local` / `api_key` / `mock` / `other` | How the model that synthesised the answer runs (an agent CLI login, a local model, a hosted API key); never the provider or model name |
| `properties.empty_result` | `true` / `false` | Whether the call found nothing; sent only by `search_codebase`, `get_context`, `get_answer` and `get_why`, and not on an `error` call |
| `properties.<stage>_ms` | `retrieve_ms`: `310` | Time spent in one stage of the call. The stages are `retrieve` and `synthesize` (`get_answer`), and `score`, `health_delta`, `impacted_tests`, `patch_coverage`, `prior_fixes`, `measured`, `cross_repo`, `in_repo_contracts` and `branch_overlap` (`get_change_risk`) |

Example `command_run` payload:

```json
{
  "event": "command_run",
  "anon_id": "194639251e854669ae2f56081620d48a",
  "session_id": "e2ecb2aeb4df422883c5af451f2b1158",
  "cli_version": "0.62.0",
  "os": "darwin",
  "arch": "arm64",
  "python_version": "3.12",
  "is_ci": false,
  "properties": {
    "command": "init",
    "subcommand": null,
    "flags": ["--resume"],
    "status": "ok",
    "error_type": null,
    "duration_ms": 71840
  }
}
```

### `view_opened` - once per web view opened

Emitted by the local server when the web UI opens one of its navigation views,
so we can see which views people use. The browser sends only the view's fixed
id to its own server, which refuses any id not on the list and records the
event through the same opt-out as every other event. **Never the repo, the
page path, or anything shown on the page**:

| Field | Example | Purpose |
|---|---|---|
| `properties.view` | `repo.codeHealth` / `workspace.contracts` / `global.dashboard` | Which view was opened: `global.` (`dashboard`, `settings`), `workspace.` (`overview`, `systemMap`, `conformance`, `contracts`, `coChanges`, `estateReport`, `setup`) or `repo.` (`overview`, `chat`, `review`, `docs`, `architecture`, `knowledgeGraph`, `files`, `codeHealth`, `refactoring`, `tests`, `security`, `contributors`, `commits`, `decisions`, `stats`, `usageAndSavings`, `settings`) |

Moving between pages inside one view (two files under Files), or to the same
view in another repo, sends nothing new.

### `update_notice_shown` - once per newer release shown

Emitted when the MCP server names a newer release to the agent, or when the web
UI shows its upgrade banner, so we can tell whether the notice leads to
upgrades. The CLI reports the same thing as `update_notice_shown` on
`command_run`.

| Field | Example | Purpose |
|---|---|---|
| `properties.surface` | `mcp` / `web` | Where the notice was shown |

## What is **never** collected

- Source code or file contents
- File paths or directory names
- Repository names, package names, symbol/function names
- Generated documentation text
- Flag **values** (only the flag name is recorded)
- Environment variable values
- API keys or credentials
- Error messages or stack traces (only the exception class name)
- IP addresses (the server does not record the request source)
- Usernames, hostnames, email, or anything personally identifiable

## How the anonymous id works

`anon_id` is a random UUID generated once and stored in
`~/.repowise/platform.json`. It is **not** derived from your hostname,
username, or any machine identifier, so it cannot be reversed to a person. It
lets us count distinct installs. Delete the file and a new, unrelated id is
generated; nothing links the two.

If you sign in with `repowise login`, the CLI sends this `anon_id` to your
repowise.dev account once, which links that install's events to the account.
Nothing is linked unless you sign in.

## When events are sent

A command never waits on the network to record an event. It appends the
envelope to `~/.repowise/telemetry-spool.jsonl` and, on exit, starts a small
detached process that sends what is queued and removes the file. So the send
costs you nothing in command time, and you can read the queued file to see
exactly what is about to leave your machine.

Nothing is queued or sent while a test runner is driving repowise
(`PYTEST_CURRENT_TEST` or `PYTEST_VERSION` is set, or pytest is loaded).

If the send fails the queued events are discarded, not retried. Disabling
telemetry also discards anything still queued, so a disable is never followed
by one last batch.

## Verify it yourself

Run any command with `REPOWISE_TELEMETRY_DEBUG=1` to print the exact payload to
stderr **without sending anything**:

```bash
REPOWISE_TELEMETRY_DEBUG=1 repowise status
```

## How to opt out

Any one of these disables all telemetry:

```bash
repowise telemetry disable        # persisted to ~/.repowise/platform.json
export REPOWISE_TELEMETRY_DISABLED=1
export DO_NOT_TRACK=1             # the cross-tool standard (https://consoledonottrack.com); also skips the PyPI release check
export REPOWISE_OFFLINE=1         # also skips the PyPI release check and agent-CLI login probes
```

Check the current state anytime:

```bash
repowise telemetry status
```

Re-enable with `repowise telemetry enable`.

## Data retention

Raw events, and any per-install data derived from them (such as a daily
rollup keyed by `anon_id`), are deleted after 90 days. After that, only
anonymous aggregate counts are kept: event counts per day, tool, client and
version, and weekly counts of how many installs from each start week are still
active. These carry no `anon_id` or other per-install key. Only aggregate
figures (for example "X% of runs are on Windows") are used or shared.
