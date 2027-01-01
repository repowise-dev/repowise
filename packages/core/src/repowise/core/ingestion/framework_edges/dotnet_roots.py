"""C# files the compiler or a build tool consumes without a source reference.

Four kinds of file have no caller in source and are used all the same:

* a polyfill the compiler looks up by name (``IsExternalInit`` is what an
  ``init`` accessor or a ``record`` compiles against on an older framework);
* a marker a source generator reads from the compilation (Vogen's
  ``[EfCoreConverter<T>]`` class is the generator's input, as is a class
  carrying an attribute the repository's own ``[Generator]`` looks up by name);
* a class a host loads by reflection: a PowerShell ``[Cmdlet]``, a Roslyn
  ``[Generator]``, ``[DiagnosticAnalyzer]`` or code fix, an MSBuild task a
  project's ``<UsingTask>`` names, a class a project property names by full
  name, an Apple ``[Register]`` class, an Android ``[Activity]``,
  ``[Application]``, ``[Service]`` or receiver, a BenchmarkDotNet class with a
  ``[Benchmark]`` method, an Azure Functions class with a ``[Function]`` or ``[FunctionName]`` method, or a
  WCF service class implementing a ``[ServiceContract]`` interface (an IIS
  ``.svc`` file or ``web.config`` names it, never a C# source), or an EF Core
  migration (a ``Migration`` or ``ModelSnapshot`` subclass, which the migrator
  finds in its assembly);
* a file-based app, started by ``dotnet run <file>``: it opens with ``#:``
  directives (``#:sdk``, ``#:package``), as Polly's Cake script ``cake.cs`` does;
* a class classic ASP.NET (System.Web) runs with no ``Program.cs``: the one a
  ``Global.asax``, page, control or handler names in its ``<%@ ... %>``
  directive (``Inherits="Ns.MvcApplication"``, ``Class="Ns.Handler"``), and an
  MVC or Web API controller in a file that imports ``System.Web.Mvc`` or
  ``System.Web.Http``, which the routing finds by its ``Controller`` suffix.

The first three and the last mark a file a reachability root when every top-level type in
it is one of these. A file that also declares an ordinary type is left to the
usual checks, so a dead sibling still reports.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import TYPE_CHECKING, Any

from repowise.core.fs_walk import glob_via

from ..decorator_names import decorator_base
from ..resolvers.dotnet.index import get_or_build_index
from ..type_names import bare_type_name, dotted_type_segments, type_qualifier
from .base import DetectionContext, FrameworkHandler, read_text
from .dotnet_discovery import code_text

if TYPE_CHECKING:
    import networkx as nx

    from ..resolvers import ResolverContext

_LANGUAGE = "csharp"
_TYPE_KINDS = frozenset({"class", "interface", "struct", "enum", "record"})

#: Types the compiler binds to by fully qualified name, so a copy declared in
#: the project is used by every ``init`` accessor, ``required`` member and
#: nullable annotation it compiles.
_COMPILER_CONSUMED_TYPES: dict[str, frozenset[str]] = {
    _LANGUAGE: frozenset(
        {
            "System.Runtime.CompilerServices.IsExternalInit",
            "System.Runtime.CompilerServices.RequiredMemberAttribute",
            "System.Runtime.CompilerServices.CompilerFeatureRequiredAttribute",
            "System.Runtime.CompilerServices.NullableAttribute",
            "System.Runtime.CompilerServices.NullableContextAttribute",
        }
    )
}

#: Attributes that make a class the input of a source generator. Vogen reads
#: ``[EfCoreConverter<T>]`` off a ``partial class`` and emits the converters.
_GENERATOR_MARKER_ATTRIBUTES: dict[str, frozenset[str]] = {
    _LANGUAGE: frozenset({"EfCoreConverter"})
}

#: Attributes whose class a host finds by reflection: PowerShell creates a
#: ``[Cmdlet]`` class when its verb-noun runs, the compiler loads a Roslyn
#: ``[Generator]`` (an ``ISourceGenerator`` or ``IIncrementalGenerator``) and
#: ``[DiagnosticAnalyzer]`` from an analyzer project, and the IDE its code fixes
#: and refactorings. Matched by bare name, with or without the ``Attribute``
#: suffix.
_REFLECTION_LOADED_ATTRIBUTES: dict[str, frozenset[str]] = {
    _LANGUAGE: frozenset(
        {
            "Cmdlet",
            "Generator",
            "DiagnosticAnalyzer",
            "ExportCodeFixProvider",
            "ExportCodeRefactoringProvider",
        }
    )
}

#: Harmony's ``PatchAll()`` scans the calling assembly for every class carrying
#: ``[HarmonyPatch]`` (bare or ``HarmonyLib.HarmonyPatch``, with or without the
#: ``Attribute`` suffix), so the class is rooted only when its project calls it.
_HARMONY_PATCH_ATTRIBUTE = "HarmonyPatch"
_HARMONY_QUALIFIERS = frozenset({"", "HarmonyLib"})
_PATCH_ALL_CALL_RE = re.compile(r"\bPatchAll\s*\(")

#: The same for attributes whose bare name is too common to trust alone, keyed
#: by the namespace a file must import for them: the Objective-C runtime of iOS
#: and Mac Catalyst creates a ``[Register("Name")]`` class (a ``SceneDelegate``
#: that ``Info.plist`` names), and Android one its manifest lists, which the
#: build writes from ``[Activity]``, ``[Application]``, ``[Service]``,
#: ``[BroadcastReceiver]`` and ``[ContentProvider]``. The Unity editor finds
#: custom editors, menu entries and its start-up and build callbacks this way,
#: and the player its start-up methods; most of those sit on a method.
_NAMESPACE_LOADED_ATTRIBUTES: dict[str, frozenset[str]] = {
    "Foundation": frozenset({"Register"}),
    "Android.App": frozenset({"Activity", "Application", "Service"}),
    "Android.Content": frozenset({"BroadcastReceiver", "ContentProvider"}),
    "UnityEditor": frozenset(
        {
            "CustomEditor",
            "CustomPropertyDrawer",
            "InitializeOnLoad",
            "InitializeOnLoadMethod",
            "MenuItem",
            "SettingsProvider",
        }
    ),
    "UnityEditor.AssetImporters": frozenset({"ScriptedImporter"}),
    "UnityEditor.Experimental.AssetImporters": frozenset({"ScriptedImporter"}),
    "UnityEditor.Callbacks": frozenset(
        {"DidReloadScripts", "OnOpenAsset", "PostProcessBuild", "PostProcessScene"}
    ),
    "UnityEditor.ShortcutManagement": frozenset({"Shortcut"}),
    "UnityEngine": frozenset({"RuntimeInitializeOnLoadMethod"}),
}

#: BenchmarkDotNet runs every class that has a method carrying one of these.
_BENCHMARK_METHOD_ATTRIBUTES: dict[str, frozenset[str]] = {_LANGUAGE: frozenset({"Benchmark"})}

#: The Azure Functions host runs every class with a method carrying one of
#: these (``[Function]`` on the isolated worker, ``[FunctionName]`` in-process)
#: when the method binds a trigger. The trigger parameter is what tells it from
#: another library's ``[Function]``, such as linq2db's ``[Sql.Function]``.
_FUNCTION_METHOD_ATTRIBUTES: dict[str, frozenset[str]] = {
    _LANGUAGE: frozenset({"Function", "FunctionName"})
}
# ``[...Trigger]`` alone or after another attribute in one bracket.
_TRIGGER_PARAMETER_RE = re.compile(r"[\[,]\s*(?:[\w.]+\.)?\w+Trigger(?:Attribute)?\b")

#: A WCF host instantiates the class carrying this, or implementing an
#: interface that carries it; a class that also derives from a client base is a
#: proxy, not a service. Ceiling: contracts match by bare name, and a test fake
#: implementing a contract is rooted too, which can only hide a finding.
_SERVICE_CONTRACT_ATTRIBUTE = "ServiceContract"
_WCF_CLIENT_BASES = frozenset({"ClientBase", "DuplexClientBase"})

#: A string naming an attribute class, as a generator looks one up.
_ATTRIBUTE_NAME_LITERAL = re.compile(r'"((?:[A-Za-z_]\w*\.)*[A-Za-z_]\w*Attribute)"')

#: Bases a framework instantiates every subclass of, keyed by the namespace a
#: file imports them from. EF Core's migrator runs each ``Migration`` in the
#: migrations assembly and reads its ``ModelSnapshot``. ``dotnet ef`` writes
#: the ``[Migration("id")]`` attribute into the generated ``.Designer.cs`` half,
#: which ingestion skips, so the import in the hand-written half is the evidence.
_NAMESPACE_LOADED_BASES: dict[str, frozenset[str]] = {
    "Microsoft.EntityFrameworkCore.Migrations": frozenset({"Migration"}),
    "Microsoft.EntityFrameworkCore.Infrastructure": frozenset({"ModelSnapshot"}),
    "UnityEditor": frozenset({"AssetModificationProcessor", "AssetPostprocessor"}),
    "UnityEditor.Build": frozenset(
        {"IPostprocessBuildWithReport", "IPreprocessBuildWithReport", "IProcessSceneWithReport"}
    ),
}

# A ``partial class Name;`` has no body, so the parser reports no symbol for
# it and the marker has to be read from the text.
_MARKER_ATTRIBUTE_RE = re.compile(r"\[\s*(?:[\w.]+\.)?(\w+)\s*<")
# Comments and string literals, blanked before the marker is looked for so a
# commented-out or quoted attribute roots nothing. A copy of the blanker in
# ``analysis.dead_code.csharp_reachability`` (that layer sits above this one).
_COMMENT_OR_STRING = re.compile(
    r'@"(?:[^"]|"")*"|"(?:\\.|[^"\\\n])*"|/\*.*?\*/|//[^\n]*', re.DOTALL
)

# The opening of a file-based app: an optional BOM, shebang and ``//`` lines,
# then a ``#:sdk`` / ``#:package`` / ``#:property`` directive.
_APP_DIRECTIVE_RE = re.compile(
    r"\A(?:#![^\n]*\n)?\s*(?://[^\n]*\n\s*)*#:[a-z]+[ \t]", re.IGNORECASE
)
_DIRECTIVE_HEAD_CHARS = 512

#: System.Web markup the runtime compiles, and the attribute in its ``<%@ %>``
#: directive that names the class behind it.
_MARKUP_FILES = ("*.asax", "*.aspx", "*.ascx", "*.ashx", "*.asmx", "*.master")
_MARKUP_CLASS_RE = re.compile(
    r"""<%@\s*\w+\b[^%]*?\b(?:Inherits|Class)\s*=\s*["']([\w.]+)["']""", re.IGNORECASE
)
#: MSBuild files, and the ``<UsingTask TaskName="...">`` that loads a task class
#: from a built assembly, by short or fully qualified name.
_PROJECT_FILES = ("*.csproj", "*.vbproj", "*.fsproj", "*.proj", "*.props", "*.targets")
_USING_TASK_RE = re.compile(
    r"""<UsingTask\b(?:[^>"']|"[^"]*"|'[^']*')*?\bTaskName\s*=\s*["']([\w.]+)["']"""
)
#: A property whose value is a type, fully qualified and optionally with its
#: assembly: ``<ProvideApplicationPartFactoryAttributeTypeName>Ns.Factory,
#: Asm</...>``. Only a class of exactly that full name matches, and only in a
#: property named for a type or class: ``<RootNamespace>Ns.Billing</...>`` names none.
_PROPERTY_TYPE_RE = re.compile(
    r"<\w*(?:Type|Class)(?:Name)?\b[^>]*>\s*([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+)\s*(?:,\s*[\w.]+\s*)?</"
)
_XML_COMMENT = re.compile(r"<!--(?:.*?-->|.*)", re.DOTALL)
#: Files that name the class a host runs, the pattern reading each name, and
#: whether a name without a namespace matches a class in any namespace
#: (MSBuild finds a task by short name; markup names the class it means).
_HOST_NAMING_FILES: tuple[tuple[tuple[str, ...], re.Pattern[str], bool], ...] = (
    (_MARKUP_FILES, _MARKUP_CLASS_RE, False),
    (_PROJECT_FILES, _USING_TASK_RE, True),
    (_PROJECT_FILES, _PROPERTY_TYPE_RE, False),
)
#: Prefix of a hosted name that matches a class whose qualified name ends in it.
_ANY_NAMESPACE = "*."
#: Controllers the System.Web routing discovers by name.
_CLASSIC_CONTROLLER_NAMESPACES = ("System.Web.Mvc", "System.Web.Http")
_CONTROLLER_SUFFIX = "Controller"


