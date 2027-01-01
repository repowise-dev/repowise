"""C# classes a plugin host or container finds by type are not dead.

Shapes from jellyfin: ``ApplicationHost.GetExports<IScheduledTask>()``
instantiates every loaded type assignable to the interface, so no file names
``DeleteLogFileTask``. Its metadata providers implement a generic interface
(``IRemoteMetadataProvider<Episode, EpisodeInfo>``) whose name also has generic
and plain declarations, which the heritage resolver leaves unresolved. Plus the
Scrutor, reflection-loop and MEF spellings, and the controls that keep the
rescue from hiding a class nothing discovers.
"""

from __future__ import annotations

from pathlib import Path

import networkx as nx
import pytest

from repowise.core.analysis.dead_code import DeadCodeAnalyzer, DeadCodeKind
from repowise.core.analysis.dead_code.csharp_scans import _is_type_finder, read_scans
from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder
from repowise.core.ingestion.type_names import bare_type_name

_FILES = {
    "Model/IScheduledTask.cs": "namespace Model;\npublic interface IScheduledTask { void Run(); }\n",
    "Model/IMetadataProvider.cs": (
        "namespace Model;\n"
        "public interface IMetadataProvider { string Name { get; } }\n"
        "public interface IMetadataProvider<TItem> : IMetadataProvider {}\n"
    ),
    "Model/IRemoteMetadataProvider.cs": (
        "namespace Model;\n"
        "public interface IRemoteMetadataProvider : IMetadataProvider {}\n"
        "public interface IRemoteMetadataProvider<TItem, TInfo> : IMetadataProvider<TItem>, "
        "IRemoteMetadataProvider {}\n"
    ),
    "Model/IUnscanned.cs": "namespace Model;\npublic interface IUnscanned { void Go(); }\n",
    "Host/ApplicationHost.cs": (
        "namespace Host;\nusing Model;\n"
        "public class ApplicationHost {\n"
        "    public void Start() {\n"
        "        var tasks = GetExports<IScheduledTask>(false);\n"
        "        var providers = GetExports<Model.IMetadataProvider>();\n"
        "    }\n"
        "    public T[] GetExports<T>(bool manage = true) => new T[0];\n"
        "}\n"
    ),
    "Tasks/DeleteLogFileTask.cs": (
        "namespace Tasks;\nusing Model;\n"
        "public class DeleteLogFileTask : IScheduledTask { public void Run() {} }\n"
    ),
    "Tasks/BaseTask.cs": (
        "namespace Tasks;\nusing Model;\n"
        "public abstract class BaseTask : IScheduledTask { public abstract void Run(); }\n"
    ),
    "Tasks/OptimizeTask.cs": (
        "namespace Tasks;\npublic class OptimizeTask : BaseTask { public override void Run() {} }\n"
    ),
    "Providers/TmdbEpisodeProvider.cs": (
        "namespace Providers;\nusing Model;\n"
        "public class TmdbEpisodeProvider : IRemoteMetadataProvider<Episode, EpisodeInfo>\n"
        '{\n    public string Name => "Tmdb";\n}\n'
    ),
    "Plugins/Scan.cs": (
        "namespace Plugins;\n"
        "public interface IHandler {}\npublic interface IPlugin {}\n"
        "public static class Scan {\n"
        "    public static void Wire(object services, System.Type[] types) {\n"
        "        services.Scan(s => s.AddClasses(c => c.AssignableTo<IHandler>()));\n"
        "        foreach (var t in types) { if (typeof(IPlugin).IsAssignableFrom(t)) {} }\n"
        "    }\n"
        "}\n"
    ),
    "Plugins/OrderHandler.cs": "namespace Plugins;\npublic class OrderHandler : IHandler {}\n",
    "Plugins/AudioPlugin.cs": "namespace Plugins;\npublic class AudioPlugin : IPlugin {}\n",
    "Plugins/ExportedPart.cs": (
        "namespace Plugins;\n[System.ComponentModel.Composition.Export(typeof(object))]\n"
        "public class ExportedPart {}\n"
    ),
    "Unused/OrphanTask.cs": (
        "namespace Unused;\nusing Model;\npublic class OrphanTask : IUnscanned { public void Go() {} }\n"
    ),
    # Same simple name as the discovered task, implementing nothing.
    "Other/DeleteLogFileTask.cs": "namespace Other;\npublic class DeleteLogFileTask {}\n",
    # Scans over framework types say nothing about plugins.
    "Host/Cleanup.cs": (
        "namespace Host;\npublic static class Cleanup {\n"
        "    public static void Run(System.Type t, object c) {\n"
        "        if (typeof(IDisposable).IsAssignableFrom(t)) {}\n"
        "        var all = c.GetExports<System.IComparable>();\n"
        "    }\n}\n"
    ),
    "Unused/DisposableThing.cs": (
        "namespace Unused;\npublic class DisposableThing : IDisposable { public void Dispose() {} }\n"
    ),
    "Unused/ComparableThing.cs": (
        "namespace Unused;\npublic class ComparableThing : IComparable "
        "{ public int CompareTo(object o) => 0; }\n"
    ),
    # A test scanning its host, and an NUnit assertion, load nothing.
    "Model/ITestOnly.cs": "namespace Model;\npublic interface ITestOnly {}\npublic interface INunit {}\n",
    "tests/HostTests.cs": (
        "namespace Tests;\nusing Model;\npublic class HostTests {\n"
        "    public void Scan(Host.ApplicationHost h, object x) {\n"
        "        h.GetExports<ITestOnly>();\n"
        "    }\n}\n"
    ),
    "Plugins/Assertions.cs": (
        "namespace Plugins;\nusing Model;\npublic static class Assertions {\n"
        "    public static void Check(object x) { Assert.That(x, Is.AssignableTo<INunit>()); }\n}\n"
    ),
    "Unused/TestOnlyImpl.cs": "namespace Unused;\nusing Model;\npublic class TestOnlyImpl : ITestOnly {}\n",
    "Unused/NunitImpl.cs": "namespace Unused;\nusing Model;\npublic class NunitImpl : INunit {}\n",
}


