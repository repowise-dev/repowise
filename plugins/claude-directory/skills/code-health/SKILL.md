---
name: code-health
description: Code health, tech debt, what to refactor next.
user-invocable: false
---

# Code Health with Repowise

Repowise scores every file from 1 to 10 from deterministic markers: McCabe
complexity, deep nesting, brain methods, class cohesion, god classes, clones,
untested hotspots, function-level churn, ownership dispersion and more. The
weights are calibrated against a real defect corpus, so a low score means more
likely to harbour bugs, not just bigger.

## Which repository

Every Repowise call takes `repo`. Read `.git/config` with Read and take the
`url` under `[remote "origin"]`. For a GitHub remote, `repo` is `owner/name`
(`github.com/acme/api.git` gives `acme/api`). Never repeat a token or password
the url may carry. For any other host, for no remote, or when a call says the
repo is unknown, call `list_repos` and use the `repo` value it lists, or ask the
user. Pass `repo` on every call, and read local files for source only when
`repo` is this checkout.

## Pick the mode by what you pass

- **Dashboard**: `get_health(repo=…)` with no targets. `fix_first`, the ranked
  list of what to fix first, then repo-level KPIs and the lowest-scoring files.
  Start here for "how healthy is this codebase?" or "what should we clean up?".
- **Targeted**: `get_health(repo=…, targets=["src/x.py", "src/y.py"])`. The
  per-file score and the findings driving it, as of the indexed commit. Use it
  before a refactor, or to explain why a file is flagged. The after score shows
  once the change is pushed and indexed.

## Useful `include` values

- `"biomarkers"` always returns the findings list.
- `"refactoring"` returns ranked refactoring suggestions by impact and effort.
- `"coverage"` shows coverage data when the repository has it.
- `"trend"` returns recent health snapshots and declining signals.

`include` adds blocks and `only=[...]` keeps just the ones you name.

## How to use the results

1. For "what should I refactor?", lead with `fix_first`. Open one item with
   `get_health(repo=…, fix_id=...)` for its steps and the tests to run, and
   present the plan, not just the scores.
2. Rank by `weighted_deficit`, not `score`, since the score floors at 1.0.
3. For one file, report the score and the top two or three findings, each in
   plain language. Do not dump the raw payload.
4. Check `unresolved` before calling a file clean. A target listed there
   matched nothing.
5. Before editing a flagged file, cross-check `get_risk(repo=…, targets=[...])`.
   A file that is both low-health and a churn hotspot deserves the most care.

## Freshness and errors

Scores read the last indexed commit (`_meta.indexed_commit`). If `get_health`
says the repo is unknown, call `list_repos`. If Claude is not signed in, ask the
user to run `/mcp` and sign in to Repowise.
