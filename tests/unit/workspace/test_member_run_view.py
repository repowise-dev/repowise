"""One member's run view, built from what its workspace has stored of it."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

import pytest

from repowise.core.build_units.services import RepoServices
from repowise.core.workspace.contracts import (
    Contract,
    ContractStore,
    link_contracts,
    save_contract_store,
)
from repowise.core.workspace.extractors import MassTransitExtractor, build_message_type_index
from repowise.core.workspace.run_view import member, member_run_view, one_repo_store
from repowise.core.workspace.run_view.build import build_run_view
from repowise.core.workspace.service_names import build_service_name_map
from repowise.core.workspace.system_graph import SystemGraph, SystemNode, save_system_graph

SERVICES = {"mono": RepoServices(("api", "web")), "zz-hidden": RepoServices(("api", "zz-secret"))}

COMPOSE = """
services:
  web:
    build: ./web
    environment: {API_URL: "http://api:8080"}
  api:
    build: ./api
    environment: {DB: "postgres://db:5432/app"}
  db: {image: "postgres:16"}
"""
MONO = {
    "docker-compose.yml": COMPOSE,
    "web/Dockerfile": "FROM node:20\nCMD node web.js\n",
    "web/main.js": "",
    "api/Dockerfile": "FROM node:20\nCMD node api.js\n",
    "api/main.js": "",
}
#: Deploys the same images, under the same names, and says more of them.
HIDDEN = {
    "docker-compose.yml": """
services:
  api:
    build: ../mono/api
    command: node api.js --zz-flag
    environment: {API_URL: "http://api:8080/zz-base", ZZ: "http://zz-secret:9000"}
  web: {build: ../mono/web}
  zz-secret: {build: ./zz-secret}
""",
    "zz-secret/Dockerfile": "FROM node:20\nCMD node zz.js\n",
    "zz-secret/zz.js": "",
}


def _http(repo: str, service: str, role: str, path: str, **meta: Any) -> Contract:
    file = f"{service}/{'zz' if repo == 'zz-hidden' else 'main'}.js"
    meta = {"method": "GET", "path": path, **meta}
    return Contract(
        repo, f"http::GET::{path}", "http", role, file, "f", 0.85, service, 3, meta=meta
    )


def _contracts(repo: str) -> list[Contract]:
    # Both repos serve the route, and nothing but the host says which one is called.
    found = [
        _http(repo, "api", "provider", "/orders"),
        _http(repo, "web", "consumer", "/orders", host="api"),
        _http(repo, "web", "consumer", "/items", base_token="API_URL"),
        _http(repo, "api", "provider", "/items"),
    ]
    if repo == "zz-hidden":
        found.append(_http(repo, "zz-secret", "provider", "/zz-only"))
    return found


def _store(root: Path, *repos: str) -> ContractStore:
    for repo, files in (("mono", MONO), ("zz-hidden", HIDDEN)):
        for name, text in files.items():
            (root / repo / name).parent.mkdir(parents=True, exist_ok=True)
            (root / repo / name).write_text(text, encoding="utf-8")
            (root / repo / ".repowise").mkdir(exist_ok=True)
    names = build_service_name_map({r: root / r for r in repos})
    contracts = [c for r in repos for c in _contracts(r)]
    matched = link_contracts(contracts, {}, names)
    return ContractStore(
        contracts=contracts,
        contract_links=matched.links,
        service_links=matched.service_links,
        service_names=names.to_dict(),
        extraction_stats={r: {"files_walked": 7001 + i} for i, r in enumerate(repos)},
        repo_provenance={r: {"head": f"{r}-head"} for r in repos},
    )


def _view(store: ContractStore) -> dict[str, Any]:
    return build_run_view(store, {"mono": SERVICES["mono"]}, {}, ["mono"])


@pytest.mark.parametrize("repos", [("mono", "zz-hidden"), ("zz-hidden", "mono")])
def test_a_member_is_shown_as_if_it_were_alone(tmp_path: Path, repos: tuple[str, str]) -> None:
    alone = _view(_store(tmp_path, "mono"))
    store = _store(tmp_path, *repos)
    before = json.dumps(store.to_dict())
    cut = _view(one_repo_store(store, "mono"))
    assert cut == alone
    assert alone["services_first"]["show"]
    [call] = [e for e in alone["edges"] if e["kind"] == "calls"]
    assert call["count"] == 2
    assert json.dumps(store.to_dict()) == before


@pytest.mark.parametrize("repos", [("mono", "zz-hidden"), ("zz-hidden", "mono")])
def test_nothing_of_the_other_members_is_left(tmp_path: Path, repos: tuple[str, str]) -> None:
    store = _store(tmp_path, *repos)
    assert "zz" in json.dumps(store.to_dict())
    cut = one_repo_store(store, "mono")
    assert "zz" not in json.dumps(cut.to_dict())
    assert "zz" not in json.dumps(_view(cut))
    assert set(cut.extraction_stats) == set(cut.repo_provenance) == {"mono"}


def test_a_call_leads_where_the_workspace_says(tmp_path: Path) -> None:
    """The program that has the setting is found only by the name of a service's folder."""
    repo = tmp_path / "shop"
    repo.mkdir()
    (repo / "compose.yml").write_text(
        "services:\n  cart:\n    image: acme/cart:1\n"
        "    environment: {API_URL: 'https://api.partner.example/v1'}\n",
        encoding="utf-8",
    )
    names = build_service_name_map({"shop": repo})
    services = {"shop": RepoServices(("apps/cart", "apps/pay"))}
    rows = [
        _http("shop", "apps/cart", "consumer", "/v1/x", host="localhost", base_token="API_URL"),
        _http("shop", "apps/pay", "provider", "/v1/x"),
    ]
    rows[0].meta["default_base"] = "/v1"
    links = link_contracts(rows, {}, names, services).links
    store = ContractStore(contracts=rows, contract_links=links, service_names=names.to_dict())
    assert store.contract_links == one_repo_store(store, "shop", services).contract_links == []

    # Also when the member's index cannot be read, and its rows are all that names the folders.
    member._builds.clear()
    save_contract_store(store, tmp_path)
    (repo / ".repowise").mkdir()
    (repo / ".repowise" / "wiki.db").write_text("not a database", encoding="utf-8")
    view = asyncio.run(member_run_view(tmp_path, "shop", repo))
    assert view is not None and not [e for e in view["edges"] if e["kind"] == "calls"]


