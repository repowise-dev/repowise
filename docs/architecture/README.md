# Architecture & Internals

Deep references for how repowise is built. These are for contributors and the
curious; you don't need them to *use* repowise (start with
[the docs index](../README.md) for that).

| Doc | Covers |
|-----|--------|
| [ARCHITECTURE.md](ARCHITECTURE.md) | The single end-to-end system reference: stores, provider abstraction, the init and maintenance pipelines, git intelligence, dead code, decisions, MCP/REST/UI layers, and key design decisions |
| [deep-dives.md](deep-dives.md) | Algorithm-level treatment of the hard parts: dead-code detection, the decision/ADR system, search & vector-store internals, incremental updates & webhooks, the change-cascade algorithm |
| [code-health.md](code-health.md) | The code-health layer as a full vertical slice: pipeline, the 59 registered detectors, scoring, trends, persistence schema, and extension points |
| [dead-code.md](dead-code.md) | Dead-code analysis internals: the module map, the four detectors, the rules that shape confidence, what is never flagged, and the shared serving layer |
| [change-risk.md](change-risk.md) | The change-risk model: features, offline calibration and why the score is reported as a size statistic, PR structural impact, and the public risk-scale inventory |
| [bug-history.md](bug-history.md) | Bug-fix history internals: fix-shape classification, the `fix_events` table, the bug-magnet rollup, the inducing-commit (SZZ) work that was measured and not shipped, and the suspects ranking measurement |
| [changes.md](changes.md) | Change Records internals: reconstruction, categories, the shape of a change, summaries, the "since you looked" briefing, REST and MCP fields, and the repo report and remediation units |
| [decisions.md](decisions.md) | Decision capture internals: the source registry, evidence verification, confidence, currency, session mining and hook delivery |
| [security.md](security.md) | Security signals internals: per-kind matching rules, placeholder skipping, baseline keys, and the JS/TS precision checks |
| [test-intelligence.md](test-intelligence.md) | The inferred test tier: call and import walks, their measured precision and recall, the resolution-origin filter, and why nothing is stored |
| [single-sources.md](single-sources.md) | One owner per concept: the module and function that decides each shared question (file origin, test paths, manifest names, build units, skip directories, commit ids, symbol ids), and the consolidations still open |
| [version-stamps.md](version-stamps.md) | Every `*_VERSION` constant, grouped by what a bump does (recompute on upgrade, drop a local cache, mark a format), with when to bump and the one-bump-per-release rule |
| [build-units.md](build-units.md) | The build-unit model: units, file ownership and in-repo deps per ecosystem, storage, how precision is measured, and the recipe for adding an adapter |
| [language-support.md](language-support.md) | The language pipeline internals and the step-by-step recipe for adding a new language |
| [runtime-evidence.md](runtime-evidence.md) | Runtime evidence internals: every input format, how entries join to functions, the time split, next-step and verdict rules, statement sites, routes, storage and measured accuracy |
| [runtime-evidence-languages.md](runtime-evidence-languages.md) | Adding a language to runtime evidence: the profile frame join and the test-timing recipe in `evidence setup` |
| [workspace.md](workspace.md) | The multi-repo workspace layer: per-repo contract extraction, matching, the system graph and its evidence state, the run view, per-transport matching rules, artifacts and incremental rules, and the recipes for adding a contract dialect or a service-name source |
| [forges.md](forges.md) | Git host support: the forges package, its invariants, and the recipes for adding a host or a CI system |
| [agent-platform.md](agent-platform.md) | Agent identities, provider specs, integration targets and adapters, and the recipes for adding an agent integration or an agent CLI indexing backend |
| [graph-algorithms.md](graph-algorithms.md) | The graph algorithms (PageRank, betweenness, Tarjan SCC, Leiden/Louvain community detection, shortest path) with the math and complexity |
| [refactoring.md](refactoring.md) | Refactoring intelligence internals: detector registration, plan shape, ranking, REST routes, and code generation |
| [savings-accounting.md](savings-accounting.md) | The savings accounting contract: what counts as a measured reduction versus an inferred avoidance, and what a total may claim |
| [chat.md](chat.md) | The Codebase Chat feature: schema, `ChatProvider` protocol, the tool catalog chat shares with the MCP server, SSE streaming, the agentic loop, and per-provider notes |
| [structurizr-export.md](structurizr-export.md) | Exporting the architecture as Structurizr DSL: the two-file model, health and layer tags, and how to render it |
| [editor-files.md](editor-files.md) | How `CLAUDE.md` / `AGENTS.md` generation works (no LLM: pure DB + filesystem derivation) and how to add a new editor file |
| [pluggable-storage.md](pluggable-storage.md) | Plugins, seams and pluggable storage: the storage contracts, the registries, and how to add a new seam (plugin authors start at [PLUGINS.md](../reference/PLUGINS.md#write-your-own-plugin); contracts in [PLUGINS_REFERENCE.md](../reference/PLUGINS_REFERENCE.md)) |
| [ci.md](ci.md) | How CI runs: every job, what it checks, when it runs, and how to reproduce it locally |
| [retired-page-archive.md](retired-page-archive.md) | Transactional retirement, complete prose/version preservation, successor notes, native readers and archive retention |

For the design-token and theme tooling, see [../design/](../design/).
