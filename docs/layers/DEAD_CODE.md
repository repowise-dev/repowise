# Dead Code

Find files nothing imports, exported symbols nothing uses and packages nothing
depends on, and see which of them you can delete. It runs as part of
`repowise init` and `repowise update`, needs no LLM key and makes no network
calls.

Treat every finding as a candidate. The analysis can show that nothing
*imports* a file. It cannot show that nothing *loads* it. So each finding
carries a confidence score, a deletion-readiness flag and the evidence behind
both.

## Quick start

```bash
repowise init                     # findings are computed during indexing
repowise dead-code                # the report
repowise dead-code --safe-only    # only what is safe to delete
repowise dead-code --kind unused_export --format json
```

```
 Kind              File / Symbol            Confidence  Verdict         Lines  Reason
 unused_export     formatLegacyDate               100%  safe to delete     14  Public symbol 'formatLegacyDate' has no importers
 unreachable_file  src/legacy/parser.ts            60%  for review        212  No file was found that imports this one
 unreachable_file  config/feature_flags.py         60%  for review         31  No file was found that imports this one

Lines safe to delete: 14 · findings by confidence: high 1, medium 2
```

From an agent, `get_dead_code()` or `get_dead_code(tier="high", safe_only=True)`.
In the dashboard, open **Code Health**, then the **Dead code** tab.

## Reading the results

### What it finds

| Kind | Meaning | Shown by default |
|------|---------|------------------|
| `unreachable_file` | No file in the repository imports this file, and it is not an entry point. | Yes |
| `unused_export` | A public, top-level symbol that no import, call, inheritance or type reference reaches. | Yes |
| `zombie_package` | A top-level package that no other package in the repository imports or declares as a build dependency. | Yes |
| `unused_method` | A C# method, private ones included, whose every user is itself unused. | Yes |
| `unused_internal` | A private or underscore-prefixed symbol that nothing calls. | No, command line only |

