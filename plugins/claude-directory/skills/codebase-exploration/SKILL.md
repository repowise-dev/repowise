---
name: codebase-exploration
description: How code works or where something lives.
user-invocable: false
---

# Codebase Exploration with Repowise

Repowise Hosted holds an index of this repository: its dependency graph, git
history, documentation and recorded decisions. For an exact identifier, string
or file name, Grep, Glob and Read are faster. For how code works, who calls it,
what a change breaks and why it is shaped this way, call the Repowise MCP tools.
They answer in one round trip what would take many file reads.

## Which repository

Every Repowise call takes `repo`. Read `.git/config` with Read and take the
`url` under `[remote "origin"]`. For a GitHub remote, `repo` is `owner/name`:
both `https://github.com/acme/api.git` and `git@github.com:acme/api.git` give
`acme/api`. Never repeat a token or password the url may carry. If `.git` is a
file (a git worktree), it names the real git folder, so read the `config` of
the main checkout instead. For any other host, for no remote, or when a call
says the repo is unknown, call `list_repos` and use the `repo` value it lists,
or ask the user which repository they mean. Any public repository indexed on
Repowise works as well. Pass `repo` on every call, and read local files for
source only when `repo` is this checkout.

## Which tool for which question

| You want | Call |
|---|---|
| An exact identifier, string or file name | Grep, Glob and Read. |
| First orientation in an unfamiliar repo | `get_overview(repo=…)`: architecture, key modules, entry points, git health. Once per session. |
| How X works or flows end to end | `get_answer(repo=…, question="how does …")`, one question per call. A cited answer with a `confidence` rating. |
| Callers before a rename or signature change | `get_context(repo=…, targets=["<symbol>"], include=["references"])` for the graph's call and import sites, then Grep the local checkout for the name. |
| What breaks if X changes | `get_risk(repo=…, targets=["<file>"])`. |
| Why X is shaped this way | `get_why(repo=…, query="why …", targets=["<file>"])`. |
| A fuzzy concept, or symbol ids to feed `get_symbol` | `search_codebase(repo=…, query="…")`. |
| A triage card for files or symbols | `get_context(repo=…, targets=[…])`: summary, signatures, ownership, decision titles. Add `include=["callers", "metrics"]` for callers and churn. Up to 25 targets in one call. |
| Where one symbol is defined | `get_symbol(repo=…, symbol_id="path/to/file.py::Name")`: its signature and line range. Read the body from the local file with Read. |

## Recommended flow

1. New area → `get_overview` once.
2. A specific question → `get_answer` first.
   - `high` confidence → answer it and cite the paths.
   - `medium` or `low` → follow `fallback_targets[0]` or `candidate_files[0]`
     into `get_context`, then Read the lines you need.
3. A named symbol or path you only need to find → Grep, Glob or Read. For its
   callers, risk or history, pass it to `get_context`, `get_risk` or `get_why`.
4. More files around a concept → `search_codebase`, then `get_context` on the
   hits in one batched call.

## What the index sees

Answers read the last indexed commit of the repository, named in
`_meta.indexed_commit`. Edits in this checkout that have not been pushed and
indexed are not in it, so read those files directly. Verify against the source
when `confidence` is `medium` or `low`, or when a concept hit matched only on
keywords.

## When a call fails

- Not signed in → ask the user to run `/mcp`, pick `plugin:repowise-hosted:repowise`
  and sign in with their Repowise account.
- Repo unknown or not indexed → call `list_repos`. To add a repository, the
  user signs in at repowise.dev and adds it there.
- `setup_status(repo=…)` says what is left to set up for this account.
