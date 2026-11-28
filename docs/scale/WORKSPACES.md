# Workspaces, Multi-Repo Support

A workspace indexes several repositories together. Each repo keeps its own docs, graph and search, and the workspace adds cross-repo analysis: co-change, API contracts matched provider to consumer, package dependencies, a service-level system graph, breaking-change and test-impact checks, and architecture rules.

---

## Table of Contents

1. [When to Use Workspaces](#when-to-use-workspaces)
2. [Quick Start](#quick-start)
3. [How It Works](#how-it-works)
4. [Workspace Commands](#workspace-commands)
5. [Cross-Repo Intelligence](#cross-repo-intelligence)
6. [External Systems](#external-systems)
7. [System Graph](#system-graph) and [Extraction Diagnostics](#extraction-diagnostics)
8. [Web UI](#web-ui) and [Live System Map](#live-system-map)
9. [Cross-Repo Blast Radius](#cross-repo-blast-radius), [Breaking-Change Guard](#breaking-change-guard), [Cross-Repo Test Impact](#cross-repo-test-impact)
10. [Architecture Conformance](#architecture-conformance) and [Architecture Metrics](#architecture-metrics)
11. [MCP Integration](#mcp-integration)
12. [File Layout](#file-layout)
13. [FAQ](#faq)

---

## When to Use Workspaces

Use a workspace when your project spans multiple git repositories that are related:

- A **backend + frontend** in separate repos
- A **monorepo root** with standalone service repos alongside it
- **Microservices** that communicate over HTTP, gRPC, or message topics
- Any set of repos where you want to understand **cross-repo dependencies and co-change patterns**

With a single repo, `repowise init` needs no workspace.

How the layer is built, and how to extend it: [architecture/workspace.md](../architecture/workspace.md).

---

## Quick Start

Put related repos under a common parent directory. The parent can itself be a
git repo (a monorepo with sub-repos).

```
my-workspace/
  backend/          # git repo
  frontend/         # git repo
  shared-libs/      # git repo
```

```bash
cd my-workspace
repowise init .
```

`repowise init .` scans for git repositories up to 3 levels deep (linked git
worktrees are skipped) and opens a plan screen listing them. By default every
repo is selected and its documentation is built from code; `r` chooses the
repos and the primary repo (the default for MCP queries), and `m` adds a model.
It then indexes each repo, runs the cross-repo analysis, and registers the MCP
server with your editors.

Run `repowise init` inside one repo whose folder holds other git repos and it
indexes that repo alone, with a note naming `repowise init "<parent folder>"`
for the workspace. `--no-workspace` hides the note.

To skip the screen, `--repos api,web` indexes only those repos (by alias,
directory name, or relative path). In a new workspace the first one listed is
primary; an existing workspace keeps its primary. `--yes`, `--all` or a piped
stdin take every repo and print which ones; a new workspace's primary is then
the repo you ran from, or else the one with the most tracked files. Picking fewer repos on a re-run
keeps the others in `.repowise-workspace.yaml`: an interactive run asks before
dropping them, and `--yes` never drops them.

```bash
repowise status --workspace           # workspace status
repowise workspace list               # repos and index state
repowise serve                        # web UI
repowise search "authentication flow" # search across repos
```

---

## How It Works

A workspace is a directory containing multiple git repositories, tied together by a config file (`.repowise-workspace.yaml`) and a shared data directory (`.repowise-workspace/`).

Each repo is indexed independently into its own `.repowise/wiki.db`, the same format as single-repo mode. The workspace layer adds cross-repo analysis on top.

### Single-Repo vs Workspace

| Feature | Single-Repo | Workspace |
|---------|-------------|-----------|
| Per-repo docs, graph, search | Yes | Yes (for each repo) |
| Co-change detection | Within repo | Within + across repos |
| API contract extraction | No | Yes (HTTP, gRPC, topics, sockets, data) |
| Package dependency mapping | No | Yes |
| Web UI | Repo pages | Repo pages + workspace dashboard |
| MCP | One server per repo | One server, all repos |

---

## Workspace Commands

Run these from anywhere inside the workspace. Flags and examples for each are
in the [CLI reference](../reference/CLI_REFERENCE.md#workspace-commands).

| Command | What it does |
|---------|--------------|
| `repowise init .` | Initialize the workspace: scan for repos, select, index (`--no-prose` for a free structure-only wiki, `-x` to exclude globs) |
| `repowise workspace list` | Repos in the workspace with their index status |
| `repowise workspace add <path>` | Add and index a repo, documentation built from code (`--alias`, `--docs` for model-written, `--no-docs`, `--no-index`) |
| `repowise workspace remove <alias>` | Remove a repo from the workspace (files are not deleted) |
| `repowise workspace scan` | Find repos not yet added |
| `repowise workspace set-default <alias>` | Change the default repo for MCP queries |
| `repowise workspace diagnostics` | Explain the contract link count ([Extraction Diagnostics](#extraction-diagnostics)) |
| `repowise workspace check` | Architecture lint; exits non-zero on findings ([Architecture Conformance](#architecture-conformance)) |
| `repowise workspace metrics` | Propagation cost, cyclic core, service roles, 1-10 score ([Architecture Metrics](#architecture-metrics)) |
| `repowise workspace impacted-tests <repo:path>...` | Tests in consumer repos to run for a provider change ([Cross-Repo Test Impact](#cross-repo-test-impact)) |

The report commands take `--format table|json` (`impacted-tests` also takes
`list`); `--json` is a deprecated alias.

---

## Cross-Repo Intelligence

When a workspace has two or more repos, repowise runs three kinds of cross-repo analysis. Each repo also gets its own [external systems](#external-systems) registry.

### Co-Change Detection

Analyzes git history across repos to find files that frequently change together. For example, if `backend/api/routes.py` and `frontend/src/api/client.ts` are always modified in the same time window, they get a high co-change score.

Use it to find implicit dependencies between repos, such as the frontend files
to check when a backend API changes.

### API Contract Extraction

Scans source files for HTTP routes, gRPC services, database tables, message topics and socket events. Then matches providers (servers) with consumers (clients) across repos.

**HTTP routes and calls:**

| Language | Providers (routes served) | Consumers (calls made) |
|----------|---------------------------|------------------------|
| JS / TS | Express, Hono, Fastify, Koa, hapi, Elysia; NestJS controllers; Next.js App Router and `pages/api`; Remix | `fetch`; axios, ky, got, ofetch and their instances; Angular `HttpClient`; AngularJS `$http`; request, superagent, needle; HTTP-named wrappers |
| Python | FastAPI, Flask, Django, Django REST framework routers, aiohttp | requests, httpx (aiohttp through wrappers the index confirms); Locust user `client` calls |
| PHP | Laravel | Guzzle, Laravel `Http` |
| Java / Kotlin | Spring, JAX-RS, Micronaut, Ktor server routing (Kotlin), Javalin (`app.get`, v7 `config.routes`, `ApiBuilder` paths) | Feign (`@RequestLine`, and `@FeignClient` with Spring MVC annotations, its `name` read as the host), Spring `@HttpExchange` interfaces, Spring `WebClient` and `RestClient`, `RestTemplate` (also through a getter or a `RequestEntity`), `java.net.http`, Apache HttpClient (`new HttpPost(url)`, with a base URL passed to a helper's constructor in another file), MicroProfile `@RegisterRestClient` interfaces, Ktor (Kotlin) |
| Go | gin, echo, chi, fiber, gorilla/mux, net/http (Go 1.22 method patterns) | net/http |
| C# | ASP.NET (attribute and minimal API) | HttpClient (`GetAsync`, `GetFromJsonAsync`, `PostAsJsonAsync`, `GetStringAsync`, `new HttpRequestMessage(HttpMethod.X, url)`; a URL held in a local or a `const` / `readonly` field; `new Uri(base, path)` and `CombineUri` joins; typed, named and Refit client `BaseAddress`; HttpClient wrapper methods), Refit attributes, YARP `MapForwarder`, UnityWebRequest, Best.HTTP |
| Ruby | Rails (`config/routes.rb`), Sinatra, Grape | HTTParty, RestClient, Faraday, Net::HTTP |
| Rust | Axum, Actix, Rocket | reqwest |
| Apex | `@RestResource` classes (`/services/apexrest` + `urlMapping`) | `HttpRequest` callouts (literal endpoint and verb) |
| C# (Azure Functions) | `[HttpTrigger]` routes under the default `/api` prefix; the function name when no `Route` is set | |
| Any | OpenAPI 3.x documents | |

**Database tables:**

| Language | Providers (tables declared) | Consumers (tables queried) |
|----------|-----------------------------|----------------------------|
| SQL | `CREATE TABLE` / `VIEW` / `MATERIALIZED VIEW`, `ALTER TABLE` | |
| JS / TS | Prisma, TypeORM, Sequelize, Drizzle, Knex migrations | SQL strings, Knex queries |
| Python | SQLAlchemy, SQLModel, Django, Alembic | SQL strings |
| PHP | Eloquent, Laravel migrations | SQL strings, `DB::table` |
| Java / Kotlin | JPA | SQL strings |
| Go | | SQL strings |
| C# | EF Core | SQL strings |
| Ruby | ActiveRecord | SQL strings |

**gRPC, topics and sockets:**

| Type | Providers | Consumers |
|------|-----------|-----------|
| gRPC | `.proto` service definitions, plus per-language dialects (Go, Java, Python, C#, TypeScript, NestJS `@GrpcMethod`) | gRPC client stubs |
| Topics | Kafka (Spring `KafkaTemplate` under any name, kafka-clients `ProducerRecord`, kafkajs, kafka-python, aiokafka, confluent-kafka for Python and .NET, Go sarama, segmentio/kafka-go and franz-go), RabbitMQ (Spring AMQP, amqplib, pika, php-amqplib), NATS (nats.go, jnats, nats.js, nats-py; read only in a file importing one), Redis pub/sub and streams (ioredis/node-redis, redis-py, Laravel `Redis::publish`, go-redis, Lettuce, Jedis, Spring Data Redis, StackExchange.Redis; `XADD` is a provider and `XREAD`/`XREADGROUP` a consumer, each read only in a file importing the client), BullMQ / Bull (`new Queue`, `@InjectQueue`, flows), Temporal task queues (`workflow.start`, `StartWorkflowOptions`, `setTaskQueue`, `start_workflow`, `WorkflowOptions`; TypeScript, Go, Java, Python, .NET), SQS and SNS (AWS SDK v2/v3, boto3), NestJS `ClientProxy.emit`/`send`, Dapr `DaprClient.PublishEventAsync` (C#), MassTransit `Publish`/`Send`/`IRequestClient` (C#, VB.NET), Laravel job dispatch (`X::dispatch()->onQueue()`, `dispatch()`, `Queue::push*`, scheduled jobs) | The corresponding consumers (`new Worker`, Temporal workers (`Worker.create`, `worker.New`, `newWorker`, `Worker(task_queue=)`, `TemporalWorkerOptions`), `@Processor`, `ReceiveMessageCommand`, sqs-consumer, `subscribe`/`psubscribe`, `@EventPattern`/`@MessagePattern`, Dapr `[Topic]` and `kind: Subscription` manifests, Laravel `ShouldQueue` classes on the queues they run on, MassTransit `IConsumer<T>`, open-generic consumers and saga events), plus RabbitMQ queue bindings (`bindQueue`, `queue_bind`) |
| Socket / WebSocket | SignalR `MapHub<T>("/path")`, FastAPI `@app.websocket("/path")`, `ws` `WebSocketServer({ path })`, NestJS `@WebSocketGateway`; events: socket.io `emit` (server and client), Laravel broadcast events (`broadcastOn` / `broadcastAs`), `Broadcast::on`, Pusher `trigger` | ClientWebSocket `ConnectAsync`, SignalR `HubConnectionBuilder.WithUrl`, NativeWebSocket and WebSocketSharp `new WebSocket(...)`, browser/Node `new WebSocket(url)`; events: socket.io `on` / `@SubscribeMessage`, Laravel Echo `listen` and `useEcho`, pusher-js `bind` |
| Topics: C# integration events | `new T(...)` of an `IntegrationEvent` subclass the repo declares, reaching `PublishAsync` / `Publish` or a repo method taking an `IntegrationEvent`; the id is the short type name, which the event bus routes by | `AddSubscription<T, TH>()`, `Subscribe<T, TH>()` on a declared event, and `IIntegrationEventHandler<T>` classes for events no registration subscribes |
| Topics: JMS | Spring `JmsTemplate` / `JmsMessagingTemplate` `convertAndSend` / `send` / `sendAndReceive` / `convertSendAndReceive` on a receiver named for JMS (`jmsTemplate`, `orderJmsTemplate`, `getJmsTemplate()`) with a destination argument; ActiveMQ and IBM MQ `queue://` names read as the bare queue | `@JmsListener(destination = ...)`, `receive` / `receiveAndConvert`, `DefaultMessageListenerContainer.setDestinationName` |
| Topics: Dapr | `DaprClient.PublishEventAsync` (C#), `publishEvent(pubsub, topic, data)` on a receiver the file declares as a `DaprClient` (Java), `pubsub.publish` on a receiver the file declares as a `DaprClient` (JS/TS), `publish_event(...)` on any receiver, with the topic as `topic_name=` or the second positional argument, read only in a file importing a `dapr.*` module or `flask_dapr` (Python), `PublishEvent` / `PublishEvents` `(ctx, pubsub, topic, data)` on any receiver, read only in a file importing `github.com/dapr/go-sdk` (Go) | `[Topic]` (C#), `@Topic(name = ...)` (Java), `pubsub.subscribe` on a receiver the file declares as a `DaprServer` (JS/TS), `@app.subscribe(...)` on any app object, with the topic as `topic=` or the second positional argument, read only in a file importing a `dapr.*` module or `flask_dapr` (Python), `<alias>.Subscription{PubsubName: ..., Topic: ...}` literals (each element of a `[]<alias>.Subscription` slice too), under any import alias, read only in a file importing `github.com/dapr/go-sdk/service/common` (Go), the `{pubsubname, topic}` objects a `/dapr/subscribe` route answers with (JS/TS, Python, Go), and `kind: Subscription` manifests |

Socket detection is toggled by `detect_socket` in the `contracts:` block below.
A topic, queue or route name is resolved when it is a literal or a constant the
same file assigns once; a name built at runtime is skipped, not guessed. RabbitMQ
is also read from Go (streadway/amqp, amqp091-go), and a queue named through its
declaration's result (`q.Name` after Go `QueueDeclare`, amqplib `assertQueue`, pika
`queue_declare`) resolves when that file declares it with a settled name. HTTP
routes match on their full path, with router mount prefixes stitched on first.
An ambiguous target becomes a lower-confidence **candidate** link, and a unique
one an **exact** link. The exact naming and matching rules for each transport
(socket scopes, pattern subscriptions, RabbitMQ bindings, Laravel queues, ORM
table defaults, framework route prefixes, client base URLs) are in the
[contract matching reference](../reference/WORKSPACE_CONTRACTS.md).

Which brokers can link to each other is in
[Topics and queues](../reference/WORKSPACE_CONTRACTS.md#topics-and-queues).

Data/DB contracts use the id scheme `data::<table>` and render as a `db` edge in
the [system graph](#system-graph). The consumer side (SQL string matching) is
heuristic and lower-confidence than the ORM-based providers, and data contracts
get table-level removal checks only, no field-level diffing.

Over REST, `GET /api/workspace/contracts` lists contracts and links (filter by
`contract_type`, `repo`, `role`), and `GET /api/workspace/contracts/detail`
returns one contract with its schema.

**Tuning extraction** via the `contracts:` block in `.repowise-workspace.yaml`:

```yaml
contracts:
  detect_http: true
  detect_grpc: true
  detect_socket: true
  detect_topics: true
  detect_data: true
  # Directory-name regex (full match, ignoring case) marking a .NET project whose
  # types are MassTransit messages. The default is shown; widen it to match your
  # own project naming, e.g. '(?:.+\.)?contracts?' to accept singular names too.
  contract_project_pattern: '(?:.+\.)?contracts'
  # Map a consumer base token or absolute host to the repo it targets, so a
  # call whose base is unresolved at parse time links as an exact match.
  # Most names are found without this, from compose, Kubernetes, Spring and
  # Aspire config (see WORKSPACE_CONTRACTS.md, "Service names"); an entry
  # here always wins.
  service_bases:
    API_BASE: backend          # ${API_BASE}/... -> the "backend" repo
    api.example.com: backend    # https://api.example.com/... -> "backend"
  # Extra globs to skip (added to the built-in test/spec defaults).
  exclude_globs:
    - "generated/**"
```

Test material is excluded using the index's test classifier, and a file is never
dropped on a guess that could lose a real contract. Test trees and test-named source
files are skipped; spec files such as `openapi.yaml` and `.proto` are always scanned.

A route or topic that exists only in a test is a fixture, not a service contract.
Calls to a literal
third-party host (Stripe, Formspree, ...) that is not a workspace service are
excluded from matching and reported under the `external_host` diagnostics reason.
So is a call through a base variable that names a well-known service, on that
service's API paths (`${SUPABASE_URL}/rest/v1/...`), unless the workspace maps the
variable to one of its repos.

**MassTransit.** A message is routed by its .NET type, so its contract id is
`topic::<namespace>:<type>` (lowercased), not a string. A type counts as a message
only when it is declared at the top level of a non-generic type in a project under a
directory matching `contracts.contract_project_pattern` (configurable; the default
matches `Contracts` and `<Prefix>.Contracts`), in any repo of the workspace. A
`Send` or `Publish` argument that is not one of those types never produces a
contract, which keeps non-bus `Send` calls out unless they pass an indexed message
type. Producers are `Publish`, `Send`, `SchedulePublish`, `ScheduleSend`,
`ScheduleRecurringSend` (generic and argument forms), `Respond`, `IRequestClient<T>`
and saga `Init<T>`, plus extension methods that wrap them; receivers declared as
`IMediator`, `ISender` or `IPublisher` are skipped. Consumers are `IConsumer<T>`
(including `Fault<T>`), closed open-generic consumers and registration helpers, and
saga events. A name that matches two messages is skipped, not guessed, and a bare
name is matched by its short name only when the repo declares no other type with
that name. Adding or removing a message type, or changing the pattern, re-extracts
every repo.

### Package Dependency Scanning

Reads package manifests (`package.json`, `composer.json`, `pyproject.toml`,
`Cargo.toml`, `go.mod`, `.csproj`, and Maven `pom.xml`) to detect when one repo
depends on another as a package or project.

npm, composer and Python dependencies match through a local path that resolves
into a sibling repo, or a package name that exactly one sibling repo publishes; a
name two repos publish links to neither. Maven matching is filesystem-only: it links
an active direct compile/runtime dependency when exactly one workspace project
publishes that `groupId:artifactId`, and never runs Maven or downloads
artifacts. Details: [contract matching reference](../reference/WORKSPACE_CONTRACTS.md#package-matching).

---

## External Systems

Every indexed repo, in a workspace or not, keeps a registry of the third-party
packages it declares. repowise reads dependency manifests during indexing; no
package is downloaded and no build tool runs.

| Ecosystem | Manifests read |
|-----------|----------------|
| npm | `package.json` |
| PyPI | `pyproject.toml` (PEP 621, optional dependencies, Poetry groups), `requirements*.txt` |
| Cargo | `Cargo.toml` |
| Go | `go.mod` |
| NuGet | `*.csproj` |
| Maven | `pom.xml` |
| CMake | `find_package(...)` calls in `CMakeLists.txt` |

Each declaration keeps its name, version, the manifest it came from, and whether
it is a dev dependency. A dependency on the repo's own packages is dropped: it
is part of the codebase, not an external system. Two tags are added from
built-in name lists:

- **Category**: `framework` (fastapi, react, spring, gin), `service` (a network
  dependency such as stripe, openai, an AWS or Azure SDK, a database driver),
  `tool` (eslint, pytest, vite) or `library`, the default. The lists are
  deliberately small, so an unknown package stays `library`.
- **I/O kind**: `db`, `network`, `filesystem`, `subprocess` or `lock`, when the
  package is a known boundary of that kind. Unknown names have none.

The registry also links each package to the import edges that reach it, so you
can see which parts of the codebase use it. In the dashboard this is the
**Packages** tab on a repo's Architecture page: declared packages with their
importing communities, and a drill-down to the importing files. The C4 view
uses the same registry to draw external boxes. Over REST:
`GET /api/repos/{repo_id}/external-systems/summary`.

This is a declared-dependency view. It does not resolve transitive
dependencies or lockfiles, and it does not match a package to a sibling
workspace repo; that is [Package Dependency Scanning](#package-dependency-scanning).

---

## System Graph

The contracts, package dependencies, and co-changes above are each a flat list. repowise folds them into a single normalized **system graph**, the one structure every cross-repo view reads. It is rebuilt automatically on every `repowise update --workspace` and persisted to `.repowise-workspace/system_graph.json`.

**Nodes are services, not repos.** A monorepo with three detected service boundaries (a `package.json` / `composer.json` / `go.mod` / `Cargo.toml` sub-directory) shows three nodes; the repo is a grouping attribute on each node. A repo with no sub-boundary collapses to a single repo-root node. Each node carries its provider/consumer counts, the contract types it participates in, and flags for orphan/isolated services.

**Edges are typed.** Every edge carries:

- a `kind`, `http`, `grpc`, `event`, `package`, `co_change`, or `db`;
- a `match_type`, `exact`, `candidate`, `manual`, or `inferred`;
- a `strategy`, the [matching rule](../reference/WORKSPACE_CONTRACTS.md#how-a-contract-and-a-link-were-made) of the link that gave the edge its confidence (`manifest` for a package dependency, none for co-change);
- a `family`, `runtime` (http, grpc, socket, event), `data` (db), `build` (package) or `history` (co-change); a kind outside that table is `history`, so it is never walked as a dependency;
- a `confidence` and a `weight` (how many underlying contracts / deps / co-changes it aggregates);
- `contract_refs` back-pointers so any view can drill from an edge to its evidence.

Edge direction is uniform: **`source` depends on / calls `target`.** A consumer points to the provider it calls; a dependent repo points to the repo it imports. Structural edges (contracts, package deps) are flagged distinctly from behavioral co-change edges, repowise never conflates "these change together" with "these call each other".

**Large estates are grouped into systems.** Past 40 services, each service joins at most one group, recorded as `group` on the node and summarised in a top-level `groups` list (`id`, `label`, `source`, `member_count`). Groups come from, in order: an explicit `group:<name>` repo tag (`tags: [group:checkout]`; other tags such as `backend` serve conformance rules and never form a group), a shared alias prefix across 2+ repos and under half the estate (`ordering.api`, `ordering.worker`), then seeded community detection over runtime and data edges (a linked group's id names its smallest member, its label the member most services call). A group needs 2+ services, and groups are written only when at least two form; smaller estates carry no `group` or `groups` keys.

Fetch it over REST with `GET /api/workspace/system-graph`, or explore it visually in the [Live System Map](#live-system-map).

## Extraction Diagnostics

When the cross-repo link count looks low, diagnostics explain why. Computed alongside contract matching, they report, per repo and contract type, how many providers and consumers were found, which consumers went unmatched (and why), and which providers have no consumer at all.

```bash
repowise workspace diagnostics                # human-readable report
repowise workspace diagnostics --format json  # raw JSON
repowise workspace diagnostics --repo api     # limit to one repo
```

The report covers:

- **Provider / consumer counts** per repo, broken down by contract type.
- **Unmatched consumers**, grouped by reason. Each call is named (HTTP, gRPC and topics first); table reads collapse to one line per repo.
  - `no_provider`, a dangling call: no provider anywhere declares a matching route/service/topic/table.
  - `unlinked`, a cross-service provider with a matching id exists, but no link formed (a candidate worth inspecting).
  - `external_host`, the call targets a literal third-party host (Stripe, Formspree, ...) that is not a workspace service, so it is intentionally excluded from matching.
  - `ambiguous_provider`, two or more repos serve the call's route and neither its host nor its base names one, so it links to none of them. A `contracts.service_bases` entry for its host or base, or a `manual_links` entry, places it.
- **In-service consumers** (`in_service_consumers`, reason `internal_only`): the only matching provider is in the same repo + service. They are served, so they are counted apart and never listed as unmatched.
- **Orphan providers**, endpoints declared but never consumed by any repo. One row per repo, service and id; a table declared in a model and a migration lists the second file under `other_files`.
- **Weak links**, matched links below the confidence threshold.
- **Extraction coverage**: how many contracts came from the parsed symbol table (`index`) versus a text dialect (`regex`), and how many HTTP client calls were located but could not be resolved to an endpoint. The HTTP coverage percentage is calls resolved over calls located, plus one per file that makes a network call (a client library, channel or raw request) no dialect read, so an unsupported client lowers the figure instead of dropping out of it. Each such file counts once, so it is a floor on what was missed, not total recall. Files classed as tooling or build (`scripts/`, `.github/`, migrations, build configs) are left out of the probe, and a call from one that linked nothing is left out of every count, since it is not a call of the running system. It is the figure that turns a large orphan-provider count from alarming into explained. A call read is not a call linked, so the headline leads with the HTTP calls that linked to another service (`http_consumers_linked`, `http_link_coverage`, same denominator) and then says where the read but unlinked calls went.

The same data is available over REST at `GET /api/workspace/diagnostics` and is embedded in the system graph artifact's `diagnostics` block.

---

## Web UI

Start the web server:

```bash
repowise serve
```

In workspace mode, the web UI adds:

- **Workspace Dashboard** (`/workspace`), aggregate stats across all repos, repo rows with code health, file, hotspot and doc freshness counts, and cross-repo intelligence summary. Doc freshness is fresh pages over all pages.
- **System Map** (`/workspace/system-map`), the [Live System Map](#live-system-map): a code-derived diagram of services and their typed relationships
- **Contracts View** (`/workspace/contracts`), all detected API contracts with provider/consumer matching, filterable by type and repo
- **Co-Changes View** (`/workspace/co-changes`), cross-repo file pairs ranked by co-change strength

The sidebar shows all workspace repos under **Repositories**. Click any repo to access its full per-repo pages (overview, docs, graph, search, hotspots, etc.).

### Live System Map

The System Map renders the [system graph](#system-graph) as an always-current diagram. It is the visual counterpart to the REST endpoint, the same nodes and edges, laid out and explorable, never a hand-drawn picture.

- **Service nodes**, coloured by category (service, frontend, worker, library, external), with the owning repo's code health score ("No health score" when health has not scored that repo) and small flags for orphan or isolated services.
- **Typed edges** distinguished by `kind` (colour + glyph) and by `match_type` (solid for exact/manual, dashed for candidate, dotted for inferred co-change). Behavioral co-change edges read differently from structural contract/dependency edges.
- **Filters** to toggle each edge kind on or off, and a **service / repo** switch that collapses a monorepo's services into one node per repository.
- **Drill-down**: click a service to inspect its providers/consumers and connected services; click an edge to see its match type, confidence, weight, and the underlying contract evidence, with a jump to the Contracts view.
- A **legend** explaining the edge colours, dash patterns, and the health scale.

The map appears once the workspace has at least two indexed repositories with detected relationships; it shows an empty state otherwise.

---

## Cross-Repo Blast Radius

Blast radius answers a single question: **if I change this service, which downstream services and repos are structurally exposed?** It walks the [system graph](#system-graph) *against* its edge direction (a consumer-to-provider edge means changing the provider may impact the consumer) and returns every reachable service ranked by an impact score.

Two edge classes are weighted and labelled distinctly:

- **Structural** edges (http / grpc / event / package / db) assert a real dependency, a contract or an import. They propagate impact at full weight and surface under the compatibility-named **will break** field, but mean structural reach, not certain runtime failure.
- **Behavioral** co-change edges only assert that two files historically *changed together*. They are correlation, not a call, so they propagate at half weight and surface as **may drift**.

Each impacted service carries its `distance` (hops from the change) and `score` (0-1, with distance decay and the behavioral weighting baked in). Nearer, structural impact ranks highest.

Use it three ways:

- **REST**, `GET /api/workspace/blast-radius?target=<node-id-or-repo>&max_depth=3&include_behavioral=true`. `target` is a node id (`repo` or `repo::service/path`) or a repo alias (expands to all its services).
- **MCP**, the opt-in `get_blast_radius` tool (workspace mode, `mcp.tools: ["+get_blast_radius"]`) gives an agent the impacted set before it touches a high-fan-out provider. The `get_risk` PR-mode directive also gains `will_break_consumers` and `missing_cross_repo_cochanges` so a diff in one repo flags its cross-repo fallout.
- **System Map**, pick a service in the **Blast radius** control above the map; the reachable set ripples (highlighted, the rest dimmed, badges grading intensity), and a side panel lists the impacted services. Click any impacted service to walk the impact outward from there.

---

## Breaking-Change Guard

Where blast radius answers *what could be affected*, the breaking-change guard answers a sharper question: **did a provider contract change incompatibly?** On every `repowise update --workspace`, freshly extracted contracts are diffed against the previously indexed set. Each finding carries the consumer files linked to the endpoint, but that link proves endpoint exposure only. It does not prove use of the changed field, a runtime failure, or deployment safety.

Detected change kinds:

| Kind | Severity | Fires when |
|------|----------|-----------|
| `removed_endpoint` | breaking | A provider route / gRPC method / topic that existed before is gone |
| `removed_field` | breaking (response) / warning (request) | A request or response field disappeared |
| `field_type_changed` | breaking | A field's type changed (e.g. `string -> int64`) |
| `field_number_changed` | breaking | A proto field's wire number changed |
| `field_required` | breaking | A request field became required, or a new required request field was added; legacy proto/signature behavior is preserved |
| `field_required_relaxed` | breaking | A required OpenAPI response field became optional |
| `field_nullability_changed` | breaking | An OpenAPI request stopped accepting null, or a response started allowing null |
| `field_enum_changed` | breaking | An OpenAPI request enum lost values, or a response enum gained values |
| `schema_comparison_uncertain` | warning | Schema source/fidelity, completeness, or selected response changed, so field compatibility was not inferred |

Field-level comparison covers proto, signatures and a supported subset of
OpenAPI `3.0.x` to `3.2.x` (JSON request bodies, one JSON 2xx response, objects,
arrays, primitive types, requiredness, nullability, scalar enums, same-document
references). Anything outside that subset becomes a warning-level
`schema_comparison_uncertain`, never a false removal. The exact boundary:
[contract matching reference](../reference/WORKSPACE_CONTRACTS.md#openapi-comparison-boundary).

**Compatible changes stay quiet**: examples include an optional request addition, a request enum widening, a request becoming nullable, a response enum narrowing, a response becoming non-nullable, an additional response field in the supported open-object subset, and a brand-new endpoint. A rename remains a removal plus an addition; no rename inference is attempted.

Endpoint-exposed consumers are resolved from the matched contract links, the same provider-consumer evidence the [system graph](#system-graph)'s edges are built from. The evidence is direct and endpoint-level: it identifies a consumer file linked to the changed contract, but not the exact field it uses. Transitive structural reach stays the job of blast radius.

Use it three ways:

- **REST**, `GET /api/workspace/breaking-changes` returns the report from the most recent update (filterable by `repo` or `severity`). Each change carries its provider, detail, and impacted consumers with both code sides.
- **MCP**, the `get_risk` PR-mode directive's compatibility-named `breaking_changes` block lists provider incompatibilities and comparison warnings with side, source/fidelity, and endpoint-exposed consumers across repos.
- **System Map**, toggle **Breaking changes** above the map: changed providers are badged by severity. Consumers and seams are marked *exposed* only for provider incompatibilities; warning-only uncertainty is never rendered as a consumer failure claim. A side panel lists each finding with both code sides.

---

## Cross-Repo Test Impact

Where the breaking-change guard identifies provider incompatibility and endpoint exposure, test impact answers the question you ask before you push: **I changed this provider file, which tests in the other repos should I run?** It starts from the same matched contract links and then walks each consumer's own index to find tests that exercise the call site. A recommended test validates the exposed consumer path; it is not proof that the changed field is used or that a deployment will fail.

```bash
repowise workspace impacted-tests backend:app/routers/users.py
```

Three output formats: `table` (the default, grouped by consumer repo), `json` (the full result, including the counts below), and `list` (one `repo:test-file` per line, for piping into a test runner).

Every consumer call site the walk considers ends in one of four states, and the command names the one it landed on:

- **measured**, a coverage map ingested from that repo says the test actually ran the consumer code. The strongest evidence, and it only exists where coverage has been ingested.
- **inferred**, no coverage, but the consumer's call graph or import graph reaches the call site from a test. The call graph is entered at the *symbol* the contract bound to, not the file, so a test that reaches an unrelated function in the same file is not recommended. The import fallback only knows files, so it is entered at the file; every row says which it was, in the `entry` field of its evidence.
- **none**, the consumer was analyzed and nothing reaches the call site. A real answer, not a failure: that code has no test guarding it.
- **unresolved**, the join could not determine an answer. Four causes, each reported by name: the consumer repo has no index, the contract never bound to a symbol, the bound symbol is no longer in the index, or the lookup itself failed.

An empty answer always says which of these produced it, so "no tests" is never ambiguous between "nothing guards this" and "we could not look". That holds in every format: the `table` format prints a `Could not determine` table listing the unresolved links with their reason, `json` carries the states and the unresolved rows, and `list` writes the explanation and the unresolved count to stderr so the piped list on stdout stays clean.

Results are capped per consumer and provider pair so one widely-called helper cannot flood the list; when the cap bites, the command prints how many it dropped and `--format json` carries the exact counts.

Use it three ways:

- **CLI**, `repowise workspace impacted-tests <repo:path>...`, the command above.
- **REST**, `GET /api/workspace/test-impact?repo=<alias>&file=<path>` (repeat `file` for several changed files), with the same fields as `--format json`. Field list: [contract matching reference](../reference/WORKSPACE_CONTRACTS.md#test-impact-over-rest).
- **Web UI**, a provider contract's page (`/workspace/contracts/detail`) ends in a **Tests to run** section: the tests grouped by consumer repo, each marked measured or inferred and saying whether the coverage map, the call graph or the import graph found it, and a **Could not determine** list naming the consumer file and the reason. A consumer contract has no such section, since tests are found on the consumer side.

---

## Architecture Conformance

Workspaces let you declare, in `.repowise-workspace.yaml`, which services are *allowed* to depend on which others, and then continuously check the live system graph against those rules. This is your team's **architecture lint**: the intended architecture, expressed as code, verified on every update.

### Declaring rules

Conformance rules live in a `conformance:` block in the workspace config (no separate file). Each rule has a `source` and a `target` *matcher* and an `allow` flag:

```yaml
repos:
  - path: web
    alias: frontend
    tags: [ui, edge]
  - path: services/db
    alias: db
    tags: [data]

conformance:
  rules:
    # Deny rules (allow defaults to false): the dependency is a violation.
    - source: frontend
      target: db
      description: The UI must call the API, never the database directly.
    - source: "*"
      target: legacy-payments
    # Tag-based: nothing in the "ui" tier may depend on the "data" tier...
    - source: "tag:ui"
      target: "tag:data"
    # ...except migrations, which are explicitly allowed (an exception).
    - source: migrations
      target: db
      allow: true
```

A **matcher** resolves against service nodes in the [system graph](#system-graph):

| Matcher form | Matches |
|--------------|---------|
| `*` | every service |
| `tag:<name>` | every service whose repo declares that tag (see `tags:` on each repo) |
| anything else | a glob over the node id, repo alias, and display name (`frontend`, `api::*`, `*-worker`) |

A rule with `allow: false` (the default) is a **deny** rule: a structural dependency from a matching source to a matching target is a violation. A rule with `allow: true` is an **exception** that whitelists an otherwise-denied edge. Only structural edges (HTTP, gRPC, event, package, db) are evaluated; behavioral co-change is never a dependency.

### Dependency cycles

Independently of any rules, conformance detects **circular dependencies** among services over structural edges (`A -> B -> ... -> A`). A cycle means the services cannot be built, deployed, or reasoned about independently. Cycle detection runs even with zero rules declared, so every workspace gets it. A cycle that closes only through an event edge still counts, since it couples message schemas and deploy order; each cycle lists the edge kinds on every leg (`leg_kinds`) and how many legs are asynchronous (`async_legs`).

### Using it

- **CLI**, `repowise workspace check` prints violations and cycles and exits non-zero when any are found, so it gates CI (the architecture lint):

  ```bash
  repowise workspace check                # human-readable report; exit 1 on findings
  repowise workspace check --format json  # raw report JSON (still exits 1 on findings)
  ```

  It recomputes from the persisted system graph, so editing rules and re-running picks them up without a full re-index.
- **REST**, `GET /api/workspace/conformance` returns the report from the most recent update (filterable by `repo`).
- **MCP**, `get_conformance` exposes violations and cycles to an agent. It is opt-in (`mcp.tools: ["+get_conformance"]`, see [MCP_TOOLS.md](../agent/MCP_TOOLS.md#get_conformance)). Without it, the `get_risk` PR-mode directive still gains `conformance_violations` and `dependency_cycles` blocks for the findings the diff's repo participates in.
- **Conformance view**, the web UI's Conformance page renders a **dependency-structure matrix (DSM)**: services on both axes, each filled cell a dependency tinted by transport, with rule violations ringed red and cycle cells amber. Governance panels list the violations and cycles. Violations also badge the offending edges on the [Live System Map](#live-system-map) (toggle **Conformance**), reusing the same additive overlay as the breaking-change guard.

---

## Architecture Metrics

Conformance and the cycle finder answer *per-relationship* questions (is this edge allowed, is this loop a cycle). Architecture metrics give the one *evaluative* read of the whole system: how coupled it is, where its architectural core is, and a single score you can track over time and compare across workspaces. These are the standard MacCormack / Baldwin / Sturtevant architecture-complexity metrics, computed deterministically over the system graph, no LLM. They use **structural edges only** (http / grpc / event / package / db); co-change is excluded.

### What it computes

- **Propagation cost**, the share of *other* services the average service can reach transitively through dependencies (0% = fully decoupled, 100% = everything reaches everything). The headline coupling number; lower is better.
- **Cyclic core**, the largest cyclic group of services (the largest strongly-connected component of the structural graph). Its size and ratio (core / services) describe how much of the system is tangled together.
- **Architecture type**, `core-periphery` when the core spans a meaningful fraction of the system, else `hierarchical`.
- **Per-service role**, each service is classified from its visibility profile:
  - **Core**, in the largest cyclic group (the architectural center).
  - **Shared**, high visibility fan-in, low fan-out: many services depend on it, it depends on few (a widely-used utility/library).
  - **Control**, high fan-out, low fan-in: it depends on many, few depend on it (an orchestrator / entry point).
  - **Peripheral**, lightly coupled in both directions.
- **Architecture score**, a deterministic 1-10 roll-up (matching the Code Health 1-10 convention) from propagation cost, core ratio, dependency-cycle count, and declared-rule violation count. Lower coupling and a smaller core score higher.

### Using it

- **CLI**, `repowise workspace metrics` prints the score, propagation cost, cyclic core, dependency-cycle count, and the per-role service breakdown. CI-friendly plain output; `--format json` emits the raw metrics.

  ```bash
  repowise workspace metrics                # human-readable summary
  repowise workspace metrics --format json  # raw metrics JSON
  ```

- **REST**, `GET /api/workspace/architecture` returns the workspace metrics plus the per-service roles. Computed at request time from the system graph (no separate artifact); the conformance violation count, if a report exists, is folded into the score.
- **MCP**, `get_architecture` gives an agent the score, propagation cost, core members, and role breakdown in one call, the system-structure read to consult before a cross-service refactor. It is opt-in, like `get_conformance` (`mcp.tools: ["+get_architecture"]`).
- **Web**, the **architecture score** appears as a stat on both the Conformance and System Map pages. The DSM header shows score / propagation cost / core size and tints each service's diagonal cell by its role, so the on-diagonal core block stands out. On the Live System Map, toggle **Core** to highlight the cyclic core, and the inspector shows any selected service's role and visibility profile.

---

## MCP Integration

Workspace init registers the MCP server with your editors (skip with `--no-editor-setup`). The MCP server is workspace-aware:

- **Default repo context**, a query without `repo` goes to the repo the client works in, else the primary repo. With stdio each client launches its own server, started in its project, so this just works. One shared HTTP daemon serving several projects learns each client's repo from its server URL: register `http://host:7338/mcp?repo=<alias>` per project (streamable HTTP only; SSE cannot carry it). Without `?repo=`, the daemon reads the client's MCP roots, best effort: not every client sends them, and the MCP spec deprecates them. When it falls back to the primary repo, the response says so in `_meta.default_repo_note`
- **Target routing**, `get_context`, `get_symbol`, `get_risk` and `get_health` send a path that only another repo has to that repo, and accept `<alias>:<path>` targets ([details](../agent/MCP_TOOLS.md#workspace-mode))
- **Cross-repo context**, single-repo tools add co-change and contract evidence from the other repos
- **Repo parameter**, most tools accept an optional `repo` parameter to target a specific repo. Four also accept `"all"` to query across the workspace: `get_overview` (the cross-repo topology), `search_codebase` (results from every repo), `get_dead_code` (findings from every repo) and `get_why` with a query (decisions from every repo). The other tools answer about one repo at a time; see [MCP_TOOLS.md](../agent/MCP_TOOLS.md#workspace-mode)
- **Opt-in workspace tools**, off by default and enabled with `mcp.tools` in `.repowise/config.yaml`: `get_blast_radius` ([Cross-Repo Blast Radius](#cross-repo-blast-radius)), `get_conformance` ([Architecture Conformance](#architecture-conformance)) and `get_architecture` ([Architecture Metrics](#architecture-metrics))

### One database for every repo (PostgreSQL)

On a server, every repo can be indexed into one database. With `REPOWISE_DB_URL` set, the workspace MCP server reads every member from that database instead of each repo's `.repowise/wiki.db`. Each member is matched to its row by checkout path, and each call reads only that repo's rows. A member not in the database yet answers "not indexed" until its first index lands, with no restart.

The workspace file is the whole declaration. Put it in a directory above the checkouts, index each checkout with the same `REPOWISE_DB_URL`, and start the server in the default repo:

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

Scoped tokens hold per repo: a token whose `repos` lists `app` (by alias or repository id) reaches `app` and is refused on `docs`.

---

## File Layout

After workspace init, your directory looks like:

```
my-workspace/
  .repowise-workspace.yaml        # Workspace config (repo list, default, settings)
  .repowise-workspace/            # Shared cross-repo data
    cross_repo_edges.json          # Co-change pairs and package deps
    contracts.json                 # Extracted API contracts and links
    system_graph.json              # Service-granular system graph + diagnostics
    breaking_changes.json          # Breaking provider changes vs the last index
    conformance.json               # Architecture rule violations + dependency cycles
    workspace.db                   # Workspace store: symbol and path index, components,
                                   # recent changes, per-repo health and freshness
  .claude/
    CLAUDE.md                      # Workspace-level CLAUDE.md for AI editors
  backend/
    .repowise/                     # Per-repo index, same as single-repo mode
  frontend/
    .repowise/
```

`workspace.db` is derived from each repo's own index and refreshed after every workspace update and whenever a repo is re-indexed, so deleting it is always safe: it is rebuilt the next time it is needed.

What lives in each repo's `.repowise/` is described in
[CONFIG.md](../reference/CONFIG.md#the-repowise-directory).

### What goes in `.gitignore`

Add these to your `.gitignore`:

```gitignore
.repowise/
.repowise-workspace/
.repowise-workspace.yaml
```

The workspace config and data are local: they can reference absolute paths and contain generated analysis that should be rebuilt per-machine.

When the workspace folder is a git repo or sits inside one, `repowise init .` adds `.repowise-workspace.yaml` and `.repowise-workspace/` (anchored to the folder) to that repo's `.git/info/exclude`, so `git status` stays clean without a shared `.gitignore` change. A path your `.gitignore` already covers is left alone. To share conformance rules with CI, commit the config once with `git add -f .repowise-workspace.yaml`; git then tracks it despite the exclude line.

---

## FAQ

### Can I add repos that live outside the workspace directory?

Yes. Use `repowise workspace add /path/to/external-repo`. The path is stored relative to the workspace root if possible, or as an absolute path otherwise.

### What happens if I run `repowise init` (without `.`) in a workspace?

It runs in single-repo mode for the current directory, ignoring the workspace. Use `repowise init .` from the workspace root to initialize or re-initialize the workspace.

### Can I have nested workspaces?

No. Repowise searches upward for `.repowise-workspace.yaml` and uses the first one it finds. Nested workspace configs are not supported.

### How do I update a workspace after code changes?

```bash
repowise update              # Update the primary repo
repowise update --workspace  # Update all workspace repos
repowise workspace update    # The same command
```

Each stale repo picks docs vs index-only the same way a single-repo update does, from its own `docs_enabled` (set at init) plus any override on the command. Repos with docs enabled regenerate their wiki (pages, diagrams, decisions) through the full docs path, so a workspace wiki stays as fresh as one you update repo by repo; the rest just refresh the index. Force docs everywhere with `repowise update --workspace --docs` (each repo needs an LLM provider/key, or pass `--provider`), or keep it index-only with `--no-docs`.

Or use watch mode for automatic updates:

```bash
repowise watch --workspace
```

### How do I re-run just the cross-repo analysis?

Cross-repo analysis runs during `repowise init .` and `repowise update --workspace`. An update re-runs it when any repo changed, or when the `contracts:` or `conformance:` block of `.repowise-workspace.yaml` changed with every repo up to date. Editing `service_bases` or `manual_links` re-links the stored contracts without re-reading any repo; the other `contracts:` settings re-extract every repo. `repowise init .` re-indexes every repo, so it is not the way to refresh this.

### Does the MCP server handle multiple repos?

Yes. A single MCP server instance serves all workspace repos. It uses lazy-loading with LRU eviction (max 5 repos loaded simultaneously) to manage memory. The default repo is always kept in memory. On a server where every repo lives in one database, see [One database for every repo](#one-database-for-every-repo-postgresql).

### Can I use `repowise` with git worktrees?

Yes, automatically. Running `repowise init` or `repowise update` inside a linked worktree detects the base checkout, seeds the worktree's index from it, and incrementally updates only the files that differ on your branch. No flags needed; `--seed-from <path>` and `--no-seed` exist as overrides. See [WORKTREES.md](WORKTREES.md).
