# Remediation assessment: Example client

Prepared with Repowise · 2027-02-10 · 1 repository (shop @)

Evidence: repowise <version>, stamp <stamp> · effort model: buckets (size points, no hours)

This report is evidence about code and components, gathered from the index. It is not a score of people: owners are counted, never ranked or named.

## Executive summary

| Backlog | Work packages | Quick wins | Critical risks open | At-risk hotspots | Code at risk |
|---|---|---|---|---|---|
| 10 size points | 5 | 0 | 3 | 0 | 100% |
| 6 units of work | across 3 phases | small, safe first changes | 1 live secret, 2 reached advisories | often changed, low health, a bug fix in 6 months | "Needs work" or "At risk", production NLOC |

A size point is a relative size, not hours. Each unit counts by its size: S 1, M 2, L 3, XL 5.

**What we found.** 6 units of work in 5 work packages across 2 components, and 80% of the effort sits in payments. 1 live credential and 2 reached vulnerable packages need containment first.

**Proposed first engagement**: phases 0 and 1, 3 work packages, 7 size points. A re-run against this document (`--baseline`) then shows each of their units closed or still open.

**Coverage**: 1 of 1 repository indexed. Main gap: shop: No coverage report ingested.

**Since baseline** (run 2): 1 resolved and verified, 1 removed with their file, 6 open, 0 new, 0 unknown.

| Package | Units resolved | Effort resolved |
|---|---|---|
| WP-04 | 2 of 2 | 4 of 4 size points |

| Repository | KPI | Before | After | Comparable |
|---|---|---|---|---|
| shop | health avg | 3 | 3.33 | yes |

**Roadmap**

| Phase | Packages | Effort |
|---|---|---|
| 0 Contain | 2 | 5 size points |
| 1 Quick wins and safety net | 1 | 2 size points |
| 2 Reduce risk where change happens | 0 | none |
| 3 Structural and knowledge | 2 | 3 size points |

## Estate portfolio

| Repository | NLOC | Health (avg / hotspots / worst) | At risk | Critical risks | At-risk hotspots | Test reach | Bus factor 1 critical | 90-day commits / authors | Backlog | Disposition |
|---|---|---|---|---|---|---|---|---|---|---|
| shop | 720 | 3.33 / n/a / 3 | 100% | 3 | 0 | 0% inferred | 1 | 3 / 1 | 6 units, 5 packages, 10 size points | contain |

**Disposition quadrant**

|  | Health below 7 | Health 7 or above |
|---|---|---|
| Active | Invest: none | Maintain: none |
| Quiet | Contain: shop | Leave: none |

Dispositions are placed on change activity and code health, not on business value. A firm may override one in its sizing profile, and the override is printed.

**Theme heat map** (effort and the worst risk level in each cell)

| Component | security | dependencies | complexity | performance | tests | knowledge |
|---|---|---|---|---|---|---|
| (root) | 2 size points, critical |  |  |  |  |  |
| payments |  | 3 size points, critical | 0 size points, low | 2 size points, low | 2 size points, low | 1 size point, low |

## Remediation roadmap

### Phase 0: Contain (5 size points)

| Package | Title | Effort | Depends on |
|---|---|---|---|
| WP-01 | Remove live secrets: small fixes (shop) | 2 size points | none |
| WP-02 | Upgrade vulnerable packages in payments (shop) | 3 size points | WP-01 (secrets first) |

### Phase 1: Quick wins and safety net (2 size points)

| Package | Title | Effort | Depends on |
|---|---|---|---|
| WP-03 | Add a test safety net in payments (shop) | 2 size points | WP-01 (secrets first) |

### Phase 2: Reduce risk where change happens

No work in this phase.

### Phase 3: Structural and knowledge (3 size points)

| Package | Title | Effort | Depends on |
|---|---|---|---|
| WP-04 | Reduce complexity in payments (shop) | closed | WP-01 (secrets first) |
| WP-05 | Spread knowledge in payments (shop) | 1 size point | WP-01 (secrets first) |
| WP-06 | Fix slow code paths in payments (shop) | 2 size points | WP-01 (secrets first) |

## Quick wins

No unit qualifies: small, high confidence, local and tested or safe to delete.

## Work packages

### WP-01 · Remove live secrets: small fixes (shop) · Phase 0

`wp-shop-small-fixes-security`

