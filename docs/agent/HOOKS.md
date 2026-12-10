# Hooks

repowise installs small hooks so context reaches your agent and your index
stays fresh without you asking. There are two families:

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
| **Decision stop prompt** (opt-in) | Claude Code | `repowise init` and the Claude Code plugin; silent until `repowise config set decisions.stop_prompt true` | the agent stopping after 20 or more tool calls since the session started or since the last ask, with no decision recorded since | Asks the agent to record a decision it reasoned out or reply that there is none; again after 60 and 180 more tool calls, at most three times a session |
| **Coverage re-ingest** (opt-in) | Claude Code | `hooks.coverage_reingest: true`, then the next `repowise coverage add` / `init` / `update` | `Bash` / `PowerShell` | Re-ingests a fresh full-suite coverage report in the background |
| **Health gate** (opt-in) | Claude Code | `repowise hook health-gate install` | `git commit` / `git push` via `Bash` / `PowerShell` | Runs `repowise health check` on what the command records and blocks it when the gate fails ([details](../start/CI.md#before-an-agent-commits-or-pushes)) |
| **Command rewrite (distill)** | Claude Code (on by default); Codex, Cursor (opt-in) | Claude Code: `repowise init` by default (`--no-distill-hook` skips it) and the Claude Code plugin; Codex and Cursor: `repowise hook rewrite install`, which adds them when `~/.codex` or `~/.cursor` exists | `Bash` / `PowerShell` (Cursor: `Shell`) | Rewrites noisy commands to `repowise distill <cmd>` |
| **Codex context and staleness** | Codex | `repowise init --codex` | SessionStart, edits, shell | Reminds Codex to use the MCP tools and flags stale context after git operations |

Each agent hook records what it said and whether the agent acted on it. See
[Hook efficacy](#hook-efficacy-repowise-hook-stats).

---

## Git hooks: auto-sync on commit, pull and rebase

The wiki, graph and health scores are only as current as your last index. After
every commit (`post-commit`), pull or merge (`post-merge`), and rebase or amend
(`post-rewrite`), these hooks run `repowise update` in the background, so docs,
dependency edges and health follow your code. Your terminal is never blocked.
A branch switch does not start an update.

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

`repowise init` installs these into your global `~/.claude/settings.json`.
Existing user hooks are preserved, and repowise's own entries are updated in
place on the next `init` or `update`. They all run the `repowise-augment` entry
point, which does not load the full CLI.

Each hook names the entry point by the absolute path of the install that wrote
it, with a PATH lookup as the fallback, so a CLI installed in a virtual
environment that is not on PATH still runs its hooks. When another install runs
and the pinned one is gone, the hook is repointed. `repowise doctor` warns
("Agent hook scripts") and `init` prints a line when a hook's entry point cannot
be found. That covers these hooks, the plugin's, and the repo's own
`.claude/settings.local.json` and `.codex/hooks.json` hooks. `repowise agents
refresh` repoints the hooks in `~/.claude/settings.json` at the install you run
it from. The plugin and the repo's `.claude/settings.local.json` hooks keep
the bare name, since a plugin ships without the CLI and repo files may be
committed, so for those the fix is to put the install's scripts directory on
PATH. The repo's `.codex/hooks.json` uses the bare name only when it is on PATH
and the absolute path otherwise, the same rule as the repo MCP entries.
The Codex and Cursor rewrite hooks pin the same way.

`repowise init --no-editor-setup` skips this group, along with the MCP server
registration in the same file. Use it for a scratch clone, a worktree or a
benchmark loop where you do not want machine-wide config to change.
`REPOWISE_SKIP_EDITOR_SETUP=1` does the same in CI. The index is identical
either way; re-run `repowise init` without the flag to register the repo later.

### SessionStart: freshness and relevant decisions

The block is paid for the whole session, so this hook says only what is true
and not already in context, and stays silent otherwise. A current index says
nothing: the generated `CLAUDE.md` already carries the indexed commit.

- **No generated `CLAUDE.md` block** (a plugin-only install): the one line
  telling the agent to call a Repowise tool first, the same line the block
  leads with. The generated `CLAUDE.md` says that for a how, where or why
  question about the code, or which files a task involves, Claude Code must
  call a Repowise MCP tool before Grep, find or reading files. `AGENTS.md`
  keeps the plain call-first line.
- **Update running**: a "catching up" notice.
- **Index behind**: indexed commit vs `HEAD` with a changed-file count, and the
  trust rule (a `stale_warning` fires only when a file a response served has
  changed).
- **Setup unfinished**: while the finish-setup pass is offered, one line with
  the steps left and `repowise next --prompt setup`, read from
  `.repowise/setup.json`. Silent once setup is done or the pass is dismissed.
  The pass is offered once an agent has called, so a fresh install's first
  session has no line; that first call is stored at once, so the next session
  has it even when the first one ended right after its call.

With `decisions.session_start: true` (off by default, `repowise decision
config session-start --on`) it also carries the decisions most relevant to
this session. repowise scores decisions in force against the likely working
set (dirty and staged files, files changed on the branch vs `main`, the
previous session's edited files, branch-name tokens), expanded one hop through
imports and co-change partners. The top few land under a hard 400-token cap.
If nothing clears the relevance floor, nothing is injected. Off, a session
pays nothing for decisions until it edits code one governs.

### SubagentStart: steer for subagents

Subagents never get `SessionStart`, so in an indexed repo this hook gives each
one the call-repowise-first steer before its first prompt. That is all it
sends: no freshness, decisions or setup lines, which the parent already has.
`repowise hook stats` counts its runs like any other hook.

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
digest in place of the raw match list: each matched file with its match count
and anchor line numbers, ranked by graph centrality when the index can rank
them, with a `(N more files, M matches)` tail past the top ten. With the flag
off, the hook adds nothing to such a grep. Single-file context greps (`-C`,
`-A`, `-B`) and `files_with_matches` results are never digested.

**Read notices.** On a `Read` of an indexed file, repowise warns when the file
changed after the session's previous read of it, and points at
`get_context(..., include=["skeleton"])` for structure-level questions.

**Skeleton reads** (`hooks.read_skeleton`). An unbounded `Read`
of a large indexed file returns the file's skeleton, once per file per session.
Signatures keep their real line numbers; bodies collapse to `... N lines (a-b)`
markers, so the agent can range-read any elided span. When a file's skeleton
is too long to serve, it comes back as an outline instead: one line per symbol
at its real line number, long signatures cut short, and for the largest files
only as many symbols as fit, with the count stated. A file edited since the last
index is passed through whole. Reading the file again
with no range returns it whole. A skeleton read still satisfies Claude Code's
read-before-edit check, so an `Edit` or `Write` on such a file raises a one-line
warning, once per file, until the file is read in full.

**Re-read collapse** (`hooks.read_reread`). A `Read` of a file
the session already read comes back as a short notice naming the earlier read.
It applies only when the same range was served, no `Edit` or `Write` came
between, and the bytes hash the same. When the bytes differ, the agent gets the
file plus a line saying it changed on disk outside this session. It is never
applied twice in a row for the same file, so one more Read always returns the
content after a context compaction. Because a skeleton read records no content,
this mostly trims small files, unindexed files and third reads of a range.

**Glob timeouts.** On Windows a `Glob` can exhaust its 20-second budget and
return nothing. A glob is a path query and the index holds every path, so
repowise answers it from the index at that moment. Brace expansion (`{a,b}`) is
declined, and zero indexed matches stays silent.

**Edit-time notices.** When the agent edits a file governed by decisions in
force, it gets up to three of them, one line each with the rationale, once per
session per decision and at most six per session. A decision governs the files
its scope names, and every file under a directory its scope names, including a
new one.

A file with a repeated bug-fix history gets a one-line heads-up too (see
[bug history](../layers/BUG_HISTORY.md)).

**Commit-time upkeep.** With `decisions.upkeep_prompt: true` (off by default),
a commit that changes governed files gets one line naming up to three of
their decisions, each once per session, and the one command for each outcome:
still holds (`decision reaffirm`), replaced, or knowingly broken (`decision
deprecate`). It fires from the shell entry the capture prompt uses.

**Session-end capture.** The capture prompt reaches only sessions that commit,
and many choices are made in sessions that never do: research, review,
coordination. With `decisions.stop_prompt: true` (off by default), the Stop
hook asks the agent to record any durable choice it reasoned out with
`repowise decision add`, or to reply that there is none. Claude Code runs Stop
hooks at the end of every turn, so the ask is paced by work: the first comes
after 20 tool calls in the session transcript, the next after 60 more, the last after
180 more, at most three a session. A turn with no tool calls never asks, and a
decision recorded since the last ask moves the count's start instead of asking.
The text reaches the agent as the Stop event's `additionalContext`, so Claude
Code continues the turn on it without showing a hook error, and the stop that
follows is never asked. With the switch off, a stop costs one read of
`.repowise/config.yaml`.

**The decisions mode.** Every decision line above follows `decisions.mode`.
`read_only` keeps the edit-time notice and the upkeep line when it is on, and
drops the capture prompt; the stop prompt follows the same rule as the
capture prompt; `off` silences them all, including session start.
See [CONFIG.md](../reference/CONFIG.md#mode).

Every decision line a hook delivers is recorded in
`.repowise/sessions/sessions.db`. `repowise decision list` and `show` report
how often each decision reached an agent and when last; with `hooks.measure`
on, `update` also reads the session transcripts locally to settle whether the
agent acted on it, for `repowise hook stats`. See
[decisions](../layers/DECISIONS.md).

The three read and search keys are written by the rewrite-hook question in
`repowise init` (on by default, see below), and toggled per repo with `repowise hook read-skeleton`,
`hook read-reread` and `hook search-digest` (`install | uninstall | status`).
Each one's savings appear in `repowise saved` under its own filter, and a repo
with the key off still gets the counterfactual number. Key details:
[CONFIG.md](../reference/CONFIG.md#the-hooks-block).

### PostToolUseFailure: wrong-path rescue

An agent that guesses the wrong directory for a file gets "Path does not exist"
and burns a turn hunting. The index knows where that filename lives:

```
[repowise] billing/invoice.py is not in this tree.
The only indexed invoice.py is src/billing/invoice.py
```

It speaks only when the basename resolves to exactly one indexed file that is
still on disk. It stays silent for an ambiguous basename, a directory target, a
path in another checkout, a failure Claude Code already answered with its own
"Did you mean", and the path that just failed. Most path-not-found failures
therefore get silence by design.

---

## Command-rewrite hook (distill)

Most of what an agent reads from a shell command is noise. The rewrite hook
rewrites noisy `Bash` / `PowerShell` commands to
[`repowise distill <cmd>`](DISTILL.md), which compresses output errors-first
before the agent reads it, keeps the exit code, and makes every omission
reversible.

`repowise init` installs it for Claude Code by default: an interactive run asks
(default Yes), and `--yes` or a run with no terminal installs it and prints the
undo. `--no-distill-hook` and `--no-editor-setup` leave it off, and a repo that
opted out stays off. The Claude Code plugin ships the same hook.

```bash
repowise hook rewrite install
repowise hook rewrite status
repowise hook rewrite uninstall
```

- A rewrite is always `repowise distill <one recognized command>`, and it
  follows your Claude Code rules for the command as written, since Claude Code
  matches rules against the rewritten text. A command your deny or ask rules
  match is never rewritten, and one your allow rules cover is rewritten and
  allowed. With no rule, a read-only command (git status/log/diff, searches,
  listings, logs, file reads, `tsc --noEmit`) is rewritten and allowed, and
  the rest (tests, lints, builds, installs, infra plans) are rewritten and ask.
  That ask never adds a prompt your permission mode would not show: in `auto`
  and `dontAsk` the command passes through unchanged, and in
  `bypassPermissions` the rewrite is allowed.
  A chain is allowed when every part is either read-only or allowed. Allow a test or build command
  (for example `Bash(pytest:*)`) to keep it distilled without a prompt. The
  full list is in [DISTILL.md](DISTILL.md#what-runs-without-a-prompt).
- A repo's `.repowise/config.yaml` can ask or turn rewriting off, never allow.
- Substitution, file redirects and watch modes are never rewritten. On
  macOS/Linux, a chain or pipeline whose every part is recognized or inert is
  rewritten as one quoted command.
- `repowise hook rewrite install --allow-rule` adds
  `Bash(repowise distill:*)` / `PowerShell(repowise distill:*)` for the agent's
  own `repowise distill` calls.

Codex support, the safety model and the per-repo config are in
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

Codex names its shell tool `shell_command` on current releases and `Bash` on
older ones, so the matcher covers both. Codex has no `Read` / `Grep` / `Glob`
tools for repowise to enrich, which is why it watches the shell and Claude Code
does not. Full setup: [CODEX.md](CODEX.md).

---

## Hook efficacy: `repowise hook stats`

The agent hooks keep a local ledger in `.repowise/sessions/sessions.db`: what
each hook said, and whether the agent then did what it pointed at. The verdict
comes from your own Claude Code transcripts, so the numbers are yours. Nothing
leaves the machine.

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

The capture prompt's entry checks the payload for `git commit`, `git pull`,
`git merge`, `git rebase` or `git cherry-pick` in the shell and starts
`repowise-augment` only on a match, so any other shell call costs only the
shell start. The prompt itself answers only a commit; all five can bring the
stale-wiki notice. `init` skips it when the repowise plugin already ships
it, so it never runs twice.

The coverage re-ingest entries are written by the next `repowise coverage add`,
`init` or `update` once `hooks.coverage_reingest: true` is set, and removed when
the key is false or gone. Command strings, the presence guard and the other
settings `init` writes: [hooks reference](../reference/HOOKS_REFERENCE.md).

---

## Hooks vs MCP tools

- **Hooks** are passive. They fire on every search, edit or session start,
  whether or not the agent is thinking about graph context.
- **[MCP tools](MCP_TOOLS.md)** are on-demand and return richer output: full
  documentation, risk, decision history, dependency paths.

For day-to-day coding the hooks supply most of the context; the MCP tools are
there for deeper questions.
