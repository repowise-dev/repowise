"""An update that moves a service leaves the contract rows a fresh init writes."""

from __future__ import annotations

import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from click.testing import CliRunner

from repowise.core.workspace.repo_contracts import repo_contracts_path
from tests.integration.test_update_store_parity import _INIT, _commit, _git, _invoke, _write

_ROUTES = (
    "from fastapi import FastAPI\n\napp = FastAPI()\n\n\n"
    '@app.get("/{0}/{{item_id}}")\ndef get_{0}(item_id: int):\n    return item_id\n'
)
_SEED = {
    "api/pyproject.toml": "[project]\nname = 'api'\n",
    "api/app.py": _ROUTES.format("users"),
    "api/orders/app.py": _ROUTES.format("orders"),
    "web/package.json": json.dumps({"name": "web"}),
    "web/src/users.ts": "export const user = (id) => fetch(`/users/${id}`);\n",
    "web/admin/orders.ts": "export const order = (id) => fetch(`/orders/${id}`);\n",
}


def _rows(repo: Path) -> dict[str, list]:
    store = json.loads(repo_contracts_path(repo).read_text(encoding="utf-8"))
    with closing(sqlite3.connect(repo / ".repowise" / "wiki.db")) as conn:
        routes = conn.execute("SELECT method, path, file_path, service FROM http_routes")
        return {
            "contracts": sorted((c["file_path"], c.get("service")) for c in store["contracts"]),
            "links": sorted(
                (
                    link["contract_id"],
                    link["consumer_file"],
                    link.get("consumer_service"),
                    link["provider_file"],
                    link.get("provider_service"),
                )
                for link in store["contract_links"]
            ),
            "routes": sorted(tuple(row) for row in routes),
        }


def _use(monkeypatch, repo: Path) -> None:
    db = repo / ".repowise" / "wiki.db"
    monkeypatch.setenv("REPOWISE_DB_URL", f"sqlite+aiosqlite:///{db}")


@pytest.mark.parametrize(
    ("write", "remove", "services"),
    [
        (
            {
                "api/orders/pyproject.toml": "[project]\nname = 'orders'\n",
                "web/admin/package.json": json.dumps({"name": "admin"}),
            },
            (),
            {"api", "api/orders", "web", "web/admin"},
        ),
        ({"api/orders/Dockerfile": "FROM python\n"}, ("api/pyproject.toml",), {None, "api/orders", "web"}),
        ({}, ("api/pyproject.toml", "web/package.json"), {None}),
    ],
    ids=["split", "dockerfile", "one-program"],
)
def test_a_changed_manifest_moves_the_rows_with_no_source_change(
    tmp_path: Path, monkeypatch, write: dict[str, str], remove: tuple[str, ...], services: set
) -> None:
    config = {".repowise/config.yaml": "contracts:\n  in_repo: true\n"}
    incremental = tmp_path / "incremental" / "repo"
    incremental.mkdir(parents=True)
    _write(incremental, {**_SEED, ".gitignore": ".repowise/\n"})
    _git(incremental, "init", "-q")
    _commit(incremental, "seed")
    _write(incremental, config)
    runner = CliRunner()
    _use(monkeypatch, incremental)
    _invoke(runner, incremental, *_INIT)
    before = _rows(incremental)
    assert {service for _, service in before["contracts"]} == {"api", "web"}
    assert len(before["links"]) == 2

    _write(incremental, write)
    for rel in remove:
        (incremental / rel).unlink()
    _commit(incremental, "build: move the packages")
    _invoke(runner, incremental, "update", "--index-only", "--no-workspace", "--no-agents")

    control = tmp_path / "control" / "repo"
    shutil.copytree(incremental, control, ignore=shutil.ignore_patterns(".repowise"))
    _write(control, config)
    _use(monkeypatch, control)
    _invoke(runner, control, *_INIT)

    after = _rows(incremental)
    assert after == _rows(control)
    assert {service for _, service in after["contracts"]} == services
    assert {row[-1] for row in after["routes"]} <= services


def test_an_update_fills_in_an_index_from_before_units_were_stored(
    tmp_path: Path, monkeypatch
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _write(repo, {**_SEED, ".gitignore": ".repowise/\n"})
    _git(repo, "init", "-q")
    _commit(repo, "seed")
    _write(repo, {".repowise/config.yaml": "contracts:\n  in_repo: true\n"})
    runner = CliRunner()
    _use(monkeypatch, repo)
    _invoke(runner, repo, *_INIT)
    fresh = _rows(repo)

    with closing(sqlite3.connect(repo / ".repowise" / "wiki.db")) as conn:
        for table in ("build_unit_files", "build_unit_deps", "build_units"):
            conn.execute(f"DELETE FROM {table}")
        # Another version's index: its graph is built again on the next update.
        conn.execute("UPDATE repositories SET graph_edges_parser_fingerprint = 'older'")
        conn.commit()
    _write(repo, {"README.md": "# shop\n"})
    _commit(repo, "docs: name it")
    _invoke(runner, repo, "update", "--index-only", "--no-workspace", "--no-agents")

    assert _rows(repo) == fresh
