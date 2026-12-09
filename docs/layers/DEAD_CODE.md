# Dead Code

Repowise reports the files nothing imports, the exported symbols nothing uses,
and the packages nothing depends on. Each finding carries a confidence score,
a deletion-readiness flag and the evidence behind both. The analysis is graph
traversal plus git history: it needs no LLM key, makes no network calls, and
runs as part of `repowise init` and `repowise update`.

Treat every finding as a candidate. Static reachability can show that nothing
*imports* a file; it cannot show that nothing *loads* it. The confidence
scores, caps and exemptions below all follow from that gap.

## Quick start

```bash
repowise init                     # findings are computed during indexing
repowise dead-code                # the report
repowise dead-code --safe-only    # deletion-ready findings only
repowise dead-code --kind unused_export --format json
```

```
 Kind              File / Symbol            Confidence  Ready?  Lines  Reason
 unused_export     formatLegacyDate               100%    ✓       14  Public symbol 'formatLegacyDate' has no importers
 unreachable_file  src/legacy/parser.ts           100%    ✗      212  File has no importers (in_degree=0)
 unreachable_file  config/feature_flags.py         40%    ✗       31  File has no importers (in_degree=0)

Cleanup-candidate lines: 14 · findings by confidence: high 2, medium 1
```

From an agent, `get_dead_code()` or `get_dead_code(tier="high", safe_only=True)`.
In the dashboard, open the **Dead code** view of a repository.

## Reading the results

### What it finds

| Kind | Meaning | Shown by default |
|------|---------|------------------|
| `unreachable_file` | No file in the repository imports this file, and it is not an entry point. | Yes |
| `unused_export` | A public, top-level symbol that no import, call, inheritance or type reference reaches. | Yes |
| `zombie_package` | A top-level package that no other package in the repository imports. | Yes |
| `unused_internal` | A private or underscore-prefixed symbol that nothing calls. | No, opt in |