def _report(root: Path, custom_sources: dict[str, bytes] | None = None):
    source_map = (
        custom_sources
        if custom_sources is not None
        else {rel: text.encode() for rel, text in _FILES.items()}
    )
    for rel, source in source_map.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(source)
    parser = ASTParser()
    builder = GraphBuilder(repo_path=root)
    for fi in FileTraverser(root).traverse():
        builder.add_file(parser.parse_file(fi, source_map[fi.path]))
    builder.set_source_map(source_map)
    graph = builder.build()
    analyzer = DeadCodeAnalyzer(
        graph,
        git_meta_map={},
        parsed_files=builder._parsed_files,
        source_map=source_map,
        repo_root=root,
    )
    return analyzer.analyze({"min_confidence": 0.0})


def _flagged(report) -> set[str]:
    """Paths with an unused-export or unreachable-file finding."""
    return {
        f.file_path
        for f in report.findings
        if f.kind in (DeadCodeKind.UNUSED_EXPORT, DeadCodeKind.UNREACHABLE_FILE)
    }


def test_classes_the_runtime_discovers_by_type_are_not_flagged(tmp_path: Path) -> None:
    flagged = _flagged(_report(tmp_path))
    discovered = {
        "Tasks/DeleteLogFileTask.cs",  # GetExports<IScheduledTask>
        "Tasks/OptimizeTask.cs",  # through an abstract base
        "Providers/TmdbEpisodeProvider.cs",  # through an unresolved generic interface chain
        "Plugins/OrderHandler.cs",  # Scrutor AssignableTo<IHandler>()
        "Plugins/AudioPlugin.cs",  # typeof(IPlugin).IsAssignableFrom
        "Plugins/ExportedPart.cs",  # MEF [Export]
    }
    assert flagged.isdisjoint(discovered), flagged & discovered


def test_classes_no_production_scan_reaches_are_still_flagged(tmp_path: Path) -> None:
    flagged = _flagged(_report(tmp_path))
    assert {
        "Unused/OrphanTask.cs",  # IUnscanned is never scanned
        "Other/DeleteLogFileTask.cs",  # shares only a simple name with a discovered class
        "Unused/DisposableThing.cs",  # a scan over IDisposable (the parser drops BCL bases too)
        "Unused/ComparableThing.cs",  # a scan over a System.-qualified type
        "Unused/TestOnlyImpl.cs",  # scanned only by a test
        "Unused/NunitImpl.cs",  # Is.AssignableTo<> is an assertion
    } <= flagged, flagged


def test_generic_arguments_and_namespaces_are_dropped_from_a_base_name() -> None:
    blob = b"var p = host.GetExports<Model.IRemoteMetadataProvider<Episode, EpisodeInfo>>();\n"
    assert read_scans(nx.DiGraph(), {"Host.cs": blob}).types == {"IRemoteMetadataProvider"}
    assert bare_type_name("Model.IFoo<A, B>") == "IFoo"


def test_scans_over_framework_types_and_assertions_name_nothing() -> None:
    blob = (
        b"if (typeof(IDisposable).IsAssignableFrom(t)) {}\n"
        b"var a = host.GetExports<System.Collections.IList>();\n"
        b"Assert.That(x, Is.AssignableTo<IPlugin>());\n"
        b"x.Should().BeAssignableTo<IPlugin>();\n"
    )
    assert read_scans(nx.DiGraph(), {"Host.cs": blob}).types == set()


def test_custom_export_attributes_reach_mef_roots(tmp_path: Path) -> None:
    sources = {
        "App.csproj": b'<Project Sdk="Microsoft.NET.Sdk" />\n',
        "Contracts.cs": (
            b"public interface IContextMenuEntry { void Execute(); }\n"
            b"[MetadataAttribute]\n"
            b"[AttributeUsage(AttributeTargets.Class, AllowMultiple = false)]\n"
            b"public sealed class ExportContextMenuEntryAttribute : ExportAttribute {\n"
            b'    public ExportContextMenuEntryAttribute() : base("ContextMenuEntry", typeof(IContextMenuEntry)) { }\n'
            b"}\n"
            b"[AttributeUsage(AttributeTargets.Class)]\n"
            b"public class ExportSubContextMenuEntryAttribute : ExportContextMenuEntryAttribute { }\n"
            b"public class PlainAttribute : Attribute { }\n"
        ),
        "SaveCodeContextMenuEntry.cs": (
            b'[ExportContextMenuEntry(Header = "Save code")]\n'
            b"public sealed class SaveCodeContextMenuEntry : IContextMenuEntry { public void Execute() { } }\n"
        ),
        "SubContextMenuEntry.cs": (
            b"[ExportSubContextMenuEntry]\n"
            b"public sealed class SubContextMenuEntry : IContextMenuEntry { public void Execute() { } }\n"
        ),
        "PlainDecorated.cs": (b"[Plain]\npublic sealed class PlainDecorated { }\n"),
        "CSharpLanguage.cs": (b"[Export(typeof(Language))]\npublic class CSharpLanguage { }\n"),
    }

    flagged = _flagged(_report(tmp_path, sources))
    assert "SaveCodeContextMenuEntry.cs" not in flagged
    assert "SubContextMenuEntry.cs" not in flagged
    assert "CSharpLanguage.cs" not in flagged
    assert "PlainDecorated.cs" in flagged


