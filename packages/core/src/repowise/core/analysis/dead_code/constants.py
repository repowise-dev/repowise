"""Static configuration for dead-code detection.

These tuples / frozensets shape what the analyzer treats as "always
alive" (framework decorators, never-flag path globs) and where to skip
entirely (test fixture directories, non-code languages).

``never_flag_match`` lives here, beside its patterns, as a pure function of a
path, so every caller of :func:`~.file_reachability.is_file_reachable` shares
one matcher and one answer.
"""

from __future__ import annotations

import fnmatch
import os
import re
from functools import lru_cache

from repowise.core.code_origin import (
    is_build_file,
    is_migration_path,
    is_vendored_or_generated_path,
)
from repowise.core.ingestion.languages.js_config_values import TEST_SETUP_KEYS
from repowise.core.ingestion.languages.registry import REGISTRY as _LANG_REGISTRY
from repowise.core.ingestion.ts_declarations import DECLARATION_SUFFIXES

# Non-code languages (registry passthrough languages plus "unknown").
_NON_CODE_LANGUAGES: frozenset[str] = _LANG_REGISTRY.unparseable_or_unknown_languages()

# Code languages whose files/symbols are entered through an external runtime
# that the static graph cannot observe (COBOL via JCL/schedulers, for example).
_DEAD_CODE_EXEMPT_LANGUAGES: frozenset[str] = (
    _NON_CODE_LANGUAGES | _LANG_REGISTRY.dead_code_exempt_languages()
)

# Languages whose private symbols the unused-internal pass never judges. Rust:
# the compiler's ``dead_code`` lint already reports these, with macro expansion
# and types a static graph cannot match. The exempt languages (COBOL) are
# entered by a runtime the graph cannot see, as in the file and export passes;
# a COBOL paragraph is judged by ``cobol_paragraphs`` instead.
_UNJUDGED_INTERNAL_LANGUAGES: frozenset[str] = _DEAD_CODE_EXEMPT_LANGUAGES | {"rust"}

# What a source-text pass still judges inside an exempt language, as
# ``{language: (unit, confidence)}``: the pass reads its confidence from here
# and the coverage statement names the unit, so no surface lists languages.
_EXEMPT_LANGUAGE_UNITS: dict[str, tuple[str, float]] = {"cobol": ("paragraphs", 0.3)}

# Extensions a JS tool's config file may take.
_JS_TOOL_EXTS: tuple[str, ...] = (".js", ".cjs", ".mjs", ".ts", ".cts", ".mts")
# A JS tool's config file: ``<tool>.config.<ext>`` and variants like
# ``jest.config.base.js``. Never flagged itself, and a reader of what it loads.
_JS_TOOL_CONFIG_PATTERNS: tuple[str, ...] = (
    *(f"*.config{ext}" for ext in _JS_TOOL_EXTS),
    *(f"*.config.*{ext}" for ext in _JS_TOOL_EXTS),
)

