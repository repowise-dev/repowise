"""A patched graph must equal a full rebuild of the same tree.

``build_repo_graph(seed_edges=...)`` reuses the persisted import, call and
heritage edges and re-resolves only the files that changed, but only when the
edit provably left every changed file's cross-file surface alone. These tests
build a Java tree, persist its edges the way the index does, edit it, and
compare the patched graph with a from-scratch build of the edited tree: nodes
with their attributes, and every edge with the fields the index stores. Edits
that change a file's surface, add a file or touch a language the patcher does
not cover must fall back to the full build.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import pytest

from repowise.core.ingestion import GraphBuilder
from repowise.core.pipeline.incremental import build_repo_graph
from repowise.core.pipeline.phase_timing import PhaseTimings

_FILES = {
    "src/com/acme/util/Util.java": """package com.acme.util;

public class Util {
    public static String id() { return "id"; }
    public static int twice(int x) { return x * 2; }
}
""",
    "src/com/acme/util/Clock.java": """package com.acme.util;

public class Clock {
    public static long now() { return 1L; }
}
""",
    "src/com/acme/svc/Base.java": """package com.acme.svc;

public class Base {
    public String name() { return "base"; }
}
""",
    "src/com/acme/svc/Service.java": """package com.acme.svc;

import com.acme.util.Util;

public class Service extends Base {
    public String run() {
        return Util.id() + name();
    }
}
""",
    # Two modules declare ``BuySell``. ``Order`` imports the one in ``a_mod`` while
    # its own package holds the other, so the JVM type-reference pass only picks
    # the right target if it still sees the resolved import of this unchanged file.
    "a_mod/src/com/x/BuySell.java": "package com.x;\npublic class BuySell {}\n",
    "z_mod/src/com/y/BuySell.java": "package com.y;\npublic class BuySell {}\n",
    "z_mod/src/com/y/Order.java": """package com.y;

import com.x.BuySell;

public class Order {
    private BuySell side;
}
""",
    # A parent written with its package: an edit of the package alone picks another type.
    "z_mod/src/com/y/Sell.java": "package com.y;\npublic class Sell extends com.x.BuySell {}\n",
    # A field initializer calls the class's own method: the call resolves onto
    # the same class -> method pair as the structural ``has_method`` link.
    "src/com/acme/svc/Holder.java": """package com.acme.svc;

public class Holder {
    private final String value = compute();
    String compute() { return "x"; }
}
""",
    "src/com/acme/svc/Derived.java": """package com.acme.svc;

public class Derived extends Base {
    @Override
    public String name() { return "derived"; }
}
""",
    "src/com/acme/svc/Other.java": """package com.acme.svc;

import com.acme.util.Util;

public class Other {
    private final Service service = new Service();
    public String go() {
        return service.run() + Util.twice(2);
    }
}
""",
}
_SERVICE = "src/com/acme/svc/Service.java"


def _write(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def _seed_rows(graph_builder: Any) -> dict[str, list]:
    """Full node/edge snapshot as written by the sealed seed cache."""
    from repowise.core.pipeline.incremental.resolution_cache import save_resolutions

    index_dir = Path(graph_builder._repo_path) / ".repowise"
    index_dir.mkdir(exist_ok=True)
    save_resolutions(
        index_dir,
        graph_builder._parsed_files.values(),
        graph_builder.import_resolutions,
        graph_builder._source_map,
        engine_reads=graph_builder.engine_reads,
    )
    graph = graph_builder.graph()
    return {
        "nodes": [(node, dict(attrs)) for node, attrs in graph.nodes(data=True)],
        "edges": [(source, target, dict(attrs)) for source, target, attrs in graph.edges(data=True)],
    }

def _edges(graph_builder: Any) -> set[tuple]:
    return {
        (
            u,
            v,
            d.get("edge_type", "imports"),
            d.get("confidence", 1.0),
            d.get("hint_source"),
            d.get("resolution_origin"),
            tuple(sorted(d.get("imported_names", []))),
            tuple(d.get("call_lines", [])),
            bool(d.get("type_only", False)),
            bool(d.get("deferred", False)),
            bool(d.get("guarded", False)),
        )
        for u, v, d in graph_builder.graph().edges(data=True)
    }


def _nodes(graph_builder: Any) -> dict[str, dict]:
    return {n: dict(d) for n, d in graph_builder.graph().nodes(data=True)}


def _full(tree: Path, dest: Path) -> Any:
    """A from-scratch build of *tree*'s current contents, with its own empty cache."""
    shutil.copytree(tree, dest, ignore=shutil.ignore_patterns(".repowise"))
    return build_repo_graph(dest, [], collect_sources=True)[2]


@pytest.fixture
def indexed(tmp_path: Path) -> tuple[Path, dict[str, list]]:
    """A Java tree that has been built once, plus its persisted edges."""
    tree = tmp_path / "repo"
    _write(tree, _FILES)
    first = build_repo_graph(tree, [], collect_sources=True)[2]
    return tree, _seed_rows(first)


def _patched(tree: Path, seed: dict[str, list]) -> Any:
    graph_builder = build_repo_graph(
        tree, [], collect_sources=True, seed_edges=seed, patch_requested=True
    )[2]
    return graph_builder


def _assert_equals_full(tree: Path, patched: Any, tmp_path: Path) -> None:
    full = _full(tree, tmp_path / "full")
    assert _nodes(patched) == _nodes(full)
    assert _edges(patched) == _edges(full)


def test_body_edit_is_patched_and_equals_a_full_rebuild(
    indexed: tuple[Path, dict[str, list]], tmp_path: Path
) -> None:
    tree, seed = indexed
    (tree / _SERVICE).write_text(
        _FILES[_SERVICE].replace(
            "return Util.id() + name();",
            "Holder holder = new Holder();\n        return Util.id() + Util.twice(1) + name() + holder.compute();",
        )
    )

    patched = _patched(tree, seed)

    assert patched.patch_plan.eligible, patched.patch_plan.reason
    assert patched.patch_plan.scope == (_SERVICE,)
    _assert_equals_full(tree, patched, tmp_path)


def test_phase_timings_identify_the_patched_graph_path(
    indexed: tuple[Path, dict[str, list]]
) -> None:
    tree, seed = indexed
    (tree / _SERVICE).write_text(
        _FILES[_SERVICE].replace(
            "return Util.id() + name();", "return Util.id() + Util.twice(1) + name();"
        )
    )
    timings = PhaseTimings()

    graph_builder = build_repo_graph(
        tree,
        [],
        collect_sources=True,
        seed_edges=seed,
        patch_requested=True,
        changed_paths={_SERVICE},
        timings=timings,
    )[2]

    assert graph_builder.patch_plan.eligible
    assert "rebuild.graph.patch" in timings.totals
    assert "rebuild.graph.full" not in timings.totals
    assert "rebuild.graph" in timings.totals


def test_phase_timings_identify_full_rebuild_after_surface_change(
    indexed: tuple[Path, dict[str, list]]
) -> None:
    tree, seed = indexed
    (tree / _SERVICE).write_text(
        _FILES[_SERVICE].replace("public String run()", "public int run(int value)")
    )
    timings = PhaseTimings()
    messages: list[str] = []

    graph_builder = build_repo_graph(
        tree,
        [],
        collect_sources=True,
        seed_edges=seed,
        patch_requested=True,
        changed_paths={_SERVICE},
        timings=timings,
        log=messages.append,
    )[2]

    assert not graph_builder.patch_plan.eligible
    assert "dependency surface" in (graph_builder.patch_plan.reason or "")
    assert any("Full graph rebuild" in message and "dependency surface" in message for message in messages)
    assert "rebuild.graph.full" in timings.totals
    assert "rebuild.graph.patch" not in timings.totals
    assert "rebuild.graph" in timings.totals


def test_phase_timings_identify_full_path_when_patching_is_not_requested(
    indexed: tuple[Path, dict[str, list]]
) -> None:
    tree, _seed = indexed
    timings = PhaseTimings()

    graph_builder = build_repo_graph(tree, [], collect_sources=True, timings=timings)[2]

    assert not graph_builder.patch_plan.eligible
    assert graph_builder.patch_plan.reason == "feature disabled"
    assert "rebuild.graph.full" in timings.totals
    assert "rebuild.graph.patch" not in timings.totals


def test_removing_an_import_and_call_falls_back_to_full_build(
    indexed: tuple[Path, dict[str, list]], tmp_path: Path
) -> None:
    tree, seed = indexed
    (tree / _SERVICE).write_text(
        _FILES[_SERVICE]
        .replace("import com.acme.util.Util;\n", "")
        .replace("return Util.id() + name();", 'return "x" + name();')
    )

    patched = _patched(tree, seed)

    assert not patched.patch_plan.eligible
    assert "dependency surface" in (patched.patch_plan.reason or "")
    _assert_equals_full(tree, patched, tmp_path)

def test_unchanged_tree_patches_to_the_same_graph(
    indexed: tuple[Path, dict[str, list]], tmp_path: Path
) -> None:
    tree, seed = indexed

    patched = _patched(tree, seed)

    assert patched.patch_plan.eligible
    assert patched.patch_plan.scope == ()
    _assert_equals_full(tree, patched, tmp_path)


def test_detected_unparsed_config_change_forces_full_rebuild(
    indexed: tuple[Path, dict[str, list]], tmp_path: Path
) -> None:
    tree, seed = indexed
    (tree / _SERVICE).write_text(
        _FILES[_SERVICE].replace(
            "return Util.id() + name();", "return Util.id() + Util.twice(1) + name();"
        )
    )

    patched = build_repo_graph(
        tree,
        [],
        collect_sources=True,
        seed_edges=seed,
        patch_requested=True,
        changed_paths={_SERVICE, "pom.xml"},
    )[2]

    assert not patched.patch_plan.eligible
    assert "pom.xml" in (patched.patch_plan.reason or "")
    _assert_equals_full(tree, patched, tmp_path)


def test_resolution_cache_is_written_only_when_requested(tmp_path: Path) -> None:
    tree = tmp_path / "repo"
    _write(tree, {"main.java": "class Main {}\n"})
    cache = tree / ".repowise" / "resolved_imports.pkl"

    build_repo_graph(tree, [], collect_sources=True)
    assert not cache.exists()

    build_repo_graph(tree, [], collect_sources=True, cache_resolutions=True)
    assert cache.is_file()


@pytest.mark.parametrize(
    ("edit", "reason"),
    [
        pytest.param(
            lambda t: (t / _SERVICE).write_text(
                _FILES[_SERVICE].replace("public String run()", "public int run(int a)")
                .replace("return Util.id() + name();", "return a;")
            ),
            "dependency surface",
            id="signature-change",
        ),
        pytest.param(
            lambda t: (t / _SERVICE).write_text(
                _FILES[_SERVICE].replace(" extends Base", "")
            ),
            "dependency surface",
            id="heritage-change",
        ),
        pytest.param(
            lambda t: _write(t, {"z_mod/src/com/y/Sell.java": _FILES["z_mod/src/com/y/Sell.java"].replace("x.B", "y.B")}),
            "dependency surface",
            id="heritage-package-change",
        ),
        pytest.param(
            lambda t: _write(
                t,
                {
                    "src/com/acme/svc/Extra.java": (
                        "package com.acme.svc;\npublic class Extra {}\n"
                    )
                },
            ),
            "file added",
            id="added-file",
        ),
        pytest.param(
            lambda t: (t / "src/com/acme/util/Clock.java").unlink(),
            "file removed",
            id="removed-file",
        ),
    ],
)
def test_surface_changes_fall_back_to_a_full_rebuild(
    indexed: tuple[Path, dict[str, list]], tmp_path: Path, edit: Any, reason: str
) -> None:
    tree, seed = indexed
    edit(tree)

    patched = _patched(tree, seed)

    assert not patched.patch_plan.eligible
    assert reason in (patched.patch_plan.reason or "")
    _assert_equals_full(tree, patched, tmp_path)


def test_unsupported_language_falls_back(tmp_path: Path) -> None:
    tree = tmp_path / "repo"
    helper = "sub f { return 'one'; }\nf();\n"
    _write(tree, {**_FILES, "tools/helper.pl": helper})
    first = build_repo_graph(tree, [], collect_sources=True)[2]
    seed = _seed_rows(first)
    (tree / "tools/helper.pl").write_text(helper.replace("'one'", "'two'"))

    patched = _patched(tree, seed)

    assert not patched.patch_plan.eligible
    assert "perl edits are not patched" in (patched.patch_plan.reason or "")
    _assert_equals_full(tree, patched, tmp_path)


def test_module_level_call_edit_matches_full_build(tmp_path: Path) -> None:
    tree = tmp_path / "module-calls"
    files = {
        "util.py": "def first():\n    return 1\n\ndef second():\n    return 2\n",
        "service.py": "from util import first, second\nfirst()\n",
    }
    _write(tree, files)
    original = build_repo_graph(tree, [], collect_sources=True)[2]
    original_module_calls = {
        (source, target)
        for source, target, attrs in original.graph().edges(data=True)
        if source == "service.py::__module__" and attrs.get("edge_type") == "calls"
    }
    assert original_module_calls == {("service.py::__module__", "util.py::first")}

    (tree / "service.py").write_text(files["service.py"].replace("\nfirst()", "\nsecond()"))

    patched = _patched(tree, _seed_rows(original))

    assert patched.patch_plan.eligible, patched.patch_plan.reason
    patched_module_calls = {
        (source, target)
        for source, target, attrs in patched.graph().edges(data=True)
        if source == "service.py::__module__" and attrs.get("edge_type") == "calls"
    }
    assert patched_module_calls == {("service.py::__module__", "util.py::second")}
    _assert_equals_full(tree, patched, tmp_path / "module-calls-oracle")