def test_com_visible_true_holds_a_class_wherever_it_sits_in_an_attribute_list(
    tmp_path: Path,
) -> None:
    guid = '[Guid("8A1B2C3D-4E5F-4A6B-8C7D-9E0F1A2B3C4D")]'
    files = {
        "Shell.csproj": '<Project Sdk="Microsoft.NET.Sdk" />\n',
        "OverlayIcon.cs": f"[ComVisible(true)]\n{guid}\npublic class OverlayIcon {{ }}\n",
        "Qualified.cs": (
            "[System.Runtime.InteropServices.ComVisibleAttribute(true)]\npublic class Qualified { }\n"
        ),
        "ShortQualified.cs": (
            "[global::System.Runtime.InteropServices.ComVisible(true)]\n"
            "public class ShortQualified { }\n"
        ),
        "FirstInList.cs": (
            '[ComVisible(true), Guid("1A1B2C3D-4E5F-4A6B-8C7D-9E0F1A2B3C4D")]\n'
            "public class FirstInList { }\n"
        ),
        "LastInList.cs": (
            '[Guid("2A1B2C3D-4E5F-4A6B-8C7D-9E0F1A2B3C4D"), ComVisible(true)]\n'
            "public class LastInList { }\n"
        ),
        "SplitList.cs": (
            '[\n    Guid("3A1B2C3D-4E5F-4A6B-8C7D-9E0F1A2B3C4D"),\n    ComVisible( true )\n]\n'
            "public class SplitList { }\n"
        ),
        "TypeTarget.cs": "[type: ComVisible(visibility: true)]\npublic class TypeTarget { }\n",
        "Hidden.cs": f"[ComVisible(false)]\n{guid}\npublic class Hidden {{ }}\n",
        "HiddenInList.cs": (
            '[Guid("4A1B2C3D-4E5F-4A6B-8C7D-9E0F1A2B3C4D"), ComVisible(false)]\n'
            "public class HiddenInList { }\n"
        ),
        "GuidOnly.cs": f"{guid}\npublic class GuidOnly {{ }}\n",
        "LookAlike.cs": "[MyComVisible(true)]\npublic class LookAlike { }\n",
        # A target other than type: applies to the whole list, never to the type.
        "PropTarget.cs": (
            '[property: DisplayName("X"), ComVisible(true)]\npublic record PropTarget(int X);\n'
        ),
        # Assembly-level files stay reachable; the public class is still an unused export.
        "AsmList.cs": (
            '[assembly: Guid("5A1B2C3D-4E5F-4A6B-8C7D-9E0F1A2B3C4D"), ComVisible(true)]\n'
            "public class AsmList { }\n"
        ),
        "ModList.cs": (
            '[module: Guid("6A1B2C3D-4E5F-4A6B-8C7D-9E0F1A2B3C4D"), ComVisible(true)]\n'
            "public class ModList { }\n"
        ),
    }
    flagged = _flagged(_report(tmp_path, {k: v.encode() for k, v in files.items()}))
    held = {
        "OverlayIcon.cs",
        "Qualified.cs",
        "ShortQualified.cs",
        "FirstInList.cs",
        "LastInList.cs",
        "SplitList.cs",
        "TypeTarget.cs",
    }
    assert flagged.isdisjoint(held), flagged & held
    assert {
        "Hidden.cs",
        "HiddenInList.cs",
        "GuidOnly.cs",
        "LookAlike.cs",
        "PropTarget.cs",
        "AsmList.cs",
        "ModList.cs",
    } <= flagged, flagged


#: A repository's own type finder, the library assembly scans and Razor's
#: ``@addTagHelper``: shapes from nopCommerce, plus the controls.
_HOST_FILES = {
    "App.csproj": '<Project Sdk="Microsoft.NET.Sdk.Web" />\n',
    "Core/TypeFinder.cs": (
        "namespace Core;\nusing System;\nusing System.Linq;\n"
        "public interface ITypeFinder {\n"
        "    IEnumerable<Type> FindClassesOfType<T>(bool onlyConcrete = true);\n"
        "    IEnumerable<Type> FindClassesOfType(Type assignTypeFrom, bool onlyConcrete = true);\n"
        "}\n"
        "public class AppTypeFinder : ITypeFinder {\n"
        "    public IEnumerable<Type> FindClassesOfType<T>(bool onlyConcrete = true)\n"
        "        => FindClassesOfType(typeof(T), onlyConcrete);\n"
        "    public IEnumerable<Type> FindClassesOfType(Type assignTypeFrom, bool onlyConcrete = true)\n"
        "    {\n"
        "        foreach (var a in AppDomain.CurrentDomain.GetAssemblies())\n"
        "            foreach (var t in a.GetTypes())\n"
        "                if (assignTypeFrom.IsAssignableFrom(t)) yield return t;\n"
        "    }\n"
        "    public Type FindPlugin(Assembly a)\n"
        '        => a.GetTypes().FirstOrDefault(t => typeof(Core.IStartup).IsAssignableFrom(t) && t.Name == "X");\n'
        "}\n"
        "public interface IStartup {}\npublic interface IConsumer<T> {}\npublic interface IUnfound {}\n"
        "public interface INeverScanned {}\n"
    ),
    "Core/Engine.cs": (
        "namespace Core;\npublic class Engine {\n"
        "    public void Start(ITypeFinder finder, object services) {\n"
        "        var startups = finder.FindClassesOfType<IStartup>();\n"
        "        var consumers = finder.FindClassesOfType(typeof(IConsumer<>)).ToList();\n"
        "        services.AddValidatorsFromAssemblies(assemblies);\n"
        "        runner.ConfigureRunner(rb => rb.ScanIn(assemblies).For.Migrations());\n"
        "        services.AddSingleton<IUnfound>(null);\n"
        "    }\n}\n"
    ),
    "Plugins/PluginStartup.cs": "namespace Plugins;\npublic class PluginStartup : Core.IStartup {}\n",
    "Plugins/OrderConsumer.cs": (
        "namespace Plugins;\npublic class OrderConsumer : Core.IConsumer<OrderPlaced> {}\n"
    ),
    "Plugins/AddressValidator.cs": (
        "namespace Plugins;\npublic class AddressValidator : AbstractValidator<Address> {}\n"
    ),
    "Plugins/AddPriceColumn.cs": "namespace Plugins;\npublic class AddPriceColumn : Migration {}\n",
    "Plugins/AutoUpgrade.cs": (
        "namespace Plugins;\npublic class AutoUpgrade : AutoReversingMigration {}\n"
    ),
    "Web/PriceTagHelper.cs": "namespace Web;\npublic class PriceTagHelper : TagHelper {}\n",
    "Web/NopTextArea.cs": "namespace Web;\npublic class NopTextArea : TextAreaTagHelper {}\n",
    "Web/LabelTagHelper.cs": (
        'namespace Web;\n[HtmlTargetElement("label")]\n'
        "public class LabelTagHelper : Microsoft.AspNetCore.Mvc.TagHelpers.LabelTagHelper {}\n"
    ),
    # A validator through the repository's own base, in a project that the
    # registering one does not reference: a host loads plugin assemblies.
    "Core/BaseValidator.cs": (
        "namespace Core;\npublic abstract class BaseValidator<T> : AbstractValidator<T> {}\n"
    ),
    "Extra/Extra.csproj": '<Project Sdk="Microsoft.NET.Sdk" />\n',
    "Extra/CityValidator.cs": (
        "namespace Extra;\npublic class CityValidator : Core.BaseValidator<City> {}\n"
    ),
    # A question about one type in hand, not a scan.
    "Core/MappingRules.cs": (
        "namespace Core;\npublic abstract class BaseModel {}\npublic class MappingRules {\n"
        "    public bool Skip(object map) => typeof(BaseModel).IsAssignableFrom(map.DestinationType)\n"
        "        || map.SourceType.IsSubclassOf(typeof(BaseModel));\n"
        "}\n"
    ),
    "Unused/OldModel.cs": "namespace Unused;\npublic class OldModel : Core.BaseModel {}\n",
    "Views/_ViewImports.cshtml": (
        "@addTagHelper *, Microsoft.AspNetCore.Mvc.TagHelpers\n@addTagHelper *, App\n"
    ),
    "Views/Home/Index.cshtml": '<script src="~/js/site.js"></script>\n',
    "wwwroot/js/site.js": "function hello() { return 1; }\n",
    # Controls: an interface named by a generic call that is not a type
    # finder, one nothing names, and a library base whose scan is absent.
    "Unused/UnfoundImpl.cs": "namespace Unused;\npublic class UnfoundImpl : Core.IUnfound {}\n",
    "Unused/NeverScanned.cs": "namespace Unused;\npublic class NeverScanned : Core.INeverScanned {}\n",
    "Unused/NotAProfile.cs": "namespace Unused;\npublic class NotAProfile : Profile {}\n",
}


