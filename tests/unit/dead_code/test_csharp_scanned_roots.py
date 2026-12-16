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

from repowise.core.analysis.dead_code import DeadCodeAnalyzer, DeadCodeKind
from repowise.core.analysis.dead_code.csharp_reachability import (
    _scanned_type_names,
    _simple_type_name,
)
from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder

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
    assert _scanned_type_names(nx.DiGraph(), {"Host.cs": blob}) == {"IRemoteMetadataProvider"}
    assert _simple_type_name("Model.IFoo<A, B>") == "IFoo"


def test_scans_over_framework_types_and_assertions_name_nothing() -> None:
    blob = (
        b"if (typeof(IDisposable).IsAssignableFrom(t)) {}\n"
        b"var a = host.GetExports<System.Collections.IList>();\n"
        b"Assert.That(x, Is.AssignableTo<IPlugin>());\n"
        b"x.Should().BeAssignableTo<IPlugin>();\n"
    )
    assert _scanned_type_names(nx.DiGraph(), {"Host.cs": blob}) == set()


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
        "        => a.GetTypes().FirstOrDefault(t => typeof(Core.IStartup).IsAssignableFrom(t) && t.Name == \"X\");\n"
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
        "namespace Web;\n[HtmlTargetElement(\"label\")]\n"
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


def test_a_type_finder_is_a_method_testing_assembly_types_against_a_type_it_was_handed() -> (
    None
):
    from repowise.core.analysis.dead_code.csharp_reachability import _is_type_finder

    generic = (
        b"public IEnumerable<Type> Find<T>() {\n"
        b"    return asm.GetTypes().Where(t => typeof(T).IsAssignableFrom(t));\n}"
    )
    fixed = (
        b"public Type FindPlugin() {\n"
        b"    return asm.GetTypes().First(t => typeof(IPlugin).IsAssignableFrom(t));\n}"
    )
    handed = (
        b"public IEnumerable<Type> Sub(Type baseType) {\n"
        b"    return asm.GetExportedTypes().Where(t => t.IsSubclassOf(baseType));\n}"
    )
    assert _is_type_finder("Find", generic)
    assert not _is_type_finder("FindPlugin", fixed)
    assert _is_type_finder("Sub", handed)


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
