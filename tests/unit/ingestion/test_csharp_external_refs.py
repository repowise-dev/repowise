"""C# references to non-repo types, kept beside the graph with fully qualified names."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from repowise.core.ingestion.graph import GraphBuilder
from repowise.core.ingestion.models import FileInfo
from repowise.core.ingestion.parser import parse_file

_SDK = '<Project Sdk="Microsoft.NET.Sdk{sdk}"><PropertyGroup>{props}</PropertyGroup><ItemGroup>{items}</ItemGroup></Project>'


def _csproj(sdk: str = "", props: str = "", items: str = "") -> str:
    return _SDK.format(sdk=sdk, props=props, items=items)


def _build(tmp_path: Path, files: dict[str, str]) -> GraphBuilder:
    builder = GraphBuilder(repo_path=tmp_path)
    for rel, text in files.items():
        full = tmp_path / rel
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_text(text, encoding="utf-8")
        if not rel.endswith(".cs"):
            continue
        info = FileInfo(
            path=rel,
            abs_path=str(full),
            language="csharp",
            size_bytes=full.stat().st_size,
            git_hash="",
            last_modified=datetime.now(),
            is_test=False,
            is_config=False,
            is_api_contract=False,
            is_entry_point=False,
        )
        builder.add_file(parse_file(info, full.read_bytes()))
    builder.build()
    assert builder.external_calls_complete
    return builder


def _refs(builder: GraphBuilder, path: str) -> set[tuple[int, str, str, str]]:
    """``(line, kind, type, member)`` of the file's references, imports left out."""
    sites = (builder.external_call_sites or {}).get(path, [])
    return {(s.line, s.kind, s.module, s.symbol_path) for s in sites if s.kind != "import"}


_LEGACY_CSPROJ = """<?xml version="1.0" encoding="utf-8"?>
<Project ToolsVersion="15.0" xmlns="http://schemas.microsoft.com/developer/msbuild/2003">
  <PropertyGroup><TargetFrameworkVersion>v4.7.2</TargetFrameworkVersion></PropertyGroup>
</Project>
"""

# An ASP.NET MVC 5 controller on .NET Framework: System.Web.Mvc is a package the
# catalog does not hold, and the repo has its own ``Cache``.
_LEGACY = """using System;
using System.Collections.Generic;
using System.Configuration;
using System.Data.SqlClient;
using System.Web;
using System.Web.Mvc;
using Acme.Web.Infrastructure;
using Json = Newtonsoft.Json.JsonConvert;

namespace Acme.Web.Controllers
{
    [Serializable]
    public class OrdersController : Controller
    {
        private readonly HttpServerUtility _server;
        private Cache _cache;
        public HttpContext HttpContext { get; set; }

        [Obsolete("use List")]
        public ActionResult Index(HttpRequestBase request)
        {
            var user = System.Web.HttpContext.Current.User;
            var name = ConfigurationManager.AppSettings["name"];
            using (var connection = new SqlConnection(name))
            {
                connection.Open();
            }
            try { _server.MapPath("~/x"); }
            catch (HttpException e) { throw; }
            AppDomain.CurrentDomain.SetData("a", 1);
            string text = Json.SerializeObject(user);
            List<string> items = new List<string>();
            items.Add(text);
            items.Where(x => x != null);
            items.ForEach(Console.WriteLine);
            _cache.Get("a");
            Func<object, string> f = Convert.ToString;
            return View(nameof(DateTime.Now));
        }
    }
}
"""