def test_types_a_repo_type_finder_library_scan_or_razor_loads_are_not_flagged(
    tmp_path: Path,
) -> None:
    flagged = _flagged(_report(tmp_path, {k: v.encode() for k, v in _HOST_FILES.items()}))
    assert flagged.isdisjoint(
        {
            "Plugins/PluginStartup.cs",  # FindClassesOfType<IStartup>()
            "Plugins/OrderConsumer.cs",  # FindClassesOfType(typeof(IConsumer<>))
            "Plugins/AddressValidator.cs",  # AddValidatorsFromAssemblies
            "Plugins/AddPriceColumn.cs",  # FluentMigrator ScanIn, through Migration
            "Plugins/AutoUpgrade.cs",
            "Web/PriceTagHelper.cs",  # @addTagHelper *, App
            "Web/NopTextArea.cs",  # through an ASP.NET Core tag helper base
            "Web/LabelTagHelper.cs",  # through [HtmlTargetElement]
            "Extra/CityValidator.cs",  # through the repository's own validator base
            "wwwroot/js/site.js",  # served by a Razor view
        }
    ), flagged
    assert {
        "Unused/UnfoundImpl.cs",
        "Unused/NeverScanned.cs",
        "Unused/OldModel.cs",  # BaseModel is tested, never scanned for
        "Unused/NotAProfile.cs",  # no AutoMapper registration in this repo
    } <= flagged, flagged


def test_a_type_finder_is_a_method_testing_assembly_types_against_a_type_it_was_handed() -> None:
    generic = (
        "public IEnumerable<Type> Find<T>() {\n"
        "    return asm.GetTypes().Where(t => typeof(T).IsAssignableFrom(t));\n}"
    )
    fixed = (
        "public Type FindPlugin() {\n"
        "    return asm.GetTypes().First(t => typeof(IPlugin).IsAssignableFrom(t));\n}"
    )
    handed = (
        "public IEnumerable<Type> Sub(Type baseType) {\n"
        "    return asm.GetExportedTypes().Where(t => t.IsSubclassOf(baseType));\n}"
    )
    assert _is_type_finder("Find", generic)
    assert not _is_type_finder("FindPlugin", fixed)
    field = (
        "public IEnumerable<Type> Get() {\n"
        "    return asm.GetTypes().Where(t => _pluginType.IsAssignableFrom(t));\n}"
    )
    assert _is_type_finder("Sub", handed)
    assert not _is_type_finder("Get", field)


def test_a_method_handing_its_type_parameter_to_a_type_finder_is_one(tmp_path: Path) -> None:
    """The shape ShareX registers uploaders with: ``CacheServices<TKey, TService>()``."""
    files = {
        "App.csproj": '<Project Sdk="Microsoft.NET.Sdk" />\n',
        # The licence header: blanking a comment must not move the line spans.
        "Helpers.cs": (
            "/*\n" + " licence\n" * 12 + "*/\nnamespace App;\npublic static class Helpers {\n"
            "    public static int Unrelated<T>() { return 1; }\n"
            "    public static IEnumerable<T> GetInstances<T>() where T : class {\n"
            "        Type baseType = typeof(T);\n"
            "        return baseType.Assembly.GetTypes().Where(t => t.IsSubclassOf(baseType))\n"
            "            .Select(t => Activator.CreateInstance(t) as T);\n"
            "    }\n}\n"
        ),
        "Factory.cs": (
            "namespace App;\npublic abstract class Service<TKey> {}\n"
            "public abstract class ImageService : Service<int> {}\n"
            "public abstract class Idle {}\n"
            "public static class Factory {\n"
            "    public static object Images = Cache<int, ImageService>();\n"
            "    public static object Other = Helpers.Unrelated<Idle>();\n"
            "    private static object Cache<TKey, TService>() where TService : Service<TKey> {\n"
            "        return Helpers.GetInstances<TService>();\n"
            "    }\n}\n"
        ),
        "Imgur.cs": "namespace App;\npublic class Imgur : ImageService {}\n",
        "Sleeper.cs": "namespace App;\npublic class Sleeper : Idle {}\n",
    }
    flagged = _flagged(_report(tmp_path, {k: v.encode() for k, v in files.items()}))
    assert "Imgur.cs" not in flagged
    assert "Sleeper.cs" in flagged


def _scans(source: str, path: str = "Host.cs") -> set[str]:
    graph = nx.DiGraph()
    graph.add_node(path)
    for number, line in enumerate(source.split("\n"), 1):
        if line.startswith("M "):  # one-line member, marked for the span
            symbol = f"{path}::{number}"
            name = line.split("(")[0].split("<")[0].split()[-1]
            graph.add_node(symbol, kind="method", name=name, start_line=number, end_line=number)
            graph.add_edge(path, symbol, edge_type="defines")
    return read_scans(graph, {path: source.encode()}).types


