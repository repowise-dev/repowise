# Repowise Computed Glossary

Look up any value Repowise computes while indexing, analyzing, generating and serving a repository. Use it as the vocabulary map for wiki pages, graph records, risk signals, workspace overlays, MCP responses and CLI output.

## Quick Map

| Area | What gets computed |
| --- | --- |
| Traversal and parsing | Files, languages, entry points, symbols, imports, exports, calls, inheritance, parse errors, content hashes |
| Graph construction | File and symbol nodes, import/call/heritage/framework/dynamic/co-change edges, centrality, SCCs, communities, execution flows |
| Git intelligence | Churn, ownership, hotspots, bus factor, co-change partners, significant commits, temporal scores, rename and merge signals |
| Analysis | Dead-code findings, decision records, decision staleness, security findings, PR blast radius |
| Generation | Wiki pages, page types, source hashes, summaries, freshness, confidence decay, reports, costs |
| Workspace intelligence | Cross-repo co-changes, package dependencies, API contracts, contract links |
| Persistence and search | Stored rows, full-text and vector search records, answer cache, cost rows |
| API, MCP, CLI | Dashboard payloads, MCP tool payloads, status tables, doctor checks, exports |

## Traversal And Repository Structure

| Term | Definition | Example |
| --- | --- | --- |
| Includable source file | A file that survives ignore rules, blocked patterns, the size limit, binary and generated-file detection, and language detection. | `src/app.py` |
| File info | Per-file metadata the parser and graph builder read. | `{path: "src/app.py", language: "python", is_test: false, is_entry_point: true}` |
| Language tag | Canonical language from file extension, special filename or shebang. | `python`, `typescript`, `go`, `terraform`, `openapi`, `unknown` |
| Test file flag | Whether a file is a test, spec or fixture file. | `tests/test_auth.py -> is_test=true` |
| Config file flag | Whether a file is configuration. | `pyproject.toml -> is_config=true` |
| API contract flag | Whether a file is an API contract format. | `openapi.yaml -> is_api_contract=true` |
| Entry point flag | Whether a file may be where execution starts: its name or a `[project.scripts]` target says so, and it is not a config, markup or infra file or a re-export leaf below the package root. | `main.py`, `server.ts` yes; `Dockerfile`, `docs/index.md`, `a/b/c/index.ts` no | <!-- repowise-drift-ignore -->
| Traversal stats | Counts of included files and skip reasons. | `{included: 240, skipped_binary: 3, skipped_generated: 12}` |
| Package info | A package or workspace member detected from manifests. | `{name: "core", path: "packages/core", manifest_file: "pyproject.toml"}` |
| Language distribution | Fraction of included files by language. | `{"python": 0.72, "typescript": 0.18, "markdown": 0.10}` |
| Estimated LOC | Fast line-count estimate from file sizes (bytes / 40). | `total_loc: 52000` |
| Content hash | SHA-256 of raw file bytes. | `3f786850e387550fdab836ed7e6dc881de23001b...` |

## Parsing, Symbols, Imports, Calls

| Term | Definition | Example |
| --- | --- | --- |
| Symbol | A function, class, method, interface, enum, constant, type alias, module, macro or variable. | `src/app.py::create_app` |
| Symbol ID | Stable ID from path and name, including the parent class for methods. | `src/models.py::User::save` |
| Qualified name | Dot-form symbol name from path and parent. | `src.models.User.save` |
| Symbol kind | Canonical symbol type. | `function`, `class`, `method`, `interface`, `struct`, `trait` |
| Signature | Compact declaration text. | `def create_app(config: Config) -> FastAPI` |
| Docstring | Human text attached to a symbol or file. | `"Create and configure the API app."` |
| Visibility | Public, private, protected or internal. A Python name listed in `__all__` reads public even when underscore-prefixed. | `_helper -> private`, `UserService -> public` |
| Async flag | Whether a symbol is async. | `async def fetch() -> is_async=true` |
| Decorators | Decorator or modifier strings captured with a symbol. | `["@router.get('/users')"]` |
| Import | Raw import statement plus module path and imported names. | `{raw_statement: "from .db import Session", module_path: ".db", imported_names: ["Session"]}` |
| Resolved import | An import whose module path matched a repo file. | `from .models import User -> src/models.py` |
| Export list | Public top-level names a file exports. | `["create_app", "Settings"]` |
| Call site | A function or method call read from the AST, with its enclosing symbol. | `{target_name: "save", receiver_name: "user", line: 42}` |
| Heritage relation | An inheritance or implementation relationship. | `OrderController extends BaseController` |
| Parse error | Non-fatal syntax error description. | `Parse error at line 17` |

