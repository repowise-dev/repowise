"""C# files the compiler or a build tool consumes are marked reachability roots."""

from __future__ import annotations

from pathlib import Path

import networkx as nx
import pytest

from repowise.core.ingestion.framework_edges import add_framework_edges

from .test_csharp_framework_edges import _build_parsed_files, _ctx

ISEXTERNALINIT_FILE = (
    "namespace System.Runtime.CompilerServices;\ninternal static class IsExternalInit {}\n"
)
ISEXTERNALINIT_BLOCK = (
    "namespace System.Runtime.CompilerServices { internal static class IsExternalInit {} }\n"
)


def _roots(tmp_path: Path, files: dict[str, str]) -> set[str]:
    for name, text in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    parsed = _build_parsed_files(tmp_path)
    graph = nx.DiGraph()
    graph.add_nodes_from(parsed)
    add_framework_edges(graph, parsed, _ctx(tmp_path, parsed))
    return {p for p, d in graph.nodes(data=True) if d.get("is_reachability_root")}


@pytest.mark.parametrize(
    "text",
    [ISEXTERNALINIT_FILE, ISEXTERNALINIT_BLOCK],
    ids=["file-scoped-polyfill", "block-polyfill"],
)
def test_consumed_file_is_a_root(tmp_path: Path, text: str) -> None:
    assert _roots(tmp_path, {"A.cs": text}) == {"A.cs"}


def test_polyfill_name_in_another_namespace_is_not_a_root(tmp_path: Path) -> None:
    text = "namespace App;\ninternal static class IsExternalInit {}\n"
    assert _roots(tmp_path, {"A.cs": text}) == set()


def test_sibling_type_keeps_the_file_judged(tmp_path: Path) -> None:
    text = ISEXTERNALINIT_FILE + "public class DeadSibling { }\n"
    assert _roots(tmp_path, {"A.cs": text}) == set()


@pytest.mark.parametrize(
    "text",
    [
        "// [EfCoreConverter<X>] partial class A;\nSystem.Console.WriteLine(1);\n",
        'var s = "[EfCoreConverter<X>]";\n',
        'var s = @"\n[EfCoreConverter<X>]\npartial class A;\n";\n',
        "/* [EfCoreConverter<X>]\npartial class A; */\nSystem.Console.WriteLine(1);\n",
    ],
    ids=["line-comment", "string", "verbatim-string", "block-comment"],
)
def test_generator_marker_in_a_comment_or_string_is_not_a_root(tmp_path: Path, text: str) -> None:
    assert _roots(tmp_path, {"A.cs": text}) == set()


def test_generator_marker_on_a_bodiless_partial_class(tmp_path: Path) -> None:
    text = "using Vogen;\nnamespace App;\n[EfCoreConverter<UserId>]\ninternal partial class Conv;\n"
    assert _roots(tmp_path, {"A.cs": text}) == {"A.cs"}


def test_generator_marker_on_a_braced_partial_class(tmp_path: Path) -> None:
    text = (
        "using Vogen;\nnamespace App;\n[EfCoreConverter<UserId>]\ninternal partial class Conv { }\n"
    )
    assert _roots(tmp_path, {"A.cs": text}) == {"A.cs"}


def test_file_with_no_marker_and_no_type_is_not_a_root(tmp_path: Path) -> None:
    assert _roots(tmp_path, {"A.cs": "System.Console.WriteLine(1);\n"}) == set()


def test_file_based_app_with_directives_is_a_root(tmp_path: Path) -> None:
    text = '#:sdk Cake.Sdk\n#:package Newtonsoft.Json\nvar t = Argument<string>("target");\n'
    assert _roots(tmp_path, {"cake.cs": text}) == {"cake.cs"}


def test_directives_after_a_leading_comment_still_count(tmp_path: Path) -> None:
    text = "// build script\n#:package Spectre.Console\nSystem.Console.WriteLine(1);\n"
    assert _roots(tmp_path, {"run.cs": text}) == {"run.cs"}


def test_preprocessor_lines_are_not_app_directives(tmp_path: Path) -> None:
    text = "#pragma warning disable CS1591\n#region R\nSystem.Console.WriteLine(1);\n#endregion\n"
    assert _roots(tmp_path, {"A.cs": text}) == set()


