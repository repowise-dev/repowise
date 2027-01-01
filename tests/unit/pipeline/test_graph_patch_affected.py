"""Patching the graph through adds, removes and surface changes must equal a full build.

A refreshing patch widens its scope to every file the edit can reach
(``pipeline.incremental.affected``) and re-runs the whole-graph passes. Each
case below edits a small Python, TypeScript or JavaScript tree, patches the
graph from the persisted snapshot, and compares nodes with every attribute
and edges with every attribute against a from-scratch build of the same
tree. A Java tree shows the languages outside the set still fall back.
"""

from __future__ import annotations

import copy
import shutil
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from repowise.core.ingestion.models import Symbol
from repowise.core.pipeline.incremental import build_repo_graph
from repowise.core.pipeline.incremental.graph import _graph_update_decision
from repowise.core.pipeline.incremental.resolution_cache import save_resolutions
from tests.unit._graph_parity import PatchedRepo, parse_in_process, snapshot
from tests.unit._graph_parity import graph_of as _graph
from tests.unit._graph_parity import write_files as _write


def _seed(graph_builder: Any) -> dict[str, list]:
    save_resolutions(
        Path(graph_builder._repo_path) / ".repowise",
        graph_builder._parsed_files.values(),
        graph_builder.import_resolutions,
        graph_builder._source_map,
        engine_reads=graph_builder.engine_reads,
    )
    return snapshot(graph_builder)


def _index(tmp_path: Path, files: dict[str, str]) -> tuple[Path, dict[str, list]]:
    tree = tmp_path / "repo"
    _write(tree, files)
    return tree, _seed(build_repo_graph(tree, [], collect_sources=True)[2])


def _patch(tree: Path, seed: dict[str, list]) -> Any:
    return build_repo_graph(
        tree, [], collect_sources=True, seed_edges=seed, patch_requested=True
    )[2]


def _assert_equals_full(tree: Path, patched: Any, tmp_path: Path) -> None:
    oracle = tmp_path / "oracle"
    shutil.copytree(tree, oracle, ignore=shutil.ignore_patterns(".repowise"))
    full = build_repo_graph(oracle, [], collect_sources=True)[2]
    patched_nodes, patched_edges = _graph(patched)
    full_nodes, full_edges = _graph(full)
    assert patched_nodes.keys() == full_nodes.keys()
    assert patched_edges.keys() == full_edges.keys()
    assert patched_nodes == full_nodes
    assert patched_edges == full_edges


def _edit(**changes: str | None) -> Any:
    """Write each ``path=text`` (``__`` stands for ``/``); ``None`` deletes the file."""

    def apply(tree: Path) -> None:
        for key, text in changes.items():
            path = tree / key.replace("__", "/").replace("_DOT_", ".")
            if text is None:
                path.unlink()
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text)

    return apply


_PY = {
    "pkg/__init__.py": "from .models import Base\n",
    "pkg/models.py": (
        "class Base:\n"
        "    def save(self):\n        return 1\n\n"
        "class User(Base):\n"
        "    def name(self):\n        return 'u'\n"
    ),
    "pkg/util.py": "def slug(text):\n    return text.lower()\n\ndef clean(text):\n    return slug(text)\n",
    "app/service.py": (
        "from pkg.models import User\nfrom pkg.util import clean\n\n"
        "def handle(raw):\n    user = User()\n    user.save()\n    return clean(raw) + user.name()\n"
    ),
    "app/views.py": "from app.service import handle\n\ndef index():\n    return handle('x')\n",
    "app/unrelated.py": "def ping():\n    return 'pong'\n",
}

_TS = {
    "src/index.ts": "export * from './util';\nexport { Store as Repo } from './store';\n",
    "src/util.ts": "export function slug(s: string) { return s.toLowerCase(); }\nexport function trim(s: string) { return s.trim(); }\n",
    "src/store.ts": (
        "import { slug } from './util';\n"
        "export class Base { save() { return 1; } }\n"
        "export class Store extends Base { key(s: string) { return slug(s); } }\n"
    ),
    "src/app.ts": (
        "import { Repo, trim } from './index';\n"
        "export function run(s: string) { const r = new Repo(); r.save(); return r.key(trim(s)); }\n"
    ),
    "src/other.ts": "export function ping() { return 'pong'; }\n",
}

_JS = {
    "lib/math.js": "export function add(a, b) { return a + b; }\nexport function mul(a, b) { return a * b; }\n",
    "lib/calc.js": "import { add } from './math.js';\nexport function total(xs) { return xs.reduce(add, 0); }\n",
    "lib/main.js": "import { total } from './calc.js';\nexport default function main() { return total([1, 2]); }\n",
    "lib/entry.js": "import main from './main.js';\nmain();\n",
    "lib/noise.js": "export function noise() { return 0; }\n",
}

_STAR_TS = {
    "src/index.ts": "export * from './old';\nexport function idx() { return 0; }\n",
    "src/old.ts": "export * from './third';\n",
    "src/third.ts": "export function deep() { return 1; }\n",
    "src/other.ts": "export function deep() { return 2; }\n",
    "src/consumer.ts": "import { deep } from './index';\nexport function go() { return deep(); }\n",
    "src/noise.ts": "export function noise() { return 0; }\n",
}

_TWO_GLOBS_RS = {
    "src/lib.rs": "pub mod a;\npub mod b;\npub mod user;\npub use a::*;\npub use b::*;\n",
    "src/a.rs": "pub struct First;\n",
    "src/b.rs": "pub struct Second;\n",
    "src/user.rs": "use crate::Late;\npub fn go(x: Late) {}\n",
}

_STAR_PY = {
    "pkg/__init__.py": "from .old import *\n",
    "pkg/old.py": "from .third import *\n",
    "pkg/third.py": "def deep():\n    return 1\n",
    "pkg/other.py": "def deep():\n    return 2\n",
    "consumer.py": "from pkg import deep\n\ndef go():\n    return deep()\n",
    "noise.py": "def noise():\n    return 0\n",
}

_LIBRARY_NAME_PY = {
    "app/__init__.py": "",
    "app/plugins/__init__.py": "",
    "app/plugins/redis/__init__.py": "class Plugin:\n    pass\n",
    "app/plugins/redis/store.py": "import redis\n\ndef go():\n    return redis.Redis()\n",
    "main.py": "def main():\n    return 0\n",
}