## Graph Entities And Edges

| Term | Definition | Example |
| --- | --- | --- |
| Dependency graph | Directed graph of file nodes, symbol nodes and typed edges. | Nodes `src/app.py`, `src/app.py::main` |
| File node | Graph node for a source file. | `{node_type: "file", language: "python", symbol_count: 8}` |
| Symbol node | Graph node for an extracted symbol. | `{node_type: "symbol", kind: "function", name: "main"}` |
| External node | Node for a third-party or unresolvable dependency. | `external:react` |
| Module symbol | Symbol node that owns a file's top-level code. A class body that calls a method of its own class (a field initializer, a static block) also shows as this caller. | `src/app.py::__module__` |
| File count | The "files" figure on `repowise status`, the dashboard, Stats and workspace views: one per file the index read, in any language. Import-target nodes are not counted. Health's "code files" is the code-language subset. | `6,363 files` |
| Symbol count | The "symbols" figure on `repowise status`, the dashboard, workspace views and `get_overview`: one per distinct symbol id. An overload set counts once, and the module symbol is not counted. | `76,924 symbols` |
| `defines` edge | File-to-symbol containment. | `src/app.py -> src/app.py::main` |
| `imports` edge | File-to-file import, carrying the imported names. | `src/app.py -> src/settings.py` |
| `has_method` edge | Class-to-method containment. | `src/models.py::User -> src/models.py::User::save` |
| `calls` edge | Symbol-to-symbol call. | `src/app.py::main -> src/db.py::connect` |
| Call confidence | Confidence that a call edge points to the right callee. | `0.95` same-file, `0.90` import binding, `0.50` global unique |
| `extends` / `implements` edge | Inheritance and interface or trait implementation. | `UserView -> BaseView` |
| Heritage confidence | Confidence that inheritance resolved correctly. | `0.95` same-file, `0.90` named import, `0.85` any imported file, `0.50` global unique |
| `framework` edge | Edge from framework conventions. | `urls.py -> views.py`, `app.py -> routers/users.py` |
| Dynamic edge | Edge inferred from dynamic patterns. | `{edge_type: "dynamic_imports", hint_source: "django"}` |
| `co_changes` edge | File-to-file historical coupling. | `src/a.py -> src/b.py` with `weight: 4.2` |
| `documents` edge | A Markdown document links to or names a repository file. Not a dependency. | `{hint_source: "doc_link", confidence: 1.0}`, a backticked path is `doc_path`, `0.8` |
| PageRank | File centrality in the import graph (self-loops, `co_changes` and `documents` edges left out). | `0.01842` |
| Betweenness | How often a file sits on shortest paths. | `0.0067` |
| Static import cycle | Two or more files whose import statements, read without running the code, form a loop. Type-only imports, imports inside a function body and imports guarded by `except ImportError` cannot close one. It means the files are coupled, not that importing them fails. | `src/a.py -> src/b.py -> src/a.py` |
| SCC page group | A static import cycle that gets its own wiki page. | `scc-3` |

## Communities And Execution Flows

