---
frontmatter: |
    description: Report unreachable files, unused exports, and zombie packages, tiered by confidence.
    allowed-tools: Bash(repowise dead-code:*), Read
    disable-model-invocation: true
---

# Repowise Dead Code

Find dead code through graph reachability + git context. No LLM — works in
index-only mode. Findings are tiered by confidence; only `safe_to_delete` ones
should be proposed for removal.

## Steps

1. If `.repowise/` doesn't exist: "This repo isn't indexed yet. Run `{{cmd:init}}` first." Stop.
2. Run `repowise dead-code` (with any filters from `$ARGUMENTS`).
3. Present findings grouped by confidence. Mark which are `safe_to_delete`. For
   lower-confidence ones, frame them as "candidates to investigate," not deletions.
   If it says the dead-code pass did not finish on the last index run, the
   findings were computed live. Suggest `repowise init` to rerun the pass.

## Filters from `$ARGUMENTS`

- A path → `repowise dead-code <path>`
- "safe" → `--safe-only` (only safe_to_delete findings)
- "files" → `--kind unreachable_file`
- "exports" → `--kind unused_export`
- "methods" → `--kind unused_method` (C# only)
- "packages" / "zombie" → `--kind zombie_package`
- "strict" → `--min-confidence 0.7` (default is 0.5; whole files stay below 0.7)
- "all" → `--min-confidence 0.4` (adds the findings the output counts as "less certain")

Other flags: `--format json`, `--include-internals` (aggressive, private-symbol
scan; higher false-positive rate), `--include-zombie-packages` /
`--no-include-zombie-packages`, `--no-unreachable`, `--no-unused-exports`,
`--repo <alias>` / `--no-workspace`.

For per-directory or per-owner rollups, use the `get_dead_code` MCP tool with
`group_by="directory"` or `group_by="owner"` (these are tool params, not CLI flags).
If your client does not list `get_dead_code`, add `+get_dead_code` to `mcp.tools`
in `.repowise/config.yaml` and restart the MCP server.

## Before suggesting any deletion

- Confirm with the user; show the name, confidence, and why it looks dead.
- Read the evidence behind a finding. How long ago the file changed says nothing either way.
- Dynamically-loaded patterns (plugins, handlers, adapters, framework routes)
  can look unused but aren't. Repowise filters the common cases; edge cases remain.
- Double-check blast radius with `repowise risk --target <path>` before removing files
  or exported symbols.
