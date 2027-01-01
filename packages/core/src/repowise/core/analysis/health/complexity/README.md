# complexity/

Tree-sitter AST walker. Single AST pass per file computes:

> **Module layout.** `walker.py` is a thin orchestrator: it parses the source
> once and drives the passes, each of which lives in its own module.
>
> | Module | Responsibility |
> |--------|----------------|
> | `walker.py` | Orchestration (`walk_file` / `walk_file_complexity`) + public re-exports |
> | `models.py` | Output dataclasses (`FunctionComplexity`, `ClassComplexity`, `PerfHit`, ...) |
> | `ast_utils.py` | Name/text helpers, callee-name reading, function-node collection, parameter counting |
> | `file_scan.py` | The one descent the whole-file passes share (NLOC index, error handling, class nodes, function nodes at any depth, Rust test spans, perf import names) |
> | `nloc.py` | Non-blank / non-comment line counting (`CodeLineIndex`) |
> | `cyclomatic.py` | The CCN / cognitive / max-nesting engine (`_walk_function_body`) |
> | `assertions.py` | Assertion-block detection (test-quality smells) |
> | `error_handling.py` | Error-handling anti-pattern detection (`_eh_visit`) |
> | `perf_walk.py` | Performance-risk pass (`_collect_perf_hits`) |
> | `class_analysis.py` | Class-level LCOM4 / god-class metrics (`_compute_lcom4`) |
> | `languages.py` | Per-language tree-sitter `LanguageNodeMap` registry (extension point) |
> | `cobol.py` | COBOL paragraphs and sections, whose bodies are the siblings after their header |
>
> The package `__init__` re-exports the dataclasses plus `walk_file` /
> `walk_file_complexity`, so importers use
> `from repowise.core.analysis.health.complexity import ...` and are unaffected
> by the internal split.

- **CCN** — McCabe cyclomatic complexity. Counts branching constructs
  (`if`, `for`, `while`, `case`, `catch`) plus boolean operators
  (`&&`, `||`), with two deliberate differences from token-based
  counters such as lizard: a comprehension `for` (`for_in_clause`)
  adds no point — it is a generator, not a decision (its `if` filter
  does) — and a `switch` / `when` whose arms hold no branch, loop or
  nested switch counts 1 for the whole flat dispatch instead of 1 per
  arm; a `finally` and TS/JS `??` add no point either. The full
  construct list: `docs/architecture/code-health.md` § 5.6
  ("What adds a CCN point"). In C / C++ the arms of a `#if` / `#ifdef`
  block with
  `#elif` / `#else` alternatives are alternative builds, so CCN and
  cognitive take the **largest arm** (not the sum); an `#if` with no
  alternative is unchanged. Nested blocks and `#elif` chains follow the
  same rule. NLOC still counts every arm, because those lines exist in the
  file, and complex conditions are still reported from every arm.
- **max nesting depth** — deepest nested control-flow block per function.
  `else if` arms and, in TS/JS, ternary chain arms and ternaries choosing
  JSX (`flat_ternary_kinds`), plus Python conditional-expression chains
  (`1 if a else 2 if b else 3`), add CCN and a flat +1 cognitive but no
  level. A `switch` / `match` / `when` opens one level for its body; its
  case arms add CCN only, no level and no cognitive.
- **cognitive complexity** — SonarSource-style weighted nesting cost
  (each level adds an incrementing penalty, plus +1 for each break in
  control flow).
- **bumps** — count of branches at the same nesting depth as their
  sibling branches. Feeds `repeated_nesting`.
- **param_count** — formal parameter count. Feeds `primitive_obsession`.
- **nloc** — non-comment lines of code per function.
- **assertion_blocks** — runs of ≥ 2 consecutive assertion statements,
  each `(start_line, end_line, count)`. Opt-in per language via
  `assert_kinds` / `assert_call_kinds`. Feeds the test-quality markers
  (`large_assertion_block`, `duplicated_assertion_block`).