Methods, fields, properties and enum members are never reported as unused
exports, because they are reached through their container. Apex methods are
the exception, see [Salesforce Apex](#salesforce-apex). C# methods have a kind
of their own, see [C# methods](#c-methods). `unused_internal`
is withheld from the dashboard and from MCP responses because its precision
is below the publishing bar ([Accuracy and limits](#accuracy-and-limits)).
`repowise dead-code --include-internals` lists it. `include_internals=True` on
the MCP tool does not, and `summary.withheld_types` counts what was held back.

An unreachable file is one finding. Its row names the unused symbols in it, and
they are not counted again unless they are safe to delete on their own. Ask for
their kind to list them.

### Confidence

Confidence runs from `0.0` to `1.0` and measures how strong the evidence for
deadness is. It starts from a base value and can only be lowered.

The base depends on the kind of finding, and a whole file never has more than
`0.6`. Whatever speaks against a finding then lowers it, and adds an evidence
line saying why:

- **It is less certain (`0.4`)** when its name or path is written in another file
  or its name cannot be searched for (`db`, `my tool`), when nothing in its folder
  is reached, when it carries a mark something may look for, or when it is in a
  language whose references we do not resolve well enough (PHP, Ruby, Swift and
  those without full import support). An unused export is less certain too when its whole file does for its path, folder or marks.
- **It stays listed at `0.6`** when a runtime loader is nearby or its path looks
  like config, a script or a served asset, or when only its own file writes its
  name again, in a comment or an export list that keeps the name. A string there
  is a real doubt: it may register the name or look it up.

How long ago a file was changed does not count, in either direction. The exact numbers are in
[unreachable files](../architecture/dead-code.md#unreachable-files) and
[unused exports](../architecture/dead-code.md#unused-exports).

### Tiers

| Tier | Confidence | Meaning |
|------|-----------|---------|
| High | `>= 0.7` | No references found. Only these can be safe to delete. |
| Medium | `0.5` to `0.7` | Likely unused, but something indirect may reach it. For review. |
| Low | `< 0.5` | For review: it may still be used (dynamic loading, reflection, published API). |

The CLI, the dashboard and `get_dead_code` use the same tier floors and the
same [cross-repo cut](#workspaces), so a finding lands in the same tier on
each.

Every list and every count holds the high and medium tiers. The stored rest is
one number beside it, `N less certain, for review`, and `need_a_look` in the summaries
of the API and `get_dead_code`. `--min-confidence 0.4` (or `min_confidence=0.4`)
lists everything stored, and the dashboard opens it with **Show them**. The two
numbers always add up to what is stored, in the CLI, the dashboard, the reports
and MCP alike.

### `safe_to_delete`

A finding is safe to delete (the CLI's "Verdict" column) when it is an unused
export with strong evidence and nothing below applies. Each blocker adds an
evidence line.

- **It is another kind.** Unreachable files, zombie packages, unused methods and
  unused internals are never safe to delete.
- **Its confidence is below `0.7`.**
- **Something may load it by path or by name:** config, bootstrap, database and
  script paths, served assets, browser scripts a template can load, and folders
  a JS framework loads from (Next.js, Nuxt, Astro and others).
- **It is docs or example code**, which a docs build can include by path.
- **Its own file uses it**, so only the `export` is unneeded.
- **It is part of an application whose build publishes its jar too** (Maven and
  Gradle), so another project may use it.
- **Its declaration runs a call when the file loads**, such as a registration,
  which deleting it would remove too. In JavaScript and TypeScript any call in the
  declaration counts, elsewhere a value that starts with one.
- **It is a Python class whose base class may register it or list its
  subclasses.** That is any base but one from the standard library, or a plain
  class of the same file. A metaclass counts too, and so does a base whose
  `__subclasses__()` the repository reads.
- **A Python file imports its module and hands it on as a value**
  (`getattr(module, name)`, `dispatch(module)`), so any name in it may be read.
- **It carries a mark we do not know to be harmless.** Something may look for an
  attribute, annotation or decorator on it or on one of its members, such as a
  route, a plugin or a serializer. Such a finding is for review.
- **The graph is weak there:** import support for the language is not full, the
  language is PHP, Ruby or Swift, or
  more than half of its call edges are name matches.

A file that a page, template or config names by path is not reported at all.
The exact lists are in
[the internals doc](../architecture/dead-code.md#rule-lists-the-user-page-summarises).

### Code a run saw

When stored [runtime evidence](RUNTIME_EVIDENCE.md) shows the code running, the
finding drops to the low tier, is never safe to delete, and names the run that
saw it. Only runs of the product count: a production, entry-point or load-test
profile, or a production error whose stack passed through the code. Unit tests
and benchmarks never count, because tests run dead code too.

### Exempt by construction

Some code is used in ways imports cannot show, so it is never reported:

- entry points, programs, build and CI files, and what they name by path
- tests, generated code and vendored trees
- files and symbols a framework finds by itself: routes, fixtures, tasks,
  injected classes, and names such as `*Handler`, `*Plugin` or `register_*`
- packages that another package's build depends on, and deployed applications

The full lists are in [Never flagged](../architecture/dead-code.md#never-flagged).

### Production code only

`get_dead_code`, `repowise dead-code`, the reports and the web list count only
findings in production code. A docs example, a sample or an app a test boots
reads as unused because nothing in the product imports it. Those findings are
counted by `code_origin` (`docs_example`, `test`, `tooling` and the rest) in
`summary.outside_production`, and the CLI prints the same count.

### Languages no pass judges

COBOL files and programs get no findings, because a scheduler, a CICS region or
a dynamic `CALL` can run them. Every surface counts them as "not judged" and
never as zero findings.
[Details](../architecture/dead-code.md#languages-no-pass-judges).

### Empty results

An empty list means no finding was sure enough to list, not that the
repository has no dead code. The CLI, the dashboard, the reports and `get_dead_code`
say how many less certain ones are for review. An index whose dead-code pass failed also reads as empty.
Pass `--min-confidence 0.0` to compute live.

### False positives and dynamic code

The cases where a finding is most likely wrong:

- **Reflection and string-keyed dispatch** that matches no marker, naming
  convention or framework hint, such as a class named in a YAML file.
- **Entry points the graph did not recognise**, such as a serverless handler.
  A whole directory lighting up is usually this.
- **Barrel re-exports.** A symbol re-exported through a barrel for external
  callers can surface as an unused export.
- **Published libraries.** Code used outside the repository has no importer
  inside it. A public symbol of a package the build publishes is held at `0.30`,
  below the default floor.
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
  The default is `0.5`. The index stores findings at `0.4` and above: `0.4`
  lists all of them, and below it the CLI computes a fresh analysis.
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
  Outside TypeScript, JavaScript and ArkTS the same holds for public constants.
- Type aliases (TypeScript `export type X = ...`), Java, Kotlin and Scala
  interfaces, the exports of an entry-point file, and Rust items in a file
  another file declares with `mod` are not judged either.
- `get_dead_code` says what is not judged in `coverage`, and
  `repowise dead-code`, the assessment report and the REST summary give the
  same line.
- Languages marked `dead_code_exempt` are not judged at all (see
  [Languages no pass judges](#languages-no-pass-judges)).
- The name search that caps unused exports counts a name written only in a
  comment as a use. This trades recall for precision.

### C# methods

`unused_method` lists C# methods, private ones included, that nothing in the
repository uses. A method that only unused methods call is unused too, and its
reason names them. An interface method and its implementations are removed
together, and the reason names those too. A call of an interface or base method counts as a use of
every implementation and override. A use in a test counts as a use.

A method is left out when something Repowise cannot see may run it, such as an
attribute, an outside base class, a delegate, a config value or a Unity scene.
C# methods are never `safe_to_delete`. Every rule is in
[Unused methods](../architecture/dead-code.md#unused-methods).

### Java methods (preview)

`repowise dead-code --include-java-methods` also lists unused Java methods. It is
off by default: the index, `get_dead_code`, the dashboard and every count leave
them out, so this run analyzes the working tree live. Each one is for review,
never `safe_to_delete`.

The rules for C# apply, and a few more hold a Java method back: an annotation
that may have a reader, a type marked for a container, mapper or serializer, a
getter or setter of a field, a name written in Kotlin, XML, a template or a
config file, and the open methods of a module that publishes. An unused interface
or base method is listed once, and its reason names the overrides to remove with
it. When that set is not certain, none of them is listed.

### Salesforce Apex

Apex has no imports, so classes and methods are judged by name. A class or method
is live when live Apex code, markup, a flow, a metadata record or a project
config names it. Triggers, tests and platform entry points are never reported,
and no Apex finding is safe to delete. The rules are in
[Salesforce Apex](../architecture/dead-code.md#salesforce-apex).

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
| `--min-confidence FLOAT` | `0.5` | Minimum confidence to list. `0.4` adds the less certain ones. Below `0.4` the analysis runs live. |
| `--safe-only` | off | Only what is safe to delete. |
| `--kind KIND` | all | `unreachable_file`, `unused_export`, `unused_internal`, `unused_method` or `zombie_package`. Overrides the toggles below. |
| `--format` | `table` | `table`, `json` or `md`. |
| `--include-internals` / `--no-include-internals` | off | Report unused private symbols. |
| `--include-java-methods` / `--no-include-java-methods` | off | Preview: also report [unused Java methods](#java-methods-preview). Runs live. |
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
