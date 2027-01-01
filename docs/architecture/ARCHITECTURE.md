# repowise Architecture

repowise is an open-source, self-hostable codebase documentation engine. It generates
a structured, hierarchical wiki for any codebase, keeps it accurate as code changes,
and exposes everything through an MCP server so AI coding assistants can query it
in real time.

This document covers how the system is built, why each piece exists, and how
they fit together. Read this before contributing.

### Package READMEs

Each Python and web package has a short contributor README that says what the
package is and where its code lives. The detail is in this document and in
[`CLI_REFERENCE.md`](../reference/CLI_REFERENCE.md).

| Package | README | What it covers |
|---------|--------|----------------|
| `packages/core` | [`packages/core/README.md`](../../packages/core/README.md) | Ingestion, analysis, generation, persistence and providers |
| `packages/cli` | [`packages/cli/README.md`](../../packages/cli/README.md) | The `repowise` command; full surface in [`CLI_REFERENCE.md`](../reference/CLI_REFERENCE.md) |
| `packages/server` | [`packages/server/README.md`](../../packages/server/README.md) | REST API, the MCP server (18 registered tools, 10 on by default), webhooks, scheduler |
| `packages/web` | [`packages/web/README.md`](../../packages/web/README.md) | The local dashboard and how to run it in development |

---

## Table of Contents

