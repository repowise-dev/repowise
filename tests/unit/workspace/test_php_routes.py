"""PHP HTTP providers: Symfony (attributes and docblocks) and Slim."""

from __future__ import annotations

from pathlib import Path

from repowise.core.workspace.extractors.http import HttpExtractor
from repowise.core.workspace.origins import ContractOrigin


def _providers(repo: Path) -> dict[str, ContractOrigin]:
    return {
        c.contract_id: c.origin
        for c in HttpExtractor().extract(repo, "ratings")
        if c.role == "provider"
    }


def _write(repo: Path, rel: str, text: str) -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class TestSymfonyRoutes:
    def test_robotshop_ratings_controllers(self) -> None:
        fixture_repo = Path(__file__).parents[2] / "fixtures" / "workspace_http" / "symfony"
        providers = _providers(fixture_repo)

        assert "http::GET::/_health" in providers
        assert providers["http::GET::/_health"] == ContractOrigin.ROUTE_REGISTRATION

        assert "http::PUT::/api/rate/{param}/{param}" in providers
        assert "http::GET::/api/fetch/{param}" in providers

    def test_php8_attributes(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "src/Controller/ProductController.php",
            """<?php
namespace App\\Controller;

use Symfony\\Component\\Routing\\Annotation\\Route;

#[Route('/catalog')]
class ProductController
{
    #[Route('/items', methods: ['GET', 'HEAD'])]
    public function index() {}

    #[Route('/items', methods: 'POST')]
    public function create() {}

    #[Route('/items/{id}', methods: ['DELETE'])]
    public function remove(int $id) {}
}
""",
        )
        providers = _providers(tmp_path)
        assert set(providers.keys()) == {
            "http::GET::/catalog/items",
            "http::HEAD::/catalog/items",
            "http::POST::/catalog/items",
            "http::DELETE::/catalog/items/{param}",
        }

    def test_named_path_after_methods_is_used(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "src/Controller/RateController.php",
            """<?php
use Symfony\\Component\\Routing\\Annotation\\Route;

class RateController
{
    /**
     * @Route(methods={"PUT"}, path="/rate/{sku}")
     */
    public function rate() {}
}
""",
        )
        providers = _providers(tmp_path)
        assert "http::PUT::/rate/{param}" in providers
        assert "http::PUT::PUT" not in providers


class TestSlimRoutes:
    def test_slim_routes_and_groups(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "public/index.php",
            """<?php
use Slim\\Factory\\AppFactory;

$app = AppFactory::create();

$app->get('/health', function ($request, $response) {
    return $response;
});

$app->group('/api/v1', function ($group) {
    $group->get('/orders', function ($request, $response) {});
    $group->post('/orders', function ($request, $response) {});

    $group->group('/users', function ($nested) {
        $nested->get('/{id}', function ($request, $response) {});
        $nested->delete('/{id}', function ($request, $response) {});
    });
});
""",
        )
        providers = _providers(tmp_path)
        assert set(providers.keys()) == {
            "http::GET::/health",
            "http::GET::/api/v1/orders",
            "http::POST::/api/v1/orders",
            "http::GET::/api/v1/users/{param}",
            "http::DELETE::/api/v1/users/{param}",
        }
        assert providers["http::GET::/health"] == ContractOrigin.ROUTE_REGISTRATION

    def test_container_get_is_not_treated_as_slim_route(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "public/index.php",
            """<?php
use Slim\\Factory\\AppFactory;

$app = AppFactory::create();
$settings = $container->get('settings');
$app->get('/ping', function ($req, $res) { return $res; });
""",
        )
        providers = _providers(tmp_path)
        assert set(providers.keys()) == {"http::GET::/ping"}

    def test_guzzle_rooted_url_replaces_base_uri_path(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "src/Client.php",
            """<?php
use GuzzleHttp\\Client;

$client = new Client(['base_uri' => 'http://ratings:8080/api']);
$client->get('/items');
$client->get('scores');
""",
        )
        consumers = {
            c.contract_id for c in HttpExtractor().extract(tmp_path, "web") if c.role == "consumer"
        }
        assert "http::GET::/items" in consumers
        assert "http::GET::/api/scores" in consumers
        assert "http::GET::/api/items" not in consumers


def test_plain_block_comment_does_not_reuse_a_symfony_route(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "Controller.php",
        r"""<?php
use Symfony\Component\Routing\Annotation\Route;
class Controller {
    /** @Route("/known", methods={"OPTIONS"}) */
    function known() {}
    /* No route here. */
    function helper() {}
    /** @Route("/unknown", methods={"SOMETHING"}) */
    function unknown() {}
}
""",
    )
    rows = HttpExtractor().extract(tmp_path, "symfony")
    assert [row.contract_id for row in rows if row.role == "provider"] == ["http::OPTIONS::/known"]


def test_empty_slim_group_does_not_read_a_path_from_the_callback(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "index.php",
        r"""<?php
use Slim\Factory\AppFactory;
$app = AppFactory::create();
$app->group('', function ($group) {
    $group->get('/orders', function ($request, $response) {});
});
""",
    )
    assert _providers(tmp_path).keys() == {"http::GET::/orders"}
