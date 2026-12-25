---
description: Orientation for this repository with its architecture, key modules, entry points and git health.
allowed-tools: Read, Grep, Glob
disable-model-invocation: true
---

# Repowise Overview

1. Find the repository. Read `.git/config` with Read and take the `url` under
   `[remote "origin"]`. For a GitHub remote, `repo` is `owner/name`
   (`github.com/acme/api.git` gives `acme/api`). Never repeat a token or
   password the url may carry. For any other host or no remote, call
   `list_repos` and use the `repo` value it lists, or ask the user.
2. Call `get_overview(repo=…)`. Pass `compact=false` when the user wants the
   full write-up with module descriptions and ownership.
3. Summarise the architecture, the main modules and entry points, and the
   `next_actions` it suggests.

If the call says Claude is not signed in, ask the user to run `/mcp` and sign in
to Repowise. If it says the repo is unknown, call `list_repos`.
