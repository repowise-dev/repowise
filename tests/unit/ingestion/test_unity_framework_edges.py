"""Unity scenes, prefabs and assets link to the scripts they use, by GUID."""

from __future__ import annotations

import shutil
import struct
import subprocess
from pathlib import Path

import networkx as nx
import pytest

from repowise.core.analysis.communities import detect_file_communities
from repowise.core.analysis.dead_code import DeadCodeAnalyzer
from repowise.core.analysis.dead_code.models import DeadCodeKind
from repowise.core.analysis.dead_code.passes.zombie_packages import ZombiePackagePass
from repowise.core.analysis.git_cli import clean_blobs
from repowise.core.ids import UNREAD_USES_ATTR, framework_asset_path, is_external
from repowise.core.ingestion.framework_edges import add_framework_edges, unity
from repowise.core.ingestion.framework_edges.scan_cache import ScanCache
from repowise.core.pipeline.incremental import build_repo_graph
from tests.unit._graph_parity import parse_in_process, write_files

from .test_csharp_framework_edges import _build_parsed_files, _ctx

PLAYER, ENEMY, DEAD = "a" * 32, "0123456789abcdef" * 2, "d" * 32
SCENE = "Assets/Scenes/Main.unity"


def script(name: str) -> str:
    return f"using UnityEngine;\npublic class {name} : MonoBehaviour {{ void Update() {{ }} }}\n"


def meta(guid: str) -> str:
    return f"fileFormatVersion: 2\nguid: {guid}\nMonoImporter:\n  userData:\n"


def asset(*guids: str) -> str:
    uses = "".join(
        f"--- !u!114 &1\nMonoBehaviour:\n  m_Script: {{fileID: 11500000, guid: {g}, type: 3}}\n"
        for g in guids
    )
    return f"%YAML 1.1\n%TAG !u! tag:unity3d.com,2011:\n{uses}"


def binary_asset(*guids: str, version: int = 17) -> bytes:
    """A serialized file: header, a table entry per GUID, then object data."""
    raw = (bytes(int(g[i + 1] + g[i], 16) for i in range(0, 32, 2)) for g in guids)
    tables = b"2019.4\0" + b"".join(b"\0" + r + struct.pack("<i", 3) + b"\0" for r in raw)
    data = b"\x07" * 64
    if version >= 22:
        size = 48 + len(tables) + len(data)
        header = struct.pack(">4I4xIqq8x", 0, 0, version, 0, len(tables), size, 48 + len(tables))
    else:
        size = 20 + len(tables) + len(data)
        header = struct.pack(">4I4x", len(tables), size, version, 20 + len(tables))
    return header + tables + data


PROJECT = {
    "ProjectSettings/ProjectVersion.txt": "m_EditorVersion: 2022.3.1f1\n",
    "Assets/Scripts/Player.cs": script("Player"),
    "Assets/Scripts/Player.cs.meta": meta(PLAYER),
    "Assets/Scripts/Enemy.cs": script("Enemy"),
    "Assets/Scripts/Enemy.cs.meta": meta(ENEMY),
    "Assets/Scripts/Forgotten.cs": script("Forgotten"),
    "Assets/Scripts/Forgotten.cs.meta": meta(DEAD),
    SCENE: asset(PLAYER),
    "Assets/Prefabs/Enemy.prefab": asset(ENEMY),
}


def _graph(root: Path, files: dict[str, str], binary: dict[str, bytes] | None = None):
    write_files(root, files)
    for rel, data in (binary or {}).items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(data)
    parsed = _build_parsed_files(root)
    graph = nx.DiGraph()
    graph.add_nodes_from(parsed)
    add_framework_edges(graph, parsed, _ctx(root, parsed))
    return graph


def _links(graph: nx.DiGraph) -> set[tuple[str, str]]:
    return {(framework_asset_path(u), v) for u, v in graph.edges if framework_asset_path(u)}


def _unknown(graph: nx.DiGraph) -> set[str]:
    return {n for n, d in graph.nodes(data=True) if d.get(UNREAD_USES_ATTR)}


