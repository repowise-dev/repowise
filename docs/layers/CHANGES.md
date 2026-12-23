# Change Records

Use Change Records to see what landed in your repository change by change, and
to find which recent change most likely caused a bug. A Change Record is one
merged change (a pull request, a merge request, or a lone commit) read back from
git: what landed, from which commits, touching which files, with what
provenance. `repowise init` builds the records and every `repowise update`
extends them. No forge API is called.

## Quick start

Nothing to turn on: index the repo and the records are there.

```bash
repowise init
repowise changes list                      # newest changes first
repowise changes show pr-123               # one change, with its checklist
repowise suspects --symptom "invoice totals off by one"
```

From an agent:

```python
get_context(targets=["change:pr-123"])     # a change card
get_context(targets=["src/billing/invoice.py"], include=["changes"])
get_context(targets=["src/billing/invoice.py::total"], include=["changes"])  # that function's changes
```

In the dashboard, open the Commits page and switch to the "By change" view.

## Reading the results

### How changes are reconstructed

The first-parent chain of `HEAD` is the sequence of things that landed. Each
first-parent commit becomes one change:

| What landed | Shape | Commits in the change | Files |
|---|---|---|---|
| A merge commit | `merge` | The commits its branch brought in (`M^1..M^2`) | The merge against its first parent |
| A squash commit naming a PR or MR | `squash` | The squash commit | That commit's diff |
| Any other commit | `commit` | The commit itself | That commit's diff |

- A merge that names no change of its own (a release branch merged back) gives
  up the named squash commits and PR merges inside it as their own changes.
  They take the merge's time, when they reached the main line, not the time
  they landed on the release branch. The merge keeps the rest, and its shape
  facts read only its own files.
- Rebase merges leave no grouping in git, so each rebased commit is its own change.
- A merge's title comes from its body when the subject is boilerplate. Its author
  is the author of the branch's oldest commit.
- The window is the repository's `commit_limit` first-parent commits.

### Identity

The first that applies:

| Order | Source | Id |
|---|---|---|
| 1 | The Perforce changelist a git-p4 or p4-fusion mirror writes into the message (`[git-p4: ... change = 12345]`); the ref reads `CL 12345` | `cl-12345` |
| 2 | A PR or MR number the message names, read per forge (GitHub, GitLab, Bitbucket, Azure DevOps) | `pr-123` |
| 3 | A Gerrit `Change-Id:` trailer | `change-I<40 hex>` |
| 4 | The merge commit | `merge-<sha>` |
| 5 | The commit | `commit-<sha>` |

A number that appears twice (a PR cherry-picked onto the main line) gets a
suffixed id.

### Provenance

Each change carries the three-state label from [AI attribution](ATTRIBUTION.md),
rolled up over its commits, with the counts and coverage behind it:

| Label | When |
|---|---|
| `agent` | Any commit in the change is agent-attributed |
| `human_attested` | Every commit is human-attested |
| `unknown` | Anything else |

```json
"provenance": {
  "label": "agent",
  "agent_commits": 2,
  "human_attested_commits": 0,
  "unknown_commits": 3,
  "coverage": 0.4
}
```

With `attribution.enabled: false` the block is `null`.

### Category

Each change gets one category (`feature`, `fix`, `refactor`, `docs`, `test`, `deps`,
`chore`, `other`). The project's own signals decide first, then the title:

1. **Changelog fragment.** A towncrier-style file the change adds under a
   `changes/`, `changelog/`, `changelog.d/`, `newsfragments/`, `news/` or
   `fragments/` directory, named `<id>.<type>[.<n>][.<ext>]`. `bugfix` reads
   `fix`, `feature` reads `feature`, `doc` reads `docs`, and other types read
   `other`.
2. **Forge label**, when the metadata source reads labels: `bug`, `type: bug` and
   `kind/bug` read `fix`, and `enhancement` reads `feature`.
3. **Title**: the fix keyword rule, then a conventional-commit type, then keywords.

