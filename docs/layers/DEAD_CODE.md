# Dead Code

Use this page to find files nothing imports, exported symbols nothing uses and
packages nothing depends on, and to decide which of them you can delete. Each
finding carries a confidence score, a deletion-readiness flag and the evidence
behind both. The analysis is graph traversal plus git history. It needs no LLM
key, makes no network calls, and runs as part of `repowise init` and
`repowise update`.

Treat every finding as a candidate. Static reachability can show that nothing
*imports* a file. It cannot show that nothing *loads* it. The confidence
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
| `zombie_package` | A top-level package that no other package in the repository imports or declares as a build dependency. | Yes |
| `unused_method` | A C# method, private ones included, whose every user is itself unused. | Yes |
| `unused_internal` | A private or underscore-prefixed symbol that nothing calls. | No, opt in |

Methods, fields, properties and enum members are never reported as unused
exports, because they are reached through their container. Apex methods are
the exception, see [Salesforce Apex](#salesforce-apex). C# methods have a kind
of their own, see [C# methods](#c-methods). `unused_internal`
is withheld from the dashboard and default MCP responses because its precision
is below the publishing bar ([Accuracy and limits](#accuracy-and-limits)). Ask
for it with `--include-internals` or `include_internals=True`.

### Confidence

Confidence runs from `0.0` to `1.0` and measures how strong the evidence for
deadness is. It starts from a base value per kind and can only be lowered.

- **Unreachable files** are scored from git activity, first matching rule
  wins. A file untouched for a year starts at `1.00`. One with a commit in
  the last 90 days starts at `0.40`. That includes a newly committed file,
  whose creating commit already counts, so being under 30 days old does not
  raise it to `0.55`. A file git has no history for, such as one not yet
  committed, starts at `0.50`. The `0.55` start is only for a file under
  30 days old with no counted commit in the last 90 days, such as one whose
  only commit is the boundary of a shallow clone.
- **Unused exports** start at `1.00` when the file has importers and none of
  them takes this symbol, and at `0.60` when that check is impossible (no
  importer names individual symbols, or a preprocessor language). Deprecated
  exports start at `0.30`.
- **Unused internals** start at `0.65`. **Zombie packages** start at `0.50`.
- **Unused methods** are at `0.80` when the name is written once in the
  repository, at its declaration, and at `0.65` when it is written elsewhere
  and none of those places is a use.

Caps then pull a finding down to the review tier (`0.40`) when there is a
runtime loader in the same directory, a path that looks like config or
bootstrap code, the export's name written somewhere else in the repository,
the name in a file Repowise could not index (a JSP, FreeMarker, ERB, Twig or
Handlebars template, for example), or a browser script kept with server
templates. An unreachable file stays at
`0.50` or below when production code writes its name, or when its language
resolves some imports to no file (see
[LANGUAGE_SUPPORT.md](LANGUAGE_SUPPORT.md#known-gaps)). Each cap adds an
evidence line saying why. The exact rungs and caps are in
[architecture/dead-code.md](../architecture/dead-code.md#unreachable-files).

A C or C++ source file is compiled by the build, not included. One that a
build file lists (CMake, MSBuild `.vcxproj`, SCons, setuptools extensions,
Unreal Engine `*.Build.cs` modules) is never reported. One no build file lists
is reported at `0.30` at most, with the reason "No build file lists this
source file". An unreachable file that an unindexed file imports by path is
also capped at `0.30`.

Arguments of a linter, formatter or type checker in a `package.json` script
(`eslint src/`, `tsc`) do not make files reachable, because those tools read
files without loading them.

### Tiers

| Tier | Confidence | Meaning |
|------|-----------|---------|
| High | `>= 0.7` | No references found. Strong cleanup candidate. |
| Medium | `0.4` to `0.7` | Likely unused, but something indirect may reach it. Review first. |
| Low | `< 0.4` | Plausibly used at runtime (dynamic loading, reflection, published API). Investigate first. |

The CLI, the dashboard and `get_dead_code` use the same tier floors and the
same [cross-repo cut](#workspaces), so a finding lands in the same tier on
each. The default `min_confidence` is `0.4` everywhere, which hides the low
tier unless you ask for it.

### `safe_to_delete`

A finding is deletion-ready (the CLI's "Ready?" column) only when none of the
blockers below applies. Each blocker adds an evidence line. The path and
template blockers also cap confidence at `0.40`, and the others leave
confidence and tier as they are. In practice `safe_to_delete` means "an unused
export with strong evidence".

- **Kind:** unreachable files, zombie packages, unused methods and unused
  internals are never deletion-ready.
- **Confidence** below `0.7`.
- **Runtime-load path:** config, environment, bootstrap, database, script,
  served-asset or Salesforce Aura bundle paths. Served assets are files under
  `public/`, `static/`, `_static/`, `www/`, `wwwroot/`, `WebContent/` or
  `staticresources/`, and `.js` and `.mjs` files under `src/main/resources/` or `src/main/webapp/`.
- **Loaded by a template:** a server template names the export, or the file is
  a browser script in or below a folder that holds a template, as in a theme.
  A page can load such a script by URL. A browser script is a `.js` or `.mjs`
  file that a module imports by its full name (`./auth.js`). TypeScript, JSX
  and scripts imported as `./auth` go through a build that reads every use, so
  this rule leaves them alone.
- **Docs or example code:** a docs build can include a file by path.
- **Export only:** the symbol's own file uses it, so only the `export` is
  unneeded.
- **Loaded by a JS framework's convention:** the file sits where a framework
  its `package.json` depends on loads files from (Next.js, Remix, Nuxt,
  SvelteKit, Astro, Expo Router, React Email, `vite-plugin-pages`,
  `unplugin-vue-router`).
- **Weak resolution for the language in this repository:** its import support
  is not full, or more than half of its call edges are name matches.

A file loaded by path is not reported at all: a script a page, template or
web descriptor names by URL (the literal end of the path, so
`${url.resourcesPath}/js/login.js` counts), a script a Jakarta Faces page loads
from its `resources/` folder (`<h:outputScript library="js" name="app.js"/>`), a script loaded under a computed
name that another file writes, a source file an AsciiDoc page includes
(`include::` or Spring's `include-code::`), a class an XML or properties file
names by its full name (a Spring bean, a servlet filter), and a classpath
resource Java or Kotlin code reads by name.

### Code a run saw

When stored [runtime evidence](RUNTIME_EVIDENCE.md) shows the code running,
the finding is contradicted. Its confidence is multiplied by `0.3` (so it sits
in the low tier, under the default floor), it is never deletion-ready, and one
evidence line names what saw it, for example `Runtime evidence saw this code
run in production over 2026-11-01 to 2026-11-30, deployed 1a2b3c4d5e6f
(KeyError on its stack in 'api'): not deletion-ready`.

Only runs of the product as it ships count: a `production`, `entry_point` or
`load_test` profile that measured the function with its current body, or a
production `error_event` whose stack passed through it. Unit-test and
benchmark runs never count, because tests run dead code too. The order of
`repowise update` and `repowise evidence add` does not matter.
`get_dead_code` looked up by `finding_id` returns the line as `ran`.

### Exempt by construction

Some files and symbols are never reported, because static reachability is the
wrong tool for them. These are entry points and programs (`__main__.py`,
`main.go`, files with a shebang), build and CI files and anything they name by
path, files a Razor view serves (`<script src="~/js/site.js">`), test files,
generated code, vendored trees, files a JS framework loads from where they
sit, and symbols registered by a framework decorator or annotation (pytest
fixtures, Flask and FastAPI routes, Celery tasks, Spring stereotypes, Jackson
components, CDI beans and observers, Jakarta Faces flow beans and components and similar, including a repository's own annotation
that carries one). A C# class the runtime finds by type is live too: one that
implements or derives from a type the repository scans for, through its own
type finder (`FindClassesOfType<IRouteProvider>()`), a reflection loop, Scrutor,
Autofac, MEF, ABP, FluentValidation, FluentMigrator, AutoMapper, MediatR or Razor
`@addTagHelper`, or that carries a registration attribute (`[Export]`,
`[RegisterSingleton<IFoo, Foo>]`). A container registering an assembly's
classes by interface keeps a class only when code uses one of its interfaces. Names that follow dynamic-dispatch conventions
(`*Handler`, `*Plugin`, `register_*`, `on_*` and others) are treated as used.
A symbol an annotation processor, the compiler or a source generator writes
(a Lombok builder, a MapStruct `*MapperImpl`, an AutoValue or Immutables
class, a record accessor, a Kotlin `copy`) resolves calls but is never
reported, since no source declares it.
A package another package's build depends on (a Gradle `project(':x')` in any
configuration, a Maven dependency at any scope, test scope included) or that
another Gradle build composes in with `includeBuild` or `buildSrc` is never a
zombie, because deleting it breaks that build. Neither is a Maven module that a
POM runs as a plugin or loads into one (a Checkstyle rules jar), nor a module
that builds a deployed application (a war, an ear, a Spring Boot or Quarkus app).
The full lists live in [the internals doc](../architecture/dead-code.md#never-flagged).

### Production code only

`get_dead_code`, `repowise dead-code`, the reports and the web list count only
findings in production code. A docs example, a sample or an app a test boots
reads as unused because nothing in the product imports it. Those findings are
counted by `code_origin` (`docs_example`, `test`, `tooling` and the rest) in
`summary.outside_production`, and the CLI prints the same count.

### Languages no pass judges

A language the registry marks `dead_code_exempt` (COBOL, whose programs a
scheduler, a CICS region or a dynamic `CALL` can run) gets no file, export or
private-symbol finding. Its production files are counted instead, never read as
a zero. `get_dead_code` names them in its headline and in
`summary.not_judged` (`{language: files}`), `repowise dead-code` prints the
same line, and the assessment report gives them an `unresolved` item. A
repository whose production code is all in such languages gets no finding count
at all: the CLI table reads "not judged", the assessment's `dead-code` item is
`unresolved` and the dashboard shows "Not judged" instead of the all-clear. A
COBOL paragraph that nothing reaches is still judged from the program text, at
`0.3`, below what the index stores.

### Empty results

An empty report means no finding cleared the confidence floor, not that the
repository has no dead code. The CLI prints how many findings were hidden
below the floor. An index whose dead-code pass failed also reads as empty.
Pass `--min-confidence 0.0` to compute live.

### False positives and dynamic code

When a file contains a runtime loader (`importlib.import_module`, dynamic
`import(`, `require.context(`, `Class.forName(`, `ServiceLoader.load(`,
`//go:embed`, `dlopen(` and similar, across most supported languages),
Repowise assumes its neighbours in the same directory may be reached through
it and caps their confidence at `0.40`. A Vite `import.meta.glob(...)` call
and `new URL('./x', import.meta.url)` are read as imports of the files they
match instead.

The cases where a finding is most likely wrong:

- **Reflection and string-keyed dispatch** that matches no marker, naming
  convention or framework hint, such as a class named in a YAML file.
- **Entry points the graph did not recognise**, such as a serverless handler.
  A whole directory lighting up is usually this.
- **Barrel re-exports.** A symbol re-exported through a barrel for external
  callers can surface as an unused export.
- **Published libraries.** Code consumed outside the repository has no
  importer inside it. A public symbol of a package the build declares as
  published (a packed .NET project, an importable Go module, a Rust library
  crate, a deploying Maven or Gradle module, a `pyproject.toml` with a build
  system, a non-`private` `package.json`, a CMake `install(TARGETS)` library)
  is held at `0.30`, below the default floor, with an evidence line naming the
  package. A zombie package that is itself such a package (a published client
  SDK) is held the same way. Apps keep their findings. A Gradle build that CI
  or its build logic releases counts all of its library projects, and a JVM
  type annotated as internal API is never held.
- **Test-only usage counts as usage.** A symbol only its tests import is not
  reported.

The evidence list on each finding says which signals applied. Read it before
deleting anything.

### Workspaces

In a workspace, a file dead inside its own repo may be the surface another
repo depends on. The CLI, the dashboard and `get_dead_code` check each finding
against the cross-repo data before the confidence floor and the tiers.

- If another repo's contract link (an HTTP route, a generated client) points
  at the file, confidence is cut to 30% of its value and the
  `cross_repo_note` names the consumer.
- If the file co-changes with files in other repos, or another repo's package
  imports reach an unused export, the finding keeps its confidence and gains a
  note. These links say a consumer may exist, not that one does.

A finding with a note is never safe to delete. `repo="all"` merges every
workspace repo and tags each finding with its alias. The CLI analyzes one repo
per run (the primary repo unless `--repo <alias>`), and `--no-workspace` skips
the cut. See [WORKSPACES.md](../scale/WORKSPACES.md) for how cross-repo data
is built.

## Tuning and suppressing

- **Confidence floor.** `--min-confidence` (CLI) or `min_confidence` (MCP).
  The index stores findings at `0.4` and above, so the CLI computes a fresh
  analysis below that floor.
- **Scope.** `--kind`, `--no-unreachable`, `--no-unused-exports`,
  `--include-internals`, `--no-include-zombie-packages`. Passing `--kind`
  overrides the individual toggles.
- **Triage in the dashboard.** Each finding has a status: `open`,
  `acknowledged`, `resolved` or `false_positive`. Set it per row or in bulk. A
  finding you have acted on is not re-opened by later `repowise update` or full
  runs, also when its file leaves the index for a while or is renamed.
- **Excluding paths.** `.repowiseIgnore` files and `exclude_patterns` in
  `.repowise/config.yaml` remove paths from indexing (see
  [CONFIG.md](../reference/CONFIG.md)). An excluded file's own imports leave
  the graph too, so a file only it imported can then surface as unreachable.
- **In source.** A Java or Kotlin symbol annotated `@SuppressWarnings("unused")`
  is not reported. An unused export marked deprecated (by annotation, or by a
  `_DEPRECATED`, `_LEGACY` or `_COMPAT` name suffix) starts at `0.30`, below
  the default floor.
- **Turning the MCP tool off.** `mcp: {tools: ["-get_dead_code"]}` in
  `.repowise/config.yaml`.

There is no allowlist file for dead-code findings. Use the dashboard status.

## Accuracy and limits

- `unused_internal` is withheld by default because its precision on held-out
  repositories is below the publishing bar.
- Whole unreachable files are never marked `safe_to_delete`, because build
  scripts, manifests and runtime loaders read files by path.
- Unused-export confidence is only as good as the graph's resolution for that
  language. `get_dead_code` lists a language in
  `summary.call_resolution_basis` when 10% or more of its call edges are name
  matches.
- Rust private items are never reported, because rustc's `dead_code` lint
  covers them.
- Public methods and fields are not judged by any pass, except Apex methods and
  [C# methods](#c-methods).
  Outside TypeScript and JavaScript the same holds for public constants.
  `get_dead_code` says so in `coverage`, and `repowise dead-code` and the
  assessment report print the same line.
- Languages marked `dead_code_exempt` are not judged at all (see
  [Languages no pass judges](#languages-no-pass-judges)).
- The name search that caps unused exports counts a name written only in a
  comment as a use. This trades recall for precision.

### C# methods

`unused_method` lists C# methods, private ones included, that nothing in the
repository uses. A method that only unused methods call is unused too, and its
evidence names them. A call of an interface or base method counts as a use of
every implementation and override. A use in a test counts as a use.

A method is left out when something Repowise cannot see may run it:

- a call the resolver [could not decide](LANGUAGE_SUPPORT.md) that fits it
- an attribute whose reader may call it (a route, a test, a serializer hook),
  or a type marked for COM, a mapper or a tool host
- a base type or interface from outside the repository, for a non-private
  instance method, and any override of a method that is not in the repository
- its name in markup, in a string, in a config value, or handed over as a
  delegate
- a project that ships as a package, for a public or protected method
- a used overload with as many parameters, since the two are easy to confuse
- a documentation page that embeds a region of its file (`snippet: name`)
- a Unity project or package, where the engine and the scenes call methods by name

A file outside the index is searched in its first 4 MB. A name written only after
that is not seen.

A method whose type is handed to a library, or a public one that the docs show
being called, is held at `0.30`, below the default floor. C# methods are never
`safe_to_delete`.

We read 96 of these findings by hand in four public C# repositories the rule had
not been tuned on. All 48 at `0.80` were unused, and 47 of 48 at `0.65`.

### Salesforce Apex

Apex has no imports, so a class is reached by name. Triggers, test classes,
`global` and `webservice` members, entry annotations (`@AuraEnabled`,
`@InvocableMethod`, `@RemoteAction`, `@future`, `@RestResource` and the `@Http`
methods) and platform interfaces (`Schedulable`, `Queueable`,
`Database.Batchable` and the like) are roots. A class is live when a live Apex
file names it, any case, or when markup, a flow, a custom metadata record or a
project config does (Visualforce, Aura, LWC `@salesforce/apex` imports,
`Type.forName` strings). Access grants and package manifests are not uses.

Apex calls a method by its written name, so methods are judged by the same
name search. A public method is an unused export when no live file, metadata or
config writes its name outside its declaration and no resolved call reaches it.
A private method is an unused internal when its own file never writes its name.
A Visualforce `{!total}` counts as a use of `getTotal()`.

These methods are never judged:

- constructors, `override` and `abstract` members, interface methods, `equals`,
  `hashCode` and `toString`
- functions of an anonymous-Apex script, and members with `@TestVisible`
- non-private methods of a class with a platform ancestor, which may implement
  that contract
- non-private methods of a Visualforce controller no markup in the repository
  names, since its page lives elsewhere

A name a test writes is a use, so a method only tests call is not reported. The
methods of a class file nothing live reaches are left to the class's finding. A
callback name built at run time (`continuationMethod`) is not seen. No Apex
finding is deletion-ready.

For benchmark method across layers, see [BENCHMARKS.md](../BENCHMARKS.md).

## Where it shows up

- **CLI** `repowise dead-code`. **MCP** `get_dead_code` (on by default).
- **Dashboard:** the Dead code view (tiers, a safe-to-delete pile, an owner
  leaderboard, status triage) and the dead-code signal on the graph view.
  Module health includes each module's dead-code share, and contributor
  profiles carry dead-code files and lines per owner.
- **Editor:** the VS Code extension's findings tree.

## Reference

### `repowise dead-code [PATH]`

| Flag | Default | Description |
|------|---------|-------------|
| `--min-confidence FLOAT` | `0.4` | Minimum confidence. Below `0.4` the analysis runs live. |
| `--safe-only` | off | Only deletion-ready findings. |
| `--kind KIND` | all | `unreachable_file`, `unused_export`, `unused_internal`, `unused_method` or `zombie_package`. Overrides the toggles below. |
| `--format` | `table` | `table`, `json` or `md`. |
| `--include-internals` / `--no-include-internals` | off | Report unused private symbols. |
| `--include-zombie-packages` / `--no-include-zombie-packages` | on | Report packages nothing else imports. |
| `--no-unreachable` | off | Skip unreachable-file findings. |
| `--no-unused-exports` | off | Skip unused-export findings. |
| `--repo ALIAS` | primary repo | Workspace mode: analyze this repo. |
| `--no-workspace` | off | Force single-repo mode inside a workspace. |

The CLI reads stored findings when the index is at `HEAD` and the request fits
what was stored. Otherwise it analyzes the working tree live and says so. When
the last index run did not finish the dead-code pass, the CLI analyzes live,
`get_dead_code` says so in its headline, and both name `repowise init` to
rerun the pass. JSON rows carry `kind`, `file_path`, `symbol_name`,
`confidence`, `reason`, `safe_to_delete`, `risk_factors`, `lines` and
`primary_owner`. Full command reference:
[CLI_REFERENCE.md](../reference/CLI_REFERENCE.md#repowise-dead-code-path).

MCP parameters and response shape: [`get_dead_code` in MCP_TOOLS.md](../agent/MCP_TOOLS.md#get_dead_code).

## See also

- [INTELLIGENCE_LAYERS.md](INTELLIGENCE_LAYERS.md): every layer at a glance.
- [architecture/dead-code.md](../architecture/dead-code.md): exemption lists,
  risk tokens, per-language rescues and confidence scoring internals.
- [CODE_HEALTH.md](CODE_HEALTH.md): the health layer, built on the same graph
  and git data.
- [GRAPH.md](GRAPH.md): the dependency graph the analysis walks.
- [LANGUAGE_SUPPORT.md](LANGUAGE_SUPPORT.md): which languages parse into that graph.