It also emits **class-level** aggregates (`ClassComplexity`) for languages
that opt in — see "Class-level metrics" below.

## Performance characteristics

One parser instance per process (lazy-loaded via the ingestion registry).
One descent per file feeds every whole-file pass (`file_scan.py`); the
per-function passes walk only their function's body, and the perf pass keeps
its own descent for the loop / async / lock context it carries down the tree.
Function and class NLOC are prefix-sum lookups, not subtree walks. The walker
re-parses the file
because `ParsedFile` does not carry the tree-sitter `Node` across the
ingestion boundary; cost is acceptable (≲ 1 ms for typical files).

## Public API

```python
from repowise.core.analysis.health.complexity import (
    FileComplexity, FunctionComplexity, walk_file, walk_file_complexity,
)

# Full result: per-function AND per-class metrics.
fcx: FileComplexity = walk_file(abs_path, language, source_bytes)
fcx.functions  # list[FunctionComplexity]
fcx.classes    # list[ClassComplexity]

# Optional 4th argument: the repository's own assertion names, from the
# `assertions:` config block. Reaches the broad assertion tier only.
fcx = walk_file(abs_path, language, source_bytes, frozenset({"ensureinvariant"}))

# Back-compat shortcut for callers that only need functions:
results: list[FunctionComplexity] = walk_file_complexity(
    abs_path, language, source_bytes
)
```

## Class-level metrics (LCOM4 / god-class)

`walk_file` also emits a `ClassComplexity` per class-like node for
languages whose `LanguageNodeMap` opts in (`class_kinds` non-empty):

| Field | Meaning |
|-------|---------|
| `method_count`, `total_nloc` | size of the class / impl block |
| `methods` | the same `FunctionComplexity` rows from the function pass |
| `max_method_ccn` | peak method complexity |
| `field_count` | distinct instance members referenced (best-effort) |
| `lcom4` | **LCOM4 cohesion** — connected components over the methods |

**LCOM4** builds a graph whose nodes are the class's methods and adds an
edge between two methods when they (a) reference a common instance field
or (b) one calls the other (a call surfaces as a reference to the callee's
name). `lcom4` is the number of connected components: `1` is fully
cohesive; `≥ 2` means the class splinters into unrelated method groups.
Only components that touch instance state count: a component that reads no
field (a static helper, a stateless hook override) is listed but not
counted, since it is a method to move, not a class to extract.
Consumed by `low_cohesion` and `god_class`.

### Heuristic limits (read before trusting a number)

- **Member detection is best-effort and per-language.** A method's field
  reads and intra-class calls are found by scanning for `self.x` /
  `this.x` / `this->x` / `$this->x` member-access nodes whose receiver
  token is in the language's `self_identifiers`. Members accessed without
  an explicit receiver are not counted — and this is the common idiom in
  **Kotlin, C++, C#, and Java** (bare `field`, not `this.field`), so on
  receiver-less code those languages fall through to the "no signal" valve
  below rather than over-reporting cohesion. (Ruby's `@ivar` is the same
  shape.)