def test_legacy_aspnet_controller(tmp_path: Path) -> None:
    path = "Web/Controllers/OrdersController.cs"
    builder = _build(
        tmp_path,
        {
            "Web/Web.csproj": _LEGACY_CSPROJ,
            path: _LEGACY,
            "Web/Infrastructure/Cache.cs": "namespace Acme.Web.Infrastructure { public class Cache { public object Get(string k) => k; } }",
        },
    )
    assert _refs(builder, path) == {
        (12, "annotation", "System.SerializableAttribute", ""),
        (15, "type", "System.Web.HttpServerUtility", ""),
        (17, "type", "System.Web.HttpContext", ""),
        (19, "annotation", "System.ObsoleteAttribute", ""),
        (20, "type", "System.Web.HttpRequestBase", ""),
        (22, "type", "System.Web.HttpContext", "Current"),
        (23, "type", "System.Configuration.ConfigurationManager", "AppSettings"),
        (24, "new", "System.Data.SqlClient.SqlConnection", "<init>"),
        (26, "call", "System.Data.SqlClient.SqlConnection", "Open"),
        (28, "call", "System.Web.HttpServerUtility", "MapPath"),
        (29, "type", "System.Web.HttpException", ""),
        (30, "type", "System.AppDomain", "CurrentDomain"),
        (31, "static_call", "Newtonsoft.Json.JsonConvert", "SerializeObject"),
        (32, "type", "System.Collections.Generic.List`1", ""),
        (32, "new", "System.Collections.Generic.List`1", "<init>"),
        (33, "call", "System.Collections.Generic.List`1", "Add"),
        (35, "call", "System.Collections.Generic.List`1", "ForEach"),
        # A method group and a ``nameof`` argument are read, never called.
        (35, "type", "System.Console", "WriteLine"),
        (37, "type", "System.Func`2", ""),
        (37, "type", "System.Convert", "ToString"),
        (38, "type", "System.DateTime", "Now"),
    }
    sites = (builder.external_call_sites or {})[path]
    imports = {(s.line, s.local_name, s.module, s.binding) for s in sites if s.kind == "import"}
    assert imports == {
        (1, "System", "System", "namespace"),
        (2, "System.Collections.Generic", "System.Collections.Generic", "namespace"),
        (3, "System.Configuration", "System.Configuration", "namespace"),
        (4, "System.Data.SqlClient", "System.Data.SqlClient", "namespace"),
        (5, "System.Web", "System.Web", "namespace"),
        (6, "System.Web.Mvc", "System.Web.Mvc", "namespace"),
        (8, "Json", "Newtonsoft.Json.JsonConvert", "explicit"),
    }
    attribute = next(s for s in sites if s.kind == "annotation" and s.line == 12)
    assert (attribute.local_name, attribute.package, attribute.ecosystem) == (
        "Serializable",
        "System",
        "nuget",
    )


_MINIMAL_API = """using Microsoft.EntityFrameworkCore;

var builder = WebApplication.CreateBuilder(args);
builder.Services.AddDbContext<ShopContext>(o => o.UseSqlServer("x"));
var app = builder.Build();
app.MapGet("/orders/{id}", async (Guid id, ShopContext db, ILogger<Program> log) =>
{
    var found = await db.Orders.FirstOrDefaultAsync(o => o.Id == id);
    return found is null ? Results.NotFound() : Results.Ok(found);
});
await Task.WhenAll(Task.Delay(1), File.ReadAllTextAsync("a"));
app.Run();
"""

_DB_CONTEXT = """using Microsoft.EntityFrameworkCore;
using Microsoft.EntityFrameworkCore.Metadata.Builders;

namespace Shop.Data;

public class ShopContext(DbContextOptions<ShopContext> options) : DbContext(options)
{
    public DbSet<Order> Orders => Set<Order>();

    protected override void OnModelCreating(ModelBuilder modelBuilder)
    {
        modelBuilder.Entity<Order>(e => e.HasKey(o => o.Id));
        modelBuilder.HasDefaultSchema("shop");
    }
}

public class OrderMap : IEntityTypeConfiguration<Order>
{
    public void Configure(EntityTypeBuilder<Order> b) { b.ToTable("orders"); }
}

public class Order { public Guid Id { get; set; } }
"""