| Term | Definition | Example |
| --- | --- | --- |
| File community | Cluster of related production files, with tests assigned to their most-related community. | `community_id: 2` |
| Symbol community | Cluster of symbols from call and heritage edges. | `symbol_community_id: 5` |
| Community algorithm | Partition algorithm used. Oversized communities get a second split. | `leiden`, `louvain`, `none`, `failed` |
| Community label | Label from non-generic path segments or filename keywords. | `api/routes`, `auth`, `payments` |
| Community cohesion | Ratio of actual to possible intra-community edges. | `0.2143` |
| Dominant language | Most common language in a community. | `python` |
| Neighboring community | Adjacent community from graph edges. | `{community_id: 4, edge_count: 9}` |
| Entry point score | 0 to 1 score for a function as an execution start, from fan-out, low in-degree, visibility, name and the file's entry flag. | `0.735` for `main()` |
| Execution flow | A trace along high-confidence call edges from an entry point, keeping the longest flow per shared three-node prefix. | `main -> load_config -> connect_db` |
| Cross-community flow | A flow that visits more than one community. | `communities_visited: [0, 3]` |
| Flow depth | Call hops in a flow. | `depth: 4` |

## Git Intelligence

| Term | Definition | Example |
| --- | --- | --- |
| Git metadata row | Per-file history, ownership, churn and coupling. | One `git_metadata` row for `src/app.py` |
| Commit counts | Total, 90-day and 30-day non-merge commit counts. | `{commit_count_total: 87, commit_count_90d: 12, commit_count_30d: 3}` |
| Commit count capped | Whether the file's history reached the configured `commit_limit`. | `true` |
| First/last commit | Oldest and newest commit times, and age in days. | `first_commit_at: 2024-05-03T10:00:00Z`, `age_days: 455` |
| Primary owner | Dominant owner by blame when available, otherwise by commit count. | `{name: "Asha", email: "asha@example.com", pct: 0.64}` |
| Top authors | Top five authors by commit count. | `[{name: "Asha", commit_count: 20}]` |
| Recent owner | Dominant committer in the last 90 days. | `recent_owner_name: "Sam"` |
| Contributor count | Distinct authors. Bot accounts are left out and one person's names and emails count once. | `contributor_count: 6` |
| Bus factor | Contributors needed to account for 80 percent of commits. | `bus_factor: 2` |
| Significant commits | Non-noise commit messages useful for decisions and risk, with the PR or MR number when the message names one. | `[{sha: "a1b2c3d4", message: "migrate auth to JWT", pr_number: 128}]` |
| Commit categories | Message classification counts. | `{"feature": 4, "fix": 11, "refactor": 2}` |
| Lines added/deleted 90d | Recent churn by numstat. | `{lines_added_90d: 340, lines_deleted_90d: 87}` |
| Average commit size | `(lines_added_90d + lines_deleted_90d) / commit_count_90d`. | `35.6` |
| Merge commit count 90d | Merge commits touching the file recently. | `merge_commit_count_90d: 2` |
| Original path | Earliest path found through rename history. | `legacy/auth/session.py` |
| Temporal hotspot score | Churn score with exponential decay (180-day half-life). | `2.43` |
| Churn percentile | Rank among indexed files by temporal hotspot score, 90-day commits breaking ties. | `0.88` |
| Hotspot flag | Percentile >= 0.75 and recent commits. | `is_hotspot: true` |
| Stable file flag | More than 10 total commits and none in 90 days. | `is_stable: true` |
| Co-change partner | A file changed in the same commits, with temporal decay. | `{file_path: "src/schema.py", co_change_count: 3.72, last_co_change: "2026-04-14"}` |
| Agent provenance (commit) | Which coding agent, if any, authored a commit, from local git only (identity, message footers, co-author trailers). Tier 1 is a near-autonomous bot account, 2 a human-driven agent, 3 assisted. | `{agent_name: "claude", agent_autonomy_tier: 2, agent_channel: "message_footer", agent_confidence: "high"}` |
| Agent-authored share (file) | Agent share of a file's commits with a known source, shown with its coverage and withheld below 30% coverage. Unknown commits never count as human. | `{agent_authored_pct: 0.6, attribution_coverage: 0.5, agent_commit_count: 3}` |

## Generated Wiki Pages

