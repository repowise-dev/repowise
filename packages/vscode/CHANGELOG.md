# Changelog

Notable changes to the Repowise VS Code extension. The extension versions
independently of the `repowise` Python package; the only cross-version coupling
is the minimum server version it checks against.

This file starts at 0.7.0. Earlier releases are described in the repository's
release history.

## 0.20.0

The panels pick up what repowise 0.66 shows in the browser: plain lists, one
files map and a Review panel that maps what a change reaches.

**Requires repowise 0.47.0 or newer.** The minimum has not moved, and repowise
0.66.0 fills every view in this release.

### Panels

- The Review panel draws the modules a change reaches as a map, by import
  distance, and picking a module lists its files (#8511). It says when a first
  read of a change can take a minute (#8798).
- The Architecture panel has one files map. The Communities view, which drew
  the same groups as circles, is gone (#8507). The path finder opens its
  suggestions only in the field in use (#8328).
- The Refactoring board reads as a plain list with one Filter, and side sheets
  share one look (#8523, #8519).
- A decision has one main action, and a record loads a prompt when you copy it
  (#8522).
- Docs pages are easier to read: the file name is the title, text starts higher,
  and the bar holds only what a page needs. The reader level is gone (#8370,
  #8391).

### Editor

- In an editor that cannot register an MCP server itself, Home leads with
  connecting an agent for as long as none is set up to read the index (#8543).
- The Dead Code tree lists what repowise is sure enough about, names how many
  more need a look, and uses the same confidence tiers as the web UI and the CLI
  (#8818).
- Health scores round the same way in the file badge, the status bar, hovers and
  the panels (#8527).

## 0.19.0

The panels pick up what repowise 0.65 shows in the browser. The Architecture
map lays out in a worker and draws small repositories, diagrams hold their
place while they render, and the Refactoring board counts what the rest of
repowise counts.

**Requires repowise 0.47.0 or newer.** The minimum has not moved, and repowise
0.65.0 fills every view in this release.

### Panels

- The Architecture map runs its hierarchical layout in a worker and holds still
  while it loads, draws every file of a small repository with no dependency
  edge, and keeps drawing when an update lands during a refresh (#7371, #7691,
  #7749).
- Docs: Mermaid diagrams hold their drawn size while they render, have Copy
  Mermaid and Download SVG, and the Docs view has exactly one h1 (#7707, #7341).
- The Refactoring board names a function the walk could not name by where it
  starts, and its counts match the queue (#7709, #7669).
- The Review panel names its reach figures by what they count, "Files that
  import them" (#7356).
- Dead code reads "not judged" for a language it does not judge, never 0
  findings (#7541).
- Ages past 30 days read as a short date ("Nov 23"), and agent prompts point at
  the line range to read (#7686, #7711).
- Do next names the 7 and 90 day time frames its tabs show, and an empty
  Decisions section reads as a sentence, "Nothing in force" (#7821, #7858).

## 0.18.0

The panels pick up what repowise 0.64 shows in the browser. The Review panel
leads with a change's reach, the Code Health headline sets apart what to
investigate, and the Docs tree folds into its header.

**Requires repowise 0.47.0 or newer.** The minimum has not moved, and repowise
0.64.0 fills every view in this release.

### Panels

- The Review panel shows a change's blast radius first, then its score and the
  tests to run, and a change opened from a link no longer reads as a server
  with no checkout while the list loads (#6869, #6856, #6839).
- The Code Health headline counts a measured hotspot with no next step as one
  to investigate, apart from work to do now, and the Refactoring board leaves
  it out of the now scope (#6954, #6951).
- The Architecture map counts files, not graph nodes, and the Knowledge Graph
  says what it is loading instead of an empty pane (#6852, #6851). Its
  selection and rendering run on smaller hooks with the same output (#6578,
  #6580).
- The Docs tree toggle sits in the Docs header, and side panels collapse on one
  breakpoint with a labelled way back (#7279, #7267).

### Editor

- The MCP server entry the extension writes says what your agent gets, this
  repo's dependency graph, git history and recorded decisions (#7248).

### Packaging

- `@vscode/vsce` 4 packages the extension on Node 22, and `css-what` leaves the
  build tools (#7298).

## 0.17.0

The panels render the web pages themselves: the Architecture map, Knowledge
Graph, Refactoring, Review, Decisions and Docs panels show what repowise 0.63
shows in the browser, on the editor's theme.

**Requires repowise 0.47.0 or newer.** The minimum has not moved; repowise
0.63.0 fills every view in this release.

### Panels rendered from the web UI

- The Architecture map and Knowledge Graph panels draw the web map and graph,
  with zoom levels and community population (#6497).
- The Refactoring panel shows the web board with each row's prompt and drawer,
  and the Change Risk panel shows the web Review page: the verdict, the row of
  figures, the reach by import step and the tests to run (#6502).
- The Decisions panel shows the web board: what is in force, the agent prompts,
  the review lanes with accept, dismiss, reaffirm and pin, and a record's
  detail. The Docs panel opens pages by path (#6496).
- The webviews use the product's design language: Geist, surfaces that sit on
  the editor theme, and a quieter Home (#6498).
- The docs tree loads from a body-free listing, the host cache is bounded, and
  an open panel is revealed without remounting (#6500).
- The bundled views carry the 0.63 wording and colours: runtime evidence rows
  with their next step, advisory tiers on package cards, and tertiary text at AA
  contrast in both themes.

### Server

- With `repowise.server.autoStart` on `ask` (the default), opening an indexed
  repo with no server running asks once: **Start**, **Always** or **Never**.
  Always and Never are saved to the setting.
- The status bar item opens a menu to start, stop or restart the server, or open
  its web UI when it runs one. **Repowise: Restart Server** is a new command.
- Stop works on any server: one this window started stops at once, one started
  in a terminal stops after a one-line confirm. The lockfile is removed with it.
- Closing the window that started the server stops it, process tree included on
  Windows.
- New `repowise.server.idleStopMinutes` (off by default) stops a server the
  extension started after that many minutes without a request from the editor.
- A lockfile left by a server that is gone reads as stopped and is replaced
  cleanly on the next start.
- The status bar says "Repowise: server stopped" instead of "offline", and the
  welcome view says your agent's MCP tools work without the server.

### Editors and shells

- Activation no longer fails on editors without the MCP provider API (VS Code
  forks installing from Open VSX); the other features load, and Configure MCP
  for this Workspace still writes the config.
- The extension activates for folders that hold an index (or when you open its
  view or run a command) instead of on every startup.
- A `repowise.cliPath` with spaces runs in PowerShell (`& 'path' init`), cmd and
  POSIX terminals alike, and a `.cmd` shim works as the CLI path.
- CLI runs and the MCP server the extension starts set
  `REPOWISE_CLIENT=vscode_ext`, so the CLI's usage telemetry labels them as the
  extension rather than a plain VS Code terminal.

### Panels

- The Change Risk panel and its tab read **Review**, the name of the web page
  the panel shows, and the command reads **Review Change**. The command id is
  unchanged.

### Color

- The gutter and overview ruler mark findings in red and amber, as the web UI
  does, with low findings in neutral gray; the custom orange tier is gone.
- No status bar item keeps a warning background: "index behind" and "update
  needed" carry their state in the icon and wording.
- The activity bar icon is a single-colour vector of the owl, so it follows the
  theme like the built-in icons.

### Removed

- The six Copilot Chat language model tools and the `repowise.agentTools.enabled`
  setting. The MCP server the extension registers carries the same lookups and
  more, and does not need the local server running.
- The `repowise.risk.baseBranch` setting. The Review panel compares against the
  base the change list gives.

## 0.16.0

The bundled Code Health and overview views carry the health and decisions
wording of repowise 0.61.

**Requires repowise 0.47.0 or newer.** The minimum has not moved; repowise
0.61.0 fills every view in this release.

### Code Health

- Marker descriptions say where each one scores: duplicated code scores in
  TypeScript and error handling in Python, low cohesion is advisory, and an
  advisory marker costs the file no points.
- The complex-method finding reads "Many paths through one function", naming
  what it measures.
- Copy prompts treat mined decision records as background: the agent checks one
  only when it bears on the change, and can put it in force with
  `repowise decision confirm`.

### Overview

- The decisions summary counts decisions in force and background records, and
  its attention row lists in-force decisions drifting from their code.
- Setup steps share one ranking with the other next actions, and a finish-setup
  prompt hands the remaining steps to your agent.

## 0.15.0

The Docs panel reads as a table of contents with walkthroughs in their own group,
and every health score reads on the same five bands.

**Requires repowise 0.47.0 or newer.** The minimum has not moved; repowise
0.60.0 fills every view in this release, including the walkthrough pages.

### Docs

- The overview and onboarding chapters lead the page tree in reading order,
  walkthroughs that follow one operation end to end get their own group, and
  generated code pages sit under one "Reference" folder.
- Sections are numbered two levels deep and labelled as titles, such as "CLI"
  where the tree used to show "Cli Overview".
- The tree searches as you type and stays quick on large wikis.
- Page sources name the cited line range, as `path:12-40`.
- Mermaid diagrams use a neutral palette.

### Code Health

- Scores and the trend chart use the five canonical bands: Excellent, Good,
  Fair, Needs work and At risk.

### Other

- The CLI-not-found and out-of-date server notices offer `uv tool install` /
  `uv tool upgrade` first, with a pip command beside it.
- The walkthrough points to `repowise serve` for the guided tour and Setup.
- Figures group their digits the same way in every view, whatever the system
  locale.

## 0.14.0

Code Health findings come with the rule that silences them and an agent prompt
ready to copy, and the graph path finder lists every route between two nodes.

**Requires repowise 0.47.0 or newer.** The minimum has not moved; repowise
0.59.0 fills every view in this release.

### Code Health

- Findings carry the rule that silences them and an agent prompt ready to copy.
- Untested complexity and per-function coverage (CRAP) show when a coverage
  report is loaded.
- Apex and COBOL findings read with proper labels, and six performance
  findings show readable names.

### Graph

- The path finder lists every route between two nodes.
- Keyboard shortcut help is rewritten.

### Overview

- Dashboard figures name the window they measure: 6-month bug fixes beside
  90-day churn.

## 0.13.0

The Overview opens on what to do next, Code Health gets a zoomable folder map,
and findings read more calmly, each with an agent prompt ready to copy.

**Requires repowise 0.47.0 or newer.** The minimum has not moved; repowise
0.58.0 fills every view in this release.

### Overview

- A short Overview leads with what to do, and Do next folds open on request.
- The performance headline names the causes worth fixing now.

### Code Health

- A zoomable folder map with lenses, a held-out scope and a context rail.
- Each file shows what its score lost to code shape, change history and test
  coverage.
- Health markers carry plain display labels; bumpy road is called repeated
  nesting.
- Findings cards use hairline outlines with a ghost agent prompt, and the
  performance queue follows the same treatment.

### Everywhere

- File paths keep the filename visible however narrow the panel.
- Doc drift diagnostics follow your edits as you type (#2782).

## 0.12.0

Every dashboard now shares one set of states, palette and controls, Code Health
gets a clearer map with a file drawer and trend, refactoring plans carry their tests, decisions and consumers,
and the extension follows your VS Code theme more closely.

**Requires repowise 0.47.0 or newer.** The minimum has not moved. The "No dead
code" confirmation in the Dead Code tree needs repowise 0.56.0 and reads "Not
analysed yet" on an older server; agent prompts for refactoring plans come from
the server on 0.56.0 and are built locally on older ones.

### Code Health

- The map, file drawer and trend work for repositories of every size.
- The headline band is held back when most code files are not analysed, so the
  score only appears when it reflects the repository.
- Fix first leads with work that pays, and each item carries its first step and
  verify command. A plan-led finding opens its stored plan.
- Repositories with no hotspot files say so plainly.

### Refactoring

- Extract Method plans can be staged across several helpers, each step with its
  own verify, anchored by its first and last lines. The helper's name is left to
  whoever applies the plan.
- A plan can be exported as a recipe, and the agent prompt for a plan or
  opportunity is rendered by the server so every surface hands an agent the same
  text.
- Plans list the tests that guard them and carry decisions, consumers, dead code
  and recent edits.

### Views and trees

- Loading uses the thinking orb. Empty, not-yet, filtered and error states are
  told apart across Code Health, Refactoring, Decisions and the sidebar trees,
  and a failed tree row offers one click to retry.
- The Dead Code tree says "Not analysed yet" until an analysis has run, then
  "No dead code" with a pass icon.
- Risk leads with the size percentile, and files changed since a stale coverage
  report wait for a fresh report before showing coverage.
- One chart palette and one share bar are used everywhere.

### Docs

- The docs Export menu opens above the header.

### Theme and accessibility

- Views follow your VS Code theme, with consistent names and accessible controls.

## 0.11.0

Code Health gets a shorter lede and a grey "Not analysed" state, markdown
documents now show documentation drift in the Problems panel, and the risk view
reports patch coverage. The extension can also publish an indexed repository to
repowise.dev from the command palette.

**Requires repowise 0.47.0 or newer.** The minimum has not moved. Two additions
need a newer server and stay quiet on an older one: documentation drift in the
Problems panel needs repowise 0.52.0, and patch coverage in the risk view needs
repowise 0.54.0.

### Documentation drift

- Markdown documents show findings in the Problems panel when they name code
  that was renamed or deleted, with the suggested replacement in the message.
  It has its own `repowise.docDrift.diagnostics` settings, so it switches off
  without touching the health diagnostics.

### Risk

- The risk view shows patch coverage for the branch: the share of changed
  executable lines that tests ran, and the changed lines no test reached.

### Code Health

- The dashboard lede is shorter: the score, its band, one line on scope and the
  files that changed most. The band breakdown and the notes on how the score is
  built sit behind closed toggles.
- A file in a language health cannot analyse is drawn grey on the map and
  labelled "Not analysed" instead of showing a score nobody measured. It gets no
  gutter or Explorer decoration, and the lede says how many files a score left
  out.
- A fall in the trend caused only by recent churn is described as history, not
  raised as an alarm, and maintainability is watched on its own.
- One band vocabulary (Excellent, Good, Fair, Needs work, At risk) is used across
  the map, the lede and the file lists, and a displayed score no longer rounds up
  into the next band.
- Lists no longer highlight every row when the pointer is over their section.

### Refactoring

- An opportunity whose steps cannot be loaded still shows its facts and triage
  control, and says how many steps are missing.

### Graph, architecture and docs

- The architecture graph opens on the Files view with community links bundled,
  and a community can be entered to see its own files.
- The System Context view lists runtime services and leaves out the repository's
  own packages and plain libraries.
- Communities beyond the first twenty can be chosen when narrowing the graph.

### Sharing

- **Repowise: Publish to repowise.dev** runs `repowise publish` in the Repowise
  terminal. One prompt offers it after setup and is never repeated, and the
  connected status-bar tooltip and the walkthrough link to it.

### Fixes

- The extension follows a `serve.lock.json` only when its URL points at this
  machine, so a cloned repository cannot name another host.
- Open npm and Python security advisories are patched in the bundled
  dependencies.

## 0.10.0

The refactoring view stops listing detector outputs and starts listing work.
One row per file, its steps in dependency-safe order, how many of them are
mechanical, and a lifecycle you can move it through. The health dashboard gains
the performance lens on the same map.

**Requires repowise 0.47.0 or newer.** The dashboard reads `/health/map` and the
refactoring view reads `/refactoring/opportunities`, neither of which an earlier
server serves, so the status bar flags an older one and asks you to upgrade with
`pip install --upgrade repowise`.

### Refactoring

- A file appears once, as a composed opportunity, rather than once per finding
  it triggered. The row carries its step count, how many steps are mechanical,
  and whether the plan addresses what is actually costing the file most.
- Opening a row loads its steps and evidence on demand, and the AI prompt is
  built for the opportunity rather than for a single plan.
- A plan the gates cannot prove behaviour-preserving is suppressed rather than
  offered (#1984).
- Opportunity row columns align below the narrow breakpoint, which is most of
  the time in a side panel.

### Health

- The dashboard reads the health map, so the performance lens sits on the same
  view as the rest of health instead of beside it.
- A repeated-cost cause is named by the caller that repeats the work, not only
  the sink that pays for it, so a shared helper no longer merges unrelated
  workflows.

### Shared UI

- Loading motion moved from the box to the region, so a panel resolves as one
  thing rather than a grid of independently twitching cards.
- The dark overlay plane and the wells nested inside it settle, model work has
  its own accent instead of borrowing orange and green, and the AI prompt modal
  uses hairlines instead of a filled well.

## 0.9.0

Mostly a rebuild. The webviews compile the shared Repowise UI at build time, so
two cycles of work on the graph, health and refactoring components reaches the
extension here rather than when it was written.

**Requires repowise 0.45.0 or newer.** The refactoring views read the unified
recommendation contract that 0.45.0 introduced, so the status bar flags an
older server and asks you to upgrade with `pip install --upgrade repowise`.

### Refactoring

- A performance finding links to the refactoring plan that addresses it, so a
  slow path in the health view leads somewhere instead of ending as a note.
- Recommendations arrive on one contract across health and refactoring, which
  removes the cases where the same plan read differently in two views.

### The graph

- Call edges say how they got into the graph, so an inferred edge can be told
  apart from a resolved one.
- C++ scoped and chained calls resolve against their qualifier and return type,
  a Rust macro invocation is no longer drawn as a function call, and a receiver
  retyped by a framework decorator is typed correctly. Fewer wrong edges.
- A subclass is no longer listed as a caller of the method it inherits.

### Health

- The Coverage tab is a Tests tab and answers on a repository that has never
  ingested a coverage report, using the call graph and saying which tier
  answered.
- It reports how many tests reach a file rather than how many it happened to
  list.
- The risk panel names the diff-shape score as supporting evidence rather than
  a verdict, and ranks fix density against commits rather than individual files.
- The file detail page is on the design language and has its way in and out.
- Timestamps render as UTC rather than in whatever the host machine assumed.

## 0.8.0

The views are on the current design language, and the risk panel now leads with
where a change lands rather than with how big it is. Much of the rest arrived
with a rebuild: the webviews compile the shared Repowise UI at build time, so
improvements to the shared components ship here when the extension is rebuilt.

**Requires repowise 0.43.0 or newer.** The risk panel reads a payload field no
earlier server sends, so the status bar flags an older one and asks you to
upgrade with `pip install --upgrade repowise`.

### Design language

- Two local copies of the health score colour called anything at or above 7.5
  healthy-green, while the canonical bands start Healthy at 8 and the shared
  ramp paints 7.5 to 7.99 amber. The health panel therefore printed a file's
  score in green beside a map colouring the same file amber. Both copies are
  gone, so the figure, the map and the web app's file table now agree.
- High-contrast themes get a high-contrast treatment. They used to fall through
  to the ordinary ramps, so a user who explicitly asked for high contrast got
  0.07-alpha hairlines and ordinary tertiary text. The brand palette stays:
  editor greys have no vocabulary for a health band, and remapping would trade
  contrast for making the map unreadable as data.
- Health takes the same lede, map, lens switcher, legend and trend the web page
  leads with. Churn is a lens over the map rather than its own quadrant chart,
  fetched on selection and joined onto the map rows by path.
- Settings takes the shared rows, switches, inputs and save indicator, and
  stamps each write so a slow response cannot undo a newer one. The optimistic
  update and its rollback are unchanged.
- The risk view's thirty card wrappers, none of them clickable, become
  hairlines and vertical rhythm, with the score on the shared page lede. The
  home sidebar's two statistics lose their card chrome; the seven launchers
  keep theirs, because those are navigation buttons.
- Decisions takes the shared status mark, whose `proposed` colour differed from
  the local copy's.

### Change risk

- The panel leads with the repo-relative ranking. The classification and
  percentile are the headline, the raw 0-10 score drops to a secondary line
  that names the corpus it is anchored to, and a new note says which of the
  touched files have broken before and where that sits among the repo's own
  fix-bearing files. That is the signal the score cannot see: the score
  restates diff size, so a small edit to a file that keeps breaking used to
  read safer than a large mechanical change to files that never have.
- `probability` is gone from the payload. It was the score divided by ten with
  extra decimal places, presented as a second, more precise-looking number for
  the same quantity.
- The language-model tool description says what the tool now returns, so an
  agent asking for it is told to read the fix history before the score.

### Decisions

- Dismiss dismisses. The button sent "deprecated", which the engine keeps
  re-deriving on every re-index, so dismissing a wrong proposal did not stick.
  A Dismissed filter comes with it, without which a dismissal is a one-way door
  with nothing able to show or undo it.

### Docs

- The low-confidence banner is gone from pages that were never uncertain. One
  confidence value meant two things: a page whose provider call failed, and the
  page an index built without an API key renders deterministically on purpose.
  On a keyless index the banner therefore landed on the repository overview and
  every subsystem page, about content assembled entirely from the parse, the
  import graph and git history. A page that really did lose its prose to a
  provider error now says so in one line at the end of the content, beside the
  affordance that fixes it, with no alarm colour. It reads correctly against a
  wiki published before this change, with no reindex.

### Refactoring

- Performance plans use the same refactoring webview, tree and CodeLens as
  structural plans. Priority comes from the canonical shared contract, and the
  drawer renders validation basis, provenance, true totals, capped tests and
  commands through shared UI components. Missing fields from older servers
  degrade cleanly; the extension does not import web code or execute a plan.

- An extract-helper plan names a directory as its destination. It used to
  prefer a graph community label, which named a directory the duplicated code
  did not live in: censused over 963 stored plans, all 905 that carried a label
  pointed somewhere none of the occurrences were. Plans stored before the fix
  still render, falling back to the old field only when there is no directory.

## 0.7.0

The webviews compile the shared Repowise UI components at build time, so most of
what changed here arrived with a rebuild rather than with edits to the extension
itself. Everything below is visible in the editor.

### Docs

- The tree reads as a table of contents rather than a directory listing. Every
  group on the top rung opens on load and nothing below it does, so the first
  screen is the outline: the layers, the orientation chapters and the way into
  the file corpus. Expanding every rung used to put roughly ninety module rows
  in front of you once layers grouped every module in the repo; limiting the
  depth holds that back without hiding the outline to do it.
- The file corpus closes the tree, still collapsed. It is a reference rather
  than a section, and its row count was setting the shape of what you met first.
- Selecting a page opens the chapters above it, so a deep link no longer
  highlights a row inside a collapsed parent.
- Outline group rows drop their folder glyph and their trailing graph link. Rows
  with no page behind them were the one place the no-icons rule never reached.
- An unclaimed module no longer poses as a layer, a top-level row shows its
  count only when the number is meaningful, and modules group under the layer
  their members belong to.
- Diagrams scale to the column they are read in. They rendered at natural size
  inside a scroll box, so an architecture map arrived clipped mid-subgraph with
  two scrollbars over it. Width only, never enlarged past 1:1, and the height is
  reserved so a fitted diagram does not sit in a pool of empty space. Maximize
  still pans and zooms for the dense ones.
- The docs page no longer loads every page's body to draw the tree. On a large
  repository that was several sequential round trips and tens of megabytes of
  text the tree never renders.
- One breadcrumb instead of two, correct reader height, wrapping backlinks, and
  links that land where their label says.
- The command palette answers a keypress once rather than racing itself.

### Architecture

- One scope control instead of two. Scope used to live in both the tab strip and
  a floating pill cluster, with the same option appearing twice on one screen.
  Tabs select the dataset now and scope is a single labelled control.
- The canvas stopped doing per-node and per-frame work it did not need, which is
  most of the several seconds the view used to spend arriving.
- The view no longer blames the backend while data is still loading.
- Structurizr DSL export, built on typed node ids.

### Health and refactoring

- Code Health rebuilt on the section design language: a sentence above each
  figure saying what the figure means, hairlines instead of a grid of
  near-identical bordered cards.
- The refactoring view leads with what the plan pile actually is. The
  priority-by-effort quadrant plotted a small fraction of plans because most rate
  small effort and the axis was one column; it is replaced with charts whose axes
  spread.

### Graph and decisions

- Graph canvas performance work from the architecture pass applies here too.
- Decisions rebuilt on the section design language.

### Notes

- Requires a Repowise server at 0.26.0 or newer, unchanged from 0.6.0.
