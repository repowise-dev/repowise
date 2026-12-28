# Codex Integration

This page sets up Codex to use the Repowise MCP tools and hooks, and to write
wiki pages through your Codex subscription. Repowise supports Codex in three
separate ways:

- Project setup for Codex MCP and lifecycle hooks.
- The `codex_cli` LLM provider for wiki generation through your authenticated Codex CLI subscription.
- A local Codex plugin with bundled MCP, hooks, and Repowise skills.

These features use project-local files. `repowise init --codex` writes under the repository, not to the global `config.toml` in `$CODEX_HOME` (default `~/.codex`).

Codex loads the project `.codex/config.toml` only for a trusted project: run `codex` once in the repo and trust the folder, or use `codex exec --trust`, then restart Codex. `codex mcp list` or `/mcp` shows `repowise` once the project is trusted.
Codex also asks you to review the repowise hooks once before it runs them; `/hooks` lists them.

For a short smoke walkthrough, see [examples/codex/](../../examples/codex/).

## Prerequisites

Install and authenticate the Codex CLI:

```bash
npm install -g @openai/codex
codex login
codex login status
```

Repowise checks `codex --version` and `codex login status`. When both succeed, interactive `repowise init` offers to enable Codex project setup. Non-interactive runs require `--codex`; use `--no-codex` to skip the prompt.

## Project MCP Setup

Run from the repository root:

```bash
repowise init --codex
```

Repowise merges this server into `.codex/config.toml`:

```toml
[mcp_servers.repowise]
command = "repowise"
args = ["mcp"]
cwd = "/absolute/path/to/repo"
required = true
startup_timeout_sec = 60

[features]
hooks = true
```

`required = true` makes Codex wait for the server before the first turn, so the Repowise tools are in the catalog from the start. It also means Codex does not start when `repowise` cannot be launched, so `command` is the bare `repowise` only when it is on PATH, and otherwise the absolute path of the install that wrote the entry. A refresh keeps an existing bare `repowise` that is on PATH or a live absolute path to a `repowise`/`repowise.exe` file, and replaces anything else, such as a bare `repowise` found only in an activated virtual or conda environment, a missing path, a wrapper (`uv.exe`), or a directory. `repowise doctor` reports an entry that cannot launch, with the fix. `startup_timeout_sec` is the ceiling for a slow cold start.

`repowise agents add --target=codex` writes the entry in this shape and keeps any keys you added to the table.

### Keys and environment

Codex starts `repowise mcp` with a cleared environment: only system variables such as `PATH` and `HOME`, plus the names in the server's `env_vars`, reach it. The repowise entry lists every provider's key and base-URL variable and the repowise selection variables (`REPOWISE_EMBEDDER` and the like) there, so a key exported in the shell that starts Codex reaches the server. It holds names only, never values, so `.codex/config.toml` stays safe to commit. Names you add yourself are kept.

Keys in `.repowise/.env` (gitignored) work as well: `repowise mcp` reads that file at startup.

With no path, `repowise mcp` serves the nearest initialized `.repowise` repository above the current directory.

Smoke check:

```bash
codex mcp list
```

## Codex Hooks

Repowise writes hooks to `.codex/hooks.json`, not inline `[hooks]` tables. The default hooks call the import-isolated `repowise-augment` entry point for:

- `SessionStart` to add Repowise MCP workflow guidance, the setup line while the finish-setup pass is offered, and the standing decisions relevant to the session.
- `PostToolUse` for `Bash|shell_command` (both names Codex uses for its shell) to detect git operations that make the wiki stale.
- `PostToolUse` for `apply_patch`, `Edit`, and `Write` to remind Codex after edits.

`repowise agents refresh`, or a `repowise init` that selects Codex, rewrites the repowise entries in `.codex/hooks.json` to this set. Your own hooks, and a timeout you raised, are untouched.

## `codex_cli` Provider

Use `codex_cli` when you want Repowise page generation to run through your Codex CLI subscription instead of an API key:

```bash
repowise init --provider codex_cli --codex --yes
```

You can also persist it:

```bash
REPOWISE_PROVIDER=codex_cli repowise update
```