def _namespaces(symbols: list[Any]) -> dict[str, Any]:
    return {s.name: s for s in symbols if s.kind == "module"}


def _namespace_of(sym: Any, modules: dict[str, Any]) -> str:
    """The namespace *sym* is declared in, nested blocks joined with dots."""
    parts: list[str] = []
    name = sym.parent_name
    while name in modules and name not in parts:
        parts.append(name)
        name = modules[name].parent_name
    if not parts:
        # File-scoped ``namespace A.B;``: the one module with no parent.
        roots = [m.name for m in modules.values() if m.parent_name is None]
        return roots[0] if len(roots) == 1 else ""
    return ".".join(reversed(parts))


def _attribute_name(decorator: str) -> str:
    """``[System.Foo.CmdletAttribute(...)]`` → ``Cmdlet``."""
    name = bare_type_name(decorator_base(decorator))
    return name.removesuffix("Attribute") or name


def _is_platform_attribute(decorator: str, imported: frozenset[str]) -> bool:
    """Whether *decorator* is one of the platform attributes a file's imports bring.

    *imported* holds ``Namespace.Name`` pairs. An attribute spelled with another
    qualifier (``[Company.Register]``) is that namespace's, not the platform's.
    """
    qualifier = type_qualifier(decorator_base(decorator))
    name = _attribute_name(decorator)
    if qualifier:
        return f"{qualifier}.{name}" in imported
    return any(bare_type_name(pair) == name for pair in imported)