def test_a_handler_edit_that_unguards_an_import_matches_full_build(tmp_path: Path) -> None:
    """``except ImportError`` -> ``except Exception`` moves no line and changes
    nothing another file resolves against, so it is a body patch; the edited
    file is re-resolved, so its edge loses the stale mark and closes the cycle."""
    tree = tmp_path / "guarded"
    files = {
        "a.py": "try:\n    from b import B\nexcept ImportError:\n    B = None\nA = 1\n",
        "b.py": "from a import A\nB = 2\n",
    }
    _write(tree, files)
    original = build_repo_graph(tree, [], collect_sources=True)[2]
    assert original.graph()["a.py"]["b.py"]["guarded"] is True

    (tree / "a.py").write_text(files["a.py"].replace("ImportError", "Exception"))

    patched = _patched(tree, _seed_rows(original))

    assert patched.patch_plan.eligible, patched.patch_plan.reason
    assert patched.patch_plan.scope == ("a.py",)
    assert not patched.graph()["a.py"]["b.py"].get("guarded")
    _assert_equals_full(tree, patched, tmp_path / "guarded-oracle")


def test_go_package_clause_change_reaches_its_importers(
    tmp_path: Path,
) -> None:
    tree = tmp_path / "repo"
    _write(
        tree,
        {
            "go.mod": "module example.com/poc\n\ngo 1.22\n",
            "util/util.go": "package util\nfunc First() int { return 1 }\n",
            "service/service.go": (
                "package service\nimport \"example.com/poc/util\"\n"
                "func Run() int { return util.First() }\n"
            ),
        },
    )
    first = build_repo_graph(tree, [], collect_sources=True)[2]
    (tree / "util/util.go").write_text(
        "package utils\nfunc First() int { return 1 }\n"
    )

    patched = _patched(tree, _seed_rows(first))

    assert patched.patch_plan.eligible, patched.patch_plan.reason
    assert patched.patch_plan.scope == ("service/service.go", "util/util.go")
    _assert_equals_full(tree, patched, tmp_path)


def test_override_dispatch_edges_survive_a_body_patch(tmp_path: Path) -> None:
    tree = tmp_path / "repo"
    files = {
        "Base.java": "class Base { public int value() { return 1; } }\n",
        "Derived.java": (
            "class Derived extends Base { @Override public int value() { return 2; } }\n"
        ),
    }
    _write(tree, files)
    first = build_repo_graph(tree, [], collect_sources=True)[2]
    assert any(data.get("edge_type") == "dispatches_to" for _, _, data in first.graph().edges(data=True))
    (tree / "Derived.java").write_text(
        files["Derived.java"].replace("return 2", "return 3")
    )

    patched = _patched(tree, _seed_rows(first))

    assert patched.patch_plan.eligible
    _assert_equals_full(tree, patched, tmp_path)


def test_go_interface_edges_survive_a_body_patch(tmp_path: Path) -> None:
    tree = tmp_path / "repo"
    files = {
        "go.mod": "module example.com/poc\n\ngo 1.22\n",
        "shape.go": "package poc\ntype Sizer interface { Size() int }\n",
        "widget.go": "package poc\ntype Widget struct{}\nfunc (Widget) Size() int { return 1 }\n",
    }
    _write(tree, files)
    first = build_repo_graph(tree, [], collect_sources=True)[2]
    assert any(data.get("edge_type") == "method_implements" for _, _, data in first.graph().edges(data=True))
    (tree / "widget.go").write_text(files["widget.go"].replace("return 1", "return 2"))

    patched = _patched(tree, _seed_rows(first))

    assert patched.patch_plan.eligible
    _assert_equals_full(tree, patched, tmp_path)


# gin's shape: ``engine.trees`` is a ``methodTrees``, declared in a sibling file
# of the package, and a range over it types ``tree.root.getValue``.
_GO_TREE = (
    "package gin\n\ntype node struct{}\n\n"
    "func (n *node) getValue(path string) int { return 0 }\n\n"
    "type leaf struct{}\n\nfunc (l *leaf) getValue(path string) int { return 1 }\n\n"
    "type methodTree struct {\n\tmethod string\n\troot   *node\n}\n\n"
    "type leafTree struct {\n\tmethod string\n\troot   *leaf\n}\n\n"
    "type methodTrees []methodTree\n"
)
_GO_ENGINE = (
    "package gin\n\ntype Engine struct {\n\ttrees methodTrees\n}\n\n"
    "func (engine *Engine) handle(p string) {\n"
    "\tfor _, tree := range engine.trees {\n"
    "\t\tif v := tree.root.getValue(p); v > 0 {\n\t\t\treturn\n\t\t}\n\t}\n}\n"
)


@pytest.mark.parametrize(
    ("old", "new", "patched_scope"),
    [
        # The named container's element changes: the unedited sibling's range
        # now yields a ``leafTree``. Fields, parameters and return types carry
        # the type, so no name scopes it: the update builds in full.
        ("type methodTrees []methodTree", "type methodTrees []leafTree", None),
        # The type stops being a container: the range yields nothing typed.
        ("type methodTrees []methodTree", "type methodTrees struct{}", None),
        # A field's type changes: the sibling spells the field and is re-resolved.
        ("\troot   *node\n}\n\ntype leafTree", "\troot   *leaf\n}\n\ntype leafTree", ("gin.go", "tree.go")),
        # A body edit changes no declaration: only the edited file is resolved.
        ("return 0 }", "return 2 }", ("tree.go",)),
    ],
    ids=["named-container", "container-dropped", "field-type", "body"],
)
def test_go_sibling_declaration_edit_matches_full_build(
    tmp_path: Path, old: str, new: str, patched_scope: tuple[str, ...] | None
) -> None:
    tree = tmp_path / "repo"
    _write(tree, {"go.mod": "module example.com/gin\n\ngo 1.22\n", "tree.go": _GO_TREE, "gin.go": _GO_ENGINE})
    first = build_repo_graph(tree, [], collect_sources=True)[2]
    assert first.graph().has_edge("gin.go::Engine::handle", "tree.go::node::getValue")
    (tree / "tree.go").write_text(_GO_TREE.replace(old, new))

    patched = _patched(tree, _seed_rows(first))

    if patched_scope is None:
        assert not patched.patch_plan.eligible
    else:
        assert patched.patch_plan.eligible, patched.patch_plan.reason
        assert patched.patch_plan.scope == patched_scope
    _assert_equals_full(tree, patched, tmp_path)


def test_go_method_moved_above_its_type_drops_the_seeded_has_method(tmp_path: Path) -> None:
    """The parse owns an edited file's containment edges; the seed must not restore them."""
    tree = tmp_path / "repo"
    _write(
        tree,
        {
            "go.mod": "module example.com/poc\n\ngo 1.22\n",
            "a.go": "package poc\n\ntype A struct{}\n\nfunc (a *A) M() int { return 1 }\n",
        },
    )
    first = build_repo_graph(tree, [], collect_sources=True)[2]
    assert first.graph().has_edge("a.go::A", "a.go::A::M")
    (tree / "a.go").write_text("package poc\n\nfunc (a *A) M() int { return 1 }\n\ntype A struct{}\n")

    patched = _patched(tree, _seed_rows(first))

    assert patched.patch_plan.eligible, patched.patch_plan.reason
    assert patched.patch_plan.scope == ("a.go",)
    _assert_equals_full(tree, patched, tmp_path)


def test_self_call_on_has_method_survives_a_body_patch_of_its_file(
    indexed: tuple[Path, dict[str, list]], tmp_path: Path
) -> None:
    """The call merged onto a scope file's ``has_method`` edge matches a full build."""
    tree, seed = indexed
    holder = "src/com/acme/svc/Holder.java"
    (tree / holder).write_text(_FILES[holder].replace('return "x";', 'return "y";'))

    patched = _patched(tree, seed)

    assert patched.patch_plan.eligible, patched.patch_plan.reason
    assert patched.patch_plan.scope == (holder,)
    _assert_equals_full(tree, patched, tmp_path)


def test_no_seed_means_a_plain_full_build(indexed: tuple[Path, dict[str, list]]) -> None:
    tree, _seed = indexed

    graph_builder = build_repo_graph(tree, [], collect_sources=True)[2]

    assert not graph_builder.patch_plan.eligible
    assert graph_builder.patch_plan.reason == "feature disabled"


def test_patch_resolves_only_the_changed_file(
    indexed: tuple[Path, dict[str, list]], monkeypatch: pytest.MonkeyPatch
) -> None:
    tree, seed = indexed
    (tree / _SERVICE).write_text(_FILES[_SERVICE].replace("Util.id()", "Util.twice(1)"))
    resolved: list[str] = []
    original = GraphBuilder._add_import_edge

    def spy(self: Any, path: str, *args: Any) -> None:
        resolved.append(path)
        original(self, path, *args)

    monkeypatch.setattr(GraphBuilder, "_add_import_edge", spy)

    patched = _patched(tree, seed)

    assert patched.patch_plan.eligible
    assert set(resolved) == {_SERVICE}


@pytest.mark.parametrize(
    ("language", "files", "target", "before", "after"),
    [
        pytest.param(
            "python",
            {
                "util.py": "def first():\n    return 1\n\ndef second():\n    return 2\n",
                "service.py": (
                    "from util import first, second\n\ndef run():\n    return first()\n"
                ),
            },
            "service.py",
            "return first()",
            "return first() + second()",
            id="python-body-only",
        ),
        pytest.param(
            "go",
            {
                "go.mod": "module example.com/poc\n\ngo 1.22\n",
                "util/util.go": (
                    "package util\nfunc First() int { return 1 }\n"
                    "func Second() int { return 2 }\n"
                ),
                "service/shape.go": "package service\ntype Sizer interface { Size() int }\n",
                "service/widget.go": (
                    "package service\ntype Widget struct{}\n"
                    "func (Widget) Size() int { return 1 }\n"
                ),
                "service/service.go": (
                    "package service\nimport \"example.com/poc/util\"\n"
                    "func Run() int { return util.First() }\n"
                ),
            },
            "service/service.go",
            "return util.First()",
            "return util.First() + util.Second()",
            id="go-body-only",
        ),
        pytest.param(
            "csharp",
            {
                "Util.cs": (
                    "namespace Poc;\npublic class Util {\n"
                    "    public static int First() => 1;\n"
                    "    public static int Second() => 2;\n}\n"
                ),
                "Service.cs": (
                    "using Poc;\nnamespace Poc;\npublic class Service {\n"
                    "    public int Run() { return Util.First(); }\n}\n"
                ),
            },
            "Service.cs",
            "return Util.First();",
            "return Util.First() + Util.Second();",
            id="csharp-body-only",
        ),
        pytest.param(
            "kotlin",
            {
                "Util.kt": (
                    "package com.acme\nobject Util {\n"
                    "    fun first(): Int = 1\n    fun second(): Int = 2\n}\n"
                ),
                "Service.kt": (
                    "package com.acme\nclass Service {\n"
                    "    fun run(): Int { return Util.first() }\n}\n"
                ),
            },
            "Service.kt",
            "Util.first()",
            "Util.first() + Util.second()",
            id="kotlin-body-only",
        ),
        pytest.param(
            "rust",
            {
                "Cargo.toml": "[package]\nname = \"poc\"\nversion = \"0.1.0\"\n",
                "src/lib.rs": "pub mod util;\npub mod service;\n",
                "src/util.rs": (
                    "pub fn first() -> i32 { 1 }\n"
                    "pub fn second() -> i32 { 2 }\n"
                ),
                "src/service.rs": (
                    "use crate::util;\npub fn run() -> i32 { util::first() }\n"
                ),
            },
            "src/service.rs",
            "util::first()",
            "util::first() + util::second()",
            id="rust-body-only",
        ),
        pytest.param(
            "ruby",
            {
                "util.rb": (
                    "module Util\n  def self.first; 1; end\n"
                    "  def self.second; 2; end\nend\n"
                ),
                "service.rb": (
                    "require_relative 'util'\nclass Service\n"
                    "  def run; Util.first; end\nend\n"
                ),
            },
            "service.rb",
            "Util.first;",
            "Util.first + Util.second;",
            id="ruby-body-only",
        ),
        pytest.param(
            "php",
            {
                "Util.php": (
                    "<?php\nnamespace Poc;\n"
                    "function first(): int { return 1; }\n"
                    "function second(): int { return 2; }\n"
                ),
                "Service.php": (
                    "<?php\nnamespace Poc;\n"
                    "function run(): int { return first(); }\n"
                ),
            },
            "Service.php",
            "return first();",
            "return first() + second();",
            id="php-body-only",
        ),
        pytest.param(
            "scala",
            {
                "Util.scala": (
                    "package poc\nobject Util { def first: Int = 1; def second: Int = 2 }\n"
                ),
                "Service.scala": (
                    "package poc\nobject Service { def run: Int = Util.first }\n"
                ),
            },
            "Service.scala",
            "Util.first }",
            "Util.first + Util.second }",
            id="scala-body-only",
        ),
        pytest.param(
            "swift",
            {
                "Util.swift": (
                    "public enum Util { static func first() -> Int { 1 }; "
                    "static func second() -> Int { 2 } }\n"
                ),
                "Service.swift": (
                    "public enum Service { static func run() -> Int { Util.first() } }\n"
                ),
            },
            "Service.swift",
            "Util.first()",
            "Util.first() + Util.second()",
            id="swift-body-only",
        ),
        pytest.param(
            "typescript",
            {
                "util.ts": (
                    "export function first(): number { return 1; }\n"
                    "export function second(): number { return 2; }\n"
                ),
                "service.ts": (
                    "import { first, second } from './util';\n"
                    "export function run(): number { return first(); }\n"
                ),
            },
            "service.ts",
            "return first();",
            "return first() + second();",
            id="typescript-body-only",
        ),
        pytest.param(
            "javascript",
            {
                "util.js": (
                    "export function first() { return 1; }\n"
                    "export function second() { return 2; }\n"
                ),
                "service.js": (
                    "import { first, second } from './util.js';\n"
                    "export function run() { return first(); }\n"
                ),
            },
            "service.js",
            "return first();",
            "return first() + second();",
            id="javascript-body-only",
        ),
    ],
)
def test_supported_language_body_edit_matches_full_build(
    tmp_path: Path,
    language: str,
    files: dict[str, str],
    target: str,
    before: str,
    after: str,
) -> None:
    tree = tmp_path / language
    _write(tree, files)
    original = build_repo_graph(tree, [], collect_sources=True)[2]
    (tree / target).write_text(files[target].replace(before, after))

    patched = _patched(tree, _seed_rows(original))

    assert patched.patch_plan.eligible, patched.patch_plan.reason
    assert patched.patch_plan.scope == (target,)
    _assert_equals_full(tree, patched, tmp_path / f"{language}-oracle")


