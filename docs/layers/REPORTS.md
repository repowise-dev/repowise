# Components, policy and reports

Use this page to roll the index up to the parts of the codebase your
organisation owns, hold some changes to a higher bar, and write evidence
documents for people outside the team. Three layers do this.
**Components** name the parts of the codebase your organisation owns (a service,
a library, the payments module), so health, hotspots, bus factor, test reach,
dead code and changes all roll up to "the payments component" and not to a list
of files. **Change policy** holds some changes to a higher bar than others, with
rules that live next to the code. **Evidence reports** (`repowise report`) write
documents a team hands to someone else: an auditor, an acquirer, a board or a
migration committee.

All three are built from the local index. Nothing is sent anywhere.

## Quick start

```bash
repowise components list
repowise components ownership
repowise events --since 30d
repowise packages where log4j-core

repowise check main..HEAD

repowise report assessment --format html --out assessment.html
repowise report changes --since 2026-07-01 --format markdown --out q3-changes.md
repowise report inventory --format csv --out inventory.csv
repowise report remediation --workspace --format json --out remediation.json
repowise report --since-last
```

Components need no setup: with no declaration file, every repository has them
from the first index. A policy needs a `.repowise/policies.yaml`.

## Reading the results

### Components and ownership

#### Declaring components

Components follow the Backstage model (`Component`, `System`, `Group`). Declare them in
`.repowise/components.yaml`, or let Repowise read the `catalog-info.yaml` your developer
portal already uses. `repowise.dev/*` annotations add paths, criticality, tags and
business capability.

```yaml
apiVersion: backstage.io/v1alpha1
kind: Component
metadata:
  name: payments
  annotations:
    repowise.dev/paths: "services/payments/**"
    repowise.dev/criticality: critical
    repowise.dev/tags: "pci, customer-facing"
spec:
  type: service
  owner: group:default/payments-team
  lifecycle: production
```

With no file, components are derived from workspace services, module pages or
top-level directories. A repo those do not divide (every file at the root, or only
layout and test directories such as `src` and `test`) is one component named after
the repo. A full example is in
[examples/components](../../examples/components/components.yaml).

#### Declared owners against recent activity

Owners come from the catalog, CODEOWNERS (GitHub, and GitLab with sections) and an
optional `.repowise/teams.yaml`. `repowise components ownership` compares them with the
last 90 days of commits and flags a critical component with no active owner, an owner
with no recent changes on its files, a bus factor of 1 on a critical component, and a
catalog entry that claims no files. Findings name components and teams. Individuals
are counted, never named.

#### Changes over time

Every `init` and `update` stores a snapshot per component. What moved since the last
run becomes one of nine typed events: ownership shift, owner inactive, bus factor drop,
new hotspot, contract added, contract broken, decision stale, dead-code growth and test
reach drop. They are written as CloudEvents to `.repowise/events.jsonl` and listed by
`repowise events`. A re-drawn component never reads as its facts moving.

#### Packages

`repowise packages where <name>` lists where a third-party package is imported, with
the component, owner teams and reachability. `repowise packages export --format
cyclonedx` writes that usage as CycloneDX 1.6, and `repowise packages import` joins an
SBOM or advisory file you already have to the import sites. Nothing is fetched. See
[package usage](../reference/PACKAGE_USAGE.md).

### Change policy

Rules live in `.repowise/policies.yaml`, next to the code they govern, and
`repowise check` evaluates them against any change, locally or in CI.

```yaml
version: 1
rules:
  - name: payments-need-tests
    match:
      components: {tags: [pci]}
    when:
      reaching_tests: missing
    action: require_tests
  - name: no-silent-contract-breaks
    when:
      contract_break: true
    action: fail
  - name: no-new-secrets
    gate: security
    with: {fail_on: high}
    action: fail
```