# Patterns that should never be flagged as dead. ``fnmatch`` ``*`` spans ``/``,
# so a leading ``*`` matches nested and repo-root paths alike.
_NEVER_FLAG_PATTERNS: tuple[str, ...] = (
    # Shell scripts are invoked by name from CI, Makefiles and humans. Shell
    # parses to an AST, so it is not in ``_NON_CODE_LANGUAGES``; these globs
    # exempt it.
    "*.sh",
    "*.bash",
    "*.zsh",
    # Ruby tools load these by filename or convention, not by imports.
    "*.rake",
    "*.jbuilder",
    "Capfile",
    "*/Capfile",
    "Guardfile",
    "*/Guardfile",
    "Vagrantfile",
    "*/Vagrantfile",
    # An Apex trigger is run by the platform on DML, and an anonymous-Apex
    # script by a person or a CI job; nothing names either.
    "*.trigger",
    "*.apex",
    "*__init__.py",
    "*__main__.py",
    "*conftest.py",
    "*alembic/env.py",
    "*manage.py",
    "*wsgi.py",
    "*asgi.py",
    # Any path naming ``migrations``. Migration directories under other names
    # (``alembic/versions``, ``db/migrate``, a singular ``migration/``) are
    # ``code_origin.is_migration_path``, asked by ``never_flag_path``.
    "*migrations*",
    "*schema*",
    "*seed*",
    *(f"*{suffix}" for suffix in DECLARATION_SUFFIXES),
    # PEP 561 type stubs: type checkers load these by path, never imported at runtime.
    "*.pyi",
    "*setup.py",
    "*setup.cfg",
    # JS tooling loads its config by file name: ``<tool>.config.<ext>`` (and
    # variants like ``jest.config.base.js``), ``.<tool>rc.<ext>`` and pnpm's
    # install hook. fnmatch ``*`` spans ``/``, so an ``*rc.<ext>`` file under a
    # dot-directory is exempt too; an accepted recall loss.
    *_JS_TOOL_CONFIG_PATTERNS,
    *(f".*rc{ext}" for ext in _JS_TOOL_EXTS),
    *(f"*/.*rc{ext}" for ext in _JS_TOOL_EXTS),
    ".pnpmfile.cjs",
    "*/.pnpmfile.cjs",
    # CPython imports these at startup when they sit on ``sys.path``.
    "sitecustomize.py",
    "*/sitecustomize.py",
    "usercustomize.py",
    "*/usercustomize.py",
    # ---- Qt / QML ---------------------------------------------------
    # Instantiated by type name and loaded by the runtime (qrc, Loader,
    # qmlRegisterType), so a QML file never has a static importer.
    "*.qml",
    # ---- Objective-C conventions ------------------------------------
    # App and scene delegates are named in Info.plist / the scene manifest
    # and instantiated by the runtime, never imported.
    "*AppDelegate.m",
    "*AppDelegate.h",
    "*SceneDelegate.m",
    "*SceneDelegate.h",
    # ---- .NET / C# conventions --------------------------------------
    # Implicit / generated / framework-loaded files that have no
    # static importers by design.
    "*GlobalUsings.cs",  # global usings — file-implicit, never imported by symbol
    "*.xaml.cs",  # XAML code-behind, wired by the source generator
    "*.xaml",
    "*.razor",
    "*.razor.cs",  # Blazor code-behind
    "*.razor.js",  # Blazor JS interop side-files
    "*.cshtml",
    "*.cshtml.cs",
    "*.designer.cs",  # Roslyn designer
    "*Designer.cs",
    "*.g.cs",  # Roslyn-generated
    "*.g.i.cs",
    "*.AssemblyInfo.cs",
    # VB.NET equivalents. "My Project" holds the generated Application,
    # Resources and Settings designers that no .vb file imports by name.
    "*.Designer.vb",
    "*.designer.vb",
    "*AssemblyInfo.vb",
    "*/My Project/*.vb",
    "*ApplicationEvents.vb",  # My.MyApplication hooks, raised by the VB runtime
    # .NET reference assemblies: compile-time API stubs (``throw null`` bodies)
    # the build packs as the public surface. Nothing imports them, and every
    # type they list is public API.
    "*/ref/*.cs",
    "*MauiProgram.cs",  # MAUI app entry — invoked by host, not imported
    "*App.xaml.cs",
    "*AppShell.xaml.cs",
    # Aspire / ServiceDefaults host wiring is consumed by AppHost project graph,
    # not by C# `using` directives.
    "*AppHost*.cs",
    "*ServiceDefaults*.cs",
    # Integration events + EF entity configurations are loaded reflectively
    # by event-bus subscribers and EF model builder respectively.
    "*IntegrationEvent.cs",
    "*IntegrationEvents/Events/*.cs",
    "*EntityConfigurations/*.cs",
    "*EntityTypeConfiguration.cs",
    # gRPC generated artifacts.
    "*.pb.cs",
    "*Grpc.cs",
    # ASP.NET Core minimal-API modules, wired by ``app.MapXxxApi()`` in
    # ``Program.cs``, a call the import graph does not see.
    "*/Apis/*.cs",
    "*/Endpoints/*.cs",
    "*/Routes/*.cs",
    # ---- Generic .NET / Win32 conventions ----------------------------
    # Source-generator output directories, wired in at build time.
    "*/Generated/*.cs",
    "*/generated/*.cs",
    # Win32 P/Invoke surfaces, reached only via `[DllImport]` calls.
    "*NativeMethods.cs",
    "*SafeNativeMethods.cs",
    "*UnsafeNativeMethods.cs",
    # ETW / EventSource event-class folders. The runtime reflects on
    # these at registration time; static graph rarely sees the import.
    "*/Telemetry/Events/*.cs",
    "*/Diagnostics/Events/*.cs",
    # XAML resource dictionaries and merged styles. WPF / WinUI load
    # these via `<ResourceDictionary Source="..."/>` not `using`.
    "*/Themes/*.xaml",
    "*/Styles/*.xaml",
    "*/Resources/*.xaml",
    # ---- Test infrastructure conventions -----------------------------
    # Test classes are loaded by the runner via attribute reflection. The
    # plural suite folders (``Foo.Tests/``, ``UnitTests/``, ``UITests/``) are
    # test paths (``test_paths``), which every dead-code pass already skips;
    # these are the shapes it does not read as tests.
    "*UITest/*.cs",
    "*UITestAutomation/*.cs",
    # Singular forms.
    "*UnitTest/*.cs",
    "*.UnitTest/*.cs",
    "*.Test/*.cs",
    "*/Wox.Test/*.cs",
    # ``UnitTests-<Subject>`` / ``UITest-<Subject>`` per-module test projects.
    "*/UnitTests-*/*.cs",
    "*/UITest-*/*.cs",
    "*/UnitTests-*/*.cpp",
    "*/UnitTests-*/*.h",
    "*/unittests/*.cpp",
    "*/unittests/*.h",
    # File-suffix conventions for tests dropped outside a test project.
    "*Tests.cs",
    "*UnitTests.cs",
    "*Test.cs",
    "*Test.cpp",
    "*Tests.cpp",
    # ---- Precompiled headers and COM ClassFactory shims --------------
    # MSVC precompiled-header anchors are referenced by build settings; a COM
    # ``IClassFactory`` is activated by Windows via DllGetClassObject.
    "*/pch.h",
    "*/pch.cpp",
    "*/pch.cc",
    "*/PrecompiledHeader.cpp",
    "*/PrecompiledHeader.cc",
    "*/stdafx.h",
    "*/stdafx.cpp",
    "*ClassFactory.cpp",
    "*ClassFactory.h",
    # ---- C / C++ conventions ---------------------------------------------
    # Apps, demos, examples, tools and benchmarks build to standalone
    # binaries (``add_executable`` / ``cc_binary``) with no importer.
    "*/apps/*.cc",
    "*/apps/*.cpp",
    "*/apps/*.cxx",
    "*/apps/*.c",
    "*/apps/*.h",
    "*/apps/*.hpp",
    "*/apps/**/*.cc",
    "*/apps/**/*.cpp",
    "*/apps/**/*.cxx",
    "*/apps/**/*.c",
    "*/apps/**/*.h",
    "*/apps/**/*.hpp",
    "apps/*.cc",
    "apps/*.cpp",
    "apps/*.c",
    "apps/**/*.cc",
    "apps/**/*.cpp",
    "apps/**/*.cxx",
    "apps/**/*.c",
    "apps/**/*.h",
    "apps/**/*.hpp",
    "*/demos/*.cc",
    "*/demos/*.cpp",
    "*/demos/*.cxx",
    "*/demos/*.c",
    "*/demos/**/*.cc",
    "*/demos/**/*.cpp",
    "*/demos/**/*.cxx",
    "*/demos/**/*.c",
    "demos/*.cc",
    "demos/*.cpp",
    "demos/*.c",
    "demos/**/*.cc",
    "demos/**/*.cpp",
    "demos/**/*.cxx",
    "demos/**/*.c",
    "*/examples/*.cc",
    "*/examples/*.cpp",
    "*/examples/*.cxx",
    "*/examples/*.c",
    "*/examples/*.h",
    "*/examples/**/*.cc",
    "*/examples/**/*.cpp",
    "*/examples/**/*.cxx",
    "*/examples/**/*.c",
    "*/examples/**/*.h",
    "*/examples/**/*.hpp",
    "examples/*.cc",
    "examples/*.cpp",
    "examples/**/*.cc",
    "examples/**/*.cpp",
    "examples/**/*.cxx",
    "examples/**/*.c",
    "examples/**/*.h",
    "*/sample/*.cc",
    "*/sample/*.cpp",
    "*/samples/*.cc",
    "*/samples/*.cpp",
    "*/samples/**/*.cc",
    "*/samples/**/*.cpp",
    "samples/**/*.cc",
    "samples/**/*.cpp",
    "*/benchmarks/*.cc",
    "*/benchmarks/*.cpp",
    "*/benchmarks/*.cxx",
    "*/benchmarks/*.c",
    "*/benchmarks/**/*.cc",
    "*/benchmarks/**/*.cpp",
    "benchmarks/*.cc",
    "benchmarks/*.cpp",
    "benchmarks/*.c",
    "benchmarks/**/*.cc",
    "benchmarks/**/*.cpp",
    "*/bench/*.cc",
    "*/bench/*.cpp",
    "bench/*.cc",
    "bench/*.cpp",
    # C/C++ tool directories.
    "*/tools/*.cc",
    "*/tools/*.cpp",
    "*/tools/**/*.cc",
    "*/tools/**/*.cpp",
    "tools/*.cc",
    "tools/*.cpp",
    "tools/**/*.cc",
    "tools/**/*.cpp",
    # C/C++ test trees: test frameworks discover tests by glob, not import.
    "*/tests/**/*_test.cc",
    "*/tests/**/*_test.cpp",
    "*/tests/**/*_test.cxx",
    "*/tests/**/*_test.c",
    "*/tests/**/*_unittest.cc",
    "*/tests/**/*_unittest.cpp",
    "*/tests/**/*_perftest.cc",
    "*/tests/**/*_perftest.cpp",
    "*/tests/**/*_perf.cc",
    "*/tests/**/*_perf.cpp",
    "*/tests/**/*_benchmark.cc",
    "*/tests/**/*_benchmark.cpp",
    "*/tests/**/*_benchmarks.cc",
    "*/tests/**/*_benchmarks.cpp",
    "*/tests/**/*_fuzz.cc",
    "*/tests/**/*_fuzz.cpp",
    "*/tests/perf/*.cc",
    "*/tests/perf/*.cpp",
    "*/tests/unit/*.cc",
    "*/tests/unit/*.cpp",
    "*/tests/unit/*.h",
    "*/tests/unit/*.hpp",
    "*/tests/fuzz/*.cc",
    "*/tests/fuzz/*.cpp",
    "*/tests/integration/*.cc",
    "*/tests/integration/*.cpp",
    "*/tests/manual/*",
    # Any source under a ``tests/`` tree, for layouts without the
    # ``*_test.{cc,cpp}`` suffix convention.
    "*/tests/**/*.cc",
    "*/tests/**/*.cpp",
    "*/tests/**/*.cxx",
    "*/tests/**/*.h",
    "*/tests/**/*.hpp",
    "tests/**/*_test.cc",
    "tests/**/*_test.cpp",
    "tests/**/*_unittest.cc",
    "tests/**/*_unittest.cpp",
    "tests/**/*_perf.cc",
    "tests/**/*_perf.cpp",
    "tests/**/*_fuzz.cc",
    "tests/**/*_fuzz.cpp",
    "tests/perf/*.cc",
    "tests/perf/*.cpp",
    "tests/unit/*.cc",
    "tests/unit/*.cpp",
    "tests/unit/*.h",
    "tests/fuzz/*.cc",
    "tests/fuzz/*.cpp",
    "tests/manual/*",
    # Repo-rooted form of the ``*/tests/**`` block above.
    "tests/**/*.cc",
    "tests/**/*.cpp",
    "tests/**/*.cxx",
    "tests/**/*.h",
    "tests/**/*.hpp",
    # Test file suffixes outside a standard test directory.
    "*_test.cc",
    "*_test.cpp",
    "*_test.cxx",
    "*_test.h",
    "*_unittest.cc",
    "*_unittest.cpp",
    "*_perftest.cc",
    "*_perftest.cpp",
    "*_perf.cc",
    "*_perf.cpp",
    "*_benchmark.cc",
    "*_benchmark.cpp",
    "*_benchmarks.cc",
    "*_benchmarks.cpp",
    "*_fuzz.cc",
    "*_fuzz.cpp",
    # Port / example skeleton headers: documentation, never built.
    "*/port_example.h",
    "*/port/port_example.h",
    "*_example.h",
    "*_example.hpp",
    "*_example.cc",
    # Build output roots, in case the walker lets them in.
    "build/**",
    "*/cmake-build-*/**",
    "cmake-build-*/**",
    "*/_deps/**",
    "_deps/**",
    "*/out/build/**",
    "*/out/Debug/**",
    "*/out/Release/**",
    # Generated source files, wired in at build time.
    "moc_*.cpp",  # Qt MOC
    "moc_*.cc",
    "ui_*.h",  # Qt UIC
    "qrc_*.cpp",  # Qt RCC
    "qrc_*.cc",
    "*.moc",  # inline MOC includes
    "*.pb.cc",  # protoc generated
    "*.pb.h",
    "*.pb-c.c",  # protobuf-c
    "*.pb-c.h",
    "*.grpc.pb.cc",  # protoc-gen-grpc
    "*.grpc.pb.h",
    "*.capnp.c++",  # Cap'n Proto
    "*.capnp.h",
    "*.flatbuffers.h",
    "*_generated.h",  # FlatBuffers convention
    "*.tab.c",  # Bison / Yacc
    "*.tab.h",
    "*.yy.c",  # Flex / Lex
    "*_lex.cc",
    "*_wrap.cxx",  # SWIG
    "*_wrap.cpp",
    "*.cython.cpp",  # Cython
    # Vendored roots, C++ extensions (the ``.c`` / ``.h`` forms are below).
    "*/vendor/**/*.cc",
    "*/vendor/**/*.cpp",
    "*/vendor/**/*.cxx",
    "*/vendor/**/*.hpp",
    "*/vendor/**/*.hxx",
    "vendor/**/*.cc",
    "vendor/**/*.cpp",
    "vendor/**/*.cxx",
    "vendor/**/*.hpp",
    "*/third_party/**/*.cc",
    "*/third_party/**/*.cpp",
    "*/third_party/**/*.cxx",
    "*/third_party/**/*.hpp",
    "*/third_party/**/*.hxx",
    "third_party/**/*.cc",
    "third_party/**/*.cpp",
    "third_party/**/*.cxx",
    "third_party/**/*.hpp",
    "*/deps/**/*.cc",
    "*/deps/**/*.cpp",
    "*/deps/**/*.cxx",
    "*/deps/**/*.hpp",
    "deps/**/*.cc",
    "deps/**/*.cpp",
    "deps/**/*.cxx",
    "deps/**/*.hpp",
    "*/submodules/**",
    "submodules/**",
    "*/.deps/**",
    # ---- Rust / Cargo conventions ----------------------------------------
    # Build scripts are build files (``code_origin.is_build_file``).
    # Examples (run via `cargo run --example <name>`)
    "**/examples/*.rs",
    "**/examples/**/*.rs",
    "examples/*.rs",
    "examples/**/*.rs",
    # Benchmarks (run via `cargo bench`)
    "**/benches/*.rs",
    "**/benches/**/*.rs",
    "benches/*.rs",
    "benches/**/*.rs",
    # Integration tests (run via `cargo test`). ``**/`` needs a leading
    # directory, hence the bare repo-root forms.
    "**/tests/*.rs",
    "**/tests/**/*.rs",
    "tests/*.rs",
    "tests/**/*.rs",
    # Unit-test sibling modules (e.g. `src/foo/tests.rs`) are loaded by
    # `#[cfg(test)] mod tests;` and the Cargo test harness, not production imports.
    "**/src/**/tests.rs",
    # Binary targets (separate executables in a crate)
    "**/src/bin/*.rs",
    "**/src/bin/**/*.rs",
    # Fuzz targets (various layouts: fuzz/src/, fuzz_targets/, fuzz/fuzz_targets/)
    "**/fuzz/src/**/*.rs",
    "**/fuzz_targets/**/*.rs",
    "**/fuzz/fuzz_targets/**/*.rs",
    "fuzz/src/**/*.rs",
    "fuzz_targets/**/*.rs",
    "fuzz/fuzz_targets/**/*.rs",
    # Derive macro crates (proc-macro, consumed at compile time)
    "**/derive/src/*.rs",
    # Generated code
    "**/generated/**/*.rs",
    # Protocol buffer generated code
    "**/proto/**/*.rs",
    # ---- Go conventions --------------------------------------------------
    # Run by ``go test``, never imported.
    "*_test.go",
    # ``package main`` entry points.
    "*/main.go",
    "main.go",
    # Package documentation stubs holding only the package doc comment.
    "*/doc.go",
    "doc.go",
    "*/docs.go",
    "docs.go",
    # Generated code (stringer, protobuf, go-bindata, ``zz_generated*``).
    "*.gen.go",
    "*_gen.go",
    "*.pb.go",
    "*_string.go",
    "*zz_generated*.go",
    "*bindata.go",
    # ---- PHP conventions -------------------------------------------------
    # Lint and refactoring tools load their config by file name.
    "rector.php",
    "*/rector.php",
    "ecs.php",
    "*/ecs.php",
    ".php-cs-fixer.php",
    "*/.php-cs-fixer.php",
    ".php-cs-fixer.dist.php",
    "*/.php-cs-fixer.dist.php",
    # ---- JavaScript conventions ------------------------------------------
    # Bundles and minified artifacts are served to the browser, not imported.
    "*.bundle.js",
    "*.min.js",
    "*.bundle.mjs",
    # Generated browser-global scripts loaded by a ``<script>`` tag.
    "*/livereload/gen/*",
    "livereload/gen/*",
    "*/livereload/livereload.js",
    "livereload/livereload.js",
    # Go's WASM JS glue, embedded and loaded by the host, not imported.
    "*wasm_exec.js",
    # ---- Vendored / third-party C ----------------------------------------
    # A vendored C library is used within its own translation units and
    # maintained upstream, so flagging its internals is noise.
    "*/deps/**/*.c",
    "*/deps/**/*.h",
    "deps/**/*.c",
    "deps/**/*.h",
    "*/vendor/**/*.c",
    "*/vendor/**/*.h",
    "vendor/**/*.c",
    "vendor/**/*.h",
    "*/third_party/**/*.c",
    "*/third_party/**/*.h",
    "third_party/**/*.c",
    "third_party/**/*.h",
    # ---- JavaScript / TypeScript conventions -----------------------------
    # Test files, discovered by the runner via filename glob.
    "*.test.ts",
    "*.test.tsx",
    "*.test.js",
    "*.test.jsx",
    "*.test.mjs",
    "*.test.cjs",
    "*.test.mts",
    "*.test.cts",
    "*.spec.ts",
    "*.spec.tsx",
    "*.spec.js",
    "*.spec.jsx",
    "*.spec.mjs",
    "*.spec.cjs",
    "*.spec.mts",
    "*.spec.cts",
    "*/__tests__/*",
    "*/__mocks__/*",
    # Storybook stories — loaded by Storybook indexer via glob.
    "*.stories.ts",
    "*.stories.tsx",
    "*.stories.js",
    "*.stories.jsx",
    "*.stories.mdx",
    # Storybook config files are loaded by path (main/preview/manager),
    # not imported. A preview.ts outside .storybook/ stays flaggable.
    "*.storybook/main.ts",
    "*.storybook/main.tsx",
    "*.storybook/main.js",
    "*.storybook/main.jsx",
    "*.storybook/main.mdx",
    "*.storybook/preview.ts",
    "*.storybook/preview.tsx",
    "*.storybook/preview.js",
    "*.storybook/preview.jsx",
    "*.storybook/preview.mdx",
    "*.storybook/manager.ts",
    "*.storybook/manager.tsx",
    "*.storybook/manager.js",
    "*.storybook/manager.jsx",
    "*.storybook/manager.mdx",
    # Benchmarks — invoked by vitest/tinybench/bench scripts, not imported.
    "*.bench.ts",
    "*.bench.tsx",
    "*.bench.js",
    "*.bench.mjs",
    # Vitest workspace and shim files.
    "*vitest.workspace.*",
    "*vitest.shims.*",
    "*vitest.root.*",
    # @vscode/test-cli reads its config by this name from the working directory.
    *(f".vscode-test{ext}" for ext in _JS_TOOL_EXTS),
    *(f"*/.vscode-test{ext}" for ext in _JS_TOOL_EXTS),
    # Codegen / generated artifacts.
    "*.gen.ts",
    "*.gen.tsx",
    "*_generated.ts",
    "*_generated.tsx",
    "*.codegen.ts",
    "*/generated/*.ts",
    "*/generated/*.tsx",
    "*/generated/*.js",
    "*/__generated__/*",
    # Remix / React Router entry files. Path-only on purpose: the name is the
    # framework's alone, and a preview or sub-app is often run by a CLI whose
    # dependency another workspace declares, so no package.json names it.
    # Upgrade path: read app roots from ``react-router.config.*`` beside them.
    "*/entry.client.ts",
    "*/entry.client.tsx",
    "*/entry.server.ts",
    "*/entry.server.tsx",
    # ---- JVM (Java + Kotlin) conventions ---------------------------------
    # Module / package metadata files, which declare no importable symbols.
    "*/module-info.java",
    "module-info.java",
    "*/package-info.java",
    "package-info.java",
    # Gradle's build-logic project: its classes are used by name from
    # ``.gradle`` / ``.gradle.kts`` scripts, which the graph does not read.
    "buildSrc/**",
    "*/buildSrc/**",
    # Gradle / Maven test source sets. ``*Test`` / ``*Tests`` catch
    # project-specific source-set names without an allowlist.
    "*/src/test/java/*",
    "*/src/test/kotlin/*",
    "*/src/integrationTest/*",
    "*/src/it/*",
    "*/src/intTest/*",
    "*/src/e2eTest/*",
    "*/src/functionalTest/*",
    "*/src/smokeTest/*",
    "*/src/acceptanceTest/*",
    "*/src/jmh/*",
    "*/src/perfTest/*",
    "*/src/*Test/java/*",
    "*/src/*Tests/java/*",
    "*/src/*Test/kotlin/*",
    "*/src/*Tests/kotlin/*",
    # Repo-root variants (single-module project).
    "src/test/java/*",
    "src/test/kotlin/*",
    "src/integrationTest/*",
    "src/intTest/*",
    "src/*Test/java/*",
    "src/*Tests/java/*",
    # Test file suffixes outside a standard source set.
    "*Test.java",
    "*Tests.java",
    "*IT.java",
    "*ITCase.java",
    "*TestCase.java",
    "*FrayTest.java",
    "*Benchmark.java",
    "*Spec.java",
    "*Specification.java",
    "*Test.kt",
    "*Tests.kt",
    "*IT.kt",
    "*Spec.kt",
    "*Specification.kt",
    # Generated source roots (Gradle, Maven, KAPT, KSP, AOT).
    "*/build/generated/*",
    "*/build/generated-src/*",
    "*/target/generated-sources/*",
    "*/target/generated-test-sources/*",
    "*/build/generated/source/kapt/*",
    "*/build/generated/source/kaptKotlin/*",
    "*/build/generated/source/ksp/*",
    "*/build/generated/aotSources/*",
    # Generated-name suffixes that have unambiguous tool ownership.
    "*_Generated.java",
    "*$Generated.java",
    "*MapperImpl.java",  # MapStruct compile-time impl
    "*Dagger*.java",
    "*AutoValue_*.java",
    "*ServiceGrpc.java",
    "*OuterClass.java",  # protoc generated outer class
    "*$WrapperImpl.java",
    # ---- Dart / Flutter conventions ---------------------------------------
    # build_runner outputs are generated by name in ``code_origin``. Injectable's
    # DI config stays here only: as an origin the name is too often hand-written.
    "*.config.dart",
    # package:test / integration_test runners execute these directly; no
    # static importer exists. ``example/`` is pub.dev's showcase convention.
    "*_test.dart",
    "*/integration_test/*",
    "*/test_driver/*",
    "*/example/*.dart",
    # Run directly (``dart run``), never imported.
    "bin/*.dart",
    "*/bin/*.dart",
    "*/tool/*.dart",
    "*/benchmark/*.dart",
    # build_runner wires lib/builder.dart in via build.yaml, not imports.
    "*/lib/builder.dart",
    # ---- Elixir / Mix conventions -----------------------------------------
    # Read by path, never imported: the formatter and Credo read their config
    # files, Mix evaluates ``config/*.exs`` at boot, and data files under
    # ``priv/`` are loaded with ``Code.eval_file`` or ``File.read!``. A
    # ``*/x/*`` glob misses a root-level ``x/``, so root and nested (umbrella
    # ``apps/<app>/``) forms both need an entry. ``priv/repo/seeds.exs`` and
    # migrations are already covered by ``*seed*`` and ``*migrations*``.
    ".formatter.exs",
    "*/.formatter.exs",
    ".credo.exs",
    "*/.credo.exs",
    "config/*.exs",
    "*/config/*.exs",
    "priv/*.exs",
    "*/priv/*.exs",
)

