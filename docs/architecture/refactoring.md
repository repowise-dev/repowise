# Refactoring intelligence: internals

User guide: [docs/layers/REFACTORING.md](../layers/REFACTORING.md). This page is for
contributors. Code lives in `packages/core/src/repowise/core/analysis/health/refactoring/`.

## Detectors

Each detector is one module registered with `@register` in `registry.py`; adding a
type is a new file plus that decorator. `detect_refactorings` runs every enabled
detector per file, isolates failures (a crashing detector yields no suggestion for
that file) and applies the `min_confidence` floor. Detectors run inside the health
pass (`HealthAnalyzer` in `analysis/health/engine.py`) on data already computed.

| Module | Method |
|--------|--------|
| `extract_class.py` | LCOM4 union-find components as candidate classes; god-class shape confirmed with WMC and TCC (Lanza-Marinescu). |
| `extract_method.py` | Intra-procedural dataflow (CFG, def/use, reaching definitions, liveness) over functions already flagged `large_method`, `brain_method` or `complex_method`. Spans must be single-exit and statement-bounded; the behavior-preservation gate suppresses what it cannot prove. |
| `extract_helper.py` | Rabin-Karp clone pairs, clustered transitively; the helper site is the community centroid of the involved files. |
| `move_method.py` | Jaccard distance between a method's entity set and each class; fires only when a foreign class is clearly nearer and draws more of its calls. |
| `break_cycle.py` | Import-graph SCCs (one repo-wide index per pass); the lightest single import where one opens the cycle, else a greedy minimum feedback arc set. |
| `split_file.py` | Community detection (Leiden via the shared graph helpers) over a weighted intra-file symbol graph of calls, shared helpers, shared imports and co-change; emitted only above a modularity gate. |
| `performance_fix.py` | Wraps causal performance opportunities that have a supported shared intervention. |

The methods follow published work: Fokaefs-Tsantalis class splitting, Bavota
feature-envy distance, MFAS for cycles, Newman modularity for decomposition.

### Extract Class rules

- A class that extends another class is never split: its methods may use
  inherited members (a controller's `ModelState`, a web component's
  `this.template`) that the cohesion graph cannot see. Java, Apex, TypeScript,
  JavaScript, C# and Kotlin read the heritage clause. C# tells a base class from
  an interface by the `I` prefix convention.
- A class nested in another, a class another class in the repository extends, and
  a class under 200 lines are left alone too.
- A plan keeps the largest group in place and moves each other group of at least
  three methods and 30 lines. A group does not move when it calls a member the
  class does not declare, or holds a bound method: an override or overridable
  method, a `synchronized` one, a protocol method (`__len__`, `toString`, a
  property accessor), one that names a static field of the class or passes
  `this` on, or one a framework finds by an annotation, attribute or decorator
  (a route, a transaction boundary).
- A god class whose methods all share a few injected dependencies is split by
  responsibility. A group moves when it owns two or more fields, shares only
  fields fixed at construction (`final`, `readonly`, `val`) and calls nothing
  that stays.

### Move Method rules

- A target is proposed only when the method is handed an instance of it as a
  parameter, and that parameter becomes the instance after the move.
- The method may call nothing of its own class or its ancestors, name none of its
  static fields and not pass `this` on.
- A nullable, `ref`/`out`, variadic, union-typed or untyped parameter (plain
  Python or JavaScript) never qualifies.
- A class reached through a static call or a lookup, or a utility class named
  `Util` or `Helper` anywhere in its name, is never a target.

### Split File rules

A split is suggested only when the groups are clearly separable. Python and
TypeScript splits usually need a re-export shim, flagged as `shim_required`.

### What is held back

- Plans on Java, C#, C and C++ files are served as a preview: listed and counted
  like any other, each with the measurement behind it (`preview` on a REST row,
  `_meta.preview` on `get_health`, a dim line in the CLI list).
- A gated language is left out unless the caller passes `include_unverified`, and
  counted in `gated`. Plans on test files are held back on every plan surface and
  counted in `gated` under `test`.
- A plan led by Move Method or Extract Class stays in the full list but is kept
  out of Fix first and the default scope until that kind passes a per-language
  review.
- Extract Helper plans are on no list, count or Fix first item until the detector
  is rebuilt (`extract_helper` in `finding_registry.py`). They are still stored, and
  one asked for by id says to confirm it first. Duplication still counts in the scores.
- A suggested helper or file name is `null` when nothing in the code anchors one,
  and a Split File or Extract Class plan with an unnamed group is held as
  `needs_design`. Code only moves within a language family.

## Extract Method gates

`extract_method.py` offers a span only when it can show the extraction keeps
behavior. Spans it cannot prove are dropped, so it under-reports by design.