@pytest.mark.parametrize(
    "text",
    [
        "using System.Management.Automation;\nnamespace App;\n"
        '[Cmdlet(VerbsCommon.Get, "Thing")]\npublic class GetThing : PSCmdlet { }\n',
        "using Microsoft.CodeAnalysis;\nnamespace App;\n"
        "[Generator]\npublic class Gen : IIncrementalGenerator { }\n",
        "using Microsoft.CodeAnalysis;\nnamespace App;\n"
        "[GeneratorAttribute(LanguageNames.CSharp)]\npublic class Gen : ISourceGenerator { }\n",
        "namespace App;\n"
        '[System.Management.Automation.CmdletAttribute("Get", "Thing")]\n'
        "public class GetThing { }\n",
        "using BenchmarkDotNet.Attributes;\nnamespace App;\n[MemoryDiagnoser]\n"
        "public class SortBench\n{\n    [Benchmark(Baseline = true)]\n"
        "    public void Sort() { }\n}\n",
    ],
    ids=["cmdlet", "generator", "generator-attribute", "qualified-cmdlet", "benchmark"],
)
def test_class_a_host_loads_by_reflection_is_a_root(tmp_path: Path, text: str) -> None:
    assert _roots(tmp_path, {"A.cs": text}) == {"A.cs"}


def test_benchmark_attributes_without_a_benchmark_method_are_not_a_root(
    tmp_path: Path,
) -> None:
    text = (
        "using BenchmarkDotNet.Attributes;\nnamespace App;\n[MemoryDiagnoser]\n"
        "public class NotABench\n{\n    public void Sort() { }\n}\n"
    )
    assert _roots(tmp_path, {"A.cs": text}) == set()


def test_cmdlet_next_to_an_unused_class_keeps_the_file_judged(tmp_path: Path) -> None:
    text = (
        "using System.Management.Automation;\nnamespace App;\n"
        '[Cmdlet(VerbsCommon.Get, "Thing")]\npublic class GetThing : PSCmdlet { }\n'
        "public class DeadSibling { }\n"
    )
    assert _roots(tmp_path, {"A.cs": text}) == set()


def test_benchmark_in_a_same_named_class_of_another_namespace_does_not_count(
    tmp_path: Path,
) -> None:
    text = (
        "using BenchmarkDotNet.Attributes;\n"
        "namespace A\n{\n    public class Bench\n    {\n"
        "        [Benchmark]\n        public void Sort() { }\n    }\n}\n"
        "namespace B\n{\n    public class Bench\n    {\n"
        "        public void Sort() { }\n    }\n}\n"
    )
    assert _roots(tmp_path, {"A.cs": text}) == set()


_ISOLATED_FUNCTION = (
    "using Microsoft.Azure.Functions.Worker;\nnamespace App;\npublic class OrderFn\n{\n"
    '    [Function("GetOrder")]\n'
    '    public object Run([HttpTrigger(AuthorizationLevel.Function, "get")] object req) => null;\n'
    "}\n"
)


@pytest.mark.parametrize(
    "text",
    [
        _ISOLATED_FUNCTION,
        "using Microsoft.Azure.WebJobs;\nnamespace App;\npublic static class Cleanup\n{\n"
        '    [FunctionName("Cleanup")]\n'
        '    public static void Run([TimerTrigger("0 */5 * * * *")] object timer) { }\n}\n',
        "namespace App;\npublic class Orchestrator\n{\n    [Function(nameof(Run))]\n"
        "    public void Run([OrchestrationTrigger] object context) { }\n}\n",
    ],
    ids=["isolated-http", "in-process-timer", "durable-orchestrator"],
)
def test_azure_function_class_is_a_root(tmp_path: Path, text: str) -> None:
    assert _roots(tmp_path, {"A.cs": text}) == {"A.cs"}


def test_function_attribute_without_a_trigger_is_not_a_root(tmp_path: Path) -> None:
    """linq2db's ``[Sql.Function]`` maps a method to SQL; nothing hosts it."""
    text = (
        "using LinqToDB;\nnamespace App;\npublic static class SqlFns\n{\n"
        '    [Sql.Function("LOWER")]\n    public static string Lower(string s) => s;\n}\n'
    )
    assert _roots(tmp_path, {"A.cs": text}) == set()


