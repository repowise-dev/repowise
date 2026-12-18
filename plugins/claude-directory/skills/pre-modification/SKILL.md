---
name: pre-modification
description: Before editing or deleting shared or core files.
user-invocable: false
---

# Pre-Modification Check with Repowise

Before modifying files in a repository indexed on Repowise Hosted, assess the
impact.

## Which repository

Every Repowise call takes `repo` as `owner/name`. Read `.git/config` with Read
and take the `url` under `[remote "origin"]` (`github.com/acme/api.git` gives
`acme/api`). Pass it as `repo` on every call. When there is no remote, or a call
says the repo is unknown, call `list_repos` and use the `repo` value it lists,
or ask the user.

## Before editing a file

Call `get_risk(repo=…, targets=["path/to/file.py"])`. Per file it returns
`hotspot_score`, `trend`, `risk_type`, `impact_surface`, `dependents_count`,
`co_change_partners`, `primary_owner`, `test_gap` and `security_signals`. Read
it for:

- **Bug-fix history** (`defect_profile`), present only on files with counted
  fixes. A `bug_magnet` flag means sustained recent fix pressure. A file that
  keeps getting fixed is the strongest single signal that the next edit breaks
  something, so lead with it.
- **Hotspot status** (`hotspot_score`, `trend`). High churn and high complexity
  call for extra care.
- **Dependents** (`dependents_count`, `impact_surface`). How wide the blast
  radius is.
- **Co-change partners**. Files that change together with this one, often
  without an import link. You may need to update them too.
- **Ownership**. Who owns it, and whether one person maintains it alone.
- **Test gap and security signals**. Flag untested or security-sensitive files
  before touching them.

## When modifying several files

Batch every target into one call:
`get_risk(repo=…, targets=["file1.py", "file2.py", "module/"])`.

## When to warn the user

If `get_risk` shows:
- a `defect_profile` with `bug_magnet` set, say plainly that this file has been
  fixed repeatedly and recently
- a hotspot score above the 90th percentile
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
are not pushed and indexed are not in it. If `get_risk` errors, proceed with the
change and tell the user that the risk check was unavailable. If Claude is not
signed in, ask the user to run `/mcp` and sign in to Repowise.
