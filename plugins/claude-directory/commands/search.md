---
description: Search the codebase by identifier, path or concept.
argument-hint: "<query>"
allowed-tools: Read, Grep, Glob
disable-model-invocation: true
---

# Repowise Search

1. Find the repository. Read `.git/config` with Read and take the `url` under
   `[remote "origin"]`. For a GitHub remote, `repo` is `owner/name`
   (`github.com/acme/api.git` gives `acme/api`). Never repeat a token or
   password the url may carry. For any other host or no remote, call
   `list_repos` and use the `repo` value it lists, or ask the user.
2. Take the query from `$ARGUMENTS`. If empty, ask what to look for.
3. Call `search_codebase(repo=…, query=…)`. Pass `mode="symbol"`,
   `"path"` or `"concept"` to force one kind, and `limit` up to 20.
4. List the hits with their paths. When the user asked a question and did not
   want a list, use `/repowise-hosted:ask` instead.

If the call says Claude is not signed in, ask the user to run `/mcp` and sign in
to Repowise. If it says the repo is unknown, call `list_repos`.
