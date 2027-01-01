# Language Support

See what Repowise gives you for each language in your repository. There is
nothing to choose: Repowise detects the languages by itself.

```bash
repowise init
```

**31 languages parsed to a full AST, 45 on the five-rung support ladder, and
framework-aware edges where an ecosystem handler exists.** The rung tells you
which parts of Repowise produce real output for a language. Files in any other
language still appear in the wiki and are tracked through git history. None of
this needs an LLM key.

<p>
  <strong>Full tier &nbsp;</strong>
  <img src="https://img.shields.io/badge/Python-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python" /> <img src="https://img.shields.io/badge/TypeScript-3178C6?style=flat-square&logo=typescript&logoColor=white" alt="TypeScript" /> <img src="https://img.shields.io/badge/JavaScript-F7DF1E?style=flat-square&logo=javascript&logoColor=black" alt="JavaScript" /> <img src="https://img.shields.io/badge/Svelte-FF3E00?style=flat-square&logo=svelte&logoColor=white" alt="Svelte" />
  <img src="https://img.shields.io/badge/Vue-42B883?style=flat-square&logo=vuedotjs&logoColor=white" alt="Vue" /> <img src="https://img.shields.io/badge/Astro-BC52EE?style=flat-square&logo=astro&logoColor=white" alt="Astro" /> <img src="https://img.shields.io/badge/ArkTS-0A59F7?style=flat-square&logoColor=white" alt="ArkTS" /> <img src="https://img.shields.io/badge/Java-ED8B00?style=flat-square&logo=openjdk&logoColor=white" alt="Java" /> <img src="https://img.shields.io/badge/Kotlin-7F52FF?style=flat-square&logo=kotlin&logoColor=white" alt="Kotlin" /> <img src="https://img.shields.io/badge/Go-00ADD8?style=flat-square&logo=go&logoColor=white" alt="Go" />
  <img src="https://img.shields.io/badge/Rust-000000?style=flat-square&logo=rust&logoColor=white" alt="Rust" /> <img src="https://img.shields.io/badge/C++-00599C?style=flat-square&logo=cplusplus&logoColor=white" alt="C++" /> <img src="https://img.shields.io/badge/C%23-512BD4?style=flat-square&logo=csharp&logoColor=white" alt="C#" /> <img src="https://img.shields.io/badge/Scala-DC322F?style=flat-square&logo=scala&logoColor=white" alt="Scala" />
  <img src="https://img.shields.io/badge/Ruby-CC342D?style=flat-square&logo=ruby&logoColor=white" alt="Ruby" /> <img src="https://img.shields.io/badge/Apex-00A1E0?style=flat-square&logo=salesforce&logoColor=white" alt="Apex (Salesforce)" />
</p>
<p>
  <strong>Good tier &nbsp;</strong>
  <img src="https://img.shields.io/badge/C-A8B9CC?style=flat-square&logo=c&logoColor=black" alt="C" /> <img src="https://img.shields.io/badge/Swift-F05138?style=flat-square&logo=swift&logoColor=white" alt="Swift" /> <img src="https://img.shields.io/badge/PHP-777BB4?style=flat-square&logo=php&logoColor=white" alt="PHP" /> <img src="https://img.shields.io/badge/Dart-0175C2?style=flat-square&logo=dart&logoColor=white" alt="Dart" />
  <img src="https://img.shields.io/badge/Delphi-EE1F35?style=flat-square&logo=delphi&logoColor=white" alt="Object Pascal / Delphi" /> <img src="https://img.shields.io/badge/COBOL-005CA5?style=flat-square" alt="COBOL" /> <img src="https://img.shields.io/badge/GDScript-478CBF?style=flat-square&logo=godotengine&logoColor=white" alt="GDScript / Godot" /> <img src="https://img.shields.io/badge/VB.NET-945DB7?style=flat-square&logo=dotnet&logoColor=white" alt="VB.NET" />
  <img src="https://img.shields.io/badge/Elixir-6E4A7E?style=flat-square&logo=elixir&logoColor=white" alt="Elixir" /> <img src="https://img.shields.io/badge/F%23-378BBA?style=flat-square&logo=fsharp&logoColor=white" alt="F#" /> <img src="https://img.shields.io/badge/Objective--C-438EFF?style=flat-square&logo=apple&logoColor=white" alt="Objective-C" /> <img src="https://img.shields.io/badge/Perl-39457E?style=flat-square&logo=perl&logoColor=white" alt="Perl" /> <img src="https://img.shields.io/badge/Tcl-4D4D4D?style=flat-square&logo=tcl&logoColor=white" alt="Tcl" />
