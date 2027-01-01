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
---

# Dead Code Cleanup with Repowise

Repowise detects dead code through graph analysis — no LLM needed, works even with a template-rendered wiki.

## When the user asks about dead/unused code

{{only:claude-code}}
Call `get_dead_code()` to get findings sorted by confidence tier. Useful parameters:
- `safe_only=true` — only what is safe to delete; everything else is for review
- `kind="unreachable_file"` — files with no importers
- `kind="unused_export"` — public symbols nobody uses
- `kind="unused_method"` — C# methods nothing uses, private ones included
- `kind="zombie_package"` — monorepo packages with no consumers
- `directory="src/old/"` — limit to a specific directory
- `tier="high"` — only high-confidence findings (>= 0.7), never a whole file
- `min_confidence=0.7` — raise the floor (default is 0.5). Confidence ranks findings; it does not make one safe to delete. `0.4` also lists what `need_a_look` counts
- `group_by="directory"` or `group_by="owner"` — roll up to see where the dead code concentrates and who owns the most of it
{{end}}
{{only:codex}}
Run `repowise dead-code` to get findings sorted by confidence tier. Useful flags:
- `--safe-only` — only what is safe to delete; everything else is for review
- `--kind unreachable_file` — files with no importers
- `--kind unused_export` — public symbols nobody uses
- `--kind unused_method` — C# methods nothing uses, private ones included
- `--kind zombie_package` — monorepo packages with no consumers
- `--min-confidence 0.7` — raise the floor (default is 0.5). Confidence ranks findings; it does not make one safe to delete. `0.4` also lists the less certain ones
- `--format json` — machine output

To roll findings up by directory or owner, the `get_dead_code` MCP tool takes
`group_by="directory"` or `group_by="owner"`. To list it, add `+get_dead_code`
to `mcp.tools` in `.repowise/config.yaml` and restart the MCP server.
{{end}}

## How to present findings

- Only suggest deletion for findings with `safe_to_delete: true`
- Everything else is for review, whatever its confidence: present it as "to investigate", with the reason
- Dynamically-loaded code (plugins, handlers, adapters) may appear as dead code but isn't — Repowise filters common patterns but edge cases exist

## Before deleting anything

1. Confirm with the user. Present the file/symbol name, confidence score, and why Repowise thinks it's dead.
{{only:claude-code}}
2. Call `get_risk(targets=["path/to/file"])` to double-check dependents.
{{end}}
{{only:codex}}
2. Run `repowise risk --target path/to/file` to double-check dependents.
{{end}}
3. Read the finding's evidence lines: they say what speaks against it. The date of the last commit says nothing either way.

## Safe deletion order

1. Unused exports with `safe_to_delete: true` first
2. Other symbols next, each after a look at its evidence
3. Whole files last. They are never marked safe, because something may load a file by its path
