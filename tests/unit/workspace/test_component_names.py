"""What a component derived from a build unit is called, alone and in a workspace."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import select

from repowise.core.components.store import load_repo_components
from repowise.core.persistence.models import Repository
from repowise.core.workspace.registry import open_repo_db

from ._repo_index import store_units

if TYPE_CHECKING:
    from pathlib import Path

_GO = "github.com/acme/shop/{}"


@pytest.fixture
def shop(tmp_path: Path) -> Path:
    """Two Go services with the same last part, and one with a version."""
    repo = tmp_path / "ws" / "shop"
    for folder, module in {
        "src/cart": _GO.format("src/cart"),
        "src/legacy/cart": _GO.format("src/legacy/cart"),
        "src/billing": _GO.format("billing/v2"),
    }.items():
        (repo / folder).mkdir(parents=True)
        (repo / folder / "go.mod").write_text(f"module {module}\n")
        (repo / folder / "main.go").write_text("package main\n")
    (repo / ".git").mkdir()
    asyncio.run(store_units(repo))
    return repo


def _names(repo: Path) -> dict[str | None, str]:
    async def load() -> dict[str | None, str]:
        engine, sessions = await open_repo_db(repo)
        try:
            async with sessions() as session:
                repo_id = await session.scalar(select(Repository.id))
                found = await load_repo_components(session, repo_id, repo)
                return {c.root: c.name for c in found.resolved.components}
        finally:
            await engine.dispose()

    return asyncio.run(load())


def test_a_member_s_components_have_the_short_names_its_services_have(shop: Path) -> None:
    (shop.parent / ".repowise-workspace.yaml").write_text(
        "version: 1\nrepos:\n- path: shop\n  alias: shop\n"
    )
    assert _names(shop) == {
        "src/cart": "cart",
        "src/legacy/cart": "cart-legacy",  # taken, so its folders tell it apart
        "src/billing": "billing",
    }


def test_a_repository_on_its_own_keeps_the_full_package_names(shop: Path) -> None:
    assert _names(shop) == {
        "src/cart": "github.com-acme-shop-src-cart",
        "src/legacy/cart": "github.com-acme-shop-src-legacy-cart",
        "src/billing": "github.com-acme-shop-billing-v2",
    }