**Scope.** 2 units in 2 files. Lead finding: Rotate and remove the github token in README.md. Folded from 2 components.

**Files**: README.md (whole file), scripts/tool.py (whole file).

**Effort**: 2 size points

| Unit | What | Where | Size |
|---|---|---|---|
| ru_4c72a39a542e | Rotate and remove the github token in README.md | README.md (line 2) | S (1 secrets) |
| ru_f6474370a5cf | Rotate and remove the aws access key in scripts/tool.py | scripts/tool.py (line 3) | S (1 secrets) |

**Risk if not done**
- a credential in the working tree
- a credential in the working tree and in git history
- file health 3.0 of 10, in the at-risk band

**Depends on**: none

**Tests that protect it**: 0 test files reach these units.

**Agent-executable plans**: 0 of 2 units (0% of the effort).

**Done when** (checked by the next run):
- all 2 units resolved
- no new secret in these files

### WP-02 · Upgrade vulnerable packages in payments (shop) · Phase 0

`wp-shop-payments-dependencies` · owner team payments

**Scope.** 1 unit in 1 file. Lead finding: Upgrade requests 1.2.0 to 2.32.0.

**Files**: src/core.py (whole file).

**Effort**: 3 size points

| Unit | What | Where | Size |
|---|---|---|---|
| ru_88abdef18e33 | Upgrade requests 1.2.0 to 2.32.0 | src/core.py | L (3 semver distance) |

**Risk if not done**
- 2 advisory(ies) on requests, tier package_called
- 1 call site(s) in production code

**Depends on**: WP-01 (secrets first)

**Tests that protect it**: 0 test files reach these units.

**Agent-executable plans**: 0 of 1 units (0% of the effort).

**Done when** (checked by the next run):
- the unit resolved
- no reached advisory on these packages

### WP-03 · Add a test safety net in payments (shop) · Phase 1

`wp-shop-payments-tests` · owner team payments

**Scope.** 1 unit in 1 file and 1 function. Lead finding: Add tests for run in src/core.py (CCN 12).

**Files**: src/core.py (run).

**Effort**: 2 size points

| Unit | What | Where | Size |
|---|---|---|---|
| ru_35eb5b721922 | Add tests for run in src/core.py | src/core.py :: run (line 10) | M (20 basis paths) |

**Risk if not done**
- No risk evidence recorded.

**Depends on**: WP-01 (secrets first)

**Tests that protect it**: 0 test files reach these units.

**Agent-executable plans**: 0 of 1 units (0% of the effort).

**Done when** (checked by the next run):
- the unit resolved
- every target function reached by a test

### WP-04 · Reduce complexity in payments (shop) · Phase 3

`wp-shop-payments-complexity` · owner team payments

**Scope.** No unit of this package is open in this run.

### WP-05 · Spread knowledge in payments (shop) · Phase 3

`wp-shop-payments-knowledge` · owner team payments

**Scope.** 1 unit in 0 files. Lead finding: Spread knowledge of payments.

**Effort**: 1 size point

| Unit | What | Where | Size |
|---|---|---|---|
| ru_3d86f6659467 | Spread knowledge of payments |  | S (720 component nloc) |

**Risk if not done**
- one person is the primary owner of over half its files
- criticality high

**Depends on**: WP-01 (secrets first)

**Tests that protect it**: 0 test files reach these units.

**Agent-executable plans**: 0 of 1 units (0% of the effort).

**Done when** (checked by the next run):
- the unit resolved
- bus factor of the component at 2 or above

### WP-06 · Fix slow code paths in payments (shop) · Phase 3

`wp-shop-payments-performance` · owner team payments

**Scope.** 1 unit in 1 file and 1 function. Lead finding: Work on src/core.py (CCN 12).

**Files**: src/core.py (run).

**Effort**: 2 size points

| Unit | What | Where | Size |
|---|---|---|---|
| ru_284ca95f982e | Work on src/core.py | src/core.py :: run (line 10) | M (60 lines touched) |

**Risk if not done**
- No risk evidence recorded.

**Depends on**: WP-01 (secrets first)

**Tests that protect it**: 0 test files reach these units.

**Agent-executable plans**: 0 of 1 units (0% of the effort).

**Done when** (checked by the next run):
- the unit resolved
- no new performance finding in these files

## Per repository

### Component map and posture (shop)

Each component's health, catalog facts and ownership findings.