| Term | Definition | Example |
| --- | --- | --- |
| Page type | Kind of generated page. | `file_page`, `module_page`, `repo_overview` |
| Generation level | Order in which page types generate. | `api_contract: 0`, `file_page: 2`, `repo_overview: 6` |
| Page ID | Deterministic page key. | `symbol_spotlight:src/app.py::create_app` |
| Source hash | SHA-256 of a page's source context, compared to decide freshness. | 64-character hex |
| Page summary | First prose paragraph or overview excerpt. | `"This file wires the CLI command group."` |
| Freshness status | Whether a page still matches its source and age thresholds. | `fresh`, `stale`, `expired` |
| Confidence decay | Linear decay from 1.0 to 0.0 over the expiry window, faster for hotspots and refactor commits. | `0.77` |
| Cached tokens | Tokens served from the provider's prompt cache. | `cached_tokens: 12000` |
| Hallucination warning | Model output names a backticked symbol the parser never found. | `Unknown symbol: "run_worker"` |
| Generation report | Run summary by page type, tokens, stale pages, warnings and elapsed time. | `{pages_by_type: {"file_page": 45}, total_input_tokens: 980000}` |
| Estimated generation cost | Token estimate at USD per 1M-token rates. | `$2.3400` |
| Generation status | Job lifecycle state, checkpointed so a run can resume. | `pending`, `running`, `completed`, `failed`, `paused` |
| Significant file | A file that gets its own `file_page`: an entry point, a top PageRank or bridge file, a package `__init__.py`, or a test with symbols. | `src/app.py` |
| Token estimate | `len(text) // 4`. | `3200` |
| Page budget | Cap `max(50, int(num_files * max_pages_pct))`. | 800 files at 10 percent -> 80 pages |

## Dead Code

| Term | Definition | Example |
| --- | --- | --- |
| Unreachable file | A file nothing imports that is not an entry point, test, config, contract or whitelisted file. | `src/legacy_adapter.py` |
| Unused export | A public symbol in an imported file that no importer names. | `symbol_name: "OldClient"` |
| Unused internal | A private symbol with no incoming `calls` edge. | `_parse_legacy_token` |
| Zombie package | A monorepo package no other package imports. | `packages/old-sdk` |
| Dead-code confidence | Certainty from age, recent commits, importers, dynamic imports and deprecation hints. | `1.0` for a year-old unreachable file |
| Safe-to-delete flag | Confidence passes the delete threshold and no dynamic pattern blocks deletion. | `safe_to_delete: true` |
| Dead-code evidence | Readable reasons for the finding. | `["in_degree=0 (no files import this)", "No commits in last 90 days"]` |
| Estimated deletable lines | Lines in safe findings. | `deletable_lines: 420` |
| Finding status | Your triage status. | `open`, `acknowledged`, `resolved`, `false_positive` |

## Decisions And Governance

| Term | Definition | Example |
| --- | --- | --- |
| Decision record | An ADR-like record from code markers, git, ADR files, sessions, PRs or manual entry. | `{title: "Use Redis for sessions", status: "active"}` |
| Inline marker decision | A decision from comments such as `WHY:`, `DECISION:`, `TRADEOFF:`, `ADR:`. | `# DECISION: cache auth sessions in Redis` |
| Git archaeology decision | A decision a model structures from significant commit messages. | `migrate from REST client to generated OpenAPI client` |
| Decision source | Where a record came from. | `cli`, `session`, `agent`, `adr`, `pr`, `git_archaeology`, `inline_marker`, `comment` |
| Affected files and modules | Files linked to a decision, and the directories they live in. A record naming no file takes the deepest directories its text mentions. | `["src/auth.py"]`, `["packages/core/src/repowise/core/pipeline"]` |
| Decision tags | Topic labels. | `auth`, `database`, `api`, `security`, `testing` |
| Decision status | Lifecycle state. | `proposed`, `active`, `deprecated`, `superseded` |
| Decision staleness score | Fraction of a decision's files committed to since it was recorded. An untracked file counts as changed, and a decision naming no file scores 0. | `0.25` when 1 of 4 governed files moved |
| Decision still-true sentence | Whether a decision's files changed since it was made, read from git. Shown by `get_why` path mode and `repowise decision show`, absent when git cannot decide. | `nothing in the 3 files it governs has changed since 2026-05-02` |
| Decision health summary | Counts and lists of stale, proposed and unscoped decisions and ungoverned hotspots. | `{active: 10, stale: 2, unscoped: 6, proposed: 3}` |
| Ungoverned hotspot | A hot file no decision covers. | `src/payments/processor.py` |

