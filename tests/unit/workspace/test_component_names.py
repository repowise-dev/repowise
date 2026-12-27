"""A component derived from a build unit is called what its service is called."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import select

from repowise.core.components.catalog import Component
from repowise.core.components.resolve import derive_from_build_units, resolve_components
from repowise.core.components.store import load_repo_components
from repowise.core.events.snapshot import _warn_damaged, component_definition, current_stamp
from repowise.core.events.store import record_snapshot, run_facts
from repowise.core.persistence.models import ComponentSnapshot, Repository, SnapshotRun
from repowise.core.workspace.config import RepoEntry, WorkspaceConfig
from repowise.core.workspace.registry import open_repo_db
from repowise.core.workspace.repo_index import load_services_by_repo
from repowise.core.workspace.system_graph import SystemGraph, SystemNode, save_system_graph

from ._repo_index import store_units

if TYPE_CHECKING:
    from pathlib import Path

    from repowise.core.components.resolve import ResolvedComponents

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


@pytest.mark.parametrize("member", [True, False])
def test_a_component_has_the_name_of_its_service_with_and_without_a_workspace(
    shop: Path, member: bool
) -> None:
    if member:
        (shop.parent / ".repowise-workspace.yaml").write_text(
            "version: 1\nrepos:\n- path: shop\n  alias: store\n"
        )
    names = {
        "src/cart": "cart",
        "src/legacy/cart": "cart-legacy",  # taken, so its folders tell it apart
        "src/billing": "billing",
    }
    assert _names(shop) == names
    services = asyncio.run(load_services_by_repo({"store": shop}))["store"]
    assert {path: services.name_of(path, "store") for path in services.paths} == names


def test_an_earlier_name_still_finds_its_component(shop: Path) -> None:
    async def load() -> ResolvedComponents:
        engine, sessions = await open_repo_db(shop)
        try:
            async with sessions() as session:
                repo_id = await session.scalar(select(Repository.id))
                return (await load_repo_components(session, repo_id, shop)).resolved
        finally:
            await engine.dispose()

    (shop / ".repowise").mkdir(exist_ok=True)
    (shop / ".repowise" / "components.yaml").write_text(
        "apiVersion: backstage.io/v1alpha1\nkind: Component\n"
        "metadata: {name: github.com-acme-shop-billing-v2}\n"
        "spec: {type: service, lifecycle: production, owner: group:pay}\n"
    )
    found = asyncio.run(load())
    assert found.get("github.com-acme-shop-src-cart").name == "cart"
    assert found.get("v2") is None
    assert found.get("nobody") is None
    # A catalog entry under the earlier name keeps its files and its own name.
    declared = found.get("github.com-acme-shop-billing-v2")
    assert declared.owner == "group:pay"
    assert found.files[declared.name] == ["src/billing/main.go"]
    assert "billing" not in {c.name for c in found.components}


def _derived(name: str, *former: str) -> Component:
    return Component(name=name, source="build-unit", root=name, former=former)


def test_an_entry_with_its_own_files_takes_no_component_by_an_earlier_name() -> None:
    entry = Component(name="src", paths=("web/**",))
    files = ["cart/a.go", "web/b.ts"]
    found = resolve_components([entry], [_derived("cart", "src")], files)
    assert found.files == {"src": ["web/b.ts"], "cart": ["cart/a.go"]}


@pytest.mark.parametrize("flip", [False, True])
def test_an_earlier_name_two_components_had_finds_neither_in_any_order(flip: bool) -> None:
    entries = [Component(name="cart", owner="group:a"), Component(name="src", owner="group:b")]
    derived = [_derived("cart", "src"), _derived("pay", "src")]
    found = resolve_components(
        entries[::-1] if flip else entries, derived, ["cart/a.go", "pay/b.go"]
    )
    assert found.files == {"cart": ["cart/a.go"], "src": [], "pay": ["pay/b.go"]}


_API, _SDK = "apps/api/a.ts", "libs/internal-sdk/b.ts"
_MOVED = [
    Component(name="api-service", source="build-unit", root="apps/api", former=("api",)),
    Component(
        name="api", source="build-unit", root="libs/internal-sdk", former=("internal-sdk",)
    ),
]


@pytest.mark.parametrize("paths", [(), ("apps/api/**",)])
def test_an_entry_under_a_name_that_moved_stays_on_its_files(paths: tuple[str, ...]) -> None:
    entry = Component(name="api", paths=paths)
    found = resolve_components([entry], _MOVED, [_API, _SDK], {"api": "api-service"})
    assert found.files == {"api": [_API], "internal-sdk": [_SDK]}
    said = found.get("api").renaming
    assert said is None if paths else said.kept and said.now == ("internal-sdk",)


@pytest.mark.parametrize("flip", [False, True])
def test_entries_for_both_names_that_moved_keep_their_files(flip: bool) -> None:
    entries = [Component(name="api"), Component(name="internal-sdk")]
    found = resolve_components(
        entries[::-1] if flip else entries, _MOVED, [_API, _SDK], {"api": "api-service"}
    )
    assert found.files == {"api": [_API], "internal-sdk": [_SDK]}
    assert found.get("api").renaming.kept
    assert found.get("internal-sdk").renaming is None


@pytest.mark.parametrize("flip", [False, True])
def test_entries_for_the_old_and_the_new_name_say_what_the_old_one_covers(flip: bool) -> None:
    """The one for the new name has the files, so the old name goes to who has it now."""
    entries = [Component(name="api"), Component(name="api-service")]
    found = resolve_components(
        entries[::-1] if flip else entries, _MOVED, [_API, _SDK], {"api": "api-service"}
    )
    assert found.files == {"api": [_SDK], "api-service": [_API]}
    assert not found.get("api").renaming.kept


@pytest.mark.parametrize("flip", [False, True])
def test_entries_whose_names_swapped_keep_their_files(flip: bool) -> None:
    derived = [
        Component(name="web", source="build-unit", root="apps/api", former=("api",)),
        Component(name="api", source="build-unit", root="apps/web", former=("web",)),
    ]
    entries = [Component(name="api"), Component(name="web")]
    files = ["apps/api/a.ts", "apps/web/b.ts"]
    found = resolve_components(
        entries[::-1] if flip else entries, derived, files, {"api": "web", "web": "api"}
    )
    assert found.files == {"api": files[:1], "web": files[1:]}


def test_the_repo_wide_component_has_always_had_the_name_of_the_repo() -> None:
    root = Component(name="api", source="build-unit", root=".")
    found = resolve_components([Component(name="api")], [root, _MOVED[0]], [_API, "main.go"])
    assert found.files == {"api": ["main.go"], "api-service": [_API]}
    assert found.get("api").renaming is None


def test_an_entry_that_could_be_either_says_so() -> None:
    found = resolve_components([Component(name="api")], _MOVED, [_API, _SDK])
    assert found.files == {"api": [_SDK], "api-service": [_API]}
    assert not found.get("api").renaming.kept


@pytest.mark.parametrize("was", ["service", "build-unit"])
@pytest.mark.parametrize("renamed", ["api-service", "sdk"])  # `sdk`: the two swap names
def test_a_snapshot_says_what_a_moved_name_meant(tmp_path: Path, was: str, renamed: str) -> None:
    """0.65 stored a workspace's components as services, and a repo's own as build units."""
    repo = tmp_path / "novu"
    for folder, module in {"apps/api": f"x.io/{renamed}", "libs/sdk": "x.io/api"}.items():
        (repo / folder).mkdir(parents=True)
        (repo / folder / "go.mod").write_text(f"module {module}\n")
        (repo / folder / "main.go").write_text("package main\n")
    (repo / ".git").mkdir()
    asyncio.run(store_units(repo))
    paths = ["apps/api/**"] if was == "service" else []

    async def meant(rows: list[tuple[str, str]]) -> dict[str, str]:
        engine, sessions = await open_repo_db(repo)
        try:
            async with sessions() as session:
                repo_id = await session.scalar(select(Repository.id))
                for day, (name, definition) in enumerate(rows, start=1):
                    run = SnapshotRun(
                        repository_id=repo_id,
                        taken_at=datetime(2026, 12, day, tzinfo=UTC),
                        stamp="s",
                    )
                    session.add(run)
                    await session.flush()
                    facts = json.dumps({"definition": definition})
                    session.add(ComponentSnapshot(run_id=run.id, component=name, facts_json=facts))
                await session.flush()
                return (await load_repo_components(session, repo_id, repo)).meant
        finally:
            await engine.dispose()

    now = component_definition([], "libs/sdk", "build-unit")
    assert asyncio.run(meant([])) == {}
    assert asyncio.run(meant([("api", now)])) == {}
    before = component_definition(paths, "apps/api", was)
    # The run after the upgrade gives the name to the SDK. The one before still counts.
    assert asyncio.run(meant([("api", before), ("api", now)])) == {"api": renamed}


@pytest.mark.parametrize("bad", ["{", "null", "[]", '{"definition": [1]}'])
def test_the_next_update_writes_a_snapshot_past_a_row_nothing_can_read(
    tmp_path: Path, bad: str, caplog: pytest.LogCaptureFixture
) -> None:
    _warn_damaged.cache_clear()
    repo = tmp_path / "novu"
    for folder, module in {"apps/api": "x.io/api-service", "libs/sdk": "x.io/api"}.items():
        (repo / folder).mkdir(parents=True)
        (repo / folder / "go.mod").write_text(f"module {module}\n")
        (repo / folder / "main.go").write_text("package main\n")
    (repo / ".git").mkdir()
    asyncio.run(store_units(repo))
    before = json.dumps({"definition": component_definition([], "apps/api", "build-unit")})

    async def update() -> tuple[dict[str, str], dict[str, dict]]:
        engine, sessions = await open_repo_db(repo)
        try:
            async with sessions() as session:
                stored = await session.scalar(select(Repository))
                stored.local_path = str(repo)
                for day, facts in enumerate([before, bad], start=1):
                    run = SnapshotRun(
                        repository_id=stored.id,
                        taken_at=datetime(2026, 12, day, tzinfo=UTC),
                        stamp=current_stamp(),  # so the next run is compared with it
                        commit_sha=f"c{day}",
                    )
                    session.add(run)
                    await session.flush()
                    session.add(ComponentSnapshot(run_id=run.id, component="api", facts_json=facts))
                await session.flush()
                await record_snapshot(session, stored.id, now=datetime(2026, 12, 3, tzinfo=UTC))
                newest = await session.scalar(
                    select(SnapshotRun.id).order_by(SnapshotRun.taken_at.desc()).limit(1)
                )
                found = await load_repo_components(session, stored.id, repo)
                return found.meant, await run_facts(session, newest)
        finally:
            await engine.dispose()

    meant, written = asyncio.run(update())
    assert meant == {"api": "api-service"}  # from the good row
    assert {"api", "api-service"} <= set(written)
    assert caplog.text.count("could not be read") == (0 if "definition" in bad else 1)


@pytest.mark.parametrize("version", [2, 3])
def test_the_workspace_graph_says_what_a_moved_name_meant(tmp_path: Path, version: int) -> None:
    """The first snapshot of a workspace can be older than its graph, and hold no such name."""
    repo = tmp_path / "novu"
    for folder, module in {"apps/api": "x.io/api-service", "libs/sdk": "x.io/api"}.items():
        (repo / folder).mkdir(parents=True)
        (repo / folder / "go.mod").write_text(f"module {module}\n")
        (repo / folder / "main.go").write_text("package main\n")
    (repo / ".git").mkdir()
    asyncio.run(store_units(repo))
    WorkspaceConfig(repos=[RepoEntry(path="novu", alias="novu")]).save(tmp_path)
    name, former = ("api", None) if version == 2 else ("api-service", ["api"])
    node = SystemNode(
        id="novu::apps/api", repo="novu", service_path="apps/api", name=name, former=former
    )
    save_system_graph(SystemGraph(version=version, nodes=[node]), tmp_path)

    async def meant() -> dict[str, str]:
        engine, sessions = await open_repo_db(repo)
        try:
            async with sessions() as session:
                repo_id = await session.scalar(select(Repository.id))
                return (await load_repo_components(session, repo_id, repo)).meant
        finally:
            await engine.dispose()

    assert asyncio.run(meant()) == {"api": "api-service"}


def test_a_repo_with_no_manifest_keeps_its_type_folder_components(tmp_path: Path) -> None:
    repo = tmp_path / "bank"
    for app in ("mainframe/cards", "mainframe/loans"):
        for kind in ("cbl", "cpy", "jcl"):
            (repo / app / kind).mkdir(parents=True)
            (repo / app / kind / f"MAIN.{kind}").write_text("       IDENTIFICATION DIVISION.\n")
    (repo / ".git").mkdir()
    asyncio.run(store_units(repo))
    assert _names(repo) == {"mainframe/cards": "cards", "mainframe/loans": "loans"}


def test_the_components_are_the_services_and_the_packages_that_are_none(tmp_path: Path) -> None:
    repo = tmp_path / "shop"
    for folder, manifest in {"cart": "go.mod", "tests/e2e": "go.mod", "web": "Dockerfile"}.items():
        (repo / folder).mkdir(parents=True)
        (repo / folder / manifest).write_text(
            f"module x.io/{folder}\n" if manifest == "go.mod" else "FROM scratch\n"
        )
        (repo / folder / "main.go").write_text("package main\n")
    (repo / ".git").mkdir()
    asyncio.run(store_units(repo))
    services = asyncio.run(load_services_by_repo({"shop": repo}))["shop"]
    assert services.paths == ("cart", "web")
    assert _names(repo) == {"cart": "cart", "tests/e2e": "e2e", "web": "web"}


def test_a_component_that_gives_its_name_to_a_dockerfile_folder_still_answers_to_it() -> None:
    files = ["examples/web/a.ts", "x/y/web/a.ts", "web/a.go"]
    units = [("web", "examples/web"), ("front", "x/y/web")]
    before = derive_from_build_units(units, files, "shop")
    comps = {c.root: c for c in derive_from_build_units(units, files, "shop", {"web": "web"})}
    assert (comps["web"].name, comps["web"].former) == ("web", ())
    assert comps["examples/web"].name == "web-examples"
    assert {c.root: c.former for c in before if c.root != "."} == {
        root: comps[root].former for root in ("examples/web", "x/y/web")
    }
    assert "web" in comps["examples/web"].former


def test_a_folder_with_a_dockerfile_alone_does_not_divide_a_repo() -> None:
    files = ["web/Dockerfile", "web/a.go", "lib/a.go", "lib/b.go"]
    assert derive_from_build_units([], files, "shop", {"web": "web"}) == []
