# Remediation assessment: Example client

Prepared with Repowise · 2027-02-10 · 1 repository (shop @)

Evidence: repowise <version>, stamp <stamp> · effort model: buckets (size points, no hours)

This report is evidence about code and components, gathered from the index. It is not a score of people: owners are counted, never ranked or named.

## Executive summary

| Backlog | Work packages | Quick wins | Live secrets | Reached advisories | At-risk hotspots | Code at risk |
|---|---|---|---|---|---|---|
| 8 size points | 4 | 0 | 1 | 2 | 0 | 100% |
| 4 units of work | across 3 phases | small, safe first changes | provider keys in the working tree | known vulnerabilities the code calls or imports | often changed, health below 4, a bug fix in 6 months | "Needs work" or "At risk", scored production NLOC |

A size point is a relative size, not hours. Each unit counts by its size: S 1, M 2, L 3, XL 5.

**Terms.** Health is a file score from 1 to 10, where 10 is best. Hotspots are the files changed most often, and hotspot health is their health weighted by size. NLOC counts lines of code without blank lines or comments. CCN (cyclomatic complexity) counts the paths through a function. Bus factor is the fewest people who together own over half of a component's files. Test reach and line coverage are percentages of production files and lines.

**What we found.** 4 units of work in 4 work packages across 1 component, and 100% of the effort in size points sits in payments. Of the files to work on, the lowest health is in src/core.py (component payments): 5.0 of 10. 1 live credential and 2 reached advisories need containment first. Check the credentials by hand: they are observations, in no work package.

**Proposed first engagement**: phases 0 and 1, then the top of phase 3 by risk and change frequency, 3 work packages (WP-01 Upgrade vulnerable packages in payments, WP-02 Add a test safety net in payments, WP-04 Fix slow code paths in payments), 7 size points. A re-run against this document (`--baseline`) then shows each of their units as resolved, still open, withdrawn by a mark, or not assessed.

**Coverage**: 1 of 1 repository indexed. Main gap: shop: No coverage report ingested.

**Since baseline** (run 2): 1 resolved and verified, 2 removed with their file, 4 open, 0 new, 0 unknown. Resolved means the finding is gone from code that changed, or its plan's payoff was measured. It does not replace the client's own build and regression run.

| Package | Units resolved | Effort resolved |
|---|---|---|
| WP-02 | 1 of 2 | 2 of 4 size points |
| WP-05 | 2 of 2 | 4 of 4 size points |

| Repository | KPI | Before | After | Comparable |
|---|---|---|---|---|
| shop | average health | 3.0 of 10 | 3.3 of 10 | yes |

**Roadmap**

| Phase | Packages | Effort |
|---|---|---|
| 0 Contain | 1 | 3 size points |
| 1 Quick wins and safety net | 1 | 2 size points |
| 2 Reduce risk where change happens | 0 | none |
| 3 Structure, knowledge and low-change areas | 2 | 3 size points |

## Estate portfolio

| Repository | NLOC | Health of 10 (avg / hotspots / worst) | At risk | Critical risks | At-risk hotspots | Test reach | Bus factor 1 critical | Commits / authors, last 90 indexed days | Backlog | Disposition |
|---|---|---|---|---|---|---|---|---|---|---|
| shop | 720 | 3.33 / n/a / 3 | 100% | 3 | 0 | 0% inferred | 1 | 3 / 1 | 4 units, 4 packages, 8 size points | contain |

**Disposition quadrant**

|  | Hotspot health below 7 of 10 | Hotspot health 7 of 10 or above |
|---|---|---|
| Active | Invest: none | Maintain: none |
| Quiet | Contain: shop | Leave: none |

A repository with no scored hotspot is placed by its average health.

Dispositions are placed on change activity and code health, not on business value. A firm may override one in its sizing profile, and the override is printed.

**Theme heat map** (effort and the worst risk level in each cell)