@pytest.fixture
def builds(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The members built, one entry for each build."""
    member._builds.clear()
    made: list[str] = []
    real = member.one_repo_store

    def spy(store: ContractStore, repo: str, services: Any) -> ContractStore:
        made.append(repo)
        return real(store, repo, services)

    monkeypatch.setattr(member, "one_repo_store", spy)
    return made


def test_a_view_is_built_once_until_a_file_it_reads_changes(
    tmp_path: Path, builds: list[str]
) -> None:
    path = save_contract_store(_store(tmp_path, "mono", "zz-hidden"), tmp_path)
    mono = tmp_path / "mono"

    async def run() -> None:
        first, second = await asyncio.gather(
            *(member_run_view(tmp_path, "mono", mono) for _ in range(2))
        )
        assert first and first is second
        assert "zz" not in json.dumps(first)
        assert builds == ["mono"]
        # The member was indexed again, and its contracts are as they were.
        (mono / ".repowise" / "state.json").write_text("{}", encoding="utf-8")
        await member_run_view(tmp_path, "mono", mono)
        assert len(builds) == 2
        os.utime(path, ns=(1, 1))
        await member_run_view(tmp_path, "mono", mono)
        assert len(builds) == 3

    asyncio.run(run())


def test_a_member_that_cannot_be_read_keeps_its_last_names(tmp_path: Path) -> None:
    member._builds.clear()
    store = _store(tmp_path, "mono", "zz-hidden")
    store.service_names["workloads"] = []  # services nothing deploys go by their package
    save_contract_store(store, tmp_path)
    names = {"mono": {"web": "@shop/storefront"}, "zz-hidden": {"api": "zz-api"}}
    nodes = [
        SystemNode(f"{repo}::{path}", repo, path, name)
        for repo, by_path in names.items()
        for path, name in by_path.items()
    ]
    save_system_graph(SystemGraph(nodes=nodes), tmp_path)
    (tmp_path / "mono" / ".repowise" / "wiki.db").write_text("not a database", encoding="utf-8")
    view = asyncio.run(member_run_view(tmp_path, "mono", tmp_path / "mono"))
    assert view is not None and "zz" not in json.dumps(view)
    # One with no earlier name goes by its folder.
    assert {n["name"] for n in view["nodes"] if n["repo"]} == {"@shop/storefront", "api"}


def test_few_views_are_kept_and_no_failure(
    tmp_path: Path, builds: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(member, "_KEPT", 1)

    async def run() -> None:
        assert await member_run_view(tmp_path, "mono", tmp_path / "mono") is None
        assert not member._builds
        # Nobody waits for this one any more when it fails.
        dropped = asyncio.create_task(member_run_view(tmp_path, "mono", tmp_path / "mono"))
        while not member._builds:
            await asyncio.sleep(0)
        dropped.cancel()
        while member._builds:
            await asyncio.sleep(0.01)
        save_contract_store(_store(tmp_path, "mono", "zz-hidden"), tmp_path)
        assert await member_run_view(tmp_path, "new-member", tmp_path / "new") is None
        for repo in ("mono", "zz-hidden"):
            assert await member_run_view(tmp_path, repo, tmp_path / repo)
        assert [repo for _, repo in member._builds] == ["zz-hidden"]

    asyncio.run(run())


@pytest.mark.parametrize("declared_by", ["web", "zz-billing"])
def test_a_message_type_another_member_declares_is_not_named(
    tmp_path: Path, declared_by: str
) -> None:
    files = {
        "web/Handler.cs": "namespace Web;\npublic class H : IConsumer<OrderPlaced> {}\n",
        f"{declared_by}/My.Contracts/My.Contracts.csproj": "<Project />",
        f"{declared_by}/My.Contracts/OrderPlaced.cs": "namespace Zz.My;\npublic class OrderPlaced {}\n",
        "zz-billing/readme.md": "",
    }
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text, encoding="utf-8")
    repos = {r: tmp_path / r for r in ("web", "zz-billing")}
    types = build_message_type_index(repos)
    rows = MassTransitExtractor().extract(repos["web"], "web", message_types=types)
    assert [c.meta["topic"] for c in rows] == ["Zz.My:OrderPlaced"]
    cut = one_repo_store(ContractStore(contracts=rows), "web")
    assert len(cut.contracts) == (declared_by == "web")
