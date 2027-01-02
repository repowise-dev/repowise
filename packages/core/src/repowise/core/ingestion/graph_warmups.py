"""Per-language warmup hooks that run before the graph-import phase.

Some languages (notably C# / .NET) need an expensive one-time index
built before any per-file import can be resolved. When that build runs
lazily on first import resolution, the progress bar appears frozen for
many minutes mid-phase and the cost is silently absorbed into
``graph.imports`` timing — making it indistinguishable from real
import-resolution work.

This module gives each language a place to declare a *warmup* function
that runs in its own phase event (``graph.<lang>_index``), before the
``graph.imports`` loop starts. Warmups are gated on whether any
parsed file actually uses the language, so a Python-only repo never
pays a Java index cost.

Adding a new language's warmup is one entry in :data:`_WARMUPS`.
Implementations live in the language's resolver subpackage so this
module stays language-agnostic.
"""

from __future__ import annotations

import contextlib
import fnmatch
import posixpath
import re
import tomllib
from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, Any

import structlog

from repowise.core.config_text import load_toml

from ..entry_candidacy import is_header
from .extractors.synthetic_symbols.cpp_macros import _code_only
from .languages.specs.cpp import INCLUDE_FRAGMENT_EXTENSIONS

if TYPE_CHECKING:
    from .models import ParsedFile
    from .resolvers import ResolverContext


# A warmup receives the resolver context and returns nothing. It may
# cache its result on ``ctx`` (the resolvers already use a per-context
# attribute cache); the dispatcher does not inspect the return value.
Warmup = Callable[["ResolverContext"], None]

# Paths the export-macro rescan reads. Include fragments belong here: a
# template implementation in a .inl carries the same project export macro as
# the header that declares it, and missing it leaves the symbol marked
# non-exported, which is what the dead-code pass then acts on.
_CPP_MACRO_SCAN_EXTS: tuple[str, ...] = (
    ".h", ".hpp", ".hxx", ".hh", ".h++", ".inc",
    ".c", ".cc", ".cpp", ".cxx", ".c++",
    *sorted(INCLUDE_FRAGMENT_EXTENSIONS),
)


def _stamp_entry(graph: Any, parsed_files: dict, path: str, *, starts: bool = True) -> None:
    """Stamp an entry on both the graph node and ``FileInfo``.

    The node flag feeds dead code, ``FileInfo`` the entry-point list and tour.
    A test file only becomes a reachability root: a runner loads it, but no
    reader enters the system there. Nor does one whose start is empty
    (*starts* False): a Go library built with ``func main() {}``.
    """
    node = graph.nodes.get(path) if graph is not None else None
    info = getattr(parsed_files.get(path), "file_info", None)
    is_test = bool((node or {}).get("is_test") or getattr(info, "is_test", False))
    flag = "is_entry_point" if starts and not is_test else "is_reachability_root"
    if node is not None:
        node[flag] = True
    if info is not None:
        setattr(info, flag, True)


def _is_android_test_project(plugins: frozenset[str]) -> bool:
    """Whether a Gradle module applies ``com.android.test``, directly or through
    a version-catalog alias (``android.test``) or a convention plugin named for
    it (``nowinandroid.android.test``)."""
    return any(p == "android.test" or p.endswith(".android.test") for p in plugins)


def _default_package_definers(graph: Any, index: Any, names: set[str]) -> set[str]:
    """JVM files outside every package that define a top-level class in *names*."""
    found: set[str] = set()
    for path in list(graph.nodes()):
        if not str(path).endswith((".java", ".kt")) or index.package_for_file(path):
            continue
        for succ in graph.successors(path):
            sym = graph.nodes[succ]
            if (
                sym.get("node_type") == "symbol"
                and sym.get("name") in names
                and not sym.get("parent_name")
                and graph.edges[path, succ].get("edge_type") == "defines"
            ):
                found.add(path)
    return found