def _is_host_run(method: Any, imported: frozenset[str]) -> bool:
    """Whether a host runs *method*: ``[Benchmark]``, a function bound to a
    trigger, or a platform attribute the file's imports bring (*imported*)."""
    if any(_is_platform_attribute(d, imported) for d in method.decorators):
        return True
    names = {_attribute_name(d) for d in method.decorators}
    if names & _BENCHMARK_METHOD_ATTRIBUTES[_LANGUAGE]:
        return True
    return bool(names & _FUNCTION_METHOD_ATTRIBUTES[_LANGUAGE]) and (
        _TRIGGER_PARAMETER_RE.search(method.signature or "") is not None
    )


def _has_host_run_method(sym: Any, symbols: list[Any], imported: frozenset[str]) -> bool:
    """Whether a method of *sym* is one a host runs.

    ``parent_name`` is the bare class name, so the method must also lie within
    the class's lines: two same-named classes in different namespaces of one
    file are told apart.
    """
    return any(
        s.kind == "method"
        and s.parent_name == sym.name
        and sym.start_line <= s.start_line <= sym.end_line
        and _is_host_run(s, imported)
        for s in symbols
    )


def _service_contracts(parsed_files: dict[str, Any]) -> frozenset[str]:
    """Names of the interfaces carrying ``[ServiceContract]`` anywhere in the repository."""
    return frozenset(
        s.name
        for parsed in parsed_files.values()
        if parsed.file_info.language == _LANGUAGE
        for s in parsed.symbols
        if s.kind == "interface"
        and any(_attribute_name(d) == _SERVICE_CONTRACT_ATTRIBUTE for d in s.decorators)
    )


