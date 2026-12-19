---
description: Ask a question about this codebase and get a cited answer with a confidence rating.
argument-hint: "<question>"
allowed-tools: Read, Grep, Glob
disable-model-invocation: true
---

# Repowise Ask

Answer a question about this codebase with citations, from the repository's
index on Repowise Hosted.

1. Find the repository. Read `.git/config` with Read and take the `url` under
   `[remote "origin"]`. For a GitHub remote, `repo` is `owner/name`
   (`github.com/acme/api.git` gives `acme/api`). Never repeat a token or
   password the url may carry. For any other host or no remote, call
   `list_repos` and use the `repo` value it lists, or ask the user.
2. Take the question from `$ARGUMENTS`. If it is empty, ask what the user
   wants to know.
3. Call `get_answer(repo=…, question=…)`. Add `scope="src/api/"` to limit it
   to a subtree.
4. Present the answer and cite the paths it names. With `confidence` `high`,
   cite it directly. With `medium` or `low`, mention it and follow
   `fallback_targets` or `candidate_files` with `get_context` or Read instead of
   inventing detail.

If the call says Claude is not signed in, ask the user to run `/mcp` and sign in
to Repowise. If it says the repo is unknown, call `list_repos`.
