# Workspaces, Multi-Repo Support

This page shows how to index several related repositories as one workspace and use the cross-repo views it adds. Each repo keeps its own docs, graph and search, and the workspace adds co-change, API contracts matched provider to consumer, package dependencies, a service-level system graph, breaking-change and test-impact checks, and architecture rules.

How the layer is built, and how to extend it, is in [architecture/workspace.md](../architecture/workspace.md).

---

## When to Use Workspaces

Use a workspace when your project spans multiple related git repositories:

- A **backend + frontend** in separate repos
- A **monorepo root** with standalone service repos alongside it
- **Microservices** that communicate over HTTP, gRPC, or message topics
- Any set of repos where you want to understand **cross-repo dependencies and co-change patterns**

With a single repo, `repowise init` needs no workspace.

---

## Quick Start

Put related repos under a common parent directory. The parent can itself be a git repo (a monorepo with sub-repos).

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

`repowise init .` scans for git repositories up to 3 levels deep (linked git worktrees are skipped) and opens a plan screen listing them. By default every repo is selected and its documentation is built from code. Press `r` to choose the repos and the primary repo (the default for MCP queries), or `m` to add a model. It then indexes each repo, runs the cross-repo analysis, and registers the MCP server with your editors.

Running `repowise init` inside one repo whose folder holds other git repos indexes that repo alone and prints a note naming `repowise init "<parent folder>"` for the workspace. `--no-workspace` hides the note.

To skip the screen, `--repos api,web` indexes only those repos (by alias, directory name, or relative path), and the first one listed is primary in a new workspace. `--yes`, `--all` or a piped stdin take every repo, and the primary is then the repo you ran from, or else the one with the most tracked files. An existing workspace keeps its primary.

Picking fewer repos on a re-run keeps the others in `.repowise-workspace.yaml`. An interactive run asks before dropping them, and `--yes` never drops them.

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

repowise reads HTTP routes, gRPC services, database tables, message topics and socket events from source, then matches providers (servers) with consumers (clients) across repos.

**HTTP routes and calls:**

| Language | Providers (routes served) | Consumers (calls made) |
|----------|---------------------------|------------------------|
| JS / TS | Express, Hono, Fastify, Koa, hapi, Elysia, NestJS, Next.js App Router and `pages/api`, Remix | `fetch`, axios, ky, got, ofetch, Angular `HttpClient`, AngularJS `$http`, request, superagent, needle, HTTP-named wrappers, thin wrappers |
| Python | FastAPI, Flask, Django, Django REST framework, aiohttp | requests, httpx, aiohttp (through wrappers), Locust |
| PHP | Laravel | Guzzle, Laravel `Http` |
| Java / Kotlin | Spring, JAX-RS, Micronaut, Ktor, Javalin | Feign, Spring `@HttpExchange`, `WebClient`, `RestClient`, `RestTemplate`, `java.net.http`, Apache HttpClient, MicroProfile REST Client, Ktor |
| Go | gin, echo, chi, fiber, gorilla/mux, net/http | net/http |
| C# | ASP.NET (attribute routing and minimal APIs) | HttpClient (typed, named and wrapper clients), Refit, YARP `MapForwarder`, UnityWebRequest, Best.HTTP |
| Ruby | Rails (`config/routes.rb`), Sinatra, Grape | HTTParty, RestClient, Faraday, Net::HTTP |
| Rust | Axum and Actix `.route(...)`, Actix and Rocket route macros (`#[get("/path")]`) | reqwest |
| Apex | `@RestResource` classes | `HttpRequest` callouts |
| C# (Azure Functions) | `[HttpTrigger]` routes under `/api` | |
| Any | OpenAPI 3.x and Swagger 2.0 documents | |

Routes and calls in test code are left out, in test files and in a Rust file's `#[cfg(test)]` and `#[test]` items.

An OpenAPI 3 operation's route is its path under the path of the document's `servers` URL, so `/owners` under `http://localhost:9966/petclinic/api` is `/petclinic/api/owners`. Swagger 2.0 reads `basePath` the same way. When the servers list names different paths, the operations stay at the root.

