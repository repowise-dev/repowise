# Test intelligence: the inferred tier

How repowise answers "which tests reach this file" and "which tests should I run" with
no coverage report. User guide: [layers/TEST_INTELLIGENCE.md](../layers/TEST_INTELLIGENCE.md).

Code: `packages/core/src/repowise/core/analysis/test_reach/` (the walks),
`analysis/test_selection.py` (runner arguments for `impacted-tests`),
`analysis/health/coverage/` (parsers, discovery, path matching) and
`persistence/crud/analysis/coverage_map.py` (the measured per-test map).

## Why a graph signal

Only a coverage report fills the measured map (`test_coverage`), and most repositories
never ingest one; without a second signal `tests_to_run` would be empty,
`impacted_tests` would say "run the full suite", and `untested_hotspot` would match
filenames. Filename matching fails both ways: five of this repository's six worst
bug-magnet files have no test named for them, while the graph finds the tests:

| File | Filename convention | Graph |
|---|---|---|
| `ingestion/call_resolver.py` | nothing | 7 test files |
| `analysis/dead_code/analyzer.py` | nothing | 9 |
| `pipeline/persist.py` | nothing | 23 |
| `mcp_server/tool_answer/answer.py` | nothing | 18 |
| `analysis/pr_blast.py` | nothing | 3 |
| `analysis/health/engine.py` | `tests/unit/distill/test_engine.py` (the distill engine's tests) | 6, all under `tests/unit/health/` |

## Two graphs, two directions

The **call graph** leads: seed a test file's symbols and walk `EXECUTION_EDGE_TYPES`
(`ingestion/models.py`: `SYMBOL_USE_EDGE_TYPES` minus `references` and `starts_job`, since a name in a
dispatch table is a mention and a queued job runs in a worker, neither a transfer of control; dead code asks "is this used",
this asks "is this run"). The **import graph** is weaker: an import pulls in every
symbol while the test may touch one. Measured against real per-test coverage on this
repository, over the slice with complete attribution (37 test files, 159 provably
executed production files):

**Forward, "what reaches this file"** (suppresses `untested_hotspot`):

| Walk | Claims | Correct | Precision | Recall |
|---|---:|---:|---:|---:|
| Import graph, 1 hop | 43 | 31 | 72.1% | 19.5% |
| Call graph, 3 hops | 48 | 44 | 91.7% | 27.7% |
| **Call graph, 3 hops, filtered** (ships) | 46 | 44 | **95.7%** | **27.7%** |
| Both unioned | 57 | 45 | 78.9% | 28.3% |

**Reverse, "which tests do I run"** (`tests_to_run`, `impacted_tests`):

| Walk | Targets | Hit rate | Precision |
|---|---:|---:|---:|
| Import graph, 1 hop | 32 | 96.9% | 94.8% |
| Call graph, 3 hops, filtered | 46 | 100.0% | 97.5% |
| Both unioned | 47 | 100.0% | 95.8% |
| **Call graph, else import graph** (ships) | 47 | **100.0%** | **97.5%** |

- **Forward is call edges only:** unioning costs 16.8 points of precision for 0.6 of
  recall, and a false "something reaches this" hides a real gap.
- **Reverse falls back:** the import tier answers only targets the call graph left
  silent, one more target at identical precision.
- The tables are uncapped. End to end, with `MAX_TESTS_PER_TARGET` truncating long
  lists, the reverse walk scores 100.0% hit and 95.5% precision on the slice.

## Depth

`DEFAULT_CALL_DEPTH = 3`: 3, 4 and 5 hops give the same 48 claims and 44 confirmations,
so recall is capped by the call graph's capture rate, not depth. `DEFAULT_MAX_DEPTH = 1`
for imports: a blanket second hop recovered 20 of 128 misses but added 50 wrong claims;
a facade-only hop through `__init__.py` (3 recovered, 5 added) and `conftest.py`
transitivity (none recovered) were rejected too.

## The resolution-origin filter

"Filtered" drops call edges whose `resolution_origin` is `global_unique` (a name bound to
the only symbol carrying it in the repository, scored 0.50 by the origin vocabulary). It
costs no recall and buys 4.0 points of forward precision (91.7% to 95.7%) and 1.1 of
reverse (96.4% to 97.5%). Also filtering `receiver_global` changes nothing; a 0.90
confidence floor instead cut recall from 27.7% to 23.3%.

## Why recall reads low

Coverage marks a line run whether a test called it or Python evaluated the module body on
import, so the truth set cannot tell an imported file from an exercised one. The 159
truth files by how much of what ran was inside function bodies:

| What ran inside function bodies | Files | Recall |
|---|---:|---:|
| Nothing | 39 | 0% |
| Under a quarter | 19 | 0% |
| A quarter to three quarters | 45 | 7% |
| Over three quarters | 56 | 77% |

Of the 13 missed in the last group, 11 are alembic migrations the framework invokes by
naming convention with no static caller. Repo-wide figures:
[Accuracy and limits](../layers/TEST_INTELLIGENCE.md#accuracy-and-limits).

## Nothing is stored

The inferred map is read from `graph_edges` on demand, never written to `test_coverage`:
a shared table behind a marker column would leak inferred rows to any reader that forgot
the marker, and the tests x sources closure would go stale whenever the graph moves, to
answer a bounded breadth-first search over rows already stored. The health pass computes
the whole-repo answer in one multi-source walk per run and caches it; the per-change walk
reads the edge table `pr_blast` reads.

## One walk, two graph sources

The reverse walks are written once and run over the stored graph or an in-memory one
(`build_walk_maps` on the NetworkX graph or its node-link JSON), with the same rows.

### Reach states

`reach_states` types each file ([the states](../layers/TEST_INTELLIGENCE.md#reach-states)).
A file is `unreached` only when the call walk, the helper and barrel hop, the test names
and the whole import closure all miss it. The closure alone makes it `cannot_tell`:
importing a module runs its body, not its functions. In Java a class loads when it
is used, so there the closure counts for nothing and the file is `unreached`. A test the change adds or edits that is named for the file or
imports it counts as reaching it, as do the file's inline tests (Rust `#[cfg(test)]`, a
Go `_test.go` beside it).

### Mocked-only reach

A test that swaps a module out for a double does not reach it through the swap; a file
only such tests reach is `mocked_only`, read from the test text at walk time.

<details>
<summary>What counts as a swap</summary>

- **Python** swaps: `patch("pkg.helpers")`, `patch.object(pkg, "helpers")`,
  `monkeypatch.setattr`, a `sys.modules` entry. Patching a name inside a module, a
  run-time target, or a patch with `wraps`, `side_effect` or `autospec` keeps the reach.
- **JavaScript, TypeScript** swaps: `vi.mock` / `jest.mock` whose factory takes no
  parameter and returns only literals and `vi.fn()` / `jest.fn()`. An automock,
  `doMock`, a factory that reads the original, or a non-relative specifier keeps it.

</details>

## Measured map internals

`.coverage` is opened read-only as SQLite; Repowise decodes coverage.py's `numbits`
itself, falling back to the `arc` table without line bits. Rows are indexed by repo plus
source file (reverse) and repo plus test id (forward), capped by
`MAX_TEST_COVERAGE_ROWS`. Ingest records (formats merged, matched, unmatched and tied
paths, a sample of misses, the commit measured) are kept as history
(`COVERAGE_HISTORY_RETENTION = 50`); an index created before the history table changed
keeps one per repository until rebuilt.

## Report formats and discovery

The file is sniffed unless `--format` or `coverage.format` names a parser:

| Format | Detected by |
|--------|-------------|
| LCOV | `TN:` / `SF:` / `DA:` style lines |
| Cobertura XML | `<coverage` plus `<packages` or `line-rate` |
| Clover XML | `<coverage` plus `<project` |
| JaCoCo XML | The JaCoCo doctype, or a `<report` root |
| Go coverprofile | Leading `mode:` line |
| Salesforce Apex JSON | `{` naming `orgWideCoverage`, `testRunCoverage` or `ApexClassOrTrigger`, or a `[` list with `totalLines` and `lines` |
| coverage.py `.coverage` | SQLite file |
| Normalized JSON (`repowise-coverage-v1`) | Leading `{` plus `repowise-coverage` or `line_coverage_pct` |

With no path, `coverage add` looks for `coverage/lcov.info`, `lcov.info`,
`coverage.lcov`, `coverage.xml`, `**/cobertura.xml`, `**/clover.xml`,
`target/llvm-cov/**/*.lcov`, `coverage.out`, `cover.out`,
`**/target/site/jacoco*/jacoco.xml`, `build/reports/jacoco/**/*.xml`,
`**/test-result-codecoverage.json` (Salesforce CLI and VS Code), a repo-root
`.coverage` and a few more (`coverage.artifacts` overrides them). Multiple reports merge
by unioning covered and coverable lines.

## Report path matching

Exact path first, then the longest matching tail; a tie is reported as ambiguous, never
guessed. A relative path is tried under the report's own directory first
(`packages/web/coverage/lcov.info` naming `src/index.ts` maps to
`packages/web/src/index.ts`); Cobertura paths join each `<source>` root; a report naming
a directory needs more than the basename (`other/pkg/utils.py` never maps to
`src/utils.py`). When a whole report is unmatched, `coverage.strip_prefix` trims the
runner's absolute prefix.

## Test wiring edges

The graph links tests to wiring no import states: runner setup files (`setupFiles`,
`globalSetup` and the like) to the tests their config runs, a helper a test starts by a
relative path to that test, a `conftest.py` to the files pytest collects, and each
fixture request to its fixture, so a change a conftest reaches only through imports
selects the tests whose fixtures use it, plus one import check.

## Nearest tests per function

Each index keeps the few test functions nearest every function in the call graph, which
refactoring plans quote as runnable selectors; they are inferred like the rest. A
function with no resolved caller, or in a language whose tests cannot be told apart by
name (Rust's `#[test]`), is unknown, not untested. Java and C# tests are known by their
marker (`@Test`, `[Fact]`), and a method declared without a body gets no test, since the
test runs an implementation. C++ `TEST(...)` /
`TEST_CASE(...)` bodies have no function of their own, so the test file is the selector, as
for a JavaScript `it` callback. A C++, Java or C# function only gets a positive answer: one
no test reaches stays unknown, since those calls resolve less often than the tests run them.

## The `impacted_tests` payload

`get_change_risk(revspec=...)` returns:

```json
{
  "status": "selected",
  "run_all": false,
  "reasons": [],
  "basis": "measured",
  "map_present": true,
  "tests_to_run": ["tests/test_auth.py::test_login", "..."],
  "why": {"tests/test_auth.py": "src/auth.py changed (coverage)"},
  "total": 23,
  "truncated": true,
  "line_coverage": {
    "untested_changes": [{"source_file": "...", "uncovered_lines": [...]}],
    "stale_test_candidates": [...],
    "covered": [...],
    "no_coverage_data_total": 3
  },
  "summary": "23 test(s) to run for this change (9 of 412 test files); showing 10, edited and direct tests first; the rest can be skipped."
}
```

Statuses other than `selected` carry `run_all: true`: `run_all` (`reasons` says why;
`tests_to_run` is what to run first), `no_index`, `unknown` (git or index read failed),
`config_invalid` (`tests.*` does not parse), `timeout` (over 30 seconds;
`repowise impacted-tests` gives the same answer), `busy` (a selection is still running).
A change that only deletes lines, or edits only docs, is `selected` like any other.

## Matching changed lines

The per-test map is keyed in the line numbers of the commit it was measured at
(`query_lines` in `analysis/test_collection.py`):

- At the change's head: the new side of the diff is looked up.
- At its base: the old side.
- At an earlier commit on the base's history (`git merge-base --is-ancestor`): one
  `git diff --no-renames <map commit> <base>` over the changed files moves each base-side
  line back to the map's numbering. A file with a touched line inside code edited
  between the two commits, or right beside code removed there, is matched by file; so is
  a file added or renamed in between, which reads as added.
- Anywhere else (another branch, a commit missing from the clone, a failed git call):
  every file is matched by file.

Matching by file never selects fewer tests than matching by line. A changed file whose
covering tests were matched by file is listed in `matched_by_file`, and the selection
and the CLI name it. Function-scoped matching (a change wholly inside function bodies)
and module-level matching (below) still need a map at the base or head.

## Which files are tests

Selection names a file as a test when its name says so (`test_a.py`, `a.spec.ts`,
`CartTests.cs`). In a test tree the text decides for the rest
(`analysis/test_case_text.py`): `test/app.js` with an `it('...')`, a Cargo integration test with a
`#[test]` or `CartTester.cs` with a `[Fact]` is a test, and a file with no case is a helper,
whose importers run instead. A test found by its text runs and is treated as a helper too,
since other tests may build on it: when no test is known to use it, a change reaching it
still runs everything. This covers Python (outside a pytest config, or with a name its
`python_files` takes), JavaScript and TypeScript, Java and Kotlin, C# and F#, C++ and Rust.
Go, Ruby, PHP and Perl runners go by the file name, and so does selection.

A JavaScript or TypeScript file elsewhere is a test when a Vitest or Jest config above it
collects it (`test.include`, `testMatch`, `testRegex`) and it declares a case, whatever its
name (`stream.vitest.ts`): `core/js_test_roots.py`. A config that is computed, or narrows its
tests with a setting that is not read (`dir`, `roots`, `projects` of Jest,
`testPathIgnorePatterns`), changes nothing. The index applies the same rule, so such a file
leaves the production health numbers, dead code and entry points.

Node's own runner and AVA need no config, so a `package.json` script that runs one counts as it:
under `"test": "node --test"`, `test.js`, `parse-test.js` and `test-parse.js` are tests when they
declare a case. AVA takes `test.js` only at the root, `src/` or `source/`.

## Module-level changes

pytest-cov records a module's top-level lines (imports, constants, class bodies,
decorators, default values) while it collects tests, under no test's context, so the
per-test map never credits them to a test. A module-level change cannot be matched by
line. `analysis/module_hunks.py` matches it by the names it binds instead:

1. `module_change` reads each touched top-level statement on its side of the diff. A
   docstring or a `TYPE_CHECKING` block of imports binds nothing that runs. An import,
   an assignment to plain names, and a `def` or `class` whose decorators only wrap
   (`property`, `dataclass`, `lru_cache` and the like) bind their names. Anything else
   keeps the graph's answer: a call anywhere outside a function body (an assignment's
   value, a class body, a default or a decorator argument) other than a pure builder
   (`frozenset`, `re.compile`, `Path`, `field`, a logger), a store into an attribute or an
   item, control flow, a decorator that may register, a metaclass, a star import, or a
   load-time import the change gained that leads back to the file (a cycle that fails
   for some importers only).
2. `readers` adds the names the file itself derives from a changed one at import
   (`DOUBLE = LIMIT * 2`), then follows them through the index's import edges and the
   names each importer takes. A test file importing one is a reader. A production module
   importing one is a reader, and the names it binds at module level from it (a re-export,
   a derived constant, to a fixpoint) are followed in turn; `from pkg import mod` and
   `import pkg.mod as alias` count as importing the module whole, and a name read by its
   string (`getattr(mod, "NAME")`) counts as read. A test helper passes the change to
   every test importing it. It stops, keeping the graph's answer, at a conftest taking a
   changed name, a removed name still imported, a module-level statement reading a
   changed name for its effect, and a memo or once-per-process function
   (`run_once_symbols`) that reads a changed name or whose body the change edits: its
   later callers run none of its lines.
3. The answer is the test files the map shows running any line of the file or of a
   reader module, plus the reader test files (`module_covered`). Selection keeps of the
   graph's tests those in the answer and those the map never ran (`module-readers` in
   `selected.why`).

A measured test outside the answer ran with the old value without reading it, so the
new value cannot change what it does. One exception reads the source as text instead of
running it: a test importing a test helper that lists and reads files under a source
directory (the walk `always_run` detects in a test itself). For function-scoped and
module-level matching alike, such a test counts as unmeasured and keeps the graph's
answer. An import-time error the change brings (a builder that now raises) breaks every
reader's import too, so the run fails all the same. Ceiling: Python only; a name built at
run time (`getattr(module, prefix + "name")`, `globals()`) is not seen.

## Coverage re-ingest hook

`hooks.coverage_reingest: true` fires after a whole-suite run (`pytest`, `go test ./...`,
`npm test`, `cargo test`, `mvn test`, `./gradlew test` and similar). It does not act in a
repository that never ingested coverage, on a run targeting some tests (a path, `::`,
`-k`, `-run`, `--filter`, `-p` and the like), on a `.coverage` database alone, or on a
report only a `**` glob finds.

## `impacted-tests` selection fields and run order

`repowise impacted-tests --format json` carries, beside the report:

- `indexed_commit`, `map_current` (the map was measured at the change's base or head) and
  `matched_by_file` (changed files whose covering tests were matched by file, not by
  changed line; see [Matching changed lines](#matching-changed-lines)).
- Per file, `selected.basis`: `full-run`, `no-tests-needed`, `test-tree`, `test-package`,
  `conftest`, `helper-importers`, `deleted-test`, `coverage`, `changed-test`, `call-graph`,
  `import-graph`, `filename-pattern`, `unknown`, `none` (no index).
- Per test, `selected.why`: the first changed file and its evidence, or why it always runs.
- `selected.broadcast`: test file to the conftest or test-package `__init__.py` on a route
  that keeps every test under it, when that is its sole reason to run.
  `selected.import_closure`: test file reached only through imports, more than one file
  away with no call path, to its distance. Agent views count both apart.

Selection falls through these paths in order: per-test coverage of a changed line
(`via: coverage`), a changed test file (`via: changed-test`), import-graph reach when the
map has no rows for the file (`via: import-graph`, listed as "NOT coverage-backed"), a
name match (`via: filename-pattern`), else "unknown, run the full suite". The map needs
per-test contexts (coverage.py `.coverage` with dynamic contexts, or per-test lcov).

Run order (`args` and `json`; `list` keeps report order unless `--prioritize`), likeliest
failure first:

- Tiers: tests the change edits; the map hits a changed line, then the file; calls,
  fixtures or a direct import reach it; reached through other files; runs with every
  subset.
- Within a tier: failed in the last local pytest run (`.pytest_cache`, repo-root ids),
  fewer hops (when measured), more co-changes with the changed files, more changed files
  reached, then path.
- JSON `order`: `tier`, `hops`, `co_change`, `failed_last_run`. `--prioritize` runs a file
  selected by some of its node ids whole.

## Patch coverage check details

These rules sit behind [`repowise coverage check`](../reference/CLI_REFERENCE.md#repowise-coverage-check-revspec).

**Report resolution.** `--report`, else `coverage.paths` in `.repowise/config.yaml`, else
(with `coverage.auto_discover`) `coverage/lcov.info`, `coverage.xml`, `coverage.out`,
`**/target/site/jacoco*/jacoco.xml` and root-module `build/reports/jacoco/**/*.xml`.
Nested Gradle modules need `--report`. Config is read at the git toplevel, even with
`--path`. A `**` glob skips dependency, cache and build directories. `PATH=PREFIX` splits
on the last `=` and applies only when the whole argument matches no file. Go
coverprofile paths under a `go.mod` module path map to its directory unless a per-report
prefix or `coverage.path_prefix` is set.

**Base resolution.** With no REVSPEC the change is `<base>...HEAD`, with the base from
`GITHUB_BASE_REF`, `CI_MERGE_REQUEST_TARGET_BRANCH_NAME`, `CHANGE_TARGET` or
`BITBUCKET_PR_DESTINATION_BRANCH` (as `origin/<name>`), else `origin/HEAD`, local `main` /
`master`, `origin/main` / `origin/master`, else exit 2.

**Risk.** A file is risky when the index marks it a hotspot or bug magnet, else when it
sits in the top bug-fix quartile by git history. A missing index never fails the check.
With an index, each uncovered range names a test to extend ("Extend" column, annotation
suffix, JSON `hints`): "(inferred: calls reach `login`)", "(measured: runs other lines of
`login`)", "(inferred: imports this file)", or "no test reaches this; add one". Hints
never change the verdict.

**Path-scoped gates.** Each `coverage.gates` entry judges its matching measured changed
files like the whole change, and a file can count in several. The small-change tolerance
applies to every gate. Matched unmeasured files are counted as `unmeasured_file_count`,
outside the percentage. The table lists every gate, markdown up to 10, failing first.

**`github` format**, in order: up to 10 `::warning` annotations (riskiest file, then
largest range, risky ones titled "Uncovered change in a risky file") plus a `::notice`
counting the rest; an `::error::` per failing gate; a `::notice::` per informational gate
below threshold, tolerance-exempted gate, or set but unapplied branch gate; a "Partly
taken branch" `::warning` per partly taken range (same cap); markdown to
`$GITHUB_STEP_SUMMARY` when set. Markdown and `github` also list files that lost coverage
outside the change.

**JSON fields.**

- Top: `patch_coverage_pct`, `covered_line_count`, `coverable_line_count`, `threshold`,
  `min_coverable_lines`, `gate` (`pass`, `fail`, `no_data`, `not_set`, `too_small`).
- `file_counts`: `measured`, `not_in_report`, `no_line_data`, `no_coverable_changes`,
  `stale_file` (always 0 here), `out_of_scope`.
- `files[]`: `file_path`, `status`, `changed_line_count`, `coverable_line_count`,
  `covered_line_count`, `patch_coverage_pct`, `uncovered_ranges`, `branch_taken`,
  `branch_total`, `partial_ranges`; `risk` (`fix_pressure`, `dependents`, `hotspot`,
  `bug_magnet`, `basis`, `risky`, `reasons`); `hints` (null without an index; per range
  `range`, `symbol`, `tests`, `basis` `per_test`/`call_graph`/`import_graph`/`none`, `total`).
- `scope`: `label`, `source_formats`, `reports`, `report_path_count`,
  `unmatched_report_path_count`, `ignored_file_count`, `config_errors`, `branch_data`
  (`per_line`, `none`, `stored_before`).
- `path_gates[]` (`name`, `paths`, `informational`, `measured_file_count`,
  `unmeasured_file_count`) and `risky` (`file_count`), each with `covered_line_count`,
  `coverable_line_count`, `patch_coverage_pct`, `threshold`, `gate`.
- `project` (null without a base): `basis` (`base_report`, `history`), `base_commit`,
  `head_commit`, `base` / `head` (`covered_line_count`, `coverable_line_count`,
  `coverage_pct`), `delta_pct`, `max_drop`, `gate`, `incomparable`, `outside_change_note`,
  `outside_change[]` (`file_path`, `status` `changed`/`no_longer_measured`,
  `newly_uncovered_ranges`, `newly_uncovered_line_count`, `newly_covered_line_count`,
  `base_pct`, `head_pct`, `causes` with `kind`
  `test_deleted`/`test_modified`/`dependent_changed`, `path`, `basis`
  `per_test`/`graph`/`name`).
- `branches` (null with no branch data and no branch gate): `branch_taken`,
  `branch_total`, `branch_coverage_pct`, `partial_line_count`, `threshold`, `gate`.

**Exit 2 cases.**

- No report, a `--report` matching nothing, none readable or matching a repo file, all in
  `coverage.ignore`; unknown revision, no merge-base (shallow clone), single commit at a
  shallow boundary, not a git repo.
- A malformed `coverage.fail_under`, `coverage.min_coverable_lines`,
  `coverage.fail_under_risky` or `coverage.fail_under_branches`, or an unusable
  `coverage.gates` entry (named).
- `--fail-under-risky` on a shallow clone or a measured file with unreadable risk, unless
  another gate already failed (then `1`).
- `--fail-under-branches` without per-line branch data (`no_branch_data`). Set from
  config alone, it is a note and exit `0`.
- `--max-drop` / `--base-report` with a base missing, incomparable, or with no coverable
  line on a side (same exception). From `coverage.max_drop` alone, a note and exit `0`.

**`suggest-gates` sources**, in order, each labelled in a comment:

- CODEOWNERS: the first of `.github/CODEOWNERS`, `CODEOWNERS`, `docs/CODEOWNERS`,
  `.gitlab/CODEOWNERS`, one gate per owner. A later pattern owned by someone else (or by
  no one) becomes a `!` exclusion, `*` drops earlier gates, and a fully overridden owner
  gets none. Escaped spaces, tab-separated comments and GitLab `[Section] @owners`
  defaults are handled.
- Top-level packages from `git ls-files`: each directory under `packages/`, `apps/`,
  `services/`, `libs/` with a non-test source file, else each top-level source directory.
- Graph communities (indexed): 3+ source files, over their directories, named by their
  common directory; the 10 largest, minus duplicates of package gates.