def _wcf_services(parsed: Any, contracts: frozenset[str]) -> set[str]:
    """Service classes of *parsed* and the contracts they implement.

    A contract counts with its implementation, so a file declaring both roots.
    """
    implemented: dict[str, set[str]] = {}
    clients: set[str] = set()
    for relation in getattr(parsed, "heritage", ()):
        parent = bare_type_name(relation.parent_name)
        if parent in contracts:
            implemented.setdefault(relation.child_name, set()).add(parent)
        elif parent in _WCF_CLIENT_BASES:
            clients.add(relation.child_name)
    services = set(implemented) - clients
    return services.union(*(implemented[name] for name in services))


def _framework_loaded(parsed: Any) -> set[str]:
    """Classes of *parsed* deriving a base its imports bring from a loading framework.

    An abstract class is never instantiated, so it is left to the usual checks.
    Ceiling: the parser records a base without its namespace, so a base spelled
    fully qualified with no matching import (or brought in by a ``global
    using``) is not seen, which keeps a finding, and a same-named base from
    another library in a file that also imports EF's counts.
    """
    bases = frozenset().union(
        *(_NAMESPACE_LOADED_BASES.get(imp.module_path, ()) for imp in parsed.imports)
    )
    if not bases:
        return set()
    abstract = {s.name for s in parsed.symbols if "abstract" in (s.modifiers or ())}
    return {
        relation.child_name
        for relation in getattr(parsed, "heritage", ())
        if bare_type_name(relation.parent_name) in bases and relation.child_name not in abstract
    }