| Check | Score | Basis | Reason |
|---|---|---|---|
| `component-map` |  | declared | 3 component(s): 1 declared, 2 derived; 0 file(s) belong to none |
| `components` |  | measured | 3 component(s); ownership findings: 1, no declared owner: 2 |
| `component:payments` | 3.3 | measured | 6 file(s); health 3.33 over 6 scored file(s); 1 ownership finding(s) |
| `ownership:payments` | ? | unresolved | activity of 1 declared owner(s) (teams: payments) is unknown: no indexed commit matches them, so whether they still change this code cannot be checked |

Method: components declared in .repowise/components.yaml or catalog-info.yaml, else derived from workspace services, module pages or top-level directories, or the whole repo when those do not divide it.

Method: file health scores per component; ownership: declared owners (catalog spec.owner, CODEOWNERS, teams.yaml) against indexed commits in the 90 days before the newest one.

Method: NLOC-weighted average of file health scores (1-10); ownership: declared owners (catalog spec.owner, CODEOWNERS, teams.yaml) against indexed commits in the 90 days before the newest one.

Method: declared owners (catalog spec.owner, CODEOWNERS, teams.yaml) against indexed commits in the 90 days before the newest one.

- `component-map`
  - catalog file: .repowise/components.yaml
- `components`
  - no declared owner: scripts, tests
- `component:payments`
  - declared in .repowise/components.yaml
  - criticality: high
  - owning team: payments
  - critical_bus_factor_one: Criticality high, and one person is the primary owner of over half of its owned files.

### Hotspots (shop)

Files with high recent churn, counted per component.

| Check | Score | Basis | Reason |
|---|---|---|---|
| `hotspots` |  | measured | 0 hotspot file(s) across 0 component(s) |
| `hotspots:components` |  | measured | 3 component(s); no git history: 1, no hotspots: 2 |
| `hotspots:scripts` | ? | unresolved | no git history indexed for this component's files |

Method: files git history flags as hotspots (high recent churn), from the component rollups.

- `hotspots:components`
  - nothing to note: payments, tests

### Bus-factor exposure (shop)

How few people hold most of each component's files; counted, never named.

| Check | Score | Basis | Reason |
|---|---|---|---|
| `bus-factor` |  | measured | 3 component(s); bus factor 1: 2, unresolved: 1 |
| `bus-factor:payments` |  | measured | bus factor 1 |
| `bus-factor:scripts` | ? | unresolved | no file in this component has a known primary owner |

Method: fewest primary owners who together own over half the owned files.

- `bus-factor`
  - bus factor 1: tests
- `bus-factor:payments`
  - 5 of 6 file(s) have a known primary owner
  - 0 file(s) have a single owner
  - criticality: high

### Dead code (shop)

Unreachable files and unused exports by confidence tier.

| Check | Score | Basis | Reason |
|---|---|---|---|
| `dead-code` |  | inferred | 2 open finding(s), 17 line(s) where counted |
| `dead-code:high` |  | inferred | 1 finding(s) at high confidence |
| `dead-code:medium` |  | inferred | 1 finding(s) at medium confidence |
| `dead-code:low` |  | inferred | 0 finding(s) at low confidence |

Method: static reachability findings, open status, tiered by confidence.

- `dead-code`
  - unused_export: 2
- `dead-code:high`
  - High confidence (>=0.7): No references found in the codebase. Strong cleanup candidates — review (especially whole files and runtime-loaded files) before deleting.
- `dead-code:medium`
  - Medium confidence (0.4-0.7): Likely unused but may have indirect references. Review before deleting.
- `dead-code:low`
  - Low confidence (<0.4): Potentially used via dynamic imports or reflection. Investigate first.

### Test reach (shop)

Measured line coverage and inferred test reach, reported separately.

