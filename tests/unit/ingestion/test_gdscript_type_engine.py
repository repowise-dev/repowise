"""GDScript calls answered from types. A case marks the calls and handed-over functions
it asks about as ``«n»name`` and says which definitions each one runs."""

from __future__ import annotations

import random
import re
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from repowise.core.analysis.dead_code import DeadCodeAnalyzer
from repowise.core.ingestion.call_resolver import CallResolver
from repowise.core.ingestion.graph import GraphBuilder
from repowise.core.ingestion.models import FileInfo
from repowise.core.ingestion.parser import ASTParser

_MARK = re.compile("«(\\w+)»")

_PROJECT = """[autoload]
Events="*res://events.gd"
Music="*res://music.tscn"
"""

_FILES = {
    "project.godot": _PROJECT,
    "events.gd": "extends Node\nsignal hit\nfunc shake(): pass\n",
    "music.tscn": (
        '[gd_scene format=3]\n[ext_resource type="Script" path="res://music.gd" id="1"]\n'
        '[node name="Music" type="Node"]\nscript = ExtResource("1")\n'
        '[node name="Child" type="Node" parent="."]\n'
    ),
    "loud_music.tscn": (
        '[gd_scene format=3]\n[ext_resource type="PackedScene" path="res://music.tscn" id="1"]\n'
        '[node name="Music" instance=ExtResource("1")]\n'
    ),
    "music.gd": "extends Node\nfunc play(): pass\n",
    "item.gd": (
        "class_name Item\nextends Resource\nvar owner_actor: Actor\n"
        "func use(): pass\nfunc again() -> Item: return self\nstatic func make() -> Item: return null\n"
        "class Slot:\n\tfunc open(): pass\n"
    ),
    "potion.gd": "extends Item\nclass_name Potion\nfunc _init(): pass\nfunc use(): pass\nfunc drink(): pass\n",
    "actor.gd": (
        "class_name Actor extends Node2D\nvar bag: Array[Item]\nvar worn: Dictionary[String, Item]\n"
        "func step(): pass\nfunc fall(): pass\n"
    ),
    "plain.gd": "func run(): pass\n",
}


def _build(root: Path, files: dict[str, str]) -> GraphBuilder:
    builder = GraphBuilder(root)
    for path, text in files.items():
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        plain = _MARK.sub("", text).encode()
        target.write_bytes(plain)
        info = FileInfo(
            path=path,
            abs_path=str(target),
            language="gdscript" if path.endswith(".gd") else "godot_resource",
            size_bytes=len(plain),
            git_hash="",
            last_modified=datetime.now(),
            is_test=False,
            is_config=False,
            is_api_contract=False,
            is_entry_point=False,
        )
        builder.add_file(ASTParser().parse_file(info, plain))
    builder.build()
    builder.add_framework_edges([])
    return builder


def _ask(root: Path, files: dict[str, str]) -> dict[str, str]:
    """What each mark runs, as ``file:Class.method``; ``?`` where nobody can say."""
    parsed = _build(root, files)._parsed_files
    engine = CallResolver(parsed, {path: set() for path in parsed})._engine_for
    found: dict[str, str] = {}
    for path, text in files.items():
        for mark in _MARK.finditer(text):
            at = len(_MARK.sub("", text[: mark.start()]).encode())
            answer = engine(path).answers(path)[at]
            names = (s.replace(".gd::", ":").replace("::", ".") for s in answer.symbols)
            found[mark[1]] = " ".join(sorted(names)) or ("?" if answer.unknown else "outside")
    return found


@pytest.fixture
def ask(tmp_path: Path):
    return lambda text, **more: _ask(tmp_path, {**_FILES, "m.gd": text, **more})


def _edges(builder: GraphBuilder, *types: str) -> set[tuple[str, str, str]]:
    edges = builder.graph().edges(data=True)
    return {(u, v, d["edge_type"]) for u, v, d in edges if d["edge_type"] in types}