_CASES = [
    # An import elsewhere shows ``app.plugins`` is a package, not an import root.
    pytest.param(
        _LIBRARY_NAME_PY,
        _edit(main_DOT_py="from app.plugins import redis\n\ndef main():\n    return 0\n"),
        id="py-package-imported-by-name",
    ),
    # Python
    pytest.param(_PY, _edit(pkg__helpers_DOT_py="def slug(text):\n    return text\n"), id="py-add-competing-definer"),
    pytest.param(_PY, _edit(pkg__util_DOT_py=None), id="py-remove-imported-module"),
    pytest.param(
        _PY,
        _edit(pkg__util_DOT_py="def slugify(text):\n    return text.lower()\n\ndef clean(text):\n    return slugify(text)\n"),
        id="py-rename-function",
    ),
    pytest.param(
        _PY,
        _edit(pkg__models_DOT_py=_PY["pkg/models.py"].replace("class User(Base):", "class User:")),
        id="py-drop-base-class",
    ),
    pytest.param(
        _PY,
        _edit(pkg__models_DOT_py=_PY["pkg/models.py"] + "\nclass Admin(User):\n    def save(self):\n        return 2\n"),
        id="py-add-override",
    ),
    pytest.param(
        _PY,
        _edit(app__service_DOT_py=None, app__core__service_DOT_py=_PY["app/service.py"]),
        id="py-move-file",
    ),
    pytest.param(
        _PY,
        _edit(pkg__models_DOT_py=_PY["pkg/models.py"].replace("    def save(self):\n        return 1\n", "    def __init__(self):\n        self.x = 1\n\n    def save(self):\n        return 1\n")),
        id="py-add-constructor",
    ),
    # TypeScript
    pytest.param(_TS, _edit(src__extra_DOT_ts="export function trim(s: string) { return s; }\n"), id="ts-add-competing-definer"),
    pytest.param(_TS, _edit(src__util_DOT_ts=None), id="ts-remove-barrel-target"),
    pytest.param(
        _TS,
        _edit(src__index_DOT_ts="export * from './util';\nexport { Base as Repo } from './store';\n"),
        id="ts-retarget-reexport-alias",
    ),
    pytest.param(
        _TS,
        _edit(src__util_DOT_ts=_TS["src/util.ts"].replace("trim(s", "strip(s")),
        id="ts-rename-export",
    ),
    pytest.param(
        _TS,
        _edit(src__store_DOT_ts=_TS["src/store.ts"].replace("class Store extends Base", "class Store")),
        id="ts-drop-extends",
    ),
    pytest.param(_TS, _edit(src__util__index_DOT_ts="export function slug(s: string) { return s; }\n"), id="ts-add-directory-index"),
    # JavaScript
    pytest.param(_JS, _edit(lib__main_DOT_js="import { total } from './calc.js';\nexport default function start() { return total([3]); }\n"), id="js-change-default-export"),
    pytest.param(_JS, _edit(lib__math_DOT_js=None), id="js-remove-module"),
    pytest.param(_JS, _edit(lib__more_DOT_js="export function add(a, b) { return a - b; }\n"), id="js-add-competing-definer"),
    # ``*`` re-export chains: a middle file added, removed or re-pointed.
    pytest.param(_STAR_TS, _edit(src__old_DOT_ts=None), id="ts-remove-middle-barrel"),
    pytest.param(_STAR_TS, _edit(src__mid_DOT_ts="export * from './third';\n", src__index_DOT_ts="export * from './old';\nexport * from './mid';\n"), id="ts-add-middle-barrel"),
    pytest.param(_STAR_TS, _edit(src__old_DOT_ts="export * from './other';\n"), id="ts-repoint-middle-barrel"),
    # The keyword alone turns an own-use import into a clause that beats the star.
    pytest.param(
        {**_STAR_TS, "src/index.ts": "import { deep } from './other';\nexport * from './third';\n"},
        _edit(src__index_DOT_ts="export { deep } from './other';\nexport * from './third';\n"),
        id="ts-import-becomes-a-reexport",
    ),
    pytest.param(_STAR_PY, _edit(pkg__old_DOT_py=None), id="py-remove-middle-barrel"),
    pytest.param(_STAR_PY, _edit(pkg__old_DOT_py="from .other import *\n"), id="py-repoint-middle-barrel"),
    # A function that happens to be called ``default``, bound by global name.
    pytest.param(
        {"pkg/h.py": "def default():\n    return 1\n", "app/glob.py": "def run():\n    return default()\n", "app/x.py": "def x():\n    return 0\n"},
        _edit(pkg__more_DOT_py="def default():\n    return 2\n"),
        id="py-add-competing-default-function",
    ),
    # Of two globbed modules, the second now declares the name an import uses.
    pytest.param(
        _TWO_GLOBS_RS,
        _edit(src__b_DOT_rs="pub struct Second;\npub struct Late;\n"),
        id="rs-glob-gains-the-name",
    ),
]


@pytest.mark.parametrize(("files", "edit"), _CASES)
def test_refreshing_patch_equals_a_full_rebuild(
    tmp_path: Path, files: dict[str, str], edit: Any
) -> None:
    tree, seed = _index(tmp_path, files)
    edit(tree)

    patched = _patch(tree, seed)

    assert patched.patch_plan.eligible, patched.patch_plan.reason
    assert patched.patch_plan.refresh
    _assert_equals_full(tree, patched, tmp_path)


_FIELDS_PY = {
    "a.py": "from b import Helper\nfrom c import Other\n\nclass A:\n    def __init__(self):\n        self.helper = Helper()\n",
    "b.py": "class Helper:\n    def run(self):\n        return 1\n",
    "c.py": "class Other:\n    def run(self):\n        return 2\n",
    "d.py": "from a import A\n\ndef go():\n    a = A()\n    return a.helper.run()\n",
    "e.py": "def x():\n    return 0\n",
}
_FIELDS_TS = {
    "src/a.ts": "import { Helper } from './b';\nimport { Other } from './c';\nexport class A {\n  helper: Helper = new Helper();\n}\n",
    "src/b.ts": "export class Helper { run() { return 1; } }\n",
    "src/c.ts": "export class Other { run() { return 2; } }\n",
    "src/d.ts": "import { A } from './a';\nexport function go() { return new A().helper.run(); }\n",
    "src/e.ts": "export function x() { return 0; }\n",
}


@pytest.mark.parametrize(
    ("files", "path", "old", "new"),
    [
        pytest.param(_FIELDS_PY, "a.py", "self.helper = Helper()", "self.helper = Other()", id="py-field-assignment"),
        pytest.param(_FIELDS_TS, "src/a.ts", "helper: Helper = new Helper()", "helper: Other = new Other()", id="ts-field-declaration"),
    ],
)
def test_a_body_edit_that_retypes_a_field_reaches_its_chained_callers(
    tmp_path: Path, files: dict[str, str], path: str, old: str, new: str
) -> None:
    """``a.helper.run()`` is typed from ``A``'s field declarations, which no parse surface holds."""
    tree, seed = _index(tmp_path, files)
    (tree / path).write_text(files[path].replace(old, new))

    patched = _patch(tree, seed)

    assert patched.patch_plan.eligible, patched.patch_plan.reason
    assert patched.patch_plan.refresh
    _assert_equals_full(tree, patched, tmp_path)


