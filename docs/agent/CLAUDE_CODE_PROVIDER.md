# Claude Code as an LLM Provider

This page sets up Claude Code as the model that writes your wiki pages, so a
Claude subscription works instead of an API key. Repowise and Claude Code
connect in **two independent directions**, and this page covers one of them.

| Direction | What it is | Where to read |
|---|---|---|
| Repowise calls Claude Code | The `claude_cli` **LLM provider**. Repowise runs your local Claude Code CLI to write wiki pages, so a Claude subscription works instead of an API key. | This page |
| Claude Code calls Repowise | The `claude-code` **agent target**. Claude Code gets the repowise MCP tools, so you can ask it about your codebase. | [Integrations](INTEGRATIONS.md) |

## `claude_cli` Provider

Use `claude_cli` when you want page generation to run through your local Claude
Code CLI instead of an `ANTHROPIC_API_KEY`:

```bash
repowise init --provider claude_cli --yes
```

Or for an existing index:

```bash
REPOWISE_PROVIDER=claude_cli repowise generate --unwritten
```

To persist the choice, put it in `.repowise/config.yaml`:

```yaml
provider: claude_cli
model: claude_cli/claude-haiku-5-5
```

### Prerequisites

```bash
# Install Claude Code, then authenticate once:
claude auth login
```

Any plan that can run `claude -p` works (Pro, Max, Team or Enterprise).
Repowise never sees your credentials, which the CLI holds.

### What the provider runs

```bash
claude -p --output-format json --model <model> --max-turns 1 \
  --strict-mcp-config --tools "" --system-prompt <system> [--effort <level>]
```

Repowise sends the user prompt on stdin and passes its own system prompt with
`--system-prompt`, which replaces Claude Code's agent preamble. Tools are off,
and the model is told to answer in one response. The page is the `result` of
the JSON the CLI prints.

Input tokens count cached and uncached prompt tokens together, so `repowise
status`, `repowise costs` and the run report show the whole prompt the model
read. `claude_cli/*` models are priced at **$0.00**, since your subscription
pays, and each call is still booked so `repowise costs` shows the run. The
CLI's own `total_cost_usd` is kept under `usage.reported_cost_usd`.

### Default model

`claude_cli/claude-haiku-5-5` is the default, matching the `anthropic`
provider. To choose another:

```bash
repowise init --provider claude_cli --model claude_cli/claude-sonnet-5-5
```

The `claude_cli/` prefix is optional:

```bash
repowise init --provider claude_cli --model claude-opus-5-5
```

### Concurrency

Each page is a full CLI process, and subscription limits are per account. The
provider runs at most **4** CLI processes at a time, whatever `--concurrency`
says (a lower `--concurrency` still lowers it). Override with:

```bash
REPOWISE_CLAUDE_CLI_CONCURRENCY=2 repowise generate --unwritten
```

The variable can also raise the limit, which suits a plan with a larger
allowance but trips the account limit sooner.

Budget roughly **9k output tokens and a few minutes per page**, drawn from the
same limits as your interactive Claude Code sessions. On a large repo, prefer
`--path` to scope a run rather than regenerating everything.

### Detected, never picked for you

`repowise init` reads `claude auth status` (and `codex login status`,
`opencode auth list`) to see how each CLI is billed, and the interactive picker
shows that in place of a price, for example "Claude team plan: uses your plan
quota, about 14 model calls, 4 at a time, about 4 min". A non-interactive run
(`--yes`) never switches to one. It prints one line naming the command that
would. A CLI signed in without a paid plan is listed but never recommended.
Codex signed in through ChatGPT is listed but not offered, and Codex with an
API key is offered, billed per token.

### Running from inside Claude Code

An agent in a Claude Code session can run `repowise init --provider
claude_cli`, and the nested `claude -p` calls work. Auth and backend settings
such as `CLAUDE_CODE_USE_BEDROCK` pass through to them.

### Running on a server

`claude_cli` works on a Linux server under a service account, with no terminal
and no one at the keyboard: cron, a systemd unit, a CI job or a container.
Every call sends the prompt on stdin and reads JSON from stdout, so nothing
waits for input, and `repowise generate --yes` (or any run whose stdin is not
a terminal) never asks a question.