| Component | dependencies | performance | tests | knowledge |
|---|---|---|---|---|
| payments | 3 size points, critical | 2 size points, low | 2 size points, low | 1 size point, low |

## Remediation roadmap

### Phase 0: Contain (3 size points)

| Package | Title | Effort | Depends on |
|---|---|---|---|
| WP-01 | Upgrade vulnerable packages in payments | 3 size points | none |

### Phase 1: Quick wins and safety net (2 size points)

| Package | Title | Effort | Depends on |
|---|---|---|---|
| WP-02 | Add a test safety net in payments | 2 size points | none |

### Phase 2: Reduce risk where change happens

No work in this phase.

### Phase 3: Structure, knowledge and low-change areas (3 size points)

| Package | Title | Effort | Depends on |
|---|---|---|---|
| WP-03 | Spread knowledge in payments | 1 size point | none |
| WP-04 | Fix slow code paths in payments | 2 size points | none |
| WP-05 | Reduce complexity in payments | closed | WP-02 (tests first) |

## Quick wins

No unit qualifies: small, high confidence, local and tested or safe to delete.

## Work packages

### WP-01 · Upgrade vulnerable packages in payments · Phase 0

`wp-shop-payments-dependencies` · owner team payments · proposed first engagement

**Scope.** 1 unit in 1 file. Lead finding: Upgrade requests 1.2.0 to 2.32.0.

**Order in phase**: value 2 (1, plus one each for a hotspot, bug fixes in 6 months, and security or dependency work), 0 bug-fix commits in 6 months and 0 commits in 90 days over its files.

**Files**: src/core.py (whole file).

**Effort**: 3 size points

| Unit | What | Where | Size |
|---|---|---|---|
| ru_88abdef18e33 | Upgrade requests 1.2.0 to 2.32.0 | src/core.py | L (3 semver distance) |

**First steps**
- `ru_88abdef18e33`: Raise requests to 2.32.0 and run the tests that reach its call sites.

**Risk if not done**
- 2 advisory(ies) on requests, tier package_called
- 1 place(s) in production code import or call it

**Depends on**: none

**Schedule alongside**: WP-04 (both change src/core.py); WP-02 (both change src/core.py).

**Tests that protect it**: 0 test files reach these units. Missing: src/core.py, characterization tests first.

