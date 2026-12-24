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


def test_only_a_service_with_no_other_name_shares_the_repo_s() -> None:
    services = RepoServices(("app", "shop"), packages={"app": "shop"})
    assert services.name_of("app", "shop") == "app"
    assert services.name_of("shop", "shop") == "shop"
    assert services.name_of("app", "store") == "shop"
    assert services.name_of(None, "store") == "store"


def test_a_name_a_stored_graph_shows_is_kept() -> None:
    assert RepoServices(("cart/src",), {"cart/src": "src"}).name_of("cart/src") == "src"