</p>
<p>
  <strong>Partial tier &nbsp;</strong>
  <img src="https://img.shields.io/badge/Luau-00A2FF?style=flat-square&logo=lua&logoColor=white" alt="Luau" /> <img src="https://img.shields.io/badge/Razor-512BD4?style=flat-square&logo=blazor&logoColor=white" alt="Razor / Blazor" />
</p>

**Contents:** [Tiers](#tiers), [What the pipeline gives each tier](#what-the-pipeline-gives-each-tier),
[Extensions and imports](#extensions-and-imports), [Framework-aware edges](#framework-aware-edges),
[Beyond code files](#beyond-code-files), [Code-health coverage](#code-health-coverage),
[Runtime evidence](#runtime-evidence), [Accuracy and limits](#accuracy-and-limits),
[Roadmap](#roadmap), [Requesting or adding a language](#requesting-or-adding-a-language)

## Tiers

| Tier | Languages | What you get |
|------|-----------|--------------|
| **Full** (16) | Python, TypeScript, JavaScript, Svelte, Vue, Astro, ArkTS, Java, Kotlin, Go, Rust, C++, C#, Scala, Ruby, Apex (Salesforce) | The whole pipeline: AST symbols, import resolution, a resolved call graph, heritage, docstrings, framework edges and code-health markers |
| **Good** (13) | C, Swift, PHP, Dart, Object Pascal, COBOL, GDScript, VB.NET, Elixir, F#, Objective-C, Perl, Tcl | Everything above except the full health suite. Dart, Object Pascal and PHP get health markers; C, Swift, COBOL, F#, Objective-C, Perl and Tcl get the complexity-derived ones; the rest get none yet. Elixir and legacy PHP sit lower: Elixir gets symbols, calls and `alias` / `import` / `require` / `use` edges but no heritage and no Phoenix, OTP or Oban edges, and PHP `include` / `require` resolves only an unparenthesized literal path |
| **Partial** (2) | Luau / Roblox, Razor / Blazor | Luau: AST symbols and `require()` resolution (Rojo and `.luaurc` aware), no health markers. Razor: a component symbol per file, call edges from `@code` blocks and component tags, C# health markers, no import edges yet |
| **Lightweight** (6) | Clojure, Haskell, Lean 4, Erlang, HTML, QML | A real file-to-file import graph, no symbol-level claims |
| **Structural** (8) | R, Zig, Julia, Elm, OCaml, Crystal, Nim, D | Git history only: blame, hotspots, co-change. No AST parsing |

Tree-sitter parsing covers the first three rungs: those are the **31 languages
parsed to a full AST**. The bottom two rungs come from git history and import
extraction, and all five together make the **45** on the ladder.

[SQL / dbt](#sql--dbt) and [shell](#shell) sit outside the ladder, because
neither fits a rung: SQL gets symbols and health markers but no call graph, and
shell gets symbols, `source` edges and complexity but no dead-code claims.
Cross-repo contracts (HTTP routes, gRPC, queues, sockets, database tables) are
listed per language and framework in
[WORKSPACE_CONTRACTS.md](../reference/WORKSPACE_CONTRACTS.md#what-is-read).

## What the pipeline gives each tier

| Stage | Full | Good | Partial | Lightweight | Structural |
|-------|:----:|:----:|:-------:|:-----------:|:----------:|
| File discovery and git history | ✅ | ✅ | ✅ | ✅ | ✅ |
| AST symbol extraction | ✅ | ✅ | ✅ | no | no |
| Import resolution | ✅ | ✅ | Luau | file-level | no |
| Call graph edges | ✅ | ✅ | ✅ | no | no |
| Heritage (extends / implements) | ✅ | ✅ | no | no | no |
| Named bindings | ✅ | ✅ | no | no | no |
| Code-health markers | ✅ | partial, see [coverage](#code-health-coverage) | Razor | no | no |
| Dead code detection | ✅ | ✅ (COBOL not judged*) | ✅ | ✅ | ✅ |
| Semantic search and wiki pages | ✅ | ✅ | ✅ | ✅ | ✅ |

Every Full and Good language has a dedicated import resolver except
Objective-C, which resolves through a generic header-stem match, and Apex,
which has no imports and resolves names case-insensitively within each sfdx
project's namespace. Object Pascal resolves `uses` through the project files
that compile each unit, and its form files (`.dfm`, `.fmx`, `.lfm`) bind the
event handlers they name. Scala, Elixir and F# have dedicated import resolvers
with known gaps. See [Accuracy and limits](#accuracy-and-limits).

\* COBOL is not judged for dead code: its files and programs get no claims,
because schedulers, region definitions outside the repo and dynamic program
calls are entry paths the repository graph cannot observe. Every dead-code
surface names its production files as not judged rather than counting zero
findings. The one COBOL claim is a paragraph that nothing names and nothing
falls through into, at low confidence and never safe to delete. Apex dead-code
findings are review-only, since the platform also reaches classes by name.
Apex methods are judged too: a method is reported when no live Apex file,
markup, flow, metadata record or project config names it.

Grammars install with repowise, so nothing downloads at runtime on most Linux,
macOS and Windows machines. On a platform with no `repowise-grammars` wheel, see
[Grammars offline](../reference/CONFIG.md#grammars-offline).

COBOL support covers copybooks, CICS, JCL and more:
[COBOL](../architecture/language-support.md#cobol).

## Extensions and imports

Each Full and Good language claims its usual file extensions (C++ also claims
headers such as `.hpp`, `.inl` and `.tpp`) and resolves imports through its own
build files: tsconfig and Vite path aliases and workspaces, Maven and Gradle reactors,
`go.mod`, `Cargo.toml`, `compile_commands.json`, `.csproj` / `.sln`, PSR-4,
`pubspec.yaml`, `project.godot` and so on. The table per language is in
[architecture/language-support.md](../architecture/language-support.md#extensions-and-import-resolution).

Repowise also records the runtime and framework versions your build files
declare, such as the Java level, Spring Boot version and .NET target
([declared versions](../architecture/build-units.md#declared-versions)).

`.svelte`, `.vue`, `.astro` and Razor files are projected into TypeScript or
C# at the same byte offsets, so they get that language's queries and health
markers, and every line number points at the real source. How the projection
works:
[architecture/language-support.md](../architecture/language-support.md#multi-language-files-the-sfc-pattern).

## Framework-aware edges

Routes connect to handlers, DI registrations to implementations, and test
fixtures to the tests that use them. The dead-code analyzer also knows each
ecosystem's entry points and generated files, so framework-invoked code is not
reported as unreachable.

| Language | Frameworks |
|----------|-----------|
| Python | Django, FastAPI, Flask, Celery, pytest fixtures |
| Ruby | Rails (Zeitwerk constant references, routes to controllers with `namespace`, `scope module:` and nested resources, `config/` and initializers, ActionCable, helpers, cron-scheduled jobs, Pundit policies, ActionMailbox routing, `prepend_mod_with` overlays), RSpec mirror edges |
| Java / Kotlin | Spring, Jakarta / JPA, Quarkus, Micronaut, Android manifest |
| C# | ASP.NET (attribute and minimal API), EF Core, gRPC-dotnet, host-builder extensions, CommunityToolkit MVVM, Unity (scenes, prefabs and assets to the scripts they use, editor attributes) |
| Go | net/http, gin, echo, chi, fiber, gorilla/mux, gRPC server registration |
| Rust | Axum, Actix |
| JS / TS / Svelte | Next.js App Router, Hono / Fastify / Koa / Elysia, Remix / SvelteKit / Astro, React Router framework mode, tRPC, Express / NestJS, Angular |
| C++ | GoogleTest, Catch2, Boost.Test, doctest, Google Benchmark, libFuzzer |
| PHP | Laravel, TYPO3 |
| Dart | Flutter route tables, `runApp()` and widget trees |
| GDScript | Godot scenes, autoloads, signal connections, `class_name`, scripts attached to scenes |
| Apex (Salesforce) | Lightning Web Components, Aura, Visualforce, flows, Lightning pages and quick actions as entry points, object and field metadata, Apex REST resources |

Three bridges cross languages. A C# P/Invoke method (`[DllImport]`,
`[LibraryImport]`) binds to the C or C++ function it names, and a Java `native`
or Kotlin `external` method binds to its JNI `Java_*` export, so a native
function a managed caller reaches has callers and is not reported as dead. A C
declaration in a module map binds to the Rust function a `staticlib` or `cdylib`
crate exports under its name, so Swift callers lead on to the Rust code.
Details in
[GRAPH.md](GRAPH.md#calls-across-a-native-boundary).

## Calls nothing decided

When a call may run your code but the resolver cannot say which function, it is
kept with its reason instead of dropped
([open calls](../architecture/language-support.md#open-calls)).

## References into packages

Calls and references from your code into packages and the standard library are
recorded for Python, JavaScript, TypeScript, Java and C#. They sit beside the
graph and never change its metrics. What is recorded per language:
[references into packages](../architecture/language-support.md#references-into-packages).

## Beyond code files

### SQL / dbt

- Parsed by sqlglot (multi-dialect, error-tolerant), not tree-sitter. Set
  `sql_dialect` in config for dialect-specific syntax. A file that fails to
  parse is kept as plain text.
- `CREATE TABLE` / `VIEW` become class-kind symbols with columns in the
  signature, and `CREATE FUNCTION` / `PROCEDURE` become functions.
- dbt `{{ ref('model') }}` and `{{ source(...) }}` become import edges, so model
  lineage, hotspots, co-change and ownership work on dbt projects. Outside dbt,
  `.sql` files get symbols and pages but no import edges.
- In workspace mode, tables defined by DDL, migrations or ORM models pair with
  the SQL in app code that reads them. See [WORKSPACES.md](../scale/WORKSPACES.md).
- Stored routines get cyclomatic complexity, plus `sql_select_star`,
  `sql_update_delete_without_where` and `sql_cartesian_join`. These are
  uncalibrated, so they appear as findings and never move the defect score.

### Shell

`.sh` / `.bash` / `.zsh`: functions become symbols, `source` / `.` statements
become import edges (including the `$SCRIPT_DIR/x.sh` and `$(dirname "$0")/x.sh`
idioms), and calls to functions in the same or a sourced file resolve. Shell
gets function-level complexity and no dead-code flagging, because scripts are
invoked by name.

### Lightweight and config files

- Lightweight languages resolve imports against a declared module-name index.
- OpenAPI, Protobuf, GraphQL, Dockerfile, Makefile, YAML, JSON, TOML, Terraform
  and Markdown appear in the file tree and the wiki.
- A Markdown document gets a `documents` edge to each repository file it links
  to or names in backticks, when that reference resolves to exactly one file.
  See [GRAPH.md](GRAPH.md#edge-types).
- HTML contributes `<script src>` and `<link href>` edges, so `index.html`
  reaches `src/main.ts` in a Vite or webpack app.
- HTML and QML files are never flagged as dead code, since whether a page or a
  Qt component is reachable is decided at runtime.
- OpenAPI and Protobuf also feed workspace contracts, and Terraform feeds AWS
  Lambda handler edges.
- Godot resource files (`.tscn`, `.tres`, `.escn`, `project.godot`,
  `plugin.cfg`) carry no symbols but are read for the script paths they name.
- Salesforce flows and object and field metadata become symbols; Aura and
  Visualforce markup carries none. All of them link the Apex, components and
  objects they name.

## Code-health coverage

Health markers need a per-language walker map that is separate from parsing, so
a language can parse fully for the graph and still produce no health findings.
This table is why a language is Full and not Good.

| Language | Complexity / nesting | Class metrics | Assertion smells | Mock saturation | Assertion-free test | Extract Method | Performance risk |
|----------|:---:|:---:|:---:|:---:|:---:|:---:|:---:|
| Python | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| TypeScript / JavaScript | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| Svelte, Vue, Astro, ArkTS | ✅ | ✅ | ✅ | no | no | ✅ | ✅ |
| Java | ✅ | ✅ | ✅ | no | no | ✅ | ✅ |
| Go | ✅ | n/a | ✅ | no | no | ✅ | ✅ |
| Rust, C++, C# | ✅ | ✅ | ✅ | no | no | ✅ | ✅ |
| Scala | ✅ | ✅ | ✅ | no | no | ✅ | ✅ |
| Ruby | ✅ | ✅ | ✅ | no | no | no | ✅ |
| Kotlin | ✅ | ✅ | ✅ | no | no | no | ✅ |
| Dart | ✅ | ✅ | ✅ | no | no | no | ✅ |
| Object Pascal | ✅ | ✅ | ✅ | n/a | n/a | ✅ | ✅ |
| Razor | ✅ | n/a | n/a | n/a | n/a | no | ✅ |
| PHP | ✅ | ✅ | ✅ | no | no | ✅ | no |
| C | ✅ | no | no | no | no | ✅ | no |
| F#, Objective-C | ✅ | ✅ | no | no | no | no | no |
| Apex | ✅ | ✅ | ✅ | no | no | ✅ | ✅ |
| Shell | ✅ | n/a | n/a | n/a | n/a | n/a | n/a |
| Perl | ✅ | no | no | no | no | no | no |
| Tcl | ✅ | n/a | no | no | no | no | no |

✅ supported, "no" not available yet, n/a the language cannot carry that metric.

- Dart, F# and Objective-C report class size, method count and CCN (supporting
  detectors like God Class), but do not compute cohesion metrics (LCOM4).
- An unmapped language produces no findings, never guessed ones.
- Apex also gets four advisory markers: SOQL injection, a class with queries and
  no sharing keyword, hardcoded record Ids and `SeeAllData=true` tests.
- The two test-quality markers (mock saturation, assertion-free test) are
  advisory and never deduct from a score.

Why Go and Java are held back from the test-quality markers, and why Kotlin's
Extract Method waits on its grammar:
[architecture/language-support.md](../architecture/language-support.md#test-quality-markers-per-language).
Per-marker detail: [CODE_HEALTH.md](CODE_HEALTH.md).

## Runtime evidence

Coverage reports and profiles add measured runtime to the static graph.
`repowise evidence setup` prints, per build unit, the test command that writes
coverage and the commands that profile it. `coverage add` and `evidence add`
read what they write. A coverage report in lcov, Cobertura, JaCoCo, Clover or
Go cover profile format is read for any language, from any tool. A profile
joins to code only for Python, Go, JavaScript, Java, Kotlin, Rust, Object
Pascal, C# and C/C++ frames.

| Language | Coverage command from setup | Profiles and benchmarks read |
|----------|-----------------------------|------------------------------|
| Python | pytest with pytest-cov | Speedscope (pyinstrument, py-spy), collapsed stacks (py-spy), pytest-benchmark JSON |
| JavaScript | Jest, Vitest or Bun; c8 around other runners | Speedscope |
| TypeScript | Jest, Vitest or Bun; c8 around other runners | V8 `.cpuprofile` from Bun or Node 22.18+ running the `.ts` itself (`perf profile -- bun <script>.ts`); compiled output through its source maps |
| Go | `go test -coverprofile` | pprof (`go test -cpuprofile`) |
| Java / Kotlin | Maven or Gradle with JaCoCo | JDK Flight Recorder (`jfr print` text), async-profiler collapsed stacks |
| Rust | `cargo llvm-cov` | pprof (pprof-rs) |
| C# | `dotnet test` with coverlet | Speedscope from `dotnet-trace` (`perf profile -- dotnet <app>.dll`, or attached to a server by the line `evidence setup` prints) |
| Ruby | RSpec, Rails or Rake tests with SimpleCov | no |
| PHP | PHPUnit or Pest | no |
| Apex | none; the Salesforce CLI test-run JSON is read | no |
| Object Pascal | DelphiCodeCoverage on a built test program; the report is read | pprof with source lines (Free Pascal built with `-gw3`) |
| C / C++ | none | pprof with source lines (gperftools `CPUPROFILE` or `perf_to_profile`, binary built with `-g`. `perf profile -- ./build/app ...` runs gperftools for a Linux binary the checkout built), and collapsed stacks by name (`perf script \| stackcollapse-perf.pl`, VTune or Visual Studio CSV through FlameGraph's collapse scripts) |
| Every other language | none | no |

Formats, the join rules and the workload classes:
[architecture/runtime-evidence.md](../architecture/runtime-evidence.md) and
[TEST_INTELLIGENCE.md](TEST_INTELLIGENCE.md#supported-formats).

## Accuracy and limits

Precision and recall differ by language, because resolution depends on what the
grammar and the type system expose. Measured figures per language, with corpus
and method, are in [BENCHMARKS.md](../BENCHMARKS.md#accuracy-by-language).

### Every call edge says how it was resolved

Every call edge says how it was found and how far to trust it. You can filter by
confidence:

| Confidence | How the call was resolved |
|:---:|---|
| 0.93 to 1.0 | In the calling file or class, or by the types of the values involved. Treat as fact |
| 0.85 to 0.90 | Through an import, a package, an inherited method or a build target. Safe to act on |
| 0.75 | A class and method name match somewhere in the repository. Verify first |
| 0.50 | The name is unique in the repository. **A guess, and labelled as one** |

The MCP tools and the web UI show which strategy produced an edge, so an agent
can tell a fact from an inference. All of them are listed in
[resolution origins](../architecture/language-support.md#resolution-origins), and
[GRAPH.md](GRAPH.md#reading-the-results) shows how to read them.

### Known gaps

- **Templates** (Django/Jinja, Go templates, ERB, Handlebars, Blade, Thymeleaf):
  no import edges. Dead code still counts a name one of them writes as a
  possible use ([DEAD_CODE.md](DEAD_CODE.md#safe_to_delete)).
- **Svelte, Vue:** `{#each}` and `v-for` are not resolved, and unused exports are
  not reported.
- **Razor:** no import edges.
- **Scala, F#:** import resolution is partial.
- **Elixir:** module references come from `alias`, `import`, `require` and `use`
  only, so Phoenix, OTP and Oban wiring gives no edge.
- **PHP:** `include` and `require` resolve only an unparenthesized literal path,
  so a legacy include-based app has fewer edges than a PSR-4 one.
- **COBOL:** dynamic `CALL` targets produce no edges.
- **Perl:** method calls are typed only from `$self`, package names and
  constructor assignments.
- **Tcl:** `namespace import` and commands built at run time give no edge.
- **C:** no performance risk support.
- **Salesforce:** references are followed when the name is literal.

In a language with partial import support, and in PHP, Ruby and Swift, dead code
never gives an unreachable file more than `0.50`
([confidence](DEAD_CODE.md#confidence)).

The full list per language, with the mechanics behind each gap, is in
[architecture/language-support.md](../architecture/language-support.md#known-gaps-per-language).

## Roadmap

| Language | Next |
|----------|------|
| Vue, Svelte | Template binding forms (`v-for`, `{#each}`) |
| Kotlin | Extract Method, which needs a grammar that labels control flow |
| Ruby | Extract Method (dataflow dialect) |
| GDScript | Health markers (complexity, performance, dataflow) |
| COBOL | Dialect coverage, health markers beyond complexity |
| VB.NET, Elixir | Health markers |
| F#, Objective-C, Perl, Tcl | Health markers beyond complexity |
| SQL / dbt | Column-level blast radius |
| Shell | Shebang detection for extensionless executables |

## Requesting or adding a language

To ask for a language, open an issue on
[GitHub](https://github.com/repowise-dev/repowise/issues) with a public repo
that uses it. To add one yourself, the contributor recipe (a `LanguageSpec`, a
tag, a tree-sitter query, a config entry and the grammar dependency) is in
[architecture/language-support.md](../architecture/language-support.md#adding-a-new-language),
and the general contribution flow is in
[CONTRIBUTING.md](../../.github/CONTRIBUTING.md). A new language starts on the
Good or Partial rung. Health markers come from separate registries described in
the same architecture page.

## See also

- [INTELLIGENCE_LAYERS.md](INTELLIGENCE_LAYERS.md): every layer at a glance
- [GRAPH.md](GRAPH.md): edge vocabulary, receiver typing, execution flows
- [architecture/language-support.md](../architecture/language-support.md): pipeline internals and per-language mechanics
- [CODE_HEALTH.md](CODE_HEALTH.md): health markers
- [BENCHMARKS.md](../BENCHMARKS.md#accuracy-by-language): measured accuracy per language
- [WORKSPACES.md](../scale/WORKSPACES.md): cross-repo contracts
