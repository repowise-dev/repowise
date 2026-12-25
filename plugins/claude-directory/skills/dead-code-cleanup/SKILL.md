---
name: dead-code-cleanup
description: Find and safely remove unused code.
user-invocable: false
---

# Dead Code Cleanup with Repowise

Repowise finds dead code through graph analysis of the whole repository.

## Which repository

Every Repowise call takes `repo`. Read `.git/config` with Read and take the
`url` under `[remote "origin"]`. For a GitHub remote, `repo` is `owner/name`
(`github.com/acme/api.git` gives `acme/api`). Never repeat a token or password
the url may carry. For any other host, for no remote, or when a call says the
repo is unknown, call `list_repos` and use the `repo` value it lists, or ask the
user. Pass `repo` on every call, and read local files for source only when
`repo` is this checkout.

## When the user asks about dead or unused code

Call `get_dead_code(repo=…)` for findings sorted by confidence. Useful
parameters:
- `safe_only=true` keeps findings confirmed safe to delete
- `kind="unreachable_file"` lists files with no importers
- `kind="unused_export"` lists public symbols nobody uses
- `kind="zombie_package"` lists monorepo packages with no consumers
- `directory="src/old/"` limits to one directory
- `tier="high"` keeps high-confidence findings only
- `min_confidence=0.7` raises the floor for a release-ready cleanup
- `group_by="directory"` or `group_by="owner"` shows where dead code
  concentrates and who owns the most of it

## How to present findings

- Suggest deletion only for findings with `safe_to_delete: true`.
- Present lower-confidence findings as candidates to investigate.
- Dynamically loaded code (plugins, handlers, adapters) can look dead when it
  is not. Repowise filters the common patterns, and edge cases remain.

## Before deleting anything

1. Confirm with the user. Show the file or symbol, its confidence and why
   Repowise thinks it is dead.
2. Call `get_risk(repo=…, targets=["path/to/file"])` to double-check dependents.
3. Grep the local checkout for the name, since edits that are not indexed yet
   may have added a caller.

## Safe deletion order

1. Unreachable files first (whole-file removal, cleanest)
2. Unused internal symbols next
3. Unused exports last (highest false-positive risk from dynamic imports)

If Claude is not signed in, ask the user to run `/mcp` and sign in to Repowise.