def _warmup_jvm(ctx: ResolverContext) -> None:
    from .resolvers.jvm_workspace import get_or_build_jvm_index, resource_class_names

    index = get_or_build_jvm_index(ctx)
    graph = getattr(ctx, "graph", None)
    if graph is None:
        return

    # Collect every FQN that is reached by a *resource* mechanism the
    # graph cannot see: META-INF/services lines, JPMS ``provides ... with``
    # directives (both merged into ``index.services``), and Spring Boot
    # autoconfig imports (Boot-2 ``spring.factories``, Boot-3 ``.imports``).
    # Stamp the defining file node a reachability root so the
    # unreachable-file pass treats it as live without a per-language
    # check on every node.
    entry_fqns: set[str] = set()
    for impls in index.services.values():
        entry_fqns.update(impls)
    for fqns in index.autoconfig_imports.values():
        entry_fqns.update(fqns)
    # Classes a Gradle build script names (plugin ``classname``,
    # ``implementationClass``, ``mainClass``) and loads by reflection.
    from .resolvers.jvm_gradle import build_script_class_names

    entry_fqns.update(build_script_class_names(ctx))
    # Classes a main resource file names for a framework to load (Hibernate,
    # H2 aliases, MyBatis type handlers, P6Spy).
    entry_fqns.update(resource_class_names(ctx))

    # A nested class (``Outer$Factory``) lives in its outer class's file.
    root_paths = {
        path for fqn in entry_fqns for path in index.files_for_fqn(fqn.partition("$")[0])
    }
    # A bare name is a default-package class, which the index does not key.
    if bare := {n for n in entry_fqns if "." not in n}:
        root_paths.update(_default_package_definers(graph, index, bare))
    for path in root_paths:
        node = graph.nodes.get(path)
        if node is not None:
            node["is_reachability_root"] = True

    # Stamp every JVM source file under a non-``main`` Gradle source-set
    # (``testFixtures``, ``integrationTest``, ``javaPoet``, ``jcstress``,
    # ``jmh``, ``benchmarks``, …) as ``is_never_flag``. Gradle declares
    # these as first-class source sets that the build runs through their
    # own tasks; from a "source-imported by main code" perspective they
    # always look orphan. The build-script-discovered list generalises
    # beyond the hardcoded never-flag globs and picks up arbitrary
    # repo-defined names (Caffeine's ``javaPoet`` and ``jcstress`` are
    # not Gradle-builtin conventions). The check uses the workspace
    # source-set ``src_dirs`` discovered by ``jvm_gradle.py``. Every source
    # set of an Android test module (benchmarks, baseline profiles) counts:
    # the instrumentation runner runs its ``main`` too.
    try:
        from .resolvers.jvm_gradle import get_or_build_jvm_gradle_index

        gradle_index = get_or_build_jvm_gradle_index(ctx)
    except Exception:
        gradle_index = None

    if gradle_index is not None:
        non_main_prefixes: list[str] = []
        for project in gradle_index.projects.values():
            base = project.root_dir.rstrip("/")
            android_test = _is_android_test_project(project.plugins)
            for ss in project.source_sets.values():
                if ss.is_main and not android_test:
                    continue
                for src_dir in ss.src_dirs:
                    prefix = f"{base}/{src_dir}/" if base else f"{src_dir}/"
                    non_main_prefixes.append(prefix)
        if non_main_prefixes:
            for node_name in list(graph.nodes()):
                s = str(node_name)
                if not (s.endswith(".java") or s.endswith(".kt")):
                    continue
                if any(s.startswith(p) for p in non_main_prefixes):
                    nd = graph.nodes.get(node_name)
                    if nd is not None:
                        nd["is_never_flag"] = True

    # Stamp qualifying JVM source files in publishing modules as package_export.
    # A module publishes if:
    # 1. Gradle: applies java-library or maven-publish (or java-library.*) and not application.
    # 2. Maven: packaging is jar.
    # If the module defines a module-info.java, only files in packages it exports qualify.
    # Test files and pom aggregators never qualify.
    parsed = getattr(ctx, "parsed_files", None) or {}
    repo_path = getattr(ctx, "repo_path", None)
    snapshot = getattr(ctx, "walk_snapshot", None)
    jpms_exports = getattr(index, "jpms_exports", {})

    def _qualifies(path: str, mod_dir: str) -> bool:
        pf = parsed.get(path)
        if pf is not None and getattr(pf.file_info, "is_test", False):
            return False
        if path.endswith(("module-info.java", "package-info.java")):
            return False
        if mod_dir in jpms_exports:
            pkg = index.package_for_file(path)
            if not pkg or pkg not in jpms_exports[mod_dir]:
                return False
        return True

    # 1. Gradle publishing modules
    if gradle_index is not None:
        from .resolvers.jvm_gradle import is_publishing_gradle_project

        for project in gradle_index.projects.values():
            if not is_publishing_gradle_project(project):
                continue
            base = project.root_dir.rstrip("/")
            mod_dir = project.root_dir.strip("/")
            if mod_dir == ".":
                mod_dir = ""
            main_src_dirs: list[str] = []
            for ss in project.source_sets.values():
                if ss.is_main:
                    main_src_dirs.extend(ss.src_dirs)
            if not main_src_dirs:
                main_src_dirs = ["src/main/java", "src/main/kotlin"]

            prefixes = [f"{base}/{sd}/" if base else f"{sd}/" for sd in main_src_dirs]
            for path in parsed:
                if (
                    (path.endswith(".java") or path.endswith(".kt"))
                    and any(path.startswith(p) for p in prefixes)
                    and _qualifies(path, mod_dir)
                ):
                    node = graph.nodes.get(path)
                    if node is not None:
                        node["package_export"] = True

    # 2. Maven publishing modules
    if repo_path is not None:
        from pathlib import PurePosixPath

        from repowise.core.fs_walk import glob_via

        pom_paths = [
            p
            for p in glob_via(
                snapshot, repo_path, "pom.xml", prune_nested_git=ctx.prune_nested_git
            )
            if p.is_file()
        ]
        if pom_paths:
            try:
                from .external_systems.maven_model import load_maven_reactor

                reactor = load_maven_reactor(repo_path, pom_paths)
                for proj in reactor.projects:
                    if proj.packaging.lower() == "jar":
                        pom_parent = PurePosixPath(proj.manifest).parent
                        mod_dir = "" if str(pom_parent) == "." else str(pom_parent).strip("/")
                        prefix = f"{mod_dir}/src/main/" if mod_dir else "src/main/"
                        for path in parsed:
                            if (
                                (path.endswith(".java") or path.endswith(".kt"))
                                and path.startswith(prefix)
                                and _qualifies(path, mod_dir)
                            ):
                                node = graph.nodes.get(path)
                                if node is not None:
                                    node["package_export"] = True
            except Exception:
                pass


def _warmup_cpp(ctx: ResolverContext) -> None:
    """Build the C/C++ workspace index and propagate workspace-discovered
    export macros back into the graph.

    The parser runs before the warmup, so symbols on public headers that
    are tagged with a project-defined export macro (``LEVELDB_EXPORT``,
    ``SEASTAR_API``, …) land as ``is_exported_symbol=False``. We re-mark
    them here by reading each symbol's signature text and checking it
    against the workspace's discovered macro set. This keeps the parser
    stateless w.r.t. the workspace while still surfacing the right
    visibility on the graph nodes the dead-code analyzer reads.

    A second pass scans each translation unit for *registration-macro*
    markers — ``PYBIND11_MODULE``, ``REGISTER_OP``,
    ``RCLCPP_COMPONENTS_REGISTER_NODE``, ``BOOST_CLASS_EXPORT``,
    ``LLVMFuzzerTestOneInput``, ``Q_OBJECT``, ``__attribute__((constructor))``,
    ``[[gnu::retain]]`` / ``[[gnu::used]]`` and the like — and stamps
    ``is_reachability_root=True`` on the file node. These macros wire the file
    into a runtime registry at static-init time, so a static call edge
    will never exist; without this rescue, every such TU reads as
    ``unreachable_file``.
    """
    from .resolvers.cpp_workspace import get_or_build_cpp_index

    index = get_or_build_cpp_index(ctx)
    graph = getattr(ctx, "graph", None)
    if graph is None:
        return

    macros = index.project_export_macros
    parsed_files = getattr(ctx, "parsed_files", None) or {}

    if macros:
        _mark_cpp_exported_symbols(
            parsed_files, graph, macros, getattr(ctx, "source_map", None)
        )

    _mark_cpp_entry_point_files(parsed_files, graph, getattr(ctx, "source_map", None))
    _stamp_cpp_build_listed(ctx, graph, index)


