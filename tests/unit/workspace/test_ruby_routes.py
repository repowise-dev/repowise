"""Ruby HTTP providers: Rails routes.rb, Sinatra and Grape."""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core.workspace.extractors.http import HttpExtractor
from repowise.core.workspace.extractors.http.rails_routes import (
    _current_base,
    _parse_options,
    _Scope,
)
from repowise.core.workspace.origins import ContractOrigin


def _providers(repo: Path) -> dict[str, ContractOrigin]:
    return {
        c.contract_id: c.origin
        for c in HttpExtractor().extract(repo, "api")
        if c.role == "provider"
    }


def _provider_ids(repo: Path) -> set[str]:
    return set(_providers(repo).keys())


def _write(repo: Path, rel: str, text: str) -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class TestRailsHelpers:
    def test_parse_options(self) -> None:
        assert _parse_options("resources :users") == (None, set())
        assert _parse_options("resources :users, only: %i[index show]") == (
            {"index", "show"},
            set(),
        )
        assert _parse_options("resources :users, except: :destroy") == (
            None,
            {"destroy"},
        )
        assert _parse_options("resources :users, only: 'index'") == (
            {"index"},
            set(),
        )

    def test_current_base(self) -> None:
        # Singular resource does not add :id
        stack_singular = [_Scope(kind="resource", resource="profile", singular=True)]
        assert _current_base(stack_singular) == "/profile"

        # Plural resource adds :id
        stack_plural = [_Scope(kind="resource", resource="users", singular=False)]
        assert _current_base(stack_plural) == "/users/:id"

        # Namespace nested inside a non-singular resource adds :id
        stack_nested = [
            _Scope(kind="resource", resource="projects", singular=False),
            _Scope(kind="namespace", prefix="/admin"),
        ]
        assert _current_base(stack_nested) == "/projects/:id/admin"