| Check | Score | Basis | Reason |
|---|---|---|---|
| `test-reach` | 0 | inferred | 0 of 7 production file(s) reached by a test |
| `line-coverage` | ? | unresolved | no coverage report is ingested; \`repowise coverage add\` ingests one |
| `test-reach:components` |  | inferred | 3 component(s); under half reached: 2, unresolved: 1 |
| `test-reach:tests` | ? | unresolved | health analysis has not recorded test pairing for these files |

Method: a test imports the file (directly or through a re-export barrel) or is named for it, the file holds inline tests, or a test reaches it in the call graph.

Method: NLOC-weighted line coverage from ingested coverage reports.

Method: per-component test reach and line coverage; figures in data.

Method: test pairing from health analysis.

- `test-reach:components`
  - nothing to note: payments, scripts

## Observations, not sized

Counted, not sized: the kind is below the precision bar on this stack, the language is in preview, the dead code is in a review tier, or coverage is only estimated.

| Theme | Kind | Reason | Count |
|---|---|---|---|
| complexity | god_class | unaudited | 1 |
| dead-code | unused_export | below bar | 1 |
| dependencies | unknown | unaudited | 1 |
| performance | io_in_loop | no next step | 1 |
| performance | io_in_loop | unaudited | 1 |
| security | eval_call | unaudited | 1 |
| security | hardcoded_password | unaudited | 1 |
| structure | split_file | unaudited | 1 |
| tests | untested_complexity | calls for refactor | 1 |
| tests | untested_complexity | unaudited | 1 |

## What the analysis could not see

Silence is not health: these are the limits of the evidence behind the backlog.

### shop

- files: 8
- languages: python: 8
- not parsed: languages: none; files: 0
- parse errors: 0
- parse error files: none
- zero symbol files: 0
- zero symbol sample: none
- excluded: generated: n/a; by type: basis: unresolved; reason: the index does not record which file types init excluded
- analyses unavailable: none
- languages without health: none
- languages without dead code: none
- dead code preview: none
- coverage report: ingested: no; files: 0; ingested at: n/a
- advisories: imported: no; imported at: n/a
- mainframe links: n/a

## Method appendix

### Unit rules

A unit is one piece of work read from stored findings: production code only (by code origin, a leaked provider key in any file), confidence high or medium, and a kind the finding precision table sizes for its language. Units group into work packages by repository, component and theme. A unit a reviewer marked false positive or acknowledged leaves the scope and stays counted.

### Finding precision table in force

Version 2 (bundled). An inferred kind is sized on a language family only at 95% precision or more on at least 50 labelled findings. Measured facts are sized wherever they are computed. Everything else is an observation.

| layer | kind | family | verdict | source | date | applied | precision | n |
|---|---|---|---|---|---|---|---|---|
| security | aws_access_key | * | sized | policy | 2026-12-16 | sized | n/a | n/a |
| security | github_token | * | sized | policy | 2026-12-16 | sized | n/a | n/a |
| security | * | * | observation | unaudited | n/a | observation | n/a | n/a |
| advisories | package_called | * | sized | policy | 2026-12-16 | sized | n/a | n/a |
| advisories | imported | * | sized | policy | 2026-12-16 | sized | n/a | n/a |
| advisories | unknown | * | observation | unaudited | n/a | observation | n/a | n/a |
| health | * | * | observation | unaudited | n/a | observation | n/a | n/a |
| refactoring | * | * | observation | unaudited | n/a | observation | n/a | n/a |
| performance | measured_hotspot | * | sized | measured | 2026-12-16 | sized | n/a | n/a |
| performance | * | * | observation | unaudited | n/a | observation | n/a | n/a |
| dead_code | * | python | observation | audit 2026-12 | 2026-12-16 | observation | 0.0 | 11 |
| coverage | * | * | sized | measured | 2026-12-16 | sized | n/a | n/a |
| test_reach | * | * | observation | unaudited | n/a | observation | n/a | n/a |
| ownership | * | * | sized | measured | 2026-12-16 | sized | n/a | n/a |

### Effort model

- Sizer: buckets
- Profile: buckets, sha256 n/a
- Calibration: none
- measure: size_points
- bucket weights: S: 1; M: 2; L: 3; XL: 5
- bucket ceilings: lines: S: 40; M: 150; L: 400; secrets: S: 1; M: 3; L: 10; sites: S: 1; M: 3; L: 10; semver distance: S: 1; M: 2; L: 3; basis paths: S: 5; M: 20; L: 40; component nloc: S: 5000; M: 20000; L: 50000
- grouping: max package: 40; min package: 2
- phase overrides: none
- disposition overrides: none

### Bases

- measured: counted from the code, its history or an ingested report.
- inferred: derived from the code graph or a pattern, sized only where the finding precision table clears it.

This report is evidence about code and components, gathered from the index. It is not a score of people: owners are counted, never ranked or named. Owners are counted, never named.

_Evidence: repowise <version>, stamp <stamp>_