- **Safety valve.** If a class yields *zero* detected member references
  (a pure-static utility class, or a language whose member-access node
  type isn't mapped yet), `lcom4` falls back to `1` ("no signal") rather
  than `len(methods)`. This means an unmapped language produces **no**
  `low_cohesion` finding rather than a false-positive flood — adding a new
  language can only ever turn signal *on*, never produce noise.
- **Constructors link through no field.** A constructor assigns every
  field it is handed, so it would join every method of an injected class
  into one component. It links nothing, not even through its calls, so it
  stays with the class and never joins an extracted group, and it is left
  out of TCC. When it was the only link between methods, only
  components over two or more fields count toward LCOM4.
- **Rust groups by `impl` block.** A type with several `impl` blocks
  yields several `ClassComplexity` rows (one per block). **Go** emits no
  classes (methods attach to a type via an external receiver, so there is
  no single grouping node).

## Inputs

`abs_path` (filesystem path), `language` (e.g. `"python"`), `source_bytes`
(file content as bytes — `tree_sitter` requires bytes).

## Outputs

One `FunctionComplexity` per function/method symbol detected. Caller maps
back to ingestion `Symbol` objects by overlapping line ranges. A function or
method defined inside another function has its own entry, listed before the
entries of the file's own level. So does a JS/TS arrow function bound to a
name: a variable or an assignment with either body, an object property with
a block body (`ast_utils.is_named_lambda`); any other lambda has none and counts
toward the function that holds it. A function's `nloc` leaves out the rows
only its nested entries cover (`CodeLineIndex.unit_rows`); a row it shares
with one of them stays its own.

## Extension points

`languages.py` maps each language's tree-sitter **control-flow node-type
names** (e.g. `if_statement`, `for_expression`, `try_block`) to the
walker's abstract `BRANCH` / `LOOP` / `TRY` / `BOOLEAN_OP` categories.

Add a new language → one new `LanguageNodeMap` dict (~20 lines). No
`.scm` file edits required — those are owned by the ingestion parser.

To also get **class-level** metrics for that language, set three more
fields on its `LanguageNodeMap` (all default to empty = opt-out):

- `class_kinds` — node type(s) that group methods (a class body, or
  Rust's `impl` block).
- `self_identifiers` — the receiver token(s) for the instance (`self`,
  `this`, `$this`, `cls`).
- `member_access_kinds` — node type(s) for `receiver.member` access (both
  field reads and method calls).

The receiver and member-name children are extracted by a generic
field-name probe (`ast_utils.self_member_name`, built on `member_object`
and `member_name`). `member_object` tries the
`object`/`value`/`argument`/`operand`/`expression` fields and falls back
to the first named child. `member_name` tries the
`property`/`attribute`/`field`/`name` fields, then Swift's nested
`suffix`, then the last named `*identifier` child — so most tree-sitter
grammars need only the node-type names above. Get one wrong and the
safety valve degrades the class to "no signal" rather than emitting a
false positive, so it's cheap to add a language speculatively and refine
later.

For **assertion-block** detection (test-quality smells), set two more
opt-in fields:

- `assert_kinds` — statement node type(s) that are assertions on their own
  (Python/Java `assert_statement`).
- `assert_call_kinds` — call node type(s) to inspect for an assertion
  *call*. A statement counts when its expression is a call of one of these
  kinds whose callee name starts with `assert` or `expect` (covers
  `assertEqual` / `assert_eq!` / `expect(...).toBe(...)`).

These two fields say which *nodes* can be an assertion. Which *names* count is
separate, in `../asserts/lexicon.py`, and is two-tiered: the `assert`/`expect`
prefixes above feed the calibrated block markers and never change, while a
per-language row (Go's `t.Fatalf`, testify's `require`, should.js's `.should.`)
feeds the advisory assertion total only. Adding a language's names is a row
there; adding a language at all still starts here.

A language that maps neither field produces no assertion facts at all — never a
false positive, and no vocabulary row can give it any. (Languages without an `expression_statement` wrapper — e.g.
Kotlin, where the call node sits directly in the statement list — are
handled too: the call node is matched as the statement itself.)

Ships control-flow + assertion mappings for eleven full-tier languages
(Python, TypeScript, JavaScript, Go, Java, Kotlin, Rust, C++, C#, Scala,
Ruby), the `tsx`/`jsx` aliases, and three Good-tier languages: Dart, Object
Pascal and PHP. Class-level (LCOM4 / god-class) mappings cover all of those
except **Go** (methods attach to a type via an external receiver, so there is
no single grouping node) and Object Pascal. Ruby maps
`class_kinds` (size / god-class facts) but leaves `member_access_kinds`
unmapped on purpose — receiver-less `@ivar` idiom — so its LCOM4 stays at the
no-signal valve. Adding more languages — any tier — is purely additive in
`languages.py`.