def _hosted_classes(ctx: ResolverContext) -> frozenset[str]:
    """Classes the repository's System.Web markup and MSBuild ``<UsingTask>`` name.

    Markup names a class fully qualified. A task name, short, partly or fully
    qualified, is kept under :data:`_ANY_NAMESPACE`. Commented-out
    elements name nothing.
    """
    if ctx.repo_path is None:
        return frozenset()
    names: set[str] = set()
    for patterns, naming, any_namespace in _HOST_NAMING_FILES:
        for text in _read_all(ctx, patterns):
            for name in naming.findall(_XML_COMMENT.sub(" ", text)):
                names.add(_ANY_NAMESPACE + name if any_namespace else name)
    return frozenset(names)


def _read_all(ctx: ResolverContext, patterns: tuple[str, ...]) -> Iterator[str]:
    """The text of every repository file matching *patterns*, unreadable ones skipped."""
    for found in glob_via(
        getattr(ctx, "walk_snapshot", None),
        ctx.repo_path,
        patterns,
        prune_nested_git=ctx.prune_nested_git,
    ):
        try:
            yield found.read_text(encoding="utf-8-sig", errors="ignore")
        except OSError:
            continue


def _imports_classic_web(parsed: Any) -> bool:
    return any(
        imp.module_path == ns or imp.module_path.startswith(ns + ".")
        for imp in parsed.imports
        for ns in _CLASSIC_CONTROLLER_NAMESPACES
    )


def _is_harmony_patch(decorator: str) -> bool:
    """Whether *decorator* is ``[HarmonyPatch]`` (bare or ``HarmonyLib.HarmonyPatch``)."""
    return (
        _attribute_name(decorator) == _HARMONY_PATCH_ATTRIBUTE
        and type_qualifier(decorator_base(decorator)) in _HARMONY_QUALIFIERS
    )


def _has_patch_all_call(text: str) -> bool:
    """Whether *text* calls ``PatchAll(`` outside comments and string literals."""
    return "PatchAll" in text and _PATCH_ALL_CALL_RE.search(code_text(text)) is not None