## Security Findings

| Term | Definition | Example |
| --- | --- | --- |
| Security finding | A pattern or symbol-name signal. The full list of kinds is in [SECURITY.md](../layers/SECURITY.md). | `{kind: "hardcoded_secret", severity: "high", line: 12}` |
| High severity | Dangerous execution, deserialization, shell, or a hardcoded secret or provider key. | `eval_call`, `pickle_loads`, `hardcoded_password` |
| Medium severity | SQL construction, unfiltered deserialization in Java or C#, or disabled TLS verification. | `fstring_sql`, `concat_sql`, `unsafe_deserialization`, `tls_verify_false` |
| Low severity | Weak hash or a security-sensitive symbol name. | `weak_hash`, `security_sensitive_symbol` |
| Security snippet | Trimmed source line or symbol name for context. | `password = "admin"` |

## Risk And Blast Radius

| Term | Definition | Example |
| --- | --- | --- |
| Direct structural weight | PageRank multiplied by `1 + temporal_hotspot_score`, used inside the PR structural heuristic. Deprecated `risk_score` is an exact alias. | `0.018 * (1 + 0.4) = 0.0252` |
| PR structural-impact score | Uncalibrated 0-10 heuristic from direct structural weight (up to 8 points) and transitive-dependent breadth (up to 2). Not a probability. Deprecated `overall_risk_score` is an exact alias. | `{structural_impact_score: 7.25, structural_impact_band: "broad"}` |
| Transitive affected file | An importer reached backwards from changed files. | `{path: "src/api.py", depth: 2}` |
| Co-change warning | A co-change partner missing from a change set. | `{changed: "src/a.py", missing_partner: "src/b.py", score: 4.2}` |
| Recommended reviewer | Owner across changed and affected files. | `{email: "asha@example.com", files: 7, ownership_pct: 0.63}` |
| Test gap | A file with no matching test path. | `src/auth.py -> true` |
| Risk trend | 30-day against prior 60-day commit rate. | `increasing`, `stable`, `decreasing` |
| Risk type | The kind of risk. | `bug-prone`, `churn-heavy`, `bus-factor-risk`, `high-coupling`, `stable` |
| Change pattern | Label from the dominant commit category. | `feature-active`, `fix-heavy`, `dependency-churn`, `mixed-activity` |
| Impact surface | Files that structurally depend on a target within two hops, ranked by PageRank. It does not claim runtime breakage. | `[{file_path: "src/api.py", distance: 2, claim: "structural_reach"}]` |
| Risk summary | One-line risk sentence. Its dependent count is direct only. | `src/auth.py - churn hotspot, top 12% (increasing), 6 direct dependents...` |
| Top hotspots | Highest-churn files returned for context. | `[{file_path: "src/db.py", hotspot_score: 0.94}]` |

## Code Health And Defect-Score Benchmark Metrics

| Term | Definition | Example |
| --- | --- | --- |
| ROC AUC (Area Under the ROC Curve) | The probability the defect score ranks a file that later got a bug fix above one that did not. 0.5 is random, 1.0 is perfect. Repowise's defect score reaches a cross-project mean of 0.737 across 21 repositories. | `roc_auc: 0.737` |
| Popt (effort-aware ranking) | How well a ranking concentrates real defects in the fewest lines a reviewer reads. 0 is worst, 1 is best. It complements ROC AUC, which ignores file size. | `popt: 0.58` |
| LCOM4 (Lack of Cohesion of Methods, version 4) | The number of groups a class's methods form when methods sharing a field or calling each other are linked. 1 is cohesive, 2 or more suggests splitting the class (the `low_cohesion` marker and the Extract Class refactoring). | `lcom4: 3` |

## Search, Answer Cache, And Retrieval

