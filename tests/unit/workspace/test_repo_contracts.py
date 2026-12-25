"""Single-repo contracts: ``.repowise/contracts.json`` behind ``contracts.in_repo``."""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import subprocess
import time
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import pytest
from sqlalchemy.exc import OperationalError

from repowise.core.ingestion import FileTraverser
from repowise.core.ingestion import traverser as traverser_module
from repowise.core.workspace import repo_contracts
from repowise.core.workspace.config import ContractConfig
from repowise.core.workspace.extractors import HttpExtractor, base
from repowise.core.workspace.repo_contracts import (
    WalkedTree,
    repo_contracts_path,
    run_repo_contract_extraction,
)
from tests.unit.workspace._repo_index import store_units

_ROUTE = """from fastapi import FastAPI

app = FastAPI()


@app.get("/users/{user_id}")
def get_user(user_id: int):
    return {"id": user_id}
"""

_CALL = """export async function loadUser(id: string) {
  const res = await fetch(`/users/${id}`);
  return res.json();
}
"""


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@e.x", *args],
        cwd=repo,
        check=True,
        capture_output=True,
    )


def _commit(repo: Path, message: str = "c") -> None:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", message)


@pytest.fixture
def mono(tmp_path: Path) -> Path:
    """One repo, two services: a FastAPI api and a web client that calls it."""
    repo = tmp_path / "mono"
    (repo / "services" / "api").mkdir(parents=True)
    (repo / "web" / "src").mkdir(parents=True)
    (repo / "services" / "api" / "pyproject.toml").write_text('[project]\nname = "api"\n')
    (repo / "services" / "api" / "app.py").write_text(_ROUTE)
    (repo / "web" / "package.json").write_text('{"name": "web"}\n')
    (repo / "web" / "src" / "api.ts").write_text(_CALL)
    (repo / "README.md").write_text("# mono\n")
    _git(repo, "init", "-q")
    _commit(repo, "init")
    asyncio.run(store_units(repo))
    return repo


def _run(repo: Path) -> repo_contracts.RepoContractsResult:
    return asyncio.run(run_repo_contract_extraction(repo))


def _store(repo: Path) -> dict:
    return json.loads(repo_contracts_path(repo).read_text(encoding="utf-8"))


def _services(repo: Path) -> dict[str, str | None]:
    return {c["file_path"]: c.get("service") for c in _store(repo)["contracts"]}


def _head(repo: Path) -> str:
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True, check=True
    ).stdout.strip()


def test_a_caller_links_to_the_route_another_service_serves(mono: Path) -> None:
    result = _run(mono)

    assert result.extracted
    store = _store(mono)
    assert {(c["role"], c["file_path"], c["service"]) for c in store["contracts"]} == {
        ("provider", "services/api/app.py", "services/api"),
        ("consumer", "web/src/api.ts", "web"),
    }
    [link] = store["contract_links"]
    assert (link["consumer_file"], link["provider_file"]) == (
        "web/src/api.ts",
        "services/api/app.py",
    )
    assert store["repo_provenance"]["mono"]["head"] == _head(mono)


def test_a_second_run_with_nothing_changed_reuses_the_file_untouched(mono: Path) -> None:
    _run(mono)
    path = repo_contracts_path(mono)
    before = (path.read_bytes(), path.stat().st_mtime_ns)

    result = _run(mono)

    assert not result.extracted
    assert (result.contracts, result.links) == (2, 1)
    assert (path.read_bytes(), path.stat().st_mtime_ns) == before


def test_dialect_config_change_invalidates_single_repo(mono: Path) -> None:
    assert _run(mono).contracts > 0
    assert not _run(mono).extracted
    (mono / ".repowise" / "config.yaml").write_text("sql_dialect: tsql\n")
    assert _run(mono).extracted