_GO_VARIANTS = {
    "go.mod": "module example.com/x\n\ngo 1.21\n",
    "ping_linux.go": "package x\n\nfunc Ping() {}\n",
    "ping.go": "//go:build windows\n\npackage x\n\nfunc Ping() {}\n",
    "table_linux.go": "package x\n\nfunc Table() {\n\tPing()\n}\n",
    "other.go": "package x\n\nfunc Other() {}\n",
}
_GO_METHODS = {
    "go.mod": "module example.com/x\n\ngo 1.21\n",
    "store.go": "package x\n\ntype Store interface {\n\tGet() int\n\tPut(n int)\n}\n\ntype Disk struct{}\n",
    "get.go": "//go:build linux\n\npackage x\n\nfunc (d *Disk) Get() int { return 1 }\n",
    "put.go": "//go:build windows\n\npackage x\n\nfunc (d *Disk) Put(n int) {}\n",
    "other.go": "package x\n\nfunc Other() {}\n",
}


@pytest.mark.parametrize(
    ("files", "path", "tag", "gained"),
    [
        # ``Table`` is built for Linux only, so it can now reach either ``Ping``.
        pytest.param(_GO_VARIANTS, "ping.go", "!darwin", ("table_linux.go::Table", "ping.go::Ping"), id="call"),
        # One build now holds both methods, so a call to ``Store.Put`` can run ``Disk.Put``.
        pytest.param(_GO_METHODS, "put.go", "linux", ("store.go::Store::Put", "put.go::Disk::Put"), id="interface"),
    ],
)
def test_a_changed_go_build_constraint_reaches_the_files_it_joins(
    tmp_path: Path, files: dict[str, str], path: str, tag: str, gained: tuple[str, str]
) -> None:
    tree, seed = _index(tmp_path, files)
    (tree / path).write_text(files[path].replace("windows", tag))

    patched = _patch(tree, seed)

    assert patched.patch_plan.eligible, patched.patch_plan.reason
    assert gained not in {(u, v) for u, v, _ in seed["edges"]}
    assert patched.graph().has_edge(*gained)
    _assert_equals_full(tree, patched, tmp_path)


def test_a_missing_field_record_falls_back(tmp_path: Path) -> None:
    tree = tmp_path / "repo"
    _write(tree, _FIELDS_PY)
    first = build_repo_graph(tree, [], collect_sources=True)[2]
    save_resolutions(tree / ".repowise", first._parsed_files.values(), first.import_resolutions)
    g = first.graph()
    seed = {
        "nodes": [(n, dict(d)) for n, d in g.nodes(data=True)],
        "edges": [(u, v, dict(d)) for u, v, d in g.edges(data=True)],
    }
    (tree / "a.py").write_text(_FIELDS_PY["a.py"] + "\n# touched\n")

    patched = _patch(tree, seed)

    assert not patched.patch_plan.eligible
    assert "field record" in (patched.patch_plan.reason or "")
    _assert_equals_full(tree, patched, tmp_path)


_DISPATCH = {
    "base.py": "from impl import Impl\n\nclass Base:\n    def render(self):\n        Impl().render()\n",
    "impl.py": "import base\n\nclass Impl(base.Base):\n    def render(self):\n        return 1\n",
    "noise.py": "def noise():\n    return 0\n",
}


def test_a_patch_leaves_the_snapshot_it_was_seeded_with_alone(tmp_path: Path, monkeypatch) -> None:
    """A registration edge outlives a body-only patch, so a call line it gains joins its
    seeded list. The planner refreshes such a file, so the plan is made body-only here."""
    from repowise.core.pipeline.incremental import surface

    plan = surface.plan_patch
    monkeypatch.setattr(
        surface, "plan_patch", lambda **facts: replace(plan(**facts), refresh=False)
    )
    source = (
        "KNOWN = []\n\n\ndef register(f):\n    KNOWN.append(f)\n{calls}    return f\n\n\n"
        "@register\ndef home():\n    return 1\n"
    )
    ends = ("app.py::register", "app.py::home")
    tree, seed = _index(tmp_path, {"app.py": source.format(calls="")})
    for count in (1, 2):
        before = copy.deepcopy(seed)
        _write(tree, {"app.py": source.format(calls="    home()\n" * count)})
        patched = _patch(tree, seed)
        assert patched.patch_plan.eligible and not patched.patch_plan.refresh
        assert patched.graph().edges[ends]["call_lines"] == [6, 7][:count]
        assert seed == before
        seed = _seed(patched)


def test_a_registrar_that_gains_or_loses_a_use_of_what_it_registers(tmp_path: Path) -> None:
    """The pair has one edge: the call or mention while there is one, else the registration."""
    source = (
        "KNOWN = []\n\n\ndef register(f):\n    KNOWN.append(f)\n{body}    return f\n\n\n"
        "@register\ndef home():\n    return 1\n"
    )
    call = "    home()\n"
    mention = "    KNOWN.append(home)\n"
    # Gained, a second line, one moved down, one gone, all gone; then only a mention.
    bodies = (call, call * 2, "    f = f\n" + call * 2, call, "", mention, "")
    tree, seed = _index(tmp_path, {"app.py": source.format(body="")})
    for step, body in enumerate(bodies):
        _write(tree, {"app.py": source.format(body=body)})
        patched = _patch(tree, seed)
        assert patched.patch_plan.eligible
        _assert_equals_full(tree, patched, tmp_path / str(step))
        seed = _seed(patched)


def test_a_registrar_whose_receiver_changes_type(tmp_path: Path) -> None:
    """The name called stays, and only one of the two types has the registered method."""
    source = (
        "KNOWN = []\n\n\ndef register(f):\n    KNOWN.append(f)\n    obj: {kind} = f\n    obj.home()\n"
        "    return f\n\n\nclass A:\n    @register\n    def home(self):\n        return 1\n\n\n"
        "class B:\n    def home(self):\n        return 2\n"
    )
    tree, seed = _index(tmp_path, {"app.py": source.format(kind="B")})
    for step, kind in enumerate("AB"):
        _write(tree, {"app.py": source.format(kind=kind)})
        patched = _patch(tree, seed)
        assert patched.patch_plan.eligible
        _assert_equals_full(tree, patched, tmp_path / str(step))
        seed = _seed(patched)