| Term | Definition | Example |
| --- | --- | --- |
| Search result | A full-text or vector hit. | `{page_id, title, page_type, target_path, score, snippet, search_type}` |
| Full-text score | Positive score from SQLite FTS5 rank or Postgres `ts_rank`, over a stop-word-stripped prefix query. | `0.734` |
| Vector score | Cosine similarity between the query and page embeddings. | `0.812` |
| Snippet | First 200 characters of indexed content. | `"This module handles..."` |
| Answer cache row | A cached `get_answer` payload keyed by the SHA-256 of the normalized question. | `{question_hash, payload_json, provider_name, model_name}` |
| Federated RRF score | Reciprocal rank fusion score for workspace search across repos. | `rrf_score: 0.0164` |
| Confidence score | Normalized workspace search confidence. | `confidence_score: 0.87` |

## Persistence Tables And Stored Entities

| Table or store | Computed content | Example |
| --- | --- | --- |
| `repositories` | Repo identity plus the indexed `head_commit` and settings. | `{name: "repowise", default_branch: "main"}` |
| `generation_jobs` | Generation progress. | `{status: "running", total_pages: 120, completed_pages: 31}` |
| `wiki_pages` | Current pages and freshness metadata. | `file_page:src/app.py` |
| `wiki_page_versions` | Earlier page snapshots. | `version: 3` |
| `graph_nodes` | File and symbol nodes with graph metrics and communities. | `{node_id: "src/app.py", pagerank: 0.02}` |
| `graph_edges` | Typed edges with imported names and confidence. | `{source: "src/app.py", target: "src/db.py", edge_type: "imports"}` |
| `wiki_symbols` | Parsed symbols. | `{symbol_id: "src/app.py::main", kind: "function"}` |
| `git_metadata` | Per-file history, churn, ownership, hotspots, co-changes. | `{file_path: "src/app.py", is_hotspot: true}` |
| `decision_records` | Decisions and their staleness. | `{title: "Use Postgres for production", status: "active"}` |
| `dead_code_findings` | Dead-code findings and triage status. | `{kind: "unreachable_file", safe_to_delete: true}` |
| `security_findings` | Static security signals. | `{kind: "eval_call", severity: "high"}` |
| `llm_costs` | Per-call token and USD cost rows. | `{operation: "doc_generation", input_tokens: 2500, cost_usd: 0.012}` |
| `answer_cache` | Cached `get_answer` payloads. | `{question: "How does auth work?", question_hash: "..."}` |
| `conversations` and `chat_messages` | Chat state and structured messages. | `{role: "assistant", content_json: {...}}` |
| `webhook_events` | Received external events and their processing status. | `{provider: "github", event_type: "push", processed: false}` |
| SQLite `page_fts` | Full-text mirror of page titles and content. | Used by full-text search |
| Postgres `wiki_pages.embedding` | pgvector embedding column. | 1536-dim vector |
| `.repowise/vectors/` segments | Local vector index, listed by `manifest.json`. | `{page_id, vector, title, page_type, target_path, snippet}` |

## LLM Cost And Provider Usage

| Term | Definition | Example |
| --- | --- | --- |
| Pricing table | USD per million input and output tokens by model, with a default for unknown models. | `claude-sonnet-4-6: {input: 3.0, output: 15.0}` |
| Call cost | `(input_tokens * input_rate + output_tokens * output_rate) / 1_000_000`. | `1000 in, 500 out on Sonnet -> $0.0105` |
| Session cost and tokens | Running USD and token totals for one run. | `2.37`, `845000` |
| Cost totals | Costs grouped by operation, model or day. | `{group: "file_page", calls: 42, cost_usd: 1.12}` |
| CLI cost estimate | Token and cost plan shown before generation. | `{estimated_pages: 82, estimated_cost_usd: 4.60}` |

## Workspace Intelligence

| Term | Definition | Example |
| --- | --- | --- |
| Discovered repo | A git repo found under a workspace root. | `{alias: "api", path: "services/api"}` |
| Workspace config | Parsed `.repowise-workspace.yaml`. | `{repos: [{alias: "web", path: "apps/web"}]}` |
| Repo update result | Per-repo outcome of a workspace update. | `{alias: "core", updated: true, file_count: 420, symbol_count: 2100}` |
| Cross-repo co-change | A file pair in different repos changed by the same author within a time window, weighted by recency. | `{source_repo: "api", source_file: "routes/users.py", target_repo: "web", target_file: "users.tsx", strength: 1.34}` |
| Cross-repo package dependency | A manifest dependency from one repo to another. | `{source_repo: "web", target_repo: "shared", kind: "npm_workspace"}` |
| Cross-repo overlay | Saved co-changes, package dependencies and per-repo summaries, with each repo's cross-repo edge count. | `{co_changes: [...], package_deps: [...], repo_summaries: {...}}` |