When one change carries several kinds, a fix wins. The record's
`category_basis` names the deciding signal and the fragment path or label
(`{"signal": "changelog_fragment", "value": "CHANGES/13743.bugfix.rst"}`).
Per-file fix counts and `prior_defect` still read commit subjects. See
[Bug history](BUG_HISTORY.md).

### Metadata

Reviewers, approvals, labels and linked issues come from a metadata source. The
default source, `git`, reads only what history holds: the `Approved-by:` trailers
GitLab writes on merge commits, and the issues a message closes (`Fixes #12`). A
field it cannot read is `null`, which means unknown.

When an [issue source](../reference/PLUGINS_REFERENCE.md#writing-an-issue-source) has
stored links, the change card in `get_context`, `repowise changes show` and the
change page print each linked issue with what the tracker says, for example
`#12 (bug, Closed): Login loops after logout`, and add issues stored on the
change's commits, such as `ENG-42`. A key with nothing stored stays as it is.

### The record and its in-toto export

Every surface serves one versioned JSON shape (`schema_version: 1`): id, identity,
shape, forge reference, title, merge time, head sha, author, commits, files with
added and deleted lines, category and its basis, provenance and metadata. Each
record keeps up to 1,000 files, and `files_changed` carries the full count.

`--format in-toto` wraps the same record as the predicate of an
[in-toto Statement v1](https://github.com/in-toto/attestation/blob/main/spec/v1/statement.md)
with predicate type `https://repowise.dev/ChangeRecord/v1`. Its subjects are the
change's commits, keyed by `gitCommit` digest. It claims no SLSA level.

### Shape of the change and what may break

The first item of every checklist (`structure`) says what the change did to the
code's shape, with no model involved:

- Files it added, removed or renamed.
- Dependencies it declared or dropped, per manifest. Each touched dependency manifest
  (`pyproject.toml`, `package.json`, `go.mod`, `pom.xml`, `Cargo.toml` and the
  rest the index reads) is parsed at both sides of the change. A dependency on
  one of the repository's own packages counts too (a workspace member a
  manifest now requires is still something to install); only a package
  naming itself, as in its own extras, does not. The forms that are the
  repository's own code by construction (npm `workspace:`, Cargo and Gemfile
  `path`) are never read as dependencies.
- New links between components: import edges in the indexed graph through a
  file the change added, between two components, both ends production code.
  An edge into the new file counts only when its importer is part of the same
  change. An import of an outside package (React, `asyncio`) is no link
  between components. Imports a change added to a file it only edited are not
  read.