A rule selects [components](#components-and-ownership) by name, tag or criticality,
then tests conditions over the change's [evidence checklist](CHANGES.md): provenance,
reaching tests, contract breaks, decisions crossed and bus factor. A rule can also wrap
an existing gate (`security`, `coverage`, `doc_drift` or `health`), which then runs
exactly as the command does on its own. There is no risk-score condition, so rules
rest on evidence you can check.

A condition whose evidence is not available, for example with no index, is reported
as not evaluated and never fires.

Actions are `warn`, `require_owner_review`, `require_tests` and `fail`. Only `fail`
exits 1. The others are reported in every format.

### Evidence reports

JSON is the canonical form, with Markdown, CSV and a self-contained HTML file that
opens offline.

| Report | What it holds | Typical reader |
|---|---|---|
| `report assessment` | Component posture, hotspots, bus factor, dead code by tier, test reach, contracts, governing decisions, provenance coverage, what moved in the last quarter and what the analysis could not see | Acquirer, board, platform lead, migration committee |
| `report changes` | Every change merged in a period: components and owning teams, review record, reaching tests, policy verdict, provenance and later outcome, with a period summary | Auditor reviewing change management (SOC 2 CC8.1, ISO 27001 A.8.32, PCI DSS 6.5) |
| `report inventory` | Components with owner teams, languages, entry points and the packages they import | Software inventory review (PCI DSS 6.3.2) |
| `report repo` | What Repowise found, most urgent first: each item with its path and line, a link into the app, an agent prompt and its status (`repowise mark`). Written by `init`, free | The developer who just indexed the repo, and their agent |
| `report estate` | A workspace's repos and services, the system map and architecture with the evidence behind them, contracts and the calls that reached no provider, health and churn per repo, the riskiest seams, where to start and what the analysis could not see in each repo | Platform lead, acquirer, team taking over an estate |
| `report remediation` | Units of work from stored findings, grouped into work packages with dependencies, quick wins, a phased roadmap, the estate portfolio with dispositions, and what the analysis could not see. Sized in size points, or in hours with a sizer plugin | Delivery lead, services firm scoping a remediation engagement |

In a workspace, `report assessment` and `report inventory` cover every repository.
`report estate` covers the workspace as one system, from what `repowise update --workspace`
stored.

#### The repo report

`init` writes it once, after the first index, to `.repowise/reports/` (the
baseline `first-look.json` and its exports `repo-report.md` and
`repo-report.html`), and names it in the finish panel (`--progress json`
carries a `report` object). `repowise report` (also
`report repo`, alias `report first-look`) opens it as a living report: each item
with its status, what is new since the first look and what was resolved.
`--format json` hands its items to an agent, `--prompt` prints the whole-report
agent prompt, and `--since-last` lists what was fixed since. Items one fix
covers are one item with every location. The Markdown and JSON exports carry
no prompts.

`repowise mark ID done|ack|false-positive|snooze` records an answer to one
item, in the stores the web app and `repowise next` read. `ack` and
`false-positive` need `--reason`. A security finding is never marked a false
positive there. Use a `repowise-security-ignore` comment on its line, or the
security baseline. The report's "Work through this report" prompt
(`repowise report --prompt`) lists the open items with their ids and asks the
agent to mark each one.

The wording comes from templates over the stored findings, with no model and no
cost. When a model is configured, it writes the wording once at `init`, and
again only when asked (`repowise report --llm`, which shows the cost first).
Later reads reuse that wording for each item whose facts have not changed.
`prose_source` in the JSON says who wrote the wording, when, and what it cost.

#### The remediation report

The remediation report turns stored findings into units of work. A unit is one
thing to fix, under one theme: `security`, `dependencies`, `complexity`,
`performance`, `structure`, `dead-code`, `tests` or `knowledge`. Each unit has
a stable `ru_` id built from the identity its source layer keeps across runs,
the measured facts behind it, a size (`S` to `XL` on a named driver such as
lines touched, lines removed or distinct secrets) and its status. Units come
from production code only, by each file's stored code origin. A secret is the
exception, because a leaked key leaks wherever it sits.

Whether a unit is sized or listed as an observation is decided by one table,
`finding_precision.yaml`, which ships with Repowise. Each row maps a source
layer, a kind and a language family (for an advisory, its package ecosystem) to
`sized` or `observation`. A kind is sized only when its row carries a labelled
sample with at least 95% precision on 50 or more findings. That holds for the
complexity markers on C#, Java, Python and Go, and for npm and PyPI advisories.
Test coverage, ownership and profiled hotspots with a next step are counted facts,
sized on any language. Leaked provider keys are observations. Those in the working
tree's code also count as critical risks. A
refactoring plan is attached to a unit only when its plan type is cleared for
the language. What is not sized is counted under `observations` by theme, kind
and reason.
`repowise mark` takes a unit id as it takes a repo report item id. The answer
goes to the same stored rows, so it shows in both reports. Run it in the
repository the unit belongs to. An id from a workspace report resolves there too.

`repowise report remediation` builds the document over a repository or every
workspace member. Units are sized by a sizer on the `remediation-sizer` seam.
The default, `buckets`, writes no hours. Packages and phases are counted in
size points (S 1, M 2, L 3, XL 5). A sizer plugin writes hours per unit and per
package, and packages then group in hours. A unit the sizer leaves without hours
is grouped at the run's own hours per size point, and Markdown marks every hour
total that misses a unit as partial. The `sizing` block records the sizer, its profile
and every value it used. JSON is the canonical document. Markdown, CSV and any
`remediation-renderer` plugin render that document and never read the index,
so `--from remediation.json` renders it on another machine. Each repository
also carries the `components`, `hotspots`, `bus-factor`, `test-reach` and
`dead-code` sections of the assessment report. Markdown prints test reach and line
coverage there as percentages, as everywhere else in the document.

The `dead-code` section counts open findings as candidates to investigate. Its line
total counts each line once, so an unused export inside an unreachable file adds
nothing to that file's lines. When every production code language of a repository is
one dead-code analysis leaves out, such as COBOL, the section reads "not analysed for
COBOL" with basis `unresolved`, never 0. Test reach does the same when no test reached
a file and none of the production languages has a test naming or layout convention.

#### What the analysis could not see

The `index-coverage` section (`estate-index-coverage` in the estate report)
lists what the index holds no evidence about: files in languages with no symbol
parser, files with parse errors, parsed files with no symbol, languages without
health scores or dead-code claims, and a missing coverage report or advisory
file. For COBOL and JCL it counts the files with a resolved link. What the index
does not record, such as file types excluded at init, reads `unresolved`.

#### Remediation portfolio and dispositions

The remediation report gives each repository one portfolio row: production
NLOC, health (average, hotspot and worst, NLOC-weighted over production code),
the share of scored production NLOC at Needs work or At risk, critical risks open (live
provider keys, advisories shown `package_called` or `imported`, and At risk hotspots
with a bug fix in about six months), test reach, bus factor 1 on components
declared `high` or `critical`, and human commits and authors in the 90 days up to the newest indexed commit, counted.
The executive summary gives live secrets, reached advisories and At risk hotspots a
column each. Its share of effort and the theme heat map read one calculation: hours when
every open unit has them, else size points. When code outside any component holds the
most effort, the summary says so and names the largest component beside it. Its lowest
health names the file and its component.
A risk with nothing to check (no advisory file imported, no git history) is `null` in the
row and reads as not checked, never as 0. The estate's share at risk weighs each
repository by its scored code.

Each repository, and each component inside one, gets a disposition from two
measured axes. Change activity is the commits in the last 90 indexed days
against the estate median, and never against fewer than 13 (one a week), so a
quiet estate is not active by its own median. A single repository is compared with
the 13. Health is hotspot health, or average health when no hotspot is scored,
against 7.0.

| | Hotspot health below 7.0 | Hotspot health 7.0 or above |
|---|---|---|
| Active | Invest | Maintain |
| Quiet | Contain | Leave |

A quiet component declared `repowise.dev/criticality: critical` with a critical
risk open in its files moves to Invest. A quiet repository moves when one of its
components is declared critical and the repository has a critical risk open. A sizing profile can override a disposition by repo
or `repo/component` (`disposition_overrides`), and the basis keeps the measured
one. A repository with nothing open in its backlog is never Invest: it reads Maintain,
and the basis says why. A Leave repository with 25% or more of its scored code at risk
stays Leave, and the report asks for a review of its business criticality. The quadrant in the report places each repository by the two axes alone (`quadrant`
in the row) and names a disposition set otherwise beside it. A row with no git history or no scored production file gets no
disposition. The axes are change activity and code health, not business value.

#### The change report period

```bash
repowise report changes [--since DATE|all] [--until DATE] [--no-build] [--refresh]
```

- With no `--since`, the period is the 90 days before the newest indexed commit (or before `--until`, when earlier). In a workspace, each repo's 90 days count back from its own newest commit.
- `--since all` covers every indexed change. `--until` is exclusive.
- A change with no kept evidence checklist gets one built and stored first. `--no-build` builds none and counts those changes as unknown. `--refresh` rebuilds every checklist in the period.
- `--workspace` covers every workspace repo, `--repo ALIAS` one of them, and `--no-workspace` forces single-repo mode.

#### Remediation work packages

The remediation backlog groups its units of work by repo, component and theme. A
repo's knowledge units make one package, split by component when it is over the cap.
Knowledge units are listed only for components someone changed in the last 90 days, or
declared critical, and only when more than one person is active. A
package over the size cap (160 hours, or 40 size points without a sizer) splits by
directory, keeping files that change together in one part. Packages under the floor
(8 hours, or 2 points) fold into the repo's "small fixes" package of the same theme.
Each dependency names its rule: characterization tests come before refactoring an
untested function (`dep.tests_first`), dead code before refactoring in the same
component (`dep.dead_first`), live secrets before anything else in the repo
(`dep.secrets_first`), and breaking a cycle before splitting a file inside it
(`dep.cycle_before_split`). Quick wins are small, high-confidence, tested or
safe-to-delete units with a local blast radius, ranked by value times confidence over
effort, at most 15 and 5 per theme. Live secrets are never quick wins. Phases run from
0 (contain live secrets, high security findings and reached advisories) to 3 (cycles,
splits, knowledge transfer and work in components set to Contain or Leave), and a
package never sits in an earlier phase than a package it depends on, or before it
inside a phase. Inside a phase, packages run by disposition and declared criticality,
then by their highest unit value, bug fixes in 6 months and commits in 90 days over
their files, then by smaller effort. The proposed first engagement is phases 0 and 1, then
the first two code packages of the next phase with code work.
Packages that change the same file, or whose files import each other's, list each
other under "schedule alongside", which never moves a phase. A one-unit package over
the cap is marked to plan in stages.

A unit's tests are read from the stored test reach. When the file facts did not walk
it, the report walks the import closure for that file, so a file no test reaches reads
as untested. A repository with no test file at all reads as not looked up. A function
unit carries the function's own code lines (`function_nloc`), as its title quotes them.
A knowledge package is done when each component has had a walkthrough with notes,
design notes are checked in, a second engineer has merged a change there reviewed by
the owner, and a re-run shows a bus factor of 2 or above.

#### Progress against a baseline

A remediation report built against a baseline document carries a `delta` block. Each
baseline unit gets one state: `resolved_verified` (no longer detected in a file the re-run
analysed again, with a plan payoff of `applied`, a measure that moved the right way, or a
change to the file since the baseline commit),
`resolved_removed` (its file was deleted and no file left imports it), `open` (still detected,
or deleted while another file still imports it, named in `still_referenced_from`), `withdrawn` (marked a false positive or
acknowledged, with the reason), `not_assessed` (its repo, its layer's input or the
`finding_precision.yaml` version differs in the re-run) or `unknown` (gone with no proof, never
counted as progress). A unit that moved to another file, as a Split File does, stays open
under its new id instead of reading as resolved plus new. Two runs under different analyzer
stamps set `comparable: false`, and nothing counts as progress.

Baseline work packages keep their ids, phases and units. Their scope, files, effort
and acceptance follow the units still open, and a package with none left reads closed. Units new since the baseline go to new
packages with an `-r2` suffix on the first re-run, `-r3` on the next. Each package reports
units resolved and the size points or hours resolved, read from the baseline's own
estimate. A unit resolved in one re-run stays in its package's total on the next. KPIs (health, at-risk share, live secrets, reached advisories, high-tier dead
lines, test reach, bus factor 1 components) are compared over the repos in both runs, and
the block names the repos left out. A KPI row says whether it is comparable. High-tier
dead lines count each line once. Markdown prints each KPI on its own scale (health out of
10, shares and coverage as percentages) and lists a KPI read in only one of the two runs
once, as not compared.