# Type annotations a JVM framework finds the class by and instantiates. One
# table for the export pass (prefix match, through ``_FRAMEWORK_DECORATORS``)
# and the file pass (``jvm_reachability``, exact match).
JVM_REGISTERING_TYPE_ANNOTATIONS: frozenset[str] = frozenset({
    # Spring and Spring Boot
    "Component", "Service", "Repository", "Controller", "RestController", "Configuration",
    "ControllerAdvice", "RestControllerAdvice", "SpringBootApplication",
    "SpringBootConfiguration", "EnableAutoConfiguration", "AutoConfiguration",
    "ManagementContextConfiguration", "TestConfiguration", "TestComponent", "Configurable",
    "Endpoint", "RestControllerEndpoint", "WebEndpoint", "ServletEndpoint",
    "ControllerEndpoint", "EndpointWebExtension", "EndpointJmxExtension",
    "JsonComponent", "JacksonComponent", "JsonMixin", "JacksonMixin",
    "GrpcService", "GrpcAdvice", "RepositoryRestController", "RepositoryRestResource",
    "BasePathAwareController", "FeignClient", "WebMvcTest", "DataJpaTest",
    # Jakarta EE, CDI, JAX-RS, JAX-WS, WebSocket, JSF
    "Entity", "MappedSuperclass", "Embeddable", "Converter", "StaticMetamodel",
    "WebServlet", "WebFilter", "WebListener", "WebService", "WebServiceProvider", "Path",
    "Provider", "ApplicationPath", "PreMatching", "ApplicationScoped", "RequestScoped",
    "SessionScoped", "ConversationScoped", "ViewScoped", "Singleton", "Stateless",
    "Stateful", "MessageDriven", "Dependent", "Interceptor", "Decorator",
    "ServerEndpoint", "ClientEndpoint", "FacesConverter", "FacesValidator",
    "FacesComponent", "FacesRenderer", "FacesBehavior", "FacesBehaviorRenderer",
    "FlowScoped", "TransactionScoped", "ManagedBean",
    # Quarkus, Micronaut
    "QuarkusMain", "QuarkusTest", "QuarkusIntegrationTest", "NativeImageTest",
    "RegisterForReflection", "OpenApiFilter", "ConfigMapping", "Startup", "Unremovable",
    "MicronautApplication", "MicronautTest", "Factory", "Prototype", "EachBean",
    "EachProperty", "ServerFilter", "ClientFilter",
    # Plugin loaders: Google AutoService, Quartz jobs. Log4j's ``@Plugin`` and
    # PF4J's ``@Extension`` stay out: the export pass matches by prefix, and
    # those names start many unrelated annotations.
    "AutoService", "DisallowConcurrentExecution",
    "PersistJobDataAfterExecution",
    # Dagger, Hilt, Metro, Anvil, Glide; MapStruct and MyBatis
    "Module", "ContributesBinding", "ContributesTo", "ContributesIntoSet",
    "ContributesIntoMap", "ContributesMultibinding", "BindingContainer", "GlideModule",
    "Mapper",
    # JMH runs these by reflection; ``Benchmark`` sits on the methods.
    "State", "BenchmarkMode", "Benchmark",
})