def test_unlinked_nodes_a_full_build_keeps_survive_a_patch(tmp_path: Path) -> None:
    """The TypeScript warmup adds an ``.mdx`` file's packages as nodes no edge reaches."""
    files = {**_TS, "docs/intro.mdx": "import Tabs from '@theme/Tabs'\n\n# Intro\n"}
    tree, seed = _index(tmp_path, files)
    _edit(src__extra_DOT_ts="export function trim(s: string) { return s; }\n")(tree)

    patched = _patch(tree, seed)

    assert patched.patch_plan.eligible, patched.patch_plan.reason
    _assert_equals_full(tree, patched, tmp_path)


@pytest.mark.parametrize(
    ("start", "after"),
    [
        pytest.param(_DISPATCH["base.py"], _DISPATCH["base.py"].replace("Impl().render()", "None"), id="call-removed"),
        pytest.param(_DISPATCH["base.py"].replace("Impl().render()", "None"), _DISPATCH["base.py"], id="call-added"),
    ],
)
def test_body_patch_re_derives_dispatch_edges(tmp_path: Path, start: str, after: str) -> None:
    """A base method calling its override holds the pair with ``calls``, not ``dispatches_to``."""
    tree, seed = _index(tmp_path, {**_DISPATCH, "base.py": start})
    _edit(base_DOT_py=after)(tree)

    patched = _patch(tree, seed)

    assert patched.patch_plan.eligible, patched.patch_plan.reason
    assert not patched.patch_plan.refresh
    _assert_equals_full(tree, patched, tmp_path)


def test_unreached_files_stay_out_of_the_scope(tmp_path: Path) -> None:
    tree, seed = _index(tmp_path, _PY)
    _edit(pkg__util_DOT_py=_PY["pkg/util.py"] + "\ndef shout(text):\n    return text.upper()\n")(tree)

    patched = _patch(tree, seed)

    assert patched.patch_plan.eligible, patched.patch_plan.reason
    assert "app/unrelated.py" not in patched.patch_plan.scope
    assert "app/views.py" not in patched.patch_plan.scope
    _assert_equals_full(tree, patched, tmp_path)


_TWO_LANGUAGES = {
    "api/store.py": "class Store:\n    def save(self):\n        return 1\n",
    "api/main.py": "from api.store import Store\n\ndef main():\n    return Store().save()\n",
    "java/Item.java": "package a;\npublic class Item { public int run() { return 1; } }\n",
    "java/Holder.java": "package a;\npublic class Holder { public Item item = new Item(); }\n",
    "java/Use.java": (
        "package b;\nimport a.Holder;\n"
        "public class Use { int go(Holder h) { return h.item.run(); } int two(Maker m) { return m.make(); } }\n"
    ),
    "other/Maker.java": "package c;\npublic class Maker { public int make() { return 2; } }\n",
    "web/Widget.ts": "export interface Widget { id: number }\n",
    "web/show.ts": "export function show(w: Widget) { return w.id; }\n",
    **{f"web/page{i}.ts": f"// save on default\nexport const page{i} = {i};\nshow{i}();\n" for i in range(12)},
}


def test_a_name_only_spelled_in_another_language_is_not_reached(tmp_path: Path) -> None:
    """Twelve TypeScript files spell ``on`` in a comment, more than a patch may re-resolve."""
    tree, seed = _index(tmp_path, _TWO_LANGUAGES)
    _edit(api__store_DOT_py=_TWO_LANGUAGES["api/store.py"] + "\n    def on(self):\n        return 2\n")(tree)

    patched = _patch(tree, seed)

    assert patched.patch_plan.eligible, patched.patch_plan.reason
    assert not [p for p in patched.patch_plan.scope if p.endswith(".ts")]
    _assert_equals_full(tree, patched, tmp_path)


@pytest.mark.parametrize(
    ("added", "caller"),
    [
        pytest.param("class Maker:\n    def make(self):\n        return 1\n", "java/Use.java", id="type-and-method"),
        pytest.param("class Maker:\n    pass\n", "java/Use.java", id="type"),
        pytest.param("def make():\n    return 1\n", "java/Use.java", id="function"),
        pytest.param("class Item:\n    pass\n", "java/Use.java", id="type-of-a-field"),
    ],
)
def test_a_name_counted_over_the_repository_reaches_another_language(
    tmp_path: Path, added: str, caller: str
) -> None:
    tree, seed = _index(tmp_path, _TWO_LANGUAGES)
    _edit(api__extra_DOT_py=added)(tree)

    patched = _patch(tree, seed)

    assert patched.patch_plan.eligible, patched.patch_plan.reason
    assert caller in patched.patch_plan.scope
    _assert_equals_full(tree, patched, tmp_path)


def test_a_second_file_of_a_name_unties_a_type_found_by_file_name(tmp_path: Path) -> None:
    tree, seed = _index(tmp_path, _TWO_LANGUAGES)
    assert ("web/show.ts", "web/Widget.ts") in {(u, v) for u, v, _ in seed["edges"]}
    _edit(api__widget_DOT_py="SIZE = 1\n")(tree)

    patched = _patch(tree, seed)

    assert patched.patch_plan.eligible, patched.patch_plan.reason
    assert ("web/show.ts", "web/Widget.ts") not in patched.graph().edges
    _assert_equals_full(tree, patched, tmp_path)


def test_chained_patches_stay_equal_to_full_builds(tmp_path: Path) -> None:
    tree, seed = _index(tmp_path, _TS)
    edits = [
        _edit(src__extra_DOT_ts="export function trim(s: string) { return s; }\n"),
        _edit(src__util_DOT_ts=_TS["src/util.ts"].replace("trim(s", "strip(s")),
        _edit(src__extra_DOT_ts=None),
    ]
    for step, edit in enumerate(edits):
        edit(tree)
        patched = _patch(tree, seed)
        assert patched.patch_plan.eligible, (step, patched.patch_plan.reason)
        _assert_equals_full(tree, patched, tmp_path / f"step{step}")
        seed = _seed(patched)


_PYTEST = {
    "tests/conftest.py": "import pytest\n\n@pytest.fixture\ndef client():\n    return 1\n",
    "tests/test_a.py": "def test_a(client):\n    assert client\n",
    "src/app.py": "def serve():\n    return 1\n",
}


@pytest.mark.parametrize(
    "edit",
    [
        pytest.param(_edit(tests__test_b_DOT_py="def test_b(client):\n    assert client\n"), id="add-fixture-user"),
        pytest.param(
            _edit(tests__conftest_DOT_py=_PYTEST["tests/conftest.py"].replace("def client", "def api")),
            id="rename-fixture",
        ),
        pytest.param(_edit(tests__test_a_DOT_py=None), id="remove-fixture-user"),
    ],
)
def test_framework_edges_are_re_derived(tmp_path: Path, edit: Any) -> None:
    tree, seed = _index(tmp_path, _PYTEST)
    edit(tree)

    patched = _patch(tree, seed)

    assert patched.patch_plan.eligible, patched.patch_plan.reason
    _assert_equals_full(tree, patched, tmp_path)