def test_minimal_api_and_db_context_with_implicit_usings(tmp_path: Path) -> None:
    builder = _build(
        tmp_path,
        {
            "Shop/Shop.csproj": _csproj(
                ".Web",
                "<TargetFramework>net8.0</TargetFramework><ImplicitUsings>enable</ImplicitUsings>",
                '<PackageReference Include="Microsoft.EntityFrameworkCore.SqlServer" Version="8.0.0" />'
                '<PackageReference Include="Microsoft.EntityFrameworkCore" Version="8.0.0" />',
            ),
            "Shop/Program.cs": _MINIMAL_API,
            "Shop/Data/ShopContext.cs": _DB_CONTEXT,
            "Shop/GlobalUsings.cs": "global using Shop.Data;\n",
        },
    )
    program = _refs(builder, "Shop/Program.cs")
    assert program == {
        (3, "static_call", "Microsoft.AspNetCore.Builder.WebApplication", "CreateBuilder"),
        (6, "type", "System.Guid", ""),
        (6, "type", "Microsoft.Extensions.Logging.ILogger`1", ""),
        (9, "static_call", "Microsoft.AspNetCore.Http.Results", "NotFound"),
        (9, "static_call", "Microsoft.AspNetCore.Http.Results", "Ok"),
        (11, "static_call", "System.Threading.Tasks.Task", "WhenAll"),
        (11, "static_call", "System.Threading.Tasks.Task", "Delay"),
        (11, "static_call", "System.IO.File", "ReadAllTextAsync"),
    }
    assert _refs(builder, "Shop/Data/ShopContext.cs") == {
        (6, "type", "Microsoft.EntityFrameworkCore.DbContextOptions`1", ""),
        (6, "extends", "Microsoft.EntityFrameworkCore.DbContext", ""),
        (8, "type", "Microsoft.EntityFrameworkCore.DbSet`1", ""),
        (10, "type", "Microsoft.EntityFrameworkCore.ModelBuilder", ""),
        (12, "call", "Microsoft.EntityFrameworkCore.ModelBuilder", "Entity"),
        # ``HasDefaultSchema`` and ``ToTable`` are extension methods.
        (17, "extends", "Microsoft.EntityFrameworkCore.IEntityTypeConfiguration`1", ""),
        (19, "type", "Microsoft.EntityFrameworkCore.Metadata.Builders.EntityTypeBuilder`1", ""),
        (22, "type", "System.Guid", ""),
    }
    sites = (builder.external_call_sites or {})["Shop/Data/ShopContext.cs"]
    context = next(s for s in sites if s.local_name == "DbContext")
    assert context.external_node == "external:nuget:Microsoft.EntityFrameworkCore"


def test_a_repo_type_in_scope_wins(tmp_path: Path) -> None:
    body = """using System;
using System.IO;
using System.Threading.Tasks;
using Acme.Other;

namespace Acme.App.Jobs
{
    public class Job : Base
    {
        private Task _task;
        private Path _path;
        private Version _version;
        private Timer _timer;
        private Random _random;
        private Action<int> _action;
        private Uri _uri;
        public class Random { }
        public string Convert { get; set; }
        void Run() { Convert.ToString(); Environment.Exit(1); }
    }
    public class Generic<Guid> { Guid x; }
}
"""
    builder = _build(
        tmp_path,
        {
            "App/App.csproj": _csproj(),
            "App/Job.cs": body,
            # Own namespace, an enclosing one, an imported one, an inherited nested one.
            "App/Own.cs": "namespace Acme.App.Jobs { class Task { } class Action { } }",
            "App/Outer.cs": "namespace Acme.App { class Path { } }",
            "App/Other.cs": "namespace Acme.Other { class Version { } }",
            "App/Base.cs": "namespace Acme.App { class Base { protected class Timer { } } }",
            # A type of an unrelated namespace takes no name.
            "App/Far.cs": "namespace Acme.Far { class Uri { } }",
        },
    )
    assert _refs(builder, "App/Job.cs") == {
        (15, "type", "System.Action`1", ""),
        (16, "type", "System.Uri", ""),
        (19, "static_call", "System.Environment", "Exit"),
    }


def test_inner_usings_come_first_and_two_imports_of_a_name_bind_nothing(tmp_path: Path) -> None:
    builder = _build(
        tmp_path,
        {
            "A/A.csproj": _csproj(),
            "A/Timers.cs": """using System.Threading;
namespace A
{
    using System.Timers;
    class C { Timer inner; }
}
namespace B
{
    class D { Timer outer; }
}
""",
            "A/Both.cs": """using System.Threading;
using System.Timers;
class E { Timer ambiguous; Thread fine; }
""",
            "A/Opaque.cs": """using System.Threading;
namespace A
{
    using Vendor.Threading;
    class F { Thread maybeVendors; System.Threading.Thread full; }
}
""",
        },
    )
    assert _refs(builder, "A/Timers.cs") == {
        (5, "type", "System.Timers.Timer", ""),
        (9, "type", "System.Threading.Timer", ""),
    }
    assert _refs(builder, "A/Both.cs") == {(3, "type", "System.Threading.Thread", "")}
    assert _refs(builder, "A/Opaque.cs") == {(5, "type", "System.Threading.Thread", "")}