def _harmony_patch_all_files(
    parsed_files: dict[str, Any], ctx: ResolverContext | None
) -> frozenset[str]:
    """C# files whose project contains a ``PatchAll(`` call."""
    calling = [
        path
        for path, parsed in parsed_files.items()
        if parsed.file_info.language == _LANGUAGE
        and _has_patch_all_call(read_text(parsed, encoding="utf-8-sig"))
    ]
    if not calling:
        return frozenset()
    index = get_or_build_index(ctx) if ctx is not None else None
    repo_path = ctx.repo_path if ctx is not None else None
    if index is None or repo_path is None:
        return frozenset(
            path
            for path, parsed in parsed_files.items()
            if parsed.file_info.language == _LANGUAGE
        )
    projects = {
        project.path
        for path in calling
        if (project := index.project_for_file(repo_path / path)) is not None
    }
    if not projects:
        return frozenset()
    return frozenset(
        path
        for path, parsed in parsed_files.items()
        if parsed.file_info.language == _LANGUAGE
        and (project := index.project_for_file(repo_path / path)) is not None
        and project.path in projects
    )


def _is_consumed(
    sym: Any,
    modules: dict[str, Any],
    symbols: list[Any],
    services: set[str],
    hosted: frozenset[str] = frozenset(),
    imported_attributes: frozenset[str] = frozenset(),
    harmony_patched: bool = False,
) -> bool:
    namespace = _namespace_of(sym, modules)
    qualified = f"{namespace}.{sym.name}" if namespace else sym.name
    if qualified in _COMPILER_CONSUMED_TYPES[_LANGUAGE] or qualified in hosted:
        return True
    # MSBuild matches a task name, short or partly qualified, against the end
    # of the class's full name.
    parts = dotted_type_segments(qualified)
    if any(_ANY_NAMESPACE + ".".join(parts[i:]) in hosted for i in range(len(parts))):
        return True
    markers = _GENERATOR_MARKER_ATTRIBUTES[_LANGUAGE]
    if any(bare_type_name(d) in markers for d in sym.decorators):
        return True
    loaded = _REFLECTION_LOADED_ATTRIBUTES[_LANGUAGE]
    if any(_attribute_name(d) in loaded for d in sym.decorators):
        return True
    if harmony_patched and sym.kind == "class" and any(_is_harmony_patch(d) for d in sym.decorators):
        return True
    if any(_is_platform_attribute(d, imported_attributes) for d in sym.decorators):
        return True
    if sym.name in services or (
        sym.kind == "class"
        and any(_attribute_name(d) == _SERVICE_CONTRACT_ATTRIBUTE for d in sym.decorators)
    ):
        return True
    return _has_host_run_method(sym, symbols, imported_attributes)


def _is_generator_input(parsed: Any) -> bool:
    """A typeless file carrying a generator marker on a ``;``-bodied class."""
    text = _COMMENT_OR_STRING.sub(" ", read_text(parsed, encoding="utf-8-sig"))
    markers = _GENERATOR_MARKER_ATTRIBUTES[_LANGUAGE]
    return any(m.group(1) in markers for m in _MARKER_ATTRIBUTE_RE.finditer(text))


def _is_file_based_app(parsed: Any) -> bool:
    """Whether the file opens with ``#:`` directives, so ``dotnet run`` starts it."""
    head = read_text(parsed, encoding="utf-8-sig")[:_DIRECTIVE_HEAD_CHARS]
    return _APP_DIRECTIVE_RE.match(head) is not None


