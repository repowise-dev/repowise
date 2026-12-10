# Hooks reference

The exact entries repowise writes for its agent hooks, and how to run them by
hand. For what each hook does and when it fires, see [HOOKS.md](../agent/HOOKS.md).

## Entries and commands

| Client | Hook type | Matcher | Command | Written to |
|--------|-----------|---------|---------|------------|
| Claude Code | `SessionStart` | `startup\|resume\|clear` | `repowise-augment` (guarded) | `~/.claude/settings.json` |
| Claude Code | `SubagentStart` | `.*` | `repowise-augment` (guarded) | `~/.claude/settings.json` |
| Claude Code | `PostToolUse` | `Grep\|Glob\|Read\|Edit\|Write\|mcp__.*[Rr]epowise.*__.*` | `repowise-augment` (guarded) | `~/.claude/settings.json` |
| Claude Code | `PostToolUseFailure` | `Read\|Edit\|Write\|Grep\|Glob\|NotebookEdit` | `repowise-augment` (guarded) | `~/.claude/settings.json` |
| Claude Code | `PreToolUse` (command rewrite, on by default) | `Bash\|PowerShell` | `repowise-rewrite` (guarded in the plugin) | `~/.claude/settings.json`, or the plugin's `hooks.json` |
| Claude Code | `PostToolUse` (decision capture prompt, stale-wiki notice) | `Bash\|PowerShell` | `repowise-augment`, only when the payload holds `git commit`, `git pull`, `git merge`, `git rebase` or `git cherry-pick` (guarded) | `~/.claude/settings.json`, or the plugin's `hooks.json` |
| Claude Code | `Stop` (opt-in decision stop prompt) | none | `repowise-augment --decision-stop` (guarded) | `~/.claude/settings.json`, or the plugin's `hooks.json` |
| Claude Code | `PostToolUse` and `PostToolUseFailure` (opt-in coverage re-ingest) | `Bash\|PowerShell` | `repowise-augment --coverage-only` (guarded) | the repo's `.claude/settings.local.json` |
| Claude Code | `PreToolUse` (opt-in health gate) | `Bash\|PowerShell` | `repowise-augment --health-gate` (guarded) | the repo's `.claude/settings.local.json` |
| Codex | `PreToolUse` (opt-in) | the shell tool | `repowise-rewrite --agent codex` | `~/.codex/hooks.json` |
| Codex | `SessionStart` | `startup\|resume\|clear` | `repowise-augment --client codex` | the repo's `.codex/hooks.json` |
| Codex | `PostToolUse` | `Bash\|shell_command`, `apply_patch\|Edit\|Write` | `repowise-augment --client codex` | the repo's `.codex/hooks.json` |
| Pi | `PreToolUse` (opt-in) | the shell tool (`bash`, `powershell`) | `repowise-rewrite --agent pi` | the extension's `tool_call` handler (`plugins/pi/repowise.ts`) |
| Pi | `SessionStart` | first user run of the session | `repowise-augment --client pi` | the extension's `before_agent_start` handler |
| Pi | `PostToolUse` | `read`, `edit`, `write`, `grep`, `find`, `bash`, `mcp__repowise__*` | `repowise-augment --client pi` | the extension's `tool_result` handler |
| Pi | `PostToolUseFailure` | `read`, `edit`, `write`, `grep`, `find` | `repowise-augment --client pi` | the extension's `tool_result` handler |

Which switch turns each optional entry on or off:

| Entry | Switch |
|-------|--------|
| Command rewrite (Claude Code) | On by default: `repowise init` installs it (an interactive run asks, default Yes; `--yes` or no terminal installs it), and the Claude Code plugin's `hooks.json` ships it. `repowise init --no-distill-hook` (or `--no-editor-setup`) leaves it off, a repo that opted out stays off, and `repowise hook rewrite uninstall` removes it. `repowise hook rewrite install` adds it by hand. A rewrite follows your Claude Code rules for the original command: deny or ask leaves it alone, allow rewrites and allows it, no rule rewrites it and allows a read-only command, asks otherwise |
| Command rewrite (Codex) | Opt in: `repowise hook rewrite install`, which also writes the Codex entry when `~/.codex` exists |
| Decision capture prompt | On by default; `init` and the plugin install the entry, `repowise decision config capture-prompt --off` turns it off for one repo ([decisions](../layers/DECISIONS.md)). The entry is per install; a shell call that names none of those Git operations costs one shell start and never starts Python |
| Decision stop prompt | Off by default; `init` and the plugin install the entry, `repowise config set decisions.stop_prompt true` turns it on for one repo. With it off, a stop costs one read of `.repowise/config.yaml` |
| Coverage re-ingest | `hooks.coverage_reingest: true` in `.repowise/config.yaml`, applied by the next `repowise coverage add`, `init` or `update` ([test intelligence](../layers/TEST_INTELLIGENCE.md)) |
| Health gate | `repowise hook health-gate install`, which writes `hooks.health_gate: true` and the entry together |

The Claude Code plugin does not carry the coverage re-ingest or health-gate entries.
`repowise uninstall` removes them.

## The presence guard

Claude Code commands marked "guarded" are written wrapped in a presence check:

```sh
if command -v repowise-augment >/dev/null 2>&1; then exec repowise-augment; fi
```

The Claude Code plugin ships these hooks independently of the CLI, so "plugin
installed, `repowise` not installed" is a supported state. A partial install
reaches it too: on Windows a running MCP server holds `repowise.exe` open, so an
installer can stop after writing only some console scripts. Without the guard,
either state prints `command not found` on every matched tool call. The guard is
POSIX (`command -v` plus `exec`), forwards stdin unchanged, and behaves
identically when the script is present. An install carrying the bare name is
rewritten on the next `repowise init`.

Codex hooks carry no shell guard, because a Codex hook command is not
documented to run through a shell. The repo's `.codex/hooks.json` names
`repowise-augment` bare when it is on PATH and by the absolute path of the
install that wrote it when it is not.

## Other settings `init` writes

- `SessionStart` excludes `compact`: the block usually survives compaction in
  the summary, and emitting it again would double it.
- `env.ENABLE_TOOL_SEARCH=true` is set in `~/.claude/settings.json` so MCP tool
  schemas load on demand. A value you already set, including `false`, is left
  alone.
- `repowise init --no-editor-setup` (or `REPOWISE_SKIP_EDITOR_SETUP=1`) writes
  none of the Claude Code entries above and skips MCP registration.

## Entry points

`repowise-augment` is the import-isolated console script the agent hooks call;
`repowise augment` is the same engine as a CLI subcommand. `repowise-rewrite`
backs the command-rewrite hook. None of them is meant for everyday manual use.
See [CLI reference](CLI_REFERENCE.md#repowise-augment).

## Hook ledger

`repowise hook stats` and `repowise hook backfill` read and seed the local
ledger in `.repowise/sessions/sessions.db`. Flags:
[`hook stats`](CLI_REFERENCE.md#repowise-hook-stats),
[`hook backfill`](CLI_REFERENCE.md#repowise-hook-backfill).
