# REST API Reference

Use this page to integrate with the API `repowise serve` runs at
`http://127.0.0.1:7337` by default. For each endpoint's method, path,
parameters and schemas, open the server's own OpenAPI document at
`/openapi.json`, its Swagger UI at `/docs` or ReDoc at `/redoc`. This page
covers what a schema cannot state: which endpoints spend money, how
authentication works, error shapes, the two event streams, and conventions
several routes share.

Each GitHub release also carries the document as an `openapi.json` asset
(`https://github.com/repowise-dev/repowise/releases/latest/download/openapi.json`).
Every operation has `x-repowise-stability`. `stable` routes are the integration
surface, and breaking changes to them are named in the changelog. `internal`
routes serve the bundled dashboard and can change in any release.

---

## 1. Which endpoints make model calls

A model call spends money against the provider configured for the repository.
It happens only when a provider resolves for the repo (per-repo
`.repowise/config.yaml` and `.repowise/.env`, a per-repo UI selection, a
server-wide key, or the process environment) and the job generates
documentation or runs decision extraction. With no provider, an index or sync
job continues without documentation, while the generate endpoints fail.

### 1.1 Endpoints that can spend

| Endpoint | What makes the call | Notes |
|---|---|---|
| `POST /api/repos` (`index: true`, the default) | Enqueues a first full index | Same work as `/index` below. The response carries `initial_job_id` |
| `POST /api/repos/{repo_id}/index` | `initial_index` job: full pipeline plus model-written docs | With no provider the wiki is built from templates at no cost |
| `POST /api/repos/{repo_id}/sync` | Decision extraction inside the incremental index | Changed files' pages re-render from structure with no model call. Decision extraction can call the model (see below) |
| `POST /api/repos/{repo_id}/full-resync` | `full_resync` job: regenerate all documentation | The most expensive endpoint in the API |
| `POST /api/repos/{repo_id}/generate` | Writes an explicit page selection with a model (`repowise generate` over HTTP) | The job ends `failed` if no provider resolves |
| `POST /api/pages/lookup/regenerate` | `single_page` job: regenerate one page | Same failure mode |
| `POST /api/repos/{repo_id}/chat/messages` | Up to 10 model turns, plus a model call inside `get_answer` when the model uses it | Each turn bills input tokens again |
| `POST /api/repos/{repo_id}/refactoring/{suggestion_id}/generate-code` | One model call for the refactored code and diff | Returns `cached: true` with no call when the same plan was generated before |
| `POST /api/repos/{repo_id}/preflight` | Provider smoke test: a live call with `max_tokens=50` | Tiny but real spend, before any index job runs |
| `POST /api/providers/{provider_id}/validate` | The same smoke test for one provider | Returns `{ok, provider, model, error}` instead of raising |
| `POST /api/workspace/sync` | Runs a sync on every workspace repo | `full_resync=true` resyncs each repo. The default is an incremental sync per repo |

A sync job with a provider regenerates only the API-contract, symbol-spotlight
and file pages of the changed files, all from structure, so its wiki side makes
no model call. Module, overview, onboarding and flow pages keep the text of the
last full run. Decision extraction does use the provider, so a sync can bill for
it. Set `decisions.llm: false` (`repowise config set decisions.llm false`) to
keep decision capture local and the sync model-free. The server's sync job does
not read `decisions.update_mining`, which only gates the CLI's `repowise update`.

### 1.2 Endpoints that spend without a request

Two paths enqueue sync jobs on their own:

- `POST /api/webhooks/github`, `POST /api/webhooks/gitlab` and
  `POST /api/webhooks/gitea` create a sync job for pushes to the registered
  default branch.
- A polling fallback runs every 15 minutes in the serving process and enqueues
  a sync job for any repo whose git HEAD moved past its stored
  `last_sync_commit`.

So a running `repowise serve` with a provider can spend without anyone calling
the API. `--no-cost-tracking` and `REPOWISE_NO_COST_TRACKING` quiet CLI-side
bookkeeping only and do not stop model calls.

