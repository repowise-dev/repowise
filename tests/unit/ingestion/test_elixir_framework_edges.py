"""Elixir wiring edges: modules named in a call argument, imported nowhere.

A route macro, a ``plug``, a supervisor child, a ``defimpl`` and a Mix config
all name a module that no ``alias`` brings in, so the import graph sees none of
them. These tests build a small Phoenix-shaped repository on disk and read the
edges the handler adds, and the ones it must not.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import networkx as nx

from repowise.core.ingestion.framework_edges import add_framework_edges
from repowise.core.ingestion.models import FileInfo, ParsedFile
from repowise.core.ingestion.parser import ASTParser
from repowise.core.ingestion.resolvers.context import ResolverContext


def _file_info(rel: str, abs_path: str) -> FileInfo:
    return FileInfo(
        path=rel,
        abs_path=abs_path,
        language="elixir",
        size_bytes=100,
        git_hash="",
        last_modified=datetime.now(),
        is_test=False,
        is_config=rel.startswith("config/"),
        is_api_contract=False,
        is_entry_point=False,
    )


def _write(repo: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def _edges(repo: Path) -> nx.DiGraph:
    parser = ASTParser()
    parsed: dict[str, ParsedFile] = {}
    for path in sorted([*repo.rglob("*.ex"), *repo.rglob("*.exs")]):
        rel = path.resolve().relative_to(repo.resolve()).as_posix()
        parsed[rel] = parser.parse_file(_file_info(rel, str(path.resolve())), path.read_bytes())
    ctx = ResolverContext(path_set=set(parsed), stem_map={}, graph=nx.DiGraph(), repo_path=repo)
    graph = nx.DiGraph()
    for rel in parsed:
        graph.add_node(rel, node_type="file", language="elixir")
    add_framework_edges(graph, parsed, ctx)
    return graph


def _module(name: str, body: str = "") -> str:
    return f"defmodule {name} do\n{body}end\n"


def _framework_edges(graph: nx.DiGraph) -> set[tuple[str, str]]:
    return {(a, b) for a, b, d in graph.edges(data=True) if d.get("edge_type") == "framework"}


ROUTER = """defmodule AppWeb.Router do
  use AppWeb, :router

  pipeline :api do
    plug :accepts, ["json"]
    plug AppWeb.Plugs.ApiAuth
  end

  scope "/", AppWeb do
    pipe_through :browser

    get "/", PageController, :home
    live "/dashboard", DashboardLive
    resources "/users", UserController, only: [:index]
  end

  scope "/api", AppWeb.Api do
    pipe_through :api

    get "/status", StatusController, :show
    forward "/legacy", AppWeb.LegacyRouter
  end
