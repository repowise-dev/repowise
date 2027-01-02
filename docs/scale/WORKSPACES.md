# Workspaces

A workspace joins several related repositories. It shows which service calls which, what a change breaks in another repo, and which tests to run there.

Each repo keeps its own docs, graph and search. The workspace adds the links between them. Four words come up often:

- **Service**: a part of a repo that runs or is packaged on its own. One repo can hold several.
- **Contract**: something one service offers or uses, such as a route, a topic or a table.
- **Link**: two contracts that match, one offering and one using.
- **Base**: the start of a call's address, such as `${API_BASE}` or `https://api.example.com`.

| You want to | Go to |
|---|---|
| Set one up | [Quick start](#quick-start) |
| See your services and who calls whom | [System Map](#live-system-map) |
| Fix a missing or wrong link | [Fix the links](#fix-the-links) |
| Know what a change affects | [Before you change something](#before-you-change-something) |
| Set rules for dependencies and check them in CI | [Architecture conformance](#architecture-conformance) |
| Connect your agent | [MCP integration](#mcp-integration) |

How it works inside is in [architecture/workspace.md](../architecture/workspace.md).

---

## Quick start

Put the repos under one folder. That folder can itself be a git repo.

```
my-workspace/
  backend/          # git repo
  frontend/         # git repo
  shared-libs/      # git repo
```

```bash
cd my-workspace
repowise init .                             # find the repos, index them, link them
repowise serve                              # open the web UI
repowise search "authentication flow" --all # search every repo
```

`init` finds git repos up to 3 levels deep, skips linked worktrees and opens a plan screen with every repo selected. Press `r` to choose the repos and the primary repo, or `m` to add a model. No model is needed. The **primary** repo answers when nothing else says which repo is meant.

To skip the screen, pass `--yes`:

| Command | Repos | Primary repo of a new workspace |
|------|-------|--------------|
| `repowise init . --yes` | Every repo | The repo you ran from, else the one with the most tracked files |
| `repowise init . --yes --repos api,web` | Only these, by alias, folder name or relative path | The first one listed |

Without `--yes`, `--repos` opens the screen with only those repos.

Running `init .` again keeps the primary unless you pick another. It asks before dropping a repo you leave out, and with `--yes` it never drops one.

## When to use one

Use a workspace for a backend and frontend in separate repos, microservices, or a monorepo with other repos beside it. A single repo needs none, as `repowise init` also links the services inside it.

### Single repo vs workspace

| Feature | Single repo | Workspace |
|---------|-------------|-----------|
| Docs, graph, search | Yes | Yes, for each repo |
| Files that change together | Within the repo | Also across repos |
| HTTP, gRPC, socket and topic links | Between its services | Also across repos |
| Shared database tables | No | Yes |
| Packages | The third-party packages it declares | Also which repo uses a package of another |
| [What runs](#what-runs) | **Services** view of the Knowledge Graph page | [System Map](#live-system-map) |
| Dependency rules | No | Yes |
| MCP | One server for the repo | One server for all repos, with callers and tests in the others |

[`contracts.in_repo`](../reference/CONFIG.md#the-contracts-block) turns the links inside a single repo off.

---

## Web UI

`repowise serve` adds these pages to the sidebar. Each repo is listed under **Repositories** with its own pages.

| Page | What it shows |
|------|---------------|
| **Workspace overview** (`/workspace`) | What the workspace is, what changed, what to do next, and each repo's health |
| **System Map** (`/workspace/system-map`) | Services and how they connect |
| **Conformance** (`/workspace/conformance`) | The [architecture score](#architecture-metrics), broken [rules](#architecture-conformance) and cycles between services |
| **Contracts** (`/workspace/contracts`) | [Breaking changes](#breaking-change-guard), calls that found no route, and every matched link |
| **Co-Changes** (`/workspace/co-changes`) | File pairs in different repos that change together |
| **Workspace report** (`/workspace/report`) | The last seven days on one page, to copy as a message or save as a PDF |
| **Workspace setup** (`/workspace/setup`) | The setup steps of each repo |

For a full written report, run [`repowise report estate`](../reference/CLI_REFERENCE.md#repowise-report-estate-path).

**What a model sees.** With a model configured in the primary repo, opening the overview or the report asks it to write two short texts. It gets repo names, the start of each repo's overview page, the links, and the titles and summaries of changes. It gets no source code. Set `changes.summaries: false` in the primary repo to turn this off. Each repo's own change summaries read excerpts of diffs and follow [that repo's setting](../reference/CONFIG.md). If all your models run locally, everything stays on your machine. More in [Briefing text](../architecture/workspace.md#briefing-text).

### Live System Map

The System Map answers what a service is connected to and what a change to it can affect.

- **Find** a service, system or route with `/` or Ctrl/Cmd+K.
- **Select a part** to see **Called by**, **Calls** and **Data and queues**. Open a row for the file and line at both ends.
- **What if this changes?** walks the services that depend on it. **Follow a request** walks the calls it makes.
- **Filters** turn kinds of parts and links on and off. Three kinds start hidden: tables that only share a name, files that change together, and package links when the parts are also joined by a call, message or data.
- **Large maps** open as a list of systems. Open one to see its neighbours. With more than 40 services you can name the systems yourself: tag the repos of at least two of them with `group:<name>` in the [workspace config](#file-layout).

The map shows [what your deploy files start](#what-runs) when they connect at least two services. Otherwise it shows the services found in code.

A missing line is a gap in what was read, not proof that two parts never talk. The selection is in the URL, so you can share a view. [How the map is drawn](../architecture/workspace.md#how-the-system-map-draws-it).

---

## Fix the links

### Extraction diagnostics

When links are missing, ask why:

```bash
repowise workspace diagnostics                # every repo
repowise workspace diagnostics --repo api     # one repo
```

Each unmatched call has a reason. The report prints the words, and `--format json` the code:

| Reason | Code | What to do |
|---|---|---|
| Dangling: no repo declares the route, service, topic or table | `no_provider` | Add the repo that does, check that its [framework is read](../reference/WORKSPACE_CONTRACTS.md#what-is-read), or add a [manual link](#manual-links) |
| Ambiguous: two or more repos serve the route | `ambiguous_provider` | Map the call's host or base in [`service_bases`](#map-a-host-or-base-to-a-repo) |
| Prefix unknown: a function builds the start of the path | `unknown_prefix` | The route may well exist. Add a [manual link](#manual-links), or let the function return one written text |
| A matching provider exists but no link formed | `unlinked` | Look at both ends. For an HTTP call map the base, for anything else add a manual link |
| Calls a third-party host | `external_host` | Nothing. If the host is yours, map it. The calls are listed only with `--format json` |

The Contracts page shows the same, and lists first the calls whose route is most likely missing. The other parts of the report are in [Reading the diagnostics](../reference/WORKSPACE_CONTRACTS.md#reading-the-diagnostics).

### Map a host or base to a repo

This fixes an HTTP call that has no link or goes to the wrong repo. It does not apply to gRPC, topics or tables: use a [manual link](#manual-links) for those. In `.repowise-workspace.yaml`:

```yaml
contracts:
  service_bases:
    API_BASE: backend           # ${API_BASE}/... goes to the "backend" repo
    api.example.com: backend    # https://api.example.com/... too
```

Use workspace aliases for the repos, then run `repowise update --workspace`. Your entry wins over every name repowise finds itself in [compose, Kubernetes, Spring and other config files](../reference/WORKSPACE_CONTRACTS.md#service-names).

### Manual links

Declare a dependency the code does not show, such as a C++ `server` repo that builds against the headers of a `shared` repo:

```yaml
contracts:
  manual_links:
    - from_repo: server
      to_repo: shared
      contract_type: package
      contract_id: package::shared
```

The link points from `from_repo` to `to_repo`. Add `from_role: provider` to reverse it. It shows as `manual` and counts in conformance checks. Nothing verifies it, so remove it when it stops being true.

| `contract_type` | `contract_id` |
|---|---|
| `http` | `http::GET::/users` |
| `grpc` | `grpc::pkg.service/Method` |
| `topic` | `topic::orders` |
| `data` | `data::orders` |
| `socket` | `socket::/game/state` |
| `package` | `package::shared` |

[How links are made](../reference/WORKSPACE_CONTRACTS.md#how-a-contract-and-a-link-were-made).

### Remove a wrong link

1. Open the link on the System Map or the Contracts page and read the file and line at each end.
2. If it is an HTTP call that goes to another repo, [map its base](#map-a-host-or-base-to-a-repo).
3. If one end is code that should not count, such as generated files, leave it out:

   ```yaml
   contracts:
     exclude_globs:
       - "generated/**"
   ```

4. Run `repowise update --workspace`.

You can also [turn off a whole kind of contract](../reference/WORKSPACE_CONTRACTS.md#the-contracts-settings), such as database tables.

---

## What gets linked

### API contract extraction

repowise reads from source what each service offers and what it uses, then matches the two across repos.

| Contract | Offered by | Used by |
|---|---|---|
| HTTP | Routes of more than 30 web frameworks, such as Express, NestJS, Next.js, FastAPI, Django, Laravel, Spring, gin, ASP.NET, Rails and Axum, and OpenAPI documents | Client calls in JS/TS, Python, PHP, Java, Kotlin, Go, C#, Ruby, Rust and Apex |
| gRPC | `.proto` files and servers in Go, Java, Python, C# and TypeScript | Client stubs |
| Topics and queues | Publishers on Kafka, RabbitMQ, NATS, Redis, BullMQ, Temporal, SQS, SNS, Azure Service Bus, JMS, Dapr, MassTransit and Laravel | The matching consumers |
| Sockets | WebSocket, SignalR, socket.io, Laravel broadcast and Pusher servers | Their clients |
| Database tables | SQL DDL, migrations and ORM models | SQL strings, query builders and ORM calls |

[Every framework and library, by language](../reference/WORKSPACE_CONTRACTS.md#what-is-read).

- A match with one possible answer is an **exact** link. A less certain one is a **candidate**, shown as likely.
- A name built at run time is skipped, not guessed.
- Test code is left out.

What makes two ends match is in the [contract matching reference](../reference/WORKSPACE_CONTRACTS.md).

### Package dependency scanning

A repo links to another when a manifest points into it by path, or names a package that only that repo publishes. This covers npm, Composer, Python, Cargo, Go, .NET, CMake and Maven. No build tool runs and nothing is downloaded. [Rules per ecosystem](../reference/WORKSPACE_CONTRACTS.md#package-matching).

### Co-change detection

Files in different repos link when the same author changes both within 24 hours, in at least two separate sessions. Pairs with the most shared sessions come first, and pairs with a test or a doc after the rest. At most 50 are kept for two repos and 200 in all, and the page says how many were left out. Use it to find dependencies no code shows. It is a hint, never counted as a call.

### External systems

Each repo also lists the third-party packages its manifests declare, on the **Packages** tab of its Architecture page. Transitive packages are not in it. [Manifests read](../architecture/build-units.md#third-party-packages).

---

## System graph

The system graph is one map of your services and the links between them. Every cross-repo view reads it.

- **A node is a service, not a repo.** A monorepo with three services shows three nodes. A service is a package with a folder of its own, or a folder with a `Dockerfile` and code.
- **A service is named** after the last part of its package's name, else its folder. `github.com/acme/shop/checkout` is `checkout`.
- **An edge says that one service depends on another**, and how:

| Kind | Meaning |
|------|---------|
| `http`, `grpc`, `socket`, `event` | One service calls the other or reads its messages |
| `db` | A service uses tables another one defines |
| `package` | A code or package dependency |
| `co_change` | Files that change together. Never counted as a dependency |

[Naming rules, edge fields and grouping](../architecture/workspace.md#system-graph-and-its-adjacency).

### What runs

The system graph is about code. The **run view** is about programs: what your compose files, Kubernetes manifests, Procfiles and [other deploy files](../reference/WORKSPACE_CONTRACTS.md#what-the-deploy-files-run) start, and what each program talks to. It covers services, workers, jobs, gateways, topics, stores and outside systems.

It is read from files, not from a live system. Each program and link names the file it came from. A link shown as likely could belong to another program that runs the same folder. A host set only outside the repo, such as in a secret store, is not found. [Kinds and rules](../architecture/workspace.md#run-view).

---

## Before you change something

### Cross-repo blast radius

**If I change this service, what is exposed?** Select it on the System Map and press **What if this changes?**

Services that call it, read its messages, share its tables or use its packages are listed as **will break**. That means the change can reach them, not that they will fail. Services whose files only change together with it are listed as **may drift**, with half the score. The map shows only the ones that will break.

Agents get the same from the opt-in `get_blast_radius` tool, and scripts from `GET /api/workspace/blast-radius?target=<repo>`.

### Breaking-change guard

**Did a contract change in a way that breaks its callers?** Every `repowise update --workspace` compares contracts with the previous index and lists the files that call the changed endpoint. That proves they call it, not that they use the changed field. The first index has nothing to compare with.

| Breaking | Warning | Quiet |
|---|---|---|
| A removed route, method, topic or table | A removed request field | A new endpoint |
| A removed response field | A schema that could not be compared | A new optional request field |
| A changed field type or proto number | | An extra response field |
| A newly required request field | | |

See them on the Contracts page, in `get_risk` for a PR, or at `GET /api/workspace/breaking-changes`. [`repowise workspace check`](#check-in-ci) fails on the breaking ones. [Every kind, and what is compared](../reference/WORKSPACE_CONTRACTS.md#breaking-change-kinds).

### Cross-repo test impact

**I changed this file. Which tests in the other repos should I run?**

```bash
repowise workspace impacted-tests backend:app/routers/users.py
repowise workspace impacted-tests backend:app/routers/users.py --format list   # for a test runner
```

| Result | Meaning |
|---|---|
| `measured` | Coverage from that repo shows the test ran the calling code |
| `inferred` | The call or import graph reaches the calling code from the test |
| `none` | No test reaches it |
| `unresolved` | No answer, with the reason |

In the web UI, the page of a contract a service offers has the same list under **Tests to run**. [More on the results](../reference/WORKSPACE_CONTRACTS.md#test-impact).

---

## Architecture conformance

Say in `.repowise-workspace.yaml` which services may not depend on which. Tags go on the repos:

```yaml
repos:
  - path: web
    alias: frontend
    tags: [ui]
  - path: services/db
    alias: db
    tags: [data]

conformance:
  rules:
    - source: "tag:ui"
      target: "tag:data"
      description: The UI must call the API, never the database directly.
    - source: "*"
      target: legacy-payments
    - source: billing           # an exception to the rule above
      target: legacy-payments
      allow: true
```

A rule forbids the dependency unless it says `allow: true`.

| `source` or `target` | Matches |
|--------------|---------|
| `*` | Every service |
| `tag:<name>` | Every service of a repo with that tag |
| Anything else | A pattern over the service's name, id or repo alias (`frontend`, `api::*`, `*-worker`) |

- Write a service's name as the map shows it. An older folder name still works, and the check prints the name to write.
- A name that could mean two services gives a warning. Use the id, such as `shop::libs/internal-sdk`. [How rules follow a name](../architecture/workspace.md#conformance-rules-when-a-services-name-moves).
- A rule that names a repo covers each of its services, also links between two of them.
- Files that only change together are never checked.

**Cycles** between services (`A -> B -> A`) are reported even with no rules.

### Check in CI

```bash
repowise workspace check                 # exit 1 on a broken rule, a cycle or a breaking change
repowise workspace check --no-breaking   # rules and cycles only
```

The CI job needs the repos checked out and the `.repowise-workspace/` data from an earlier index. A fresh index has nothing to compare with, so it finds no breaking changes.

A breaking change counts when a consumer in another repo is linked to it. Rule edits apply at once. Links and breaking changes come from the last `repowise update --workspace`.

The Conformance page shows the same as a matrix of services, and lists the rules that match no service. For agents, `get_risk` reports violations and cycles for a PR, and the opt-in `get_conformance` tool lists them all.

## Architecture metrics

`repowise workspace metrics` and the Conformance page say how tangled the system is.

| Figure | Meaning |
|---|---|
| Architecture score | 1 to 10, higher is better. It falls with the three figures below and with broken rules |
| Propagation cost | The share of other services the average service reaches. Lower is better. The page calls it the reach of a change |
| Cyclic core | The largest group of services that depend on each other in a circle. The page calls it the largest circular group |
| Cycles | How many circles there are |
| Role | **Core**: in the cyclic core. **Shared**: many depend on it. **Control**: it depends on many. **Peripheral**: few links either way |

The score comes with its coverage, such as "calls, events or shared data link 5 of 8 services". Compare two scores only at similar coverage. With too little evidence there is no score. Agents get this from the opt-in `get_architecture` tool.

---

## Workspace commands

Run `init .` in the workspace folder and the others from anywhere inside it. Every flag is in the [CLI reference](../reference/CLI_REFERENCE.md#workspace-commands).

| Command | What it does |
|---------|--------------|
| `repowise init .` | Create the workspace, or index every repo again |
| `repowise update --workspace` | Update the stale repos and the links |
| `repowise status --workspace` | Show the state of each repo |
| `repowise workspace list` | List the repos |
| `repowise workspace add <path>` | Add a repo and index it. The path can be outside the workspace folder |
| `repowise workspace remove <alias>` | Remove a repo. Its files stay |
| `repowise workspace scan` | Find repos not yet added |
| `repowise workspace set-default <alias>` | Change the primary repo |
| `repowise workspace diagnostics` | [Why links are missing](#extraction-diagnostics) |
| `repowise workspace check` | [Rules, cycles and breaking changes](#check-in-ci) |
| `repowise workspace metrics` | [Architecture metrics](#architecture-metrics) |
| `repowise workspace impacted-tests <repo:path>` | [Tests to run in other repos](#cross-repo-test-impact) |

### Repos outside the workspace folder

`repowise workspace add ../sibling` adds and indexes a repo that is not under the workspace folder. Every later update covers it.

The config alone does not start an index there. On another machine, such as a teammate's, a listed repo outside the folder is skipped until it has an index, with one line that names the command:

```
Skipped sibling: /home/me/sibling is outside the workspace folder and has no index. To include it, run: repowise init /home/me/sibling
```

Run that once. Until then the other repos update as usual, and the entry stays in the config. The same line appears in `workspace list`, `status` and `doctor`. A link inside the folder that leads out of it counts as outside.

A folder that is a bare git repository is skipped too. List a clone that has its files checked out, or a worktree.

## Keep it up to date

- After editing the workspace config or changing code, run `repowise update --workspace`. It updates the repos that changed, then the links. `repowise init .` indexes every repo again, so you do not need it for this.
- `repowise watch --workspace` does it as you work. For hooks and webhooks, see [AUTO_SYNC.md](AUTO_SYNC.md).
- Inside one indexed repo, a plain `repowise update` updates only that repo.
- Each repo keeps its own docs setting. `--docs` has a model write docs in every stale repo, and `--no-docs` skips the model.

---

## MCP integration

`repowise init .` registers one MCP server for the whole workspace with your editors. Skip that with `--no-editor-setup`.

- **Which repo answers.** A question that names no repo goes to the repo your client works in, else the primary repo.
- **Ask about another repo** with the `repo` parameter, or a target such as `backend:app/main.py`.
- **Ask about all repos** with `repo="all"` in `get_overview`, `search_codebase`, `get_dead_code` and `get_why` with a query.
- **Turn on the workspace tools** in the `.repowise/config.yaml` of the repo the server starts in:

  ```yaml
  mcp:
    tools: ["+get_blast_radius", "+get_conformance", "+get_architecture"]
  ```

Routing rules and shared HTTP servers are in [MCP_TOOLS.md](../agent/MCP_TOOLS.md#workspace-mode).

### One database for every repo (PostgreSQL)

On a server, every repo can live in one database set with `REPOWISE_DB_URL`. Setup and access tokens are in [CONFIG.md](../reference/CONFIG.md#one-database-for-a-workspace).

---

## File layout

```
my-workspace/
  .repowise-workspace.yaml   # Your config: repos, primary, tags, contracts, rules
  .repowise-workspace/       # Links and maps, rebuilt by an update
  .claude/CLAUDE.md          # Workspace instructions for AI editors
  backend/.repowise/         # Index of one repo, as without a workspace
  frontend/.repowise/
```

What each file in `.repowise-workspace/` holds is in [Persistence](../architecture/workspace.md#persistence).

**Git.** The config and data are local to your machine. When the workspace folder is inside a git repo, `init` keeps both out of git through `.git/info/exclude`. To share rules with CI, commit the config once with `git add -f .repowise-workspace.yaml`.

---

## FAQ

### What if I run `repowise init` inside one of the repos?

Only that repo is indexed. If there are other repos beside it and no workspace yet, a note names the command to make one. `--no-workspace` hides the note.

### Can I have nested workspaces?

No. repowise searches upward for `.repowise-workspace.yaml` and uses the first one it finds.

### Does a large workspace need one MCP server per repo?

No. One server serves all repos. It keeps the primary repo and up to 5 others loaded, and opens the rest when asked.

### Can I use git worktrees?

Yes. `repowise init` or `repowise update` in a linked worktree starts from the index of the base checkout. See [WORKTREES.md](WORKTREES.md).