# Tokens whose presence means the surrounding TU wires itself into a
# runtime registry at static-init time. Every match marks the file node
# as an entry point so the dead-code analyzer treats it as live.
_CPP_ENTRY_MARKERS = (
    "PYBIND11_MODULE",
    "PYBIND11_EMBEDDED_MODULE",
    "BOOST_PYTHON_MODULE",
    "NAPI_MODULE",
    "REGISTER_OP",
    "REGISTER_KERNEL_BUILDER",
    "BOOST_CLASS_EXPORT",
    "PLUGINLIB_EXPORT_CLASS",
    "RCLCPP_COMPONENTS_REGISTER_NODE",
    "LLVMFuzzerTestOneInput",
    "Q_OBJECT",
    "Q_GADGET",
    "Q_NAMESPACE",
    "QML_ELEMENT",
    "QML_NAMED_ELEMENT",
    "__attribute__((constructor))",
    "__attribute__((used))",
    "[[gnu::retain]]",
    "[[gnu::used]]",
    "JNI_OnLoad",
    # Unreal Engine modules register themselves via static init; the primary
    # game module macro marks where the game itself starts.
    "IMPLEMENT_MODULE",
    "IMPLEMENT_GAME_MODULE",
    "IMPLEMENT_PRIMARY_GAME_MODULE",
)

_CPP_ENTRY_MARKER_RE = re.compile("|".join(map(re.escape, _CPP_ENTRY_MARKERS)))
_UE_PRIMARY_MODULE_RE = re.compile(r"\bIMPLEMENT_PRIMARY_GAME_MODULE\s*\(")


def _mark_cpp_exported_symbols(
    parsed_files: dict,
    graph: Any,
    macros: frozenset[str],
    source_map: dict[str, bytes] | None,
) -> None:
    """Mark each symbol whose signature or written head names a project export macro."""
    marker = re.compile(r"(?<!\w)(?:" + "|".join(map(re.escape, sorted(macros))) + r")(?!\w)")
    marked = [
        sym_id
        for path, parsed in parsed_files.items()
        if path.endswith(_CPP_MACRO_SCAN_EXTS)
        for sym_id in _cpp_marked_symbols(path, parsed, marker, source_map)
    ]
    for node in filter(None, map(graph.nodes.get, marked)):
        node["is_exported_symbol"] = True
        if node.get("visibility") == "private":
            node["visibility"] = "public"


def _cpp_marked_symbols(
    path: str, parsed: Any, marker: re.Pattern[str], source_map: dict[str, bytes] | None
) -> list[str]:
    """Ids of *parsed*'s symbols whose signature, or function head as written, *marker* finds."""
    lines: list[str] | None = None
    found = []
    for sym in parsed.symbols:
        text = sym.signature or ""
        if sym.kind in ("function", "method"):
            if lines is None:
                lines = (_read_warmup_source(path, parsed, source_map) or "").splitlines()
            text += " " + _cpp_written_head(lines, sym)
        if marker.search(text):
            found.append(sym.id)
    return found


def _cpp_written_head(lines: list[str], sym: Any) -> str:
    """A function's source text before its name, from its first line.

    The parser blanks a head macro (``LUA_API int lua_gettop(..)``) before it
    reads the source, so the signature no longer holds it. Text before the
    last ``;``, brace or comment end is another declaration's or a comment's.
    """
    head = " ".join(lines[max(sym.start_line - 1, 0) : sym.start_line + 2])
    cut = re.search(rf"(?<!\w){re.escape(sym.name)}\s*\(", head)
    if cut is None:
        return ""
    return re.split(r"[;{}]|\*/", head[: cut.start()])[-1]


def _read_warmup_source(
    path: str,
    parsed: Any,
    source_map: dict[str, bytes] | None,
) -> str | None:
    """Text of *path* for a marker scan, preferring the bytes ingestion already read.

    None when the file is unavailable, which the callers treat as "no markers".
    """
    from .source_text import source_text

    abs_path = getattr(parsed.file_info, "abs_path", None) or ""
    return source_text(path, abs_path, source_map, errors="replace")


def _is_unreal_primary_game_module(path: str, src: str) -> bool:
    """True when non-header *path* contains an active IMPLEMENT_PRIMARY_GAME_MODULE call."""
    if "IMPLEMENT_PRIMARY_GAME_MODULE" not in src or is_header(path):
        return False
    return _UE_PRIMARY_MODULE_RE.search(_code_only(src)) is not None


def _mark_cpp_entry_point_files(
    parsed_files: dict,
    graph: Any,
    source_map: dict[str, bytes] | None = None,
) -> None:
    """Stamp TU file nodes carrying a registration marker as reachability roots."""
    for path, parsed in parsed_files.items():
        if parsed.file_info.language not in ("cpp", "c"):
            continue
        src = _read_warmup_source(path, parsed, source_map)
        if src is None or _CPP_ENTRY_MARKER_RE.search(src) is None:
            continue
        node = graph.nodes.get(path)
        if node is not None:
            node["is_reachability_root"] = True
        if _is_unreal_primary_game_module(path, src):
            _stamp_entry(graph, parsed_files, path)


_SWIFT_ENTRY_RE = None  # compiled lazily inside _warmup_swift


def _swift_owning_target(path: str, target_dirs: list[tuple[str, str]]) -> str:
    """Return an identifier for the Swift target owning *path*."""
    best = ""
    best_len = -1
    for name, prefix in target_dirs:
        if path.startswith(prefix) and len(prefix) > best_len:
            best = f"spm:{name}"
            best_len = len(prefix)
    if best:
        return best

    before, sep, inside = f"/{path}".rpartition("/Sources/")
    if sep:
        target_name, _, rest = inside.partition("/")
        if rest:
            return f"sources:{before.strip('/')}/{target_name}"
    return ""