class TestRailsRoutes:
    def test_fixture_extracts_expected_contracts(self) -> None:
        fixture_repo = Path(__file__).parents[2] / "fixtures" / "workspace_http" / "rails"
        providers = _providers(fixture_repo)
        ids = set(providers.keys())

        # Root route
        assert "http::GET::/" in ids
        assert providers["http::GET::/"] == ContractOrigin.ROUTE_REGISTRATION

        # Direct routes
        assert "http::GET::/rss" in ids
        assert "http::GET::/hottest" in ids
        assert "http::GET::/page/{param}" in ids
        assert "http::GET::/active" in ids

        # Match ... via:
        assert "http::GET::/login/set_new_password" in ids
        assert "http::POST::/login/set_new_password" in ids

        # Resources with except: [:index]
        assert "http::GET::/stories" not in ids
        assert "http::POST::/stories" in ids
        assert "http::GET::/stories/{param}" in ids
        assert "http::PUT::/stories/{param}" in ids
        assert "http::DELETE::/stories/{param}" in ids
        assert "http::POST::/stories/{param}/upvote" in ids

        # Nested resources with only: [:new, :create]
        assert "http::GET::/stories/{param}/suggestions/new" in ids
        assert "http::POST::/stories/{param}/suggestions" in ids
        assert "http::GET::/stories/{param}/suggestions" not in ids

        # Member block and collection block
        assert "http::GET::/comments/{param}/reply" in ids
        assert "http::POST::/comments/{param}/delete" in ids
        assert "http::GET::/comments/search" in ids

        # Namespaced routes
        assert "http::GET::/admin/users" in ids
        assert "http::GET::/admin/users/{param}" in ids
        assert "http::GET::/admin/dashboard" in ids

        # Scoped routes
        assert "http::GET::/v1/status" in ids

        # Concerns mixed into resources
        assert "http::GET::/users/{param}" in ids
        assert "http::GET::/users/{param}/followers" in ids
        assert "http::GET::/followers" not in ids

        # Drawn routes file
        assert "http::GET::/api/v1/accounts" in ids

        # Commented-out route yields nothing
        assert not any("commented" in cid for cid in ids)

    def test_singular_resource(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "config/routes.rb",
            """Rails.application.routes.draw do
  resource :profile, only: [:show, :update] do
    member do
      get :settings
    end
  end
end
""",
        )
        ids = _provider_ids(tmp_path)
        assert ids == {
            "http::GET::/profile",
            "http::PUT::/profile",
            "http::PATCH::/profile",
            "http::GET::/profile/settings",
        }

    def test_a_resource_path_option_names_the_url_segment(self, tmp_path: Path) -> None:
        # `path:` renames the URL segment, nested resources included; the
        # resource name only picks the controller.
        _write(
            tmp_path,
            "config/routes.rb",
            """Rails.application.routes.draw do
  resources :photos, path: 'images', only: [:index, :show]
  resource :profile, path: "me", only: :show
  namespace :api do
    resources :posts, path: :articles, only: :index do
      resources :comments, only: :index
    end
  end
end
""",
        )
        assert _provider_ids(tmp_path) == {
            "http::GET::/images",
            "http::GET::/images/{param}",
            "http::GET::/me",
            "http::GET::/api/articles",
            "http::GET::/api/articles/{param}/comments",
        }

    @pytest.mark.parametrize("path", ["", "/"])
    def test_an_empty_path_option_leaves_the_resource_name(self, tmp_path: Path, path: str) -> None:
        _write(
            tmp_path,
            "config/routes.rb",
            f"""Rails.application.routes.draw do
  resources :photos, path: "{path}", only: [:index, :show]
end
""",
        )
        assert _provider_ids(tmp_path) == {
            "http::GET::/photos",
            "http::GET::/photos/{param}",
        }

    def test_do_in_a_resource_path_does_not_open_a_block(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "config/routes.rb",
            """Rails.application.routes.draw do
  resources :tasks, path: 'to-do', only: [:index, :show] do
    resources :notes, only: :index
  end
  resource :profile, controller: "admin/do", path: "do-it", only: :show
end
""",
        )
        expected = {
            "http::GET::/to-do",
            "http::GET::/to-do/{param}",
            "http::GET::/to-do/{param}/notes",
            "http::GET::/do-it",
        }
        extractor = HttpExtractor()
        for _ in range(2):
            providers = {
                c.contract_id for c in extractor.extract(tmp_path, "api") if c.role == "provider"
            }
            assert providers == expected

    def test_path_text_in_a_string_is_not_a_resource_option(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "config/routes.rb",
            """Rails.application.routes.draw do
  resources :tasks, defaults: { hint: "to-do path: :old" }, only: :index
  resources :items, defaults: { hint: "to-do path: :old" }, path: "to-do", only: :index
end
""",
        )
        assert _provider_ids(tmp_path) == {"http::GET::/tasks", "http::GET::/to-do"}

    def test_symbol_do_does_not_nest_the_next_resource(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "config/routes.rb",
            """Rails.application.routes.draw do
  resources :tasks, only: :index, path: :do
  resources :posts, only: :index
end
""",
        )
        assert _provider_ids(tmp_path) == {"http::GET::/do", "http::GET::/posts"}

    def test_a_path_option_inside_an_inline_block_is_not_the_outer_resources(
        self, tmp_path: Path
    ) -> None:
        _write(
            tmp_path,
            "config/routes.rb",
            """Rails.application.routes.draw do
  resources :posts, only: :index do resources :comments, path: "notes" end
end
""",
        )
        assert "http::GET::/posts" in _provider_ids(tmp_path)
        assert "http::GET::/notes" not in _provider_ids(tmp_path)

    def test_on_member_and_on_collection_routes_are_read(self, tmp_path: Path) -> None:
        # `get :preview, on: :member` is a route of its own, not a `member`
        # block; the line used to be taken for the block and dropped.
        _write(
            tmp_path,
            "config/routes.rb",
            """Rails.application.routes.draw do
  resources :posts, only: [] do
    get :preview, on: :member
    get :feed, on: :collection
    get :archive, :on => :collection
    get :history, :on => :member
  end
end
""",
        )
        assert _provider_ids(tmp_path) == {
            "http::GET::/posts/{param}/preview",
            "http::GET::/posts/feed",
            "http::GET::/posts/archive",
            "http::GET::/posts/{param}/history",
        }

    def test_member_and_collection_routes_of_a_nested_resource_keep_the_parent(
        self, tmp_path: Path
    ) -> None:
        # A member or collection route of `comments` nested in `posts` is
        # served under /posts/:post_id/comments, not /comments.
        _write(
            tmp_path,
            "config/routes.rb",
            """Rails.application.routes.draw do
  namespace :api do
    resources :posts, only: [] do
      resources :comments, only: :index do
        member do
          post :like
        end
        collection do
          get :search
        end
      end
    end
  end
end
""",
        )
        assert _provider_ids(tmp_path) == {
            "http::GET::/api/posts/{param}/comments",
            "http::POST::/api/posts/{param}/comments/{param}/like",
            "http::GET::/api/posts/{param}/comments/search",
        }

    def test_route_containing_draw_is_not_treated_as_draw_call(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "config/routes.rb",
            """Rails.application.routes.draw do
  get "/draw" => "pages#show"
  get "/draw/canvas", to: "canvas#show"
end
""",
        )
        ids = _provider_ids(tmp_path)
        assert "http::GET::/draw" in ids
        assert "http::GET::/draw/canvas" in ids

    def test_multi_concern_and_percent_symbols(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "config/routes.rb",
            """Rails.application.routes.draw do
  concern :commentable do
    resources :comments
  end
  concern :taggable do
    resources :tags
  end

  resources :posts do
    concerns :commentable, :taggable
  end

  resources :articles, concerns: %i[commentable taggable]
end
""",
        )
        ids = _provider_ids(tmp_path)
        assert "http::GET::/posts/{param}/comments" in ids
        assert "http::GET::/posts/{param}/tags" in ids
        assert "http::GET::/articles/{param}/comments" in ids
        assert "http::GET::/articles/{param}/tags" in ids

    def test_draw_escape_and_concern_source_file(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "config/routes.rb",
            """Rails.application.routes.draw do
  concern :auditable do
    get :audit
  end
  draw "../../../escape"
  draw :api
end
""",
        )
        _write(
            tmp_path,
            "config/routes/api.rb",
            """scope "/api" do
  resources :users do
    concerns :auditable
  end
end
""",
        )
        contracts = [c for c in HttpExtractor().extract(tmp_path, "api") if c.role == "provider" and "/audit" in c.contract_id]
        assert len(contracts) == 1
        assert contracts[0].file_path == "config/routes.rb"

    def _around(self, repo: Path, part: str) -> None:
        body = f"  get '/first'\n{part}  get '/last'\n"
        _write(repo, "config/routes.rb", f"Rails.application.routes.draw do\n{body}end\n")

    @pytest.mark.parametrize(
        "drawn",
        [
            {"a": "get '/a'\ndraw(:a)\n"},
            {"a": "get '/a'\ndraw(:b)\n", "b": "draw(:a)\n"},
            {"a": "get '/a'\nconcern :c do\n  draw(:a)\nend\nconcerns :c\n"},
        ],
    )
    def test_a_file_that_draws_itself_is_read_once(
        self, tmp_path: Path, drawn: dict[str, str]
    ) -> None:
        self._around(tmp_path, "  draw(:a)\n")
        for name, text in drawn.items():
            _write(tmp_path, f"config/routes/{name}.rb", text)
        assert _provider_ids(tmp_path) == {f"http::GET::/{p}" for p in ("first", "a", "last")}

    def test_a_file_drawn_in_two_scopes_gives_both(self, tmp_path: Path) -> None:
        scopes = "".join(f"  namespace :{n} do\n    draw(:a)\n  end\n" for n in ("x", "y"))
        self._around(tmp_path, scopes)
        _write(tmp_path, "config/routes/a.rb", "get 'a'\n")
        assert {"http::GET::/x/a", "http::GET::/y/a"} < _provider_ids(tmp_path)

    @pytest.mark.parametrize(
        "body",
        [
            "concern :c do\n get 'q'\n concerns :c\nend\n",
            "concern :c do\n get 'q'\n concerns :d\nend\nconcern :d do\n concerns :c\nend\n",
            "concern :c do\n get 'q'\n resources :k, only: [], concerns: :c\nend\n",
        ],
    )
    def test_a_concern_that_includes_itself_is_read_once(self, tmp_path: Path, body: str) -> None:
        self._around(tmp_path, body + "resources :p, only: [], concerns: :c\n")
        found = {f"http::GET::/{p}" for p in ("first", "p/{param}/q", "last")}
        assert _provider_ids(tmp_path) == found

    def test_a_drawn_file_in_another_encoding_is_read(self, tmp_path: Path) -> None:
        self._around(tmp_path, "  draw(:a)\n")
        _write(tmp_path, "config/routes/a.rb", "")
        (tmp_path / "config/routes/a.rb").write_bytes("# caf\xe9\nget '/a'\n".encode("latin-1"))
        assert _provider_ids(tmp_path) == {f"http::GET::/{p}" for p in ("first", "a", "last")}

    def test_a_drawn_file_that_cannot_be_read_costs_only_itself(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._around(tmp_path, "  draw(:a)\n")
        _write(tmp_path, "config/routes/a.rb", "get '/a'\n")
        real = Path.read_text

        def refuse(path: Path, *args: object, **kwargs: object) -> str:
            if path.name == "a.rb":
                raise PermissionError(path)
            return real(path, *args, **kwargs)  # type: ignore[arg-type]

        monkeypatch.setattr(Path, "read_text", refuse)
        assert _provider_ids(tmp_path) == {"http::GET::/first", "http::GET::/last"}

    def test_scope_namespace_and_member_inline_end(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "config/routes.rb",
            """Rails.application.routes.draw do
  scope "/api" do
    namespace :admin do
      resources :users, only: [:index]
    end
  end

  resource :profile, except: [:destroy] do
    member do
      get :status; end
  end
end
""",
        )
        ids = _provider_ids(tmp_path)
        assert "http::GET::/api/admin/users" in ids
        assert "http::GET::/profile" in ids
        assert "http::PUT::/profile" in ids
        assert "http::PATCH::/profile" in ids
        assert "http::POST::/profile" in ids
        assert "http::DELETE::/profile" not in ids
        assert "http::GET::/profile/status" in ids


class TestSinatraRoutes:
    def test_basic_and_modular_sinatra(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "app.rb",
            """require 'sinatra'

get '/hello' do
  'world'
end

post '/items' do
  'created'
end

# get '/commented' do
#   'nope'
# end

class AdminApp < Sinatra::Base
  delete '/users/:id' do
    'deleted'
  end
end
""",
        )
        providers = _providers(tmp_path)
        ids = set(providers.keys())
        assert ids == {
            "http::GET::/hello",
            "http::POST::/items",
            "http::DELETE::/users/{param}",
        }
        assert providers["http::GET::/hello"] == ContractOrigin.ROUTE_REGISTRATION


class TestGrapeRoutes:
    def test_grape_api_structure(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "api.rb",
            """module Shop
  class API < Grape::API
    prefix :api
    version 'v1', using: :path

    resource :orders do
      get do
        # all orders
      end

      post '/new' do
        # new order
      end

      # get '/commented' do
      # end

      route_param :id do
        get do
          # one order
        end

        delete do
          # delete order
        end
      end
    end
  end
end
""",
        )
        providers = _providers(tmp_path)
        ids = set(providers.keys())
        assert ids == {
            "http::GET::/api/v1/orders",
            "http::POST::/api/v1/orders/new",
            "http::GET::/api/v1/orders/{param}",
            "http::DELETE::/api/v1/orders/{param}",
        }
        assert providers["http::GET::/api/v1/orders"] == ContractOrigin.ROUTE_REGISTRATION

    def test_grape_prefix_version_and_inline_end(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "api.rb",
            """class CustomAPI < Grape::API
  prefix :api
  version 'v1', using: :path

  resource :orders do
    get :status do; end

    route_param :id do
      get do; end
    end

    get :ping do end
  end
end
""",
        )
        ids = _provider_ids(tmp_path)
        assert "http::GET::/api/v1/orders/status" in ids
        assert "http::GET::/api/v1/orders/{param}" in ids
        assert "http::GET::/api/v1/orders/ping" in ids