The provider runs:

```bash
codex exec --ephemeral --sandbox read-only --json --cd /absolute/path/to/repo -
```

Repowise sends the prompt on stdin, reads token usage from the JSONL output, and prices `codex_cli/*` at `$0.00`, since your subscription pays. `--model` is passed to Codex only when you configure a model.

A page is plain text generation, so the run gets no shell, web search, plugins, hooks or MCP servers: Repowise adds `--disable` and `--config` flags for the features and servers your Codex lists. The rest of your Codex config, such as the model, provider and proxy settings, applies as usual.

| `--reasoning` | Codex `model_reasoning_effort` |
|---|---|
| `minimal` | `minimal` when the model offers it, else `low` |
| `low`, `medium`, `high`, `xhigh` | passed through when the model offers the level |
| `off`, `none` | `none` |
| `auto` | not sent, so Codex picks |

Each page is a full `codex exec` process, and subscription limits are per account, so the provider defaults to **4** concurrent subprocesses. Override with:

```bash
REPOWISE_CODEX_CLI_CONCURRENCY=2 repowise generate --unwritten
```

The variable can also raise the limit, which suits a plan with a larger allowance but trips the account limit sooner.

Smoke check:

```bash
codex exec --ephemeral --sandbox read-only --json "Return exactly OK"
```

## Plugin And Skills

The repository includes a local Codex plugin:

```text
.agents/plugins/marketplace.json
plugins/codex/.codex-plugin/plugin.json
plugins/codex/.mcp.json
plugins/codex/hooks/hooks.json
plugins/codex/skills/*/SKILL.md
```

From the Repowise repository root, add the local marketplace to Codex, then install the Repowise plugin from the Codex plugin browser:

```bash
codex plugin marketplace add .
codex
/plugins
```

The plugin bundles Repowise MCP, lifecycle hooks, and seven Codex-neutral skills: `architectural-decisions`, `change-review`, `code-health`, `codebase-exploration`, `dead-code-cleanup`, `pre-modification-check` and `settings`. Plugin-bundled hooks are opt-in in current Codex releases; enable them with `[features] plugin_hooks = true` if you want hooks loaded from an installed plugin.

## Slash commands

A Codex plugin cannot carry slash commands. Codex reads them from `$CODEX_HOME/prompts/` (default `~/.codex/prompts/`), so Repowise installs them there:

```bash
repowise agents add --target=codex
```

That writes one `repowise-*.md` per command. Invoke them as `/prompts:repowise-risk`, `/prompts:repowise-ask` and so on. They match the Claude Code plugin's commands. `repowise agents remove --target=codex` takes them out, along with `.codex/config.toml`, `.codex/hooks.json` and the managed block in `AGENTS.md`. To remove every agent at once, see [`repowise uninstall`](../reference/CLI_REFERENCE.md#repowise-uninstall-path).

## AGENTS.md

`repowise init --codex` generates a managed `AGENTS.md` by default. `repowise update` refreshes an existing Repowise section in it and never creates the file unless `--agents` is passed. `editor_files.agents_md: false` turns the refresh off. The Repowise section is bounded by managed markers and user content outside the markers is preserved.

[OpenCode](OPENCODE.md) and [Hermes](HERMES.md) read the same `AGENTS.md` and manage the same section. Removing one agent while another is still wired leaves the section in place and says so.

Controls:

```bash
repowise init --no-agents
repowise init --agents
repowise update --no-agents
repowise update --agents
```

The generated section tells Codex when to use Repowise MCP tools for overview, search, context, risk, why/decision history, dependency tracing, diagrams, and dead-code cleanup.

## Official Codex Docs

- [Codex hooks](https://developers.openai.com/codex/hooks)
- [Codex MCP](https://developers.openai.com/codex/mcp)
- [Codex non-interactive mode](https://developers.openai.com/codex/noninteractive)
- [Codex plugins](https://developers.openai.com/codex/plugins)
- [Build Codex plugins](https://developers.openai.com/codex/plugins/build)
- [Codex skills](https://developers.openai.com/codex/skills)
- [AGENTS.md instructions](https://developers.openai.com/codex/guides/agents-md)