def _warmup_swift(ctx: ResolverContext) -> None:
    """Stamp ``is_entry_point`` on Swift files carrying an entry attribute, and
    ``build_listed`` on the bridging headers Xcode projects name.

    ``@main`` / ``@UIApplicationMain`` / ``@NSApplicationMain`` mark the
    process entry type; no call edge ever points at it, so without the
    flag the app's actual starting point reads as unreachable.
    """
    import re

    global _SWIFT_ENTRY_RE
    if _SWIFT_ENTRY_RE is None:
        _SWIFT_ENTRY_RE = re.compile(
            r"^[^\S\n]*@(?:main|UIApplicationMain|NSApplicationMain)\b", re.MULTILINE
        )

    graph = getattr(ctx, "graph", None)
    parsed_files = getattr(ctx, "parsed_files", None) or {}
    source_map = getattr(ctx, "source_map", None)
    if graph is None:
        return
    # Not with the C/C++ stamps: a repo whose headers are all Objective-C runs
    # no C/C++ warmup. This one runs after it, so its reset keeps these.
    _stamp_xcode_bridging_headers(ctx, graph)
    swift_paths: list[str] = []
    attributed_paths: set[str] = set()
    for path, parsed in parsed_files.items():
        if parsed.file_info.language != "swift":
            continue
        swift_paths.append(path)
        src = _read_warmup_source(path, parsed, source_map)
        if src is None:
            continue
        if _SWIFT_ENTRY_RE.search(src):
            attributed_paths.add(path)

    for path in attributed_paths:
        parsed_files[path].file_info.is_entry_point = True
        parsed_files[path].file_info.is_application_main = True
        node = graph.nodes.get(path)
        if node is not None:
            node["is_entry_point"] = True
            node["is_application_main"] = True

    if attributed_paths:
        from pathlib import PurePosixPath

        from .resolvers.swift_spm import get_or_build_swift_targets

        swift_targets = (
            get_or_build_swift_targets(ctx)
            if getattr(ctx, "repo_path", None) is not None
            else {}
        )
        target_dirs = [
            (name, d.rstrip("/") + "/") for name, d in sorted(swift_targets.items())
        ]
        attributed_targets = {
            _swift_owning_target(path, target_dirs) for path in attributed_paths
        }

        for path in swift_paths:
            if path in attributed_paths:
                continue
            if (
                PurePosixPath(path).name == "App.swift"
                and _swift_owning_target(path, target_dirs) in attributed_targets
            ):
                parsed_files[path].file_info.is_entry_point = False
                node = graph.nodes.get(path)
                if node is not None:
                    node["is_entry_point"] = False


def _warmup_dotnet(ctx: ResolverContext) -> None:
    """Build the .NET project index, then mark every C# file of a project that
    ships a package as published, for the per-symbol public API flag
    (``analysis.public_api``).

    The package comes from the same reader dead code uses, so the two cannot
    disagree about what ships. A file belongs to its innermost project: a
    sample or test project nested in a library's folder ships nothing. With no
    readable project file nothing is stamped.
    """
    from ..analysis.published_packages import BuildFacts, dotnet_published, package_of
    from .resolvers.dotnet import get_or_build_index

    index = get_or_build_index(ctx)
    graph = getattr(ctx, "graph", None)
    if index is None or graph is None:
        return
    roots = dotnet_published(BuildFacts(repo_root=index.repo_path, dotnet_index=index))
    if not any(roots.values()):
        return
    parsed = getattr(ctx, "parsed_files", None) or {}
    for path, pf in parsed.items():
        if pf.file_info.language != "csharp":
            continue
        node = graph.nodes.get(path)
        if node is not None and package_of(path, roots):
            node["package_export"] = True


def _warmup_ruby(ctx: ResolverContext) -> None:
    """Mark each gem's entry file as published, for the per-symbol public API
    flag (``analysis.public_api``).

    A gem's front door is ``lib/<name>.rb`` beside its gemspec. Only the entry
    is stamped here, together with the ``lib`` root it sits in
    (``ruby_gem_lib``): the files it requires are not resolved yet, so
    ``stamp_public_api`` follows them once imports are. With no gemspec nothing
    is stamped.
    """
    from .resolvers.ruby import gem_entry_files

    graph = getattr(ctx, "graph", None)
    if graph is None:
        return
    for path, lib_root in gem_entry_files(ctx).items():
        node = graph.nodes.get(path)
        if node is not None:
            node["package_export"] = True
            node["ruby_gem_lib"] = lib_root


def _warmup_rust(ctx: ResolverContext) -> None:
    """Stamp Cargo ``[[bin]]``/``[[test]]``/``[[bench]]``/``[[example]]``
    targets that name an explicit ``path`` as live, so a file Cargo discovers
    only through the manifest (not convention) is not reported as dead (#2936).

    ``[[bin]]`` targets are entry points: cargo runs them directly. The other
    three are runner-loaded the same way a test file is, so they become
    reachability roots instead — the same "roots, not entry points" split the
    TypeScript warmup above makes for its own non-manifest entry paths.

    First, ``mod`` items a ``macro_rules!`` body declares join the imports of
    the files that call the macro, before any import is resolved.
    """
    from .resolvers.rust import add_macro_rules_mod_imports
    from .resolvers.rust_workspace import get_or_build_cargo_workspace_index

    try:
        add_macro_rules_mod_imports(ctx)
    except Exception as exc:  # the pass must not abort the build
        structlog.get_logger(__name__).debug("rust_macro_mods_failed", error=str(exc))
    index = get_or_build_cargo_workspace_index(ctx)
    if index is None:
        return
    graph = getattr(ctx, "graph", None)
    if graph is None:
        return
    parsed = getattr(ctx, "parsed_files", None) or {}
    for crate in index.crates:
        for path in crate.bin_paths:
            _stamp_entry(graph, parsed, path)
        for path in crate.reachability_root_paths:
            node = graph.nodes.get(path)
            if node is not None:
                node["is_reachability_root"] = True


