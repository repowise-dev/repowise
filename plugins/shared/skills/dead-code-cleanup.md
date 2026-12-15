---
claude-code:
  dir: dead-code-cleanup
  frontmatter: |
    name: dead-code-cleanup
    description: Find and safely remove unused code.
    user-invocable: false
codex:
  dir: dead-code-cleanup
  frontmatter: |
    name: dead-code-cleanup
    description: Find unused files and exports, and what is safe to delete in a cleanup.
pi:
  dir: dead-code-cleanup
  frontmatter: |
    name: dead-code-cleanup
    description: Find unused files and exports, and what is safe to delete in a cleanup.
---

# Dead Code Cleanup with Repowise

Repowise detects dead code through graph analysis — no LLM needed, works even with a template-rendered wiki.

## When the user asks about dead/unused code

{{only:claude-code}}
Call `get_dead_code()` to get findings sorted by confidence tier. Useful parameters:
- `safe_only=true` — only findings confirmed safe to delete (confidence >= 0.7)
- `kind="unreachable_file"` — files with no importers
- `kind="unused_export"` — public symbols nobody uses
- `kind="zombie_package"` — monorepo packages with no consumers
- `directory="src/old/"` — limit to a specific directory
- `tier="high"` — only high-confidence findings (>= 0.8)
- `min_confidence=0.7` — raise the floor (default is 0.5) for a release-ready cleanup
- `group_by="directory"` or `group_by="owner"` — roll up to see where the dead code concentrates and who owns the most of it
{{end}}
{{only:codex,pi}}
Run `repowise dead-code` to get findings sorted by confidence tier. Useful flags:
- `--safe-only` — only deletion-ready findings (high confidence, no runtime-load risk factors)
- `--kind unreachable_file` — files with no importers
- `--kind unused_export` — public symbols nobody uses
- `--kind zombie_package` — monorepo packages with no consumers
- `--min-confidence 0.7` — raise the floor for a release-ready cleanup
- `--format json` — machine output
{{end}}
{{only:codex}}

To roll findings up by directory or owner, the `get_dead_code` MCP tool takes
`group_by="directory"` or `group_by="owner"`. To list it, add `+get_dead_code`
to `mcp.tools` in `.repowise/config.yaml` and restart the MCP server.
{{end}}

## How to present findings

- Only suggest deletion for findings with `safe_to_delete: true`
- For lower-confidence findings, present them as "candidates to investigate" not "things to delete"
- Dynamically-loaded code (plugins, handlers, adapters) may appear as dead code but isn't — Repowise filters common patterns but edge cases exist

## Before deleting anything

1. Confirm with the user. Present the file/symbol name, confidence score, and why Repowise thinks it's dead.
{{only:claude-code}}
2. Call `get_risk(targets=["path/to/file"])` to double-check dependents.
{{end}}
{{only:codex,pi}}
2. Run `repowise risk --target path/to/file` to double-check dependents.
{{end}}
3. Recently-modified "dead" code is more likely a false positive — flag this if the finding has recent git activity.

## Safe deletion order

1. Unreachable files first (whole file removal, cleanest)
2. Unused internal symbols next
3. Unused exports last (highest false-positive risk due to potential dynamic imports)
