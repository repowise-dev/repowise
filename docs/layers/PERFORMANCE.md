# Performance

This page shows how to find and fix code structure that wastes work: a
database call inside a loop, a blocking call in async code, a string rebuilt on
every iteration. The layer reads the parse tree and the call graph. It does not
run your code, so a finding means "this shape is slow when the data grows", not
"this was slow in production". Add [runtime evidence](RUNTIME_EVIDENCE.md) for
what a real run measured.

It is high precision and low recall: it skips a case instead of guessing.
Performance risk is one of the three signals in [Code Health](CODE_HEALTH.md).

## Quick start

Nothing to turn on: `repowise init` and `repowise update` run the detectors.

```bash
repowise health          # performance work appears inside Fix first
```

```python
get_health(include=["performance"], only=["performance_summary"])
get_health(include=["performance"], only=["performance_measured"])
get_health(opportunity_id="perf...")
```

In the dashboard, open **Production**.

## Reading the results

### What it finds

| Kind | Examples |
|---|---|
| I/O per loop iteration (N+1) | `io_in_loop`, `nested_loop_with_io`, `lazy_load_in_loop` (Django and sync SQLAlchemy) |
| Concurrency | `serial_await_in_loop`, `blocking_sync_in_async`, `hot_path_sync_io`, `blocking_io_under_lock`, `lock_in_loop`, `goroutine_in_unbounded_loop` |
| Repeated setup | `resource_construction_in_loop`, `regex_compile_in_loop`, `json_parse_in_loop`, `defer_in_loop` |
| Quadratic or wasteful data work | `string_concat_in_loop`, `nested_loop_quadratic`, `membership_test_against_list_in_loop`, `list_insert_zero_in_loop`, `array_spread_in_reduce`, `pd_concat_in_loop`, `pandas_iterrows_in_loop` |
| Over-fetch | `unbounded_read_reduced_in_memory`, `sql_cartesian_join` |