def _warmup_php(ctx: ResolverContext) -> None:
    """Stamp the PHP files a tool loads with no importer as reachability roots.

    Composer's autoloader loads every file a ``composer.json`` lists in
    ``autoload.files`` on every run (a ``helpers.php`` of global functions),
    and PHPStan alone runs a type-test corpus (:mod:`.phpstan`).
    """
    from .composer import repo_composer_manifests
    from .phpstan import type_test_files

    graph = getattr(ctx, "graph", None)
    repo_path = getattr(ctx, "repo_path", None)
    if graph is None:
        return
    manifests = repo_composer_manifests(ctx)
    roots = {path for manifest in manifests for path in manifest.files}
    if repo_path is not None:
        parsed = getattr(ctx, "parsed_files", None) or {}
        source_map = getattr(ctx, "source_map", None)
        roots |= type_test_files(
            repo_path,
            manifests,
            (path for path, pf in parsed.items() if pf.file_info.language == "php"),
            lambda path: _read_warmup_source(path, parsed[path], source_map),
        )
    for path in roots:
        node = graph.nodes.get(path)
        if node is not None:
            node["is_reachability_root"] = True


def _warmup_go(ctx: ResolverContext) -> None:
    """Build the Go package index and stamp ``is_entry_point`` on every
    ``package main`` file declaring ``func main()``. Go's entry convention
    is semantic, not filename-based — ``cmd/task/task.go`` is as much a
    binary entry as ``cmd/release/main.go``, so the traverser's stem
    heuristic alone misses real binaries.

    Also stamps ``package_export`` on every file of each package a consumer
    outside the repo can import (:func:`exported_go_files`), the way the
    TypeScript warmup does for a ``package.json``'s published files, for the
    per-symbol public API flag (``analysis.public_api``).
    """
    from ..entry_candidacy import go_main_is_empty
    from .resolvers.go_workspace import _read_text, exported_go_files, get_or_build_go_index

    index = get_or_build_go_index(ctx)
    graph = getattr(ctx, "graph", None)
    parsed = getattr(ctx, "parsed_files", None) or {}
    for pkg in index.packages.values():
        for path in pkg.main_files:
            _stamp_entry(graph, parsed, path, starts=not go_main_is_empty(_read_text(ctx, path)))
    if graph is None:
        return
    for path in exported_go_files(index):
        node = graph.nodes.get(path)
        if node is not None:
            node["package_export"] = True


def _warmup_typescript(ctx: ResolverContext) -> None:
    """Build the TS workspace index and stamp every source file the
    workspace's ``package.json`` ``exports`` map resolves to as a
    reachability root. Without this, files reachable only through the package boundary
    (downstream npm consumers) read as ``in_degree==0`` and ship as
    unreachable findings.

    Files a ``package.json`` declares as where it starts (``bin``, ``main``,
    ``exports["."]``) are stamped on the parsed ``FileInfo`` too, as
    manifest entries: they are what the entry-point list ranks first. The
    other sources here stay graph-only, since they keep code alive without
    being anywhere a reader enters.
    """
    from .resolvers.ts_workspace import (
        find_grafana_plugin_targets,
        find_mdx_import_targets,
        find_npm_script_entry_targets,
        find_vitest_include_targets,
        get_or_build_ts_index,
    )

    index = get_or_build_ts_index(ctx)
    graph = getattr(ctx, "graph", None)
    if graph is None:
        return
    parsed = getattr(ctx, "parsed_files", None) or {}
    # Every file a ``package.json`` publishes, subpaths included, for the
    # per-symbol public API flag (``analysis.public_api``).
    for path in index.exports_entry_paths | index.manifest_entry_paths:
        node = graph.nodes.get(path)
        if node is not None:
            node["package_export"] = True
    for path in index.manifest_entry_paths:
        _stamp_entry(graph, parsed, path)
        pf = parsed.get(path)
        if pf is not None and getattr(pf, "file_info", None) is not None:
            pf.file_info.is_manifest_entry = True
    entry_paths: set[str] = set(index.exports_entry_paths) | index.manifest_entry_paths
    # MDX-only consumers (docs sites that import TSX components into
    # ``.mdx``) and custom vitest layouts (``runtime-tests/**``) — both
    # invisible to the TS parser, both real entry points.
    with contextlib.suppress(Exception):
        entry_paths |= find_mdx_import_targets(ctx)
    with contextlib.suppress(Exception):
        entry_paths |= find_vitest_include_targets(ctx)
    # Grafana plugin entry files (module.ts/js beside plugin.json or in src/).
    with contextlib.suppress(Exception):
        entry_paths |= find_grafana_plugin_targets(ctx)
    # ``package.json`` ``scripts.*`` references: benchmark / bench-runner /
    # rollup-input paths that ship as live code but are never imported
    # by the main entry graph.
    with contextlib.suppress(Exception):
        entry_paths |= find_npm_script_entry_targets(ctx)
    # Roots, not entry points: these keep code alive without being a front door.
    for path in entry_paths - index.manifest_entry_paths:
        node = graph.nodes.get(path)
        if node is not None:
            node["is_reachability_root"] = True


_FLUTTER_SHELL_DIRS = ("android/", "ios/", "linux/", "macos/", "windows/", "web/")


def _warmup_dart(ctx: ResolverContext) -> None:
    """Stamp Flutter platform-shell scaffolding as ``is_never_flag``.

    The ``android/`` / ``ios/`` / ``linux/`` / ``macos/`` / ``windows/`` /
    ``web/`` directories next to a ``pubspec.yaml`` are runner shells the
    ``flutter`` tool wires in at build time — no source import reaches
    them, so every MainActivity.kt / my_application.cc / win32_window.cpp
    reads as unreachable otherwise. A pure-Dart package has no shell
    directories, so the prefix test is a no-op there.
    """
    graph = getattr(ctx, "graph", None)
    if graph is None:
        return
    bases = [
        p[: -len("pubspec.yaml")]
        for p in getattr(ctx, "sorted_paths", ())
        if p.endswith("pubspec.yaml")
    ]
    if not bases:
        return
    prefixes = tuple(base + shell for base in bases for shell in _FLUTTER_SHELL_DIRS)
    parsed = getattr(ctx, "parsed_files", None) or {}
    for node_name in list(graph.nodes()):
        s = str(node_name)
        if s.startswith(prefixes):
            nd = graph.nodes.get(node_name)
            if nd is not None:
                nd["is_never_flag"] = True
            continue
        # Flutter flavor entrypoints (``flutter run -t lib/main_staging.dart``)
        # are prefix-shaped, which the traverser's exact/suffix entry-pattern
        # forms can't express — stamp them here instead.
        basename = s.rsplit("/", 1)[-1]
        if basename.startswith("main_") and basename.endswith(".dart"):
            _stamp_entry(graph, parsed, node_name)


