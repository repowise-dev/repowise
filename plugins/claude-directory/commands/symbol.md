---
description: Where one symbol is defined, with its signature, line range and docstring.
argument-hint: "<path::Symbol>"
allowed-tools: Read, Grep, Glob
disable-model-invocation: true
---

# Repowise Symbol

1. Find the repository. Read `.git/config` with Read and take the `url` under
   `[remote "origin"]`. For a GitHub remote, `repo` is `owner/name`
   (`github.com/acme/api.git` gives `acme/api`). Never repeat a token or
   password the url may carry. For any other host or no remote, call
   `list_repos` and use the `repo` value it lists, or ask the user.
2. Take the symbol from `$ARGUMENTS` as `path/to/file.py::Name`. For a bare
   name, call `search_codebase(repo=…, query="Name")` first and use the
   `symbol_id` it returns.
3. Call `get_symbol(repo=…, symbol_id=…)`.
4. The index holds no source bodies, so read the body from the local file with
   Read, using the line range it returns.

If the call says Claude is not signed in, ask the user to run `/mcp` and sign in
to Repowise. If it says the repo is unknown, call `list_repos`.