A thin wrapper is a JS or TS function, or a member of an object literal, whose one request starts its path with a parameter: ``get: url => superagent.get(`${API_ROOT}${url}`)``, `request(method, path)` calling ``fetch(`${API_URL}/${path}`, { method })``, or `request(options)` calling `fetch(options.url, options)`. Each call to it (`requests.get('/user')`) is read as a request with the caller's arguments put in, through as many layers as the code stacks. Wrappers and the string constants they prefix travel to the files importing them by relative or `@/` paths. Any other client call built on an imported constant (``fetch(`${API}/orders`)``) gets its path too. An exported constant read from the environment with a literal fallback (`process.env.API_URL || 'http://localhost:8080/api'`) takes the fallback. A `fetch` or wrapper call that names a method the file does not settle (`request('/orders', json(body, 'PATCH'))`) is left out, not read as a GET, unless the wrapper's name says it (`apiPost`).

In Python, a `requests`, `httpx` or `aiohttp` call is also resolved through the index, when its URL is written somewhere else: in a constant or setting of another file, a field of the client's class, a function's return value, or the caller of the repo's own request helper. A helper's request then appears at each call that names a path (`_get("projects/all")`), with `hops` in its `meta` for the functions in between. A call is also read when the library function is held in a variable or a parameter (`send(url)` after `send = getattr(requests, verb)`), or when the call is handed to `asyncio.to_thread`, `run_in_executor`, `submit`, `run_in_threadpool`, `run_sync`, `async_to_sync` or `sync_to_async`. A URL that takes more than 16 values, or that only exists at run time, is not resolved this way. Neither is one that starts with the `url` of a record (`f"{repo['url']}/forks"`) when the code writes an address with a path into it, as that path would be missing. Such a call keeps only what its own line shows. A call that can send several verbs has the method `*`, except a library function that is picked from a table by a key the caller writes: that call is not read. A setting read with a default (`os.getenv("API_URL", "http://localhost:8000/api")`) takes the default's path, unless a deploy file sets another address on the program the call is in. This needs a repo indexed with its package calls, which any index made by 0.65 or later stores. The work for one file is limited. When a file reaches the limit, none of its library calls is resolved this way, and none in a function that leads to that file. `library_calls_cut_short` in the extraction stats then counts the places where such files use a library.

In Java, a `RestTemplate` or `RestOperations` call is resolved through the index in the same way: its URL may be put together in a field, a constant of another class, a local, `String.format`, a `StringBuilder`, a `UriComponentsBuilder` or a method of the repo that the call goes through. The default written in an annotation (`@Value("${stock.url:http://stock/api}")`) gives its path. A value that only a properties or YAML file holds does not: the call is then listed with the path the code adds, or not at all when the code adds none. A builder that is handed to another method is not read, and neither is a method that a subclass overrides when the object may be of either class.

**Database tables:**

| Language | Providers (tables declared) | Consumers (tables queried) |
|----------|-----------------------------|----------------------------|
| SQL | `CREATE TABLE` / `VIEW` / `MATERIALIZED VIEW`, `ALTER TABLE` | |
| JS / TS | Prisma, TypeORM, Sequelize, Drizzle, Knex migrations | SQL strings, Knex queries |
| Python | SQLAlchemy, SQLModel, Django, Alembic | SQL strings |
| PHP | Eloquent, Laravel migrations | SQL strings, `DB::table` |
| Java / Kotlin | JPA | SQL strings |
| Go | | SQL strings |
| C# | EF Core models and migrations | SQL strings |
| Ruby | ActiveRecord | SQL strings |
| C / C++ | | SQL strings |

**gRPC, topics and sockets:**