def test_azure_function_next_to_an_unused_class_keeps_the_file_judged(tmp_path: Path) -> None:
    text = _ISOLATED_FUNCTION + "public class DeadSibling { }\n"
    assert _roots(tmp_path, {"A.cs": text}) == set()


_CONTRACT = (
    "using System.ServiceModel;\nnamespace App;\n[ServiceContract]\n"
    "public interface IOrderService { [OperationContract] string Place(string id); }\n"
)
_SERVICE = "public class OrderService : IOrderService { public string Place(string id) => id; }\n"


def test_wcf_service_implementation_is_a_root(tmp_path: Path) -> None:
    files = {"IOrderService.cs": _CONTRACT, "OrderService.cs": "namespace App;\n" + _SERVICE}
    assert _roots(tmp_path, files) == {"OrderService.cs"}


def test_wcf_contract_and_service_in_one_file_is_a_root(tmp_path: Path) -> None:
    assert _roots(tmp_path, {"A.cs": _CONTRACT + _SERVICE}) == {"A.cs"}


def test_wcf_client_proxy_is_not_a_root(tmp_path: Path) -> None:
    proxy = (
        "namespace App;\n"
        "public class OrderServiceClient : ClientBase<IOrderService>, IOrderService\n"
        "{ public string Place(string id) => Channel.Place(id); }\n"
    )
    assert _roots(tmp_path, {"IOrderService.cs": _CONTRACT, "Client.cs": proxy}) == set()


def test_implementing_an_interface_without_service_contract_is_not_a_root(
    tmp_path: Path,
) -> None:
    files = {
        "IOrderService.cs": (
            "namespace App;\npublic interface IOrderService { string Place(string id); }\n"
        ),
        "OrderService.cs": "namespace App;\n" + _SERVICE,
    }
    assert _roots(tmp_path, files) == set()


def test_trigger_after_another_attribute_in_one_bracket_counts(tmp_path: Path) -> None:
    text = (
        'namespace App;\npublic class Resize\n{\n    [Function("Resize")]\n'
        '    public void Run([Blob("out"), BlobTrigger("in/{name}")] string blob) { }\n}\n'
    )
    assert _roots(tmp_path, {"A.cs": text}) == {"A.cs"}


def test_class_carrying_service_contract_itself_is_a_root(tmp_path: Path) -> None:
    text = (
        "using System.ServiceModel;\nnamespace App;\n[ServiceContract]\n"
        "public class Echo { [OperationContract] public string Say(string s) => s; }\n"
    )
    assert _roots(tmp_path, {"A.cs": text}) == {"A.cs"}


GLOBAL_ASAX = (
    '<%@ Application Codebehind="Global.asax.cs" Inherits="Sample.MvcApplication" '
    'Language="C#" %>\n'
)
GLOBAL_ASAX_CS = (
    "using System.Web;\nusing System.Web.Mvc;\nusing System.Web.Routing;\n\n"
    "namespace Sample\n{\n"
    "    public class MvcApplication : HttpApplication\n    {\n"
    "        protected void Application_Start() { }\n    }\n}\n"
)
HOME_CONTROLLER = (
    "using System.Web.Mvc;\n\nnamespace Sample.Controllers\n{\n"
    "    public class HomeController : Controller\n    {\n"
    "        public ActionResult Index() { return View(); }\n    }\n}\n"
)


def test_class_a_global_asax_inherits_is_a_root(tmp_path: Path) -> None:
    roots = _roots(tmp_path, {"Global.asax": GLOBAL_ASAX, "Global.asax.cs": GLOBAL_ASAX_CS})
    assert "Global.asax.cs" in roots


def test_single_quoted_inherits_is_a_root(tmp_path: Path) -> None:
    markup = "<%@ Application Codebehind='Global.asax.cs' Inherits='Sample.MvcApplication' %>\n"
    roots = _roots(tmp_path, {"Global.asax": markup, "Global.asax.cs": GLOBAL_ASAX_CS})
    assert "Global.asax.cs" in roots


def test_markup_names_the_class_by_namespace(tmp_path: Path) -> None:
    # Same bare name in another namespace: only the one the markup names roots.
    other = "namespace Other\n{\n    public class MvcApplication { }\n}\n"
    roots = _roots(
        tmp_path,
        {"Global.asax": GLOBAL_ASAX, "Global.asax.cs": GLOBAL_ASAX_CS, "Other.cs": other},
    )
    assert "Global.asax.cs" in roots
    assert "Other.cs" not in roots


