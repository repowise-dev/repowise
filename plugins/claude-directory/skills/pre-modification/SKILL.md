---
name: pre-modification
description: Before editing or deleting shared or core files.
user-invocable: false
---

# Pre-Modification Check with Repowise

Before modifying files in a repository indexed on Repowise Hosted, assess the
impact.

## Which repository

Every Repowise call takes `repo`. Read `.git/config` with Read and take the
`url` under `[remote "origin"]`. For a GitHub remote, `repo` is `owner/name`
(`github.com/acme/api.git` gives `acme/api`). Never repeat a token or password
the url may carry. For any other host, for no remote, or when a call says the
repo is unknown, call `list_repos` and use the `repo` value it lists, or ask the
user. Pass `repo` on every call, and read local files for source only when
`repo` is this checkout.

## Before editing a file

Call `get_risk(repo=…, targets=["path/to/file.py"], include=["graph", "churn", "owners"])`.
Per file it returns `defect_profile`, `churn_percentile`, `trend`,
`co_change_partners`, `primary_owner` and `test_gap`, and the includes add
`impact_surface`, `risk_type` and `bus_factor`. Read it for:

- **Bug-fix history** (`defect_profile`), present only on files with counted
  fixes. A `bug_magnet` flag means sustained recent fix pressure. A file that
  keeps getting fixed is the strongest single signal that the next edit breaks
  something, so lead with it.
- **Churn** (`churn_percentile`, `trend`). A file that changes often calls for
  extra care.
- **Dependents** (`impact_surface`). How wide the blast radius is.
- **Co-change partners**. Files that change together with this one, often
  without an import link. You may need to update them too.
- **Ownership** (`primary_owner`, `bus_factor`). Who owns it, and whether one
  person maintains it alone.
- **Test gap**. Flag untested files before touching them.

## When modifying several files

Batch up to 25 files into one call:
`get_risk(repo=…, targets=["file1.py", "file2.py"])`. Name files, not folders.

## When to warn the user

If `get_risk` shows:
- a `defect_profile` with `bug_magnet` set, say plainly that this file has been
  fixed repeatedly and recently
- a churn percentile above 90
- more than 10 dependents, then list the top ones, since an API change here
  breaks consumers
- a single maintainer
- a risk type of "bug-prone" or "high-coupling"

## Before refactoring or moving code

Call `get_context(repo=…, targets=["file.py"])` first: what uses this file and
which decisions govern it. Call `get_why(repo=…, targets=["file.py"])` before
changing an established pattern. For a heavy refactor, also call
`get_health(repo=…, targets=["file.py"])`. Its findings (complexity, deep
nesting, low cohesion, duplication) say what to improve while you are there.

## Freshness and errors

Answers read the last indexed commit (`_meta.indexed_commit`). Local edits that
are not pushed and indexed are not in it, so `get_health` gives the score before
your change. If `get_risk` errors, proceed with the
change and tell the user that the risk check was unavailable. If Claude is not
signed in, ask the user to run `/mcp` and sign in to Repowise.
