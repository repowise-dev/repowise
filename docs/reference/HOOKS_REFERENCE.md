# Hooks reference

Use this page to look up the exact entries repowise writes for its agent hooks,
the switch for each one, and their limits. For what each hook does, see
[HOOKS.md](../agent/HOOKS.md).

## Entries and commands

| Client | Hook type | Matcher | Command | Written to |
|--------|-----------|---------|---------|------------|
| Claude Code | `SessionStart` | `startup\|resume\|clear` | `repowise-augment` (guarded) | `~/.claude/settings.json` |
| Claude Code | `SubagentStart` | `.*` | `repowise-augment` (guarded) | `~/.claude/settings.json` |
| Claude Code | `PostToolUse` | `Grep\|Glob\|Read\|Edit\|Write\|mcp__.*[Rr]epowise.*__.*` | `repowise-augment` (guarded) | `~/.claude/settings.json` |
| Claude Code | `PostToolUseFailure` | `Read\|Edit\|Write\|Grep\|Glob\|NotebookEdit` | `repowise-augment` (guarded) | `~/.claude/settings.json` |
| Claude Code | `PreToolUse` (command rewrite, on by default) | `Bash\|PowerShell` | `repowise-rewrite` (guarded in the plugin) | `~/.claude/settings.json`, or the plugin's `hooks.json` |
| Claude Code | `PostToolUse` (decision capture prompt, stale-wiki notice, shorter output) | `Bash\|PowerShell` | `repowise-augment`, only when the payload is 4,000 characters or more, or holds `git commit`, `git pull`, `git merge`, `git rebase` or `git cherry-pick` (guarded) | `~/.claude/settings.json`, or the plugin's `hooks.json` |
| Claude Code | `Stop` (opt-in decision stop prompt) | none | `repowise-augment --decision-stop` (guarded) | `~/.claude/settings.json`, or the plugin's `hooks.json` |
| Claude Code | `PostToolUse` and `PostToolUseFailure` (opt-in coverage re-ingest) | `Bash\|PowerShell` | `repowise-augment --coverage-only` (guarded) | the repo's `.claude/settings.local.json` |
| Claude Code | `PreToolUse` (opt-in health gate) | `Bash\|PowerShell` | `repowise-augment --health-gate` (guarded) | the repo's `.claude/settings.local.json` |
| Codex | `PreToolUse` (command rewrite) | the shell tool | `repowise-rewrite --agent codex` | `~/.codex/hooks.json` |
| Codex | `SessionStart` | `startup\|resume\|clear` | `repowise-augment --client codex` | the repo's `.codex/hooks.json` |
| Codex | `PostToolUse` | `Bash\|shell_command`, `apply_patch\|Edit\|Write` | `repowise-augment --client codex` | the repo's `.codex/hooks.json` |
| Cursor | `preToolUse` (command rewrite) | `Shell` | `repowise-rewrite --agent cursor` | `~/.cursor/hooks.json` |

Which switch turns each optional entry on or off:

| Entry | Switch |
|-------|--------|
| Command rewrite (Claude Code) | On by default: `repowise init` installs it (an interactive run asks, default Yes) and the Claude Code plugin ships it. `repowise init --no-distill-hook` (or `--no-editor-setup`) leaves it off, `repowise hook rewrite uninstall` removes it, and `repowise hook rewrite install` adds it. A rewrite follows your Claude Code permission rules for the original command: deny or ask leaves it alone, allow rewrites it, and with no rule it rewrites and allows a read-only command and asks for others (`auto` and `dontAsk` leave such a command alone, `bypassPermissions` allows it) |
| Command rewrite (Codex, Cursor) | `repowise agents add --target=codex` or `--target=cursor` installs it at user scope, which the default `--scope both` includes. `repowise hook rewrite install` adds the entry too when `~/.codex` or `~/.cursor` exists |
| Shorter output after a command | `distill.commands.enabled: true` in `.repowise/config.yaml`, which a yes to the `repowise init` question writes. It shares the decision capture entry |
| Decision capture prompt | On by default. `init` and the plugin install the entry, and `repowise decision config capture-prompt --off` turns it off for one repo ([decisions](../layers/DECISIONS.md)) |
| Decision stop prompt | Off by default. `init` and the plugin install the entry, and `repowise config set decisions.stop_prompt true` turns it on for one repo |
| Coverage re-ingest | `hooks.coverage_reingest: true` in `.repowise/config.yaml`, applied by the next `repowise coverage add`, `init` or `update` ([test intelligence](../layers/TEST_INTELLIGENCE.md)) |
| Health gate | `repowise hook health-gate install`, which writes `hooks.health_gate: true` and the entry together |

The decision capture entry starts `repowise-augment` only for the git commands
listed and for a payload of 4,000 characters or more, so other shell calls cost
only the shell start. `init` skips it when the
repowise plugin already ships it. The coverage re-ingest entries are removed when
the key is false or gone.

The Claude Code plugin does not carry the coverage re-ingest or health-gate entries.
`repowise uninstall` removes them.

## Notice limits

What each surface of the `PostToolUse` and `Stop` hooks waits for, and how often it speaks.

