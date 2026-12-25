---
description: List the repositories your Repowise account can query, and which are indexed.
allowed-tools: Read, Grep, Glob
disable-model-invocation: true
---

# Repowise Repos

1. Call `list_repos`.
2. Show each `repo` (`owner/name`), whether it is indexed, and its default
   branch. Point out the one matching this checkout's `origin` remote in
   `.git/config`.
3. If the list is empty, relay the `next` step it returns. Any public
   repository indexed on Repowise also works as `repo`.

If the call says Claude is not signed in, ask the user to run `/mcp` and sign in
to Repowise. If it says the repo is unknown, call `list_repos`.
