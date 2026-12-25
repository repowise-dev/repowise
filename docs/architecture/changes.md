# Change Records internals

Contributor reference for how merged changes are read back from git, what is kept on
each record, how summaries and the "since you looked" briefing are built, and how the
reports over stored findings work. For what users run and see, start with
[layers/CHANGES.md](../layers/CHANGES.md) and [layers/REPORTS.md](../layers/REPORTS.md).

All paths are under `packages/core/src/repowise/core/`.

## Module map

| Module | Role |
|--------|------|
| `changes/reconstruct.py` | Reads changes off the main line, their id and title |
| `changes/category.py` | A change's category and the signal that decided it |
| `changes/source.py` | The seam forge metadata comes through |
| `changes/record.py` | The versioned JSON shape and its in-toto export |
| `changes/store.py` | Keeps the `changes` table in step with each index and update |
| `changes/evidence.py`, `collect.py` | The checklist: built in one, gathered and cached in the other |
| `changes/structure.py` | What a change did to the shape of the code |
| `changes/outcomes.py` | Later reverts and fixes that name the change ([rules](bug-history.md#change-outcomes-explicit-links-only)) |
| `changes/period.py` | Every change of a period with its checklist, for `changes export` and `report changes` |
| `changes/summary.py`, `summary_job.py` | The plain-words summary, and the detached process that writes it |
| `changes/ranking.py` | Ranks the components a window touched |
| `changes/stories.py` | The areas a window worked on, and the main thread of each |
| `changes/briefing.py`, `brief_text.py` | The briefing, and its plain-text form |
| `suspects/` | The suspects ranking ([measurement](bug-history.md#suspects-ranking-measured)) |
| `report/` | Reports over stored findings ([below](#reports)) |

Tables: `changes`, `change_commits`, `change_files`, `change_shapes`, `change_summaries`
and `change_briefings`. The owner of each shared rule is in
[single-sources.md](single-sources.md).

## Reconstruction

The first-parent chain of `HEAD` is the sequence of things that landed. A merge commit
lands the commits its branch brought in (`M^1..M^2`), with the files of the merge against
its first parent. A squash or lone commit lands itself.

- A merge that names no change of its own (a release branch merged back) gives up the
  named squash commits and PR merges inside it as their own changes. They take the merge's
  time, when they reached the main line, not the time they landed on the release branch.
  The merge keeps the rest, and its shape facts read only its own files.
- A merge's title comes from its body when the subject is boilerplate. Its author is the
  author of the branch's oldest commit.
- The window is the repository's `commit_limit` first-parent commits.
- A Perforce changelist is read from the mirror's `[git-p4: ... change = 12345]` line, and
  the ref reads `CL 12345`. PR and MR numbers are read per forge.
- A number that appears twice (a PR cherry-picked onto the main line) gets a suffixed id.

## What a record holds

Id, identity, shape, forge reference, title, merge time, head sha, author, commits, files
with added and deleted lines, category and its basis, provenance and metadata. Each record
keeps up to 1,000 files, and `files_changed` carries the full count.

The in-toto export uses predicate type `https://repowise.dev/ChangeRecord/v1`. Its subjects
are keyed by `gitCommit` digest.

### Provenance

The commit labels are rolled up with the counts and coverage behind them. With
`attribution.enabled: false` the block is `null`.

```json
"provenance": {
  "label": "agent",
  "agent_commits": 2,
  "human_attested_commits": 0,
  "unknown_commits": 3,
  "coverage": 0.4
}
```

### Category signals

1. **Changelog fragment.** A towncrier-style file the change adds under a `changes/`,
   `changelog/`, `changelog.d/`, `newsfragments/`, `news/` or `fragments/` directory, named
   `<id>.<type>[.<n>][.<ext>]`. `bugfix` reads `fix`, `feature` reads `feature`, `doc` reads
   `docs`, and other types read `other`.
2. **Forge label**, when the metadata source reads labels: `bug`, `type: bug` and `kind/bug`
   read `fix`, and `enhancement` reads `feature`.
3. **Title**: the fix keyword rule, then a conventional-commit type, then keywords.

`category_basis` names the deciding signal and the fragment path or label
(`{"signal": "changelog_fragment", "value": "CHANGES/13743.bugfix.rst"}`). Per-file fix
counts and `prior_defect` still read commit subjects ([bug history](bug-history.md)).

### Metadata sources

The default source, `git`, reads only what history holds: the `Approved-by:` trailers GitLab
writes on merge commits, and the issues a message closes. A field it cannot read is `null`,
which means unknown.

A plugin registers another source under `SeamRegistry("change-metadata")`, selected with
`REPOWISE_SEAM_CHANGE_METADATA`. See
[Write your own plugin](../reference/PLUGINS.md#write-your-own-plugin).

When an issue source has stored links, the change card in `get_context`,
`repowise changes show` and the change page also add issues stored on the change's commits,
such as `ENG-42`. A key with nothing stored stays as it is.

## Shape of a change

The `structure` item reads four facts from the change's own files, for up to 200 production
code files and 20 manifests per change. A list longer than 50 rows says where it was cut.

**Files** the change added, removed or renamed.

**Dependencies** it declared or dropped, per manifest. Each touched manifest the index reads
is parsed at both sides of the change.

- A dependency on one of the repository's own packages counts too: a workspace member a
  manifest now requires is still something to install. Only a package naming itself, as in
  its own extras, does not.
- The forms that are the repository's own code by construction (npm `workspace:`, Cargo and
  Gemfile `path`) are never read as dependencies.

**Links between components**: import edges in the indexed graph through a file the change
added, between two components, both ends production code.

- An edge into the new file counts only when its importer is part of the same change.
- An import of an outside package (React, `asyncio`) is no link between components.
- Imports a change added to a file it only edited are not read.

**Public API** it removed, or whose signature it changed in a way not known to be safe for
callers. Only production files count, by their `code_origin`.

- Not a removal: a member a base class still declares (at the change's head) with a signature
  every old call fits, a property that became an attribute, a name an alias, import or export
  still binds, and each member of a removed class, since the class's own row says it. Nor is a
  name the class still offers under another overload, one now in another file of its C#
  namespace or Go package, a C# `partial` class with another part left, or an empty constructor
  the compiler now writes.
- A removed constant, variable or type alias counts. An edited one does not.
- A Java or Kotlin annotation, a C# attribute and the `?` on a C# reference type are no part of a
  signature. A struct or enum outside the framework's common ones is read as a reference type.
- Code no outside consumer could reach has no public API: files under a `package.json` marked
  `"private": true` (unless it is the root one and lists `files` and an entry, which a release
  script publishes), Go `internal/` packages, members of a hidden class or a function body, and
  a name in a private Python module (`pkg/_client.py`) that no public module imports. In a
  published npm package only what its entry files export counts (`main`, `module`, `types`,
  `exports`, followed through re-exports), with the base classes and types those declarations
  name. An app, whose manifest names no entry and has no `index`, exports nothing, unless it lists
  `peerDependencies`, `workspaces` or another mark of a library or a workspace. A changed
  signature in a private package with production callers outside the change still shows.
- All names count when a package cannot be read to the end: an entry or import that leads to no
  file, another `*` key in `exports`, or no `exports` at all beside a `main` that is a plain script. A main
  bundle named after no source file is read as the package's `index`. Two breaks are missed: in a
  type a function returns without naming it, and for a consumer that imports a path inside a
  package's build, or one that `"./*": "./*"` offers beside a built entry.
- `certainty` is `measured`, or `uncertain` for a symbol that moved to another file (only the
  old import path breaks), a signature whose effect is unknown, a framework-registered handler
  (a route or a CLI command, whose contract is the route, not the Python signature) and an
  inherited member with a narrower signature.
- A changed signature names how many production callers outside the change it has in the index
  (`callers`), and how many of those match by name only (`guessed_callers`).

**Unknown, and why.** The API item reads unknown with no index, with more than 200 production
code files, or when a file could not be read or parses on one side only. The dependencies are
unknown when a manifest could not be read, when a JSON or TOML one does not parse, or when more
than 20 manifests were touched, since reading only some would say the rest changed nothing.

A checklist kept before this item existed gains it on `--refresh`. The `contracts` item compares
the same parses.

## Summaries

One model call per change, given the change's title, message, files, a diff excerpt and the
measured shape, and told never to contradict that shape.

- A detached process writes them after each `repowise update`, never on the index's clock.
  `init` leaves its index untouched once it returns, so its changes are summarised by the next
  update, or when the dashboard or REST API first lists changes without a summary.
- Each summary is kept under the change's head commit and the prompt's version. The same change
  is never sent twice, and a re-index keeps them.

## The briefing

A window is the changes merged since a time, or in the 7 or 30 days before the newest change.
`window.until` is the merge time of the newest change it holds, inclusive.

### Ranking components

Each of the four signals is a rank among the window's components, so one huge change cannot
drown the rest.

- A link between components counts when either end is an added file, and it counts for both
  components. A version change of a
  dependency is not counted.
- Only `measured` API rows count. An `uncertain` one never lifts a component.
- Production code no component covers (a Go repository's root package, for example) is ranked as
  one more component, `(outside components)`.
- At most 7 components lead, and never more than half of those the window touched (one when it
  touched one). Each comes with its changes, largest first.

### Main stories

`changes/stories.py` says which areas of the code the window worked on, with no model.

- **The area is the author's own word**, when at least half of the titles declare one: `fix(workspace):`,
  `[material-ui]` or `parser:`. A type (`fix:`), a version (`[5.2.x]`) or a revert is no area.
- **Otherwise it is a folder**: the deepest one that holds most of a change's code. A folder is left out when it
  holds more than half of the window, or when its name says nothing (`src`, `core`, a segment most of the
  paths share). It gives way to the folders inside it when they hold half of its changes.
- An area needs 3 changes and 5% of the window, and is left out when half or more of its changes are docs, tests,
  chores, builds or dependency bumps. The largest 3 are shown.
- Its **main thread** is the phrase its titles share ("resolve … calls by type"), over at least 3 titles
  and 10% of the area. Language names may differ between them, and read as "…". The thread's changes come first in `changes`, and `why` names it.

A window under 10 changes has no stories: its changes are the list.

### What is read for structure

Shape facts cost a git read and a parse per change. They are read once each, and kept, for the
window's 30 largest changes and every change that edits a dependency manifest. A change's kept
checklist supplies them when it has one. A window's ranking reads kept structure only for those
changes, so opening another window never changes it.

- The shape's counts are over those changes only (`shape.read` of them), and every surface says
  so: "In the 34 of 243 changes read for structure: ...".
- A reference to a folder in the repository, by path or workspace, is not a dependency.
- A fact a read change could not measure (a manifest that did not parse, more than 20 manifests,
  links with no index) reads "not measured", never zero (`shape.dependencies_unread`,
  `shape.links_unread`).
- Links are the current connections between components that involve an added file, at either end:
  an edited file that now imports a new one counts. Each link row's `component` is its importer's.
- A change whose structure cannot be read is counted in `coverage.structure_failed` and its facts
  are unknown.

### What might break

"Might break for you" compares the window's two ends once: the main-line commit before its first
change, and its newest. The line read is the indexed commit's, so a checkout on another branch or
behind the index changes nothing. The production files the window changed are read, whatever the
size of the change that touched them (`interface.compare_window`), by the public API rules above.

- A symbol added and removed inside the window, or changed and changed back, is no row: its reader
  never met it.
- Each row names the window's newest change whose own patch touches the symbol's declaration in its
  file, else a line naming the symbol, else the file. A break in a file no change of the window
  touched came with a commit outside it: it is left out, and counted in `coverage.api_outside`.
- The compare is kept under its two ends and its changes, so the same window reads it back. One that
  failed is made again after ten minutes.
- A file that parses at one end only is compared at neither. The production changes that touched it
  are counted in `coverage.api_partial`.
- A window with over 5,000 production code files, one with a change that is not on the main line of
  this clone, or one that starts before a shallow clone's history is not compared, and
  `coverage.api_reason` says so. A window that starts with the repository has nothing to break.
- `coverage.api_checked` of `coverage.api_eligible` says how many production changes the compare
  covered: all of them, or none.

### Symbols born inside the window

The ranking still reads each change's own interface. There, a removed symbol the window's reader
never had reads `uncertain` ("added inside this window"). Two kinds of evidence count.

**The row's own history** (`structure.api_history`). When a change on the main line is read, so is
the main line's history of each measured symbol's file up to that change.

- The versions where a line naming the symbol was added or removed find the commit that last gained
  it (at most 20). The versions before it are checked to lack it, with no wildcard import, no import,
  export or export alias of the name and, for a member, no bases on its class.
- A row reads born when that gain is one of the window's own changes and the file lacked the symbol
  in the version the window started on, whichever of the window's changes were read.
- A row with a history is decided by it. A gain before the window, or one where the symbol may have
  been reachable just before (a file the commit changed named it, or the version before fails the
  check), keeps it measured. A history that cannot be read cleanly says nothing.

**An earlier change of the window** (`ranking.mark_born`), for a row with no history, or whose gain
inside the window no change of it names. An earlier read change must have brought the symbol into
being on clear evidence: no earlier change of the window left unread or partly compared in that file,
no earlier removal of the same symbol, and no two changes sharing a merge time.

### Prose

The repository's model writes the briefing over the stored summaries and the measured facts, under the
same switch and gate as the summaries. Spend is recorded under `change_briefing`.

- It cites change ids, which every surface shows as the forge names them (`#12`, `!12` on GitLab,
  `PR 12` on Azure DevOps). A bracket with several ids is split into one each, and an id outside the
  window is dropped with any words beside it.
- The window's stories are its outline, and each change is told once, under its story or component.
- It counts nothing itself: a number of fixes or features the material does not give, or of changes the
  material never names, is taken out of its sentence. A change with no summary is known by its title alone,
  and the prompt says so.
- "Shape of the code" and "Might break for you" are written from the measured facts and placed in the
  prose, so no wording can drop, understate or contradict a measured break. "Might break for you" lists
  the measured rows, then the possible ones as not confirmed, then how many production changes the
  check covered.
- A reply that is empty, cut off at the token limit or missing its sections is rejected, and the
  measured briefing stays.
- Prose is written once the structure is read, and kept under exactly what the model read. It is written
  again only when the changes, their summaries or their structure differ. Two markers over the same
  changes share one.
- A failed or rejected call is tried again after 10 minutes and reads `failed` until then. No call is
  made while an index or a change-summary run is under way.
- Kept prose older than 90 days, or under an older prompt, is dropped when a new one is kept.

The REST route answers at once with what is ready and carries on reading in the background
(`coverage.structure_pending`, `prose_status: "writing"`). The CLI waits for all of it. Nothing runs
during an index or update.

### The reader's place

The dashboard keeps in the browser how far the change store had got when it last showed a briefing
(`window.cursor`). The next visit opens on the changes stored since, whatever their merge time: one merged
in the same second as a change already seen, one indexed later or backdated, the PRs a release branch
brought in. A change rebuilt by a re-index is not new.

- When the newest change seen is gone (a force-push), the briefing says history was rewritten
  (`window.history_reset`).
- When the store was built afresh since (a new database, a full re-index), the exact place is lost. The
  window is then every change merged since the last visit's date, and the briefing says so
  (`window.history_rebuilt`).

## Suspects

One ranking (`suspects/index.py::find_suspects`) serves every surface:

| Surface | Window and rows |
|---|---|
| CLI `repowise suspects` | `--since`, `--until`, `--limit` (default 10, 1 to 200) |
| REST `POST /api/repos/{id}/suspects` | `since`, `until`, `limit` (default 10) in the body |
| Chat tool `find_suspects` | `since` and `until` arguments |
| MCP `get_context(include=["suspects"])` | Fixed: 5 rows over the 14 days before the call. The targets' files and path words, or the `symptom` text, are the symptom |

At most 20,000 characters of symptom and 50 files are read. Files are mapped onto those tracked at HEAD.

The measured top-5 figure covers 43 of 265 scored issues (16%). In the rest the named change merged
before the 14-day window (91% of django issues, 62% of node issues).

## REST routes

| Route | Returns |
|---|---|
| `GET /api/repos/{id}/changes` | Changes, paged by `limit` (default 50, up to 200) and `offset`. A row carries `headline` when the change has a summary |
| `GET /api/repos/{id}/changes/summary` | A period's changes counted by health kind, improvements first |
| `GET /api/repos/{id}/changes/briefing` | The briefing for `window=7d\|30d\|since`, `since=T`, `depth=plain\|technical`. `after=<window.cursor>` with `since` gives the changes stored after an earlier briefing |
| `GET /api/repos/{id}/changes/{change_id}` | One change, by id or any commit sha it landed, with `summary` and `headline` when it has one. `evidence=true` adds the checklist, `refresh=true` rebuilds it |
| `GET /api/repos/{id}/commits` | Commits with the same `health_delta`. Takes `author`, `area`, `since`, `until`, `delta` and `touches_hotspot` |
| `GET /api/repos/{id}/wins` | Findings resolved, files whose score rose and refactorings that landed. Takes `since` (default 30 days ago), `until` (default now), `author` and `top` (items per section, 1 to 50, default 10) |

**List filters**

- `category`, `shape`, `q` (substring of the title, id or a file path).
- `needs_attention`: only changes whose kept checklist has an attention item. It builds none.
- `author`, `area` (a directory or file path), `since`, `until`.
- `delta` (`improved`, `worsened`, `mixed`, `neutral`) and `touches_hotspot`. `improved` and `worsened`
  each include `mixed`.
- `evidence=true` adds each row's kept checklist status counts. It leaves out the health row, since
  health leads from the commit rollup.

The summary route takes the same filters except `shape`, `q`, `needs_attention` and `evidence`.

**Health on every row.** `health` sums the stored health deltas of its commits (introduced, worsened,
resolved, files worsened). `kind` is `improved`, `worsened`, `mixed` or `neutral`, and `null` means no
commit was scanned. The detail route adds the worse findings (file, lines, symbol, biomarker) behind the
counts.

**Briefing fields**

| Field | Holds |
|---|---|
| `window` | The window, with `cursor` and `history_reset` |
| `stories` | Up to 3 areas, largest first: `title`, `change_count`, `changes` (`{id, title, ref}`, 10 of them, main thread first), `components`, `paths` (folders) and `why` |
| `themes` | The top components with their `signals` and changes |
| `might_break`, `might_break_total` | Rows with `ref`, `qualified` (`Class.method`) and `certainty` |
| `shape` | The shape of the code, with `links_total` |
| `ranked` | Every touched component with its `score` and `highlight` |
| `roots` | Every component's directory, touched or not |
| `coverage` | With `api_checked`, `api_eligible` and `complete` |
| `prose`, `refs` | The prose, and `{change_id: forge ref}` for every change the prose or rows name |
| `prose_status` | `ready`, `writing`, `off`, `failed` or `none`. Ask again while it is `writing` or `coverage.structure_pending` is above 0 |

## MCP blocks

- A change card lists its first 25 files. `headline` stands in for `title` when it is no longer than the
  title, there and on file rows. `include=["full_doc"]` adds the rest of the summary.
- On a file, `include=["changes"]` gives its 5 newest changes, with `recent_changes_total` when there are
  more. On a symbol it gives the changes that edited its lines (`changes_scope: "symbol"`), or the file's
  changes with `changes_scope: "file"` and the reason when git cannot walk them.
- `get_overview(include=["changes"])` counts changes by category and by week over the 90 days to the newest
  change, with the agent share when attribution is on. Its `briefing` holds the last 7 days at the technical
  depth: up to 3 stories (`title`, `change_count`, 5 `change_ids`, `paths`), the top 5 themes with 3 changes each, up to 8 `might_break` rows with `symbol_id`
  (`uncertain: true` on rows not measured), `shape` and `coverage`. Facts only: no prose is read or written.
  The call waits up to 5 seconds for structure reads.
- `get_change_risk(include=["evidence"])` returns the kept checklist when the revspec names a stored change.

## Reports

`report/` writes documents from what the index stores. Flags and sections are in the
[CLI reference](../reference/CLI_REFERENCE.md#repowise-report-assessment-path).

### The repo report

`init` writes the baseline `first-look.json` and its exports `repo-report.md` and `repo-report.html` to
`.repowise/reports/`, and `--progress json` carries a `report` object.

- Items one fix covers are one item with every location.
- The whole-report prompt lists what each section shows and says how many open tasks that leaves out, which
  `--format json` holds. Standing conditions such as a bus factor of 1 are not tasks, so the prompt leaves
  them out. A section's own prompt in the app keeps them.
- The wording comes from templates over the stored findings. A configured model writes it once at `init`, and
  again only with `--llm`. Later reads reuse that wording for each item whose facts have not changed.
  `prose_source` in the JSON says who wrote the wording, when, and what it cost.

### Remediation units

`report/remediation/` turns stored findings into units of work. No CLI command prints the document. The sizer and
renderer are plugin seams (`remediation-sizer`, `remediation-renderer`). A unit is one thing to fix, under one theme:
`security`, `dependencies`, `complexity`, `performance`, `structure`, `dead-code`, `tests` or `knowledge`.

- Each unit has a stable `ru_` id built from the identity its source layer keeps across runs, the measured
  facts behind it, a size (`S` to `XL` on a named driver such as lines touched, lines removed or distinct
  secrets) and its status.
- Units come from production code only, by each file's stored code origin. A secret is the exception,
  because a leaked key leaks wherever it sits.
- `finding_precision.yaml` decides whether a unit is sized or listed as an observation. Each row maps a source
  layer, a kind and a language family (`jvm`, `dotnet`, `python`, `js_ts`, `go`, `cobol`, `c_cpp`, `other`) to
  `sized` or `observation`. Measured facts are sized wherever they are computed. An inferred claim is sized
  only when its row carries a labelled sample with at least 95% precision on 50 or more findings.
- A refactoring plan is attached to a unit only when its plan type is cleared for the language.
- What is not sized is counted under `observations` by theme, kind and reason.
- `repowise mark` takes a unit id as it takes a repo report item id. The answer goes to the same stored rows,
  so it shows in both.

### Items and evidence

Assessment items keep the OpenSSF Scorecard check shape, so existing tooling can read them. Code a layer does
not judge counts as missing evidence: the dead-code section names production files in languages no pass judges
(COBOL, for example) in an `unresolved` `dead-code:not-judged` item, and a repository with only such code gets
an `unresolved` `dead-code` item instead of a finding count. The `dead-code` item names the ten files holding the
strongest findings, each with its confidence, and its JSON data carries them as `top_files`.

## See also

- [bug-history.md](bug-history.md): fix events, outcome links and how the suspects ranking was measured
- [change-risk.md](change-risk.md): the risk model behind a change's size statistic
- [version-stamps.md](version-stamps.md): what each `*_VERSION` bump does
