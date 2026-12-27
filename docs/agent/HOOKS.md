# Hooks

Hooks give your agent context at the moment it needs it, and keep your index
fresh, without you asking. `repowise init` installs the main ones. This page
shows what each hook does and how to turn it on or off.

```bash
repowise init              # installs the git hooks and the Claude Code hooks
repowise hook status       # which git hooks are installed
repowise hook stats        # what the agent hooks said, and whether the agent acted
```

There are two families:

- **Git hooks** keep the wiki and graph in step with your code.
- **Agent hooks** feed graph, git, health and decision context into Claude Code,
  Codex and Cursor.

Every agent hook makes **no LLM calls and no network calls**. It reads the local
index (`wiki.db`) and `git`. If a hook fails, it exits quietly and never blocks
your agent.

The exact settings entries, matchers and limits are in the
[hooks reference](../reference/HOOKS_REFERENCE.md).

---

## At a glance

| Hook | Family | Installed by | Fires on | What it does |
|------|--------|--------------|----------|--------------|
| **Post-commit auto-sync** | git | `repowise init`, or `repowise hook install` | every `git commit` | Runs `repowise update` in the background |
| **Pre-commit security check** (opt-in) | git | `repowise hook install --security` | every `git commit` | Blocks a commit that adds a security finding at or above `high` ([details](../layers/SECURITY.md#before-a-commit---staged)) |
| **SessionStart context** | Claude Code | `repowise init` | session `startup` / `resume` / `clear` | Says when the index is behind |
| **SubagentStart steer** | Claude Code | `repowise init` | each subagent start | Tells the subagent to call repowise first |
| **PostToolUse enrichment** | Claude Code | `repowise init` | `Grep` / `Glob` / `Read` / `Edit` / `Write` / repowise MCP calls | Adds graph context to searches, and decisions and bug history to edits |
| **Wrong-path rescue** | Claude Code | `repowise init` | a tool call on a path that does not exist | Names the file the agent probably meant |
| **Decision capture prompt** | Claude Code, Codex | `repowise init`, or the Claude Code plugin | a fresh `git commit` whose message states a choice | Asks the agent, once a session, to record the decision |
| **Decision stop prompt** (opt-in) | Claude Code | `repowise config set decisions.stop_prompt true` | the agent stopping after real work | Asks the agent to record a decision it reasoned out |
| **Coverage re-ingest** (opt-in) | Claude Code | `hooks.coverage_reingest: true` | shell commands | Re-reads a fresh full-suite coverage report in the background |
| **Health gate** (opt-in) | Claude Code | `repowise hook health-gate install` | `git commit` / `git push` | Blocks the command when `repowise health check` fails ([details](../start/CI.md#before-an-agent-commits-or-pushes)) |
| **Command rewrite (distill)** | Claude Code | `repowise init`, or the plugin | shell commands | Rewrites noisy commands to `repowise distill <cmd>` |
| **Shorter output (distill)** | Claude Code | `repowise init`, or the plugin | a shell command that printed 4,000 characters or more | Shortens the output after the command ran, in a repo that said yes to the `init` question |
| **Command rewrite (distill)** | Codex, Cursor | `repowise agents add --target=codex` or `--target=cursor`, or `repowise hook rewrite install` | shell commands | The same, for commands that need no approval |
| **Codex context and staleness** | Codex | `repowise init --codex` | session start, edits, shell | Reminds Codex to use the MCP tools and flags stale context after git operations |

Each agent hook records what it said and whether the agent acted on it. See
[Hook efficacy](#hook-efficacy-repowise-hook-stats).

---

## Git hooks: auto-sync on commit, pull and rebase

After every commit (`post-commit`), pull or merge (`post-merge`), and rebase or
amend (`post-rewrite`), these hooks run `repowise update` in the background, so
docs, dependency edges and health follow your code without blocking your
terminal. A branch switch does not start an update.

```bash
repowise hook install              # current repo
repowise hook install --workspace  # every repo in the workspace
repowise hook status
repowise hook uninstall
```

Each hook is marker-delimited, so it coexists with other tools' hooks in the same
file: repowise only touches the block between its own markers. See
[Keeping the index fresh](../scale/AUTO_SYNC.md) for every sync method, and
[WORKTREES.md](../scale/WORKTREES.md) for how worktrees seed from the base checkout.

Prefer manual updates? Pass `--no-hook` to `init` and run `repowise update` yourself. The
SessionStart hook tells the agent when the index falls behind.

---

## Claude Code agent hooks

`repowise init` installs these into your global `~/.claude/settings.json`,
keeping your own hooks and updating repowise's entries in place on the next
`init` or `update`. They all run the lightweight `repowise-augment` entry
point, pinned to the absolute path of the install that wrote it, so a CLI in a
virtual environment that is not on PATH still runs its hooks.
`repowise agents refresh` repoints them at the install you run it from, and
`repowise doctor` warns ("Agent hook scripts") when an entry point cannot be
found. The plugin's hooks and the repo's `.claude/settings.local.json` hooks
use the bare name, so for those put the install's scripts directory on PATH.

`repowise init --no-editor-setup` skips this group, along with the MCP server
registration. Use it for a scratch clone, a worktree or a benchmark loop where
machine-wide config should not change. `REPOWISE_SKIP_EDITOR_SETUP=1` does the
same in CI. The index is identical either way.

### SessionStart: freshness and relevant decisions

This hook says only what is true and not already in context, and stays silent
otherwise. A current index says nothing, since the generated `CLAUDE.md`
already carries the indexed commit.

- **No generated `CLAUDE.md`** (a plugin-only install): one line telling the
  agent to call a repowise tool first.
- **Update running**: a "catching up" notice.
- **Index behind**: the indexed commit against `HEAD`, how many files changed,
  and how to tell a stale answer (a `stale_warning` appears only when a file
  the response served has changed).
- **Setup unfinished**: one line with the steps left and
  `repowise next --prompt setup`, until setup is done or dismissed. A fresh
  install's first session does not show it.

You, not the agent, see a one-line message when a newer release is out, at most
once a day per release. It comes from the update check already cached, and
`REPOWISE_OFFLINE` or `DO_NOT_TRACK` turns it off.

`repowise decision config session-start --on` also adds the decisions most
relevant to this session, judged from the files you have been changing. It adds
nothing when none is relevant enough.

### SubagentStart: steer for subagents

Subagents never get `SessionStart`, so in an indexed repo this hook gives each
one the call-repowise-first steer before its first prompt, and nothing else.

### PostToolUse: enrichment on tool calls

One hook, matched on `Grep`, `Glob`, `Read`, `Edit`, `Write` and repowise MCP
calls, does several jobs.

**Search enrichment.** On a broad or zero-result search, repowise appends
context from the index:

| Field | What it tells the agent |
|-------|------------------------|
| **Symbols** | Functions, classes and methods defined in the file |
| **Imported by** | Files that depend on this file |
| **Depends on** | What this file imports |
| **Git** | Hotspot status, bus factor and owner |

```
[repowise] 2 related file(s) found:

  src/billing/invoice_service.py
    Symbols: class:InvoiceService, method:__init__, function:_now_iso
    Imported by: api/routes.py, jobs/reconcile.py
    Depends on: models.py, tax.py
    Git: HOTSPOT, bus-factor=1, owner=alice
```

The same hook gives these notices and shorter reads. Thresholds and caps are in
the [hooks reference](../reference/HOOKS_REFERENCE.md#notice-limits).

| Surface | What the agent gets |
|---------|---------------------|
| **Read notice** | A warning when a file changed since this session last read it |
| **Skeleton read** | A large file's signatures with real line numbers, so the agent reads only the bodies it needs |
| **Re-read collapse** | A short note in place of a range it already read and that has not changed. Reading again returns the content |
| **Search digest** (opt-in) | A flood of grep results as one summary per file, most central files first |
| **Glob timeout** | An answer from the index when a `Glob` runs out of time on Windows |
| **Decision notice** | One line for each decision in force over the file it edits |
| **Bug history** | A heads-up when it edits a file with [repeated bug fixes](../layers/BUG_HISTORY.md) |
| **Commit upkeep** (opt-in) | After a commit, the decisions its files are under and the command to settle each |
| **Stop prompt** (opt-in) | A request to record a decision, for sessions that never commit |

A decision notice looks like this. `get_why(id=...)` and
`repowise decision show` accept the id, and `needs review` means the code it
names has moved:

```
... is governed by a standing decision: Keep retries in the client. The server is not idempotent. (id 3f9a1c2e, needs review)
```

Skeleton reads and re-read collapse come on with the rewrite-hook question in
`repowise init`. Toggle all three read and search surfaces per repo:

```bash
repowise hook read-skeleton install    # or uninstall, or status
repowise hook read-reread install
repowise hook search-digest install
```

`repowise saved` shows what each one saved. Config keys:
[the `hooks:` block](../reference/CONFIG.md#the-hooks-block).

Every decision line follows `decisions.mode`. `read_only` keeps the edit notice
and the upkeep line and drops the prompts to record. `off` silences them all.
`repowise decision list` and `show` report how often each decision reached an
agent. See [decisions](../layers/DECISIONS.md) and
[the mode setting](../reference/CONFIG.md#mode).

### PostToolUseFailure: wrong-path rescue

An agent that guesses the wrong directory for a file gets "Path does not exist"
and burns a turn hunting. The index knows where that filename lives:

```
[repowise] billing/invoice.py is not in this tree.
The only indexed invoice.py is src/billing/invoice.py
```

It speaks only when the basename resolves to exactly one indexed file that is
still on disk, and stays silent otherwise (an ambiguous name, a directory, a
failure Claude Code already answered with "Did you mean").

---

## Command-rewrite hook (distill)

The rewrite hook turns noisy shell commands into
[`repowise distill <cmd>`](DISTILL.md), which puts errors first, keeps the exit
code, and lets the agent restore anything left out. On Claude Code,
`repowise init` installs it (an interactive run asks first, and
`--no-distill-hook` skips it), and the plugin ships the same hook. For Codex
and Cursor, `repowise agents add` installs it with the rest of the setup.

```bash
repowise hook rewrite install
repowise hook rewrite status
repowise hook rewrite uninstall
```

On Claude Code a rewrite follows your permission rules for the command as you
wrote it. With no rule, read-only commands run without a prompt, and tests,
builds and installs ask. Codex and Cursor get only the rewrites that need no
approval. Details:
[DISTILL.md](DISTILL.md#3-the-command-rewrite-hook-claude-code--codex).

On Claude Code, in a repo that said yes to the `repowise init` question, a command
the rewrite leaves alone, as in `auto` mode, can still get a shorter output: the `Bash|PowerShell` PostToolUse entry replaces a long result
after the command ran. The command is not touched and nothing asks. Failed
commands keep their full output. Details:
[DISTILL.md](DISTILL.md#4-shortening-after-the-command-ran-claude-code).

---

## Codex hooks

`repowise init --codex` writes project-local `.codex/hooks.json` (your global
`~/.codex/config.toml` is untouched):

- **SessionStart**: a short note reminding Codex to use the repowise MCP tools,
  the same setup line Claude Code receives while the finish-setup pass is
  offered, plus the same relevance-ranked decisions when
  `decisions.session_start` is on.
- **PostToolUse** (the shell tool, and `apply_patch` / `Edit` / `Write`): after
  a successful `git commit`, `merge`, `rebase`, `cherry-pick` or `pull`, compares
  `HEAD` with the last indexed commit and flags that context may be stale.

The matcher covers both names Codex uses for its shell tool, `shell_command`
and `Bash`. Codex has no `Read` / `Grep` / `Glob` tools to enrich, so repowise
watches its shell instead. Full setup: [CODEX.md](CODEX.md).

---

## Hook efficacy: `repowise hook stats`

The agent hooks keep a local ledger in `.repowise/sessions/sessions.db`: what
each hook said, and whether the agent then did what it pointed at, judged from
your own Claude Code transcripts, which `update` reads locally while
`hooks.measure` is on. Nothing leaves the machine.

```bash
repowise hook stats                        # per-surface firing counts and action rates
repowise hook backfill --all-projects      # seed the ledger from existing transcripts
```

Flags and the `--reset` upgrade step: [CLI reference](../reference/CLI_REFERENCE.md#repowise-hook-stats).

---

## What gets written where

Claude Code hooks go to `~/.claude/settings.json`, Codex hooks to the repo's
`.codex/hooks.json`, and the Codex and Cursor rewrite hooks to
`~/.codex/hooks.json` and `~/.cursor/hooks.json`. The two opt-in Claude Code
hooks for one repo, coverage re-ingest and the health gate, go to its
`.claude/settings.local.json`. Every entry, matcher and command is in the
[hooks reference](../reference/HOOKS_REFERENCE.md#entries-and-commands).

--------|-----------|---------|------------|
| Claude Code | `SessionStart` | `startup\|resume\|clear` | `~/.claude/settings.json` |
| Claude Code | `SubagentStart` | `.*` | `~/.claude/settings.json` |
| Claude Code | `PostToolUse` | `Grep\|Glob\|Read\|Edit\|Write\|mcp__.*[Rr]epowise.*__.*` | `~/.claude/settings.json` |
| Claude Code | `PostToolUseFailure` | `Read\|Edit\|Write\|Grep\|Glob\|NotebookEdit` | `~/.claude/settings.json` |
| Claude Code | `PreToolUse` (rewrite, on by default) | `Bash\|PowerShell` | `~/.claude/settings.json`, or the plugin's `hooks.json` |
| Claude Code | `PostToolUse` (decision capture prompt, shorter output) | `Bash\|PowerShell` | `~/.claude/settings.json`, or the plugin's `hooks.json` |
| Claude Code | `Stop` (decision stop prompt, silent until switched on) | none | `~/.claude/settings.json`, or the plugin's `hooks.json` |
| Claude Code | `PostToolUse` and `PostToolUseFailure` (opt-in coverage re-ingest) | `Bash\|PowerShell` | the repo's `.claude/settings.local.json` |
| Codex | `SessionStart` | `startup\|resume\|clear` | the repo's `.codex/hooks.json` |
| Codex | `PostToolUse` | `Bash\|shell_command`, `apply_patch\|Edit\|Write` | the repo's `.codex/hooks.json` |
| Cursor | `preToolUse` (opt-in rewrite) | `Shell` | `~/.cursor/hooks.json` |

The capture prompt's entry starts `repowise-augment` only when the shell
command contains a `git commit`, `pull`, `merge`, `rebase` or `cherry-pick`, or
when the call's payload is 4,000 characters or more, so other shell calls cost
only the shell start. `init` skips it when the
repowise plugin already ships it.

The coverage re-ingest entries are written by the next `repowise coverage add`,
`init` or `update` once `hooks.coverage_reingest: true` is set, and removed when
the key is false or gone. Command strings and the other settings `init`
writes: [hooks reference](../reference/HOOKS_REFERENCE.md).

---

## Hooks vs MCP tools

- **Hooks** are passive. They fire on every search, edit or session start,
  whether or not the agent is thinking about graph context.
- **[MCP tools](MCP_TOOLS.md)** are on-demand and return richer output: full
  documentation, risk, decision history, dependency paths.

For day-to-day coding the hooks supply most of the context. The MCP tools are
there for deeper questions.