def test_co_change_edges_of_re_resolved_files_come_back_where_nothing_else_links(
    tmp_path: Path,
) -> None:
    tree, seed = _index(tmp_path, _PY)
    seed["edges"] += [
        ("app/unrelated.py", "pkg/util.py", {"edge_type": "co_changes", "weight": 3.0, "imported_names": []}),
        ("app/service.py", "app/unrelated.py", {"edge_type": "co_changes", "weight": 2.0, "imported_names": []}),
    ]
    # unrelated.py now imports util: their co-change pair is explained by an import.
    _edit(app__unrelated_DOT_py="from pkg.util import slug\n\ndef ping():\n    return slug('pong')\n")(tree)

    patched = _patch(tree, seed)

    assert patched.patch_plan.eligible, patched.patch_plan.reason
    graph = patched.graph()
    assert graph["app/unrelated.py"]["pkg/util.py"]["edge_type"] == "imports"
    assert graph["app/service.py"]["app/unrelated.py"]["edge_type"] == "co_changes"


_JAVA = {
    "src/com/a/Util.java": "package com.a;\npublic class Util { public static int one() { return 1; } }\n",
    "src/com/a/Svc.java": "package com.a;\npublic class Svc { int go() { return Util.one(); } }\n",
}


@pytest.mark.parametrize(
    ("edit", "reason"),
    [
        pytest.param(_edit(src__com__a__Extra_DOT_java="package com.a;\npublic class Extra {}\n"), "file added", id="java-add"),
        pytest.param(_edit(src__com__a__Util_DOT_java=None), "file removed", id="java-remove"),
        pytest.param(
            _edit(src__com__a__Util_DOT_java=_JAVA["src/com/a/Util.java"].replace("one()", "uno()")),
            "dependency surface changed",
            id="java-surface",
        ),
    ],
)
def test_languages_outside_the_set_still_fall_back(
    tmp_path: Path, edit: Any, reason: str
) -> None:
    tree, seed = _index(tmp_path, _JAVA)
    edit(tree)

    patched = _patch(tree, seed)

    assert not patched.patch_plan.eligible
    assert reason in (patched.patch_plan.reason or "")
    _assert_equals_full(tree, patched, tmp_path)


def test_a_reached_file_outside_the_patchable_languages_falls_back(tmp_path: Path) -> None:
    """Luau cannot call Python: only the number of ``slug`` in the repository reaches it."""
    files = {**_PY, "scripts/build.luau": "local function slug()\n  return 1\nend\nslug()\n"}
    tree, seed = _index(tmp_path, files)
    _edit(pkg__more_DOT_py="def slug(text):\n    return text\n")(tree)

    patched = _patch(tree, seed)

    assert not patched.patch_plan.eligible
    assert "scripts/build.luau: a luau file the edit affects is not patched" in (patched.patch_plan.reason or "")
    _assert_equals_full(tree, patched, tmp_path)


# --- shell scripts and Dockerfiles -------------------------------------------

# Scripts that source each other and call each other's functions, a script
# that runs the Python app, and a Dockerfile that builds it. ``greet`` is
# defined in both languages, so a name tier could cross between them.
_SH = {
    **_PY,
    "scripts/lib.sh": "#!/bin/bash\ngreet() {\n  echo hi\n}\nhelper() {\n  greet\n}\n",
    "scripts/run.sh": "#!/bin/bash\nsource ./lib.sh\nhelper\ngit status\n",
    "scripts/ci.sh": '#!/bin/bash\n. "$(dirname "$0")/lib.sh"\ngreet\npython -m app.views\n',
    "scripts/solo.sh": "#!/bin/sh\nset -e\npytest -q\n",
    "app/greeting.py": "def greet():\n    return 'hi'\n",
    "docker/Dockerfile": (
        "FROM python:3.12-slim AS base\nWORKDIR /app\nCOPY pkg ./pkg\nCOPY app ./app\n"
        "RUN pip install -e .\nEXPOSE 8000\nENTRYPOINT [\"python\", \"-m\", \"app.views\"]\n"
    ),
}


def _sh(rel: str, old: str, new: str) -> Any:
    def apply(tree: Path) -> None:
        assert old in _SH[rel]
        (tree / rel).write_text(_SH[rel].replace(old, new))

    return apply


@pytest.mark.parametrize(
    ("edit", "edited"),
    [
        pytest.param(_sh("scripts/lib.sh", "echo hi", "echo hello"), "scripts/lib.sh", id="sh-function-body"),
        pytest.param(_sh("scripts/run.sh", "helper\n", "helper\ngreet\n"), "scripts/run.sh", id="sh-call-added"),
        pytest.param(_sh("scripts/ci.sh", "greet\n", "helper\n"), "scripts/ci.sh", id="sh-call-retargeted"),
        pytest.param(_sh("scripts/run.sh", "git status\n", ""), "scripts/run.sh", id="sh-call-removed"),
        pytest.param(_sh("scripts/solo.sh", "pytest -q", "pytest -q -x"), "scripts/solo.sh", id="sh-command-args"),
        pytest.param(
            _sh("docker/Dockerfile", "RUN pip install -e .", "RUN pip install --no-cache-dir -e ."),
            "docker/Dockerfile",
            id="dockerfile-run",
        ),
        pytest.param(
            _sh("docker/Dockerfile", "COPY app ./app\n", "COPY app ./app\nCOPY scripts ./scripts\n"),
            "docker/Dockerfile",
            id="dockerfile-copy",
        ),
        pytest.param(
            _sh("docker/Dockerfile", "WORKDIR /app\n", "WORKDIR /srv\nENV PYTHONUNBUFFERED=1\n"),
            "docker/Dockerfile",
            id="dockerfile-workdir-env",
        ),
    ],
)
def test_shell_and_dockerfile_body_edits_are_patched(tmp_path: Path, edit: Any, edited: str) -> None:
    tree, seed = _index(tmp_path, _SH)
    edit(tree)

    patched = _patch(tree, seed)

    assert patched.patch_plan.eligible, patched.patch_plan.reason
    assert patched.patch_plan.scope == (edited,)
    _assert_equals_full(tree, patched, tmp_path)