#### How to read them

Every item says how it is known: `measured`, `inferred`, `declared` or `unresolved`.
Missing evidence is reported as unresolved, never as a low score or a pass. Code a layer
does not judge counts as missing evidence: the dead-code section names production files in
languages no pass judges (COBOL, for example) in an `unresolved` `dead-code:not-judged`
item, and a repository with only such code gets an `unresolved` `dead-code` item instead
of a finding count. Assessment items keep the OpenSSF Scorecard check shape, so existing
tooling can read them. The
change report ends with a method appendix that states what git alone cannot attest,
such as a review that left no trace in the history.

## Tuning

Components are declared in `.repowise/components.yaml` (or the `catalog-info.yaml`
your portal uses) and teams in `.repowise/teams.yaml`; policy rules in
`.repowise/policies.yaml`. Every key:
[components.yaml](../reference/CONFIG.md#repowisecomponentsyaml) and
[policies.yaml](../reference/CONFIG.md#repowisepoliciesyaml).

## In CI

`repowise check BASE..HEAD` runs the policy on a pull request and exits 1 only when a
`fail` rule fires. `--sarif-file` writes SARIF 2.1.0 for GitHub code scanning or
reviewdog, and `--junit-file` writes JUnit XML for any CI test view. Teams that
already run OPA can pass the `evidence` object from `--format json` to Rego. The gates
a rule can wrap, and how to run each one in CI, are in [CI.md](../start/CI.md).

```bash
repowise check main..HEAD --sarif-file policy.sarif --junit-file policy.xml
```

## Accuracy and limits

- A missing fact is never a pass. Report items say `unresolved`, and a policy
  condition without its evidence is not evaluated.
- Owners and reviewers are counted, never ranked or named, and local paths are
  removed from reports.
- The reports describe code and components. They are evidence for a review, not a
  certification.

## Where it shows up

- **CLI**: `repowise components`, `repowise events`, `repowise packages`,
  `repowise check`, `repowise report` and `repowise mark`.
- **Files**: `.repowise/events.jsonl` (CloudEvents), `.repowise/reports/` (the repo
  report), and the SARIF, JUnit, JSON, Markdown, CSV and HTML files the commands write.
- **Plugins**: report sections and renderers are plugin seams, so an organisation can
  add its own section or output format.

## Reference

Every field, condition, exit code, section and option:
[CONFIG.md](../reference/CONFIG.md#repowisecomponentsyaml) and the CLI reference for
[`repowise components`](../reference/CLI_REFERENCE.md#repowise-components),
[`repowise check`](../reference/CLI_REFERENCE.md#repowise-check-revspec) and
[`repowise report`](../reference/CLI_REFERENCE.md#repowise-report-assessment-path).

## See also

- [INTELLIGENCE_LAYERS.md](INTELLIGENCE_LAYERS.md): every layer at a glance
- [CHANGES.md](CHANGES.md): the evidence checklist a policy and the change report read
- [Package usage](../reference/PACKAGE_USAGE.md): import sites and SBOM joins
