# Hermes Integration

This page wires [Hermes](https://hermes-agent.nousresearch.com), an MCP host,
to your repowise index, and explains the two Hermes details that decide
whether it works.

## Setup

```bash
repowise agents add --target=hermes                  # this repo and this machine
repowise agents add --target=hermes --scope=user     # the MCP server only
repowise agents add --target=hermes --scope=project  # the AGENTS.md section only
```

Hermes is at the **Good** tier: it gets the MCP tools and the config to reach
them, but no hook-level interception and no transcript mining. See the
[support matrix](INTEGRATIONS.md).

Remove it with `repowise agents remove --target=hermes`, and check it with
`repowise agents` or `repowise doctor`. To remove every agent at once, along
with the index and anything else repowise has written, see
[`repowise uninstall`](../reference/CLI_REFERENCE.md#repowise-uninstall-path).

## What each scope writes

Hermes reads one config file per machine and has no project-level config, so
the two scopes write different things:

| Scope | File | What it does |
|---|---|---|
| `user` | `config.yaml` in the Hermes home | Registers the MCP server under `mcp_servers.repowise`. Serves every repo. |
| `project` | `AGENTS.md` at the repo root | The managed instructions section, which Hermes loads per repo. |

The Hermes home is `$HERMES_HOME` when set, otherwise `%LOCALAPPDATA%\hermes`
on Windows and `~/.hermes` everywhere else. **Windows does not use
`~/.hermes`**, so an entry written there is silently ignored.

The entry passes no repo path, so the server serves whichever repo Hermes was
launched in. It pins the absolute path of the repowise install that wrote it.

## `platform_toolsets.cli` is deliberately left alone

Hermes exposes MCP servers to a platform by one rule: **if the platform's
toolset list already names an MCP server, the list is an allowlist. Otherwise
every enabled MCP server is exposed.** A config with no `platform_toolsets`, or
a plain `cli: [hermes-cli]`, exposes them all.

So on an ordinary config repowise is reachable as soon as it is in
`mcp_servers`, and adding it to the list would turn the list into an allowlist
that cuts off every other MCP server. Repowise adds itself to
`platform_toolsets.cli` **only when that list is already an allowlist**. If the
list contains the `no_mcp` sentinel, repowise writes the server entry, changes
nothing else, and tells you it stays inert until you remove the sentinel.

## Editing YAML without eating your config

repowise edits `config.yaml` in place. Comments, key order, formatting,
anchors and line endings outside its own entry are kept. Every edit is
re-parsed and checked before it lands, and if the result differs from what was
intended (an unusual layout, a flow-style mapping, a duplicate key), nothing is
written. If the file cannot be parsed, repowise prints the entry for you to
paste:

```bash
repowise agents print-config hermes
```

Re-running `repowise agents add` reports `unchanged` rather than rewriting, and
`repowise agents remove` returns the file to what it was before.

## `AGENTS.md` is shared with Codex and OpenCode

All three agents manage the same section of `AGENTS.md`. Removing one while
another is still wired leaves the section in place and says so.

Hermes loads one project context file, preferring `.hermes.md` or `HERMES.md`
over `AGENTS.md`. Repowise writes `AGENTS.md`, because a new `HERMES.md` would
hide the repo's existing `AGENTS.md` instructions.

## Official Hermes Docs

- [Hermes Agent](https://hermes-agent.nousresearch.com)
- [MCP](https://hermes-agent.nousresearch.com/docs/user-guide/features/mcp)
- [MCP config reference](https://hermes-agent.nousresearch.com/docs/reference/mcp-config-reference)
- [Configuration](https://hermes-agent.nousresearch.com/docs/user-guide/configuration)