def test_rust_trait_impl_does_not_hide_a_type_use_on_patch(tmp_path: Path) -> None:
    """A seeded ``impl Trait for T`` edge must not make ``T`` a second owner of ``Trait``."""
    tree = tmp_path / "rust"
    user = "src/user.rs"
    _write(
        tree,
        {
            "Cargo.toml": "[package]\nname = \"poc\"\nversion = \"0.1.0\"\n",
            "src/lib.rs": "pub mod errors;\npub mod user;\n",
            "src/errors.rs": (
                "pub trait ToErrorValue { fn show(&self) -> i32; }\n"
                "impl<T: Copy> ToErrorValue for T { fn show(&self) -> i32 { 1 } }\n"
            ),
            user: "pub fn run(input: impl ToErrorValue) -> i32 { 1 }\n",
        },
    )
    original = build_repo_graph(tree, [], collect_sources=True)[2]
    assert "ToErrorValue" in original.graph()[user]["src/errors.rs"]["imported_names"]
    (tree / user).write_text("pub fn run(input: impl ToErrorValue) -> i32 { 2 }\n")

    patched = _patched(tree, _seed_rows(original))

    assert patched.patch_plan.eligible, patched.patch_plan.reason
    assert patched.patch_plan.scope == (user,)
    _assert_equals_full(tree, patched, tmp_path / "rust-oracle")


def test_ruby_spec_mirror_edge_survives_a_body_patch(tmp_path: Path) -> None:
    tree = tmp_path / "ruby"
    spec_path = "spec/lib/rack/protection/base_spec.rb"
    subject_path = "lib/rack/protection/base.rb"
    _write(
        tree,
        {
            subject_path: (
                "module Rack\n  module Protection\n    class Base\n    end\n"
                "  end\nend\n"
            ),
            spec_path: (
                "RSpec.describe Rack::Protection::Base do\n"
                "  value = 1\nend\n"
            ),
        },
    )
    original = build_repo_graph(tree, [], collect_sources=True)[2]
    original_edges = _edges(original)
    assert any(
        source == spec_path and target == subject_path and kind == "imports"
        for source, target, kind, *_ in original_edges
    )
    (tree / spec_path).write_text(
        (tree / spec_path).read_text().replace("value = 1", "value = 2")
    )

    patched = _patched(tree, _seed_rows(original))

    assert patched.patch_plan.eligible, patched.patch_plan.reason
    assert patched.patch_plan.scope == (spec_path,)
    assert any(
        source == spec_path
        and target == subject_path
        and kind == "imports"
        and hint_source == "spec_mirror"
        for source, target, kind, _confidence, hint_source, *_ in _edges(patched)
    )
    _assert_equals_full(tree, patched, tmp_path / "ruby-oracle")


def test_registration_edge_survives_a_registrar_body_patch(tmp_path: Path) -> None:
    tree = tmp_path / "registrars"
    registrar_path = "registry.py"
    handler_path = "handlers.py"
    _write(
        tree,
        {
            registrar_path: (
                "_HANDLERS = []\n"
                "def register(fn):\n"
                "    _HANDLERS.append(fn)\n"
                "    marker = 1\n"
                "    return fn\n"
            ),
            handler_path: (
                "from registry import register\n\n"
                "@register\n"
                "def handle():\n"
                "    return 1\n"
            ),
        },
    )
    original = build_repo_graph(tree, [], collect_sources=True)[2]
    def has_registration_edge(graph_builder: Any) -> bool:
        return any(
            source == registrar_path + "::register"
            and target == handler_path + "::handle"
            and edge_type == "references"
            and hint_source == "decorator_registration"
            for source, target, edge_type, _confidence, hint_source, *_ in _edges(graph_builder)
        )

    assert has_registration_edge(original)
    (tree / registrar_path).write_text(
        (tree / registrar_path).read_text().replace("marker = 1", "marker = 2")
    )

    patched = _patched(tree, _seed_rows(original))

    assert patched.patch_plan.eligible, patched.patch_plan.reason
    assert patched.patch_plan.scope == (registrar_path,)
    assert has_registration_edge(patched)
    _assert_equals_full(tree, patched, tmp_path / "registrars-oracle")


