# Graph Intelligence

repowise builds a two-tier graph of your codebase, files and symbols, with no
model calls and no network. It needs no LLM key, is built during
`repowise init` and is kept current by `repowise update`. Every edge carries its
own evidence: the strategy that produced it and the confidence that strategy
earns, so an agent or a reviewer can tell a fact from a guess. An LLM is only
an optional upgrade for wiki prose, so the graph is reproducible.

<p>
  <img src="https://img.shields.io/badge/18-edge_types-3178C6?style=flat-square&labelColor=0A0A0A" alt="18 edge types" />
  <img src="https://img.shields.io/badge/40-resolution_origins-059669?style=flat-square&labelColor=0A0A0A" alt="40 resolution origins" />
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
| Resolution | Turns the captured name and receiver into one declaration in one file; the 40 resolution origins live here | the receiver cannot be typed, or the name is ambiguous | precision if it guesses, recall if it declines |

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
named strategy that produced it. There are 40, from a closed vocabulary, and
each one carries exactly one confidence, so the origin distribution and the
confidence histogram are two views of the same data. 19 are base origins
(same file, own class, import, package, ancestor, repo-wide name); the other 21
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

21 of the 40 origins read the receiver's declaration and resolve the method on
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
| Framework-retyped symbols | `@shared_task def add` makes `add` a `Task`, so `add.s()` is `Task::s` | 4 |
| C# extension methods and Kotlin extension functions, via the type they extend or one of its ancestors | `items.Paged(10)`, `helper.logScreenView(name)` | 3 |
| Dotted receivers typed hop by hop through declared fields, including Go package variables and the fields an embedded struct promotes | `this.a.b.m()`, `router.RouterGroupApp.System.InitBaseRouter()` | 2 |
| The declared return type of an inner call | `repo.find(id).save()` | 4 |

The families map onto the same scopes as the base origins (same file, same
package, import, global), and a typed origin shares its untyped twin's
confidence: the inferred type had to declare the method before any edge was
emitted. A Python function whose every `return` hands on an imported module
(`def load(): import mod; return mod`) types its call as that module, so
`load().f()` and `m = load(); m.f()` reach `mod.f` under the return-type and
local-typed origins. Declaration scanning covers Java, C#, Python, Go, Kotlin, Swift,
TypeScript, Rust and C++. Other languages use the base origins, and every
edge names which one it used.

A chained call nothing types on the result of a library call or a constructor
(`Path(p).resolve()`, a library builder) never falls back to a module-level
function of the same name: that result is a value, and a value's method is a
method. A repo function's result may be a module (`_lazy_mod().helper()`), so
it keeps the fallback. Ceiling: a library call that returns a module
(`importlib.import_module(name).f()`) stays unlinked.

### Edge types

The graph has 18 edge types, each one a distinct claim. These seven matter most
when you read an answer:

| Edge | Claims | Does not claim |
|---|---|---|
| `calls` | The parser saw a call expression and resolved its callee | |
| `references` | Something holds a handle to this function: a dispatch-table entry, a callback field, a registration macro | That it is ever invoked. Enough to make deleting it unsafe, not enough to call it a call |
| `dispatches_to` | A base method points at an implementation that could answer for it | A proven override. No signature is compared |
| `framework_binds` | A framework wires these two symbols together: a pytest fixture, a Spring injection | A call. Nothing here is source a parser could have seen |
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
interop ABI fixes, and repowise draws that binding as a `framework_binds` edge
(confidence 0.90) from the declaration to every in-repo definition of the name.
Its `hint_source` names the bridge, and the file pair gets a `framework` edge
listing the functions, so callers, blast radius and dead code follow the call
into native code.

| Bridge | Declaration | Bound to | `hint_source` |
|---|---|---|---|
| P/Invoke | C# `[DllImport]` or `[LibraryImport]` method | The C/C++ function named by `EntryPoint`, else by the method name | `native_bridge:pinvoke` |
| JNI | Java `native` or Kotlin `external` method | The `Java_<package>_<class>_<method>` C/C++ function, mangled as the JNI spec says (`_1`, `_00024` for a nested class, `_0xxxx`); an overload binds its own `__<signature>` export | `native_bridge:jni` |

Platform backends that define one export in several files are all linked, since
the build picks one. A declaration that loads an operating-system library
(`user32`, `kernel32`, `libc` and the like) never links to a repo function of
the same name. Natives registered at run time through `RegisterNatives`, and
C/C++ calls back into Java through `GetMethodID`, are not linked.

### Flows that say why they stopped

An execution flow walks the call graph from an entry point, and every flow ends
with one of six reasons:

