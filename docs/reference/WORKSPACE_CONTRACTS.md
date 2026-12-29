# Workspace contract matching reference

Use this page to find out why a link in a [workspace](../scale/WORKSPACES.md) did or did not form.

1. Run `repowise workspace diagnostics`. It names the [reason](../scale/WORKSPACES.md#extraction-diagnostics) for each unmatched call.
2. Check that your framework or library [is read](#what-is-read).
3. Find the contract type below and read what makes its two ends match.
4. To place a call yourself, add its host or base to [`service_bases`](#the-contracts-settings). To declare a link the code does not show, add a [manual link](../scale/WORKSPACES.md#manual-links).

The finer rules, and how to add a framework, are in [architecture/workspace.md](../architecture/workspace.md#per-transport-naming-and-matching-rules).

## What is read

A provider offers a route, method, topic, socket or table. A consumer uses it.

### HTTP routes and calls by language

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

- An OpenAPI route includes the path of the document's `servers` URL, or `basePath` in Swagger 2.0.
- Client calls in a `.vue` or `.svelte` component are read as TypeScript.
- When a JS, TS or Python helper of your own makes the request, the contract appears at each call to the helper, with the path that call gives ([how](../architecture/workspace.md#http-route-prefixes-and-client-bases)).

### Database tables by language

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

Tables named in SQL strings are less certain than those an ORM declares. Diesel and SeaORM queries hold no SQL text and are not read. How each language's strings are read is in [Tables](../architecture/workspace.md#tables).

### gRPC, topics and sockets by library

| Type | Providers | Consumers |
|------|-----------|-----------|
| gRPC | `.proto` service definitions, Go, Java and Python servers, C# (gRPC-dotnet), Node grpc-js `server.addService`, NestJS `@GrpcMethod` | Client stubs in the same languages. Go: `NewXServiceClient(...)`, or any `NewXClient(...)` in a file that imports gRPC, Connect or a generated package. Node grpc-js: `new XClient(...)` in a file that imports `@grpc/grpc-js` or `grpc`. TypeScript and JavaScript: also Connect `createClient(XService, transport)`, with `createClient` imported from `@connectrpc/connect`. C#: also `AddGrpcClient<T>` and the class the client is injected into |
| Topics | Kafka (Spring, kafka-clients, kafkajs, kafka-python, aiokafka, confluent-kafka for Python and .NET, sarama, kafka-go, franz-go), RabbitMQ (Spring AMQP, amqplib, pika, php-amqplib, Go amqp), NATS, Redis pub/sub and streams (JS/TS, Python, PHP, Go, Java, C#), BullMQ / Bull, Temporal task queues, SQS and SNS, Azure Service Bus (C#), NestJS `ClientProxy`, MassTransit, Laravel job dispatch | The matching workers, listeners and subscribers, plus RabbitMQ queue bindings and Laravel `ShouldQueue` classes |
| Topics: C# integration events | Publishing an `IntegrationEvent` subclass the repo declares | `AddSubscription<T, TH>()`, `Subscribe<T, TH>()`, `IIntegrationEventHandler<T>` |
| Topics: JMS | Spring `JmsTemplate` / `JmsMessagingTemplate` sends | `@JmsListener`, `receive` / `receiveAndConvert`, `DefaultMessageListenerContainer` |
| Topics: Dapr | `PublishEventAsync` (C#), `publishEvent` (Java), `pubsub.publish` (JS/TS), `publish_event` (Python), `PublishEvent` (Go) | `[Topic]` (C#), `@Topic` (Java), `pubsub.subscribe` (JS/TS), `@app.subscribe` (Python), `Subscription` literals (Go), `/dapr/subscribe` responses, `kind: Subscription` manifests |
| Socket / WebSocket | SignalR `MapHub`, FastAPI `@app.websocket`, `ws` `WebSocketServer`, NestJS `@WebSocketGateway`, socket.io `emit`, Laravel broadcast events, Pusher `trigger` | .NET `ClientWebSocket`, SignalR clients, NativeWebSocket, WebSocketSharp, browser/Node `WebSocket`, socket.io `on` / `@SubscribeMessage`, Laravel Echo, pusher-js `bind` |

## The `contracts:` settings

In `.repowise-workspace.yaml`. Run `repowise update --workspace` after a change.

| Key | Default | What it does |
|---|---|---|
| `detect_http`, `detect_grpc`, `detect_socket`, `detect_topics`, `detect_data` | `true` | Read this kind of contract |
| `detect_code_api` | `true` | Read what [Maven modules](#code-contracts-of-maven-modules) publish and import |
| `service_bases` | none | Map a base token (`API_BASE`) or a host (`api.example.com`) of HTTP calls to a repo alias. Wins over every detected name |
| `manual_links` | none | [Links you declare](../scale/WORKSPACES.md#manual-links) |
| `exclude_globs` | none | Files to skip, added to the built-in test patterns |
| `contract_project_pattern` | `(?:.+\.)?contracts` | Which .NET project folders hold [MassTransit](../architecture/workspace.md#masstransit) messages: a regex on the whole folder name, ignoring case. `(?:.+\.)?contracts?` also takes singular names |

Test files are skipped, except spec files such as `openapi.yaml` and `.proto`.

## How a contract and a link were made

Every contract carries an `origin` and every link a `strategy`, each with one fixed confidence, the same rule [GRAPH.md](../layers/GRAPH.md#every-edge-says-how-it-got-there) applies to call edges. A link's confidence is its weaker end's times its strategy's factor, and its `match_type` follows from the strategy.

| Confidence | Contract `origin` | What was established |
|:---:|---|---|
| 0.90 | `idl` | An OpenAPI or proto document declares the operation |
| 0.90 | `package_export` | A published package exports the symbol another repo imports |
| 0.85 | `route_registration` | A framework registers the route, handler, server or hub in code |
| 0.85 | `typed_client` | The parsed index types the receiver as an HTTP client |
| 0.85 | `ddl` | SQL DDL or a migration creates or alters the table |
| 0.85 | `explicit_table` | An ORM model names its table explicitly |
| 0.75 | `client_call` | A known client, broker, socket or query-builder call names the destination |
| 0.75 | `instance_base` | A call on a client instance whose base URL the file reads |
| 0.70 | `dataflow` | The destination was traced across statements to the call |
| 0.70 | `sql_string` | A table named inside SQL text in a string |
| 0.65 | `name_heuristic` | Only a callee or receiver name says it is a client call |
| 0.60 | `name_convention` | A naming convention, such as an ORM's default table name |

| Factor | Link `strategy` | `match_type` | What joined the two ends |
|:---:|---|---|---|
| 1.0 | `exact_id` | exact | Both name the same normalized id |
| 1.0 | `pattern_matched` | exact | The consumer's subscription pattern matches the provider's name |
| 1.0 | `binding_routed` | exact | A RabbitMQ queue bound to the provider's exchange with a matching routing key |
| 1.0 | `shared_table` | exact | A service that only models a table, to the one service defining its schema |
| 1.0 | `service_mapped` | exact | The consumer's host or base token maps to the providing service |
| 1.0 | `unique_path` | exact | The consumer's base is unknown and one service serves the path |
| 0.6 | `ambiguous_path` | candidate | The base is unknown and several services of one repo serve the path, linked to each |
| 0.6 | `prefix_stripped` | candidate | Matched only after stripping mount, version or base prefixes |
| 0.6 | `param_segment` | candidate | A concrete path segment meets the route's `{param}` segment (`/render/1` to `/render/{id}`) |
| 0.5 | `host_only` | candidate | The host names a workspace service, but no route there serves the path. A service-level edge |
| 1.0 | `gateway_route` | exact | A gateway's config forwards the path to the service |
| 1.0 | `manual` | manual | Declared in the workspace config, including explicit package dependencies |

Manual `contract_type` values map to system-graph edge kinds as follows: `http` → `http`, `grpc` → `grpc`, `socket` → `socket`, `topic` → `event`, `data` → `db`, and `code` or `package` → `package`. See [manual links](../scale/WORKSPACES.md#manual-links) for an example. A manual package link is your statement, so it is never shown as evidence from a manifest.

A relative `fetch` (no host, no base) whose own service declares the route links only there. A browser call to a Next.js route handler is not linked past it to the API the handler forwards to.

## Sockets

A socket endpoint is identified by its path (`socket::/hubs/game`), and a message by its event within a scope, `socket::<scope>#<event>`. The scope is a socket.io namespace (`/` unless the file names one) or a broadcast channel. Laravel Echo names are read the way Echo formats them, so `.listen('OrderShipped')` meets the event class `App\Events\OrderShipped`. The emitting side is the provider.

## Topics and queues

A topic, queue or exchange name links when it is a literal or a constant the same file assigns once. A name built at runtime is skipped, not guessed. An SQS queue URL is named by its last path segment and an SNS topic ARN by its last field. A pattern subscription (NATS `orders.*` / `orders.>`, Redis `psubscribe`, Kafka `topicPattern`) links to every publisher whose name it matches.

RabbitMQ publishers name an exchange and a routing key while consumers name a queue, so a queue binding anywhere in the workspace connects them (`*` and `#` follow topic-exchange rules). Such a link carries the exchange as its `contract_id` and the queue as `consumer_contract_id`. A publish to the default exchange (`publish('', 'jobs')`, or Spring's two-argument `convertAndSend("jobs", message)`) is a publish to the queue `jobs`.

A Laravel job dispatched without a queue runs on the queue its class declares. A job left on the connection's default queue is not recorded.

Two ends link only when they can be one broker's destination. The same broker always can. A Dapr, Laravel or NestJS name runs over a transport configured outside the code, so it meets any broker except BullMQ. Any other pair must be the same broker: a Kafka topic and a RabbitMQ queue of one name are two things.

## Data contracts

A table has the id `data::<table>` and shows as a `db` edge in the [system graph](../scale/WORKSPACES.md#system-graph).

**The name.** An ORM model with no explicit table name takes its library's default: the Prisma model name, the TypeORM class name in snake case, the Sequelize model name pluralized, the Eloquent class name in snake case and plural, the Django `<app_label>_<model_name>` in lower case (`Meta.app_label` or `AppConfig.label` when set). In PHP, a query through a model of the repo (`Post::where(...)->get()`, or `$post->save()` on a parameter, property or variable that holds one) uses the model's table. A relation (`$user->posts()`) is not read.

**Who links to whom.**

- A service that only models a table (an ORM class, no migration) links to the one service whose migration or DDL defines it.
- Two services that each migrate a table of one name are read as separate databases and not linked.
- A repo that creates a table reads its own. Its queries and models of that table link to no other repo that declares it. When a repo creates more than half of the tables one of its services models, that service is taken to have its own database, so this holds for every table it declares, also one whose migration was not read.
- A table on an embedded database (SQLite) links only within its own repo.

If two repos share one database and both create the table, or one keeps a copy of the other's schema, add a [manual link](../scale/WORKSPACES.md#manual-links).

A table named only in SQL strings gets removal checks at table level, never by column. `.sql` files over 8 MiB are skipped. Which declarations count, how SQL dialects are read, and how one repo with two databases is split are in [Tables](../architecture/workspace.md#tables).

## HTTP routes and calls

**Routes match on their full path.** Router prefixes, such as FastAPI `prefix`, Express `app.use` or Laravel's `/api`, are added first. When a prefix cannot be read, its routes are left out rather than placed at a guessed path.

**Calls use the base URL their client sets**, such as an axios instance's `baseURL` or a typed C# `HttpClient`. When the base is unknown (``fetch(`${API_BASE}/users`)``), the call matches on its path:

| Who serves the path | Result |
|---|---|
| One service | An exact link (`unique_path`) |
| Several services of one repo | A candidate link to each (`ambiguous_path`) |
| Two or more repos, one of them the caller's own | The caller's own repo, when another of its services serves it |
| Two or more other repos | No link, reported as `ambiguous_provider`. Map the base in `contracts.service_bases` |

**Third-party hosts** (Stripe, Formspree) are not matched and show as `external_host`. A public host of your own links when enough of its calls match one repo's routes. To be sure, map it in `service_bases`.

**Health and status paths** (`/health`, `/healthz`, `/ready`, `/metrics`, `/status`, `/version`, `/actuator/info`, the root) link only to the repo the call's host or base names. With neither, they link to the caller's own repo.

The prefixes and clients read for each framework, and calls whose wrapper hides a prefix, are in [HTTP route prefixes and client bases](../architecture/workspace.md#http-route-prefixes-and-client-bases).

## Code contracts of Maven modules

A Maven module that deploys publishes its public Java types and their public members, and an import in another repo consumes them. Removing one that another repo imports is reported. A changed parameter is not, nor is the removal of one of several overloads. Gradle builds are not read.

Which modules count, and what is not published, is in [Maven code contracts](../architecture/workspace.md#maven-code-contracts).

A Java call into such a module is a consumer too, of the public member it names, at its line, in the method that holds it, or the class for code outside a method. A link stays one per file, and lists these methods and classes in `consumer_symbol_ids`. A construction consumes the constructor, or the type where no constructor of it is an export. A call of a member the type does not declare (an inherited one, or `values()` of an enum) consumes nothing and is counted in `code_unresolved_calls`. A breaking change names each method or class that holds a call of the changed name, and each file whose import consumes it but that holds no call of it.

Only the calls of [References into packages](../layers/LANGUAGE_SUPPORT.md#references-into-packages) count. Where the stored calls of a repo are incomplete or of another version, none of them is a consumer, and its imports still are. Its files that import a class of the module, and such a Kotlin or Scala file, are counted in `code_calls_unknown`; a file that imports only the whole package is not. The calls, like the imports, are those of the last index, so a file edited since keeps its old ones. A stored call is read as it is, so some calls consume the wrong member:

- It holds no arguments. A call that selects an overload only a supertype declares (`send(1)`, where the type has `send(String)` and its supertype `send(int)`) is read as the type's own method.
- Its type can be wrong where two things share a name: a parameter or local of a JDK type and a field, a local and a field read outside the local's block, a parameter and the field in `this.f.m()`, a local or member class (an inherited one too) and an imported one, an inherited field and a field of the enclosing class.
- Of two methods, or a type and its method, that share a line, it names one for the calls of both.
- The member is found by name alone. In a class with no constructor, a method with the name of the class is read as its constructor, and a call of an inherited method with the name of a member type as that type.

## Service names

A consumer that names its target (`http://catalogue:8080/...`, `${CATALOGUE_URL}/...`) is resolved to a repo in this order:

1. A `contracts.service_bases` entry.
2. A repo alias, also as the leading label of `<name>.svc.cluster.local`.
3. The service-name map the workspace reads from its own config files, listed below.

A host whose end is set at run time (`http://user${domain}/cards`) is resolved the same way when `user` is exactly such a name. A host the map places links with strategy `service_mapped`. When no route in that repo serves the path, the call becomes a `host_only` service-level edge. The consumer's `meta` records `target_via` (the source) and `target_evidence` (the file).

| Source | Files read | Name | Repo |
|---|---|---|---|
| `apim` | `*.bicep`, `azuredeploy*.json`, `*template*.json`, `apiInformation.json` | Azure API Management APIs: `path` and `serviceUrl` | A gateway route (below) |
| `aspire_apphost` | `AppHost.cs`, `Program.cs` holding `DistributedApplication.CreateBuilder` | `AddProject("catalog-api", "../Catalog.API")` or `AddProject<Projects.X>(...)` | The project's directory |
| `compose` | `docker-compose*.yml`, `compose*.yml` | Service name, `container_name`, `hostname`, and `environment` keys whose value is an address | The `build` context, else an image basename equal to a repo alias |
| `k8s_service` | `*.yaml` under `k8s/`, `deploy/`, `manifests/`, ... | `kind: Service` `metadata.name` | A selector or label value equal to a repo alias, else the manifest's repo |
| `spring_application_name` | `application` / `bootstrap` `.yml` or `.properties` | `spring.application.name` | The module the file sits in |
| `spring_base_path` | `.yml`, `.yaml`, `.properties` under `resources/`, `config/`, `configs/` or `shared/` | `server.servlet.context-path`, `server.context-path`, `spring.webflux.base-path` (a base path, not a name) | The module whose own `application` file sets it, or for a config server's `<app>.yml` the service named `<app>` |
| `spring_gateway` | Gateway `application` / `bootstrap` files, or config-server files named `*gateway*`, `*zuul*`, `*proxy*`, `*edge*` | Spring Cloud Gateway `routes[]` and Zuul `zuul.routes` | A gateway route (below) |
| `dockerfile_env` | `Dockerfile`, `Dockerfile.*`, `*.Dockerfile` holding `ENV` | `ENV` keys whose value is an address (`CATALOGUE_HOST=catalogue`) | The host the value names |
| `env_file` | `.env`, `.env.*`, `*.env` | Keys whose value is an address | The host the value names |
| `nginx` | `*.conf`, `*.conf.template`, `*.conf.tmpl` holding `proxy_pass` | Prefix `location` blocks with `proxy_pass` | A gateway route (below) |
| `ocelot` | `ocelot*.json`, `configuration.json` holding `UpstreamPathTemplate` | Ocelot `Routes` (or `ReRoutes`) | A gateway route (below) |
| `dotnet_launch_settings` | `Properties/launchSettings.json` | The ports of each `applicationUrl`, and `sslPort` | The project's folder, for a gateway's `localhost` target |
| `terraform` | `*.tf` | Literal addresses in the environment of ECS tasks, Lambda functions and Cloud Run services, and the names of Kubernetes Services | The host the value names, or the repo a Service's selector names |
| `yarp` | `appsettings*.json`, `yarp*.json` holding `ReverseProxy` | YARP `Routes` and their cluster's destination host | A gateway route (below) |
| `yarp_forwarder` | `Program.cs`, `Startup.cs` holding `MapForwarder` | The destination host of `MapForwarder` | A gateway route (below) |

The base path a setting or a Spring module carries is added before matching: `${ORDERS_URL}/orders/{id}` with `ORDERS_URL: http://orders:8080/orders-api` is `GET /orders-api/orders/{param}`.

A gateway source says which path prefix goes to which service. A call that reaches the gateway links to the routed service on the forwarded path.

- Test, example, docs, vendored, generated and build-output files are skipped. Files at the workspace root are read too.
- A name two files place in different repos is left unmapped rather than guessed.
- To override or fill a gap, add the host or base token to `service_bases`, which always wins.

How base paths, gateways and `localhost` targets settle is in [Service-name sources and gateways](../architecture/workspace.md#service-name-sources-and-gateways).

## What the deploy files run

The same files say which programs the workspace runs, what code each is built from and which ports it declares. The [run view](../scale/WORKSPACES.md#what-runs) shows the result.

| Files read | A program is | Its code |
|---|---|---|
| Compose files | A service. One that another in the same file waits for with `condition: service_completed_successfully` (a migration) runs once | The `build` folder and `dockerfile`, else its image |
| `*.yaml` under `k8s/`, `deploy/`, `charts/`, `helm/`, `config/`, ... | A Deployment, StatefulSet, DaemonSet, CronJob or Job, by its first container | Its image |
| `Dockerfile`, `Dockerfile.*`, `*.Dockerfile` | An image: its base, command and `EXPOSE` ports | Its folder, or the nearest folder above with code of its own. For `src/main/docker` its Maven module |
| An Aspire app host | An `AddProject` | The project's directory |
| `Procfile` | A line. `release` runs once | The file's folder |
| `template.yaml` or `sam.yaml` with a SAM function, `fly.toml`, `wrangler.toml`, `wrangler.jsonc`, `vercel.json`, `cdk.json` | The folder | The folder |

An image is matched to code by the last part of its name. A name that fits two folders is not placed, and neither is a name or port with a variable or Helm template in it, except the defaults and `.env` values Compose fills in itself. Known stores, brokers and tools (PostgreSQL, Kafka, Grafana) are listed apart.

Not read as programs: ECS and Terraform task definitions, Kubernetes manifests outside the folders above, a second container of a pod, a port set only in code or in `launchSettings.json`. How several files that name one program are joined is in [Deploy files](../architecture/workspace.md#deploy-files).

## Contracts over REST

`GET /api/workspace/contracts` lists contracts and links, filterable by `contract_type`, `repo` and `role`. Each contract carries its line, symbol id and the extractor's `meta`. Each link carries both symbol ids and the service of each end. The request/response `schema` is left off the list. Fetch it with `GET /api/workspace/contracts/detail?repo=<alias>&file=<path>&id=<contract-id>`, which returns one contract with its schema, links and unmatched reason. All three parameters are required, since a contract id alone is not unique across repos.

The other workspace results have routes too:

| Route | Returns |
|---|---|
| `GET /api/workspace/system-graph` | The [system graph](../scale/WORKSPACES.md#system-graph) |
| `GET /api/workspace/conformance` | The latest rule violations and cycles, filterable by `repo` |
| `GET /api/workspace/architecture` | The [architecture metrics](../scale/WORKSPACES.md#architecture-metrics) and each service's role |
| `GET /api/repos/{repo_id}/external-systems/summary` | The third-party packages one repo declares |

## Reading the diagnostics

`repowise workspace diagnostics`, `--format json`, `GET /api/workspace/diagnostics` and the `diagnostics` block of `system_graph.json` hold the same report.

| Part | What it says |
|---|---|
| Counts | Providers and consumers per repo, by contract type |
| `unmatched_consumers` | One row per file, contract id and [reason](../scale/WORKSPACES.md#extraction-diagnostics). `sites` counts the places in the file that make the call |
| `unmatched_counts` | The figure the CLI, the Contracts page and the Workspace report show: `total`, split `by_type`, with calls to `outside_hosts` apart |
| `in_service_consumers` | Calls whose only provider is in the same service (`internal_only`). They are served, so they are counted apart |
| `orphan_providers` | Endpoints no repo consumes |
| `weak_link_count` | Links with a confidence of 0.4 or less |
| Coverage | How many contracts came from the parsed index (`index`) and from text patterns (`regex`), and how many HTTP calls were found but not resolved. The headline is the HTTP calls linked to another service (`http_consumers_linked`, `http_link_coverage`). A file that calls out through a client repowise does not read lowers it, so it is a floor on what was missed |

**Calls with no route.** An unmatched call is not proof of a mistake. `missing_route` is set only when all of these agree:

- The calls beside it reach one repo.
- All of that repo's routes were read, and none could answer the call under any method.
- The last word of the path is written nowhere in that repo's code.

It names the repo, the commit it was compared with, the function that makes the call, and whether anything uses that function (`unused`, `used`, `tests_only` or `unknown`). The Contracts page lists these calls first, and **Do next** has one step for them.

## Package matching

One repo depends on another in one of two ways: a local path that resolves into a sibling repo, or a package name that exactly one sibling repo publishes. A name two repos publish links to neither.

| Ecosystem | Local paths read | Names read |
|---|---|---|
| npm | `file:` specs, workspace globs | The root `package.json` and its declared workspace members |
| composer | `path` repositories | Every `composer.json` up to three directories deep |
| Python | Poetry path dependencies, `[tool.uv.sources]` paths | The root `pyproject.toml` and its uv workspace members, matched against `pyproject.toml` and `requirements*.txt` |
| Maven | None | `groupId:artifactId` of local modules, for compile and runtime dependencies |
| Cargo | `path` dependencies | None |
| Go | `replace` directives in `go.mod` | None |
| .NET | `<ProjectReference>` | `<PackageReference>` naming a sibling's project or assembly |
| CMake | `add_subdirectory(../shared ...)`, `FetchContent_Declare` with a local `SOURCE_DIR` | None |

Manifests are only read. No build tool runs and nothing is downloaded. The rules per ecosystem are in [Package manifests](../architecture/workspace.md#package-manifests).

## Breaking change kinds

The [breaking-change guard](../scale/WORKSPACES.md#breaking-change-guard) reports these. A warning never marks a consumer.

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

- Fields are compared for proto, for typed signatures and for OpenAPI `3.0.x` to `3.2.x` within the boundary below.
- Only repos read in both runs are compared. A repo whose index is missing or cannot be opened is left out with a warning in the log, not reported as removed.
- The first update after an upgrade that reads contracts in a new way reports nothing for a repo still at the same commit with no uncommitted change. In a repo with changes it reports removed routes, methods and topics, and does not compare fields.
- A widened request enum is compatible and stays quiet. A rename reads as a removal and an addition.
- `GET /api/workspace/breaking-changes` takes `repo` and `severity`.

### OpenAPI comparison boundary

Covered: OpenAPI `3.0.x`, `3.1.x` and `3.2.x` JSON/YAML documents, path/query/header/cookie parameters with default serialization, one `application/json` request body, exactly one JSON 2xx response or a `204` with no content, nested objects and arrays, `allOf` composition of objects, primitive types, requiredness, nullability, scalar enums, and same-document `$ref`s. A `readOnly` property is left out of the request and a `writeOnly` one out of the response. Keywords that bound a value, such as `maxLength`, `pattern`, `minimum` and `format`, do not change a field and are not compared. Request rules describe what the provider accepts and response rules what consumers receive, so requiredness, nullability and enum changes break in opposite directions on the two sides.

Not covered: remote or cross-file references, `oneOf`, `anyOf` and `not`, an `allOf` whose members are not all objects or define one property differently, additional-properties semantics, other JSON Schema keywords such as `discriminator`, non-JSON or ambiguous media types, several different success responses, and OpenAPI 2.0. Anything outside the boundary, or a change of schema source or selected response, is a `schema_comparison_uncertain` warning, never a false removal. No network fetch happens.

## Test impact

The [test impact](../scale/WORKSPACES.md#cross-repo-test-impact) command, `GET /api/workspace/test-impact?repo=<alias>&file=<path>` (repeat `file` for several) and `--format json` return the same fields.

- `recommendations`: each with its consumer repo, `consumer_files`, `consumer_symbol_ids`, `basis`, `via`, `confidence` and contract ids. For an `inferred` test, `entry` says whether the call graph (from the bound symbol) or the import graph (from the file) reached the call site.
- `unresolved`: one row per link with its reason: no consumer index, the contract never bound to a symbol, the symbol left the index, or the lookup failed.
- `files_analyzed` with each file's state, and the `summary` counts.

An empty answer's `summary.reason` is `no_contract_data` over REST or `no_contract_store` from the command (no contracts saved yet), `no_changed_files`, `no_contract_links` (nothing in the workspace is linked), `no_matching_links` (nothing links these files) or `lookup_failed`. Results are capped at 50 tests per consumer and provider pair, and the command prints how many it dropped. `--format list` writes explanations to stderr, so stdout holds only `repo:test-file` lines.
