"""Godot scripts that run or load with no line of the project naming them."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from repowise.core.analysis.dead_code import DeadCodeAnalyzer, DeadCodeKind
from repowise.core.analysis.dead_code.godot_scripts import computed_loads
from repowise.core.ingestion.graph import GraphBuilder
from repowise.core.ingestion.models import FileInfo
from repowise.core.ingestion.parser import ASTParser

#: More than get an edge each from the method they override.
_MANY = 60


def _findings(root: Path, files: dict[str, str]) -> list[Any]:
    builder = GraphBuilder(root)
    source = {path: text.encode() for path, text in files.items()}
    builder.set_source_map(source)
    for path, text in files.items():
        language = {"gd": "gdscript", "py": "python"}.get(path.rpartition(".")[2], "godot_resource")
        info = FileInfo(
            path=path,
            abs_path=str(root / path),
            language=language,
            size_bytes=len(text),
            git_hash="",
            last_modified=datetime.now(),
            is_test=False,
            is_config=False,
            is_api_contract=False,
            is_entry_point=False,
        )
        builder.add_file(ASTParser().parse_file(info, source[path]))
    builder.build()
    builder.add_framework_edges([])
    old = datetime.now(UTC) - timedelta(days=500)
    git = {p: {"commit_count_90d": 0, "last_commit_at": old, "age_days": 900} for p in files}
    return (
        DeadCodeAnalyzer(
            builder.graph(), git, dict(builder._parsed_files), source_map=source, repo_root=root
        )
        .analyze()
        .findings
    )


def _unused(root: Path, files: dict[str, str]) -> set[str]:
    return {f.symbol_name for f in _findings(root, files) if f.symbol_name}


@pytest.mark.parametrize("count", [3, _MANY])
def test_an_override_is_used_when_the_method_it_overrides_is(tmp_path: Path, count: int) -> None:
    base = (
        "class_name Behavior\nextends Node\nfunc _ready():\n\tsetup()\n"
        "func setup(): pass\nfunc _init(): pass\n"
    )
    files = {"behavior.gd": base} | {
        f"kind{i}.gd": (
            f"extends Behavior\nfunc setup(): pass\nfunc _spare{i}(): pass\nfunc extra{i}(): pass\n"
        )
        for i in range(count)
    }
    own = {f"{name}{i}" for i in range(count) for name in ("_spare", "extra")}
    assert _unused(tmp_path, files) & (own | {"setup"}) == own


def test_an_override_two_classes_down_is_used(tmp_path: Path) -> None:
    files = {
        "behavior.gd": "class_name Behavior\nfunc _ready():\n\tsetup()\nfunc setup(): pass\n",
        "middle.gd": "class_name Middle\nextends Behavior\n",
    }
    files |= {f"kind{i}.gd": "extends Middle\nfunc setup(): pass\n" for i in range(_MANY)}
    assert "setup" not in _unused(tmp_path, files)


def test_overrides_of_a_method_nobody_calls_are_reported(tmp_path: Path) -> None:
    files = {"behavior.gd": "class_name Behavior\nfunc setup(): pass\n"}
    files |= {f"kind{i}.gd": "extends Behavior\nfunc setup(): pass\n" for i in range(_MANY)}
    found = {f.file_path for f in _findings(tmp_path, files) if f.symbol_name == "setup"}
    assert found >= files.keys() - {"behavior.gd"}


def test_a_namesake_that_overrides_nothing_is_reported(tmp_path: Path) -> None:
    files = {
        "behavior.gd": "class_name Behavior\nfunc _ready():\n\tsetup()\nfunc setup(): pass\n",
        "other.gd": "class_name Other\nfunc setup(): pass\n",
    }
    files |= {f"kind{i}.gd": "extends Behavior\nfunc setup(): pass\n" for i in range(_MANY)}
    found = [f.file_path for f in _findings(tmp_path, files) if f.symbol_name == "setup"]
    assert found == ["other.gd"]


@pytest.mark.parametrize("base", ["SceneTree", "MainLoop"])
def test_the_engine_starts_a_main_loop(tmp_path: Path, base: str) -> None:
    text = "func _initialize(): pass\nfunc _finalize(): pass\nfunc _spare(): pass\n"
    assert _unused(tmp_path / "loop", {"tool.gd": f"extends {base}\n{text}"}) == {"_spare"}
    named = {"tool.gd": f"class_name Tool\nextends {base}\n{text}"}
    assert _unused(tmp_path / "named", named) - {"Tool"} == {"_spare"}
    # On any other class the names mean nothing.
    assert "_initialize" in _unused(tmp_path / "node", {"tool.gd": f"extends Node\n{text}"})


def test_the_engine_runs_an_editor_script_and_a_static_constructor(tmp_path: Path) -> None:
    text = "func _run(): pass\nstatic func _static_init(): pass\n"
    assert _unused(tmp_path / "a", {"tool.gd": f"extends EditorScript\n{text}"}) == set()
    assert _unused(tmp_path / "b", {"tool.gd": f"extends Node\n{text}"}) == {"_run"}


_MAIN_SCENE = """[gd_scene format=3]
[ext_resource type="PackedScene" path="res://part.tscn" id="1"]
[node name="Root" type="Node"]
[node name="Part" parent="." instance=ExtResource("1")]
[connection signal="hit" from="." to="Part" method="_on_hit"]
"""


@pytest.mark.parametrize("inherited", [False, True])
def test_a_parent_scene_connects_a_handler_of_an_instance(tmp_path: Path, inherited: bool) -> None:
    root = '[gd_scene format=3]\n[ext_resource type="{}" path="res://{}" id="1"]\n'
    part = root.format("Script", "part.gd") + (
        '[node name="Part" type="Node"]\nscript = ExtResource("1")\n'
    )
    files = {
        "main.tscn": _MAIN_SCENE,
        "part.tscn": part,
        "part.gd": "extends Node\nfunc _on_hit(): pass\nfunc _on_miss(): pass\n",
        "twin.gd": "extends Node\nfunc _on_hit(): pass\n",
    }
    if inherited:
        files["base.tscn"] = part
        files["part.tscn"] = (
            root.format("PackedScene", "base.tscn") + '[node name="Part" instance=ExtResource("1")]\n'
        )
    found = {(f.file_path, f.symbol_name) for f in _findings(tmp_path, files) if f.symbol_name}
    assert found == {("part.gd", "_on_miss"), ("twin.gd", "_on_hit")}


def _doubted(root: Path, loader: str) -> dict[str, bool]:
    files = {
        "game/project.godot": '[autoload]\nMain="*res://main.gd"\n',
        "game/main.gd": f"extends Node\nfunc _ready(kind):\n\tvar x = {loader}\n",
        "game/kinds/fire.gd": "extends Node\nfunc burn(): pass\n",
        "other/project.godot": "",
        "other/lost.gd": "extends Node\nfunc burn(): pass\n",
    }
    found = [f for f in _findings(root, files) if f.kind is DeadCodeKind.UNREACHABLE_FILE]
    assert not any(f.safe_to_delete for f in found)
    return {f.file_path: any("dynamic imports" in line for line in f.evidence) for f in found}


def test_a_computed_load_is_a_doubt_about_every_script_of_its_project(tmp_path: Path) -> None:
    computed = _doubted(tmp_path / "a", 'load("res://kinds/%s.gd" % kind)')
    literal = _doubted(tmp_path / "b", 'load("res://none.gd")')
    assert computed["game/kinds/fire.gd"]
    assert not literal["game/kinds/fire.gd"]
    assert not computed["other/lost.gd"]
    assert not literal["other/lost.gd"]


@pytest.mark.parametrize(
    ("line", "computed"),
    [
        ("load(path)", True),
        ('load("res://a/" + name)', True),
        ('ResourceLoader.load("res://%s.gd" % name)', True),
        ("ResourceLoader.load_threaded_request(path)", True),
        ('load("res://a.gd")', False),
        ("load( 'res://a.gd' )", False),
        ('ResourceLoader.load("res://a.gd", "Script")', False),
        ("config.load(path)", False),
        ("func load(path):", False),
        ('preload("res://a.gd")', False),
        ("# use load() here", False),
    ],
)
def test_which_loads_are_computed(line: str, computed: bool) -> None:
    loaders, folders = computed_loads(["a/x.gd", "b/y.gd"], {"a/x.gd": f"\t{line}\n".encode()})
    assert loaders == ({"a/x.gd"} if computed else set())
    assert folders == ({"a", "b"} if computed else set())
