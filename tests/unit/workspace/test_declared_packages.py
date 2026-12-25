"""``SystemGraph.declared_packages``: what the packages of one repo declare of each other."""

from __future__ import annotations

import asyncio
import json
from dataclasses import asdict, replace
from pathlib import Path

import pytest

from repowise.core.workspace.architecture_metrics import compute_architecture_metrics
from repowise.core.workspace.blast_radius import cross_repo_blast_radius
from repowise.core.workspace.config import ConformanceRule, RepoEntry, WorkspaceConfig
from repowise.core.workspace.conformance import check_conformance
from repowise.core.workspace.cycles import detect_cycles
from repowise.core.workspace.repo_index import load_libraries_by_repo, load_services_by_repo
from repowise.core.workspace.system_graph import SystemGraph, load_system_graph
from repowise.core.workspace.system_map_view import lean_system_graph
from repowise.core.workspace.update import analysis_config_changed, run_cross_repo_hooks

from ._repo_index import make_repo_index, store_units

_CONFIG = WorkspaceConfig(repos=[RepoEntry(path=n, alias=n) for n in ("shop", "site")])


def _crate(name: str, *deps: str) -> str:
    paths = "".join(f'{d} = {{ path = "../{d}" }}\n' for d in deps)
    return f'[package]\nname = "{name}"\nversion = "1.0.0"\n[dependencies]\n{paths}'


_SHOP = {
    ".git/HEAD": "",
    "Cargo.toml": '[workspace]\nmembers = ["crates/*", "tests/fake", "examples/demo"]\n',
    "crates/api/Cargo.toml": _crate("api", "store"),
    "crates/api/src/main.rs": "fn main() {}\n",
    "crates/store/Cargo.toml": _crate("store", "types"),
    "crates/store/src/lib.rs": "",
    "crates/types/Cargo.toml": _crate("types"),
    "crates/types/src/lib.rs": "",
    "tests/fake/Cargo.toml": _crate("fake").replace(
        "[dependencies]\n", '[dependencies]\nstore = { path = "../../crates/store" }\n'
    ),
    "tests/fake/src/lib.rs": "",
    "examples/demo/Cargo.toml": _crate("demo").replace(
        "[dependencies]\n", '[dependencies]\nstore = { path = "../../crates/store" }\n'
    ),
    "examples/demo/src/main.rs": "fn main() {}\n",
    "server/package.json": '{"name": "server"}',
    "server/app.js": "app.get('/orders', list);\napp.get('/items', list);\n",
}
_SITE = {".git/HEAD": "", "package.json": '{"name": "site"}', "a.js": "fetch('/orders');\n"}


