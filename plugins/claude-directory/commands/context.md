---
description: Triage card for files, modules or symbols with summary, signatures, callers, ownership and decisions.
argument-hint: "<path or path::Symbol> [...]"
allowed-tools: Read, Grep, Glob
disable-model-invocation: true
---

# Repowise Context

1. Find the repository. Read `.git/config` with Read and take the `url` under
   `[remote "origin"]`. For a GitHub remote, `repo` is `owner/name`
   (`github.com/acme/api.git` gives `acme/api`). Never repeat a token or
   password the url may carry. For any other host or no remote, call
   `list_repos` and use the `repo` value it lists, or ask the user.
2. Take the targets from `$ARGUMENTS` (paths, `path::Symbol`, or a
   directory). If empty, ask which file or symbol.
3. Call `get_context(repo=…, targets=[…])` with up to 25 targets in one call.
   - Before a rename, add `include=["references"]`. It lists the call and
     import sites from the graph. Grep the local checkout for the name too
     before you treat it as the whole edit set.
   - `include=["callers", "callees"]` for the call graph,
     `include=["ownership"]` for who owns it.
4. Present the summary, signatures and any callers. Read the local file for any
   lines you need to quote.

If the call says Claude is not signed in, ask the user to run `/mcp` and sign in
to Repowise. If it says the repo is unknown, call `list_repos`.
