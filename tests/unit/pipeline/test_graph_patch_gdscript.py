"""An update to a Godot project gives the graph a full build gives, also where the edit
changes what another script's calls run."""

from __future__ import annotations

import pytest

from tests.unit._graph_parity import PatchedRepo, parse_in_process

PROJECT = {
    "project.godot": '[autoload]\nMusic="*res://music.tscn"\nBus="*res://bus.gd"\n',
    "music.tscn": (
        '[gd_scene format=3]\n[ext_resource type="Script" path="res://music.gd" id="1"]\n'
        '[node name="Music" type="Node"]\nscript = ExtResource("1")\n'
    ),
    "music.gd": "extends Node\nfunc play(): pass\n",
    "other_music.gd": "extends Node\nfunc play(): pass\n",
    "bus.gd": "extends Node\nfunc send(): pass\n",
    "base.gd": "class_name Base\nextends Node\nfunc save(): pass\n",
    "other.gd": "class_name Other\nextends Node\nfunc save(): pass\n",
    "child.gd": "class_name Child\nextends Base\nfunc own(): pass\n",
    "box.gd": "class_name Box\nvar item: Child\nfunc get_item() -> Child: return item\n",
    "use.gd": (
        "extends Node\nfunc _ready():\n\tvar box := Box.new()\n\tbox.get_item().save()\n"
        "\tbox.item.save()\n\tMusic.play()\n\tBus.send()\n"
    ),
    "tools/pack.py": "def pack():\n    return 1\n\n\ndef run():\n    return pack()\n",
}


@pytest.fixture(scope="module")
def repo(tmp_path_factory: pytest.TempPathFactory):
    with pytest.MonkeyPatch.context() as patch:
        parse_in_process(patch)
        yield PatchedRepo(tmp_path_factory.mktemp("godot"), PROJECT)


def _swap(path: str, old: str, new: str) -> dict[str, str]:
    assert old in PROJECT[path]
    return {**PROJECT, path: PROJECT[path].replace(old, new)}


def _calls_from_use(repo: PatchedRepo) -> set[str]:
    return {
        v
        for (u, v), attrs in repo.full[1].items()
        if u.startswith("use.gd::") and dict(attrs).get("edge_type") == "calls"
    }


@pytest.mark.parametrize(
    ("files", "moves"),
    [
        (_swap("child.gd", "extends Base", "extends Other"), True),
        (_swap("child.gd", "class_name Child", "class_name Renamed"), True),
        (_swap("box.gd", "-> Child", "-> Other"), True),
        (_swap("base.gd", "func save", "func store"), True),
        (_swap("project.godot", "Bus=", "Wire="), True),
        (_swap("project.godot", "res://bus.gd", "res://other_music.gd"), True),
        (_swap("music.tscn", "res://music.gd", "res://other_music.gd"), True),
        ({k: v for k, v in PROJECT.items() if k != "base.gd"}, True),
        (_swap("use.gd", "\tBus.send()\n", ""), True),
        (_swap("tools/pack.py", "return pack()", "return pack() + 1"), False),
    ],
    ids=[
        "base-changed",
        "class-renamed",
        "return-type-changed",
        "function-renamed",
        "autoload-renamed",
        "autoload-moved",
        "scene-script-swapped",
        "script-deleted",
        "body",
        "file-of-another-language",
    ],
)
def test_an_edit_matches_a_full_build(repo: PatchedRepo, files, moves: bool) -> None:
    repo.rewind()
    before = _calls_from_use(repo)
    assert before == {
        "box.gd::Box",
        "base.gd::save",
        "box.gd::get_item",
        "music.gd::play",
        "bus.gd::send",
    }
    _plan, wrong, _moved = repo.update(files)
    assert wrong == []
    assert (_calls_from_use(repo) != before) is moves
    _plan, wrong, _moved = repo.update(PROJECT)
    assert wrong == []
    assert _calls_from_use(repo) == before
