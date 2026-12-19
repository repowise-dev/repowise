# Hooks

This page shows which hooks repowise installs, what each one tells your agent,
and how to turn them on or off. The hooks get context to your agent and keep
your index fresh without you asking. There are two families:

- **Git hooks** keep the wiki and graph in step with your code.
- **Agent hooks** feed graph, git, health and decision context into Claude Code
  and Codex at the moment the agent needs it.

Every agent hook makes **no LLM calls and no network calls**. It reads the local
index (`wiki.db`) and `git`. Any failure exits `0` silently, so a broken
environment never blocks your agent.

For the exact settings entries each install writes, see the
[hooks reference](../reference/HOOKS_REFERENCE.md).

---

## At a glance

| Hook | Family | Installed by | Fires on | What it does |
|------|--------|--------------|----------|--------------|
| **Post-commit auto-sync** | git | `repowise init` by default (`--no-hook` skips it), or `repowise hook install` | every `git commit` | Runs `repowise update` in the background so the wiki tracks your code |
| **Pre-commit security check** | git | `repowise hook install --security` (opt-in) | every `git commit` | Runs `repowise security check --staged` and blocks a commit that adds a finding at or above `high` ([details](../layers/SECURITY.md#before-a-commit---staged)) |
| **SessionStart context** | Claude Code | `repowise init` | session `startup` / `resume` / `clear` | Index-freshness line, plus the decisions relevant to this session when `decisions.session_start` is on |
| **SubagentStart steer** | Claude Code | `repowise init` | each subagent start | Injects the steer into the subagent before its first prompt |
| **PostToolUse enrichment** | Claude Code | `repowise init` | `Grep` / `Glob` / `Read` / `Edit` / `Write` / repowise MCP calls | Graph context on searches, read notices, edit-time decision and bug-history notices |
| **Wrong-path rescue** | Claude Code | `repowise init` | a path tool call that failed on a path this tree does not have | Names the file when exactly one indexed file carries that basename; silent otherwise |
| **Decision capture prompt** | Claude Code, Codex | `repowise init` and the Claude Code plugin; `repowise decision config capture-prompt --off` silences it per repository | a fresh `git commit` via `Bash` / `PowerShell` whose message states a choice | Once a session, asks the agent to record the decision with `repowise decision add --agent`; it comes into force when that commit merges |
| **Decision stop prompt** (opt-in) | Claude Code | `repowise init` and the Claude Code plugin; silent until `repowise config set decisions.stop_prompt true` | the agent stopping after 20 or more tool calls with no decision recorded | Asks the agent to record a decision it reasoned out or reply that there is none, at most three times a session |
| **Coverage re-ingest** (opt-in) | Claude Code | `hooks.coverage_reingest: true`, then the next `repowise coverage add` / `init` / `update` | `Bash` / `PowerShell` | Re-ingests a fresh full-suite coverage report in the background |
| **Health gate** (opt-in) | Claude Code | `repowise hook health-gate install` | `git commit` / `git push` via `Bash` / `PowerShell` | Runs `repowise health check` on what the command records and blocks it when the gate fails ([details](../start/CI.md#before-an-agent-commits-or-pushes)) |
| **Command rewrite (distill)** | Claude Code (on by default), Codex and Cursor (opt-in) | Claude Code: `repowise init` (`--no-distill-hook` skips it) and the plugin. Codex and Cursor: `repowise hook rewrite install` | `Bash` / `PowerShell` (Cursor: `Shell`) | Rewrites noisy commands to `repowise distill <cmd>` |
| **Codex context and staleness** | Codex | `repowise init --codex` | SessionStart, edits, shell | Reminds Codex to use the MCP tools and flags stale context after git operations |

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

Prefer manual updates? Skip this hook and run `repowise update` yourself. The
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

- **No generated `CLAUDE.md` block** (a plugin-only install): the line telling
  the agent to call a Repowise tool first.
- **Update running**: a "catching up" notice.
- **Index behind**: indexed commit vs `HEAD` with a changed-file count, and the
  trust rule (a `stale_warning` fires only when a file a response served has
  changed).
- **Setup unfinished**: one line with the steps left and
  `repowise next --prompt setup`. Silent once setup is done or dismissed, and
  in a fresh install's first session.

A newer Repowise release is shown to you, not the agent, as a one-line message
with the upgrade command, at most once a day per release. The hook reads the
release check the CLI and MCP server already cached and never checks PyPI
itself. `REPOWISE_OFFLINE` or `DO_NOT_TRACK` turns it off with the rest of the
update check.

With `decisions.session_start: true` (off by default, `repowise decision
config session-start --on`) it also carries the decisions most relevant to
this session, scored against the likely working set (dirty, staged and
branch-changed files, the previous session's edits, branch-name tokens) under
a 400-token cap. If nothing is relevant enough, nothing is injected.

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

**Search-flood digests.** With `hooks.search_digest: true`, a grep that
returns 50 or more lines across three or more files comes back as a per-file
digest: each file with its match count and anchor lines, ranked by graph
centrality, top ten first. Context greps (`-C`, `-A`, `-B`) and
`files_with_matches` results are never digested.

**Read notices.** On a `Read` of an indexed file, repowise warns when the file
changed after the session's previous read of it, and points at
`get_context(..., include=["skeleton"])` for structure-level questions.

**Skeleton reads** (`hooks.read_skeleton`). An unbounded `Read` of a large
indexed file returns its skeleton, once per file per session. Signatures keep
their real line numbers and bodies collapse to `... N lines (a-b)` markers, so
the agent can range-read any elided span. A very large file comes back as an
outline (one line per symbol). A file edited since the last index, or read
again with no range, comes back whole. An `Edit` or `Write` on a file read
only as a skeleton raises a one-line warning until it is read in full.

**Re-read collapse** (`hooks.read_reread`). A `Read` of a range the session
already read, with no edit between and the same bytes, comes back as a short
notice naming the earlier read. When the bytes changed on disk, the agent gets
the file plus a line saying so. It never applies twice in a row, so one more
Read always returns the content.

**Glob timeouts.** On Windows a `Glob` can run out of time and return nothing.
repowise then answers it from the index, which holds every path.

**Edit-time notices.** When the agent edits a file governed by decisions in
force, it gets up to three of them, one line each with the rationale, once per
session per decision and at most six per session. Each line ends with the
decision's short id, which `get_why(id=...)` and `repowise decision show`
accept, and says `needs review` when the code it names has moved since it was
accepted:
`... is governed by a standing decision: Keep retries in the client. The server is not idempotent. (id 3f9a1c2e, needs review)` A file with a repeated
bug-fix history gets a one-line heads-up too (see
[bug history](../layers/BUG_HISTORY.md)).

**Commit-time upkeep.** With `decisions.upkeep_prompt: true` (off by default),
a commit that changes governed files gets one line naming up to three of their
decisions and the command for each outcome: still holds (`decision
reaffirm`), replaced, or knowingly broken (`decision deprecate`).

**Session-end capture.** Many choices are made in sessions that never commit.
With `decisions.stop_prompt: true` (off by default), the Stop hook asks the
agent to record any durable choice it reasoned out with
`repowise decision add`, or to reply that there is none. The first ask comes
after 20 tool calls, the next after 60 more, the last after 180 more, at most
three a session. A decision recorded since the last ask restarts the count.

**The decisions mode.** Every decision line above follows `decisions.mode`.
`read_only` keeps the edit-time notice and the upkeep line, and drops the
capture and stop prompts. `off` silences them all, including session start.
See [CONFIG.md](../reference/CONFIG.md#mode).

Every decision line a hook delivers is recorded in
`.repowise/sessions/sessions.db`, and `repowise decision list` and `show`
report how often each decision reached an agent. See
[decisions](../layers/DECISIONS.md).

The three read and search keys are set by the rewrite-hook question in
`repowise init` (on by default) and toggled per repo with
`repowise hook read-skeleton`, `hook read-reread` and `hook search-digest`
(`install | uninstall | status`). Each one's savings appear in
`repowise saved`. Key details:
[CONFIG.md](../reference/CONFIG.md#the-hooks-block).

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

The rewrite hook turns noisy `Bash` / `PowerShell` commands into
[`repowise distill <cmd>`](DISTILL.md), which compresses output errors-first,
keeps the exit code, and makes every omission reversible. For Claude Code,
an interactive `repowise init` asks (default Yes), and `--yes` or a run with no
terminal installs it and prints the undo. `--no-distill-hook` skips it, and the
Claude Code plugin ships the same hook. `repowise hook rewrite install --allow-rule`
also adds the `Bash(repowise distill:*)` / `PowerShell(repowise distill:*)`
permission rule for the agent's own `distill` calls.

```bash
repowise hook rewrite install
repowise hook rewrite status
repowise hook rewrite uninstall
```

A rewrite follows your Claude Code rules for the command as written. With no
rule, read-only commands (git status/log/diff, searches, listings, logs) run
without a prompt and tests, builds and installs ask. Allow one (for example
`Bash(pytest:*)`) to keep it distilled without a prompt. A repo's
`.repowise/config.yaml` can ask or turn rewriting off, never allow. Permissions,
Codex and Cursor support, and what is never rewritten are in
[DISTILL.md](DISTILL.md#3-the-command-rewrite-hook-claude-code--codex).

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

| Client | Hook type | Matcher | Written to |
|--------|-----------|---------|------------|
| Claude Code | `SessionStart` | `startup\|resume\|clear` | `~/.claude/settings.json` |
| Claude Code | `SubagentStart` | `.*` | `~/.claude/settings.json` |
| Claude Code | `PostToolUse` | `Grep\|Glob\|Read\|Edit\|Write\|mcp__.*[Rr]epowise.*__.*` | `~/.claude/settings.json` |
| Claude Code | `PostToolUseFailure` | `Read\|Edit\|Write\|Grep\|Glob\|NotebookEdit` | `~/.claude/settings.json` |
| Claude Code | `PreToolUse` (rewrite, on by default) | `Bash\|PowerShell` | `~/.claude/settings.json`, or the plugin's `hooks.json` |
| Claude Code | `PostToolUse` (decision capture prompt) | `Bash\|PowerShell` | `~/.claude/settings.json`, or the plugin's `hooks.json` |
| Claude Code | `Stop` (decision stop prompt, silent until switched on) | none | `~/.claude/settings.json`, or the plugin's `hooks.json` |
| Claude Code | `PostToolUse` and `PostToolUseFailure` (opt-in coverage re-ingest) | `Bash\|PowerShell` | the repo's `.claude/settings.local.json` |
| Codex | `SessionStart` | `startup\|resume\|clear` | the repo's `.codex/hooks.json` |
| Codex | `PostToolUse` | `Bash\|shell_command`, `apply_patch\|Edit\|Write` | the repo's `.codex/hooks.json` |
| Cursor | `preToolUse` (opt-in rewrite) | `Shell` | `~/.cursor/hooks.json` |

The capture prompt's entry starts `repowise-augment` only when the shell
command contains a `git commit`, `pull`, `merge`, `rebase` or `cherry-pick`,
so other shell calls cost only the shell start. `init` skips it when the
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

For day-to-day coding the hooks supply most of the context; the MCP tools are
there for deeper questions.