Methods, fields, properties and enum members are never reported as unused
exports: they are reached through their container. `unused_internal` is
withheld from the dashboard and default MCP responses because its precision is
below the publishing bar ([Accuracy and limits](#accuracy-and-limits)); ask for it with `--include-internals` or `include_internals=True`.

### Confidence

Confidence runs from `0.0` to `1.0` and measures how strong the evidence for
deadness is. It starts from a base value per kind and can only be lowered:

- **Unreachable files** are scored from git activity. A file with a commit in
  the last 90 days starts at `0.40`. Otherwise its last commit sets the start:
  `1.00` at 365 days or more, `0.90` at 180, `0.80` at 90. A file under 30 days
  old starts at `0.55`, because it is often unfinished; any other file starts
  at `0.70`, and one with no recorded git history at `0.50`.
- **Unused exports** start at `1.00` when the file has importers and none of
  them takes this symbol. When that check is impossible (no importer names
  individual symbols, or the language reaches symbols through a preprocessor)
  the start is `0.60`. Deprecated exports start at `0.30`.
- **Unused internals** start at `0.65`. **Zombie packages** start at `0.50`.

Several caps then pull a finding down to `0.40`, the review tier: a runtime
loader in the same directory, a path that looks like config or bootstrap code,
an unused export's name written somewhere else in the repository, or a name that
appears in a file Repowise could not index. Each cap adds a line to the
finding's evidence saying why.

Git age never lifts an unreachable file above `0.50` when its missing importer
says little: production code of the same language writes the file's stem or
module name (a test or a doc naming it does not count), or its language resolves some references to
no file. That second case is every language without full import support plus
PHP, Ruby and Swift; the list is in
[LANGUAGE_SUPPORT.md](LANGUAGE_SUPPORT.md#known-gaps).

Nothing includes a C or C++ source file (`.c`, `.cc`, `.cpp`, `.cxx`): the
build compiles it. A source file a build file lists is never reported. The
build files read are CMake targets, MSBuild `.vcxproj`, SCons
`SConscript`/`SConstruct`, setuptools extensions (`setup.py` or
`[[tool.setuptools.ext-modules]]` in `pyproject.toml`) and Unreal Engine modules
(every source under the directory holding a `*.Build.cs`). A source file none of
them lists is reported at `0.30` at most, in the low tier, with the reason "No
build file lists this source file".

An unreachable file that a file Repowise could not index imports by path (a
generated registry index, for example) is capped at `0.30` too, with an evidence
line naming the import. Its unused exports keep their own confidence.

Arguments of a linter, formatter or type checker in a `package.json` script
(`eslint src/`, `prettier "src/**/*.ts"`, `tsc`) do not make files reachable:
those tools read files without loading them.

### Tiers

| Tier | Confidence | Meaning |
|------|-----------|---------|
| High | `>= 0.7` | No references found. Strong cleanup candidate. |
| Medium | `0.4` to `0.7` | Likely unused, but something indirect may reach it. Review first. |
| Low | `< 0.4` | Plausibly used at runtime (dynamic loading, reflection, published API). Investigate first. |

The dead-code lists and summaries of the CLI, the dashboard and
`get_dead_code` use the same tier floors and the same
[cross-repo cut](#workspaces), so a finding lands in the same tier on each.
The default `min_confidence` is `0.4` everywhere, which hides the low tier
unless you ask for it.

### `safe_to_delete`

A finding is deletion-ready (the CLI's "Ready?" column) only when no blocker
below applies. Each blocker that fires adds an evidence line naming it, and
none changes confidence or tier. In practice `safe_to_delete` means "an unused
export with strong evidence".

- **Kind:** unreachable files, zombie packages and unused internals, whatever
  their confidence.
- **Confidence** below `0.7`.
- **Runtime-load path:** config, environment, bootstrap, database, script,
  served-asset or Salesforce Aura bundle paths.
- **Docs or example code:** a docs build can include a file by path or line
  range.
- **Export only:** the symbol's own file uses it, so only the `export` is
  unneeded.
- **Loaded by a JS framework's convention:** the file sits where a framework
  its `package.json` depends on loads files from (React Email `emails/`,
  Next.js `pages/`, App Router `page`, `layout`, `route` and metadata files,
  `middleware`, `proxy` and `instrumentation`, Remix `app/routes/`, Nuxt pages, layouts, plugins,
  middleware, `server/`, `@nuxtjs/i18n` locale files (its `langDir`) and
  auto-imported `components/`, `composables/` and `utils/` under its `srcDir`,
  SvelteKit hooks and routes where its `kit.files` puts them,
  Astro `src/pages/`, Expo Router `app/`, `vite-plugin-pages` and
  `unplugin-vue-router` `src/pages/`).
- **Weak resolution for the language in this repository:** the language is
  unknown to the graph, its import support is not full, none of its call edges
  has a recorded resolution, or more than half of them are name matches.

### Code a run saw

When stored [runtime evidence](RUNTIME_EVIDENCE.md) shows the code running,
the finding is contradicted: its confidence is multiplied by `0.3` (so every
such finding sits in the low tier, under the default `min_confidence`), it is
never deletion-ready, and one evidence line names what saw it, for example
`Runtime evidence saw this code run in production over 2026-11-01 to
2026-11-30, deployed 1a2b3c4d5e6f (KeyError on its stack in 'api'): not
deletion-ready`.

Only runs of the product as it ships count: a profile of a `production`,
`entry_point` or `load_test` workload that measured the function under the
same id and with the same body as now, and the function an error in a
production `error_event` run was raised in, or any repository frame on its
stack. Unit-test and benchmark runs never count, because tests run dead code
too. The match is by symbol id through the graph node the finding was raised
on; a class matches when one of its methods ran, an unreachable file when one
of its functions did, a zombie package when code under it did. A function
renamed, moved or deleted since the evidence was stored matches nothing, and
neither do overloads declared on one line. The rule is checked after every
profile store and error store and at the end of every `repowise update` or
index that runs the health pass, so the order of `update` and `evidence add`
does not matter. Evidence removed later lifts the cut once the dead-code pass
writes the finding again. `get_dead_code` looked up by `finding_id` returns
the line as `ran`.

### Exempt by construction

Some files and symbols are never reported, because static reachability is the
wrong tool for them. This covers entry points and programs (`__main__.py`,
`main.go`, files with a shebang), build and CI files and anything they name by
path, test files, generated code, vendored trees, files a JS framework declared in
a `package.json` loads from where they sit (the paths above, apart from Nuxt's auto-imported
directories), and symbols registered by a framework decorator or
annotation (pytest fixtures, Flask and FastAPI routes, Celery tasks, Spring
stereotypes, and similar). Names that follow dynamic-dispatch conventions
(`*Handler`, `*Plugin`, `register_*`, `on_*` and others) are treated as used.
The full lists live in [the internals doc](../architecture/dead-code.md).

### Production code only

`get_dead_code`, `repowise dead-code`, the reports and the web list and count
findings in production code. A docs example a docs build includes by path, a
sample or an app a test boots reads as unused because nothing in the product
imports it. Those findings are counted by `code_origin` (`docs_example`,
`test`, `tooling` and the rest) in `summary.outside_production`, and the CLI
prints the same count.

### Empty results

An empty report means no finding cleared the confidence floor, not that the
repository has no dead code. The CLI prints how many findings were hidden below
the floor. An index whose dead-code pass failed also reads as empty; pass
`--min-confidence 0.0` to compute live.

### False positives and dynamic code

When a file contains a runtime loader, Repowise assumes its neighbours in the
same directory may be reached through it and caps their confidence at `0.40`.
Markers are recognised in Python, JavaScript and TypeScript, Java, Kotlin,
Ruby, PHP, Go, Swift, Scala, Rust, C# and C/C++. Examples: `importlib.import_module`,
dynamic `import(` and `require.context(`, `Class.forName(`, `ServiceLoader.load(`,
`const_get(`, `plugin.Open(` and `//go:embed`, `NSClassFromString(`,
`Activator.CreateInstance(`, and `dlopen(` / `LoadLibrary(` in C. Dynamic edges
found by the language extractors count the same way.

Two JavaScript and TypeScript loaders are read as imports instead. A Vite
`import.meta.glob(...)` call gets an import edge to every indexed file its
patterns match: relative patterns, `**` patterns, patterns rooted at an alias
the repository's imports already use (tsconfig `paths`, Nuxt `~/`, SvelteKit
`$lib`), and `!` patterns that remove files. Its `import:` option names the one
export used. `new URL('./x', import.meta.url)` gets an edge to the file beside
the caller.

The cases where a finding is most likely wrong:

- **Reflection and string-keyed dispatch** that matches no marker, naming
  convention or framework hint: a class named in a YAML file, a handler looked
  up in a registry dict.
- **Entry points the graph did not recognise**, such as a serverless handler or
  a binary target with an unusual layout. A whole directory lighting up is
  usually this.
- **Barrel re-exports.** Barrel files are exempt as unreachable files, but a
  symbol re-exported through one for external callers can surface as an
  unused export.
- **Published libraries.** Code consumed outside the repository has no
  importer inside it. A public symbol of a library the build declares as
  published is held at `0.30`, below the default floor, with an evidence line
  naming the package. Published means: a packed .NET project or one with a
  `PublicAPI.Shipped.txt`; a Go module whose root package is importable or
  that builds no program (not its `main` or `internal/` packages); a Rust crate
  with a library target and no `publish = false`; a Maven or Gradle module
  that deploys (not a war, Spring Boot or `application` module); a
  `pyproject.toml` with a `[project]` name and a `[build-system]` (not its
  `_private` modules); a `package.json` that is not `private` and names an
  entry; a C/C++ library a CMake `install(TARGETS)` installs. Apps in any of
  these ecosystems keep their findings.
- **Test-only usage counts as usage.** A symbol only its tests import is not
  reported. There is no "used only in tests" classification.

The evidence list on each finding says which signals applied. Read it before
deleting anything.

### Workspaces

In a workspace, a file dead inside its own repo may be the surface another repo
depends on. The CLI, the dashboard and `get_dead_code` check each finding
against the cross-repo data before the confidence floor and the tiers:

- If another repo's contract link (an HTTP route, a generated client) points
  at the file, confidence is cut to 30% of its value and the `cross_repo_note`
  names the consumer.
- Otherwise, if the file changes together with files in other repos (git
  co-change), or the finding is an unused export and another repo's package
  imports reach its file, the finding keeps its confidence and gains a note.
  A package import reaches the module or subpath it names and the files that
  module's re-exports forward the imported names to. An export no import
  reaches keeps its safety: the dependent cannot import it by package name.
  Where the workspace has no recorded reach (an overlay from before it was
  recorded, or an import it could not place), every file inside the package
  directory counts. These links say a consumer may exist, not that one does.

A finding with a note is never safe to delete, and a lowered one sits in the
tier its new confidence names, so one cut below `0.4` is hidden by the default
floor. The dashboard adds the note to the finding's evidence. `repo="all"` merges every
workspace repo and tags each finding with its alias. The CLI analyzes one repo
per run (the primary repo unless `--repo <alias>`), and `--no-workspace` skips
the cut. The file page, Overview's attention list, Do next (web, `repowise next`,
`get_overview`), related work, the code graph, the chat dataset, `repowise export
--full` and the assessment report read the same cut. Fix first and plan annotations
are built per repo before the workspace pass, so they read stored values. See
[WORKSPACES.md](../scale/WORKSPACES.md) for how cross-repo data is built.

## Tuning and suppressing

- **Confidence floor.** `--min-confidence` (CLI) or `min_confidence` (MCP).
  The index stores findings at `0.4` and above, so the CLI answers from the
  index at that floor or higher and computes a fresh analysis below it.
- **Scope.** `--kind`, `--no-unreachable`, `--no-unused-exports`,
  `--include-internals`, `--no-include-zombie-packages`. Passing `--kind`
  overrides the individual toggles.
- **Triage in the dashboard.** Each finding has a status: `open`,
  `acknowledged`, `resolved` or `false_positive`. Set it per row or resolve in
  bulk. A finding you have acted on stays out of the open list across later
  `repowise update` runs; it is not re-opened.
- **Excluding paths.** `.repowiseIgnore` files and `exclude_patterns` in
  `.repowise/config.yaml` remove paths from indexing (see
  [CONFIG.md](../reference/CONFIG.md)). An excluded file's own imports leave
  the graph too, so a file only it imported can then surface as unreachable.
- **In source.** A Java or Kotlin symbol annotated `@SuppressWarnings("unused")`
  is treated as deliberately unused and is not reported. An unused export
  marked deprecated (by annotation, or by a `_DEPRECATED`, `_LEGACY` or
  `_COMPAT` name suffix) starts at `0.30`, below the default floor. An unused
  internal keeps `0.65`, since a private symbol has no outside consumer.
- **Turning the MCP tool off.** `mcp: {tools: ["-get_dead_code"]}` in
  `.repowise/config.yaml`.

There is no allowlist file for dead-code findings; use the dashboard status.

## Accuracy and limits

- `unused_internal` is withheld by default: its precision on held-out
  repositories is below the publishing bar. Some uses of a private symbol
  inside its own file (object shorthand, `typeof`, reads of a module-level
  constant) still leave no edge in the graph.
- Precision on whole unreachable files is well below the deletion-ready bar
  (build scripts, manifests and runtime loaders read files by path), so they
  are never marked `safe_to_delete`.
- Unused-export confidence is only as good as the graph's call and import
  resolution for that language. `get_dead_code` lists a language in
  `summary.call_resolution_basis` when 10% or more of its call edges are name
  matches instead of resolved bindings; no entry means every language with
  call edges is below that share.
- Languages without dynamic-import markers get no dynamic-import cap.
- Rust private items are never reported: rustc's `dead_code` lint covers them
  with type and macro information this analysis lacks.
- Public methods and fields are judged by no pass: unused-export skips
  members (they are reached through their type) and unused-internal judges
  private symbols only. Outside TypeScript and JavaScript the same holds for
  public constants. A `get_dead_code` reply that lists every match says so in
  `coverage`, and `repowise dead-code` prints the same line.
- The name search that caps unused exports counts a name written only in a
  comment as a use. This trades recall for precision.

For benchmark method across layers, see [BENCHMARKS.md](../BENCHMARKS.md).

## Where it shows up

- **CLI** `repowise dead-code`; **MCP** `get_dead_code` (on by default).
- **Dashboard:** the Dead code view (tiers, a safe-to-delete pile, an owner
  leaderboard, status triage) and the dead-code signal on the graph view.
  Module health includes each module's dead-code share; contributor profiles
  carry dead-code files and lines per owner.
- **Editor:** the VS Code extension's findings tree.

## Reference

### `repowise dead-code [PATH]`

| Flag | Default | Description |
|------|---------|-------------|
| `--min-confidence FLOAT` | `0.4` | Minimum confidence. Below `0.4` the analysis runs live. |
| `--safe-only` | off | Only deletion-ready findings. |
| `--kind KIND` | all | `unreachable_file`, `unused_export`, `unused_internal` or `zombie_package`. Overrides the toggles below. |
| `--format` | `table` | `table`, `json` or `md`. |
| `--include-internals` / `--no-include-internals` | off | Report unused private symbols. |
| `--include-zombie-packages` / `--no-include-zombie-packages` | on | Report packages nothing else imports. |
| `--no-unreachable` | off | Skip unreachable-file findings. |
| `--no-unused-exports` | off | Skip unused-export findings. |
| `--repo ALIAS` | primary repo | Workspace mode: analyze this repo. |
| `--no-workspace` | off | Force single-repo mode inside a workspace. |

The CLI reads stored findings when the index is at `HEAD` and the request fits
what was stored; otherwise it analyzes the working tree live, and says which.
When the last index run did not finish the dead-code pass, the stored rows are
not a clean result: the CLI analyzes live, and `get_dead_code` says so in its
headline. Both name `repowise init` to rerun the pass.
JSON rows carry `kind`, `file_path`, `symbol_name`, `confidence`, `reason`,
`safe_to_delete`, `risk_factors`, `lines` and `primary_owner`. Full command
reference: [CLI_REFERENCE.md](../reference/CLI_REFERENCE.md#repowise-dead-code-path).

MCP parameters and response shape: [`get_dead_code` in MCP_TOOLS.md](../agent/MCP_TOOLS.md#get_dead_code).

## See also

- [INTELLIGENCE_LAYERS.md](INTELLIGENCE_LAYERS.md): every layer at a glance.
- [architecture/dead-code.md](../architecture/dead-code.md): exemption lists,
  risk tokens, per-language rescues and confidence scoring internals.
- [CODE_HEALTH.md](CODE_HEALTH.md): the health layer, built on the same graph
  and git data.
- [GRAPH.md](GRAPH.md): the dependency graph the analysis walks.
- [LANGUAGE_SUPPORT.md](LANGUAGE_SUPPORT.md): which languages parse into that graph.