def test_a_patch_that_re_resolves_no_file_keeps_the_spring_bean_edge_with_no_call_resolver(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import repowise.core.ingestion.call_resolver as call_resolver
    from repowise.core.ingestion import spring_beans

    tree = tmp_path / "beans"
    head = "import org.springframework.context.annotation.*;\n"
    _write(
        tree,
        {
            "Config.java": head
            + "@Configuration class Config {\n"
            + '  @Bean @Qualifier("a") Client a() { return null; }\n}\n',
            "Use.java": head
            + '@Component class Use {\n  Use(@Qualifier("a") Client client) {}\n}\n',
        },
    )
    seed = _seed_rows(build_repo_graph(tree, [], collect_sources=True)[2])
    assert "spring_bean" in {attrs.get("hint_source") for *_, attrs in seed["edges"]}
    read: list[str] = []
    real = spring_beans.read
    monkeypatch.setattr(spring_beans, "read", lambda text: read.append(text) or real(text))
    built: list[bool] = []
    with monkeypatch.context() as patch:
        # The framework pass logs what it raises, so a stub that raises would hide the call.
        patch.setattr(call_resolver, "CallResolver", lambda *_a, **_k: built.append(True))
        patched = _patched(tree, seed)

    assert patched.patch_plan.scope == ()
    assert built == []
    # A run drops the scans it does not use: the build after the patch reads a file whose scan
    # is lost.
    build_repo_graph(tree, [], collect_sources=True)
    assert read == []
    _assert_equals_full(tree, patched, tmp_path / "beans-oracle")


# Documentation is the one kind of file a patch may add, remove or edit outside
# PATCHABLE_LANGUAGES: it gives the graph only its own file node. Every case
# below, accepted or refused, must leave the same graph as a full rebuild.
_DOCS_TREE = {
    "util.py": "def helper():\n    return 1\n",
    "main.py": "from orphan import orphan\nfrom util import helper\n\ndef run():\n    return helper() + orphan()\n",
    "web/view.ts": (
        "import { fmt } from './fmt';\n"
        "import guide from './guide.md';\n"
        "import { later } from './later';\n"
        "export function view() { return fmt(guide) + later(); }\n"
    ),
    "web/fmt.ts": "export function fmt(s: string) { return s; }\n",
    "web/guide.md": "# Guide\n",
    "web/tsconfig.json": '{"compilerOptions": {"baseUrl": ".", "paths": {"@w/*": ["./*"]}}}\n',
    "README.md": "# Demo\n\nRun `main.py`.\n",
    "docs/notes.md": "# Notes\n",
    "docs/intro.mdx": "import { fmt } from '../web/fmt'\n\n# Intro\n",
    "docs/README.md": "# Docs\n",
    # Two source files under the ``index`` stem: a bucket of two answers no
    # import-free lookup, so an ``index.md`` may join it.
    "web/index.ts": "export { fmt } from './fmt';\n",
    "lib/index.js": "export const one = 1;\n",
    # ``Shape`` and ``Kind`` are used with no import: the type-reference pass
    # takes the only file of that stem. ``shape`` holds one file, ``kind`` two.
    "web/shape.ts": "export interface Shape { w: number }\n",
    "web/draw.ts": "export function draw(s: Shape) { return s.w; }\n",
    "web/kind.ts": "export interface Kind { k: string }\n",
    "web/pick.ts": "export function pick(k: Kind) { return k.k; }\n",
    "docs/kind.md": "# Kind\n",
}


def _edit(rel: str, text: str) -> Any:
    return lambda t: (t / rel).write_text(text)


def _remove(rel: str) -> Any:
    return lambda t: (t / rel).unlink()


def _add(rel: str, text: str) -> Any:
    return lambda t: _write(t, {rel: text})


def _both(*edits: Any) -> Any:
    def apply(t: Path) -> None:
        for edit in edits:
            edit(t)

    return apply


@pytest.fixture
def docs_indexed(tmp_path: Path) -> tuple[Path, dict[str, list]]:
    tree = tmp_path / "docs-repo"
    _write(tree, _DOCS_TREE)
    first = build_repo_graph(tree, [], collect_sources=True)[2]
    return tree, _seed_rows(first)


@pytest.mark.parametrize(
    ("edit", "scope", "removed"),
    [
        pytest.param(_edit("README.md", "# Demo\n\nRewritten.\n"), ("README.md",), (), id="edit-md"),
        pytest.param(_add("CHANGELOG.md", "# 1.0\n"), ("CHANGELOG.md",), (), id="add-md"),
        pytest.param(_remove("docs/notes.md"), (), ("docs/notes.md",), id="remove-md"),
        pytest.param(
            _both(_remove("docs/notes.md"), _add("docs/archive/notes-2026.md", "# Notes\n")),
            ("docs/archive/notes-2026.md",),
            ("docs/notes.md",),
            id="rename-md",
        ),
        pytest.param(
            _both(
                _add("CHANGELOG.md", "# 1.0\n"),
                _edit("web/fmt.ts", "export function fmt(s: string) { s.trim(); return s; }\n"),
            ),
            ("CHANGELOG.md", "web/fmt.ts"),
            (),
            id="add-md-with-body-edit",
        ),
        # Code imports it, but an edit keeps the path and its (empty) surface.
        pytest.param(_edit("web/guide.md", "# Guide\n\nMore.\n"), ("web/guide.md",), (), id="edit-imported-md"),
        # Directory-index docs that share a stem only with prose or with 2+ sources.
        pytest.param(_add("web/README.md", "# Web\n"), ("web/README.md",), (), id="add-readme-beside-readmes"),
        pytest.param(_remove("docs/README.md"), (), ("docs/README.md",), id="remove-one-of-two-readmes"),
        pytest.param(_remove("README.md"), (), ("README.md",), id="remove-root-readme"),
        pytest.param(_add("docs/index.md", "# Home\n"), ("docs/index.md",), (), id="add-index-md-beside-sources"),
    ],
)
def test_documentation_changes_are_patched_and_equal_a_full_rebuild(
    docs_indexed: tuple[Path, dict[str, list]],
    tmp_path: Path,
    edit: Any,
    scope: tuple[str, ...],
    removed: tuple[str, ...],
) -> None:
    tree, seed = docs_indexed
    edit(tree)

    patched = _patched(tree, seed)

    assert patched.patch_plan.eligible, patched.patch_plan.reason
    assert patched.patch_plan.scope == scope
    assert patched.patch_plan.removed == removed
    for path in removed:
        assert path not in patched.graph()
        assert f"{path}::__module__" not in patched.graph()
    _assert_equals_full(tree, patched, tmp_path)


@pytest.mark.parametrize(
    ("edit", "reason"),
    [
        pytest.param(_remove("web/guide.md"), "web/guide.md: an import may resolve to it", id="removed-md-imported-by-code"),
        pytest.param(_add("docs/later.md", "# Later\n"), "docs/later.md: an import may resolve to it", id="added-md-named-by-import"),
        # Same stem as fmt.ts: stem-map lookups would see two candidates.
        pytest.param(_add("docs/fmt.md", "# fmt\n"), "docs/fmt.md: changes what its import stem resolves to", id="added-md-stem-collision"),
        # The only ``shape`` file stops being the only one: draw.ts loses its type edge.
        pytest.param(_add("docs/shape.md", "# Shape\n"), "docs/shape.md: changes what its import stem resolves to", id="added-md-hides-type-target"),
        # kind.ts becomes the only ``kind`` file: pick.ts gains a type edge.
        pytest.param(_remove("docs/kind.md"), "docs/kind.md: changes what its import stem resolves to", id="removed-md-reveals-type-target"),
        pytest.param(
            _edit("web/tsconfig.json", '{"compilerOptions": {"baseUrl": "."}}\n'),
            "json edits are not patched",
            id="tsconfig-edit",
        ),
        pytest.param(_add("web/package.json", '{"name": "web"}\n'), "web/package.json: a graph step reads this json file as config", id="manifest-added"),
        # The TypeScript warmup reads .mdx imports from disk.
        pytest.param(
            _edit("docs/intro.mdx", "import { fmt } from '../web/view'\n\n# Intro\n"),
            "markdown edits are not patched",
            id="mdx-edit",
        ),
        pytest.param(_add("docs/more.mdx", "# More\n"), "docs/more.mdx: file added", id="mdx-added"),
    ],
)
def test_changes_that_can_reach_other_files_fall_back(
    docs_indexed: tuple[Path, dict[str, list]], tmp_path: Path, edit: Any, reason: str
) -> None:
    tree, seed = docs_indexed
    edit(tree)

    patched = _patched(tree, seed)

    assert not patched.patch_plan.eligible
    assert reason in (patched.patch_plan.reason or "")
    _assert_equals_full(tree, patched, tmp_path)


@pytest.mark.parametrize(
    ("edit", "reached"),
    [
        # main.py imports orphan, which no file declared: a new one gives it a call edge.
        pytest.param(_add("orphan.py", "def orphan():\n    return 2\n"), "main.py", id="new-definer-of-an-import"),
        # view.ts imports './later', unresolved until this file exists.
        pytest.param(_add("web/later.ts", "export const later = () => 1;\n"), "web/view.ts", id="new-import-target"),
        pytest.param(_remove("util.py"), "main.py", id="removed-import-target"),
    ],
)
def test_source_adds_and_removes_re_resolve_the_files_they_reach(
    docs_indexed: tuple[Path, dict[str, list]], tmp_path: Path, edit: Any, reached: str
) -> None:
    tree, seed = docs_indexed
    edit(tree)

    patched = _patched(tree, seed)

    assert patched.patch_plan.eligible, patched.patch_plan.reason
    assert patched.patch_plan.refresh
    assert reached in patched.patch_plan.scope
    _assert_equals_full(tree, patched, tmp_path)


def test_new_definer_of_an_imported_name_changes_an_unchanged_files_edges(
    docs_indexed: tuple[Path, dict[str, list]], tmp_path: Path
) -> None:
    """Why an added source file widens the scope: it rewires a file it never touched."""
    tree, seed = docs_indexed
    before = {(u, v) for u, v, *_ in _edges(_patched(tree, seed)) if u.startswith("main.py")}
    _write(tree, {"orphan.py": "def orphan():\n    return 2\n"})

    full = _full(tree, tmp_path / "full")

    after = {(u, v) for u, v, *_ in _edges(full) if u.startswith("main.py")}
    assert after - before, "the fixture must show an unchanged file gaining an edge"


@pytest.mark.parametrize(
    ("edit", "edge", "present_after"),
    [
        pytest.param(_add("docs/shape.md", "# Shape\n"), ("web/draw.ts", "web/shape.ts"), False, id="hide"),
        pytest.param(_remove("docs/kind.md"), ("web/pick.ts", "web/kind.ts"), True, id="reveal"),
    ],
)
def test_a_doc_can_change_an_unchanged_files_type_edge(
    docs_indexed: tuple[Path, dict[str, list]], tmp_path: Path, edit: Any, edge: tuple, present_after: bool
) -> None:
    """Why a doc that changes a one-file stem bucket must fall back."""
    tree, seed = docs_indexed
    assert (edge in {(u, v) for u, v, _ in seed["edges"]}) is not present_after
    edit(tree)

    full = _full(tree, tmp_path / "full")

    assert (edge in {(u, v) for u, v, *_ in _edges(full)}) is present_after


def test_doc_displacing_a_stem_lookup_the_import_does_not_spell_falls_back(tmp_path: Path) -> None:
    """Ruby looks ``require 'foo-bar'`` up as ``foo_bar``: no import text names the doc."""
    tree = tmp_path / "repo"
    _write(
        tree,
        {
            "app/main.rb": "require 'foo-bar'\n\ndef run\n  FooBar.go\nend\n",
            "lib/a/foo_bar.rb": "class FooBar\n  def self.go; 1; end\nend\n",
            "lib/b/foo_bar.rb": "class FooBar2\n  def self.go; 2; end\nend\n",
        },
    )
    seed = _seed_rows(build_repo_graph(tree, [], collect_sources=True)[2])
    # Fewer path parts: the root doc becomes the stem's best candidate.
    _write(tree, {"foo_bar.md": "# Foo bar\n"})

    patched = _patched(tree, seed)

    assert patched.patch_plan.reason == "foo_bar.md: changes what its import stem resolves to"
    _assert_equals_full(tree, patched, tmp_path)


def test_unparsed_previously_indexed_file_is_not_treated_as_removed(
    docs_indexed: tuple[Path, dict[str, list]], monkeypatch: pytest.MonkeyPatch
) -> None:
    from repowise.core.pipeline.incremental import graph as graph_mod

    tree, seed = docs_indexed
    (tree / "docs/notes.md").write_text("# Notes\n\nEdited.\n")
    real = graph_mod._parse_misses

    def drop_notes(cached_hits, to_parse, *args, **kwargs):
        merged = real(cached_hits, to_parse, *args, **kwargs)
        for idx, (fi, _src), _hash in to_parse:
            if fi.path == "docs/notes.md":
                merged.pop(idx, None)
        return merged

    monkeypatch.setattr(graph_mod, "_parse_misses", drop_notes)

    patched = _patched(tree, seed)

    assert not patched.patch_plan.eligible
    assert patched.patch_plan.reason == "docs/notes.md: could not be parsed"


@pytest.mark.parametrize(
    ("edit", "doc"),
    [
        # Shares its stem only with prose, so the stem rule alone would patch.
        pytest.param(_remove("pkg/README.md"), "pkg/README.md", id="remove-named-readme"),
        # A unique stem the import never spells (``#notes``).
        pytest.param(_add("pkg/CHANGES.md", "# Changes\n"), "pkg/CHANGES.md", id="add-named-doc"),
    ],
)
def test_doc_a_manifest_names_falls_back(tmp_path: Path, edit: Any, doc: str) -> None:
    """package.json maps ``#docs`` and ``#notes`` onto docs no import's text spells."""
    tree = tmp_path / "repo"
    _write(
        tree,
        {
            "README.md": "# Root\n",
            "pkg/package.json": (
                '{"name": "pkg", "imports": {"#docs": "./README.md", "#notes": "./CHANGES.md"}}\n'
            ),
            "pkg/README.md": "# Pkg\n",
            "pkg/a.ts": "import docs from '#docs';\nimport notes from '#notes';\nexport const a = docs + notes;\n",
        },
    )
    seed = _seed_rows(build_repo_graph(tree, [], collect_sources=True)[2])
    assert ("pkg/a.ts", "pkg/README.md") in {(u, v) for u, v, _ in seed["edges"]}
    edit(tree)

    patched = _patched(tree, seed)

    assert patched.patch_plan.reason == f"{doc}: a manifest names it"
    _assert_equals_full(tree, patched, tmp_path)




# C and C++: headers, out-of-line method definitions that calls resolve onto,
# header/implementation pairs (``util.c`` does not include ``util.h``), a
# function-like macro, a registration marker the warmup reads from source, and
# the facts the resolver reads from another file's text (a pure virtual, a
# class template's parameters, an alias).
_CPP_TREE = {
    "src/base.h": "#pragma once\nnamespace acme {\nusing Count = int;\n}\n",
    "src/widget.h": (
        "#pragma once\n"
        '#include "base.h"\n'
        "namespace acme {\n"
        "class Base { public: virtual int size() const; };\n"
        "class Widget : public Base {\n"
        "public:\n"
        "  int size() const override;\n"
        "  int twice() const;\n"
        "};\n"
        "inline int helper(int x) { return x + 1; }\n"
        "#define SQUARE(x) ((x) * (x))\n"
        "}\n"
    ),
    "src/widget.cpp": (
        '#include "widget.h"\n'
        "namespace acme {\n"
        "int Base::size() const { return 0; }\n"
        "int Widget::size() const { return helper(1); }\n"
        "int Widget::twice() const { return size() * 2; }\n"
        "}\n"
    ),
    "src/main.cpp": (
        '#include "widget.h"\n'
        '#include "shape.h"\n'
        "int run() {\n"
        "  acme::Widget w;\n"
        "  return w.twice() + SQUARE(2);\n"
        "}\n"
        "int measure(const Shape& s) { return s.area(); }\n"
    ),
    "src/shape.h": (
        "#pragma once\n"
        "class Shape { public: virtual int area() const = 0; };\n"
        "template <typename T>\n"
        "class Box : public T {\n"
        "public:\n"
        "  int area() const { return 1; }\n"
        "};\n"
    ),
    "src/util.h": "int c_util(int a);\nint c_other(int a);\n",
    "src/util.c": (
        "int c_util(int a) { return a; }\n"
        "int c_other(int a) { return a + 1; }\n"
    ),
    "src/cmain.c": '#include "util.h"\nint c_main(void) { return c_util(1); }\n',
    "src/plugin.cpp": (
        '#include "widget.h"\n'
        "// PYBIND11_MODULE registers this file at load time.\n"
        "int plugin() { return acme::helper(2); }\n"
    ),
}


@pytest.fixture
def cpp_indexed(tmp_path: Path) -> tuple[Path, dict[str, list]]:
    tree = tmp_path / "cpp"
    _write(tree, _CPP_TREE)
    first = build_repo_graph(tree, [], collect_sources=True)[2]
    return tree, _seed_rows(first)


def _replace(rel: str, old: str, new: str) -> Any:
    def apply(t: Path) -> None:
        text = _CPP_TREE[rel]
        assert old in text
        (t / rel).write_text(text.replace(old, new))

    return apply


@pytest.mark.parametrize(
    ("edit", "scope"),
    [
        pytest.param(
            _replace("src/widget.cpp", "return size() * 2;", "return size() * 2 + helper(3);"),
            ("src/widget.cpp",),
            id="cpp-method-body",
        ),
        pytest.param(
            _replace("src/main.cpp", "w.twice() + SQUARE(2)", "w.size() + SQUARE(2)"),
            ("src/main.cpp",),
            id="cpp-call-retargeted",
        ),
        pytest.param(
            _replace("src/widget.h", "return x + 1;", "return x + 2;"),
            ("src/widget.h",),
            id="header-inline-body",
        ),
        pytest.param(
            _replace("src/widget.h", "((x) * (x))", "((x) * (x) * 1)"),
            ("src/widget.h",),
            id="header-macro-body",
        ),
        pytest.param(
            _replace("src/util.c", "return a;", "return c_other(a);"),
            ("src/util.c",),
            id="c-body-with-header-pair",
        ),
        pytest.param(
            _replace("src/plugin.cpp", "// PYBIND11_MODULE registers", "// Registers"),
            ("src/plugin.cpp",),
            id="registration-marker-removed",
        ),
        pytest.param(
            _replace("src/plugin.cpp", "acme::helper(2)", "std::acme::helper(2)"),
            ("src/plugin.cpp",),
            id="call-moved-into-a-std-namespace",
        ),
        pytest.param(
            _both(
                _replace("src/widget.cpp", "return helper(1);", "return helper(2);"),
                _replace("src/util.c", "return a + 1;", "return a + 2;"),
            ),
            ("src/util.c", "src/widget.cpp"),
            id="c-and-cpp-bodies",
        ),
    ],
)
def test_cpp_body_edits_are_patched_and_equal_a_full_rebuild(
    cpp_indexed: tuple[Path, dict[str, list]],
    tmp_path: Path,
    edit: Any,
    scope: tuple[str, ...],
) -> None:
    tree, seed = cpp_indexed
    edit(tree)

    patched = _patched(tree, seed)

    assert patched.patch_plan.eligible, patched.patch_plan.reason
    assert not patched.patch_plan.refresh
    assert patched.patch_plan.scope == scope
    _assert_equals_full(tree, patched, tmp_path / "cpp-oracle")


def test_a_patch_that_re_resolves_no_file_builds_no_call_resolver(
    cpp_indexed: tuple[Path, dict[str, list]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The snapshot's declaration pairing stands; the resolver would answer no site."""
    tree, seed = cpp_indexed
    assert any(attrs.get("defined_by") for _, attrs in seed["nodes"])
    import repowise.core.ingestion.call_resolver as call_resolver

    def refuse(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("call resolver built for an empty scope")

    with monkeypatch.context() as patch:
        patch.setattr(call_resolver, "CallResolver", refuse)
        patched = _patched(tree, seed)

    assert patched.patch_plan.eligible, patched.patch_plan.reason
    assert patched.patch_plan.scope == ()
    assert patched.external_call_sites == {}
    _assert_equals_full(tree, patched, tmp_path / "cpp-oracle")


def _updated(
    tree: Path, seed: dict[str, list], changed: set[str], added: frozenset[str] = frozenset()
) -> Any:
    """The graph of an update whose diff reports *changed*, *added* among them."""
    return build_repo_graph(
        tree,
        [],
        collect_sources=True,
        seed_edges=seed,
        patch_requested=True,
        changed_paths=changed,
        presence_changed=set(added),
    )[2]


def test_an_edit_an_earlier_update_indexed_keeps_the_patch(
    cpp_indexed: tuple[Path, dict[str, list]], tmp_path: Path
) -> None:
    """The diff is against a commit, so it reports an uncommitted edit until its commit is synced."""
    tree, seed = cpp_indexed
    _replace("src/widget.cpp", "size() * 2", "helper(size())")(tree)
    first = _updated(tree, seed, {"src/widget.cpp"})
    assert first.patch_plan.scope == ("src/widget.cpp",), first.patch_plan.reason

    _replace("src/plugin.cpp", "acme::helper(2)", "acme::helper(3) + SQUARE(2)")(tree)
    both = {"src/widget.cpp", "src/plugin.cpp"}
    second = _updated(tree, _seed_rows(first), both)
    assert second.patch_plan.eligible, second.patch_plan.reason
    assert second.patch_plan.scope == ("src/plugin.cpp",)
    _assert_equals_full(tree, second, tmp_path / "second-edit")

    # The commit of both edits: nothing left to resolve.
    third = _updated(tree, _seed_rows(second), both)
    assert third.patch_plan.eligible, third.patch_plan.reason
    assert third.patch_plan.scope == ()
    _assert_equals_full(tree, third, tmp_path / "commit")


def test_an_untracked_file_an_earlier_update_indexed_keeps_the_patch(
    cpp_indexed: tuple[Path, dict[str, list]], tmp_path: Path
) -> None:
    tree, seed = cpp_indexed
    extra = "src/extra.cpp"
    _write(tree, {extra: '#include "widget.h"\nint extra() { return acme::helper(4); }\n'})
    first = _updated(tree, seed, {extra}, added=frozenset({extra}))

    _replace("src/plugin.cpp", "acme::helper(2)", "acme::helper(3)")(tree)
    second = _updated(
        tree, _seed_rows(first), {extra, "src/plugin.cpp"}, added=frozenset({extra})
    )

    assert second.patch_plan.eligible, second.patch_plan.reason
    assert second.patch_plan.scope == ("src/plugin.cpp",)
    _assert_equals_full(tree, second, tmp_path / "untracked")


def test_a_parse_the_snapshot_never_saw_still_rebuilds(
    cpp_indexed: tuple[Path, dict[str, list]], tmp_path: Path
) -> None:
    """A build that saved only its parse leaves the edit cached but missing from the seed."""
    tree, seed = cpp_indexed
    _replace("src/widget.cpp", "size() * 2", "helper(size())")(tree)
    build_repo_graph(tree, [], collect_sources=True)

    rebuilt = _updated(tree, seed, {"src/widget.cpp"})

    assert not rebuilt.patch_plan.eligible
    assert "do not match the parse cache" in (rebuilt.patch_plan.reason or "")
    _assert_equals_full(tree, rebuilt, tmp_path / "parse-ahead")


def _refreshed_empty_patch(tree: Path, seed: dict[str, list], **seed_args: Any) -> Any:
    """A builder seeded from *seed* that re-resolves no file and re-runs the whole-graph passes."""
    from repowise.core.ingestion import ASTParser, FileTraverser

    builder = GraphBuilder(repo_path=tree)
    parser = ASTParser()
    for fi in FileTraverser(tree).traverse():
        builder.add_file(parser.parse_file(fi, Path(fi.abs_path).read_bytes()))
    builder.seed_graph_snapshot(seed, **seed_args)
    builder.build(scope=frozenset(), refresh_global=True)
    return builder


def test_a_patch_that_drops_a_file_pairs_afresh(
    cpp_indexed: tuple[Path, dict[str, list]], tmp_path: Path
) -> None:
    """util.c held the bodies util.h's prototypes paired with; the seed's stamps are stale."""
    tree, seed = cpp_indexed
    (tree / "src/util.c").unlink()

    patched = _refreshed_empty_patch(tree, seed, drop_paths=["src/util.c"])

    stamped = [n for n, d in patched.graph().nodes(data=True) if d.get("defined_by")]
    assert not [n for n in stamped if n.startswith("src/util.h")]
    full = _full(tree, tmp_path / "full")
    assert _nodes(patched) == _nodes(full)


def test_cpp_header_pair_edges_survive_a_patch_of_either_side(
    cpp_indexed: tuple[Path, dict[str, list]], tmp_path: Path
) -> None:
    """The pair edges come from paths, not resolution: a patch must keep both."""
    tree, seed = cpp_indexed
    pairs = {("src/util.c", "src/util.h"), ("src/util.h", "src/util.c")}
    assert pairs <= {(u, v) for u, v, _ in seed["edges"]}
    _replace("src/util.c", "return a;", "return a * 2;")(tree)
    (tree / "src/util.h").write_text(_CPP_TREE["src/util.h"] + "/* declarations */\n")

    patched = _patched(tree, seed)

    assert patched.patch_plan.eligible, patched.patch_plan.reason
    assert pairs <= {(u, v) for u, v in patched.graph().edges()}
    _assert_equals_full(tree, patched, tmp_path / "pairs-oracle")


@pytest.mark.parametrize(
    ("edit", "reached"),
    [
        pytest.param(
            _both(
                _replace("src/widget.h", "  int twice() const;\n", "  int twice() const;\n  int thrice() const;\n"),
                _replace("src/main.cpp", "w.twice()", "w.thrice()"),
            ),
            "src/main.cpp",
            id="header-declaration-added",
        ),
        pytest.param(
            _replace("src/widget.cpp", "int Widget::twice() const", "long Widget::twice() const"),
            "src/main.cpp",
            id="definition-signature-changed",
        ),
        # main.cpp already reaches base.h through widget.h: its reach is unchanged.
        pytest.param(
            _replace("src/main.cpp", '#include "shape.h"\n', '#include "shape.h"\n#include "base.h"\n'),
            "src/main.cpp",
            id="include-of-a-reached-header",
        ),
        pytest.param(
            _add("src/extra.cpp", "int extra() { return c_util(2); }\n"), "src/extra.cpp", id="cpp-file-added"
        ),
        # Facts the parse does not record, read off the header's text.
        pytest.param(
            _replace("src/shape.h", "area() const = 0;", "area() const;"),
            "src/main.cpp",
            id="pure-virtual-dropped",
        ),
        pytest.param(
            _replace("src/shape.h", "template <typename T>\nclass Box : public T", "template <typename U>\nclass Box : public U"),
            "src/shape.h",
            id="template-parameter-renamed",
        ),
        pytest.param(
            _replace("src/base.h", "using Count = int;", "using Count = long;"),
            "src/base.h",
            id="alias-target-changed",
        ),
        # util.h loses its pair edge to util.c, whose definitions go by name.
        pytest.param(_remove("src/util.c"), "src/cmain.c", id="c-file-removed"),
    ],
)
def test_cpp_edits_other_files_see_re_resolve_the_files_they_reach(
    cpp_indexed: tuple[Path, dict[str, list]], tmp_path: Path, edit: Any, reached: str
) -> None:
    tree, seed = cpp_indexed
    edit(tree)

    patched = _patched(tree, seed)

    assert patched.patch_plan.eligible, patched.patch_plan.reason
    assert patched.patch_plan.refresh
    assert reached in patched.patch_plan.scope
    _assert_equals_full(tree, patched, tmp_path / "cpp-oracle")


@pytest.mark.parametrize(
    ("edit", "reason"),
    [
        # Every file that includes widget.h now reaches util.h and util.c.
        pytest.param(
            _replace("src/widget.h", '#include "base.h"\n', '#include "base.h"\n#include "util.h"\n'),
            "src/widget.h: the files its includes reach changed",
            id="header-include-added",
        ),
        pytest.param(
            _replace("src/widget.h", '#include "base.h"\n', ""),
            "src/widget.h: the files its includes reach changed",
            id="header-include-removed",
        ),
    ],
)
def test_cpp_edits_that_move_include_reach_fall_back(
    cpp_indexed: tuple[Path, dict[str, list]], tmp_path: Path, edit: Any, reason: str
) -> None:
    tree, seed = cpp_indexed
    edit(tree)
    timings = PhaseTimings()

    patched = build_repo_graph(
        tree, [], collect_sources=True, seed_edges=seed, patch_requested=True, timings=timings
    )[2]

    assert not patched.patch_plan.eligible
    assert patched.patch_plan.reason == reason
    assert {"rebuild.graph.patch", "rebuild.graph.full"} <= set(timings.totals)
    _assert_equals_full(tree, patched, tmp_path / "cpp-oracle")


@pytest.mark.parametrize(
    "edit",
    [
        pytest.param(
            _replace("src/main.cpp", '#include "shape.h"\n', '#include "shape.h"\n#include "util.h"\n'),
            id="unit-includes-a-new-header",
        ),
        pytest.param(
            _replace("src/plugin.cpp", '#include "widget.h"\n', '#include "widget.h"\n#include "shape.h"\n'),
            id="unit-includes-a-class-header",
        ),
        pytest.param(_replace("src/plugin.cpp", '#include "widget.h"\n', ""), id="unit-drops-its-only-include"),
        pytest.param(_replace("src/cmain.c", '#include "util.h"\n', ""), id="c-unit-drops-the-declaring-header"),
        pytest.param(
            _both(
                _replace("src/main.cpp", '#include "shape.h"\n', '#include "util.h"\n'),
                _replace("src/cmain.c", '#include "util.h"\n', '#include "util.h"\n#include "widget.h"\n'),
            ),
            id="two-units-swap-headers",
        ),
    ],
)
def test_a_unit_nobody_includes_keeps_the_patch_when_its_reach_moves(
    cpp_indexed: tuple[Path, dict[str, list]], tmp_path: Path, edit: Any
) -> None:
    """Only the unit reads its own reach here, and the patch re-resolved it."""
    tree, seed = cpp_indexed
    edit(tree)
    timings = PhaseTimings()

    patched = build_repo_graph(
        tree, [], collect_sources=True, seed_edges=seed, patch_requested=True, timings=timings
    )[2]

    assert patched.patch_plan.eligible, patched.patch_plan.reason
    assert "rebuild.graph.full" not in timings.totals
    _assert_equals_full(tree, patched, tmp_path / "cpp-oracle")


@pytest.mark.parametrize(
    ("edit", "reason"),
    [
        # util.h's prototypes pair with the definition whose file includes it.
        pytest.param(
            _replace("src/util.c", "int c_util(int a)", '#include "util.h"\nint c_util(int a)'),
            "src/util.c: a file its includes reach declares what it defines",
            id="definition-unit-includes-its-declarations",
        ),
        # A class's bases are kept only where its own file's includes reach.
        pytest.param(
            _replace(
                "src/plugin.cpp",
                '#include "widget.h"\n',
                '#include "widget.h"\n#include "shape.h"\n'
                "struct Square : public Shape { int area() const override { return 4; } };\n",
            ),
            "src/plugin.cpp: a base of its classes can bind or be followed differently",
            id="unit-class-base-in-a-new-header",
        ),
    ],
)
def test_a_unit_whose_reach_can_move_another_files_resolution_falls_back(
    cpp_indexed: tuple[Path, dict[str, list]], tmp_path: Path, edit: Any, reason: str
) -> None:
    tree, seed = cpp_indexed
    edit(tree)

    patched = _patched(tree, seed)

    assert not patched.patch_plan.eligible
    assert patched.patch_plan.reason == reason
    _assert_equals_full(tree, patched, tmp_path / "cpp-oracle")


def test_a_definition_unit_that_starts_including_the_declaration_moves_another_files_call(
    tmp_path: Path,
) -> None:
    """Two bodies of ``f`` leave the call undecided until one unit includes the prototype.

    Nothing includes ``a.c``, yet ``main.c``'s call moves onto its body: kept,
    the patch would leave that call open.
    """
    tree = tmp_path / "pair"
    files = {
        "f.h": "int f(int a);\n",
        "a.c": "int f(int a) { return a; }\n",
        "b.c": "int f(int a) { return a + 1; }\n",
        "main.c": '#include "f.h"\nint run(void) { return f(1); }\n',
    }
    _write(tree, files)
    seed = _seed_rows(build_repo_graph(tree, [], collect_sources=True)[2])
    assert "main.c::run" not in {u for u, _v, d in seed["edges"] if d["edge_type"] == "calls"}
    (tree / "a.c").write_text('#include "f.h"\n' + files["a.c"])

    patched = _patched(tree, seed)

    assert patched.patch_plan.reason == "a.c: a file its includes reach declares what it defines"
    assert patched.graph().has_edge("main.c::run", "a.c::f")
    _assert_equals_full(tree, patched, tmp_path / "pair-oracle")


_REACH_TREE = {
    "deep.h": "void die(int a);\n#define twice(x) ((x) + (x))\n#define assert(e) ((void)(e))\n",
    "deep.c": '#include "deep.h"\nvoid die(int a) { (void)a; }\n',
    "mid.h": '#include "deep.h"\nint mid(void);\n',
    "top.h": '#include "mid.h"\nint top(void);\n',
    "other.h": "static inline int late(int a) { return a; }\n",
    "warn.h": "int warn(int a);\n",
    "wrap.h": '#include "warn.h"\n#define warn(a) (warn(a), -1)\n',
    "wrap.c": '#include "wrap.h"\n#undef warn\nint warn(int a) { return a; }\n',
    "run.c": (
        '#include "top.h"\n#include "wrap.h"\n'
        "int run(int a) { die(a); assert(a); late(a); return twice(a) + warn(a); }\n"
    ),
    # Keep the scope share small enough for a patch.
    **{f"pad{i}.c": f"int pad{i}(void) {{ return {i}; }}\n" for i in range(40)},
}
_MID, _DEEP = _REACH_TREE["mid.h"], _REACH_TREE["deep.h"]


@pytest.mark.parametrize(
    ("rel", "text", "gained", "lost"),
    [
        pytest.param("mid.h", '#include "other.h"\n' + _MID, "other.h::late", None, id="include-added"),
        pytest.param("mid.h", "int mid(void);\n", None, "deep.h::twice", id="include-removed"),
        pytest.param("second.c", "void die(int a) { (void)a; }\n", None, None, id="unlinked-body-added"),
        pytest.param(
            "second.c",
            '#include "deep.h"\nvoid die(int a) { (void)a; }\n',
            None,
            "deep.c::die",
            id="second-body-added",
        ),
        pytest.param(
            "deep.h",
            _DEEP + "#ifdef FAST\n#define twice(x) ((x) << 1)\n#endif\n",
            None,
            "deep.h::twice",
            id="second-arm-added",
        ),
        pytest.param(
            "deep.h",
            _DEEP.replace("#define assert(e) ((void)(e))\n", "#ifdef A\n#define assert(e) ((void)(e))\n#endif\n"),
            None,
            "deep.h::assert",
            id="library-name-made-conditional",
        ),
        pytest.param(
            "wrap.h",
            _REACH_TREE["wrap.h"].replace("(warn(a), -1)", "(note(a), -1)"),
            "wrap.h::warn",
            "wrap.c::warn",
            id="macro-stops-calling-itself",
        ),
        pytest.param(
            "mid.h", _MID + "/*\n#define twice(x) x\n*/\n", "deep.h::twice", None, id="commented-define-added"
        ),
        pytest.param(
            "deep.h",
            "#ifdef LIB\n#include <lib.h>\n#else\n" + _DEEP + "#endif\n",
            None,
            "deep.h::twice",
            id="library-arm-added",
        ),
    ],
)
def test_an_answer_read_through_far_includes_follows_an_edit_there(
    tmp_path: Path, rel: str, text: str, gained: str | None, lost: str | None
) -> None:
    tree = tmp_path / "reach"
    _write(tree, _REACH_TREE)
    seed = _seed_rows(build_repo_graph(tree, [], collect_sources=True)[2])
    before = {v for u, v, d in seed["edges"] if u == "run.c::run" and d["edge_type"] == "calls"}
    assert before == {"deep.c::die", "deep.h::assert", "deep.h::twice", "wrap.c::warn"}
    (tree / rel).write_text(text)

    patched = _patched(tree, seed)

    after = {v for _u, v in patched.graph().out_edges("run.c::run")}
    assert gained is None or gained in after
    assert lost is None or lost not in after
    _assert_equals_full(tree, patched, tmp_path / "reach-oracle")


_UNIT_CONTEXT_TREE = {
    "engine/vec3.h": "#pragma once\nclass Vec3 { public: float Dot(const Vec3& o) const { return 0; } };\n",
    "shader/vec3.h": "#pragma once\nstruct Vec3 { float Dot(const Vec3& o) const { return 1; } };\n",
    "quat.h": (
        "#pragma once\nclass Quat { public: float Angle(const Vec3& a, const Vec3& b) const; };\n"
        '#include "quat.inl"\n'
    ),
    "quat.inl": "inline float Quat::Angle(const Vec3& a, const Vec3& b) const { return a.Dot(b); }\n",
    "main.cpp": '#include "quat.h"\nint main() { return 0; }\n',
}


@pytest.mark.parametrize(
    ("before", "after"),
    [
        pytest.param('#include "quat.h"', '#include "engine/vec3.h"\n#include "quat.h"', id="added"),
        pytest.param('#include "engine/vec3.h"\n#include "quat.h"', '#include "quat.h"', id="dropped"),
    ],
)
def test_a_header_that_reads_its_units_context_follows_a_unit_include(
    tmp_path: Path, before: str, after: str
) -> None:
    """``quat.inl`` types ``Vec3`` only through what ``main.cpp`` includes before it."""
    tree = tmp_path / "unit-context"
    main = _UNIT_CONTEXT_TREE["main.cpp"]
    _write(tree, {**_UNIT_CONTEXT_TREE, "main.cpp": main.replace('#include "quat.h"', before)})
    seed = _seed_rows(build_repo_graph(tree, [], collect_sources=True)[2])
    (tree / "main.cpp").write_text(main.replace('#include "quat.h"', after))

    patched = _patched(tree, seed)

    edge = ("quat.inl::Quat::Angle", "engine/vec3.h::Vec3::Dot")
    assert patched.graph().has_edge(*edge) == (after != '#include "quat.h"')
    _assert_equals_full(tree, patched, tmp_path / "unit-context-oracle")


def test_an_alias_followed_through_a_header_whose_context_moved_is_re_resolved(
    tmp_path: Path,
) -> None:
    """``R.h`` follows ``Top`` to ``Middle`` in ``B.h``, read in ``B.h``'s units' context.

    ``b.cpp`` starting to include ``C.h`` lets ``B.h`` see ``Deep``; ``R.h``
    neither reaches ``B.h`` nor resolved into it.
    """
    tree = tmp_path / "alias-hop"
    files = {
        "R.h": '#pragma once\n#include "A.h"\nint run(Top v) { return v.work(); }\n',
        "A.h": '#pragma once\n#include "C.h"\nusing Top = Middle;\n',
        "B.h": "#pragma once\nusing Middle = Deep;\n",
        "C.h": "#pragma once\nstruct Widget { int work() { return 1; } };\nusing Deep = Widget;\n",
        "a.cpp": '#include "A.h"\n#include "B.h"\n#include "R.h"\nint a() { return 0; }\n',
        "b.cpp": '#include "B.h"\nint b() { return 0; }\n',
        "c.cpp": '#include "C.h"\nint c() { return 0; }\n',
    }
    _write(tree, files)
    seed = _seed_rows(build_repo_graph(tree, [], collect_sources=True)[2])
    (tree / "b.cpp").write_text('#include "C.h"\n' + files["b.cpp"])

    patched = _patched(tree, seed)

    _assert_equals_full(tree, patched, tmp_path / "alias-hop-oracle")


_WIDGETS = (
    "#pragma once\nstruct Widget { int work() { return 1; } };\n"
    "struct Rival { int work() { return 2; } };\n"
)
_AUTO_LOCAL = '#include "api.hpp"\nint run() {\n  auto value = make(1);\n  return value.work();\n}\n'


@pytest.mark.parametrize(
    ("files", "edit"),
    [
        # The alias ``Result`` ends on ``Widget`` only while widget.hpp is a direct include.
        pytest.param(
            {
                "api.hpp": '#pragma once\n#include "widget.hpp"\nWidget make(int n);\n',
                "factory.cpp": (
                    '#include "api.hpp"\n#include "widget.hpp"\n'
                    "using Result = Widget;\nResult make(int n) { return {}; }\n"
                ),
                "main.cpp": _AUTO_LOCAL,
            },
            ('"widget.hpp"', '"bridge.hpp"'),
            id="alias-in-the-unit",
        ),
        pytest.param(
            {
                "api.hpp": '#pragma once\n#include "widget.hpp"\nWidget make(int n);\n',
                "ali.hpp": '#pragma once\n#include "widget.hpp"\nusing Result /* note */ = Widget;\n',
                "factory.cpp": (
                    '#include "api.hpp"\n#include "widget.hpp"\n#include "ali.hpp"\n'
                    "Result make(int n) { return {}; }\n"
                ),
                "main.cpp": _AUTO_LOCAL,
            },
            ('#include "widget.hpp"\n#include "ali.hpp"', '#include "bridge.hpp"\n#include "ali.hpp"'),
            id="alias-in-a-direct-include",
        ),
    ],
)
def test_a_file_that_resolved_into_a_unit_whose_includes_moved_is_re_resolved(
    tmp_path: Path, files: dict[str, str], edit: tuple[str, str]
) -> None:
    """``auto value = make()`` reads ``make``'s return type where it is defined.

    main.cpp includes nothing that moved, yet its typed call follows the
    unit's includes: the patch re-resolves it rather than keep its seeded edge.
    """
    tree = tmp_path / "retype"
    _write(tree, {"widget.hpp": _WIDGETS, "bridge.hpp": '#pragma once\n#include "widget.hpp"\n', **files})
    seed = _seed_rows(build_repo_graph(tree, [], collect_sources=True)[2])
    (tree / "factory.cpp").write_text(files["factory.cpp"].replace(*edit))
    timings = PhaseTimings()

    patched = build_repo_graph(
        tree, [], collect_sources=True, seed_edges=seed, patch_requested=True, timings=timings
    )[2]

    assert patched.patch_plan.eligible, patched.patch_plan.reason
    assert "main.cpp" in patched.patch_plan.scope
    assert "rebuild.graph.full" not in timings.totals
    _assert_equals_full(tree, patched, tmp_path / "retype-oracle")


def test_a_call_typed_where_the_unit_defines_it_follows_the_includes_of_the_unit(tmp_path: Path) -> None:
    """``Result`` is read where factory.cpp writes it, as only a macro declares ``make``."""
    tree = tmp_path / "unit-alias"
    files = {
        "widget.hpp": _WIDGETS,
        "factory.hpp": "#pragma once\nDECLARE_FACTORY(make)\n",
        "a.hpp": '#pragma once\n#include "widget.hpp"\nusing Result = Widget;\n',
        "b.hpp": '#pragma once\n#include "widget.hpp"\nusing Result = Rival;\n',
        "factory.cpp": '#include "factory.hpp"\n#include "a.hpp"\nResult make(int n) { return {}; }\n',
        "main.cpp": _AUTO_LOCAL.replace("api.hpp", "factory.hpp"),
    }
    _write(tree, files)
    seed = _seed_rows(build_repo_graph(tree, [], collect_sources=True)[2])
    assert ("main.cpp::run", "widget.hpp::Widget::work") in {(u, v) for u, v, _ in seed["edges"]}
    (tree / "factory.cpp").write_text(files["factory.cpp"].replace("a.hpp", "b.hpp"))

    patched = _patched(tree, seed)

    assert patched.patch_plan.eligible, patched.patch_plan.reason
    assert patched.graph().has_edge("main.cpp::run", "widget.hpp::Rival::work")
    _assert_equals_full(tree, patched, tmp_path / "unit-alias-oracle")


@pytest.mark.parametrize(
    ("a_cpp", "extra", "edit"),
    [
        pytest.param(
            '#include "api.hpp"\n#include "widget.hpp"\nusing Result = Widget;\nResult make() { return {}; }\n',
            {},
            lambda t: (t / "a.cpp").write_text(
                (t / "a.cpp").read_text().replace('"widget.hpp"', '"bridge.hpp"')
            ),
            id="include-swapped",
        ),
        # The alias header is deleted: no file that exists now moved, yet the type did.
        pytest.param(
            '#include "api.hpp"\n#include "widget.hpp"\n#include "alias.hpp"\n'
            "Result make() { return {}; }\n",
            {"alias.hpp": '#pragma once\n#include "widget.hpp"\nusing Result = Widget;\n'},
            lambda t: (t / "alias.hpp").unlink(),
            id="alias-header-deleted",
        ),
    ],
)
def test_a_call_that_settles_on_another_overload_still_re_resolves(
    tmp_path: Path, a_cpp: str, extra: dict[str, str], edit: Any
) -> None:
    """``make(1)`` lands on b.cpp's overload, but its type was read off a.cpp's ``make()``."""
    tree = tmp_path / "overload"
    files = {
        "widget.hpp": _WIDGETS,
        "bridge.hpp": '#pragma once\n#include "widget.hpp"\n',
        "api.hpp": '#pragma once\n#include "widget.hpp"\nWidget make();\nWidget make(int n);\n',
        "a.cpp": a_cpp,
        "b.cpp": '#include "api.hpp"\nWidget make(int n) { return {}; }\n',
        "main.cpp": _AUTO_LOCAL,
        **extra,
    }
    _write(tree, files)
    seed = _seed_rows(build_repo_graph(tree, [], collect_sources=True)[2])
    seeded = {(u, v) for u, v, _ in seed["edges"]}
    typed = ("main.cpp::run", "widget.hpp::Widget::work")
    assert ("main.cpp::run", "b.cpp::make") in seeded and typed in seeded
    assert not any(u.startswith("main.cpp") and v.startswith("a.cpp") for u, v in seeded)
    edit(tree)

    patched = _patched(tree, seed)

    assert patched.patch_plan.eligible, patched.patch_plan.reason
    assert "main.cpp" in patched.patch_plan.scope
    _assert_equals_full(tree, patched, tmp_path / "overload-oracle")


def test_a_cpp_name_reaches_another_language_through_the_sites_that_name_it(
    cpp_indexed: tuple[Path, dict[str, list]], tmp_path: Path
) -> None:
    """A second ``twice`` makes the Python call's repo-wide unique match ambiguous."""
    tree, _ = cpp_indexed
    _write(
        tree,
        {
            "py/tools.py": "def twice_py():\n    return 2\n",
            "py/run.py": "def go():\n    return twice_py()\n",
            "py/notes.py": "# twice_py is documented here\nVALUE = 1\n",
        },
    )
    seed = _seed_rows(build_repo_graph(tree, [], collect_sources=True)[2])
    (tree / "src/extra.cpp").write_text("int twice_py() { return 3; }\n")

    patched = _patched(tree, seed)

    assert patched.patch_plan.eligible, patched.patch_plan.reason
    assert "py/run.py" in patched.patch_plan.scope
    assert "py/notes.py" not in patched.patch_plan.scope
    _assert_equals_full(tree, patched, tmp_path / "cross-oracle")


def test_a_cpp_function_reaches_the_files_that_call_it_not_those_that_mention_it(
    cpp_indexed: tuple[Path, dict[str, list]], tmp_path: Path
) -> None:
    tree, _ = cpp_indexed
    _write(tree, {"src/doc.cpp": "// thrice is documented here\nint doc() { return 0; }\n"})
    seed = _seed_rows(build_repo_graph(tree, [], collect_sources=True)[2])
    _both(
        _replace("src/widget.h", "  int twice() const;\n", "  int twice() const;\n  int thrice() const;\n"),
        _replace("src/main.cpp", "w.twice()", "w.thrice()"),
    )(tree)

    patched = _patched(tree, seed)

    assert patched.patch_plan.eligible, patched.patch_plan.reason
    assert "src/main.cpp" in patched.patch_plan.scope
    assert "src/doc.cpp" not in patched.patch_plan.scope
    _assert_equals_full(tree, patched, tmp_path / "mention-oracle")


def test_imports_of_a_file_nobody_imports_reach_no_other_file(tmp_path: Path) -> None:
    tree = tmp_path / "py"
    files = {
        "pkg/util.py": "def helper():\n    return 1\n",
        "pkg/other.py": "def helper_two():\n    return helper_two_impl()\n\ndef helper_two_impl():\n    return 2\n",
        "tests/test_util.py": "def test_one():\n    assert True\n",
    }
    _write(tree, files)
    seed = _seed_rows(build_repo_graph(tree, [], collect_sources=True)[2])
    (tree / "tests/test_util.py").write_text(
        "from pkg.other import helper_two\n\ndef test_one():\n    assert helper_two() == 2\n"
    )

    patched = _patched(tree, seed)

    assert patched.patch_plan.eligible, patched.patch_plan.reason
    assert "pkg/other.py" not in patched.patch_plan.scope
    _assert_equals_full(tree, patched, tmp_path / "py-oracle")


# Objective-C++ beside C++: a platform layer in ``.mm`` that includes a C++
# header, calls into it, and declares an Objective-C class of its own.
_OBJCXX_TREE = {
    **_CPP_TREE,
    "src/apple/view.h": (
        "#import <Foundation/Foundation.h>\n"
        "@interface AcmeView : NSObject\n"
        "- (int)measure;\n"
        "@end\n"
    ),
    "src/apple/view.mm": (
        '#import "view.h"\n'
        '#include "../widget.h"\n'
        "static int bridge() {\n"
        "  acme::Widget w;\n"
        "  return w.twice();\n"
        "}\n"
        "@implementation AcmeView\n"
        "- (int)measure {\n"
        "  return bridge() + acme::helper(1);\n"
        "}\n"
        "@end\n"
    ),
}
_VIEW_MM = "src/apple/view.mm"


@pytest.fixture
def objcxx_indexed(tmp_path: Path) -> tuple[Path, dict[str, list]]:
    tree = tmp_path / "objcxx"
    _write(tree, _OBJCXX_TREE)
    first = build_repo_graph(tree, [], collect_sources=True)[2]
    return tree, _seed_rows(first)


def test_a_cpp_edit_that_reaches_an_objective_c_file_is_patched(
    objcxx_indexed: tuple[Path, dict[str, list]], tmp_path: Path
) -> None:
    tree, seed = objcxx_indexed
    assert _VIEW_MM in {u for u, _v, _d in seed["edges"]}
    _replace("src/widget.cpp", "int Widget::twice() const", "long Widget::twice() const")(tree)

    patched = _patched(tree, seed)

    assert patched.patch_plan.eligible, patched.patch_plan.reason
    assert patched.patch_plan.refresh
    assert _VIEW_MM in patched.patch_plan.scope
    _assert_equals_full(tree, patched, tmp_path / "objcxx-oracle")


def test_an_objective_c_body_edit_is_patched(
    objcxx_indexed: tuple[Path, dict[str, list]], tmp_path: Path
) -> None:
    tree, seed = objcxx_indexed
    (tree / _VIEW_MM).write_text(
        _OBJCXX_TREE[_VIEW_MM].replace("return w.twice();", "return w.size();")
    )

    patched = _patched(tree, seed)

    assert patched.patch_plan.eligible, patched.patch_plan.reason
    assert not patched.patch_plan.refresh
    assert patched.patch_plan.scope == (_VIEW_MM,)
    _assert_equals_full(tree, patched, tmp_path / "objcxx-oracle")


@pytest.mark.parametrize(
    ("edit", "reason"),
    [
        pytest.param(
            _add("src/apple/extra.mm", "static int extra() { return 1; }\n"),
            "src/apple/extra.mm: file added",
            id="mm-added",
        ),
        pytest.param(
            lambda t: (t / "src/apple/view.h").write_text(
                _OBJCXX_TREE["src/apple/view.h"].replace("- (int)measure;\n", "- (int)measure;\n- (int)size;\n")
            ),
            "src/apple/view.h: its dependency surface changed",
            id="objc-header-surface",
        ),
    ],
)
def test_objective_c_surface_changes_still_rebuild(
    objcxx_indexed: tuple[Path, dict[str, list]], tmp_path: Path, edit: Any, reason: str
) -> None:
    tree, seed = objcxx_indexed
    edit(tree)

    patched = _patched(tree, seed)

    assert patched.patch_plan.reason == reason
    _assert_equals_full(tree, patched, tmp_path / "objcxx-oracle")


# HTML: a page's ``<script src>``/``<link href>`` resolve against the path set,
# and the only steps reading its text (LWC framework edges) draw edges out of
# the page itself. A Django template's ``{% extends %}`` is plain text to the
# parser, so even rewriting it leaves every other file's edges alone.
_HTML_TREE = {
    "web/index.html": (
        "<!doctype html>\n<html><head><link rel=\"stylesheet\" href=\"./app.css\"></head>\n"
        "<body><div id=\"root\"></div><script type=\"module\" src=\"./main.js\"></script></body></html>\n"
    ),
    "web/main.js": "import { greet } from './greet.js';\ngreet();\n",
    "web/greet.js": "export function greet() { return 'hi'; }\n",
    "web/app.css": "body { margin: 0; }\n",
    "app/templates/base.html": "<html><body>{% block content %}{% endblock %}</body></html>\n",
    "app/templates/page.html": (
        '{% extends "base.html" %}\n{% block content %}<p>Hello</p>\n'
        '<script src="/static/app/page.js"></script>{% endblock %}\n'
    ),
    "app/static/app/page.js": "export const page = 1;\n",
    "force-app/main/default/lwc/card/card.js": (
        "import { LightningElement } from 'lwc';\n"
        "export default class Card extends LightningElement {\n"
        "    handleClick() { return 1; }\n    get title() { return 't'; }\n}\n"
    ),
    "force-app/main/default/lwc/card/card.html": "<template><p>{title}</p></template>\n",
    "force-app/main/default/lwc/badge/badge.js": (
        "import { LightningElement } from 'lwc';\nexport default class Badge extends LightningElement {}\n"
    ),
    "force-app/main/default/lwc/badge/badge.html": "<template><span>b</span></template>\n",
}
_LWC_CARD = "force-app/main/default/lwc/card/card.html"


def _html_replace(rel: str, old: str, new: str) -> Any:
    def apply(t: Path) -> None:
        text = _HTML_TREE[rel]
        assert old in text
        (t / rel).write_text(text.replace(old, new))

    return apply


@pytest.fixture
def html_indexed(tmp_path: Path) -> tuple[Path, dict[str, list]]:
    tree = tmp_path / "html"
    _write(tree, _HTML_TREE)
    first = build_repo_graph(tree, [], collect_sources=True)[2]
    return tree, _seed_rows(first)


@pytest.mark.parametrize(
    ("edit", "scope"),
    [
        pytest.param(
            _html_replace("web/index.html", '<div id="root"></div>', '<main><h1>App</h1><div id="root"></div></main>'),
            ("web/index.html",),
            id="page-body",
        ),
        pytest.param(
            _html_replace("app/templates/page.html", '{% extends "base.html" %}', '{% extends "other.html" %}\n<p>x</p>'),
            ("app/templates/page.html",),
            id="django-extends",
        ),
        pytest.param(
            _html_replace(_LWC_CARD, "<p>{title}</p>", '<p>{title}</p><c-badge onclick={handleClick}></c-badge>'),
            (_LWC_CARD,),
            id="lwc-template-tags-and-bindings",
        ),
    ],
)
def test_an_html_body_edit_is_patched(
    html_indexed: tuple[Path, dict[str, list]], tmp_path: Path, edit: Any, scope: tuple[str, ...]
) -> None:
    tree, seed = html_indexed
    edit(tree)

    patched = _patched(tree, seed)

    assert patched.patch_plan.eligible, patched.patch_plan.reason
    assert not patched.patch_plan.refresh
    assert patched.patch_plan.scope == scope
    _assert_equals_full(tree, patched, tmp_path / "html-oracle")


def test_an_lwc_template_edit_that_drops_a_tag_drops_its_edge(
    html_indexed: tuple[Path, dict[str, list]], tmp_path: Path
) -> None:
    tree, _seed = html_indexed
    tagged = _HTML_TREE[_LWC_CARD].replace("<p>{title}</p>", "<p>{title}</p><c-badge></c-badge>")
    (tree / _LWC_CARD).write_text(tagged)
    seed = _seed_rows(build_repo_graph(tree, [], collect_sources=True)[2])
    assert any(u == _LWC_CARD and v.endswith("badge/badge.js") for u, v, _d in seed["edges"])
    (tree / _LWC_CARD).write_text(_HTML_TREE[_LWC_CARD])

    patched = _patched(tree, seed)

    assert patched.patch_plan.eligible, patched.patch_plan.reason
    _assert_equals_full(tree, patched, tmp_path / "html-oracle")


@pytest.mark.parametrize(
    "edit",
    [
        pytest.param(
            _html_replace("web/index.html", 'src="./main.js"', 'src="./greet.js"'),
            id="script-src-changed",
        ),
        pytest.param(
            _add("web/about.html", '<script src="./main.js"></script>\n'), id="page-added"
        ),
    ],
)
def test_an_html_edit_other_files_can_see_is_patched(
    html_indexed: tuple[Path, dict[str, list]], tmp_path: Path, edit: Any
) -> None:
    tree, seed = html_indexed
    edit(tree)

    patched = _patched(tree, seed)

    assert patched.patch_plan.eligible, patched.patch_plan.reason
    assert patched.patch_plan.refresh
    _assert_equals_full(tree, patched, tmp_path / "html-oracle")


def test_a_script_added_under_a_page_re_resolves_the_page(
    html_indexed: tuple[Path, dict[str, list]], tmp_path: Path
) -> None:
    tree, seed = html_indexed
    (tree / "web/index.html").write_text(
        _HTML_TREE["web/index.html"].replace("</body>", '<script src="./extra.js"></script></body>')
    )
    seed = _seed_rows(build_repo_graph(tree, [], collect_sources=True)[2])
    _write(tree, {"web/extra.js": "export const extra = 1;\n"})

    patched = _patched(tree, seed)

    assert patched.patch_plan.eligible, patched.patch_plan.reason
    assert "web/index.html" in patched.patch_plan.scope
    _assert_equals_full(tree, patched, tmp_path / "html-oracle")


_PAGE_AS_CONFIG = '{"compilerOptions": {"baseUrl": ".", "paths": {"@choice": ["web/greet.js"]}}}\n'


@pytest.mark.parametrize(
    ("extra", "rel", "text", "reason"),
    [
        # tsconfig ``extends`` follows an explicit suffix, whatever it is.
        pytest.param(
            {"tsconfig.json": '{"extends": "./base.html"}\n', "base.html": _PAGE_AS_CONFIG},
            "base.html",
            _PAGE_AS_CONFIG.replace("greet.js", "main.js"),
            "base.html: a graph step reads this html file as config",
            id="tsconfig-extends",
        ),
        # The SPI reader opens every file under META-INF/services.
        pytest.param(
            {"src/main/resources/META-INF/services/com.acme.html": "com.acme.First\n"},
            "src/main/resources/META-INF/services/com.acme.html",
            "com.acme.Second\n",
            "src/main/resources/META-INF/services/com.acme.html: a graph step reads this html file as config",
            id="service-descriptor",
        ),
        # A compile database can pass any file with ``@``; this one does.
        pytest.param(
            {
                "compile_commands.json": '[{"file": "a.c", "command": "cc @web/flags.html -c a.c"}]\n',
                "web/flags.html": "-Iinc/a\n",
            },
            "web/flags.html",
            "-Iinc/b\n",
            "web/flags.html: a compile database reads this file",
            id="compile-database",
        ),
    ],
)
def test_an_html_file_a_step_reads_as_config_still_rebuilds(
    tmp_path: Path, extra: dict[str, str], rel: str, text: str, reason: str
) -> None:
    tree = tmp_path / "html"
    _write(tree, {**_HTML_TREE, **extra})
    seed = _seed_rows(build_repo_graph(tree, [], collect_sources=True)[2])
    (tree / rel).write_text(text)

    patched = _patched(tree, seed)

    assert patched.patch_plan.reason == reason
    _assert_equals_full(tree, patched, tmp_path / "html-oracle")


_ORDER_TREE = {
    "pkg/__init__.py": "VERSION = (1, 0)\nfrom pkg.query import Query\n",
    "pkg/base.py": "from pkg.query import Query\nfrom pkg import VERSION\n\ndef b():\n    return Query()\n",
    "pkg/manager.py": "from pkg.query import Query\n\ndef m():\n    return Query()\n",
    "pkg/query.py": "class Query:\n    pass\n",
    # Spells the edited name in its text only, and waits for a script.
    "tests/files/strip.html": '<p>VERSION</p><script src="../../pkg/x.js"></script>\n',
}


def test_a_refreshing_patch_renders_importers_in_full_build_order(tmp_path: Path) -> None:
    """A patch re-adds re-resolved files' edges after the seeded ones, so a
    node's in-edge order is not a full build's; the file page must not show it."""
    from repowise.core.generation.context.assembler import ContextAssembler
    from repowise.core.generation.models import GenerationConfig

    tree = tmp_path / "order"
    _write(tree, _ORDER_TREE)
    seed = _seed_rows(build_repo_graph(tree, [], collect_sources=True)[2])
    (tree / "pkg/__init__.py").write_text(_ORDER_TREE["pkg/__init__.py"].replace("(1, 0)", "(1, 1, 0)"))

    patched = _patched(tree, seed)
    full = _full(tree, tmp_path / "order-oracle")

    assert patched.patch_plan.refresh, patched.patch_plan.reason
    assert set(patched.patch_plan.scope) == {"pkg/__init__.py"}
    target = "pkg/query.py"
    # The raw order differs: __init__.py was re-resolved, the others were seeded.
    assert list(patched.graph().predecessors(target)) != list(full.graph().predecessors(target))

    def dependents(builder: Any) -> list[str]:
        parsed = builder._parsed_files[target]
        return ContextAssembler(GenerationConfig(token_budget=2000)).assemble_file_page(
            parsed, builder.graph(), {}, {}, {}, (tree / target).read_bytes()
        ).dependents

    assert dependents(patched) == dependents(full) == ["pkg/__init__.py", "pkg/base.py", "pkg/manager.py"]


@pytest.mark.parametrize("present", [False, True], ids=["added", "removed"])
def test_a_script_a_page_names_is_found_or_lost_by_a_patch(tmp_path: Path, present: bool) -> None:
    tree = tmp_path / "page"
    script = {"pkg/x.js": "export function strip() { return 1; }\n"}
    files = {**_ORDER_TREE, "pkg/other.js": "export const other = 1;\n"}
    _write(tree, {**files, **(script if present else {})})
    seed = _seed_rows(build_repo_graph(tree, [], collect_sources=True)[2])
    if present:
        (tree / "pkg/x.js").unlink()
    else:
        _write(tree, script)

    patched = _patched(tree, seed)

    assert patched.patch_plan.eligible, patched.patch_plan.reason
    assert (("tests/files/strip.html", "pkg/x.js") in patched.graph().edges) is not present
    _assert_equals_full(tree, patched, tmp_path)


_PACKAGE_CALLER = {
    "cli.py": "import requests\n\n\ndef main():\n    return requests.get('x')\n",
    "util.py": "def f():\n    return 1\n",
    # Imports the name but calls only another package: no call of it can move.
    "other.py": "import requests\nimport httpx\n\n\ndef g():\n    return httpx.get('y')\n",
}


@pytest.mark.parametrize(
    ("before", "edit", "scope"),
    [
        pytest.param(
            {"requests/README.md": "# r\n"},
            _remove("requests/README.md"),
            ("cli.py",),
            id="top-level-name-removed",
        ),
        pytest.param(
            {},
            _add("requests/README.md", "# r\n"),
            ("cli.py", "requests/README.md"),
            id="top-level-name-added",
        ),
        pytest.param(
            {"requests/README.md": "# r\n", "requests/NOTES.md": "# n\n"},
            _remove("requests/README.md"),
            (),
            id="top-level-name-kept",
        ),
    ],
)
def test_a_changed_top_level_name_re_resolves_the_package_calls_into_it(
    tmp_path: Path, before: dict[str, str], edit: Any, scope: tuple[str, ...]
) -> None:
    """A package call is refused while its first segment names a repo directory."""
    tree = tmp_path / "repo"
    _write(tree, {**_PACKAGE_CALLER, **before})
    first = build_repo_graph(tree, [], collect_sources=True)[2]
    seed = _seed_rows(first)
    edit(tree)

    patched = _patched(tree, seed)

    assert patched.patch_plan.eligible, patched.patch_plan.reason
    assert patched.patch_plan.scope == scope
    full = _full(tree, tmp_path / "full")
    # The stored rows after the patch: the scope's files replaced, the rest kept.
    stored = {p: s for p, s in first.external_call_sites.items() if p not in scope}
    stored.update(patched.external_call_sites)
    assert stored == full.external_call_sites
    assert ("cli.py" in stored) == (not any(p.startswith("requests/") for p in full._parsed_files))
    assert _nodes(patched) == _nodes(full)
    assert _edges(patched) == _edges(full)


def test_a_file_re_resolved_for_a_top_level_name_keeps_its_co_change_edges(tmp_path: Path) -> None:
    """Its git rows did not change, so no git pass would draw them again."""
    tree = tmp_path / "repo"
    _write(tree, _PACKAGE_CALLER)
    seed = _seed_rows(build_repo_graph(tree, [], collect_sources=True)[2])
    co_change = {"edge_type": "co_changes", "co_change_count": 3}
    seed["edges"].append(("cli.py", "util.py", dict(co_change)))
    _add("requests/README.md", "# r\n")(tree)

    patched = _patched(tree, seed)
    patched.restore_co_change_edges()

    assert "cli.py" in patched.patch_plan.scope
    assert patched.graph()["cli.py"]["util.py"] == co_change


_JAVA_REFS = {
    # Names types and nothing else: no import, call or base to resolve.
    "src/p/Holder.java": "package p;\n\nclass Holder {\n    Object kind = String.class;\n}\n",
    "src/p/Base.java": "package p;\n\npublic class Base {\n}\n",
    "src/p/Child.java": (
        "package p;\n\nimport org.lib.*;\n\nclass Child extends Base {\n    State s;\n}\n"
    ),
}


@pytest.mark.parametrize(
    ("edit", "file", "lost"),
    [
        pytest.param(
            _add("src/p/String.java", "package p;\n\npublic class String {\n}\n"),
            "src/p/Holder.java",
            "java.lang.String",
            id="a-repo-type-takes-the-name",
        ),
        pytest.param(
            _add("src/p/Base.java", "package p;\n\npublic class Base extends Thread {\n}\n"),
            "src/p/Child.java",
            "org.lib.State",
            id="a-parent-gains-member-types",
        ),
    ],
)
def test_java_type_names_follow_an_edit_elsewhere(
    tmp_path: Path, edit: Any, file: str, lost: str
) -> None:
    tree = tmp_path / "repo"
    _write(tree, _JAVA_REFS)
    first = build_repo_graph(tree, [], collect_sources=True)[2]
    seed = _seed_rows(first)
    assert lost in {s.module for s in first.external_call_sites[file]}
    edit(tree)

    patched = _patched(tree, seed)

    full = _full(tree, tmp_path / "full").external_call_sites
    scope = patched.external_call_scope
    stored = {} if scope is None else {
        p: s for p, s in first.external_call_sites.items() if p not in scope
    }
    stored.update(patched.external_call_sites)
    assert stored == full
    assert lost not in {s.module for s in full.get(file, ())}


_PY_RETURNS = {
    "pkg/__init__.py": "",
    "pkg/red.py": "def paint():\n    return 1\n",
    "pkg/blue.py": "def paint():\n    return 2\n",
    "pkg/make.py": (
        "class Shape:\n"
        "    @classmethod\n"
        "    def create(cls):\n"
        "        return cls()\n\n"
        "    def draw(self):\n"
        "        return 1\n\n\n"
        "class Tile(Shape):\n"
        "    @classmethod\n"
        "    def create(cls):\n"
        "        return 0\n\n"
        "    def draw(self):\n"
        "        return 2\n\n\n"
        "def load():\n"
        "    from pkg import red as found\n\n"
        "    return found\n"
    ),
    "use.py": (
        "from pkg.make import Shape, Tile, load\n\n\n"
        "def shape():\n    made = Shape.create()\n    made.draw()\n\n\n"
        "def tile():\n    made = Tile.create()\n    made.draw()\n\n\n"
        "def paint_all():\n    load().paint()\n"
    ),
}


@pytest.mark.parametrize("back", [False, True], ids=["edit", "undo"])
@pytest.mark.parametrize(
    "swaps",
    [
        (("return cls()", "return None"),),
        (("return cls()", "cls = object\n        return cls()"),),
        (("return cls()", "return 1"), ("return 0", "return cls()")),
        (("import red as", "import blue as"),),
        (("return found", "return None"),),
        (("return found", "found = 3\n    return found"),),
        (("def load():", "found = 3\n\n\ndef load():"),),
    ],
    ids=["cls", "cls_rebound", "cls_moved", "module", "module_gone", "rebound", "rebound_above"],
)
def test_a_python_body_that_types_another_files_call_re_resolves_it(
    tmp_path: Path, swaps: tuple[tuple[str, str], ...], back: bool
) -> None:
    made = _PY_RETURNS["pkg/make.py"]
    changed = made
    for old, new in swaps:
        changed = changed.replace(old, new)
    before, after = (changed, made)[:: 1 if back else -1]
    tree = tmp_path / "tree"
    _write(tree, {**_PY_RETURNS, "pkg/make.py": before})
    seed = _seed_rows(build_repo_graph(tree, [], collect_sources=True)[2])
    was = _edges(_full(tree, tmp_path / "before"))
    _write(tree, {"pkg/make.py": after})

    patched = _patched(tree, seed)

    _assert_equals_full(tree, patched, tmp_path)
    assert _edges(patched) != was


_TYPED_CALLS = {
    "client.py": "import requests\nimport httpx\n\n\nclass Api:\n    def __init__(self):\n        self.c = requests.Session()\n",
    # Names no package: the type of what it calls stands in client.py.
    "use.py": "from client import Api\n\n\ndef f(api: Api):\n    return api.c.get('x')\n",
    "http.ts": "import axios from 'axios';\nimport ky from 'ky';\nexport const api = axios.create();\n",
    "use.ts": "import { api } from './http';\nexport function g() {\n  return api.get('x');\n}\n",
    "util.py": "def h():\n    return 1\n",
    "barrel.ts": "export * from 'pg';\n",
    "behind.ts": (
        "import { Pool } from './barrel';\nexport function run() {\n"
        "  const pool = new Pool();\n  return pool.query('select 1');\n}\n"
    ),
}


@pytest.mark.parametrize(
    ("edit", "file", "types"),
    [
        pytest.param(
            _add("client.py", _TYPED_CALLS["client.py"].replace("requests.Session()", "httpx.Client()")),
            "use.py",
            {"httpx.Client"},
            id="another-class",
        ),
        pytest.param(
            _add("client.py", _TYPED_CALLS["client.py"].replace("requests.Session()", "requests.anything()")),
            "use.py",
            set(),
            id="no-certain-type",
        ),
        pytest.param(
            _add("http.ts", _TYPED_CALLS["http.ts"].replace("axios.create()", "ky.create()")),
            "use.ts",
            {"ky.KyInstance"},
            id="another-factory",
        ),
        pytest.param(_add("requests/README.md", "# r\n"), "use.py", set(), id="the-repo-takes-the-name"),
        pytest.param(_add("pg/README.md", "# p\n"), "behind.ts", set(), id="the-name-behind-an-export-star"),
        pytest.param(
            _add(
                "sub.py",
                "import httpx\nfrom client import Api\n\n\nclass Sub(Api):\n"
                "    def __init__(self):\n        self.c = httpx.Client()\n",
            ),
            "use.py",
            set(),
            id="a-subclass-elsewhere-makes-it-again",
        ),
    ],
)
def test_calls_on_a_library_value_follow_an_edit_where_it_is_made(
    tmp_path: Path, edit: Any, file: str, types: set[str]
) -> None:
    tree = tmp_path / "repo"
    _write(tree, _TYPED_CALLS)
    first = build_repo_graph(tree, [], collect_sources=True)[2]
    seed = _seed_rows(first)
    assert {s.module for s in first.external_call_sites[file]} - types
    edit(tree)

    patched = _patched(tree, seed)

    assert patched.patch_plan.eligible, patched.patch_plan.reason
    scope = patched.patch_plan.scope
    stored = {p: s for p, s in first.external_call_sites.items() if p not in scope}
    stored.update(patched.external_call_sites)
    assert stored == _full(tree, tmp_path / "full").external_call_sites
    assert {s.module for s in stored.get(file, ())} == types