### 1.3 Endpoints that never make model calls

- `POST /api/repos/{repo_id}/dead-code/analyze` runs an `index_only` job.
- `POST /api/repos/{repo_id}/generate/estimate` names the provider and prices
  the run from the pricing table only.
- `GET /api/repos/{repo_id}/chat/suggestions` reads the same grounding as chat
  without a model call. With no `target` it quotes only data already cached for
  the current index.
- `POST /api/repos/{repo_id}/claude-md/generate` renders `CLAUDE.md` from
  indexed data synchronously.
- `POST /api/repos/{repo_id}/blast-radius` is a deterministic graph analysis.
  `POST /api/repos/{repo_id}/blast-radius/change` runs it on one change picked
  from `GET /api/repos/{repo_id}/blast-radius/changes` (uncommitted work,
  branches ahead of the default branch, recent indexed commits. A server
  without a checkout offers commits only). Listing starts reviewing the default
  change in the background, and `?warm=false` skips that. Send
  `"review": false` to get the change without its score and tests, then
  `POST /api/repos/{repo_id}/blast-radius/change/review` returns them on their
  own. Both replies page the reached files (`transitive_affected` from
  `offset`, `limit` rows, with `transitive_total` and `next_offset`) and carry
  `reach_summary` over every reached file: `files`, `tests`, `direct`,
  `modules`, `max_depth`, `imported` and `by_depth` (non-test files at each
  import step).
- Every status update, deletion, settings write, and read-only report.

### 1.4 One data-leaving call

`POST /api/feedback` makes no model call but forwards the message to
`https://api.repowise.dev/feedback`, tagged `source: "oss"` with the server
version, and answers `502` when that host is unreachable. No other endpoint
sends request payloads to a hosted service apart from the providers you
configured.

### 1.5 Cost accounting

`GET /api/repos/{repo_id}/costs` and `/costs/summary` read recorded model spend.
The server's own pipeline jobs do not record rows there. Rows come from the CLI
running on the same repository and from `get_answer` synthesis (operation
`answer_synthesis`).

The job stream's `actual_cost_usd` sums spend recorded for the repository since
the job started, so read it as "spend recorded while this job ran", not the
job's own total. A generate job stores per-page `input_tokens` and
`output_tokens` on the pages it wrote, and its totals in `config` as
`total_input_tokens` and `total_output_tokens`.

---

## 2. Authentication

### 2.1 The bearer key

Set `REPOWISE_API_KEY` before starting the server. Clients then send:

```
Authorization: Bearer <your-key-value>
```

The prefix must be exactly `Bearer ` with one space, and the comparison is
constant-time. The key is read once at startup, so restart the server after
changing it. Webhook secrets are read per request and take effect without a
restart.

Scoped tokens are an optional second credential. List them in
`~/.repowise/tokens.yaml` (or the file named by `REPOWISE_TOKENS_FILE`) as
`{id, sha256, repos?, tools?, expires_at?}` entries.

- **Fields.** `sha256` is the hex digest of the token. `repos` and `tools`
  narrow it to repository ids or names and MCP tool names. `expires_at` is an
  ISO 8601 time.
- **A token with `repos`** is checked against the repository the route reads,
  from the `repo_id` in its path or a documented `repo_id` query parameter. Any
  other route answers `403`, with two exceptions. The repository and chat
  session listings return only what is in scope. The `GET /api/workspace`
  routes answer a token that covers every member of the workspace.