@pytest.mark.parametrize(
    "edit",
    [
        # Python edits whose names and stems the scripts and the Dockerfile spell.
        pytest.param(_edit(app__helper_DOT_py="def helper():\n    return 1\n"), id="py-adds-a-name-a-script-calls"),
        pytest.param(
            _edit(app__greeting_DOT_py="def welcome():\n    return 'hi'\n"), id="py-drops-a-name-a-script-calls"
        ),
        pytest.param(_edit(app__slim_DOT_py="def slim():\n    return 0\n"), id="py-adds-a-stem-the-dockerfile-spells"),
        pytest.param(_edit(app__greeting_DOT_py=None), id="py-removes-a-module-a-script-names"),
        # A Python surface change plus a script body edit in one commit.
        pytest.param(
            lambda tree: (
                _edit(app__helper_DOT_py="def helper():\n    return 1\n")(tree),
                _sh("scripts/run.sh", "helper\n", "helper\ngreet\n")(tree),
            ),
            id="py-surface-with-script-body",
        ),
    ],
)
def test_scripts_a_refreshing_patch_reaches_are_re_resolved(tmp_path: Path, edit: Any) -> None:
    tree, seed = _index(tmp_path, _SH)
    edit(tree)

    patched = _patch(tree, seed)

    assert patched.patch_plan.eligible, patched.patch_plan.reason
    assert patched.patch_plan.refresh
    _assert_equals_full(tree, patched, tmp_path)


@pytest.mark.parametrize(
    "edit",
    [
        pytest.param(
            _sh("scripts/lib.sh", "helper() {", "farewell() {\n  echo bye\n}\nhelper() {"), id="sh-function-added"
        ),
        pytest.param(_sh("scripts/run.sh", "source ./lib.sh", "source ./other.sh"), id="sh-source-changed"),
        pytest.param(_edit(scripts__new_DOT_sh="#!/bin/sh\ngreet\n"), id="sh-added"),
        pytest.param(_edit(scripts__solo_DOT_sh=None), id="sh-removed"),
    ],
)
def test_shell_surface_changes_patch(tmp_path: Path, edit: Any) -> None:
    tree, seed = _index(tmp_path, _SH)
    edit(tree)

    patched = _patch(tree, seed)

    assert patched.patch_plan.eligible, patched.patch_plan.reason
    _assert_equals_full(tree, patched, tmp_path)


@pytest.mark.parametrize(
    ("edit", "reason"),
    [
        pytest.param(
            _sh("docker/Dockerfile", "FROM python:3.12-slim", "FROM python:3.13-slim"),
            "docker/Dockerfile: its dependency surface changed",
            id="dockerfile-base-image",
        ),
        pytest.param(
            _sh("docker/Dockerfile", "EXPOSE 8000", "EXPOSE 9000"),
            "docker/Dockerfile: its dependency surface changed",
            id="dockerfile-expose",
        ),
    ],
)
def test_dockerfile_surface_changes_fall_back(tmp_path: Path, edit: Any, reason: str) -> None:
    tree, seed = _index(tmp_path, _SH)
    edit(tree)

    patched = _patch(tree, seed)

    assert not patched.patch_plan.eligible
    assert reason in (patched.patch_plan.reason or "")
    _assert_equals_full(tree, patched, tmp_path)


# --- the planner's pieces -------------------------------------------------


def _sym(name: str, parent: str | None = None, kind: str = "function") -> Symbol:
    return Symbol(
        id=f"f.py::{name}", name=name, qualified_name=name, kind=kind, signature=f"{name}()",
        start_line=1, end_line=2, docstring=None, parent_name=parent,
        is_exported_symbol=True, language="python",
    )


def _parsed(path: str, symbols=(), heritage=(), exports=(), imports=(), language="python") -> Any:
    return SimpleNamespace(
        file_info=SimpleNamespace(path=path, language=language),
        symbols=list(symbols), heritage=list(heritage), exports=list(exports),
        export_aliases={}, registrars=frozenset(), celery_names=frozenset(), module_name=None, imports=list(imports),
    )


def test_surface_keys_name_what_changed_and_map_constructors_to_their_class() -> None:
    from repowise.core.pipeline.incremental.surface_names import surface_keys

    before = _parsed("m.py", [_sym("Model", kind="class"), _sym("keep")])
    after = _parsed(
        "m.py", [_sym("Model", kind="class"), _sym("keep"), _sym("__init__", "Model", "method"), _sym("fresh")]
    )

    keys = surface_keys({"m.py": (before, after)}, [after])

    assert {"Model", "fresh"} <= keys.names
    assert "keep" not in keys.names
    assert "__init__" not in keys.names
    assert keys.stems == frozenset()


def test_surface_keys_follow_inherited_members_and_moved_file_stems() -> None:
    from repowise.core.pipeline.incremental.surface_names import surface_keys

    base = _parsed(
        "base.py",
        [_sym("Base", kind="class"), _sym("save", "Base", "method")],
        heritage=[SimpleNamespace(child_name="Base", parent_name="Root", kind="extends")],
    )
    root = _parsed("root.py", [_sym("Root", kind="class"), _sym("load", "Root", "method")])
    added = _parsed(
        "pkg/__init__.py",
        [_sym("Child", kind="class")],
        heritage=[SimpleNamespace(child_name="Child", parent_name="Base", kind="extends")],
    )

    keys = surface_keys({"pkg/__init__.py": (None, added)}, [base, root, added])

    assert {"Child", "Base", "save", "load"} <= keys.names
    assert {"__init__", "pkg"} <= keys.stems


def test_a_changed_default_export_reaches_through_importers() -> None:
    from repowise.core.pipeline.incremental.surface_names import surface_keys

    before = _parsed("a.ts", exports=["default", "x"], language="typescript")
    after = _parsed("a.ts", exports=["x"], language="typescript")

    keys = surface_keys({"a.ts": (before, after)}, [after])

    assert keys.importers_of == ("a.ts",)


def test_path_set_changes_that_re_key_every_file_are_refused() -> None:
    from repowise.core.pipeline.incremental.surface_names import path_set_reason

    py = _parsed("pkg/mod.py")
    init = _parsed("pkg/__init__.py")
    ts = _parsed("web/a.ts", language="typescript")

    assert "language" in path_set_reason({"pkg/mod.py"}, [py, ts], {"web/a.ts": (None, ts)})
    assert "module path" in path_set_reason({"pkg/mod.py"}, [py, init], {"pkg/__init__.py": (None, init)})
    assert path_set_reason({"pkg/mod.py"}, [py], {}) is None


def test_files_spelling_matches_whole_words_and_folds_stems() -> None:
    from repowise.core.pipeline.incremental.affected import _files_spelling

    def pf(path: str) -> Any:
        return SimpleNamespace(
            imports=[1], calls=[], heritage=[], type_refs=[], type_mentions=[], references=[], registrars=(), celery_names=(), schema_refs=[],
            file_info=SimpleNamespace(path=path, language="typescript"),
        )

    files = {p: pf(p) for p in ("a.ts", "b.ts", "c.ts", "d.ts")}
    source = {
        "a.ts": b"call(slugify)",
        "b.ts": b"call(slug)",
        "c.ts": b"type T = Button",
        "d.ts": b"export default 1",
    }

    found = _files_spelling(files, source, {"slug"}, {"button"}, set())

    assert found == {"b.ts", "c.ts"}