def test_a_commit_that_touches_no_contract_file_reuses_and_restamps_head(
    mono: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _run(mono)
    rows = _store(mono)["contracts"]
    (mono / "README.md").write_text("# mono, again\n")
    _commit(mono, "docs")

    async def _no_extract(*_a, **_k):
        raise AssertionError("re-extracted for a README commit")

    monkeypatch.setattr(repo_contracts, "_extract", _no_extract)
    result = _run(mono)

    assert not result.extracted
    store = _store(mono)
    assert store["contracts"] == rows
    assert store["repo_provenance"]["mono"]["head"] == _head(mono)


def test_a_commit_that_touches_a_source_file_re_extracts(mono: Path) -> None:
    _run(mono)
    (mono / "services" / "api" / "app.py").write_text(
        _ROUTE + '\n\n@app.post("/orders")\ndef create_order():\n    return {}\n'
    )
    _commit(mono, "orders")

    result = _run(mono)

    assert result.extracted
    ids = {c["contract_id"] for c in _store(mono)["contracts"]}
    assert any("/orders" in i for i in ids)


def test_an_uncommitted_edit_is_read_then_reused_then_reverted(mono: Path) -> None:
    _run(mono)
    app = mono / "services" / "api" / "app.py"
    app.write_text(
        _ROUTE + '\n\n@app.delete("/users/{user_id}")\ndef drop(user_id: int):\n    pass\n'
    )

    assert _run(mono).extracted
    assert any(c["contract_id"].startswith("http::DELETE") for c in _store(mono)["contracts"])
    assert not _run(mono).extracted  # same dirty bytes

    app.write_text(_ROUTE)  # back to the commit
    assert _run(mono).extracted
    assert not any(c["contract_id"].startswith("http::DELETE") for c in _store(mono)["contracts"])


def test_an_uncommitted_edit_to_a_non_contract_file_reuses(mono: Path) -> None:
    _run(mono)
    (mono / "README.md").write_text("# work in progress\n")
    (mono / "notes.txt").write_text("untracked\n")

    assert not _run(mono).extracted


def test_a_manifest_that_adds_a_service_moves_its_rows(mono: Path) -> None:
    """No source file changed: the units alone say the rows are placed wrong."""
    _run(mono)
    (mono / "web" / "src" / "package.json").write_text('{"name": "api-client"}\n')
    _commit(mono, "split the client out")
    asyncio.run(store_units(mono))

    assert _run(mono).extracted
    assert _services(mono) == {"services/api/app.py": "services/api", "web/src/api.ts": "web/src"}


def test_a_manifest_that_removes_a_service_moves_its_rows(mono: Path) -> None:
    _run(mono)
    (mono / "services" / "api" / "pyproject.toml").unlink()
    (mono / "web" / "package.json").unlink()
    _commit(mono, "one program")
    asyncio.run(store_units(mono))

    assert _run(mono).extracted
    assert set(_services(mono).values()) == {None}
    assert not _store(mono)["contract_links"]
    assert not _run(mono).extracted


def test_a_manifest_edit_that_leaves_the_services_alone_reuses(mono: Path) -> None:
    _run(mono)
    (mono / "services" / "api" / "pyproject.toml").write_text('[project]\nname = "users-api"\n')
    _commit(mono, "rename")
    asyncio.run(store_units(mono))

    assert not _run(mono).extracted


def test_an_index_from_before_units_were_stored_keeps_its_services(mono: Path) -> None:
    _run(mono)
    before = _services(mono)
    with closing(sqlite3.connect(mono / ".repowise" / "wiki.db")) as conn:
        for table in ("build_unit_files", "build_unit_deps", "build_units"):
            conn.execute(f"DROP TABLE {table}")
        conn.execute("UPDATE repositories SET graph_edges_parser_fingerprint = 'older'")
        conn.commit()

    (mono / "services" / "api" / "app.py").write_text(_ROUTE + "\n# note\n")
    _commit(mono, "note")
    assert _run(mono).extracted
    assert _services(mono) == before

    asyncio.run(store_units(mono))  # what the next update does
    assert _run(mono).extracted
    assert set(_services(mono).values()) == {"services/api", "web"}


def test_an_unreadable_index_keeps_the_services_it_had(
    mono: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _run(mono)
    before = _services(mono)

    async def _locked(*_a, **_k):
        raise OperationalError("select", {}, Exception("database is locked"))

    with monkeypatch.context() as locked:
        locked.setattr("repowise.core.build_units.services.load_repo_services", _locked)
        assert not _run(mono).extracted
        (mono / "services" / "api" / "app.py").write_text(_ROUTE + "\n# note\n")
        _commit(mono, "note")
        assert _run(mono).extracted
        assert _services(mono) == before
    assert _run(mono).extracted  # its services were not known, so they are read again
    assert _services(mono) == before


def test_outside_git_every_run_extracts(tmp_path: Path) -> None:
    repo = tmp_path / "plain"
    (repo / "api").mkdir(parents=True)
    (repo / "api" / "app.py").write_text(_ROUTE)

    assert _run(repo).extracted
    assert _run(repo).extracted


def test_an_edit_to_an_ignored_service_name_file_re_extracts(mono: Path) -> None:
    (mono / ".gitignore").write_text(".env\n")
    _commit(mono, "ignore env")
    (mono / ".env").write_text("API_URL=http://api:8000\n")
    _run(mono)
    assert not _run(mono).extracted

    (mono / ".env").write_text("API_URL=http://users:8000\n")

    assert _run(mono).extracted


def test_rows_read_before_the_index_existed_are_read_again(
    mono: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(repo_contracts, "_has_index", lambda _p: False)
    _run(mono)
    assert not _run(mono).extracted
    monkeypatch.setattr(repo_contracts, "_has_index", lambda _p: True)

    assert _run(mono).extracted


def test_a_damaged_file_is_re_extracted_quietly(
    mono: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _run(mono)
    repo_contracts_path(mono).write_text("{bad", encoding="utf-8")

    with caplog.at_level("WARNING"):
        assert _run(mono).extracted
    assert not [r for r in caplog.records if r.levelname in ("WARNING", "ERROR")]
    assert _store(mono)["contracts"]


def test_the_repos_exclude_patterns_keep_a_folder_out(mono: Path) -> None:
    _run(mono)
    config = mono / ".repowise" / "config.yaml"
    config.write_text("exclude_patterns:\n  - services/\n")

    assert _run(mono).extracted  # the patterns key reuse
    files = {c["file_path"] for c in _store(mono)["contracts"]}
    assert files == {"web/src/api.ts"}
    assert not _store(mono)["contract_links"]


def test_a_wiki_db_without_a_repository_row_reads_without_it(
    mono: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from repowise.core.workspace import repo_index

    async def _no_row(*_a, **_k):
        raise LookupError("No repository row")

    monkeypatch.setattr(repo_index, "open_repo_index", _no_row)
    monkeypatch.setattr(repo_contracts, "_has_index", lambda _p: True)

    assert _run(mono).extracted
    assert _store(mono)["contract_links"]
    assert not _run(mono).extracted  # not re-read every run


_YARP = {
    "ReverseProxy": {
        "Routes": {"api": {"ClusterId": "api", "Match": {"Path": "/users/{**rest}"}}},
        "Clusters": {"api": {"Destinations": {"one": {"Address": "http://web"}}}},
    }
}


def test_an_edited_gateway_settings_file_reads_like_a_first_run(mono: Path) -> None:
    gateway = mono / "gateway"
    gateway.mkdir()
    (gateway / "package.json").write_text('{"name": "gateway"}\n')
    settings = gateway / "appsettings.json"
    settings.write_text(json.dumps(_YARP))
    _commit(mono, "gateway")
    asyncio.run(store_units(mono))

    def edges() -> list[tuple[str, str]]:
        links = _store(mono)["service_links"]
        return [(lk["consumer_service"], lk["provider_service"]) for lk in links]

    first = _run(mono)
    assert edges() == [("gateway", "web")]
    # The call in `web` and the gateway's edge are both inside the repo.
    assert (first.links, first.service_links) == (2, 0)

    settings.write_text(json.dumps(_YARP).replace("http://web", "http://api"))
    assert _run(mono).extracted
    updated = _store(mono)
    assert edges() == [("gateway", "services/api")]
    again = _run(mono)
    assert (again.extracted, again.links, again.service_links) == (False, 2, 0)

    repo_contracts_path(mono).unlink()
    _run(mono)
    full = _store(mono)
    keys = ("contracts", "contract_links", "service_links", "service_names")
    assert {k: updated[k] for k in keys} == {k: full[k] for k in keys}


def test_service_names_another_version_read_are_read_again(mono: Path) -> None:
    gateway = mono / "gateway"
    gateway.mkdir()
    (gateway / "package.json").write_text('{"name": "gateway"}\n')
    (gateway / "appsettings.json").write_text(json.dumps(_YARP))
    _commit(mono, "gateway")
    asyncio.run(store_units(mono))
    _run(mono)
    # As a version that placed no target in its own repo stored it: same HEAD, same rows.
    stored = _store(mono)
    fresh = stored["service_links"]
    stored["service_links"] = []
    stored["service_names"]["routes"] = []
    stored["service_names"]["fingerprint"] = "another"
    repo_contracts_path(mono).write_text(json.dumps(stored))

    assert _run(mono).extracted
    assert fresh and _store(mono)["service_links"] == fresh
    assert not _run(mono).extracted


def test_a_renamed_package_moves_the_gateways_target(mono: Path) -> None:
    gateway, api = mono / "gateway", mono / "services" / "api"
    gateway.mkdir()
    (gateway / "package.json").write_text('{"name": "gateway"}\n')
    (gateway / "appsettings.json").write_text(
        json.dumps(_YARP).replace("http://web", "http://catalog")
    )
    (api / "go.mod").write_text("module example.com/api\n")
    (api / "main.go").write_text("package main\n")
    (api / "pyproject.toml").write_text('[project]\nname = "catalog"\n')
    _commit(mono, "gateway")
    asyncio.run(store_units(mono))
    _run(mono)
    before = _store(mono)["service_links"]

    (api / "pyproject.toml").write_text('[project]\nname = "billing"\n')
    _commit(mono, "rename")
    asyncio.run(store_units(mono))
    _run(mono)
    assert before and _store(mono)["service_links"] == []


def test_a_gateway_first_named_by_a_rename_reads_like_a_first_run(mono: Path) -> None:
    door = mono / "front-door"
    door.mkdir()
    (door / "pyproject.toml").write_text('[project]\nname = "door"\n')
    config = mono / "config"
    config.mkdir()
    (config / "gateway.yml").write_text(
        "spring:\n  cloud:\n    gateway:\n      routes:\n"
        "        - id: web\n          uri: lb://web\n"
        "          predicates:\n            - Path=/api/**\n"
    )
    _commit(mono, "gateway")
    asyncio.run(store_units(mono))
    _run(mono)
    assert _store(mono)["service_links"] == []

    (door / "pyproject.toml").write_text('[project]\nname = "gateway"\n')
    _commit(mono, "rename")
    asyncio.run(store_units(mono))
    _run(mono)
    [link] = _store(mono)["service_links"]
    assert (link["consumer_service"], link["provider_service"]) == ("front-door", "web")
    assert not _run(mono).extracted


def test_a_renamed_crate_moves_its_routes_like_a_first_run(mono: Path) -> None:
    crate = mono / "users" / "Cargo.toml"
    for rel, text in {
        "Cargo.toml": '[workspace]\nmembers = ["app", "users"]\n',
        "app/Cargo.toml": '[package]\nname = "app"\n',
        "app/src/main.rs": 'fn app() -> Router { Router::new().nest("/api", users::router()) }\n',
        "users/Cargo.toml": '[package]\nname = "user-routes"\n',
        "users/src/lib.rs": 'pub fn router() -> Router { Router::new().route("/me", get(me)) }\n',
    }.items():
        (mono / rel).parent.mkdir(parents=True, exist_ok=True)
        (mono / rel).write_text(text)
    _commit(mono, "crates")

    def routes() -> set[str]:
        return {
            c["contract_id"] for c in _store(mono)["contracts"] if c["file_path"].endswith(".rs")
        }

    _run(mono)
    assert routes() == {"http::GET::/me"}
    crate.write_text('[package]\nname = "users"\n')
    _commit(mono, "rename")
    assert _run(mono).extracted
    assert routes() == {"http::GET::/api/me"}
    updated = _store(mono)["contracts"]

    repo_contracts_path(mono).unlink()
    _run(mono)
    assert _store(mono)["contracts"] == updated


def _walked(repo: Path) -> WalkedTree:
    """What an update that starts a while after the last write walks."""
    then = time.time() - 60
    for path in repo.rglob("*"):
        if path.is_file() and ".git" not in path.parts:
            os.utime(path, (then, then))
    traverser = FileTraverser(repo)
    files = {info.path: Path(info.abs_path).read_bytes() for info in traverser.traverse()}
    return WalkedTree(files, traverser.stats.listed)


def _run_walked(
    repo: Path, walked: WalkedTree, monkeypatch: pytest.MonkeyPatch
) -> tuple[dict, bool]:
    """The rows a run handed *walked* stores, and whether it walked for itself after all."""
    walks: list[Path] = []
    real = base.iter_source_files

    def spy(root: Path, *args, **kwargs):
        walks.append(root)
        return real(root, *args, **kwargs)

    repo_contracts_path(repo).unlink(missing_ok=True)
    with monkeypatch.context() as patch:
        patch.setattr(base, "iter_source_files", spy)
        asyncio.run(run_repo_contract_extraction(repo, walked))
    return _rows(repo), bool(walks)


def _rows(repo: Path) -> dict:
    store = _store(repo)
    store.pop("generated_at")
    for stamp in store["repo_provenance"].values():
        stamp.pop("extracted_at")
    return store


def _first_run(repo: Path) -> dict:
    repo_contracts_path(repo).unlink(missing_ok=True)
    _run(repo)
    return _rows(repo)


def test_the_files_an_update_walked_give_the_rows_of_a_walk(
    mono: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = mono / "services" / "api" / "app.py"
    app.write_text(_ROUTE.replace("/users/", "/people/"))
    (mono / "web" / "src" / "more.ts").write_text(_CALL.replace("/users/", "/people/"))
    (mono / "big.py").write_text(_ROUTE + "# pad\n" * 1_500_000)  # over the walk's limit
    _commit(mono)
    walked = _walked(mono)
    assert "big.py" not in walked.files

    rows, own_walk = _run_walked(mono, walked, monkeypatch)

    assert not own_walk
    assert rows == _first_run(mono)
    assert any("people" in c["contract_id"] for c in rows["contracts"])


def test_table_contracts_are_read_with_a_walk(mono: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # They take larger SQL dumps than an index does. A single repo does not read them today.
    monkeypatch.setattr(repo_contracts, "repo_contract_config", ContractConfig)
    table = "CREATE TABLE people (id INT);\n"
    (mono / "dump.sql").write_text(table + "INSERT INTO people VALUES (1);\n" * 30_000)
    _commit(mono)

    rows, own_walk = _run_walked(mono, _walked(mono), monkeypatch)

    assert own_walk
    assert rows == _first_run(mono)
    assert any(c["file_path"] == "dump.sql" for c in rows["contracts"])


def test_a_walked_file_without_bytes_is_read_from_disk(
    mono: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    walked = _walked(mono)
    walked = replace(walked, files={**walked.files, "services/api/app.py": None})

    rows, own_walk = _run_walked(mono, walked, monkeypatch)

    assert not own_walk
    assert rows == _first_run(mono)
    assert any(c["file_path"] == "services/api/app.py" for c in rows["contracts"])


def test_held_files_give_the_rows_of_a_walk_when_an_extractor_raises(
    mono: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The second pass, file by file, reads the held files too."""
    bad = "services/api/bad.py"
    (mono / bad).write_text(_ROUTE.replace("/users/", "/people/"))
    _commit(mono)
    walked = _walked(mono)
    walked = replace(walked, files={**walked.files, "services/api/app.py": None})
    passes: list[int] = []
    real = HttpExtractor.extract

    def extract(self, root, alias, exclude, files, **kwargs):
        passes.append(len(files))
        if any(path == bad for path, _suffix, _text in files):
            raise ValueError(bad)
        return real(self, root, alias, exclude, files, **kwargs)

    monkeypatch.setattr(HttpExtractor, "extract", extract)
    rows, own_walk = _run_walked(mono, walked, monkeypatch)
    held_passes = passes.copy()
    passes.clear()

    assert not own_walk
    assert rows == _first_run(mono)
    assert held_passes == passes
    assert 1 in passes
    assert {c["file_path"] for c in rows["contracts"]} == {
        "services/api/app.py",
        "web/src/api.ts",
    }
    assert rows["contract_links"]


@pytest.mark.parametrize(
    "change", ["edited", "edited_same_size", "reverted", "added", "deleted", "renamed", "committed"]
)
def test_a_tree_that_moved_after_the_walk_is_walked_again(
    mono: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    app = mono / "services" / "api" / "app.py"
    if change == "reverted":
        app.write_text(_ROUTE.replace("/users/", "/dirty/"))
    walked = _walked(mono)
    if change == "edited":
        app.write_text(_ROUTE.replace("/users/", "/members/"))
    elif change == "edited_same_size":
        app.write_text(_ROUTE.replace("/users/", "/actor/"))
    elif change == "reverted":
        app.write_text(_ROUTE)
    elif change == "added":
        app = app.with_name("late.py")
        app.write_text(_ROUTE.replace("/users/", "/late/"))
    elif change == "deleted":
        app.unlink()
    elif change == "renamed":
        app = app.rename(app.with_name("moved.py"))
    else:
        app.write_text(_ROUTE.replace("/users/", "/members/"))
        _commit(mono, "during the update")

    rows, own_walk = _run_walked(mono, walked, monkeypatch)

    assert own_walk
    assert rows == _first_run(mono)
    # Stamped as the tree it was read from, so the next run has nothing to redo.
    assert not _run(mono).extracted


@pytest.mark.parametrize("change", ["written", "emptied", "removed", "removed_untracked"])
def test_an_ignore_file_that_moved_after_the_walk_is_walked_again(
    mono: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    ignore = mono / ".repowiseIgnore"
    if change != "written":
        ignore.write_text("services/\n")
    if change in ("emptied", "removed"):
        _commit(mono, "ignore the services")
    walked = _walked(mono)
    assert ("services/api/app.py" in walked.files) == (change == "written")
    if change.startswith("removed"):
        ignore.unlink()
    else:
        ignore.write_text("services/\n" if change == "written" else "")

    rows, own_walk = _run_walked(mono, walked, monkeypatch)

    assert own_walk
    assert rows == _first_run(mono)
    listed = any(c["file_path"] == "services/api/app.py" for c in rows["contracts"])
    assert listed == (change != "written")


def test_a_deleted_file_restored_after_the_walk_is_walked_again(
    mono: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = mono / "services" / "api" / "app.py"
    app.unlink()
    walked = _walked(mono)
    _git(mono, "checkout", "--", "services/api/app.py")

    rows, own_walk = _run_walked(mono, walked, monkeypatch)

    assert own_walk
    assert rows == _first_run(mono)
    assert any(c["file_path"] == "services/api/app.py" for c in rows["contracts"])


def test_an_older_folder_moved_in_after_the_walk_is_walked_again(
    mono: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    late = tmp_path / "late"
    late.mkdir()
    (late / "app.py").write_text(_ROUTE.replace("/users/", "/late/"))
    walked = _walked(mono)
    late.rename(mono / "services" / "late")  # the file inside keeps its times

    rows, own_walk = _run_walked(mono, walked, monkeypatch)

    assert own_walk
    assert rows == _first_run(mono)
    assert any("late" in c["contract_id"] for c in rows["contracts"])


@pytest.mark.parametrize("when", ["edited", "untracked", "no git"])
def test_uncommitted_work_needs_no_second_walk(
    mono: Path, monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    app = mono / "services" / "api" / "app.py"
    app = app.with_name("extra.py") if when == "untracked" else app
    app.write_text(_ROUTE.replace("/users/", "/people/"))
    if when == "no git":
        (mono / ".git").rename(mono.parent / "git-away")

    rows, own_walk = _run_walked(mono, _walked(mono), monkeypatch)

    assert not own_walk
    assert rows == _first_run(mono)
    assert any("people" in c["contract_id"] for c in rows["contracts"])


@pytest.mark.parametrize("then", ["kept", "deleted"])
def test_a_file_written_right_before_the_walk_is_not_taken_from_it(
    mono: Path, monkeypatch: pytest.MonkeyPatch, then: str
) -> None:
    """A second write in the same time step of the file system leaves the same time."""
    late = mono / "services" / "api" / "late.py"
    _walked(mono)
    late.write_text(_ROUTE.replace("/users/", "/late/"))
    traverser = FileTraverser(mono)
    files = {info.path: Path(info.abs_path).read_bytes() for info in traverser.traverse()}
    assert traverser.stats.listed is None
    if then == "deleted":
        late.unlink()

    walked = WalkedTree(files, traverser.stats.listed)
    rows, own_walk = _run_walked(mono, walked, monkeypatch)

    assert own_walk
    assert rows == _first_run(mono)
    assert any("late" in c["contract_id"] for c in rows["contracts"]) == (then == "kept")


def test_a_file_that_could_not_be_read_during_the_walk_is_read_again(
    mono: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = mono / "services" / "api" / "made.py"
    made.write_text("# Code generated by x. DO NOT EDIT.\n" + _ROUTE)
    _walked(mono)

    def locked(path, *args, **kwargs):
        if Path(path) == made:
            raise PermissionError(path)
        return open(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(traverser_module, "open", locked, raising=False)
        traverser = FileTraverser(mono)
        paths = [info.path for info in traverser.traverse()]
    assert "services/api/made.py" in paths  # its banner was not seen
    files = {path: (mono / path).read_bytes() for path in paths}

    walked = WalkedTree(files, traverser.stats.listed)
    rows, own_walk = _run_walked(mono, walked, monkeypatch)

    assert own_walk
    assert rows == _first_run(mono)


def test_a_file_that_told_nothing_during_the_walk_and_the_check_is_read_again(
    mono: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = mono / "services" / "api" / "app.py"
    _walked(mono)
    real_stat, real_listing = Path.stat, FileTraverser.listing

    def locked(path: Path, **kwargs):
        if path == app:
            raise PermissionError(path)
        return real_stat(path, **kwargs)

    def listing_while_locked(self: FileTraverser) -> int | None:
        with monkeypatch.context() as patch:
            patch.setattr(Path, "stat", locked)
            return real_listing(self)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "stat", locked)
        traverser = FileTraverser(mono)
        files = {i.path: Path(i.abs_path).read_bytes() for i in traverser.traverse()}
    assert files
    assert "services/api/app.py" not in files
    monkeypatch.setattr(FileTraverser, "listing", listing_while_locked)

    rows, own_walk = _run_walked(mono, WalkedTree(files, traverser.stats.listed), monkeypatch)

    assert own_walk
    assert any(c["file_path"] == "services/api/app.py" for c in rows["contracts"])


def test_an_ignore_file_that_came_and_went_during_the_walk_is_noticed(
    mono: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _walked(mono)
    ignore = mono / ".repowiseIgnore"
    ignore.write_text("services/\n")
    traverser = FileTraverser(mono)
    ignore.unlink()
    files = {info.path: Path(info.abs_path).read_bytes() for info in traverser.traverse()}
    assert files
    assert not any(path.startswith("services/") for path in files)

    walked = WalkedTree(files, traverser.stats.listed)
    rows, own_walk = _run_walked(mono, walked, monkeypatch)

    assert own_walk
    assert rows == _first_run(mono)
    assert any(c["file_path"] == "services/api/app.py" for c in rows["contracts"])


@pytest.mark.parametrize("change", ["added", "deleted"])
def test_an_output_folder_that_changes_its_nature_is_walked_again(
    mono: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    """A hand-written script right inside ``dist/`` makes the walk enter it."""
    script = mono / "dist" / "run.sh"
    (mono / "dist" / "src").mkdir(parents=True)
    (mono / "dist" / "src" / "late.py").write_text(_ROUTE.replace("/users/", "/late/"))
    if change == "deleted":
        script.write_text("#!/bin/sh\necho hi\n")
    _git(mono, "add", "-Af")
    _git(mono, "commit", "-qm", "dist")
    walked = _walked(mono)
    if change == "added":
        script.write_text("#!/bin/sh\necho hi\n")
    else:
        script.unlink()

    rows, own_walk = _run_walked(mono, walked, monkeypatch)

    assert own_walk
    assert rows == _first_run(mono)
    assert any("late" in c["contract_id"] for c in rows["contracts"]) == (change == "added")


def test_a_folder_that_became_a_repository_of_its_own_is_walked_again(
    mono: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    walked = _walked(mono)
    _git(mono / "services" / "api", "init", "-q")

    rows, own_walk = _run_walked(mono, walked, monkeypatch)

    assert own_walk
    assert rows == _first_run(mono)
    assert not any(c["file_path"] == "services/api/app.py" for c in rows["contracts"])


@pytest.mark.parametrize("seen", ["another text", "no file"])
def test_a_file_put_back_as_it_was_is_not_taken_from_the_walk(
    mono: Path, monkeypatch: pytest.MonkeyPatch, seen: str
) -> None:
    """The tree is the same before the walk and after it: only the write time tells."""
    app = mono / "services" / "api" / "app.py"
    walked = _walked(mono)
    files = {path: raw for path, raw in walked.files.items() if path != "services/api/app.py"}
    if seen == "another text":
        files["services/api/app.py"] = _ROUTE.replace("/users/", "/other/").encode()
    app.write_bytes(app.read_bytes())

    rows, own_walk = _run_walked(mono, replace(walked, files=files), monkeypatch)

    assert own_walk
    assert rows == _first_run(mono)


def test_an_ignored_file_that_is_no_longer_tracked_is_walked_again(
    mono: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Git tracks it, so the ignore rule does not hold until it is taken off the index."""
    (mono / ".gitignore").write_text("app.py\n")
    _commit(mono)
    walked = _walked(mono)
    assert "services/api/app.py" in walked.files
    _git(mono, "rm", "--cached", "-q", "services/api/app.py")

    rows, own_walk = _run_walked(mono, walked, monkeypatch)

    assert own_walk
    assert rows == _first_run(mono)
    assert not any(c["file_path"] == "services/api/app.py" for c in rows["contracts"])


def test_an_edit_to_repowise_ignore_re_extracts(mono: Path) -> None:
    _run(mono)
    (mono / ".repowiseIgnore").write_text("services/\n")
    assert _run(mono).extracted
    assert not _run(mono).extracted


def test_the_agent_config_repowise_writes_after_the_walk_is_not_a_change(
    mono: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    walked = _walked(mono)
    config = mono / ".mcp.json"
    config.write_text(json.dumps({"mcpServers": {"repowise": {"command": "repowise"}}}))
    rows, own_walk = _run_walked(mono, walked, monkeypatch)
    assert not own_walk
    assert rows == _first_run(mono)

    # With an entry of the user's, it is one of the repository's files.
    config.write_text(json.dumps({"mcpServers": {"repowise": {}, "mine": {}}}))
    rows, own_walk = _run_walked(mono, walked, monkeypatch)
    assert own_walk
    assert rows == _first_run(mono)