# Type annotations matched by their whole name, on a class only
# (``jvm_reachability.is_named_bean``). As a prefix each starts unrelated
# annotations (``@NamedQuery``, ``@ModelAttribute``). A CDI ``@Named`` bean, or
# one of the ``@Model`` stereotype, is held by the container and reached from
# Faces pages by its name (``#{booking.next}``).
JVM_WHOLE_NAME_REGISTERING_ANNOTATIONS: frozenset[str] = frozenset({"Named", "Model"})

# Method annotations a JVM framework dispatches to. A class declaring such a
# method is one the framework holds, so nothing names it in code.
JVM_HANDLER_ANNOTATIONS: frozenset[str] = frozenset({
    "EventListener", "TransactionalEventListener",
    "ApplicationModuleListener", "Scheduled", "Schedule", "JmsListener", "KafkaListener",
    "RabbitListener", "RabbitHandler", "SqsListener", "StreamListener", "PulsarListener",
    "Incoming", "ConsumeEvent", "OnOpen", "OnMessage", "RequestMapping", "GetMapping",
    "PostMapping", "PutMapping", "DeleteMapping", "PatchMapping", "MessageMapping",
    "SubscribeMapping", "QueryMapping", "MutationMapping", "SchemaMapping", "BatchMapping",
    "ExceptionHandler", "ServerExceptionMapper", "ServerRequestFilter",
    "ServerResponseFilter", "RouteFilter", "Route", "GET", "POST", "PUT", "DELETE", "PATCH",
    "HEAD", "OPTIONS", "ReadOperation", "WriteOperation", "DeleteOperation", "XxlJob",
    "JobWorker", "CommandHandler", "EventSourcingHandler", "QueryHandler", "ServiceActivator",
})

