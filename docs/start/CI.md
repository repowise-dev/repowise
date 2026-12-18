# Repowise in CI

Use this page to add Repowise gates to a pull request pipeline and to run only
the tests a change needs. Gates judge a pull request on what the change adds,
not on the repository's past.

| Gate | Fails when | History needed |
|------|------------|----------------|
| `repowise coverage check` | tests did not run the changed lines (needs a coverage report) | merge-base with the target branch |
| `repowise coverage check --fail-under-branches P` | tests did not take the changed lines' branches (needs per-line branch data) | merge-base |
| `repowise coverage check --max-drop P` | project coverage fell more than P points (needs a report measured at the change's base) | merge-base |
| `repowise doc-drift --check` | docs name missing files, links or commands | none (full history only improves rename suggestions) |
| `repowise security check` | the change adds a secret or risky call | every commit of the change |
| `repowise health check` | the change adds complex, deeply nested, oversized or duplicated code | merge-base |
| `repowise risk --fail-above-percentile P` | the change is bigger and more spread out than P% of recent commits | recent commits to rank against (at least 8) |

- Gates need only git (no index, database, model or API key) and store nothing.
- Detail per layer: [test intelligence](../layers/TEST_INTELLIGENCE.md#patch-coverage-in-ci),
  [documentation drift](../layers/DOC_DRIFT.md#in-ci),
  [security](../layers/SECURITY.md#in-ci-repowise-security-check),
  [code health](../layers/CODE_HEALTH.md#in-ci-repowise-health-check),
  [change risk](../layers/CHANGE_RISK.md#in-ci).
- Not a gate, same pipeline: [selecting the tests a change needs](#selecting-the-tests-a-change-needs).

## What every gate does the same way

**Exit codes**

- `0`: passed, or nothing to judge.
- `1`: the change failed the gate.
- `2`: could not evaluate (not a git repository, unknown revision, no
  merge-base in a shallow clone, unreadable report or baseline, too few recent
  commits to rank against). A setup problem never reads as a pass. Fixes are in
  [When a gate exits 2](#when-a-gate-exits-2).

**Formats** (`--format`)

- `table` (default) for a terminal, `json` for scripts, `markdown` for a
  comment or artifact.
- `github` writes up to ten annotations on changed lines, a notice counting the
  rest, and the markdown report in the job summary.
- Doc drift, security and health also write `sarif` for code scanning and
  `gitlab` for a Code Quality issue list. A gate that cannot evaluate still
  prints `[]` in the `gitlab` format.

**The change being judged**

- Coverage, security, health and risk take a range such as `origin/main...HEAD`
  (what the branch did since it forked), `base..head`, or one commit.
- Without one they read the target branch from `GITHUB_BASE_REF`,
  `CI_MERGE_REQUEST_TARGET_BRANCH_NAME`, `CHANGE_TARGET` or
  `BITBUCKET_PR_DESTINATION_BRANCH`, else the remote's default branch.
- `risk` does that only with `--fail-above-percentile` or `--format markdown`
  or `github`. Otherwise no range means your uncommitted work, else `HEAD`.
- Doc drift takes no range. It checks the whole working tree.
- Per-CI variables, Azure Pipelines included, are in [GIT_HOSTS.md](GIT_HOSTS.md#ci-systems).

**History.** A shallow checkout has no merge-base, so gates exit `2` rather
than guess. Fetch full history (`fetch-depth: 0` on GitHub, `GIT_DEPTH: 0` on
GitLab) and the target branch as `origin/<branch>`.

## Adopting the gates on an existing repository

Coverage, security and health judge only what a change adds, so old untested
files and old findings never fail a new pull request. Doc drift checks the
whole tree, so a repository with drift needs a [baseline](#gate-on-documentation-drift) first.

- `--fail-on-baseline-growth` (input `fail-on-baseline-growth`) keeps a doc
  drift or security baseline shrink-only. The gate fails when the baseline
  lists a finding the base's baseline does not, so re-saving it cannot hide new
  findings. A baseline new in the change passes.
- The health gate reads `.repowise/health-rules.json` as the change's base has
  it, so a rule a change adds or loosens applies from the next change on.

## GitHub Actions

The repository is an action. It installs Repowise, runs every chosen gate, then
fails the step with `1` if any failed, else `2` if any could not evaluate.
Snippets below are `with:` lines for this workflow:

```yaml
on: pull_request
permissions:
  contents: read
jobs:
  repowise:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
        with:
          fetch-depth: 0
      - run: pytest --cov=src --cov-report=lcov:coverage/lcov.info
      - uses: repowise-dev/repowise@main   # pin a release tag in production
        with:
          checks: coverage,doc-drift,security,health,risk
          coverage-report: coverage/lcov.info
          coverage-fail-under: 80
          risk-fail-above-percentile: 95
```

- Pin a release tag, not `main`. `version:` pins the Repowise release.
- With a shallow checkout, the action fetches the history and target branch
  the gates need. `fetch-depth: 0` skips that.
- The action's steps run on Node 24, so a self-hosted runner needs version
  2.327.1 or newer.

| Input | Default | What it does |
|-------|---------|--------------|
| `checks` | `doc-drift,security` | Gates to run, separated by commas, spaces or newlines. Coverage, health and risk are opt-in. An unknown name exits `2`. |
| `version` | latest | Repowise version from PyPI. |
| `python-version` | `3.12` | Python to run it (3.11 or newer). |
| `working-directory` | `.` | Where to run from. |
| `base` | from the pull request | Range for coverage, security, health, risk and test selection. Empty reads the target branch, else the default branch. |
| `upload-sarif` | `false` | Upload findings to [code scanning](#code-scanning-sarif). |
| `comment` | `false` | Post one pull-request comment summarizing every gate, updated in place on each run. |
| `github-token` | `github.token` | Token the summary comment is posted with. A later run edits only the comment this token's account posted. |

Gate inputs are in each gate's section.

| Output | Holds |
|--------|-------|
| `coverage`, `doc-drift`, `security`, `health`, `risk` | each gate's exit code, empty when not run |
| `verdict` | `fail` when any gate failed or could not evaluate, `warn` when any passed with warnings, else `pass` |
| `sarif-dir` | the SARIF directory, when `upload-sarif` is on and a gate wrote findings |
| `impacted-tests` | runner arguments for the selected tests, or `:all` |
| `run-all-tests` | `false` only when that subset is safe alone, `true` otherwise (also when selection could not run) |

**Summary comment.** The job summary ends with a table of every gate and its
result. With `comment: true` the same table and each gate's findings go into
one pull-request comment that later runs edit, counting what a push resolved.
The job needs `pull-requests: write`. Each working directory keeps its own
comment.

**Without the action**, run each gate as a step after `pip install repowise`,
with `--format github` (commands as in [Other CI systems](#other-ci-systems)).
On a pull request the gates read `GITHUB_BASE_REF` themselves. A `push` event
has none, so pass the range, for example `"$BEFORE..$GITHUB_SHA"` with
`BEFORE: ${{ github.event.before }}` under `env:`.

## GitLab

Include the template and set variables for the gates you use:

```yaml
include:
  - remote: https://raw.githubusercontent.com/repowise-dev/repowise/main/ci/gitlab/repowise.gitlab-ci.yml
  # or a committed copy, when GitLab cannot reach GitHub:
  # - local: ci/repowise.gitlab-ci.yml

variables:
  REPOWISE_COVERAGE_REPORT: coverage/lcov.info
  REPOWISE_COVERAGE_FAIL_UNDER: "80"

repowise-coverage:
  needs: [test]   # the job that writes the report as an artifact
```

Each job logs its markdown report and keeps it as an artifact. Override
`image`, `rules` or `needs` in your own file.

| Job | Runs on | Code Quality report |
|-----|---------|---------------------|
| `repowise-coverage` | merge requests, when `REPOWISE_COVERAGE_REPORT` is set | none |
| `repowise-doc-drift` | every merge request | `gl-code-quality-doc-drift.json` |
| `repowise-security` | every merge request | `gl-code-quality-security.json` |
| `repowise-health` | merge requests, when `REPOWISE_HEALTH: "true"` | `gl-code-quality-health.json` |
| `repowise-risk` | merge requests, when `REPOWISE_RISK_FAIL_ABOVE_PERCENTILE` is set | none |
| `repowise-impacted-tests` | merge requests, when `REPOWISE_IMPACTED_TESTS: "true"` | none |
| `repowise-code-quality` | the default branch, never fails the pipeline | `gl-code-quality-doc-drift.json` |
| `repowise-note` | merge requests, when `REPOWISE_GITLAB_TOKEN` is set, never fails the pipeline | none |

- `REPOWISE_VERSION` pins the release. Gate variables are in each gate's table.
- The jobs install Repowise from PyPI (or your package mirror) and download
  nothing else.
- Report lists (`REPOWISE_COVERAGE_REPORT`, `REPOWISE_COVERAGE_BASE_REPORT`)
  are space separated and may hold globs and `path=prefix`. Repowise expands
  the globs, not the shell.
- Findings show in the merge request's Code Quality widget, even when the gate
  fails the job. `repowise-code-quality` publishes the default branch's doc
  drift report the widget compares against, so only new issues show as new.

**Merge request note.** Set `REPOWISE_GITLAB_TOKEN` and `repowise-note` posts
one note on the merge request with every gate that ran and its findings. Later
pipelines edit that note and count the findings a push resolved.

- **Token.** The CI job token cannot write notes. Create a project access token
  with the `api` scope and the Reporter role (a group or personal access token
  works too). A pipeline edits only a note its own token's user posted.
- **Variable.** Add it under Settings > CI/CD > Variables as
  `REPOWISE_GITLAB_TOKEN`, masked and unprotected, since merge request
  pipelines run on unprotected branches. Every job of such a pipeline can read
  it, so keep the token to one project and the Reporter role.
- **Self-managed GitLab** works the same way through `CI_API_V4_URL`.
- **Outside the template**, run `repowise ci-summary DIR --gate NAME=CODE ...
  --gitlab-note` after gates that ran with `REPOWISE_GATE_SUMMARY_DIR=DIR`
  and `--format markdown`. Outside a merge request pipeline it posts nothing.

<details><summary>Line coverage in the merge request diff</summary>

That comes from your test job, not Repowise. Write a Cobertura report and
declare it. The same `coverage.xml` can be your `REPOWISE_COVERAGE_REPORT`.

```yaml
test:
  script:
    - pytest --cov --cov-report=xml:coverage.xml
  artifacts:
    reports:
      coverage_report:
        coverage_format: cobertura
        path: coverage.xml
```

</details>

## Azure DevOps, Bitbucket and Jenkins

[`ci/repowise-gates.sh`](../../ci/repowise-gates.sh) runs the chosen gates,
prints each report to the log, and exits `1` if any failed, else `2` if any
could not evaluate. It reads the target branch from the CI and fetches it.
Commit it with the template for your CI:

| CI | Template | Pull-request comment | Test tab |
|----|----------|----------------------|----------|
| Azure Pipelines | [`ci/azure/repowise.azure-pipelines.yml`](../../ci/azure/repowise.azure-pipelines.yml) (steps template) | Thread, with `System.AccessToken` | `PublishTestResults@2` |
| Bitbucket Pipelines | [`ci/bitbucket/bitbucket-pipelines.yml`](../../ci/bitbucket/bitbucket-pipelines.yml) | Comment, with `REPOWISE_BITBUCKET_TOKEN` | `test-results/` is scanned automatically, and failed rules show on the run |
| Jenkins | [`ci/jenkins/Jenkinsfile`](../../ci/jenkins/Jenkinsfile) | Comment on Bitbucket Data Center, with a Secret text credential | `junit` step |

```yaml
# azure-pipelines.yml, run by a build validation branch policy
pool: {vmImage: ubuntu-latest}
steps:
  - template: ci/azure/repowise.azure-pipelines.yml
    parameters:
      checks: doc-drift security health
```

- **Settings.** The `checks` parameter on Azure, and `REPOWISE_CHECKS`
  elsewhere, picks the gates (default `doc-drift security`). Gate settings are the `REPOWISE_*` variables listed at the top
  of the script, named as in the GitLab template, set as pipeline or
  repository variables.
- **Test tab.** With a `.repowise/policies.yaml`, the script also runs
  `repowise check` and writes JUnit XML to `test-results/repowise-check.xml`,
  so each policy rule shows as a test. The pull-request comment lists the
  gates `REPOWISE_CHECKS` ran, not the policy rules. Start from the
  [policy pack](#a-starter-quality-gate-policy).
- **Agents** need bash, git and Python 3.11 or newer on Linux or macOS.

### Azure DevOps

- **Thread.** One pull-request thread lists every gate, and later runs edit it
  and count the findings a push resolved. It is posted closed, so a
  comment-resolution policy never waits on it. Outside an Azure Repos
  pull-request build nothing is posted.
- **Token.** The template maps `System.AccessToken` into the script. Its build
  service account needs Contribute to pull requests on the repository. A
  personal access token with the Code (read and write) scope, in a secret
  variable mapped to `REPOWISE_AZURE_TOKEN`, takes its place. A run edits only
  a thread its own token's account posted.
- **Azure DevOps Server** works the same way. The collection URL comes from
  the pipeline (`System.CollectionUri`), so an on-prem path such as
  `/tfs/DefaultCollection` needs no setting.
- **Outside the template**, run `repowise ci-summary DIR --gate NAME=CODE ...
  --azure-thread` after gates that ran with `REPOWISE_GATE_SUMMARY_DIR=DIR`
  and `--format markdown`.

### Bitbucket

- **Comment.** One pull-request comment lists every gate, and later builds
  edit it and count the findings a push resolved. A build edits only a comment
  its own token's account posted.
- **Token on Cloud.** Create a repository access token with the Pull requests:
  Write scope and add it as a secured repository variable named
  `REPOWISE_BITBUCKET_TOKEN`. Access tokens need no user name. An account API
  token works too, with the account's email in `REPOWISE_BITBUCKET_USER`.
- **Bitbucket Data Center** pull requests post from Jenkins or any other CI.
  The address comes from Jenkins' `CHANGE_URL`, or from
  `REPOWISE_BITBUCKET_PR_URL` elsewhere, and the comment goes to that server's
  REST API. Use an HTTP access token with repository write permission.
- **Outside the template**, run `repowise ci-summary DIR --gate NAME=CODE ...
  --bitbucket-comment` the same way.

### Other CI systems

Run `ci/repowise-gates.sh` with `REPOWISE_TARGET_BRANCH` set to the branch the
change merges into, or run the commands yourself and let the exit code fail
the build:

```bash
git fetch --no-tags origin "+refs/heads/$TARGET:refs/remotes/origin/$TARGET"
pip install repowise
repowise coverage check "origin/$TARGET...HEAD" --report coverage/lcov.info --fail-under 80
repowise doc-drift --check
repowise security check "origin/$TARGET...HEAD"
repowise health check "origin/$TARGET...HEAD"
repowise risk "origin/$TARGET...HEAD" --fail-above-percentile 95
```

`--format markdown` or `json` gives something to post.

## A starter quality-gate policy

[`ci/policies/quality-gate.yaml`](../../ci/policies/quality-gate.yaml) is a
`repowise check` policy for teams that want one quality and secrets gate:
no new secrets or risky calls at high severity, no new complex or duplicated
code, and a warning when edited documents point at missing files. A coverage
rule is included, commented out until the test job writes a report. Copy it to
`.repowise/policies.yaml`. Rule keys are in
[CONFIG.md](../reference/CONFIG.md#repowisepoliciesyaml).

## Air-gapped CI

The gates read only git, so a pipeline inside a closed network needs just the
package:

- **Install from a mirror.** pip reads `PIP_INDEX_URL`, so pointing it at an
  internal index (set on the agent or as a pipeline variable) installs
  Repowise with no other change. The templates download nothing else.
- **Commit the templates.** Copy `ci/repowise-gates.sh` and your CI's template
  into the repository, and on GitLab include a committed copy with `local:`
  instead of the `raw.githubusercontent.com` URL.
- **Jenkins** runs the target-branch fetch in a plain `sh` step, so the agent's
  git needs its own credentials for a private remote (an SSH agent or a
  credential helper).
- **Internal certificates.** A self-hosted Azure DevOps Server, Bitbucket
  Data Center or GitLab with an internal CA needs `SSL_CERT_FILE` pointing at
  that CA bundle for the pull-request comment.
- **Container images.** The Bitbucket and GitLab templates name
  `python:3.12`. Use the same image from your internal registry.

## Gate on coverage

The [shared workflow](#github-actions) shows the inputs in use.

| Input | GitLab variable | Flag / config key | What it does |
|-------|-----------------|-------------------|--------------|
| `coverage-report` | `REPOWISE_COVERAGE_REPORT` | `--report` / `coverage.paths` | Reports: path or glob, optionally `path=prefix`, one per line in the action. Unset: config, else discovery. |
| `coverage-fail-under` | `REPOWISE_COVERAGE_FAIL_UNDER` | `--fail-under` / `coverage.fail_under` | Minimum patch coverage percent. Unset reports without gating. |
| `coverage-min-coverable-lines` | `REPOWISE_COVERAGE_MIN_COVERABLE_LINES` | `--min-coverable-lines` / `coverage.min_coverable_lines` | [Small-change tolerance](#small-change-tolerance). |
| `coverage-fail-under-risky` | `REPOWISE_COVERAGE_FAIL_UNDER_RISKY` | `--fail-under-risky` / `coverage.fail_under_risky` | Minimum over [risky files](#risk-weighted-patch-coverage). |
| `coverage-fail-under-branches` | `REPOWISE_COVERAGE_FAIL_UNDER_BRANCHES` | `--fail-under-branches` / `coverage.fail_under_branches` | Minimum [branches taken](#branches-on-changed-lines) on changed lines. |
| `coverage-base-report` | `REPOWISE_COVERAGE_BASE_REPORT` | `--base-report` | Reports measured at the change's base ([project coverage](#project-coverage-and-coverage-outside-the-change)). |
| `coverage-max-drop` | `REPOWISE_COVERAGE_MAX_DROP` | `--max-drop` / `coverage.max_drop` | Most project coverage may fall, in points. Needs a base report or an index that stored coverage at the base. |

An empty input or unset variable falls back to the config key in
`.repowise/config.yaml` ([keys](../reference/CONFIG.md#the-coverage-block)).

### Small-change tolerance

Below `min_coverable_lines` changed executable lines, a miss reads "not
applied" and exits `0`, so one uncovered line in a two-line fix does not block
a merge. It counts only lines the report measures.

### Coverage reports per language

Reports must list every runnable line, including new files no test loads.
Otherwise those files read "not in report" and are left out.

| Stack | Produce the report | Pass |
|-------|--------------------|------|
| Python (pytest) | `pytest --cov=src --cov-report=lcov:coverage/lcov.info` (paths relative to the working directory) | `coverage/lcov.info` |
| Python (coverage.py) | `coverage lcov` or `coverage xml` after the run | `coverage.lcov`, `coverage.xml` |
| Go | `go test -coverprofile=coverage.out -coverpkg=./... ./...` (`-coverpkg` includes packages with no tests) | `coverage.out` |
| Java or Kotlin (Gradle) | `gradle test jacocoTestReport` with the XML report on | `build/reports/jacoco/test/jacocoTestReport.xml` |
| Java (Maven) | `mvn test jacoco:report` (`report-aggregate` for multi-module) | `target/site/jacoco/jacoco.xml` |
| JavaScript or TypeScript | `c8 --all --reporter=lcov`, or a runner's `lcov` reporter including every source file | `coverage/lcov.info` |
| Rust | `cargo llvm-cov --lcov --output-path coverage/lcov.info` | `coverage/lcov.info` |
| Salesforce Apex | `sf apex run test --code-coverage --result-format json --output-dir coverage` (lists only the classes and triggers the run touched) | `coverage/test-result-<run id>.json` (with the per-test map) |

- Several reports merge. A line any of them ran counts as run.
- Export a coverage.py `.coverage` database first. It is not a text report.
- When report paths do not line up with the repository (a build directory, a
  container path), set `coverage.strip_prefix` or `coverage.path_prefix`.
- No report path matching exits `2`. With more than half unmatched the gate
  suggests a prefix, and `repowise coverage add` stores nothing without
  `--allow-partial`.

### Monorepos and matrix jobs

`--report` and each `coverage-report` line take a glob relative to the working
directory (`artifacts/**/lcov.info`), and the matches merge.

- `**` skips dependency, cache and build directories and nested repositories.
- A missing literal path, or a glob matching nothing, exits `2`. List each
  shard on its own line to catch one missing shard.
- `coverage.paths` entries matching nothing are skipped.
- Give one report a prefix with `--report web/coverage/lcov.info=web`.
- In config, `paths` entries are globs relative to the repo root, or mappings:

```yaml
coverage:
  paths:
    - {path: "web/coverage/lcov.info", path_prefix: web}
    - "services/*/coverage.xml"
  ignore: ["**/*_pb2.py", "gen/"]   # gitignore syntax
```

- `coverage.ignore` drops matching changed files before measuring and matching
  report entries from `repowise coverage add` and indexing. Ignoring every
  entry exits `2`.
- Go coverprofiles name import paths. A module in a subdirectory maps to that
  directory from the checkout's `go.mod` files. A per-report prefix or
  `coverage.path_prefix` turns that off.

<details><summary>Matrix examples (GitHub Actions and GitLab)</summary>

Each shard uploads its report and the gate job downloads them all:

```yaml
jobs:
  test:
    strategy:
      matrix: {shard: [1, 2, 3]}
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
      - run: pytest tests/shard${{ matrix.shard }} --cov=src --cov-report=lcov:coverage/lcov.info
      - uses: actions/upload-artifact@v7
        with: {name: "coverage-${{ matrix.shard }}", path: coverage/lcov.info}
  coverage:
    needs: test
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
        with: {fetch-depth: 0}
      - uses: actions/download-artifact@v8
        with: {pattern: "coverage-*", path: artifacts}
      - uses: repowise-dev/repowise@main
        with:
          checks: coverage
          coverage-report: artifacts/**/lcov.info
```

On GitLab, give each parallel shard its own path:

```yaml
test:
  parallel: 3
  script: pytest tests/shard$CI_NODE_INDEX --cov=src --cov-report=lcov:coverage/$CI_NODE_INDEX/lcov.info
  artifacts:
    paths: [coverage/]

variables:
  REPOWISE_COVERAGE_REPORT: "coverage/**/lcov.info"

repowise-coverage:
  needs: [test]
```

</details>

### Path-scoped gates

`coverage.gates` judges parts of the repository separately, so a well-tested
package cannot carry an untested one. Each gate covers the changed files its
globs match.

```yaml
coverage:
  fail_under: 70                # the whole change
  gates:
    - name: api
      paths: ["/services/api/"]
      fail_under: 85
    - name: web
      paths: ["/apps/web/", "!/apps/web/generated/"]
      fail_under: 60
    - name: scripts
      paths: ["/scripts/"]
      fail_under: 50
      informational: true       # reported, never fails
```

| Key | What it does |
|-----|--------------|
| `name` | Required, unique. |
| `paths` | Gitignore globs from the repo root. A leading `/` anchors (`/api/` top-level only, `api/` anywhere), and `!` excludes. |
| `fail_under` | Percent 0-100. Without it the gate is reported but judges nothing. |
| `informational` | Reported, never fails. |

- A file matching several gates counts in each.
- The change fails if the whole-change gate or any non-informational gate
  fails, and the headline names the failing gate.
- The small-change tolerance is the whole change's, so a small slice of a big
  change is still judged.
- An unusable entry (missing or repeated name, no paths, `fail_under` outside
  0-100, an unknown key) exits `2` naming it.
- Run `coverage check` once over combined reports, not per job, or each job
  judges a fragment ([matrix jobs](#monorepos-and-matrix-jobs)).
- Gates live in committed config, so the Action and GitLab template take no
  input for them.

`repowise coverage suggest-gates` (or `--format json`) proposes gates from
CODEOWNERS, top-level packages and, when indexed, graph communities. It prints
YAML to paste below `coverage:`, writes nothing and sets no `fail_under`.

### Risk-weighted patch coverage

The report lists the riskiest changed files first, with a "Risk" column. A
file is risky when the index marks it a hotspot or bug magnet, or, without an
index, when it is in the top quartile of recent bug-fix weight. With an index,
annotations name a test to extend.

`--fail-under-risky` gates the risky files' changed lines alone, with the same
small-change tolerance. No risky file reads `no_data` and exits `0`. A shallow
clone, or a file whose risk could not be read, exits `2` unless another gate
already failed.

### Branches on changed lines

With per-line branch data (lcov `BRDA`, Cobertura `condition-coverage`, JaCoCo
branch counters, Clover `cond`) the check adds "Branches on changed lines" and
flags lines with a branch never taken.

- Line and branch coverage are reported side by side, never blended.
- No changed line with branches reads "not measured" and exits `0`.
- No branch data (Go coverprofile, coverage.py without `--branch`) exits `2`
  under the flag or input unless another gate failed. From the config key it is
  only a note.

### Project coverage and coverage outside the change

Patch coverage misses deleted tests or code paths others used. With a base
report, the check adds project coverage at base and head, and lists files whose
coverage changed outside the change, with the test or dependent that explains it.

```bash
repowise coverage check origin/main...HEAD --report coverage/lcov.info \
  --base-report base/lcov.info --max-drop 0.5
```

- The small-change tolerance does not apply to `--max-drop`.
- Measure the base report at the merge-base (`A` for `A..B`), the same way as
  the head (same reports, same `coverage.ignore`).
- An unusable base exits `2` under `--max-drop` or `--base-report`. From
  `coverage.max_drop` alone it is a note.

<details><summary>Base reports on GitHub Actions and GitLab</summary>

GitHub Actions, one job on default-branch pushes and pull requests,
`fetch-depth: 0`:

```yaml
- run: pytest --cov=src --cov-report=lcov:coverage/lcov.info
- if: github.event_name == 'push'
  run: mkdir -p base-coverage && cp coverage/lcov.info base-coverage/
- if: github.event_name == 'push'
  uses: actions/cache/save@v6
  with: {path: base-coverage, key: "coverage-${{ github.sha }}"}
- if: github.event_name == 'pull_request'
  id: merge-base
  run: echo "sha=$(git merge-base "origin/$GITHUB_BASE_REF" HEAD)" >> "$GITHUB_OUTPUT"
- if: github.event_name == 'pull_request'
  id: base
  uses: actions/cache/restore@v6
  with: {path: base-coverage, key: "coverage-${{ steps.merge-base.outputs.sha }}"}
- if: github.event_name == 'pull_request'
  uses: repowise-dev/repowise@main
  with:
    checks: coverage
    coverage-report: coverage/lcov.info
    # Only when the base's report was found; a missing file exits 2.
    coverage-base-report: ${{ steps.base.outputs.cache-hit == 'true' && 'base-coverage/lcov.info' || '' }}
    coverage-max-drop: ${{ steps.base.outputs.cache-hit == 'true' && '0.5' || '' }}
```

GitLab uses the target branch's latest `test` artifact only when it was
measured at the merge-base. Otherwise the check runs without a base:

```yaml
test:
  script:
    - pytest --cov=src --cov-report=lcov:coverage/lcov.info
    - echo "$CI_COMMIT_SHA" > coverage/commit.txt
  artifacts: {paths: [coverage/]}

repowise-coverage:
  needs: [test]
  before_script:
    - !reference [.repowise, before_script]
    - |
      url="$CI_API_V4_URL/projects/$CI_PROJECT_ID/jobs/artifacts/$CI_MERGE_REQUEST_TARGET_BRANCH_NAME/download?job=test"
      if curl -sfL --header "JOB-TOKEN: $CI_JOB_TOKEN" -o base.zip "$url" \
        && python -m zipfile -e base.zip base \
        && [ "$(cat base/coverage/commit.txt)" = \
             "$(git merge-base "origin/$CI_MERGE_REQUEST_TARGET_BRANCH_NAME" HEAD)" ]; then
        export REPOWISE_COVERAGE_BASE_REPORT=base/coverage/lcov.info
        export REPOWISE_COVERAGE_MAX_DROP=0.5
      fi
```

</details>

## Gate on documentation drift

```yaml
checks: doc-drift
doc-drift-baseline: .doc-drift-baseline.json
```

| Input | GitLab variable | Flag | What it does |
|-------|-----------------|------|--------------|
| `doc-drift-baseline` | `REPOWISE_DOC_DRIFT_BASELINE` | `--baseline` | Committed baseline. Only findings it lacks fail. |
| `fail-on-baseline-growth` | none | `--fail-on-baseline-growth` | [Shrink-only baseline](#adopting-the-gates-on-an-existing-repository), for doc drift and security. Default `false`. |

Record existing drift once, then pass `--baseline`:

```bash
repowise doc-drift --check --write-baseline .doc-drift-baseline.json
git add .doc-drift-baseline.json
```

- Without a baseline, `--since auto` judges only documents the change edits and
  documents naming files it deletes or renames (needs `fetch-depth: 0`).
- `--kind symbol` adds function and class names a document mentions. It needs
  an index and exits `2` without one.
- Doc drift reads `git blame`, so use `fetch-depth: 0`.

## Gate on security

```yaml
checks: security
security-fail-on: med
```

| Input | GitLab variable | Flag | What it does |
|-------|-----------------|------|--------------|
| `security-fail-on` | `REPOWISE_SECURITY_FAIL_ON` | `--fail-on` | Lowest failing severity: `high` (default), `med`, `low`. |
| `security-baseline` | `REPOWISE_SECURITY_BASELINE` | `--baseline` | Committed baseline. Only findings it lacks fail. |

- Accept a deliberate finding (a documented test key) by running
  `repowise security check --write-baseline .security-baseline.json` on that
  change, then passing `--baseline`.
- Silence one false positive with a `repowise-security-ignore` comment
  ([details](../layers/SECURITY.md#silencing-one-finding-repowise-security-ignore)).

## Gate on code health

```yaml
checks: health
health-fail-at: medium
```

| Input | GitLab variable | Flag | What it does |
|-------|-----------------|------|--------------|
| `health-fail-on` | `REPOWISE_HEALTH_FAIL_ON` | `--fail-on` | `introduced` (default, findings the change wrote) or `worsened` (also findings it made worse). |
| `health-fail-at` | `REPOWISE_HEALTH_FAIL_AT` | `--fail-at` | Lowest failing severity: `medium`, `high` (default), `critical`. |

Findings that do not fail warn. On GitLab, set `REPOWISE_HEALTH: "true"`.
With `--format github`, each failing annotation ends in a fix hint, and a
failing run names the `repowise health check` command that reproduces it
locally.

### Before an agent commits or pushes

`repowise hook health-gate install` runs the same check when Claude Code runs
`git commit` (on the staged change) or `git push` (on `@{u}...HEAD`, else the
default branch's merge-base) in this repo, and blocks the command when the gate
fails. It is off by default, and `init` and `upgrade` never turn it on.
Anything that stops the check from running within 20 s lets the command
through. `repowise hook health-gate uninstall` turns it off.

## Gate on change risk

The [shared workflow](#github-actions) shows the input in use.

| Input | GitLab variable | Flag | What it does |
|-------|-----------------|------|--------------|
| `risk-fail-above-percentile` | `REPOWISE_RISK_FAIL_ABOVE_PERCENTILE` | `--fail-above-percentile` | Fail above this percentile of recent commits. Empty reports the rank only. The GitLab job runs only when set. |

This is a size-and-spread gate, not a bug predictor. At percentile P roughly
(100 - P)% of changes fail by construction. A failure asks for a split or a
second reviewer, and no baseline accepts it.

## Code scanning (SARIF)

```yaml
permissions:
  contents: read
  security-events: write
  actions: read          # private repositories only
# ...
        with:
          checks: doc-drift,security,health
          upload-sarif: true
```

- Doc drift, security and health findings appear in the Security tab and on the
  pull request diff.
- A fork's pull request has a read-only token, so the upload is skipped with a
  warning and the gates still decide the check.
- A gate that could not evaluate writes no SARIF file.

## Selecting the tests a change needs

`repowise impacted-tests --format args` prints one line of runner arguments,
or `:all` when any part of the answer is unknown, with reasons on stderr.

- It needs an index cached from the default branch. A per-test coverage map
  (`repowise coverage add`) makes it more precise.
- It exits `0` for a subset or everything, and `2` only when it cannot read the
  change or the `tests.*` config.
- **Branch on the run-all flag, never on `:all`.** Jest and vitest read `:all`
  as a pattern and run nothing.

| Input | GitLab variable | Flag | What it does |
|-------|-----------------|------|--------------|
| `impacted-tests` | `REPOWISE_IMPACTED_TESTS` | none | Default `false`. Select tests and set the `impacted-tests` and `run-all-tests` outputs. |
| `impacted-tests-runner` | `REPOWISE_IMPACTED_TESTS_RUNNER` | `--runner` | `auto` (default), `pytest`, `go`, `jest` or `files`. |

The action and GitLab job first run `repowise update --index-only` on a
restored index. If that fails, or selection cannot run, the answer is to run
everything with the reason, and the step still passes.

<details><summary>Workflows: cache the index and branch on the outputs</summary>

GitHub Actions. With `checks: ""` the action runs no gate.

The index workflow saves the index twice per default-branch commit, as
`repowise-<sha>-early` right after it builds and `repowise-<sha>-full` once the
per-test map is added. The restore keys prefer full, then early, then the
newest older index. GitHub evicts entries unused for 7 days or past the
repository's 10 GB cache limit.

```yaml
# .github/workflows/repowise-index.yml
on: {push: {branches: [main]}}
jobs:
  index:
    runs-on: ubuntu-latest
    # No background writer left in .repowise while the cache saves it.
    env: {REPOWISE_COMMIT_HEALTH_BACKGROUND: "0"}
    steps:
      - uses: actions/checkout@v7
        with: {fetch-depth: 0}
      - uses: actions/cache/restore@v6
        with:
          path: .repowise
          key: repowise-${{ github.sha }}-full
          restore-keys: |
            repowise-${{ github.sha }}-
            repowise-
      - run: pip install repowise
      - run: if [ -f .repowise/state.json ]; then repowise update --index-only; else repowise init --yes --no-prose; fi
      - uses: actions/cache/save@v6
        with: {path: .repowise, key: "repowise-${{ github.sha }}-early"}
      # The per-test map: your test command with per-test contexts (pytest-cov).
      - run: pytest --cov --cov-context=test
      - run: repowise coverage add .coverage
      - uses: actions/cache/save@v6
        with: {path: .repowise, key: "repowise-${{ github.sha }}-full"}
```

```yaml
# in the pull request workflow
- uses: actions/checkout@v7
  with: {fetch-depth: 0}
- uses: actions/cache/restore@v6
  with:
    path: .repowise
    key: repowise-${{ github.event.pull_request.base.sha }}-full
    restore-keys: |
      repowise-${{ github.event.pull_request.base.sha }}-
      repowise-
- id: select
  uses: repowise-dev/repowise@main
  with: {checks: "", impacted-tests: true, impacted-tests-runner: pytest}
- if: steps.select.outputs.run-all-tests != 'false'
  run: pytest
- if: steps.select.outputs.run-all-tests == 'false' && steps.select.outputs.impacted-tests != ''
  env: {TESTS: "${{ steps.select.outputs.impacted-tests }}"}
  run: eval "pytest $TESTS"
```

A skipped or failed step leaves `run-all-tests` empty, so `!= 'false'` runs
everything.

GitLab. `repowise-impacted-tests` writes the arguments to `impacted-tests.txt`
and `RUN_ALL_TESTS` to a dotenv report. GitLab keeps one cache entry under a
fixed key, so `repowise-index` saves the index as it builds and
`repowise-per-test-map` adds the map after the tests and saves it again.

```yaml
variables:
  REPOWISE_COMMIT_HEALTH_BACKGROUND: "0"  # no background writer in .repowise while the cache saves

repowise-index:
  image: python:3.12
  variables: {GIT_DEPTH: "0"}
  script:
    - pip install repowise
    - if [ -f .repowise/state.json ]; then repowise update --index-only; else repowise init --yes --no-prose; fi
  cache: {key: repowise-index, paths: [.repowise/], policy: pull-push}
  artifacts: {paths: [.repowise/], expire_in: 1 day}
  rules:
    - if: $CI_COMMIT_BRANCH == $CI_DEFAULT_BRANCH

# After a default-branch test job that runs `pytest --cov --cov-context=test`
# and keeps `.coverage` as an artifact.
repowise-per-test-map:
  image: python:3.12
  stage: .post
  needs: [repowise-index, test]
  script:
    - pip install repowise
    - repowise coverage add .coverage
  cache: {key: repowise-index, paths: [.repowise/], policy: push}
  rules:
    - if: $CI_COMMIT_BRANCH == $CI_DEFAULT_BRANCH

repowise-impacted-tests:
  cache: {key: repowise-index, paths: [.repowise/], policy: pull}

test:
  needs: [{job: repowise-impacted-tests, optional: true}]
  script:
    - |
      if [ "${RUN_ALL_TESTS:-}" != "false" ]; then pytest
      elif [ -n "$(cat impacted-tests.txt 2>/dev/null)" ]; then eval "pytest $(cat impacted-tests.txt)"
      fi
```

</details>

### Options

Full flag reference: [CLI_REFERENCE.md](../reference/CLI_REFERENCE.md#repowise-impacted-tests-revspec).

| Option | What it does |
|--------|--------------|
| no range | CI: the pull request's change. Locally: staged changes. |
| `--runner pytest`, `go`, `jest` | Only that runner's tests, `tests.always_run` included. Several languages need one job per runner, and left-out tests are listed under `left_out` in JSON. |
| `--runner files` | Every test. |
| `--prioritize` | The whole suite, selection first, so a job runs the head with `-x` and the rest after. It skips nothing. |
| `--explain <test>` | Why one test was or was not selected. JSON adds it as `explain`. |
| `tests.full_run_on` | Gitignore patterns that run everything when a changed path matches. |
| `tests.always_run` | Appended to every selection as written, for the runner of each entry's language. |

### What runs everything

Selection fails closed, so anything it cannot vouch for runs the whole suite,
and the reasons say why. The common causes:

- an empty change
- a build, CI, Docker or tool config file, root-level config, a dependency
  lockfile or manifest no narrower scope covers, `.repowise/config.yaml`, or a
  path `tests.full_run_on` matches
- a non-code file in a test tree, or a test helper no test imports
- a changed or deleted file with no known test, or only a filename guess
- a missing or unreadable index, an index too far behind the change's base, or
  a per-test map at its row cap

The full rules are in
[architecture/ci.md](../architecture/ci.md#test-selection-rules).

### What a changed file selects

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

### Ceilings and expectations

- Not seen: a test globbing docs or templates in another package, on the JVM
  and .NET a same-package test linked only by an unresolved call, or a test
  reaching the change through a string-loaded plugin, a child process in a
  shared helper, or another language. List those in `tests.always_run` and run
  the full suite on the default branch.
- The subset is only as small as the code is loosely coupled. On a tightly
  coupled repository the graph alone can pick most test files. Real savings need a
  per-test map measured at the change's base or head. With one, a changed
  Python file runs the tests that ran the changed functions
  ([details](../architecture/test-intelligence.md#module-level-changes)).

## When a gate exits 2

- "Could not diff ...: ... A shallow CI clone needs the base branch and enough history for a merge-base": fetch full history.
- "Could not tell which branch this change targets. Pass REVSPEC, e.g. origin/main...HEAD.": fetch the target branch, or pass the range.
- "No coverage report found. Pass one with --report ...": pass `--report`, or set `coverage.paths`.
- "--report ...: no coverage report matches ...": fix the path or glob, or upload the report from the test job.
- "coverage.gates[N] ...: ...": fix that entry of `coverage.gates`.
- "All N report entries match coverage.ignore, so nothing is left to measure.": narrow `coverage.ignore`.
- "No report path matched a file in this repository.": set `coverage.strip_prefix` or `coverage.path_prefix`.
- "cannot read baseline ..." or "baseline ... is not valid JSON": commit the file, or drop `--baseline`.
- "Only N recent commits could be sampled; ranking a change needs at least 8." (risk): fetch full history.
- "The change-risk gate ranks the change against recent commits, and --baseline 0 turns that off.": drop `--baseline 0`.
- "The risky-file gate reads bug-fix history, and this clone is shallow.": fetch full history.
- "Could not read the risk of N changed files, so the risky-file gate cannot run.": fetch full history, or index the repository.
- "The coverage report has no per-line branch data, so --fail-under-branches cannot be judged.": turn on branch coverage, or drop the flag.
- "The stored coverage predates per-line branch data ...": re-run `repowise coverage add` with the report.
- "The max-drop gate needs coverage measured at the change's base ...": pass `--base-report`, or ingest a report at the base commit.
- "Project coverage cannot be compared ...": measure base and head the same way (same full reports, same `coverage.ignore`).
- "Base report: No report path matched a file in this repository.": the base report must name files the base commit tracked. Check its prefix.
