# Graph Intelligence

Use the graph to see who depends on a file or symbol, what a change can break,
and how much to trust each link. repowise builds a two-tier graph of your
codebase, files and symbols, with no model calls, no network and no LLM key. It
is built during `repowise init` and kept current by `repowise update`. Every
edge carries the strategy that produced it and the confidence that strategy
earns, so an agent or a reviewer can tell a fact from a guess.

<p>
  <img src="https://img.shields.io/badge/19-edge_types-3178C6?style=flat-square&labelColor=0A0A0A" alt="19 edge types" />
  <img src="https://img.shields.io/badge/37-resolution_origins-059669?style=flat-square&labelColor=0A0A0A" alt="37 resolution origins" />
  <img src="https://img.shields.io/badge/31-full--AST_languages-F59520?style=flat-square&labelColor=0A0A0A" alt="31 full-AST languages" />
  <img src="https://img.shields.io/badge/0-LLM_calls-1E293B?style=flat-square&labelColor=0A0A0A" alt="zero LLM calls" />
</p>

## Quick start

```bash
repowise init                                    # builds the graph; no API key needed
repowise context src/app.py --include callers    # who depends on this file, with confidence
repowise serve                                   # dashboard: Architecture, Knowledge Graph, Review
```

From an agent, over MCP:

```text
get_context(targets=["src/app.py::App.run"], include=["callers"])
get_symbol(id="src/app.py::App.run", depth=2)
```