## API Contracts

| Term | Definition | Example |
| --- | --- | --- |
| Contract | A provided or consumed API endpoint, topic or service read from source. | `{contract_id: "http::GET::/api/users/{param}", role: "provider"}` |
| Contract type | API surface kind. | `http`, `grpc`, `topic` |
| Contract role | Whether the source provides or consumes it. | `provider`, `consumer` |
| Contract confidence | Extraction confidence. | `0.8` |
| Service | The part of a monorepo a contract belongs to: a package's folder, or its manifest when two packages share a folder. | `services/billing` |
| Normalized contract ID | Canonical ID used for matching. | `http::GET::/Api/Users/ -> http::GET::/api/users` |
| Contract link | A matched provider-consumer pair across repos or services. `match_type` is `exact`, `candidate` or `manual`. | `{provider_repo: "api", consumer_repo: "web", match_type: "exact"}` |
| Contract store | Saved as `contracts.json`. | `{contracts: [...], contract_links: [...]}` |

## Knowledge Map

| Term | Definition | Example |
| --- | --- | --- |
| Top owner | Owner ranked by files primarily owned. | `{email: "asha@example.com", files_owned: 42, percentage: 18.6}` |
| Knowledge silo | A file where one owner has more than 80 percent ownership. | `{file_path: "src/auth.py", owner_pct: 0.91}` |
| Onboarding target | A high-PageRank file with little or no documentation. | `{path: "src/core.py", pagerank: 0.04, doc_words: 0}` |

## CLI-Visible Computed Outputs

| Command | Computed output | Example |
| --- | --- | --- |
| `repowise status` | Sync state, HEAD, indexed commit, page counts, graph node counts, pages by type, token totals. | `file_page: 52`, `Status: 3 new commit(s)` |
| `repowise status --workspace` | Per-repo file and symbol counts, indexed age, HEAD, stale state. | `api 420 files 2,100 symbols 2h ago a1b2c3d stale` |
| `repowise doctor` | Checks for the database, pages, vector store, full-text index, graph, stale pages, store drift and coordinator state. | `SQL <-> Vector Store: 3 missing` |
| `repowise search` | Full-text, vector or symbol hits. | `score 0.83, file_page, src/auth.py` |
| `repowise dead-code` | Dead-code table or JSON report. | `unused_export src/api.py OldClient 0.70` |
| `repowise decision` | Decision list, detail, health summary, stale and proposed records, ungoverned hotspots. | `Stale decisions: 2` |
| `repowise costs` | Grouped LLM cost totals. | `group=file_page, calls=45, cost=$1.37` |
| `repowise export` | Markdown, HTML or JSON export, optionally with decisions, dead code and hotspots. | `wiki_pages.json` |
| `repowise update` | Changed files, cascade budget, affected pages, regenerated and decayed page counts. | `Adaptive cascade budget: 30` |
| `repowise reindex` | Embedding progress and counts. | `Indexed 430 items -> .repowise/vectors` |
| `repowise watch` | Debounced changed-path batches and update output. | `Detected 3 changed file(s), updating...` |
| `repowise workspace` | Repo discovery, config entries, update status. | `Found 2 new repo(s)` |
| `repowise generate-claude-md` | Rendered `.claude/CLAUDE.md`. | `hotspots`, `key_modules`, `decisions` in markdown |
| `repowise augment` | Hook-time graph and search context for AI tool calls. | Related files, symbols, importers, dependencies |
| `repowise distill` / `expand` / `saved` | Compact errors-first command output with reversible omission markers, and the savings ledger ([DISTILL.md](../agent/DISTILL.md)). | `[repowise#a1b2c3d4e5f6: 230 lines omitted (~6.1k tokens); ...]` |
| `repowise mcp` | MCP server exposing the computed graph, wiki and risk tools. | stdio, streamable HTTP, or SSE transport |