**Install.** Put the `claude` binary on the service account's `PATH`
(`npm install -g @anthropic-ai/claude-code`, or the native installer). Give the
account a writable home directory: the CLI keeps its state there (or in
`CLAUDE_CONFIG_DIR`, when set).

**Sign in.** Pick one:

| Option | How | When |
|---|---|---|
| Long-lived token | On any machine with a browser, run `claude setup-token` and sign in with the Claude account. Put the printed token in the service's environment as `CLAUDE_CODE_OAUTH_TOKEN`, from your secret store. | Servers, containers, CI. Nothing is stored on disk. |
| Interactive login | Once, as the service account, run `claude auth login` and finish the sign-in in a browser. | A long-lived VM you can reach with a shell. |

Leave `ANTHROPIC_API_KEY` unset in that environment if you mean the
subscription to pay: with a key present the CLI can use it instead, billed per
token. Check the setup as the service account before scheduling anything:

```bash
echo "Reply with OK." | claude -p --max-turns 1     # one tiny model call
repowise generate --provider claude_cli --dry-run   # the plan, no model calls
```

**Environment.**

| Variable | What it does |
|---|---|
| `CLAUDE_CODE_OAUTH_TOKEN` | The token from `claude setup-token`. |
| `CLAUDE_CONFIG_DIR` | Where the CLI keeps its state, if not the home directory. |
| `REPOWISE_PROVIDER=claude_cli` | Picks the provider without `--provider` (or set `provider:` in `.repowise/config.yaml`). |
| `REPOWISE_CLAUDE_CLI_CONCURRENCY` | CLI processes at once, default 4. Lower it if runs hit the account's limit. |

A scheduled run is then:

```bash
repowise generate --provider claude_cli --yes </dev/null
```

**Timeouts.** One page is one CLI process, and a process still running after
600 seconds is killed. That page, like any failed page, is kept as a stub, the
rest of the run carries on, and `repowise generate --unwritten` writes only
what is still missing.

**Failure modes.** None of them hangs; each ends with the reason printed under
the run's "Not generated" line.

| What is wrong | What you see |
|---|---|
| `claude` not on `PATH` | The run stops before any page: "Claude Code CLI not found. Install it with ...". |
| Not signed in | Each page fails within seconds: "claude -p is not signed in. Run `claude auth login` as this user, or set CLAUDE_CODE_OAUTH_TOKEN from `claude setup-token`." |
| Token revoked, expired or mistyped | "claude -p reported failure (401: Failed to authenticate. API Error: 401 OAuth access token is invalid.)" Make a new token with `claude setup-token`. |
| Account limit reached | Pages fail with the CLI's own message. Wait, lower `REPOWISE_CLAUDE_CLI_CONCURRENCY`, then run `repowise generate --unwritten`. |
| A page took too long | "claude -p timed out after 600 seconds." Run `repowise generate --unwritten`. |

The run exits 1 when it wrote no page and at least one planned page failed, so
a scheduled job notices a missing sign-in or a dead token. It exits 0 when some
pages fail and others are written (those are kept) and when there is nothing
to generate. Scheduling `repowise generate --unwritten` again retries the
failed pages, and costs nothing once every page is written.

### Reasoning

`--reasoning` values `low`, `medium`, `high`, `xhigh` and `max` pass to
Claude Code's `--effort`, and `auto` leaves the CLI default. `off`, `none` and
`minimal` have no Claude CLI equivalent, so they are **warned about and
ignored**.

## Isolation and security

- **The subprocess does not run in your repo.** Each call runs in a fresh empty
  directory, so your project's `CLAUDE.md` never reaches the page prompt.
- **Subscription auth is kept.** `--bare` is never passed, since it reads only
  `ANTHROPIC_API_KEY`.
- The CLI runs without a shell, and model names are checked against
  `^[a-zA-Z0-9][a-zA-Z0-9._/\-]*$` first.
- All tools are disabled (`--tools ""`) with `--max-turns 1`, so the call is a
  pure completion with no filesystem or network access of its own.
- `--strict-mcp-config` stops it loading MCP servers from your user or project
  config.