# A parameter annotation that makes the method an event observer (CDI ``@Observes``).
JVM_OBSERVER_PARAMETER_RE = re.compile(r"@(?:[\w.]+\.)?Observes(?:Async)?\b")

# Annotations whose bearing class registers the public types nested in it
# (``JacksonComponentModule`` adds each nested serializer and deserializer).
JVM_NESTED_TYPE_REGISTRARS: frozenset[str] = frozenset({"JsonComponent", "JacksonComponent"})

# Decorator patterns that indicate framework usage (route handlers, fixtures, etc.)
_FRAMEWORK_DECORATORS: tuple[str, ...] = (
    "pytest.fixture",
    "pytest.mark",
    # Unqualified ``from pytest import fixture`` form — the decorator text is
    # bare ``fixture``, which the dotted prefixes above never match.
    "fixture",
    # Flask
    "app.route",
    "blueprint.route",
    "bp.route",
    # FastAPI
    "router.get",
    "router.post",
    "router.put",
    "router.delete",
    "router.patch",
    "router.head",
    "router.options",
    "router.websocket",
    "app.get",
    "app.post",
    "app.put",
    "app.delete",
    "app.patch",
    "app.head",
    "app.options",
    "app.websocket",
    "app.middleware",
    "app.exception_handler",
    # asynccontextmanager / contextmanager — used as values
    # (e.g. FastAPI(lifespan=...)) rather than imported by name.
    "asynccontextmanager",
    "contextmanager",
    "contextlib.asynccontextmanager",
    "contextlib.contextmanager",
    # Django
    "admin.register",
    "receiver",
    # Celery / RQ task registration
    "app.task",
    "celery.task",
    "shared_task",
    # SQLAlchemy, imported bare: stored in the dialect compiler / event registry.
    "compiles",
    "listens_for",
    # Click CLI commands — registered with the parent group/command.
    "click.command",
    "click.group",
    # Typer — same shape.
    "typer.command",
    "typer.callback",
    # ---- JVM: types a framework instantiates (see the table above) ----
    *sorted(JVM_REGISTERING_TYPE_ANNOTATIONS),
    "Bean",
    # ---- JVM: lifecycle / event / scheduling / messaging callbacks --
    "PostConstruct",
    "PreDestroy",
    "EventListener",
    "TransactionalEventListener",
    "Scheduled",
    "Schedule",  # Quarkus
    "JmsListener",
    "KafkaListener",
    "RabbitListener",
    "SqsListener",
    "StreamListener",
    "Incoming",
    "Outgoing",
    "OnOpen",
    "OnClose",
    "OnMessage",
    "OnError",
    # OSGi lifecycle, called by the container via reflection.
    "Activate",
    "Deactivate",
    "Modified",
    "PactTestFor",
    "Pact",
    "Provides",
    "Binds",
    # Metro / Anvil: the generated graph constructs a contributed binding and
    # loads a contributed binding container, so nothing names either.
    # Glide: its annotation processor generates ``GeneratedAppGlideModule``,
    # which instantiates the annotated class. Nothing in source names it.
    # Compose previews, rendered by the IDE (prefix match covers
    # ``PreviewLightDark``, ``PreviewScreenSizes`` and the other presets).
    "Preview",
    # ---- JVM: test method markers -----------------------------------
    "Test",
    "ParameterizedTest",
    "RepeatedTest",
    "TestFactory",
    "TestTemplate",
    "BeforeAll",
    "AfterAll",
    "BeforeEach",
    "AfterEach",
    "Before",
    "After",
    "BeforeClass",
    "AfterClass",
    "DataProvider",
    "ArchTest",
    "Container",  # Testcontainers
    "DynamicTest",
    "JsonCreator",  # Jackson factory method — reflectively invoked
    "JsonProperty",
    "Mojo",  # Maven plugin entry
    "Goal",
    # ---- JVM: routing / HTTP-verb annotations -----------------------
    # Route handlers, invoked by the framework dispatcher.
    "RequestMapping",
    "GetMapping",
    "PostMapping",
    "PutMapping",
    "DeleteMapping",
    "PatchMapping",
    "MessageMapping",
    "SubscribeMapping",
    "ExceptionHandler",
    "InitBinder",
    "ModelAttribute",
    "GET",  # JAX-RS / Quarkus / Micronaut
    "POST",
    "PUT",
    "DELETE",
    "PATCH",
    "HEAD",
    "OPTIONS",
    "Route",
)

