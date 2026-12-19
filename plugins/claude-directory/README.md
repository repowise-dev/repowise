# Repowise for Claude Code (Hosted)

Connects Claude Code to your repositories on Repowise Hosted. Claude asks how
code works, who calls it, what a change puts at risk and why it is built that
way, and gets cited answers from the dependency graph, git history and recorded
decisions instead of reading file after file.

This is the plugin listed in the Claude plugin directory. It runs nothing on
your machine. It connects to `https://api.repowise.dev/mcp` and you sign in
with your Repowise account.

## Set up

1. Install Repowise from the Claude plugin directory.
2. Run `/mcp`, pick `plugin:repowise-hosted:repowise`, and sign in with your
   Repowise account in the browser.
3. Ask Claude about your code, or type `/repowise-hosted:ask how does auth work?`.

Claude reads the repository's `owner/name` from `.git/config` and passes it on
every call. Any public repository indexed on Repowise works right away. To add
your own, sign in at [repowise.dev](https://repowise.dev) and add it there.

## What is sent

Each call sends `api.repowise.dev` the repository name, the question or query,
and the file paths or symbol names it is about. Source code on your machine is
not uploaded. Answers come from the index Repowise built from the repository.

## What is inside

- One remote MCP server, `https://api.repowise.dev/mcp`, signed in with OAuth.
- Six skills that tell Claude which Repowise tool fits a task: codebase
  exploration, pre-modification checks, change review, code health, dead code
  cleanup and architectural decisions.
- Slash commands, one per tool: `ask`, `overview`, `context`, `symbol`,
  `search`, `risk`, `change-risk`, `why`, `health`, `dead-code`, `security`,
  `repos` and `setup`, each as `/repowise-hosted:<name>`.

## The full plugin

The full Repowise plugin for Claude Code runs the open-source engine on your
machine, indexes local and uncommitted work, and adds hooks that bring Repowise
context in without being asked. It installs from the Repowise marketplace. See
[Plugins](https://docs.repowise.dev/getting-started/plugins).

## Develop

Everything in this folder is Markdown and JSON. Keep it that way: the directory
check refuses hooks, local MCP servers, scripts, package files and
`allowed-tools` beyond Read, Grep, Glob and LS.
`tests/unit/cli/test_claude_directory_plugin.py` enforces each rule. The skills
are written for the hosted surface by hand, not generated from
`plugins/shared/`, because every step differs (a `repo` argument on each call,
no CLI, no local index).
