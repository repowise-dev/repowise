"""The one rule that names a service or component."""

from __future__ import annotations

import pytest

from repowise.core.build_units.names import assign_names
from repowise.core.build_units.services import RepoServices


@pytest.mark.parametrize(
    ("path", "package", "name"),
    [
        ("src/cartservice/src", "cartservice", "cartservice"),
        ("src/checkout", "github.com/acme/shop/src/checkout", "checkout"),
        ("src/billing", "github.com/acme/billing/v2", "billing"),
        ("packages/web", "@acme/web-app", "web-app"),
        ("src/Ordering.API", "Ordering.API", "Ordering.API"),
        # No package name: the folder, or the one above when it only says "code".
        ("services/sign_up", "", "sign_up"),
        ("services/front", ".", "front"),
        ("services/cart/src", "", "cart"),
        ("services/cart/src", "src", "cart"),  # a manifest with no name of its own
        ("services/cart/lib", "", "lib"),
        ("packages/src", "", "src"),
        ("src", "", "src"),
    ],
)
def test_a_service_goes_by_its_package_then_its_folder(path: str, package: str, name: str) -> None:
    assert assign_names({path: package}) == {path: name}


def test_two_packages_with_one_name_are_told_apart_by_their_folders() -> None:
    packages = {
        "shop/api": "api",
        "api": "api",
        "legacy/api": "api",
        "tools/runner": "api",
        "a/on_event": "on_event",
        "b/on-event": "on-event",  # differs by the separator alone
    }
    names = assign_names(packages)
    assert names == {
        "api": "api",
        "legacy/api": "api-legacy",
        "shop/api": "api-shop",
        "tools/runner": "runner",
        "a/on_event": "on_event",
        "b/on-event": "on-event-b",
    }
    assert assign_names(dict(reversed(packages.items()))) == names


def test_a_service_has_the_same_name_whatever_the_repo_is_called() -> None:
    services = RepoServices(
        ("app", "pyproject.toml"), packages={"app": "shop", "pyproject.toml": "redash"}
    )
    assert services.name_of("app", "shop") == services.name_of("app", "store") == "shop"
    assert services.name_of(None, "store") == "store"
    # Two programs at the repo root are told apart by a manifest.
    assert services.name_of("pyproject.toml", "redash") == "pyproject.toml"
    assert services.name_of("pyproject.toml", "store") == "redash"


def test_a_folder_that_only_holds_code_steps_aside_for_the_service_above_it() -> None:
    assert assign_names({"cart": "", "cart/src": ""}) == {"cart": "cart", "cart/src": "src-cart"}


def test_a_name_a_stored_graph_shows_is_kept() -> None:
    assert RepoServices(("cart/src",), {"cart/src": "src"}).name_of("cart/src") == "src"


def test_the_repo_itself_gives_way_to_a_service_with_its_name() -> None:
    services = RepoServices(("packages/medusa",), packages={"packages/medusa": "@medusajs/medusa"})
    assert services.name_of("packages/medusa", "medusa") == "medusa"
    assert services.name_of(None, "medusa") == "medusa-root"
    assert services.name_of(None, "shop") == "shop"
