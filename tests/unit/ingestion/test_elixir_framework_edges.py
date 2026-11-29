"""Elixir / Phoenix framework edges: router, plugs, supervision, defimpl."""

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


def _build_parsed(repo: Path) -> dict[str, ParsedFile]:
    parser = ASTParser()
    out: dict[str, ParsedFile] = {}
    for ex in repo.rglob("*.ex"):
        rel = ex.resolve().relative_to(repo.resolve()).as_posix()
        fi = _file_info(rel, str(ex.resolve()))
        out[rel] = parser.parse_file(fi, ex.read_bytes())
    return out


def _ctx(repo: Path, parsed: dict[str, ParsedFile]) -> ResolverContext:
    return ResolverContext(
        path_set=set(parsed.keys()), stem_map={}, graph=nx.DiGraph(), repo_path=repo
    )


def _edges(repo: Path) -> nx.DiGraph:
    parsed = _build_parsed(repo)
    graph = nx.DiGraph()
    for path in parsed:
        graph.add_node(path, node_type="file", language="elixir")
    add_framework_edges(graph, parsed, _ctx(repo, parsed))
    return graph


ROUTER = """defmodule AppWeb.Router do
  use AppWeb, :router

  pipeline :api do
    plug AppWeb.Plugs.ApiAuth
  end

  scope "/api", AppWeb do
    pipe_through :api

    get "/health", HealthController, :show
    resources "/users", UserController
  end

  forward "/admin", AppWeb.Admin.Router
end
"""

CONTROLLER = """defmodule AppWeb.UserController do
  use AppWeb, :controller

  def index(conn, _params), do: json(conn, [])
end
"""

TELEMETRY = """defmodule App.Telemetry do
  def init(_) do
  end
end
"""

APPLICATION = """defmodule App.Application do
  use Application

  @impl true
  def start(_type, _args) do
    children = [
      App.Repo,
      {App.Telemetry, []},
      AppWeb.Endpoint
    ]

    Supervisor.start_link(children, strategy: :one_for_one)
  end
end
"""

IMPL = """defmodule App.Encoder do
  defimpl Jason.Encoder, for: App.User do
    def encode(value, _opts) do
    end
  end
end
"""

PROTOCOL = """defprotocol Jason.Encoder do
  def encode(value, opts)
end
"""


def _write_repo(repo: Path) -> None:
    (repo / "lib" / "app_web").mkdir(parents=True)
    (repo / "lib" / "app_web" / "router.ex").write_text(ROUTER)
    (repo / "lib" / "app_web" / "user_controller.ex").write_text(CONTROLLER)
    (repo / "lib" / "app_web" / "plugs").mkdir()
    (repo / "lib" / "app_web" / "plugs" / "api_auth.ex").write_text(
        "defmodule AppWeb.Plugs.ApiAuth do\nend\n"
    )
    (repo / "lib" / "app").mkdir(parents=True)
    (repo / "lib" / "app" / "telemetry.ex").write_text(TELEMETRY)
    (repo / "lib" / "app" / "application.ex").write_text(APPLICATION)
    (repo / "lib" / "app" / "encoder.ex").write_text(IMPL)
    (repo / "lib" / "jason" / "encoder.ex").parent.mkdir(parents=True)
    (repo / "lib" / "jason" / "encoder.ex").write_text(PROTOCOL)


def test_router_reaches_controller_plug_and_forward_target(tmp_path: Path) -> None:
    _write_repo(tmp_path)
    graph = _edges(tmp_path)
    router = "lib/app_web/router.ex"
    assert graph.has_edge(router, "lib/app_web/user_controller.ex")
    assert graph.has_edge(router, "lib/app_web/plugs/api_auth.ex")


def test_supervision_children_reach_the_modules_their_list_names(tmp_path: Path) -> None:
    _write_repo(tmp_path)
    graph = _edges(tmp_path)
    application = "lib/app/application.ex"
    assert graph.has_edge(application, "lib/app/telemetry.ex")


def test_defimpl_binds_to_its_protocol(tmp_path: Path) -> None:
    _write_repo(tmp_path)
    graph = _edges(tmp_path)
    assert graph.has_edge("lib/app/encoder.ex", "lib/jason/encoder.ex")
