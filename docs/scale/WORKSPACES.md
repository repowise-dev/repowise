# Workspaces, Multi-Repo Support

A workspace joins several related repositories, so you can see which service calls which, what a change breaks in another repo, and which tests to run there. To make one, run `repowise init .` in the folder that holds the repos:

```bash
cd my-workspace
repowise init .
```

Each repo keeps its own docs, graph and search. The workspace adds the links between them: API contracts, package dependencies, files that change together, a map of services, and rules you can check in CI.

How the layer is built, and how to extend it, is in [architecture/workspace.md](../architecture/workspace.md).

---

## When to Use Workspaces

Use a workspace when your project spans multiple related git repositories:

- A **backend + frontend** in separate repos
- A **monorepo root** with standalone service repos alongside it
- **Microservices** that communicate over HTTP, gRPC, or message topics
- Any set of repos where you want to understand **cross-repo dependencies and co-change patterns**

A single repo needs no workspace. `repowise init` links the services inside it too, such as those of a monorepo ([what each one gives you](#single-repo-vs-workspace)).

---

## Quick Start

Put related repos under a common parent directory. The parent can itself be a git repo (a monorepo with sub-repos).

```
my-workspace/
  backend/          # git repo
  frontend/         # git repo
  shared-libs/      # git repo
```

Then run `repowise init .` in the parent directory:

1. It finds the git repositories up to 3 levels deep. Linked git worktrees are skipped.
2. It opens a plan screen with every repo selected and documentation built from code. Press `r` to choose the repos and the primary repo (the default for MCP queries), or `m` to add a model.
3. It indexes each repo, runs the cross-repo analysis, and registers the MCP server with your editors.

To skip the screen:

| Flag | What it takes | Primary repo |
|------|---------------|--------------|
| `--repos api,web` | Only those repos, by alias, directory name or relative path | The first one listed |
| `--yes`, `--all` or a piped stdin | Every repo | The repo you ran from, or else the one with the most tracked files |

An existing workspace keeps its primary. Picking fewer repos on a re-run keeps the others: an interactive run asks before dropping them, and `--yes` never drops them.

If you run `repowise init` inside one repo that sits next to other git repos, only that repo is indexed, and a note names the command for the workspace. `--no-workspace` hides the note.

Then look around:

```bash
repowise status --workspace           # workspace status
repowise workspace list               # repos and index state
repowise serve                        # web UI
repowise search "authentication flow" # search across repos
```

---

## How It Works

A workspace is a directory containing multiple git repositories, tied together by a config file (`.repowise-workspace.yaml`) and a shared data directory (`.repowise-workspace/`). Each repo is indexed into its own `.repowise/wiki.db`, the same format as single-repo mode, and the workspace layer adds cross-repo analysis on top.

### Single-Repo vs Workspace

| Feature | Single repo | Workspace |
|---------|-------------|-----------|
| Docs, graph, search | Yes | Yes, for each repo |
| Files that change together | Within the repo | Within and across repos |
| HTTP, gRPC, socket and topic contracts | Between the services of the repo | Between services, within and across repos |
| Database table contracts | No | Yes |
| Package dependencies | The third-party packages it declares | Also which repo uses a package of another |
| [What runs](#what-runs) | The **Services** view of the Knowledge Graph page, when parts of the repo are connected | The [System Map](#live-system-map) |
| Rules between services (`repowise workspace check`) | No | Yes |
| MCP | One server for the repo. `get_context` names the callers of a route, and `get_change_risk` those that lose their route in a change | One server for all repos, with callers and tests in the other repos |

In a single repo, contracts are on by default and set by [`contracts.in_repo`](../reference/CONFIG.md#the-contracts-block).

---

## Workspace Commands

Run these from anywhere inside the workspace. Flags and examples for each are in the [CLI reference](../reference/CLI_REFERENCE.md#workspace-commands).

| Command | What it does |
|---------|--------------|
| `repowise init .` | Initialize the workspace: scan for repos, select, index (`--no-prose` for a free structure-only wiki, `-x` to exclude globs) |
| `repowise workspace list` | Repos in the workspace with their index status |
| `repowise workspace add <path>` | Add and index a repo, documentation built from code (`--alias`, `--docs` for model-written, `--no-docs`, `--no-index`) |
| `repowise workspace remove <alias>` | Remove a repo from the workspace (files are not deleted) |
| `repowise workspace scan` | Find repos not yet added |
| `repowise workspace set-default <alias>` | Change the default repo for MCP queries |
| `repowise workspace diagnostics` | Explain the contract link count ([Extraction Diagnostics](#extraction-diagnostics)) |
| `repowise workspace check` | Architecture lint, exits non-zero on findings ([Architecture Conformance](#architecture-conformance)) |
| `repowise workspace metrics` | Propagation cost, cyclic core, service roles, 1-10 score ([Architecture Metrics](#architecture-metrics)) |
| `repowise workspace impacted-tests <repo:path>...` | Tests in consumer repos to run for a provider change ([Cross-Repo Test Impact](#cross-repo-test-impact)) |

The report commands take `--format table|json` (`impacted-tests` also takes `list`). `--json` is a deprecated alias.

---

## Cross-Repo Intelligence

When a workspace has two or more repos, repowise runs three kinds of cross-repo analysis. Each repo also gets its own [external systems](#external-systems) registry.

### Co-Change Detection

Git history across repos shows files that change together in the same time window, such as `backend/api/routes.py` and `frontend/src/api/client.ts`. Use it to find implicit dependencies between repos, such as the frontend files to check when a backend API changes.

A work session (one author's commits within 24 hours of each other) that touches more than 10 repos, such as a template sync or a version bump, is treated as a sweep and links nothing.

### API Contract Extraction

repowise reads HTTP routes, gRPC services, database tables, message topics and socket events from source, then matches providers (servers) with consumers (clients) across repos. It reads routes from more than 30 web frameworks.

**HTTP routes and calls:**

| Language | Providers (routes served) | Consumers (calls made) |
|----------|---------------------------|------------------------|
| JS / TS | Express, Hono, Fastify, Koa, hapi, Elysia, NestJS, Next.js App Router and `pages/api`, Remix | `fetch`, axios, ky, got, ofetch, Angular `HttpClient`, AngularJS `$http`, jQuery `$.ajax` / `$.get` / `$.getJSON` / `$.post`, request, superagent, needle, HTTP-named wrappers, thin wrappers |
| Python | FastAPI, Flask, Django, Django REST framework, aiohttp | requests, httpx, aiohttp (through wrappers), Locust |
| PHP | Laravel | Guzzle, Laravel `Http` |
| Java / Kotlin | Spring, JAX-RS, Micronaut, Ktor, Javalin | Feign, Spring `@HttpExchange`, `WebClient`, `RestClient`, `RestTemplate`, `java.net.http`, Apache HttpClient, MicroProfile REST Client, Ktor |
| Go | gin, echo, chi, fiber, gorilla/mux, net/http | net/http |
| C# | ASP.NET (attribute routing and minimal APIs) | HttpClient (typed, named and wrapper clients), Refit, YARP `MapForwarder`, UnityWebRequest, Best.HTTP |
| Ruby | Rails (`config/routes.rb`), Sinatra, Grape | HTTParty, RestClient, Faraday, Net::HTTP |
| Rust | Axum and Actix `.route(...)`, Actix `web::resource(...)`, Actix and Rocket route macros (`#[get("/path")]`), under the prefixes of Axum `.nest`, Actix `web::scope` and Rocket `.mount`, across files | reqwest |
| Apex | `@RestResource` classes | `HttpRequest` callouts |
| C# (Azure Functions) | `[HttpTrigger]` routes under `/api` | |
| Any | OpenAPI 3.x and Swagger 2.0 documents | |

- Routes and calls in test code are left out.
- An OpenAPI route includes the path of the document's `servers` URL, or `basePath` in Swagger 2.0.
- Client calls in a `.vue` or `.svelte` component are read as TypeScript.
- When a JS, TS or Python helper of your own makes the request, the contract appears at each call to the helper, with the path that call gives ([how](../architecture/workspace.md#http-route-prefixes-and-client-bases)).

**Database tables:**

| Language | Providers (tables declared) | Consumers (tables queried) |
|----------|-----------------------------|----------------------------|
| SQL | `CREATE TABLE` / `VIEW` / `MATERIALIZED VIEW`, `ALTER TABLE` | |
| JS / TS | Prisma, TypeORM, Sequelize, Drizzle, Knex migrations | SQL strings, Knex queries |
| Python | SQLAlchemy, SQLModel, Django, Alembic | SQL strings |
| PHP | Eloquent, Laravel migrations | SQL strings, `DB::table`, calls on Eloquent models |
| Java / Kotlin | JPA | SQL strings, MyBatis XML mappers and annotations |
| Go | | SQL strings |
| C# | EF Core models and migrations | SQL strings |
| Ruby | ActiveRecord | SQL strings |
| C / C++ | | SQL strings |
| Rust | | SQL strings (sqlx, rusqlite, tokio-postgres) |

**gRPC, topics and sockets:**

| Type | Providers | Consumers |
|------|-----------|-----------|
| gRPC | `.proto` service definitions, plus Go, Java, Python, C#, TypeScript and NestJS `@GrpcMethod` servers | gRPC client stubs (Go: `NewXServiceClient(...)`, or any `NewXClient(...)` in a file that imports gRPC, Connect or a generated package) |
| Topics | Kafka (Spring, kafka-clients, kafkajs, kafka-python, aiokafka, confluent-kafka, sarama, kafka-go, franz-go), RabbitMQ (Spring AMQP, amqplib, pika, php-amqplib, Go amqp), NATS, Redis pub/sub and streams, BullMQ / Bull, Temporal task queues, SQS and SNS, Azure Service Bus (C#), NestJS `ClientProxy`, MassTransit, Laravel job dispatch | The matching workers, listeners and subscribers, plus RabbitMQ queue bindings |
| Topics: C# integration events | Publishing an `IntegrationEvent` subclass the repo declares | `AddSubscription<T, TH>()`, `Subscribe<T, TH>()`, `IIntegrationEventHandler<T>` |
| Topics: JMS | Spring `JmsTemplate` / `JmsMessagingTemplate` sends | `@JmsListener`, `receive` / `receiveAndConvert`, `DefaultMessageListenerContainer` |
| Topics: Dapr | `PublishEventAsync` (C#), `publishEvent` (Java), `pubsub.publish` (JS/TS), `publish_event` (Python), `PublishEvent` (Go) | `[Topic]` (C#), `@Topic` (Java), `pubsub.subscribe` (JS/TS), `@app.subscribe` (Python), `Subscription` literals (Go), `/dapr/subscribe` responses, `kind: Subscription` manifests |
| Socket / WebSocket | SignalR `MapHub`, FastAPI `@app.websocket`, `ws` `WebSocketServer`, NestJS `@WebSocketGateway`, socket.io `emit`, Laravel broadcast events, Pusher `trigger` | .NET `ClientWebSocket`, SignalR clients, NativeWebSocket, WebSocketSharp, browser/Node `WebSocket`, socket.io `on` / `@SubscribeMessage`, Laravel Echo, pusher-js `bind` |

**How they match.** A name is read when it is a literal or a constant the same file assigns once. A name built at runtime is skipped, not guessed. HTTP routes match on their full path, with router prefixes added first. A unique match is an **exact** link and an ambiguous one a lower-confidence **candidate** link. The rules for each transport are in the [contract matching reference](../reference/WORKSPACE_CONTRACTS.md), including which brokers can link to each other ([Topics and queues](../reference/WORKSPACE_CONTRACTS.md#topics-and-queues)).

**Tables from SQL strings** are less certain than those an ORM declares, and get removal checks only at table level. Rust queries are read from strings, `const` and `static` text and macros such as `sqlx::query!`. Diesel and SeaORM queries hold no SQL text and are not read. How each language's strings are read is in [Tables](../architecture/workspace.md#tables).

Over REST, `GET /api/workspace/contracts` lists contracts and links (filter by `contract_type`, `repo`, `role`), and `GET /api/workspace/contracts/detail` returns one contract with its schema.

**Tuning extraction** via the `contracts:` block in `.repowise-workspace.yaml`:

```yaml
contracts:
  detect_http: true
  detect_grpc: true
  detect_socket: true
  detect_topics: true
  detect_data: true
  # Directory-name regex (full match, ignoring case) marking a .NET project whose
  # types are MassTransit messages. The default is shown. Widen it to match your
  # own project naming, e.g. '(?:.+\.)?contracts?' to accept singular names too.
  contract_project_pattern: '(?:.+\.)?contracts'
  # Map a consumer base token or absolute host to the repo it targets. Most
  # names are found without this, from compose, Kubernetes, Spring and Aspire
  # config (see WORKSPACE_CONTRACTS.md, "Service names"). An entry here always wins.
  service_bases:
    API_BASE: backend          # ${API_BASE}/... -> the "backend" repo
    api.example.com: backend    # https://api.example.com/... -> "backend"
  # Extra globs to skip (added to the built-in test/spec defaults).
  exclude_globs:
    - "generated/**"
  # Maven modules that are published although no pom says so, as globs over
  # groupId:artifactId. They add to the modules whose poms deploy.
  published_maven_modules:
    - "com.acme:*-client"
```

Test files are skipped, except spec files such as `openapi.yaml` and `.proto`, which are always read. Calls to a third-party host (Stripe, Formspree) are not matched and show as `external_host` in the diagnostics. A public host of your own, such as `https://api.example.com`, links when enough of its calls match one repo's routes. To be sure, map it in `service_bases`.

Changing `contract_project_pattern` re-reads every repo. How MassTransit messages are matched is in [architecture/workspace.md](../architecture/workspace.md#masstransit).

### Package Dependency Scanning

repowise reads package manifests to detect when one repo depends on another: `package.json`, `composer.json`, `pyproject.toml`, `Cargo.toml`, `go.mod`, `.csproj`, `CMakeLists.txt` and Maven `pom.xml`. A dependency links through a local path into a sibling repo, or a package name that exactly one sibling repo publishes. No build tool runs and nothing is downloaded. Details are in the [contract matching reference](../reference/WORKSPACE_CONTRACTS.md#package-matching).

---

## External Systems

Every indexed repo, in a workspace or not, also keeps a list of the third-party packages its manifests declare, with version, category (`framework`, `service`, `tool` or `library`) and the manifest each came from. See it in the **Packages** tab on a repo's Architecture page, or at `GET /api/repos/{repo_id}/external-systems/summary`. It lists declared packages only, so transitive dependencies are not in it. The manifests read are in [Third-party packages](../architecture/build-units.md#third-party-packages).

---

## System Graph

The system graph is one map of your services and the links between them. Every cross-repo view reads it. It is rebuilt on every `repowise update --workspace` and saved to `.repowise-workspace/system_graph.json`.

**A node is a service, not a repo.** A monorepo with three services shows three nodes. A service is a package with a folder of its own (`package.json`, `.csproj`, `go.mod`, `pom.xml`, `Cargo.toml` and the like), or a folder with a `Dockerfile` and code. Test, example, vendored and tooling folders are not services. A repo with none of these is one node.

**A service has one name** in every view and rule: the last part of its package's name, else its folder. `github.com/acme/shop/checkout` is `checkout`.

**An edge says that `source` depends on or calls `target`.** Its kind says how:

| Kind | Family | Meaning |
|------|--------|---------|
| `http`, `grpc`, `socket`, `event` | `runtime` | One service calls the other or reads its messages |
| `db` | `data` | A service uses tables another one defines |
| `package` | `build` | A code or package dependency |
| `co_change` | `history` | Files that change together. Kept apart from the rest, so "these change together" never reads as "these call each other" |

A dependency between two packages of the same repo is not an edge. The graph lists these apart, in `declared_packages`: what each manifest declares, with both packages and their folders. They do not change the architecture score, cycles, dependency rules or blast radius.

Each edge also carries a match type (`exact`, `candidate`, `manual` or `inferred`), a confidence and pointers to its evidence.

**Large estates are grouped.** Past 40 services, the map groups them by shared alias prefix (`ordering.api`, `ordering.worker`), then by how they call each other. Set a group yourself with a repo tag: `tags: [group:checkout]`.

Fetch the graph with `GET /api/workspace/system-graph`, or explore it in the [Live System Map](#live-system-map). The naming rules and every edge field are in [architecture/workspace.md](../architecture/workspace.md#system-graph-and-its-adjacency).

### What runs

The system graph is about code. The **run view** is about programs: what your deploy files start, and what each program talks to. It is saved to `.repowise-workspace/run_view.json` on every workspace update and read with `GET /api/workspace/run-view`. A single repo has its own at `GET /api/repos/{repo_id}/run-view`.

| Kind | What it is |
|------|------------|
| `app`, `worker`, `job`, `gateway` | A program built from code in the workspace. `job` has a schedule, `gateway` forwards paths to several programs |
| `client` | Code that calls a service and that no deploy file starts, such as a mobile app |
| `topic` | A message topic, with who publishes to it and who it is delivered to |
| `store` | A database, cache or broker the deploy files start |
| `outside` | A public host the code or the configuration names |
| `unplaced` | An image a deploy file starts that is neither code of the workspace nor a known store |

Programs come from compose files, Kubernetes manifests, Procfiles and [other files](../reference/WORKSPACE_CONTRACTS.md#what-the-deploy-files-run). Each program and link lists the files it was read from, so you can check it. A link marked `guess` could belong to another program that runs the same folder.

Hosts set only outside the repository, such as in a secret store, and programs that run once and end are left out. The full list is in [Run view](../architecture/workspace.md#run-view).

### Manual links

When a dependency cannot be detected, declare it in `.repowise-workspace.yaml`. For example, a C/C++ `server` repo may build against a sibling `shared` headers repo without an exported package:

```yaml
contracts:
  manual_links:
    - from_repo: server
      to_repo: shared
      contract_type: package
      contract_id: package::shared
```

Use workspace aliases for the repos, then run `repowise update --workspace`. The edge points from `from_repo` to `to_repo`. Add `from_role: provider` to reverse it. The link shows as `manual` and counts in conformance checks. Nothing verifies it, so remove it when it stops being true. The other contract types are in the [contract type to edge kind mapping](../reference/WORKSPACE_CONTRACTS.md#how-a-contract-and-a-link-were-made).

---

## Extraction Diagnostics

When the cross-repo link count looks low, diagnostics say why: per repo and contract type, how many providers and consumers were found, which consumers went unmatched and why, and which providers have no consumer.

```bash
repowise workspace diagnostics                # human-readable report
repowise workspace diagnostics --format json  # raw JSON
repowise workspace diagnostics --repo api     # limit to one repo
```

The report covers:

- **Provider / consumer counts** per repo, by contract type.
- **Unmatched consumers**, one row per file, contract id and reason (`sites` says how many places in the file make the call). `unmatched_counts` holds the figure the CLI, the Contracts page and the estate report all show: `total`, split `by_type` (`http` calls, `data` table reads), with calls to `outside_hosts` counted apart. By reason:
  - `no_provider`: no provider anywhere declares a matching route, service, topic or table.
  - `unlinked`: a provider with a matching id exists in another service, but no link formed. Worth inspecting.
  - `external_host`: the call targets a third-party host that is not a workspace service.
  - `ambiguous_provider`: two or more repos serve the route and nothing names one. Add a `contracts.service_bases` entry for its host or base, or a `manual_links` entry.
- **Calls with no route** (`missing_route` on an unmatched row). An unmatched call is not proof of a mistake, so this is set only when every fact agrees: the calls beside it reach one repo, all of that repo's routes were read, none could answer the call under any method, and the last word of the path is written nowhere in that repo's code. It names the repo and the commit it was compared with, the function that makes the call, and whether anything uses that function (`unused`, `used`, `tests_only`, or `unknown` when it cannot be proven). Every other call stays unmatched with nothing more said. The Contracts page lists these calls first, and the workspace's **Do next** has one step for them.
- **In-service consumers** (`in_service_consumers`, reason `internal_only`): the only matching provider is in the same repo and service. They are served, so they are counted apart.
- **Orphan providers**: endpoints no repo consumes.
- **Weak links**: matched links below the confidence threshold.
- **Extraction coverage**: how many contracts came from the parsed index (`index`) versus text patterns (`regex`), and how many HTTP calls were found but not resolved. The headline is HTTP calls linked to another service (`http_consumers_linked`, `http_link_coverage`). Files that make network calls through a client repowise does not read lower the coverage figure, so it is a floor on what was missed.

The same data is at `GET /api/workspace/diagnostics` and in the system graph's `diagnostics` block.

---

## Web UI

Start the web server with `repowise serve`. In a workspace, the sidebar adds these pages. Each repo is listed under **Repositories** with its own pages.

| Page | What it shows |
|------|---------------|
| **Overview** (`/workspace`) | What the workspace is, what changed and what to do next ([below](#overview-and-workspace-report)) |
| **System Map** (`/workspace/system-map`) | Services and how they connect ([below](#live-system-map)) |
| **Conformance** (`/workspace/conformance`) | The [architecture score](#architecture-metrics), which service depends on which, broken [rules](#architecture-conformance) and cycles |
| **Contracts** (`/workspace/contracts`) | [Breaking changes](#breaking-change-guard), then what needs attention (calls with no route first, then other unmatched calls and providers with no caller), the matched links, and every contract with search and filters |
| **Co-Changes** (`/workspace/co-changes`) | File pairs in different repos that change together, strongest first |
| **Workspace report** (`/workspace/report`) | The last seven days on one page, to pass on |
| **Setup** (`/workspace/setup`) | The setup steps of each repo |

### Overview and Workspace report

The **Overview** is the page to come back to:

- **What the workspace is**, in a few sentences, beside a picture of how the repositories connect.
- **What changed** since your last visit, or in 7 or 30 days: the work that spanned repositories, with its changes in each one.
- **Do next**: three steps, those that reach across repositories first. **All next steps** opens the full list, and a repository's step has a prompt for your agent.
- **Repositories**: each with its health, its changes, what it connects to, and a button when it needs an index or a sync.

The **Workspace report** holds seven days of changes, the next steps with the main owner of the file, health against a week ago, and what could not be read. Copy it as a message or save it as a PDF. For the full evidence, run [`repowise report estate`](../reference/CLI_REFERENCE.md#repowise-report-estate-path).

**A model writes two texts**: what the workspace is, and the work that spanned repositories. Opening either page asks the primary repo's model for the text that is missing, in one call. The text is kept in `.repowise-workspace/briefings.json` and reused. The first is written again when the repositories or their links change, the second also when the changes in the window do.

- **What the model is sent** for them: the names of the repositories, the first two sentences of each one's overview page, the links between them, and the titles and one-line summaries of their changes. No source code.
- **Without the text**, the Overview says which repository calls or uses which, and shows how many changes each repository has, with the newest one for the first five. No text is asked for when the primary repo has no model configured, with `REPOWISE_OFFLINE` set, with `changes.summaries: false` in the primary repo, or when no links between repositories were found.
- **Each repo's change summaries are separate.** They read excerpts of diffs and follow that repo's own [`changes.summaries`](../reference/CONFIG.md). They run after an update, and these pages can start them when one of a repo's newest 50 changes has none.

When every repo's model is local, all of this stays on your machine.

### Live System Map

The System Map answers what a service is connected to and what a change to it can affect. It reads the [system graph](#system-graph), so it is current as of the last update.

- **Search** (`/` or Ctrl/Cmd+K) finds a service, a system or a route, and opens it.
- **The map** stands in bands. Of the connected services, those no caller was found for are at the top, titled **Front** when a web app or a gateway stands there, then the services they reach, then data and queues. A part says what kind it is under its name. A message runs from its publisher to its reader, and the key under the map explains the lines, such as the dash of a likely match to check.
- **Filters** above the map turn kinds of parts and kinds of links on and off. Package links, equal table names and shared history start hidden, except that package links show when no call, message or data link joins the parts. One of these with more than 200 lines is not drawn, and the panel of each part still lists it.
- **The panel of the selected part** lists **Called by**, **Calls**, **Data and queues** and what else links to it. Open a row for each route with the file and line of the call and of the code that serves it. The part and its files link to the pages of their own repository. It also says how many files of the repository could not be read.
- **What if this changes?** walks the [blast radius](#cross-repo-blast-radius) step by step, and **Follow a request** walks the calls, messages and data links onward. Steps can be missing, because not every connection is found.
- **Outside systems** are a folded row of names near the foot of the map, with several hosts of one company as one name. With many of them, **Show all** opens the row, and each becomes a part. They are the ones whose address was found in code: one used only through its own package can be missing.
- **Too large to read?** With more than 80 linked parts or 200 links, the page lists systems, most used first. Open one to see its direct neighbours. A `group:` tag, a shared name family or links decide which services form a system.
- **A table** of the services, those with a link first. A long one starts short, with a button for the rest.

When the run view finds at least two connected services, the map shows what your deploy files start instead: services, workers and jobs, the topics and stores between them, and the outside systems they call. It is read from files, not from a live system. A link worded as likely could belong to another program on the same folder.

"No connection found yet" is a gap in what was read, not proof that nothing calls the service. The selection is in the URL, so you can share a view.

---

## Cross-Repo Blast Radius

Blast radius answers **if I change this service, which downstream services and repos are exposed?** It walks the [system graph](#system-graph) from a provider back to its consumers and ranks every reachable service.

- **Structural** edges (http, grpc, socket, event, package, db) count at full weight and appear under **will break**. That means structural reach, not certain runtime failure.
- **Behavioral** co-change edges count at half weight and appear as **may drift**.

Each impacted service carries its `distance` (hops) and `score` (0-1, nearer and structural ranks higher).

Use it three ways:

- **REST**: `GET /api/workspace/blast-radius?target=<node-id-or-repo>&max_depth=3&include_behavioral=true`. `target` is a node id (`repo` or `repo::service/path`) or a repo alias (all its services).
- **MCP**: the opt-in `get_blast_radius` tool (workspace mode, `mcp.tools: ["+get_blast_radius"]`). The `get_risk` PR-mode directive also adds `will_break_consumers` and `missing_cross_repo_cochanges`.
- **System Map**: select a service and press **What if this changes?** It follows structural edges only.

---

## Breaking-Change Guard

The breaking-change guard answers **did a provider contract change incompatibly?** On every `repowise update --workspace`, new contracts are compared with the previous index. Each finding lists the consumer files linked to that endpoint. That proves the consumer calls the endpoint, not that it uses the changed field.

| Kind | Severity | Fires when |
|------|----------|-----------|
| `removed_endpoint` | breaking | A service no longer provides a route or gRPC method it had, even when another repo serves the same path. A topic or table counts once no repo declares it |
| `removed_field` | breaking (response) / warning (request) | A request or response field disappeared |
| `field_type_changed` | breaking | A field's type changed (e.g. `string -> int64`) |
| `field_number_changed` | breaking | A proto field's wire number changed |
| `field_required` | breaking | A request field became required, or a new required request field was added |
| `field_required_relaxed` | breaking | A required OpenAPI response field became optional |
| `field_nullability_changed` | breaking | An OpenAPI request stopped accepting null, or a response started allowing null |
| `field_enum_changed` | breaking | An OpenAPI request enum lost values, or a response enum gained values |
| `schema_comparison_uncertain` | warning | The schema source or the selected response changed, so fields were not compared |

Field-level comparison covers proto, signatures and a supported subset of OpenAPI `3.0.x` to `3.2.x`. Anything outside it becomes a `schema_comparison_uncertain` warning, never a false removal. The boundary is in the [contract matching reference](../reference/WORKSPACE_CONTRACTS.md#openapi-comparison-boundary).

Only repos read in both runs are compared. A member whose index is missing or cannot be opened is left out with a warning in the log, not reported as removed.

Compatible changes stay quiet, such as an optional request field, a widened request enum, an extra response field, or a new endpoint. A rename reads as a removal plus an addition.

Use it three ways:

- **REST**: `GET /api/workspace/breaking-changes` returns the report from the latest update (filter by `repo` or `severity`).
- **MCP**: the `get_risk` PR-mode directive's `breaking_changes` block lists incompatibilities and warnings with the exposed consumers across repos.
- **Web**: the Contracts page lists each change with its severity and the exposed consumers. Warnings never mark a consumer.

---

## Cross-Repo Test Impact

Test impact answers **I changed this provider file, which tests in the other repos should I run?** It follows the matched contract links to each consumer, then finds the tests in that consumer's index that reach the call site.

```bash
repowise workspace impacted-tests backend:app/routers/users.py
```

Formats: `table` (default, grouped by consumer repo), `json` (the full result with counts), and `list` (one `repo:test-file` per line, for a test runner).

Each consumer call site ends in one of four states:

- **measured**: coverage ingested from that repo shows the test ran the consumer code.
- **inferred**: no coverage, but the call graph (from the bound symbol) or import graph (from the file) reaches the call site from a test. The `entry` field says which.
- **none**: nothing reaches the call site, so no test guards it.
- **unresolved**: no answer, with the reason named (no consumer index, the contract never bound to a symbol, the symbol left the index, or the lookup failed).

An empty answer always says which state produced it. `table` prints a `Could not determine` table, `json` carries the unresolved rows, and `list` writes the explanation to stderr so stdout stays clean. Results are capped per consumer and provider pair, and the command prints how many it dropped.

Use it three ways:

- **CLI**: `repowise workspace impacted-tests <repo:path>...`.
- **REST**: `GET /api/workspace/test-impact?repo=<alias>&file=<path>` (repeat `file` for several files), with the same fields as `--format json` ([field list](../reference/WORKSPACE_CONTRACTS.md#test-impact-over-rest)).
- **Web UI**: a provider contract's page (`/workspace/contracts/detail`) ends in a **Tests to run** section grouped by consumer repo, plus a **Could not determine** list.

---

## Architecture Conformance

Declare in `.repowise-workspace.yaml` which services may depend on which others, and repowise checks the system graph against those rules on every update.

### Declaring rules

Rules live in a `conformance:` block. Each has a `source` and `target` matcher and an `allow` flag:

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

| Matcher form | Matches |
|--------------|---------|
| `*` | every service |
| `tag:<name>` | every service whose repo declares that tag (see `tags:` on each repo) |
| anything else | a glob over the node id, repo alias, and display name (`frontend`, `api::*`, `*-worker`) |

`allow: false` (the default) makes a **deny** rule, so a matching dependency is a violation. `allow: true` is an **exception** that permits an otherwise denied edge. Only structural edges (HTTP, gRPC, socket, event, package, db) are checked, never co-change.

Write a service's name as the map shows it. A rule that uses its folder name still works, and `workspace check` prints the name to write now. When a name could mean two services, a rule that forbids covers both, a rule with `allow` covers neither, and a warning says so. Use the id (`shop::libs/internal-sdk`) to settle it. [How moved names are followed](../architecture/workspace.md#conformance-rules-when-a-services-name-moves).

A rule that names a repo covers each of its services, so it also applies to links between two services of that repo.

### Dependency cycles

Even with no rules, conformance reports **circular dependencies** among services over structural edges (`A -> B -> ... -> A`). A cycle through an event edge still counts. Each cycle lists the edge kind of every leg (`leg_kinds`) and how many legs are asynchronous (`async_legs`).

### Using it

- **CLI**: `repowise workspace check` prints violations and cycles and exits non-zero when any are found, so it can gate CI. It reads the saved system graph, so rule edits apply without a re-index.

  ```bash
  repowise workspace check                # human-readable report; exit 1 on findings
  repowise workspace check --format json  # raw report JSON (still exits 1 on findings)
  ```

- **REST**: `GET /api/workspace/conformance` returns the latest report (filter by `repo`).
- **MCP**: the opt-in `get_conformance` tool (`mcp.tools: ["+get_conformance"]`, see [MCP_TOOLS.md](../agent/MCP_TOOLS.md#get_conformance)). Without it, the `get_risk` PR-mode directive still adds `conformance_violations` and `dependency_cycles` for the diff's repo.
- **Conformance view**: a dependency-structure matrix (DSM) of services, with violations ringed red and cycles amber, plus lists of each. It also lists the rules that match no service or use a service's earlier name.

---

## Architecture Metrics

Architecture metrics give one read of the whole system: how coupled it is, where its core is, and a score to track over time. They are the MacCormack / Baldwin / Sturtevant architecture-complexity metrics, computed over structural edges only (no co-change, no LLM).

### What it computes

- **Propagation cost**: the share of other services the average service reaches through dependencies (0% decoupled, 100% everything reaches everything). Lower is better.
- **Cyclic core**: the largest cyclic group of services, with its size and ratio to all services.
- **Architecture type**: `core-periphery` when the core is a meaningful share of the system, else `hierarchical`.
- **Per-service role**:
  - **Core**: in the largest cyclic group.
  - **Shared**: many services depend on it, it depends on few.
  - **Control**: it depends on many, few depend on it.
  - **Peripheral**: lightly coupled both ways.
- **Architecture score**: a 1-10 roll-up from propagation cost, core ratio, cycle count and rule violation count. Higher is better. Every view shows its coverage beside it, for example "calls, events or shared data link 5 of 8 services". A dependency that was not detected could lower the score, so compare two scores only at similar coverage.

### Using it

- **CLI**: `repowise workspace metrics` prints the score, its coverage, propagation cost, cyclic core, cycle count and role breakdown.

  ```bash
  repowise workspace metrics                # human-readable summary
  repowise workspace metrics --format json  # raw metrics JSON
  ```

- **REST**: `GET /api/workspace/architecture` returns the metrics and per-service roles, computed at request time. The conformance violation count, if a report exists, feeds the score.
- **MCP**: the opt-in `get_architecture` tool (`mcp.tools: ["+get_architecture"]`) returns score, propagation cost, core members and roles, useful before a cross-service refactor.
- **Web**: the score shows on the Conformance page. The DSM tints each service by role.

---

## MCP Integration

Workspace init registers the MCP server with your editors (skip with `--no-editor-setup`). The server is workspace-aware:

- **Default repo**: a query without `repo` goes to the repo the client works in, else the primary repo. On one shared HTTP daemon, register `http://host:7338/mcp?repo=<alias>` per project ([details](../agent/MCP_TOOLS.md#workspace-mode)).
- **Target routing**: `get_context`, `get_symbol`, `get_risk` and `get_health` send a path only another repo has to that repo, and accept `<alias>:<path>` targets ([details](../agent/MCP_TOOLS.md#workspace-mode)).
- **Cross-repo context**: single-repo tools add co-change and contract evidence from the other repos.
- **Repo parameter**: most tools take an optional `repo`. Four also accept `"all"`: `get_overview` (cross-repo topology), `search_codebase`, `get_dead_code` and `get_why` with a query. See [MCP_TOOLS.md](../agent/MCP_TOOLS.md#workspace-mode).
- **Opt-in workspace tools**, enabled with `mcp.tools` in `.repowise/config.yaml`: `get_blast_radius` ([Cross-Repo Blast Radius](#cross-repo-blast-radius)), `get_conformance` ([Architecture Conformance](#architecture-conformance)) and `get_architecture` ([Architecture Metrics](#architecture-metrics)).

### One database for every repo (PostgreSQL)

On a server, every repo can be indexed into one database. With `REPOWISE_DB_URL` set, the workspace MCP server reads every member from that database instead of each repo's `.repowise/wiki.db`, matched by checkout path. A member not indexed yet answers "not indexed" until its first index lands, with no restart. Repositories with the same file paths each keep their own pages, versions and notes.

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

Scoped tokens hold per repo. A token whose `repos` lists `app` reaches `app`, is refused on `docs`, and gets answers that leave out other members' files. `repo="all"`, workspace chat, the workspace-wide MCP tools, the workspace pages and the `GET /api/workspace` routes need a token that lists every member. Syncing or removing a member through `/api/workspace` needs a token without `repos`. What happens when members change is in [architecture/workspace.md](../architecture/workspace.md#serving-a-workspace-that-another-process-updates).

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
    run_view.json                  # What the deploy files start and what it talks to
    breaking_changes.json          # Breaking provider changes vs the last index
    conformance.json               # Architecture rule violations + dependency cycles
    briefings.json                 # Text a model wrote about the workspace
    workspace.db                   # Workspace store: symbol and path index, components,
                                   # recent changes, per-repo health and freshness
  .claude/
    CLAUDE.md                      # Workspace-level CLAUDE.md for AI editors
  backend/
    .repowise/                     # Per-repo index, same as single-repo mode
  frontend/
    .repowise/
```

`workspace.db` is rebuilt from each repo's index after every workspace update and re-index, so deleting it is always safe. What lives in each repo's `.repowise/` is described in [CONFIG.md](../reference/CONFIG.md#the-repowise-directory).

### What goes in `.gitignore`

Add these to your `.gitignore`:

```gitignore
.repowise/
.repowise-workspace/
.repowise-workspace.yaml
```

The workspace config and data are local. They can hold absolute paths and analysis that each machine rebuilds.

When the workspace folder is a git repo or sits inside one, `repowise init .` adds `.repowise-workspace.yaml` and `.repowise-workspace/` to that repo's `.git/info/exclude`, so `git status` stays clean. A path your `.gitignore` already covers is left alone. To share conformance rules with CI, commit the config once with `git add -f .repowise-workspace.yaml`.

---

## FAQ

### Can I add repos that live outside the workspace directory?

Yes. Use `repowise workspace add /path/to/external-repo`. The path is stored relative to the workspace root if possible, or as an absolute path otherwise.

### What happens if I run `repowise init` (without `.`) in a workspace?

It runs in single-repo mode for the current directory. Use `repowise init .` from the workspace root to initialize or re-initialize the workspace.

### Can I have nested workspaces?

No. Repowise searches upward for `.repowise-workspace.yaml` and uses the first one it finds.

### How do I update a workspace after code changes?

```bash
repowise update              # Update the primary repo
repowise update --workspace  # Update all workspace repos
repowise workspace update    # The same command
```

Each stale repo follows its own `docs_enabled` setting (set at init) plus any override on the command. Repos with docs enabled regenerate their wiki, and the rest refresh the index. Force docs everywhere with `repowise update --workspace --docs` (each repo needs an LLM provider/key, or pass `--provider`), or stay index-only with `--no-docs`.

Or use watch mode for automatic updates:

```bash
repowise watch --workspace
```

### How do I re-run just the cross-repo analysis?

Run `repowise update --workspace`. It re-runs the analysis when a repo changed, when you edited the `contracts:` or `conformance:` block, or after an upgrade that needs it. `repowise init .` re-indexes every repo, so do not use it for this. What each kind of edit re-reads is in [Incremental rules](../architecture/workspace.md#incremental-rules).

### Does the MCP server handle multiple repos?

Yes. One MCP server serves all workspace repos, keeping at most 5 loaded at once (least recently used is evicted) and the default repo always in memory. On a server where every repo lives in one database, see [One database for every repo](#one-database-for-every-repo-postgresql).

### Can I use `repowise` with git worktrees?

Yes, automatically. `repowise init` or `repowise update` inside a linked worktree seeds its index from the base checkout and updates only the files that differ on your branch. `--seed-from <path>` and `--no-seed` override this. See [WORKTREES.md](WORKTREES.md).