# Decorator *suffixes* that indicate framework registration whatever the
# receiver is named: ``@my_group.command("add")`` registers with a locally named
# Click group, so the trailing attribute is the signal, not the prefix.
_FRAMEWORK_DECORATOR_SUFFIXES: tuple[str, ...] = (
    ".command",
    ".group",
    ".callback",
    # ``.register`` is deliberately absent: ``_is_framework_registered`` also
    # has to cover the bare ``@register_x`` form, so it owns both.
    # Route decorators on a locally named app or router.
    ".route",
    ".get",
    ".post",
    ".put",
    ".delete",
    ".patch",
    ".head",
    ".options",
    ".websocket",
    ".middleware",
    ".exception_handler",
    # Startup/shutdown hooks (``@app.on_event("shutdown")``).
    ".on_event",
    # Celery apps under a non-``app``/``celery`` local name (``@worker.task``).
    ".task",
    # Django template tags and filters, invoked by name from templates.
    ".tag",
    ".filter",
    ".simple_tag",
    ".inclusion_tag",
)

# A dotted decorator (``@recv.attr`` or ``@recv.attr(...)``) is read as a
# registration: ``@nox.session``, ``@mcp.tool()``, ``@sub.handle(...)`` hand the
# function to an object that calls it later, and no list of receivers can keep
# up with every framework. The exceptions are decorators that only wrap the
# function and hand it back, so the decorated name still needs a caller.
# Matched on the first path segment (the module) ...
_PURE_WRAPPER_DECORATOR_MODULES: frozenset[str] = frozenset(
    {
        "functools",
        "typing",
        "typing_extensions",
        "contextlib",
        "abc",
        "dataclasses",
        "mock",
        "unittest",
    }
)
# ... or on the last one (``@prop.setter``, ``@functools.cached_property``).
_PURE_WRAPPER_DECORATOR_ATTRS: frozenset[str] = frozenset(
    {
        "setter",
        "getter",
        "deleter",
        "property",
        "staticmethod",
        "classmethod",
        "cached_property",
        "override",
        "deprecated",
    }
)

# Languages where having no importer is weak evidence. Every language whose import support is not
# "full" (Elixir, Scala, F# and the regex-tier resolvers), plus three whose file edges miss common
# live shapes: PHP computed includes (``require_once(__DIR__ . '/x.php')``), Ruby constants
# Zeitwerk autoloads, and Swift same-module types. Nothing without an edge can lift it; a language
# leaves this set when its resolver closes the gap.
_WEAK_RESOLVER_LANGUAGES: frozenset[str] = frozenset(
    tag for tag, tier in _LANG_REGISTRY.import_support_map().items() if tier != "full"
) | {"php", "ruby", "swift"}

# Languages whose idiom is a static holder class the call site never names,
# because it names only the member (C# extension methods, VB.NET Modules). A
# set so widening it is a deliberate act.
_CONTAINER_USE_LANGUAGES: frozenset[str] = frozenset({"csharp", "vbnet"})

# Languages where most values write no type, so a call on one is the ordinary way to run
# a function: one that writes its name counts as a use of it.
_OPEN_CALL_USE_LANGUAGES: frozenset[str] = frozenset({"gdscript"})