end
"""


def test_routes_reach_their_modules_through_the_scope_alias(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "lib/app_web/router.ex": ROUTER,
            "lib/app_web/controllers/page_controller.ex": _module("AppWeb.PageController"),
            "lib/app_web/live/dashboard_live.ex": _module("AppWeb.DashboardLive"),
            "lib/app_web/controllers/user_controller.ex": _module("AppWeb.UserController"),
            "lib/app_web/controllers/api/status_controller.ex": _module(
                "AppWeb.Api.StatusController"
            ),
            "lib/app_web/legacy_router.ex": _module("AppWeb.LegacyRouter"),
        },
    )
    edges = _framework_edges(_edges(tmp_path))
    router = "lib/app_web/router.ex"
    assert (router, "lib/app_web/controllers/page_controller.ex") in edges
    assert (router, "lib/app_web/live/dashboard_live.ex") in edges
    assert (router, "lib/app_web/controllers/user_controller.ex") in edges
    # The inner scope's alias is the one that applies inside it.
    assert (router, "lib/app_web/controllers/api/status_controller.ex") in edges
    assert (router, "lib/app_web/legacy_router.ex") in edges


def test_a_route_name_two_modules_end_in_resolves_to_neither(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "lib/app_web/router.ex": (
                'defmodule AppWeb.Router do\n  scope "/", AppWeb do\n'
                '    get "/items", ItemController, :index\n  end\nend\n'
            ),
            "lib/app_web/v1/item_controller.ex": _module("AppWeb.V1.ItemController"),
            "lib/app_web/v2/item_controller.ex": _module("AppWeb.V2.ItemController"),
        },
    )
    assert _framework_edges(_edges(tmp_path)) == set()


def test_a_scope_block_ends_where_its_indentation_does(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "lib/app_web/router.ex": (
                "defmodule AppWeb.Router do\n"
                '  scope "/v1", AppWeb.V1 do\n'
                '    get "/a", ItemController, :index\n'
                "  end\n"
                '  scope "/v2", AppWeb.V2 do\n'
                '    get "/b", ItemController, :index\n'
                "  end\n"
                "end\n"
            ),
            "lib/app_web/v1/item_controller.ex": _module("AppWeb.V1.ItemController"),
            "lib/app_web/v2/item_controller.ex": _module("AppWeb.V2.ItemController"),
        },
    )
    edges = _framework_edges(_edges(tmp_path))
    assert edges == {
        ("lib/app_web/router.ex", "lib/app_web/v1/item_controller.ex"),
        ("lib/app_web/router.ex", "lib/app_web/v2/item_controller.ex"),
    }


def test_a_verb_inside_an_ordinary_call_is_not_a_route(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "lib/app/lookup.ex": (
                "defmodule App.Lookup do\n"
                "  def a(config), do: Map.get(config, Cache)\n"
                "  def b(id), do: Repo.get(Session, id)\n"
                "  def c(conn), do: get(conn, Cache)\n"
                '  def d(conn), do: get conn, "/x"\n'
                "end\n"
            ),
            "lib/app/cache.ex": _module("Cache"),
            "lib/app/session.ex": _module("Session"),
        },
    )
    assert _framework_edges(_edges(tmp_path)) == set()


def test_plugs_reach_their_modules_and_atoms_and_comments_reach_nothing(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "lib/app_web/router.ex": ROUTER,
            "lib/app_web/endpoint.ex": (
                "defmodule AppWeb.Endpoint do\n"
                "  use Phoenix.Endpoint, otp_app: :app\n\n"
                "  plug Plug.Logger\n"
                "  # plug AppWeb.Plugs.Retired\n"
                "  plug :put_headers\n"
                "  plug AppWeb.Router\n"
                "end\n"
            ),
            "lib/app_web/plugs/api_auth.ex": _module("AppWeb.Plugs.ApiAuth"),
            "lib/app_web/plugs/retired.ex": _module("AppWeb.Plugs.Retired"),
        },
    )
    edges = _framework_edges(_edges(tmp_path))
    assert ("lib/app_web/router.ex", "lib/app_web/plugs/api_auth.ex") in edges
    assert ("lib/app_web/endpoint.ex", "lib/app_web/router.ex") in edges
    assert not any(target == "lib/app_web/plugs/retired.ex" for _, target in edges)


def test_a_plug_through_an_alias_resolves(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "lib/app_web/router.ex": (
                "defmodule AppWeb.Router do\n"
                "  alias AppWeb.Plugs\n"
                "  plug Plugs.Auth\n"
                "end\n"
            ),
            "lib/app_web/plugs/auth.ex": _module("AppWeb.Plugs.Auth"),
        },
    )
    assert ("lib/app_web/router.ex", "lib/app_web/plugs/auth.ex") in _framework_edges(
        _edges(tmp_path)
    )


def test_aliases_expand_in_their_as_and_grouped_forms(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "lib/app_web/router.ex": (
                "defmodule AppWeb.Router do\n"
                "  alias AppWeb.Plugs, as: P\n"
                "  alias AppWeb.{Gate, Plugs.Audit}\n"
                "  plug P.Auth\n"
                "  plug Gate\n"
                "  plug Audit\n"
                "end\n"
            ),
            "lib/app_web/plugs/auth.ex": _module("AppWeb.Plugs.Auth"),
            "lib/app_web/gate.ex": _module("AppWeb.Gate"),
            "lib/app_web/plugs/audit.ex": _module("AppWeb.Plugs.Audit"),
        },
    )
    edges = _framework_edges(_edges(tmp_path))
    router = "lib/app_web/router.ex"
    assert {t for s, t in edges if s == router} == {
        "lib/app_web/plugs/auth.ex",
        "lib/app_web/gate.ex",
        "lib/app_web/plugs/audit.ex",
    }


def test_supervisor_children_reach_modules_through_nested_brackets(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "lib/app/application.ex": (
                "defmodule App.Application do\n"
                "  use Application\n\n"
                "  def start(_type, _args) do\n"
                "    children = [\n"
                "      App.Repo,\n"
                "      {Registry, keys: :unique, name: App.Registry},\n"
                "      {App.Worker, [mode: :fast, peers: [:a, :b]]},\n"
                "      App.Late\n"
                "    ]\n\n"
                "    Supervisor.start_link(children, strategy: :one_for_one)\n"
                "  end\n"
                "end\n"
            ),
            "lib/app/repo.ex": _module("App.Repo"),
            "lib/app/registry.ex": _module("App.Registry"),
            "lib/app/worker.ex": _module("App.Worker"),
            # After the first ``]`` a bracket-naive reader would have stopped.
            "lib/app/late.ex": _module("App.Late"),
            "lib/app/unlisted.ex": _module("App.Unlisted"),
        },
    )
    edges = _framework_edges(_edges(tmp_path))
    app = "lib/app/application.ex"
    assert {t for s, t in edges if s == app} == {
        "lib/app/repo.ex",
        "lib/app/registry.ex",
        "lib/app/worker.ex",
        "lib/app/late.ex",
    }


def test_a_library_child_is_not_the_local_module_that_ends_the_same(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "lib/app/application.ex": (
                "defmodule App.Application do\n"
                "  def start(_t, _a) do\n"
                "    children = [{Registry, keys: :unique, name: :peers}]\n"
                "    Supervisor.start_link(children, strategy: :one_for_one)\n"
                "  end\n"
                "end\n"
            ),
            "lib/app/registry.ex": _module("App.Registry"),
        },
    )
    assert _framework_edges(_edges(tmp_path)) == set()


def test_a_defimpl_joins_its_protocol_both_ways_and_its_type(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "lib/app/show.ex": "defprotocol App.Show do\n  def render(value)\nend\n",
            "lib/app/user.ex": _module("App.User"),
            "lib/app/show_user.ex": (
                "defimpl App.Show, for: App.User do\n  def render(u), do: u\nend\n"
            ),
        },
    )
    edges = _framework_edges(_edges(tmp_path))
    assert ("lib/app/show_user.ex", "lib/app/show.ex") in edges
    # The protocol dispatches to the implementation, which nothing else names.
    assert ("lib/app/show.ex", "lib/app/show_user.ex") in edges
    assert ("lib/app/show_user.ex", "lib/app/user.ex") in edges


def test_mix_and_config_reach_the_modules_they_name(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "mix.exs": (
                "defmodule App.MixProject do\n"
                "  use Mix.Project\n"
                "  def application, do: [mod: {App.Application, []}]\n"
                "end\n"
            ),
            "config/config.exs": (
                "import Config\n"
                "config :app, AppWeb.Endpoint, server: true\n"
                "config :app, ecto_repos: [App.Repo]\n"
            ),
            "lib/app/application.ex": _module("App.Application"),
            "lib/app_web/endpoint.ex": _module("AppWeb.Endpoint"),
            "lib/app/repo.ex": _module("App.Repo"),
            "lib/app/other.ex": _module("App.Other"),
        },
    )
    edges = _framework_edges(_edges(tmp_path))
    assert ("mix.exs", "lib/app/application.ex") in edges
    assert ("config/config.exs", "lib/app_web/endpoint.ex") in edges
    assert ("config/config.exs", "lib/app/repo.ex") in edges
    assert not any(target == "lib/app/other.ex" for _, target in edges)


def test_a_repository_with_no_elixir_adds_nothing(tmp_path: Path) -> None:
    _write(tmp_path, {"lib/a.py": "x = 1\n"})
    assert _framework_edges(_edges(tmp_path)) == set()
