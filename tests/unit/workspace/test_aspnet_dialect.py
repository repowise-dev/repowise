"""Unit tests for ASP.NET Web API 2 and ASP.NET Core HTTP contract extraction."""

from __future__ import annotations

from pathlib import Path

from repowise.core.workspace.extractors.base import ScanContext
from repowise.core.workspace.extractors.http import HttpExtractor
from repowise.core.workspace.extractors.http.aspnet import _MAP_GROUP_RE, AspNetDialect


def _extract(content: str, rel_path: str = "Controllers/OrdersController.cs") -> dict[str, str]:
    ctx = ScanContext(
        repo_alias="backend",
        rel_path=rel_path,
        suffix=".cs",
        content=content,
    )
    contracts = AspNetDialect().extract(ctx)
    return {c.contract_id: c.symbol_name for c in contracts}


def test_web_api_2_routeprefix_with_route_below_httpget():
    """Classic ASP.NET Web API 2: [RoutePrefix] on class and [Route] below [HttpGet]."""
    content = """\
[RoutePrefix("Orders")]
public class OrdersController : ApiController
{
    [HttpGet]
    [Route("Open")]
    public IHttpActionResult Open() { return Ok(); }

    [HttpGet]
    [Route("Closed")]
    public IHttpActionResult Closed() { return Ok(); }

    [HttpGet]
    [Route("Archived")]
    public IHttpActionResult Archived() { return Ok(); }
}
"""
    contracts = _extract(content)
    assert "http::GET::/orders/open" in contracts
    assert "http::GET::/orders/closed" in contracts
    assert "http::GET::/orders/archived" in contracts
    assert len(contracts) == 3


def test_route_above_http_verb():
    """Action-level [Route] placed above [HttpGet]."""
    content = """\
[RoutePrefix("api/v1/orders")]
public class OrdersController : ApiController
{
    [Route("pending")]
    [HttpGet]
    public IHttpActionResult Pending() { return Ok(); }
}
"""
    contracts = _extract(content)
    assert "http::GET::/api/v1/orders/pending" in contracts


def test_combined_attribute_lists():
    """Combined [HttpGet, Route("...")] and [Route("..."), HttpPost] attribute lists."""
    content = """\
[RoutePrefix("api")]
public class ApiController : Controller
{
    [HttpGet, Route("items")]
    public IActionResult GetItems() { return Ok(); }

    [Route("details"), HttpPost]
    public IActionResult PostDetails() { return Ok(); }
}
"""
    contracts = _extract(content)
    assert "http::GET::/api/items" in contracts
    assert "http::POST::/api/details" in contracts


def test_tilde_prefix_override():
    """A route starting with ~ overrides and ignores the class RoutePrefix."""
    content = """\
[RoutePrefix("api/v1")]
public class StatusController : ApiController
{
    [HttpGet]
    [Route("~/healthz")]
    public IHttpActionResult Health() { return Ok(); }
}
"""
    contracts = _extract(content)
    assert "http::GET::/healthz" in contracts
    assert len(contracts) == 1


def test_bare_verb_falls_back_to_class_prefix():
    """Parameterless [HttpPost] inherits the class route prefix."""
    content = """\
[RoutePrefix("api/users")]
public class UsersController : ApiController
{
    [HttpPost]
    public IHttpActionResult CreateUser() { return Ok(); }
}
"""
    contracts = _extract(content)
    assert "http::POST::/api/users" in contracts


def test_aspnetcore_inline_route():
    """ASP.NET Core [HttpGet("...")] attribute routing."""
    content = """\
[Route("api/[controller]")]
[ApiController]
public class UsersController : ControllerBase
{
    [HttpGet("{id}")]
    public IActionResult GetUser(string id) { return Ok(); }
}
"""
    contracts = _extract(content)
    assert contracts == {"http::GET::/api/users/{param}": "aspnet:GET api/Users/{id}"}


def test_unrouted_controller_bare_verb_dropped():
    """A bare [HttpPost] without any class or action route is dropped."""
    content = """\
public class PlainController : ApiController
{
    [HttpPost]
    public IHttpActionResult Create() { return Ok(); }
}
"""
    contracts = _extract(content)
    assert len(contracts) == 0