`get_context` lists callers and callees with their confidence. `get_symbol` at
depth 2 also returns the bodies the symbol calls. Both expansions drop call
edges below 0.7, which keeps the repo-wide name guesses out of them (see
[how an agent should read confidence](#how-an-agent-should-read-confidence)).

## Reading the results

### How an edge is made

To draw an edge for `user.save()`, a tool has to know what `user` is.
repowise reads the receiver's declared type and resolves `save` on that type.
Where it cannot, it falls back to matching the name across the repo, and the
edge says which of the two happened. A wrong arrow that looks like an answer is
worse than a labelled guess, so nothing turns a guess into a fact.

A call can go missing in two ways: the parser did not notice it, or the resolver
declined to guess what it calls. At the bottom of the ladder repowise prefers a
missing edge to a wrong one. The design is in
[architecture/graph-algorithms.md](../architecture/graph-algorithms.md#call-edges-capture-resolution-and-measurement).

### What is in the graph

**Two tiers of node.** Files and packages on one tier; functions, classes,
methods and interfaces on the other. Third-party packages appear as lightweight
external nodes, so a dependency is visible without being documented.

**Two families of edge.** Structure the parser can see (imports, calls,
inheritance) and structure only history can see (files that keep changing
together without importing each other). They are kept apart, so a shared commit
never appears in your import graph as a dependency. Documentation links
(`documents`) are kept apart the same way.

Every consumer reads the graph through one of three shared views, so no two
features disagree about what counts as a dependency:

| View | Answers |
|------|---------|
| File dependency | "what does this file depend on?" Used for communities, cycles and coupling |
| Symbol use | "what reaches this symbol?" Containment is excluded, since a class holding a method is not a use of it |
| Reachability | "does anything use this at all?" The dead-code view |

### Every edge says how it got there

Each `calls` and `references` edge is stamped with a **resolution origin**: the
named strategy that produced it. There are 37, and each one carries exactly one
confidence. Every origin is listed in
[resolution origins](../architecture/language-support.md#resolution-origins).

#### How an agent should read confidence

| Confidence | Read it as |
|:---:|---|
| 0.93 to 0.95 | Established in the calling file or class. Treat as fact |
| 0.85 to 0.90 | Established through an import, a package or one ancestor. Safe to act on |
| 0.75 | A class and method name match somewhere in the repo. Verify before acting on it alone |
| 0.50 | A unique name, nothing more. A lead, not an answer |

An agent tracing a flow can decline anything below a threshold and know what it
declined. A reviewer reading a blast radius can tell "this definitely breaks"
from "this shares a method name with something that breaks".

### Typing the receiver

Where it can, repowise reads what type a value has and resolves the method on
that type, instead of matching a bare method name.

```java
void handle(UserRepo repo) {     // parameter declares the type
    var draft = new Draft();     // constructor declares the type
    repo.save(draft);            // -> UserRepo.save, not Draft.save
    this.cache.evict(draft.id);  // field on the enclosing class
}
```

This works through locals, parameters, fields, chained fields and declared
return types. Which languages use which method is in
[receiver typing](../architecture/language-support.md#receiver-typing).

### Edge types

The graph has 19 edge types, each one a distinct claim. These eight matter most
when you read an answer:

| Edge | Claims | Does not claim |
|---|---|---|
| `calls` | The parser saw a call expression and resolved its callee | |
| `references` | Something holds a handle to this function: a dispatch-table entry, a callback field, a registration macro | That it is ever invoked. Enough to make deleting it unsafe, not enough to call it a call |
| `dispatches_to` | A base method points at an implementation that could answer for it | A proven override. No signature is compared |
| `framework_binds` | A framework wires these two symbols together: a pytest fixture, a Spring injection | A call. Nothing here is source a parser could have seen |
| `starts_job` | This function queues that Celery task, with `delay` or `apply_async` | That the task runs inside the caller. A worker runs it, so execution flows stop at the send |
| `type_use` | A type is referenced in a constructor, method, delegate or record parameter | An import. Weighted below one |
| `co_changes` | These files keep changing in the same commit | Any code dependency at all |
| `documents` | A Markdown document links to this file (confidence 1.0) or names its path in backticks (0.8) | That the document depends on it, or that it is used. Graph metrics, dead-code reachability, health dependents and dependency paths ignore it |

The other eleven are `imports`, `defines`, `has_method`, `extends`,
`implements`, `method_implements`, `framework`, `reads`, `dynamic_uses`,
`dynamic_imports` and `dynamic_url_route`. A `references` edge keeps
registration layers out of dead-code reports, and a `framework_binds` hop counts
as a use without appearing in an execution flow as a call.

### Calls across a native boundary

When C#, Java or Kotlin code declares a native function (P/Invoke or JNI),
repowise links the declaration to the C or C++ function it names. A C function
that a module map shows to Swift is linked to the Rust function that a static or
dynamic library exports under its name. Callers, blast
radius and dead code then follow the call into native code
([how names are matched](../architecture/graph-algorithms.md#resolution-edge-cases)).

### Flows that say why they stopped

An execution flow walks the call graph from an entry point, and every flow ends
with one of six reasons:

| Termination | Meaning |
|---|---|
| `no_callees` | No outgoing call edges recorded |
| `cycle` | Every successor was already on this trace: recursion or mutual calls |
| `depth_limit` | The hop budget ran out. Nothing is known beyond it |
| `confidence_filtered` | Every successor sat below the confidence floor |
| `excluded_target` | Every successor was in a file a flow leaves out: a test, test double, example, tooling or build file |
| `callees_truncated` | Rows were cut before the walk saw them |

`no_callees` is not called a leaf: a symbol whose calls were not resolved looks
the same as a function that calls nothing. When a confidence floor stopped the
walk, the flow reports which origins it declined.

## Accuracy and limits

| Answer key | Scope | Result |
|---|---|---|
| Compiler (Go RTA call graph, `tsc`) | Go and TypeScript, 7 cells over 5 repositories, 37,853 compiler edges | Precision 0.979 to 0.997 |
| javac | Java, 7 repositories (3 held out) | Precision 0.901 to 1.000 |
| Compiler index | C on git, held out from all tuning | Precision 0.975 at 0.921 recall |

In all seven Go and TypeScript cells, no tool in the five-tool comparison that
finds as much of the call graph gets more of it right. Two tools post higher
precision in some cells by drawing much smaller graphs. Recall leads in three of
the seven cells. On syft, most misses are interface dispatch. Dart, Kotlin, C#, C++,
Rust and Python (against jedi, a static analyser) are measured in the same table.

Per-language figures, the five-tool table and sample sizes:
[BENCHMARKS.md: accuracy by language](../BENCHMARKS.md#accuracy-by-language)
and [every repository and tool](../BENCHMARKS_METHODS.md#method-graph).

- An empty caller or callee list means none were found, not that none exist.
  Typed languages with explicit declarations resolve best.
- Interface dispatch is a possible target, not a proven one: `dispatches_to`
  compares no signature.
- Recall is lower than the leading tool in four of seven compiler-graded cells.
  Read a precision figure together with its recall.
- Unused methods are reported only for C# and Apex
  ([DEAD_CODE.md](DEAD_CODE.md#c-methods)).

## Where it shows up

**For your agent**, over MCP:

| Tool | Gives you |
|---|---|
| `get_context(targets)` | Dependencies, dependents and co-change partners for a file or symbol. `include=["callers"]` for callers with confidence |
| `get_symbol(id, depth)` | One symbol's verified body. Depth 2-3 adds the bodies it calls |
| `get_risk(targets)` | What history and the graph say about touching these paths |
| `get_dead_code()` | Unreachable files, unused exports and zombie packages, by confidence tier |
| `get_execution_flows()` | Traced flows with their termination reason (opt-in) |
| `get_blast_radius()` | Cross-repo impact, in workspace mode (opt-in) |

Opt-in tools are enabled through the tool surface settings. See
[MCP_TOOLS.md](../agent/MCP_TOOLS.md#get_execution_flows).

**In the dashboard**, `repowise serve` draws the graph on the Architecture page
(with a Coupling tab) and the Knowledge Graph page. What a change can break is on
the Review page, and dead code is a tab of Code Health.

**Across a multi-repo workspace**, a service-level system graph adds declared
dependency rules between services, cycle detection, a dependency-structure matrix
and a 1-10 architecture score. See
[Architecture Conformance](../scale/WORKSPACES.md#architecture-conformance) and
[Architecture Metrics](../scale/WORKSPACES.md#architecture-metrics).

### What the graph powers

| Feature | What the graph contributes |
|---|---|
| Blast radius | The set of things a change can break, with confidence on every hop |
| Dead code | Reachability over the union view, so a symbol reached only by a framework, a dispatch table or a type reference is not dead |
| Communities | Leiden clustering (Louvain as fallback) finds the modules your codebase actually has, often not the directory layout |
| Centrality | PageRank over the file tier ranks what everything depends on, and betweenness finds the bridges. Neither is fed co-change or `documents` edges |
| Cycles | Strongly connected components of production files; the Repo report lists the ones that tie folders together |
| Execution flows | Entry point to leaf, ranked, with the termination reason attached |
| Framework wiring | Routes to handlers, DI registrations to implementations, ORM entities to relationships, across Django, FastAPI, Flask, Spring, ASP.NET, Rails, Laravel, Next.js, Express, Axum, Gin and more |

The algorithms behind these are in
[architecture/graph-algorithms.md](../architecture/graph-algorithms.md).

## See also

- [INTELLIGENCE_LAYERS.md](INTELLIGENCE_LAYERS.md): every layer at a glance
- [architecture/graph-algorithms.md](../architecture/graph-algorithms.md): PageRank, Leiden, betweenness and SCC, plus how call edges are captured and measured
- [LANGUAGE_SUPPORT.md](LANGUAGE_SUPPORT.md): what works per language, and the tier each one sits in
- [architecture/language-support.md](../architecture/language-support.md): every resolution origin, call resolution internals and the contributor recipe
- [DEAD_CODE.md](DEAD_CODE.md): how reachability becomes a confidence-tiered report
- [CHANGE_RISK.md](CHANGE_RISK.md): how live diff-shape review and structural PR impact stay distinct
- [reference/COMPUTED_GLOSSARY.md](../reference/COMPUTED_GLOSSARY.md): every derived metric, defined
- [BENCHMARKS.md](../BENCHMARKS.md#accuracy-by-language): the accuracy numbers on this page, with sample sizes, intervals and method
- [repowise-bench/graph](https://github.com/repowise-dev/repowise-bench/tree/master/graph): the harnesses, the graded rows and the pre-registrations
