# OpenCode Integration

This page connects OpenCode and Repowise. They connect in **two independent
directions**, so pick the one you want first.

| Direction | What it is | Where to read |
|---|---|---|
| Repowise calls OpenCode | The `opencode` **LLM provider**. Repowise runs your local OpenCode CLI to generate wiki pages, instead of using an API key. | [`opencode` Provider](#opencode-provider) below |
| OpenCode calls Repowise | The `opencode` **agent target**. OpenCode gets the repowise MCP tools, so you can ask it about your codebase. | [OpenCode as an MCP host](#opencode-as-an-mcp-host) below |

You can use either, both, or neither. Enabling one does not enable the other.

## OpenCode as an MCP host

```bash
repowise agents add --target=opencode
```

This registers the repowise MCP server under the `mcp` key of your
`opencode.jsonc` (or an existing `opencode.json`) and adds a managed section to
`AGENTS.md`. By default it writes both the repo-local pair at the repo root and
the per-machine pair under `$XDG_CONFIG_HOME/opencode`, falling back to
`~/.config/opencode`; pass `--scope=project` or `--scope=user` for one of them.
That config path is the same on Windows, where OpenCode does not read
`%APPDATA%`.

OpenCode is at the **Good** tier: it gets the MCP tools and the config to reach
them, but no hook-level interception and no transcript mining. See the
[support matrix](INTEGRATIONS.md).

- **Comments in the config are safe.** repowise does not rewrite a config it
  cannot parse as strict JSON. If yours has comments, `repowise agents add`
  leaves it alone and tells you to run `repowise agents print-config opencode`
  and paste the entry yourself.
- **`AGENTS.md` is shared with Codex and Hermes.** All three manage the same
  section of it. Removing one leaves the section in place while another is
  still wired, and says so.

Remove it with `repowise agents remove --target=opencode`, and check it with
`repowise agents` or `repowise doctor`. To remove every agent at once, along
with the index and anything else repowise has written, see
[`repowise uninstall`](../reference/CLI_REFERENCE.md#repowise-uninstall-path).

## Prerequisites

Install OpenCode:

```bash
curl -fsSL https://opencode.ai/install | bash
```

Then run `opencode` once to set up your model provider and authentication:

```bash
opencode
```

Verify the CLI is available:

```bash
opencode --version
```

When `opencode` is on `PATH`, the interactive provider selection shows it as
available.

## `opencode` Provider

Use `opencode` when you want Repowise page generation to run through
your local OpenCode CLI instead of an API key:

```bash
repowise init --provider opencode --yes
```

You can also persist it:

```bash
REPOWISE_PROVIDER=opencode repowise update
```

The provider runs `opencode run --format json` with the repository as the
subprocess working directory:

```bash
cd /absolute/path/to/repo && opencode run --format json
```

Repowise sends the prompt on stdin, reads the text and token usage from the
JSONL output, and prices `opencode/*` at `$0.00`, since OpenCode's own
subscription pays.

A page is plain text generation, so it runs as an agent named `repowise-page`
that has no tools, and your MCP servers do not start for it (early 2.x versions
still start them). On OpenCode v2 each page uses a private server
(`--standalone`). The rest of your OpenCode config, such as the model, provider,
login and plugins, applies as usual.

### Default model

`opencode/default` uses OpenCode's configured default model; no
`--model` flag is passed. To use a specific model:

```bash
repowise init --provider opencode --model opencode/deepseek-v4-pro
```

Or use a bare model slug (the `opencode/` prefix is optional):

```bash
repowise init --provider opencode --model deepseek-v4-pro
```

### Listing available models

```bash
opencode models           # all available models
opencode models opencode  # models from the opencode provider
```

### Reasoning

With OpenCode v2 and a named model, `--reasoning` picks the model's variant of
that name (`--model provider/model#high`), and `off` picks `none`. `auto` leaves
OpenCode's own setting. A level the model has no variant for is **warned about
and ignored**, as is any level with `opencode/default` or OpenCode v1. If the
variants cannot be read, the level is sent as it is.

## Security

- The CLI runs without a shell, and model names are checked against
  `[a-zA-Z0-9][a-zA-Z0-9._/\-]*` before they reach it.
- At most 4 `opencode run` processes run at once by default. Set
  `REPOWISE_OPENCODE_CONCURRENCY` to change the limit (minimum 1).
- A call still running after 600 seconds is killed.

## Comparison with Codex CLI

| Aspect | `opencode` | `codex_cli` |
|--------|-----------|-------------|
| CLI command | `opencode run` | `codex exec` |
| Auth | OpenCode providers | `codex login` |
| Output format | JSONL via `--format json` | JSONL via `--json` |
| Reasoning modes | Model variant (OpenCode v2) | `model_reasoning_effort` mapping |
| Sandbox | None needed: the page agent has no tools | `--sandbox read-only` |
| Model discovery | `opencode models` | `codex debug models --bundled` |
| MCP host integration | `opencode.jsonc`, `AGENTS.md` (Good tier) | `.codex/config.toml`, hooks, plugin, prompts (Full tier) |
| API keys stored | No | No |

## Official OpenCode Docs

- [OpenCode](https://opencode.ai)
- [OpenCode GitHub](https://github.com/anomalyco/opencode)
- [OpenCode Docs](https://opencode.ai/docs)
- [OpenCode Download](https://opencode.ai/download)

## Example walkthrough

Short smoke path: [examples/opencode/](../../examples/opencode/).