def _findings(root: Path, builder: GraphBuilder) -> list[Any]:
    return (
        DeadCodeAnalyzer(builder.graph(), {}, dict(builder._parsed_files), repo_root=root)
        .analyze()
        .findings
    )


def _dead(root: Path, builder: GraphBuilder) -> set[str]:
    return {f.symbol_name or f.file_path for f in _findings(root, builder)}


def test_names(ask) -> None:
    assert ask(
        """extends Actor
const Plain = preload("res://plain.gd")
class Inner extends Item.Slot:
	func go():
		«a»open()
		«b»step()
func m():
	«c»step()
	self.«d»fall()
	«e»m()
	«f»queue_free()
	Item.«g»make()
	Item.make().«h»use()
	Item.«i»new()
	Potion.«j»new()
	Events.«k»shake()
	Music.«l»play()
	Plain.new().«m»run()
	Inner.new().«n»go()
	Nothing.«o»shake()
"""
    ) == {
        "a": "item:Slot.open",
        "b": "outside",
        "c": "actor:step",
        "d": "actor:fall",
        "e": "m:m",
        "f": "outside",
        "g": "item:make",
        "h": "item:use",
        "i": "item:Item",
        "j": "potion:_init",
        "k": "events:shake",
        "l": "music:play",
        "m": "plain:run",
        "n": "m:Inner.go",
        "o": "?",
    }


def test_super(ask) -> None:
    assert ask(
        """extends "res://potion.gd"
func use():
	«a»super()
	super.«b»again()
	.«c»drink()
func _ready():
	«d»super()
"""
    ) == {"a": "potion:use", "b": "item:again", "c": "potion:drink", "d": "outside"}


def test_values(ask) -> None:
    assert ask(
        """extends Node
const Scene := preload("res://loud_music.tscn")
var typed: Item
var inferred := Potion.new()
var untyped = null
var written = null
@onready var cast := $Path as Actor
@export var given = Potion.new()
func start():
	untyped = Item.new()
func m(p: Item, q, r := Potion.new()):
	typed.«a»use()
	inferred.«b»use()
	untyped.«c»use()
	written.«d»use()
	cast.«e»step()
	given.«f»use()
	p.«g»use()
	q.«h»use()
	r.«i»use()
	p.owner_actor.«j»step()
	p.again().«k»use()
	Scene.instantiate().«l»play()
	$Path.«m»step()
	var local: Item = Potion.new()
	local.«n»use()
	local = p
	local.«o»use()
	(q as Item).«p»use()
	(await p.again()).«q»use()
""",
        **{"other.gd": "func f(x):\n\tx.written = 1\n"},
    ) == {
        "a": "item:use",
        "b": "potion:use",
        "c": "item:use",
        "d": "?",
        "e": "actor:step",
        "f": "?",
        "g": "item:use",
        "h": "?",
        "i": "potion:use",
        "j": "actor:step",
        "k": "item:use",
        "l": "music:play",
        "m": "?",
        "n": "potion:use",
        "o": "item:use",
        "p": "item:use",
        "q": "item:use",
    }


def test_collections(ask) -> None:
    assert ask(
        """extends Node
func m(a: Actor, list: Array):
	for item in a.bag:
		item.«a»use()
	for name in a.worn:
		a.worn[name].«b»use()
	a.bag[0].«c»use()
	a.bag.front().«d»use()
	for x in list: x.«e»use()
	for y: Item in list: y.«f»use()
	for z in [Potion.new(), Item.new()]: z.«g»use()
	var kept = [Item.new()]
	kept[0].«h»use()
"""
    ) == {
        "a": "item:use",
        "b": "item:use",
        "c": "item:use",
        "d": "item:use",
        "e": "?",
        "f": "item:use",
        "g": "item:use potion:use",
        "h": "?",
    }


