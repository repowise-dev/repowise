---
frontmatter: |
    description: Check the health of your Repowise index — sync state, page counts, provider, and token usage.
    allowed-tools: Bash(repowise status:*), Read
    disable-model-invocation: true
---

# Repowise Status

Check if Repowise is set up for this project and report its health.

## Steps

1. Check if `.repowise/` directory exists in the project root. If not: "This repo isn't indexed yet. Run `{{cmd:init}}` to set it up."

2. Run: `repowise status`

3. The command outputs two tables, then MCP tool latency and a health line:
   - **Sync State**: last sync commit, total and stale pages, provider, model, total tokens, storage, git coverage
   - **Pages by Type**: breakdown by page type (file_page, module_page, etc.) with counts

   From a workspace root it prints one row per repo instead. Pass `--no-workspace`
   for this repo's tables, or `--format json` for a machine-readable report.
   Follow any next step it prints (`repowise update` for stale pages or results
   from an older analyzer).

4. Present the results to the user in a readable summary.

5. If pages exist but no provider is shown, the wiki is template-rendered. Tell the user: "Your wiki is rendered from structure. Run `repowise generate` to upgrade any subset to model-written prose." If total pages is 0, the run did not finish, so suggest `repowise init --resume`.

6. If the user provides arguments like "$ARGUMENTS", check if they're asking for a specific path and pass it: `repowise status $ARGUMENTS`