- **Shared settings**, such as a provider's API key, need a token without
  `repos`. So does a provider's address (`base_url`), for one repository too:
  `PATCH /api/providers/active` and `PATCH /api/repos/{id}/settings` answer
  `403` with the command to run on the server's machine. See
  [CONFIG.md](CONFIG.md#provider-auto-detection).
- **A token with `tools`** is refused on every REST route except chat, which
  runs only the tools in its scope. A webhook route without a secret refuses
  it too.
- **MCP over streamable HTTP and SSE** uses the same check. A missing bearer
  gets `401` and `WWW-Authenticate: Bearer resource_metadata="..."`, pointing at
  an RFC 9728 document under `/.well-known/oauth-protected-resource`. Set
  `REPOWISE_PUBLIC_URL` when serving behind a proxy.

With no key and no tokens file, the table below applies.

The web UI reads the API as the person viewing it. A request that reaches it
with a bearer, as behind a sign-in proxy that passes one, is rendered with that
bearer. Without one, the UI's server uses `REPOWISE_API_KEY`.

### 2.2 What happens when the header is absent

| Server state | Caller | Result |
|---|---|---|
| `REPOWISE_API_KEY` unset | loopback peer | Request allowed, no credential needed (open local server) |
| `REPOWISE_API_KEY` unset | non-loopback peer | `403` with `{"detail": "Server is reachable from the network but REPOWISE_API_KEY is not set. Set REPOWISE_API_KEY or bind to 127.0.0.1."}` |
| `REPOWISE_API_KEY` set | anyone | `401 {"detail": "Missing API key"}` without the header, `401 {"detail": "Invalid API key"}` with the wrong key |

"Local" means a loopback peer address, not `REPOWISE_HOST`. An unknown peer is
remote, and `Forwarded`/`X-Forwarded-For` headers are not trusted. A same-host
reverse proxy makes every peer loopback, so that setup needs the key.
`repowise serve --host 0.0.0.0` without a key prints a warning at startup,
remote requests are refused as above, and the web UI listens on 127.0.0.1
only, since it passes every request on to the API from loopback.

A keyless server answers only a `Host` (and `X-Forwarded-Host`, which the web
UI sets) of `localhost` or an IP address, so open the UI at
`localhost` or `127.0.0.1`. Any other name needs the key, `*.localhost` and
`localhost.` included, and so does a request with no `Host`. The MCP HTTP
transports apply the same rule without a key, and also refuse a browser
`Origin` that is not on loopback.

### 2.3 Which endpoints enforce it

Every router under `/api` is protected except the three webhook routes. The two
probe endpoints are open:

| Route | Credential |
|---|---|
| `/health`, `/metrics` | none |
| `/api/webhooks/github` | GitHub's `X-Hub-Signature-256` HMAC-SHA256 header over the raw body, `sha256=` prefix required |
| `/api/webhooks/gitlab` | GitLab's `X-Gitlab-Token` shared secret |
| `/api/webhooks/gitea` | Gitea's / Forgejo's `X-Gitea-Signature` or `X-Forgejo-Signature` HMAC-SHA256 header over the raw body, bare hex, no prefix |
| `GET /api/jobs/{job_id}/stream` | bearer, or the per-job `?token=` in section 4.1, because an `EventSource` cannot set headers |
| everything else under `/api` | bearer |

With no webhook secret configured, a server without a key or a tokens file
accepts loopback callers. Otherwise a delivery needs a bearer: the key, or a
token without `tools`, whose `repos` must cover the repository a push syncs.
Any other caller gets `403`.
A bad signature is `401 {"detail": "Invalid signature"}`. A missing `sha256=` prefix on the GitHub
route is `401`, a present `sha256=` prefix on the Gitea route is `401` (Gitea
and Forgejo send bare hex), and a bad GitLab token is
`401 {"detail": "Invalid token"}`.

### 2.4 CORS and key writes

- By default CORS allows any origin without credentials
  (`allow_origins=["*"]`, `allow_credentials=False`, all methods and headers).
  With an API key set, the key guards the data. Without a key, a browser
  request from any page other than the server's own UI on loopback is refused
  with `403`, preflights included, judged from the `Origin`, `Sec-Fetch-Site`,
  `Host` and `X-Forwarded-Host` headers. Requests with no browser headers (the
  CLI, the VS Code extension, scripts) are served. `REPOWISE_CORS_ORIGINS`, a
  comma-separated list of origins, allows only those origins and turns
  credentials on, and a keyless server also answers them.
  `REPOWISE_CORS_ALLOW_CREDENTIALS` without explicit origins logs a warning and
  changes nothing.
- `POST /api/providers/{provider_id}/key` stores a key server-side and, when
  `repo_id` is given, also writes it to that repository's `.repowise/.env`.
  Treat key writes as privileged.

---

## 3. Error and envelope conventions

### 3.1 Errors are `{"detail": ...}`

Errors are `{"detail": <string>}`. An uncaught `LookupError` becomes `404` and
an uncaught `ValueError` becomes `400`, both with that shape.

Request-validation failures (`422`) carry a list instead:

```json
{"detail":[{"type":"missing","loc":["query","repo_id"],"msg":"Field required","input":null}]}
```

An unhandled server error is `500` with a `text/plain` body of
`Internal Server Error`, not JSON, so do not assume every non-2xx body parses.

Status codes in use: `400`, `401`, `403`, `404`, `409`, `410`, `422`, `500`,
`501` (the graph routes when `networkx` is not installed) and `502` (the
feedback relay). Success codes are `200`, `201` (repository and decision
creation), `202` (the accepted responses below) and `204` (the provider-key
writes).

`409` usually means a job is already in progress for this repository. Every
job-launching endpoint allows one active job per repo. On the `/api/pages/`
routes that take one page id it can also mean that several repositories hold
that id ([section 5.3](#53-repo_id-as-a-query-parameter-and-synthetic-ids)).

### 3.2 Envelopes

There is no global envelope. A list endpoint returns a JSON array and a detail
endpoint returns the object. These shapes repeat:

| Shape | Where | Meaning |
|---|---|---|
| `{job_id, status: "accepted", stream_token}` with `202` | `POST /api/repos/{id}/sync`, `/full-resync`, `/generate`, `/index`, and `POST /api/pages/lookup/regenerate` | Attach to `/api/jobs/{job_id}/stream` right away. The token is described in section 4.1 |
| `{job_id, status: "accepted", repository_id}` with `202` | `POST /api/repos/{id}/dead-code/analyze` | A job with no stream token |
| `{status: "generated", path, generated_at}` with `202` | `POST /api/repos/{id}/claude-md/generate` | The work is already done. No job exists |
| `{results, accepted, skipped, errors}` with `202` | `POST /api/workspace/sync` | One entry per workspace repo, with its own `job_id` when accepted |
| `RepoResponse` with `201` and `initial_job_id` | `POST /api/repos` with `index: true` | Registration that also enqueued a first index |
| `{ok: true}` (and `{ok: true, deleted_pages: N}` for repo deletion) | Mutations with nothing else to report, such as conversation or repository delete | Acknowledgement only |
| `{event_id, status: "accepted"}` with `200` | All three webhooks | The stored event's id, not a job id |
| `X-Repowise-Redirected-From: <requested id>` response header | `GET /api/pages/{page_id}` and `/api/pages/lookup` | A retired page id resolved to its successor. The header names the id that was asked for |
| `{detail: {status: "retired", reason, superseded_by, archive_id, archive_url, page_id}}` with `410` | The same page readers, with an explicit `repo_id`, when an archived page has no redirect | The live page is gone. `archive_url` reads that retirement |
| `{detail: {status: "ambiguous", page_id, candidates: [{repository_id, name}]}}` with `409` | Every `/api/pages/` route that takes one page id, reads and writes, when `repo_id` is left out or is a name several repositories share | Several repositories the caller can reach hold this page id, or the page a retired id leads to. Repeat the request with one candidate's `repository_id` as `repo_id` |

Retired pages have their own readers:

- `GET /api/repos/{repo_id}/pages/retired?limit=100&offset=0` lists retirement
  events with `archive_id`, `page_id`, `repository_id`, UTC `retired_at`,
  `reason`, `superseded_by` and `title`, without bodies.
- `GET /api/repos/{repo_id}/pages/retired/{page_id}` returns the same metadata,
  the original `page` record, and all original `versions`, newest first. The
  optional `archive_id` picks one event when an id was reused.

Live page reads, search and MCP retrieval exclude retired pages. Retired
records are purged after 90 days.

Status values are the same four wherever they appear: `open`, `acknowledged`,
`resolved`, `false_positive`, for health findings, dead-code findings,
refactoring plans and refactoring opportunities. An unknown value is `400`.

---

## 4. Streaming semantics

Two endpoints return `text/event-stream`, although OpenAPI lists both as
`application/json`. Both send `Cache-Control: no-cache, no-transform` and
`X-Accel-Buffering: no`, and the chat stream adds `Connection: keep-alive`.

### 4.1 `GET /api/jobs/{job_id}/stream`

The stream is allowed for an open server (no key, loopback peer), a valid
bearer, or a valid `?token=` for that job id. Otherwise it answers `401` with
`{"detail": "Missing or invalid job stream credentials"}` and no stream.

The token is returned at job launch and on every authenticated job read, in
`JobResponse.stream_token`, while the job is `pending` or `running` (`null`
once it ends). It is signed with `REPOWISE_API_KEY` (or a per-process secret
when no key is set), is valid for one to two hours, and stays the same string
within each hour, so an `EventSource` URL does not change on every poll.

Frames, in the order they are written:

| `event:` | `data:` payload | When |
|---|---|---|
| `message` | `{seq, ts, level, text, phase}` | Pipeline messages (phase starts, per-file warnings), up to 500 per job |
| `progress` | `{job_id, status, completed_pages, total_pages, failed_pages, current_level, phase, actual_cost_usd, error_message}` | Once per second, after any pending `message` frames |
| `done` | identical to the final `progress` payload | After the `progress` frame whose `status` is `completed`, `failed`, or `cancelled`. The stream then closes |
| `error` | `{"detail": "Job not found"}` | Unknown job id. Sent with HTTP `200`, then the stream closes |

`message` is the SSE default event type, so an `EventSource` receives it on
`onmessage`. `progress`, `done` and `error` need named listeners. The bundled
web client re-reads `GET /api/jobs/{job_id}` every 5 seconds while the job runs
to pick up a fresh `stream_token`, and refreshes once more on `done`.

### 4.2 `POST /api/repos/{repo_id}/chat/messages`

The body is `{message, conversation_id?, provider?, model?, context?}`. This
stream takes the bearer header only. There is no `?token=`.

Failures before the stream starts are ordinary JSON responses: an unknown repo
is `404 {"detail": "Repository ... not found"}`, an unknown provider override
or no resolvable provider is `400` or `422`, and a provider that cannot stream
is `422`.

Once open, every frame is `event: data` followed by `data: {...}` with a `type`
field. Switch on `type`, not on the event name.

| `type` | Payload | When |
|---|---|---|
| (no frame) | `retry: 3000` | First bytes of the stream, a reconnection hint |
| `grounding` | `{tool_id, tool_name, input, summary, artifact}` | Optional: the page-context read made before the first model turn |
| `text_delta` | `{text}` | Streaming model text, in order |
| `tool_start` | `{tool_id, tool_name, input}` | The model asked for a tool |
| `tool_result` | `{tool_id, tool_name, summary, artifact}` | That tool returned |
| `truncated` | `{loops}` | All 10 model turns ended in a tool call, so there is no final answer |
| `suggestions` | `{suggestions}` | Follow-up suggestions for the turn that just finished |
| `done` | `{conversation_id, message_id, user_message_id, provider, model}` | Always the last frame on success |
| `error` | `{message}` | Replaces `done` on a provider error, internal error or unknown conversation |

Order: `grounding` if any, then the turn's frames, then `suggestions` if any,
then `done`. `error` can arrive after any frame and ends the stream. Every
stream ends with exactly one `done` or `error`. Read `conversation_id` from
`done` to learn the id of a conversation the server created.

---

## 5. Conventions that repeat across routes

### 5.1 `fields=` projection

`fields` trims a heavy response. The default is the full payload.

| Route | Values | Effect |
|---|---|---|
| `GET /api/pages` | `full` (default), `summary` | `summary` drops `content` and `metadata` and adds `content_chars` |
| `GET /api/repos/{repo_id}/files/{file_path}` | `full` (default), `slim` | `slim` drops the wiki body, covered-line array, per-function blame and finding detail maps |
| `GET /api/repos/{repo_id}/health/files` | `full` (default), `summary` | `summary` omits the per-row keys only the table and drawer read |

An invalid value on `/api/pages` and `/files/{file_path}` is
`400 {"detail": "Unknown fields 'x'. Valid: ..."}`. On `/health/files` it is a
`422`. The OpenAPI `200` schema of `GET /api/pages` is empty because the route
returns either shape.

### 5.2 Code-health `scope=` and `counts=`

Two query parameters repeat across the `code-health` tag and change the numbers,
not the rows:

- `scope=all` (default) or `production`. `production` drops test, tooling,
  vendored and generated files.
- `counts=everything` (default) or `code_shape`. `code_shape` removes the
  git-derived half of the score.

An unknown value is `422`. Both apply before filtering, so `total` and the
ranking describe the same files the score does.

### 5.3 `repo_id` as a query parameter, and synthetic ids

Some operations take `repo_id` in the query string (`/api/pages`,
`/api/search`, `/api/symbols`, `/api/meta/version` and others). In workspace
mode it routes the request to the right repo. Without it, a page that exists in
another repo reads as `404`.

A page id is a type and a path, so it repeats across the repositories of one
database. With `repo_id` (an id or a name), a page route answers with exactly
that repository's page, or `404`. Without it, the route looks among the
repositories the caller can reach: one holder is served, none is `404`, and
several are `409` with the candidates. Clients should always send `repo_id`.

`GET /api/repos` can return ids of the form `ws:<alias>` for workspace repos
that are not indexed yet. Passing one to `GET /api/search` returns an empty
list.

Each `GET /api/search` result carries `repository_id`, the repository holding
the page. Page ids repeat across repositories, so a search without `repo_id`
can return one `page_id` twice. It is null when the store searched cannot tell.

`POST /api/repos` on a path that is already registered updates that row, and
an omitted `url` or `default_branch` keeps its stored value, as with `PATCH`. A
new row fills omitted values from git (the remote url without credentials, and
the default branch), else `""` and `"main"`. Each index replaces both with what
git reports.

The `settings` object of `POST /api/repos` and `PATCH /api/repos/{id}` accepts
`exclude_patterns` and `wiki_style`, which are written to the repo's
`.repowise/config.yaml`. The server-owned keys a `GET` returns
(`analysis_ran_at`, `unindexed_submodules`, `tech_stack`) are ignored if sent,
and any other key is a `422`.

### 5.4 Pagination

Most list routes take `limit` and `offset`, with a per-route maximum in the
schema. Routes that report whether more exists return
`{total, offset, has_more, next_offset}`, for example
`GET /api/repos/{repo_id}/refactoring/opportunities`. `GET /api/pages` accepts
a `limit` up to 5000.

### 5.5 Background jobs, one per repository

The job modes are `sync`, `full_resync`, `initial_index`, `index_only`,
`generate` and `single_page`. You start them through the endpoints in section
1, and `GET /api/jobs/{id}` shows the mode under `config.mode`.

A job can complete while its provider failed. Each page it could not write
counts in `failed_pages`, and `config.provider_issue` (`{kind, message}` plus
optional `provider`, `model`, `target`, or `null`) names a shared cause such as
a rejected API key (`auth`), a rate limit, an unreachable base URL, a missing
model or path, or docs skipped because a configured provider would not load
(`docs_skipped`). A job that fails on a recognised provider error stores the
same hint as its `error_message`.

One job per repository may be `pending` or `running`, and a second launch is
`409`. On startup the server marks jobs a previous process left `running` or
`pending` as `failed` (`Server restarted — job interrupted` on the primary
database, `Server restarted; job interrupted` in workspace repo databases), so
a crash does not lock a repo.

### 5.6 Routes that need the working tree on the serving host

These routes read or write the checkout, so they behave differently on a server
without one:

- write to `.repowise/config.yaml`: `PUT /api/repos/{id}/refactoring/settings`,
  `PUT /api/repos/{id}/decisions/settings` (takes an `etag` from a previous
  read and answers `409` on a lost write race)
- write a file into the repo: `POST /api/repos/{id}/claude-md/generate` (`422`
  when the path is not accessible)
- read the checkout: `GET /api/repos/{id}/file-content` (only files the indexer
  recorded, and never `.git` or `.repowise` paths),
  `POST /api/repos/{id}/preflight`,
  `POST /api/repos/{id}/refactoring/{suggestion_id}/generate-code`
  (`404` without an accessible checkout, `403` unless `refactoring.llm.enabled`
  is true)
- validate the path at registration: `POST /api/repos` rejects a `local_path`
  that is not an existing git directory with `422`

### 5.7 Response types OpenAPI gets wrong

| Route | OpenAPI `200` says | The route actually sends |
|---|---|---|
| `GET /api/repos/{id}/health/badge.svg` | `application/json` | `image/svg+xml`, `Cache-Control: max-age=300, public` |
| `GET /api/repos/{id}/export` | `application/json` | `application/zip` with `Content-Disposition: attachment` |
| `GET /api/repos/{id}/file-content` | `application/json` | `text/plain` |
| `GET /api/jobs/{id}/stream` | `application/json` | `text/event-stream` |
| `POST /api/repos/{id}/chat/messages` | `application/json` | `text/event-stream` (JSON only for failures before the stream) |
| `GET /api/graph/{id}/c4/mermaid`, `/structurizr` | `text/plain` | `text/plain` (correct) |

---

## 6. Orientation: which part of `/docs` to open

Swagger groups operations by tag, one per router area:

| Area | OpenAPI tag |
|---|---|
| Repository registration, sync, generate, export, file content, stats | `repos` |
| Job status, cancel, event stream | `jobs` |
| Wiki pages, versions, notes, regenerate | `pages` |
| Hybrid search over pages | `search` |
| Symbol index and call graph | `symbols` |
| Dependency graph, communities, paths, ego graphs | `graph` |
| C4 diagrams, Structurizr and Mermaid export, zoom map | `c4` |
| Health scores, findings, coverage, trends, badges | `code-health` |
| Refactoring plans, opportunities, settings, code generation | `refactoring` |
| Dead-code findings | `dead-code` |
| Change risk, hotspots, ownership, commits, co-changes | `git` |
| Merged changes (Change Records) reconstructed from git | `changes` |
| Typed events from consecutive index runs (CloudEvents, pull) | `events` |
| Structural coupling report | `coupling` |
| Blast radius for a change, and the changes to pick from | `blast-radius` |
| Architectural decisions, lanes, lineage, policy settings | `decisions` |
| Mined session episodes | `episodes` |
| Action prompts and recorded state | `actions` |
| Security pattern scan | `security` |
| Documentation drift findings and per-file references | `doc-drift` |
| Cross-repo workspace intelligence | `workspace` |
| Codebase chat and conversations | `chat` |
| Provider list, active selection, keys, validation | `providers` |
| MCP tool surface per repo | `mcp` |
| Version freshness and changelog | `meta` |
| Install identity and repowise.dev publishing | `platform` |
| Installed plugins, their sources, and Sync now | `plugins` |
| Cost totals and distill savings | `costs` |
| Ownership rollups | `owners` |
| Module health | `modules` |
| Dashboard overview payload | `overview` |
| Repository stats highlights (`GET /api/repos/{repo_id}/stats/highlights`) | `stats` |
| Per-file listing and detail | `files` |
| Knowledge map | `knowledge-map` |
| External systems (third-party packages) | `external-systems` |
| `CLAUDE.md` / `AGENTS.md` generation | `claude-md` |
| GitHub, GitLab and Gitea/Forgejo webhooks | `webhooks` |
| Liveness, readiness, Prometheus metrics, and `GET /api/repos/{repo_id}/health/coordinator` | `health` |
| In-app feedback relay | `feedback` |
