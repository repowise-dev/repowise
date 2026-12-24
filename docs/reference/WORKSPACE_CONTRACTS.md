# Workspace contract matching reference

Use this page to find out why a cross-repo link in a [workspace](../scale/WORKSPACES.md) did or did not form, and what to change so it does. Start from [Extraction Diagnostics](../scale/WORKSPACES.md#extraction-diagnostics), which names the reason for each unmatched consumer. The supported frameworks and libraries are in [API Contract Extraction](../scale/WORKSPACES.md#api-contract-extraction). The pipeline behind it, the detailed per-framework rules, and how to add a dialect or a service-name source are in [architecture/workspace.md](../architecture/workspace.md).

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

Manual `contract_type` values map to system-graph edge kinds as follows: `http` → `http`, `grpc` → `grpc`, `socket` → `socket`, `topic` → `event`, `data` → `db`, and `code` or `package` → `package`. See [manual links](../scale/WORKSPACES.md#manual-links) for an example. A manual package link asserts a dependency; it is not evidence extracted from a manifest.

A relative `fetch` (no host, no base) whose own service declares the route links only there. A browser call to a Next.js route handler is not linked past it to the API the handler forwards to.

## Sockets

A socket endpoint is identified by its path (`socket::/hubs/game`), and a message by its event within a scope, `socket::<scope>#<event>`. The scope is a socket.io namespace (`/` unless the file names one) or a broadcast channel. Laravel Echo names are read the way Echo formats them, so `.listen('OrderShipped')` meets the event class `App\Events\OrderShipped`. The emitting side is the provider.

## Topics and queues

A topic, queue or exchange name links when it is a literal or a constant the same file assigns once. A name built at runtime is skipped, not guessed. An SQS queue URL is named by its last path segment and an SNS topic ARN by its last field. A pattern subscription (NATS `orders.*` / `orders.>`, Redis `psubscribe`, Kafka `topicPattern`) links to every publisher whose name it matches.

RabbitMQ publishers name an exchange and a routing key while consumers name a queue, so a queue binding anywhere in the workspace connects them (`*` and `#` follow topic-exchange rules). Such a link carries the exchange as its `contract_id` and the queue as `consumer_contract_id`. A publish to the default exchange (`publish('', 'jobs')`, or Spring's two-argument `convertAndSend("jobs", message)`) is a publish to the queue `jobs`.

A Laravel job dispatched without a queue runs on the queue its class declares. A job left on the connection's default queue is not recorded.

Two ends link only when they can be one broker's destination. The same broker always can. A Dapr, Laravel or NestJS name runs over a transport configured outside the code, so it meets any broker except BullMQ. Any other pair must be the same broker: a Kafka topic and a RabbitMQ queue of one name are two things.

## Data contracts

Data/DB contracts use the id scheme `data::<table>` and render as a `db` edge in the [system graph](../scale/WORKSPACES.md#system-graph). An ORM model with no explicit table name takes its library's default: the Prisma model name, the TypeORM class name in snake case, the Sequelize model name pluralized, the Eloquent class name in snake case and plural.

A file has one consumer row per table (query builders: per table and verb), on the function that uses the table first. The other functions of the file that use it are in the row's `meta.places`, each with its `line`, `verb` and `symbol_id`. What one function reads and writes, as `get_execution_flows` shows it, counts them all.

A service that only models a table (an ORM class, no migration) links to the one service whose migration or DDL defines it. Two services that each migrate a table of one name are read as separate databases and not linked. A repo that creates a table reads its own: its queries and models of that table link to no other repo that declares it. A `CREATE TABLE` in a `.sql` file or in an Alembic, EF Core, Knex or Laravel migration counts, in any service of the repo. One in a test does not, and neither does an `ALTER TABLE`; a table that a test creates links to no reader in another repo. If two repos share one database and both create the table, or one keeps a copy of the other's schema, add a [manual link](../scale/WORKSPACES.md#manual-links). When one repo keeps the schema scripts of two databases and both create a table, a service links to the script that also creates its other tables, and not to a model in a service on the other database. Its other tables have to say so: it uses two or more that only that script creates, and none that only the other one creates. Otherwise it links to both. Migrations are read as steps of one database. A table on an embedded database (SQLite) links only within its own repo.

Workspace contract extraction reads `.sql` files up to 8 MiB, including schema dumps with data rows. It parses DDL without building data-statement syntax trees; larger files are skipped, with their path, size and reason in the traversal debug log. This limit is independent of the main index's file-size setting. A repository's `sql_dialect` is honored; absent a setting, backtick-quoted DDL is read as MySQL. If the SQL parser cannot parse a `CREATE TABLE` in a `.sql` file (a ClickHouse engine, T-SQL storage options, some MySQL indexes), the table is still named from its literal declaration header, without validating the body. EF Core migrations are replayed in order, so a table a later one drops or renames is not declared under its old name.

## HTTP routes and calls

HTTP routes match on their **full** path. Router mount prefixes (FastAPI `prefix`, Flask blueprints, Express `app.use`, Go route groups, Laravel route prefixes and `routes/api.php` under `/api`, Fastify, Koa and hapi prefixes, NestJS global prefix, versioning and `@Controller`) are added to each handler path first. A prefix that cannot be read leaves those routes out rather than at a guessed path.

Client calls are read with the base URL their client instance or registration sets (axios/ky/got/ofetch instances, Angular `environment.apiUrl`, C# typed, named and Refit `HttpClient` registrations). When the base is an unknown placeholder (`fetch(\`${API_BASE}/users\`)`), the call matches on its path. It is **exact** when one service serves that path (`unique_path`) and a **candidate** when several services of one repo do (`ambiguous_path`). When two or more repos serve it and nothing names one, the caller's own repo wins if another of its services serves the path. Otherwise the call links to none and is reported as `ambiguous_provider`. Map the base in `contracts.service_bases` to place it.

A client wrapper may add a prefix that the call does not show (`/auth/login` for `/api/v1/auth/login`). When such a call names no host or base, and exactly one route in another service of the caller's own repo is its path behind a mount or version prefix, it links there as `prefix_stripped`, also when another repo serves the shorter path exactly. A native `fetch` writes its whole path and keeps the exact route. A call that its own service serves is not moved.

A generic operational path (`/health`, `/healthz`, `/ready`, `/metrics`, `/status`, `/version`, `/actuator/info`, the root) links only to the repo its host or base names or, with neither, to the caller's own repo. It never links to another repo by path alone.

## Code contracts of Maven modules

A Maven module that deploys publishes its public Java types and their public members as `code` contracts of the package `groupId:artifactId`, under their full Java name (`com.acme.client.Order.Builder.build`). It deploys when its pom, or one in a directory above it, declares `distributionManagement`, a release plugin or a release parent. A module whose poms skip `maven-deploy-plugin` is not published. It stays published where a profile, an `<execution>`, a `combine` attribute, nexus-staging or central-publishing can undo the skip, unless its own pom sets `maven.deploy.skip` to true. A module that skips deploy and is uploaded by any other plugin counts as not published. A parent pom outside the repo and `.mvn/maven.config` are not read: a module that skips deploy only there is published, and a module whose skip is undone only there is not. With a `pom.xml` at the repo root, only the modules of its build are published, and a `<modules>` in a profile is not read. An import in another repo consumes what it names and the members below it.

A removal is reported. A changed parameter is not, nor the removal of one of several overloads, which share one contract.

Nothing is published by a war, a Spring Boot module, a Kotlin file, a source directory other than `src/main/java`, a class whose path reads as a test, a protected member, a field, an enum constant, a member of a type whose name two types of its file share, or a module with a `module-info.java`. A Gradle build is not read. A class whose directory is not its package gets a wrong name, which no import matches. A builder method that Lombok's `setterPrefix` renames is published without the prefix.

A class that another module of its repo also holds, or that two repos publish, gets no consumer. A name that a package of another ecosystem also has goes to that package. An import of a constant consumes its type. An import of a whole package, or in a Groovy file, consumes nothing.

A Java call into such a module is a consumer too, of the public member it names, at its line, in the method that holds it, or the class for code outside a method. A link stays one per file, and lists these methods and classes in `consumer_symbol_ids`. A construction consumes the constructor, or the type where no constructor of it is an export. A call of a member the type does not declare (an inherited one, or `values()` of an enum) consumes nothing and is counted in `code_unresolved_calls`. A breaking change names each method or class that holds a call of the changed name, and each file whose import consumes it but that holds no call of it.

Only the calls of [References into packages](../layers/LANGUAGE_SUPPORT.md#references-into-packages) count. Where the stored calls of a repo are incomplete or of another version, none of them is a consumer, and its imports still are. Its files that import a class of the module, and such a Kotlin or Scala file, are counted in `code_calls_unknown`; a file that imports only the whole package is not. The calls, like the imports, are those of the last index, so a file edited since keeps its old ones. A stored call is read as it is, so some calls consume the wrong member:

- It holds no arguments. A call that selects an overload only a supertype declares (`send(1)`, where the type has `send(String)` and its supertype `send(int)`) is read as the type's own method.
- Its type can be wrong where two things share a name: a parameter or local of a JDK type and a field, a local and a field read outside the local's block, a parameter and the field in `this.f.m()`, a local or member class (an inherited one too) and an imported one, an inherited field and a field of the enclosing class.
- Of two methods, or a type and its method, that share a line, it names one for the calls of both.
- The member is found by name alone. In a class with no constructor, a method with the name of the class is read as its constructor, and a call of an inherited method with the name of a member type as that type.

## Service names

A consumer that names its target (`http://catalogue:8080/...`, `${CATALOGUE_URL}/...`) is resolved to a repo in this order: a `contracts.service_bases` entry, a repo alias (also as the leading label of `<name>.svc.cluster.local`), then the service-name map the workspace reads from its own config. A host whose end is set at run time (`http://user${domain}/cards`) is resolved the same way when `user` is exactly such a name. A host the map places links with strategy `service_mapped`. When no route in that repo serves the path, the call becomes a `host_only` service-level edge. The consumer's `meta` records `target_via` (the source) and `target_evidence` (the file).

| Source | Files read | Name | Repo |
|---|---|---|---|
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
| `yarp` | `appsettings*.json`, `yarp*.json` holding `ReverseProxy` | YARP `Routes` and their cluster's destination host | A gateway route (below) |
| `yarp_forwarder` | `Program.cs`, `Startup.cs` holding `MapForwarder` | The destination host of `MapForwarder` | A gateway route (below) |

A Spring base path prefixes every route of its module, so `@PostMapping("/users")` under `context-path: /uaa` is `POST /uaa/users`.

A call through a setting gets the path of the setting's value in front of its own: `${ORDERS_URL}/orders/{id}` with `ORDERS_URL: http://orders:8080/orders-api` is `GET /orders-api/orders/{param}`. A value with no path leaves the call as written. A value gives no path where it has a query, a fragment, a `.` or `..` segment or a character in its path other than a letter, a digit, `-`, `.`, `_` and `~`, and where two files give the key two paths. Where `service_bases` places the setting and no file places it at the same repo, the call takes a base path of its target only where it does not start with one already, a route of the target serves it under exactly one base path and none serves it as written, and that route names a resource after the base path (`/{id}` and `/health` do not).

Test, example, docs, vendored, generated and build-output files are skipped. Files at the workspace root are read too. A name two files place in different repos is left unmapped rather than guessed. To override or fill a gap, add the host or base token to `service_bases`, which always wins. A call on a member of a required `module.exports = { ... }` module that reads one environment variable (`billingUrl: process.env.BILLING_URL`) has that variable as its base token: `BILLING_URL`, not `billingUrl`.

A gateway source states routes: a path prefix the gateway forwards to a service, and the path it forwards. Each route is a `gateway_route` edge from the gateway to the service, also when both are services of one repo. There, a name no file places is the one service whose folder or package has it (`catalog-api` is `Catalog.API`), and a call takes the route only when it reaches the gateway's own service or is made there. A YARP target on `localhost` is the one project of the gateway's repo whose `launchSettings.json` has that port. A value Maven fills in (`name: @project.artifactId@`) stays unread, and the rest of the Spring file is read. A call that reaches the gateway (its host names the gateway, or a relative call from the gateway's own pages) is linked to the routed service on the forwarded path, or becomes a `host_only` edge when no route there serves it.

## What the deploy files run

The same reading says which programs the workspace runs, what code each is built from and which ports it declares. It is stored with the name map in `contracts.json` (`service_names.workloads` and `service_names.images`), and `repowise.core.workspace.deployed.deployed_units` joins it into one row per program.

| Files read | A program is | Its code |
|---|---|---|
| Compose files | A service | The `build` folder and `dockerfile`, else its image |
| `*.yaml` under `k8s/`, `deploy/`, `charts/`, `helm/`, `config/`, ... | A Deployment, StatefulSet, DaemonSet, CronJob or Job, by its first container | Its image |
| `Dockerfile`, `Dockerfile.*`, `*.Dockerfile` | An image: its base, command and `EXPOSE` ports | Its folder, or the nearest folder above with code of its own. For `src/main/docker` its Maven module |
| An Aspire app host | An `AddProject` | The project's directory |
| `Procfile` | A line. `release` runs once | The file's folder |
| `template.yaml` or `sam.yaml` with a SAM function, `fly.toml`, `wrangler.toml`, `wrangler.jsonc`, `vercel.json`, `cdk.json` | The folder | The folder |

- An image is placed by the last part of its name: the `image` a Compose service gives its own `build`, else a repo alias, then a Dockerfile's folder or a service's folder, in any repo of the workspace. A name that fits two folders is not placed.
- Programs of one file on one folder that start different commands or images are separate rows. Several deploy files describe one system, so the file that starts the most programs on a folder says how many there are. A workload of another file joins the program with its name, or with its command and image. Where the folder has one program, it is that program. Where it has several and none fits, it is listed apart (`unmatched`). A job that ends or has a schedule is always a row of its own.
- Known stores, brokers and tools (PostgreSQL, Kafka, Grafana) are listed apart, as are images that are no code of the workspace.
- A workload whose image name is a variable or a template is one more start of the program or store with its own name, when exactly one has it. Otherwise it is left out and counted (`unread`).
- A Dockerfile that no deploy file names is a program only in a repo with no deploy file.
- A file that cannot be opened, is over 512 KB or that a reader fails on is skipped, and the other files are still read. The run view counts such files in a note (`unread_files`). A file that is no valid YAML or JSON says nothing and is not counted.
- A port or an image name with a variable or a Helm template in it is not known, and nothing is placed by it. In a command it stays unread, a template as `$value`. The exception is what Compose fills in itself: a default (`${PORT:-8080}`), and the `.env` file beside the Compose file for `build`, `image`, `ports` and `expose`.

Not read: ECS and Terraform task definitions, Kubernetes manifests outside the folders above, a second container of a pod, a port set only in code or in `launchSettings.json`.

## Contracts over REST

`GET /api/workspace/contracts` lists contracts and links, filterable by `contract_type`, `repo` and `role`. Each contract carries its line, symbol id and the extractor's `meta`. Each link carries both symbol ids and the service of each end. The request/response `schema` is left off the list. Fetch it with `GET /api/workspace/contracts/detail?repo=<alias>&file=<path>&id=<contract-id>`, which returns one contract with its schema, links and unmatched reason. All three parameters are required, since a contract id alone is not unique across repos.

## Package matching

npm, composer and Python dependencies match in two ways: a local path (`file:` specs, workspace globs, composer `path` repositories, Poetry path dependencies, `[tool.uv.sources]` paths) that resolves into a sibling repo, or a package name that exactly one sibling repo publishes. A name two repos publish links to neither.

- **npm**: a repo publishes its root `package.json` and its declared workspace members, so a vendored or fixture `package.json` never claims a name.
- **composer**: every `composer.json` up to three directories deep counts, outside `vendor/`, hidden directories, tests, fixtures and examples. This covers split packages such as `src/Illuminate/Support/composer.json`.
- **Python**: a repo publishes the distribution its root `pyproject.toml` names and those of its `[tool.uv.workspace]` members. Dependencies are read from those `pyproject.toml` files (`[project]` and optional dependencies, Poetry dependencies and groups) and the `requirements*.txt` beside them. Names compare in PEP 503 spelling (`Acme.Core` is `acme-core`). Lock files and `setup.cfg` are not read.
- **Maven**: repowise resolves local reactor modules, parents, properties and dependency-management versions, then links an active direct compile/runtime dependency only when exactly one workspace project publishes that `groupId:artifactId`. Test, provided, system, optional, profile-only and external dependencies create no edge. When a repo has a root `pom.xml`, only that reactor can publish.
- **CMake** reads unconditional calls in repository-owned `CMakeLists.txt` files without running CMake. For example, `add_subdirectory(../shared shared-build)` and `FetchContent_Declare(lib SOURCE_DIR "${CMAKE_CURRENT_SOURCE_DIR}/../shared")` both produce a `cmake_path` dependency when the directory exists in a sibling workspace repo. The most specific workspace root owns a directory. Aliases tied at that root are ambiguous and produce no link.

Maven matching does **not** run Maven, read user settings, download artifacts, resolve plugins, transitive dependencies or imported BOMs, or infer generated sources.

CMake matching treats relative `add_subdirectory` paths as relative to the declaring file. For `FetchContent_Declare`, only a local `SOURCE_DIR` anchored at `${CMAKE_CURRENT_SOURCE_DIR}` is supported. A bare relative path, a download destination or an earlier declaration of the same name in that file makes the match uncertain. The scanner skips those cases, build trees, vendored lists and paths that need other variable expansion.

## OpenAPI comparison boundary

The [breaking-change guard](../scale/WORKSPACES.md#breaking-change-guard) compares OpenAPI schemas field by field within this boundary.

Covered: OpenAPI `3.0.x`, `3.1.x` and `3.2.x` JSON/YAML documents, path/query/header/cookie parameters with default serialization, one `application/json` request body, exactly one JSON 2xx response or a `204` with no content, nested objects and arrays, `allOf` composition of objects, primitive types, requiredness, nullability, scalar enums, and same-document `$ref`s. A `readOnly` property is left out of the request and a `writeOnly` one out of the response. Keywords that bound a value, such as `maxLength`, `pattern`, `minimum` and `format`, do not change a field and are not compared. Request rules describe what the provider accepts and response rules what consumers receive, so requiredness, nullability and enum changes break in opposite directions on the two sides.

Not covered: remote or cross-file references, `oneOf`, `anyOf` and `not`, an `allOf` whose members are not all objects or define one property differently, additional-properties semantics, other JSON Schema keywords such as `discriminator`, non-JSON or ambiguous media types, several different success responses, and OpenAPI 2.0. Anything outside the boundary, or a change of schema source or selected response, is a `schema_comparison_uncertain` warning, never a false removal. No network fetch happens.

## Test impact over REST

`GET /api/workspace/test-impact?repo=<alias>&file=<path>`. Repeat `file` for several changed files in the same repo. The response has the same fields as `--format json`: `recommendations` (each with its consumer repo, `consumer_files`, `consumer_symbol_ids`, `basis`, `via`, `confidence` and contract ids), `unresolved` with a reason per link, `files_analyzed` with each file's state, and the `summary` counts. An empty answer's `summary.reason` is `no_contract_data`, `no_matching_links` or `lookup_failed`.