**Agent-executable plans**: 0 of 1 units (0% of the units' own effort).

**Done when**:
- its unit closed when this report is re-run against this one
- no reached advisory on these packages
- every target function reached by a test

### WP-02 · Add a test safety net in payments · Phase 1

`wp-shop-payments-tests` · owner team payments · proposed first engagement

**Scope.** 1 unit in 1 file and 1 function. Lead finding: Add tests for run in src/core.py (CCN 12).

**Order in phase**: value 1 (1, plus one each for a hotspot, bug fixes in 6 months, and security or dependency work), 0 bug-fix commits in 6 months and 0 commits in 90 days over its files.

**Files**: src/core.py (run).

**Effort**: 2 size points

| Unit | What | Where | Size |
|---|---|---|---|
| ru_35eb5b721922 | Add tests for run in src/core.py | src/core.py :: run (line 10) | M (12 basis paths) |

**Risk if not done**
- No risk evidence recorded.

**Depends on**: none

**Schedule alongside**: WP-01 (both change src/core.py); WP-04 (both change src/core.py).

**Tests that protect it**: 0 test files reach these units. Missing: src/core.py, characterization tests first.

**Agent-executable plans**: 0 of 1 units (0% of the units' own effort).

**Done when**:
- its unit closed when this report is re-run against this one
- every target function reached by a test

### WP-03 · Spread knowledge in payments · Phase 3

`wp-shop-root-knowledge`

**Scope.** 1 unit. Lead finding: Spread knowledge of payments. Folded from 1 component: payments.

**Order in phase**: value 1 (1, plus one each for a hotspot, bug fixes in 6 months, and security or dependency work), 0 bug-fix commits in 6 months and 0 commits in 90 days over its files.

**Effort**: 1 size point

| Unit | What | Where | Size |
|---|---|---|---|
| ru_3d86f6659467 | Spread knowledge of payments | component payments, 6 files | S (720 component nloc) |

**First steps**
- `ru_3d86f6659467`: Pair a second engineer on the next changes and record the design.

**Risk if not done**
- one person is the primary owner of over half its files
- criticality high

**Depends on**: none

**Tests that protect it**: not looked up.

**Agent-executable plans**: 0 of 1 units (0% of the units' own effort).

**Done when**:
- its unit closed when this report is re-run against this one
- a walkthrough of each component given by its current owner to at least one more engineer, with notes kept
- design notes for each component written and checked in beside its code
- a second engineer has made, and merged, a change in each component, reviewed by its owner
- bus factor of each component at 2 or above when this report is re-run

### WP-04 · Fix slow code paths in payments · Phase 3

`wp-shop-payments-performance` · owner team payments · proposed first engagement

**Scope.** 1 unit in 1 file and 1 function. Lead finding: Work on src/core.py (CCN 12).

**Order in phase**: value 1 (1, plus one each for a hotspot, bug fixes in 6 months, and security or dependency work), 0 bug-fix commits in 6 months and 0 commits in 90 days over its files.

**Files**: src/core.py (run).

**Effort**: 2 size points

| Unit | What | Where | Size |
|---|---|---|---|
| ru_284ca95f982e | Work on src/core.py | src/core.py :: run (line 10) | M (60 lines touched) |

**First steps**
- `ru_284ca95f982e`: Extract the loop body

**Risk if not done**
- No risk evidence recorded.

**Depends on**: none

**Schedule alongside**: WP-01 (both change src/core.py); WP-02 (both change src/core.py).

**Tests that protect it**: 0 test files reach these units. Missing: src/core.py, characterization tests first.

**Agent-executable plans**: 0 of 1 units (0% of the units' own effort).

**Done when**:
- its unit closed when this report is re-run against this one
- no new performance finding in these files
- the client's build and the regression scenarios agreed for these functions pass
- every target function reached by a test

### WP-05 · Reduce complexity in payments · Phase 3

`wp-shop-payments-complexity` · owner team payments

**Scope.** No unit of this package is open in this run.

## Per repository

### Component map and posture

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

### Hotspots

Files with high recent churn, counted per component.

| Check | Score | Basis | Reason |
|---|---|---|---|
| `hotspots` |  | measured | 0 hotspot file(s) across 0 component(s) |
| `hotspots:components` |  | measured | 3 component(s); no git history: 1, no hotspots: 2 |
| `hotspots:scripts` | ? | unresolved | no git history indexed for this component's files |

Method: files git history flags as hotspots (high recent churn), from the component rollups.

- `hotspots:components`
  - nothing to note: payments, tests

### Bus-factor exposure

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

### Dead code

Unreachable files and unused exports by confidence tier.

| Check | Score | Basis | Reason |
|---|---|---|---|
| `dead-code` |  | inferred | 2 open finding(s) to investigate, 17 line(s) where counted, each line once |
| `dead-code:high` |  | inferred | 1 finding(s) at high confidence |
| `dead-code:medium` |  | inferred | 1 finding(s) at medium confidence |
| `dead-code:low` |  | inferred | 0 finding(s) at low confidence |

Method: static reachability findings, open status, tiered by confidence.

- `dead-code`
  - unused_export: 2
  - Judged for Python: unreachable files, unused exports, zombie packages. Not judged: methods, fields and constants; other private symbols are withheld.
- `dead-code:high`
  - High confidence (>=0.7): No references found in the codebase. Strong cleanup candidates — review (especially whole files and runtime-loaded files) before deleting.
- `dead-code:medium`
  - Medium confidence (0.4-0.7): Likely unused but may have indirect references. Review before deleting.
- `dead-code:low`
  - Low confidence (<0.4): Potentially used via dynamic imports or reflection. Investigate first.

### Test reach

Measured line coverage and inferred test reach, reported separately.

| Check | Score | Basis | Reason |
|---|---|---|---|
| `test-reach` |  | inferred | 0%: 0 of 7 production file(s) reached by a test |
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
| dead-code | unused_export | unaudited | 1 |
| dependencies | unknown | unaudited | 1 |
| performance | io_in_loop | below bar | 1 |
| performance | io_in_loop | no next step | 1 |
| security | aws_access_key | below bar | 1 |
| security | eval_call | below bar | 1 |
| security | github_token | below bar | 1 |
| security | hardcoded_password | below bar | 1 |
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

A unit is one piece of work read from stored findings: production code only (by code origin, a provider key in any file), confidence high or medium, and a kind the finding precision table sizes for its language. Units group into work packages by repository, component and theme. A unit a reviewer marked false positive or acknowledged leaves the scope and stays counted. Complexity units come from the Fix first queue, which names the lead function of each file: further complex functions in a file already listed are not sized here, and the file's package is where they are found. Tests reach a file, not a function, and only tests the index reads count: integration and end-to-end suites outside it are not seen. Dead code is a list of candidates to review, not confirmed: dependency injection, views and reflection give false positives.

### Finding precision table in force

Version 2 (bundled). A kind is sized on a language family only at 95% precision or more on at least 50 labelled findings. A row marked measured or policy is sized without a sample: test coverage, ownership and profiled hotspots are counted facts. Everything else is an observation.

| layer | kind | family | verdict | precision | n | source | date | applied |
|---|---|---|---|---|---|---|---|---|
| security | aws_access_key | * | observation | 0.593 | 27 | audit 2026-12 | 2026-12-16 | observation |
| security | github_token | * | observation | 0.593 | 27 | audit 2026-12 | 2026-12-16 | observation |
| security | hardcoded_password | * | observation | 0.267 | 15 | audit 2026-12 | 2026-12-16 | observation |
| security | eval_call | * | observation | 0.652 | 23 | audit 2026-12 | 2026-12-16 | observation |
| advisories | package_called | pypi | sized | 1.0 | 63 | audit 2026-12 | 2026-12-16 | sized |
| advisories | imported | pypi | sized | 1.0 | 63 | audit 2026-12 | 2026-12-16 | sized |
| advisories | * | * | observation | n/a | n/a | unaudited | n/a | observation |
| health | * | * | observation | n/a | n/a | unaudited | n/a | observation |
| refactoring | * | * | observation | n/a | n/a | unaudited | n/a | observation |
| performance | measured_hotspot | * | sized | n/a | n/a | measured | 2026-12-16 | sized |
| performance | io_in_loop | * | observation | 0.333 | 12 | audit 2026-12 | 2026-12-16 | observation |
| dead_code | * | * | observation | n/a | n/a | unaudited | n/a | observation |
| coverage | * | * | sized | n/a | n/a | measured | 2026-12-16 | sized |
| test_reach | * | * | observation | n/a | n/a | unaudited | n/a | observation |
| ownership | * | * | sized | n/a | n/a | measured | 2026-12-16 | sized |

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

### Dispositions

A repository is active when its commits in the last 90 indexed days reach the estate median, and never fewer than 13 (one a week). Its health is hotspot health, or average health with no scored hotspot, and below 7 of 10 is low. Active and low is invest, active and healthy maintain, quiet and low contain, quiet and healthy leave. A repository with nothing in its backlog is never invest. A leave with 25% or more of its scored code at risk asks for a review of its business criticality.

This report is evidence about code and components, gathered from the index. It is not a score of people: owners are counted, never ranked or named.

_Evidence: repowise <version>, stamp <stamp>_