def _warmup_godot(ctx: ResolverContext) -> None:
    """Stamp Godot engine-invoked entry points, and vendored ``addons/``.

    Two facts about a Godot project that the import graph cannot express, both
    read off its ini manifests.

    **Autoloads, the main scene and an addon's EditorPlugin are entry points.**
    Godot instantiates every ``[autoload]`` singleton before the first scene,
    boots into ``run/main_scene``, and loads an addon's ``plugin.cfg``
    ``script`` when the plugin is enabled. No source imports any of them by
    name (an autoload is reached through a global identifier the engine
    injects), so such a file has inbound edges from the manifest alone, and the
    unreachable-file pass would report the most load-bearing scripts in the
    project. See ``lightweight_imports/godot.py`` for why every import on one
    of these manifests is an execution start.

    Two deliberate imprecisions here. An autoload named by ``uid://`` rather
    than ``res://`` is unstamped when the uid names a scene, which has no
    ``.uid`` sidecar to map it (a uid naming a script resolves and is
    stamped). And a ``plugin.cfg`` script
    is stamped whether or not ``project.godot``'s ``[editor_plugins] enabled=``
    lists it: a checked-in but switched-off plugin is not dead code, it is
    off.

    **``addons/`` is vendored when a Godot project encloses it.** Godot has no
    package manager: a plugin is distributed by copying its ``addons/<name>/``
    tree into the consuming project, so ``addons/`` is a checked-in
    ``node_modules``. Its scripts are a third party's public API, reached by
    the editor or by the plugin's own scenes, and reporting them as dead is
    reporting on code the repo does not own.

    But the *publisher* of a plugin also keeps it in ``addons/``, and there the
    same tree is the entire product. The discriminator implemented here is
    whether a ``project.godot`` sits in an *ancestor* directory of the
    ``addons/`` tree, not whether the repo has one anywhere. On the corpus
    that exempts Pixelorama's 39 vendored scripts and spares dialogic's 264
    first-party ones, which matters because 97% of dialogic *is* ``addons/``.

    **Its known failure mode**, and it is not hypothetical: a publisher that
    ships a demo or test project at the repo root gets its own product
    never-flagged. dialogic escapes only because its single ``project.godot``
    is a CI fixture parked under ``.github/``. Two of the four corpus repos
    have no ``addons/`` at all, so the rule is really evidenced by n=2.

    The alternative rule, vendored unless the project declares a plugin entry
    for it, reaches the same verdict on both corpus repos. It differs only for
    a vendored plugin that is switched *off*, which ``[editor_plugins]
    enabled=`` would not list and which this treats as vendored anyway.
    """
    graph = getattr(ctx, "graph", None)
    if graph is None:
        return

    project_files: list[str] = []
    manifests: list[str] = []
    for p in getattr(ctx, "sorted_paths", ()):
        name = p.rsplit("/", 1)[-1]
        if name == "project.godot":
            project_files.append(p)
            manifests.append(p)
        elif name == "plugin.cfg":
            manifests.append(p)
    if not manifests:
        return

    from .resolvers.gdscript import resolve_gdscript_import

    parsed_files = getattr(ctx, "parsed_files", None) or {}
    for path in manifests:
        parsed = parsed_files.get(path)
        for imp in getattr(parsed, "imports", ()) or ():
            target = resolve_gdscript_import(imp.module_path, path, ctx)
            # An unresolved path comes back as an ``external:`` node the
            # resolver just minted. Flagging that says nothing about a file in
            # this repo, so only in-repo targets are stamped.
            if target is None or target not in ctx.path_set:
                continue
            _stamp_entry(graph, parsed_files, target)

    # A project root of "" (project.godot at the repo root) gives "addons/".
    # Keyed on project.godot only: a plugin.cfg is what marks an addon, not
    # what makes it someone else's.
    if not project_files:
        return
    addon_prefixes = tuple(p[: -len("project.godot")] + "addons/" for p in project_files)
    for node_name in list(graph.nodes()):
        if str(node_name).startswith(addon_prefixes):
            nd = graph.nodes.get(node_name)
            if nd is not None:
                nd["is_never_flag"] = True


# Map language tag → (phase-event name, warmup function). The phase
# name shows up in the CLI progress bar and in ``state.json`` timings.
#
# Note: ``typescript`` and ``javascript`` share a single warmup — the
# workspace index is derived from ``package.json`` files and is the
# same for both languages. The dispatcher registers under each tag so
# a JS-only repo still triggers the index build.
_WARMUPS: dict[str, tuple[str, Warmup]] = {
    "java": ("graph.jvm_index", _warmup_jvm),
    "kotlin": ("graph.jvm_index", _warmup_jvm),
    "csharp": ("graph.dotnet_index", _warmup_dotnet),
    "go": ("graph.go_index", _warmup_go),
    "rust": ("graph.rust_targets", _warmup_rust),
    "ruby": ("graph.ruby_gems", _warmup_ruby),
    "typescript": ("graph.ts_index", _warmup_typescript),
    "javascript": ("graph.ts_index", _warmup_typescript),
    "cpp": ("graph.cpp_index", _warmup_cpp),
    "c": ("graph.cpp_index", _warmup_cpp),
    "swift": ("graph.swift_entry", _warmup_swift),
    "php": ("graph.composer_files", _warmup_php),
    "dart": ("graph.dart_shells", _warmup_dart),
    # Registered under both tags: a repo of loose .gd scripts has no scenes,
    # and an addon distributed as scenes plus a project.godot may carry no
    # first-party .gd at all. Shared event name, and the warmup is a no-op
    # without a project.godot, so firing twice is harmless.
    "gdscript": ("graph.godot_project", _warmup_godot),
    "godot_resource": ("graph.godot_project", _warmup_godot),
}


