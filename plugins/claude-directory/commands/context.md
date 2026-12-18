---
description: Triage card for files, modules or symbols with summary, signatures, callers, hotspot and decisions.
argument-hint: "<path or path::Symbol> [...]"
allowed-tools: Read, Grep, Glob
disable-model-invocation: true
---

# Repowise Context

1. Find the repository. Read `.git/config` with Read and take `owner/name` from
   the `url` under `[remote "origin"]` (`github.com/acme/api.git` gives
   `acme/api`). When there is none, call `list_repos` and ask which repository
   to use.
2. Take the targets from `$ARGUMENTS` (paths, `path::Symbol`, or a
   directory). If empty, ask which file or symbol.
3. Call `get_context(repo=…, targets=[…])` with every target in one call.
   - Before a rename, add `include=["references"]`. A list marked `complete`
     is the whole edit set.
   - `include=["callers", "callees"]` for the call graph,
     `include=["ownership"]` for who owns it.
4. Present the summary, signatures and callers. Read the local file for any
   lines you need to quote.

If the call says Claude is not signed in, ask the user to run `/mcp` and sign in
to Repowise. If it says the repo is unknown, call `list_repos`.