def test_attribute_block_with_comments():
    """Comments interspersed between attribute lists are handled cleanly."""
    content = """\
[RoutePrefix("api/v2")]
public class CommentedController : ApiController
{
    [HttpGet]
    // Route for items
    [Route("items")]
    public IHttpActionResult Items() { return Ok(); }
}
"""
    contracts = _extract(content)
    assert "http::GET::/api/v2/items" in contracts


def test_verb_in_comment_and_string_ignored():
    """HttpGet inside comments or string literals must not anchor to array indices."""
    content = """\
[RoutePrefix("api/v3")]
public class NonAttributeController : ApiController
{
    // HttpGet should not be treated as an action attribute
    // [HttpGet] commented-out attribute
    public IHttpActionResult ReadItems()
    {
        var items = new int[] { 10, 20, 30 };
        string desc = "Performs HttpGet request";
        string tag = "[HttpGet]";
        return Ok(items[0]);
    }

    [HttpGet]
    [Route("real")]
    public IHttpActionResult RealAction()
    {
        return Ok();
    }
}
"""
    contracts = _extract(content)
    assert "http::GET::/api/v3/real" in contracts
    assert len(contracts) == 1


def test_class_route_template_with_bracket_token_and_custom_attributes():
    """Class route template [Route("api/[controller]")] preserves prefix even with bracketed attributes and comments."""
    content = """\
[ApiController]
[Route("api/[controller]")]
// Some controller documentation
[Custom("[tag]")]
public class UsersController : ControllerBase
{
    [HttpGet]
    public IActionResult GetAll() { return Ok(); }
}
"""
    contracts = _extract(content)
    assert contracts == {"http::GET::/api/users": "aspnet:GET api/Users"}


def test_action_route_template_with_bracket_token():
    """Action route containing bracket token like [id] is not truncated or dropped."""
    content = """\
[RoutePrefix("api")]
public class ItemsController : ApiController
{
    [Route("items/[id]")]
    [HttpGet]
    public IHttpActionResult GetById(int id) { return Ok(); }

    [HttpPost, Route("items/[id]/update")]
    public IHttpActionResult Update(int id) { return Ok(); }
}
"""
    contracts = _extract(content)
    assert "http::GET::/api/items/{param}" in contracts
    assert "http::POST::/api/items/{param}/update" in contracts
    assert len(contracts) == 2


def test_inline_url_on_prior_line_does_not_hang():
    """An inline URL on a prior line (e.g. var u = "http://host";) does not cause infinite scan."""
    content = """\
[RoutePrefix("api")]
public class HostController : ApiController
{
    public void Init()
    {
        var u = "http://host";
    }

    [HttpGet]
    [Route("ping")]
    public IHttpActionResult Ping() { return Ok(); }
}
"""
    contracts = _extract(content)
    assert "http::GET::/api/ping" in contracts
    assert len(contracts) == 1


def test_named_argument_template_syntax_is_read():
    """C# named-argument form `template: "x"` reads like `template = "x"` (issue #6615)."""
    content = """\
[Route("api/r")]
public class RController : ControllerBase
{
    [HttpGet(template: "x")]
    public IActionResult X() => Ok();

    [HttpPost, Route(template: "z")]
    public IActionResult Z() => Ok();
}
"""
    assert set(_extract(content)) == {
        "http::GET::/api/r/x",
        "http::POST::/api/r/z",
    }


def test_verb_path_followed_by_a_named_argument_keeps_its_path():
    content = """\
[Route("api/r")]
public class RController : ControllerBase
{
    [HttpGet("{id}", Name = "GetX")]
    public X G(int id) { return null; }
}
"""
    assert set(_extract(content)) == {"http::GET::/api/r/{param}"}


def test_verb_with_a_constant_argument_is_skipped():
    content = """\
[Route("api/r")]
public class RController : ControllerBase
{
    [HttpGet(Routes.X)]
    public X G() { return null; }
}
"""
    assert _extract(content) == {}


def test_prefix_reaches_records_and_unsafe_classes():
    content = """\
[Route("api/a")]
public unsafe class AController : ControllerBase
{
    [HttpGet("x")]
    public X G() { return null; }
}

[Route("api/b")]
public record BController
{
    [HttpGet("y")]
    public X H() { return null; }
}
"""
    assert set(_extract(content)) == {"http::GET::/api/a/x", "http::GET::/api/b/y"}


