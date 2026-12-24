# Language Support

Use this page to see what Repowise gives you for each language in your
repository. **31 languages parsed to a full AST, 45 on the five-rung support ladder, and
framework-aware edges where an ecosystem handler exists.** Every language lands
on one rung, and the rung tells you which parts of the pipeline produce real
output for it. Files in any other language still appear in the wiki and are
tracked through git history. No LLM key is needed for any of this: parsing,
resolution and health markers are all static.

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
[WORKSPACES.md](../scale/WORKSPACES.md#api-contract-extraction).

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
falls through into, at low confidence and never deletion-ready. Apex dead-code
findings are review-only, since the platform also reaches classes by name.
Apex methods are judged too: a method is reported when no live Apex file,
markup, flow, metadata record or project config names it.

The COBOL, Apex, Perl, Tcl, SOQL and SOSL grammars come from the
`repowise-grammars` wheel that installs with repowise, so nothing downloads at
runtime. Apex reads queries passed as string literals (`Database.query`,
`Search.query`) with the SOQL and SOSL grammars. Wheels cover Linux (x86_64 and
aarch64, glibc), macOS 15 or newer (x86_64 and arm64) and Windows
(x86_64 and arm64). On any other platform the grammars download on first use.
To use them there offline, run `repowise grammars fetch <dir>` on a machine
with network access, copy `<dir>` across and set `REPOWISE_GRAMMAR_DIR` to it.
`repowise offline bundle <dir>` stages them together with the embedding model
and the web UI. With `REPOWISE_OFFLINE` set, a grammar that is neither in the
wheel nor staged is never downloaded, and the run reports it with the fix.
`repowise doctor` reports where each grammar loads from.

COBOL support reads fixed and free source formats, copybooks (including DB2
DCLGEN members), literal `CALL`, `PERFORM` and CICS `LINK`/`XCTL` targets, JCL
job steps, BMS mapsets and CICS CSD definitions as entry points. Health measures
each paragraph and section as a function, and the advisory
`cobol_unstructured_flow` marker lists paragraphs with `ALTER` or non-structured
`GO TO`. A complex paragraph can get an Extract Paragraph plan, a span moved
into a new paragraph and `PERFORM`ed, which is then its first step in Fix
first. Details:
[architecture/language-support.md](../architecture/language-support.md#cobol).

## Extensions and imports

Each Full and Good language claims its usual file extensions (C++ also claims
headers such as `.hpp`, `.inl` and `.tpp`) and resolves imports through its own
build files: tsconfig and Vite path aliases and workspaces, Maven and Gradle reactors,
`go.mod`, `Cargo.toml`, `compile_commands.json`, `.csproj` / `.sln`, PSR-4,
`pubspec.yaml`, `project.godot` and so on. The table per language is in
[architecture/language-support.md](../architecture/language-support.md#extensions-and-import-resolution).

Each build unit also records the runtime and framework versions its build
files declare, with file and line: the Java level from Maven and Gradle, Spring
Boot and Spring Framework versions, .NET target frameworks (legacy
`TargetFrameworkVersion` included) and the `global.json` SDK pin,
`requires-python` and `engines.node`. Legacy .NET projects also get their
`packages.config` packages. Details are in
[architecture/build-units.md](../architecture/build-units.md#declared-versions).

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

Two bridges cross languages. A C# P/Invoke method (`[DllImport]`,
`[LibraryImport]`) binds to the C or C++ function it names, and a Java `native`
or Kotlin `external` method binds to its JNI `Java_*` export, so a native
function a managed caller reaches has callers and is not reported as dead.
Details in
[GRAPH.md](GRAPH.md#calls-across-a-native-boundary).

## Calls nothing decided

A call that may run code of the repository, where the resolver could not say
which, is kept with its name, calling function, first line and reason. The
`open_calls` table holds these calls packed per file, for every language with
calls. A code file without a record was not read, which is not the same as
having no such call.

## References into packages

References from repo code into packages and the standard library are kept in
the `external_call_sites` table, beside the graph, so no graph node, edge or
metric depends on them. Each row has a file, line, enclosing symbol, the package
it reaches, and a `kind`. The enclosing symbol is one the source declares, not a
member a generator makes, except for a construction; a name in a Java type's
header (annotations, `extends`, `implements`) is held by the type.

| Language | Recorded | Bound by |
|----------|----------|----------|
| Python | Calls (`requests.get(...)`, `from x import y; y()`) and calls on a value of a library's type (`self.client = httpx.Client()`, then `self.client.get(...)`) | The caller file's import, or the type of the value |
| JavaScript / TypeScript | Calls through `import` and `require`, and calls on a value of a library's type (`const api = axios.create()`, then `api.get(...)`; `private http: AxiosInstance`) | The caller file's import, or the type of the value |
| Java | Imports, types named in declarations, casts, `catch` and `throws`, annotations, superclasses and interfaces, constructions (`new X()`), static calls (`X.m()`, statically imported names) and calls on a variable whose declared type binds | A single-type import, `java.lang`, the one on-demand import that can supply the name, or a fully qualified name. The `binding` column says which. A repo type of the same simple name in scope (member, file, package or wildcard import) wins, and the row is dropped |
| C# | `using` directives, types named in declarations, casts, patterns, `typeof` and `catch`, attributes, base types, constructions (`new X()`), static calls, static members read (`HttpContext.Current`, `HttpStatusCode.OK`, as `type` rows) and instance calls on a variable whose declared type binds | The one imported namespace that holds the name, an alias, `using static` or a fully qualified name. Imports count `global using`, `<Using>` items and the SDK's implicit usings. A repo type in scope (nested, inherited, in an enclosing namespace or an imported one) wins, and the row is dropped |

A Python or JavaScript call on a value carries the type's full name
(`httpx.Client`, `axios.AxiosInstance`) and the method called. The `binding`
column says how the type is known: `declared` for the value, `constructed` by
calling the class, `returned` by a factory of the library, or `inherited` by a
repo class from the library's. The value may come from another file of the repo.
A value whose type is not certain gives no row, and neither does such a call in
a test file.

Java rows carry the fully qualified type (`java.lang.Thread`,
`javax.servlet.http.HttpServletRequest`) and the member called (`stop`,
`<init>` for a constructor). JDK, Jakarta, Spring and every other non-repo
package are recorded. JDK types (`java.*`, `javax.*`, `jdk.*`) still get no graph
node. A type the build generates from the repo's own sources is recorded under
the package it is imported from, since no indexed file declares it. Kotlin files
are not read for these references.

Only `new`, `static_call` and `call` rows run a package's code. `import`, `type`,
`annotation` and `extends` rows name it, so a reader that counts calls filters on
`kind`.

A C# `using` names a namespace, so a packaged catalog says which types each
namespace holds. It covers .NET Framework 4.8, .NET Standard 2.0 and 2.1, .NET,
ASP.NET Core and Windows desktop 6 to 11, EF Core 6 to 11 and EF 6, read from
Microsoft's MIT-licensed reference packages, which the header of
`ingestion/resolvers/dotnet/_data/types.json.gz` lists with their versions.

- A generic type is written with its arity, as the CLR spells it
  (`System.Collections.Generic.List`1`), since `Task` and `Task<T>` are two
  types. An attribute keeps its full name (`[Authorize]` is
  `AuthorizeAttribute`), and a nested type its outer one
  (`System.Environment.SpecialFolder`).
- `package` is the type's namespace. `external_node` is the node of the `using`
  that brought it in (`external:nuget:Microsoft.EntityFrameworkCore` when a
  `<PackageReference>` matches), empty where no `using` did.
- An instance call is recorded only when the type or a base below
  `System.Object` declares a method of that name taking that many arguments, so
  an extension method (`list.Where(...)`) is not shown as the type's own. One
  with the same name and argument count as a method of the type is.
- A variable with no type written (`var x = Get()`, `x => ...`) has no
  instance-call rows. `var x = new X()` is typed.
- A name two imported namespaces hold, and a name from a package outside the
  catalog, gets no row. A package type binds through an alias, `using static` or
  its full name, and its instance calls are not recorded. ASP.NET MVC 5 and Web
  API 2 are such packages.
- Receivers typed `Task`, `Type`, `Uri`, `Guid`, `DateTime`, `Stream` and a few
  other framework types have no instance-call rows, nor do C# keyword types
  (`string.Join`), `new()` with no type name, field paths (`this.x.M()`) and
  calls through `global::`.
- Razor and Blazor files (`.cshtml`, `.razor`), VB.NET and F# are not read.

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

Every `calls` edge repowise emits carries a **resolution origin** from a closed
vocabulary, and every origin has exactly one confidence:

| Origin | Confidence | What it means |
|--------|:---:|---|
| `pascal_property_accessor` | 1.0 | Pascal: a property's `read` or `write` clause names this member |
| `same_file` | 0.95 | Defined in the calling file. A certainty |
| `self_scope` | 0.95 | `self` / `this`, a method on the caller's own class |
| `enclosing_class` | 0.95 | A bare call bound to the caller's own class |
| `receiver_same_file` | 0.93 | The receiver names a class in the calling file |
| `receiver_typed_same_file` | 0.93 | The receiver's declared type is a class in this file |
| `receiver_field_same_file` | 0.93 | The receiver is a field whose type is a class in this file |
| `scoped_name` | 0.93 | C/C++ `Qualifier::name()`: the call names its class directly, and that class declares the method |
| `receiver_extension_same_file` | 0.93 | Dart, Pascal: an extension in this file extends the receiver's type |
| `receiver_chain_same_file` | 0.93 | Every hop of a chained field receiver resolves within this file |
| `return_type_same_file` | 0.93 | The inner call's declared return type is a class in this file |
| `type_engine` | 0.93 | C# and Rust: the types of the receiver and the arguments leave this one member. Where they leave several there is no edge. A Rust module with a file per build gets one in each. Python, TypeScript and JavaScript: the value called on has a known type, or one of a few, and this is the function its class, object or module holds under that name. PHP: the same, from written types and PHPDoc. GDScript: the same, for a script and what it extends. Kotlin: the receiver, the lambdas around the call and the arguments leave this one function |
| `same_package` | 0.90 | The target is in a sibling file that needs no import (Go, JVM) |
| `import_scoped` | 0.90 | The name was imported from the file that defines it |
| `receiver_same_package` | 0.90 | The receiver is a class in the same package (JVM) |
| `receiver_typed_same_package` | 0.90 | The receiver's declared type is a class in the same package |
| `receiver_field_same_package` | 0.90 | The receiver is a field whose type is a class in the same package |
| `return_type_same_package` | 0.90 | The inner call's declared return type is a class in the same package |
| `self_inherited` | 0.90 | `self` / `this` names a method declared by exactly one ancestor |
| `enclosing_inherited` | 0.90 | A bare call names a method declared by exactly one ancestor |
| `package_alias` | 0.88 | Go `pkg.Func`: the call is qualified by a package the repo declares, resolved across the whole package |
| `module_alias` | 0.88 | The receiver is an imported module |
| `crate_root` | 0.88 | The reference is scoped to its Rust crate |
| `receiver_import` | 0.88 | The receiver's class was found in an imported file |
| `receiver_typed_import` | 0.88 | The receiver's type was read off its declaration, then found in an imported file |
| `receiver_field_import` | 0.88 | The receiver is a field whose type was found in an imported file |
| `receiver_extension_import` | 0.88 | Dart, Pascal: an extension in an imported file extends the receiver's type |
| `receiver_chain_import` | 0.88 | A chained field receiver resolves through an imported type at its weakest hop |
| `return_type_import` | 0.88 | The inner call's declared return type was found in an imported file |
| `import_merged` | 0.85 | The name is in one of the imported files, but the file is unattributed |
| `same_target` | 0.85 | C/C++: the target is a sibling translation unit in the same build target |
| `receiver_global` | 0.75 | The `(class, method)` pair exists *somewhere* in the repo |
| `receiver_typed_global` | 0.75 | The inferred type and method pair exists somewhere in the repo |
| `receiver_field_global` | 0.75 | The field's type and method pair exists somewhere in the repo |
| `receiver_extension_global` | 0.75 | Dart, Pascal: one extension in the repo extends this type with this name |
| `return_type_global` | 0.75 | The returned type and method pair exists somewhere in the repo |
| `global_unique` | 0.50 | The name is unique repo-wide. **A guess, and labelled as one** |

That is the complete vocabulary of 37. You can filter a graph by confidence, and
both the MCP tools and the web UI surface which origin produced an edge, so an
agent reading an execution flow can tell a fact from an inference. How an
agent should read each confidence band, receiver typing, execution-flow
terminations and the edge types are in [GRAPH.md](GRAPH.md#reading-the-results).

### Known gaps

- Template dialects (Django/Jinja, Go templates, ERB, Handlebars, Blade,
  Thymeleaf) yield no import edges. Dead code still counts a name one of them
  writes as a possible use ([DEAD_CODE.md](DEAD_CODE.md#safe_to_delete)).
- Svelte and Vue binding forms (`{#each}`, `v-for`) are not resolved, and the
  unused-export pass is off for both.
- Razor has no import edges.
- Scala import resolution is partial, and the F# import resolver has known
  gaps.
- Elixir reads module references from `alias`, `import`, `require` and `use`
  only. Phoenix routes, endpoint `plug`s, supervisor children, Oban workers, mix
  tasks and bare module values give no edge or entry point.
- PHP `include` / `require` resolves only an unparenthesized literal path.
  `require_once(...)` and computed paths (`__DIR__ . '/x.php'`) give no edge, so
  a legacy include-based app has fewer edges than a PSR-4 one.
- Dead code caps an unreachable file at `0.50`, whatever its git age, in
  every language without full import support (Scala, Elixir, F#, Perl, Tcl,
  Objective-C, Apex, Luau, Razor, and the Lightweight and Structural rungs) and
  in PHP, Ruby and Swift, where computed includes, autoloaded constants and
  same-module types reach a file with no edge. See
  [DEAD_CODE.md](DEAD_CODE.md#confidence).
- COBOL dynamic `CALL` targets produce no edges.
- Perl method calls are typed only from `$self`-style invocants, package names
  and constructor assignments, `use Foo;` is read as importing all of Foo's
  subs, and a `:isa(Parent)` attribute is not read as inheritance.
- Tcl resolves commands through `namespace eval` and qualified names, and
  follows literal `source` paths and `package require`. `namespace import` and
  commands built at run time give no edge. A `.test` file counts as Tcl only
  when it loads tcltest.
- C has no performance risk support.
- Salesforce references are followed when the name is literal: runtime-built
  names and objects with no metadata file in the repository get no edge.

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
