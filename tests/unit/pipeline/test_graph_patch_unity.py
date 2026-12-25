"""An update that touches only Unity assets gives the graph a full build gives."""

from __future__ import annotations

import pytest

from repowise.core.ids import framework_asset_path
from tests.unit._graph_parity import PatchedRepo, parse_in_process
from tests.unit.ingestion.test_unity_framework_edges import (
    DEAD,
    ENEMY,
    LFS,
    PLAYER,
    PROJECT,
    SCENE,
    asset,
    meta,
    script,
)

PREFAB = "Assets/Prefabs/Enemy.prefab"
PLAYER_CS, ENEMY_CS = "Assets/Scripts/Player.cs", "Assets/Scripts/Enemy.cs"


@pytest.fixture(scope="module")
def repo(tmp_path_factory: pytest.TempPathFactory):
    with pytest.MonkeyPatch.context() as patch:
        parse_in_process(patch)
        yield PatchedRepo(tmp_path_factory.mktemp("unity"), PROJECT)


def _links(repo: PatchedRepo) -> set[tuple[str, str]]:
    return {(framework_asset_path(u), v) for u, v in repo.full[1] if framework_asset_path(u)}


def _without(*paths: str) -> dict[str, str]:
    return {k: v for k, v in PROJECT.items() if k not in paths}


@pytest.mark.parametrize(
    ("files", "gained", "lost"),
    [
        ({**PROJECT, SCENE: asset()}, set(), {(SCENE, PLAYER_CS)}),
        ({**PROJECT, SCENE: asset(ENEMY)}, {(SCENE, ENEMY_CS)}, {(SCENE, PLAYER_CS)}),
        (
            {**PROJECT, "Assets/Scenes/Two.unity": asset(PLAYER)},
            {("Assets/Scenes/Two.unity", PLAYER_CS)},
            set(),
        ),
        (_without(PREFAB), set(), {(PREFAB, ENEMY_CS)}),
        (
            {**_without(PREFAB), "Assets/Prefabs/Boss.prefab": PROJECT[PREFAB]},
            {("Assets/Prefabs/Boss.prefab", ENEMY_CS)},
            {(PREFAB, ENEMY_CS)},
        ),
        ({**PROJECT, f"{PLAYER_CS}.meta": meta("c" * 32)}, set(), {(SCENE, PLAYER_CS)}),
        (
            {**PROJECT, f"{PLAYER_CS}.meta": meta(ENEMY), f"{ENEMY_CS}.meta": meta(PLAYER)},
            {(SCENE, ENEMY_CS), (PREFAB, PLAYER_CS)},
            {(SCENE, PLAYER_CS), (PREFAB, ENEMY_CS)},
        ),
        (_without(f"{PLAYER_CS}.meta"), set(), {(SCENE, PLAYER_CS)}),
        ({**PROJECT, PREFAB: LFS}, set(), {(PREFAB, ENEMY_CS)}),
        (
            {
                **PROJECT,
                SCENE: asset(PLAYER, DEAD),
                PLAYER_CS: script("Player").replace("Update() { }", "Update() { int x = 1; }"),
            },
            {(SCENE, "Assets/Scripts/Forgotten.cs")},
            set(),
        ),
        (
            {
                **_without(PLAYER_CS, f"{PLAYER_CS}.meta"),
                "Assets/Player.cs": script("Player"),
                "Assets/Player.cs.meta": meta(PLAYER),
            },
            {(SCENE, "Assets/Player.cs")},
            {(SCENE, PLAYER_CS)},
        ),
    ],
    ids=[
        "scene-drops-script",
        "scene-swaps-script",
        "scene-added",
        "prefab-deleted",
        "prefab-moved",
        "guid-changed",
        "guids-swapped",
        "meta-deleted",
        "asset-now-unread",
        "scene-and-script-body",
        "script-moved",
    ],
)
def test_an_asset_edit_matches_a_full_build(repo, files, gained, lost) -> None:
    repo.rewind()
    before = _links(repo)
    _plan, wrong, _moved = repo.update(files)
    assert wrong == []
    assert _links(repo) - before == gained
    assert before - _links(repo) == lost
    # And back, from the updated graph.
    _plan, wrong, _moved = repo.update(PROJECT)
    assert wrong == []
    assert _links(repo) == before