| Termination | Meaning |
|---|---|
| `no_callees` | No outgoing call edges recorded |
| `cycle` | Every successor was already on this trace: recursion or mutual calls |
| `depth_limit` | The hop budget ran out. Nothing is known beyond it |
| `confidence_filtered` | Every successor sat below the confidence floor |
| `excluded_target` | Every successor was a test, demo or fixture node |
| `callees_truncated` | Rows were cut before the walk saw them |

`no_callees` is not called a leaf: a symbol whose calls were not resolved looks
the same as a function that calls nothing. When a confidence floor stopped the
walk, the flow reports which origins it declined.

## Accuracy and limits

| Answer key | Scope | Result |
|---|---|---|
| Compiler (Go RTA call graph, `tsc`) | Go and TypeScript, 7 cells over 5 repositories, 37,853 compiler edges | Precision 0.976 to 0.995 |
| javac | Java, 7 repositories (3 held out) | Precision 0.898 to 1.000 |
| Compiler index | C on git, held out from all tuning | Precision 0.974 at 0.920 recall |

In all seven Go and TypeScript cells, no tool in the five-tool comparison that
finds as much of the call graph gets more of it right; two tools post higher
precision in some cells by drawing much smaller graphs. Recall leads in three of
the seven cells, and most misses are dynamic dispatch. Dart, Kotlin, C#, C++,
Rust and Python (against jedi, a static analyser) are measured in the same table.

Per-language figures, the five-tool table and sample sizes:
[BENCHMARKS.md: accuracy by language](../BENCHMARKS.md#accuracy-by-language)
and [call graph against a compiler](../BENCHMARKS.md#call-graph-against-a-compiler-five-tools).

- Statically typed languages with explicit declarations resolve best. Python,
  JavaScript and TypeScript code rarely gets a guessed edge. On eight measured
  repositories, 95% or more of the production call edges in each repository
  and language sat at 0.85 or above. The gap there is missing edges. Most calls on a receiver nothing
  declares a type for get no edge, so an empty caller or callee list means
  none were found.
- Receiver typing reads declarations with per-language patterns, not a full
  type checker, so a declaration the patterns cannot see leaves a weaker origin.
- A Python `Foo(...)` is a `calls` edge to the class `Foo`, not to
  `Foo.__init__`, as a type checker names it. The callers of `Foo.__init__`
  that `get_context`, `get_answer` and measured perf rows list add the calls
  constructing `Foo` after its direct ones, marked `via: "constructs Foo"`.
  A subclass with no `__init__` of its own runs `Foo.__init__` too, and its
  constructions are not added. A call that never runs `__init__` (an Enum
  value lookup, a `__new__` returning a cached instance) is listed all the same.
- `dispatches_to` compares no signature: a possible target, not a proven override.
- `global_unique` at 0.50 is a labelled guess, kept for reachability. It skips
  the method names of a language's built-in types where its spec lists them
  (Python's `str.encode`, JavaScript's `Array.prototype.map`), and never lands
  a production caller in test, tooling or docs-example code.
- Unused methods are not reported for any language, because method-level
  precision is too low to recommend deletions.
- Recall is lower than the leading tool in four of seven compiler-graded cells.
- The graph keeps one node per overload set, so on Java and C# a call can land
  on the wrong overload. C# reads 0.885 to 0.978 against
  the compiler.
- Precision is published for eleven languages. Go, TypeScript, Dart, Python, C,
  C++, Java, Kotlin, C# and Rust are graded against a compiler or analyser;
  Apex against 90 hand-graded rows, with recall against a census of literal
  references.
- Read a precision figure together with its recall. Two tools post higher
  precision in some compiler cells, each by drawing a much smaller graph.

## Where it shows up

**For your agent**, over MCP:

| Tool | Gives you |
|---|---|
| `get_context(targets)` | Dependencies, dependents and co-change partners for a file or symbol; `include=["callers"]` for callers with confidence |
| `get_symbol(id, depth)` | One symbol's verified body; depth 2-3 adds the bodies it calls |
| `get_risk(targets)` | What history and the graph say about touching these paths |
| `get_dead_code()` | Unreachable files, unused exports and zombie packages, by confidence tier |
| `get_execution_flows()` | Traced flows with their termination reason (opt-in) |
| `get_blast_radius()` | Cross-repo impact, in workspace mode (opt-in) |

Opt-in tools are enabled through the tool surface settings; see
[MCP_TOOLS.md](../agent/MCP_TOOLS.md#get_execution_flows).

**In the dashboard**, `repowise serve` gives you the Graph, Architecture,
Coupling, Blast radius, Knowledge graph and Dead code views.

**Across a multi-repo workspace**, a service-level system graph adds declared
dependency rules between services, cycle detection, a dependency-structure matrix
and a 1-10 architecture score; see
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
