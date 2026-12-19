---
description: Why code is built this way, from the decisions in force over a file or a decision search.
argument-hint: "[question] [path ...]"
allowed-tools: Read, Grep, Glob
disable-model-invocation: true
---

# Repowise Why

1. Find the repository. Read `.git/config` with Read and take the `url` under
   `[remote "origin"]`. For a GitHub remote, `repo` is `owner/name`
   (`github.com/acme/api.git` gives `acme/api`). Never repeat a token or
   password the url may carry. For any other host or no remote, call
   `list_repos` and use the `repo` value it lists, or ask the user.
2. Read `$ARGUMENTS`. A question goes in `query`, paths go in `targets`.
3. Call `get_why(repo=…, query=…, targets=[…])`. With neither, it returns the
   decision-health dashboard. `id="<decision id>"` opens one decision.
4. Lead with the decisions in force and quote their rationale. Label
   background records as not in force. If a pinned decision covers the code,
   point it out before any change.

If the call says Claude is not signed in, ask the user to run `/mcp` and sign in
to Repowise. If it says the repo is unknown, call `list_repos`.