@pytest.mark.parametrize(
    ("languages", "most"),
    [
        (("python",), 50),
        (("typescript", "javascript", "go"), 50),
        (("cpp",), 20),
        (("rust",), 20),
        # One file in a language with the low share is enough to keep it.
        (("cpp", *["python"] * 19), 20),
    ],
)
def test_too_large_a_reach_is_refused(languages: tuple[str, ...], most: int) -> None:
    from repowise.core.pipeline.incremental.affected import _scope_refusal

    files = {
        f"f{i}": SimpleNamespace(
            imports=[1], calls=[], heritage=[], type_refs=[], type_mentions=[], references=[], registrars=(), celery_names=(), schema_refs=[],
            file_info=SimpleNamespace(path=f"f{i}", language=languages[i % len(languages)]), symbols=[],
        )
        for i in range(100)
    }

    assert _scope_refusal({f"f{i}" for i in range(most)}, files) is None
    assert f"reaches {most + 1} of 100" in _scope_refusal({f"f{i}" for i in range(most + 1)}, files)
    assert _scope_refusal({f"f{i}" for i in range(8)}, dict(list(files.items())[:10])) is None


@pytest.mark.parametrize(("edited", "patched"), [("app/clean.py", True), ("src/wipe.h", False)])
def test_the_limit_in_a_mixed_repository_follows_the_files_to_redo(
    tmp_path: Path, edited: str, patched: bool
) -> None:
    """Either edit reaches 13 of 39 files: C++ files beside Python do not lower its limit."""
    files = {"app/clean.py": "def clean(raw):\n    return raw\n", "src/wipe.h": "int wipe(int raw);\n"}
    for i in range(12):
        files[f"app/m{i}.py"] = f"from app.clean import clean\n\ndef go{i}(raw):\n    return clean(raw)\n"
        files[f"src/n{i}.cpp"] = f'#include "wipe.h"\nint run{i}(int raw) {{ return wipe(raw); }}\n'
    files |= {f"app/apart{i}.py": f"def apart{i}():\n    return help{i}()\n" for i in range(15)}
    repo = PatchedRepo(tmp_path, files)

    plan, wrong, _ = repo.update({**files, edited: files[edited].replace("(", "_all(")})

    assert not wrong, "\n".join(wrong)
    assert plan.eligible is patched, plan.reason
    if patched:
        assert len(plan.scope) == 13
    else:
        assert plan.reason == "the edit reaches 13 of 39 files, widest: declared name, 12"


def test_a_refused_edit_names_the_word_that_widened_it_most(tmp_path: Path) -> None:
    files = {f"app/m{i}.c": f"int go{i}(int raw) {{ return clean(raw); }}\n" for i in range(30)}
    # `slug` is an added name and an added file's stem: once a file, not twice.
    files |= {f"app/n{i}.c": f"int other{i}(int raw) {{ return slug(raw); }}\n" for i in range(20)}
    files |= {"pkg/util.py": "def ping():\n    return 1\n"}
    tree, seed = _index(tmp_path, files)
    _edit(pkg__util_DOT_py="def clean(raw):\n    return raw\n\ndef slug(raw):\n    return raw\n")(tree)

    (tree / "pkg" / "slug.py").write_text("def slug(raw):\n    return raw\n")

    plan = _patch(tree, seed).patch_plan
    decision = _graph_update_decision(enabled=True, seed_edges=seed, patch_plan=plan)

    assert plan.reason.startswith("the edit reaches ")
    assert decision["reason"].endswith(", widest: spelled names, 50")
    assert decision["widest_name"] == "clean"


def test_a_refused_edit_says_which_kind_of_read_widened_it() -> None:
    """The kind and the count: the names and paths stay out of a reason that is stored."""
    from repowise.core.ingestion.type_engine.stored_reads import pack_rows
    from repowise.core.pipeline.incremental.affected import _widest_kind

    secret = ("type", "SecretPlan")
    rows = {f"src/f{i}.ts": [secret, ("callable", "run")] if i < 5 else [secret] for i in range(9)}
    scope = {f"src/f{i}.ts" for i in range(8)}

    said = _widest_kind(
        {"importers": {"src/f1.ts", "src/f2.ts"}}, pack_rows(rows), {secret, ("callable", "run")}, scope
    )

    assert said == ", widest: type name, 8"
    assert _widest_kind({"importers": {"src/f1.ts"}}, None, {secret}, scope) == ", widest: importers, 1"
    # Two types, each read by other files, count together.
    rows = {f"src/f{i}.ts": [secret if i < 5 else ("type", "OtherPlan")] for i in range(8)}
    kinds = {"importers": {f"src/f{i}.ts" for i in range(6)}}
    assert _widest_kind(kinds, pack_rows(rows), {secret, ("type", "OtherPlan")}, scope) == ", widest: type name, 8"
    # A tie goes by alphabet, whatever order the kinds come in.
    for kinds in (["spelled names", "importers"], ["importers", "spelled names"]):
        tied = {kind: {"src/f1.ts"} for kind in kinds}
        assert _widest_kind(tied, None, (), scope) == ", widest: importers, 1"


