# How CI runs

The `CI` workflow in `.github/workflows/ci.yml` runs on every pull request to
`main`, on every push to `main`, and nightly on `main`. This page says which
jobs run when, what each one checks, and how to reproduce a failure locally.

## When each job runs

| Job | Pull request | Push to `main` and nightly |
|-----|--------------|----------------------------|
| Python 3.12 tests (shard 1/5 to shard 5/5) | when Python-relevant files change | yes |
| Python 3.11 tests, Python 3.13 tests (shard 1/2, shard 2/2 each) | no | yes |
| Python tests (summary) | always | always |
| tree-sitter floor, Footprint, Windows smoke test, Python lint (ruff), Documentation drift | when Python-relevant files change | yes |
| Web UI lint + type check | when web files change | yes |
| VS Code extension test | when VS Code files change | yes |
| Repowise gates | always | no |
| Repowise coverage | when Python-relevant files change | no |
| MCP response gate | when the MCP tools or retrieval change | no |
| Integration tests | when Python-relevant files change | yes |
| Structurizr DSL parses | when the C4 emitter changes | when the C4 emitter changes (push only) |
| Test selection, Test selection compared (recorded only) | when Python-relevant files change | no |
| Repowise index (main) | no | push to `main` only |

Pushes to `main` run one at a time. The running one always finishes, and only
the newest push waits behind it: a push that lands meanwhile replaces the one
waiting, whose run shows as cancelled. A burst of merges therefore costs a few
full runs instead of one each, and a failure on `main` can come from any commit
since the last run that finished. The nightly run is never replaced.

## The check to require

`Python tests` is the one Python check a branch rule requires. It waits for
every Python test job, fails when any of them failed or was cancelled, and
passes when they all passed or the path filter skipped them. On pull requests
and pushes it also combines the shards' coverage into `coverage.xml`, which the
`Repowise coverage` job gates on, and a failed combine fails it. The nightly
run skips the combine, since nothing reads that coverage. Matrix job names
change with the matrix, so require `Python tests` and not a shard or a
version.

## Shards

On a pull request, the Python 3.12 unit tests run in five shards with coverage.
Pushes and the nightly run add Python 3.11 and 3.13 in two shards each, without
coverage or test reports.
`--shard K/N` (defined in `tests/conftest.py`) keeps whole test files together,
so `--dist loadfile` still holds. Files listed in `tests/shard_weights.json` are
packed by their recorded seconds, heaviest first, into the lightest shard; any
other file goes by a hash of its path. Every run of the same files splits the
same way. `tests/providers/` runs in the first shard. Reproduce a shard locally
with:

```bash
uv run pytest tests/unit/ --shard 1/5 -n auto --dist loadfile
```

When one shard runs much longer than the others, refresh the weights from the
JUnit reports the shards upload (`junit-*` artifacts) of several green runs and
commit the result. Each file's weight is its median across the runs, so one
slow runner does not skew it:

```bash
gh run download <run id> -p 'junit-*' -D junit/<run id>   # once per run
python scripts/shard_weights.py junit/*/*/junit.xml
```

## Path filters

The `Changed paths` job decides what a pull request needs. Pushes and the
nightly run ignore it and run everything.

- **Python**: every change except one confined to `packages/vscode/` or
  `packages/api-client/`. Python tests read docs, the web and ui TypeScript
  contracts, plugins and `.github` files, so those count as Python-relevant.
- **Web**: `packages/web`, `packages/ui`, `packages/types`,
  `packages/api-client` and `scripts/check-shared-imports.mjs`.
- **VS Code**: `packages/vscode`, `packages/ui`, `packages/types` and
  `packages/api-client`.
- **Shared**: `.github/workflows/ci.yml`, `package.json`, `package-lock.json`
  and `uv.lock` trigger every suite.

A skipped job reports as skipped, which a branch rule counts as passing.

## Impacted-test shadow

CI records which tests `repowise impacted-tests` would have picked for each
pull request, beside the full run, without skipping any.

