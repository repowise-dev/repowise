---
name: architectural-decisions
description: Why code is built this way, before changing a pattern.
user-invocable: false
---

# Architectural Decisions with Repowise

Repowise keeps the decisions behind this code next to the files they govern.
People pin the decisions that are law and veto the wrong ones. Before you change
a pattern, check what is in force.

## Which repository

Every Repowise call takes `repo`. Read `.git/config` with Read and take the
`url` under `[remote "origin"]`. For a GitHub remote, `repo` is `owner/name`
(`github.com/acme/api.git` gives `acme/api`). Never repeat a token or password
the url may carry. For any other host, for no remote, or when a call says the
repo is unknown, call `list_repos` and use the `repo` value it lists, or ask the
user. Pass `repo` on every call, and read local files for source only when
`repo` is this checkout.

## `get_why` picks its mode from what you pass

1. `get_why(repo=…, query="why is auth using JWT?")` searches decisions.
2. `get_why(repo=…, targets=["src/auth/service.py"])` lists the decisions in
   force over that file first, then at most two labelled background records.
3. `get_why(repo=…, query="why was caching added?", targets=["src/auth/cache.py"])`
   searches anchored on the targets.
4. `get_why(repo=…)` returns the decision-health dashboard.
5. `get_why(repo=…, id="<decision id>")` opens one decision.

Records mined from history (ADR files, pull request bodies, inline markers,
commits, comments) are background. `get_why` serves them when asked, labelled
as not in force. When no decision covers a path, it falls back to git history.

## Before an architectural change

1. Call `get_why(repo=…, targets=["<the files you are changing>"])`.
2. If a decision in force covers them, follow it, or tell the user before you
   diverge. A pinned decision is law. Never work around it yourself, ask the
   user.
3. If none does, proceed.

## Recording a decision

When you weighed options and picked one, offer to list it in the pull request
description. The Repowise review bot reads this block and puts each entry in
force when the pull request merges.

```
<!-- repowise:decisions -->
### Decisions
- Retries live in the HTTP client, not in callers. Why: callers set different
  timeouts and three of them forgot to retry. Files: app/client.py, app/jobs/
<!-- /repowise:decisions -->
```

One bullet per decision. The decision comes first (its first sentence is the
title, under 80 characters), then `Why:` and the reason, then `Files:` and 1 to
10 repository paths, comma-separated, a folder ending in `/`. At most five
entries. Keep both marker lines exactly as shown. Record choices about the code
only. Working rules ("always run the linter") belong in CLAUDE.md.

People can also review, pin and veto decisions on the repository's Decisions
page at repowise.dev.

If Claude is not signed in, ask the user to run `/mcp` and sign in to Repowise.