- Behavior preservation: every returned value is written on every path, no
  state is carried across loop iterations, no local a closure shares crosses
  the span's edge, and there is no write to a `global` name without its
  declaration. A staged plan also leaves out a stage whose inputs or outputs
  depend on a `switch` or `match` arm's write.
- Error handling: a span or stage never changes which handler catches an error
  or what it sees. It is not offered when it would split a `try` from its
  handlers, write a value a handler or `finally` reads, or move a Go `defer`.
- Control flow: a span holding a `return`, `throw`, `break`, `continue`,
  `goto` or the label a `goto` lands on is not offered, since a helper cannot
  leave its caller's function or loop, or jump into or out of itself.
- Parameters: a value the span reads that is set before it is a parameter.
  That includes the variable of a loop the span sits in, also when the loop
  is labelled or inside a C# `using` or `lock` or a Java `synchronized` block.
- Returns: a value the span writes is returned whenever any path can carry it
  to a later read, including past a later write in an `else` arm or a `try`
  body that may raise first.
- Refusals: spans too small to matter and spans that would carry the original
  finding into the helper are skipped. A component whose branching is mostly
  in its markup gets no extraction, and neither does a function that only
  fills one value field by field behind independent guards (summary rows,
  query parameters, optional settings), since splitting it simplifies neither
  half. The finding records why in `details.extract_method_refused`.
- Size: a span must remove at least two decision points, hold at least 8 code
  lines, cover at most 60% of the function's lines, and not start on the
  docstring. When the best span misses one of these, only a span that does not
  overlap it is offered, never a slightly smaller copy of it. Estimated gain
  never exceeds the share of decision points removed.