def test_a_type_test_is_a_scan_only_over_a_set_of_types() -> None:
    loop = "foreach (var t in all) if (typeof(IPlugin).IsAssignableFrom(t)) {}"
    assert _scans(f"M void Load() {{ {loop} }}") == {"IPlugin"}
    assert _scans("M void Load() { all.Where(t => t.IsSubclassOf(typeof(Base))); }") == {"Base"}
    assert _scans(
        "static x = typeof(Base).Assembly.GetTypes().Where(Ok(typeof(Base).IsAssignableFrom(q.T)));"
    ) == {"Base"}
    in_hand = "M bool Ok(Type t) => typeof(IPlugin).IsAssignableFrom(t);"
    assert _scans(in_hand) == set()
    assert _scans(in_hand + " // GetTypes()") == set()
    assert (
        _scans(f"Dictionary<string, Type> cache;\nM void Other() {{ a.GetTypes(); }}\n{in_hand}")
        == set()
    )


def test_a_loop_comparing_or_handing_a_spelled_type_scans_for_it() -> None:
    compare = (
        "M void Add(Assembly a) { a.GetTypes().Where(x => x.GetInterfaces()"
        ".Any(y => y.GetGenericTypeDefinition() == typeof(IEventHandler<>))); }"
    )
    assert _scans(compare) == {"IEventHandler"}
    handed = (
        "M void Map() { foreach (var type in Assembly.GetExecutingAssembly().GetTypes())"
        " { if (type.HasInterface(typeof(ICommandHandler<>))) {} } }"
    )
    assert _scans(handed) == {"ICommandHandler"}
    # One type in hand, or a call on something other than the loop variable.
    assert _scans("M bool Is(Type t) => t.GetGenericTypeDefinition() == typeof(IFoo<>);") == set()
    assert (
        _scans("M void Reg() { foreach (var t in a.GetTypes()) services.Add(typeof(IBar), t); }")
        == set()
    )
    # Plain equality picks one type, not its subclasses.
    assert _scans("M void F(Assembly a) { a.GetTypes().Where(t => t == typeof(Base)); }") == set()
    assert (
        _scans("M void F(Type s) { var all = a.GetTypes(); if (s == typeof(IUnused)) {} }") == set()
    )
    over_interfaces = (
        "M void F(Assembly a) { a.GetTypes().Where(x => x.GetInterfaces()"
        ".Any(y => y == typeof(IPublisher))); }"
    )
    assert _scans(over_interfaces) == {"IPublisher"}
    assert _scans(
        "M void F(Assembly a) { a.GetTypes().Where(x => x.BaseType == typeof(Entity)); }"
    ) == {"Entity"}


def test_an_instance_created_from_a_computed_type_scans_for_its_contract() -> None:
    assert _scans("M void L(Type t) { var p = (IPlugin)Activator.CreateInstance(t); }") == {
        "IPlugin"
    }
    assert _scans("M void L(Type t) { var p = Activator.CreateInstance(t, a) as IJob; }") == {
        "IJob"
    }
    # Another instance of a type already created scans for nothing.
    copied = "(ICompression)Activator.CreateInstance(m_interfaces[ext].GetType(), stream, mode)"
    assert _scans(f"M ICompression L(string ext) {{ return {copied}; }}") == set()
    assert (
        _scans("M void L(object o) { var p = Activator.CreateInstance(o.GetType()) as IJob; }")
        == set()
    )
    # A named class is a use of its name, and a cast to object loads nothing.
    assert _scans("M void L() { var p = (IPlugin)Activator.CreateInstance(typeof(Pdf)); }") == set()
    assert _scans("M void L(Type t) { var p = (object)Activator.CreateInstance(t); }") == set()
    # A type built from one the code spells out is that type, not a scan.
    built = "var t = typeof(Converter<,>).MakeGenericType(a, b); "
    assert (
        _scans(f"M void L() {{ {built}var p = (JsonConverter)Activator.CreateInstance(t)!; }}")
        == set()
    )
    assert (
        _scans(f"M void L() {{ {built}var p = Activator.CreateInstance(t) as JsonConverter; }}")
        == set()
    )


def test_the_types_a_finder_call_hands_over() -> None:
    find = "M Type[] Find(Assembly a, Type want) => a.GetTypes().Where(t => want.IsAssignableFrom(t));\n"
    assert _scans(find + "Find(typeof(Host).Assembly, typeof(IPlugin)).ToArray();") == {"IPlugin"}
    assert _scans("x = GetExports<IFoo<A<B>, IIdle>>();") == {"IFoo"}
    assert _scans('Log("GetExports<IFoo>()"); // GetExports<IFoo>()') == set()
    assert _scans("Assert.That(x, Is.Not.AssignableTo<IFoo>());") == set()
    assert _scans("x = GetExports<IFoo>();", "docs/examples/Scan.cs") == set()


def test_declaring_a_method_named_like_a_registration_registers_nothing() -> None:
    assert _scans("public static void AddMaps(this X x) {}") == set()
    assert "Profile" in _scans("cfg.AddMaps(assembly);")


def test_a_razor_directive_loads_tag_helpers_unless_commented_or_for_the_framework() -> None:
    def scans(view: str) -> set[str]:
        return read_scans(nx.DiGraph(), {"_ViewImports.cshtml": view.encode()}).types

    assert scans("@addTagHelper *, App\n") == {"ITagHelper"}
    assert scans("@addTagHelper *, Microsoft.AspNetCore.Mvc.TagHelpers\n") == set()
    assert scans("@*\n@addTagHelper *, App\n*@") == set()


def test_a_script_tag_in_a_razor_comment_serves_nothing(tmp_path: Path) -> None:
    files = {
        "Views/Home.cshtml": '@* <script src="~/js/old.js"></script> *@\n<script src="~/js/site.js"></script>\n',
        "wwwroot/js/old.js": "function old() { return 1; }\n",
        "wwwroot/js/site.js": "function site() { return 1; }\n",
    }
    flagged = _flagged(_report(tmp_path, {k: v.encode() for k, v in files.items()}))
    assert "wwwroot/js/old.js" in flagged
    assert "wwwroot/js/site.js" not in flagged