def test_action_and_area_tokens_are_replaced_per_action():
    content = """[Area("Admin")]
[Route("[area]/[controller]/[action]")]
public class ReportsController : Controller
{
    [HttpGet]
    public async Task<ActionResult<IEnumerable<Row>>> DailyAsync() { return null; }

    [HttpGet]
    [ActionName("Weekly")]
    public X ByWeek() => null;
}
"""
    assert _extract(content) == {
        "http::GET::/admin/reports/daily": "aspnet:GET Admin/Reports/Daily",
        "http::GET::/admin/reports/weekly": "aspnet:GET Admin/Reports/Weekly",
    }


def test_a_token_with_no_value_drops_the_route():
    content = """[Route("[area]/[controller]")]
public class ReportsController : Controller
{
    [HttpGet("x")]
    public X G() { return null; }
}
"""
    assert _extract(content) == {}


def test_a_local_named_record_is_no_class():
    content = """[Route("api/orders")]
public class OrdersController : ControllerBase
{
    public void Load() { foreach (var record in rows) { } }

    [HttpGet("{id}")]
    public X G(int id) { return null; }
}
"""
    assert set(_extract(content)) == {"http::GET::/api/orders/{param}"}


def _repo(tmp_path: Path, files: dict[str, str]) -> dict[str, str]:
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")
    return {
        c.contract_id: c.symbol_name
        for c in HttpExtractor().extract(tmp_path, "api")
        if c.role == "provider"
    }


_BASE = """using Microsoft.AspNetCore.Mvc;

[ApiController]
[Route("[controller]")]
public class BaseApiController : ControllerBase
{
}
"""


def test_a_controller_inherits_its_base_class_route_from_another_file(tmp_path):
    found = _repo(
        tmp_path,
        {
            "Api/BaseApiController.cs": _BASE,
            "Api/Controllers/GenresController.cs": """public class GenresController : BaseApiController
{
    [HttpGet]
    public X GetGenres() { return null; }

    [HttpGet("{genreName}")]
    public X GetGenre(string genreName) { return null; }
}
""",
            "Api/Controllers/ItemsController.cs": """[Route("")]
public class ItemsController : BaseApiController
{
    [HttpGet("Items/Latest")]
    public X Latest() { return null; }
}
""",
        },
    )
    assert found == {
        "http::GET::/genres": "aspnet:GET Genres",
        "http::GET::/genres/{param}": "aspnet:GET Genres/{genreName}",
        # A class route of its own replaces the inherited one, as in ASP.NET Core.
        "http::GET::/items/latest": "aspnet:GET Items/Latest",
    }


def test_a_route_is_inherited_through_a_base_with_none_of_its_own(tmp_path):
    found = _repo(
        tmp_path,
        {
            "Api/BaseApiController.cs": _BASE,
            "Api/Middle.cs": "public abstract class SecuredController<T> : BaseApiController { }\n",
            "Api/ChannelsController.cs": """public class ChannelsController : SecuredController<Channel>
{
    [HttpGet("Items/Latest")]
    public X Latest() { return null; }
}
""",
        },
    )
    assert found == {"http::GET::/channels/items/latest": "aspnet:GET Channels/Items/Latest"}


def test_a_base_declared_twice_with_different_routes_refuses(tmp_path):
    found = _repo(
        tmp_path,
        {
            "A/BaseApiController.cs": _BASE,
            "B/BaseApiController.cs": _BASE.replace('[Route("[controller]")]', '[Route("v2")]'),
            "A/GenresController.cs": """public class GenresController : BaseApiController
{
    [HttpGet]
    public X GetGenres() { return null; }
}
""",
        },
    )
    assert found == {}


def test_a_framework_base_leaves_the_action_path_alone(tmp_path):
    found = _repo(
        tmp_path,
        {
            "Api/HealthController.cs": """public class HealthController : ControllerBase
{
    [HttpGet("healthz")]
    public X Get() { return null; }
}
""",
        },
    )
    assert found == {"http::GET::/healthz": "aspnet:GET healthz"}