- Async: a span that awaits (Python `await`, `async with`, `async for`;
  TypeScript and JavaScript `await`, `for await`; C# `await`, `await foreach`,
  `await using`; Rust `.await`; C++ `co_await`) carries `needs_async: true`:
  the helper is async and its call is awaited. Where no header is written out
  (C#), a note names the form: `async Task`, or `async Task<T>` when the helper
  returns a value, and the call keeps `.ConfigureAwait(false)` when every await
  in the span has it. An await inside a nested function, closure, C# anonymous
  delegate or Rust `async` block does not count. When the function holding the
  span is not declared async (a C++ coroutine), the step is a judgment call
  with reason `async_helper_unexpressible`.
- Receivers: the plan says under `new_symbol` whether the helper must be a
  method on the same object (the span uses `self`, `this` or a Go receiver)
  and which of the object's fields the span assigns directly. A span that uses
  `this` outside a class, or writes fields of a Go value receiver, is a
  judgment call (`receiver_unbound`, `receiver_copy_written`).
- Signatures: the plan writes out the new helper's header and the line that
  replaces the span, in the file's language, with parameter types where the
  code declares them. In TypeScript, an optional parameter is written
  `T | undefined`, and a type an earlier guard narrows (`if (!x) return;`) is
  written narrowed, or a note asks for the narrowed type. A helper lifted
  from a generic Java method repeats the method's type parameters
  (`<T extends Method>`) when its lines or types name one. Plan detail shows
  both with a copy button. Where the code names no type, the text reads
  `<type>`.
- Staged plans: a Python, TypeScript or JavaScript function too complex for one
  helper can get several helpers the function calls in order, each small
  enough to leave the finding behind. Plan detail lists them as steps, with a
  shared parameter object when many values pass between them, and the plan's
  estimated gain is the whole drop in the function's complexity. The plan's
  own span, header and call are its first stage. When the work sits inside one
  loop or `if`, the stages are cut from its body and the function keeps the
  loop and calls them each time round. A stage running across several
  labelled sections is named after them. When a function moves between a
  single helper and a staged plan, or its stages change, the plan gets a new
  id.
- Anchors: every step, and every stage of a staged plan, shows the exact first
  and last lines of its span, so an agent finds it by its text after earlier
  stages have moved its lines; the line numbers are only a hint. The plan asks
  for each stage as a direct edit to the file, one at a time, never a script
  that rewrites it. A staged plan whose stages cannot all be pinned down that
  way falls back to a single helper, and a function with neither gets no plan.
- Batches: a staged plan with more than five stages comes in batches of at
  most five. Each batch names the tests to run before the next one, and a
  batch whose tests fail stops the plan there. The code runs after every
  batch, so a failure points at the stages just applied.
- Unfinished work: a plan that would still leave the function, or one of its
  new helpers, above the break-up bar says so, for example "leaves
  build_from_json at CCN 83, still above the break-up bar; more stages
  needed". The plan and its file's opportunity rank after the work that
  finishes the job. The mark is set when the repository is indexed, so a plan
  ranked live is not marked.

- Java exceptions: the helper's header repeats the host's `throws` types and
  adds the checked ones a `try` around the lines catches, since the lines may
  throw them. A note says which were added, and to leave out what the lines do
  not throw.
- Language refusals: a TypeScript span is not offered when the helper would
  lose a narrowing the span relies on (`if (!tc.result) continue;` before
  `tc.result.id`), or would assign an outer name without taking or returning
  it. The finding records `narrowing_lost` or `outer_declaration` in
  `details.extract_method_stage_refused`. A Rust span is not offered when its
  helper would take both a value and a local holding a mutable borrow into it
  (`files` built from `&mut theme.index`), recorded as `borrow_conflict`. A
  Rust helper takes the names a format string captures (`"{name}"`) and the
  outer name a shadowing `let` reads in its own initializer. A C# span is not
  offered when it uses a `ref` or `out` name without returning it
  (`by_ref_lost`), when it awaits and its helper would take or return a
  `Span<T>` or `ReadOnlySpan<T>` (`async_stack_only`), when its helper would
  take or return a local whose initializer shows an anonymous type (`new { }`,
  or a query or LINQ call over one; the result of another method is not read)
  (`anonymous_type`), or when it uses a local function declared outside it
  that it does not take as a `Func` or `Action` parameter (`local_function`).
  That parameter is not checked for `Span<T>` types, which need C# 13. A C or C++ span is not
  offered when it takes `sizeof` of a local array the helper would receive as
  a parameter, where the array is only a pointer (`array_decays`). A Java span
  is not offered when its helper would take or return a name a pattern
  declares (`o instanceof String s`), since elsewhere in the method the same
  name can be a field (`pattern_variable`).
- COBOL (`extract_paragraph.py`): the span moves into a new paragraph that the
  host `PERFORM`s, with no parameters or returns, since paragraphs share
  WORKING-STORAGE. A span is whole statements at one nesting level with their
  `END-` terminators, holds no period inside a scope (nor any period when the
  paragraph has a `NEXT SENTENCE`), and has no `GO TO`, `ALTER`, `EXIT`,
  `GOBACK`, `STOP RUN`, `NEXT SENTENCE`, `COPY`, statement the parser cannot
  see into, or `EXEC CICS RETURN`, `XCTL` or `ABEND`. The new paragraph goes
  in the host's section, after a procedure control can never run off: one
  whose last sentence is an unconditional `GOBACK`, `STOP RUN`, `GO TO` or
  `EXEC CICS RETURN` or `XCTL` without `RESP`, or one no fall-through chain,
  jump, `HANDLE` or `WHENEVER` label or `COPY` reaches and no `PERFORM ...
  THRU` range runs past. It never goes between a paragraph or section `X` and
  its `X-EXIT` paragraph, or a later exit paragraph `X` jumps to, since a
  `PERFORM X THRU` that exit would run it. The program's opening statements
  count when they end in such a transfer. A program with `DECLARATIVES`,
  `ENTRY` or `REPLACE`, or with no such place, gets no plan
  (`no_safe_placement`). Text a procedure `COPY` brings in is not read, beyond
  treating the header after it as an entry point. A paragraph whose decisions
  only set fields (a screen's attributes, messages or input copies, where each
  `IF` or `WHEN` guards a `MOVE`, `SET`, `INITIALIZE`, `STRING`, a `NUMVAL`
  conversion or a `PERFORM` of such a paragraph) is refused as
  `declarative_flat`, and so is a span that is one of three or more
  near-identical blocks (`repeated_blocks`). Plans are `medium` confidence, since copybook text is
  not read.
- Payoff: a plan the index stops detecting is resolved, with a `payoff`
  outcome. `applied` (Extract Method only) means the target lost at least half
  the predicted complexity and a function the size of the extracted span
  appeared beside it.

## Break Cycle imports

Cycles are found over runtime imports only. An import under
`if TYPE_CHECKING:` or a TypeScript `import type` / `typeof import()` is
type-only, and an import inside a function body is deferred (it runs on first
call, the usual way to break a cycle on purpose). Neither closes a cycle. Only
a plain `TYPE_CHECKING` or `module.TYPE_CHECKING` condition counts; a negated
or aliased flag is read as a runtime import.

Where one import opens the cycle, the plan names the one that brings in the
fewest names (`names`, up to three, else `name_count`) and lists up to three others as light
under `equal_cuts`, on the plan's detail only. A whole-module import (`import pkg.config`, `import * as api`) comes last. A
cycle that stays inside one folder, or a folder and its sub-folder, carries
`inside_folder` and low confidence: the plan is optional.

## Test commands

A plan's test command runs from the owner of the tests it names:

| Language | Command |
|----------|---------|
| JavaScript, TypeScript | From the package whose `package.json` declares its `test` script (`npm --prefix ui-tui test -- src/a.test.ts`). A test no package can run gets no command. |
| Go | `go test ./internal/cart` |
| Rust | `cargo test -p parser` |
| Java, Kotlin | `./mvnw -pl core -am test` or `./gradlew :app:test` |
| Ruby | `bundle exec rspec` or `bundle exec rake test` |
| C# | `dotnet test` on the test project that holds it (`dotnet test tests/Shop.Tests/Shop.Tests.csproj`), narrowed with `--filter` to the named tests, or on the repository's solution when no single test project does. With neither, no command. |

A test whose build file or runner the repository does not have gets no
command.

## Plan shape

`RefactoringSuggestion` in `models.py` is the source of truth for every field
(`plan`, `evidence`, `impact_delta`, `effort_bucket`, `blast_radius`, `confidence`,
`source_biomarker`, `validation`). Text is rendered only at the surfaces.
`impact_delta` credits the share of the source finding the plan removes; for
Extract Method that is `ccn_removed / ccn`, `slice_nloc / nloc`, or the larger of
the two for `brain_method`, capped at 1. Extract Method's `helper_naming.py` gives
a helper the placeholder `extracted_helper` (`extractedHelper` in camelCase
languages, `ExtractedHelper` in C#), numbered when the name is taken in
scope, and the plan asks the agent applying it to rename it.

Plan ids come from `identity.py`: a `refac<version>_` prefix over a per-type stable
kernel. Bumping the version re-mints ids; a held id from an older version reports
`stale_model`.

## Ranking

`recommendations.py` owns four components and one score:

```
priority = benefit * (1 + leverage) / (1 + cost + risk)
```

Benefit multiplies, so a plan with no evidence of gain scores zero. Leverage is
weighted health deficit, dependents and entry reach. Blast radius feeds cost and
risk, never benefit. Graph-native and performance plans take benefit from their own
evidence.

## Opportunities

`opportunity.py` composes a file's plans into one opportunity at index time; the
finalizer writes `refactoring_opportunities` and a `refactoring_summaries` row in the
same transaction that reconciles plans. `performance_fix` is excluded (the
performance layer owns those). Plans whose source finding the finding registry
withholds are left out of steps and evidence but stay addressable by id.

Plan rank and validation are worked out once per index, so plan lists and single
plans are served from SQL however many plans a repository has. An index written by
an older version keeps working, at the old speed, until its next update.

Serving (filters, views, scope, paging) lives in `serving.py`; the server reads it
through `services/refactoring_health.py`, which MCP `get_health` and the REST routes
share, so the two surfaces cannot disagree. Scope `fix_first` takes its eligibility
from the Fix-first builder itself.

## Counting

Every plan is counted once: the rollup's `plans_total` is the steps as indexed,
plus `evidence_total`, plus `unattached_plans_total` (plans in no opportunity,
such as a file whose only plan is a cycle). Plans the finding registry holds back
(Extract Helper) are stored but left out when the index composes the opportunities and
writes these counts. An older index shows its old `plans_total` and
`unattached_plans_total` until its next update with a change to index, and a stored
opportunity is not filtered again when it is read. The opportunity and step totals served beside it (`served_refactoring_rollup`) count the open rows the lists
hold, so held-back and triaged files are not in them. The plan list's `structural_total`
leaves Break Cycle out, matching the opportunities; `by_type` still counts it.

## REST routes (local server)

```text
GET  /api/repos/{repo_id}/refactoring/opportunities          ?view= &scope= &file_path= &limit=
GET  /api/repos/{repo_id}/refactoring/opportunities/{opportunity_id}
GET  /api/repos/{repo_id}/refactoring/summary
GET  /api/repos/{repo_id}/refactoring/targets                ?refactoring_type= &min_confidence=
GET  /api/repos/{repo_id}/refactoring/{suggestion_id}
POST /api/repos/{repo_id}/refactoring/{suggestion_id}/generate-code
GET  /api/repos/{repo_id}/refactoring/settings
PUT  /api/repos/{repo_id}/refactoring/settings
```

## Code generation

`llm/enrich.py` gathers source spans, builds the prompt, calls the provider, runs the
per-type self-check and caches results under the repo's `.repowise` directory by a
hash of plan, source and model. `llm_enrichment_enabled` treats an unset
`refactoring.llm.enabled` as off. The REST endpoint and MCP tool resolve the
provider with `get_chat_provider_instance` (`server/provider_config.py`), the
resolver chat uses; the CLI uses `resolve_provider`, as page generation does. The
MCP tool (`tool_refactoring.py`) is registered `default=False`.