def test_flow(ask) -> None:
    assert ask(
        """extends Node
func m(x, n: Node, c: bool):
	if x is Item:
		x.«a»use()
	else:
		x.«b»use()
	if x is Item and x.«c»use(): pass
	if not (n is Actor): return
	n.«d»step()
	var v = Item.new() if c else Actor.new()
	while c:
		v.«e»use()
		v = Potion.new()
	var f := func(i: Item): i.«f»use()
	match x:
		1: x = Item.new()
		_: x = Item.new()
	x.«g»use()
	if c:
		var scoped := Item.new()
	scoped.«h»use()
"""
    ) == {
        "a": "item:use",
        "b": "?",
        "c": "item:use",
        "d": "actor:step",
        "e": "?",
        "f": "item:use",
        "g": "?",
        "h": "?",
    }


def test_functions_handed_over(ask) -> None:
    assert ask(
        """extends Node
var hp: int: set = «a»_set_hp
var cb = «b»_go
func _set_hp(v): pass
func _go(): pass
func m(p: Item, _go2):
	Events.hit.connect(«c»_go)
	Events.hit.connect(«d»_go.bind(1))
	Events.hit.connect(p.«e»use)
	Events.hit.connect(self.«f»_go)
"""
    ) == {"a": "m:_set_hp", "b": "m:_go", "c": "m:_go", "d": "m:_go", "e": "item:use", "f": "m:_go"}


def test_each_project_has_its_own_names(tmp_path: Path) -> None:
    hero = "class_name Hero\nfunc {}(): pass\n"
    files = {
        "a/project.godot": '[autoload]\nBus="*res://bus.gd"\n',
        "a/bus.gd": "func ring(): pass\n",
        "a/hero.gd": hero.format("run"),
        "a/main.gd": "func m(h: Hero):\n\th.«a»run()\n\tBus.«b»ring()\n",
        "b/project.godot": "",
        "b/hero.gd": hero.format("run"),
        "b/main.gd": "func m(h: Hero):\n\th.«c»run()\n\tBus.«d»ring()\n",
        "c/project.godot": "",
        "c/one.gd": hero.format("run"),
        "c/two.gd": hero.format("run"),
        "c/main.gd": "func m(h: Hero):\n\th.«e»run()\n",
        "d/project.godot": "",
        "d/main.gd": "func m(h: Hero):\n\th.«f»run()\n",
    }
    assert _ask(tmp_path, files) == {
        "a": "a/hero:run",
        "b": "a/bus:ring",
        "c": "b/hero:run",
        "d": "?",
        "e": "?",
        "f": "?",
    }


def test_a_script_owns_its_functions_and_its_overrides(tmp_path: Path) -> None:
    files = {
        "project.godot": "",
        "base.gd": "class_name Base\nfunc act(): pass\nfunc _init(): pass\n",
        "named.gd": "class_name Named extends Base\nfunc act(): pass\nfunc _init(): pass\n",
        "unnamed.gd": 'extends "res://base.gd"\nfunc act(): pass\n',
        "below.gd": 'extends "unnamed.gd"\nfunc act(): pass\n',
    }
    built = _build(tmp_path, files)
    assert _edges(built, "extends") == {
        ("named.gd::Named", "base.gd::Base", "extends"),
        ("unnamed.gd::__module__", "base.gd::Base", "extends"),
        ("below.gd::__module__", "unnamed.gd::__module__", "extends"),
    }
    owned = _edges(built, "has_method")
    assert ("named.gd::Named", "named.gd::act", "has_method") in owned
    assert ("below.gd::__module__", "below.gd::act", "has_method") in owned
    assert _edges(built, "dispatches_to") == {
        ("base.gd::act", "named.gd::act", "dispatches_to"),
        ("base.gd::act", "unnamed.gd::act", "dispatches_to"),
        ("base.gd::act", "below.gd::act", "dispatches_to"),
        ("unnamed.gd::act", "below.gd::act", "dispatches_to"),
    }