def test_types_handed_to_a_finder_by_variable_or_registered_by_name_ending(tmp_path: Path) -> None:
    """Autofac module shapes: a loop over open generic types, and a name filter."""
    files = {
        "App.csproj": '<Project Sdk="Microsoft.NET.Sdk" />\n',
        "Module.cs": (
            "namespace App;\npublic interface ICommandHandler<T> {}\npublic interface IIdle {}\n"
            "public interface IOrders {}\npublic class Module {\n"
            "    protected void Load(ContainerBuilder builder) {\n"
            "        var open = new[] { typeof(ICommandHandler<>), typeof(IValidator<>) };\n"
            "        foreach (var type in open)\n"
            "            builder.RegisterAssemblyTypes(asm).AsClosedTypesOf(type);\n"
            '        builder.RegisterAssemblyTypes(asm).Where(t => t.Name.EndsWith("Repository"));\n'
            "    }\n"
            "    public object[] Other() => new[] { typeof(IIdle) };\n"
            '    public bool IsStore(object t) => t.Name.EndsWith("Store");\n}\n'
        ),
        "PayHandler.cs": "namespace App;\ninternal class PayOrder : ICommandHandler<int> {}\n",
        "CityRules.cs": "namespace App;\ninternal class CityRules : AbstractValidator<City> {}\n",
        "OrderRepository.cs": "namespace App;\npublic class OrderRepository : IOrders {}\n",
        "OrderStore.cs": "namespace App;\npublic class OrderStore : IOrders {}\n",
        "Sleeper.cs": "namespace App;\npublic class Sleeper : IIdle {}\n",
    }
    flagged = _flagged(_report(tmp_path, {k: v.encode() for k, v in files.items()}))
    assert flagged == {"Module.cs", "OrderStore.cs", "Sleeper.cs"}


def test_a_view_names_a_component_without_its_ending_or_as_a_tag(tmp_path: Path) -> None:
    files = {
        "App.csproj": '<Project Sdk="Microsoft.NET.Sdk.Web" />\n',
        "Views/Home.cshtml": '@await Component.InvokeAsync("CategoryMenu")\n<vc:cart-badge />\n',
        "bundleconfig.json": '[{"outputFileName": "a.min.js", "inputFiles": ["wwwroot/js/a.js"]}]\n',
        "wwwroot/js/a.js": "function a() { return 1; }\n",
    }
    for name in ("CategoryMenu", "CartBadge", "Forgotten"):
        files[f"Components/{name}ViewComponent.cs"] = (
            f"namespace App;\npublic class {name}ViewComponent : ViewComponent {{}}\n"
        )
    flagged = _flagged(_report(tmp_path, {k: v.encode() for k, v in files.items()}))
    assert flagged == {"Components/ForgottenViewComponent.cs"}


def test_xaml_names_a_markup_extension_without_its_ending(tmp_path: Path) -> None:
    files = {
        "App.csproj": '<Project Sdk="Microsoft.NET.Sdk" />\n',
        "Page.xaml": (
            '<Page xmlns:wpf="clr-namespace:App.Wpf">\n'
            '  <TextBlock Text="{wpf:Text Key=Title}" />\n</Page>\n'
        ),
    }
    for name in ("Text", "Unused"):
        files[f"Wpf/{name}Extension.cs"] = (
            f"namespace App.Wpf;\npublic class {name}Extension : MarkupExtension {{}}\n"
        )
    flagged = _flagged(_report(tmp_path, {k: v.encode() for k, v in files.items()}))
    assert flagged == {"Wpf/UnusedExtension.cs"}


def test_abp_module_registers_its_conventional_classes(tmp_path: Path) -> None:
    files = {
        "App.csproj": '<Project Sdk="Microsoft.NET.Sdk" />\n',
        "AppModule.cs": (
            "namespace App;\n[DependsOn(typeof(AbpDddDomainModule))]\n"
            "public class AppModule : AbpModule {}\n"
        ),
        "IPaymentMethod.cs": "namespace App;\npublic interface IPaymentMethod : ITransientDependency {}\n",
        "Paypal.cs": "namespace App;\npublic class Paypal : IPaymentMethod {}\n",
        "OrderHandler.cs": (
            "namespace App;\npublic class OrderHandler : IDistributedEventHandler<OrderEto> {}\n"
        ),
        "UserService.cs": (
            "namespace App;\n[ExposeServices(typeof(IdentityUserAppService))]\n"
            "public class UserService : IdentityUserAppService {}\n"
        ),
        "IBasketRepository.cs": "namespace App;\npublic interface IBasketRepository : IRepository {}\n",
        "BasketRepository.cs": "namespace App;\npublic class BasketRepository : IBasketRepository {}\n",
        "Leftover.cs": "namespace App;\npublic class Leftover {}\n",
    }
    flagged = _flagged(_report(tmp_path, {k: v.encode() for k, v in files.items()}))
    # A module itself is used only when another module or the host names it.
    assert flagged == {"Leftover.cs", "AppModule.cs"}


def test_a_depends_on_outside_an_abp_module_registers_nothing(tmp_path: Path) -> None:
    files = {
        "App.csproj": '<Project Sdk="Microsoft.NET.Sdk" />\n',
        "Step.cs": "namespace App;\n[DependsOn(typeof(Build))]\npublic class Step : Task {}\n",
        "Service.cs": "namespace App;\npublic class Service : ITransientDependency {}\n",
    }
    flagged = _flagged(_report(tmp_path, {k: v.encode() for k, v in files.items()}))
    assert "Service.cs" in flagged


def test_abp_markers_register_nothing_without_a_module(tmp_path: Path) -> None:
    files = {
        "App.csproj": '<Project Sdk="Microsoft.NET.Sdk" />\n',
        "Service.cs": "namespace App;\npublic class Service : ITransientDependency {}\n",
    }
    flagged = _flagged(_report(tmp_path, {k: v.encode() for k, v in files.items()}))
    assert flagged == {"Service.cs"}


def test_comments_name_nothing_in_views_and_xaml(tmp_path: Path) -> None:
    files = {
        "App.csproj": '<Project Sdk="Microsoft.NET.Sdk" />\n',
        "Views/Home.cshtml": "@* <vc:old-menu /> *@\n<p>hi</p>\n",
        "Page.xaml": '<Page><!-- {local:Gone} --><TextBlock Text="{Text Key=Title}" /></Page>\n',
        "OldMenuViewComponent.cs": "namespace App;\npublic class OldMenuViewComponent {}\n",
        "GoneExtension.cs": "namespace App;\npublic class GoneExtension {}\n",
        "TextExtension.cs": "namespace App;\npublic class TextExtension {}\n",
    }
    flagged = _flagged(_report(tmp_path, {k: v.encode() for k, v in files.items()}))
    assert flagged == {"OldMenuViewComponent.cs", "GoneExtension.cs"}