def test_aliases_static_usings_and_full_names(tmp_path: Path) -> None:
    builder = _build(
        tmp_path,
        {
            "A/A.csproj": _csproj(
                items='<PackageReference Include="Serilog" Version="3.0.0" />'
                '<Using Include="System.Text.StringBuilder" Alias="Text" />'
                '<Using Include="System.Console" Static="true" />'
            ),
            "A/Global.cs": "global using WF = System.Windows.Forms;\nglobal using static System.Math;\n",
            "A/C.cs": """using Folder = System.Environment.SpecialFolder;
using Moq = Vendor.Mocks.Mock;
using static Vendor.Assertions.Assert;
using static Acme.Repo;
class C
{
    WF.Button button;
    Text text;
    Moq mock;
    void M(Serilog.ILogger log, global::System.Uri uri, Vendor.Unknown.Thing thing)
    {
        var x = Max(1, 2);
        WriteLine("a");
        AreEqual(1, 2);
        Helper();
        Moq.Of();
        Serilog.Log.Information("x");
        Serilog.Log.Logger.Information("x");
        var d = Folder.Desktop;
        var e = System.Environment.SpecialFolder.Desktop;
        text.Append("a");
        mock.Setup();
        switch (x) { case Serilog.Level.Debug: break; }
    }
}
""",
            "A/Repo.cs": "namespace Acme { static class Repo { public static void Helper() { } } }",
        },
    )
    assert _refs(builder, "A/C.cs") == {
        (7, "type", "System.Windows.Forms.Button", ""),
        (8, "type", "System.Text.StringBuilder", ""),
        (9, "type", "Vendor.Mocks.Mock", ""),
        (10, "type", "Serilog.ILogger", ""),
        (10, "type", "System.Uri", ""),
        (12, "static_call", "System.Math", "Max"),
        (13, "static_call", "System.Console", "WriteLine"),
        (14, "static_call", "Vendor.Assertions.Assert", "AreEqual"),
        (16, "static_call", "Vendor.Mocks.Mock", "Of"),
        (17, "static_call", "Serilog.Log", "Information"),
        (19, "type", "System.Environment.SpecialFolder", "Desktop"),
        (20, "type", "System.Environment.SpecialFolder", "Desktop"),
        (21, "call", "System.Text.StringBuilder", "Append"),
    }


def test_a_name_some_frameworks_lack_needs_the_target_framework(tmp_path: Path) -> None:
    """``System.Index`` exists from .NET Core 3: a package may supply it on 4.7.2."""
    source = "using System;\nusing Vendor.Search;\nclass C { Index i; Uri u; }\n"
    files = {f"{name}/C.cs": source for name in ("Old", "New", "Unsaid")}
    files["Old/Old.csproj"] = _csproj(props="<TargetFramework>net472</TargetFramework>")
    files["New/New.csproj"] = _csproj(props="<TargetFrameworks>net8.0;net9.0</TargetFrameworks>")
    files["Unsaid/Unsaid.csproj"] = _csproj()
    builder = _build(tmp_path, files)
    uri = (3, "type", "System.Uri", "")
    assert _refs(builder, "Old/C.cs") == {uri}
    assert _refs(builder, "Unsaid/C.cs") == {uri}
    assert _refs(builder, "New/C.cs") == {uri, (3, "type", "System.Index", "")}


def test_directory_build_props_sets_the_framework_and_implicit_usings(tmp_path: Path) -> None:
    builder = _build(
        tmp_path,
        {
            "Directory.Build.props": _csproj(
                props="<TargetFramework>net8.0</TargetFramework><ImplicitUsings>enable</ImplicitUsings>"
            ),
            "A/A.csproj": _csproj(items='<Using Remove="System.Net.Http" />'),
            "A/C.cs": "using Vendor.Search;\nclass C { Index i; Task t; HttpClient h; }\n",
            "B/B.csproj": _csproj(props="<ImplicitUsings>disable</ImplicitUsings>"),
            "B/C.cs": "class C { Task t; }\n",
        },
    )
    assert _refs(builder, "A/C.cs") == {
        (2, "type", "System.Index", ""),
        (2, "type", "System.Threading.Tasks.Task", ""),
    }
    assert _refs(builder, "B/C.cs") == set()


def test_a_variable_of_a_qualified_or_unread_type_makes_no_call(tmp_path: Path) -> None:
    builder = _build(
        tmp_path,
        {
            "A/A.csproj": _csproj(),
            "A/C.cs": """using System.Net.Http;
using System.Collections.Generic;
class C
{
    void M(Vendor.HttpClient client, HttpClient[] many, IList<int> list, HttpMethod Encoding)
    {
        client.CancelPendingRequests();
        many.Clone();
        list.Add(1);
        list.Add(1, 2);
        new HttpClient().CancelPendingRequests();
    }
}
""",
        },
    )
    calls = {r for r in _refs(builder, "A/C.cs") if r[1] == "call"}
    assert calls == {
        (9, "call", "System.Collections.Generic.IList`1", "Add"),
        (11, "call", "System.Net.Http.HttpClient", "CancelPendingRequests"),
    }
