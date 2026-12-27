# Repowise for VS Code

Use the Repowise extension to see your repository's structure, history and
health inside VS Code, and to give your AI coding agent the Repowise MCP
tools. It is a thin client over the local `repowise` CLI and server, so
everything is computed on your machine.

<p align="center">
  <img src="https://raw.githubusercontent.com/repowise-dev/repowise/main/packages/vscode/media/gifs/hero.gif" alt="Repowise for VS Code: the knowledge graph and health dashboard in an editor tab, gutter heat and a refactoring plan copied to your agent, and a change-risk read before you push, all from one local index" width="100%" />
</p>

## Install

1. Install the CLI: `pip install repowise` (or `uv tool install repowise`).
2. Install the extension from the Marketplace (search **Repowise**, publisher
   `repowise-dev`) or from Open VSX for VS Code forks.
3. Open a repository and run **Repowise: Set Up This Repository** to build the
   index, or follow the **Get Started with Repowise** walkthrough.

The extension activates in trusted workspaces that hold an index
(`.repowise/` or `.repowise-workspace/`), or when you open its view or run one
of its commands. With no server running it asks once whether to start one
(**Start**, **Always** or **Never**, the last two saved to
`repowise.server.autoStart`).

The server holds the index in memory for the editor views. Click the status bar
item to start, stop or restart it. A server the extension started stops when
you close that window. Your agent's MCP tools do not need it, since the MCP
server runs straight from the CLI.

## Know before you push

**Review Change** (Source Control title bar or command palette) opens the
**Review** panel, the same Review page as the web UI. It opens on the most
relevant change, your uncommitted work or else the checked-out branch, and you
can pick another branch or commit. For that change it shows:

- The findings and the files to look at first.
- Its risk rank beside its review priority.
- Where the change reaches downstream, which tests to run, and who to ask.

Files open in an editor column.

While you edit, a quiet status-bar hint names a file that has historically
changed together with the files you are touching, when you have not opened it.
It is dismissible per change set and tunable or off in settings
(`repowise.changeIntel.*`).

<p align="center">
  <img src="https://raw.githubusercontent.com/repowise-dev/repowise/main/packages/vscode/media/screenshots/change-risk-panel.png" alt="The Review panel: an 8.8/10 score, downstream and missing-test chips, and the riskiest files in the change ranked by hotspot" width="90%" />
</p>

## Editor-native signals

- **Gutter heat**: a severity-tiered strip next to lines with findings in the
  visible editor.
- **File health in the status bar**: defect, maintainability, and performance
  scores for the active file; click to open the health dashboard focused on it.
- **File explorer badges** on the worst-health files (threshold configurable).
- **Refactoring CodeLens** above symbols with a detected plan, including
  **Copy plan for agent** (the same payload the web Refactoring tab produces).
- **Hovers**: line 1 of a file shows its health scores, primary owner, and
  governing decisions. Hovering a symbol shows what kind of symbol it is, how
  many callers and callees it has, who owns the file, and the decisions that
  govern it. Fetched only when you hover, then cached
  (`repowise.hover.symbolDetail`).
- **Diagnostics** (off by default): opt in to publish high-severity findings to
  the Problems panel (`repowise.diagnostics.enabled`). The quieter surfaces
  above carry the full detail either way.

<table>
  <tr>
    <td width="50%"><img src="https://raw.githubusercontent.com/repowise-dev/repowise/main/packages/vscode/media/screenshots/gutter-and-score.png" width="100%" alt="Gutter heat strip and the file's health score in the status bar" /><br><sub><b>Gutter heat + status-bar score</b></sub></td>
    <td width="50%"><img src="https://raw.githubusercontent.com/repowise-dev/repowise/main/packages/vscode/media/screenshots/refactoring-codelens.png" width="100%" alt="A refactoring plan shown as a CodeLens above the class it targets, with a copy-for-agent action" /><br><sub><b>Refactoring plan as a CodeLens, copy-for-agent</b></sub></td>
  </tr>
</table>

## Tree views

A Repowise activity-bar container holds a **Home** overview, a **Findings**
tree (health, hotspots, ownership, dead code) and a **Refactoring** tree. Data
is fetched on first expand and refreshed when the index moves.

