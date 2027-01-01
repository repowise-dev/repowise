# Quickstart

Index your repository, have your coding agent answer from that index, then
open the dashboard and add what pays off next. The default run indexes your
code locally, needs no API key and makes no model calls.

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

On Linux, if pip reports `externally-managed-environment` or your Python is
older than 3.11, use `uv tool install repowise` or pipx, and type `python3`, not `python`. In WSL, install
Repowise on the side where the agent runs.

### 2. Index

From the repository root:

```bash
repowise init
```

`init` shows one plan screen with what it found, what it will build and an
ETA. Enter starts the free run, which builds the documentation from code with
no key and no model calls. `m` picks a model, `e` edits the plan (agents, the
post-commit hook, keeping machine-specific files out of git), `s` connects
only this repo when the global MCP entry would move, and `q` quits. A detected
API key or logged-in agent CLI is used only after `m`. When Claude Code is
installed, init ends by asking whether to turn on the hooks that compact what
your agent reads (default Yes, `--no-distill-hook` leaves them off).

`init` ends on one **Next** step, the first one not done yet, and
`repowise next` opens on the same step.

`repowise init --yes --no-prose` does the free run with no questions. Without
`--no-prose`, `--yes` uses a model only when you chose one, with the cost
pre-approved: `--provider <id>`, `--prose` (uses the API key it finds) or a
provider in the config. A key or a logged-in Claude Code, Codex, GitHub
Copilot CLI or OpenCode that it only finds is named, not used.

Anonymous usage telemetry is on by default. `repowise telemetry disable` turns
it off, and you can run it before `init`. [Telemetry](../reference/TELEMETRY.md)
lists what is collected and the environment variables that turn it off.

### 3. Connect your agent

`init` wires your editors unless you pass `--no-editor-setup` (or set
`REPOWISE_SKIP_EDITOR_SETUP=1`). What it writes:

| What | Where | When |
|---|---|---|
| MCP server entry | `.vscode/mcp.json` (plus `.vscode/extensions.json`); a project `.mcp.json` only when the global Claude Code entry below does not serve this repo | by default |
| Agent context files | `.claude/CLAUDE.md` and Copilot instructions under `.github/`; `AGENTS.md` with `--codex` or `--agents` | by default |
| Global repowise MCP entry for Claude Code and Claude Desktop | `~/.claude.json` and the Claude Desktop config | by default, added when absent. Never moved off another repo it serves, but one whose repo no longer exists is re-pointed here (the plan screen shows the move and `s` keeps it) |
| Claude Code hooks (session briefing, post-edit context) | `~/.claude/settings.json` | with the global entry |
| Git hooks that run `repowise update` | the repo's git `post-commit`, `post-merge` and `post-rewrite` hooks | by default; `e` turns it off, `--no-hook` skips it |

When the global entry serves another repo, agents opened in this repo still
connect through `.mcp.json`. Point the global entry here later with
`repowise agents add --target=claude-code --scope=user`.

A run with no terminal, such as an agent or CI, writes the two user-level rows
only with `--yes`. An install inside a git worktree never takes over an entry or
hook that already runs a working install.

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
default, and `repowise config set mcp.tools standard` lists all ten there too.
Per-host details: [Agent integrations](../agent/INTEGRATIONS.md). On Claude
Code, the plugin adds slash commands and skills:

```text
/plugin marketplace add repowise-dev/repowise
/plugin install repowise@repowise
```

The Repowise plugin in the Claude plugin directory is the hosted one
(`repowise-hosted`). It connects to Repowise Hosted and runs nothing on your
machine. The commands above install the full plugin, with the local engine and
its hooks.

Then restart the host, or run `/mcp` in Claude Code. Most agents read MCP
config only at startup. Codex also ignores the project's `.codex/config.toml`
until you trust the folder, so run `codex` once in the repo and accept.

To check that it worked, run `repowise doctor`. It should show the MCP server
responding, and `/mcp` in the agent should list `repowise`.

### 4. First questions

`init` ends by printing a first question built from your repository (under
**Next**, after the restart line). Paste that, it names the tool to call: if the
agent calls it, the connection works. Or ask in plain language and the agent
picks the tool.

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

The API starts on port 7337 and the dashboard on port 3000, or the next free
port, and it opens in your browser (`--no-open` skips that). The dashboard
needs Node.js 20+, and its first run downloads the UI (about 50 MB, cached in
`~/.repowise/web/`, or taken from `REPOWISE_WEB_BUNDLE` on an offline
machine). `--no-ui` starts the API alone, and the
[Docker image](../../docker/README.md) avoids installing Node. View by view:
[Dashboard](DASHBOARD.md).

After a first index, the dashboard opens on a short welcome. Settings > Setup
keeps the same list `repowise next` uses, with a prompt you can copy to your
agent for each step.

### 6. Add more, one rung at a time

`repowise next` lists what to add, in the order each step pays off, and opens
on the first step left. `repowise next --prompt setup` prints one prompt that
hands the whole list to your agent.

- **Written answers.** A model writes the documentation and answers your
  agent's questions in prose. `repowise generate --dry-run` shows the pages
  and the cost first and spends nothing. With no model set up yet,
  `repowise next` offers `repowise config set provider <provider>`, and
  `repowise config explain provider` lists the choices.
  [Modes, costs and providers](MODES.md) compares the providers.
- **Coverage.** `repowise coverage setup` prints how to collect coverage for
  this repository's tests, and `repowise coverage add` stores the report, so
  risk and health know which code your tests run.
- **The running system.** Plugins connect production errors, database time
  and your issue tracker to the functions they belong to. `repowise plugins`
  lists the ones this repository gives a reason for first, with the reason:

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
  from your history, so the ones you keep reach your agent. After 20 Claude
  Code calls to the index, `repowise next` also suggests loading the read
  tools up front and [distill](../agent/DISTILL.md) for shorter command
  output.

