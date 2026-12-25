# Telemetry

This page lists exactly what Repowise's anonymous usage telemetry sends, what
it never sends, how to see the payload yourself, and how to turn it off.

Events carry a random install id and fixed labels: which command, MCP tool or
web view ran, which client ran it, how it went, and coarse environment facts.
There are no usernames, no IP addresses, no file paths, no repository names and
no source content anywhere in what we send.

Telemetry is **on by default** (anonymous, opt-out). Any one of four switches
turns it off: `repowise telemetry disable`, `REPOWISE_TELEMETRY_DISABLED=1`,
`DO_NOT_TRACK=1` or `REPOWISE_OFFLINE=1` ([details](#how-to-opt-out)).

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
export REPOWISE_OFFLINE=1         # blocks every network call repowise makes on its own (see CONFIG.md)
```

Check the current state anytime:

```bash
repowise telemetry status
```

Re-enable with `repowise telemetry enable`.

## What is collected

Every event, whatever its type, carries the same anonymous envelope:

| Field | Example | Purpose |
|---|---|---|
| `event` | `command_run` / `mcp_tool_call` / `view_opened` / `update_notice_shown` / `plugin_added` / `source_synced` / `provider_configured` | Event type |
| `anon_id` | `194639…d48a` | Random per-install id ([how it works](#how-the-anonymous-id-works)) |
| `session_id` | `e2ecb2…1158` | Random per-process id, groups one run |
| `cli_version` | `0.62.0` | Version adoption |
| `os` | `darwin` / `linux` / `windows` | Platform priorities |
| `arch` | `arm64` / `x86_64` | Architecture priorities |
| `python_version` | `3.12` | **major.minor only** |
| `is_ci` | `true` / `false` | Separate automation from humans |

Every event's `properties.client` names the host that ran repowise, as one
fixed label: `vscode_ext`, `claude_code`, `codex`, `cursor`, `vscode`, `ci`,
`terminal`, another supported agent such as `opencode`, or `unknown`. It comes
from `REPOWISE_CLIENT` (the VS Code extension sets `vscode_ext`), from which
host-specific environment variables are set (never their values), from a
hook's `--client` flag, or from the name an MCP client announces when it
connects.

### `command_run` - once per CLI invocation

| Field | Example | Purpose |
|---|---|---|
| `properties.command` | `init`, `update`, `health` | Which command ran |
| `properties.subcommand` | `decision.add`, `telemetry.status` | A known subcommand name only |
| `properties.flags` | `["--resume", "--provider"]` | Option **names only**, never values, and only names the command declares; nothing after a bare `--` (the command `perf measure` or `perf profile` runs) |
| `properties.status` | `ok` / `error` / `usage_error` / `interrupted` / `degraded` / `check_failed` | Success, failure, a bad or unknown flag, cancelled with Ctrl-C, finished with gaps (`init` exit 2), or a check or gate failed (`doctor`, `perf`, `workspace check`, `risk`, `doc-drift --check`, `security check`, `coverage check`) |
| `properties.error_type` | `LLMProviderError` | Exception **class name only** |
| `properties.duration_ms` | `71840` | Performance in the wild |
| `properties.failure_reason` | `no_sync_base` | A fixed reason code for a known failure, never the message. The codes are listed [at the end of this page](#failure_reason-codes) |
| `properties.update_notice_shown` | `true` | The run showed the "newer release available" line (`serve`, `update`, `doctor`, `next`) |

`failure_reason` is set only when a failure ends the run, and only to a code
from [this table](#failure_reason-codes). A code means the same condition in
every command and in the MCP `error_reason`. A refused or missing option reports `invalid_<option>`
or `missing_<option>`, named by the option as the command declares it
(`invalid_runs`, `missing_workload`), never by what was typed. A decision
command that refuses an id reports `<verb>_refused` (`merge_refused`).

An `mcp` run also reports `served_no_index` (`true` when it serves a directory
with no index), and an `update` that defers to one already running reports
`outcome: deferred`.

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
| `properties.docs_mode` | `none` / `deterministic` / `llm` | How the wiki was produced: not at all, from templates, or by a model |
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
| `properties.page_failure_kind` | `generate` ending `all_pages_failed` | The most common provider failure among the failed pages: `auth`, `rate_limit`, `unreachable`, `model_not_found`, `not_found`, else `other` |
| `properties.embed_error_type` | `update` ending `embed_failed` | The class name of the exception that failed the embed |
| `properties.transport`, `properties.transport_outcome` | `mcp` | The MCP transport (`stdio`, `streamable-http`, `sse`) and how the session ended |
| `properties.link_anon_status`, `properties.already_signed_in` | `login` | The HTTP status of the install-id link (see below) and whether a session already existed |
| `properties.client` | Codex and Cursor hooks (`augment`) | The same `client` field as above, set to `codex` or `cursor` from the hook's `--client` flag instead of the environment |
| `properties.subscription_cli_detected` | commands that check for signed-in agent CLIs, such as `init` | Whether a signed-in agent CLI was found, a boolean |
| `properties.hint_shown` | any command | The fixed id of a one-line hint the command printed |
| `properties.error_leaves`, `properties.error_leaf_count` | any command that crashes | Exception class names when several failures ended the run together, and how many |
| `properties.missing_module` | any command a failed import ends | The top-level module the import named, from a fixed list: Repowise's own dependencies (`mcp`, `numpy`) and the standard-library modules a broken Python can lack (`_sqlite3`). A grammar package reads as `tree_sitter_grammar`, anything else as `other` |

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

### `mcp_tool_call` - once per MCP tool call

Sent by the MCP server (`repowise mcp` / `repowise serve`). Only the tool name,
fixed labels, booleans and the size of the response, **never the question,
query, results, paths, or repo/symbol names**:

| Field | Example | Purpose |
|---|---|---|
| `properties.tool` | `get_answer`, `search_codebase` | Which tool was called |
| `properties.status` | `ok` / `error` | Tool error rate |
| `properties.error_reason` | `not_found` / `invalid_args` / `no_index` / `index_behind` / `server_stale` / `internal` / `git_unavailable` / `no_repository` / `timeout` / `no_provider` / `other` | Why an `error` call failed, a fixed code |
| `properties.duration_ms` | `820` | Tool latency in the wild |
| `properties.confidence` | `high` / `medium` / `low` | Answer confidence distribution |
| `properties.retrieval_quality` | `high` / `partial` / `weak` | Retrieval quality distribution; sent only when the call asked for `include=["diagnostics"]` |
| `properties.results_bucket` | `1-3`, `4-10` | Result count for searches (a range) |
| `properties.index_behind` | `true` / `false` | Whether HEAD moved to a different tree since the last sync. Not sent on a call from another checkout |
| `properties.checkout_borrowed` | `true` | The call came from a git worktree reading the main checkout's index |
| `properties.embedder_degraded` | `true` / `false` | How often search runs on mock vectors |
| `properties.grounding` | `symbol_body` / `extracted` | What a confident answer rests on |
| `properties.degraded` | `no-llm-provider` / `synthesis-failed` | Why an answer carries no synthesised prose |
| `properties.grade_reason` | `not_dominant` | What set a `get_answer` confidence, one of [these codes](#grade_reason-codes). Not sent on a cached reply |
| `properties.synthesis_failure` | `timeout` / `key_rejected` / `rate_limited` / `error` / `empty` | Why `get_answer`'s model call gave no answer: the time budget ran out, the provider refused the key, it was rate limited, it failed in another way, or it returned no text. Sent only with `grade_reason` `synthesis_failed` |
| `properties.semantic_search` | `true` / `false` | Whether retrieval had a vector leg |
| `properties.response_chars` | `10979` | Serialised size of the response, a count only |
| `properties.response_tokens` | `2744` | The same size as the budget's token estimate |
| `properties.include` | `["callers", "skeleton"]` | Which `include` blocks the call asked for, by the tool's own block names; any other value is sent as `other` |
| `properties.error_source` | `tool` / `exception` | Where an `error` call's reason came from: the tool's own error payload, or an exception the server caught |
| `properties.cold_start` | `true` / `false` | Whether this was the first tool call since the MCP server started, so start-up cost can be told apart |
| `properties.index_mode` | `none` / `template` / `model` / `mixed` | Who wrote the served index's pages; absent when the server has no index to read |
| `properties.provider_kind` | `none` / `subscription_cli` / `local` / `api_key` / `mock` / `other` | How the model that synthesised the answer runs (an agent CLI login, a local model, a hosted API key); never the provider or model name |
| `properties.why_mode` | `health` / `path` / `query` / `workspace` | Which kind of `get_why` call it was: the dashboard, a path, a question, or every repository. Sent only by `get_why`, not for an `id` lookup |
| `properties.why_results_bucket` | `0` / `1-2` / `3+` | How many decision rows a `get_why` answer served (in force, background and withdrawn), as a range. Not sent for the dashboard |
| `properties.why_in_force_bucket` | `0` / `1-9` / `10+` | How many decisions are in force in the repository, as a range. Never which ones. Not sent with `repo="all"` |
| `properties.empty_result` | `true` / `false` | Whether the call found nothing; sent only by `search_codebase`, `get_context`, `get_answer` and `get_why`, and not on an `error` call |
| `properties.<stage>_ms` | `retrieve_ms`: `310` | Time spent in one stage of the call. The stages are `retrieve` and `synthesize` (`get_answer`), and `score`, `health_delta`, `impacted_tests`, `patch_coverage`, `prior_fixes`, `measured`, `cross_repo`, `in_repo_contracts` and `branch_overlap` (`get_change_risk`) |

### `view_opened` - once per web view opened

Sent by the local server when the web UI opens one of its navigation views. The
browser sends only the view's fixed id to its own server, which refuses any id
not on the list and honours the same opt-out. **Never the repo, the page path,
or anything shown on the page**:

| Field | Example | Purpose |
|---|---|---|
| `properties.view` | `repo.codeHealth` / `workspace.contracts` / `global.dashboard` | Which view was opened: `global.` (`dashboard`, `settings`), `workspace.` (`overview`, `systemMap`, `conformance`, `contracts`, `coChanges`, `workspaceReport`, `setup`) or `repo.` (`overview`, `chat`, `review`, `docs`, `architecture`, `knowledgeGraph`, `files`, `codeHealth`, `refactoring`, `production`, `tests`, `security`, `contributors`, `commits`, `decisions`, `stats`, `usageAndSavings`, `settings`, `setup`, `plugins`). The settings tabs Setup and Plugins report their own view; every other settings tab reports `settings` |

Moving between pages inside one view (two files under Files), or to the same
view in another repo, sends nothing new.

### `update_notice_shown` - each time a newer release is named

Sent when the MCP server names a newer release to the agent (once per server
process for each newer release, so a client that restarts its server sends it
again), the Claude Code SessionStart hook shows it to you, or the web UI shows
its upgrade banner. The CLI reports the same thing as
`update_notice_shown` on `command_run`.

| Field | Example | Purpose |
|---|---|---|
| `properties.surface` | `mcp` / `session_start` / `web` | Where the notice was shown |

### `plugin_added`, `source_synced`, `provider_configured` - setup steps

Sent when a plugin, source or provider setup step ends. Every field is a fixed
label, and a plugin, source or provider outside Repowise's own catalog is sent
as `other`. **Never a path, a token, a setting's value, a repository or
organization name**:

| Event | Field | Example | Meaning |
|---|---|---|---|
| `plugin_added` | `properties.plugin` | `sentry` / `postgres` / `other` | Which first-party plugin `repowise plugins add` installed or tried to |
| `plugin_added` | `properties.status` | `installed` / `failed` / `declined` | How the install ended, once per run (`declined` means you said no at the prompt). A printed plan or an already installed plugin sends nothing |
| `source_synced` | `properties.source` | `sentry` / `forge` / `other` | Which first-party source `repowise sources sync` ran, once per source |
| `source_synced` | `properties.status` | `stored` / `refused` / `unavailable` / `failed` / `not_configured` / `not_due` / `busy` | How that source's sync ended |
| `provider_configured` | `properties.provider` | `anthropic` / `ollama` / `other` | Which built-in provider was stored for the repo |
| `provider_configured` | `properties.provider_kind` | `api_key` / `local` / `subscription_cli` | How that provider runs |
| `provider_configured` | `properties.surface` | `config` / `init` | Where it was stored: `repowise config set provider`, or `init`'s provider choice |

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
envelope to `~/.repowise/telemetry-spool.jsonl` and, on exit, a small detached
process sends what is queued and removes the file. Read that file to see
exactly what is about to leave your machine.

Nothing is queued or sent while a test runner is driving repowise
(`PYTEST_CURRENT_TEST` or `PYTEST_VERSION` is set, or pytest is loaded).

If the send fails the queued events are discarded, not retried. Disabling
telemetry also discards anything still queued, so a disable is never followed
by one last batch.

## Data retention

Raw events, and any per-install data derived from them (such as a daily
rollup keyed by `anon_id`), are deleted after 90 days. After that, only
anonymous aggregate counts are kept: event counts per day, tool, client and
version, and weekly counts of how many installs from each start week are still
active. These carry no `anon_id` or other per-install key. Only aggregate
figures (for example "X% of runs are on Windows") are used or shared.

## Appendix: reason codes

### `failure_reason` codes

Sent on `command_run` when a failure ends the run.

| Code | Meaning |
|---|---|
| `no_index` | No Repowise index here yet. |
| `no_provider` | The step needs an LLM provider and none is configured. |
| `git_unavailable` | git is missing or the folder is not a git checkout. |
| `invalid_args` | The arguments given cannot be used together or are malformed. |
| `index_behind` | The index is older than the code it is asked about. |
| `not_found` | The thing named (a ref, an id) does not exist here. |
| `internal` | The tool failed unexpectedly while answering. |
| `no_repository` | The path the tool serves is not inside a git repository. |
| `timeout` | A bounded git read ran out of time. |
| `server_stale` | The installed package changed while running or is half-installed. |
| `tool_error` | The tool answered with an error and noted no reason for it. |
| `stale_index` | The index is too far behind the checkout to answer. |
| `store_unreadable` | The index store exists but could not be read. |
| `index_unreadable` | The index could not be read for this question. |
| `store_open_failed` | The index store could not be created or opened. |
| `db_url_unreachable` | The database REPOWISE_DB_URL names is unreachable. |
| `workspace_default_failed` | The workspace's default repo store could not open. |
| `missing_dependency` | A module the command needs is missing from the install. |
| `home_folder` | The path is the home folder, which cannot hold an index. |
| `invalid_path` | The path given does not exist or is not a folder. |
| `no_source_files` | The folder has no source files to index. |
| `unlistable_folder` | A folder the index covers could not be listed, so the run stopped. |
| `not_a_git_repository` | The folder is not a git repository. |
| `no_provider_configured` | No LLM provider is configured for a step that needs one. |
| `provider_extra_missing` | The provider's Python package is not installed. |
| `provider_setup_failed` | The provider could not be built from its settings. |
| `provider_validation_failed` | The provider refused the key or model. |
| `invalid_reasoning` | The reasoning mode named is not a known one. |
| `unsupported_reasoning` | The provider does not support the reasoning mode named. |
| `no_embedder` | No embedder is configured or detectable. |
| `embedder_unavailable` | The embedder named could not start (key or package missing). |
| `embedder_failed` | The embedder failed on consecutive batches, so the run stopped. |
| `embed_failed` | Embedding failed for every item, so nothing was stored. |
| `embedder_cannot_refresh` | The index needs an embedder to refresh and this run has none. |
| `mock_would_replace_store` | Test vectors would replace a store a real embedder built. |
| `no_real_embedder` | The step needs a real embedder, not the mock. |
| `no_vector_store` | The step needs a vector store and there is none. |
| `cost_gate_no_tty` | The run would spend money and there is no terminal to confirm. |
| `wiki_overwrite_unconfirmed` | Replacing model-written pages needs --yes. |
| `seed_from_is_target` | --seed-from names the folder being indexed. |
| `no_sync_base` | update has no recorded commit to update from. |
| `missing_sync_base` | The recorded commit to update from is gone from git. |
| `prune_held` | A refused deleted-file prune holds the sync pointers until it is reconciled. |
| `git_diff_failed` | git could not diff the recorded commit against HEAD. |
| `full_needs_one_repo` | --full runs on one repo, not a workspace. |
| `full_catch_up_json_progress` | --progress json is not supported by this --full run. |
| `defer_docs_needs_index_only` | --defer-docs needs an index-only repo. |
| `defer_docs_needs_one_repo` | --defer-docs runs on one repo, not a workspace. |
| `refresh_git_conflicts_with_full` | --refresh-git and --full cannot be combined. |
| `refresh_git_needs_deferred_index` | --refresh-git needs an index whose git pass was deferred. |
| `refresh_git_needs_one_repo` | --refresh-git runs on one repo, not a workspace. |
| `invalid_render_budget` | --render-budget takes a positive count and not --full or --defer-docs. |
| `render_budget_needs_one_repo` | --render-budget runs on one repo, not a workspace. |
| `render_budget_needs_template_wiki` | --render-budget needs a deterministic wiki without --defer-docs. |
| `update_running` | An update is running on this repo and holds its write lock. |
| `decision_vectors_unsettled` | An interrupted decision rekey could not be settled, so the command stopped before its own writes. |
| `prompt_no_tty` | A question needs an answer and there is no terminal to give it. |
| `structural_page` | --page names a page built from code, which generate does not write. |
| `all_pages_failed` | Every page generate planned failed, so none was written. |
| `source_not_configured` | The source named by --source lacks a setting it needs. |
| `source_refused` | The source's far side refused a value its settings hold. |
| `source_unavailable` | The source's far side could not be reached. |
| `source_failed` | The source's sync raised an error. |
| `source_not_stored` | The source named by --source ended without storing. |
| `bad_host` | --host names an address this machine cannot bind. |
| `bind_failed` | The API server could not bind its host and port. |
| `port_in_use` | The port was taken before the API server could bind it. |
| `startup_failed` | The API server failed to start. |
| `uvicorn_missing` | uvicorn, which serve needs, is not installed. |
| `editor_config_malformed` | An editor config file does not parse. |
| `editor_config_unmergeable` | An editor config cannot take the Repowise entry safely. |
| `editor_config_unreadable` | An editor config file could not be read. |
| `unknown_setting` | No setting has the key named. |
| `config_unreadable` | A config file does not parse. |
| `env_only` | The setting can only be set through its environment variable. |
| `invalid_value` | The value is not one the setting accepts. |
| `not_a_repo_secret` | config set-secret was given a variable that is not a plugin secret or provider key. |
| `not_a_variable_name` | config set-secret was given something other than a variable name. |
| `needs_human` | The next step is a person's (typing a secret, running an install), so the command hands it over. |
| `env_tracked` | Git tracks .repowise/.env, so a secret saved there would be committed. |
| `unreadable_value` | The value holds a line break or ' #' that .repowise/.env would cut short. |
| `env_unwritable` | The .repowise/.env file could not be read or written. |
| `workspace_not_found` | No workspace at or above the folder. |
| `no_system_graph` | The workspace has no cross-repo graph yet. |
| `unknown_alias` | No repo in the workspace has the alias named. |
| `alias_exists` | A repo in the workspace already has that alias. |
| `no_default_repo` | The workspace names no default repo and no --repo was given. |
| `decision_not_found` | No decision has the id named. |
| `ambiguous_id` | The id prefix matches more than one decision, finding or dismissal. |
| `already_accepted` | The decision is already in force. |
| `acceptance_refused` | The decision lacks what acceptance requires. |
| `supersede_refused` | The successor named cannot replace the decision. |
| `decisions_refused` | More than one id was refused, for different reasons. |
| `no_decision_ids` | No decision id was named. |
| `agent_cannot_force` | --force is a person's call, so an agent cannot pass it. |
| `decision_store_busy` | The index could not be used, usually while an update runs. |
| `push_incomplete` | Some decisions were refused or not sent to repowise.dev. |
| `manifest_conflict` | decisions.yaml and the store disagree. |
| `manifest_unreadable` | decisions.yaml could not be read. |
| `no_snapshot` | No decision snapshot to push or pull. |
| `pull_failed` | Pulling decisions from repowise.dev failed. |
| `read_only` | Decisions only come down for this repo; nothing is pushed. |
| `decisions_off` | Decision capture is off for this repo. |
| `sync_off` | Decision sync is off for this repo. |
| `offline` | REPOWISE_OFFLINE is set, so nothing goes over the network. |
| `not_github` | The repo has no GitHub origin to sync with. |
| `bundle_incomplete` | A part of the offline bundle could not be staged. |
| `signed_out` | Not signed in to repowise.dev. |
| `plan_not_found` | No refactoring plan has the id named. |
| `no_refactoring_analysis` | The index has no refactoring analysis yet. |
| `no_health_analysis` | The index has no health analysis yet. |
| `policy_invalid` | The check policy file does not parse. |
| `change_unreadable` | The change named could not be read from git. |
| `no_baseline` | There is no baseline to compare against. |
| `base_not_found` | The base revision does not exist. |
| `baseline_unreadable` | The stored baseline could not be read. |
| `baseline_unwritable` | The baseline could not be written. |
| `dismissals_invalid` | security-dismissals.yaml does not parse or holds an invalid entry. |
| `dismissal_refused` | The dismissal breaks a rule: its reason, note or expiry. |
| `agent_cannot_confirm` | Confirming a dismissal is a person's call, so an agent cannot do it. |
| `diff_failed` | git could not produce the diff. |
| `git_failed` | A git command failed. |
| `internal_error` | The evaluation failed unexpectedly. |
| `index_predates_doc_drift` | The index was written before drift findings were stored. |
| `no_report` | No coverage report was found or named. |
| `report_misaligned` | Every mapped coverage file was dropped as not matching the code. |
| `strict_unmapped` | --strict: some report files did not map to the repo tree. |
| `no_per_test_map` | There is no per-test coverage map to export. |
| `unknown_seam` | No plugin seam has the name given. |
| `bad_name` | The plugin name is not a valid package name. |
| `dir_not_empty` | The target folder is not empty. |
| `write_failed` | Files could not be written. |
| `unknown_source` | No issue source has the name given. |
| `unknown_plugin` | No catalog plugin has the id given. |
| `install_failed` | The plugin install command failed, or the plugin was not found after it. |
| `ci_file_exists` | The CI file to write already exists. |
| `ci_needs_write` | --ci names a file that only --write writes. |
| `no_ci_command` | No CI command to write for this repo. |
| `invalid_checkout_root` | --checkout-root is not a folder. |
| `missing_workload` | The evidence names no workload and --workload was not given. |
| `unreadable_file` | An evidence file could not be read. |
| `missing_class` | --class was not given and the file does not imply one. |
| `invalid_class` | --class names a class the file cannot be. |
| `invalid_evidence` | The evidence file does not parse as its format. |
| `not_stored` | The evidence run stored nothing. |
| `nothing_matched` | No row in the evidence matched an indexed file. |
| `mostly_unmapped` | Most of the evidence names files the index does not have. |
| `max_workloads` | The repo already holds the most workloads it keeps. |
| `profiler_missing` | The profiler the command needs is not installed. |
| `unsupported` | The command cannot be profiled here. |
| `not_a_checkout` | The folder is not a checkout to profile in. |
| `timed_out` | The profiled command ran past its time limit. |
| `duration_refused` | The profile duration given is out of range. |
| `slower` | perf measure found the change slower (a verdict, check_failed). |
| `behaviour_changed` | The check fails on head, so there is no speed verdict. |
| `regressed` | perf check found a regression (a verdict, check_failed). |
| `baseline_failed` | The baseline run failed, so there is nothing to compare. |
| `usage` | The perf options given cannot be used together. |
| `unrenderable_command` | The command to time cannot be written out to run again. |
| `command_failed` | The timed command failed. |
| `command_mismatch` | The baseline timed a different command. |
| `check_failed` | The check command fails on the base, so nothing was timed. |
| `check_flaky` | The check command failed, then passed on a second run. |
| `check_mismatch` | The baseline was saved with a different check command. |
| `check_timed_out` | The check command timed out. |
| `machine_mismatch` | The baseline was measured on other hardware. |
| `baseline` | The baseline could not be found or prepared. |
| `io_error` | A file the run needs could not be read or written. |
| `interrupted` | Interrupted before anything was measured or saved. |
| `unmeasurable` | The run times cannot be compared (a run timed at zero). |
| `cannot_judge` | Nothing stored to judge the run against. |
| `no_exact_evidence` | No measured evidence to save as a baseline. |
| `store_error` | The evidence store could not be read. |

### `grade_reason` codes

Sent on `mcp_tool_call` for `get_answer`. A synthesised answer starts at `dominant`, `earned`,
`under_floor` or `not_dominant`. When a later check lowers the grade, that
check names the reason. A reply written without a model names why it graded as
it did.

| Code | Meaning |
|---|---|
| `dominant` | One retrieved page clearly led, so the answer graded high. |
| `earned` | The answer graded high by another route, such as the served body of the code the question names. |
| `under_floor` | One page led, but under the score high needs, so the answer graded medium. |
| `not_dominant` | No page led, so the answer graded medium. |
| `off_topic` | The question asks about something the repository does not hold. |
| `hedge` | The answer hedged. |
| `hedge_unserved` | The answer admitted a gap that is the question itself. |
| `absent_name` | The question names code that does not exist here. |
| `cut_off` | The answer was cut off before it finished. |
| `admitted_gap` | The answer says part of what was asked is not in its evidence. |
| `identifier` | The question names symbols that no top hit holds. |
| `split_name` | A name the question uses is defined in several files and was answered as one. |
| `clause` | The answer leaves out a later clause of a compound question. |
| `value` | A number the answer gives is not in the retrieved material. |
| `citation` | The answer cites no page that served a symbol. |
| `named_file` | The answer cites files but not the top hit. |
| `claim` | The answer names a mechanism that retrieval never showed. |
| `exclusivity` | The answer says "the only" or "entirely" about a body that was cut. |
| `withheld` | The answer relies on a symbol whose body was withheld. |
| `lookup` | A lookup of one name whose own body was cut. |
| `coverage` | The top hit leaves out more of the question than it covers. |
| `agreement_floor` | Only the retrievers agreeing vouched for the answer, on a modest top score. |
| `non_dominant_ceiling` | No page led and nothing else earned high. |
| `synthesis_failed` | The model call gave no answer (see `synthesis_failure`). |
| `graph_answered` | With no model, the answer leads with graph edges. |
| `lead_off_top` | With no model, the answer leads with a file outside the top hits. |
| `retrieval` | With no model, the grade follows retrieval quality. |
| `named_body` | With no model, the answer leads with the served body of the code the question names. |
| `weak_retrieval` | With no model, retrieval was weak. |