def test_a_class_nested_before_an_action_does_not_take_it():
    content = """\
[Route("api/orders")]
public class OrdersController : ControllerBase
{
    public class Filter { public int Page { get; set; } }

    [HttpGet("{id}")]
    public X Get(int id)
    {
        Record record = Load();
        return null;
    }

    [HttpGet("[action]")]
    public X Open() { return null; }
}
"""
    assert _extract(content) == {
        "http::GET::/api/orders/{param}": "aspnet:GET api/orders/{id}",
        "http::GET::/api/orders/open": "aspnet:GET api/orders/Open",
    }


def test_a_base_in_a_file_naming_no_route_or_controller_passes_the_route_on(tmp_path):
    found = _repo(
        tmp_path,
        {
            "Api/BaseApiController.cs": _BASE,
            "Api/Secured.cs": "public abstract class Secured : BaseApiController { }\n",
            "Api/MoviesController.cs": """\
public class MoviesController : Secured
{
    [HttpGet]
    public X List() { return null; }
}
""",
        },
    )
    assert found == {"http::GET::/movies": "aspnet:GET Movies"}


def test_routes_this_cannot_read_refuse_instead_of_guessing(tmp_path):
    found = _repo(
        tmp_path,
        {
            "Api/BaseApiController.cs": _BASE,
            # One file, two namespaces' BaseApi with different routes.
            "Api/Bases.cs": """\
namespace V1 { [Route("v1")] public class BaseApi : ControllerBase { } }
namespace V2 { [Route("v2")] public class BaseApi : ControllerBase { } }
""",
            "Api/OrdersController.cs": """\
public class OrdersController : V1.BaseApi
{
    [HttpGet("list")]
    public X List() { return null; }

    [HttpGet("~/healthz")]
    public X Health() { return null; }
}
""",
            # A route from a constant still replaces the base's.
            "Api/ItemsController.cs": """\
[Route(Routes.Items)]
public class ItemsController : BaseApiController
{
    [HttpGet("list")]
    public X List() { return null; }

    [HttpGet("api/[[controller]]")]
    public X Literal() { return null; }

    [HttpGet("[action]")]
    [ActionName(Names.Weekly)]
    public X ByWeek() { return null; }
}
""",
            "Api/Statscontroller.cs": """\
[Route("[controller]")]
public class Statscontroller : ControllerBase
{
    [HttpGet]
    public X Get() { return null; }
}
""",
        },
    )
    # The absolute route needs no class route; every relative one is refused.
    assert found == {
        "http::GET::/healthz": "aspnet:GET healthz",
        "http::GET::/stats": "aspnet:GET Stats",
    }


def test_a_route_chained_on_map_group_keeps_the_prefix():
    content = """\
var api = app.MapGroup("/api");
api.MapGroup("/orders").MapGet("/{id}", GetOrder);
app.MapGroup("/v1").RequireAuthorization(p => p.RequireRole("(admin)"))
    .MapGroup("/users")
    .MapPost("/", AddUser).WithName("add");
app.MapGet("/health", Health);
"""
    assert set(_extract(content)) == {
        "http::GET::/api/orders/{param}",
        "http::POST::/v1/users",
        "http::GET::/health",
    }


def test_the_map_group_scan_starts_only_at_the_front_of_a_word():
    # Starting at every letter makes a long word quadratic. Checked by where a
    # match may start, not by the clock.
    call = 'orders.MapGroup("/v1")'
    starts = [i for i in range(len(call)) if _MAP_GROUP_RE.match(call, i)]
    assert starts == [0]


def test_a_map_group_prefix_is_read_to_its_closing_quote():
    match = _MAP_GROUP_RE.match(r'app.MapGroup("/a\"b").MapGet("/c", Get)')
    assert match is not None
    assert match["prefix"] == r"/a\"b"
    content = r'app.MapGroup("/a\"b/{id:regex(^\\d+$)}").MapGet("/c", Get);'
    assert set(_extract(content)) == {'http::GET::/a"b/{param}/c'}


def test_a_map_group_prefix_built_from_parts_is_not_cut_to_its_first_part():
    content = 'app.MapGroup("/api/" + version).MapGet("/health", Health);'
    assert set(_extract(content)) == {"http::GET::/health"}


def test_a_map_group_prefix_with_a_character_escape_is_not_guessed():
    content = r'app.MapGroup("/api/\u00761").MapGet("/health", Health);'
    assert set(_extract(content)) == {"http::GET::/health"}