- `Repowise index (main)` builds the Repowise index on each push to `main`
  (`repowise update --index-only` on the previous one) and saves it twice.
  Right after the build it saves `repowise-index-<sha>-early`, which carries
  the per-test map it restored. It then waits for the five Python 3.12
  shards (not 3.11 or 3.13), combines their `.coverage` data, adds the
  per-test coverage map with `repowise coverage add` and saves
  `repowise-index-<sha>-full`, also published as the run's
  `repowise-index-full` artifact (zstd tar, kept 3 days). A shard with a
  failing test still ran every test and counts; when a shard was cancelled,
  wrote no report or coverage, or its report names a crashed worker or a
  collection error, there is
  no full save, since a map missing a shard's tests would leave them out of
  every selection. It keeps the cache entries of the three newest commits, drops an early
  entry once its full one exists, and keeps an early entry with no full one
  while its job may still save it. It sets
  `REPOWISE_COMMIT_HEALTH_BACKGROUND=0`: a detached commit-health drain still
  writing `.repowise` makes the cache save fail.
- On pushes to `main` the shards record which test ran which lines
  (`--cov-context=test`, on the C tracer, since sysmon drops contexts). Pull
  requests and the nightly run keep sysmon without contexts, so their wall
  time does not change.
- `Test selection (recorded only)` runs beside the tests and never waits. It
  uses the base's `repowise-index-full` artifact when that is published.
  Otherwise it restores the base's cached index (its early one), else the full artifact of the nearest
  first-parent ancestor of the base (up to 10 back), else the newest cached
  index. It then runs
  `repowise impacted-tests <base>...HEAD --format json --runner pytest --prioritize`.
  The record's `index_cache` says which: `full`, `early`, `ancestor`, `older`
  or `none`, and `map_commit` / `map_at_base` name the commit the per-test map
  was measured at and whether it is the base.
  `scripts/impacted_tests_shadow_report.py` counts the runs whose map was at
  the base.
- When the map is older than the base, the same job also selects for
  `<map commit>...HEAD`: everything merged since the map plus the pull
  request. The old side of that diff has the map's own line numbers. The
  record keeps this answer under `from_map` and the number of commits between
  map and base as `map_distance` (record version 4). `from_map` is a full run
  with its reason when the index has no map, the map's commit is not an
  ancestor of the pull request or not in the clone, or the selector gave no
  answer. The selector's own rules decide the rest: a map cut at its row cap is
  a full run, and a lockfile or test config changed since the map runs every
  test it can change.
- `Test selection compared (recorded only)` reads the shards' JUnit reports
  and writes its job summary: selected test files out of those that ran, the
  test time the selection would have saved, every failing test the selection
  left out (a miss), and where the first failing file sits in the prioritized
  order. The same record is the `impacted-shadow` artifact
  (`impacted-shadow.json`, one JSON line per run).
- When a shard's report is missing or does not parse, the summary says
  **Incomplete** and names it, misses are reported only for the shards read,
  and the record carries `complete: false`. Aggregate only complete records.

These jobs never block a pull request: every step continues on error, and no
branch rule requires them. Reproduce a selection locally on an indexed
checkout with `uv run repowise impacted-tests origin/main...HEAD`.

## Reproducing a job locally

| Job | Command |
|-----|---------|
| Python tests | `uv run pytest tests/providers/ tests/unit/ -n auto --dist loadfile` |
| tree-sitter floor | `uv pip install "tree-sitter==0.25.0"`, then `uv run --no-sync pytest tests/unit/ingestion/parser/test_query_compilation.py` |
| Footprint | Install the default package (no extras) into a fresh venv, then run `scripts/check_footprint.py` with that venv's Python; the script's docstring has the commands |
| Windows smoke test | `repowise init` and `repowise status` in a Windows shell with `PYTHONIOENCODING` and `PYTHONUTF8` unset |
| Python lint (ruff) | `uv run ruff check .` |
| Documentation drift | `uv run repowise doc-drift --check --baseline .github/doc-drift-baseline.json` |
| Repowise gates | `uv run repowise health check origin/main...HEAD` |
| Repowise coverage | `uv run repowise coverage check origin/main...HEAD` |
| MCP response gate | `uv run pytest tests/integration/mcp/test_response_gate.py` |
| Integration tests | `uv run pytest tests/integration/` |
| Web UI lint + type check | `npm ci`, then the `npm run` steps the job lists |
| VS Code extension test | `npm run test --workspace packages/vscode` |
| Structurizr DSL parses | `uv run python scripts/emit_sample_dsl.py dsl-sample` |

## Installs and caches

- Every Python job installs with uv at a pinned version. The uv cache is keyed
  on `uv.lock` and the Python version, so a job restores the packages a
  previous run on `main` downloaded. A pull request that changes `uv.lock`
  downloads from scratch once.
