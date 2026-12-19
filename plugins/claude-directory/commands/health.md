---
description: Code health, with what to fix first or the score and findings for specific files.
argument-hint: "[path ...]"
allowed-tools: Read, Grep, Glob
disable-model-invocation: true
---

# Repowise Health

1. Find the repository. Read `.git/config` with Read and take the `url` under
   `[remote "origin"]`. For a GitHub remote, `repo` is `owner/name`
   (`github.com/acme/api.git` gives `acme/api`). Never repeat a token or
   password the url may carry. For any other host or no remote, call
   `list_repos` and use the `repo` value it lists, or ask the user.
2. With no arguments, call `get_health(repo=…)` for the dashboard and lead
   with `fix_first`. With paths, call `get_health(repo=…, targets=[…],
   include=["biomarkers"])`.
3. Add `"refactoring"` to `include` for ranked refactoring suggestions, or
   `"trend"` for the recent trajectory. Open one fix with `fix_id`.
4. Report scores with the top two or three findings in plain language. Rank by
   `weighted_deficit`, not `score`.

If the call says Claude is not signed in, ask the user to run `/mcp` and sign in
to Repowise. If it says the repo is unknown, call `list_repos`.
