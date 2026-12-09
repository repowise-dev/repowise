# Quickstart

Index your repository, have your coding agent answer from that index, then
open the dashboard and add what pays off next. The default run needs no API
key, makes no model calls and sends nothing off your machine.

> Looking for one command's flags? See the
> [CLI Reference](../reference/CLI_REFERENCE.md). For how the pieces fit
> together, see the [User Guide](USER_GUIDE.md).

## Choose your path

| You are | Go to |
|---|---|
| A person at a terminal | [Human path](#human-path) |
| A coding agent setting repowise up, or a person who wants one to | [Agent path](#agent-path) |

Both paths end on the same index. [Modes and upgrades](#modes-and-upgrades)
covers what to add later.

## Human path

### 1. Install

Python 3.11+ and Git are required. Use the first one you have:

```bash
uv tool install repowise          # uv brings its own Python
pipx install repowise
python3 -m pip install repowise   # Windows: python -m pip install repowise
```

Check it with `repowise --version`. If the shell says `command not found`, run
`uv tool update-shell` or `pipx ensurepath` and open a new shell.

On Linux, a system Python (Debian 12, Ubuntu 23.04 and later) refuses
`pip install` with `externally-managed-environment`, and Ubuntu 22.04 ships
Python 3.10: use `uv tool install repowise`, which brings its own Python, or
pipx, and type `python3`, not `python`. In WSL, an agent running on Windows
reads the Windows config, so run Repowise where the agent runs (or open the
repository with VS Code's WSL extension).

### 2. Index

From the repository root:

```bash
repowise init
```

`init` opens on one plan screen: what it found, what it will build, an ETA,
and an opt-in model line with what a model adds and costs. Enter starts the
free run, which builds the documentation from code: no key, no model calls.
`m` picks a model, `e` edits the plan (advanced options, agents, the
post-commit hook, keeping machine-specific files out of git), `s` connects
only this repo when the global MCP entry would move, and `q` quits. A detected
API key or logged-in agent CLI is named on the model line and used only after
`m`. When Claude Code is installed, init asks one more question once the index
is built: whether to turn on the hooks that compact what your agent reads
(default Yes; `--no-distill-hook` leaves them off).

`init` ends on one **Next** step, the first layer not reached yet: connect
your coding agent (until an agent has called the index), then have a model
write the documentation (`repowise generate --dry-run` shows the pages and
the cost first and spends nothing; after that the choice is yours), then
`repowise next`. One **Also** line
names `repowise serve`. `repowise next` opens on the same step.

`repowise init --yes --no-prose` does the free run with no questions. Without
`--no-prose`, `--yes` uses a model when an API key is configured, with the
cost pre-approved. A logged-in Claude Code, Codex, GitHub Copilot CLI or
OpenCode is used only with `--provider`.

### 3. Connect your agent

`init` wires your editors unless you pass `--no-editor-setup` (or set
`REPOWISE_SKIP_EDITOR_SETUP=1`). What it writes:

| What | Where | When |
|---|---|---|
| MCP server entry | `.vscode/mcp.json` (plus `.vscode/extensions.json`); a project `.mcp.json` only when the global Claude Code entry below does not serve this repo | by default |
| Agent context files | `.claude/CLAUDE.md` and Copilot instructions under `.github/`; `AGENTS.md` with `--codex` or `--agents` | by default |
| Global repowise MCP entry for Claude Code and Claude Desktop | `~/.claude.json` and the Claude Desktop config | by default, added when absent; never moved off another repo it serves. One whose repo no longer exists is re-pointed here (the plan screen shows the move and `s` keeps it) |
| Claude Code hooks (session briefing, post-edit context) | `~/.claude/settings.json` | with the global entry |
| Git hooks that run `repowise update` | the repo's git `post-commit`, `post-merge` and `post-rewrite` hooks | by default; `e` turns it off, `--no-hook` skips it |

Repo files such as `.vscode/mcp.json` start the bare `repowise` when it is on
PATH, and the absolute path of the install that ran `init` when it is not. The
finish panel names as connected only the agents found on this machine; on a box
with none it says so and gives `repowise agents add --target=<id> --yes` for later.

When the global entry serves another repo, init leaves it there, and agents
opened in this repo still connect through `.mcp.json`. Point it
here later with `repowise agents add --target=claude-code --scope=user`.
When machine-specific files such as `.claude/CLAUDE.md` would show up in
`git status`, `e` offers to add them to `.git/info/exclude` (off by default).

Other hosts need one more command, run after `init`:

| Host | Command |
|---|---|
| Claude Code, VS Code (Copilot) | nothing more; the [VS Code extension](../agent/VSCODE.md) adds editor features |
| Codex | `repowise agents add --target=codex --yes`, or `--codex` on `init` |
| Cursor | `repowise agents add --target=cursor --yes` |
| OpenCode | `repowise agents add --target=opencode --yes` |
| Hermes | `repowise agents add --target=hermes --yes` |
| GitHub Copilot CLI | `repowise agents add --target=copilot --yes` |
| Kiro | `repowise agents add --target=kiro --yes` |
| Windsurf | `repowise agents add --target=windsurf --yes` |
| Any other MCP client | `repowise agents print-config claude-code`, then paste the entry into its MCP config |

`repowise agents` lists every supported host and whether it is wired. Claude
Code lists all ten MCP tools. Other clients list the five core tools by
default, which keeps each request small; `repowise config set mcp.tools
standard` lists all ten there too.
Per-host details: [Agent integrations](../agent/INTEGRATIONS.md). On Claude
Code, the plugin adds slash commands and skills:

```text
/plugin marketplace add repowise-dev/repowise
/plugin install repowise@repowise
```

Then restart the host, or run `/mcp` in Claude Code. Most agents read MCP
config only at startup.

### 4. First questions

`init` ends by printing a first question built from your repository (under
**Next**, after the restart line). Paste that, or ask in plain language. The
agent picks the tool.

| Ask | Tool it reaches for |
|---|---|
| "Give me a tour of this codebase." | `get_overview` |
| "What breaks if I change `src/auth.py`?" | `get_context` with callers, `get_risk` |
| "What code is dead here?" | `get_dead_code` |
| "What should we fix first?" | `get_health` |
| "Which tests should I run for my branch against `main`?" | `get_change_risk`, `get_risk` |

Every one of these works without an API key. What each tool returns:
[MCP Tools](../agent/MCP_TOOLS.md). The same answers on the command line:

```bash
repowise health            # lowest-scoring files, and why
repowise dead-code         # what nothing references
repowise risk main..HEAD   # size and bug-fix record for your branch
```

### 5. Open the dashboard

```bash
repowise serve
```

The dashboard works at any point after `init`. The API starts on port 7337 and
the dashboard on port 3000, or the next free port. The dashboard needs
Node.js 20+, and its first run downloads the UI (about 50 MB, cached in
`~/.repowise/web/`). The dashboard opens in your browser once it is up;
`--no-open` skips that. `--no-ui` starts the API alone, and the
[Docker image](../../docker/README.md) avoids installing Node. View by view:
[Dashboard](DASHBOARD.md).

After a first index, the dashboard opens on a three-step welcome: what stood
out in your repo, connecting your agent, and what to add next. Setup
(Settings > Setup) keeps the list for later, in the order `repowise next`
takes it: map the code (the index and its sync), connect your agent, written
answers, test coverage and the running system, with a row for each plugin this
repository gives a reason for, then tuning. Each row has a prompt you can copy
to your agent. The free index stays the
default. Add a model whenever you like from the dashboard or with
`repowise generate`.

### 6. Add more, one rung at a time

`repowise next` is the one list of what to add, in the order each step pays
off: the map (the index, kept in sync on every commit), your agent, then the
rungs below. It opens on the first step left, and `repowise next --prompt
setup` prints one prompt that hands the whole list to your agent.

- **Written answers.** A model writes the documentation and answers your
  agent's questions in prose. `repowise generate --dry-run` shows the pages
  and the cost first and spends nothing. With no model set up yet,
  `repowise next` offers `repowise config set provider <provider>`, and
  `repowise config explain provider` lists the choices.
  [Modes, costs and providers](MODES.md) compares the providers.
- **Coverage.** `repowise coverage setup` prints how to collect coverage for
  this repository's tests, and `repowise coverage add` stores the report, so
  risk and health know which code your tests run.
- **The running system.** Plugins connect production: each error placed on
  the function that raised it, each function's database time, and the bugs
  your issue tracker records. `repowise plugins` lists the ones this
  repository gives a reason for first, with the reason, and the dashboard's
  Setup page gives each of those a row on its running system step:

  ```bash
  repowise plugins                               # Available, with the reason
  repowise plugins add sentry                    # installs it where repowise runs, then lists the steps left
  repowise config set plugins.sentry.org acme
  repowise config set plugins.sentry.projects api
  repowise config set-secret REPOWISE_PLUGIN_SENTRY_TOKEN
  repowise sources sync --source sentry          # the first sync says what it stored
  ```

  Then restart your agent's MCP server so it loads the plugin.
  [Connect your running system](../reference/PLUGINS.md#connect-your-running-system)
  lists every plugin and what it gives.
- **Depth.** `repowise config list --suggested` lists the settings worth
  changing here, and `repowise decision discover` checks the decisions mined
  from your history, so the ones you keep reach your agent when it edits that
  code. After 20 Claude Code calls to the index, `repowise next` adds loading
  the read tools up front and [distill](../agent/DISTILL.md) for shorter command
  output.

## Agent path

A person can hand setup to their agent by pasting this line into any of the
nine supported hosts (Claude Code, Codex CLI, VS Code, Cursor, OpenCode,
Hermes, GitHub Copilot CLI, Kiro, Windsurf) or any other MCP client:

```text
Read https://docs.repowise.dev/setup.md and set up Repowise in this repository.
```

That runbook follows the steps below. An agent can also follow them directly.
They follow the setup ladder `repowise next` and the Setup page use: map the
code (the index and its sync), the agent, written answers, coverage, the
running system, then depth.

1. **Install** with the first installer that exists: `uv tool install
   repowise`, then `pipx install repowise`, then `python3 -m pip install
   repowise` (`python -m pip` on Windows). If pip reports
   `externally-managed-environment`, do not pass `--break-system-packages`:
   have the person install uv (`curl -LsSf https://astral.sh/uv/install.sh |
   sh`) and use `uv tool install repowise`.
2. **Index without spending.** This command never prompts and never calls a
   model, whatever keys are set:

   ```bash
   repowise init --yes --no-prose
   ```

   It wires Claude Code and VS Code (`--codex` adds Codex; other hosts need
   `repowise agents add --target=<id> --yes` afterwards). It adds the global
   repowise MCP entry when there is none and never moves one that serves
   another repo. Add `--no-editor-setup` in CI, in a sandbox, or on a repo the
   person only wants to try: then only `.repowise/` is written.
3. **Run it in the background.** A small repo takes under a minute; a few
   thousand files can take several minutes, longer than many tool timeouts.
   Wait for the process to exit instead of relying on a fixed timeout. While
   a first run is still going, `repowise status` reports the index as
   incomplete, so read it after the process exits.
4. **Read the exit code.**

   | Code | Meaning | Next |
   |---|---|---|
   | `0` | Ready | continue |
   | `2` | Finished with gaps; everything is saved | the last line names what is missing and the command that adds it |
   | `130` | Interrupted | `repowise init --resume` |
   | other | Failed | `repowise doctor` |

   With `--progress json`, init writes one JSON event per line to stdout and
   ends on a summary line: `restart_hosts`, `first_prompt`, `findings`,
   `mcp_tools`, `connect` (installed hosts it did not wire, with the command),
   plus the status, mode, spend, warnings, files written and next commands.
5. **Sync on commit.** `init --yes` installs the post-commit hook that keeps
   the index current. If it was skipped, `repowise hook install`.
6. **Verify.** `repowise doctor` checks that the MCP server starts (the `MCP
   server responds` row). MCP tools appear only after the host restarts, or
   after `/mcp` in Claude Code, so ask once for a restart of the hosts in
   `restart_hosts`. Then call `get_answer` with the summary's `first_prompt`
   (every client lists `get_answer`). Any answer means the setup works.
7. **Documentation from a model, never spend unasked.** Show the estimate
   first: `repowise generate --provider claude_cli --dry-run` for a signed-in
   CLI (`codex_cli` and `copilot_cli` likewise), or `repowise generate
   --dry-run`. Run `repowise generate --yes` only after the person approves.
   The person saves an API key themselves, running `repowise config
   set-secret ANTHROPIC_API_KEY` (or their provider's variable) in their own
   terminal. Never ask for a key in the chat.
8. **Coverage.** `repowise coverage setup` prints how to collect it for this
   repo's tests. Run that, then `repowise coverage add`.
9. **The running system.** `repowise plugins` lists the first-party plugins
   under Available, the ones this repository gives a reason for first, with
   the reason (`sentry-sdk in requirements.txt`). Ask the person before
   installing one, then run `repowise plugins add <id> --yes`. It ends with the
   steps left. A plain setting such as `plugins.sentry.org` takes `repowise
   config set`, asking the person for its value once. The person saves a
   token themselves, running `repowise config set-secret <VAR>` in their own
   terminal. Never ask for a token in the chat. Then run the verify command it printed
   (`repowise sources sync --source <id>`, which says what it stored), and ask
   for a restart of the agent's MCP server so it loads the plugin. GitHub and
   GitLab issues and OpenTelemetry are built in, so they need no install.
10. **Suggested settings.** `repowise config list --suggested` lists only the
    settings worth changing here, each with its command. Ask the person before
    applying any, as with the model. `repowise next --prompt setup` prints one
    prompt for any step left. If the person declines it, run `repowise next
    --dismiss setup` (`repowise next --undismiss setup` offers it again).
    Then run `repowise doctor` again and report.
    `.repowise/` (the local index) and the coverage report show as untracked;
    to keep the index out of git, add `/.repowise/*` and
    `!/.repowise/decisions.yaml` to `.gitignore` (`decisions.yaml` is meant to
    be committed).

## Modes and upgrades

The free index is one of three modes, and each upgrade reuses it: `repowise
update --full` fills in an Index only run, and `repowise generate` adds
written documentation behind a cost estimate. Semantic search needs an
embedder, separate from the model. The mode table, costs, and every provider
and embedder: [Modes, costs and providers](MODES.md).

## Keeping it fresh

The git hooks, when installed, run `repowise update` after every commit, pull and rebase.
Other options:

```bash
repowise update     # incremental catch-up, by hand
repowise watch      # update continuously while you edit
repowise status     # mode, counts, and how far behind HEAD
```

`repowise hook uninstall` removes those hooks. Webhooks and polling:
[Auto-Sync](../scale/AUTO_SYNC.md). Several repositories as one:
[Workspaces](../scale/WORKSPACES.md); `init` in a folder of repos opens the
same plan screen, where `r` chooses the repos, and `--repos a,b` picks them in
a script. A new `git worktree` seeds its index from
the main checkout: [Worktrees](../scale/WORKTREES.md).

## Where to go next

| Goal | Read |
|---|---|
| How the index, agent, CLI and dashboard fit together | [User Guide](USER_GUIDE.md) |
| Modes, costs, providers and embedders | [Modes, costs and providers](MODES.md) |
| What each MCP tool answers | [MCP Tools](../agent/MCP_TOOLS.md) |
| Context that arrives without the agent asking | [Hooks](../agent/HOOKS.md) |
| Fewer tokens on test and build output | [Distill](../agent/DISTILL.md) |
| What the health score measures | [Code Health](../layers/CODE_HEALTH.md) |
| Gates and annotations on pull requests | [CI](CI.md) |
| Every setting and environment variable | [Config](../reference/CONFIG.md) |
| Connect production errors, database time and your issue tracker | [Plugins](../reference/PLUGINS.md) |

## Troubleshooting

Start with `repowise doctor`. It checks the install, API keys, index drift,
store health and each wired agent's MCP entry.

- **`repowise: command not found`.** Run `uv tool update-shell` or `pipx
  ensurepath`, open a new shell, and restart the agent host.
- **The agent does not see the tools.** Restart the host or run `/mcp`. Then
  `repowise doctor --repair`, or `repowise agents add --target=<id> --yes`.
- **The dashboard does not open.** Check that `node --version` is 20 or newer,
  then run `repowise serve --refresh-ui`.
- **The agent answers from old code.** `repowise status` shows drift and
  `repowise update` catches up.
- **A run stopped part way.** `repowise init --resume` continues it.

More: [Troubleshooting](TROUBLESHOOTING.md).