def test_a_suffix_filter_in_a_comment_registers_nothing() -> None:
    graph = nx.DiGraph()
    source = 'class R { void M(Assembly a) { a.GetTypes(); // t.Name.EndsWith("Repository")\n } }'
    graph.add_node("R.cs")
    assert read_scans(graph, {"R.cs": source.encode()}).suffixes == ()


def test_an_abp_dependency_in_either_attribute_spelling_registers() -> None:
    from repowise.core.ingestion.framework_edges.dotnet_discovery import registered_bases

    for spelling in ("DependsOn", "DependsOnAttribute"):
        text = f"[{spelling}(typeof(CoreModule))]\npublic class AppModule : AbpModule {{}}\n"
        assert "ITransientDependency" in registered_bases(text)


def test_equality_and_declarations_scan_nothing() -> None:
    from repowise.core.ingestion.framework_edges.dotnet_discovery import registered_bases

    assert (
        _scans("M void F(Assembly a) { a.GetTypes().Where(t => t.Equals(typeof(Base))); }") == set()
    )
    assert registered_bases("public void  AddMaps() { }\n") == frozenset()
    assert "Profile" in registered_bases("cfg =>  cfg.AddMaps(asm);\n")


def test_code_names_a_component_only_by_a_string(tmp_path: Path) -> None:
    files = {
        "App.csproj": '<Project Sdk="Microsoft.NET.Sdk.Web" />\n',
        "Use.cs": (
            'namespace App;\npublic class Use { int Menu = 1; string id = "carouselWidget"; }\n'
        ),
        "MenuViewComponent.cs": "namespace App;\npublic class MenuViewComponent {}\n",
        "CarouselWidgetViewComponent.cs": (
            "namespace App;\npublic class CarouselWidgetViewComponent {}\n"
        ),
    }
    flagged = _flagged(_report(tmp_path, {k: v.encode() for k, v in files.items()}))
    # An identifier is no component name; a string handed to InvokeAsync is.
    assert "MenuViewComponent.cs" in flagged
    assert "CarouselWidgetViewComponent.cs" not in flagged


def test_a_container_registering_by_interface_reaches_every_implementation(tmp_path: Path) -> None:
    files = {
        "App.csproj": '<Project Sdk="Microsoft.NET.Sdk" />\n',
        "Startup.cs": (
            "namespace App;\npublic class Startup {\n"
            "    public void Add(IContainer c, Assembly[] assemblies) { c.RegisterMany(assemblies, reuse: Reuse.Singleton); }\n}\n"
        ),
        "IJoinProxy.cs": "namespace App;\npublic interface IJoinProxy { }\n",
        "JoinProxy.cs": "namespace App;\npublic class JoinProxy : IJoinProxy { }\n",
        "Hub.cs": "namespace App;\npublic class Hub { public Hub(IJoinProxy proxy) { } }\n",
        "Model.cs": "namespace App;\npublic class Model { }\n",
    }
    flagged = _flagged(_report(tmp_path, {k: v.encode() for k, v in files.items()}))
    assert "JoinProxy.cs" not in flagged and "Model.cs" in flagged


def test_a_registration_by_interface_reaches_only_implementations_of_a_used_one(
    tmp_path: Path,
) -> None:
    files = {
        "App.csproj": '<Project Sdk="Microsoft.NET.Sdk" />\n',
        "Module.cs": (
            "namespace App;\npublic class Module {\n"
            "    public void Load(ContainerBuilder b, Assembly a) {"
            " b.RegisterAssemblyTypes(a).AsImplementedInterfaces(); }\n}\n"
        ),
        # Declared, implemented twice and extended, but never resolved.
        "ISpin.cs": "namespace App;\npublic interface ISpin { }\npublic interface ISpinFast : ISpin { }\n",
        "Spin.cs": "namespace App;\npublic class Spin : ISpin { }\npublic class Spin2 : ISpin { }\n",
        "IClock.cs": "namespace App;\npublic interface IClock { }\n",
        "Clock.cs": "namespace App;\npublic class Clock : IClock { }\n",
        "Timer.cs": "namespace App;\npublic class Timer { public Timer(IClock clock) { } }\n",
    }
    flagged = _flagged(_report(tmp_path, {k: v.encode() for k, v in files.items()}))
    assert "Spin.cs" in flagged
    assert "Clock.cs" not in flagged


def test_registering_one_type_by_interface_reaches_nothing_else() -> None:
    graph = nx.DiGraph()
    graph.add_node("S.cs")
    source = "class S { void M(IContainer c) { c.RegisterMany<Foo>(); } }"
    assert not read_scans(graph, {"S.cs": source.encode()}).by_interface


def test_only_an_assembly_registration_by_interface_counts() -> None:
    def by_interface(code: str) -> bool:
        graph = nx.DiGraph()
        graph.add_node("S.cs")
        return read_scans(
            graph, {"S.cs": f"class S {{ void M() {{ {code} }} }}".encode()}
        ).by_interface

    assert by_interface("b.RegisterAssemblyTypes(asm).AsImplementedInterfaces();")
    assert by_interface("s.Scan(x => x.FromAssemblies(a).AddClasses().AsImplementedInterfaces());")
    assert not by_interface("b.RegisterType<Foo>().AsImplementedInterfaces();")


def test_a_lambda_making_a_registration_call_registers() -> None:
    from repowise.core.ingestion.framework_edges.dotnet_discovery import registered_bases

    assert "Profile" in registered_bases("Action register = () => AddMaps(assembly);\n")


def test_a_source_generated_registration_attribute_registers_its_class(tmp_path: Path) -> None:
    files = {
        "App.csproj": '<Project Sdk="Microsoft.NET.Sdk" />\n',
        "IClock.cs": "namespace App;\npublic interface IClock { }\n",
        "Clock.cs": "namespace App;\n[RegisterSingleton<IClock, Clock>]\npublic class Clock : IClock { }\n",
        "Settings.cs": (
            "namespace App;\n[RegisterSingleton<App.Settings>(Duplicate = DuplicateStrategy.Append)]\n"
            "public class Settings { }\n"
        ),
        "Page.cs": "namespace App;\n[RegisterTransient]\npublic class Page { }\n",
        "Plain.cs": "namespace App;\n[Serializable]\npublic class Plain { }\n",
    }
    flagged = _flagged(_report(tmp_path, {k: v.encode() for k, v in files.items()}))
    assert flagged.isdisjoint({"Clock.cs", "Settings.cs", "Page.cs"}), flagged
    assert "Plain.cs" in flagged