## Dashboards

Editor-tab views matching the web app: **health overview**, **architecture map**,
**knowledge graph** (with node search, path finder, and community detail),
**refactoring plans**, **decision timeline**, and a **docs browser**. A theme
switcher in the Home view keeps them matched to your editor or pinned light or
dark.

<table>
  <tr>
    <td width="33%"><img src="https://raw.githubusercontent.com/repowise-dev/repowise/main/packages/vscode/media/screenshots/health-dashboard.png" width="100%" alt="The code-health dashboard with defect, maintainability, and performance signals and a health map" /><br><sub><b>Health overview</b></sub></td>
    <td width="33%"><img src="https://raw.githubusercontent.com/repowise-dev/repowise/main/packages/vscode/media/screenshots/knowledge-graph.png" width="100%" alt="The interactive knowledge graph of files and their dependencies" /><br><sub><b>Knowledge graph</b></sub></td>
    <td width="33%"><img src="https://raw.githubusercontent.com/repowise-dev/repowise/main/packages/vscode/media/screenshots/docs-browser.png" width="100%" alt="The docs browser rendering the generated wiki for the repository" /><br><sub><b>Docs browser</b></sub></td>
  </tr>
</table>

## MCP for your AI agent

One install registers the Repowise MCP server with VS Code, so agent-mode
assistants query the index instead of guessing from open files. It runs
`repowise mcp` over stdio, with or without the local server. For editors without the MCP provider API
(several VS Code forks) or that read a config file, run **Repowise: Configure
MCP for this Workspace** to write `.vscode/mcp.json`. In an editor without that API,
the Home view leads with **Connect your agent** until an agent is registered: it
copies a prompt that has your agent run `repowise agents add`. `repowise init` and
`repowise agents add --target=vscode` also add a managed section to <!-- repowise-drift-ignore -->
`.github/copilot-instructions.md`, which Copilot Chat reads on every request.
Your own text in that file is kept; `repowise agents remove` takes out only the
managed section.

VS Code is at the **Good** support tier: the MCP tools, the config to reach
them and the managed instructions, but no hook-level interception (no command
rewrites or result annotations) and no transcript mining. The extension's own
gutter, hovers and dashboards are unaffected. Full comparison:
[INTEGRATIONS.md](INTEGRATIONS.md).

## Settings

**Repowise: Open Settings** opens a panel covering every surface. The full list:

| Setting | Default | Purpose |
|---|---|---|
| `repowise.server.autoStart` | `ask` | Start the local server automatically, ask first, or never |
| `repowise.server.idleStopMinutes` | `0` | Stop a server the extension started after this many minutes without a request from the editor; `0` keeps it running |
| `repowise.server.port` | discover | Override the server port instead of automatic discovery |
| `repowise.cliPath` | PATH | Absolute path to the `repowise` executable |
| `repowise.diagnostics.enabled` | `false` | Publish health findings to the Problems panel |
| `repowise.diagnostics.minSeverity` | `high` | Lowest severity surfaced in the Problems panel |
| `repowise.diagnostics.dimensions` | defect, maintainability, performance | Health dimensions included in the Problems panel. `advisory` is selectable and off by default: it never deducts from a score, and it reaches the gutter and the hovers regardless |
| `repowise.gutterHeat.enabled` | `true` | Shade the gutter next to findings |
| `repowise.fileDecorations.enabled` | `true` | Badge the worst-health files in the explorer |
| `repowise.fileDecorations.maxScore` | `4` | Health score at or below which a file is badged |
| `repowise.codeLens.enabled` | `true` | Show refactoring plan lenses |
| `repowise.hover.enabled` | `true` | Show health context on hover |
| `repowise.hover.symbolDetail` | `true` | Callers, ownership, and decisions on symbol hover |
| `repowise.changeIntel.cochangeNudge` | `true` | Show the quiet "usually change together" status-bar hint |
| `repowise.changeIntel.cochangeMinScore` | `4` | Minimum historical co-change count before a related file is surfaced |

## Privacy

The extension talks only to the local Repowise CLI and server and reads the
index under `.repowise/`. It sends no telemetry of its own.

The extension source lives in [`packages/vscode`](../../packages/vscode).