# Languages whose files are run, never imported: a directory holding only these
# (a ``docker/`` folder of Dockerfiles and an entrypoint script) is not a package
# anything could import.
_RUN_NOT_IMPORTED_LANGUAGES: frozenset[str] = frozenset({"dockerfile", "makefile", "shell"})

# Files that run, build or ship what they name by path: CI workflows, build
# files (``code_origin.is_build_file``), task files, package manifests, shell
# scripts and server-rendered views. A file named there is executed, packaged
# or served (a Razor view's ``<script src="~/js/site.js">``), which is a use,
# not a mention.
_RUNNER_FILE_NAMES: frozenset[str] = frozenset(
    {
        "Dockerfile",
        "Jenkinsfile",
        "Procfile",
        "tox.ini",
        "pyproject.toml",
        "setup.cfg",
        "package.json",
        "bundleconfig.json",  # ASP.NET's bundler: the scripts each bundle is built from
        ".gitlab-ci.yml",
        ".pre-commit-config.yaml",
    }
)
_RUNNER_DIRS: tuple[str, ...] = (".github/workflows/", ".circleci/", ".buildkite/")
#: Razor views, and the comments in one: what they hold is not rendered.
VIEW_SUFFIXES: tuple[str, ...] = (".cshtml", ".razor")
VIEW_COMMENT = re.compile(rb"@\*(?:.*?\*@|.*)|<!--(?:.*?-->|.*)", re.DOTALL)
_RUNNER_SUFFIXES: tuple[str, ...] = (
    ".sh",
    ".bash",
    ".ps1",
    ".bat",
    ".cmd",
    ".dockerfile",
    *VIEW_SUFFIXES,
)
# Tool configs that load files they name under a load key (below): the JS
# tool configs above and the changesets config.
_TOOL_CONFIG_PATHS: tuple[str, ...] = ("/.changeset/config.json",)
# The keys under which a tool config names a file it loads: a test runner's
# setup files, a bundler's entries, a docs site's sidebars, the changesets
# changelog module. A path under any other key (``coverage.exclude``,
# ``ignores``) or in a comment is not loaded.
_TOOL_CONFIG_LOAD_KEYS: tuple[str, ...] = (
    *TEST_SETUP_KEYS,
    "entry",
    "entryPoints",
    "input",
    "sidebarPath",
    "changelog",
)


def is_tool_config(path: str) -> bool:
    """Whether *path* is a tool config that loads the files its load keys name."""
    name = path.rpartition("/")[2]
    return any(fnmatch.fnmatchcase(name, p) for p in _JS_TOOL_CONFIG_PATTERNS) or (
        f"/{path}".endswith(_TOOL_CONFIG_PATHS)
    )


def is_runner_file(path: str) -> bool:
    """Whether *path* is a file that runs or ships the files it names."""
    name = path.rpartition("/")[2]
    return (
        name in _RUNNER_FILE_NAMES
        or is_build_file(path)
        or name.startswith("Dockerfile")
        or name.endswith(_RUNNER_SUFFIXES)
        or any(f"/{d}" in f"/{path}" for d in _RUNNER_DIRS)
    )


# Languages whose imports name a namespace, never a file, so a file no edge
# reaches is not evidence that nothing uses it: a same-namespace ``new T()``
# needs no ``using``, and one ``using`` stands for every file of the namespace.
_NAMESPACE_IMPORT_LANGUAGES: frozenset[str] = frozenset({"csharp"})

# Languages whose symbols the preprocessor reaches without naming them: a
# ``typedef struct _X {...} X`` tag used only through ``X``, a function called
# through a ``#define`` alias or a ``##``-pasted name, an icall table entry.
_PREPROCESSED_LANGUAGES: frozenset[str] = frozenset({"c", "cpp", "objectivec"})
# Languages that use a type from its own package by its bare name, with no
# import, so a symbol's name written in another code file is taken as a use.
_BARE_NAME_USE_LANGUAGES: frozenset[str] = frozenset({"java", "kotlin", "scala"})

# Annotations whose *argument* is the signal (``@SuppressWarnings("unused")``),
# matched against the raw decorator text rather than its base name. The third
# field asks for a whole quoted argument, case-insensitive: Kotlin writes both
# ``unused`` and ``UNUSED``, and ``UNUSED_PARAMETER`` / ``UNUSED_VARIABLE``
# silence a warning inside the body, not one about the declaration.
_DELIBERATELY_UNUSED_ANNOTATIONS: tuple[tuple[str, str, bool], ...] = (
    ("SuppressWarnings", "unused", False),
    ("Suppress", "unused", True),
)

# Inner class names a framework reads off the class that declares them, so no
# code ever names them. Python: the ``class Meta`` options block that Django
# models and forms, DRF serializers, marshmallow and factory_boy read through
# their metaclass, and the ``class Config`` block pydantic models and settings
# read the same way (v1, still honoured by v2, and SQLModel). Keyed by
# language; matched only on a nested class, whatever the outer class extends:
# telling a pydantic model apart needs its bases, which the symbol does not
# carry, so a plain class's unused inner ``Config`` goes unreported too.
_FRAMEWORK_INNER_CLASS_NAMES: dict[str, frozenset[str]] = {
    "python": frozenset({"Meta", "Config"}),
}

# Inner class names a framework reads only in a module that imports it, so the
# name alone is not enough: Graphene's ``Mutation`` metaclass reads ``class
# Arguments`` as the field's arguments, but ``Arguments`` is a common class
# name elsewhere. Keyed by language, then inner name to the top-level packages
# one of which the declaring file must import. Ceiling: a mutation module that
# reaches Graphene only through a local base class, with no ``graphene``
# import of its own, stays reported; reading the outer class's bases would
# lift that.
_IMPORT_GATED_INNER_CLASS_NAMES: dict[str, dict[str, frozenset[str]]] = {
    "python": {"Arguments": frozenset({"graphene"})},
}


# Default dynamic patterns (plugins, handlers, etc.)
_DEFAULT_DYNAMIC_PATTERNS: tuple[str, ...] = (
    "*Plugin",
    "*Handler",
    "*Adapter",
    "*Middleware",
    "*Mixin",
    "*Command",
    "register_*",
    "on_*",
    # Common route/view patterns
    "*_view",
    "*_endpoint",
    "*_route",
    "*_callback",
    "*_signal",
    "*_task",
)

# Top-level directories that are NOT packages (config, CI, docs, metadata). The
# zombie-package detector treats every first path segment as a candidate.
_NEVER_PACKAGE_DIRS: frozenset[str] = frozenset(
    {
        ".github",
        ".gitlab",
        ".vscode",
        ".idea",
        ".aspire",
        ".config",
        ".devcenter",
        ".devcontainer",
        ".husky",
        ".changeset",
        ".azure",
        ".azuredevops",
        ".circleci",
        ".buildkite",
        ".cargo",
        ".yarn",
        "docs",
        "doc",
        "documentation",
        "examples",
        "scripts",
        "assets",
        "static",
        "public",
        "tests",
        "test",
        "benches",
        "bench",
        "fuzz",
    }
)


