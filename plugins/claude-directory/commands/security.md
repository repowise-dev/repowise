---
description: Security advisories, redacted secrets and code findings, for the repository or per file.
argument-hint: "[path ... | view]"
allowed-tools: Read, Grep, Glob
disable-model-invocation: true
---

# Repowise Security

1. Find the repository. Read `.git/config` with Read and take the `url` under
   `[remote "origin"]`. For a GitHub remote, `repo` is `owner/name`
   (`github.com/acme/api.git` gives `acme/api`). Never repeat a token or
   password the url may carry. For any other host or no remote, call
   `list_repos` and use the `repo` value it lists, or ask the user.
2. Call `get_security(repo=…)`. Paths from `$ARGUMENTS` go in `targets`.
   A word like advisories, licenses or compliance goes in `view`, and an
   advisory id (OSV or CVE) goes in `id`.
3. Summarise by severity and kind, with paths. Never print a secret value. If
   the answer says the plan does not include security, tell the user it is
   part of Pro and above at repowise.dev.

If the call says Claude is not signed in, ask the user to run `/mcp` and sign in
to Repowise. If it says the repo is unknown, call `list_repos`.
