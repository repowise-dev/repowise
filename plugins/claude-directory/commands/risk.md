---
description: What breaks if these files change, with dependents, co-change partners, owners, test gaps and fix history.
argument-hint: "<path> [...]"
allowed-tools: Read, Grep, Glob
disable-model-invocation: true
---

# Repowise Risk

1. Find the repository. Read `.git/config` with Read and take `owner/name` from
   the `url` under `[remote "origin"]` (`github.com/acme/api.git` gives
   `acme/api`). When there is none, call `list_repos` and ask which repository
   to use.
2. Take the file paths from `$ARGUMENTS`. If empty, ask which files.
3. Call `get_risk(repo=…, targets=[…])` with all of them in one call. For a
   change under review, also pass the same list as `changed_files` to get the
   `directive` block (`may_break`, `missing_cochanges`, `missing_tests`,
   `tests_to_run`).
4. Lead with any `defect_profile` (a `bug_magnet` flag above all), then
   dependents, co-change partners, owner and test gaps.

If the call says Claude is not signed in, ask the user to run `/mcp` and sign in
to Repowise. If it says the repo is unknown, call `list_repos`.