@pytest.mark.parametrize(
    ("markup_name", "markup"),
    [
        ("Ping.ashx", '<%@ WebHandler Language="C#" Class="Sample.Ping" %>\n'),
        ("Default.aspx", '<%@ Page Language="C#" Inherits="Sample.Ping" %>\n<html></html>\n'),
    ],
    ids=["webhandler-class", "page-inherits"],
)
def test_handler_and_page_markup_name_their_class(
    tmp_path: Path, markup_name: str, markup: str
) -> None:
    code = "namespace Sample\n{\n    public class Ping { }\n}\n"
    assert "Ping.cs" in _roots(tmp_path, {markup_name: markup, "Ping.cs": code})


def test_classic_mvc_and_web_api_controllers_are_roots(tmp_path: Path) -> None:
    api = (
        "using System.Web.Http;\n\nnamespace Sample.Controllers\n{\n"
        "    public class ValuesController : ApiController { }\n}\n"
    )
    roots = _roots(tmp_path, {"HomeController.cs": HOME_CONTROLLER, "ValuesController.cs": api})
    assert {"HomeController.cs", "ValuesController.cs"} <= roots


@pytest.mark.parametrize(
    ("name", "text"),
    [
        # No System.Web import: an ordinary class that happens to end in Controller.
        (
            "LooseController.cs",
            "namespace Sample\n{\n    public class LooseController { }\n}\n",
        ),
        # A System.Web.Mvc file whose class is not a controller.
        (
            "Helper.cs",
            "using System.Web.Mvc;\n\nnamespace Sample\n{\n    public class Helper { }\n}\n",
        ),
        # A controller next to an unused class keeps the file judged.
        (
            "Mixed.cs",
            "using System.Web.Mvc;\n\nnamespace Sample\n{\n"
            "    public class MixedController : Controller { }\n"
            "    public class DeadSibling { }\n}\n",
        ),
    ],
    ids=["no-system-web-import", "not-a-controller", "dead-sibling"],
)
def test_what_is_not_a_classic_root(tmp_path: Path, name: str, text: str) -> None:
    assert name not in _roots(tmp_path, {name: text})


def test_a_directive_that_names_no_class_roots_nothing(tmp_path: Path) -> None:
    # A directive with no Inherits or Class names nothing.
    markup = '<%@ Application Language="C#" %>\n'
    roots = _roots(tmp_path, {"Global.asax": markup, "Global.asax.cs": GLOBAL_ASAX_CS})
    assert "Global.asax.cs" not in roots


@pytest.mark.parametrize(
    "attribute",
    [
        "DiagnosticAnalyzer(LanguageNames.CSharp)",
        "ExportCodeFixProvider(LanguageNames.CSharp)",
        "ExportCodeRefactoringProvider(LanguageNames.CSharp)",
    ],
    ids=["analyzer", "code-fix", "refactoring"],
)
def test_class_a_compiler_ide_or_runtime_loads_is_a_root(tmp_path: Path, attribute: str) -> None:
    text = f"namespace App;\n[{attribute}]\npublic sealed class Loaded {{ }}\n"
    assert _roots(tmp_path, {"A.cs": text}) == {"A.cs"}


TASK_CS = (
    "using Microsoft.Build.Utilities;\nnamespace Build.Tasks;\n"
    "public class EmojiDataTask : Task { public override bool Execute() => true; }\n"
)


@pytest.mark.parametrize(
    "task_name",
    ["EmojiDataTask", "Tasks.EmojiDataTask", "Build.Tasks.EmojiDataTask"],
    ids=["short", "partly-qualified", "qualified"],
)
def test_msbuild_task_a_project_uses_is_a_root(tmp_path: Path, task_name: str) -> None:
    project = (
        '<Project Sdk="Microsoft.NET.Sdk">\n'
        f'  <UsingTask TaskName="{task_name}" AssemblyFile="..\\Tasks\\bin\\Tasks.dll" />\n'
        "</Project>\n"
    )
    roots = _roots(tmp_path, {"App.csproj": project, "EmojiDataTask.cs": TASK_CS})
    assert "EmojiDataTask.cs" in roots


