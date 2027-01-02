# Workspace layer internals

Contributor reference for the multi-repo workspace layer: how contracts are read,
matched and folded into one system graph, what each artifact stores, and how to
extend it. For what users run and see, start with
[scale/WORKSPACES.md](../scale/WORKSPACES.md); for why a given link did or did not
form, [reference/WORKSPACE_CONTRACTS.md](../reference/WORKSPACE_CONTRACTS.md).

All code lives in `packages/core/src/repowise/core/workspace/` unless a path says
otherwise.

## What the layer does

Each workspace repo is indexed on its own into its own `.repowise/wiki.db`, as in
single-repo mode. The workspace layer runs after those indexes and adds what no
single repo can see. Its graph is one level above the per-repo graphs, which are
never merged: nodes are services, edges are contracts, package dependencies and
co-changes.

It reuses ingestion instead of re-deriving it:

| Reused | From | Used for |
|--------|------|----------|
| `FileTraverser` | `ingestion/traverser.py` | The extraction walk, so the scanned set honours `.gitignore` and prunes nested repos like the repo's own index |
| `walk_repo` | `fs_walk.py` | The manifest index and the service-name walk |
| The symbol table in `wiki.db` | `repo_index.py` (`RepoIndex`, `WorkspaceIndex`) | Index-backed routes and typed clients (`extractors/from_index.py`, `extractors/http/index_clients.py`), binding contracts to symbol ids, signature schemas |
| `mask_source` | `ingestion/source_mask.py` | Comment masks for Python and JS/TS |
| `mask_comments_and_strings` | `analysis/security/masking.py` | Comment masks for C-like languages, and the network probe |
| `has_working_tree_changes` | `ingestion/change_detector.py` | Whether a repo's stored contracts can be reused |
| Test reachability | `analysis/test_reachability.py`, `analysis/test_selection.py` | Cross-repo test impact |

## Module map

