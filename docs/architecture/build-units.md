# Build units

A build unit is one thing a build tool declares: a .NET project, a Cargo
crate, an npm workspace package, a Gradle project, a Go module, a Maven
module, a Python distribution, a Dart package, a Swift package, a Composer
package, a Delphi or Lazarus project or package, a Ruby gem, an sbt project, a
CMake target, an Xcode target. `repowise.core.build_units` reads them once,
from the resolver indexes the graph build already holds, and stores one answer to three
questions:

- What units does this repo build?
- Which units own this file?
- Which in-repo units does a unit depend on, and which depend on it?

Each unit also carries the runtime and framework versions its build files
declare, with the file and line of each ([Declared versions](#declared-versions)).

There is one model, available live on `GraphBuilder.build_units` during a
build and from the store afterwards. Code that needs any of these answers reads
units instead of reading a manifest. See
[single-sources.md](single-sources.md) for the principle.

| File | Role |
|---|---|
| `build_units/model.py` | `BuildUnit`, `UnitFacts` and `BuildUnitIndex` |
| `ingestion/declared_versions.py` | `DeclaredVersion`, one version with its file and line |
| `build_units/collect.py` | `collect_build_units(ctx)`, the one entry point, and the `_ADAPTERS` registry |
| `build_units/adapters/<ecosystem>.py` | One `units(ctx) -> Found` function per ecosystem |
| `build_units/adapters/manifest_roots.py` | The fallback for every package root no adapter claimed |
| `build_units/services.py` | `RepoServices`: which units are services, and which service a file is in |
| `persistence/crud/build_units.py` | `replace_build_units`, `load_build_units` and the narrower reads `load_build_unit_rows` and `load_owned_files` |

Paths are relative to `packages/core/src/repowise/core/`.

## The model

`BuildUnit` is a frozen dataclass:

| Field | Meaning |
|---|---|
| `id` | Ecosystem-prefixed and stable across runs: `dotnet:<manifest>`, `cargo:<crate>`, `npm:<package>`, `gradle:<project path>` (`gradle::` for the root project), `go:<module path>`, `maven:<groupId>:<artifactId>`, `python:<PEP 503 name>`, `swift:<package name>`, `pascal:<project name>` (`pascal:<manifest>` when several projects share the name), `dart:<package name>`, `php:<composer name>` / `php:<dir>` when unnamed, `ruby:<gem name>`, `scala:<project name>`, `cmake:<target>`, `xcode:<project path>:<target name>` (`xcode:ios/App.xcodeproj:App`, with `#<object id>` added when the project repeats the name), `manifest:<root>` (`manifest:.` at the repo root) |
| `ecosystem` | `dotnet`, `cargo`, `npm`, `gradle`, `go`, `maven`, `python`, `dart`, `swift`, `php`, `pascal`, `ruby`, `scala`, `cmake`, `xcode` or `manifest` |
| `name` | The name the build tool uses (assembly, crate, package, module path, artifactId, target) |
| `root` | Repo-relative POSIX directory, `""` at the repo root |
| `manifest` | Repo-relative path of the file that declares the unit |
| `source` | The reader that produced it: `msbuild`, `cargo`, `gradle`, `npm-workspace`, `go-mod`, `maven`, `pyproject`, `pubspec`, `swiftpm`, `composer`, `pascal`, `sbt`, `cmake`, `xcodeproj`, `manifest-root` |
| `deps` | Sorted ids of the in-repo units this one depends on. Third-party dependencies are not units |
| `facts` | `UnitFacts`: the runtime and framework versions the unit's build files declare. Empty when they declare none |

`BuildUnitIndex` holds every unit by id and the owners of each file:

| Member | Returns |
|---|---|
| `units` | `{id: BuildUnit}`, sorted by id |
| `file_owners` | `{path: tuple[unit id, ...]}`, sorted |
| `unit(unit_id)` | The unit, or `None` |
| `units_owning(path)` | The units owning `path`, sorted by id. A path the index never saw is answered by the deepest unit root above it |
| `units_owning_dir(directory, language)` | The units owning `directory`'s code in `language` (a registry tag), sorted by id: those at the deepest unit root holding it, by the rule an unlisted file of that language goes by. One answer per directory and language, for a Go `main` package or every file of one language in a folder |
| `dependents(unit_id)` | The units listing `unit_id` in their `deps` |
| `from_units(units, paths, explicit, failed_ecosystems)` | Builds an index, assigning ownership as described below |
| `failed_ecosystems` | Ecosystems whose reader failed in this collection run. Left out of equality, so an index read back from the store equals the one written |

Both maps are sorted, so two runs over the same tree compare equal and store
the same rows.

## How ownership is decided

1. **Listed files first.** An adapter that knows a unit's exact files lists
   them: a .NET project's compiled sources, a Gradle project's source-set
   directories (which may sit outside the project, `srcDirs("../shared/src")`),
   a CMake target's sources and the headers under its public include
   directories, an Xcode target's sources. A listed file is owned by every
   unit listing it.
2. **Otherwise the deepest unit root.** Any other file is owned by the units
   whose `root` is the deepest directory above it. A unit declared in a
   build file (a manifest the language registry lists as build config, such
   as `CMakeLists.txt` or a Bazel `BUILD`) sits at no package root, so at its
   root it does not own files in another code language: a `.py`, `.rb` or
   `.hs` file, or a `Makefile`, goes on to the deepest root holding a unit
   that may own it. Code is every language the registry does not class as
   config, markup or data, parsed or not. Its own build file, files in its
   languages and files in no code language (`*.cmake`, a README) stay with
   it. An Xcode target owns only the files it lists and its
   `project.pbxproj`: a file the project leaves out, a resource or a README
   beside it goes on to the next root that may own it, or has no owner.
3. **Several owners are normal.** Two units at one root (a `Web.csproj` and a
   workspace `package.json` side by side) both own its unlisted files, such as
   `index.ts`. The C# files the .NET project lists are owned by that project
   alone.

Which units exist is decided per manifest:

- Each adapter returns `Found(claims, ruled_out)`. `claims` pairs each unit
  with its listed files. `ruled_out` names manifests the adapter read and
  judged to be no unit: a virtual Cargo workspace, a `package.json` outside
  the declared npm workspace, a POM outside the root reactor.
- A unit's own manifest and its ruled-out manifests are the only ones an
  adapter decides. `manifest_roots` then gives a `manifest:` unit to every
  package root that still holds an undecided manifest.
- **A specific adapter's unit wins** over the fallback at the same root,
  unless that unit is declared in a build file. A build file is no package
  manifest, so the root's package manifests are still undecided and keep
  their `manifest:` unit.
- **An unreadable manifest falls back.** A manifest that fails to parse is
  never decided, so its root still gets a `manifest:` unit and its files keep
  an owner.
- **A failed reader costs only its ecosystem.** An adapter that raises is
  logged once, named in `failed_ecosystems`, and its roots are left to the
  fallback. An ecosystem the repo does not use costs one cheap check: each
  adapter first looks for its source files (no `.cs` or `.vb` file means no
  .NET index is built).
- A unit id produced twice keeps the first by root, and `deps` naming a unit
  the collection did not produce are dropped.

## Ecosystems

| Ecosystem | Reader it builds on | Gives | Deps from |
|---|---|---|---|
| .NET | `DotNetProjectIndex` (`ingestion/resolvers/dotnet`) | One unit per project, with its compiled files listed | `<ProjectReference>` |
| Cargo | `CargoWorkspaceIndex` (`ingestion/resolvers/rust_workspace.py`), plus the package-root scan for crates outside the workspace | One unit per crate, in or out of the root workspace | `path` dependencies, `{ workspace = true }` resolved through the root's `[workspace.dependencies]` |
| Gradle | `JvmGradleIndex` (`ingestion/resolvers/jvm_gradle.py`) | One unit per project, the root project included when it has a build script, also in a multi-project build; files listed from source sets | `project(":x")` arguments of configuration calls in the build script, string-named configurations included. A reference to a name the settings script gives a project (`it.name = "acme-${it.name}"`) is the project it renames |
| npm, yarn, pnpm | The TypeScript resolver's workspace reader (`ingestion/resolvers/ts_workspace`) | One unit per workspace member; non-member `package.json` files are ruled out | Member names in `dependencies`, `devDependencies`, `peerDependencies`, `optionalDependencies` |
| Go | `GoPackageIndex` (`ingestion/resolvers/go_workspace.py`) and `scan_go_mod` | One unit per module (`go.mod`), not per package | `require` entries naming another module of the repo |
| Maven | `load_maven_reactor` (`ingestion/external_systems/maven_model.py`) | One unit per module of the root `pom.xml` reactor, followed recursively, with coordinates inherited from local parents | `<dependencies>` naming another module's `groupId:artifactId`, inherited and at every scope |
| PHP | `repo_composer_manifests` in `ingestion/composer.py` | One unit per first-party `composer.json` | `require`/`require-dev` names that live at one of the manifest's path repositories, globs included |
| Python | `pyproject.toml` read with `read_toml_or_none`, names normalised as PyPI does | One unit per `pyproject.toml` naming a distribution (`[project] name`, else `[tool.poetry] name`) | `[project]` dependencies and optional dependencies, Poetry dependencies, uv `workspace = true` sources, matched by name; uv and Poetry `path` sources matched by the directory they point at |
| Dart | `pubspec.yaml` read with `yaml.safe_load`, name from top-level `name` | One unit per `pubspec.yaml` naming a package (`name:`) | `path:` dependencies in `dependencies` and `dev_dependencies`, resolved against the package root and matched by directory |
| Swift | `Package.swift` read with `parse_package_manifest` | One unit per `Package.swift` naming a package (`Package(name: "...")`) | `.package(path: "...")` calls matched by the directory they point at |
| Ruby | `Gemfile` and `.gemspec` read as text (no Ruby reader exists), manifest names from the Ruby language spec | One unit per `Gemfile` or `.gemspec` root, named by the gemspec's literal `spec.name` (its file stem otherwise), else the directory name | Gemfile `gem ... path:` entries, also when the arguments span lines, matched by the in-repo gem root they point at |
| Scala | `ScalaProjectIndex` (`ingestion/resolvers/scala_build.py`) | One unit per `project.in(file(...))` definition in `build.sbt` | `dependsOn` arguments matching other subprojects by identifier |
| Delphi, Lazarus | `PascalProjectIndex` (`ingestion/resolvers/pascal.py`) | One unit per readable `.dpr`, `.dpk`, `.lpr` and `.lpk`, listing the files its `uses` and `contains` clauses reach | `.dpk` `requires`, `.lpk` `RequiredPkgs`, `.lpi` `RequiredPackages`, and `.dproj` `DCC_UsePackage` under `UsePackages`, matched by name to packages of the same toolchain, the requiring project's directory first |
| CMake | `CppWorkspaceIndex` (`ingestion/resolvers/cpp_workspace.py`), its CMake targets only | One unit per `add_library` / `add_executable` target, rooted at the directory of the `CMakeLists.txt` declaring it; sources, named headers and headers under its PUBLIC or INTERFACE include directories listed | `target_link_libraries` names matching another target |
| Xcode | `read_targets` (`ingestion/resolvers/xcode_project.py`) | One unit per native target of a checked-in `.xcodeproj` with at least one indexed source, test targets included, rooted at the folder holding the `.xcodeproj`. Listed are the files of its sources phases and the compiled files (Swift, Objective-C, C, C++) of its synchronized folders, less their exceptions | Target dependencies inside the same project, matched by object id |
| Fallback | `scan_package_manifests` over the language registry's package manifest names | One `manifest:` unit per undecided package root | None |

### Ceilings

Each adapter's module docstring states its limits, except Xcode's, which are
all listed here. The ones that change an answer:

- **Gradle edges from any build mode are kept.** A `project()` dependency
  inside a property-gated branch (`when (testMode) { KSP -> ... }`) counts: a
  static reader does not evaluate properties, and the edge is real in the
  mode that declares it. Type-safe accessors (`projects.core`) and
  dependencies added by convention plugins are not read; reading Gradle's own
  model export is the upgrade path.
- **Gradle renames are matched, not evaluated.** Every new name the settings
  script declares from literals, the root project's name and the project's own
  is tried on every project, and a reference counts only when one project
  fits. A name built from any other variable is not read. Units keep the path
  settings includes them under.
- **Maven needs resolved coordinates.** A POM whose coordinates keep an
  unresolved `${...}`, a POM that does not parse, and any repo without a root
  `pom.xml` fall back to `manifest:` units.
- **Python names come from `pyproject.toml`.** A `setup.py` or `setup.cfg`
  project, a pip application whose directory holds only `requirements*.txt`,
  and a `pyproject.toml` naming no distribution, fall back. PEP 735
  `[dependency-groups]` are seen only through their uv source.
- **Cargo crates outside the root workspace** are units with the path
  dependencies their own manifest declares.
- **Dart path deps are matched by directory.** A `path:` dependency is resolved
  against the package root and matched by the directory it points at, so a
  hosted or git dependency named like an in-repo package links nothing; the
  upgrade path is reading `pubspec.lock` / `package_config.json`.
- **Swift is a regex reader.** It does not evaluate `#if` conditions,
  computed values, or variables holding paths; targets are not units;
  `.package(url: ...)` and registry deps (`.package(id: ...)`) are external;
  a local package reached by `file://` is not linked. Upgrade path:
  `swift package dump-package` / `Package.resolved`.
- **sbt subprojects must be written `project.in(file(...))`.** Other forms (`project in file(...)`,
  a bare `lazy val x = project`), `LocalProject`/`ProjectRef` arguments and cross-projects are not
  read; Mill builds and single-project builds fall back to a `manifest:` unit. Only the leading
  identifier of each `dependsOn` argument is read, so `core % "test->test"` links `core`, and
  `Seq(a, b): _*` is unwrapped. Comments are ignored. An aggregate-only root (no `src/`) gets a
  `manifest:.` unit, so root-level files such as `project/*.scala` keep an owner.
- **PHP only reads path repositories.** A `composer.json` requiring a package
  by name without a `{"type": "path"}` repository pointing at it links nothing;
  reading `composer show --tree` / `composer.lock` is the upgrade path.
- **Pascal files follow `uses`.** A build script's `dcc -U` paths are not
  known, so a name the project's paths do not place takes the same-named file
  in a directory the project already reaches. When that does not single one
  out, every candidate is listed, and a project built for several platforms
  lists each platform's files. Conditional defines
  and `.dproj` build configurations are not evaluated, so a unit or package
  named under any of them counts. Pascal declares no package manifest, so an
  unreadable project gets no `manifest:` unit: its files go to the deepest
  other unit.
- **CMake is read without configuring.** Generator expressions, targets and
  deps built in loops, functions or `include()`-d modules, and every `if()`
  branch are read statically. `ALIAS` and `IMPORTED` libraries become units
  of their own, so a dep on an alias points at an empty unit. An include
  directory several targets declare gives its headers several owners, since
  the build gives them none, and headers under another target's root inside
  that directory stay with that target. Private include directories are not read. Below
  the repo root, `${CMAKE_CURRENT_SOURCE_DIR}/x` paths resolve wrongly (and
  `${PROJECT_SOURCE_DIR}/x` on Windows), so those files are missed. A
  `CMakeLists.txt` is build config, not a package manifest, so the fallback
  never covers a CMake directory. A CMake File API reply in the build tree is
  the upgrade path, and the index already prefers it when present.
- **Xcode targets are read from `project.pbxproj` only.**
  - Headers are not sources, so they get no Xcode owner.
  - Dependencies on another project or on a Swift package product are not
    linked. An implicit dependency (linking a product without a target
    dependency) gives no edge.
  - Aggregate and legacy targets are not units, so App → aggregate → Kit
    gives no App → Kit edge.
  - A target with only resources, Metal or assembly files is no unit, because
    those files are not indexed.
  - Exceptions a synchronized folder makes for one build phase are not read.
  - A project that XcodeGen or Tuist generates and nobody checks in is not
    seen. Neither is one in a folder the index ignores, such as a gitignored
    `Pods/`, or in a host folder of a Flutter app (`ios/`, `macos/`), which
    is part of the Flutter package.
- **The fallback has no deps.** Ecosystems without an adapter get correct
  roots and ownership but no edges until an adapter is added.

## Storage

Three tables, created in migration `0129_build_units` and by `init_db` for
local stores. Migration `0164_build_unit_facts` adds `build_units.facts_json`:

| Table | Key | Holds |
|---|---|---|
| `build_units` | `(repository_id, unit_id)` | `ecosystem`, `name`, `root`, `manifest`, `source`, and `facts_json` (the unit's `UnitFacts` as one JSON object, NULL when it declares none) |
| `build_unit_deps` | `(repository_id, unit_id, dep_unit_id)` | One row per in-repo dependency |
| `build_unit_files` | `(repository_id, path, unit_id)`, indexed on `(repository_id, unit_id)` | One row per file and owning unit |

- **When they are written.** `GraphBuilder.build()` calls
  `collect_build_units` right after the resolver warmups and keeps the result
  on `GraphBuilder.build_units`. `persist_build_units` (`pipeline/persist/ingestion.py`) then
  writes it on `init`, and the incremental `Build units persist` step writes
  it on `update`. A builder that collected nothing (a rehydrated graph, a
  collection that raised) writes nothing, so the stored units stay those of
  the last build that read them.
- **Replaced whole.** `replace_build_units` deletes the repository's rows in
  each table and bulk-inserts the new index, so a deleted file or a removed
  workspace member leaves no row and no separate prune is needed. The
  three tables change together or not at all, and an update that failed to
  write them covers its commits again next time.
- **A failed reader keeps its rows.** For each ecosystem in
  `failed_ecosystems`, the stored units of that ecosystem are read back and
  merged in place of whatever the fallback produced at their roots. Kept file
  rows survive only for paths the fresh index still owns.
- **Reading back.** `load_build_units(session, repo_id)` returns the same
  `BuildUnitIndex` the build collected, or an empty index when no rows are
  stored. `pipeline/upgrade.py` passes it to
  `GraphBuilder.from_persisted(..., build_units=...)`, so a graph rehydrated
  from SQL carries its units without re-reading a manifest. It passes `None`
  for an empty index, so a store with no rows reads as "unknown", not as "no
  units".

## Services

The workspace reads (contracts, links, the system graph, the route table) place
each file in a service. `load_repo_services` answers that from the stored
units. A repo with no service below its root is one service. The containers of
the C4 view, the overview's system map and the Knowledge Graph are the same
services (`analysis/c4/containers.py`). A repo with no package shows its
top-level directories beside the folders it deploys, and one whose index has no
units yet the directories alone.

- A **package unit** below the repo root is a service, identified by its folder. The
  deepest folder holding a file wins, which is how the unit owning the file is
  decided too.
- **Two package units on one root** (a Python server and its npm client) are
  told apart by the file's language. Of those with shipped code in their
  languages, the first by manifest name keeps the folder, and another with other
  languages is identified by its manifest path, `pyproject.toml`. A unit with no
  such code adds nothing.
- A folder with a **`Dockerfile` and shipped code** outside every package is a
  service.
- A folder whose code is a test, an example, vendored or tooling
  (`code_origin.NON_SERVING_ORIGINS`) is not a service.
- A target of a build file (CMake, Bazel, Xcode) is not a service: it is part of a
  program, not a package root.

`RepoServices.name_of` says what a service is called, and every surface asks it,
components included (`build_units/names.py`). It is the last part of the package
name, else the folder. The shallowest folder keeps a name two of them want, and
a second package on one root falls back to its manifest path. A repo itself goes
by its name in the workspace. Paths, never names, are the ids.

A service's path is enough to place a file, so a stored system graph gives the
same answer from its nodes alone. Rows that carry a service are stamped with
`RepoServices.fingerprint()`: a manifest change that moves a service has them
read again even when no source file changed. An index that could not be read, or
that an older release wrote without units, says nothing about services: the repo
keeps the ones its contracts and routes were placed in, under the names the last
system graph had, until it is indexed again.

Ceiling: a `package.json` or other manifest read only by the fallback shares its
root's one unit, so its files are not told apart from another package's there.

## Components from build units

With no declaration file, [components](../layers/REPORTS.md#components-and-ownership) are
derived from build units, then from module pages or top-level directories
(`components/resolve.py`).

- The units are the projects and modules build files declare, plus each folder that keeps
  its members in type folders, such as a mainframe application's `cbl`, `cpy` and `jcl`
  folders.
- They are used when the units below the repo root hold at least half of the code files,
  so a lone root manifest divides nothing.
- Files outside every unit form one component, `outside-build-units`, so bus factor and
  test reach still count them.
- A component has the name its service has, so a Go module's component is `cart`, not its
  whole path.
- A repo those do not divide (every file at the root, or only layout and test directories
  such as `src` and `test`) is one component named after the repo.

## Third-party packages

Units list in-repo dependencies only. Third-party packages are kept in a registry of
their own, read by `ingestion/external_systems` from the manifests during indexing. No
package is downloaded and no build tool runs.

| Ecosystem | Manifests read |
|-----------|----------------|
| npm | `package.json` |
| PyPI | `pyproject.toml` (PEP 621, optional dependencies, Poetry groups), `requirements*.txt` |
| Composer | `composer.json` |
| RubyGems | `Gemfile`, `*.gemspec` |
| vcpkg, Conan | `vcpkg.json`, `conanfile.txt` |
| Cargo | `Cargo.toml` |
| Go | `go.mod` |
| NuGet | `*.csproj`, `packages.config` |
| Maven | `pom.xml`, Gradle build scripts |
| CMake | `find_package(...)` calls in `CMakeLists.txt` |

Each declaration keeps its name, version, the manifest it came from, and whether it is a
dev dependency. A dependency on the repo's own packages is dropped. Two tags come from
built-in name lists:

- **Category**: `framework` (fastapi, react, spring, gin), `service` (a network dependency
  such as stripe, openai, a cloud SDK, a database driver), `tool` (eslint, pytest, vite) or
  `library`, the default for unknown packages.
- **I/O kind**: `db`, `network`, `filesystem`, `subprocess` or `lock`, when the package is a
  known boundary of that kind.

The **Packages** tab lists them with the communities that import them and drills down to
the importing files. The C4 view uses the same registry for its external boxes. It does
not resolve transitive dependencies or lockfiles, and it does not match a package to a
sibling workspace repo (that is
[package matching](../reference/WORKSPACE_CONTRACTS.md#package-matching)).

## Declared versions

`UnitFacts` holds what a unit's build files say about its platform, as
written. Nothing is inferred from a default, and no version is normalised or
ordered here: `1.8` stays `1.8` and `v4.7.2` stays `v4.7.2`.

| Field | Holds |
|---|---|
| `runtimes` | One `DeclaredVersion` per runtime the unit targets, with id `java`, `dotnet`, `dotnet-framework`, `python` or `node`. A .NET project gets one per target framework, so `net48;net8.0` gives a `dotnet-framework` and a `dotnet` entry |
| `frameworks` | `spring-boot` and `spring-framework`, each once |
| `sdk` | The `dotnet-sdk` version the nearest `global.json` at or above a .NET project pins |
| `project_style` | `sdk` or `legacy` for a .NET project |

A `DeclaredVersion` has `id`, `version`, `file` (repo-relative), `line`
(1-based, 0 when the line could not be placed) and `via`. Each ecosystem's
existing manifest reader produces them, so no build file is parsed twice:

| Ecosystem | Reader | Runtime from | Frameworks from |
|---|---|---|---|
| Maven | `maven_model.load_maven_reactor` (`MavenProject.java`, `.frameworks`) | The effective POM's `maven-compiler-plugin` `<release>`, then `maven.compiler.release`, `<target>`, `maven.compiler.target`, `<source>`, `maven.compiler.source`, then `java.version` under a Spring Boot parent. Local parents and `<pluginManagement>` are inherited, and the module's own setting wins | `spring-boot` from an external `spring-boot-starter-parent` (or `spring-boot-dependencies`) parent, else a `spring-boot-dependencies` BOM import (`pom` type, `import` scope). `spring-framework` from a `spring-framework-bom` import or a pinned `spring-core` or `spring-context` |
| Gradle | `external_systems/gradle.py` `DeclaredJvmVersions` | A toolchain `languageVersion` or `jvmToolchain(n)`, then `targetCompatibility`, `sourceCompatibility`, then Kotlin `jvmTarget`, in Groovy and Kotlin DSL | The `org.springframework.boot` plugin with a version, an `alias(libs.plugins.*)` resolved through `gradle/libs.versions.toml`, or a Boot plugin or BOM coordinate. A project applying the plugin without a version takes the one the root build script or settings script declares |
| .NET | `resolvers/dotnet/msbuild.py` `declared_runtimes`, `declared_sdk` | `TargetFramework`, else `TargetFrameworks` (the SDK multi-targets only when the singular is empty), else legacy `TargetFrameworkVersion`, the last unconditioned value, from the project or else the nearest `Directory.Build.props`. `$(Name)` values are read from both files' literal properties. A sole `netstandard` target is kept under `dotnet` | None |
| npm, Python, fallback | `external_systems/npm.py` `declared_node_engine`, `external_systems/pypi.py` `declared_requires_python` | `engines.node`; `[project] requires-python`, else Poetry's `python` dependency. A `manifest:` unit gets the runtime of the `package.json` or `pyproject.toml` at its root | None |

A property only an external parent POM can define is kept as written:
`<release>${java.version}</release>` under `spring-boot-starter-parent`
gives version `${java.version}` with
`via: "external parent org.springframework.boot:spring-boot-starter-parent:2.7.18"`.
A reference nothing can define is left out.

The repo-level tech stack (`ingestion/tech_stack.py`) reads its Java version
and .NET target framework through the same readers.

Ceilings:

- **Gradle shared configuration is not applied.** `allprojects` and
  `subprojects` blocks and convention plugins under build logic do not reach a
  project, so a project configured only through them has no Java level.
- **MSBuild reads the nearest `Directory.Build.props` only**, without its
  `<Import>` chain, `Directory.Build.targets` or a conditioned target
  framework. Unconditioned values count, and a `$(Name)` reference reads the
  final literal value of `Name`, not its value at that point of evaluation.
- **Maven compiler settings are read per plugin, not per execution.** An
  `<execution>`'s own configuration and `<inherited>false</inherited>` are not
  read.
- **Gradle reads literals.** A `subprojects { }` block is skipped for the
  project that declares it, and an expression (`JavaLanguageVersion.of(a + b)`)
  is not evaluated.
- **JSON and TOML lines are found by key.** The line is that of the first
  matching key under the expected table or object name, so an identically
  named key nested earlier can take its place.
- **Python reads `pyproject.toml` only.** `setup.cfg` `python_requires` and
  `setup.py` are not read.

## How precision is measured

Each ecosystem is checked against its build tool's own answer:

| Ecosystem | Oracle |
|---|---|
| Cargo | `cargo metadata --no-deps` for the root workspace and every other tracked `Cargo.toml`; edges are `path` dependencies |
| npm | `pnpm ls -r --json` members; edges are `link:` versions in `pnpm-lock.yaml` |
| Go | `go mod edit -json` per tracked `go.mod`; edges are in-repo `require` entries |
| Python | `uv.lock` editable and virtual packages; edges are their dependencies naming a member |
| Maven | `mvn help:effective-pom` over the reactor |
| .NET | `dotnet sln list` and `dotnet list <project> reference` |
| Gradle | An init script at `projectsEvaluated` listing every project and each configuration's declared project dependencies, unioned across the repo's build modes |

Measured against eight public repos (BurntSushi/ripgrep, changesets/changesets,
open-telemetry/opentelemetry-go, modelcontextprotocol/python-sdk,
spring-petclinic/spring-petclinic-microservices, apache/commons-vfs,
jasontaylordev/CleanArchitecture and square/moshi), unit precision and recall
and edge precision and recall are 1.0 on every repo. File ownership agrees
with the oracle's deepest unit on 50 of 50 sampled source files per repo. No
adapter fails on any of them.

CMake is checked against `tests/fixtures/cmake_build_units`, which builds with
CMake. Its oracle for a public-repo measurement is the CMake File API codemodel
of a configured build (targets, their sources and their link dependencies).

## Adding an adapter

1. **Check the manifest names.** The ecosystem's package manifests must be in
   its `LanguageSpec.manifest_files` (or `manifest_globs`), and files that only
   configure a build in `build_config_manifests`. The fallback and the
   package-root scan read these; see
   [language-support.md](language-support.md#adding-a-new-language).
2. **Write one module**, `build_units/adapters/<ecosystem>.py`, exposing
   `units(ctx: ResolverContext) -> Found`. `cargo.py` and `python.py` are good
   templates.
3. **Return early when the ecosystem is absent.** Check `ctx.path_set` for the
   ecosystem's source files or `package_manifests(ctx)` for its manifest
   before building anything.
4. **Reuse the ecosystem's existing reader.** If a resolver or
   `external_systems` module already parses the manifest, read it through its
   cached `get_or_build_*` accessor on `ctx`. Never parse a manifest a second
   way. Use `package_manifests(ctx)` from `manifest_roots.py` for the roots on
   disk, `read_toml_or_none` for TOML, and `fs_walk.walk_repo` if you must
   walk.
5. **Build units with stable ids** (`<ecosystem>:<name the tool uses>`),
   repo-relative POSIX `root` and `manifest`, and `deps` as ids of other units
   of the same ecosystem. Unknown ids in `deps` are dropped for you.
6. **Decide manifests explicitly.** Claim each unit with its listed files (or
   `()` to own by root). Put manifests you read and judged to be no unit in
   `ruled_out`. Leave a manifest you could not read out of both, so the
   fallback keeps its root.
7. **Register it** in `_ADAPTERS` in `build_units/collect.py`, with the
   ecosystem name used in `BuildUnit.ecosystem`.
8. **Add fixture tests** to `tests/unit/build_units/test_collect.py`, one
   small on-disk repo per case: units and deps, a path dependency pointing
   outside the repo, an unreadable manifest falling back, a repo without the
   ecosystem never building its index, and the adapter beating the fallback
   at its root.
9. **State the ceiling** in the module docstring: what the static reader does
   not see, and the upgrade path.
