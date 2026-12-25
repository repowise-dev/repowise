# Documentation drift

Use doc drift to find the paths, links, heading references, commands and
symbol names in your documentation that the code no longer backs, and to gate
pull requests on new ones. Repowise already holds the graph those claims are
about, so it checks them and reports the ones the tree refutes.

This is part of the code-health layer, not a separate analysis you run. It
happens on every `init` and every `update` and needs no model. The four
file-level kinds take well under a second. The `symbol` kind reads git history
and adds a few seconds on a large repository.

## Quick start

Nothing to turn on: `init` and `update` run the check.

```bash
repowise doc-drift                        # everything above the floor
repowise doc-drift --kind anchor          # just the renamed-heading links
repowise doc-drift --min-confidence 0.9   # the ones worth fixing blind
```

From an agent, `get_health(include=["doc_drift"])`. In the dashboard, open the
repository's Docs section and its **Doc drift** view.

## Reading the results

### What it checks

Five classes of reference, all of them things the repository itself can settle:

| Kind | The claim | How it is refuted |
|---|---|---|
| `path` | a document names a file or directory | nothing at that path |
| `link` | a document links to another document | the target is not there |
| `anchor` | a link points at a heading | the heading was renamed or removed |
| `command` | a document tells you to run something | the manifest does not declare it |
| `symbol` | a document names a function, class or method | it was defined when the line was written and is defined nowhere now |

The anchor case is the one people are most surprised by, because it is the one
that rots silently: renaming a heading breaks every link into it, and nothing
in an ordinary toolchain notices.

#### Symbols

Backticks in prose mean "this is literal text", not "this is code", so a
backticked word the code does not define is usually just a word: `string`,
`true`, a config key, an invented example. The `symbol` kind therefore never
flags a token for being absent. It flags one only when git proves it was a
symbol when the document said it:

1. The token looks like code: `parse_config()`, `ChangeDetector.detect`,
   `my_func` or `parseConfig`. All-caps constants, plain words and short names
   are never candidates.
2. The index holds no symbol by that name, and no non-document file mentions it.
3. At the commit that last wrote the document line (`git blame`), a source file
   defined a symbol with exactly that name. A definition in a test file does
   not count.

When the defining file now defines one similarly named symbol of the same
kind, the finding suggests it.

This kind needs an index and git history. `init` and `update` run it, and in
CI it runs only when asked for with `--kind symbol`. Its git work has fixed
limits per run, and anything past them is counted as uncheckable
(`over-budget`).

### Reading a finding

Every finding carries the line as the document wrote it, the heading trail
locating the passage, and what the resolver checked. You should be able to
decide whether it is real without opening the file.

