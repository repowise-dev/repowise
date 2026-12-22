# Refactoring intelligence

Use this page to turn a health finding into a concrete fix. A health score
tells you a file is in trouble. Refactoring intelligence names the fix: split
this class into these groups, move this method to the class its calls land in,
cut this one import edge to break a cycle, lift these lines into a helper with
this signature. Each plan is structured data computed from the same graph,
class model and git history the health score uses.

Plans are built during the health pass of `repowise init` and `repowise update`.
They need no LLM key, no network and no re-parse. Turning a plan into actual code
is a separate, on-request step that does use an LLM
([Code generation](#code-generation)).

<div align="center">
<img src="../../.github/assets/health-loop.svg" alt="repowise code-health loop: markers fan into three signals, the graph and git history locate risk, and refactoring intelligence emits concrete plans an agent executes" width="100%" />
</div>

## Quick start

```bash
repowise health --refactoring-targets                  # the stored queue, in serving order
repowise health --refactoring-targets --format json
repowise health --refactoring-targets --recompute      # analyze the working tree instead of the index
repowise health --refactoring-targets --generate-code 1   # code + diff for the top plan (LLM)
repowise health --plan refac...                        # one plan as the prompt an agent applies
```

From an agent, through MCP:

```python
get_health(only=["fix_first"])                                      # refactorings ranked beside other fixes
get_health(include=["refactoring"], only=["refactoring_opportunities"], limit=6)
get_health(targets=["src/api/server.py"], include=["refactoring"])  # one file
get_health(opportunity_id="refop...")                               # one opportunity's steps
get_health(plan_id="refac...")                                      # one plan
get_health(plan_id="refac...", include=["recipe"])                  # ...as a recipe an agent applies
```

In the dashboard, the **Refactoring** page lists every type on one board, with
filters for type, confidence and effort. A plan's drawer explains its rank, shows
the tests that reach the code and the command to run them, and can export the
structured plan for an agent. The page never edits code or runs tests on its own.

### Tests and commands

A plan lists the tests closest to the change first: measured coverage, then
tests named for the file, then the call graph. When the plan changes known
functions, it quotes the nearest test functions as runnable selectors
(`tests/test_orders.py::test_total`), and its command runs only the files they
live in. In a plan with several steps, each step whose tests differ carries
its own `verify` command.

When no test reaches the change, or none reaches the changed function, the
plan has no command and asks for a characterization test first. JavaScript,
TypeScript, Go, Rust, Java, Kotlin, Ruby and C# tests get a command for the
package or project that owns them. Per-language rules:
[architecture/refactoring.md](../architecture/refactoring.md#test-commands).

### Recipes

Any plan can be read as a recipe: what must hold before the edit (tests that
pass, a characterization test to add, a decision to read), the edits in order,
the checks and expected improvement after, and what the edit must not do. The
dashboard's copy-prompt, `repowise health --plan`, plan detail with
`include=recipe` and code generation all read that same recipe, so an agent
sees one set of steps wherever it starts.

### Code generation

Code generation is off by default, only runs when you ask for it, and never
runs during indexing. Turn it on with the code-generation switch on the repo
Settings page or in an open plan, or with `refactoring.llm.enabled: true`. The
switch names the provider and model it will use. The CLI flag is itself an
explicit request and does not read that setting.

You can ask from three places:

- CLI: `repowise health --refactoring-targets --generate-code <rank-or-symbol>`.
- Dashboard: the **Generate code** action on a plan, when the server runs on your
  machine with the checkout on disk.
- MCP: `generate_refactoring_code(suggestion_id=...)`. This tool is off the default
  MCP surface. Add it with `mcp.tools: ["+generate_refactoring_code"]`.

Generation sends the plan, the real source spans and graph context to your
configured provider and returns refactored code with a unified diff. Where a
check is cheap it runs one (LCOM4 before and after for Extract Class, size and
no duplicated symbol for Split File, lower complexity for Extract Method).
Results are cached, so an unchanged plan is not paid for twice. Nothing is
applied to your files.

The CLI uses the provider configured for page generation, and the web and MCP
use the chat model. With generation disabled, the MCP tool returns the plan
with `generation.available: false` and the REST endpoint returns `403`. With no
key, MCP returns `error: "no_provider"`.

## Reading the results

### Plan types

| Type | What the plan names |
|------|---------------------|
| **Extract Class** | The groups of methods and fields that leave an incohesive or god class for classes of their own, what stays, and how the new classes are wired in. |
| **Extract Method** | A line span to lift out of a long or complex function, with the helper's parameters and return value. |
| **Extract Helper** | Every occurrence of a duplicated block and where the shared helper belongs. When one copy is already a whole function, the other sites get the call that replaces them. |
| **Move Method** | A method that works on a parameter's class more than its own, the class it belongs in, and which parameter becomes the instance. |
| **Break Cycle** | The smallest set of import edges to invert to break a runtime dependency cycle. Advisory: see below. |
| **Split File** | The files an oversized module splits into, which symbols go where, and the import edits in each dependent. |
| **Performance Fix** | One shared change for a performance problem, with the affected call sites and caller-to-sink paths. |

Not every type applies to every language. Extract Class needs classes, so Go,
C and COBOL get none, and C and COBOL have no methods for Move Method to move. Split File moves a file's top-level
symbols into new files, so it seldom applies where a file holds one type (most
Java, C# and Apex files), which routes to Extract Class instead, and never to a
COBOL program, whose paragraphs share one WORKING-STORAGE and run through
`PERFORM ... THRU`. A COBOL program gets Extract Paragraph (an Extract Method
plan) and Extract Helper.

Each detector reports nothing when a signal it needs is missing, so a gap means
"no suggestion", never a guessed one. The per-file detectors skip a file whose
code origin is vendored or generated: a copied library changes upstream, and
generated code changes in its generator's input. The same commit gives the same plans and
the same ids.

### Plans and opportunities

A **plan** is one detector's output for one target. An **opportunity** is one
file's refactoring work: the finding it leads with, and its plans as ordered
steps that are safe to apply in sequence. Surfaces list opportunities, and a
step points to its plan by `plan_id`.

| Field | What it tells you |
|-------|-------------------|
| `refactoring_type` | Which of the seven plan types this is. |
| `plan` | The concrete change: groups, span and signature, destination class, cut edges, or file split. |
| `evidence` | The measurements behind it, such as LCOM4, clone size, co-change count or modularity. |
| `confidence` | `low`, `medium` or `high`. A `high` Extract Method is mechanical enough to hand to an agent. |
| `effort_bucket` | `S`, `M`, `L` or `XL`, from the size of the target. |
| `blast_radius` | What else has to change: callers, importing files, co-change partners. Extract Method is `local`. |
| `impact_delta` | Health the plan would recover. `0` for Break Cycle, Split File and Performance Fix, which rank on their own evidence. |
| `source_biomarker` | The health finding the plan answers, such as `god_class` or `complex_method`. |

On an opportunity, each step carries `applicability`, either `mechanical` (only
extractions qualify) or `judgment`, with the facts behind the call. When an
earlier step moves a symbol to another file, the later step carries
`relocated_by`, so find the symbol again before applying it.

Plan detail also lists `risks`, one sentence each, to read before applying:
an accepted decision that governs the file, callers or importers of what the
plan moves, a target nothing reaches (delete it instead), recent commits on
the same lines, a test that asserts on the function's own source text, or a
symbol a package exports to its consumers. A governed plan's steps are
`judgment`.

A plan the index stops detecting is resolved, and its detail then carries a
`payoff` with the target's size before and after and the commit that resolved
it. Outcomes are `applied`, `file_deleted`, `superseded`, `target_changed` and
`unknown`.

Plans on Java, C#, C and C++ files are served as a preview. They are listed
and counted like any other, and each carries the measurement behind it
(`preview` on a REST row, `_meta.preview` on `get_health`, a dim line in the
CLI list). A gated language is left out unless the caller passes
`include_unverified`, and counted in `gated`. Plans on test files are held
back on every plan surface and counted in `gated` under `test`.

Break Cycle is advisory. Its plan names edges to cut, not which symbols cross
them, so an opportunity carries it as `evidence`, never as a step, and it never
reaches Fix first. Cycles are found over runtime imports only. Type-only and
deferred imports do not close a cycle
([rules](../architecture/refactoring.md#break-cycle-imports)). How the rollup
counts plans: [architecture/refactoring.md](../architecture/refactoring.md#counting).

Names are never invented. A suggested helper or file name is `null` when
nothing in the code anchors one, and a Split File or Extract Class plan with an
unnamed group is held as `needs_design`. An Extract Method helper gets the
placeholder name `extracted_helper` (`extractedHelper` or `ExtractedHelper` in
camelCase or PascalCase languages), and the plan asks you to rename it when you
apply it. A plan led by Move Method or Extract Class stays in the full list but
is kept out of Fix first and the default scope until that kind passes a
per-language review. Code only moves within a language family.

An empty list means no detector found work that clears its gates. It does not
mean the code needs no attention. Check the findings in
[CODE_HEALTH.md](CODE_HEALTH.md).

### Scope and order

By default the repository-wide list shows only what
[Fix first](CODE_HEALTH.md#fix-first) would take: opportunities in shipped code
that recover real health and name a concrete edit, outside dead code. The
response counts the rest and why they were held back. Ask for the full
inventory with `scope=all` (MCP: `refactoring_scope="all"`, dashboard: **Full
inventory**). A call that names a file, or a triaged status, gets the full
inventory automatically.

The default order (`diversified`) round-robins over the lead finding, plan type
and area so the first rows cover distinct problems. `canonical` returns the
plain rank order. Test files always rank after production files.

## Tuning

In `.repowise/config.yaml`:

```yaml
refactoring:
  enabled: true              # set false to skip the refactoring layer
  detectors:
    disabled: []             # e.g. [move_method, split_file]
  min_confidence: medium     # low | medium | high; unset keeps every plan
  llm:
    enabled: false           # code generation; set true to enable
```

Detector names are the snake-case plan types: `extract_class`, `extract_method`,
`extract_helper`, `move_method`, `break_cycle`, `split_file`, `performance_fix`.

Most plans answer a health finding, so per-path marker rules in
`.repowise/health-rules.json` also remove the plans for those findings. See
[CODE_HEALTH.md](CODE_HEALTH.md#configuration).

## Accuracy and limits

- Plans are suggestions for review. Nothing is applied automatically, and
  generated code comes back as a diff.
- Extract Method offers a span only when it can show the extraction keeps
  behavior, so it under-reports by design. A span must remove at least two
  decision points, hold at least 8 code lines and cover at most 60% of the
  function's lines. When it declines a function, the finding records why in
  `details.extract_method_refused` (or `details.extract_method_stage_refused`
  for a language-specific refusal). Full gates:
  [architecture/refactoring.md](../architecture/refactoring.md#extract-method-gates).
- An Extract Method plan writes out the new helper's header and the line that
  replaces the span, in the file's language. `<type>` marks a type for you to
  fill in. An awaiting span carries `needs_async: true`, and its helper is
  async with an awaited call. A C# plan has no written header, so a note names
  the form: `async Task` or `async Task<T>`.
- A COBOL plan (Extract Paragraph) moves the span into a new paragraph and
  replaces it with `PERFORM`, and names the procedure the new paragraph goes
  after, chosen so control never falls into it and never between a paragraph
  and its `-EXIT` paragraph. A paragraph whose decisions only set fields, such
  as a screen's attribute or message setup, gets no plan and stays out of Fix
  first.
- A step Repowise cannot express mechanically is a judgment call with a reason
  code: `async_helper_unexpressible`, `receiver_unbound` or
  `receiver_copy_written`.
- A Python, TypeScript or JavaScript function too complex for one helper can
  get a staged plan, applied one stage at a time in batches of at most five
  with tests between batches. A plan that would still leave code above the
  break-up bar says so and ranks after work that finishes the job.
- Extract Class never splits a class that extends another class: its methods
  may use inherited members (a controller's `ModelState`, a web component's
  `this.template`) that the cohesion graph cannot see. Java, Apex, TypeScript,
  JavaScript, C# and Kotlin read the heritage clause. C# tells a base class from
  an interface by the `I` prefix convention. It also leaves alone a class nested
  in another, a class another class in the repository extends, and a class under
  200 lines.
- An Extract Class plan keeps the largest group in place and moves each other
  group of at least three methods and 30 lines. A group does not move when it
  calls a member the class does not declare, or holds a bound method: an
  override or overridable method, a `synchronized` one, a protocol method
  (`__len__`, `toString`, a property accessor), one that names a static field
  of the class or passes `this` on, or one a framework finds by an annotation,
  attribute or decorator (a route, a transaction boundary).
- A god class whose methods all share a few injected dependencies is split by
  responsibility. A group moves when it owns two or more fields, shares only
  fields fixed at construction (`final`, `readonly`, `val`) and calls nothing
  that stays.
- Move Method proposes a target only when the method is handed an instance of
  it as a parameter, and that parameter becomes the instance after the move. The
  method may call nothing of its own class or its ancestors, name none of its
  static fields and not pass `this` on. A nullable, `ref`/`out`, variadic or
  union-typed parameter never qualifies. A
  class reached through a static call or a lookup, or a utility class named
  `Util` or `Helper` anywhere in its name, is never a target. Untyped parameters
  (plain Python or JavaScript) never qualify.
- Split File suggests a split only when the groups are clearly separable.
  Python and TypeScript splits usually need a re-export shim, flagged as
  `shim_required`.
- Plan quality follows graph quality. Where calls are not resolved for a
  language, Move Method and Split File have less to work with.
- Generated code depends on the model you configure. The self-checks catch some
  structural mistakes, not behavior changes. Review and test the diff.
- Refactoring plans have no published accuracy benchmark.

## Where it shows up

- **CLI**: `repowise health --refactoring-targets` and `repowise health --plan`.
- **MCP**: `get_health` (Fix first, `refactoring_opportunities`, `plan_id`,
  `opportunity_id`) and the opt-in `generate_refactoring_code`.
- **Dashboard**: the **Refactoring** page and each plan's drawer.

## Reference

- MCP: [`get_health`](../agent/MCP_TOOLS.md#get_health),
  [`generate_refactoring_code`](../agent/MCP_TOOLS.md#generate_refactoring_code).
- CLI flags on `repowise health`:

| Flag | Effect |
|------|--------|
| `--refactoring-targets` | Print the stored refactoring queue in the order MCP and the dashboard serve it. |
| `--recompute` | Analyze the working tree in-process instead of reading the index. Slow on large repos. |
| `--generate-code SELECTOR` | Generate code and a diff for one plan. `SELECTOR` is a 1-based rank or a symbol name. Needs an API key. |
| `--plan ID` | Print one stored plan as the prompt an agent applies. With `--format json`, its recipe. |
| `--format json` | Machine-readable output. |

## See also

- [CODE_HEALTH.md](CODE_HEALTH.md): the findings and health signals plans are built on, and Fix first.
- [INTELLIGENCE_LAYERS.md](INTELLIGENCE_LAYERS.md): how code health fits the rest of the index.
- [architecture/refactoring.md](../architecture/refactoring.md): detector algorithms, Extract Method gates, test commands, ranking, plan ids and REST routes.
- [architecture/code-health.md](../architecture/code-health.md): health pipeline internals.
