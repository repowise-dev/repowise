# Dead-code analysis internals

Contributor reference for the dead-code layer. For what users see and how to
read findings, start with [layers/DEAD_CODE.md](../layers/DEAD_CODE.md). The
algorithm walkthrough in [deep-dives.md](deep-dives.md#1-dead-code-detection)
covers the graph basics; this page records the rules that shape confidence.

All code lives in `packages/core/src/repowise/core/analysis/dead_code/` unless
a path says otherwise.

## Module map

| Module | Role |
|--------|------|
| `analyzer.py` | `DeadCodeAnalyzer`: the four detectors, confidence scoring, caps, rescues. |
| `constants.py` | Never-flag globs, framework decorator lists, dynamic-dispatch name patterns, non-package directories, language sets. |
| `risk_factors.py` | Path risk tokens, `SAFE_CONFIDENCE_THRESHOLD` (0.7), `LIST_FLOOR` (0.5, the default list), `WEAK_DOUBT_CONFIDENCE` (0.6, the cap of a weak doubt), `RISK_CAP_CONFIDENCE` (0.4, the stored floor and the cap of a real doubt). |
| `deletion_gate.py` | The one `safe_to_delete` rule: `apply_deletion_gate` at analysis time, `deletion_verdict` and `is_safe` for a finding in any shape, with the reasons it is for review. |
| `serving.py` | Read side shared by MCP, REST and workspace merges: `TIER_FLOORS`, filtering, tiering, cross-repo adjustment. |
| `ran_veto.py` | Code stored runtime evidence saw run: confidence `* 0.3`, no `safe_to_delete`, one evidence line. Applied to stored rows by `crud/analysis/dead_code_ran.py`. |
| `file_reachability.py` | The single "can anything reach this file?" answer. |
| `template_scripts.py` | Browser scripts kept with server templates (themes), capped at `0.40`. |
| `text_loads.py` | Files a page, markup or AsciiDoc page loads by path, dropped. What each text writes is read by `ingestion/languages/text_loads.py`. |
| `computed_requires.py` | Files a script loads by a path it computes, dropped through `text_loads.py`. |
| `entry_shape.py` | Files shaped like programs (shebang, Python main guard, C# `Main`). |
| `dynamic_markers.py` | Source-text runtime-loader markers per file extension, plus `dynamic_*` graph edges. |
| `mentions.py` | Which files write a name, exactly or in any casing, or name a path, answered for the whole run by one walk over the indexed texts. |
| `name_occurrences.py` | What such a mention means for a finding: dropped, capped or left. |
| `published_api.py` | Published packages: public symbols held at `0.30`. Published applications: listed, for review. |
| `c_name_uses.py`, `cpp_reachability.py` | C/C++ name uses outside declarations; directory-granular reachability. |
| `contract_methods.py` | COM and runtime contract method names (`QueryInterface`, `AddRef`, `Release`, `IFACEMETHODIMP` / `STDMETHODIMP` implementations). |
| `godot_scripts.py` | Functions the engine calls on a script that is run (`SceneTree`, `EditorScript`), and Godot projects that load a computed path. |
| `csharp_reachability.py` | Name-granular reachability for C# (namespaces, not files). |
| `method_rules.py`, `csharp_methods.py`, `java_methods.py` | What the unused-method pass asks about one language, and the answers for C# and Java. |
| `method_families.py`, `csharp_members.py`, `java_members.py` | The types of a language and the methods that stand in for each other. |
| `method_mentions.py` | The places that write a method's name and no call explains. |
| `go_reachability.py`, `go_name_uses.py` | Package-granular reachability and package-qualified name uses for Go. |
| `jvm_reachability.py`, `jvm_name_scope.py` | Package-granular reachability and bare-name scope for Java, Kotlin and Scala. |
| `kotlin_multiplatform.py` | `expect` / `actual` pairs. |
| `module_strings.py` | Python modules named by dotted-path strings (entry-point tables, Celery, Django settings). |
| `jsx_prop_guards.py` | JSX components rendered only behind a prop that is never supplied. |

Related: `analysis/finding_registry.py` decides which finding kinds a default
surface shows (`unused_internal` is `hidden`). Storage and triage live in
`persistence/crud/analysis/dead_code.py`. The analyzer runs from
`pipeline/phases/analysis.py` (init), `pipeline/incremental/analysis.py` (update), and
the CLI's live path in `cli/commands/dead_code_cmd.py`.

## Flow

1. `analyze(config)` runs the enabled detectors in order: unreachable files,
   unused exports, unused internals, zombie packages. Config keys:
   `detect_*` toggles, `min_confidence`, `dynamic_patterns`, `whitelist`
   (path-exact; no user config feeds it today).
2. Post-passes cap or drop findings (C# scope names, C/C++ name uses, the
   name-occurrence search, unindexed-file names, published API).
3. Findings below `min_confidence` are dropped and counted in
   `hidden_below_threshold`. Init and update store at the `0.4` floor.
4. Persistence replaces `open` rows only. Rows a user marked `acknowledged`,
   `resolved` or `false_positive` survive, and a new finding matching one by
   (file, kind, symbol) is not re-inserted. They also outlive their file: see
   [absent files](code-health.md#rows-of-a-file-outside-the-index).
5. Read time: `is_safe` re-checks the columns. It only ever
   downgrades a stored flag, so rows written under older rules stay honest.

## Unreachable files

Candidate: file-node in-degree 0 after entry points, never-flag paths and the
rescues in `file_reachability.py`. `co_changes` and `documents` edges do not
count, so a file only a README links to is still a candidate. A candidate
starts at `0.60` (`WEAK_DOUBT_CONFIDENCE`), the most a whole file can have. The
dates of its commits are facts on the finding and never move it.

What speaks against a finding of any kind is a `Doubt`, raised with
`finding.doubt(Doubt.X, "evidence line")` (`models.py`). `DOUBT_CONFIDENCE` in
`risk_factors.py` holds the ceiling of each one: the lowest doubt sets the
confidence, whatever the order, and any doubt clears `safe_to_delete`.

Caps to `0.40`, which takes a file off the default list:

| Doubt | Raised when |
|-------|-------------|
| `NAMED_BY_PATH` | another file, prose too, writes its path, a relative path that resolves to it, or its file name when no other file has that name |
| `FILE_NAMED` | another file that is not prose writes its stem or its top-level module name, in any casing (`UserAvatar`, `user_avatar`, `user-avatar`), or its stem cannot be searched for (under three characters, not ASCII, a space). Prose is markdown and AsciiDoc, not MDX (`constants.is_prose`) |
| `TYPE_NAMED` | another file writes the name of a type it declares |
| `FOLDER_UNREACHED` | it is one of two or more files of its language in its folder and none is reached. A file that is only never judged (`__init__.py`, a `.d.ts`, a tool config) counts as reached only when something imports it or it is an entry point. Not Go, where the folder is one package |
| `UNCOMPILED` | its language needs a build (C#, Java, Kotlin, Scala, Go, Rust, Dart) and the unit it lies in is of another ecosystem, so that unit may read it as data (`finding_helpers.doubt_uncompiled`; every kind of finding in the file) |
| `UNKNOWN_MARK` | something in it carries an attribute, annotation or decorator not known to be inert ([unknown marks](#rule-lists-the-user-page-summarises)) |
| `WEAK_LANGUAGE` | its language is in `_WEAK_RESOLVER_LANGUAGES`: every tag whose `import_support` is not `full`, plus PHP, Ruby and Swift |
| `ENTRY_SHAPE` | its shape is that of a file loaded by path (`entry_shape.py`) |

Weak doubts, which leave it at `0.60` with a line that says so: a
dynamic-import marker in the same directory, a path risk factor, a
namespace-import language (C#).

Cython files (`.pyx`, `.pxd`, `.pxi`) are not indexed, but every search for a
name or a path reads them like indexed code. A Python file they import or a header
they declare from is in doubt, and a C name they write outside its header is used.

A C/C++ source no build file lists has `0.30`. `unreachable_file` is in
`REVIEW_ONLY_REASONS`, so `safe_to_delete` is always false. `lines` is the
physical line count, or unknown when the source was not read.

### Path risk tokens (`risk_factors.py`)

Filename split on `. _ -`; directory segments matched whole.

| Factor | Filename tokens | Directory segments |
|--------|-----------------|--------------------|
| `config` | `config`, `configs`, `configuration`, `conf`, `settings`, `setting`, `setup` | `config`, `configs`, `settings` |
| `environment` | `env`, `environment`, `environ`, `dotenv` | `env`, `environments` |
| `bootstrap` | `bootstrap`, `startup`, `entrypoint` | `bootstrap` |
| `database` | `database`, `db`, `schema`, `seed`, `seeds`, `migration`, `migrations`, `datastore`, `sqlite` | `database`, `db`, `migrations` |
| `script` | none | `scripts`, `bin`, `tasks` |
| `asset` | `sw`, and the pair `service` + `worker` | `public`, `static`, `_static`, `www`, `wwwroot`, `webcontent`, `staticresources` |

A `.js` or `.mjs` file under `src/main/resources/` or `src/main/webapp/` (or a
Kotlin Multiplatform `src/<target>Main/resources/`) is an `asset` too: the
build copies it into the jar or war as it is.

Excluded on purpose: broad names (`app`, `main`, `index`, `core`, `base`,
`util`) would cap ordinary modules, and `assets` is the bundled-source
convention in Vite, Vue and Angular.

## Unused exports

Candidate: a public, top-level symbol (methods, fields, properties and enum
members are skipped) with no `imports` edge naming it (or `*`, or a TypeScript
`export { local as alias }`), and no inbound edge in
`REACHABILITY_USE_EDGE_TYPES` (`ingestion/models.py`). A default export is used
too when a Vue, Svelte or Astro file imports it under another name, as such a
file leaves no reference to the symbol.

Treated as used without an edge (`_used_without_an_edge`): framework
decorators and their suffixes (`_FRAMEWORK_DECORATORS`,
`_FRAMEWORK_DECORATOR_SUFFIXES`), `@SuppressWarnings("unused")`, names matching
`_DEFAULT_DYNAMIC_PATTERNS` (`*Plugin`, `*Handler`, `*Adapter`, `*Middleware`,
`*Mixin`, `*Command`, `register_*`, `on_*`, `*_view`, `*_endpoint`,
`*_route`, `*_callback`, `*_signal`, `*_task`), framework inner classes
(Python `Meta` and `Config`, and Graphene's `Arguments` in a file that imports
`graphene`), same-file TS/JS type uses, and Python and Swift local references.

Confidence before the caps (`_doubt_unused_export`):

- `0.30` if deprecated (name suffix `_DEPRECATED` / `_LEGACY` / `_COMPAT`, or a
  deprecation annotation in any supported form).
- `1.00` when an importer of the file names specific symbols, so absence is
  evidence.
- `0.60` (`Doubt.UNPROVEN_ABSENCE`) otherwise: no importer names symbols (a
  C `#include`, a C# `using`, no importer), C, C++ and Objective-C symbols, C#
  extension-method classes.

Caps to `0.40`: a language in `_WEAK_RESOLVER_LANGUAGES`, an unknown mark on
the symbol or a member of it, a file that is itself unreachable and in doubt by
its path, folder or marks (`FILE_IN_DOUBT`), an interface in a file with no
`implements` edges, a contract method, a C or C++ name a macro may build
(`api_##name`, or `G_DEFINE_TYPE (Foo, foo, ...)` for `foo_init`), the name
written elsewhere in the repository (`name_occurrences.py`, including
non-code files; also applied when the search could not run), and the name
appearing in a source file that was skipped during indexing. Caps to `0.60`: a
path risk factor, a dynamic marker in the directory, marks that could not be
read, a name only its own file writes again, in a comment or an export list
(`export { X }`, `module.exports = { X }`, `__all__`; `PUBLISHED_BESIDE`), but not
under another name (`export { X as Y }`), nor in braces on a line of a `.js`, `.jsx`
or `.tsx` file whose comment may be JSX text (`<a>http://{X}</a>`).
Safe to delete only at `>= 0.7` with no risk factor.

### Language rescues

- **C, C++, Objective-C** (`c_name_uses.py`): a finding is dropped when any
  name its declaration introduces is written outside a declaration, in code or
  in `.def`, `.asm` or `.s` files. Typedefs contribute tag and aliases, enums
  their enumerators. Comments and prose strings do not count. COM methods
  declared with `IFACEMETHODIMP` / `STDMETHODIMP` are never reported.
- **Java, Kotlin, Scala** (`jvm_name_scope.py`): a name written in another
  file in scope, or further down its own file, is a use. Classes named by a
  `build.gradle(.kts)` (`classname`, `implementationClass`, `mainClass`) are
  live.
- **C#** (`csharp_reachability.py`): a type named in another file of a
  project that can see it is a use. A concrete class is live when it inherits
  from a type the source scans for (`csharp_scans.py`): the argument of
  `GetExports<T>`, `AssignableTo<T>`, `AsClosedTypesOf(typeof(T))` or of the
  repository's own type finder (a method that enumerates types and tests each
  against a type it was handed, or passes its type parameter to one), the types
  a loop hands such a call by variable, the `T`
  of `typeof(T).IsAssignableFrom` or `IsSubclassOf(typeof(T))` over a set of
  types, an interface or base such a loop compares with `== typeof(T)`
  (`GetGenericTypeDefinition()`, `BaseType`, or a type of `GetInterfaces()`)
  or hands to a call on its variable (`type.HasInterface(typeof(T))`), the contract an instance
  created from a computed type is cast to (`(IPlugin)Activator.CreateInstance(t)`), unless
  the type was built from one the code spells out (`t = typeof(Converter<>).MakeGenericType(a)`),
  the bases a library registration in
  `framework_edges/dotnet_discovery.py` loads (FluentValidation,
  FluentMigrator, AutoMapper, MediatR, EF Core, MassTransit, ABP modules and others), and
  tag helpers under a wildcard `@addTagHelper`. So is a class whose name ends
  as an assembly registration asks (`t.Name.EndsWith("Repository")`). When a container
  registers an assembly's classes under the interfaces they implement
  (`RegisterMany(assemblies)`, `AsImplementedInterfaces()`), a class implementing
  an interface of the repository is live when some code uses that interface
  beyond declaring it and listing it as a base (a constructor parameter, a
  field, a `Resolve<IFoo>()`). A view
  names `CategoryMenuViewComponent`, or a class `CategoryMenu` deriving
  `ViewComponent`, as `"CategoryMenu"` or `<vc:category-menu>`, and code names
  the first by a string literal
  (`"CategoryMenu"`), from any project, since MVC finds a view component by
  name, in any case, in every loaded module, and XAML names `TextExtension` as `{local:Text}`. A test of one type in hand
  loads nothing, so it keeps no class alive. Finders are matched by method
  name, so an unrelated method of the same name also counts. MEF `[Export]`
  ABP `[ExposeServices]` or `[Dependency]`, and source-generated DI
  `[RegisterSingleton<IFoo, Foo>]`, `[RegisterScoped]` or `[RegisterTransient]`
  classes are live. A type finder that creates only classes with a
  parameterless constructor still counts every class reaching its type. A type
  carrying an attribute that a loop over types reads
  (`GetCustomAttribute<FooAttribute>()`, `IsDefined(typeof(FooAttribute))`), or
  one deriving it, is live, and so are its subclasses. So is a class with PowerShell's
  module hooks (`IModuleAssemblyInitializer`, `IModuleAssemblyCleanup`). A file a .NET reference assembly (`ref/*.cs`) lists is
  never reported, and packaged projects are held at `0.30` by
  `published_api.py`.
- **C# classes a tool or host loads** (`framework_edges/dotnet_roots.py`): a
  Roslyn `[DiagnosticAnalyzer]`, `[Generator]`, code fix or refactoring, a
  class carrying an attribute the repository declares and its own generator looks up by name
  (`ForAttributeWithMetadataName("Ns.FooAttribute")`), an
  Apple `[Register]` class, an Android `[Activity]`, `[Application]`,
  `[Service]`, `[BroadcastReceiver]` or `[ContentProvider]` (in a file that
  imports the platform namespace), a PowerShell `[Cmdlet]`, an MSBuild
  task a project file's `<UsingTask TaskName>` names, a class a project
  property named for a type (`...TypeName`) names by its full name, and an EF
  Core migration or model snapshot (a `Migration` or `ModelSnapshot` subclass
  in a file that imports EF's namespace, which the migrator finds in its
  assembly), are never reported when every top-level type of their file is one
  of these.
- **Go**: package-qualified and same-package uses (`go_name_uses.py`).
- **Rust**: `unused_internal` is disabled; rustc's `dead_code` lint covers it.
  Proc-macro entry points are live.
- **Python**: a literal `__all__` raises listed names to `public`; it never
  rescues a finding on its own.

## Unused methods

`unused_method` (`passes/unused_methods.py`) judges the methods of one language in
production files the parser read whole. C# runs by default, Java only with
`detect_java_methods`. What differs by language is in its `MethodRules`. It runs after the other passes and changes none
of their findings. In order:

1. **Links.** A method's users are its inbound edges, plus every base member
   and override of the same name, and each overload with as many parameters
   (`method_families.py`). Too many links only hold methods back.
2. **Fixpoint.** Everything a live node keeps alive leaves the set, in turn.
3. **Graph holds** (`_is_held`): undecided calls (`ingestion/open_calls.py`),
   attributes, outside bases, published projects, runtime names. A held method
   counts as used, so the fixpoint runs again.
4. **Text holds** (`method_mentions.py`): each place that writes the name is
   matched to a declaration or a parsed call. A parsed call with neither an
   edge nor an open call leaves the repository. A place left over holds the
   method.

Confidence: `0.80` when the name is written once, `0.65` when every other place
is explained, `0.30` when the type is handed to a library or prose documents a
call. Always for review (`REVIEW_ONLY_REASONS`). The reason names the unused
methods that are its only users, and the members that compile only together with
it: an interface member and each implementation, a base member and each override.

A method is left out when something Repowise cannot see may run it:

- a call the resolver [could not decide](language-support.md#open-calls) that fits it
- an attribute whose reader may call it (a route, a test, a serializer hook),
  or a type marked for COM, a mapper or a tool host
- a base type or interface from outside the repository, for a non-private
  instance method, and any override of a method that is not in the repository
- its name in markup, in a string, in a config value, or handed over as a
  delegate
- a project that ships as a package, for a public or protected method
- a used overload with as many parameters, since the two are easy to confuse
- its object given to the script of a page (CefSharp, WebView2, the `WebBrowser`
  control), which calls each method by name
- a documentation page that embeds a region of its file (`snippet: name`)
- a Unity project or package, where the engine and the scenes call methods by name

A file outside the index is searched in its first 4 MB. A name written only after
that is not seen.

A method whose type is handed to a library, or a public one that the docs show
being called, is held at `0.30`, below the default floor. C# methods are never
`safe_to_delete`.

Graded on 96 findings in four public C# repositories the rule had not been tuned
on: 48 of 48 at `0.80` were unused, and 47 of 48 at `0.65`.

### Java

Java methods are a preview: `detect_java_methods` is off, `init` and `update`
never run it, and the CLI computes it live for `--include-java-methods`. The
links, the fixpoint and the text holds are the same. `java_methods.py` also holds:

- a method with any annotation but the ones known to call nobody, a CDI observer,
  a `native` method, and the members the JVM and the JDK interfaces call
- a type whose annotation has a reader (`@Entity`, `@RestController`, `@Mapper`...),
  a `@Named` bean, and a type an annotation names (`@Uses(Box.class)`)
- an accessor of a field in its file, or of a record component
- a name that is a whole value in a config, markup or template file, or that
  another JVM language writes, and a property an accessor stands for
  (`x.size` for `getSize()`)
- the open methods of a module the published-package rule names
  (`published_packages.py`), the same rule as for classes, and of an application that
  publishes its jar
- the one abstract method of an interface, which a lambda can implement
- the methods of a type whose class is written in a file that calls `getMethods()` or
  `getDeclaredMethods()`, and of the file's own types for a bare `getClass()`. An object
  of unknown type (`bean.getClass().getMethods()`) holds nothing
- the methods of an `MBean` or `MXBean` interface, and names a host looks for (`premain`,
  `provider`, `fromString`)

A public getter that no field backs stays listed at the lower confidence, with the
reason: a serializer may read it.

An unused interface or base method and its overrides are one finding, on the
topmost declaration, with each override's place in the evidence
(`JavaMembers.removable`). The whole family is held when the set is not certain:
an override answers two interfaces, a base class answers for a type below it, the
parameters do not match, or an anonymous, local or non-Java class is among the
implementers. The body of an enum constant overrides the enum's own method.

## Salesforce Apex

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
finding is safe to delete.

## Unused internals and zombie packages

`unused_internal`: private symbols with no `calls` edge and no cross-file
importer, base `0.65`, never safe to delete. Hidden on default surfaces by
`finding_registry.py` (precision on held-out repositories is below the
publishing bar). A COBOL paragraph is judged from the program's source text
instead of edges (`cobol_paragraphs.py`), at `0.30`.

`zombie_package`: a top-level directory with no inter-package import edges (`documents` edges do not count),
base `0.50`, never safe to delete. `_NEVER_PACKAGE_DIRS` skips non-package
directories (`.github`, `.vscode`, `.devcontainer`, `docs`, `examples`,
`scripts`, `assets`, `static`, `public`, `tests`, `benches`, `fuzz` and
similar), and directories holding only Dockerfiles, Makefiles and shell
scripts are run, not imported. A package is used, and never reported, when a
build unit outside it lists one of its units in `deps` (`build_units/`: Gradle
`project(':x')` at any configuration, Maven dependencies at any scope, Maven
plugins and what they load), when another Gradle build composes it in with
`includeBuild` or `buildSrc` (`BuildRoots.compositions`), when one of
its modules builds an application or a war (`published_packages.jvm_deployed_modules`)
or a .NET program (`dotnet_program_dirs`), or when a script, a CI file, a Dockerfile, a
`package.json` script or an MSBuild project outside it works in its folder (`cd web`,
`working-directory: web`, `--prefix web`, `COPY web ...`, `entered_folders.py`). Being a
member of an npm workspace is no use. A package the build publishes goes
through `published_api.py` like an unused export and is held at `0.30`.

Symbols marked `is_synthesized` (every provider in
`ingestion/extractors/synthetic_symbols/` except those in `_SOURCE_DECLARED`:
Lombok, MapStruct, AutoValue, Immutables, Java records, Kotlin and the C# MVVM
toolkit) are kept for call resolution and skipped by the unused-export and
unused-internal passes.

## Never flagged

`never_flag_path` and `_NEVER_FLAG_PATTERNS` in `constants.py` cover: entry
points (`__init__.py`, `__main__.py`, `conftest.py`, `manage.py`, `wsgi.py`,
`asgi.py`, `setup.py`, `main.go`), build files (Gradle and its `buildSrc/`, Maven, CMake,
Makefiles, Meson, Bazel, MSBuild, `build.rs`, bundler configs), shell scripts,
files a CI workflow, task file, manifest, script or Razor view names by path, framework
routes with no manifest signal (Remix entry files, ASP.NET minimal APIs,
Blazor and Razor code-behind), test layouts, generated code (protoc, Qt, Bison/Flex, SWIG,
Cython, Roslyn `*.g.cs`, Dart `*.g.dart`, `**/generated/**`), reflective
loading (Alembic and Django migrations, EF configurations, COM class
factories), vendored trees, build artifacts, and non-code languages from the
language registry. Read the constants for the exact globs; they change more
often than this page.

Other JS framework files (Next.js Pages and App Router, Remix routes, SvelteKit, Nuxt,
Astro, Expo Router, React Email, `vite-plugin-pages`) are not on that list.
They are anchored to a `framework:` node from the `package.json` that depends
on the framework (`ingestion/framework_facts/`), so a `page.tsx` or
`middleware.ts` in a package without Next.js can still be reported.

A JVM type a framework finds by annotation is never reported:
`JVM_REGISTERING_TYPE_ANNOTATIONS` in `constants.py` is the one table both the
export pass and the file pass (`jvm_reachability.py`) read (Spring and Spring
Boot stereotypes, Jackson and gRPC components, Jakarta EE, CDI and Faces, Quarkus,
Micronaut, Quartz jobs). The export pass matches that table by prefix, so
`@Named` and the CDI `@Model` stereotype sit in
`JVM_WHOLE_NAME_REGISTERING_ANNOTATIONS` and match by their whole name on a
class only, which keeps `@NamedQuery`, `@ModelAttribute` and a `@Named` field
out. So is a class declaring a method listed
in `JVM_HANDLER_ANNOTATIONS` (routes, listeners, exception mappers, scheduled
jobs) or taking an `@Observes` parameter, and a type nested in a class marked
by `JVM_NESTED_TYPE_REGISTRARS`. A repository's own Kotlin `annotation class`
or Java `@interface` carrying one of these annotations counts as one
(`meta_annotations.py`).

## Serving

`TIER_FLOORS` in `serving.py` is `{"high": 0.7, "medium": 0.5, "low": 0.0}`,
built from the `risk_factors.py` constants. The TypeScript mirror is
`DEAD_CODE_CONFIDENCE` in `packages/types/src/dead-code.ts`, so CLI, web and
MCP tier identically.

`split_listed` divides served rows into the default list (`LIST_FLOOR` and up)
and the rest, which surfaces only count as `need_a_look`. Every list, rollup and
count goes through it after the cuts below, `summary_counts` and
`shown_production_findings` for most of them, so listed plus need-a-look is what
is stored. A `min_confidence` of `0.4` or less asks for everything stored: it
also returns rows a cut lowered under `0.4` (`passes_floor`). A lookup by id is
never filtered. `finding_order` is the one sort: confidence, lines, path.

`fold_dead_files` makes one dead file one row. The unused exports, internals and
methods of an unreachable file are not listed or counted again: the file's
reason names up to five of them. It runs on the rows a read kept, so
`--kind unused_export` or `--no-unreachable` still lists them. A row that is safe to
delete is never folded, nor is one on the default list whose file is not. Every
count is the length of the list it stands for: filtered first, then folded. So
`by_kind` counts what each kind's own list holds, a dead file's symbols too, and
can add up to more than `total_findings`. Component snapshots count the folded
list as well, so the first one after an upgrade can be lower than the last. The
store, `repowise export` and a list of answered findings keep every row.

`serve_findings` is the one read every surface shares (MCP, REST, CLI, and
the file, attention, actions, related-work, graph, chat, export and report
readers): it applies `cross_repo_cut` to each stored row, then the filters, and
tiering reads the result. A file another repo's contract link points at gets
confidence `* 0.3`. Cross-repo co-change partners, or an `unused_export` in a
file another repo's package imports reach (`package_link_reaches` in
`workspace/package_reach.py`, the rule get_risk's `affected_repos` also uses),
keep the confidence. Each adds a
`cross_repo_note` and withdraws `safe_to_delete`.

Runtime evidence acts on the stored rows instead, so every reader, not only
`serve_findings`, sees it. `withhold_ran_findings` reads the symbol ids an
`evidence_symbol_costs` row of a `production`, `entry_point` or `load_test`
profile names when its `body_digest` equals the current `function_facts` one
(same id, same body; no lineage), and the `raised_symbol_id` and
`frames_json` ids of production `evidence_error_groups`. It looks each up in
`graph_nodes` and matches an open finding by its node's file, name and start
line (or an enclosing node, the file, or a folder for a zombie package); a key
two nodes share is never matched. A matched row gets confidence `* 0.3`,
`safe_to_delete = False` and one evidence line, which a lookup by id serves as
`ran`; a row already carrying it is left alone. It runs after every
`symbol_hotness` rebuild (profile ingest, and the health step of an index or
update, after `function_facts` are written), after the dead-code write of a
full `update` (whose health step comes first) and after an `error_event` run is
stored. An index that runs no health step does not re-check the rows it
writes until the next of those.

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

## Rule lists the user page summarises

These lists back the short forms in [layers/DEAD_CODE.md](../layers/DEAD_CODE.md).
The code decides. Read the named modules when a list here disagrees.

- **Build-listed C and C++ sources.** A `.c`, `.cc`, `.cpp` or `.cxx` file is
  never reported when a CMake target, an MSBuild `.vcxproj`, an SCons
  `SConscript`/`SConstruct`, a setuptools extension (`setup.py` or
  `[[tool.setuptools.ext-modules]]` in `pyproject.toml`) or an Unreal Engine
  module (every source under the directory holding a `*.Build.cs`) lists it.
  Otherwise it is capped at `0.30`.
- **Xcode bridging headers.** An Objective-C header that a `project.pbxproj`
  names in `SWIFT_OBJC_BRIDGING_HEADER` is never reported. A path with a build
  variable other than `SRCROOT` or `PROJECT_DIR` is not read.
- **Unindexed importers.** An unreachable file that a JavaScript or TypeScript
  file Repowise could not index (generated, or too large) imports by a relative
  path is used, when the path fits exactly one file. Any other quoted path to it
  in an unindexed file (an alias, for example) caps it at `0.30` with an evidence
  line naming the import. Its unused exports keep their own confidence.
- **Templates no grammar reads** (`.ftl`, `.jsp`, Facelets `.xhtml`, `.erb`, `.haml`, `.twig`,
  `.liquid`, `.hbs`, `.ejs`, `.j2` and similar, `_TEMPLATE_EXTENSIONS` in
  `ingestion/traverser.py`). Their identifiers count as names in an unindexed
  file, so an export one of them writes is capped at `0.40` with that file in
  the evidence. They are listed without a cap and read before the other
  unindexed files. A safe-to-delete export of a `.js` or `.mjs` file in or below a
  folder holding one (or a `.cshtml`) is capped at `0.40` even when no template
  names it, unless every importer leaves out the file extension, which only a
  bundler resolves (`template_scripts.py`). HTML, Razor, PHP and Vue files are
  indexed, so the name-occurrence search covers the names they write.
- **Loaded by path** (`text_loads.py`). A script a page loads is used:
  HTML, Razor and PHP pages, the unread templates above, and unread `.xml`
  and `.properties` files are read for paths ending in `.js` or `.mjs`. The
  literal end of the path is matched against indexed files by trailing
  segments (a leading segment no folder has, such as `/static/`, is dropped
  while two remain), and the copy nearest the page wins, every one on a tie.
  A bare file name counts only beside the page, or after a computed URL prefix
  (`${base}/utils.js`) when one file has that name. A `.min.js` path also
  matches the `.js` beside it, unless the minified file is in the repository
  too. Stapler's `<st:adjunct includes="lib.form.link.link"/>` in a `.jelly`
  view loads `lib/form/link/link.js`. A Jakarta Faces resource tag
  (`<h:outputScript library="js" name="app.js"/>`) and
  `#{resource['library:name']}` load `resources/<library>/<name>`, the
  library being optional.
  Comments do not count,
  except IE conditional comments. A computed name (`js/${key}.js`) loads the
  files of that folder whose name another indexed file writes. An export of a
  loaded script is used when a page loading it writes its name. An AsciiDoc
  `include::` path and Spring's `include-code::` (the enclosing section id as a
  package path, in every language present) make the whole included file used.
  A class an unread `.xml`, `.properties` or `.tld` file or a template names by
  its full name (a Spring `<bean class>`, `key=org.acme.Type`, a JSP
  `<jsp:useBean class>`) is used, and so is a class a `<servlet-class>`,
  `<filter-class>`, `<listener-class>` or `<tag-class>` names in the default
  package.
- **Required by a computed path** (`computed_requires.py`). A script that builds
  the path of a module (``require(`./handlers/${name}`)``, `import()`,
  `'./kinds/' + name + '.js'`, `path.join(__dirname, 'handlers', name)`) uses
  each file that path can mean, whole. Each computed part is read as one name.
  The path must be relative and start with written text, so one that is a
  variable, or starts with an alias (`@/views/`), uses nothing.
  A classpath resource a Java or Kotlin file reads by a literal name
  (`getResourceAsStream`, `ClassPathResource`, a Wicket `ResourceReference`,
  `classpath:`) gets a
  `dynamic_uses` edge from the JVM dynamic hints.
- **Linter arguments.** Arguments of a linter, formatter or type checker in a
  `package.json` script (`eslint src/`, `tsc`) do not make files reachable,
  because those tools read files without loading them.
- **Runtime-loader markers** (`dynamic_markers.py`) are recognised in Python,
  JavaScript and TypeScript, Java, Kotlin, Ruby, PHP, Go, Swift, Scala, Rust,
  C# and C/C++, for example `importlib.import_module`, dynamic `import(`,
  `require.context(`, `Class.forName(`, `ServiceLoader.load(`, `const_get(`,
  `plugin.Open(`, `//go:embed`, `NSClassFromString(`,
  `Activator.CreateInstance(`, `dlopen(` and `LoadLibrary(`. Dynamic edges the
  extractors find count the same way.
- **Loaders read as imports.** A Vite `import.meta.glob(...)` call gets an
  import edge to every indexed file its patterns match (relative patterns,
  `**`, patterns rooted at an alias the repository's imports already use such
  as tsconfig `paths`, Nuxt `~/` or SvelteKit `$lib`, and `!` exclusions). Its
  `import:` option names the one export used. A template path
  (``import(`./langs/${code}.ts`)``) gets one too: each `${}` stands for one
  path segment or part of one, and a path with no written folder
  (``import(`${name}`)``) matches nothing. A `require` with one is not read. Its edges carry the `template_path`
  hint, so they keep files reachable but close no import cycle and add no
  dependents to code health. `new URL('./x',
  import.meta.url)` gets an edge to the file beside the caller.
- **JS framework convention paths** (the `safe_to_delete` blocker). React
  Email `emails/`, Next.js `pages/`, App Router `page`, `layout`, `route` and
  metadata files, `middleware`, `proxy` and `instrumentation`, Remix
  `app/routes/`, Nuxt pages, layouts, plugins, middleware, `server/`,
  `@nuxtjs/i18n` locale files (its `langDir`) and auto-imported `components/`,
  `composables/` and `utils/` under its `srcDir`, SvelteKit hooks and routes
  where its `kit.files` puts them, Astro `src/pages/`, Expo Router `app/`,
  `vite-plugin-pages` and `unplugin-vue-router` `src/pages/`. Nuxt's
  auto-imported directories block deletion but are not exempt.
- **Unknown marks** (capped at `0.40`, exports and whole files). The declaration, a member of
  it or another fragment of its partial .NET class carries an attribute,
  annotation or decorator that is not in `_INERT_MARKS` (`decorator_rules.py`,
  one short list per language). Marks come from the symbol nodes, and from the
  source where the parser does not keep them all (`written_marks`; in Vue,
  Svelte and Astro files from the `<script>` blocks only). An export whose marks
  cannot be read is capped at `0.60`.
- **Weak resolution** (the `safe_to_delete` blocker). The language is unknown
  to the graph or in `_WEAK_RESOLVER_LANGUAGES`, none of its call edges has a
  recorded resolution, or more than half of them are name matches.
- **Open calls** (the `safe_to_delete` blocker). A call the graph could not
  settle writes the symbol's name, or was refused between it and others. The
  finding quotes the call. See `language-support.md`, "Open calls".
- **Published libraries** (held at `0.30`). A packed .NET project or one with
  a `PublicAPI.Shipped.txt`. A project is packed when it opts into packing or
  inherits `IsPackable` true from its `Directory.Build.props`. A library is
  packed too when a CI workflow or build script runs `dotnet pack` on it, by
  name or through the solution it names (a script variable assigned a literal
  path counts, and so does a `dotnet build` with `GeneratePackageOnBuild`). A
  Nuke build with `IPack` packs its solution, a Nuke or Cake pack target packs
  the projects it names, and a `.nuspec` packs the project its id or assembly
  names. A test, an executable, a web app, a .NET tool, a template pack and a
  project a `Directory.Build.targets` marks `IsPackable` false never count.
  Also held: a Go module whose root package is importable or
  that builds no program (not its `main` or `internal/` packages), a Rust
  crate with a library target and no `publish = false`, a Maven or Gradle
  module that deploys (not a war, Spring Boot or `application` module, nor a
  Maven one whose poms skip `maven-deploy-plugin`), also
  through a `buildSrc` or `build-logic` convention plugin that applies
  `maven-publish`, a
  `pyproject.toml` with a `[project]` name and a `[build-system]` (not its
  `_private` modules), a `package.json` that is not `private` and names an
  entry, and a C/C++ library a CMake `install(TARGETS)` installs. A Gradle
  build that releases (a CI workflow runs a build-wide publishing task, such as
  `publishToSonatype` or `artifactoryPublish`, other
  than `publishToMavenLocal`, or its root script, `buildSrc` or an included
  build applies `signing` or names a Nexus, Vanniktech, JReleaser or NMCP publishing plugin)
  publishes every production project of its root build that is not an app.
  A Maven build CI runs `deploy` or `release:perform` on publishes the modules that
  do not skip it, also when only a parent pom from elsewhere names the repository.
  CI is read from GitHub workflows and composite actions, CircleCI, GitLab, Travis,
  Azure, AppVeyor, a `Jenkinsfile`, and the scripts they run by path.
  A project script named for its project (`web/acme-web.gradle`) is read as its
  build file. A JVM type marked internal (`@Internal`, `@ApiStatus.Internal`,
  `@API(status = INTERNAL)`) is never held.
  A Spring Boot or `application` module that publishes its jar as well stays
  listed at `0.60`, never safe to delete (`PUBLISHED_APP`): its evidence asks to
  check that no other project uses it.
- **Name-occurrence cap.** The "is the name written elsewhere" search counts
  production writers by `code_origin`. A test or doc naming a file does not
  lift the unreachable-file cap.
- **Private-symbol uses with no edge.** Some uses of a private symbol inside
  its own file (object shorthand, `typeof`, reads of a module-level constant)
  leave no graph edge, one reason `unused_internal` stays hidden.
- **Workspace reach.** A package import reaches the module or subpath it
  names and the files that module's re-exports forward the imported names to.
  Where the workspace has no recorded reach (an overlay from before reach was
  recorded, or an import it could not place), every file inside the package
  directory counts. Fix first and plan annotations are built per repo before
  the workspace pass, so they read stored values.