Findings carry a confidence, stored at or above 0.4 ([Tuning](#tuning) raises the
floor). Confidence is about resolution, not importance. A high-confidence finding is
one the analysis is sure it resolved correctly. Whether that broken link
matters is your call.

#### Likely replacements

When the tree says where a reference probably went, the finding says so too:

| Basis | When it fires |
|---|---|
| Became a package | `src/tools/cli.py` is gone and `src/tools/cli/` exists |
| Renamed in git | git history records the file moving, and the new path exists |
| Similar heading | the linked heading is gone and one declared heading is a close match |
| Similar target | the `make` or `npm run` target is gone and one declared target is a close match |
| Renamed symbol | the symbol's defining file shows it renamed, and the new name is defined now |

A suggestion is evidence for you to check, not an edit. It never changes a
finding's confidence, and Repowise never rewrites your documents.

#### What counts as uncheckable

Some claims the tree cannot settle. These are counted as uncheckable (or, for
a name found elsewhere, ambiguous) and never reported:

- A path that exists on disk but sits outside the index, such as a test
  fixture or an excluded directory.
- A path the repository's own `.gitignore` keeps out of the tree, such as a
  build output or a local `.env`, and a tool's `settings.local.json`.
- A path the prose places in the reader's own project ("add this to your
  project's `src/setupTests.ts`") or in another repository, or tells the
  reader to create ("Create `src/plugins/mine.py`").
- A path or command the prose gives as an example ("e.g. `src/mine.py`",
  `src/foo.py`), says is absent ("there is no `x`"), or names only "if it
  exists". A link is always checked.
- An image whose whole path exists under another folder. The app or theme that
  shows the document decides where images are read from.
- A `make` target when the Makefile the document runs includes others, ends in a
  catch-all `%:` rule, or is generated by CMake or Autotools. That is the root
  one, one in a folder above the document, or one it says to `cd` into.
- An `npm run` script on a Mintlify site, which documents a product for its
  users: the script belongs to the project they are building.
- Anything in a document that records the past, below.

A path that climbs out of the repository (`../other-repo/x.py`) and a link to
another site are never checked.

#### Documents that record the past

A dated note or a finished plan names the tree as it was, so today's tree
cannot refute it. A document counts as a record by its path alone:

| Signal | Examples |
|---|---|
| A calendar date in the file or folder name | `daily/2026-04-02.md`, `review-2026-09-29.md`, `2026-07-31-refactor/design.md` |
| An archive folder at the top level, among documents or in a dot folder | `docs/archive/`, `archived_docs/` |
| A plan by name | `MIGRATION_PLAN.md`, `implementation-plan.md` (not `query-plan.md`) |
| A folder of plans, blog posts or changelog entries, in the same places, except its README | `plans/`, `design-plans/`, `blog/`, `changelog.d/` (not `apps/blog/`) |
| A folder named for one release | `3.1.4/`, `version-0.6.x/` (not `v2/`) |
| A changelog or version history by name | `CHANGELOG.md`, `release-notes.md`, `version-history.md` |

A date inside the text changes nothing: a living guide with a "last updated"
line is still checked. So are decision records, unless they are dated or
archived. Except for changelogs, which are not read at all, what a record names
correctly still appears in [the reverse view](#the-reverse-view).

#### Documentation tools

A documentation tool may read a link differently from GitHub. When the
repository holds the tool's own files, the tool's reading is tried as well, and
the link still has to reach a file that exists:

| Tool | Found by | Also read as |
|---|---|---|
| Docsify | `_sidebar.md` below an `index.html` | from the site root; Docsify heading ids |
| Sphinx | `conf.py` beside `index.rst` or `index.md` | `page.html` as its `.md` or `.rst` source; Sphinx heading ids |
| Jekyll | `_config.yml` | `page.html` as its `.md` source |
| Docusaurus | `docusaurus.config.*` | from the site's `docs/` folder and from the site root |
| VitePress, VuePress | `.vitepress/`, `.vuepress/` | VitePress heading ids |

Heading links are not checked on MkDocs, Docusaurus, Jekyll and Mintlify sites,
whose heading ids Repowise does not reproduce.

### The reverse view

The question "which documents talk about this file?" is worth asking before
you change the file, and it is the same evidence read the other way:

```
get_context(targets=["src/auth.py"], include=["doc_drift"])
```

That returns the documents naming it, where in each, and whether those
documents already carry drift of their own. Useful when you are about to move
or rename something and want to know what will go stale.

The dependency graph holds a narrower copy of the same evidence as
`documents` edges, one per document and file, with no drift state. See
[GRAPH.md](GRAPH.md#edge-types).

## Tuning

The analysis stores findings at or above 0.4. `--min-confidence` raises the
floor, and `--kind` keeps one class of reference.

### Silencing a finding you mean to keep

Some references are deliberate: an invented path in a tutorial, a link to a
file generated at build time. Mark them in the document itself, so the
decision travels with the text and every surface honours it:

```markdown
<!-- repowise-drift-ignore -->
Create `src/plugins/my_plugin.py` with the following contents.
```

The marker silences references on its own line and the line after. Put
`<!-- repowise-drift-ignore-file -->` anywhere in a document to silence all of
it. Silenced references are counted in the report, never dropped quietly.

## In CI

`--check` reads the working tree directly. It needs git and nothing else (no
index, no model). It exits `1` when a finding at or above
`--fail-on-confidence` (default 0.7) is present, and `2` when it cannot
evaluate. `--kind symbol` adds symbol references when an index exists (it exits
`2` without one) and needs full history (`fetch-depth: 0`). A baseline written
without `--kind symbol` holds no symbol entries, so record it again when you
add the kind.

```bash
repowise doc-drift --check --format github
```

| Format | Output | Likely replacement carried as |
|---|---|---|
| `github` | an annotation on each document line, plus a job summary | in the annotation |
| `sarif` | a file for GitHub code scanning | a `fixes` entry that replaces exactly the reference spans |
| `gitlab` | a Code Quality report for the merge request widget, baselined findings left out; `major` at or above `--fail-on-confidence`, `minor` below | a description ending in "Likely now:" and the replacement |
| `markdown` | a summary to post as a comment yourself | a `suggestion` block with the replaced line, ready to paste into a pull-request review |
| `json` | one object per finding | `suggestion`, `suggested_line` (the whole line with the reference replaced) and `suggestion_columns` (each replaced span) |

Findings read back from an index keep the suggestion but not the placed line.
For the file-level kinds, full history (`fetch-depth: 0`) is optional and only
improves the rename suggestions. The GitHub Action and GitLab template that run
the check beside the other gates are in [Repowise in CI](../start/CI.md).

To adopt the gate on a repository that already has drift, record what is there
and fail only on new findings:

```bash
repowise doc-drift --check --write-baseline .doc-drift-baseline.json
git add .doc-drift-baseline.json
# in CI:
repowise doc-drift --check --baseline .doc-drift-baseline.json
```

Baseline entries are not keyed on the line number, so editing a document above
a known finding does not turn it back into a new one. Add `--fail-on-baseline-growth` in CI to fail a change
that adds entries to the committed baseline instead of fixing the drift.

On a pull request you can instead gate only the drift the change is answerable
for, with no baseline to maintain:

```bash
repowise doc-drift --check --since auto --format github
```

`--since REVSPEC` keeps a finding when the change touches its document or the
thing it names (the file, the anchored document, the manifest declaring the
command, the file that defined the symbol). `auto` reads the target branch from
the CI's pull-request variables and diffs from the merge-base, so a shallow
checkout needs `fetch-depth: 0`. A bare ref means `REF...HEAD`, and uncommitted
changes count too. Anything left out is counted in the summary.

## Accuracy and limits

Most sentences in a repository are not checkable, and this analysis does not
guess at them. It says nothing about whether prose is accurate, current,
well-written or complete. It has no opinion on a paragraph describing how a
system works.

**A clean run is not a claim that your documentation is true.** It is a claim
that the references it could resolve, resolved. A checker that guessed would be
wrong often enough that nobody would trust the findings that matter.

## Where it shows up

- `repowise doc-drift` for the report, with `--format json` for a script
- `repowise doc-drift --check` for CI, with no index
- `get_health(include=["doc_drift"])` for an agent
- The dashboard: the Docs section's **Doc drift** view
- Refreshed on every `update`, not only on a clean index

## See also

- [INTELLIGENCE_LAYERS.md](INTELLIGENCE_LAYERS.md): every layer at a glance
- [CODE_HEALTH.md](CODE_HEALTH.md): the layer this belongs to
- [`repowise doc-drift`](../reference/CLI_REFERENCE.md#repowise-doc-drift-path): every flag
- [MCP_TOOLS.md](../agent/MCP_TOOLS.md): the agent-facing surface