def test_a_planner_failure_falls_back_to_the_full_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from repowise.core.pipeline.incremental import affected

    def boom(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("resolver exploded")

    tree, seed = _index(tmp_path, _PY)
    _edit(pkg__helpers_DOT_py="def slug(text):\n    return text\n")(tree)
    monkeypatch.setattr(affected, "expand_scope", boom)

    patched = _patch(tree, seed)

    assert not patched.patch_plan.eligible
    assert "patch planning failed" in (patched.patch_plan.reason or "")
    _assert_equals_full(tree, patched, tmp_path)


_NAMED_TWICE = {
    "file": "class make:\n    class Store:\n        def load(self):\n            return 1\n",
    "function": "def make():\n    class Store:\n        def save(self):\n            return 1\n    return Store().save()\n",
}


@pytest.mark.parametrize("before", ["file", "function", "file+function", "function+file"])
@pytest.mark.parametrize("after", ["file", "function", "file+function", "function+file"])
def test_a_python_class_and_a_local_one_with_the_same_id(
    before: str, after: str, tmp_path: Path
) -> None:
    def text(which: str) -> str:
        return "\n\n".join(_NAMED_TWICE[part] for part in which.split("+"))

    use = "from pkg.made import make\n\ndef run():\n    return make()\n"
    tree, seed = _index(tmp_path, {**_PY, "pkg/made.py": text(before), "app/use.py": use})
    (tree / "pkg/made.py").write_text(text(after) + "\nLAST = 1\n")
    _assert_equals_full(tree, _patch(tree, seed), tmp_path)


def test_a_go_interface_assertion_re_resolves_no_other_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    parse_in_process(monkeypatch)
    head = "package app\n\ntype Named interface{ Name() string }\n\ntype T struct{}\n\nfunc (T) Name() string { return \"\" }\n\ntype Other interface{ Name() string }\n\n"
    loop = "package app\n\nfunc Sum{0}(xs []int) int {{\n\tn := 0\n\tfor _, x := range xs {{\n\t\tn += len(xs) + weigh{0}(x)\n\t}}\n\treturn n\n}}\n\nfunc weigh{0}(x int) int {{ return x }}\n"
    files = {
        "go.mod": "module example.com/app\n\ngo 1.22\n",
        "t.go": head + "var _ Named = T{}\n",
        **{f"sum{i}.go": loop.format(i) for i in range(12)},
    }
    repo = PatchedRepo(tmp_path, files)

    plan, wrong, _ = repo.update({**files, "t.go": head + "var _ Other = T{}\n"})

    assert plan.eligible, plan.reason
    assert list(plan.scope) == ["t.go"]
    assert not wrong


#: ``{language: (files, edited file)}``: the edited file calls through a member
#: its base class declares, whose type a third file of the package defines. ``@``
#: is where the body edit goes.
_SAME_PACKAGE = {
    "csharp": (
        {
            "App.csproj": '<Project Sdk="Microsoft.NET.Sdk"></Project>\n',
            "IConfig.cs": "namespace App;\npublic interface IConfig { void Build(); }\n",
            "Base.cs": "namespace App;\npublic abstract class Base {\n    protected IConfig Config => null;\n}\n",
            "Plan.cs": "namespace App;\npublic class Plan : Base {\n    public void Run() { @Config.Build(); }\n}\n",
        },
        "Plan.cs",
    ),
    "java": (
        {
            "src/app/Config.java": "package app;\npublic class Config { public void build() {} }\n",
            "src/app/Base.java": "package app;\npublic abstract class Base {\n    protected Config config = null;\n}\n",
            "src/app/Plan.java": "package app;\npublic class Plan extends Base {\n    public void run() { @config.build(); }\n}\n",
        },
        "src/app/Plan.java",
    ),
    "kotlin": (
        {
            "src/app/Config.kt": "package app\n\nclass Config {\n    fun build() {}\n}\n",
            "src/app/Base.kt": "package app\n\nabstract class Base {\n    protected val config: Config = Config()\n}\n",
            "src/app/Plan.kt": "package app\n\nclass Plan : Base() {\n    fun run() { @config.build() }\n}\n",
        },
        "src/app/Plan.kt",
    ),
    "scala": (
        {
            "src/app/Config.scala": "package app\n\nclass Config {\n  def build(): Unit = {}\n}\n",
            "src/app/Base.scala": "package app\n\nabstract class Base {\n  protected val config: Config = new Config()\n}\n",
            "src/app/Plan.scala": "package app\n\nclass Plan extends Base {\n  def run(): Unit = { @config.build() }\n}\n",
        },
        "src/app/Plan.scala",
    ),
    "swift": (
        {
            "Package.swift": '// swift-tools-version:5.5\nimport PackageDescription\nlet package = Package(name: "App", targets: [.target(name: "App")])\n',
            "Sources/App/Config.swift": "class Config {\n    func build() {}\n}\n",
            "Sources/App/Base.swift": "class Base {\n    let config: Config = Config()\n}\n",
            "Sources/App/Plan.swift": "class Plan: Base {\n    func run() { @config.build() }\n}\n",
        },
        "Sources/App/Plan.swift",
    ),
    "php": (
        {
            "src/Config.php": "<?php\nnamespace App;\nclass Config { public function build() {} }\n",
            "src/Base.php": "<?php\nnamespace App;\nabstract class Base {\n    protected Config $config;\n}\n",
            "src/Plan.php": "<?php\nnamespace App;\nclass Plan extends Base {\n    public function run() { @$this->config->build(); }\n}\n",
        },
        "src/Plan.php",
    ),
    "go": (
        {
            "go.mod": "module example.com/app\n\ngo 1.22\n",
            "config.go": "package app\n\ntype Config struct{}\n\nfunc (c *Config) Build() {}\n",
            "base.go": "package app\n\ntype Base struct {\n\tconfig *Config\n}\n",
            "plan.go": "package app\n\ntype Plan struct{ Base }\n\nfunc (p *Plan) Run() { @p.config.Build() }\n",
        },
        "plan.go",
    ),
}
#: One statement per language that calls nothing.
_BODY_EDIT = {
    "java": "int n = 1; ",
    "csharp": "int n = 1; ",
    "php": "$n = 1; ",
    "go": "n := 1; _ = n; ",
    "swift": "let n = 1; ",
}


@pytest.mark.parametrize("language", _SAME_PACKAGE)
def test_a_patch_reads_the_import_targets_a_full_build_does(
    language: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A same-package edge is drawn after imports are read, so no resolver may count it as one."""
    parse_in_process(monkeypatch)
    files, edited = _SAME_PACKAGE[language]
    first = {path: text.replace("@", "") for path, text in files.items()}
    repo = PatchedRepo(tmp_path, first)

    edit = files[edited].replace("@", _BODY_EDIT.get(language, "val n = 1; "))
    plan, wrong, _ = repo.update({**first, edited: edit})

    assert plan.eligible, plan.reason
    assert not wrong
    assert any("build" in target.lower() and source != target.partition("::")[0] for source, target in repo.full[1])


def test_a_property_setter_is_no_function_of_its_name_in_another_language(tmp_path: Path) -> None:
    """The name tiers leave a setter out, so making ``fmt`` one takes a ``fmt`` away."""
    plain = (
        "class C:\n    @property\n    def value(self):\n        return 1\n\n"
        "    def fmt(self, v):\n        pass\n"
    )
    files = {
        "sw/use.swift": "func go() { fmt() }\n",
        "sw/def.swift": "func fmt() {}\n",
        "api/p.py": plain,
    }
    tree, seed = _index(tmp_path, files)
    _edit(api__p_DOT_py=plain.replace("    def fmt", "    @value.setter\n    def fmt"))(tree)

    patched = _patch(tree, seed)

    assert patched.patch_plan.eligible, patched.patch_plan.reason
    assert "sw/use.swift" in patched.patch_plan.scope
    _assert_equals_full(tree, patched, tmp_path)