def run_warmups(
    parsed_files: dict[str, ParsedFile],
    ctx: ResolverContext,
    progress: Any | None = None,
) -> None:
    """Run every registered warmup whose language appears in ``parsed_files``.

    Each warmup runs under its own ``on_phase_start`` / ``on_phase_done``
    pair so phase timings attribute the cost to the language rather
    than dropping it into ``graph.imports``.
    """
    present_langs: set[str] = {pf.file_info.language for pf in parsed_files.values()}
    # Languages that share an index (TS + JS, Java + Kotlin, C + C++) share
    # one warmup, and a warmup's stamps depend only on the context: it runs
    # once per context, however many of its languages are present or however
    # many times this is called on that context.
    done_warmups: set[Warmup] = getattr(ctx, "_warmups_run", None) or set()
    ctx._warmups_run = done_warmups  # type: ignore[attr-defined]
    for lang, (phase_name, warmup) in _WARMUPS.items():
        if lang not in present_langs or warmup in done_warmups:
            continue
        done_warmups.add(warmup)
        if progress is not None:
            progress.on_phase_start(phase_name, None)
        try:
            warmup(ctx)
        except Exception as exc:  # warmup failures must not abort the build
            structlog.get_logger(__name__).warning(
                "graph_warmup_failed",
                phase=phase_name,
                error=str(exc),
            )
        if progress is not None:
            done = getattr(progress, "on_phase_done", None)
            if callable(done):
                done(phase_name)


def _stamp_header_only_target(graph: Any, tid: str, target: Any) -> None:
    for hdr in (*target.public_headers, *target.private_headers):
        if hdr in graph.nodes:
            owners = graph.nodes[hdr].get("cpp_header_only_targets", ())
            if tid not in owners:
                graph.nodes[hdr]["cpp_header_only_targets"] = (*owners, tid)


def _stamp_cpp_build_listed(ctx: ResolverContext, graph: Any, index: Any) -> None:
    """Stamp file nodes a build compiles as build_listed.

    Read: CMake targets, MSBuild ``.vcxproj``, ``.rc`` includes, then SCons,
    setuptools extensions and Unreal modules (:func:`_stamp_cpp_script_listed`).

    Headers of a target with no sources (a header-only library) get the
    target's id under ``cpp_header_only_targets`` instead: no TU compiles
    them, so reachability reads the target as one unit.
    """
    import re

    from repowise.core.fs_walk import glob_via

    # Stamped from scratch on every build: a patch build seeds untouched nodes
    # from the last snapshot with every attribute, and a file that left a
    # target or project must lose what it had.
    for _node, data in graph.nodes(data=True):
        data.pop("build_listed", None)
        data.pop("cpp_header_only_targets", None)

    repo_path = ctx.repo_path
    if repo_path is None:
        return
    root = repo_path.resolve()

    # 1. CMake targets from cpp_workspace index (sources only; headers are not compiled TUs)
    for tid, target in getattr(index, "targets", {}).items():
        for src in getattr(target, "sources", ()):
            if src in graph.nodes:
                graph.nodes[src]["build_listed"] = True
        if not getattr(target, "sources", ()):
            _stamp_header_only_target(graph, tid, target)

    # 2. MSBuild .vcxproj files (ClCompile only; ClInclude headers are not compiled TUs)
    item_re = re.compile(r"""<ClCompile\s+Include=["']([^"']+)["']""", re.IGNORECASE)
    for vcxproj in glob_via(ctx.walk_snapshot, root, "*.vcxproj", prune_nested_git=ctx.prune_nested_git):
        try:
            content = vcxproj.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        vdir = vcxproj.parent
        for m in item_re.finditer(content):
            inc = m.group(1).strip()
            if "$(" in inc or "*" in inc or "?" in inc:
                continue
            resolved = (vdir / inc.replace("\\", "/")).resolve()
            try:
                rel = str(resolved.relative_to(root)).replace("\\", "/")
                if rel in graph.nodes:
                    graph.nodes[rel]["build_listed"] = True
            except ValueError:
                pass

    # 3. Windows resource scripts (.rc)
    rc_re = re.compile(r"""^[ 	]*#[ 	]*include[ 	]+["']([^"']+)["']""", re.MULTILINE)
    for rc in glob_via(ctx.walk_snapshot, root, "*.rc", prune_nested_git=ctx.prune_nested_git):
        try:
            content = rc.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        rc_dir = rc.parent
        for m in rc_re.finditer(content):
            inc = m.group(1).strip()
            resolved = (rc_dir / inc.replace("\\", "/")).resolve()
            try:
                rel = str(resolved.relative_to(root)).replace("\\", "/")
                if rel in graph.nodes:
                    graph.nodes[rel]["build_listed"] = True
            except ValueError:
                pass

    _stamp_cpp_script_listed(ctx, graph, root)


#: ``SWIFT_OBJC_BRIDGING_HEADER = "App/App-Bridging-Header.h";``, also with a
#: condition: ``"SWIFT_OBJC_BRIDGING_HEADER[sdk=iphoneos*]" = App.h;``.
_BRIDGING_HEADER_RE = re.compile(
    r"""\bSWIFT_OBJC_BRIDGING_HEADER(?:\[[^\]\n]*\])*"?\s*=\s*(?:"([^"\n]*)"|([^";\s]+))\s*;"""
)
_XCODE_PROJECT_DIR_RE = re.compile(r"^\$(?:\((?:SRCROOT|PROJECT_DIR)\)|\{(?:SRCROOT|PROJECT_DIR)\})/+")


