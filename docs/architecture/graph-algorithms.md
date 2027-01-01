# Graph Algorithms in Repowise: Complete Guide

This document covers every graph algorithm used in Repowise: what it does, the intuition behind it, the actual math, and why Repowise chose it.

For what the graph *contains* rather than what runs over it, including the edge vocabulary and how each call edge is resolved, see [docs/layers/GRAPH.md](../layers/GRAPH.md).

---

## The Foundation: What Is the Graph?

Before any algorithm runs, Repowise builds a **directed graph** from your codebase. The graph is two-tier: it contains both **file nodes** and **symbol nodes** in the same `networkx.DiGraph`, connected by different edge types.

**File-level nodes** (e.g., `auth/login.py`) represent source files. **Symbol-level nodes** represent individual functions, classes, methods, and interfaces extracted by the AST parser.

File-level edges:

| Edge type | Source | Example |
|-----------|--------|---------|
| `imports` (default) | Static import resolution from AST | `from auth import login` |
| `co_changes` | Git co-change analysis | `auth.py` and `config.py` frequently change together |
| `documents` | Doc drift's link and path resolution over Markdown documents | `README.md` links to `src/auth.py` |
| `framework` | Framework-aware synthetic edges | pytest conftest→tests, Django admin→models, FastAPI include_router→routers, Flask register_blueprint→blueprints |

Symbol-level edges (all carry a `confidence` score from 0.0 to 1.0):

| Edge type | Source | Example |
|-----------|--------|---------|
| `defines` | GraphBuilder `add_file()` | `login.py` defines `validate_token` |
| `has_method` | GraphBuilder `add_file()` | `AuthService` has_method `login` |
| `calls` | `CallResolver`, and a pass for Pascal property accessors (37 named resolution origins, each with a fixed confidence) | `validate_token` calls `hash_password` |
| `dispatches_to` | Heritage pass | base `Handler.run` dispatches_to `JsonHandler.run` |
| `references` | `@reference.name` captures | a dispatch table names `on_signal` without calling it |
| `starts_job` | Celery sends (`delay`, `apply_async`) | `signup` queues the task `send_welcome` |
| `framework_binds` | Framework handlers | a pytest fixture binds to the test that requests it |

Framework edges are detected automatically when the tech stack includes Django, FastAPI, Flask, or pytest. They capture real runtime dependencies that static import resolution misses (e.g., `conftest.py` fixtures are loaded by pytest, not imported directly by test files).

**`file_subgraph()`: keeping metrics accurate across both tiers**

All centrality algorithms (PageRank, betweenness, SCCs, community detection) operate on the file-level subgraph. `file_subgraph()` returns a copy of the `DiGraph` containing only `file` and `external` nodes, with self-loops, `co_changes` and `documents` edges removed (`NON_CODE_EDGE_TYPES`). Without this isolation, the large number of symbol nodes would inflate degree counts and distort every metric. Call `file_subgraph()` before running any file-level algorithm. Call the full graph when you need symbol-level traversal.

This is the raw material. Every algorithm below operates on the file subgraph unless otherwise noted.

---

## Call edges: capture, resolution and measurement

The algorithms below trust the symbol-level edges they walk, so this section
covers how a call edge is made and how its accuracy is measured. The resolver
internals (strategy seam, origin table, receiver typing) are in
[language-support.md](language-support.md#call-resolution).

### Why every edge carries an origin

For `user.save()` a tool has three options: emit nothing (a dead-code pass then
offers to delete `save`), guess by picking one of the repo's methods named
`save` (with `User.save`, `Draft.save` and `Session.save` that is a two in three
chance of the wrong file), or work out what `user` is and resolve `save` on that
type. A graph that presents a guess the same way as a certainty produces wrong
arrows that look like answers, and a wrong arrow is worse than a missing one.
repowise resolves by type where it can, falls back to a name match where it
must, and labels which one happened on every edge.

### Two stages that fail differently

**Capture** notices that a call was written at all. It is a tree-sitter query
per language listing the source shapes that count as a call site:

```scheme
; Go method call: obj.Method(args)
(call_expression
  function: (selector_expression
    operand: (identifier) @call.receiver
    field: (field_identifier) @call.target
  )
  arguments: (argument_list) @call.arguments
) @call.site
```

A shape that no query matches is absent from the graph, not low confidence or
unresolved, and nothing downstream can recover it. Go lists a plain call, a
method call, a package-qualified call, a chained call, and a function passed as
an argument; the last is captured as a reference, since passing a handler is
not invoking it.

**Resolution** turns a captured name and receiver (`save` on `repo` in
`repo.save(draft)`) into one declaration in one file. This is where the 37
resolution origins live.

A missed capture is silent, since nothing internal knows the call existed, so
capture is measured against an outside answer key (a compiler). A bad
resolution is visible, because the origin names the strategy that produced it,
so a wrong class of edge is found and fixed once for every call site that
strategy touched. At the bottom of the ladder the resolver declines to guess,
trading recall for precision.

### Why `references`, `framework_binds` and `starts_job` are separate edge types

A handler in a dispatch table is never called anywhere a parser can see.
Counting that as "no use" would report whole registration layers as safe to
delete, so a handle to a function is a `references` edge. `framework_binds`
separates the opposite case: a fixture nobody calls and a collaborator nobody
constructs are both used, by the container, but an inferred wiring hop is not
source, and rendering it as a call would put it into an execution flow as
though someone had written it. `starts_job` joins a function to the Celery task it
queues: the send is in the source, but the task runs later, in a worker.

### How accuracy is measured

- **Against a compiler, Go and TypeScript.** Seven cells over five
  repositories, 37,853 compiler edges from the Go team's RTA call graph and
  `tsc`'s own resolution, compared across five tools. Precision is 0.979 to
  0.997. No tool that finds as much of the call graph gets more of it right in
  any cell. Two tools post higher precision in some cells by drawing much
  smaller graphs. Recall leads in three of the seven cells. Most misses are
  dynamic dispatch, which no tool in the comparison resolves without emitting
  several wrong edges for each right one.
- **Against compiler indexes for more languages.** Java reads 0.901 to
  1.000 precision against javac across seven repositories. C on git,
  a repository held out from all tuning, reads 0.975 precision at
  0.921 recall. Dart, Kotlin, C#, C++, Rust and Python (against jedi, a
  static analyser) are in the same table.

