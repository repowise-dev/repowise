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

Some shapes stay quiet on purpose, such as repeated `+=` in JavaScript or a
schema statement in a loop
([detector edge cases](../architecture/code-health.md#detector-edge-cases)).

#### Across functions

The loop and the I/O call do not have to be in the same function. Repowise
follows the resolved call graph up to three hops and attaches the
caller-to-sink path. Per-function linters cannot see that case. In Python, a
comprehension or generator expression consumed where it is written counts as a
loop for `io_in_loop`. A step that does not run on each turn is not followed: a
Python function without parameters behind `functools` `cache` or `lru_cache`, and
a TypeScript or JavaScript closure bound to a user event (`b.onclick = ...`,
`addEventListener("click", ...)`).

A loop that already walks its rows in batches (`batched(rows, 500)`,
`rows.chunks(500)`) stays listed as expected work, and its finding reads "once
per batch", not N+1. A loop inside the batch with one call per row is still N+1.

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

### The default queue

The default queue holds production causes that have a fix and whose cost the
code or a run shows. The ones with the clearest cost come first, and loops that
run on every request rank above the rest. What is left out is counted by reason,
never hidden:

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

To see them, widen the filter ([Where it shows up](#where-it-shows-up)). A cause
can also lead [Fix first](CODE_HEALTH.md#fix-first) when its fix is safe and the
code shows that the cost grows with the data.

### How measured evidence creates and orders work

Stored [runtime evidence](RUNTIME_EVIDENCE.md) from an entry point, a load test
or production changes the queue:

- A function a run measured as costly becomes a "Speed up `<function>`" item,
  shown with its [measured row](RUNTIME_EVIDENCE.md#a-measured-row).
- With a next step, it leads Fix first, ahead of every static item.
- A static cause that a run confirms or measures moves up, and stays in the queue
  even when its code looks rarely run.

Unit tests and benchmarks never create or keep work. The full rules are in
[Measured evidence in the performance queue](../architecture/runtime-evidence.md#measured-evidence-in-the-performance-queue).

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