def _stamp_xcode_bridging_headers(ctx: ResolverContext, graph: Any) -> None:
    """Stamp the Objective-C headers an Xcode project hands to Swift as build_listed.

    The path is relative to the folder that holds the ``.xcodeproj``. One with
    any other build variable is skipped.
    """
    repo_path = getattr(ctx, "repo_path", None)
    if repo_path is None:
        return
    root = repo_path.resolve()
    for pbxproj, xcodeproj_dir in _scan_rel(ctx, root, "project.pbxproj"):
        try:
            content = pbxproj.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        project_dir = posixpath.dirname(xcodeproj_dir)
        for quoted, bare in _BRIDGING_HEADER_RE.findall(content):
            header = _XCODE_PROJECT_DIR_RE.sub("", quoted or bare)
            rel = None if "$" in header else _listed_path(header, project_dir, ".")
            if rel in graph.nodes:
                graph.nodes[rel]["build_listed"] = True


def _stamp_cpp_script_listed(ctx: ResolverContext, graph: Any, root: Any) -> None:
    """Stamp the C/C++ sources SCons, setuptools and Unreal modules compile as build_listed."""
    sources = [
        str(node)
        for node, data in graph.nodes(data=True)
        if data.get("node_type", "file") == "file" and str(node).endswith(_CPP_SOURCE_EXTS)
    ]
    if not sources:
        return
    _stamp_script_quoted_sources(graph, sources, _scan_rel(ctx, root, _SCRIPT_NAMES))
    # setuptools extensions declared in ``pyproject.toml``
    # (``[[tool.setuptools.ext-modules]] sources = [...]``).
    for pyproject, project_dir in _scan_rel(ctx, root, "pyproject.toml"):
        _stamp_listed_sources(graph, sources, project_dir, _pyproject_ext_sources(pyproject))
    # Unreal Engine modules: UnrealBuildTool compiles every source file under
    # the directory that holds a module's ``<Name>.Build.cs``.
    module_roots = tuple(
        f"{module_dir}/" if module_dir != "." else ""
        for _rules, module_dir in _scan_rel(ctx, root, "*.Build.cs")
    )
    for src in sources:
        if module_roots and src.startswith(module_roots):
            graph.nodes[src]["build_listed"] = True


_SCRIPT_NAMES = ("SConscript", "SConstruct", "setup.py")


def _scan_rel(ctx: ResolverContext, root: Any, patterns: str | tuple[str, ...]) -> list[tuple[Any, str]]:
    """``(file, repo-relative directory)`` for each file *patterns* match."""
    from repowise.core.fs_walk import glob_via

    found = []
    for path in glob_via(ctx.walk_snapshot, root, patterns, prune_nested_git=ctx.prune_nested_git):
        try:
            found.append((path, path.parent.resolve().relative_to(root).as_posix()))
        except (OSError, ValueError):
            continue
    return found


def _stamp_script_quoted_sources(
    graph: Any, sources: list[str], scripts: list[tuple[Any, str]]
) -> None:
    """SCons scripts and ``setup.py``: a quoted source path, or a glob of them.

    Relative to the script's directory. Any quoted literal counts, so an unused
    list in the script over-claims: the forgiving direction for a rescue.
    SCons's ``#`` is the directory of the SConstruct that runs the build.
    """
    scons_tops = sorted((d for s, d in scripts if s.name == "SConstruct"), key=len, reverse=True)
    for script, script_dir in scripts:
        try:
            content = script.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        top = next(
            (t for t in scons_tops if t == "." or script_dir == t or script_dir.startswith(f"{t}/")),
            ".",
        )
        literals = [m.group(1) for m in _QUOTED_SOURCE_RE.finditer(content)]
        _stamp_listed_sources(graph, sources, script_dir, literals, top)


#: The compilation-unit suffixes the build-file scans above claim.
_CPP_SOURCE_EXTS: tuple[str, ...] = (".c", ".cc", ".cpp", ".cxx", ".c++", ".C")
_QUOTED_SOURCE_RE = re.compile(
    r"""["']([^"'\n]+\.(?:c|cc|cpp|cxx|c\+\+|C))["']"""
)


def _stamp_listed_sources(
    graph: Any, sources: list[str], base_dir: str, literals: Iterable[str], top: str = "."
) -> None:
    """Stamp the sources *literals* name, relative to *base_dir*, as build_listed.

    A literal with ``*`` or ``?`` is a glob over one directory, as SCons's
    ``Glob`` is; SCons's ``#`` prefix anchors a path at *top*, the directory of
    the SConstruct.
    """
    for literal in literals:
        rel = _listed_path(literal, base_dir, top)
        if rel is None:
            continue
        if "*" in rel or "?" in rel:
            # ``fnmatch``'s ``*`` crosses ``/``; a glob here stays in its directory.
            pattern = re.compile(fnmatch.translate(rel).replace(".*", "[^/]*"))
            matched: Iterable[str] = (src for src in sources if pattern.match(src))
        else:
            matched = (rel,) if rel in graph.nodes else ()
        for src in matched:
            graph.nodes[src]["build_listed"] = True


def _listed_path(literal: str, base_dir: str, top: str) -> str | None:
    """*literal* as a repo-relative path, or ``None`` when it leaves the repo."""
    lit = literal.strip().replace("\\", "/")
    if lit.startswith("#"):
        joined = posixpath.join("" if top == "." else top, lit[1:].lstrip("/"))
    else:
        joined = posixpath.join("" if base_dir == "." else base_dir, lit)
    rel = posixpath.normpath(joined)
    if rel.startswith("../") or posixpath.isabs(rel):
        return None
    return rel


def _pyproject_ext_sources(pyproject: Any) -> list[str]:
    """The ``sources`` of every setuptools extension a pyproject declares."""
    try:
        data = load_toml(pyproject.read_text(encoding="utf-8", errors="ignore"), pyproject)
    except (OSError, tomllib.TOMLDecodeError):
        return []
    tool = data.get("tool")
    setuptools = tool.get("setuptools") if isinstance(tool, dict) else None
    modules = setuptools.get("ext-modules") if isinstance(setuptools, dict) else None
    if not isinstance(modules, list):
        return []
    return [
        src
        for module in modules
        if isinstance(module, dict) and isinstance(module.get("sources"), list)
        for src in module["sources"]
        if isinstance(src, str)
    ]