def test_msbuild_task_no_project_names_is_not_a_root(tmp_path: Path) -> None:
    project = '<Project>\n  <UsingTask TaskName="Build.Tasks.OtherTask" AssemblyFile="t.dll" />\n</Project>\n'
    roots = _roots(tmp_path, {"Directory.Build.targets": project, "EmojiDataTask.cs": TASK_CS})
    assert "EmojiDataTask.cs" not in roots


@pytest.mark.parametrize(
    ("using", "attribute"),
    [
        ("Foundation", 'Register("SceneDelegate")'),
        ("Android.App", "Activity(MainLauncher = true)"),
        ("Android.App", "Application"),
        ("Android.Content", "BroadcastReceiver(Enabled = true)"),
    ],
    ids=["apple-register", "android-activity", "android-application", "android-receiver"],
)
def test_class_a_mobile_runtime_creates_is_a_root(
    tmp_path: Path, using: str, attribute: str
) -> None:
    text = f"using {using};\nnamespace App;\n[{attribute}]\npublic class Loaded {{ }}\n"
    assert _roots(tmp_path, {"A.cs": text}) == {"A.cs"}


def test_a_common_attribute_name_without_its_platform_import_is_not_a_root(tmp_path: Path) -> None:
    text = "namespace App;\n[Service]\npublic class Loaded { }\n"
    assert _roots(tmp_path, {"A.cs": text}) == set()


def test_an_attribute_qualified_with_another_namespace_is_not_the_platform_one(
    tmp_path: Path,
) -> None:
    text = 'using Foundation;\nnamespace App;\n[Company.Register("x")]\npublic class Loaded { }\n'
    assert _roots(tmp_path, {"A.cs": text}) == set()


def test_a_using_task_with_a_quoted_condition_or_in_a_comment(tmp_path: Path) -> None:
    project = (
        "<Project>\n"
        "  <UsingTask Condition=\"'$(Count)' > '0'\" TaskName=\"Build.Tasks.EmojiDataTask\" "
        'AssemblyFile="t.dll" />\n'
        '  <!-- <UsingTask TaskName="Old" AssemblyFile="t.dll" /> -->\n'
        "</Project>\n"
    )
    old = "namespace Build.Tasks;\npublic class Old : Task { }\n"
    roots = _roots(
        tmp_path, {"Directory.Build.targets": project, "EmojiDataTask.cs": TASK_CS, "Old.cs": old}
    )
    assert "EmojiDataTask.cs" in roots and "Old.cs" not in roots


def test_short_markup_name_does_not_root_a_class_in_another_namespace(tmp_path: Path) -> None:
    markup = '<%@ Page Language="C#" Inherits="Home" %>\n'
    other = "namespace Legacy;\npublic class Home { }\n"
    roots = _roots(tmp_path, {"Default.aspx": markup, "Home.cs": other})
    assert "Home.cs" not in roots


def test_a_class_a_project_property_names_by_full_name_is_a_root(tmp_path: Path) -> None:
    props = (
        "<Project><PropertyGroup><PartFactoryTypeName>App.Parts.Factory, App"
        "</PartFactoryTypeName><RootNamespace>App.Parts</RootNamespace></PropertyGroup></Project>\n"
    )
    factory = "namespace App.Parts;\npublic class Factory { }\n"
    other = "namespace Other;\npublic class Factory { }\n"
    roots = _roots(
        tmp_path, {"Module.props": props, "Factory.cs": factory, "OtherFactory.cs": other}
    )
    assert "Factory.cs" in roots and "OtherFactory.cs" not in roots


def test_a_project_property_not_named_for_a_type_roots_nothing(tmp_path: Path) -> None:
    props = (
        "<Project><PropertyGroup><RootNamespace>Contoso.Billing</RootNamespace>"
        "<AssemblyName>Contoso.Tools</AssemblyName></PropertyGroup></Project>\n"
    )
    billing = "namespace Contoso;\npublic class Billing { }\n"
    tools = "namespace Contoso;\npublic class Tools { }\n"
    roots = _roots(tmp_path, {"App.csproj": props, "Billing.cs": billing, "Tools.cs": tools})
    assert "Billing.cs" not in roots and "Tools.cs" not in roots


