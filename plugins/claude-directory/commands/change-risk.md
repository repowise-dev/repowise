---
description: Review an indexed commit or range for review priority, health delta and the files it touched.
argument-hint: "[sha | HEAD~N | base..head]"
allowed-tools: Read, Grep, Glob
disable-model-invocation: true
---

# Repowise Change Risk

1. Find the repository. Read `.git/config` with Read and take the `url` under
   `[remote "origin"]`. For a GitHub remote, `repo` is `owner/name`
   (`github.com/acme/api.git` gives `acme/api`). Never repeat a token or
   password the url may carry. For any other host or no remote, call
   `list_repos` and use the `repo` value it lists, or ask the user.
2. Take the revspec from `$ARGUMENTS`: a sha (7+ characters), `HEAD`,
   `HEAD~N`, the indexed branch, or `base..head`. With no argument the newest
   indexed commit is scored.
3. Call `get_change_risk(repo=…, revspec=…)`. For a range, add
   `per_commit=true` for one compact row per commit.
4. Lead with `directive` and `health_delta`, then `risk_percentile`, which
   ranks diff size against this repo's history, not danger. `scanned: false`
   means not measured. Commits that are not pushed and indexed are not scored,
   so for local work use `/repowise-hosted:risk` with the changed files.

If the call says Claude is not signed in, ask the user to run `/mcp` and sign in
to Repowise. If it says the repo is unknown, call `list_repos`.