| Module | Role |
|--------|------|
| `scanner.py` | Finds git repositories under a directory for `repowise init` |
| `config.py` | `.repowise-workspace.yaml`: repos, `ContractConfig` (each field declares its stage), `ConformanceConfig`, `analysis_fingerprint` |
| `update/` | The workspace update: stale-repo selection and per-repo updates (`workspace_pass.py`, `repo.py`), then the cross-repo phases (`phases.py`) |
| `extractors/` | Contract dialects per type (`http/`, `grpc/`, `topic/`, `socket/`, `data/`), plus `openapi.py`, `masstransit.py`; layout in [language-support.md](language-support.md#workspace-contract-extraction) |
| `extractors/base.py`, `extractors/dialect.py` | The one walk, `ScanContext` (per-file gate memo and comment mask), `run_dialect`, `DialectExtractor` |
| `code_api.py` | A library's published surface as a `code` contract |
| `origins.py` | `ContractOrigin` and `LinkStrategy`, each with one confidence per value |
| `service_names/` | The service-name map: one module per config source, registry in `__init__.py` |
| `matching/` | The shared exact pass plus per-type passes (`http.py`, `topic.py`, `data.py`), registered in `MATCHERS` |
| `contracts.py` | `run_contract_extraction`, `ContractStore`, reuse and fingerprints, `CONTRACTS_VERSION` |
| `manifests.py`, `maven_dependencies.py`, `cross_repo.py` | Package dependencies by ecosystem, cross-repo co-change, the overlay |
| `system_graph.py` | `build_system_graph`, `SystemGraph.adjacency()` |
| `part_kinds.py` | What kind of part each service, program and store is |
| `run_view/` | What runs and what it talks to: `build.py` makes the view, `access.py` decides when it opens first and what a reader of some repos sees |
| `graph_evidence.py` | `measured` / `partial` / `insufficient` for one graph |
| `network_probe.py` | Counts files that call out but yielded no consumer contract |
| `diagnostics.py` | Per-repo counts, unmatched reasons, coverage |
| `missing_routes.py`, `missing_route_evidence.py` | Which unmatched HTTP calls surely have no route: the first picks them from stored facts, the second reads the checkout and the index to confirm each |
| `cycles.py`, `conformance.py`, `architecture_metrics.py`, `blast_radius.py`, `breaking_change.py`, `test_impact.py` | The views over the graph and the links |
| `briefing.py`, `briefing_local.py` | The text a model writes for the overview and the report ([Briefing text](#briefing-text)) |
| `reads.py` | Read projections shared by REST and MCP |
| `store.py` | `workspace.db`, a derived lookup store rebuilt from each repo's `wiki.db` |

## Pipeline

`repowise update --workspace` (alias `repowise workspace update`) updates stale
repos, then `update/phases.py::run_cross_repo_hooks` runs the cross-repo phases. A
workspace with fewer than two repos runs none, and only repos with a `.repowise/`
index take part.

| Step | Code | Output |
|------|------|--------|
| 1. Services | `repo_index.py::load_services_by_repo`, from each repo's stored [build units](build-units.md#services) | Services per repo, loaded once and passed to extraction and the graph |
| 2a. Co-change and packages | `cross_repo.py::run_cross_repo_analysis` | `cross_repo_edges.json` |
| 2b. Contract extraction and matching (runs alongside 2a) | `contracts.py::run_contract_extraction` | `contracts.json` |
| 3. System graph | `system_graph.py::run_system_graph_build` | `system_graph.json`, diagnostics embedded |
| 4. Run view | `run_view/`, from step 2b's contracts and names and step 1's services | `run_view.json` |
| 5. Breaking changes | `breaking_change.py`, the new store against the one on disk before step 2b | `breaking_changes.json` |
| 6. Conformance and cycles | `conformance.py`, `cycles.py` | `conformance.json` |
| 7. Workspace store | `store.py::refresh_workspace_store` | `workspace.db` |

Architecture metrics, blast radius and test impact are computed on read.

Co-change pairs files that one author commits in two repos within 24 hours of each other, in
at least two such sessions. A session that touches more than 10 repos, such as a template
sync, is a sweep and links nothing. Lockfiles, CI files and generated files are left out.

### Per-repo extraction

`_extract_one_repo` walks each repo once, over the union of the enabled extractors'
extensions, and hands the file list to every extractor. Each file becomes one
`ScanContext`. Every dialect runs through `extractors/dialect.py::run_dialect`:

1. **Extension**, then **gate**: the file must hold one of the dialect's `requires`
   tokens. `ScanContext.has_any` memoizes each token per file, so a token named by
   several dialects or table rows is searched for once. A contract file format
   (`.sql`, `.prisma`) declares `EVERY_FILE`; `.proto` gates on `service`.
2. **Extract**: the dialect returns contracts built with `build_contract`, which
   takes an `origin` and sets the confidence from it.
3. **Comment rule**: `run_dialect` drops a contract whose line is only a comment.
   The shared match helpers (`call_sites`, `code_matches`, `outside_comments`,
   `consumer_contracts`) skip a match that starts in a comment, so a commented-out
   decorator or mount sets no state. The mask is built the first time a match asks,
   so a file nothing matched in never pays for it.

`DialectExtractor` drives the topic, socket, gRPC and data types. HTTP keeps its own
`HttpExtractor` because it adds two passes (router mounts collected across files,
then index-backed routes and client calls), and each of its dialects still goes
through `run_dialect`. A dialect whose contracts span files offers `repo_pass()`:
it is handed every gated file, then names its contracts once.

After the dialects, `code_api.py` adds published-package contracts,
`merge_openapi_providers` folds an OpenAPI operation into the code route it
describes, `bind_symbol_ids` binds each contract to a symbol in the repo's index
(an HTTP route to the function that serves it, see [Route handlers](#route-handlers)),
and `network_probe.count_unrecognised_call_files` counts the files that call out
with no consumer contract read from them. It runs again over `MESSAGE_PROBE_ROWS`
for files on a messaging SDK with no topic contract, kept apart from the HTTP
figure. A topic dialect that locates a call but cannot settle its name records it
with `ScanContext.note_unresolved`, summed into `topic_names_unresolved`. A route
dialect does the same for a route whose served path it cannot settle: the route is
left out, and the per-repo count is `http_routes_unresolved`.

#### Route handlers

`route_handlers.py::RouteHandlers` is the one rule for which function serves a route.
`bind_symbol_ids` asks it for the contracts, and the `http_routes` table
(`repo_routes.py`) stores what the contract was bound to.

- A decorator, annotation or exported verb sits on its handler, so the symbol at the
  route's line is it. No other framework binds by line: there that symbol is the
  function registering the route.
- A name in a Node router call is a function of the file, or what a relative import
  brings in, by what the other module exports under that name
  (`ingestion/js_exports.py`: re-exports, `module.exports`, a member of an object or
  class instance). A module exporting `list: wrap(list)` exports `list`; with another
  name inside (`list: allow(isAdmin)`) the call made the handler, so nothing is bound.
  A parameter or local that hides the import is not followed, nor is an
  aliased import (`@/users`).
- A name in a Go route is a function of the file's package or of an imported one, or
  a method of the type its value has: a receiver's field, a parameter, a package
  variable, or a local a constructor returned.
- A Go route given several handlers is served by the last one with gin, Hertz and fiber,
  which run them in order, and by the first with echo, where middleware follows. In a
  file importing none of them, or both kinds, it is not settled.
- A handler that is a call in a Node or Go route (`adminOnly(hasID(a.List))`) is the one
  function or method among the names it is given, when each other name is settled as
  a constant (`auth.PermRead`). A Node call given more than one name is not
  settled. A call given no name (`login()`) stands for the function that makes the
  handler, and one given a model or a schema (`factory.getAll(Tour)`) for nothing.
  Either has to look the part: a Go function takes a request and returns nothing or an
  error, alone or after a value (or it returns a handler). A Node function takes two
  parameters or one context, does not take an error first, and does not call `next()`,
  which passes the request on.
- A Laravel route names a method (`[UserController::class, 'show']`), a class whose
  `__invoke` serves it, or a resource controller, where the action says the method. The
  class is found by the route file's `use` clauses and `composer.json`, and the method on
  it, on its traits or on its parents. A class declared twice, a method nobody declares,
  and a trait or parent outside the repo that may declare it leave the route unbound.
  `'UserController@show'` and a method name inside `Route::controller(...)` are not read.
- Any other name must settle on one symbol of the file, then of the repo.

When the source does not settle it, the route stays unbound: an inline handler, an
interface, a Node call holding both a written function and a named last argument, or
one function that ends the Node routes of five files or more (`readUsers, respond`),
which only sends what the step before it found. `meta.handler_wraps` then keeps the
names a wrapped handler is given, `meta.registered_in` names the symbol around the
registration, when there is one, and `meta.handler_lines` holds the lines of a
handler written inside a Node router call.

An imported name is read in files other than the route's own, so binding runs over the
whole repo on every read and is never part of the rows `extractors/http/file_reads.py`
keeps.

An OpenAPI operation that no code route declares (a controller implementing a
generated `OwnersApi` interface carries no route annotations) names its
`operationId` as its handler. `bind_symbol_ids` binds it to the one method in the
repo with that name. When several share it, the one in a file importing the
interface the generator names after the operation's first tag (`OwnersApi`) wins, and
else the operation stays unbound.

### Matching

Matching always runs over the whole merged contract set, never a subset. The first
two steps run in `run_contract_extraction` before `matching.run_matching`; manual
links are appended after it.

1. **Service-name map** (`service_names/`): every source walks each repo once and
   reads only files its gate admits, plus the workspace root's own files. Claims
   settle into one `name -> repo` entry; a name claimed for two repos is left
   unmapped. The sources and their rules are in
   [WORKSPACE_CONTRACTS.md](../reference/WORKSPACE_CONTRACTS.md#service-names).
   A server base path (a Spring context-path) settles per repo module instead, and
   `matching/base_paths.py::apply_base_paths` prefixes that module's routes before
   matching, keeping the declared path in `meta` so a re-run recomputes it.
2. **Target resolution** (`matching/http.py::annotate_consumer_targets`): each HTTP
   consumer's host or base token is resolved, in order, through a
   `contracts.service_bases` entry, a repo alias (also the leading label of an
   internal DNS name such as `catalog.svc.cluster.local`), and the service-name map.
   A host whose end the code sets at run time (`http://user${domain}`) is kept as
   `meta['host_prefix']` and goes the same way, on that exact name only.
   The consumer's `meta` records `target_repo`, `target_via` (the source) and, for a
   map entry, `target_evidence` (the file). A public dotted host nothing maps is
   `external` and never linked, with one exception: it reads as a workspace repo when
   its calls hit at least three distinct routes of that repo, at least half of the
   host's distinct calls, and no other repo serves as many. So is a call whose base token and path match a
   `matching/third_party.py` row (`${SUPABASE_URL}/rest/v1/...`) and that nothing
   above placed.
   A call placed by its base token gets the path of the token's value in front, the
   written path kept in `meta['declared_path']`; placed by `service_bases` alone, the
   one base path of its target under which a route of the target serves it.
3. **Exact pass** (`matching/__init__.py::_exact_pass`): normalized ids, HTTP method
   and gRPC service wildcards included. Strategy `exact_id`, `pattern_matched` for a
   pattern subscription, `service_mapped` when the provider sits in the consumer's
   resolved target. A target the map placed does not fall back to another repo that
   serves the same path (`common.prefer_target_repo`). An HTTP or gRPC call whose id
   two or more repos serve, with nothing placing it in one, links to none of them
   (`MatchState.refuse`, `meta['ambiguous_provider']`), unless one of them is the
   caller's own repo: its other services take the call (`common.own_repo_first`). The
   HTTP passes keep both rules.
   A package-less gRPC stub id (`grpc::CurrencyService/*`) meets the package-qualified
   proto id (`grpc::shop.CurrencyService/Convert`) on the service's last segment. When the
   protos of a repo give that service one package, its stubs are matched under it
   (`common.match_id`), so two repos with a `CartService` each stay apart. A server
   registered in code goes before a proto (`common.registered_first`). A proto
   declared in 2+ repos is served only by the repo that registers the service in code
   (`common.shared_idl`); the other copies are vendored IDL, never linked or listed as
   orphans. A .NET project's `<Protobuf GrpcServices="Client">` proto provides nothing.
4. **Type passes**, in `MATCHERS` order: HTTP `gateway_pass` (`gateway_route`),
   `base_resolved_pass`, `candidate_pass` (`unique_path`, `ambiguous_path`, `prefix_stripped`), `segment_pass` (`param_segment`) and `service_pass`; topic
   `binding_pass` (`binding_routed`); data `shared_table_pass` (`shared_table`) and
   `qualified_table_pass` (a `schema.table` consumer the exact pass missed links to a
   bare `table` provider when exactly one repo declares it). In the exact pass and
   both of these, `data.own_schema_first` keeps a repo that creates a table to its own,
   and a repo that creates most of the tables one of its services models to every table
   that service declares.
   Within a repo, `SchemaScripts` (`matching/schemas.py`) takes the exact and model
   links to another database's schema script, and to a model on that database, away.
   HTTP's `accepts` (`matching/http.py`) holds every pass to one rule: a generic
   operational path (`/health`, `/metrics`, the root) links only to the consumer's
   resolved target repo, or with none to its own repo when its base or host does not
   point elsewhere (`aims_elsewhere`: an unresolved base token or an unmapped,
   non-local host). Such a consumer also skips `candidate_pass` and `segment_pass`.
   In the exact pass, a relative `fetch` (no host, no base) whose own service
   declares its id links to no other service (`TypeMatcher.own_service_first`).
5. **Service links**: `service_pass` gives each HTTP consumer whose target is a
   workspace repo, but whose path no provider serves, one `host_only` link with no
   provider file. These live in `ContractStore.service_links`, apart from
   `contract_links`. A target that only equals a repo alias draws none. A gateway's
   edge to each service it routes to is a `gateway_route` service link, while a
   consumer call routed through that gateway to a served route is a `gateway_route`
   link in `contract_links`. Both ends name their service, so a gateway beside its
   services in one repo has edges too. A call takes such a route only when it reaches
   the gateway's own service or is made there, and only the service the route names
   may serve it.
6. **Manual links** from `contracts.manual_links` are appended with strategy
   `manual`. A `package` link contributes a structural `package` edge. The link
   retains manual provenance, and a manual-only edge has strategy `manual`. A
   detected manifest dependency between the same nodes joins that edge:
   `match_type` follows the strongest match, and `strategy` follows the highest
   confidence, keeping the first strategy on a tie.

### System graph and its adjacency

`build_system_graph` folds contract links, service links, package dependencies and
co-changes into service nodes and typed edges (`http`, `grpc`, `socket`, `event`,
`db`, `package` are structural; `co_change` is behavioral). Edges sharing source,
target and kind collapse into one weighted edge that keeps the strategy of its
strongest link.

A service is a [build unit](build-units.md#services) with a folder of its own
(`package.json`, `.csproj`, `go.mod`, `pom.xml`, `Cargo.toml` and the like), or a
folder with a `Dockerfile` and code. Test, example, vendored and tooling folders are
not services. A repo with none is one node.

`SystemGraph.adjacency()` is the only place that decides which edges a walk follows:
structural edges in dependency direction by default, `impact=True` for the
blast-radius direction, `behavioral=True` to add co-change both ways. Parallel edges
between one pair stay separate, so a caller can tell an `event` leg
(`ASYNC_EDGE_KINDS`) from a sync one. `cycles.py`, `architecture_metrics.py` and
`blast_radius.py` build no adjacency of their own;
`test_system_graph.py::test_adjacency_is_the_one_view_every_walk_reads` pins its
shape (parallel edges kept, `impact` flips direction, `behavioral` adds co-change
both ways).

`SystemGraph.declared_packages` holds what the packages inside one repo declare of
each other, one row per pair, with the folder, name and service id of both and the
manifest that says it. The rows are not edges, and no walk, score, rule or grouping
reads them. `source` and `target` are None where the graph has no node for the package:
the rows add none. They come from the stored build units through
`load_package_dependencies` (`build_units/services.py`), which also decides what a
service ships in the run view, so an npm dependency counts only when shipped code
imports it. A repo that cannot be read keeps its last rows.

#### Service names

A service is named by `RepoServices.name_of` ([build units](build-units.md#services)):
the last part of its package's name, so `src/cartservice/src` with the package
`cartservice` is `cartservice`, and `github.com/acme/shop/checkout` is `checkout`.

- With no package name, it is the folder, or the folder above when its own is only
  `src` or `source`.
- Where the name does not say the folder, the map and the reports show the folder
  beside it.
- When two services in one repo want the same name, the one nearest the root keeps it
  and the other adds its parent folder (`api-legacy`).
- A service that is a whole repo has the repo's name.
- The id stays `repo::path`, so renaming a package breaks no link.

When two packages share a folder, such as a Python server and its npm client, each
file goes to the package of its language.

#### Edge fields

| Field | Holds |
|-------|-------|
| `kind` | `http`, `grpc`, `socket`, `event`, `package`, `co_change` or `db` |
| `match_type` | `exact`, `candidate`, `manual` or `inferred` |
| `strategy` | The [matching rule](../reference/WORKSPACE_CONTRACTS.md#how-a-contract-and-a-link-were-made) behind it: `manifest` for a detected package dependency, `manual` for a declared link, none for co-change |
| `family` | `runtime` (http, grpc, socket, event), `data` (db), `build` (package) or `history` (co-change, and any kind outside the table, so it is never walked as a dependency) |
| `confidence`, `weight` | How sure the link is, and how many contracts, dependencies or co-changes it aggregates |
| `contract_refs` | Pointers to its evidence |

#### Groups

Groups form past 40 services (`grouping.MIN_SERVICES_TO_GROUP`) and when at least two
groups form, each with 2+ services. Sources in order:

1. An explicit `group:<name>` repo tag. Other tags never form a group.
2. A shared alias prefix (`ordering.api`, `ordering.worker`) across 2+ repos and under
   half the estate.
3. Seeded community detection over runtime and data edges. The group's id names its
   smallest member and its label the member most services call.

The `groups` list carries `id`, `label`, `source` and `member_count`.

### Part kinds

`part_kinds.py` owns the list of kinds and the rules. A system-graph node's `kind` and a
run-view node's `part_kind` hold the same words. A kind is set when its evidence stands
alone. Where evidence is missing or says two things, code stays a `service` and a store a
`store`. A folder's name is never evidence.

The system graph's kind of a service comes from its own repository alone, so no kind is
known from a repository its reader may not see. Where another repository speaks against
it, the part stays a `service`. A gateway to programs of other
repositories, or a worker another repository deploys, is a `service` there and has its
kind in the run view, which hides what a reader may not see.

| Kind | Evidence |
|---|---|
| `frontend` | A page framework loads its pages, or a web page starts its code, and no server in another language is in the same service |
| `cli` | An installed command (a manifest's script, or a Go program) that declares commands, and no route, tool, topic or container |
| `gateway` | Its configuration forwards paths to two or more known services |
| `worker` | It reads a topic and is deployed with no port, or a deploy file without a port calls it a worker |
| `job` | A deploy file gives it a schedule |
| `library` | Another service of its repository ships it, and nothing starts it |
| `plugin` | Its manifest registers it with a host: `engines.vscode`, or Python entry points with no command |
| `database`, `cache`, `search`, `queue` | The product of the store's image. A cache that a job queue is told to use, for its jobs or their results, is a `store` |
| `external` | A system outside the workspace |

What starts the code comes from the index's entry list. An index without one leaves its
services at `service` until the repository is indexed or updated again, with no model call.

### Run view

The run view (`run_view/`) is about programs: what the deploy files start, and what
each program talks to. [Deploy files](#deploy-files) says how programs are read.
`GET /api/workspace/run-view` returns it, and `GET /api/repos/{repo_id}/run-view` the
one of a single repo.

| Kind | What it is |
|------|------------|
| `app`, `worker`, `job`, `gateway` | A program built from code in the workspace. `job` has a schedule, `gateway` forwards paths to several programs |
| `client` | Code that calls a service and that no deploy file starts, such as a mobile app |
| `topic` | A message topic, with who publishes to it and who it is delivered to |
| `store` | A database, cache or broker the deploy files start |
| `outside` | A public host the code or the configuration names |
| `unplaced` | An image a deploy file starts that is neither code of the workspace nor a known store |

- **Direction.** A call goes from the program that makes it, and a socket message from
  the program that sends it.
- **Names.** A program has the name of its service. Two programs of one service keep
  the names their deploy file gives them.
- **Program basis.** `deploy_file` when a deploy file starts it, `runnable_code` when the
  code can run and no deploy file was found. Every program, link and store lists the
  files it was read from.
- **Link basis.** Links come from matched contracts (`contract`). Where the code gives
  none, a host in a program's configuration does (`config`), such as
  `ORDERS_URL: http://orders:8080`.
- **Stores.** `uses` says a program is configured with a store. It does not say which way
  data goes, or that two programs share tables: two programs on one `store` share a
  server.
- **One folder, two programs.** A server and its worker often run the same folder. A call
  from that code is drawn from the program that has a port, a topic is delivered to the
  worker, and the link has `level: guess`, because the other one could be making it.

What it leaves out:

- A call in code that programs of several folders ship, such as a shared library.
  Nothing says which of them makes it.
- Hosts that are only set outside the repository, such as in a secret store.
- Programs that run once and end, such as a migration.
- Entries of a deploy file that do not name their image, as in a Helm chart that takes
  it from its values, unless their own name is that of a listed program. `notes` says
  how many.

One repository has the same view of its own services in `.repowise/run_view.json`,
unless [`contracts.in_repo`](../reference/CONFIG.md#the-contracts-block) is off. A
workspace member stores none of its own by default: `GET /api/repos/{repo_id}/run-view`
then answers from what the workspace has stored of that repository alone, and names
nothing of the other members.

`services_first` (`run_view/access.py`) says how the repository's Knowledge Graph uses it.
`show`: two programs of the deploy files are connected, so it opens first. `offer`: any two
parts of the code are, so the page has a switch to it.

### How the System Map draws it

The map uses the run view when it finds at least two connected services. Otherwise it
shows the system graph's services, with the outside systems of the run view in one
folded row, each linked to the service whose code calls it.

- **Bands.** Of the connected services, those no caller was found for are at the top,
  titled **Front** when a web app or a gateway stands there. Then come the services they
  reach, then data and queues.
- **Lines.** A message runs from its publisher to its reader. A line without an arrow
  head means the configuration names a store but not which way the data goes. A dash
  marks a likely match.
- **What starts hidden.** Package links, equal table names and shared history. Package
  links show when no call, message or data link joins the parts. A kind with more than
  200 lines is not drawn between boxes, and each part's panel still lists it.
- **Large workspaces.** With more than 80 linked parts or 200 links, each part is a dot
  with its name, in rows. A bigger dot is used by more. A long band folds behind a button,
  every kind of link can be shown, and pointing at or choosing a part leaves only its
  lines. The systems are listed under the map, most used first. A [group](#groups) is one
  system.
- **Panel.** A call opens to the file and line it was read from, on both sides when the
  code that serves it was found. The panel also says how many files of the repository
  could not be read.
- **Outside systems** are those whose address was found in code. One used only through
  its own package can be missing. Several hosts of one company show as one name.
- **Words for gaps.** A service no deploy file starts says "Can run, no deploy file
  found". An image no code was matched to is named as "Not placed" under the map. When
  nothing was found to or from a service, **What if this changes?** says it cannot tell
  instead of counting zero.
- **Older links** open the same service or system when it is on this map, and the page
  says so when it is not.

### Briefing text

Opening the workspace overview or the report asks the primary repo's model for two
texts, in one call: what the workspace is, and the work that spanned repositories. They
are kept in `briefings.json` and reused. The first is written again when the
repositories or their links change, the second also when the changes in the window do.

- **Sent:** the names of the repositories, the first two sentences of each one's overview
  page, the links between them, and the titles and one-line summaries of their changes.
- **Not asked for** when the primary repo has no model, with `REPOWISE_OFFLINE` set, with
  `changes.summaries: false` in the primary repo, or when no links between repositories
  were found. The overview then says which repository calls or uses which, and shows how
  many changes each has.
- **Change summaries** of each repo are separate. They run after an update, and these
  pages start them when one of a repo's newest 50 changes has none.

The report itself holds seven days of changes, the next steps with the main owner of the
file, health against a week ago, and what could not be read.

### Consumers

| Consumer | Reads | Output |
|----------|-------|--------|
| `cycles.detect_cycles` | `adjacency()` | Cycles with `leg_kinds` per leg and `async_legs`; an event leg still closes a cycle; capped at `MAX_CYCLES`; enumeration stops at `MAX_ENUMERATED_CYCLES`, then the total is a floor (`total_capped`) and the listed cycles come from a length-bounded pass (up to `MAX_CYCLE_LENGTH`) |
| `architecture_metrics.compute_architecture_metrics` | `adjacency()`, `detect_cycles` | Propagation cost, core, roles, 1-10 score, and the type: `core-periphery` when the core holds at least 6% of the services, else `hierarchical`. They are the MacCormack / Baldwin / Sturtevant metrics |
| `conformance.build_conformance_report` | Structural edges, declared rules | Violations, cycles, `cycles_determined` |
| `blast_radius.cross_repo_blast_radius` | `adjacency(impact=True)`, co-change at `BEHAVIORAL_EDGE_WEIGHT` (0.5) | Impacted services with `distance` (hops) and `score` (0 to 1, nearer and structural rank higher), `undetermined_targets`. REST takes `target` (node ids or repo aliases), `max_depth` (3) and `include_behavioral` (true) |
| `breaking_change` | `contract_links`, previous and new stores | Provider breaks with the consumer files they reach |
| `test_impact.analyze_workspace_test_impact` | `contract_links`, each consumer repo's test reachability from the link's `consumer_symbol_id` | Tests to run, unresolved rows with reasons |
| `diagnostics.build_diagnostics` | Contracts, `contract_links`, extraction stats | Counts, unmatched reasons, weak links, coverage |
| `report estate` (`report/sections/estate_*.py`) | `system_graph.json`, `contracts.json`, `graph_evidence`, the architecture metrics, `workspace.db` health, each member index | Workspace summary, system map and architecture, contracts and dangling calls, health and churn per repo, riskiest seams (`seams.rank_seams`), where to start |

Service links reach the graph views (cycles, metrics, conformance, blast radius).
Breaking changes, test impact and diagnostics read `contract_links` only, since a
service link has no provider route.

### Conformance rules when a service's name moves

Rules match on the node id, the repo alias and the display name. A rule written with a
service's folder name also works, and `workspace check` prints the name to write now.

A name can move to another service. When the package in `apps/api` is `api-service` and
an SDK's package is `api`, a rule for `api` no longer says which one it means:

- The first update after an upgrade that renames services notes what every service was
  called, so the rule keeps covering `apps/api`.
- With no earlier graph, as in a clean CI checkout, the name could mean either service.
  Until the rule says which one, a rule that forbids covers both, a rule with `allow`
  covers neither, and the warning says so.
- Writing the new name, or the id (`shop::libs/internal-sdk`) for the other service,
  ends the warning.
- A name that is also a repo's alias always covers that repo too, so there the rule keeps
  its warning.
- A pattern (`api*`) keeps the services it covered in the same way. When it still matches
  all of them it can also gain one by a new name. The update that changes the names says
  which, once, and `workspace check` repeats it until the next update.

### Evidence state

`graph_evidence.graph_evidence(graph)` runs once over the graph and returns a state
with named reasons. Each rule is one function in `_RULES`:

| Reason | State |
|--------|-------|
| `too_few_services` | `insufficient` |
| `no_cross_service_edges` | `insufficient` |
| `build_edges_only` (every edge is a `package` edge) | `partial` |
| `services_without_runtime_edge` (linked only by a `package` edge) | `partial` |
| `isolated_services` | `partial` |
| `repos_without_contracts` (read, yielded nothing) | `partial` |
| `routes_left_out` (located, served path not settled) | `partial` |

The state is the worst any reason implies; no reason is `measured`. What each output
does with it:

| Output | `insufficient` | `partial` |
|--------|----------------|-----------|
| Architecture metrics | Score, propagation cost, core size and cycle count are `None`, core members and roles empty; type `undetermined` | Figures computed, reasons attached. Every view prints `evidence.coverage` beside the score |
| Conformance, `workspace check` | `cycles_determined: false`; "dependency cycles not determined", exit 0 | "no dependency cycles among the edges detected (partial evidence)" |
| Blast radius | `evidence` attached | `evidence` attached |
| MCP `get_architecture`, `get_blast_radius`, `get_conformance`, REST | Carry the same `evidence` block | Same |
| MCP `get_risk`, `get_change_risk` cross-repo parts | `graph_evidence` with state and reason | Same |

In every state, blast radius lists in `undetermined_targets` each target the walked
adjacency has no edge at, so an empty impact set there reads as not seen.

Test impact reads the links rather than the graph, and an empty answer names its
[reason](../reference/WORKSPACE_CONTRACTS.md#test-impact).

### Persistence

Everything lives in `.repowise-workspace/`:

| File | Holds | Stamp |
|------|-------|-------|
| `contracts.json` | `contracts`, `contract_links`, `service_links`, `service_names`, `extraction_stats`, `repo_provenance` | `CONTRACTS_VERSION`; per repo `head`, `config_fp`, `services_fp`, `indexed`, `extracted_at`; the service-name map's `fingerprint` |
| `cross_repo_edges.json` | Co-change pairs, package dependencies, repo summaries | File mtime against each repo's `state.json` |
| `system_graph.json` | Nodes, edges, diagnostics, `repo_provenance` | `version` |
| `run_view.json` | Programs, topics, stores, outside systems, and the edges between them, each with the file it was read from | `RUN_VIEW_VERSION`; a file of another version is not read |
| `breaking_changes.json` | Provider breaks since the previous store | `generated_at` |
| `conformance.json` | Violations, cycles, `evidence` | |
| `analysis_config.json` | The `contracts:` and `conformance:` settings the last analysis ran with, and the version of each format it wrote. Either one changed: the next update runs the analysis with no repo changed | `WorkspaceConfig.analysis_fingerprint()`, `update/phases.py::_analysis_stamp` |
| `briefings.json` | The model's text for `GET /api/workspace/briefing`: the last 20 overviews, and 20 windows of each kind. Deleting it costs a model call to write again | `PROMPT_VERSION` in `workspace/briefing.py` |
| `member_refresh.json` | One digest per member repo | `update_cmd/member_refresh.py::member_fingerprint` |
| `workspace.db` | Path and symbol lookup, components, recent changes, health, freshness, the per-repo figures `GET /api/workspace` and `/graph` serve | Each repo's `state.json`; the figures also by `wiki.db` stat, read live when it moved; safe to delete |

`member_refresh.py` lives in `packages/cli/src/repowise/cli/commands/update_cmd/`.
Each repo's own `wiki.db` also carries a schema stamp in `PRAGMA user_version`
(`persistence/database.py::schema_stamp`), so opening an unchanged store skips the
schema reconcile.

### Serving a workspace that another process updates

A running `repowise serve` or MCP server reads the files under `.repowise-workspace/`
again when another process rewrites them, for example `repowise update --workspace` run
by a worker in another container.

- It checks them on workspace requests and tool calls, at most once every 2 seconds.
- It reloads them only while `.repowise-workspace.yaml` lists the members the server
  started with and the files name no other repository. A repository added to the
  workspace reaches users after the server restarts.

Scoped tokens hold per repo, by alias or repository id. The server checks the member list
on each workspace page, `GET /api/workspace` or workspace chat request, so adding a
repository closes them to a token that does not list it. After a member is removed, they
stay closed to a token that does not list it until the cross-repo data is rebuilt without
it.

### Incremental rules

| Change | Re-extracts | Re-matches | Reuses |
|--------|-------------|------------|--------|
| A repo's HEAD moved, its tree is dirty, or upstream marked it changed | That repo | Everything | Every other repo's stored rows |
| A repo's stored services differ from the ones its rows were placed in (`services_fp`) | That repo | Everything | Every other repo's stored rows |
| An extraction setting (`detect_*`, `exclude_globs`, `contract_project_pattern`), the published-package set or the message-type set | Every repo | Everything | The co-change overlay, when no repo changed |
| A matching setting (`service_bases`, `manual_links`) or a `conformance:` rule | Nothing | Everything | All stored rows; the service-name map when its fingerprint holds |
| `CONTRACTS_VERSION` moved, or no stored contracts | Every repo, once | Everything | Nothing |
| Nothing | Nothing; the cross-repo phases do not run | Nothing | Everything |

Details the table compresses:

- `ContractConfig` fields declare `stage` in field metadata; the extraction
  fingerprint (`_extraction_config_fingerprint`) hashes only extraction settings.
  `test_contract_config.py::test_every_setting_declares_its_stage` fails on a field
  that declares neither.
- Files repowise writes itself (`.claude/CLAUDE.md` and the other managed editor
  files) do not make a tree dirty; a user's edit to one does.
- `WorkspaceIndex.ensure` opens symbol indexes only for re-extracted repos and the
  repos that publish packages they may import.
- The co-change overlay is reused when it covers exactly the current repos and no
  repo was re-indexed after it was written.
- The service-name map's fingerprint covers each repo's HEAD, the workspace root's
  gated files and the registered source names. It is reused only on a run that
  re-extracts no repo.
- A no-change update refreshes read snapshots, editor files and the DB freshness
  stamp only for members whose `member_fingerprint` moved. The digest covers the
  store and its WAL, `state.json`, `config.yaml`, the gitignore stack, the editor
  files, HEAD, the repowise version with the editor generator and templates, and
  the UTC date, so an unchanged repo still refreshes once a day. A configured
  database (`REPOWISE_DB_URL`) and an explicit `--agents-md` always refresh; a
  failed refresh is not stamped.

## Seams and registries

| Registry | Where | An entry declares | Enforced by |
|----------|-------|-------------------|-------------|
| HTTP dialects | `extractors/http/extractor.py` `PROVIDER_DIALECTS`, `CONSUMER_DIALECTS` | `name`, `extensions`, `requires`, `extract` | `test_dialect_registry.py`, `test_extraction_dialect_budget.py` |
| Topic, socket, gRPC, data dialects | `DIALECTS` in `extractors/topic/`, `socket/`, `grpc/`; `PROVIDER_DIALECTS` and `CONSUMER_DIALECTS` in `data/` | The same; a table dialect's rows each declare `requires` and an `origin`, and the dialect's gate is the union of its rows' (`rows_gate`) | The same two, plus `test_origins.py` |
| Contract origins | `origins.py` `ContractOrigin`, `ORIGIN_CONFIDENCE` | One confidence per value | `test_origins.py` |
| Link strategies | `origins.py` `LinkStrategy`, `STRATEGY_CONFIDENCE` | One factor per value; `match_type_for` derives exact, candidate or manual | `test_origins.py` |
| Type matchers | `matching/__init__.py` `MATCHERS` | Optional `deferred`, `accepts`, `keys`, `passes` | Per-type matching tests |
| Service-name sources | `service_names/__init__.py` `SOURCES`, sorted by name | `name`, `filenames`, optional `under` and `marker`, `read` | `test_service_names.py` |
| Evidence rules | `graph_evidence.py` `_RULES` | One function returning a reason or `None` | `test_graph_evidence.py` |
| Network probe | `network_probe.py` `PROBE_ROWS`, sorted by language | `language`, `extensions`, `tokens`, `hash_comments` | `test_network_probe.py` |
| Third-party services | `matching/third_party.py` `THIRD_PARTY_SERVICES`, sorted by name | `name`, `base_words`, `paths` | `test_third_party_services.py` |
| Edge kinds | `system_graph.py` `_CONTRACT_TYPE_TO_EDGE_KIND` | Contract type to edge kind | `test_system_graph.py::test_contract_type_to_edge_kind` |
| Package ecosystems | `manifests.py` `SCANNERS` | One function yielding cross-repo package edges | `test_manifests.py` |

Beyond the entry's own fields, the tests hold these rules:

- `test_dialect_registry.py`: `EVERY_FILE` only on contract formats (`.proto`, `.sql`,
  `.prisma`), and names unique per contract type.
- `test_extraction_dialect_budget.py`: a source-code dialect costs at most 40% of one
  identifier-led regex pass over the same text, timed in the same process.
- `test_service_names.py`: a broad glob (`*.yaml`) carries `under` or a `marker`, and only
  gated files are opened.
- `test_network_probe.py`: no extension belongs to two rows, and every token compiles.
- `test_extraction_walk_budget.py`: one tree walk per repo, each file read once.

## Trust model

The confidence of each origin and strategy, and how a link's follows from them
(`origins.link_confidence`), are in
[WORKSPACE_CONTRACTS.md](../reference/WORKSPACE_CONTRACTS.md#how-a-contract-and-a-link-were-made).
Rules that follow from them:

- A dialect picks an existing origin; it never sets a number. A new way of
  establishing a contract adds one `ContractOrigin` row.
- `match_type` is derived from the strategy, never set on its own.
- A system-graph edge carries the strategy of the link that gave it its confidence,
  `manifest` for a package edge, and none for co-change.
- A stored link without a strategy is read through `legacy_strategy`; that store's
  version is older, so the next update re-extracts it.
- Diagnostics reports links at or below `WEAK_LINK_CONFIDENCE_THRESHOLD` (0.4) as
  weak.

## Performance model

- **Two walks per repo**: one for extraction, shared by every extractor, and a pruned
  one for the service-name sources. [Gates and masks](#per-repo-extraction) are paid
  once per file.
- **Network probe**: one compiled alternation per extension, one search per file that
  produced no consumer; the comment mask is paid only on a hit.
- **Matching is dict-indexed** and runs over the whole set every time; it costs
  milliseconds against seconds of extraction.
- **Graph views are linear** in nodes and edges, and cycle enumeration is capped.
- **A no-change update** costs module import and the per-repo HEAD and staleness probes.

## Contributor recipes

### Add a contract dialect

1. Pick the contract type and create one module in `extractors/http/`, `topic/`,
   `socket/`, `grpc/` or `data/`. A broker or client that fits an existing table
   shape (`TopicCall`, `SocketCall`, the gRPC stub rules in `grpc/languages.py`) is
   rows in a table, not new code. A client whose methods are too common to read on
   any receiver (`send`, `produce`) is a `ReceiverCall` row: read on the names the
   file declares with the client's type.
2. Declare `name` and `extensions` (from `extractors/langs.py`).
3. Declare `requires`: tokens one of which every match needs, such as the library's
   import or the decorator's name. Each table row declares its own. Use
   `EVERY_FILE` only for a contract file format.
4. Declare an `origin` from `ContractOrigin` on each row, or pass one to
   `build_contract` (HTTP: `build_provider_contract` / `build_consumer_contract` in
   `http/dialect.py`; data: `build_table_provider` / `build_table_consumer` in
   `data/dialect.py`). Pick the value whose description matches what established
   the contract.
5. Read through the shared helpers (`calls.call_sites`, `calls.code_matches`,
   `strings.Arg`) so the comment rule and constant resolution apply. Do not add a
   comment check, constant table or path normalizer of your own.
6. If contracts span files, offer `repo_pass()` returning a `RepoPass`.
7. Append the dialect to its type's registry tuple. Order matters only where two
   dialects read one call alike: the first contract per file, id and role is kept.
8. If the two ends can name one thing differently, add a pass or `keys` rule to the
   type's `TypeMatcher` in `matching.MATCHERS`.
9. Add the dialect's tests beside its type's (`test_topic_dialects.py`,
   `test_socket_dialects.py`, `test_framework_dialects.py`,
   `test_data_contracts.py`, the `test_*_clients.py` files): a real snippet that
   yields the contract, one that must not (a lookalike call, a commented-out use),
   and the origin. Run `test_dialect_registry.py`, `test_dialect_comments.py`,
   `test_extraction_dialect_budget.py` and `test_origins.py`.
10. Add the library to the support matrix in
    [WORKSPACE_CONTRACTS.md](../reference/WORKSPACE_CONTRACTS.md#what-is-read). If the change
    alters stored rows, check `git log` on `contracts.py` since the last release tag
    before touching `CONTRACTS_VERSION`: it moves at most once per release.

### Add a service-name source

1. Create one module in `service_names/` that defines `read(file: SourceFile)`
   yielding `Claim` rows, and a module-level `SOURCE = ServiceNameSource(...)`.
2. Declare the gate: `filenames` (case-insensitive globs on the file name), plus
   `under` (ancestor directory names) or `marker` (text that must occur) when a glob
   could admit ordinary files. Parse with `yaml_docs.load_yaml_docs` for YAML.
3. In each `Claim`, say where the name points: `at` (the directory the service is
   built from), `aliases` (repo aliases the file names, such as an image basename),
   `ref` (an `ENV` key whose value is a host, resolved through the finished host
   map) or `own_repo` (the repo holding the file, kept only when it is the only name
   the source places there). Use `base.host_of` to read address values. A gateway
   states `route=Route(prefix, upstream)` claims instead, with `base.literal_prefix`
   for its path patterns; the engine settles them into `GatewayRoute` rows the HTTP
   matcher applies (`matching/http.py::gateway_pass`). A name also gets the service
   `at` is in. A route's target that no file names is the one service of the gateway's
   repo whose folder or package name it is (`catalog-api` is `Catalog.API`); a name two
   services share is not placed. `base.address_target` reads a route's target: an
   address on `localhost` is the one service of the gateway's repo that a `PORT` claim
   (`launchSettings.json`) puts on that port.
4. Add `SOURCE` to `SOURCES`, keeping it sorted by `name`.
5. Copy a real config file into `tests/fixtures/service_names/<estate>/`, with
   `.keep` files for the repo directories it names, and add a test in
   `test_service_names.py` asserting the names it maps and the ones it must not
   (a test-resource file, a template, a name shared by two repos).
6. Add a row to the sources table in
   [WORKSPACE_CONTRACTS.md](../reference/WORKSPACE_CONTRACTS.md#service-names).

### Add a probe row or an evidence rule

A client library the probe should count is one token in its language's
`PROBE_ROWS` entry; a new language is one row. A new kind of missing evidence is one
function in `graph_evidence._RULES` returning an `EvidenceReason` with its state;
add its case to `test_graph_evidence.py`.

## Per-transport naming and matching rules

The user reference ([WORKSPACE_CONTRACTS.md](../reference/WORKSPACE_CONTRACTS.md)) states what a user can act on. These are the finer rules the dialects and matchers apply.

### Names and gating

- A topic, queue, exchange or route name resolves from a literal or a name the same file assigns exactly once to a literal (Python, Go, Java, PHP class constants, and JS/TS `const` including object and enum members such as `QUEUES.ticketSold`).
- socket.io, amqplib `publish`/`consume`, BullMQ, Redis, NATS and NestJS calls are read only in a file importing the library, since `emit`, `on`, `publish` and `subscribe` are common method names. Redis `XADD` is a provider and `XREAD`/`XREADGROUP` a consumer.
- Dapr: Java and JS/TS calls need a receiver the file declares as `DaprClient` / `DaprServer`. Python `publish_event` and `@app.subscribe` take the topic as a keyword or the second positional argument and are read only in a file importing `dapr.*` or `flask_dapr`. Go `PublishEvent` / `PublishEvents` and `Subscription{PubsubName, Topic}` literals (under any import alias, slices too) are read only in a file importing the Dapr Go SDK. `/dapr/subscribe` route responses are read in JS/TS, Python and Go.
- JMS sends count only on a receiver named for JMS (`jmsTemplate`, `orderJmsTemplate`, `getJmsTemplate()`). ActiveMQ and IBM MQ `queue://` names read as the bare queue.
- C# integration events: `new T(...)` of a declared `IntegrationEvent` subclass reaching `PublishAsync` / `Publish` or a repo method taking an `IntegrationEvent`. The id is the short type name. `IIntegrationEventHandler<T>` counts only for events no registration subscribes.
- Pusher channels keep their wire prefix (`private-orders.{param}`). Echo `.listen('.order.shipped')` (leading dot) meets `broadcastAs()` returning `order.shipped`.
- RabbitMQ: a queue named through its declaration's result (`q.Name` after Go `QueueDeclare`, amqplib `assertQueue`, pika `queue_declare`) resolves when the file declares it with a settled name. In a binding, an empty key or pattern matches everything and a key the source does not settle matches nothing. When no consumer of the bound queue is found, the binding site itself is linked.
- Laravel: a job's declared queue (`public $queue`, `$this->onQueue()`, `viaQueue()`) is found by the class's fully qualified name. A Laravel job class links only to a Laravel dispatch of that class, never to a raw publish on a queue of the same name.
- Embedded databases: a table is local when the file opens SQLite, or when the repo's code names an embedded engine and no server database (Postgres, MySQL, SQL Server).

### Tables

SQL text in code:

- C and C++ SQL strings include adjacent compile-time literals. As a prefix/suffix heuristic, printf placeholders attached to a literal identifier are omitted: `item%s` reads `item`, and `shard%02d` reads `shard`. Fully dynamic names, names with placeholders inside a component, underscore-delimited fragments and names with a dynamic schema are skipped. The scanner does not evaluate preprocessor conditions, so it also reads strings in `#if 0` blocks.
- In Rust, a query is read from a string or raw string, in a macro such as `sqlx::query!` or in a call. The text of a `const` or `static` counts for the functions of the same file that read it. Test modules and test functions are left out. Diesel and SeaORM queries, which hold no SQL text, are not read.

One consumer row per file and table:

- A file has one consumer row per table (query builders: per table and verb), on the function that uses the table first. The other functions of the file that use it are in the row's `meta.places`, each with its `line`, `verb` and `symbol_id`. What one function reads and writes, as `get_execution_flows` shows it, counts them all.

Which declarations define a table:

- A `CREATE TABLE` in a `.sql` file or in an Alembic, EF Core, Knex or Laravel migration counts, in any service of the repo. One in a test does not, and neither does an `ALTER TABLE`. A table that a test creates links to no reader in another repo.
- EF Core migrations are replayed in order, so a table a later one drops or renames is not declared under its old name. An EF Core entity goes by the table its `[Table]` attribute or `ToTable` call names with a literal or `nameof`, in any file, and by its `DbSet` property when neither does. A name without a schema takes the one its context passes to `HasDefaultSchema` as a string.
- `.sql` files are read up to 8 MiB, including schema dumps with data rows. DDL is parsed without building data-statement syntax trees. Larger files are skipped, with their path, size and reason in the traversal debug log. This limit is independent of the main index's file-size setting.
- A repository's `sql_dialect` is honored. Without a setting, backtick-quoted DDL is read as MySQL. If the SQL parser cannot parse a `CREATE TABLE` (a ClickHouse engine, T-SQL storage options, some MySQL indexes), the table is still named from its literal declaration header, without validating the body.

Two databases in one repo:

- When one repo keeps the schema scripts of two databases and both create a table, a service links to the script that also creates its other tables, and not to a model in a service on the other database. Its other tables have to say so: it uses two or more that only that script creates, and none that only the other one creates. Otherwise it links to both.
- Migrations are read as steps of one database.

### Maven code contracts

Contracts are named by the full Java name (`com.acme.client.Order.Builder.build`) in the package `groupId:artifactId`.

When a module counts as published:

- A module deploys when its pom, or one in a directory above it, declares `distributionManagement`, a release plugin or a release parent.
- A module whose poms skip `maven-deploy-plugin` is not published. It stays published where a profile, an `<execution>`, a `combine` attribute, nexus-staging or central-publishing can undo the skip, unless its own pom sets `maven.deploy.skip` to true.
- A module that skips deploy and is uploaded by any other plugin counts as not published.
- A parent pom outside the repo and `.mvn/maven.config` are not read: a module that skips deploy only there is published, and a module whose skip is undone only there is not.
- With a `pom.xml` at the repo root, only the modules of its build are published, and a `<modules>` in a profile is not read.

What is not published:

- Anything in a war, a Spring Boot module, a Kotlin file, a source directory other than `src/main/java`, a class whose path reads as a test, or a module with a `module-info.java`.
- A protected member, a field, an enum constant, or a member of a type whose name two types of its file share.
- A class whose directory is not its package gets a wrong name, which no import matches. A builder method that Lombok's `setterPrefix` renames is published without the prefix.

How imports consume them:

- An import in another repo consumes what it names and the members below it. An import of a constant consumes its type. An import of a whole package, or in a Groovy file, consumes nothing.
- A class that another module of its repo also holds, or that two repos publish, gets no consumer. A name that a package of another ecosystem also has goes to that package.
- Overloads share one contract, so the removal of one of several is not reported.

How calls consume them:

- A Java call in another repo consumes the public member it names, at its line, in the method that holds it, or the class for code outside a method. A link stays one per file. Where an import of the file consumes the member too, the link is the import's and names no method; where none does, it names the first that calls.
- A construction consumes the constructor, or the type where no constructor of it is an export. An anonymous class (`new Client() {}`) consumes nothing.
- A call of a member the type does not declare (an inherited one, or `values()` of an enum) consumes nothing and is counted in `code_unresolved_calls`.
- Only the calls of [References into packages](../layers/LANGUAGE_SUPPORT.md#references-into-packages) count. Where the stored calls of a repo are incomplete or of another version, none of them is a consumer, and its imports still are. Its files that import a class of the module, and such a Kotlin or Scala file, are counted in `code_calls_unknown`; a file that imports only the whole package is not.
- The calls, like the imports, are those of the last index, so a file edited since keeps its old ones.
- `this.c.m()` in a method that also declares a `c` of a JDK type, or of a type written in full or as a type variable, is not read.
- In a file where a class, or a repo parent of one, extends or implements a type outside the repo, a type that only a package import (`import com.acme.*;`) supplies is not read, since an inherited member type could hide it. Its calls are not consumers.

A stored call is read as it is, so some calls consume the wrong member:

- It holds no arguments. A call that selects an overload only a supertype declares (`send(1)`, where the type has `send(String)` and its supertype `send(int)`) is read as the type's own method.
- Its type can be wrong where two things share a name: a later declarator (`Conn a = null, c = null;`) and a field, a lambda parameter with no type and a field (in a field initializer or a static block, or with a capitalised name), a local and a field read outside the local's block, a parameter and the field in `this.f.m()`, a local or member class (an inherited one too) and an imported one, an inherited field and a field of the enclosing class.
- Of two methods, or a type and its method, that share a line, it names one for the calls of both.
- The member is found by name alone. In a class with no constructor, a method with the name of the class is read as its constructor, and a call of an inherited method with the name of a member type as that type.

### Package manifests

- **npm**: a repo publishes its root `package.json` and its declared workspace members, so a vendored or fixture `package.json` never claims a name.
- **composer**: every `composer.json` up to three directories deep counts, outside `vendor/`, hidden directories, tests, fixtures and examples. This covers split packages such as `src/Illuminate/Support/composer.json`.
- **Python**: a repo publishes the distribution its root `pyproject.toml` names and those of its `[tool.uv.workspace]` members. Dependencies are read from those `pyproject.toml` files (`[project]` and optional dependencies, Poetry dependencies and groups) and the `requirements*.txt` beside them. Names compare in PEP 503 spelling (`Acme.Core` is `acme-core`). Lock files and `setup.cfg` are not read.
- **Maven**: local reactor modules, parents, properties and dependency-management versions are resolved, then an active direct compile/runtime dependency links only when exactly one workspace project publishes that `groupId:artifactId`. Test, provided, system, optional, profile-only and external dependencies create no edge. When a repo has a root `pom.xml`, only that reactor can publish. Maven is never run, and user settings, plugins, transitive dependencies, imported BOMs and generated sources are not read or inferred.
- **CMake**: unconditional calls in repository-owned `CMakeLists.txt` files are read without running CMake. `add_subdirectory(../shared shared-build)` and `FetchContent_Declare(lib SOURCE_DIR "${CMAKE_CURRENT_SOURCE_DIR}/../shared")` both produce a `cmake_path` dependency when the directory exists in a sibling workspace repo.
  - The most specific workspace root owns a directory. Aliases tied at that root are ambiguous and produce no link.
  - Relative `add_subdirectory` paths are relative to the declaring file. For `FetchContent_Declare`, only a local `SOURCE_DIR` anchored at `${CMAKE_CURRENT_SOURCE_DIR}` is supported.
  - A bare relative path, a download destination or an earlier declaration of the same name in that file makes the match uncertain. Those cases are skipped, and so are build trees, vendored lists and paths that need other variable expansion.

### MassTransit

A message is routed by its .NET type, so its contract id is `topic::<namespace>:<type>` (lowercased), in any repo of the workspace. A type counts as a message only when declared at the top level of a non-generic type in a project matching `contracts.contract_project_pattern`. A `Send` or `Publish` argument that is not such a type produces no contract. Producers are `Publish`, `Send`, `SchedulePublish`, `ScheduleSend`, `ScheduleRecurringSend` (generic and argument forms), `Respond`, `IRequestClient<T>` and saga `Init<T>`, plus extension methods wrapping them. Receivers declared as `IMediator`, `ISender` or `IPublisher` are skipped. Consumers are `IConsumer<T>` (including `Fault<T>`), closed open-generic consumers and registration helpers, and saga events. A name matching two messages is skipped, and a bare name matches by short name only when the repo declares no other type with that name.

### HTTP route prefixes and client bases

- Mount prefixes read: `APIRouter(prefix=...)` and repo subclasses passing `prefix` on, `include_router(prefix=...)` with a literal or module constant, Flask blueprints imported from the module that builds them, flask-restful / flask-restx `Api(prefix=...)` and restx `add_namespace(ns, path)`, Express `app.use('/x', router)`, Go route groups, Laravel `Route::prefix(...)->group(...)` and `Route::group(['prefix' => ...])`, Fastify `register(plugin, {prefix})`, Koa `new Router({prefix})` and nested `router.use()`, hapi `register({plugin, routes: {prefix}})`, Axum `.nest`, Actix `web::scope`, Rocket `.mount`.
- A Fastify, Koa or hapi plugin mounted at two different prefixes is left out. A Go group handed to a package-level register function (`articles.Register(v1.Group("/articles"))`) serves that function's routes under the group, at both prefixes when registered under two. A group from `g.Use(mw)` serves under `g`. Once indexed, a Go register function called only where another copy is imported (a duplicate router package nothing mounts) registers no routes.
- An Express router handed to a module's exported function (`require('./routes/users')(api)`) serves that function's routes under the router's mount. A function handed routers at two prefixes keeps its in-function paths.
- Laravel `routes/api.php` serves under `/api` unless `bootstrap/app.php` (`apiPrefix`) or a route provider says otherwise. `Route::resource` / `apiResource` expand into their routes.
- NestJS: `setGlobalPrefix` (minus its `exclude` list), then URI versioning (`enableVersioning`, `@Version`), then the `@Controller` prefix. Each may be a constant of the file or one it imports, by a relative path or an alias of the `tsconfig.json` (`js_constants.py`). When one is not settled, such as a prefix read from the environment, the app's routes are left out and counted.
- ASP.NET: a controller with no `[Route]` serves under its nearest base class's (in any file), and `[controller]`, `[action]` and `[area]` are replaced per action. Azure Functions `[HttpTrigger]` routes default to the function name when no `Route` is set.
- Javalin: `app.get`, v7 `config.routes` and `ApiBuilder` paths. Feign `@FeignClient` with Spring MVC annotations reads its `name` as the host.
- Client bases: an axios, ky, got or ofetch instance's `baseURL` / `prefixUrl`, also from another file. Angular `HttpClient` on any receiver typed or injected as `HttpClient`, with `environment.apiUrl` folded from `src/environments/` (an interceptor's base is not read). Node `request` with a URL or options object in a local, and a base from a required `module.exports = { ... }` module, a member that reads one environment variable taking the variable (`commonjs.py` states when it does not). C# `HttpClient` takes the `BaseAddress` its typed (`AddHttpClient<T>`), named (`CreateClient("name")`) or Refit (`AddRefitClient<T>`, `RestService.For<T>`) registration sets in the same repo, none when a type is registered twice with different bases. C# also reads URLs in locals and `const` / `readonly` fields, `new Uri(base, path)` and `CombineUri`, and wrapper methods whose body sends a string parameter. Apache HttpClient reads a base passed to a helper's constructor in another file.
- An OpenAPI 3 operation's route is its path under the path of the document's `servers` URL, so `/owners` under `http://localhost:9966/petclinic/api` is `/petclinic/api/owners`. Swagger 2.0 reads `basePath` the same way. When the servers list names different paths, the operations stay at the root.
- `prefix_stripped`: a client wrapper may add a prefix that the call does not show (`/auth/login` for `/api/v1/auth/login`). When such a call names no host or base, and exactly one route in another service of the caller's own repo is its path behind a mount or version prefix, it links there, also when another repo serves the shorter path exactly. A native `fetch` writes its whole path and keeps the exact route. A call that its own service serves is not moved.
- `prefix_stripped` and `param_segment` never link a call whose base or host points at a service nothing places. `param_segment` prefers the most literal route, and a route in two or more repos links to none.

#### Thin wrappers (JS and TS)

A thin wrapper is a function, or a member of an object literal, whose one request starts its path with a parameter:

- ``get: url => superagent.get(`${API_ROOT}${url}`)``
- `request(method, path)` calling ``fetch(`${API_URL}/${path}`, { method })``
- `request(options)` calling `fetch(options.url, options)`

Each call to it (`requests.get('/user')`) is read as a request with the caller's arguments put in, through as many layers as the code stacks.

- Wrappers and the string constants they prefix travel to the files importing them by relative or `@/` paths. Any other client call built on an imported constant (``fetch(`${API}/orders`)``) gets its path too.
- An exported constant read from the environment with a literal fallback (`process.env.API_URL || 'http://localhost:8080/api'`) takes the fallback.
- A `fetch` or wrapper call that names a method the file does not settle (`request('/orders', json(body, 'PATCH'))`) is left out, not read as a GET, unless the wrapper's name says it (`apiPost`).

#### Python calls resolved through the index

A `requests`, `httpx` or `aiohttp` call is also resolved through the index (`extractors/library_calls/`) when its URL is written somewhere else: in a constant or setting of another file, a field of the client's class, a function's return value, or the caller of the repo's own request helper. It needs an index that holds the repo's package calls (`external_call_sites`).

- A helper's request appears at each call that names a path (`_get("projects/all")`), with `hops` in its `meta` for the functions in between.
- A call is also read when the library function is held in a variable or a parameter (`send(url)` after `send = getattr(requests, verb)`), or when the call is handed to `asyncio.to_thread`, `run_in_executor`, `submit`, `run_in_threadpool`, `run_sync`, `async_to_sync` or `sync_to_async`.
- A URL that takes more than 16 values, or that only exists at run time, is not resolved this way. Neither is one that starts with the `url` of a record (`f"{repo['url']}/forks"`) when the code writes an address with a path into it, as that path would be missing. Such a call keeps only what its own line shows.
- A call that can send several verbs has the method `*`, except a library function that is picked from a table by a key the caller writes: that call is not read.
- A setting read with a default (`os.getenv("API_URL", "http://localhost:8000/api")`) takes the default's path, unless a deploy file sets another address on the program the call is in.
- The work for one file is limited. When a file reaches the limit, no call of its repo is resolved this way, as a part of them could show a wrong path. The log names the file, and `library_calls_cut_short` in the extraction stats counts the library calls left out, one inside a shared helper once.

### Service-name sources and gateways

- A call through a setting gets the path of the setting's value in front of its own. A value with no path leaves the call as written. A value gives no path where it has a query, a fragment, a `.` or `..` segment or a character in its path other than a letter, a digit, `-`, `.`, `_` and `~`, and where two files give the key two paths.
- Where `service_bases` places the setting and no file places it at the same repo, the call takes a base path of its target only where it does not start with one already, a route of the target serves it under exactly one base path and none serves it as written, and that route names a resource after the base path (`/{id}` and `/health` do not).
- A call on a member of a required `module.exports = { ... }` module that reads one environment variable (`billingUrl: process.env.BILLING_URL`) has that variable as its base token: `BILLING_URL`, not `billingUrl`.
- A gateway source states routes: a path prefix the gateway forwards to a service, and the path it forwards. Each is a `gateway_route` edge from the gateway to the service, also when both are services of one repo. There, a name no file places is the one service whose folder or package has it (`catalog-api` is `Catalog.API`), and a call takes the route only when it reaches the gateway's own service or is made there.
- A call that reaches the gateway (its host names the gateway, or a relative call from the gateway's own pages) is linked to the routed service on the forwarded path, or becomes a `host_only` edge when no route there serves it.
- A YARP target on `localhost` is the one project of the gateway's repo whose `launchSettings.json` has that port. A value Maven fills in (`name: @project.artifactId@`) stays unread, and the rest of the Spring file is read.
- compose reads `${VAR-default}` and `${VAR:-default}` as the default. A missing or empty `build` context (an uninitialised submodule) counts as no build, and the build context's Dockerfile directory also counts.
- A `k8s_service` manifest maps to its own repo only when it declares no other Service.
- `spring_base_path` reads a module's own `src/main/resources/application` or `bootstrap` file, not a profile file. A module given two different base paths gets none.
- Gateway rewrites: Spring `StripPrefix`, `PrefixPath` and `RewritePath=/x/?(?<s>.*), /y/${s}`, Zuul `stripPrefix`. An nginx `proxy_pass` with a path replaces the location prefix, one without passes the path unchanged. The nginx gateway is the repo holding the file. A Spring gateway is the repo holding the module's `application` file, or for a config server's `gateway.yml` the app its name spells. Ocelot, YARP `PathPattern` and `MapForwarder` templates rewrite only when both end in the same variables (`/catalog-api/{everything}` to `/{everything}`).
- A route whose forwarded path or target is not read (a Host or Method predicate, `SetPath`, a service outside the workspace, a prefix sent two ways) rewrites no call but keeps a shorter prefix from claiming its paths. The longest matching prefix wins. Blockers alone at one prefix each keep their edge.

### Deploy files

What the service-name reading finds about programs is stored in `contracts.json` (`service_names.workloads` and `service_names.images`), and `deployed.py::deployed_units` joins it into one row per program. The files read, and what is known of each, are in [WORKSPACE_CONTRACTS.md](../reference/WORKSPACE_CONTRACTS.md#what-the-deploy-files-run).

- An image is placed by the last part of its name: the `image` a Compose service gives its own `build`, else a repo alias, then a Dockerfile's folder or a service's folder, in any repo of the workspace. 
- Programs of one file on one folder that start different commands or images are separate rows. Several deploy files describe one system, so the file that starts the most programs on a folder says how many there are.
- A workload of another file joins the program with its name, or with its command and image. Where the folder has one program, it is that program. Where it has several and none fits, it is listed apart (`unmatched`). A job that ends or has a schedule is always a row of its own.
- A workload whose image name is a variable or a template is one more start of the program or store with its own name, when exactly one has it. Otherwise it is left out and counted (`unread`).
- A Dockerfile that no deploy file names is a program only in a repo with no deploy file.
- A file that cannot be opened, is over 512 KB or that a reader fails on is skipped, and the other files are still read. The run view counts such files in a note (`unread_files`). A file that is no valid YAML or JSON says nothing and is not counted.
- A port or an image name with a variable or a Helm template in it is not known, and nothing is placed by it. In a command it stays unread, a template as `$value`. The exception is what Compose fills in itself: a default (`${PORT:-8080}`), and the `.env` file beside the Compose file. `build`, `image`, `ports` and `expose` take the file as it is on disk. `environment` takes it as committed, so every checkout gives the same connections, and only the host of an address is kept.

### Diagnostics coverage

HTTP coverage is calls resolved over calls located, plus one per file making a network call no dialect read. It is `None` for an artifact written before the probe. Files classed as tooling or build (`scripts/`, `.github/`, migrations, build configs) are left out of the probe, and a call from one that linked nothing is left out of every count. `http_link_coverage` uses the same denominator. Unmatched table reads collapse to one line per repo, and an orphan table declared in a model and a migration lists the second file under `other_files`.

### Calls with no route

What has to agree before one is named is in [Reading the diagnostics](../reference/WORKSPACE_CONTRACTS.md#reading-the-diagnostics).

`system_graph.py::run_system_graph_build` runs `mark_missing_routes` over the whole workspace on every update, after the diagnostics. It is not scoped to the repos that changed, because a route added in one repo clears a claim about a call in another. The stored facts leave few calls to ask about, and only those cost a `git grep`. When git or an index cannot answer, nothing is said.

## Limits

- Comments are masked in Python, JS/TS, Ruby, XML, Java, Kotlin, Go, C#, Rust, PHP,
  Apex, Proto and `.prisma` files (`_comment_mask` in
  [`extractors/base.py`](../../packages/core/src/repowise/core/workspace/extractors/base.py)).
  In any other file a commented-out match is read. A Python docstring example is read
  too, because the mask keeps strings.
- A gate is a substring test: it keeps a dialect off files it can find nothing in,
  not off every file that mentions its token.
- Service names are workspace-wide, not scoped per compose project or cluster. Two
  stacks reusing one name collide and the name is dropped. Helm templates and
  `ExternalName` services are not read.
- Only HTTP consumers resolve targets through the map, and only HTTP has service
  links.
- Gateway routes are prefix routes only. A relative call from a frontend repo other
  than the gateway's is not routed, since nothing says which gateway serves it.
  nginx regex locations are not read, and `${VAR}` resolves as an env key only in a
  `*.template` / `*.tmpl` file (envsubst); in a plain config it is an nginx variable.
- YARP routes built in code (`LoadFromMemory`, Aspire `AddYarp`) are not read, and
  `MapForwarder` only in `Program.cs` / `Startup.cs`.
- The network probe is lexical. It reads only extensions some extractor walks,
  counts a token inside a string literal, counts each file once whatever its call
  count, and a file whose calls were located but unresolved can be counted both
  there and as unresolved.
- A member's refresh digest does not read the working tree: an uncommitted edit the
  editor generator reads live shows at the next commit, index write or day.
- Data contracts have no field-level diff, and OpenAPI comparison has a
  [fixed boundary](../reference/WORKSPACE_CONTRACTS.md#openapi-comparison-boundary).

## See also

- [language-support.md](language-support.md#workspace-contract-extraction): the extractor tree
- [layers/GRAPH.md](../layers/GRAPH.md): the per-repo graph and the origin rule this layer follows
- [test-intelligence.md](test-intelligence.md): the test reachability cross-repo test impact joins against