def test_input_of_the_repositorys_own_generator_is_a_root(tmp_path: Path) -> None:
    generator = (
        "namespace Gen;\n[Generator]\npublic sealed class CommandGenerator : IIncrementalGenerator {\n"
        '    void Init(C c) => c.ForAttributeWithMetadataName("App.GeneratedCommandAttribute", null, null);\n'
        '    bool Skip(string n) => n == "System.ObsoleteAttribute";\n}\n'
    )
    marker = "namespace App;\npublic sealed class GeneratedCommandAttribute : Attribute { }\n"
    action = "namespace App;\n[GeneratedCommand]\ninternal sealed class RedoAction { }\n"
    other = "namespace App;\n[Serializable]\ninternal sealed class Leftover { }\n"
    old = "namespace App;\n[Obsolete]\ninternal sealed class OldAction { }\n"
    files = {"Gen.cs": generator, "Marker.cs": marker, "Redo.cs": action, "Leftover.cs": other, "Old.cs": old}
    roots = _roots(tmp_path, files)
    assert "Redo.cs" in roots
    assert "Leftover.cs" not in roots and "Old.cs" not in roots


EF_MIGRATION = (
    "using Microsoft.EntityFrameworkCore.Migrations;\n"
    "namespace App.Migrations\n{\n"
    "    public partial class AddCategories : Migration\n    {\n"
    "        protected override void Up(MigrationBuilder b) { }\n    }\n}\n"
)


def test_ef_migration_is_a_root(tmp_path: Path) -> None:
    # The ``[Migration("id")]`` half is the generated ``.Designer.cs``.
    assert _roots(tmp_path, {"A.cs": EF_MIGRATION}) == {"A.cs"}


def test_ef_model_snapshot_is_a_root(tmp_path: Path) -> None:
    text = (
        "using Microsoft.EntityFrameworkCore.Infrastructure;\nnamespace App;\n"
        "partial class AppDbContextModelSnapshot : ModelSnapshot { }\n"
    )
    assert _roots(tmp_path, {"A.cs": text}) == {"A.cs"}


def test_migration_base_from_another_namespace_is_not_a_root(tmp_path: Path) -> None:
    # The repository's own ``Migration`` class, not EF's.
    text = "using App.Data;\nnamespace App;\npublic class Init : Migration { }\n"
    assert _roots(tmp_path, {"A.cs": text}) == set()


def test_dead_sibling_of_an_ef_migration_keeps_the_file_judged(tmp_path: Path) -> None:
    text = EF_MIGRATION + "namespace App { public class Leftover { } }\n"
    assert _roots(tmp_path, {"A.cs": text}) == set()


def test_an_abstract_migration_base_is_not_a_root(tmp_path: Path) -> None:
    text = (
        "using Microsoft.EntityFrameworkCore.Migrations;\nnamespace App;\n"
        "public abstract class OldBase : Migration { }\n"
    )
    assert _roots(tmp_path, {"A.cs": text}) == set()


@pytest.mark.parametrize(
    "text",
    [
        "using UnityEditor;\n[CustomEditor(typeof(Player))]\npublic class PlayerEditor : Editor { }\n",
        "using UnityEditor;\n[InitializeOnLoad]\nstatic class Boot { static Boot() { } }\n",
        'using UnityEditor;\nstatic class Tools { [MenuItem("Tools/Run")] static void Run() { } }\n',
        "using UnityEngine;\nclass Boot { [RuntimeInitializeOnLoadMethod] static void Go() { } }\n",
        "using UnityEditor.Callbacks;\nclass B { [PostProcessBuild(1)] static void Go(int a) { } }\n",
        "using UnityEditor.AssetImporters;\n"
        '[ScriptedImporter(1, "map")]\nclass MapImporter : ScriptedImporter { }\n',
        "using UnityEditor;\nclass Fixer : AssetPostprocessor { }\n",
        "using UnityEditor.Build;\nclass Stamp : IPreprocessBuildWithReport { }\n",
        'namespace UnityEditor.Acme { class T { [MenuItem("Run")] static void Run() { } } }\n',
    ],
    ids=["editor", "on-load", "menu", "runtime", "callback", "importer", "postprocessor", "build",
         "inside-the-namespace"],
)
def test_a_class_the_unity_editor_or_player_runs_is_a_root(tmp_path: Path, text: str) -> None:
    assert _roots(tmp_path, {"A.cs": text}) == {"A.cs"}