# Project files that declare a .NET package. Globs, so they cannot sit in the
# registry's exact-name manifest list (see ``ingestion/package_roots.py``).
_PROJECT_FILE_SUFFIXES: tuple[str, ...] = (".csproj", ".fsproj", ".vbproj")


# Path segments that indicate test fixture / sample data directories.
_FIXTURE_PATH_SEGMENTS: tuple[str, ...] = (
    "fixture",
    "fixtures",
    "testdata",
    "test_data",
    "sample_repo",
    "mock_data",
    "test_assets",
)


# JSX namespace types, referenced implicitly by every JSX expression rather
# than imported. Kept small: anything broader risks masking unused exports.
_TS_JSX_NAMESPACE_TYPES: frozenset[str] = frozenset(
    {
        "IntrinsicElements",
        "IntrinsicAttributes",
        "IntrinsicClassAttributes",
        "Element",
        "ElementType",
        "ElementClass",
        "ElementAttributesProperty",
        "ElementChildrenAttribute",
        "LibraryManagedAttributes",
    }
)


@lru_cache(maxsize=8)
def _never_flag_regex(patterns: tuple[str, ...]) -> re.Pattern[str]:
    """Compile *patterns* into one alternation regex equivalent to fnmatch.

    One pre-normcased alternation keeps ``fnmatch`` semantics at one regex
    match per node instead of one ``fnmatch`` call per (node, pattern).
    """
    return re.compile("|".join(fnmatch.translate(os.path.normcase(p)) for p in patterns))


@lru_cache(maxsize=8)
def _never_flag_suffix_index(
    patterns: tuple[str, ...],
) -> tuple[re.Pattern[str] | None, dict[str, re.Pattern[str]], tuple[int, ...]]:
    """Split *patterns* into suffix-keyed buckets that can be skipped wholesale.

    In one alternation every branch is tried and most begin ``.*``, so each
    scans the whole path.

    The filter is sound because ``fnmatch.translate`` ends *each* alternative
    with ``\\Z`` (before Python 3.14) or ``\\z`` (Python 3.14+), and the join
    keeps that per-branch (``(?s:A)\\Z|(?s:B)\\Z`` or
    ``(?s:A)\\z|(?s:B)\\z``), so every branch has to match the whole string.
    A pattern whose text after its last ``*`` is the literal ``S`` can
    therefore only match a path ending in ``S``: testing it against a path
    that does not end in ``S`` is wasted work, never a dropped match. Patterns
    ending in ``*`` constrain nothing at the tail and stay in one always-tried
    group.

    Branches keep their translated form, so ``fnmatch``'s atomic groups
    behave as in the single alternation; order is irrelevant to a boolean.

    Returns ``(always_tried_regex_or_None, {suffix: regex}, suffix_lengths)``.
    """
    always: list[str] = []
    by_suffix: dict[str, list[str]] = {}
    for pattern in patterns:
        norm = os.path.normcase(pattern)
        # No pattern in the set uses ``?`` or a character class (checked by
        # test_never_flag_suffix_index_covers_pattern_shapes), so the text
        # after the last ``*`` is a plain literal tail.
        suffix = norm.rsplit("*", 1)[-1]
        translated = fnmatch.translate(norm)
        if suffix:
            by_suffix.setdefault(suffix, []).append(translated)
        else:
            always.append(translated)
    compiled = {s: re.compile("|".join(v)) for s, v in by_suffix.items()}
    return (
        re.compile("|".join(always)) if always else None,
        compiled,
        tuple(sorted({len(s) for s in compiled})),
    )


# Without a checkout we cannot inspect library licenses. Keep the historical
# C/C++ shelf exemptions for those callers, including their exact suffixes.
_PATH_ONLY_PATTERNS = (
    *_NEVER_FLAG_PATTERNS,
    "*/external/**/*.c",
    "*/external/**/*.h",
    "*/external/**/*.cc",
    "*/external/**/*.cpp",
    "*/external/**/*.cxx",
    "*/external/**/*.hpp",
    "*/external/**/*.hxx",
    "external/**/*.c",
    "external/**/*.h",
    "external/**/*.cc",
    "external/**/*.cpp",
    "external/**/*.cxx",
    "external/**/*.hpp",
    "*/extern/**/*.c",
    "*/extern/**/*.h",
    "*/extern/**/*.cc",
    "*/extern/**/*.cpp",
    "*/extern/**/*.hpp",
    "extern/**/*.c",
    "extern/**/*.h",
    "extern/**/*.cc",
    "extern/**/*.cpp",
    "*/contrib/**/*.c",
    "*/contrib/**/*.h",
    "*/contrib/**/*.cc",
    "*/contrib/**/*.cpp",
    "*/contrib/**/*.cxx",
    "*/contrib/**/*.hpp",
    "contrib/**/*.c",
    "contrib/**/*.h",
    "contrib/**/*.cc",
    "contrib/**/*.cpp",
)


@lru_cache(maxsize=131072)
def never_flag_match(path: str, *, path_only: bool = True) -> bool:
    """Memoized never-flag match for the default pattern set.

    Path-only callers also apply the historical library-shelf globs. The pattern
    set is a module constant, so process-wide memoization is sound; several
    detector passes ask about the same node ids.
    """
    norm = os.path.normcase(path)
    always, by_suffix, suffix_lengths = _never_flag_suffix_index(
        _PATH_ONLY_PATTERNS if path_only else _NEVER_FLAG_PATTERNS
    )
    if always is not None and always.match(norm):
        return True
    for length in suffix_lengths:
        if length > len(norm):
            break
        bucket = by_suffix.get(norm[-length:])
        if bucket is not None and bucket.match(norm):
            return True
    return False


def is_prose(path: str) -> bool:
    """Whether *path* is an indexed text that writes a name without using it.

    Not MDX, which renders components it never imports. Plain text and
    reStructuredText are not indexed; the second is read for the names in it
    (``_unread_texts``), so a change to it can move a finding.
    """
    suffix = os.path.splitext(path)[1].lower()
    return suffix != ".mdx" and _LANG_REGISTRY.from_extension(suffix) in {"markdown", "asciidoc"}


def never_flag_path(path: str, repo_root: os.PathLike[str] | None = None) -> bool:
    """The never-flag globs, plus vendored, generated, build and migration files by path.

    A copied library or a generator's output is not this repository's to
    delete, whatever its importers look like, a build tool runs a build file
    by its name, and a migration runner loads its scripts from their
    directory, so neither has an importer by design.
    """
    return (
        never_flag_match(path, path_only=repo_root is None)
        or is_vendored_or_generated_path(path, repo_root=repo_root)
        or is_build_file(path)
        or is_migration_path(path)
    )


def _is_fixture_path(path: str) -> bool:
    """Return True if path is under a test fixture / sample data directory."""
    path_lower = path.lower().replace("\\", "/")
    for seg in _FIXTURE_PATH_SEGMENTS:
        if f"/{seg}/" in path_lower or path_lower.startswith(f"{seg}/"):
            return True
    return False