## Agent path

A person can hand setup to their agent by pasting this line into any of the
nine supported hosts (Claude Code, Codex CLI, VS Code, Cursor, OpenCode,
Hermes, GitHub Copilot CLI, Kiro, Windsurf) or any other MCP client:

```text
Read https://docs.repowise.dev/setup.md and set up Repowise in this repository.
```

That runbook follows the steps below, which an agent can also follow
directly.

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

   It wires Claude Code and VS Code (`--codex` adds Codex, other hosts need
   `repowise agents add --target=<id> --yes` afterwards). Add
   `--no-editor-setup` in CI, in a sandbox, or on a repo the person only wants
   to try, and only `.repowise/` is written.
3. **Run it in the background.** A first index can outlast your tool's
   timeout. Wait for the process to exit, and
   read `repowise status` only after that.
4. **Read the exit code.**

   | Code | Meaning | Next |
   |---|---|---|
   | `0` | Ready | continue |
   | `2` | Finished with gaps, everything is saved | the last line names what is missing and the command that adds it |
   | `130` | Interrupted | `repowise init --resume` |
   | other | Failed | `repowise doctor` |

   With `--progress json`, init writes one JSON event per line to stdout and
   ends on a summary line that includes `restart_hosts`, `first_prompt`,
   `findings`, `mcp_tools` and `connect` (installed hosts it did not wire,
   with the command).
5. **Sync on commit.** `init --yes` installs the post-commit hook that keeps
   the index current. If it was skipped, `repowise hook install`.
6. **Verify.** `repowise doctor` checks that the MCP server starts (the `MCP
   server responds` row). MCP tools appear only after the host restarts, or
   after `/mcp` in Claude Code, so ask once for a restart of the hosts in
   `restart_hosts`. Then do what the summary's `first_prompt` asks: it names the
   tool, and what to use when the host does not list that tool. A reply from
   the tool means the setup works.
7. **Documentation from a model, never spend unasked.** Show the estimate
   first: `repowise generate --provider claude_cli --dry-run` for a signed-in
   CLI (`codex_cli` and `copilot_cli` likewise), or `repowise generate
   --dry-run`. Run `repowise generate --yes` only after the person approves.
   The person saves an API key themselves, running `repowise config
   set-secret ANTHROPIC_API_KEY` (or their provider's variable) in their own
   terminal. Never ask for a key in the chat.
8. **Coverage.** `repowise coverage setup` prints how to collect it for this
   repo's tests. Run that, then `repowise coverage add`.
9. **The running system.** `repowise plugins` lists the plugins this
   repository gives a reason for first, with the reason. Ask the person before
   installing one, then run `repowise plugins add <id> --yes`, which ends with
   the steps left. Set plain settings with `repowise config set`. The person
   saves a token themselves with `repowise config set-secret <VAR>` in their
   own terminal. Never ask for a token in the chat. Then run
   `repowise sources sync --source <id>` and ask for a restart of the agent's
   MCP server. GitHub and GitLab issues and OpenTelemetry are built in and
   need no install.
10. **Suggested settings.** `repowise config list --suggested` lists only the
    settings worth changing here, each with its command. Ask the person before
    applying any, as with the model. `repowise next --prompt setup` prints one
    prompt for any step left. If the person declines it, run `repowise next
    --dismiss setup` (`repowise next --undismiss setup` offers it again).
    Then run `repowise doctor` again and report.
    The index keeps itself out of git. The coverage report and the
    `.repowise/` files a team shares (`config.yaml`, `decisions.yaml`) show as
    untracked: commit them or not, as the team prefers.

## Modes and upgrades

The free index is one of three modes, and each upgrade reuses it.
`repowise update --full` fills in an Index only run, and `repowise generate`
adds written documentation behind a cost estimate. Semantic search needs an
embedder, separate from the model. See
[Modes, costs and providers](MODES.md).

## Keeping it fresh

The git hooks, when installed, run `repowise update` after every commit, pull and rebase.
Other options:

```bash
repowise update     # incremental catch-up, by hand
repowise watch      # update continuously while you edit
repowise status     # mode, counts, and how far behind HEAD
```

`repowise hook uninstall` removes those hooks. For webhooks and polling see
[Auto-Sync](../scale/AUTO_SYNC.md). To index several repositories as one, run
`init` in the parent folder, where `r` on the plan screen chooses the repos
and `--repos a,b` picks them in a script ([Workspaces](../scale/WORKSPACES.md)).
A new `git worktree` seeds its index from the main checkout
([Worktrees](../scale/WORKTREES.md)).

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

To put the repository on repowise.dev, run `repowise publish`. It indexes your
GitHub remote, so nothing is uploaded from your machine
([flags](../reference/CLI_REFERENCE.md#repowise-publish-path)).

## Troubleshooting

Start with `repowise doctor`. It checks the install, API keys, index drift,
store health and each wired agent's MCP entry.

- **`repowise: command not found`.** Run `uv tool update-shell` or `pipx
  ensurepath`, open a new shell, and restart the agent host.
- **The agent does not see the tools.** Restart the host or run `/mcp`. On
  Codex, check that the folder is trusted. Then
  `repowise doctor --repair`, or `repowise agents add --target=<id> --yes`.
- **The dashboard does not open.** Check that `node --version` is 20 or newer,
  then run `repowise serve --refresh-ui`.
- **The agent answers from old code.** `repowise status` shows drift and
  `repowise update` catches up.
- **A run stopped part way.** `repowise init --resume` continues it.

More: [Troubleshooting](TROUBLESHOOTING.md).