1. [System Overview](#1-system-overview)
2. [Repository Structure](#2-repository-structure)
3. [The Three Stores](#3-the-three-stores)
4. [Provider Abstraction Layer](#4-provider-abstraction-layer)
5. [Init Path: First-Time Documentation](#5-init-path-first-time-documentation)
6. [Maintenance Path: Keeping Docs in Sync](#6-maintenance-path-keeping-docs-in-sync)
7. [Git Intelligence](#7-git-intelligence)
8. [Dead Code Detection](#8-dead-code-detection)
9. [Decision Intelligence](#9-decision-intelligence)
10. [MCP Server](#10-mcp-server)
11. [REST API and Web UI](#11-rest-api-and-web-ui)
12. [Codebase Chat](#12-codebase-chat)
13. [Data Flow Diagrams](#13-data-flow-diagrams)
14. [Key Design Decisions](#14-key-design-decisions)
15. [Editor File Generation](#15-editor-file-generation)
16. [Adding a New Language](#16-adding-a-new-language)
17. [Adding a New LLM Provider](#17-adding-a-new-llm-provider)

---

## 1. System Overview

```
┌─────────────────────────────────────────────────────────────────────┐
│                         Sources                                      │
│         GitHub / GitLab repo          Local filesystem               │
└────────────────────┬────────────────────────┬───────────────────────┘
                     │ webhook / git diff       │ repowise init/update
                     ▼                          ▼
┌─────────────────────────────────────────────────────────────────────┐
│                      Core Engine                                     │
│                                                                      │
│   ┌─────────────────────┐      ┌──────────────────────────────┐     │
│   │  Ingestion Pipeline  │      │      Generation Engine        │     │
│   │                     │      │                              │     │
│   │  FileTraverser      │─────▶│  ContextAssembler            │     │
│   │  ASTParser          │      │  PageGenerator (hierarchical) │     │
│   │  GraphBuilder       │      │  JobSystem (resumable)        │     │
│   │  ChangeDetector     │      │  PromptTemplates (Jinja2)     │     │
│   │  GitIndexer         │      │                              │     │
│   │  DeadCodeAnalyzer   │      │                              │     │
│   └─────────────────────┘      └──────────────┬───────────────┘     │
│                                               │                     │
│                               ┌───────────────▼──────────────┐      │
│                               │      LLM Provider Layer       │      │
│                               │  Anthropic │ OpenAI │ Ollama  │      │
│                               │         │ LiteLLM │          │      │
│                               └───────────────────────────────┘      │
└──────────────┬─────────────────────────┬────────────────────────────┘
               │                         │
               ▼                         ▼
┌──────────────────────┐   ┌─────────────────────────────────────────┐
│      Three Stores     │   │              Consumers                  │
│                      │   │                                         │
│  SQL (wiki pages,    │   │  Web UI     MCP Server   GitHub Action  │
│  jobs, symbols,      │   │  (Next.js)  (18 tools)   (CI/CD)        │
│  versions)           │   │                                         │
│                      │   │  repowise CLI                           │
│  Vector (numpy,      │   │  (init, update, watch,                  │
│  semantic search,    │   │   search, export, serve, mcp)           │
│  RAG ctx)            │   │                                         │
│                      │   └─────────────────────────────────────────┘
│  Graph (NetworkX,    │
│  dep graph,          │
│  PageRank, SCC)      │
└──────────────────────┘
```

repowise has two operational modes that share the same core engine but follow
different strategies:

- **Init**: first-time documentation of an existing codebase. May take minutes
  to hours on large repos. Resumable. Supports batch API for cheaper generation.
- **Maintenance**: incremental updates triggered by git commits. Runs in seconds
  to minutes. Uses change propagation through the dependency graph to only regenerate
  what actually changed.

---

## 2. Repository Structure

```
repowise/
├── packages/
│   ├── core/          # Python: ingestion, analysis, generation, persistence, providers, pipeline
│   │   ├── src/repowise/core/
│   │   │   ├── ingestion/     # traverser, parser/, languages/, queries/ (.scm), graph/, call resolution, git_indexer/
│   │   │   ├── analysis/      # dead_code/, health/, security/, decisions/, change_risk/, coupling/, test intelligence
│   │   │   ├── generation/    # page_generator/, context_assembler.py, templates/, editor_files/ (CLAUDE.md, AGENTS.md)
│   │   │   ├── persistence/   # SQLAlchemy models, crud/, search.py (FTS), vector_store/
│   │   │   ├── providers/     # llm/ (one module per provider, registry.py) and embedding/
│   │   │   ├── pipeline/      # orchestrator.py, phases/, incremental/, persist/
│   │   │   ├── workspace/     # multi-repo workspaces
│   │   │   └── ...            # distill, evidence, ownership, settings, ci, forges, and more
│   │   └── alembic/           # database migrations
│   ├── server/        # Python: FastAPI REST API (routers/), MCP server (mcp_server/), chat, job executor, scheduler
│   ├── cli/           # Python: the repowise CLI (click + rich), commands/, agent_targets/, editor integrations
│   ├── web/           # Next.js 15 web UI
│   ├── ui/            # shared React components used by the web UI
│   ├── api-client/    # TypeScript client for the REST API
│   ├── types/         # shared TypeScript types
│   └── vscode/        # VS Code extension
├── plugins/           # agent plugins: claude-code, codex, cursor, shared
├── ci/                # CI templates: github, gitlab
├── docker/            # Dockerfile, Dockerfile.mcp, docker-compose.yml
├── scripts/           # maintenance scripts (doc generators, checks)
├── tests/             # unit, integration, e2e, core, providers; fixtures/ holds sample repos
└── docs/              # start, agent, architecture, layers, reference, business, scale, design
```

Each subsystem has its own page in this folder: see the [architecture index](README.md)
(ingestion and languages in [language-support.md](language-support.md), graph in
[graph-algorithms.md](graph-algorithms.md), health in [code-health.md](code-health.md),
dead code in [dead-code.md](dead-code.md), decisions in [decisions.md](decisions.md),
chat in [chat.md](chat.md), workspaces in [workspace.md](workspace.md)).

---

## 3. The Three Stores

repowise uses three separate storage systems. They are not redundant; each answers
a fundamentally different kind of question that the other two cannot answer efficiently.

### 3.1 SQL Store (SQLAlchemy + SQLite / PostgreSQL)

**Answers: what exists, what changed, when.**

The source of truth for all structured data. SQLite in development and single-server
deployments; PostgreSQL for multi-worker production deployments. The schema is identical
for both, SQLAlchemy abstracts the difference.

Key tables:

| Table | Purpose |
|-------|---------|
| `repositories` | Registered repositories, sync state, provider config |
| `wiki_pages` | All generated wiki pages, keyed by `(repository_id, id)` because a page id repeats across repositories, with content, metadata, confidence score, and a short LLM-extracted `summary` (1–3 sentences) used by `get_context` to keep responses bounded |
| `wiki_page_versions` | The newest earlier versions of each page, for the diff view (`wiki.page_versions_keep`, default 10) |
| `wiki_symbols` | Symbol index: every function, class, method across all files |
| `answer_cache` | Memoised `get_answer` responses keyed by `(repository_id, question_hash)` plus the provider/model used. Repeated questions return at zero LLM cost; cache entries are invalidated by repository re-indexing. |
| `generation_jobs` | Job state machine with checkpoint fields for resumability |
| `webhook_events` | Every received webhook event (deduplication, audit, retry) |
| `graph_nodes` / `graph_edges` | SQLite-backed graph for repos exceeding 30K nodes |
| `git_metadata` | Per-file git history: commit counts, ownership, co-change partners, hotspot/stable flags |
| `dead_code_findings` | Dead code findings: unreachable files, unused exports, zombie packages, with triage status |
| `decision_records` | Architectural decisions and their staleness |
| `security_findings` | Static security signals with kind and severity |
| `llm_costs` | Per-call token and USD cost rows |
| `conversations`, `chat_messages` | Chat state and structured messages |
| `page_fts` (SQLite) | FTS5 mirror of page titles and content, for full-text search |

If you delete the SQL store, you lose everything and must re-run `repowise init`.

### 3.2 Vector Store (numpy, embedded)

**Answers: what is semantically similar to this query.**

repowise uses a `VectorStore` abstraction. Search and generation use the local
`NumpyVectorStore` with every SQL backend, SQLite or PostgreSQL:

**NumpyVectorStore**
The store runs in-process, with no server and no extra native library. Data lives in
`.repowise/vectors/`: a `manifest.json` (format version, vector width, the embedder
that wrote it, row count, generation) and immutable `seg-*` segments, each holding a
float32 matrix, its page metadata and its snippets. Search is an exact cosine scan
(`matrix @ query`), about a millisecond at 7.6k pages and under 40 ms at 100k.

- **Atomic writes.** Each upsert or delete writes a new segment the size of the
  change, then swaps the manifest in one `os.replace`. A crash mid-write leaves the
  previous store. Small segments merge once there are more than eight or a quarter
  of the stored rows are dead.
- **One writer, any number of readers.** Writers take `.repowise/vectors/.write.lock`
  (stale locks from a dead process are recovered); readers never wait. A reader
  holds no file open between calls and checks the manifest on every search, so a
  long-running MCP server or `repowise serve` sees an `update`'s vectors on its next
  query.
- **Embedder check.** The manifest records the embedder's width and model. A write
  of a different width rebuilds the store. A write from a different model of the same
  width keeps the existing rows and marks the store mixed, so no model reuses a vector
  another one wrote; `repowise reindex` replaces it with a clean store.

A repository indexed before 0.63 kept its vectors in a LanceDB store in
`.repowise/lancedb/`. Repowise 0.63 converted that store into `.repowise/vectors/`
on first open. lancedb is not installed, so a store that 0.63 never opened is not
read: semantic search reports it as off, with one message naming the fix,
`repowise reindex`, which rebuilds the vectors from the SQL pages with embedding
calls only. Full-text search keeps working meanwhile. Once `.repowise/vectors/`
exists, `repowise doctor` lists the old directory and `repowise doctor --repair`
removes it.

**pgvector (not used yet)**
On PostgreSQL, the Alembic migration adds an `embedding vector(1536)` column to the
`wiki_pages` table via the `pgvector` extension, and a `PgVectorStore` class exists,
but no runtime path reads or writes that column yet: search still goes through
the local store. Wiring pgvector in is tracked in
[#3090](https://github.com/repowise-dev/repowise/issues/3090).

Every generated wiki page is embedded and stored immediately after generation.
The vector store is used in two distinct ways:

**During generation (RAG context):** When generating a wiki page for file A, the
`ContextAssembler` queries the vector store with A's exported symbol names to find
pages for files that A imports from. These are included as context in the generation
prompt. Each generated page is aware of what its dependencies actually *do*,
not just their names. See [Section 5.4](#54-context-assembly) for details.

**During search and MCP queries:** The `search_codebase` MCP tool and the web UI
search page use the vector store to find the most semantically relevant pages for a
natural language query. This is better than full-text search for questions like
"how does authentication work?" or "where is rate limiting handled?".

If you delete the vector store (`.repowise/vectors/`), search
quality degrades and generation context becomes shallower; rebuild it by running
`repowise reindex` which re-embeds all existing SQL pages into the store using
the configured embedder (Gemini or OpenAI). No LLM calls, only embedding API calls.

### 3.3 Graph Store (NetworkX / SQLite-backed)

**Answers: how are things connected, and how important are they.**

The dependency graph is a two-tier directed graph where **file nodes** represent source
files and **symbol nodes** represent individual functions, classes, and methods. Edges
include `imports`, `DEFINES`, `HAS_METHOD`, `CALLS` (with confidence 0.0–1.0),
`inherits`, `implements`, `co_changes` and `documents`. `CALLS` edges are built by `CallResolver`
using 3-tier resolution; all others are built by `GraphBuilder` during AST ingestion.

It is built by the `ASTParser` + `GraphBuilder` + `CallResolver` during ingestion and
persisted to `.repowise/graph.json` (for repos ≤ 30K nodes) or the `graph_nodes`/`graph_edges`
SQL tables (for larger repos, using the `networkit` library as a drop-in). The `graph_nodes`
table includes a `kind` column (file, symbol, package, external) and `confidence` column;
`graph_edges` includes a `confidence` column for `CALLS` edges (Alembic migration `0015`).

The graph is used for:

- **Generation ordering**: topological sort determines what to generate first
  (files with no dependents get generated before files that import them, so the
  richer context is available via RAG when the importing file is generated)
- **Change propagation**: when a file changes, walk the graph to find all
  pages that reference its symbols and mark them as stale
- **PageRank**: runs on `file_subgraph()` (file + package nodes only) to identify
  the most central files, which get richer generation prompts
- **SCC detection**: finds static import cycles for the Repo report and the
  Break Cycle plans
- **Co-change edges**: temporal coupling from git history. Files that frequently
  change together (but may have no import relationship) get `co_changes` edges.
  These participate in change propagation and are shown in the graph visualization
  as dashed purple lines. They do NOT affect PageRank.
- **Documentation edges** give a Markdown document a `documents` edge to each file
  it links to or names. No graph metric, dead-code reachability, change
  propagation or graph view reads them; the knowledge-graph export keeps them
  as their own relation (see [GRAPH.md](../layers/GRAPH.md#edge-types)).
- **Dead code detection**: files with `in_degree == 0` (no importers) are
  candidates for unreachable file detection
- **MCP `get_dependency_path` tool** *(opt-in)*: answers "how is module A connected to module B?"
- **D3 graph visualization** in the web UI

If you delete the graph, repowise loses change propagation and generation ordering.
It can be rebuilt from scratch by re-parsing the source files.

---

## 4. Provider Abstraction Layer

Every LLM call in the entire system goes through `BaseProvider`
(`packages/core/src/repowise/core/providers/llm/base.py`). No provider SDK is
ever imported from business logic packages.

Each provider is described once, by a `ProviderSpec` in
`providers/llm/specs.py`: its key and endpoint env vars, models, rate limit,
whether it needs a key, and whether it drives a local agent CLI. The registry
tables, the server's `/api/providers` catalog, the init picker and the web UI
are all derived from those records.

```
                         BaseProvider
                              |
      +-----------------------+------------------------+
      |                       |                        |
 SDK providers         OpenAICompatibleProvider   AgentCliProvider
 (anthropic, gemini,   (deepseek, kimi, edenai)   (claude_cli, codex_cli,
  openai, openrouter,                              opencode: the user's
  ollama, litellm)                                 logged-in agent CLI)
```

### 4.1 Rate Limiter

Each provider instance wraps a `RateLimiter` using a token-bucket algorithm with
two independent buckets: requests-per-minute (RPM) and tokens-per-minute (TPM).

Before every API call, the limiter acquires from both buckets. On a 429 response,
it calls `on_rate_limit_error()` which applies exponential backoff and temporarily
reduces the refill rate. This is transparent to all callers.

An answer that refuses the account itself (no credit, a spend limit reached) raises
`AccountRefusedError` and is not retried, neither by repowise nor by the SDK. The
provider holds its next calls for a minute, so a run does not repeat the refusal
once per page. Each vendor's codes are in `ProviderSpec.account_refusals`; an answer
that is not listed there is treated as a rate limit.

Default limits come from each provider's `ProviderSpec.rate_limit`. Agent CLI
providers get no limiter; their own concurrency semaphore bounds them.

### 4.2 Prompt Caching

For Anthropic: the `ContextAssembler` marks the system prompt + shared repository
context with cache-control breakpoints. Across the hundreds of file-page generation
calls during a large init, this shared prefix is only billed once. Cost reduction
on large repos is typically 60–90%.

> **Note:** An older Anthropic Message Batches / `--no-batch` init path is no
> longer part of the product. Init uses concurrent streaming requests under the
> rate limiter; there is no `batch_mode` config key and no `--no-batch` flag.

### 4.3 Adding a Provider

See [Section 17](#17-adding-a-new-llm-provider).

---

## 5. Init Path: First-Time Documentation

`repowise init` runs when documenting a codebase for the first time. It is the
expensive, one-time operation that builds the full wiki from scratch.

### 5.1 File Traversal

`FileTraverser` walks the repository tree and produces a `FileInfo` for every
file that should be documented. It respects these layers of exclusion, applied in
priority order:

1. `.gitignore` (parsed with `pathspec`, not simple glob matching)
2. Root `.repowiseIgnore` (same syntax, user-defined at repo root)
3. **Per-directory `.repowiseIgnore`**: loaded from each directory visited during
   the `os.walk`. Patterns are relative to the directory containing the file (like
   git's per-directory `.gitignore`). A spec per directory is loaded once and cached
   for the traversal. Example: `generated/` in `src/.repowiseIgnore` skips
   `src/generated/` without affecting other directories with the same name.
4. **`extra_exclude_patterns`** (constructor param): additional gitignore-style
   patterns passed at runtime from `--exclude/-x` CLI flags or
   `.repowise/config.yaml exclude_patterns` (also written by the Web UI and REST API
   PATCH). Applied
   to both directory pruning (entire subtree skipped) and individual file filtering.
5. Hardcoded blocklist (`node_modules`, `.git`, `__pycache__`, `vendor`,
   `*.lock`, `*.min.js`, generated protobuf files, etc.). `build`, `coverage`,
   `dist` and `target` are pruned only when the directory itself holds no
   hand-written source file (JavaScript, C/C++ and data formats do not count,
   since builds emit them), so a source package with one of those names is
   indexed and a committed bundle is not. Any directory that would be pruned
   by the blocklist can be re-included by an explicit `!pattern` in root or
   per-directory `.repowiseIgnore` or `exclude_patterns` (e.g. `!src/build/`).
   Only explicitly named directories are re-included; sub-directories in the
   blocklist (such as a nested `node_modules`) stay pruned unless also named.
6. Auto-detection of generated files (files with `// Code generated` headers)
7. Binary files (detected by null bytes in first 8KB)
8. Files over `max_file_size_kb` (default: 500KB)
9. Links to a file outside the repository (a link to a file inside it is read)

**Constructor signature:**
```python
FileTraverser(
    repo_root: Path,
    *,
    max_file_size_kb: int = 500,
    extra_ignore_filename: str = ".repowiseIgnore",
    extra_exclude_patterns: list[str] | None = None,
)
```

**Where `extra_exclude_patterns` comes from:**

| Source | How patterns reach traverser |
|--------|------------------------------|
| `repowise init -x vendor/ -x 'src/gen/**'` | Merged with `config.yaml exclude_patterns`, passed directly |
| `repowise update` | Read from `.repowise/config.yaml exclude_patterns` |
| Web UI Excluded Paths section | Saved to `.repowise/config.yaml exclude_patterns` via REST API PATCH |
| Server sync job | Read from `.repowise/config.yaml exclude_patterns`; an older `repo.settings` copy applies only while the file lacks the key |

The traverser also detects monorepo structure by looking for multiple
`pyproject.toml`, `package.json`, `go.mod`, or `Cargo.toml` files at depth 1–2.
When detected, each package is documented as a semi-independent unit with
cross-package edges tracked in the graph.

Package roots come from the language registry's manifest names. The projects,
crates, packages and modules a repo builds, their in-repo dependencies and the
units owning each file are read once per graph build into a stored
`BuildUnitIndex`: see [build-units.md](build-units.md). Each of these shared
questions has one owning module, listed in [single-sources.md](single-sources.md).

Each `FileInfo` is tagged with: `language`, `is_test`, `is_config`, `is_api_contract`,
`is_entry_point`, `git_hash`. These tags influence generation priority and prompt choice.

**Test files are first-class wiki targets.** The page generator includes any file
tagged `is_test=True` that has at least one extracted symbol, even if the file's
PageRank is near zero (which is typical: nothing imports test files back, so
graph-centrality metrics never select them on their own). Test files answer
questions of the form *"what test exercises X"* / *"where is Y verified"*, and
the doc layer is the right place to surface those. Users who want to exclude
tests from the wiki entirely can pass `--skip-tests` to `repowise init`.

### 5.2 AST Parsing

`ASTParser` is a single class that handles all supported languages. There are no
per-language subclasses.

**How it works:**

1. Calls `get_parser(language)` from `tree-sitter-languages` to get the right grammar
2. Parses the source into a tree-sitter parse tree
3. Loads the corresponding `queries/<language>.scm` file (cached after first load)
4. Runs tree-sitter queries to extract symbols, imports, and exports
5. Maps results through `LANGUAGE_CONFIGS[language]` for language-specific rules
   (visibility keywords, entry point patterns, etc.)
6. Returns a `ParsedFile` with a consistent shape regardless of language

**The `.scm` query files** use standard tree-sitter S-expression syntax with
consistent capture name conventions across all languages:
- `@symbol.def`: the full symbol node
- `@symbol.name`: the name identifier
- `@symbol.params`: parameter list
- `@symbol.return_type`: return type annotation
- `@symbol.docstring`: existing docstring (expanded, not repeated, by the LLM)
- `@import.statement`: full import node
- `@import.module`: the module being imported

**Adding a new language** = write one `.scm` file + add one entry to `LANGUAGE_CONFIGS`.
No changes to `ASTParser` itself. See [Section 16](#16-adding-a-new-language).

**Special handlers** live in `core/special_handlers/` and are separate from `ASTParser`.
They handle file types that are not programming languages (OpenAPI specs, Dockerfiles,
GitHub Actions YAML, Makefiles, Protobuf, GraphQL schemas). They produce the same
`ParsedFile` shape but use purpose-built parsers (PyYAML, `graphql-core`, etc.)
instead of tree-sitter.

### 5.3 Dependency Graph Construction

`GraphBuilder` takes all `ParsedFile` outputs and builds a `networkx.DiGraph`.

**Node types:**
- `file`: every source file
- `symbol`: every function, class, method, interface, etc. (added via `add_file()`)
- `package`: every package/module directory
- `external`: third-party packages (lightweight node, not fully documented)

**Edge types.** User-facing walkthrough: [docs/layers/GRAPH.md](../layers/GRAPH.md).
`EdgeType` in `ingestion/models.py` is the source of truth, a
closed `Literal` of 18 values, with `EDGE_TYPE_VALUES` derived from it at runtime
and pinned by `tests/unit/ingestion/test_edge_type_vocabulary.py`. The ones whose
meaning is easy to get wrong:

- `imports`: file A imports from file B
- `defines` / `has_method`: file A defines symbol B; class A has method B
- `calls`: symbol A calls symbol B. Carries a confidence and a
  `ResolutionOrigin` naming how it was resolved. A class body that calls its own
  class's method starts at the file's module symbol, since that class and method
  already hold a `has_method` edge and the graph has one edge per pair
- `extends` / `implements` / `method_implements`: heritage, implementor →
  interface
- `dispatches_to`: base method → an implementation that *could* answer for it.
  Points the other way from `method_implements`, and compares no signature, so it
  is a possible dispatch target rather than a proven override
- `references`: something holds a handle to a function (dispatch table, callback
  field, registration macro). Not a claim that it is ever invoked
- `starts_job`: a function queues a Celery task. A worker runs it, so no execution
  flow crosses it
- `framework` / `framework_binds`: framework wiring, file-level and symbol-level.
  Deliberately never `calls`: nothing here is source the parser could have seen
- `reads`: a data reference, file → file (C# member access). File-level only
- `type_use`: file → file, from a constructor / method / delegate / record
  parameter type reference. Weighted below `imports`
- `dynamic_uses` / `dynamic_imports` / `dynamic_url_route`: dynamic-dispatch
  hints, prefixed by kind. A consumer matching bare `"dynamic"` matches none
- `co_changes`: A and B frequently change in the same commit (from git history,
  added by `GitIndexer` after graph construction). Weight = co-change count.
  Filtered out of PageRank but included in change propagation and visualization.
- `documents`: Markdown document → a file it links to or names in backticks,
  from doc drift's resolver, added by `GraphBuilder.build()`. Replaces a
  `co_changes` edge on the same pair. Prose, not a dependency: excluded from
  every metric and view, and kept in the knowledge-graph export.

**Call resolution** is handled by the `CallResolver` module (`ingestion/call_resolver.py`),
which runs after the static import graph is built. Every call edge is stamped
with a `ResolutionOrigin`, a closed vocabulary of 37 values in
`ingestion/models.py`, each carrying exactly one confidence, so the origin
distribution and the confidence histogram are two views of the same data. The
span runs from `pascal_property_accessor` at 1.0 and `same_file` and `self_scope` at 0.95, through import- and
package-scoped origins at 0.88–0.90, down to `global_unique` at 0.50, a
repo-wide name match, which the source comments label as a guess.

Eighteen of the 37 are **receiver-typing** origins: they resolve a call on a
variable by reading the variable's declaration (a local, a parameter, or
an enclosing class's field), then resolving the method on that type. Registered for
Go.
Language-specific tiers live behind the `_LANGUAGE_CALL_STRATEGIES` seam, so a
package tier can claim `pkg.Func()` before a weaker shared tier reaches it.
An entry there can also name an `engine`, which then answers every call of its
language in place of the tiers. C#, Java, Python, PHP, GDScript, Rust, Kotlin, Swift, C++,
TypeScript and JavaScript have one, the type engine (`ingestion/type_engine/`): it types every
expression of a method body from the facts the parser stored for the file, applies the
language's own rules (overloads in C#, lookup and narrowing in Python, PHP and
TypeScript, traits and inference in Rust, scopes and lambda receivers in Kotlin, argument labels,
extensions and protocols in Swift, includes and overloads in C++), and
stamps its edges `type_engine`. Where the rules of C#, Java, Rust, Kotlin, Swift or C++ leave several
members it makes no edge. In the others a value that may be one of a few classes gets an
edge to the method of each.

Call sites are extracted by tree-sitter for every AST-parsed language using
per-language `.scm` query files. Results are stored as `CallSite` dataclasses and
become `calls` edges in the graph. See
[language-support.md](language-support.md#call-resolution) for the full
architecture.

**Named binding resolution** (`NamedBinding` dataclass in `ingestion/models.py`) ensures
that aliased imports, barrel re-exports, and namespace imports resolve to the correct
definition site. `extract_import_bindings()` in `ingestion/extractors/bindings/` (one extractor
per language) produces bindings for each import statement, and `GraphBuilder.build()` populates `Import.resolved_file` from them.
Barrel files (`__init__.py`, `index.ts`) are followed one hop to resolve re-exports.

**Two-tier graph isolation:**

Symbol nodes and their `DEFINES`/`HAS_METHOD`/`CALLS` edges are stored in the same
`DiGraph` as file nodes, but `file_subgraph()` returns a view containing only `file`
and `package` nodes. All file-level metrics (PageRank, betweenness, SCCs, community detection)
run on this subgraph so that the large number of symbol nodes does not distort centrality
scores.

After graph construction, the builder computes:

- **PageRank**: nodes with high PageRank are central and well-connected.
  Used to decide generation priority. Spotlight pages rank each symbol by its
  own production callers instead (`selection/scoring.py::score_symbol`).
- **Strongly Connected Components (SCCs)**: groups of files with static import cycles.
  Counted on the repo overview; see
  [graph algorithms](graph-algorithms.md) for the rules.
- **Betweenness centrality**: identifies "bridge" symbols whose removal would
  disconnect the graph. These are the most critical to document well.
- **Community detection (Leiden when the `graph-extra` extra is installed, Louvain otherwise)**: discovers logical modules even when the
  directory structure doesn't reflect them. These communities become module pages.

**Graph scalability:**

For repos with fewer than 30K nodes, the graph lives in memory as a NetworkX
`DiGraph` and is serialized to `.repowise/graph.json`.

For repos exceeding 30K nodes (configurable via `graph_backend: sqlite`), repowise
switches to `networkit` with SQLite backing via the `graph_nodes` and `graph_edges`
tables. Only the subgraph needed for each operation is loaded into memory. The
API is identical; this is transparent to all callers.

### 5.4 Context Assembly

This is the most important quality driver in the system. The `ContextAssembler`
builds the prompt context for each generation call; it does not just dump the
raw source file.

For a given file page, it assembles context in this priority order (dropping
lower-priority items if the token budget is exceeded):

1. **Source code**: full source (or chunked if file is large)
2. **Symbol signatures**: all symbols extracted from this file with their
   signatures and existing docstrings
3. **Graph context**: PageRank score, cluster membership, which module this
   belongs to, entry point status
4. **Git context**: ownership, significant commit messages explaining *why* code
   evolved, hotspot/stable classification, co-change partners. This transforms
   documentation from "here is what this code does" into "here is what it does
   and why it was written this way." Git context is the last thing dropped when
   over budget; it is more valuable than import summaries.
5. **Import summaries**: for each file this file imports from: the summary of
   that file's already-generated wiki page (if available), or just its public
   API signatures (if not yet generated)
6. **RAG context**: vector store similarity search using this file's top exported
   symbols as the query. Returns the top 3 most relevant already-generated pages.
   This propagates understanding upward: `AuthService`'s page will know what
   `UserRepository` actually does, not just that it imports from it.
7. **Co-change context**: wiki pages for co-change partners (files that change
   together without an import relationship). Reveals hidden coupling.
8. **Dead code findings**: symbols in this file flagged as unused (if any).
   Listed in the generation prompt so the LLM notes them as cleanup candidates.
9. **Reverse import context**: which files import *this* file, and what they
   use from it. Helps the LLM understand how this file is used in practice.

Token budget: the total assembled context targets 12K tokens, leaving room for
the generation output. Items are dropped in reverse priority order when over budget.
The source code is never dropped; it is chunked instead if too large.

**Large file chunking:**

Files over `large_file_threshold_kb` (default: 100KB) are handled differently.
Rather than passing the full source, repowise:
1. Extracts public symbol signatures only for the top-level context
2. Generates one sub-page per major class or function group
3. Synthesizes a file page from the sub-pages
Pages generated from chunks are tagged `chunked: true` in metadata.

### 5.5 Hierarchical Generation Order

Generation must follow a strict dependency-aware order. This is not optional,
generating a module page before its file pages means the module page has no
content to draw from.

```
Level 0: External API contracts (OpenAPI, proto, GraphQL)
         → self-contained, no dependencies on other pages

Level 1: Symbol spotlight pages (most-called public symbols, at most 8 per file)
         → short, fast, parallelizable
         → signature, docstring and resolved callers; no source copy

Level 2: File pages
         → uses: source + symbol docs + import summaries (from RAG)
         → parallelizable within this level

Level 4: Module/package pages
         → uses: all file pages within the module

Level 5: Cross-package relationship pages (monorepos only)
         → uses: all package pages

Level 6: Repository overview + architecture diagram
         → uses: all module pages + graph metrics

Level 7: Config/infra pages (Dockerfile, CI YAML, Makefile, etc.)
         → references code pages, so comes after all code docs

Level 8: Index pages (symbol index, search index)
         → built from all completed pages
```

Within each level, up to `concurrent_jobs` tasks run in parallel using
`asyncio.Semaphore`. The generation engine never exceeds this limit regardless
of how large the repo is.

Each generated page gets a `confidence_score` of `1.0` when first created.

### 5.6 Resumable Jobs

Init on a 50K-file repo can take 30–90 minutes. A crash or network interruption
should not require starting over.

The `JobSystem` persists checkpoint state after every completed page:
- `checkpoint_level`: which generation level is currently active
- `checkpoint_file_index`: position within the current level
- `completed_page_ids`: list of already-generated page IDs
- `failed_page_ids`: pages that failed (retried on resume)

On `repowise init --resume`, the set of already-written pages is read from the
vector store rather than from the checkpoint, because the store is the one
record that survives a killed process. This needs a job system and a store; with
neither, a resumed run falls back to regenerating everything. Those page ids are
skipped before their
coroutine is built, so a resumed run spends nothing on them, and the match is on
page id alone: a run resumed under a different provider still keeps what the
previous one wrote. Persistence is told which ids were skipped so the stale-page
sweep does not mistake "deliberately kept" for "no longer produced".

`repowise init` is fully idempotent. Running it twice produces the same result.
Running it after a partial previous run completes only the remaining pages.

### 5.7 Shared Persistence (`pipeline/persist/`)

The persistence logic for storing a `PipelineResult` into the database (graph nodes,
edges, symbols, pages, git metadata, dead code findings, decision records) was
extracted from the CLI's `init_cmd.py` into the `core/pipeline/persist/` package. Both the
CLI and the server's background job executor call `persist_pipeline_result()`, zero
duplication. The package splits the writers by area (graph, prune, tombstones,
sweeps, security, git, health, analysis, generation) and re-exports them all.

FTS indexing is intentionally excluded from this function. Callers must run it
separately after the session closes to avoid SQLite write-lock conflicts.

### 5.8 Background Job Executor (`server/job_executor.py`)

The server can now run full pipeline jobs in the background, triggered by the
`POST /api/repos/{id}/sync` and `POST /api/repos/{id}/full-resync` endpoints.

`execute_job()` is the single entry point, launched via `asyncio.create_task()`:

1. Marks the job as `running`
2. Resolves the LLM provider from server config
3. Runs `run_pipeline()` with a `JobProgressCallback` that writes progress to the
   `GenerationJob` table (the SSE stream endpoint polls this table)
4. Persists results via `persist_pipeline_result()`
5. Marks the job as `completed` (or `failed` on error)

Progress updates are batched (every 5 items) to avoid per-item DB overhead. Before
writing the final job status, all in-flight progress tasks are drained to prevent a
late `running` update from overwriting `completed`.

Concurrent pipeline runs on the same repository are prevented at the endpoint level
(returns HTTP 409 if a pending/running job already exists).

### 5.9 Async Pipeline Improvements

The pipeline orchestrator now keeps the event loop responsive during CPU-bound work:
- File I/O uses `asyncio.wrap_future()` instead of blocking `as_completed()`
- Graph building runs in a thread via `asyncio.to_thread()`
- The parse loop yields control every 50 files with `asyncio.sleep(0)`
- Thread pool shutdown is non-blocking via `asyncio.to_thread()`

---

## 6. Maintenance Path: Keeping Docs in Sync

`repowise update` runs after a git push (triggered by webhook, GitHub Action, or
polling fallback). It is fast, targeted, and avoids regenerating pages that
haven't actually changed in a meaningful way.

### 6.1 Change Detection

`ChangeDetector` uses GitPython to compute the diff between `last_sync_commit`
and `HEAD`. A directory with no commit diffs content fingerprints against
`.repowise/content_baseline.json` instead (`core/ingestion/content_baseline.py`).
When git no longer has `last_sync_commit`, every file counts as changed and the
index is rebuilt with no model or embedding call (`update_cmd/lost_base.py`):

```python
changed_files = differ.get_changed_files(repo_path, since_commit="a1b2c3d")
# → ChangedFiles(added=[...], modified=[...], deleted=[...], renamed=[...])
```

Renamed files get special treatment: repowise updates all `source_files` references
in existing wiki pages and regenerates the file page (since the path context has
changed), but does *not* regenerate pages that only reference the file's symbols
(symbol names don't include paths).

### 6.2 Symbol Rename Detection

`ChangeDetector.detect_symbol_renames()` uses a heuristic to identify when a
symbol was renamed rather than deleted-and-recreated:
- Same `kind` (function → function)
- Similar signature (Levenshtein distance under threshold)
- Git blame on the new file confirms line provenance

When a rename is detected, repowise applies a targeted text patch to all pages
that only *mention* the old name (cheaper than full regeneration), and fully
regenerates pages that *document* the old symbol.

All detected renames are stored in `symbol_rename_history` for audit purposes.

### 6.3 Affected Page Computation

For each changed file, `ChangeDetector.get_affected_pages()` walks the dependency
graph to find all pages that need updating:

```
Changed file → find its symbols
            → find all wiki pages that document those symbols (direct)
            → find all wiki pages that reference those symbols (1-hop: inherits/calls)
            → find all wiki pages that reference referencing pages (2-hop: looser reference)
            → apply cascade budget
```

**Cascade budget:**

A change to a central utility module (e.g., `utils.py` imported by 200 files) would
naively require regenerating 200+ pages on every push. This is too expensive.

The `cascade_budget` config option (default: 30 pages per maintenance run) caps the
number of pages fully regenerated per push. Pages beyond the budget:
- Have their `confidence_score` decayed (see below)
- Are added to the background staleness queue
- Are regenerated by the nightly background job

### 6.4 Confidence Score System

Every wiki page has a `confidence_score` (float 0.0–1.0) representing how fresh
it is relative to the source code:

| Score | Status | Badge | Action |
|-------|--------|-------|--------|
| ≥ 0.80 | fresh | green | none |
| 0.60–0.79 | stale | yellow | queued for background regen |
| 0.30–0.59 | outdated | red | auto-queued, warning shown |
| < 0.30 | unusable | red (prominent) | force-regenerated immediately |

Decay rules applied on each maintenance run:
- Source file directly changed: `score *= 0.85`
- Referenced symbol changed (1-hop: calls/inherits): `score *= 0.95`
- Referenced symbol changed (2-hop: looser reference): `score *= 0.98`
- Co-change partner changed (no import relationship): `score *= 0.97`
- Page beyond cascade budget (time-based, 1 week since change): `score *= 0.90`

**Git-informed decay modifiers** (applied multiplicatively on top of base decay):
- Hotspot file (`is_hotspot=True`) → decays faster: direct `*= 0.94`, 1-hop `*= 0.95`
- Stable file (`is_stable=True`) → decays slower: direct `*= 1.03`
- Large change in commit message ("rewrite", "refactor", "migrate") → hard decay:
  direct `*= 0.71`, 1-hop `*= 0.84`
- Cosmetic change in commit message ("typo", "lint", "format") → soft decay:
  direct `*= 1.12`

Pages start at `1.0` and decay over time. Regeneration resets to `1.0`.

### 6.5 Webhook Reliability

Webhooks can be missed when the repowise server is down during a push. repowise
uses a two-layer sync strategy:

**Layer 1 (real-time):** GitHub/GitLab webhook → `POST /api/webhooks/github` →
signature verification → store in `webhook_events` → enqueue `GenerationJob`.
Response is always `200 OK` immediately; processing is async.

**Layer 2 (polling fallback):** APScheduler job runs every 15 minutes (configurable).
Compares `repos.last_sync_commit` against actual `HEAD` via GitHub API or GitPython.
If they differ, triggers an incremental update for the missing commits.

The combination ensures: even if a webhook is missed entirely, docs are at most
`polling_interval` minutes stale for the default branch.

### 6.6 Background Staleness Resolution

APScheduler runs a nightly job (configurable via cron expression) to:
1. Query all pages where `confidence_score < staleness_regen_threshold` (default: 0.60)
2. Sort by `confidence_score ASC` (most stale first)
3. Regenerate up to `background_regen_budget` pages (default: 100)
4. Log token usage and cost

This ensures no page stays stale indefinitely regardless of cascade budget constraints.

### 6.7 PR Documentation Preview

On `pull_request` webhook events, repowise runs `ChangeDetector` in dry-run mode
and posts a GitHub PR comment listing:
- Pages that will be regenerated (with links to current versions)
- Pages that will have confidence decay
- New pages that will be created (new files)
- Pages that will be deleted (deleted files)
- Estimated token cost for this PR's docs update

On merge, the actual incremental update runs.

---

## 7. Git Intelligence

repowise mines git history to make documentation significantly richer and more useful.
The `GitIndexer` runs once during `repowise init` (after graph construction, before
generation) and incrementally during `repowise update`. All git features degrade
gracefully when git metadata is unavailable; they simply skip git-enriched context.

### 7.1 GitIndexer (`packages/core/src/repowise/core/ingestion/git_indexer/`)

The `GitIndexer` class mines git history into the `git_metadata` SQL table. For each
tracked file, it computes:

- **Commit volume**: total, last 90 days, last 30 days (churn signals)
- **Timeline**: first and last commit dates (file age)
- **Ownership**: primary owner from `git blame` (who wrote the most lines),
  top 3 contributors by commit count
- **Significant commits**: up to 50 meaningful commit messages (filtered: no merges,
  no dependency bumps, no chore/ci, messages > 20 chars). These explain *why*
  the code evolved this way and are included in generation prompts.
- **Co-change partners**: files that changed in the same commit >= 3 times, even
  without an import relationship. Reveals hidden structural coupling.
- **Derived signals**: `is_hotspot` (top-quartile decayed churn AND absolute
  activity floors: >= 3 commits in 90d with real line movement), `is_stable`
  (>10 commits, 0 in 90 days), `churn_percentile` (0.0–1.0 **as stored**;
  normalized to 0–100 at the HTTP and MCP boundaries; see
  `code-health.md` §5.1. The one exception is `get_risk.hotspot_score`, which
  deliberately passes the stored 0–1 through under its own name.)

**Performance targets:**
- 3,000 files, 10K commits → < 3 minutes
- 50,000 files, 100K commits → < 20 minutes (uses shallow history for large repos)
- Uses `asyncio.Semaphore(20)` to parallelize git log calls across files

### 7.2 How Git Intelligence Enhances Each Component

**Generation prompts:** The `file_page.j2` template includes optional git context
blocks (gated on `{% if git_metadata %}`). These add ownership attribution, evolution
context from significant commits, hotspot/stable warnings, and co-change partner
documentation. The LLM uses commit messages to explain *why* code is structured as
it is, not just *what* it does.

**Generation ordering:** Within each level, files are sorted by priority: entry
points first, then hotspots, then high PageRank, then high commit count. This
ensures the most important files generate first, making them available as RAG
context for less important files.

**Generation depth:** Files can be auto-upgraded to "thorough" depth if they are
hotspots, have > 100 commits with > 10 in 90 days, have >= 8 significant commits,
or have co-change partners. Conversely, stable + low PageRank + low commit count
files can be auto-downgraded to "minimal". Controlled by `git.depth_auto_upgrade`.

**Maintenance prompts:** When regenerating during `repowise update`, the specific
commit that triggered the update (SHA, author, message, diff) is included in the
prompt. This produces targeted updates rather than full rewrites.

**Confidence decay:** Git signals modify the base confidence decay multiplicatively.
Hotspot files decay faster (bugs are more likely). Stable files decay slower. Large
changes ("rewrite", "refactor", "migrate" in commit message) trigger aggressive
decay. Cosmetic changes ("typo", "lint", "format") trigger softer decay.

**Co-change edges:** After `GitIndexer` runs, co-change edges (`edge_type="co_changes"`)
are added to the dependency graph. They participate in change propagation (when file
A changes, its co-change partners get mild confidence decay at factor 0.97) and are
visible in the graph visualization as dashed purple lines.

**CLAUDE.md generation:** `repowise generate-claude-md` includes sections for
hotspots, stable core files, ownership map, and hidden coupling pairs.

### 7.3 Module and Repo-Level Git Summaries

Module pages include a team ownership summary: who maintains the most files, who
was most active recently. Repo overview pages include codebase health signals:
hotspot count, stable file count, top churn files, oldest file.

---

## 8. Dead Code Detection

repowise detects unreachable files, unused exports, and zombie packages using
graph traversal and SQL queries. No LLM calls; the analysis completes in < 10
seconds for any repo size.

### 8.1 DeadCodeAnalyzer (`packages/core/analysis/dead_code.py`)

The analyzer runs after `GitIndexer` during init (Step 3.6) and optionally during
`repowise update`. It produces findings with confidence scores:

**Finding types:**
- `unreachable_file`: file with `in_degree == 0`, not an entry point, test, or config
- `unused_export`: public symbol with no incoming edges (but file IS imported)
- `unused_internal`: private symbol with no `calls` edges from same file; a COBOL paragraph is judged from the program's source text instead
- `unused_method`: C# method whose every user is itself unused, with no undecided call or unexplained mention of its name
- `zombie_package`: monorepo package with no incoming `inter_package` edges

**Confidence scoring (conservative: when in doubt, do NOT flag):**
- An unreachable file starts at 0.6. A doubt lowers it to 0.4, where the default
  list leaves it out: its path or name is written in another file, nothing in its
  folder is reached, it carries an unknown attribute or decorator, or its
  language is one whose references are not resolved well enough
- The date of the last commit is a fact on the finding and never moves it
- `safe_to_delete` only set at confidence >= `SAFE_CONFIDENCE_THRESHOLD` (0.7),
  and NOT for files matching dynamic patterns (`*Plugin*`, `*Handler*`,
  `*Adapter*`, `*Middleware*`), and NOT for paths carrying a runtime-load risk
  factor. Never set for a whole file: `unreachable_file` is a review candidate
  at any confidence. The ceilings and the tier boundaries live in
  `core/analysis/dead_code/risk_factors.py`

**Never flagged as dead:**
- `__init__.py` public re-exports
- `@pytest.fixture`: `@pytest.mark.*` symbols
- Files matching `*migrations*`, `*schema*`, `*seed*`
- Schema migrations under other directory names (`alembic/versions/`,
  `db/migrate/`, `db/migration/`, numbered entries of a singular
  `migration/`), as `code_origin.is_migration_path` reads them
- TypeScript declaration files (`.d.ts`, `.d.mts`, `.d.cts`)
- Files where `is_api_contract == True`
- Files named in the `whitelist` key of the analyzer's config argument (an API
  parameter; no CLI flag or config file populates it today)
- Symbols matching `config.dead_code.dynamic_patterns`

### 8.2 Dead Code in Generation Prompts

The `file_page.j2` template includes an optional block for dead code findings.
When present, the LLM notes unused symbols as cleanup candidates in the
documentation, including confidence percentages and safety assessment.

### 8.3 CLI: `repowise dead-code`

```
repowise dead-code [PATH]
  --min-confidence FLOAT    (default: 0.5)
  --safe-only               only show safe_to_delete=True findings
  --kind TYPE               filter by kind
  --package PKG             filter by monorepo package
  --format table|json|md
  --output FILE

repowise dead-code resolve [FINDING_ID]
  --status acknowledged|resolved|false_positive
  --note "reason"
```

With an index at HEAD, the command reads the findings `init`/`update` stored,
the same rows `get_dead_code` serves. A floor below the stored one (0.4), an
index behind HEAD, or no index at all runs the analyzer over the working tree.

### 8.4 Integration with Other Components

Dead code findings are stored in the `dead_code_findings` SQL table with a status
field (`open` / `acknowledged` / `resolved` / `false_positive`). The web UI shows
a dedicated dead code page with sortable tables, confidence sliders, and resolve
buttons. The graph visualization supports a "show dead code" filter that adds red
dashed borders to dead code nodes.

---

## 9. Decision Intelligence

The Decision Intelligence layer captures **architectural decisions**, the *why* behind how
the system is built, what alternatives were rejected, and what constraints exist. While documentation
describes *what*, decisions capture *why*.

### Capture Sources

Sources are registered once, as `SourceSpec` entries in
`analysis/decisions/policy.py` (`SOURCE_SPECS`), and one resolved policy backs the
CLI, the REST API and the index pipeline:

| Key | Captures | Default |
|-----|----------|---------|
| `inline_marker` | `WHY:` / `DECISION:` / `TRADEOFF:` / `ADR:` / `RATIONALE:` / `REJECTED:` comment markers | on |
| `git_archaeology` | Commit messages carrying a decision verb | on |
| `adr` | Nygard and MADR architecture decision records | on |
| `pr` | Pull request bodies that read as a description | on |
| `comment` | Rationale prose in comments on high-centrality files | on |
| `session` | Durable choices mined from local coding-agent transcripts | off |
| `session_discovery` | One broad model pass over new transcript prose each update | off |
| `conventions` | Import patterns the graph proves (a wrapper most files reach a library through) | off |
| `cli` | `repowise decision add` (manual entry) | always |
| `agent` | `repowise decision add --agent` (a coding agent's entry) | always |

Confidence is computed per record from the strongest source's rank, how many
independent sources corroborate it, how complete it is, and whether its quote
verifies against the source span. Stages, verification, ranks and the confidence
formula are in [decisions.md](decisions.md).

### Data Model

Stored in the `decision_records` SQL table. JSON arrays for alternatives, consequences,
affected files, modules, tags, and evidence commits. Deduplication key:
`(repository_id, title, source, evidence_file)`.

### Staleness Tracking

Decisions have a `staleness_score` (0.0 = fresh, 1.0 = very stale) computed during
`repowise init` and recomputed on every `repowise update`. Staleness rises when affected
files receive commits after the decision was recorded. Test and docs files never count.

Once files move, a rule check (`analysis/decisions/rule_check.py`) reads whether the rule
itself still holds: the identifiers and literals the record names and, for a record mined
from a code comment, that comment. `holds` (nothing the rule points at changed, or the
comment still sits on its code) keeps the decision active however many files moved;
`drifted` (the comment, a cited name or a stated literal is gone) flags it for review.
When the check cannot tell, `staleness_score >= 0.5` flags it, as before. An acceptance
clears the verdict and the next index checks again from the acceptance.

Every index also reads whether the code an accepted decision describes is in the repository
at all, whether or not its files moved. The paths, code-shaped names and literals its title
and decision state are looked up in every file at HEAD except docs and data (build and CI
files count, the record's own ADR or a spec never does). A name only a test holds counts
neither way, since decisions name their tests. Names are code spans, snake case or calls.
A name beside a rejected option, a removal, a rename's old side or a hedge, an example value
or setting, and a dotted call's generic leaf (`fs.open`) are left out, as are fenced
examples, tables, link targets and anything after a "Rejected alternatives" or "Out of
scope" lead. When two or more are in none of those files, the verdict is `drifted` with
basis `not_in_code:<names>`. Proposed records are plans and records mined from a code
comment sit in the code, so neither is read. The cost is one blob read of the records'
files and one `git grep` for what those files lack. A partial clone is not read.

### MCP Tools

- `get_why(query?)`: natural language search over decisions, path-based lookup for decisions governing a file, or no-arg for decision health dashboard (stale decisions, ungoverned hotspots, proposed decisions needing review)
- `get_context(targets, include?)`: includes decisions governing each target in its response

### CLI Commands

```
repowise decision add        # interactive capture
repowise decision list       # tabular list with filters
repowise decision show <id>  # full detail
repowise decision confirm <id>  # candidate → accepted
repowise decision dismiss    # dismiss proposed (sticky tombstone)
repowise decision deprecate  # active → deprecated
repowise decision health     # health summary
```

These are the everyday commands; `repowise decision --help` lists the full group
(config, sources, review, sync, import and export among them).

### Key Files

| File | Purpose |
|------|---------|
| `core/analysis/decisions/` | Source registry and policy, one module per source, provenance, lifecycle, staleness, rule check |
| `core/persistence/models.py` | `DecisionRecord` ORM model |
| `core/persistence/crud/decision_*.py`, `crud/decisions.py` | Decision ingest, evidence, staleness and health queries |
| `server/mcp_server/tool_why/` | MCP tool `get_why` (package: one module per mode, plus shared loading, ranking, projection and caps) |
| `server/routers/decisions.py` | REST API endpoints |
| `cli/commands/decision_cmd.py` and `decision_*_cmd.py` | The `repowise decision` command group |

---

## 10. MCP Server

The MCP server is repowise's most valuable integration feature. It exposes the
entire wiki as a set of queryable tools that any MCP-compatible AI assistant
can call in real time.

Instead of an AI assistant reading 40 source files to understand a codebase,
it calls `get_overview()` and gets a structured, always-current architecture summary.
Instead of calling 5 tools one at a time, it calls `get_context(["src/auth/service.py", "AuthService"])` and gets docs, ownership, decisions, and freshness for all targets in one call.

The server is implemented using the [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk)
and supports two transports:
- **stdio**: for Claude Code, Cursor, Cline (add to their MCP config)
- **SSE**: for web-based MCP clients (served on port 7338)

### Tools (10 default in single-repo mode)

Canonical reference: [`docs/agent/MCP_TOOLS.md`](../agent/MCP_TOOLS.md).
A single-repo server advertises **10** tools by default (the canonical set).
Workspace mode adds `list_repos`. Seven specialists are registered but opt-in:
`get_architecture`, `get_blast_radius`, `get_dependency_path`,
`get_execution_flows`, `generate_refactoring_code`, `get_conformance`, and
`set_finding_status`.

| Tool | What it answers | When to call |
|------|----------------|-------------|
| `get_overview` | Architecture summary, module map, entry points. | First call when exploring an unfamiliar codebase. |
| `get_answer` | One-call RAG: confidence-gated synthesis with cited answers. | First call on any code question. |
| `get_context(targets, include?)` | Docs, ownership, history, decisions, freshness for files/modules/symbols. | Before reading or modifying specific code. |
| `get_symbol` | Resolve a qualified symbol id or omission ref to source body, signature, and docstring. | To restore an omission ref; a `path:start-end` a reply names is read directly. |
| `search_codebase(query)` | Hybrid symbol / path / wiki search. | When you don't know where something lives. |
| `get_risk(targets)` | Hotspot score, dependents, co-change partners, risk summary per target. | Before modifying indexed files. |
| `get_change_risk(revspec?)` | What a commit, range or uncommitted change newly made worse, with attribution. | Before merging a commit or PR range. |
| `get_why(query?)` | Architectural decisions and git archaeology. | Before making architectural changes. |
| `get_dead_code` | Dead/unused code findings sorted by confidence. | Before cleanup tasks. |
| `get_health` | Code-health marker scores (defect / maintainability / performance). | Self-check before a PR or refactor. |
| `list_repos` | Repo aliases this server is serving. | Discover `repo=` targets (especially in a workspace). |

### Auto-generated Config

`repowise init` registers the MCP server directly where it can: Claude Code
(`~/.claude.json`), Claude Desktop (if installed), VS Code
(`.vscode/mcp.json`), and the repo-shared `.mcp.json`. It also writes
`.repowise/mcp.json` for clients configured by hand. The completion panel says
which clients were wired up, which to restart, and the `repowise agents add`
command for any other agent installed on the machine.

---

## 11. REST API and Web UI

### REST API (FastAPI)

Served on port `7337` alongside the web UI. All endpoints are prefixed with `/api/`.

Key routers:
- `/api/repos`: register repos, trigger sync, full-resync (now launches background pipeline jobs with concurrent-run prevention)
- `/api/pages`: read pages, version history, force-regenerate single page
- `/api/search`: semantic (vector store) and full-text (SQLite FTS5 / PostgreSQL tsvector) search
- `/api/jobs`: job status, SSE stream for live progress updates
- `/api/symbols`: symbol lookup, dependency path queries
- `/api/graph`: graph export in D3-compatible JSON format
- `/api/webhooks/github`: GitHub webhook handler with HMAC verification
- `/api/webhooks/gitlab`: GitLab webhook handler
- `/api/webhooks/gitea`: Gitea and Forgejo webhook handler with HMAC verification
- `/api/repos/{id}/git-metadata`: per-file git metadata
- `/api/repos/{id}/hotspots`: hotspots ranked by temporal hotspot score; `q`, `filter`, `sort`/`order`, offset paging, `hold`/`include` (map scope) and `facets` counts over the searched set
- `/api/repos/{id}/ownership`: ownership breakdown (file/module/package granularity)
- `/api/repos/{id}/co-changes`: co-change partners for a file
- `/api/repos/{id}/git-summary`: aggregate git health signals for dashboard
- `/api/repos/{id}/dead-code`: dead code findings (GET list, POST trigger analysis)
- `/api/repos/{id}/dead-code/summary`: aggregate dead code stats
- `/api/dead-code/{finding_id}`: PATCH to resolve/acknowledge findings
- `/api/repos/{id}/doc-drift`: documents whose assertions the repo no longer satisfies, with a server-computed summary
- `/api/repos/{id}/doc-drift/references`: which documents name one file (the reverse view)
- `/api/repos/{id}/claude-md`: GET preview of generated CLAUDE.md section (JSON, no disk write)
- `/api/repos/{id}/claude-md/generate`: POST to regenerate and write CLAUDE.md to disk
- `/health`: liveness + readiness (checks DB + provider)
- `/metrics`: Prometheus-compatible metrics (job counts, token totals, stale count)

**Server lifecycle:**
- On startup, any jobs left in `running` state from a previous server instance are
  automatically reset to `failed` (crash recovery).
- Background pipeline tasks are tracked in `app.state.background_tasks` to prevent
  garbage collection of `asyncio.Task` references.

Authentication is optional. Set `REPOWISE_API_KEY` to require bearer token auth on
all non-`/health` endpoints. Default (no key set): fully open, suitable for local use.

### Web UI (Next.js 15)

Served from the same port as the API. All routes under `/`:

| Route | Content |
|-------|---------|
| `/` | Dashboard: all repos, recent jobs, stale page counts, token usage |
| `/repos/[id]` | Repo layout with file tree sidebar |
| `/repos/[id]/overview` | **Overview dashboard**: health score ring, attention panel, language donut, ownership treemap, hotspots mini, decisions timeline, module minimap, quick actions, active job banner |
| `/repos/[id]/wiki/[...slug]` | Individual wiki page with MDX rendering |
| `/repos/[id]/search` | Semantic search results |
| `/repos/[id]/graph` | D3 force-directed dependency graph |
| `/repos/[id]/symbols` | Full symbol index, sortable by PageRank |
| `/repos/[id]/coverage` | Documentation coverage metrics |
| `/repos/[id]/ownership` | Ownership treemap: files colored by primary owner, sized by LOC |
| `/repos/[id]/hotspots` | Hotspot list: top 20 files with churn + complexity bars |
| `/repos/[id]/dead-code` | Dead code report; three tabs: Files, Exports, Internals |
| `/repos/[id]/decisions` | Architectural decision records |
| `/repos/[id]/chat` | Codebase chat with streaming LLM responses |
| `/settings` | Provider config, polling interval, cascade budget |

**Key rendering behavior:**

Every backtick identifier in a wiki page that matches a known symbol becomes a
hover card showing the symbol's signature, file, and confidence score, plus a
link to the symbol's wiki page. This is built by post-processing the MDX content
client-side after initial render.

Mermaid diagrams are rendered lazily (only when scrolled into viewport) using
`mermaid.js` initialized with the repowise design theme.

Code blocks use Shiki for syntax highlighting. Each block has a "View in source"
button that deep-links to the relevant line in GitHub/GitLab.

The `<GenerationProgress>` component connects to `/api/jobs/{id}/stream` via SSE
and shows a live progress display during generation (pages done/total, current
file, tokens used, estimated cost, estimated time remaining).

---

## 12. Codebase Chat

repowise includes an interactive chat interface that lets users ask questions about
their codebase and receive answers grounded in the wiki, dependency graph, git
history, and architectural decisions. The chat agent uses whichever LLM provider
the user has configured and calls the repository's configured MCP surface (the
ten task-shaped tools by default) plus three chat-only tools (`show_view`,
`chart`, `find_suspects`).

See [`docs/architecture/chat.md`](chat.md) for the full technical reference covering the
backend agentic loop, SSE streaming protocol, provider abstraction extensions,
database schema, frontend component architecture, and artifact rendering system.

**Key design points:**

- **Provider-agnostic**: the chat agent goes through the same provider abstraction
  as documentation generation. A `ChatProvider` protocol extends `BaseProvider` with
  `stream_chat()` for streaming + tool use without breaking existing callers.
- **Tool reuse**: chat reads the same MCP tool registry and selection the MCP
  server lists (`selected_tool_entries`), narrowed by the principal's scope and
  the session policy, and calls the tools directly as Python functions (no
  subprocess round-trip). Schemas come from FastMCP's generated contracts, so
  the LLM and the executor see one definition.
- **SSE streaming**: `POST /api/repos/{repo_id}/chat/messages` runs the agentic
  loop and streams back Server-Sent Events (`text_delta`, `tool_start`,
  `tool_result`, `done`, `error`).
- **Conversation persistence**: chat history is stored in `conversations` and
  `chat_messages` tables, allowing replay and continuation across page refreshes.
- **Artifact panel**: tool results with rich content (wiki pages, Mermaid diagrams,
  search results, risk reports) open in a slide-in artifact panel that reuses
  existing frontend components.

---

## 13. Data Flow Diagrams

### Init flow

```
repowise init /path/to/repo
       │
       ▼
FileTraverser
  walks repo, produces list[FileInfo]
       │
       ▼
ASTParser  ──── queries/<lang>.scm ────▶ ParsedFile per file
  (parallel,                             (symbols, imports, exports)
   one parser per worker)
       │
       ▼
GraphBuilder
  constructs DiGraph
  computes PageRank, SCC, Betweenness, Communities
  persists to graph.json (or DB for large repos)
       │
       ▼
GitIndexer (if git.enabled)
  mines git history → git_metadata table
  computes co-change partners → adds co_changes edges to graph
  classifies hotspots (top-quartile decayed churn + absolute activity floors)
  classifies stable files (>10 commits, 0 in 90 days)
       │
       ▼
DeadCodeAnalyzer (if dead_code.enabled)
  graph traversal + SQL: unreachable files, unused exports, zombie packages
  pure analysis, no LLM calls, < 10 seconds
       │
       ▼
JobSystem
  creates GenerationJob in DB
  shows cost estimate + confirmation
       │
       ├── Level 0: special handlers (OpenAPI, proto, GraphQL, Dockerfile...)
       │
       ├── Level 1: symbol spotlight pages (most-called symbols)
       │              ┌────────────────────────────────────┐
       │              │ ContextAssembler                   │
       │              │  source + graph metadata           │
       │              │  + RAG (vector store similarity search)│
       │              │  + import summaries                │
       │              └──────────────┬─────────────────────┘
       │                             │
       │                             ▼
       │                       BaseProvider.generate()
       │                             │
       │                             ▼
       │                      WikiPage stored:
       │                        → SQL (content, metadata, confidence=1.0)
       │                        → VectorStore (embedding for RAG)
       │                        → Graph (node.page_id linked)
       │
       ├── Level 2: file pages (parallel, RAG pool growing with each completed page)
       ├── Level 4: module pages
       ├── Level 5: cross-package pages (monorepos)
       ├── Level 6: repo overview + architecture diagram
       ├── Level 7: config/infra pages
       └── Level 8: index pages
              │
              ▼
       .repowise/state.json updated
       MCP config printed
       CLAUDE.md generated (EditorFileDataFetcher → ClaudeMdGenerator, no LLM)
       Summary shown (pages, tokens, cost, time)
```

### Maintenance flow (on git push)

```
git push
    │
    ├── GitHub webhook → POST /api/webhooks/github
    │        │ (verified, stored in webhook_events)
    │        ▼
    │   GenerationJob created (type: incremental)
    │
    └── (fallback) APScheduler polls every 15min
             │ (if HEAD != last_sync_commit)
             ▼
        GenerationJob created (type: incremental)

GenerationJob runs:
    │
    ▼
ChangeDetector.get_changed_files(since=last_sync_commit)
    │
    ├── Renamed files → update source_files refs in SQL
    ▼
GitIndexer.index_changed_files(changed_file_paths)
    │ re-indexes only changed files + their co-change partners
    │ updates co-change edges in graph
    ▼
ChangeDetector.detect_symbol_renames()
    │
    ▼
ChangeDetector.get_affected_pages(cascade_budget=30)
    │ includes co-change partners in staleness propagation
    │
    ├── regenerate: list[page_id]  → full regeneration (up to cascade_budget)
    ├── rename_patch: list[page_id] → targeted text find-and-replace
    └── decay_only: list[page_id]  → confidence score decay, add to staleness queue
    │
    ▼
For each page in `regenerate`:
    ContextAssembler → BaseProvider → update SQL + VectorStore + Graph
    │
    ▼
For each page in `rename_patch`:
    scan content_md for old symbol name → replace → update SQL
    │
    ▼
For each page in `decay_only`:
    confidence_score *= decay_factor
    regen_queued = True
    │
    ▼
repos.last_sync_commit = HEAD
state.json updated
```

### Server-triggered pipeline flow

```
Web UI "Sync" / "Full Re-index" button
    │
    ▼
POST /api/repos/{id}/sync (or /full-resync)
    │
    ├── Check: no pending/running job for this repo (else → 409)
    ▼
Create GenerationJob (status=pending, commit)
    │
    ▼
asyncio.create_task(execute_job(job_id, app_state))
    │  (strong ref in app.state.background_tasks)
    ▼
execute_job():
    ├── Mark job "running"
    ├── Resolve LLM provider from server config
    ├── run_pipeline() with JobProgressCallback
    │       └── writes progress to GenerationJob table every 5 items
    ├── persist_pipeline_result() (shared with CLI)
    ├── FTS index new pages
    ├── drain_and_stop() progress tasks
    └── Mark job "completed" (or "failed" on error)
```

### MCP query flow

```
Claude Code: "how does the auth module work?"
    │
    ▼
MCP client calls repowise tool: search_codebase(query="auth module")
    │
    ▼
VectorStore similarity search → top 5 page IDs
    │
    ▼
SQL: fetch page content for those IDs
    │
    ▼
Return: list[{title, content_md snippet, relevance_score, confidence_score}]
    │
    ▼
Claude Code has structured, current documentation
instead of reading 40 files
```

---

## 14. Key Design Decisions

### Three-layer folder exclusion, not one monolithic list

repowise offers three complementary ways to skip paths during traversal, each solving
a different problem:

1. **Root `.repowiseIgnore`**: project-wide exclusions committed to the repo (like
   `.gitignore`). Shared across all users, version-controlled.

2. **Per-directory `.repowiseIgnore`**: exclusions that only apply within a subtree.
   Lets a monorepo package owner exclude its own generated output without polluting
   the root ignore file. Patterns are relative to the directory, matching git semantics.
   Specs are loaded once per directory during `os.walk` and cached by absolute path;
   the root spec is pre-seeded in the cache to avoid reading it twice.

3. **`extra_exclude_patterns` (runtime)**: patterns injected without touching any
   file on disk: from `--exclude/-x` CLI flags (dev workflow), from
   `config.yaml exclude_patterns` (persisted per repo, and written by the Web UI /
   REST API too). This lets teams configure exclusions through the UI, and the CLI
   and the UI always show the same list.

All three layers use `pathspec` with `gitwildmatch` semantics, the same library used
for `.gitignore` parsing, so the full gitignore syntax works everywhere.

### `save_config()` round-trips YAML, not overwrites

The original `save_config()` wrote a fixed three-key file (`provider`, `model`,
`embedder`). This meant any other keys, such as `exclude_patterns` set via the Web UI
,  would be silently dropped the next time `repowise init` ran. The updated function
loads the existing config, merges in the new values, then writes the result back.
This ensures all config sources (CLI, Web UI, REST API, manual edits) coexist safely.

### One `ASTParser` class, not one per language

Per-language differences live in `.scm` query files and `LANGUAGE_CONFIGS` dict entries.
This means adding a new language requires no changes to Python business logic, just
a new `.scm` file and a config entry. The `ASTParser` class itself never has
`if lang == "python"` branches.

### numpy exact search (embedded) + pgvector, not a vector database

A repository's wiki is thousands of pages, rarely more than 100k. At that size an
exact cosine scan over a float32 matrix is fast enough that an approximate index buys
nothing:

- **Same results as a flat scan**: on a 7,578-page index, 500 stored-vector queries
  and 50 natural-language questions return the same top-10 in the same order as the
  LanceDB store it replaced (scores within 4e-7)
- **Small**: numpy is the only dependency; 55 MB on disk for that index, against
  284 MB for the LanceDB directory it was converted from
- **Fast**: about one-millisecond queries at 7.6k pages, under 40 ms p95 at 100k, and a
  0.2 s import
- **No server process**: data lives in `.repowise/vectors/`, no container needed

Exact search is the ceiling to watch: past roughly 250k rows the matrix stops fitting
a sensible RAM budget, and an approximate index becomes worth adding.

When PostgreSQL is already in use (multi-worker prod), **pgvector** is preferred because
it eliminates the second storage system entirely: embeddings live as a `vector` column
in the existing `wiki_pages` table, queries are plain SQL with `<=>` cosine distance,
and backup/restore is a single `pg_dump`. The HNSW index (`CREATE INDEX ... USING hnsw`)
gives query latency on par with the local store at typical repowise dataset sizes.

That is the plan rather than current behaviour: today every SQL backend, PostgreSQL
included, uses the local vector store for search, and the pgvector column is not read or written
yet ([#3090](https://github.com/repowise-dev/repowise/issues/3090)).

### NetworkX + SQLite fallback, not Neo4j

NetworkX is a Python library that runs in-process. Neo4j is a separate server
(Java process, GBs of RAM, authentication setup). For a graph that is derived
from source code (rebuildable at any time), the operational overhead of Neo4j
is unjustified. NetworkX handles tens of thousands of nodes comfortably.

The SQLite-backed fallback using `networkit` handles repos that genuinely exceed
in-memory limits without adding a server dependency.

### Confidence scores, not binary "fresh/stale"

A binary fresh/stale flag would require either: (a) marking everything stale on
every push (triggering full regen, expensive), or (b) only marking directly changed
pages (missing transitive effects). The confidence score model captures the gradient:
directly changed pages decay sharply, indirectly referenced pages decay gently.
Users can see at a glance how much to trust each page.

### Jinja2 prompts, not hardcoded strings

Prompts for wiki pages are rendered from the Jinja2 templates in
`packages/core/src/repowise/core/generation/templates/`. The system prompt of each
page type is a constant in `page_generator/prompts.py`, in the same package.

To change how pages read without forking the project, choose a wiki style. A custom
style in `.repowise/styles/<name>/` adds its own instructions to these prompts through
`style.yaml`. Its optional `templates/` folder can replace a bundled template with a
file of the same name. See [Styles](../layers/WIKI.md#styles).

### Cascade budget

Without a budget, changing a central utility (imported by 200 files) would
regenerate 200+ pages on every push. With a budget (default: 30), repowise
regenerates the highest-PageRank affected pages immediately and defers the rest
to the nightly background job. No page stays stale indefinitely; the nightly job
catches everything the cascade budget missed.

### Git metadata in generation prompts, not just for display

The highest-value use of git metadata is enriching the LLM's generation context,
not just showing ownership in a sidebar. By including significant commit messages
in the prompt, the LLM can explain *why* code is structured a certain way (e.g.,
"this was refactored in March 2024 to separate auth concerns from the request
pipeline"). This context is unavailable from static analysis alone.

### Co-change edges as a separate graph layer

Co-change relationships are temporal coupling; they cannot be detected by AST
parsing. repowise adds them as `co_changes` edges after `GitIndexer` runs, but
deliberately filters them out of PageRank computation (they would skew it
artificially toward files that are often edited together for process reasons, not
architectural ones). They participate in change propagation and visualization only.

### Conservative dead code detection

repowise's dead code detector errs heavily toward false negatives. `safe_to_delete`
is set to `True` only at confidence >= 0.7 and after excluding dynamically-loaded
patterns. Dead code analysis is pure graph traversal + SQL (no LLM calls), so it
completes in seconds and can be re-run cheaply. repowise surfaces candidates,
humans decide before deleting anything.

### Async-first throughout

All database operations use async SQLAlchemy with `aiosqlite`. The event loop
is never blocked. This matters during generation: the LLM call, the DB write,
and the vector store embed can overlap with the next file's context assembly.

---

## 15. Editor File Generation

See [`architecture/editor-files.md`](editor-files.md) for the complete reference covering
architecture, all data sources, how the marker-merge system works, and how to add
support for a new editor file (cursor.md, copilot-instructions.md, etc.).

**Quick summary:** repowise can generate and maintain AI-editor configuration files
(CLAUDE.md, cursor.md, etc.) from the already-indexed codebase data, no LLM calls.
The system uses HTML comment markers to split the file into a user-owned section and
a Repowise-managed section. The user section is never touched.

The feature runs automatically after `repowise init` and `repowise update`, and can
also be run standalone:

```
repowise generate-claude-md [PATH]
```

Config opt-out:
```yaml
# .repowise/config.yaml
editor_files:
  claude_md: false
```

Key files:

| File | Purpose |
|------|---------|
| `core/generation/editor_files/base.py` | `BaseEditorFileGenerator`, marker-merge logic shared by all editor-file generators |
| `core/generation/editor_files/data.py` | `EditorFileData` frozen dataclass, the data contract between fetcher and template |
| `core/generation/editor_files/fetcher.py` | `EditorFileDataFetcher`, queries DB for architecture summary, modules, hotspots, decisions |
| `core/ingestion/tech_stack.py` | Filesystem scan for languages, frameworks (nested `package.json` included), build commands; also the framework set the framework-edge handlers read |
| `core/generation/editor_files/claude_md.py` | `ClaudeMdGenerator`, 30-line subclass that binds filename + template |
| `core/generation/templates/_editor_block.j2` | Jinja2 template for the Repowise-managed section |
| `cli/commands/claude_md_cmd.py` | `repowise generate-claude-md` CLI command |
| `server/routers/claude_md.py` | `GET/POST /api/repos/{id}/claude-md` REST endpoints |

---

## 16. Adding a New Language

The full recipe lives in
**[architecture/language-support.md](language-support.md#adding-a-new-language)**,
five required steps, three optional extractors, and three call-resolution seams,
each with the file it registers in and what you lose by skipping it.

Two things worth knowing before you start:

- **You never edit `parser/` or `registry.py`.** Language identity goes in
  `ingestion/languages/specs/<lang>.py` and is slotted into `ALL_SPECS`; parser
  configuration goes in `ingestion/language_configs.py`. The one unavoidable
  core edit is adding your tag to the `LanguageTag` Literal in
  `ingestion/models.py`, which cannot be derived from runtime data.
- **Add fixtures to `tests/fixtures/sample_repo/`**: at minimum one file with a
  function, one with a class, and one with imports, then run
  `pytest tests/ -k "<lang> or sample_repo" -x`.

---

## 17. Adding a New LLM Provider

1. Create `packages/core/src/repowise/core/providers/llm/<name>.py` with a
   `BaseProvider` subclass (or `OpenAICompatibleProvider` for an
   OpenAI-compatible API).
2. Add one `ProviderSpec` to `_SPECS` in `providers/llm/specs.py`. Nothing else
   lists providers.
3. Add tests in `tests/unit/test_providers/`.

The recipe, including the frozen picker test, is in
[CONTRIBUTING.md](../../.github/CONTRIBUTING.md). A backend that drives an agent's
CLI follows [agent-platform.md](agent-platform.md).

---

## Appendix: Configuration Reference

Full configuration with defaults (`.repowise/config.yaml`):

```yaml
provider: anthropic          # anthropic | openai | openrouter | gemini | deepseek | kimi | edenai | ollama | litellm | claude_cli | codex_cli | copilot_cli | opencode | mock
model: claude-haiku-5-5      # passed through to the provider; omitted, the provider default is used
embedder: gemini             # gemini | openai | openrouter | ollama | edenai | litellm | fastembed | mock
embedding_model: gemini-embedding-001

prompt_caching: true

# API keys are read from the environment or .repowise/.env, never from here.
openai:
  base_url: https://api.openai.com/v1   # any OpenAI-compatible endpoint

ollama:
  base_url: http://localhost:11434

generation:
  max_tokens: 4096
  temperature: 0.2
  concurrent_jobs: 5
  request_timeout: 120
  max_retries: 3
  large_file_threshold_kb: 100
  max_file_size_kb: 500

graph:
  backend: auto              # auto | networkx | sqlite
  node_threshold: 30000      # switch to sqlite above this

git:
  enabled: true              # mine git history for richer generation
  co_change_commit_limit: 500  # commits to analyze for co-changes (0 = unlimited)
  co_change_min_count: 3     # minimum co-occurrences to register a relationship
  blame_enabled: true        # git blame for ownership (slightly slower)
  prompt_commit_count: 10    # significant commits to include in generation prompts
  depth_auto_upgrade: true   # auto-upgrade depth for hotspots

dead_code:
  enabled: true              # detect unreachable files, unused exports, zombie packages
  detect_unreachable_files: true
  detect_unused_exports: true
  detect_unused_internals: false   # off by default, higher false positive rate
  detect_unused_methods: true      # C#
  detect_java_methods: false       # preview, off by default
  detect_zombie_packages: true
  min_confidence: 0.4
  safe_to_delete_threshold: 0.7
  dynamic_patterns:          # symbols matching these are never flagged
    - "*Plugin"
    - "*Handler"
    - "*Adapter"
    - "*Middleware"
    - "register_*"
    - "on_*"
  analyze_on_update: true    # re-analyze dead code on incremental updates

maintenance:
  cascade_budget: 30
  staleness_decay_direct: 0.85
  staleness_decay_referenced: 0.95
  staleness_regen_threshold: 0.60
  staleness_warn_threshold: 0.75
  background_regen_schedule: "0 2 * * *"
  background_regen_budget: 100
  polling_interval_minutes: 15

rate_limits:
  anthropic:
    rpm: 50
    tpm: 100000
  openai:
    rpm: 500
    tpm: 150000
  ollama:
    rpm: 999999
    tpm: 999999
```