- Ruff runs as the standalone binary at the version `uv.lock` pins, with no
  project install. Run the same version locally with `uv run ruff check .`.
- The Footprint job installs the default package, no extras, into a fresh
  venv pinned to `uv.lock`, and fails when the install size or distribution
  count passes its budget in `ci/footprint_budget.json`, or when the CLI, the
  MCP server, `serve` or a Claude Code hook loads a module its entry forbids
  (scipy, numpy and the LLM SDKs among them). A budget rises only
  by editing that file in the pull request that needs it.
- The test install builds `repowise-grammars` from source, with no libraries,
  so the COBOL, Apex, Perl, Tcl, SOQL and SOSL grammars download on first use.
  They are staged once per job with retries and cached on `uv.lock`.

## Zero egress test

`tests/integration/test_offline_zero_egress.py` runs `init`, `update`, a `serve`
startup and an MCP tool call under a socket guard that fails on any
non-loopback connect or DNS lookup. CI runs it on Linux and Windows.

## Test selection rules

This section is for contributors to `repowise impacted-tests`. The user guide is
[Selecting the tests a change needs](../start/CI.md#selecting-the-tests-a-change-needs),
and the numbered full-run list in the `repowise.core.analysis.test_selection`
module docstring is the source of truth.

**What runs everything.** Selection fails closed, so anything it cannot vouch
for runs the whole suite, and the reasons say why. The common causes:

- an empty change
- a build, CI, Docker or tool config file, root-level config, a dependency
  lockfile or manifest no narrower scope covers, `.repowise/config.yaml`, or a
  path `tests.full_run_on` matches
- a non-code file in a test tree, or a test helper no test imports
- a changed or deleted file with no known test, or only a filename guess
- a missing or unreadable index, an index too far behind the change's base, or
  a per-test map at its row cap

**Further full-run causes.** A file new in the change that no changed file
names and no existing code sits beside. A route through a test helper no test
imports, unless every known test is selected anyway. Any Python test helper
while a conftest or pytest config loads by name a plugin that may be a module
of the repository (`pytest_plugins`, `-p name`). An installed plugin or a
pytest builtin such as `pytester` does not count. A deleted file no known test
used. A query or data file no code names. A manifest named by over 200
non-test files outside its scope.

**What a changed file selects.**

| Changed file | Selects |
|--------------|---------|
| nested `package.json`, lockfile or `go.mod` | tests under its directory and those reaching code there |
| root lockfile, manifest or runner config, `tsconfig`, a jest or vitest config | its whole ecosystem |
| production package `__init__.py` | tests reaching any module under it |
| code file new in the change | tests reaching the files that name it and the existing code in its directory |
| doc, template, query, stylesheet, image or data file | tests reaching code that names it, else its package's tests |
| `conftest.py`, test package `__init__.py`, imported test helper | tests under or importing it |
| `docs/` or root README, CHANGELOG, LICENSE, CONTRIBUTING no code names | nothing |

Tests the graph cannot see into join every subset with a reason: tests not
indexed, tests that list and read source files, tests that run the project in
a child process, and Java or Kotlin `@SpringBootTest`. JSON counts tests
reached only through distant imports as `selected.import_closure`, tests a
conftest adds as `selected.broadcast`, and gives `selected.basis` (what drove
each pick) and `selected.why` (the `--explain` answer).

**Not seen by the graph.** A test globbing docs or templates in another package,
on the JVM and .NET a same-package test linked only by an unresolved call, or a
test reaching the change through a string-loaded plugin, a child process in a
shared helper, or another language. Those belong in `tests.always_run`.

**Naming rules.**

- Tests naming a manifest from outside its scope run too. A path with a
  directory names only the files it can mean, while a bare name,
  `../package.json` or a built path names every file of that name.
- A namer under a fixture tree (`tests/fixtures/<name>/`) stands for test code
  naming that tree or the fixtures directory. When none does, or code outside
  the test trees names the tree's path, everything runs.
- Wiring counts as a use. A JS/TS file under `setupFiles`,
  `setupFilesAfterEnv`, `globalSetup` or `globalTeardown` in a `vitest.*`,
  `jest.*`, `vite.*`, `playwright.*` config or `package.json` stands for that
  package's tests. A helper a test names by relative path stands for that test.
- A `conftest.py` links only files pytest collects (`python_files`).
- Importing `pkg.a.b` counts as importing `pkg/__init__.py` and
  `pkg/a/__init__.py` (basis `package-init`).
- Code naming a doc, template or data file counts only outside comments and
  docstrings. Markdown, reST or AsciiDoc in no package, and a top-level
  directory without code, need no tests.

**Tests that always run** are recorded once per test at index time, so
selection opens no test file. A test reading files counts when it lists and
reads files under a source directory (the working directory, a module's
location, or its own location climbed out of the test directory), never
fixtures, sibling data or temp directories. `@SpringBootTest` inherited from a
base class or a meta-annotation is not detected. An index built before this
check runs everything until `repowise update` checks its tests.

**Test discovery.** A Python module named like a test outside every test
directory is not a test when the nearest pytest config's `testpaths` or
`python_files` excludes it. In a JavaScript or TypeScript `src` tree, `tests/`
is not a test directory, so a file there is a test only when named `.test.` or
`.spec.` or held by a test directory such as `__tests__/`.

**Conftest changes.** A change reaching a `conftest.py` only through imports
selects tests asking for a fixture that uses it (directly, via other fixtures,
`usefixtures` or `getfixturevalue`), plus one test under the conftest as an
import check. Every test under it runs when an autouse fixture, a `pytest_*`
hook or module-level code uses the change, or the conftest imports it only for
side effects (`selected.broadcast`). Everything runs when a fixture request is
unreadable (computed name, mark in a variable, a name in a string,
`exec`/`eval`/`compile`, config `usefixtures`), or the conftest loads a plugin
that may be a repository module.

- `monkeypatch.setattr(mod.Cls, "name", ...)` in an autouse fixture and a bare
  cache reset (`clear_*cache*()`, `reset_*cache*()`, `invalidate_*cache*()`,
  no arguments, result unused) are left to the import check. Ceiling: the name
  is trusted.
- `request.getfixturevalue(name)` is read when `name` is a parameter one
  `parametrize` supplies from a literal list, or a module constant bound once.
- Reading an imported module's literal constant, or calling its function that
  imports only standard modules that cannot load code by name, reaches only a
  change in that module. A re-export passes this to the defining module.
  Ceiling: such a function reading or running repo files by path is judged by
  its imports only, and an import-time-only change is caught by the import
  check alone.

**An index older than the change's base** is used as is. Files changed in
between whose imports or module-name strings moved are re-read (outside Python
and JavaScript/TypeScript, any non-whitespace change). A Python or JS/TS file
adds the tests reaching it only when its gained imports or strings reach a
changed file in the index, or it reached one before. The walk stops at test
files. Any other language, a file that no longer parses, one that gained a
dynamic-load marker or package-listing loop, one naming a file added since, a
test file or helper, and a production `__init__.py` always add their tests. CI
config and test data add none. Everything runs when that commit is not in the
clone, over 1,000 files changed in between, or one is a lockfile, manifest,
build or test config, or `.repowise/config.yaml`.

## Gate output details

- Each finding in the action's summary comment and the GitLab note carries a
  hidden `repowise-fingerprint:v1` marker with its line-free id, which is how a
  later run counts what a push resolved.
- The action's `verdict` counts a gate that exits `0` without leaving a result
  (an older Repowise) as `warn`.
- The GitLab template writes `[]` as the Code Quality report when gate output
  does not parse. `repowise-code-quality` covers doc drift only, since security
  judges a change and the default branch has none.
- A `--report` argument is tried whole as a path first
  (`artifacts/shard=1/*.info` stays one), then split on the last `=`.
- Branch coverage merges per line by most branches taken and seen, so the share
  is a lower bound. The small-change tolerance counts changed lines, not
  branches.
- Risky files without an index, or new files, use the top quartile of
  recency-weighted bug-fix weight among files with bug-fix history, and the
  report names the basis when rows differ.
- Path-scoped gates use the whole change's small-change tolerance, so a small
  slice of a big change is still judged. The headline names the failing gate.
- Path-scoped gates: the summary lists failing gates first, and GitHub gets an
  `::error::` per failing gate and a `::notice::` per informational gate below
  threshold. Changed files the report does not measure count apart as
  `unmeasured_file_count`. Editor, REST and agent views match the CI result
  when stored coverage was measured at the change's head and the config is
  valid, otherwise gates read `no_data` with invalid entries in
  `scope.config_errors`.
- A base report's files whose lines do not line up are left out with a count,
  and neither side may map under half its files.