| Surface | Switch | Rule |
|---------|--------|------|
| Read notice | always on | Fires when an indexed file changed after the session's previous read of it, and points at `get_context(..., include=["skeleton"])` for questions about structure |
| Skeleton read | `hooks.read_skeleton` | An unbounded `Read` of a large indexed file, once per file per session. Bodies collapse to `... N lines (a-b)` markers. A very large file comes back as one line per symbol. A file edited since the last index, or read again with no range, comes back whole. An `Edit` or `Write` on a file read only as a skeleton raises a one-line warning until it is read in full |
| Re-read collapse | `hooks.read_reread` | A `Read` of a range already read, with no edit between and the same bytes. Never twice in a row. When the bytes changed on disk, the agent gets the file and a line saying so |
| Search digest | `hooks.search_digest` | A grep that returns 50 or more lines across three or more files. Each file is listed with its match count and anchor lines, ranked by graph centrality, top ten first. Context greps (`-C`, `-A`, `-B`) and `files_with_matches` results are never digested |
| Shorter output | `distill.commands.enabled` | A successful `Bash` or `PowerShell` call with 4,000 to 30,000 characters of stdout, from one command distill knows. The shortened text stays under 10,000 characters, or the output is left alone |
| Decision notice | `decisions.mode` | Up to three decisions per file, each once a session, at most six notices a session |
| Commit upkeep | `decisions.upkeep_prompt` | One line naming up to three decisions, with the command for each outcome: still holds (`decision reaffirm`), replaced, or knowingly broken (`decision deprecate`) |
| Stop prompt | `decisions.stop_prompt` | First ask after 20 tool calls, the next after 60 more, the last after 180 more. A decision recorded since the last ask restarts the count |
| Session-start decisions | `decisions.session_start` | At most 400 tokens, scored against uncommitted and branch-changed files, the previous session's edits and words in the branch name |
| Wrong-path rescue | always on | Speaks only when exactly one indexed file, still on disk, has that name. Silent for a directory, or when Claude Code already suggested a file |

Every decision line a hook delivers is recorded in
`.repowise/sessions/sessions.db`.

## What the rewrite hook changes

With no Claude Code rule for a command, its rewrite runs without a prompt only
when every part of it is read-only:

- `git status`, `git log`, `git diff`, `git show`, `gh pr diff`
- `grep`, `rg`, `git grep`, and `ls`, `tree`, `find`, `fd`, `git ls-files`
- `tail`, `cat` of a log, `docker logs`, `kubectl logs`, `journalctl`, and a
  single-file `cat`
- `tsc --noEmit`

Test runners, linters, builds, installs and `terraform plan` run project code or
write files. They are still rewritten, and the agent asks first. Codex and Cursor
cannot show that prompt, so there only commands that run without one are rewritten. A read-only
command asks too when it does any of these:

- names a path outside the repo
- changes folder with a pattern, a flag or a plain name while `CDPATH` is set
- holds a variable, or a glob or braces that could reach outside the repo or add a flag
- runs through an environment prefix, a path or a wrapper (`FOO=1 git log`, `npx tsc`)
- redirects to a file
- carries a flag that writes or runs a program (`git diff --ext-diff`, `rg --pre`,
  `find -fprint`), or follows links (`grep -R`, `find -L`, `rg -L`, `tree -l`)

These are never rewritten:

- substitution (backticks, `$()`), redirections to files and background `&`
- watch and follow modes (`--watch`, `tail -f`)
- trivial commands on the ignore list, and commands already prefixed
- PowerShell-native constructs (cmdlets, `& "path"`, backtick continuations)
  and PowerShell aliases such as `ls`, `cat` and `find`
- commands in repos with no `.repowise/` in the folder or above it
- in PowerShell, any command containing `|`, `&`, `;`, `<`, `>` or a backtick
- any shape the hook does not recognize

In Bash, Git Bash on Windows included, a chain (`&&`, `||`, `;`) or pipeline is rewritten as one
quoted command when every part is recognized, inert (`cd`, `echo`), a read-only
`cat`/`sed`/`wc`/`sort`, or a stdin filter after a pipe. A chain runs without a
prompt only when every part does, so `git status && pytest` asks unless you
allow `pytest`. A single pipe into `head`, `tail`, `grep` or `rg` runs inside
distill's own shell (`pytest -q | head -50` becomes
`repowise distill "pytest -q | head -50"`). Shell characters inside quotes are
text, so `pytest -k "a|b"` is rewritten.

## The presence guard

Claude Code commands marked "guarded" are written wrapped in a presence check:

```sh
if command -v repowise-augment >/dev/null 2>&1; then exec repowise-augment; fi
```

The guard keeps a hook silent when the Claude Code plugin is installed without
the CLI, or after a partial install, instead of printing `command not found` on
every matched tool call. An entry with the bare name is rewritten on the next
`repowise init`.

Codex hooks carry no shell guard, because a Codex hook command is not
documented to run through a shell. The repo's `.codex/hooks.json` names
`repowise-augment` bare when it is on PATH and by the absolute path of the
install that wrote it when it is not.

## Other settings `init` writes

- `SessionStart` does not match `compact`, because the block usually survives
  compaction in the summary.
- `env.ENABLE_TOOL_SEARCH=true` is set in `~/.claude/settings.json` so MCP tool
  schemas load on demand. A value you already set, including `false`, is left
  alone. `repowise uninstall` removes it if `init` added it.
- `repowise init --no-editor-setup` (or `REPOWISE_SKIP_EDITOR_SETUP=1`) writes
  none of the Claude Code entries above and skips MCP registration.

## Entry points

`repowise-augment` is the console script the agent hooks call, and
`repowise augment` is the same engine as a CLI subcommand. `repowise-rewrite`
backs the command-rewrite hook. None of them is meant for everyday manual use.
See [CLI reference](CLI_REFERENCE.md#repowise-augment).

## Hook ledger

`repowise hook stats` and `repowise hook backfill` read and seed the local
ledger in `.repowise/sessions/sessions.db`. Flags:
[`hook stats`](CLI_REFERENCE.md#repowise-hook-stats),
[`hook backfill`](CLI_REFERENCE.md#repowise-hook-backfill).