def test_dead_code_knows_what_the_engine_runs(tmp_path: Path) -> None:
    files = {
        "project.godot": '[application]\nrun/main_scene="res://main.tscn"\n',
        "main.tscn": (
            '[gd_scene format=3]\n[ext_resource type="Script" path="res://main.gd" id="1"]\n'
            '[node name="Main" type="Node"]\nscript = ExtResource("1")\n'
            '[connection signal="tree_exited" from="." to="." method="_on_exit"]\n'
        ),
        "main.gd": (
            "class_name Main extends Node\n"
            "func _ready():\n\ttree_entered.connect(_on_enter)\n\tget_child(0).maybe()\n"
            "func _process(delta): pass\nfunc _on_exit(): pass\nfunc _on_enter(): pass\n"
            "func maybe(): pass\nfunc _nobody(): pass\n"
        ),
    }
    dead = _dead(tmp_path, _build(tmp_path, files))
    assert dead & {"Main", "_ready", "_process", "_on_exit", "_on_enter", "maybe"} == set()
    assert "_nobody" in dead


def test_a_comment_further_out_does_not_end_a_function(ask) -> None:
    assert ask(
        """extends Actor
func m():
	step()
#	step()

	«a»fall()
"""
    ) == {"a": "actor:fall"}


def test_broken_code_keeps_its_file(ask) -> None:
    found = ask("extends Actor\nfunc m(:\n\tpass\nfunc n():\n\tx.\n\t«a»step()\n")
    assert found["a"] in ("actor:step", "?", "outside")


def test_the_order_of_files_changes_nothing(tmp_path: Path) -> None:
    kinds = ("calls", "references", "extends", "has_method", "dispatches_to", "framework_binds")
    files = {
        **_FILES,
        "m.gd": "extends Actor\nvar a = Item.new()\nfunc m():\n\ta.use()\n\tEvents.hit.connect(fall)\n",
    }
    first = _edges(_build(tmp_path, files), *kinds)
    assert ("m.gd::m", "item.gd::use", "calls") in first
    for seed in range(3):
        shuffled: list[tuple[str, Any]] = list(files.items())
        random.Random(seed).shuffle(shuffled)
        assert _edges(_build(tmp_path, dict(shuffled)), *kinds) == first


def _unused_updates(root: Path, use: str, count: int = 6) -> int:
    """How many of *count* classes' ``update`` dead code reports, beside the script *use*."""
    files = {
        f"unit{i}.gd": f"class_name Unit{i}\nfunc update(): pass\nfunc _spare(): pass\n"
        for i in range(count)
    }
    files |= {f"twin{i}.gd": "class_name Twin\nfunc other(): pass\n" for i in range(2)}
    files["use.gd"] = use
    found = [f.symbol_name for f in _findings(root, _build(root, files)) if "unit" in f.file_path]
    # The rest of each class is still judged.
    assert found.count("_spare") == count
    return found.count("update")


def test_no_function_is_unused_for_a_call_on_more_types_than_edges_are_drawn_to(
    tmp_path: Path,
) -> None:
    kinds = "".join(
        f"\t{'if' if i == 0 else 'elif'} a == {i}:\n\t\tx = Unit{i}.new()\n" for i in range(6)
    )
    use = f"extends Node\nfunc _ready(a):\n\tvar x = null\n{kinds}\tx.update()\n"
    assert _unused_updates(tmp_path / "called", use) == 0
    assert _unused_updates(tmp_path / "not", "extends Node\nfunc _ready(): pass\n") == 6


@pytest.mark.parametrize(
    "use",
    [
        "extends Node\nfunc _ready(x):\n\tx.update()\n",
        "extends Node\nfunc _ready(x):\n\tx.hit.connect(x.update)\n",
        # Two scripts are called Twin, so what it inherits is not known.
        "extends Twin\nfunc _ready():\n\tupdate()\n",
        "extends Twin\nfunc update():\n\tsuper()\n",
    ],
    ids=["called", "handed-over", "inherited", "super"],
)
def test_no_function_is_unused_for_a_call_on_something_unknown(tmp_path: Path, use: str) -> None:
    assert _unused_updates(tmp_path, use, count=300) == 0