## MCP And API-Visible Computed Payloads

Every MCP tool, its parameters and its response fields are in [MCP_TOOLS.md](../agent/MCP_TOOLS.md). Other API payloads:

| Endpoint concept | Definition | Example |
| --- | --- | --- |
| Blast radius API | Direct structural weights, transitive affected files, co-change warnings, reviewers, test gaps and the 0-10 structural-impact heuristic. Deprecated `overall_risk_score` is an exact alias. | `{structural_impact_score: 7.25, structural_impact_band: "broad", overall_risk_score: 7.25}` |
| Knowledge map API | Top owners, knowledge silos, onboarding targets. | `{top_owners: [...], knowledge_silos: [...]}` |
| Cost summary API | Grouped costs and totals. | `{groups: [...], total_cost_usd: 3.21}` |
| Provider API | Available provider and model configuration. | `{providers: [...], active_provider: "gemini"}` |

## Statuses And Enumerations

| Domain | Values |
| --- | --- |
| Page freshness | `fresh`, `stale`, `expired`, `unknown` |
| Job status | `pending`, `running`, `completed`, `failed`, `paused` |
| Decision status | `proposed`, `active`, `deprecated`, `superseded` |
| Decision source | `cli`, `session`, `agent`, `adr`, `pr`, `pr_review`, `git_archaeology`, `conventions`, `inline_marker`, `comment` |
| Dead-code kind | `unreachable_file`, `unused_export`, `unused_internal`, `unused_method`, `zombie_package` |
| Dead-code status | `open`, `acknowledged`, `resolved`, `false_positive` |
| Security severity | `high`, `med`, `low` |
| Security kind | See [SECURITY.md](../layers/SECURITY.md) |
| Edge type | `imports`, `defines`, `calls`, `has_method`, `extends`, `implements`, `method_implements`, `dispatches_to`, `co_changes`, `framework`, `framework_binds`, `reads`, `type_use`, `dynamic_uses`, `dynamic_imports`, `dynamic_url_route`, `references`, `starts_job`, `documents` (all 19). `reads` is file-to-file only |
| Node type | `file`, `symbol`, `external` |
| Search type | `vector`, `fulltext` |
| Contract type | `http`, `grpc`, `topic` |
| Contract role | `provider`, `consumer` |
| Contract link match type | `exact`, `candidate` (an ambiguous path, a stripped prefix, a parameter segment or a host-only match), `manual` |
| Risk trend | `increasing`, `stable`, `decreasing`, `unknown` |
| Risk type | `bug-prone`, `churn-heavy`, `bus-factor-risk`, `high-coupling`, `stable`, `unknown` |
| Change pattern | `feature-active`, `primarily refactored`, `fix-heavy`, `dependency-churn`, `mixed-activity`, `uncategorized` |
| Chat role | `user`, `assistant` |
| Coordinator health | `ok`, `warning`, `critical` |

## Example End-To-End Computation

For a file `src/auth/session.py`, a typical index computes:

1. File info: `language="python"`, `is_test=false`, `is_entry_point=false`.
2. Parse: symbols such as `src/auth/session.py::SessionStore`, imports such as `from .redis import client`, calls such as `client.get()`.
3. Graph records: a file node, symbol nodes, `defines`, `imports`, `calls`, and maybe `framework` or `dynamic_*` edges.
4. Graph metrics: `pagerank=0.013`, `betweenness=0.004`, `community_id=2`, `community_label="auth"`, `cohesion=0.18`.
5. Git metadata: `commit_count_90d=11`, `primary_owner_name="Asha"`, `temporal_hotspot_score=2.1`, `churn_percentile=0.88`, `is_hotspot=true`.
6. Analysis rows: maybe a `hardcoded_secret` security finding, or a decision record from `# DECISION: store sessions in Redis`.
7. Generated docs: `file_page:src/auth/session.py`, source hash, token counts, summary, freshness, and vector and full-text entries.
8. Risk output: `hotspot_score=0.88`, trend `increasing`, risk type `churn-heavy`, co-change partners, test-gap flag and an impact surface.
