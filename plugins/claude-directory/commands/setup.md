---
description: What is left to set up for your Repowise account and this repository.
allowed-tools: Read, Grep, Glob
disable-model-invocation: true
---

# Repowise Setup

1. Find the repository. Read `.git/config` with Read and take the `url` under
   `[remote "origin"]`. For a GitHub remote, `repo` is `owner/name`
   (`github.com/acme/api.git` gives `acme/api`). Never repeat a token or
   password the url may carry. For any other host or no remote, call
   `list_repos` and use the `repo` value it lists, or ask the user.
2. Call `setup_status(repo=…)`.
3. Relay the steps it lists, in order. Adding a repository and installing the
   GitHub App happen at repowise.dev.

If the call says Claude is not signed in, ask the user to run `/mcp` and sign in
to Repowise. If it says the repo is unknown, call `list_repos`.