def _write(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")


def _update(root: Path, changed: list[str]) -> SystemGraph:
    for name in changed:
        asyncio.run(store_units(root / name))
    asyncio.run(run_cross_repo_hooks(_CONFIG, root, changed))
    graph = load_system_graph(root)
    assert graph is not None
    return graph


def _workspace(root: Path) -> SystemGraph:
    _write(root / "shop", _SHOP)
    _write(root / "site", _SITE)
    return _update(root, ["shop", "site"])


def _pairs(graph: SystemGraph) -> list[tuple[str, str]]:
    return [(d.source_folder, d.target_folder) for d in graph.declared_packages]


def test_each_direct_dependency_between_shipped_packages_is_a_row(tmp_path: Path) -> None:
    graph = _workspace(tmp_path)
    # Neither the test package nor the example, and no store -> types under api.
    assert _pairs(graph) == [("crates/api", "crates/store"), ("crates/store", "crates/types")]
    assert asdict(graph.declared_packages[0]) == {
        "repo": "shop",
        "source": None,  # nothing links to it, so it has no node
        "source_service": "shop::crates/api",
        "source_package": "api",
        "source_folder": "crates/api",
        "target": None,
        "target_service": "shop::crates/store",
        "target_package": "store",
        "target_folder": "crates/store",
        "manifest": "crates/api/Cargo.toml",
    }


def test_a_row_names_the_node_of_a_package_that_has_one(tmp_path: Path) -> None:
    _write(tmp_path / "shop", {**_SHOP, "crates/api/client.js": "fetch('/orders');\n"})
    _write(tmp_path / "site", _SITE)
    graph = _update(tmp_path, ["shop", "site"])
    assert "shop::crates/api" in {n.id for n in graph.nodes}
    first = graph.declared_packages[0]
    assert (first.source, first.target) == ("shop::crates/api", None)


def test_an_update_gives_the_rows_of_a_full_run(tmp_path: Path) -> None:
    changed = {"crates/api/Cargo.toml": _crate("api", "types")}
    _workspace(tmp_path / "updated")
    _write(tmp_path / "updated" / "shop", changed)
    updated = _update(tmp_path / "updated", ["shop"])

    _write(tmp_path / "full" / "shop", {**_SHOP, **changed})
    _write(tmp_path / "full" / "site", _SITE)
    full = _update(tmp_path / "full", ["shop", "site"])
    assert _pairs(updated) == [("crates/api", "crates/types"), ("crates/store", "crates/types")]
    assert updated.declared_packages == full.declared_packages


@pytest.mark.parametrize("contracts", [True, False])
@pytest.mark.parametrize("index", ["damaged", "deleted"])
def test_a_repo_that_cannot_be_read_keeps_its_rows(
    tmp_path: Path, contracts: bool, index: str
) -> None:
    files = {n: t for n, t in _SHOP.items() if contracts or not n.startswith("server/")}
    _write(tmp_path / "shop", files)
    _write(tmp_path / "site", _SITE)
    before = _update(tmp_path, ["shop", "site"])
    stored = tmp_path / "shop" / ".repowise" / "wiki.db"
    if index == "damaged":
        stored.write_bytes(b"not a database")
    else:
        stored.unlink()
    asyncio.run(run_cross_repo_hooks(_CONFIG, tmp_path, ["site"]))
    after = load_system_graph(tmp_path)
    assert after is not None and before.declared_packages
    assert after.declared_packages == before.declared_packages


def test_a_repo_that_left_or_lost_its_packages_leaves_no_rows(tmp_path: Path) -> None:
    _workspace(tmp_path)
    for name in _SHOP:
        if name.endswith(("Cargo.toml", "package.json")):
            (tmp_path / "shop" / name).unlink()
    assert _update(tmp_path, ["shop"]).declared_packages == []

    _write(tmp_path / "shop", _SHOP)
    assert _update(tmp_path, ["shop"]).declared_packages
    _write(tmp_path / "docs", _SITE)
    asyncio.run(store_units(tmp_path / "docs"))
    without = WorkspaceConfig(repos=[RepoEntry(path=n, alias=n) for n in ("docs", "site")])
    asyncio.run(run_cross_repo_hooks(without, tmp_path, ["docs"]))
    left = load_system_graph(tmp_path)
    assert left is not None and left.declared_packages == []


def test_an_older_graph_reads_as_no_rows_and_the_next_update_fills_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from repowise.core.workspace import system_graph
    from repowise.core.workspace.config import WORKSPACE_DATA_DIR

    with monkeypatch.context() as older:
        older.setattr(system_graph, "SYSTEM_GRAPH_VERSION", 2)  # what 0.65 wrote
        _workspace(tmp_path)
    stored = tmp_path / WORKSPACE_DATA_DIR / system_graph.SYSTEM_GRAPH_FILENAME
    raw = json.loads(stored.read_text(encoding="utf-8"))
    del raw["declared_packages"]
    stored.write_text(json.dumps(raw), encoding="utf-8")
    old = load_system_graph(tmp_path)
    assert old is not None and old.declared_packages == []

    assert analysis_config_changed(_CONFIG, tmp_path)  # so an update runs with no new commit
    assert len(_update(tmp_path, []).declared_packages) == 2


def test_the_rows_change_no_measure_of_the_graph(tmp_path: Path) -> None:
    graph = _workspace(tmp_path)
    ids = [n.id for n in graph.nodes]
    assert "shop::server" in ids and "site" in ids
    # The rows close a loop between the nodes and break a rule, if anything reads them.
    row = graph.declared_packages[0]
    rows = [
        replace(row, source=a, target=b, source_service=a, target_service=b)
        for a in ids
        for b in ids
        if a != b
    ]
    config = WorkspaceConfig(repos=_CONFIG.repos)
    config.conformance.rules.append(ConformanceRule(source="shop", target="site"))

    def measured(declared: list) -> tuple:
        g = replace(graph, declared_packages=declared)
        report = check_conformance(g, config.conformance.rules)
        return (
            compute_architecture_metrics(g),
            detect_cycles(g),
            report,
            [cross_repo_blast_radius(g, [i]) for i in ids],
            g.adjacency(behavioral=True),
        )

    assert measured(rows) == measured([])


def test_the_map_view_has_the_rows(tmp_path: Path) -> None:
    raw = _workspace(tmp_path).to_dict()
    assert lean_system_graph(raw)["declared_packages"] == raw["declared_packages"]


def test_an_npm_row_follows_the_rule_of_what_a_package_ships(tmp_path: Path) -> None:
    site = {
        "package.json": '{"name": "root", "workspaces": ["web", "ui", "lint"]}',
        "web/package.json": '{"name": "web", "devDependencies": {"lint": "*", "ui": "*"}}',
        "web/app.ts": "",
        "ui/package.json": '{"name": "ui"}',
        "ui/index.ts": "",
        "lint/package.json": '{"name": "lint"}',
        "lint/index.ts": "",
    }
    _write(tmp_path, {**{f"site/{k}": v for k, v in site.items()}, "site/.git/HEAD": ""})
    _write(tmp_path / "shop", _SHOP)

    async def index() -> None:
        repo = tmp_path / "site"
        edges = [("web/app.ts", "ui/index.ts", "imports")]
        await (await make_repo_index(repo, {}, graph_edges=edges)).close()

    asyncio.run(index())
    graph = _update(tmp_path, ["shop", "site"])
    assert [
        (d.source_folder, d.target_folder) for d in graph.declared_packages if d.repo == "site"
    ] == [("web", "ui")]
    repos = {n: tmp_path / n for n in ("shop", "site")}

    async def ships() -> dict[str, dict[str, tuple[str, ...]]]:
        return await load_libraries_by_repo(repos, await load_services_by_repo(repos))

    assert asyncio.run(ships()) == {
        "shop": {
            "crates/api": ("crates/store", "crates/types"),
            "crates/store": ("crates/types",),
        },
        "site": {"web": ("ui",)},
    }


def test_a_dependency_another_manifest_declares_too_needs_no_import(tmp_path: Path) -> None:
    pyproject = '[project]\nname = "{}"\nversion = "1"\ndependencies = [{}]\n'
    files = {
        ".git/HEAD": "",
        "package.json": '{"name": "root", "workspaces": ["web", "ui"]}',
        "pyproject.toml": '[tool.uv.workspace]\nmembers = ["web", "ui"]\n',
        "web/package.json": '{"name": "web", "dependencies": {"ui": "*"}}',
        "web/pyproject.toml": pyproject.format("web", '"ui"')
        + "[tool.uv.sources]\nui = { workspace = true }\n",
        "web/build.py": "",
        "ui/package.json": '{"name": "ui"}',
        "ui/pyproject.toml": pyproject.format("ui", ""),
        "ui/build.py": "",
    }
    _write(tmp_path / "site", files)
    _write(tmp_path / "shop", _SHOP)
    graph = _update(tmp_path, ["shop", "site"])
    rows = [(d.source_folder, d.target_folder, d.manifest) for d in graph.declared_packages]
    assert rows[-1] == ("web", "ui", "web/pyproject.toml")