def test_a_view_names_a_component_class_without_the_ending(tmp_path: Path) -> None:
    files = {
        "App.csproj": '<Project Sdk="Microsoft.NET.Sdk.Web" />\n',
        "Views/List.cshtml": '<vc:pager view-model="Model" />\n@await Component.InvokeAsync("Footer")\n',
    }
    for name in ("Pager", "Footer", "Banner"):
        files[f"Components/{name}.cs"] = (
            f"namespace App;\npublic class {name} : ViewComponent {{}}\n"
        )
    flagged = _flagged(_report(tmp_path, {k: v.encode() for k, v in files.items()}))
    assert flagged == {"Components/Banner.cs"}


_ATTRIBUTE_FILES = {
    "Route.cs": (
        "namespace App;\npublic class RouteAttribute : Attribute {}\n"
        "public class GetRouteAttribute : RouteAttribute {}\n"
    ),
    "Marked.cs": '[Route("/a,b")]\npublic class Marked {}\n',
    "Qualified.cs": "[App.RouteAttribute]\npublic class Qualified {}\n",
    "Listed.cs": "[Serializable, Route]\npublic class Listed {}\n",
    "Targeted.cs": "[type: Route]\npublic class Targeted {}\n",
    "Derived.cs": "[GetRoute]\npublic class Derived {}\n",
    "Static.cs": "[Route]\npublic static class Static {}\n",
    "Child.cs": "public class Child : Marked {}\n",
    "Part.cs": "public partial class Part {}\n",
    "Part.Routes.cs": "[Route]\npublic partial class Part {}\n",
    "Other.cs": "[Obsolete, Column]\npublic class Other {}\n",
    "Plain.cs": "public class Plain {}\n",
}
_SCAN = (
    "public class Host {{\n  public void Run(System.Reflection.Assembly asm) {{\n"
    "    foreach (Type type in asm.GetTypes()) {{ if ({}) Add(type); }}\n  }}\n}}\n"
)


@pytest.mark.parametrize(
    "read",
    [
        "type.GetCustomAttributes(typeof(RouteAttribute), true).Length > 0",
        "type.GetCustomAttribute<RouteAttribute>() != null",
        "type.GetCustomAttributes<App.RouteAttribute>().Any()",
        "type.GetCustomAttribute<global::App.RouteAttribute>() != null",
        "type.IsDefined(typeof(RouteAttribute), false)",
        "type.IsDefined(typeof(global::App.RouteAttribute))",
        "Attribute.GetCustomAttribute(type, typeof(RouteAttribute)) != null",
        "Attribute.IsDefined(type.GetTypeInfo(), typeof(RouteAttribute))",
        "type.CustomAttributes.Any(a => a.AttributeType == typeof(RouteAttribute))",
    ],
)
def test_types_carrying_an_attribute_a_scan_reads_are_used(tmp_path: Path, read: str) -> None:
    sources = {rel: text.encode() for rel, text in _ATTRIBUTE_FILES.items()}
    sources["Host.cs"] = _SCAN.format(read).encode()
    flagged = _flagged(_report(tmp_path, sources))
    assert flagged & _ATTRIBUTE_FILES.keys() - {"Route.cs"} == {"Other.cs", "Plain.cs"}


@pytest.mark.parametrize(
    "body",
    [
        # One type in hand is no scan, and a filter on an inert mark looks for the others.
        "object Of(object o) => o.GetType().GetCustomAttribute<ColumnAttribute>();",
        "object All(Assembly a) => a.GetTypes().Where(t => !t.IsDefined(typeof(ObsoleteAttribute)));",
    ],
)
def test_reading_an_attribute_that_finds_no_type_keeps_nothing(tmp_path: Path, body: str) -> None:
    sources = {
        "Other.cs": _ATTRIBUTE_FILES["Other.cs"].encode(),
        "Host.cs": f"public class Host {{ public {body} }}\n".encode(),
    }
    assert "Other.cs" in _flagged(_report(tmp_path, sources))


@pytest.mark.parametrize(
    ("read", "held"), [("ExcludeFromCodeCoverageAttribute", True), ("OtherAttribute", False)]
)
def test_a_type_whose_inert_attribute_a_scan_reads_is_never_deletion_ready(
    tmp_path: Path, read: str, held: bool
) -> None:
    sources = {
        "App.csproj": b'<Project Sdk="Microsoft.NET.Sdk"></Project>',
        "Lib/Old.cs": (
            b"namespace App.Lib;\n[ExcludeFromCodeCoverage]\npublic class Old {}\n"
            b"public class Used { public void Go() {} }\n"
        ),
        "Main.cs": (
            b"using App.Lib;\nnamespace App;\n"
            b"class Run { Used u; void X(Used v) { v.Go(); } }\n"
        ),
        "Host.cs": (
            "public class Host { public object All(Assembly a) => "
            f"a.GetTypes().Where(t => t.IsDefined(typeof({read}))); }}\n"
        ).encode(),
    }
    (finding,) = [f for f in _report(tmp_path, sources).findings if f.symbol_name == "Old"]
    assert finding.safe_to_delete is not held, finding.evidence
    assert held is any("Carries [ExcludeFromCodeCoverage]" in e for e in finding.evidence)


@pytest.mark.parametrize("contract", ["IModuleAssemblyInitializer", "IModuleAssemblyCleanup"])
def test_a_module_hook_powershell_runs_is_not_dead(tmp_path: Path, contract: str) -> None:
    """PowerShell creates it when the binary module is imported or removed."""
    hook = f"using System.Management.Automation;\nnamespace Module;\npublic class Hook : {contract} {{ }}\n"
    files = {
        "Module/Hook.cs": hook.encode(),
        "Module/Forgotten.cs": b"namespace Module;\npublic class Forgotten : IOther { }\n",
    }
    flagged = _flagged(_report(tmp_path / "host", files))
    assert "Module/Hook.cs" not in flagged
    assert "Module/Forgotten.cs" in flagged
    own = {"Own/Contract.cs": f"namespace Own;\npublic interface {contract} {{ }}\n".encode()}
    assert "Module/Hook.cs" in _flagged(_report(tmp_path / "own", {**files, **own}))