Unused methods are reported only for C# (`unused_method`) and Apex, because
elsewhere method-level precision does not hold up under this measurement, and
reporting them would mean recommending wrong deletions. `global_unique` stays at
0.50 because a labelled guess serves reachability better than a missing edge.

Python, JavaScript and TypeScript code rarely gets a guessed edge. On eight
measured repositories, 95% or more of the production call edges in each
repository and language sat at 0.85 or above. The gap there is missing edges.
The graph keeps one node per overload set, so on Java and C# a call can land on
the wrong overload. C# reads 0.887 to 0.978 against the compiler. Precision is
published for eleven languages: Go, TypeScript, Dart, Python, C, C++, Java,
Kotlin, C# and Rust are graded against a compiler or analyser, and Apex against
90 hand-graded rows, with recall against a census of literal references.

Tables, intervals and pre-registrations are in
[How we measured](../BENCHMARKS_METHODS.md#method-graph) and
[repowise-bench/graph](https://github.com/repowise-dev/repowise-bench/tree/master/graph).

### Resolution edge cases

- **Module-returning functions.** A Python function whose every `return` hands
  on an imported module (`def load(): import mod; return mod`) types its call
  as that module, so `load().f()` and `m = load(); m.f()` reach `mod.f` under
  the return-type and local-typed origins.
- **Chained calls on values.** A chained call nothing types on the result of a
  library call or a constructor (`Path(p).resolve()`, a library builder) never
  falls back to a module-level function of the same name, because that result
  is a value. A repo function's result may be a module
  (`_lazy_mod().helper()`), so it keeps the fallback. A library call that
  returns a module (`importlib.import_module(name).f()`) stays unlinked.
- **Python constructors.** A Python `Foo(...)` is a `calls` edge to the class
  `Foo`, not to `Foo.__init__`. The callers of `Foo.__init__` that
  `get_context`, `get_answer` and measured perf rows list add the calls
  constructing `Foo`, marked `via: "constructs Foo"`. Constructions of a
  subclass with no `__init__` of its own are not added. They are listed after
  its direct callers. A call that never runs `__init__` (an Enum
  value lookup, a `__new__` returning a cached instance) is listed all the
  same.
- **`global_unique` skips** the method names of a language's built-in types
  where its spec lists them (Python's `str.encode`, JavaScript's
  `Array.prototype.map`). It never lands a production caller in test, tooling or
  docs-example code. From TypeScript, JavaScript or a component file it is no
  caller in a change's API breaks or in `get_context`, and it makes no two files
  neighbours in an answer.
- **Native bridges.** JNI names are mangled as the JNI spec says (`_1`,
  `_00024` for a nested class, `_0xxxx`), and an overload binds its own
  `__<signature>` export. Platform backends that define one export in several
  files are all linked, since the build picks one. The file pair also gets a
  `framework` edge listing the bound functions.

A declaration with no body binds to a native function by a name the
interop ABI fixes. repowise draws that binding as a `framework_binds` edge
(confidence 0.90) to every in-repo definition of the name, so callers, blast
radius and dead code follow the call into native code. Its `hint_source` names
the bridge.

| Bridge | Declaration | Bound to | `hint_source` |
|---|---|---|---|
| P/Invoke | C# `[DllImport]` or `[LibraryImport]` method | The C/C++ function named by `EntryPoint`, else by the method name | `native_bridge:pinvoke` |
| JNI | Java `native` or Kotlin `external` method | The `Java_<package>_<class>_<method>` C/C++ function, mangled as the JNI spec says | `native_bridge:jni` |
| Rust export | Bodiless C function in a header a module map exposes, directly or through an include | The Rust `extern "C"` function a `staticlib` or `cdylib` crate exports under that name (`#[no_mangle]` or `#[export_name]`) | `native_bridge:rust_export` |

A declaration that loads an operating-system library (`user32`, `kernel32`,
`libc` and the like) never links to a repo function of the same name. Natives
registered at run time through `RegisterNatives`, and C/C++ calls back into
Java through `GetMethodID`, are not linked.

A C declaration binds to one Rust function or to none. This is how a Swift call
into a Rust library reaches the Rust code: the call goes to the header, and the
binding goes on from there. The symbol edge lists the exported name in its
`imported_names`. The library is the crate that the module map's `link` names,
by its `[lib]` name or else its package name. `link framework` and Apple's
system libraries are ignored. With no other `link`, it is the nearest
`staticlib` or `cdylib` crate whose folder holds the header, and failing that
the only crate in the repo that exports the name.

The declaration stays unlinked when:

- the module map's `link` names no such crate, or the chosen crate exports the
  name not at all or more than once (two `cfg` variants, for example);
- a C, C++ or Objective-C function outside test files defines the name, unless
  it is `static`;
- there is no `link`, and the header of an unrelated module declares the same
  function. Copies of a header under one module name all bind;
- there is no `link` and no crate folder holds the header, and a Rust file of no
  known crate exports the name too;
- no module map exposes the header (a bridging header alone is not enough);
- the Rust function uses another ABI (`extern "system"`, `extern "C-unwind"`),
  is exported only through `cfg_attr`, or sits in test code, a binary or a plain
  `rlib` crate.

### Updating the graph after an edit

`repowise update` patches the stored graph where it can prove the result equals a
full rebuild (`pipeline/incremental/surface.py`). Everything else takes the full
rebuild.

| Edit | Patched in place for |
|---|---|
| Body-only: what other files can see does not change | Java, Python, JavaScript, TypeScript, Go, C#, Kotlin, Rust, Ruby, PHP, Scala, Swift, C, C++, Objective-C, shell, Dockerfile, HTML |
| Declarations or imports change, or files are added or removed | Python, JavaScript, TypeScript, Go, C, C++, as long as the edit reaches at most eight files, or half of the files with code to resolve. The half is a fifth when one of the files it reaches is code in a language other than Python, JavaScript, TypeScript or Go |

`state.json` records under `graph_update` which path ran and why, how many files
were edited and indexed, and, for an edit that reaches too many files, what kind
of link brought in most of them and the name most of them share. `REPOWISE_INCREMENTAL_GRAPH=0` always rebuilds the graph in
full.

---

## 1. PageRank

### What question does it answer?

**"How important is this file to the codebase?"**

A file is important if many files depend on it, especially if _those_ files are also important.

### The intuition

Imagine a new developer joins the team. They pick a random file, start reading it, and follow one of its imports to the next file. They keep doing this: open a file, pick a random import, jump there. Over weeks of doing this, some files keep appearing again and again. Those files are the important ones.

PageRank simulates exactly this. It's a model of a random person browsing through the import graph, counting how often they land on each file.

### Why not just count importers?

Consider this graph:

```
main.py ──→ auth.py ──→ crypto.py
app.py  ──→ auth.py
cli.py  ──→ auth.py
test.py ──→ auth.py
```

`crypto.py` has only 1 importer (`auth.py`). `auth.py` has 4 importers. Simple count says `auth.py` is 4x more important.

But `crypto.py` is imported by `auth.py`, which is itself highly imported. So indirectly, all 4 files that need `auth.py` also transitively need `crypto.py`. A vote from `auth.py` should count more than a vote from `test.py` because `auth.py` is itself important.

PageRank captures this transitive importance. Simple import-counting does not.

### The math

Every file starts with a score of `1/N` where N is the total number of files. Then we iterate:

```
score(B) = (1 - α) / N  +  α × Σ [ score(A) / out_degree(A) ]
                                    for each A that imports B
```

Breaking this down:

- **`(1 - α) / N`**: the "teleport" component. Everyone gets this baseline. With α = 0.85, this is `0.15 / N`.
- **`α × Σ [ score(A) / out_degree(A) ]`**: the "follow edges" component. For each file A that imports B, B gets a share of A's score divided by how many files A imports.

**Why divide by `out_degree(A)`?** If `auth.py` imports 10 files, it splits its "vote" evenly across all 10. If it only imports 2 files, each gets a bigger share. A focused file that imports few things gives a stronger signal per import.

**Example iteration:**

Suppose 3 files, all start at score = 1/3 = 0.333:

```
A ──→ B ──→ C
```

Round 1:
- `score(A)` = 0.15/3 + 0 = 0.05 (nobody imports A)
- `score(B)` = 0.15/3 + 0.85 × (0.333/1) = 0.05 + 0.283 = 0.333
- `score(C)` = 0.15/3 + 0.85 × (0.333/1) = 0.05 + 0.283 = 0.333

Round 2 (using new scores):
- `score(A)` = 0.05 + 0 = 0.05
- `score(B)` = 0.05 + 0.85 × (0.05/1) = 0.05 + 0.0425 = 0.0925
- `score(C)` = 0.05 + 0.85 × (0.333/1) = 0.05 + 0.283 = 0.333

After many rounds, scores stabilize. C ends up highest (it's the most depended-on), A is lowest (nothing depends on it), B is in the middle.

### The damping factor α = 0.85

This is the probability of following an import edge vs. teleporting to a random file.

**Why teleport at all?** Two problems without it:

**Problem 1: Disconnected components.** If your codebase has two isolated clusters with no imports between them, the random walker gets trapped in whichever cluster it starts in. Files in the other cluster get score = 0. That's wrong; they're still important within their cluster.

```
# Cluster A              # Cluster B
a1 ──→ a2 ──→ a3         b1 ──→ b2 ──→ b3
 ↑            │            ↑            │
 └────────────┘            └────────────┘

No edges between clusters. Without teleport, starting
in A means you never visit B. B's scores = 0.
```

**Problem 2: Dead ends.** A file that imports nothing traps the walker. There are no edges to follow.

```
helpers.py ──→ (nothing)
```

The 15% teleport chance solves both: the walker occasionally jumps to a random file, so every file gets visited and scores are always nonzero.

**Why 0.85 specifically?** This is the original value from the Google PageRank paper. It's been validated across decades of graph analysis. Higher values (0.95) give more weight to the actual link structure but take longer to converge and are more sensitive to oddities. Lower values (0.5) spread scores out too evenly, making everything look similar. 0.85 is the standard tradeoff.

### Convergence failure

Sometimes the iterative computation oscillates and doesn't settle on stable scores. Repowise handles this:

```python
try:
    return pagerank(filtered, alpha=alpha)
except nx.PowerIterationFailedConvergence:
    return {node: 1.0 / n for node in filtered.nodes()}
```

`pagerank` (in `ingestion/graph/_pagerank.py`) is networkx's own pure-Python power iteration with the same arguments and scores as `nx.pagerank`, so ranking needs no scipy. An unweighted graph without personalization, which every stored score comes from, takes the same steps in the same order on numpy arrays, so its scores are equal in every bit.

If PageRank doesn't converge, every file gets equal score `1/N`. This is safe; no file gets unfairly prioritized.

### Why co-change, documentation and symbol edges are excluded

Repowise's graph has several edge types. PageRank runs only on `imports` edges within the file subgraph. Why?

**Co-change** is noisy and doesn't indicate dependency. Examples of co-change that would corrupt PageRank:

- A developer renames a constant across 20 files in one commit. None of those files structurally depend on each other through that rename.
- Every bug fix touches `handler.py` and `test_handler.py`. The test file isn't architecturally important just because it changes alongside the handler.
- A release process updates `CHANGELOG.md`, `version.py`, and `setup.cfg` together. None import each other.

If co-change edges fed into PageRank, files that happen to change alongside many others would appear "important" even when nothing imports them. PageRank should answer "if this file breaks, what else breaks?"; that's a structural question, answered only by import edges.

**Documentation** edges (`documents`) are excluded for the same reason: a README that links to a file only points readers to the file; nothing breaks with it. Counting them would rank linked files above files that are imported, and every link from a doc would pull it into the file's community.

**Symbol edges** (`DEFINES`, `HAS_METHOD`, `CALLS`) are also excluded from file-level PageRank for a different reason: they operate at a finer granularity than files. Including them would give outsized weight to files that define many small functions. `file_subgraph()` filters them out before any file-level metric runs. Symbol-level PageRank (when needed) runs on the full graph separately.

### How Repowise uses PageRank

1. **Documentation priority**: High PageRank files get wiki pages generated first. If budget is limited, the most depended-on files are documented.
2. **Generation depth**: Low PageRank + low git churn → "minimal" docs (saves LLM tokens and cost).
3. **Significant file selection**: Files above the PageRank threshold get detailed Level 2 wiki pages. Files below get summarized in module-level pages.
4. **CLAUDE.md generation**: When generating editor context files, the key-modules list is sorted by PageRank descending; the most depended-on modules appear first for AI coding assistants. The entry-point list is the exception and is ranked on execution-start evidence, because centrality rewards fan-in and would float a sink above the front door.

---

## 2. Betweenness Centrality

### What question does it answer?

**"How critical is this file as a bridge between different parts of the codebase?"**

A file with high betweenness sits on the shortest paths connecting many pairs of files. If you removed it, parts of the codebase would become more disconnected.

### The intuition

Think of a road network. Some roads are highways that connect neighborhoods. If a highway closes, traffic between those neighborhoods has to take long detours. Other roads are cul-de-sacs; nobody drives through them to get somewhere else.

Betweenness centrality measures which files are the "highways." They may not be the most imported files (that's PageRank), but they're the ones that connect otherwise separate areas.

### How it differs from PageRank

Consider this graph:

```
          ┌── feature_a1.py
input.py ─┤── feature_a2.py ──→ bridge.py ──→ db_query.py ──→ models.py
          └── feature_a3.py                                ──→ schema.py
```

- `input.py` has high **PageRank** (many things depend on it indirectly)
- `bridge.py` has high **betweenness** (it's the only path connecting the feature cluster to the database cluster)
- `models.py` has high PageRank too (widely imported) but maybe low betweenness if there are other paths

**PageRank says "I'm important." Betweenness says "I'm a bottleneck."**

### The math

For each pair of nodes (s, t) in the graph:
1. Find all shortest paths from s to t
2. Count how many of those shortest paths pass through node v
3. Divide by the total number of shortest paths from s to t

```
betweenness(v) = Σ  [ σ_st(v) / σ_st ]
                s≠v≠t

where:
  σ_st   = total number of shortest paths from s to t
  σ_st(v) = number of those shortest paths that pass through v
```

Then normalize to [0, 1] by dividing by `(N-1)(N-2)`, the maximum possible pairs.

**Worked example:**

```
A ──→ B ──→ D
A ──→ C ──→ D
```

Shortest paths:
- A→D: two paths (A→B→D and A→C→D), length 2 each
- A→B: one path (A→B)
- A→C: one path (A→C)
- B→D: one path (B→D)
- C→D: one path (C→D)

For node B:
- Path A→D: 2 shortest paths total, 1 passes through B. Contribution: 1/2.
- Path C→D: 1 shortest path, none pass through B. Contribution: 0.
- B doesn't count as intermediate for paths starting/ending at B.

`betweenness(B)` = 1/2 (before normalization)

`betweenness(C)` = 1/2 (symmetric, same structure)

Both B and C are equally "bridge-like" because there are two parallel paths through the graph.

Now if we remove C:
```
A ──→ B ──→ D
```
`betweenness(B)` = 1; B is the only bridge. All traffic flows through it.

### The complexity problem and sampling

The standard algorithm (Brandes' algorithm) is O(N × E) where N = nodes and E = edges. For a 50,000-file repo with 200,000 edges, that's 10 billion operations.

Repowise solves this with **sampling**:

```python
if n > 30_000:  # _LARGE_REPO_THRESHOLD
    k = min(500, n)
    return nx.betweenness_centrality(g, k=k, normalized=True)
```

Instead of computing exact betweenness using all N×N pairs, it samples 500 random source nodes and approximates. Research shows this gives good results; the ranking of "which files are most bridge-like" stays accurate even with sampling, just the exact scores shift slightly.

For graphs with at most 30,000 nodes, exact computation is used. Symbol
betweenness runs the exact kernel only on nodes with call or heritage edges.
Isolated symbols receive `0.0`, and normalization still uses the full symbol
node count, so removing isolated nodes from the computation preserves scores.
The sampling threshold, sampling population and disk-cache signature continue
to use the full graph.

### How Repowise uses betweenness

1. **Significant file selection**: A file with high betweenness gets Level 2 docs even if its PageRank isn't high. Bridge files deserve documentation because they're coupling points; if someone changes them, ripple effects cross component boundaries.
2. **File page context**: Betweenness is passed to the LLM in the file page template. The LLM can note "this file bridges the auth and database modules" in its generated documentation.
3. **Risk assessment**: High betweenness + high git churn = dangerous file. It's a bottleneck that changes frequently, a maintenance risk.

---

## 3. Strongly Connected Components (SCCs)

### What question does it answer?

**"Which files form static import cycles?"**

### The intuition

In a healthy codebase, dependencies flow in one direction: `main → service → repository → model`. You can always tell which module is "higher" or "lower" in the stack.

A static import cycle breaks this. If `models.py` imports `serializers.py` and `serializers.py` imports `models.py`, there's no clear hierarchy. You can't understand one without the other. You can't test one without the other. You can't deploy one without the other.

An SCC is a maximal group of files where every file can reach every other file by following imports. If A can reach B and B can reach A, they're in the same SCC.

### The math (Tarjan's Algorithm)

The algorithm works via depth-first search (DFS) with two key numbers per node:

1. **Discovery index**: When you first visit a node, stamp it with an incrementing counter
2. **Low-link value**: The smallest discovery index reachable from this node via DFS edges + one back-edge

The algorithm:

```
1. Start DFS from any unvisited node
2. Push each visited node onto a stack
3. For each neighbor:
   - If unvisited: recurse, then update current node's low-link = min(own low-link, child's low-link)
   - If on stack: update current node's low-link = min(own low-link, neighbor's discovery index)
4. After processing all neighbors: if low-link == discovery index, this node is the "root" of an SCC.
   Pop everything from the stack down to this node; that's one SCC.
```

**Worked example:**

```
A ──→ B ──→ C ──→ A    (cycle: A, B, C)
           │
           └──→ D ──→ E    (no cycle)
```

DFS starting at A:
- Visit A (discovery=0, low=0), push A
- Visit B (discovery=1, low=1), push B
- Visit C (discovery=2, low=2), push C
  - C has edge to A (on stack): C.low = min(2, 0) = 0
  - C has edge to D: visit D
    - Visit D (discovery=3, low=3), push D
    - Visit E (discovery=4, low=4), push E
      - E has no unvisited neighbors
      - E.low == E.discovery → E is an SCC root. Pop E. SCC: {E}
    - D.low == D.discovery → D is an SCC root. Pop D. SCC: {D}
  - Back to C: C.low = 0
- Back to B: B.low = min(1, 0) = 0
- Back to A: A.low = 0, A.low == A.discovery → SCC root. Pop C, B, A. SCC: {A, B, C}

Result: Three SCCs: {A,B,C}, {D}, {E}. Only {A,B,C} has size > 1, meaning it's a static import cycle.

**Time complexity:** O(N + E); each node and edge is visited exactly once. Very fast.

### What counts as a static import cycle

- **SCC of size 1**: Normal. A file that doesn't import itself. Not a cycle.
- **SCC of size > 1**: Static import cycle. These files form a cycle and can't be separated.

Only files that ship take part, chosen before the grouping: a test, generated or vendored file neither makes a cycle nor hides one. Go, Rust, Ruby and Swift compile or autoload a unit as a whole, so files that refer to each other are ordinary there and no cycle between them is reported (`LanguageSpec.file_loops_ordinary`).

Only a link the source writes out can close a cycle: an import, a type a file names, or a member read (`CYCLE_EDGE_TYPES`). These stay in the graph for reachability and cannot close one (`ingestion/cohesion.py`):

- Type-only imports, imports inside a function body and imports guarded by `except ImportError`.
- Links that only say two files are one unit, such as Go package siblings or a C++ header and its source.
- Links found by a type's name alone. Rust `use std::path::Path` does not tie a file to the repository's `path.rs`, and two C++ files that share no include are not tied by a type name. A Rust path into the repository (`crate::haystack::Haystack`) or a `use` that names one still counts.
- Links a framework makes (a route, an event listener, dependency injection) and files loaded while running.

A cycle is one of two kinds, read from its paths (`between_folders` in `ingestion/cycles.py`):

- **Between folders**: two of its files sit in folders where neither contains the other. The Repo report lists these.
- **Inside one folder**, or a folder and its sub-folder, such as a package and its own modules. These are counted, and a Break Cycle plan for one is optional.

### How Repowise uses SCCs

1. **Repo report and Break Cycle plans**: The Repo report lists the cycles between folders with the import to cut, and a file's refactoring plans hold one for each cycle that is due. The wiki has no page per cycle.
2. **Codebase health signal**: Many or large SCCs indicate tightly coupled code. The overview of a wiki written without a model gives their number.
3. **SCC IDs in node metadata**: Each file is tagged with an `scc_id`. Files in the same SCC share the same ID, which helps the frontend visualize which groups of files are tangled together.

---

## 4. Community Detection (Leiden, Louvain fallback)

### What question does it answer?

**"Which files naturally cluster together into subsystems?"**

### The intuition

In any codebase, files tend to cluster. The database layer files import each other heavily. The API route files import each other. But the database layer and the API routes have fewer connections between them.

Community detection finds these clusters automatically. It looks at the density of edges and groups files that are more connected to each other than to the rest of the graph.

Think of it as automated "package detection." Even if your code doesn't use clean package boundaries, community detection reveals the actual subsystem structure from the import graph.

### Which algorithm runs

`detect_file_communities()` in `core/analysis/communities.py` tries three partitioners in order:

1. **Leiden** (`graspologic_native.leiden`, seed 42, called directly for the same partition as `graspologic.partition.leiden` without importing the full graspologic package). graspologic ships in the optional `graph-extra` extra (`pip install "repowise[graph-extra]"`, Python 3.11 and 3.12, as graspologic requires), so a default install, or Python 3.13 and later, skips this step.
2. **Louvain** (`networkx.community.louvain_communities`, `seed=42`, `threshold=1e-4`, `max_level=10`). This is what a default install runs.
3. **Directory grouping**: if Louvain raises, files are grouped by their first path segment.

The algorithm that ran is returned alongside the partition. Leiden and Louvain optimize the same objective (modularity, below); Leiden adds a refinement step that guarantees each community is internally connected, which Louvain does not.

Only production files are partitioned. Test and example files are assigned afterwards to the community of a production file they link to, and isolated files each get their own community. Any community holding more than 30% of the files (minimum 20) gets a second partition pass to split it.

### Why undirected?

Repowise builds an undirected graph from the file dependency edges (`imports`, `framework`, `type_use`, `reads`, and the dynamic import and route edges) before partitioning. Why? Import direction doesn't matter for clustering. If `auth.py` imports `crypto.py`, they're related, regardless of which one depends on which. The question isn't "who depends on whom" (that's PageRank's job) but "who belongs with whom."

### The math: Modularity

Both algorithms optimize a metric called **modularity** (Q). Modularity measures the difference between actual intra-community edges and what you'd expect by random chance.

```
Q = (1/2m) × Σ [ A_ij - (k_i × k_j)/(2m) ] × δ(c_i, c_j)
              i,j

where:
  m = total number of edges
  A_ij = 1 if edge exists between i and j, 0 otherwise
  k_i = degree of node i (number of edges)
  k_j = degree of node j
  δ(c_i, c_j) = 1 if i and j are in the same community, 0 otherwise
```

**What each part means:**

- **`A_ij`**: Does an actual edge exist between file i and file j? (1 = yes, 0 = no)
- **`(k_i × k_j) / (2m)`**: If edges were distributed randomly, what's the probability of an edge between i and j? Files with many connections are more likely to connect by chance.
- **`A_ij - (k_i × k_j)/(2m)`**: The "surprise factor." Positive if there's an edge where you wouldn't expect one. Negative if there's no edge where you'd expect one.
- **`δ(c_i, c_j)`**: Only count pairs in the same community.

So modularity = sum of "surprising connections" within communities. High Q means communities have more internal edges than random chance would predict. That's what we want.

**Q ranges from -0.5 to 1.0.** Real-world values of 0.3 to 0.7 indicate meaningful community structure.

### The Louvain algorithm

The Louvain algorithm maximizes Q using a two-phase greedy approach:

**Phase 1: Local moves**
1. Start with each node in its own community (N communities)
2. For each node, compute the modularity gain of moving it to each neighbor's community
3. Move the node to the community that gives the biggest gain (if positive)
4. Repeat until no node wants to move

**The modularity gain formula:**

```
ΔQ = [ (Σ_in + k_i,in) / (2m) - ((Σ_tot + k_i) / (2m))² ]
   - [ (Σ_in / (2m)) - (Σ_tot / (2m))² - (k_i / (2m))² ]

where:
  Σ_in  = sum of edge weights inside the target community
  Σ_tot = sum of all edge weights of nodes in the target community
  k_i   = degree of node i
  k_i,in = sum of edges from node i to nodes in the target community
```

You don't need to memorize this. The key insight: it's cheap to compute (looks only at the node's neighbors), which is why Louvain is fast.

**Phase 2: Aggregation**
1. Collapse each community into a single super-node
2. Sum the edges between communities to create a smaller graph
3. Go back to Phase 1 on the smaller graph

This repeats until Q stops improving. Each round of aggregation discovers larger-scale communities. It naturally produces a hierarchy: first small clusters, then clusters-of-clusters.

**Time complexity:** Nearly O(N) in practice (each node is moved a small constant number of times). This makes it suitable for large codebases.

**Why `seed=42`?** Both Leiden and Louvain are non-deterministic; the order you process nodes affects the result. Fixing the random seed makes results reproducible across runs. 42 is a conventional choice (from The Hitchhiker's Guide).

### How Repowise uses communities

1. **Architecture diagram**: Communities are listed in the generated architecture overview template, showing the LLM which files form natural subsystems so it can describe the high-level structure.
2. **Frontend graph visualization**: The graph UI has a "color by community" mode. Each community gets a distinct color, making clusters visually obvious.
3. **File page context**: Each file's community_id is included in the LLM prompt template when generating file documentation, helping the LLM explain which subsystem a file belongs to.
4. **Path finder diagnostics**: When no shortest path exists between two files, the system checks if they're in the same community. If they're in different communities, it suggests "bridge nodes", files that have connections to both communities.

---

## 5. Shortest Path (BFS)

### What question does it answer?

**"How does file A depend on file B, through which intermediate files?"**

### The intuition

Given two files, trace the chain of imports connecting them. Like asking "how do I get from this API endpoint to that database model?". The answer is a chain: `endpoint.py → service.py → repository.py → model.py`.

### The math

Repowise uses `nx.shortest_path()` which runs **Breadth-First Search (BFS)** on unweighted graphs:

1. Start at the source node. Mark it as visited. Distance = 0.
2. Visit all its neighbors. Mark them. Distance = 1.
3. Visit all _their_ unvisited neighbors. Distance = 2.
4. Continue until you reach the target or exhaust the graph.

BFS guarantees the first path found is the shortest (fewest hops). Time complexity: O(N + E).

### When no path exists: Visual context fallback

If no directed path exists from A to B, Repowise doesn't just say "not found." It computes diagnostic context:

1. **Reverse path check**: Maybe B → A exists (the dependency flows the other way).
2. **Nearest common ancestors**: Convert to undirected, find nodes reachable from both A and B, pick the closest ones. These are files that both A and B relate to even though they don't directly connect.
3. **Shared neighbors**: Files that are directly connected to both A and B.
4. **Community analysis**: Are A and B in the same community? If not, suggest bridge nodes (high-PageRank files connected to both communities).

This is a practical design choice: rather than a binary "connected or not," the system gives you the relationships that do exist.

---

## 6. Ego Graph (N-hop Neighborhood)

### What question does it answer?

**"What is the local context around this file?"**

### The intuition

When you're exploring a file, you want to see its neighborhood: what it imports, what imports it, and maybe one more level out. The ego graph gives you a focused subgraph centered on one file.

### The math

Uses `nx.ego_graph(graph, node, radius=hops, undirected=True)`:

1. Start at the center node
2. Find all nodes within `hops` steps in either direction (ignoring edge direction; both importers and importees count)
3. Return the subgraph induced by those nodes

With hops=2 (default), you see:
- The center file
- Everything it imports + everything that imports it (1-hop)
- Everything those files import or are imported by (2-hop)

This is BFS with a depth limit, time complexity O(branching_factor^hops).

---

## 7. Single-Source Shortest Path Length (BFS with cutoff)

### What question does it answer?

**"What is reachable from this entry point, and how far away is each file?"**

### Used in: Entry-point architecture view

```python
paths = nx.single_source_shortest_path_length(graph, ep.node_id, cutoff=3)
```

Starting from each entry point (e.g., `main.py`, `app.py`), this computes the distance to every reachable file within 3 hops. The union of all reachable files forms the "architecture view", the parts of the codebase that are actually exercised from entry points.

Files NOT reachable from any entry point within 3 hops are candidates for dead code or library code that's only indirectly used.

This is standard BFS, truncated at depth 3.

---

## 8. In-Degree Analysis (Dead Code Detection)

### What question does it answer?

**"Is this file used by anything?"**

### The intuition

The simplest graph metric: count the number of incoming edges. If no file imports this file (in_degree = 0), it might be dead code.

### The math

```
in_degree(v) = |{ u : edge(u, v) exists }|
```

Just count the edges pointing into each node. O(1) per node lookup. `co_changes` and `documents` edges do not count: a file linked only from a README is still unreachable.

### Why it's not that simple

In-degree = 0 doesn't always mean dead code. Repowise applies several filters:

- **Entry points** (`main.py`, `app.py`, `index.ts`): Nothing imports them, but they're the starting points. Not dead.
- **Test files**: Tests import production code, not the other way around. Low in-degree is expected.
- **Config files** (`__init__.py`, `setup.py`, `next.config.js`): Loaded by frameworks, not via import statements.
- **Non-code files** (JSON, YAML, Markdown): No import semantics at all.
- **Framework patterns** (`*Handler`, `*Plugin`, `*Middleware`): Loaded dynamically, not via imports.

After filtering, an unreachable file starts at a confidence of 0.6, the most a whole file can have. Anything that speaks against it (its name or path written in another file, a folder where nothing is reached, a mark something may look for, a language we resolve weakly) lowers it to 0.4: it is less certain, for review, and leaves the default list. The date of the last commit is shown as a fact and does not move the score.

---

## How the Algorithms Connect

These algorithms aren't isolated; they feed into each other to create a complete picture:

```
                          Import Graph
                              │
           ┌──────────────────┼──────────────────┐
           │                  │                  │
       PageRank          Betweenness            SCCs
     "How important?"   "How bridge-like?"   "Any cycles?"
           │                  │                  │
           └──────┬───────────┘                  │
                  │                              │
          Significant File                  Repo report and
          Selection (Level 2)               Break Cycle plans
                  │
                  ▼
           Doc Generation
           (priority order)


      Community Detection
      "What clusters exist?"
              │
     ┌────────┼────────┐
     │        │        │
  Arch     Frontend   Path Finder
  Diagram  Coloring   Bridge Suggestions


       In-Degree
       "Is anything importing this?"
              │
        Dead Code Detection
        (filtered by entry points, tests, configs)


       Shortest Path / Ego / BFS
       "How are specific files connected?"
              │
        API Endpoints + Frontend Graph Views
```

### Why these specific algorithms?

| Algorithm | Alternative considered | Why this one wins |
|-----------|----------------------|-------------------|
| PageRank | Simple import count | Captures transitive importance, not just direct |
| Betweenness | Closeness centrality | Betweenness directly identifies bottlenecks; closeness measures average distance which is less actionable |
| Tarjan's SCC | Brute-force cycle detection | O(N+E) vs O(N³). For large codebases, brute-force is impractical |
| Leiden, Louvain fallback | Spectral clustering, Girvan-Newman | Both are nearly O(N) and handle large graphs; Leiden also guarantees connected communities. Girvan-Newman is O(N²E), too slow. Spectral requires matrix decomposition, overkill for this use case |
| BFS shortest path | Dijkstra | Edges are unweighted (an import is an import). BFS is optimal for unweighted graphs and simpler than Dijkstra |

---

## Complexity Summary

| Algorithm | Time Complexity | Space | Repowise Optimization |
|-----------|----------------|-------|-----------------------|
| PageRank | O(E × iterations) ≈ O(E × 50) | O(N) | Converge fallback to uniform |
| Betweenness | O(N × E) | O(N + E) | Sample k=500 for repos > 30k nodes |
| SCCs (Tarjan) | O(N + E) | O(N) | None needed, already linear |
| Leiden / Louvain | ~O(N) empirically | O(N + E) | Seed=42 for determinism; second pass splits communities over 30% of files |
| BFS shortest path | O(N + E) | O(N) | Cutoff=3 for entry-point views |
| In-degree | O(1) per node | O(1) | None needed |

For a 10,000-file repo with 40,000 edges, all metrics compute in under 5 seconds. For a 100,000-file repo, the sampling optimizations keep betweenness under 30 seconds while the rest stay fast.
