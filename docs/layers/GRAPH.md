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
repowise serve                                   # dashboard: Graph, Architecture, Coupling, Blast radius
```

From an agent, over MCP:

```text
get_context(targets=["src/app.py::App.run"], include=["callers"])
get_symbol(id="src/app.py::App.run", depth=2)
```

`get_context` lists callers and callees with their confidence; `get_symbol` at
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

An edge is two claims, made in two stages that fail in different ways:

| Stage | What it does | Fails when | Costs you |
|---|---|---|---|
| Capture | A per-language tree-sitter query notices that a call was written | no query covers that call shape | recall: the edge does not exist |
| Resolution | Turns the captured name and receiver into one declaration in one file; the 37 resolution origins live here | the receiver cannot be typed, or the name is ambiguous | precision if it guesses, recall if it declines |

A missed capture is silent, so it is measured against a compiler. A bad
resolution is visible, because the origin on the edge names the strategy, so a
wrong class of edge is found and fixed once. At the bottom of the ladder
repowise declines to guess, trading recall for precision. The design and the
capture queries are in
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
named strategy that produced it. There are 37, from a closed vocabulary, and
each one carries exactly one confidence, so the origin distribution and the
confidence histogram are two views of the same data. 19 are base origins
(same file, own class, import, package, ancestor, property accessor, repo-wide name); the other 18
are [receiver-typing variants](#typing-the-receiver). Every origin, with its
confidence and what it establishes, is in
[LANGUAGE_SUPPORT.md](LANGUAGE_SUPPORT.md#every-call-edge-says-how-it-was-resolved).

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

18 of the 37 origins read the receiver's declaration and resolve the method on
that type, instead of matching a bare method name.

```java
void handle(UserRepo repo) {     // parameter declares the type
    var draft = new Draft();     // constructor declares the type
    repo.save(draft);            // -> UserRepo.save, not Draft.save
    this.cache.evict(draft.id);  // field on the enclosing class
}
```

| Family | Example | Origins |
|---|---|:---:|
| Locals and parameters, including Go's method receiver | `var repo = new UserRepo()`, `func (s *Server) handle()` | 4 |
| Fields of the enclosing class | `this.cache.evict(...)` | 4 |
| Dart extensions and Pascal helpers, via the type they extend or one of its ancestors | `order.describe()` | 3 |
| Dotted receivers typed hop by hop through declared fields, including Go package variables and the fields an embedded struct promotes | `this.a.b.m()`, `router.RouterGroupApp.System.InitBaseRouter()` | 2 |
| The declared return type of an inner call | `repo.find(id).save()` | 4 |

A typed origin shares its untyped twin's confidence, because the inferred
type had to declare the method before any edge was emitted. Declaration
scanning covers Java, Go, Swift and C++.
C#, Python, PHP, GDScript, Rust, Kotlin, TypeScript and JavaScript calls, extension functions
included, are answered by the type engine (`type_engine`), which types the whole expression. Other languages use the base
origins, and every edge names which one it used.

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

A managed declaration with no body binds to a C/C++ function by a name the
interop ABI fixes. repowise draws that binding as a `framework_binds` edge
(confidence 0.90) to every in-repo definition of the name, so callers, blast
radius and dead code follow the call into native code. Its `hint_source` names
the bridge.

| Bridge | Declaration | Bound to | `hint_source` |
|---|---|---|---|
| P/Invoke | C# `[DllImport]` or `[LibraryImport]` method | The C/C++ function named by `EntryPoint`, else by the method name | `native_bridge:pinvoke` |
| JNI | Java `native` or Kotlin `external` method | The `Java_<package>_<class>_<method>` C/C++ function, mangled as the JNI spec says | `native_bridge:jni` |

A declaration that loads an operating-system library (`user32`, `kernel32`,
`libc` and the like) never links to a repo function of the same name. Natives
registered at run time through `RegisterNatives`, and C/C++ calls back into
Java through `GetMethodID`, are not linked.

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
and [call graph against a compiler](../BENCHMARKS.md#call-graph-against-a-compiler-five-tools).

- Statically typed languages with explicit declarations resolve best. Python,
  JavaScript and TypeScript code rarely gets a guessed edge. On eight measured
  repositories, 95% or more of the production call edges in each repository
  and language sat at 0.85 or above. The gap there is missing edges, so an
  empty caller or callee list means none were found.
- Receiver typing reads declarations with per-language patterns, not a full
  type checker, so a declaration the patterns cannot see leaves a weaker origin.
- A Python `Foo(...)` is a `calls` edge to the class `Foo`, not to
  `Foo.__init__`. The callers of `Foo.__init__` that `get_context`,
  `get_answer` and measured perf rows list add the calls constructing `Foo`,
  marked `via: "constructs Foo"`. Constructions of a subclass with no
  `__init__` of its own are not added.
- `dispatches_to` compares no signature: a possible target, not a proven override.
- `global_unique` at 0.50 is a labelled guess, kept for reachability. It skips
  the method names of a language's built-in types, and never lands a
  production caller in test, tooling or docs-example code. From TypeScript,
  JavaScript or a component file it is no caller in a change's API breaks or in
  `get_context`, and it makes no two files neighbours in an answer.
- Unused methods are not reported for any language, because method-level
  precision is too low to recommend deletions.
- Recall is lower than the leading tool in four of seven compiler-graded cells.
- The graph keeps one node per overload set, so on Java and C# a call can land
  on the wrong overload. C# reads 0.887 to 0.978 against the compiler.
- Precision is published for eleven languages. Go, TypeScript, Dart, Python, C,
  C++, Java, Kotlin, C# and Rust are graded against a compiler or analyser;
  Apex against 90 hand-graded rows, with recall against a census of literal
  references.
- Read a precision figure together with its recall.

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

**In the dashboard**, `repowise serve` gives you the Graph, Architecture,
Coupling, Blast radius, Knowledge graph and Dead code views.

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
| Cycles | Strongly connected components, documented together because nothing in them can be explained before the others |
| Execution flows | Entry point to leaf, ranked, with the termination reason attached |
| Framework wiring | Routes to handlers, DI registrations to implementations, ORM entities to relationships, across Django, FastAPI, Flask, Spring, ASP.NET, Rails, Laravel, Next.js, Express, Axum, Gin and more |

The algorithms behind these are in
[architecture/graph-algorithms.md](../architecture/graph-algorithms.md).

## See also

- [INTELLIGENCE_LAYERS.md](INTELLIGENCE_LAYERS.md): every layer at a glance
- [architecture/graph-algorithms.md](../architecture/graph-algorithms.md): PageRank, Leiden, betweenness and SCC, plus how call edges are captured and measured
- [LANGUAGE_SUPPORT.md](LANGUAGE_SUPPORT.md): what works per language, the tier each one sits in, and every resolution origin
- [architecture/language-support.md](../architecture/language-support.md): call resolution internals and the contributor recipe
- [DEAD_CODE.md](DEAD_CODE.md): how reachability becomes a confidence-tiered report
- [CHANGE_RISK.md](CHANGE_RISK.md): how live diff-shape review and structural PR impact stay distinct
- [reference/COMPUTED_GLOSSARY.md](../reference/COMPUTED_GLOSSARY.md): every derived metric, defined
- [BENCHMARKS.md](../BENCHMARKS.md#accuracy-by-language): the accuracy numbers on this page, with sample sizes, intervals and method
- [repowise-bench/graph](https://github.com/repowise-dev/repowise-bench/tree/master/graph): the harnesses, the graded rows and the pre-registrations
