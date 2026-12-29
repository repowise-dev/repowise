# Change Records

Change Records show what landed in your repository, one merged change at a time. Use them to catch up after time away, to see what a pull request really changed, and to find which recent change most likely caused a bug.

There is nothing to turn on. `repowise init` reads the records from git and every `repowise update` adds to them.

```bash
repowise init
repowise changes brief                     # what changed in the last 7 days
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

## Since you looked

`repowise changes brief` says what changed in a window. A busy week touches most of a codebase, so the briefing ranks the components and leads with the top few.

```bash
repowise changes brief                     # the last 7 days
repowise changes brief --window 30d --depth technical
repowise changes brief --since 2026-03-01
```

Four signals rank a component:

- Production lines changed in it. Tests, docs, examples and generated files do not count.
- New files, new links to other components, and dependencies added or dropped.
- Public API removed or changed in a breaking way.
- Changes a user would notice, when summaries exist.

Above them come up to three **main stories**: the areas most of the changes worked on, such as "Workspace, 76 of 446 changes (17%)". An area is the scope the titles declare (`fix(workspace): ...`), or the folder when most titles declare none. When several changes in an area share a phrase, such as "resolve calls by type", the story names it. When no area stands out, or the window has fewer than 10 changes, no story is shown.

After the top components come the shape of the code over the window and a **Might break for you** list of public functions, classes and other declarations that were removed or changed. Each row is `measured` or `uncertain`, and only measured rows are called breaking. The briefing also says how many changes it checked, so an empty list means nothing was found in those.

It works with no model. If you have one configured, it also writes the briefing as prose, for a `plain` or a `technical` reader. The model never writes the "Shape of the code" or "Might break for you" sections.

The dashboard Overview shows the same briefing as **Since you looked**. It remembers in your browser what you last saw, so the next visit opens on what landed since then.

How rows are ranked, checked and cached is in [architecture/changes.md](../architecture/changes.md#the-briefing).

## Suspects

`repowise suspects` ranks recent changes against a bug you are seeing.

```bash
repowise suspects --symptom TEXT [--files F] [--trace FILE] [--since D] [--until D] [--limit N]
```

Give at least one of `--symptom`, `--files` or `--trace`. The window is the 14 days before `--until`, which defaults to now. Each row lists the signals that fired: text match, import distance from the files the symptom names, co-change, recency and stack-trace hits.

**The order says where to start reading, not what caused the bug.** On 43 regressions in django and node, the change later named as the cause was in the top 5 for 67% of issues, against 28% for ranking by shared files ([how it was measured](../architecture/bug-history.md#suspects-ranking-measured)).

- Most regressions surface later than 14 days after the change, so a change missing from the list is not cleared. Widen `--since` to look further back.
- `candidates_capped: true` means older changes in the window may not be indexed. Re-index with a larger `--commit-limit` to read them.
- A file renamed or deleted in the window may not match.

An agent gets the same ranking from `get_context(include=["suspects"])`, with 5 rows over a fixed 14 days. It is also in chat and at `POST /api/repos/{id}/suspects`.

To confirm a suspect, let git find the first bad commit with a check that fails on the bug:

```bash
git bisect start <bad-sha> <good-sha>
git bisect run python -m pytest tests/test_invoices.py -x   # exit 0 good, 1-124 bad, 125 skip
git bisect reset
```

## What a change record says

### How changes are reconstructed

Each commit on the main line becomes one change. No GitHub or GitLab API is called.

| What landed | Shape | Commits in the change |
|---|---|---|
| A merge commit | `merge` | The commits its branch brought in |
| A squash commit naming a PR or MR | `squash` | The squash commit |
| Any other commit | `commit` | The commit itself |

Rebase merges leave no grouping in git, so each rebased commit is its own change. A release branch merged back lists the pull requests inside it as changes of their own.

### Identity

The id is the first of these that applies:

| Order | Source | Id |
|---|---|---|
| 1 | The Perforce changelist a git-p4 or p4-fusion mirror writes into the message | `cl-12345` |
| 2 | The PR or MR number the message names (GitHub, GitLab, Bitbucket, Azure DevOps) | `pr-123` |
| 3 | A Gerrit `Change-Id:` trailer | `change-I<40 hex>` |
| 4 | The merge commit | `merge-<sha>` |
| 5 | The commit | `commit-<sha>` |

`changes show` also accepts any commit sha the change landed.

### Provenance

Each change says whether an AI agent wrote it, from the labels in [AI attribution](ATTRIBUTION.md): `agent` when any of its commits is agent-attributed, `human_attested` when every commit is, and `unknown` for the rest. With `attribution.enabled: false` there is no label.

### Category

A change is a `feature`, `fix`, `refactor`, `docs`, `test`, `deps`, `chore` or `other`. A changelog fragment the change adds decides first, then a forge label such as `bug`, then the title. When a change carries several kinds, a fix wins.

### Metadata

Reviewers, approvals, labels and linked issues are filled where they are known. Git alone holds only `Approved-by:` trailers and the issues a message closes (`Fixes #12`). Anything else is `null`, which means unknown.