- Public API it removed, or whose signature it changed in a way not known to
  be safe for callers. Only production files count, by their `code_origin`;
  a test, example or tooling file never does. Not a removal: a member a base
  class still declares (at the change's head) with a signature every old call
  fits, a property that became an attribute, a name an alias, import or
  export still binds, and each member of a removed class (the class's own row
  says it). Code no outside consumer could import has no public API: files
  under a `package.json` marked `"private": true` and Go `internal/` packages
  (a changed signature there with production callers outside the change still
  shows). Each row says its `certainty`: `measured`, or `uncertain` for a
  symbol that moved to another file (only the old import path breaks), a
  signature whose effect is unknown, a framework-registered handler (a route
  or a CLI command, whose contract is the route, not the Python signature)
  and an inherited member with a narrower signature. A changed signature names
  how many production callers outside the change it has in the index
  (`callers`), and how many of those match by name only (`guessed_callers`).

Only a public API change makes the item ask for attention; the rest describes.
When the API could not be compared (no index, more than 200 production code
files, or a file that could not be read or parses on one side only), the item
reads unknown and says why. A dependency manifest that could not be read, or a
JSON or TOML one that does not parse, leaves the dependencies unknown, and so
do more than 20 touched manifests (reading only some would say the rest
changed nothing). A checklist kept before this item existed gains it on `--refresh`. The `contracts` item compares the same parses, so `contract_break` rules in a
[change policy](../reference/CONFIG.md#repowisepoliciesyaml) read stored changes too.

Every fact is read from the change's own files: up to 200 production code files
and 20 manifests per change. A list longer than 50 rows says where it was cut. On
the five repositories it was validated on (Python, Go, JavaScript, Java and
this one), the facts took a median of 0.2 to 0.9 seconds per change, on top of
the checklist's own build.

### In plain words

With a model configured (the one the repository already uses for its docs),
each change also gets a short summary: a headline anyone can read, what is
different before and after, how it works, what it did to the structure and
what to keep in mind. The model is given the change's title, message, files,
a diff excerpt and the measured shape above, and is told never to contradict
that shape.

- Written in the background, never on the index's clock. After each
  `repowise update` a detached process summarises the newest 50 changes that
  have none. `init` leaves its index untouched once it returns, so its changes
  are summarised by the next update, or when the dashboard or REST API first
  lists changes without a summary.
- Each summary is kept under the change's head commit and the prompt's
  version, so the same change is never sent twice, and a re-index keeps them.
- Spend is recorded under `change_summary` in `repowise costs`. On the
  validation repositories it came to under $0.001 per change.
- Nothing is sent with `changes.summaries: false`, with `REPOWISE_OFFLINE`
  set, or with no model configured.

### Since you looked

`repowise changes brief` says what changed in a window: since a time you give,
or the 7 or 30 days before the newest change. A busy week touches most of a
codebase, so listing everything that changed says little. The briefing ranks
the components the window touched against each other and leads with the top
few.

```bash
repowise changes brief                     # the last 7 days
repowise changes brief --window 30d --depth technical
repowise changes brief --since 2026-03-01
```

Each component is ranked on four signals, each as a rank among the window's
components, so one huge change cannot drown the rest:

- production lines changed in it (files whose code origin is production; tests,
  docs, examples and generated files never count);
- what changed in its shape: production files added, links between
  components with an added file at either end (each end counts),
  dependencies declared or dropped;
- public API removed or changed in a breaking way, counting `measured` rows
  only (an `uncertain` one never lifts a component);
- changes whose summary says something a user would notice, when summaries
  exist.

Production code no component covers (a Go repository's root package, for
example) is ranked as one more component, `(outside components)`, rather than
dropped. At most 7 components lead, and never more than half of those the window
touched (one when it touched one). Each comes with its changes, largest first. Then come the shape of
the code over the window and a "Might break for you" list of removed or
changed public declarations, each naming its change. A symbol the window's reader never had reads
`uncertain` ("added inside this window"), and the row always stays in the list.
Two kinds of evidence count. First, each measured row's own history: when
a change on the main line is read, so is the main line's history of each
measured symbol's file up to that change. The versions where a line naming the
symbol was added or removed find the commit that last gained it (at most 20),
and the versions before it are checked to lack it, with no wildcard import, no
import, export or export alias of the name and, for a member, no bases on its
class. A row reads born when that gain is one of the window's own changes and
the file lacked the symbol in the version the window started on, whichever of
the window's changes were read. A row with a history is decided by it: a gain
before the window, or one where the symbol may have been reachable just before
(a file the commit changed named it, or the version before fails the check),
keeps it measured. A history that cannot be read cleanly says nothing. Second,
for a row with no history (or whose gain inside the window no change of it
names), an earlier read change of the window brought it into being, on clear
evidence (no earlier change of the window left unread or partly compared in
that file, no earlier removal of the same symbol, no two changes sharing a
merge time).

- Works with no model: the ranking, shape and breaking facts are measured.
- With a model (the same switch, gate and spend rules as the summaries above),
  the repository's model also writes the briefing as prose, at a `plain` or
  `technical` depth, over the stored summaries and the measured facts. It
  cites change ids, which every surface shows as the forge names them (`#12`,
  `!12` on GitLab, `PR 12` on Azure DevOps). Its "Shape of the code" and
  "Might break for you" sections are never the model's: both are written from
  the measured facts and placed in the prose, so no wording can drop,
  understate or contradict a measured break. "Might break for you" lists the
  measured rows, then the possible ones as not confirmed, and a line saying
  how many production changes were checked always follows it. A reply that is
  empty, cut off at the token limit or missing its sections is rejected, and
  the measured briefing stays. Spend is
  recorded under `change_briefing`; on the validation repositories one
  briefing cost under $0.01.
- Shape facts cost a git read and a parse per change, so they are read for the
  window's 30 largest changes and every change that edits a dependency
  manifest, once each, and kept. A change's kept checklist supplies them
  when it has one. The shape's counts are over those changes only
  (`shape.read` of them), and every surface says so: "In the 34 of 243 changes
  read for structure: ...". Dependencies count as added or removed (a version
  change is not counted, nor a reference to a folder in the repository by path or workspace, such as npm `workspace:` or a Cargo `path`), and a fact a read change could not measure (a
  manifest that did not parse, more than 20 manifests, links with no index)
  reads "not measured", never zero (`shape.dependencies_unread`,
  `shape.links_unread`). Links are the current connections between
  components that involve an added file, at either end: an edited file that
  now imports a new one counts. Each link row's `component` is its importer's. A change whose structure cannot be read is counted in
  `coverage.structure_failed` and its facts are unknown. `coverage.api_checked`
  of `coverage.api_eligible` says how many production changes had their
  interfaces compared; when they differ, "nothing might break" means nothing
  found in the ones checked.
- A might-break row is `measured` (a removal, or a signature change that
  breaks callers) or `uncertain` (an effect the comparison could not settle).
  Only measured rows are called breaking.
- The prose is written once the structure is read, and kept under exactly
  what the model read: it is written again only when the changes, their
  summaries or their structure differ. Two markers over the same changes share
  one. A failed or rejected call is tried again after 10 minutes and reads
  `failed` until then. No call is made while an index or a change-summary run
  is under way. Kept prose older than 90 days, or under an older prompt, is
  dropped when a new one is kept.
- The dashboard Overview shows the briefing as **Since you looked**. It
  remembers, in the browser, how far the change store had got when it last
  showed you a briefing (`window.cursor`), so the next visit opens on the
  changes stored since, whatever their merge time: one merged in the same
  second as a change you saw, one indexed later or backdated, the PRs a release
  branch brought in. A change rebuilt by a re-index is not new. When the newest
  change you saw is gone (a force-push), the briefing says history was rewritten
  (`window.history_reset`). When the store was built afresh since (a new
  database, a full re-index), your exact place is lost: the window is every
  change merged since your last visit's date, and the briefing says so
  (`window.history_rebuilt`).
- A window's ranking reads kept structure only for its own 30 largest changes
  and manifest edits, so opening another window never changes it.
- `window.until` is the merge time of the newest change the window holds,
  inclusive.
- The REST route answers at once with what is ready and
  carry on reading in the background (`coverage.structure_pending`,
  `prose_status: "writing"`); the CLI waits for all of it. Nothing runs during
  an index or update.

### Suspects

```bash
repowise suspects --symptom TEXT [--files F] [--trace FILE] [--since D] [--until D] [--limit N]
```

- Ranks the changes merged in a window against what was seen. The window defaults to the 14 days before `--until`, and `--until` to now.
- `--limit` defaults to 10 (1 to 200). At most 20,000 characters of symptom and 50 `--files`. Give at least one of `--symptom`, `--files` or `--trace`.
- Five signals rank the candidates: text match, import distance from the files the symptom names, co-change, recency and stack-trace hits.
- Each row lists the signals that fired and their evidence. The order says where to start reading, not what caused it.

The same ranking is served in four places:

| Surface | Window and rows |
|---|---|
| CLI `repowise suspects` | `--since`, `--until`, `--limit` (default 10) |
| REST `POST /api/repos/{id}/suspects` | `since`, `until`, `limit` (default 10) in the body |
| Chat tool `find_suspects` | `since` and `until` arguments |
| MCP `get_context(include=["suspects"])` | Fixed: 5 rows over the 14 days before the call. The targets' files and path words, or the `symptom` text, are the symptom |

Measured result:

- On the 43 regressions in django and node whose named change merged inside the 14-day window, the change a later revert or fix named was in the top 5 for 67% of issues, against 28% for ranking by shared files.
- Those 43 are 16% of the 265 issues scored: in the rest the named change merged earlier (91% of django issues, 62% of node issues).
- Text match carries most of the ranking. The method is in [bug-history.md](../architecture/bug-history.md#suspects-ranking-measured).

Reading the result:

- Most regressions surface later than 14 days after the change, so a change missing from the list is not cleared.
- To read further back, widen `--since` on the CLI, REST or chat. Over MCP the window is fixed; run `repowise suspects --since <date>` with the same symptom.
- `candidates_capped: true` means the window holds at least `commit_limit` changes, so older changes in it may not be indexed. Re-index with a larger `--commit-limit` to read them.
- Files are mapped onto those tracked at HEAD, so a file renamed or deleted in the window may not match.

To confirm a suspect, let git find the first bad commit with a check that fails on the bug:

```bash
git bisect start <bad-sha> <good-sha>
git bisect run python -m pytest tests/test_invoices.py -x   # exit 0 good, 1-124 bad, 125 skip
git bisect reset
```

## Tuning

- The window is the repository's `commit_limit` first-parent commits. Re-index
  with a larger `--commit-limit` to read further back.
- With `attribution.enabled: false` the provenance block is `null`
  ([ATTRIBUTION.md](ATTRIBUTION.md)).
- Metadata sources: a plugin registers another source under
  `SeamRegistry("change-metadata")`, selected with `REPOWISE_SEAM_CHANGE_METADATA`. See
  [Write your own plugin](../reference/PLUGINS.md#write-your-own-plugin).

## Accuracy and limits

Measured on the last ~100 merged pull requests of each repository, a change counts
as correct when its file set matches the forge's:

| Repository | Forge | Correct |
|---|---|---|
| repowise | GitHub | 100% |
| express | GitHub | 98.7% |
| gitleaks | GitHub | 97.9% |
| flask | GitHub | 99.0% |
| fd | GitHub | 98.9% |
| gitlab-dangerfiles | GitLab | 100% |

- Reviewers and labels stay `null` with the default source, because git does not record them.
- A partial clone (`--filter`) gets no Change Records, because reading file stats there would fetch blobs.
- Changes before the `commit_limit` window are not read, so suspects only rank changes inside it.

## Where it shows up

| Surface | Use |
|---|---|
| CLI `changes list` | Each row reads the summary's headline where the change has one, else its title. `[--category C] [--shape merge\|squash\|commit] [--grep TEXT] [--needs-attention] [--limit N] [--offset N] [--format table\|json]`. `--limit` defaults to 30 (1 to 1,000). `--needs-attention` keeps changes whose kept checklist flags an item and builds none |
| CLI `changes show REF` | `[--format table\|json\|in-toto] [--evidence/--no-evidence] [--refresh]`. The summary first when there is one; the checklist is on by default; `--refresh` rebuilds it |
| CLI `changes export` | `[--since D] [--until D] [--format json\|csv] [--refresh]`. Every change in the window with its checklist, as JSON Lines or one CSV row per change and item |
| CLI `changes brief` | `[--window 7d\|30d] [--since T] [--depth plain\|technical] [--format table\|json]`. What changed in a window, its components ranked; the model's prose when one is configured. Waits for the structure reads and the prose |
| CLI `report changes` | The change management report for a period, see [REPORTS.md](REPORTS.md#the-change-report-period) |
| REST list | `GET /api/repos/{id}/changes`, paged by `limit` (default 50, up to 200) and `offset`; each row carries `headline` when the change has a summary |
| REST briefing | `GET /api/repos/{id}/changes/briefing?window=7d\|30d\|since&since=T&depth=plain\|technical`, and `after=<window.cursor>` with `since` for the changes stored after an earlier briefing: `window` (with `cursor` and `history_reset`), `themes` (the top components with their `signals` and changes), `might_break` and `might_break_total`, `shape` (with `links_total`), `ranked` (every touched component with its `score` and `highlight`), `roots` (every component's directory, touched or not), `coverage` (with `api_checked`, `api_eligible`, `complete`), `prose`, `refs` (`{change_id: forge ref}` for every change the prose or rows name) and `prose_status` (`ready`, `writing`, `off`, `failed`, `none`). Theme changes and might-break rows carry `ref`; might-break rows also carry `qualified` (`Class.method`) and `certainty`. Answers at once; ask again while `prose_status` is `writing` or `coverage.structure_pending` is above 0 |
| REST summary | `GET /api/repos/{id}/changes/summary`: a period's changes counted by health kind |
| REST detail | `GET /api/repos/{id}/changes/{change_id}`: `summary` and `headline` when the change has one; `evidence=true` adds the checklist, `refresh=true` rebuilds it |
| MCP | `get_context(targets=["change:<id>"])`: a change card with its first 25 files; `headline` stands in for `title` when it is no longer. `include=["full_doc"]` adds the rest of the summary |
| MCP | `get_context(include=["changes"])` and `get_risk(include=["changes"])` on a file: its 5 newest changes, with `recent_changes_total` when there are more. A row carries `headline` in place of `title` when the headline is no longer |
| MCP | `get_context(include=["changes"])` on a symbol (`path::Class.method`): the changes that edited its lines, `changes_scope: "symbol"`; the file's changes with `changes_scope: "file"` and the reason when git cannot walk them |
| MCP | `get_overview(include=["changes"])`: changes by category and by week over the 90 days to the newest change, with the agent share when attribution is on, and `briefing`: the last 7 days at the technical depth (top 5 themes with 3 changes each, up to 8 `might_break` rows with `symbol_id`, `uncertain: true` on rows not measured, `shape`, and `coverage`). Facts only: no prose is read or written. The call waits up to 5 seconds for structure reads |
| MCP | `get_change_risk(include=["evidence"])`: the checklist for a revspec, the kept one when the revspec names a stored change |
| Chat | Charts of changes by category, by week and by provenance, from the `get_overview` block |
| Web | Commits page, "By change" view: each change with its checklist's attention and unknown counts and a "Needs attention" filter; a detail page per change led by its summary, with the shape of the change and a link to each touched component on the knowledge graph |
| PR bot | Its evidence section (off by default) builds the same checklist, with the same wording, for the pull request |

REST list filters:

- `category`, `shape`, `q` (substring of the title, id or a file path).
- `needs_attention`: only changes whose kept checklist has an attention item.
- `author`, `area` (a directory or file path), `since`, `until`.
- `delta` (`improved`, `worsened`, `mixed`, `neutral`) and `touches_hotspot`.
- `evidence=true` adds each row's kept checklist status counts. It leaves out the health row, since health leads from the commit rollup.

The summary route takes the same filters except `shape`, `q`, `needs_attention` and `evidence`.

Health on every row:

- Every row leads with `health`: its commits' stored health deltas summed (introduced, worsened, resolved, files worsened).
- `kind` is `improved`, `worsened`, `mixed` or `neutral`; `null` means no commit was scanned.
- The `delta` filter's `improved` and `worsened` each include `mixed`.
- `/changes/summary` counts a period's changes by kind, improvements first. The detail adds the worse findings (file, lines, symbol, biomarker) behind the counts.
- `GET /api/repos/{id}/commits` carries the same `health_delta` per commit and takes `author`, `area`, `since`, `until`, `delta` and `touches_hotspot`.
- `GET /api/repos/{id}/wins` lists findings resolved, files whose score rose and refactorings that landed. It takes `since` (default 30 days ago), `until` (default now), `author` and `top` (items per section, 1 to 50, default 10).

`show` and the detail route accept a change id or any commit sha the change landed.
Full flags: [CLI_REFERENCE.md](../reference/CLI_REFERENCE.md#repowise-changes).

## See also

- [INTELLIGENCE_LAYERS.md](INTELLIGENCE_LAYERS.md): every layer at a glance.
- [architecture/bug-history.md](../architecture/bug-history.md#suspects-ranking-measured):
  how the suspects ranking was measured.
- [ATTRIBUTION.md](ATTRIBUTION.md): the labels behind provenance.
- [REPORTS.md](REPORTS.md#the-change-report-period): the change management report.