def _is_consumed_file(
    parsed: Any,
    contracts: frozenset[str],
    markup: frozenset[str] = frozenset(),
    markers: frozenset[str] = frozenset(),
    harmony_patched: bool = False,
) -> bool:
    if _is_file_based_app(parsed):
        return True
    modules = _namespaces(parsed.symbols)
    types = [
        s
        for s in parsed.symbols
        if s.kind in _TYPE_KINDS and (not s.parent_name or s.parent_name in modules)
    ]
    if not types:
        return _is_generator_input(parsed)
    services = _wcf_services(parsed, contracts) if contracts else set()
    services |= _framework_loaded(parsed)
    hosted = markup
    if _imports_classic_web(parsed):
        hosted = markup | {
            s.name if not _namespace_of(s, modules) else f"{_namespace_of(s, modules)}.{s.name}"
            for s in types
            if s.kind == "class" and s.name.endswith(_CONTROLLER_SUFFIX)
        }
    # A namespace is in scope by a ``using``, or because the types sit inside it.
    in_scope = {imp.module_path for imp in parsed.imports}
    for namespace in {_namespace_of(s, modules) for s in types}:
        segments = dotted_type_segments(namespace)
        in_scope.update(".".join(segments[: i + 1]) for i in range(len(segments)))
    attributes = frozenset(
        f"{namespace}.{name}"
        for namespace in in_scope
        for name in _NAMESPACE_LOADED_ATTRIBUTES.get(namespace, ())
    )
    return all(
        _is_consumed(s, modules, parsed.symbols, services, hosted, attributes, harmony_patched)
        or any(_attribute_name(d) in markers for d in s.decorators)
        for s in types
    )


def consumed_files(
    parsed_files: dict[str, Any],
    markup: frozenset[str] = frozenset(),
    harmony_files: frozenset[str] = frozenset(),
) -> list[str]:
    """C# files the compiler or a tool uses with no reference in source.

    *markup* is the classes System.Web markup and MSBuild tasks name (see
    ``_hosted_classes``). *harmony_files* is the C# files whose project calls
    ``PatchAll(`` (see ``_harmony_patch_all_files``).
    """
    contracts = _service_contracts(parsed_files)
    markers = _own_generator_markers(parsed_files)
    return [
        path
        for path, parsed in parsed_files.items()
        if parsed.file_info.language == _LANGUAGE
        and _is_consumed_file(parsed, contracts, markup, markers, path in harmony_files)
    ]


def _own_generator_markers(parsed_files: dict[str, Any]) -> frozenset[str]:
    """Attributes the repository's own source generators look for, without the suffix.

    A Roslyn generator finds its input by the attribute's full name
    (``ForAttributeWithMetadataName("Ns.GeneratedCommandAttribute", ...)``), so a
    class carrying it is the generator's input though no source names it. Only an
    attribute the repository declares counts: a generator that names
    ``System.ObsoleteAttribute`` to skip it does not make every obsolete class an input.
    """
    names: set[str] = set()
    declared: set[str] = set()
    for parsed in parsed_files.values():
        if parsed.file_info.language != _LANGUAGE:
            continue
        declared.update(sym.name for sym in parsed.symbols if sym.name.endswith("Attribute"))
        if not any(_attribute_name(d) == "Generator" for sym in parsed.symbols for d in sym.decorators):
            continue
        for literal in _ATTRIBUTE_NAME_LITERAL.findall(read_text(parsed, encoding="utf-8-sig")):
            names.add(bare_type_name(literal))
    return frozenset(name.removesuffix("Attribute") for name in names & declared)


def _mark_roots(
    graph: nx.DiGraph, parsed_files: dict[str, Any], path_set: set[str], ctx: ResolverContext
) -> None:
    harmony_files = _harmony_patch_all_files(parsed_files, ctx)
    for path in consumed_files(parsed_files, _hosted_classes(ctx), harmony_files):
        node = graph.nodes.get(path)
        if path in path_set and node is not None:
            node["is_reachability_root"] = True


class _DotNetRootsHandler:
    """Marks files the compiler or a tool uses; adds no edges."""

    def detect(self, dctx: DetectionContext) -> bool:
        return any(p.file_info.language == _LANGUAGE for p in dctx.parsed_files.values())

    def add_edges(
        self,
        graph: nx.DiGraph,
        parsed_files: dict[str, Any],
        ctx: ResolverContext,
        path_set: set[str],
    ) -> int:
        _mark_roots(graph, parsed_files, path_set, ctx)
        return 0


HANDLERS: list[FrameworkHandler] = [_DotNetRootsHandler()]
