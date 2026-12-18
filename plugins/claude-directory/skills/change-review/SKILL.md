---
name: change-review
description: Review a PR, branch or local diff before it merges.
user-invocable: false
---

# Change Review with Repowise

When a diff is on the table, Repowise turns "which files changed" into "what
does this change put at risk". It combines git history (churn, ownership,
co-change), the dependency graph (dependents, impact surface), test gaps,
security signals and the decisions that govern the touched code.

## Which repository

Every Repowise call takes `repo`. Read `.git/config` with Read and take the
`url` under `[remote "origin"]`. For a GitHub remote, `repo` is `owner/name`
(`github.com/acme/api.git` gives `acme/api`). Never repeat a token or password
the url may carry. For any other host, for no remote, or when a call says the
repo is unknown, call `list_repos` and use the `repo` value it lists, or ask the
user. Pass `repo` on every call, and read local files for source only when
`repo` is this checkout.

## Two risk signals, use both

- **`get_risk(repo=…, targets=<changed files>, changed_files=<changed files>)`**
  works per file and returns a `directive` block with the things to check. It
  works for any list of changed paths, including local work that is not
  committed yet. Up to 25 `targets` per call, so split a larger diff.
- **`get_change_risk(repo=…, revspec=…)`** scores a commit that is already
  indexed (a sha, `HEAD`, `HEAD~N`, or `base..head`, one row per commit). Lead
  with `directive` and `health_delta`, what the change made worse. Then
  `risk_percentile`, which ranks the diff by size against this repo's history,
  not danger. `scanned: false` means not measured, never "introduced nothing".

## The per-file directive

Read the `directive` from `get_risk` first.

- **`may_break`**: files and symbols that depend on what changed but are not in
  the diff. Check each one.
- **`missing_cochanges`**: files that usually change together with the changed
  files but were left untouched. Often a forgotten update.
- **`missing_tests`**: changed code with a test gap. Flag it for new or updated
  tests.
- **`tests_to_run`**, with `tests_to_run_why` for each. When `tests_run_all` is
  true, recommend the whole suite and say why from `tests_run_all_reasons`.

`include=["blast"]` adds the fuller dossier behind these lists.

## Then go deeper where it matters

1. **Why does this code exist?** For each non-trivial changed file, call
   `get_why(repo=…, targets=["<file>"])`. A change should not silently
   contradict a decision in force. Surface `conflicts_with` and `supersedes`.
2. **Where is health already weak?** `get_health(repo=…, targets=<changed files>,
   include=["biomarkers"])` scores the files as of the indexed commit, the
   baseline before this diff. Check the diff against those findings. For an
   indexed commit, `health_delta` from `get_change_risk` is what it made worse.
3. **Who should review?** The ownership and co-change signals from `get_risk`
   name the people with the most context.

## Getting the changed files

Use the file list from the pull request, the branch diff or the working tree,
whichever the user is reviewing. Pass repository-relative paths.

## Write the review around evidence

Lead with a risk level and the `directive` findings, each tied to a file.
Separate **may break** (a dependent outside the diff) from **worth a look** (a
co-change or a health regression). Leave out findings the tools did not
support.

## Freshness and errors

Answers read the last indexed commit (`_meta.indexed_commit`), so dependents and
history describe the code as of that commit. If `get_risk` errors or the repo is
not indexed, review from the raw diff and say that Repowise context was
unavailable. If Claude is not signed in, ask the user to run `/mcp` and sign in
to Repowise.