@pytest.mark.parametrize(
    "text",
    [
        "using UnityEngine;\npublic class Lost : MonoBehaviour { void Update() { } }\n",
        'using Acme.Menus;\nstatic class Tools { [MenuItem("Run")] static void Run() { } }\n',
        'using UnityEngine;\n[CreateAssetMenu(menuName = "X")]\nclass Data : ScriptableObject { }\n',
    ],
    ids=["component", "other-library", "creatable-asset"],
)
def test_a_unity_class_nothing_starts_is_not_a_root(tmp_path: Path, text: str) -> None:
    assert _roots(tmp_path, {"A.cs": text}) == set()


_CSPROJ = '<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup><TargetFramework>net8.0</TargetFramework></PropertyGroup></Project>\n'
_PATCH_ALL = 'using HarmonyLib;\nnamespace Mod;\npublic class Entry { void Init() => new Harmony("id").PatchAll(); }\n'
_UNUSED_FORMATTER = "namespace Mod;\npublic class UnusedFormatter { }\n"


@pytest.mark.parametrize(
    "attribute",
    [
        'HarmonyPatch(typeof(object), "ToString")',
        'HarmonyLib.HarmonyPatch(typeof(object), "ToString")',
        'HarmonyPatchAttribute(typeof(object), "ToString")',
        'HarmonyLib.HarmonyPatchAttribute(typeof(object), "ToString")',
    ],
    ids=["bare", "qualified", "attribute-suffix", "qualified-attribute-suffix"],
)
def test_harmony_patch_in_project_with_patch_all_is_a_root(
    tmp_path: Path, attribute: str
) -> None:
    files = {
        "Mod.csproj": _CSPROJ,
        "Entry.cs": _PATCH_ALL,
        "Patch.cs": f"namespace Mod;\n[{attribute}]\npublic class MyPatch {{ static void Prefix() {{ }} }}\n",
        "UnusedFormatter.cs": _UNUSED_FORMATTER,
    }
    roots = _roots(tmp_path, files)
    assert "Patch.cs" in roots
    assert "UnusedFormatter.cs" not in roots


def test_harmony_patch_in_project_without_patch_all_is_not_a_root(tmp_path: Path) -> None:
    files = {
        "ModA/ModA.csproj": _CSPROJ,
        "ModA/Entry.cs": _PATCH_ALL,
        "ModA/Patch.cs": 'namespace ModA;\n[HarmonyPatch(typeof(object))]\npublic class ActivePatch { }\n',
        "ModA/UnusedFormatter.cs": _UNUSED_FORMATTER,
        "ModB/ModB.csproj": _CSPROJ,
        "ModB/Patch.cs": 'namespace ModB;\n[HarmonyPatch(typeof(object))]\npublic class InactivePatch { }\n',
    }
    roots = _roots(tmp_path, files)
    assert "ModA/Patch.cs" in roots
    assert "ModA/UnusedFormatter.cs" not in roots
    assert "ModB/Patch.cs" not in roots


def test_harmony_patch_next_to_an_unused_class_keeps_the_file_judged(tmp_path: Path) -> None:
    files = {
        "Mod.csproj": _CSPROJ,
        "Entry.cs": _PATCH_ALL,
        "Mixed.cs": (
            "namespace Mod;\n"
            "[HarmonyPatch(typeof(object))]\npublic class MyPatch { }\n"
            "public class DeadSibling { }\n"
        ),
    }
    assert "Mixed.cs" not in _roots(tmp_path, files)


def test_harmony_patch_from_another_namespace_is_not_a_root(tmp_path: Path) -> None:
    files = {
        "Mod.csproj": _CSPROJ,
        "Entry.cs": _PATCH_ALL,
        "Patch.cs": "namespace Mod;\n[OtherLib.HarmonyPatch]\npublic class NotHarmony { }\n",
    }
    assert "Patch.cs" not in _roots(tmp_path, files)


def test_commented_out_patch_all_does_not_root_harmony_patch(tmp_path: Path) -> None:
    files = {
        "Mod.csproj": _CSPROJ,
        "Entry.cs": 'namespace Mod;\npublic class Entry { void Init() { /* new Harmony("id").PatchAll(); */ } }\n',
        "Patch.cs": "namespace Mod;\n[HarmonyPatch(typeof(object))]\npublic class MyPatch { }\n",
    }
    assert "Patch.cs" not in _roots(tmp_path, files)