def test_assets_link_to_the_scripts_they_use(tmp_path: Path) -> None:
    graph = _graph(tmp_path, PROJECT)
    assert _links(graph) == {
        (SCENE, "Assets/Scripts/Player.cs"),
        ("Assets/Prefabs/Enemy.prefab", "Assets/Scripts/Enemy.cs"),
    }
    names = graph.edges[f"framework:unity:{SCENE}", "Assets/Scripts/Player.cs"]["imported_names"]
    assert names == ["Player"]
    assert not _unknown(graph)


def test_a_project_in_a_subfolder_and_an_embedded_package(tmp_path: Path) -> None:
    files = {f"game/{path}": text for path, text in PROJECT.items()}
    files["game/Packages/com.acme.ui/Hud.cs"] = script("Hud")
    files["game/Packages/com.acme.ui/Hud.cs.meta"] = meta("e" * 32)
    files["game/Packages/com.acme.ui/Hud.prefab"] = asset("e" * 32)
    links = _links(_graph(tmp_path, files))
    assert (f"game/{SCENE}", "game/Assets/Scripts/Player.cs") in links
    assert ("game/Packages/com.acme.ui/Hud.prefab", "game/Packages/com.acme.ui/Hud.cs") in links


def test_nothing_is_read_outside_a_unity_project(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(unity, "_link_project", lambda *_: pytest.fail("not a Unity project"))
    files = {k: v for k, v in PROJECT.items() if not k.startswith("ProjectSettings")}
    assert not _links(_graph(tmp_path, files))


@pytest.mark.parametrize("version", [15, 17, 22])
def test_a_binary_asset_is_read(tmp_path: Path, version: int) -> None:
    binary = {"Assets/Boss.prefab": binary_asset(DEAD, ENEMY, version=version)}
    links = _links(_graph(tmp_path, PROJECT, binary))
    assert {v for u, v in links if u == "Assets/Boss.prefab"} == {
        "Assets/Scripts/Forgotten.cs",
        "Assets/Scripts/Enemy.cs",
    }


def test_a_use_across_a_block_edge_is_found(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(unity, "_BLOCK_BYTES", 64)
    text = asset(PLAYER, *["f" * 32] * 40, ENEMY)
    links = _links(_graph(tmp_path, {**PROJECT, SCENE: text}))
    assert {v for u, v in links if u == SCENE} == {
        "Assets/Scripts/Player.cs",
        "Assets/Scripts/Enemy.cs",
    }


LFS = "version https://git-lfs.github.com/spec/v1\noid sha256:00\nsize 123\n"


@pytest.mark.parametrize(
    "binary",
    [LFS.encode(), b"\0\1garbage" * 40, binary_asset(DEAD)[:-1]],
    ids=["lfs", "unknown", "cut"],
)
def test_an_unread_asset_leaves_unlinked_scripts_unknown(tmp_path: Path, binary: bytes) -> None:
    files = {**PROJECT, "Assets/Scripts/Plain.cs": "public class Plain { }\n"}
    files["Assets/Scripts/Plain.cs.meta"] = meta("b" * 32)
    graph = _graph(tmp_path, files, {"Assets/Boss.prefab": binary})
    # Not the linked ones, nor a class with no base, which nothing can attach.
    assert _unknown(graph) == {"Assets/Scripts/Forgotten.cs"}


def test_a_script_without_a_meta_file_is_unknown(tmp_path: Path) -> None:
    files = {k: v for k, v in PROJECT.items() if k != "Assets/Scripts/Forgotten.cs.meta"}
    assert _unknown(_graph(tmp_path, files)) == {"Assets/Scripts/Forgotten.cs"}


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_a_folder_named_like_an_asset_is_not_an_unread_one(tmp_path: Path) -> None:
    (tmp_path / "Packages/io.acme.unity").mkdir(parents=True)
    assert not _unknown(_graph(tmp_path, PROJECT))


def test_a_scene_is_no_importer_from_outside_its_package(tmp_path: Path) -> None:
    graph = _graph(tmp_path, {f"game/{path}": text for path, text in PROJECT.items()})
    files = [n for n in graph if n.endswith(".cs")]
    packages = ZombiePackagePass(DeadCodeAnalyzer(graph))
    assert not packages._has_cross_package_importer("game", files)
    assert packages._has_cross_package_importer("tools", files)


def test_an_asset_is_read_again_only_when_its_content_changes(tmp_path: Path, monkeypatch) -> None:
    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    write_files(tmp_path, {**PROJECT, "Assets/Lfs.prefab": LFS})
    git("init", "-q")
    git("add", "-A")
    parsed = _build_parsed_files(tmp_path)
    reads: list[str] = []
    read = unity._script_uses
    monkeypatch.setattr(unity, "_script_uses", lambda p: (reads.append(p.name), read(p))[1])

    def run() -> list[str]:
        reads.clear()
        graph = nx.DiGraph()
        graph.add_nodes_from(parsed)
        ctx = _ctx(tmp_path, parsed)
        ctx.framework_scans = ScanCache(tmp_path / "cache")
        add_framework_edges(graph, parsed, ctx)
        ctx.framework_scans.save()
        return sorted(reads)

    (tmp_path / "cache").mkdir()
    assert run() == ["Enemy.prefab", "Lfs.prefab", "Main.unity"]
    # ``git lfs pull`` keeps the blob id of a pointer, so its result is not kept.
    assert run() == ["Lfs.prefab"]
    (tmp_path / SCENE).write_text(asset(ENEMY), encoding="utf-8")
    assert run() == ["Lfs.prefab", "Main.unity"]


def test_clean_blobs_outside_git_is_empty(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    assert clean_blobs(str(tmp_path), ["Assets/*.unity"]) == {}


def _dead(builder, sources: dict[str, bytes]):
    report = DeadCodeAnalyzer(builder.graph(), {}, source_map=sources).analyze(
        {"min_confidence": 0}
    )
    return {(f.kind, f.file_path): f for f in report.findings}


def test_dead_code_keeps_only_the_script_nothing_uses(tmp_path: Path, monkeypatch) -> None:
    parse_in_process(monkeypatch)
    write_files(tmp_path, PROJECT)
    _, sources, builder, *_ = build_repo_graph(tmp_path, [], collect_sources=True)
    findings = _dead(builder, sources)
    assert {path for _, path in findings} == {"Assets/Scripts/Forgotten.cs"}

    (tmp_path / "Assets/Scripts/Forgotten.cs.meta").unlink()
    _, sources, builder, *_ = build_repo_graph(tmp_path, [], collect_sources=True)
    unknown = _dead(builder, sources)[DeadCodeKind.UNREACHABLE_FILE, "Assets/Scripts/Forgotten.cs"]
    assert unknown.confidence < 0.4
    assert any(".meta" in line for line in unknown.evidence)


def test_an_asset_is_a_dependent_and_never_a_file(tmp_path: Path, monkeypatch) -> None:
    """The node type is safe by default: only readers that ask for assets see one."""
    parse_in_process(monkeypatch)
    write_files(tmp_path, PROJECT)
    parsed, sources, builder, *_ = build_repo_graph(tmp_path, [], collect_sources=True)
    graph = builder.graph()
    node = f"framework:unity:{SCENE}"
    assert list(graph.successors(node)) == ["Assets/Scripts/Player.cs"]
    # Pages, health rows and language stats are made per parsed file; every
    # other reader of paths skips an external id.
    assert not any(framework_asset_path(p.file_info.path) for p in parsed)
    assert is_external(node)

    files = {p for p, d in graph.nodes(data=True) if d.get("node_type", "file") == "file"}
    assert {p for p in files if not is_external(p)} == {p.file_info.path for p in parsed}
    assert node not in files
    assert node not in builder.file_subgraph()
    assert node not in builder.pagerank()
    assert node not in builder.betweenness_centrality()
    assert node not in detect_file_communities(graph)[0]
    assert not any(path == node for _, path in _dead(builder, sources))
