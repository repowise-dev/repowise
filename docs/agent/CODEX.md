# Codex Integration

Repowise supports Codex in three separate ways:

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

`required = true` makes Codex wait for the server before the first turn. Without it the first turn can start while the server is still booting, before the Repowise tools are in the tool catalog. The cost is that Codex does not start when `repowise` cannot be launched, so `command` is the bare `repowise` only when it is on PATH; otherwise it is the absolute path of the install that wrote the entry (a virtualenv that is only active in your shell counts as not on PATH). `repowise doctor` reports an entry that cannot launch, with the fix. `startup_timeout_sec` is the ceiling for a slow cold start; a healthy server answers in a few seconds.

`repowise agents add --target=codex` writes the entry in this shape and keeps any keys you added to the table.

### Keys and environment

Codex starts `repowise mcp` with a cleared environment: only system variables such as `PATH` and `HOME`, plus the names in the server's `env_vars`, reach it. The repowise entry carries an `env_vars` list with every provider's key and base-URL variable and the repowise selection variables (`REPOWISE_EMBEDDER`, `OLLAMA_EMBEDDING_MODEL` and the like), so a key exported in the shell that starts Codex reaches the server. Names only, never values, so `.codex/config.toml` stays safe to commit. Names you add to `env_vars` yourself are kept.

Keys in `.repowise/.env` (gitignored) work as well: `repowise mcp` reads that file at startup.

The MCP server uses `repowise mcp` without a path. In no-path mode, Repowise walks upward from the current directory to the nearest initialized `.repowise` repository.

Smoke check:

```bash
codex mcp list
```

## Codex Hooks

Repowise writes hooks to `.codex/hooks.json`, not inline `[hooks]` tables. The default hooks call the import-isolated `repowise-augment` entry point for:

- `SessionStart` to add Repowise MCP workflow guidance, the setup line while the finish-setup pass is offered, and the standing decisions relevant to the session.
- `PostToolUse` for `Bash|shell_command` to detect git operations that make the wiki stale. On current Codex the shell calls arrive as `shell_command`; `Bash` is kept in the set for older and future builds. See [HOOKS.md](HOOKS.md) for why `exec` is deliberately excluded.
- `PostToolUse` for `apply_patch`, `Edit`, and `Write` to remind Codex after edits.

There is no `UserPromptSubmit` hook: `SessionStart` already delivers the guidance, so a per-prompt hook would repeat it. `repowise agents refresh`, or a `repowise init` that selects Codex, rewrites the repowise entries in `.codex/hooks.json` to this set. Hooks you added yourself are untouched, and so is a timeout you raised yourself. The file is project-local, so this happens per repo.

Claude Code has its own search-result enrichment hook path for `Grep` and `Glob`. Codex setup stays focused on lifecycle guidance and freshness checks instead of trying to reuse that Claude-specific search enrichment.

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

Repowise sends the prompt on stdin, parses Codex JSONL output, records token usage from `turn.completed.usage`, and treats `codex_cli/*` cost as `$0.00` because subscription billing happens outside Repowise API pricing. `--model` is passed to Codex only when you explicitly configure a model. `--reasoning minimal` maps to Codex `model_reasoning_effort="minimal"` when the selected model advertises a `minimal` level, and falls back to `"low"` when it does not; `low`, `medium`, `high`, and `xhigh` pass through when the model advertises those levels. `off`/`none` maps to `model_reasoning_effort="none"`. `auto` sends no effort at all and lets Codex pick.

Each page is a full `codex exec` process, and subscription limits are per account, so the provider defaults to **4** concurrent subprocesses. Override with:

```bash
REPOWISE_CODEX_CLI_CONCURRENCY=2 repowise generate --unwritten
```

That variable raises as well as lowers the limit, so 4 is a default rather than an enforced ceiling. Higher is reasonable on a plan with a larger allowance, and is also the fastest way to trip the account limit mid-run.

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

The plugin does not carry these, and cannot: a Codex plugin manifest has no slot for commands. Codex reads slash commands from `$CODEX_HOME/prompts/` (default `~/.codex/prompts/`), which is global and which only the CLI can write, so Repowise installs them there:

```bash
repowise agents add --target=codex
```

That writes one `repowise-*.md` per command, and `repowise agents remove --target=codex` takes them back out, along with `.codex/config.toml`, `.codex/hooks.json` and the managed block in `AGENTS.md`. To remove every agent at once, see [`repowise uninstall`](../reference/CLI_REFERENCE.md#repowise-uninstall-path). Invoke them as `/prompts:repowise-risk`, `/prompts:repowise-ask` and so on. They are rendered from the same `plugins/shared/` source as the Claude Code plugin's commands, so the two hosts cannot drift.

Note this is the mirror image of Claude Code, where the commands come from the plugin and `repowise init` never writes any.

## AGENTS.md

`repowise init --codex` generates a managed `AGENTS.md` by default. `repowise update` refreshes an existing Repowise section in it and never creates the file unless `--agents` is passed. `editor_files.agents_md: false` turns the refresh off. The Repowise section is bounded by managed markers and user content outside the markers is preserved.

`AGENTS.md` is a host-neutral convention rather than a Codex-only file: [OpenCode](OPENCODE.md) and [Hermes](HERMES.md) read the same path and manage the same section. All of them writing it is safe, because the section is idempotent. Removing one agent while another is still wired leaves the section in place and reports that it did, so the agent still using it does not silently lose its instructions.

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