| Type | Providers | Consumers |
|------|-----------|-----------|
| gRPC | `.proto` service definitions, plus Go, Java, Python, C#, TypeScript and NestJS `@GrpcMethod` servers | gRPC client stubs (Go: `NewXServiceClient(...)`, or any `NewXClient(...)` in a file that imports gRPC, Connect or a generated package) |
| Topics | Kafka (Spring, kafka-clients, kafkajs, kafka-python, aiokafka, confluent-kafka, sarama, kafka-go, franz-go), RabbitMQ (Spring AMQP, amqplib, pika, php-amqplib, Go amqp), NATS, Redis pub/sub and streams, BullMQ / Bull, Temporal task queues, SQS and SNS, NestJS `ClientProxy`, MassTransit, Laravel job dispatch | The matching workers, listeners and subscribers, plus RabbitMQ queue bindings |
| Topics: C# integration events | Publishing an `IntegrationEvent` subclass the repo declares | `AddSubscription<T, TH>()`, `Subscribe<T, TH>()`, `IIntegrationEventHandler<T>` |
| Topics: JMS | Spring `JmsTemplate` / `JmsMessagingTemplate` sends | `@JmsListener`, `receive` / `receiveAndConvert`, `DefaultMessageListenerContainer` |
| Topics: Dapr | `PublishEventAsync` (C#), `publishEvent` (Java), `pubsub.publish` (JS/TS), `publish_event` (Python), `PublishEvent` (Go) | `[Topic]` (C#), `@Topic` (Java), `pubsub.subscribe` (JS/TS), `@app.subscribe` (Python), `Subscription` literals (Go), `/dapr/subscribe` responses, `kind: Subscription` manifests |
| Socket / WebSocket | SignalR `MapHub`, FastAPI `@app.websocket`, `ws` `WebSocketServer`, NestJS `@WebSocketGateway`, socket.io `emit`, Laravel broadcast events, Pusher `trigger` | .NET `ClientWebSocket`, SignalR clients, NativeWebSocket, WebSocketSharp, browser/Node `WebSocket`, socket.io `on` / `@SubscribeMessage`, Laravel Echo, pusher-js `bind` |

A topic, queue or route name is read when it is a literal or a constant the same file assigns once. A name built at runtime is skipped, not guessed. HTTP routes match on their full path, with router mount prefixes added first. A unique match is an **exact** link and an ambiguous one a lower-confidence **candidate** link. The naming and matching rules for each transport, and which brokers can link to each other, are in the [contract matching reference](../reference/WORKSPACE_CONTRACTS.md) ([Topics and queues](../reference/WORKSPACE_CONTRACTS.md#topics-and-queues)).

Data contracts use the id `data::<table>` and render as a `db` edge in the [system graph](#system-graph). Their consumer side (SQL strings) is lower-confidence than the ORM providers, and they get table-level removal checks only.

C and C++ SQL strings include adjacent compile-time literals. As a prefix/suffix heuristic, printf placeholders attached to a literal identifier are omitted: `item%s` reads `item`, and `shard%02d` reads `shard`. Fully dynamic names, names with placeholders inside a component, underscore-delimited fragments and names with a dynamic schema are skipped. The scanner does not evaluate preprocessor conditions, so it also reads strings in `#if 0` blocks.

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
```

Test trees and test-named files are skipped, since a route or topic that exists only in a test is a fixture. Spec files such as `openapi.yaml` and `.proto` are always scanned. Calls to a third-party host (Stripe, Formspree, ...) or through a base variable that names a well-known service (`${SUPABASE_URL}/rest/v1/...`) are not matched and show under the `external_host` diagnostics reason, unless the workspace maps that host or variable to one of its repos. A public host no config maps reads as a workspace repo when its calls hit at least three distinct routes of that repo, at least half of the host's distinct calls, and no other repo serves as many. A frontend that names its backend by `https://api.example.com` links to it this way.

**MassTransit.** A message is routed by its .NET type, so its contract id is `topic::<namespace>:<type>` (lowercased). A type counts as a message only when it is declared in a project under a directory matching `contracts.contract_project_pattern` (the default matches `Contracts` and `<Prefix>.Contracts`), in any repo of the workspace. Changing the pattern, or adding or removing a message type, re-extracts every repo.

### Package Dependency Scanning

repowise reads package manifests (`package.json`, `composer.json`, `pyproject.toml`, `Cargo.toml`, `go.mod`, `.csproj`, CMake `CMakeLists.txt`, and Maven `pom.xml`) to detect when one repo depends on another as a package or project. A dependency links through a local path into a sibling repo, or a package name exactly one sibling repo publishes. Maven matching reads files only and never runs Maven or downloads artifacts. Details are in the [contract matching reference](../reference/WORKSPACE_CONTRACTS.md#package-matching).

---

## External Systems

Every indexed repo, in a workspace or not, keeps a registry of the third-party packages it declares. repowise reads dependency manifests during indexing. No package is downloaded and no build tool runs.

| Ecosystem | Manifests read |
|-----------|----------------|
| npm | `package.json` |
| PyPI | `pyproject.toml` (PEP 621, optional dependencies, Poetry groups), `requirements*.txt` |
| Cargo | `Cargo.toml` |
| Go | `go.mod` |
| NuGet | `*.csproj` |
| Maven | `pom.xml` |
| CMake | `find_package(...)` calls in `CMakeLists.txt` |

Each declaration keeps its name, version, the manifest it came from, and whether it is a dev dependency. A dependency on the repo's own packages is dropped. Two tags come from built-in name lists:

- **Category**: `framework` (fastapi, react, spring, gin), `service` (a network dependency such as stripe, openai, a cloud SDK, a database driver), `tool` (eslint, pytest, vite) or `library`, the default for unknown packages.
- **I/O kind**: `db`, `network`, `filesystem`, `subprocess` or `lock`, when the package is a known boundary of that kind.

In the dashboard, the **Packages** tab on a repo's Architecture page lists declared packages with the communities that import them, and drills down to the importing files. The C4 view uses the same registry for its external boxes. Over REST: `GET /api/repos/{repo_id}/external-systems/summary`.

This is a declared-dependency view. It does not resolve transitive dependencies or lockfiles, and it does not match a package to a sibling workspace repo (that is [Package Dependency Scanning](#package-dependency-scanning)).

---

## System Graph

repowise folds contracts, package dependencies and co-changes into one **system graph** that every cross-repo view reads. It is rebuilt on every `repowise update --workspace` and saved to `.repowise-workspace/system_graph.json`.

**Nodes are services, not repos.** A monorepo with three services shows three nodes, each carrying its repo. A service is a package its build declares in a folder of its own (`package.json`, `.csproj`, `go.mod`, `pom.xml`, `Cargo.toml` and the like), or a folder with a `Dockerfile` and code but no package. Test, example, vendored and tooling folders are not services. When two packages share a folder, such as a Python server and its npm client, each file goes to the package of its language. A repo with none of these is one node.

**A service has one name.** It is the last part of its package's name, so `src/cartservice/src` with the package `cartservice` is `cartservice`, and `github.com/acme/shop/checkout` is `checkout`. The maps, the run view, reports, components and rules all use it.

- With no package name, it is the folder, or the folder above when its own is only `src` or `source`.
- Where the name does not say the folder, the map and the reports show the folder beside it.
- When two services in one repo want the same name, the one nearest the root keeps it and the other adds its parent folder (`api-legacy`).
- A service that is a whole repo has the repo's name.
- The id stays `repo::path`, so renaming a package breaks no link.

**Edges are typed.** Every edge carries:

- a `kind`: `http`, `grpc`, `socket`, `event`, `package`, `co_change`, or `db`
- a `match_type`: `exact`, `candidate`, `manual`, or `inferred`
- a `strategy`, the [matching rule](../reference/WORKSPACE_CONTRACTS.md#how-a-contract-and-a-link-were-made) behind it (`manifest` for a detected package dependency, `manual` for a declared link, none for co-change)
- a `family`: `runtime` (http, grpc, socket, event), `data` (db), `build` (package) or `history` (co-change)
- a `confidence`, a `weight` (how many contracts, deps or co-changes it aggregates), and `contract_refs` pointing to its evidence

`source` depends on or calls `target`. Co-change edges are kept apart from structural ones, so "these change together" never reads as "these call each other".

**Large estates are grouped.** Past 40 services, each service joins at most one group, recorded as `group` on the node and listed in a top-level `groups` array. Tag repos with `group:<name>` (`tags: [group:checkout]`) to set groups yourself. Otherwise repowise groups by shared alias prefix (`ordering.api`, `ordering.worker`), then by how services call each other.

Fetch it with `GET /api/workspace/system-graph`, or explore it in the [Live System Map](#live-system-map).

### What runs

The system graph is about code: which service depends on which. The **run view** is about programs: what the deploy files start, and what each program talks to. A call goes from the program that makes it, and a socket message from the program that sends it. It is saved to `.repowise-workspace/run_view.json` on every workspace update and read with `GET /api/workspace/run-view`.

| Kind | What it is |
|------|------------|
| `app`, `worker`, `job`, `gateway` | A program built from code in the workspace. `job` has a schedule, `gateway` forwards paths to several programs |
| `client` | Code that calls a service and that no deploy file starts, such as a mobile app |
| `topic` | A message topic, with who publishes to it and who it is delivered to |
| `store` | A database, cache or broker the deploy files start |
| `outside` | A public host the code or the configuration names |
| `unplaced` | An image a deploy file starts that is neither code of the workspace nor a known store |

A program has the name of its service. Two programs of one service keep the names their deploy file gives them. Programs come from compose files, Kubernetes manifests, Procfiles and [other files](../reference/WORKSPACE_CONTRACTS.md#what-the-deploy-files-run). A program is `basis: deploy_file` when one of them starts it, and `basis: runnable_code` when the code can run and no deploy file was found. Every program, link and store lists the files it was read from, so you can check it.

Links come from matched contracts (`basis: contract`). Where the code gives none, a host in a program's configuration does (`basis: config`), such as `ORDERS_URL: http://orders:8080`. `uses` says a program is configured with a store. It does not say which way data goes, or that two programs share tables: two programs on one `store` share a server.

A server and its worker often run the same folder. A call from that code is drawn from the program that has a port, a topic is delivered to the worker, and the link has `level: guess`, because the other one could be making it.

What it leaves out:

- A call in code that programs of several folders ship, such as a shared library. Nothing says which of them makes it.
- Hosts that are only set outside the repository, such as in a secret store.
- Programs that run once and end, such as a migration.
- Entries of a deploy file that do not name their image, as in a Helm chart that takes it from its values, unless their own name is that of a listed program. `notes` says how many.

One repository has the same view of its own services in `.repowise/run_view.json`, read with `GET /api/repos/{repo_id}/run-view`, unless [`contracts.in_repo`](../reference/CONFIG.md#the-contracts-block) is off. A workspace member stores none of its own by default: the same request then answers from what the workspace has stored of that repository alone, and names nothing of the other members.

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

Use workspace aliases for the repos. The default `from_role` is `consumer`, so the edge points from `server` to `shared`; `from_role: provider` reverses that direction. Run `repowise update --workspace` after editing. The declared link has manual provenance and a manual-only graph edge has strategy `manual`. A detected manifest dependency between the same nodes aggregates into that edge: `match_type` follows the strongest match, while `strategy` follows the highest confidence, retaining the first strategy on a tie. The structural `package` edge participates in conformance. The declaration is an assertion to maintain, not automatically detected manifest evidence. See the [contract type to edge kind mapping](../reference/WORKSPACE_CONTRACTS.md#how-a-contract-and-a-link-were-made).

## Extraction Diagnostics

When the cross-repo link count looks low, diagnostics say why: per repo and contract type, how many providers and consumers were found, which consumers went unmatched and why, and which providers have no consumer.

```bash
repowise workspace diagnostics                # human-readable report
repowise workspace diagnostics --format json  # raw JSON
repowise workspace diagnostics --repo api     # limit to one repo
```

The report covers:

- **Provider / consumer counts** per repo, by contract type.
- **Unmatched consumers**, grouped by reason:
  - `no_provider`: no provider anywhere declares a matching route, service, topic or table.
  - `unlinked`: a provider with a matching id exists in another service, but no link formed. Worth inspecting.
  - `external_host`: the call targets a third-party host that is not a workspace service.
  - `ambiguous_provider`: two or more repos serve the route and nothing names one. Add a `contracts.service_bases` entry for its host or base, or a `manual_links` entry.
- **In-service consumers** (`in_service_consumers`, reason `internal_only`): the only matching provider is in the same repo and service. They are served, so they are counted apart.
- **Orphan providers**: endpoints no repo consumes.
- **Weak links**: matched links below the confidence threshold.
- **Extraction coverage**: how many contracts came from the parsed index (`index`) versus text patterns (`regex`), and how many HTTP calls were found but not resolved. The headline is HTTP calls linked to another service (`http_consumers_linked`, `http_link_coverage`). Files that make network calls through a client repowise does not read lower the coverage figure, so it is a floor on what was missed.

The same data is at `GET /api/workspace/diagnostics` and in the system graph's `diagnostics` block.

---

## Web UI

Start the web server with `repowise serve`. In workspace mode, the web UI adds:

- **Workspace Dashboard** (`/workspace`): aggregate stats, repo rows with code health, file, hotspot and doc freshness counts (fresh pages over all pages), and a cross-repo summary
- **System Map** (`/workspace/system-map`): the [Live System Map](#live-system-map)
- **Contracts View** (`/workspace/contracts`): all detected contracts with provider/consumer matching, filterable by type and repo
- **Co-Changes View** (`/workspace/co-changes`): cross-repo file pairs ranked by co-change strength

The sidebar lists all workspace repos under **Repositories**. Click one for its per-repo pages.

### Live System Map

The System Map answers what a service is connected to and what a change to it can affect. It reads the [system graph](#system-graph), so it is current as of the last update.

- **Search** (`/` or Ctrl/Cmd+K) finds a service, a system or a route, and opens it.
- **The drawing** shows services as boxes, with a line from each caller to what it calls. A message runs from its publisher to its reader. A dashed line is a likely match to check. Package imports and co-changes are not drawn: imports are listed in words, co-changes have their own page.
- **Too large to read?** When the services do not fit at a readable size, the page lists systems, most used first. Open one to see its direct neighbours. A `group:` tag, a shared name family or links decide which services form a system.
- **Answers for the selected service**, under the drawing: **Called by**, **Calls**, **Data and queues**, and **If it changes** (its [blast radius](#cross-repo-blast-radius)). Open a row for each route with the file and line of the call and of the code that serves it.
- **A table** of every service, with or without links.

When the workspace has a run view that finds at least two connected services, the page shows what your deploy files start instead: services, workers and jobs, the topics and data stores between them, and the outside systems they call. A line without an arrow head means the configuration names a store but not which way the data goes. It is read from files, not from a live system, and each service names the file it was read from. A call opens to the file and line it was read from, on both sides when the code that serves it was found. A link is worded as likely when another service on the same folder could be the one that makes it. A service no deploy file starts says "Can run, no deploy file found", and an image no code here was matched to is named as "Not placed" under the map.

A service with no connection says "No connection found yet". That is a gap in what was read, not proof that nothing calls it. When nothing was found to or from a service, **If it changes** says it cannot tell instead of counting zero.

The selection is in the URL, so a view can be shared. Links made for the earlier map open the same service or system when it is on this one, and the page says so when it is not.

---

## Cross-Repo Blast Radius

Blast radius answers **if I change this service, which downstream services and repos are exposed?** It walks the [system graph](#system-graph) from a provider back to its consumers and ranks every reachable service.

- **Structural** edges (http, grpc, event, package, db) count at full weight and appear under **will break**. That means structural reach, not certain runtime failure.
- **Behavioral** co-change edges count at half weight and appear as **may drift**.

Each impacted service carries its `distance` (hops) and `score` (0-1, nearer and structural ranks higher).

Use it three ways:

- **REST**: `GET /api/workspace/blast-radius?target=<node-id-or-repo>&max_depth=3&include_behavioral=true`. `target` is a node id (`repo` or `repo::service/path`) or a repo alias (all its services).
- **MCP**: the opt-in `get_blast_radius` tool (workspace mode, `mcp.tools: ["+get_blast_radius"]`). The `get_risk` PR-mode directive also adds `will_break_consumers` and `missing_cross_repo_cochanges`.
- **System Map**: select a service and read **If it changes**. It follows structural edges only.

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

`allow: false` (the default) makes a **deny** rule, so a matching dependency is a violation. `allow: true` is an **exception** that permits an otherwise denied edge. Only structural edges (HTTP, gRPC, event, package, db) are checked, never co-change.

Up to 0.65 a service was named by its folder. A rule written with that name still works, and `workspace check` prints the name to write now.

A name can also move. When the package in `apps/api` is `api-service` and an SDK's package is `api`, a rule for `api` no longer says which one it means. The first update after the upgrade notes what every service was called, so the rule keeps covering `apps/api`. With no earlier graph, as in a clean CI checkout, the name could mean either service. Until you write which one, a rule that forbids covers both, a rule with `allow` covers neither, and the warning says so. To end the warning, write the new name, or the id (`shop::libs/internal-sdk`) for the other service. A name that is also a repo's alias always covers that repo too, so there the rule keeps its warning. A pattern (`api*`) keeps the services it covered in the same way. When it still matches all of them it can also gain one by a new name. The update that changes the names says which, once, and `workspace check` repeats it until the next update.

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
- **Conformance view**: a dependency-structure matrix (DSM) of services, with violations ringed red and cycles amber, plus lists of each.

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

A running `repowise serve` or MCP server reads the cross-repo files under `.repowise-workspace/` again when another process rewrites them, for example `repowise update --workspace` run by a worker in another container. It checks them on workspace requests and tool calls, at most once every 2 seconds. It reloads them only while `.repowise-workspace.yaml` lists the members the server started with and the files name no other repository, so a repository added to the workspace reaches users after the server restarts.

Scoped tokens hold per repo. A token whose `repos` lists `app` (by alias or repository id) reaches `app` and is refused on `docs`. Answers about `app` leave out other members' files. `repo="all"`, workspace chat, the workspace-wide MCP tools, the workspace pages and the `GET /api/workspace` routes need a token that lists every member. The server checks the member list on each workspace page, `GET /api/workspace` or workspace chat request, so adding a repository closes them to a token that does not list it. After a member is removed, they stay closed to a token that does not list it until the cross-repo data is rebuilt without it. Syncing or removing a member through `/api/workspace` needs a token without `repos`.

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

Run `repowise update --workspace`. It re-runs the cross-repo analysis when any repo changed, when the `contracts:` or `conformance:` block of `.repowise-workspace.yaml` changed, or when an upgraded Repowise reads or stores it differently. After an upgrade that changes how the graph is built, it also rebuilds the graph of every repo once, with or without a new commit. Editing `service_bases` or `manual_links` re-links the stored contracts without re-reading any repo. The other `contracts:` settings re-extract every repo. `repowise init .` re-indexes every repo, so it is not the way to refresh this.

### Does the MCP server handle multiple repos?

Yes. One MCP server serves all workspace repos, keeping at most 5 loaded at once (least recently used is evicted) and the default repo always in memory. On a server where every repo lives in one database, see [One database for every repo](#one-database-for-every-repo-postgresql).

### Can I use `repowise` with git worktrees?

Yes, automatically. `repowise init` or `repowise update` inside a linked worktree seeds its index from the base checkout and updates only the files that differ on your branch. `--seed-from <path>` and `--no-seed` override this. See [WORKTREES.md](WORKTREES.md).