That is 22 performance detectors, `sql_cartesian_join` included
([what moves which score](CODE_HEALTH.md#what-moves-the-score)). They score the
performance pillar and never the defect score. Six of them are listed there at
zero weight (`io_in_loop`, `nested_loop_with_io`, `lock_in_loop`,
`string_concat_in_loop`, `membership_test_against_list_in_loop` and
`list_insert_zero_in_loop`), because a static read cannot tell a cold path from
a hot one, so most of their findings are not worth acting on alone.

A few shapes are deliberately quiet:

- A loop that appends to one string several times is one `string_concat_in_loop`
  finding that lists every append line. TypeScript and JavaScript never get this
  finding, because JavaScript engines make repeated `+=` linear.
- A TypeScript or JavaScript `includes` check against a short `const` table of
  literals is not flagged.
- A Python schema statement (`CREATE`, `ALTER`, `PRAGMA`) in a loop runs a fixed
  number of times and is not an N+1.
- An awaited call that an ESLint `no-await-in-loop` suppression covers is not
  reported.

#### Across functions

The loop and the I/O call do not have to be in the same function. Repowise
follows the resolved call graph up to three hops and attaches the
caller-to-sink path. Per-function linters cannot see that case. In Python, a
comprehension or generator expression consumed where it is written counts as a
loop for `io_in_loop`.

An I/O call is recognised by the library its receiver was imported from. In
Java, any call on a Spring Data repository or a MyBatis mapper inside a `for`
loop counts as a database call, whatever the method is named.

#### Languages

Performance analysis covers Python, TypeScript/JavaScript (including Vue and
Svelte scripts), Java, Go, C# (including Razor), Rust, Kotlin, Scala, Ruby, C++,
Dart, Pascal and Apex. A language without support emits no performance findings.

### From findings to a plan

Several findings often share one cause. Repowise groups them into an
**opportunity**: one place you would edit, such as the function that holds the
loop, a helper every caller goes through, or the module body for top-level code.

Each opportunity gets one state:

| State | Meaning |
|---|---|
| `plan_ready` | A fix strategy whose transformation is proven safe |
| `advisory` | A strategy with a prerequisite Repowise cannot prove, such as bounded concurrency before parallelizing awaits against a database |
| `investigate` | No supported strategy, or a measured hotspot whose run no rule names a fix for. A person has to decide |
| `expected` | The repetition is real and nothing should change (such as deleting N files). Reasons include `gated_off` (switched off by a constant flag), `cold_path` (runs once per deploy, boot or incident), `bounded_loop` and `small_table` |

An opportunity whose marker has no fix strategy at all (such as
`hot_path_sync_io` or `list_insert_zero_in_loop`) is an **observation**. It
stays on the Production page as `investigate` but no queue counts it.

A plan lists its edits, one step per call site and loop, each naming the call it
repeats and the kind of I/O it does (database, network, file system or
subprocess). It also lists tests to run, found from coverage, the call graph and
the import graph. An opportunity with a supported shared fix links to a
`performance_fix` plan in [REFACTORING.md](REFACTORING.md).

Each loop also says what it walks (query rows, a caller's collection, a
registry, a fixed set, a directory listing or a stream) and whether it grows
with the data or is bounded. A loop whose size the code does not show stays
unknown and is never treated as bounded. A loop that stops at the first answer,
or feeds each result into the next call, gets no batch advice
(`loop_not_batchable`).

### The default queue

The default queue holds production opportunities in the `plan_ready` and
`advisory` states whose cost the code shows (`cost_proof = proven`) or a run
measured. They are ranked by cost first, then state. A loop whose size neither
the code nor a run shows is `cost_proof = unproven` and shows only with the
`proof=unproven` filter.

`static_cost` is the code's part alone: `grows_with_data`, `grows_by_shape`,
`per_call_reached`, `per_call_unreached`, `bounded` or `size_unknown`. The
dashboard shows it as the Loop size facet, and the REST list filters by it with
`static_cost=<value>`.

Each opportunity also says what runs its loop (`execution_role`: request, event
consumer, scheduled job, startup, CLI, UI, tooling, test or unknown), and loops
run per request rank above the rest. Roles are read for Python and
TypeScript/JavaScript, other languages show `unknown`. The `role` filter takes
any one role, or `all`.

Everything else is counted by reason, not hidden:

| Reason | Left out because |
|---|---|
| `test` | The code is test code |
| `tooling` | The code is build, migration or developer tooling |
| `unknown` | Repowise cannot tell whether the code ships |
| `expected` | The repetition is intended |
| `gated_off` | The function is switched off by a constant flag. See [dormant functions](CODE_HEALTH.md#fix-first) |
| `cold_path` | The function is named for a migration, startup, shutdown or crash recovery, so it runs rarely |
| `no_strategy` | The state is `investigate`: a fact the fix needs is not proven, or a run measured the function and no rule names what to change |
| `cold_role` | Only startup, a CLI command, tooling, tests or client UI code run the loop, so no server pays it per request |
| `background_unproven` | A scheduled job runs the loop and nothing shows it grows with the data. Listed under `proof=background_unproven` |

To see them, widen the filter (below).

Performance work also appears in [Fix first](CODE_HEALTH.md#fix-first). Of the
static causes, only a `plan_ready` cause whose growth comes from a loop (facet
`growth_source = loop`) can lead it. Every other cause stays on the Production
page and is counted in Fix first as `unconfirmed_cost`.

### How measured evidence creates and orders work

Stored [runtime evidence](RUNTIME_EVIDENCE.md) from an entry point, load test or
production run changes the work in five ways. Unit-test runs and benchmark
profiles never create or keep work.

1. **A measured function becomes work.** A function a run measured above the
   lead bar (`evidence.lead_min_share`, `evidence.lead_min_lower_bound`,
   `evidence.lead_min_runs`) becomes a "Speed up `<function>`" item carrying
   its [measured row](RUNTIME_EVIDENCE.md#a-measured-row): the next step, why,
   gain (its self share of the run), callers and verify command.
2. **A measured hotspot with a next step leads Fix first**, ahead of every
   static item, largest self share first. One with no next step is labelled
   `investigate` ("Look first" on the web) and is not counted in `now`.
   `evidence add` rebuilds the queue as soon as it stores a run.
3. **Evidence confirms a static cause** (`confirmed`) when its query counts grow
   with the items, a run measured its loop owner, or a production statement
   window counted its per-item statement. The `queries` facet reads `grows`
   (confirmed), `flat` (counter-evidence) or `ran` (settles nothing).
4. **Evidence keeps a measured cause in the queue**, overriding `cold_path` and
   `cold_role`.
5. **Evidence orders the queue**: confirmed first, then measured, then the rest
   in static order. Each row's `runtime_evidence` reads `confirmed`, `measured`,
   `counter_evidence`, `ran` or `not_exercised`.

The full rules are in
[Measured evidence in the performance queue](../architecture/runtime-evidence.md#measured-evidence-in-the-performance-queue).
`repowise risk` and `get_change_risk` also list the measured functions a change
edits, and `repowise evidence status --compare` says what got slower
([Runtime Evidence](RUNTIME_EVIDENCE.md#what-got-slower-and-which-commit-did-it)).

Every headline counts causes in the three scopes of the Production page: `now`
(the default queue, worth fixing now), `production` (every open production
cause) and `all`, plus `per_10k_loc`. The generated CLAUDE.md and AGENTS.md,
`get_health` `kpis`, `repowise health`, `repowise status`, the Overview card and
the Code Health page lead with `now`, and count `investigate` hotspots apart
(`0 causes worth fixing now · 3 to investigate`). The map's performance lens
colours a file by its causes in the default queue.

## Tuning

Performance detectors take the same `.repowise/health-rules.json` rules as every
other detector ([Configuration](CODE_HEALTH.md#configuration)).

### Runtime evidence

To add what a real run showed, follow [RUNTIME_EVIDENCE.md](RUNTIME_EVIDENCE.md):
`repowise evidence setup` prints what to run here, `repowise evidence add` joins
the result to the indexed functions, and `repowise evidence status` shows what
is stored and how fresh it is.

## Accuracy and limits

- Dynamic dispatch, monkeypatching and callbacks passed as values leave no call
  edge, so those cases are missed.
- Chains longer than three hops are not followed.
- ORM lazy loads are reported only where the loop's rows resolve to one model.
- JPA lazy associations read in a loop are not reported.
- A library Repowise does not model has no classified I/O calls.

## Where it shows up

| Surface | How |
|---|---|
| CLI | `repowise health` and `repowise next` list performance work inside Fix first |
| MCP | `get_health(include=["performance"])`. Open one cause with `opportunity_id` |
| Dashboard | Production page: one scope (Worth doing now, All production, Everything), causes grouped by area, each with its steps and the raw observations as evidence |

MCP filters: `performance_view` (`detail` or `summary`), `performance_context`
(`production` by default, or `tooling`, `test`, `unknown`, `all`),
`performance_boundary`, `performance_confidence`, `performance_actionability` and
`performance_sort`. Parameters are listed in
[MCP_TOOLS.md](../agent/MCP_TOOLS.md#get_health).

`performance_measured` lists, for each workload's newest run that ranks any
function, the functions ranked by self time, each with its next step or verdict,
the run's class, age and sample size, the verify command, and where the run's
time went. Benchmarks are listed apart under `benchmarks`, and production
windows under `statements` and `routes`. With no profile stored it says
`no_runtime_data` and names `repowise evidence setup`. Every field is in
[MCP_RESPONSE_FIELDS.md](../reference/MCP_RESPONSE_FIELDS.md#performance).

## See also

- [INTELLIGENCE_LAYERS.md](INTELLIGENCE_LAYERS.md): every layer at a glance.
- [architecture/code-health.md](../architecture/code-health.md#64-performance-opportunities-perf):
  sinks, gates, dialects and weights.
- [repowise-bench/perf-detection](https://github.com/repowise-dev/repowise-bench/tree/master/perf-detection):
  linter comparison and ranking quality.
- [CODE_HEALTH.md](CODE_HEALTH.md), [RUNTIME_EVIDENCE.md](RUNTIME_EVIDENCE.md),
  [REFACTORING.md](REFACTORING.md): the score, measured runs and `performance_fix` plans.