With an [issue source](../reference/PLUGINS_REFERENCE.md#writing-an-issue-source) installed, each linked issue also shows what the tracker says, such as `#12 (bug, Closed): Login loops after logout`.

### Shape of the change and what may break

The first item of every checklist says what the change did to the code's shape, with no model involved:

- Files added, removed or renamed.
- Dependencies declared or dropped.
- New links between components, through a file the change added.
- Public API it removed, or changed in a way that may break callers, with how many callers outside the change the index knows.

Only a public API change asks for attention. The rest describes. An API row is `measured`, or `uncertain` when the effect is not settled, such as a symbol that moved to another file. When something could not be read, the item says unknown and why.

What counts as a removal, and the limits per change, are in [architecture/changes.md](../architecture/changes.md#shape-of-a-change).

### In plain words

With a model configured, each change also gets a short summary: a headline anyone can read, what is different before and after, how it works, and what to keep in mind.

- Summaries are written in the background after `repowise update`, for the newest 50 changes that have none. Each change is sent to the model once.
- After a first `init`, they are written at the next update or when you first open the list in the dashboard.
- `update` says how many model calls it leaves in the background and about what they cost, when the model has a known price. `repowise costs` shows the spend under `change_summary`.
- Nothing is sent with `changes.summaries: false`, with `REPOWISE_OFFLINE` set, or with no model configured. An API key that is only found in the environment counts once a model has written the repo's documentation.

### The record and its in-toto export

Every surface serves the same versioned JSON (`schema_version: 1`). `repowise changes show pr-123 --format in-toto` wraps it as an [in-toto Statement v1](https://github.com/in-toto/attestation/blob/main/spec/v1/statement.md) whose subjects are the change's commits. It claims no SLSA level.

## Where it shows up

| Surface | Use |
|---|---|
| CLI `changes brief` | What changed in a window |
| CLI `changes list` | Changes, newest first. Filter by category, shape or text, or with `--needs-attention` |
| CLI `changes show REF` | One change with its summary and checklist |
| CLI `changes export` | Every change in a period with its checklist, as JSON Lines or CSV |
| CLI `suspects` | Changes ranked against a symptom |
| CLI `report changes` | The change management report for a period ([REPORTS.md](REPORTS.md#the-change-report-period)) |
| Web | Commits page, "By change" view, with a page per change. **Since you looked** on the Overview |
| MCP | `get_context`, `get_risk` and `get_overview` with `include=["changes"]`, and `get_change_risk` with `include=["evidence"]` ([fields](../reference/MCP_RESPONSE_FIELDS.md#changes)) |
| REST | `/api/repos/{id}/changes` and the routes under it ([fields and filters](../architecture/changes.md#rest-routes)) |
| Chat | Charts of changes by category, week and provenance |
| PR bot | An evidence section with the same checklist, off by default |

Every flag is in [CLI_REFERENCE.md](../reference/CLI_REFERENCE.md#repowise-changes).

## Tuning

- **How far back.** The window is the repository's `commit_limit` main-line commits. Re-index with a larger `--commit-limit` to read further back.
- **Reviewers and labels.** A plugin can add a source for them ([change metadata](../architecture/changes.md#metadata-sources)).

## Accuracy and limits

Measured on the last ~100 merged pull requests of each repository. A change counts as correct when its file set matches the forge's:

| Repository | Forge | Correct |
|---|---|---|
| repowise | GitHub | 100% |
| express | GitHub | 98.7% |
| gitleaks | GitHub | 97.9% |
| flask | GitHub | 99.0% |
| fd | GitHub | 98.9% |
| gitlab-dangerfiles | GitLab | 100% |

- A partial clone (`--filter`) gets no Change Records, because reading file stats there would fetch blobs.
- Changes before the `commit_limit` window are not read, so suspects only rank changes inside it.

## See also

- [architecture/changes.md](../architecture/changes.md): how records, summaries and briefings are built.
- [INTELLIGENCE_LAYERS.md](INTELLIGENCE_LAYERS.md): every layer at a glance.
- [BUG_HISTORY.md](BUG_HISTORY.md): which code keeps breaking.
- [ATTRIBUTION.md](ATTRIBUTION.md): the labels behind provenance.
- [REPORTS.md](REPORTS.md#the-change-report-period): the change management report.
