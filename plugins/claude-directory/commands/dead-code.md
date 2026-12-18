---
description: Unreachable files, unused exports and zombie packages, tiered by confidence.
argument-hint: "[directory | safe]"
allowed-tools: Read, Grep, Glob
disable-model-invocation: true
---

# Repowise Dead Code

1. Find the repository. Read `.git/config` with Read and take the `url` under
   `[remote "origin"]`. For a GitHub remote, `repo` is `owner/name`
   (`github.com/acme/api.git` gives `acme/api`). Never repeat a token or
   password the url may carry. For any other host or no remote, call
   `list_repos` and use the `repo` value it lists, or ask the user.
2. Call `get_dead_code(repo=…)`. From `$ARGUMENTS`, a directory goes in
   `directory`, "safe" sets `safe_only=true`, and "high" sets
   `tier="high"`.
3. Suggest deletion only for findings with `safe_to_delete: true`. Present the
   rest as candidates to investigate, and confirm with the user before
   removing anything.

If the call says Claude is not signed in, ask the user to run `/mcp` and sign in
to Repowise. If it says the repo is unknown, call `list_repos`.
