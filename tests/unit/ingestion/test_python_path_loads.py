from __future__ import annotations

from datetime import datetime
from pathlib import Path

import networkx as nx
import pytest

from repowise.core.analysis.dead_code import DeadCodeAnalyzer, DeadCodeKind
from repowise.core.ingestion.dynamic_hints import python_path_loads
from repowise.core.ingestion.dynamic_hints.python_imports import PythonDynamicHints
from repowise.core.ingestion.dynamic_hints.python_path_loads import (
    loaded_files,
    path_load_candidates,
)
from repowise.core.ingestion.dynamic_hints.registry import HintRegistry
from repowise.core.ingestion.graph import GraphBuilder
from repowise.core.ingestion.models import FileInfo
from repowise.core.ingestion.parser import ASTParser

_PARSER = ASTParser()
_HINT = "python_path_load"

_DEBUG = (
    "from pathlib import Path\n\n"
    'tpl_dir = Path(__file__).parent / "templates"\n\n'
    "def render():\n"
    '    script = (tpl_dir / "scripts.js").read_text()\n'
    "    return script\n"
)
_REDIS = (
    "from importlib.resources import files\n\n"
    "_scripts = files(__package__)\n\n"
    "def flush():\n"
    '    return _scripts.joinpath("_redis_flushall.lua").read_text()\n\n'
    "def publish():\n"
    '    return (_scripts / "_redis_publish.lua").read_text()\n'
)
_MAIN = "from app import debug\nfrom app.backends import redis\n"
_JS = "function toggle() { return 1; }\ntoggle();\n"

_REPRO = {
    "app/__init__.py": "",
    "app/backends/__init__.py": "",
    "app/debug.py": _DEBUG,
    "app/backends/redis.py": _REDIS,
    "app/templates/scripts.js": _JS,
    "app/backends/_redis_flushall.lua": "return redis.call('FLUSHALL')\n",
    "app/backends/_redis_publish.lua": "return redis.call('PUBLISH', KEYS[1], ARGV[1])\n",
    "app/orphan.lua": "return 0\n",
    "app/main.py": _MAIN,
}


def _write(root: Path, files: dict[str, str]) -> None:
    for path, text in files.items():
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)


def _edges(root: Path, files: dict[str, str]) -> set[tuple[str, str]]:
    _write(root, files)
    return {
        (e.source, e.target) for e in PythonDynamicHints().extract(root) if e.hint_source == _HINT
    }


def _candidates(rel: str, source: str, packages: dict[str, str] | None = None) -> list[str]:
    return path_load_candidates(source.encode(), rel, lambda dotted: (packages or {}).get(dotted))


def _loaded(rel: str, source: str, indexed: set[str]) -> list[str]:
    return loaded_files(source.encode(), rel, indexed)


def test_issue_repro_links_each_reader_to_its_bundled_asset(tmp_path: Path) -> None:
    assert _edges(tmp_path, _REPRO) == {
        ("app/debug.py", "app/templates/scripts.js"),
        ("app/backends/redis.py", "app/backends/_redis_flushall.lua"),
        ("app/backends/redis.py", "app/backends/_redis_publish.lua"),
    }


def test_edges_are_dynamic_uses_with_the_path_load_hint_source(tmp_path: Path) -> None:
    _write(tmp_path, _REPRO)
    edges = [e for e in PythonDynamicHints().extract(tmp_path) if e.hint_source == _HINT]
    assert edges
    assert {e.edge_type for e in edges} == {"dynamic_uses"}


def test_path_file_parent_joined_with_literal_reads_sibling_file() -> None:
    src = 'from pathlib import Path\nx = (Path(__file__).parent / "a.txt").read_text()\n'
    assert _loaded("pkg/m.py", src, {"pkg/a.txt"}) == ["pkg/a.txt"]


def test_parents_index_climbs_the_requested_number_of_directories() -> None:
    src = 'from pathlib import Path\nx = (Path(__file__).parents[1] / "data" / "a.bin").read_bytes()\n'
    assert _loaded("pkg/sub/m.py", src, {"pkg/data/a.bin", "pkg/sub/data/a.bin"}) == [
        "pkg/data/a.bin"
    ]


def test_parents_index_zero_equals_parent() -> None:
    src = 'from pathlib import Path\nx = (Path(__file__).parents[0] / "a.txt").read_text()\n'
    assert _loaded("pkg/m.py", src, {"pkg/a.txt"}) == ["pkg/a.txt"]


def test_parents_index_beyond_repo_root_links_nothing() -> None:
    src = 'from pathlib import Path\nx = (Path(__file__).parents[5] / "a.txt").read_text()\n'
    assert _candidates("pkg/m.py", src) == []


def test_resolve_and_absolute_are_transparent() -> None:
    src = (
        "from pathlib import Path\n"
        'a = (Path(__file__).resolve().parent / "a.txt").read_text()\n'
        'b = (Path(__file__).absolute().parent / "b.txt").read_text()\n'
    )
    assert _loaded("pkg/m.py", src, {"pkg/a.txt", "pkg/b.txt"}) == ["pkg/a.txt", "pkg/b.txt"]


def test_open_method_on_a_path_is_a_read() -> None:
    src = 'from pathlib import Path\nwith (Path(__file__).parent / "a.txt").open() as f:\n    f.read()\n'
    assert _loaded("pkg/m.py", src, {"pkg/a.txt"}) == ["pkg/a.txt"]


def test_builtin_open_on_a_path_is_a_read() -> None:
    src = (
        'from pathlib import Path\nwith open(Path(__file__).parent / "a.txt") as f:\n    f.read()\n'
    )
    assert _loaded("pkg/m.py", src, {"pkg/a.txt"}) == ["pkg/a.txt"]


def test_os_path_join_dirname_file_is_a_read() -> None:
    src = (
        "import os\n"
        'with open(os.path.join(os.path.dirname(__file__), "tpl", "a.txt")) as f:\n'
        "    f.read()\n"
    )
    assert _loaded("pkg/m.py", src, {"pkg/tpl/a.txt"}) == ["pkg/tpl/a.txt"]


def test_os_path_abspath_dirname_file_is_a_read() -> None:
    src = (
        "import os\n"
        "base = os.path.dirname(os.path.abspath(__file__))\n"
        'with open(os.path.join(base, "a.txt")) as f:\n'
        "    f.read()\n"
    )
    assert _loaded("pkg/m.py", src, {"pkg/a.txt"}) == ["pkg/a.txt"]


def test_files_dunder_name_resolves_to_the_modules_own_directory() -> None:
    src = (
        'from importlib.resources import files\nx = files(__name__).joinpath("a.txt").read_text()\n'
    )
    assert _loaded("pkg/m.py", src, {"pkg/a.txt"}) == ["pkg/a.txt"]


def test_importlib_resources_backport_is_followed() -> None:
    src = 'import importlib_resources\nx = (importlib_resources.files(__package__) / "a.txt").read_text()\n'
    assert _loaded("pkg/m.py", src, {"pkg/a.txt"}) == ["pkg/a.txt"]


def test_try_except_import_fallback_still_resolves_files() -> None:
    src = (
        "try:\n"
        "    from importlib.resources import files\n"
        "except ImportError:\n"
        "    from importlib_resources import files\n"
        'x = (files(__package__) / "a.txt").read_text()\n'
    )
    assert _loaded("pkg/m.py", src, {"pkg/a.txt"}) == ["pkg/a.txt"]


def test_aliased_path_import_is_followed() -> None:
    src = 'from pathlib import Path as P\nx = (P(__file__).parent / "a.txt").read_text()\n'
    assert _loaded("pkg/m.py", src, {"pkg/a.txt"}) == ["pkg/a.txt"]


def test_module_variable_is_followed_within_the_same_file() -> None:
    src = (
        "from pathlib import Path\n"
        "HERE = Path(__file__).parent\n"
        'ASSETS = HERE / "assets"\n'
        "def load():\n"
        '    return (ASSETS / "a.txt").read_text()\n'
    )
    assert _loaded("pkg/m.py", src, {"pkg/assets/a.txt"}) == ["pkg/assets/a.txt"]


def test_variable_imported_from_another_module_is_not_followed() -> None:
    src = 'from pkg.consts import ASSETS\nx = (ASSETS / "a.txt").read_text()\n'
    assert _candidates("pkg/m.py", src) == []


def test_files_with_literal_package_resolves_through_package_dir(tmp_path: Path) -> None:
    files = {
        "app/__init__.py": "",
        "app/data/__init__.py": "",
        "app/data/a.txt": "x",
        "app/reader.py": (
            "from importlib.resources import files\n"
            'x = files("app.data").joinpath("a.txt").read_text()\n'
        ),
    }
    assert _edges(tmp_path, files) == {("app/reader.py", "app/data/a.txt")}


def test_files_with_literal_package_two_matching_packages_links_nothing(tmp_path: Path) -> None:
    files = {
        "a/src/app/__init__.py": "",
        "a/src/app/a.txt": "x",
        "b/src/app/__init__.py": "",
        "b/src/app/a.txt": "x",
        "tool.py": (
            "from importlib.resources import files\n"
            'x = files("app").joinpath("a.txt").read_text()\n'
        ),
    }
    assert _edges(tmp_path, files) == set()


def test_files_with_literal_package_unknown_package_links_nothing(tmp_path: Path) -> None:
    files = {
        "app/__init__.py": "",
        "app/a.txt": "x",
        "tool.py": (
            "from importlib.resources import files\n"
            'x = files("nope").joinpath("a.txt").read_text()\n'
        ),
    }
    assert _edges(tmp_path, files) == set()


def test_f_string_segment_links_nothing(tmp_path: Path) -> None:
    files = {
        "app/__init__.py": "",
        "app/templates/scripts.js": _JS,
        "app/loader.py": (
            "from pathlib import Path\n"
            "def load(name):\n"
            '    return (Path(__file__).parent / "templates" / f"{name}.js").read_text()\n'
        ),
    }
    assert _edges(tmp_path, files) == set()


def test_loop_variable_segment_links_nothing(tmp_path: Path) -> None:
    files = {
        "app/__init__.py": "",
        "app/templates/a.js": _JS,
        "app/templates/b.js": _JS,
        "app/loader.py": (
            "from pathlib import Path\n"
            "def load():\n"
            '    for name in ("a.js", "b.js"):\n'
            '        (Path(__file__).parent / "templates" / name).read_text()\n'
        ),
    }
    assert _edges(tmp_path, files) == set()


def test_string_concatenation_and_format_segments_link_nothing() -> None:
    src = (
        "from pathlib import Path\n"
        'a = (Path(__file__).parent / ("a" + ".txt")).read_text()\n'
        'b = (Path(__file__).parent / "{}.txt".format("a")).read_text()\n'
    )
    assert _candidates("pkg/m.py", src) == []


def test_missing_target_links_nothing(tmp_path: Path) -> None:
    files = {
        "app/__init__.py": "",
        "app/loader.py": (
            'from pathlib import Path\nx = (Path(__file__).parent / "gone.txt").read_text()\n'
        ),
    }
    assert _edges(tmp_path, files) == set()


def test_path_escaping_the_repo_links_nothing(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    repo = tmp_path / "repo"
    outside.mkdir()
    (outside / "secret.txt").write_text("x")
    files = {
        "app/__init__.py": "",
        "app/loader.py": (
            "from pathlib import Path\n"
            'x = (Path(__file__).parent / ".." / ".." / "outside" / "secret.txt").read_text()\n'
        ),
    }
    assert _edges(repo, files) == set()


def test_dotdot_segments_that_stay_inside_the_repo_resolve(tmp_path: Path) -> None:
    files = {
        "app/__init__.py": "",
        "shared/a.txt": "x",
        "app/loader.py": (
            "from pathlib import Path\n"
            'x = (Path(__file__).parent / ".." / "shared" / "a.txt").read_text()\n'
        ),
    }
    assert _edges(tmp_path, files) == {("app/loader.py", "shared/a.txt")}


def test_absolute_segment_links_nothing() -> None:
    src = 'from pathlib import Path\nx = (Path(__file__).parent / "/etc/a.txt").read_text()\n'
    assert _candidates("pkg/m.py", src) == []


def test_backslash_segment_links_nothing() -> None:
    src = 'from pathlib import Path\nx = (Path(__file__).parent / "sub\\\\a.txt").read_text()\n'
    assert _candidates("pkg/m.py", src) == []


def test_test_file_source_adds_no_edge(tmp_path: Path) -> None:
    files = {
        "tests/__init__.py": "",
        "tests/fixtures/a.txt": "x",
        "tests/test_reader.py": (
            "from pathlib import Path\n"
            'def test_it():\n    (Path(__file__).parent / "fixtures" / "a.txt").read_text()\n'
        ),
        "tests/conftest.py": (
            'from pathlib import Path\nDATA = (Path(__file__).parent / "fixtures" / "a.txt").read_text()\n'
        ),
    }
    assert _edges(tmp_path, files) == set()


def test_production_file_alongside_a_test_file_still_gets_its_edge(tmp_path: Path) -> None:
    files = {
        "app/__init__.py": "",
        "app/a.txt": "x",
        "app/reader.py": (
            'from pathlib import Path\nx = (Path(__file__).parent / "a.txt").read_text()\n'
        ),
        "tests/test_reader.py": (
            'from pathlib import Path\nx = (Path(__file__).parent / "a.txt").read_text()\n'
        ),
        "tests/a.txt": "x",
    }
    assert _edges(tmp_path, files) == {("app/reader.py", "app/a.txt")}


def test_shadowed_path_class_links_nothing() -> None:
    src = (
        "from pathlib import Path\n"
        "from other import Path\n"
        'x = (Path(__file__).parent / "a.txt").read_text()\n'
    )
    assert _candidates("pkg/m.py", src) == []


def test_locally_defined_path_class_links_nothing() -> None:
    src = (
        "class Path:\n"
        "    def __init__(self, p):\n        self.parent = self\n"
        "    def __truediv__(self, o):\n        return self\n"
        '    def read_text(self):\n        return ""\n'
        'x = (Path(__file__).parent / "a.txt").read_text()\n'
    )
    assert _candidates("pkg/m.py", src) == []


def test_path_not_imported_from_pathlib_links_nothing() -> None:
    src = 'from mylib import Path\nx = (Path(__file__).parent / "a.txt").read_text()\n'
    assert _candidates("pkg/m.py", src) == []


def test_unimported_path_name_links_nothing() -> None:
    src = 'x = (Path(__file__).parent / "a.txt").read_text()\n'
    assert _candidates("pkg/m.py", src) == []


def test_shadowed_files_function_links_nothing() -> None:
    src = (
        "from importlib.resources import files\n"
        "def files(pkg):\n    return None\n"
        'x = (files(__package__) / "a.txt").read_text()\n'
    )
    assert _candidates("pkg/m.py", src) == []


def test_shadowed_os_module_links_nothing() -> None:
    src = 'import os\nos = object()\nx = open(os.path.join(os.path.dirname(__file__), "a.txt"))\n'
    assert _candidates("pkg/m.py", src) == []


def test_reassigned_file_name_links_nothing() -> None:
    src = (
        "from pathlib import Path\n"
        '__file__ = "elsewhere/x.py"\n'
        'x = (Path(__file__).parent / "a.txt").read_text()\n'
    )
    assert _candidates("pkg/m.py", src) == []


def test_multiply_assigned_variable_links_nothing() -> None:
    src = (
        "from pathlib import Path\n"
        'BASE = Path(__file__).parent / "one"\n'
        'BASE = Path(__file__).parent / "two"\n'
        'x = (BASE / "a.txt").read_text()\n'
    )
    assert _candidates("pkg/m.py", src) == []


def test_variable_rebound_inside_a_function_links_nothing() -> None:
    src = (
        "from pathlib import Path\n"
        'BASE = Path(__file__).parent / "one"\n'
        "def load(BASE):\n"
        '    return (BASE / "a.txt").read_text()\n'
    )
    assert _candidates("pkg/m.py", src) == []


def test_rebound_builtin_open_links_nothing() -> None:
    src = (
        "from pathlib import Path\n"
        "from codecs import open\n"
        'x = open(Path(__file__).parent / "a.txt")\n'
    )
    assert _candidates("pkg/m.py", src) == []


def test_locally_defined_open_links_nothing() -> None:
    src = (
        "from pathlib import Path\n"
        "def open(p):\n    return p\n"
        'x = open(Path(__file__).parent / "a.txt")\n'
    )
    assert _candidates("pkg/m.py", src) == []


def test_star_import_makes_builtin_open_untrusted() -> None:
    src = (
        "from pathlib import Path\n"
        "from helpers import *\n"
        'x = open(Path(__file__).parent / "a.txt")\n'
    )
    assert _candidates("pkg/m.py", src) == []


def test_reading_itself_adds_no_self_edge() -> None:
    src = "from pathlib import Path\nx = Path(__file__).read_text()\n"
    assert _loaded("pkg/m.py", src, {"pkg/m.py"}) == []


def test_reading_own_name_through_parent_adds_no_self_edge(tmp_path: Path) -> None:
    files = {
        "app/__init__.py": "",
        "app/m.py": 'from pathlib import Path\nx = (Path(__file__).parent / "m.py").read_text()\n',
    }
    assert _edges(tmp_path, files) == set()


def test_path_without_a_read_call_links_nothing() -> None:
    src = 'from pathlib import Path\np = Path(__file__).parent / "a.txt"\nprint(p.exists())\n'
    assert _candidates("pkg/m.py", src) == []


def test_unparseable_source_links_nothing() -> None:
    assert _candidates("pkg/m.py", "from pathlib import Path\nx = (Path(__file__ /\n") == []


def test_source_without_markers_is_skipped() -> None:
    assert _candidates("pkg/m.py", "x = 1\n") == []


def test_directory_target_links_nothing(tmp_path: Path) -> None:
    files = {
        "app/__init__.py": "",
        "app/templates/a.js": _JS,
        "app/loader.py": (
            'from pathlib import Path\nx = (Path(__file__).parent / "templates").read_text()\n'
        ),
    }
    assert _edges(tmp_path, files) == set()


def test_repo_without_any_resolvable_module_still_gets_edges(tmp_path: Path) -> None:
    files = {
        "loader.py": (
            'from pathlib import Path\nx = (Path(__file__).parent / "a.txt").read_text()\n'
        ),
        "a.txt": "x",
    }
    assert _edges(tmp_path, files) == {("loader.py", "a.txt")}


def test_snapshot_and_live_walk_produce_the_same_edges(tmp_path: Path) -> None:
    _write(tmp_path, _REPRO)
    live = {
        (e.source, e.target, e.edge_type, e.hint_source)
        for e in HintRegistry([PythonDynamicHints()]).extract_all(tmp_path)
        if e.hint_source == _HINT
    }
    snapshot = {
        (e.source, e.target, e.edge_type, e.hint_source)
        for e in HintRegistry([PythonDynamicHints()]).extract_all(tmp_path, file_paths=list(_REPRO))
        if e.hint_source == _HINT
    }
    assert snapshot == live
    assert len(snapshot) == 3


def test_snapshot_without_the_target_links_nothing(tmp_path: Path) -> None:
    _write(tmp_path, _REPRO)
    without_asset = [p for p in _REPRO if p != "app/templates/scripts.js"]
    edges = {
        (e.source, e.target)
        for e in HintRegistry([PythonDynamicHints()]).extract_all(
            tmp_path, file_paths=without_asset
        )
        if e.hint_source == _HINT
    }
    assert ("app/debug.py", "app/templates/scripts.js") not in edges
    assert len(edges) == 2


def test_snapshot_mode_with_no_module_index_still_gets_edges(tmp_path: Path) -> None:
    files = {
        "loader.py": (
            'from pathlib import Path\nx = (Path(__file__).parent / "a.txt").read_text()\n'
        ),
        "a.txt": "x",
    }
    _write(tmp_path, files)
    edges = {
        (e.source, e.target)
        for e in HintRegistry([PythonDynamicHints()]).extract_all(tmp_path, file_paths=list(files))
        if e.hint_source == _HINT
    }
    assert edges == {("loader.py", "a.txt")}


def test_existing_string_registry_edges_survive_an_empty_index_change(tmp_path: Path) -> None:
    files = {
        "app/__init__.py": "",
        "app/plugins/__init__.py": "",
        "app/plugins/alpha.py": "def run():\n    pass\n",
        "app/main.py": 'import importlib\nimportlib.import_module("app.plugins.alpha")\n',
    }
    _write(tmp_path, files)
    pairs = {(e.source, e.target) for e in PythonDynamicHints().extract(tmp_path)}
    assert ("app/main.py", "app/plugins/alpha.py") in pairs


def test_module_import_alias_for_pathlib_is_followed() -> None:
    src = 'import pathlib as pl\nx = (pl.Path(__file__).parent / "a.txt").read_text()\n'
    assert _loaded("pkg/m.py", src, {"pkg/a.txt"}) == ["pkg/a.txt"]


def test_os_path_module_alias_is_followed() -> None:
    src = 'import os.path as osp\nx = open(osp.join(osp.dirname(__file__), "a.txt"))\n'
    assert _loaded("pkg/m.py", src, {"pkg/a.txt"}) == ["pkg/a.txt"]


def test_files_joinpath_with_several_literal_segments_is_followed() -> None:
    src = (
        "from importlib.resources import files\n"
        'x = files(__package__).joinpath("t", "a.txt").read_text()\n'
    )
    assert _loaded("pkg/m.py", src, {"pkg/t/a.txt"}) == ["pkg/t/a.txt"]


def test_files_literal_package_resolves_through_package_directory() -> None:
    src = (
        "from importlib.resources import files\n"
        'x = files("app.data").joinpath("a.txt").read_text()\n'
    )
    assert _candidates("tool.py", src, {"app.data": "app/data"}) == ["app/data/a.txt"]


def test_files_literal_package_without_a_directory_links_nothing() -> None:
    src = (
        "from importlib.resources import files\n"
        'x = files("app.data").joinpath("a.txt").read_text()\n'
    )
    assert _candidates("tool.py", src, {}) == []


def test_augmented_assignment_to_a_module_variable_links_nothing() -> None:
    src = (
        "from pathlib import Path\n"
        "BASE = Path(__file__).parent\n"
        'BASE /= "x"\n'
        'y = (BASE / "a.txt").read_text()\n'
    )
    assert _candidates("pkg/m.py", src) == []


def test_module_variable_rebound_by_loop_with_walrus_or_delete_links_nothing() -> None:
    header = "from pathlib import Path\nBASE = Path(__file__).parent\n"
    use = 'y = (BASE / "a.txt").read_text()\n'
    rebinding = (
        "for BASE in []:\n    pass\n",
        'with open("q") as BASE:\n    pass\n',
        'if (BASE := Path("z")):\n    pass\n',
        "del BASE\n",
    )
    for rebind in rebinding:
        assert _candidates("pkg/m.py", header + rebind + use) == []


def test_name_assigned_in_a_class_body_makes_the_module_variable_untrusted() -> None:
    src = (
        "from pathlib import Path\n"
        "BASE = Path(__file__).parent\n"
        "class C:\n    BASE = 1\n"
        'y = (BASE / "a.txt").read_text()\n'
    )
    assert _candidates("pkg/m.py", src) == []


def test_function_local_path_import_is_followed() -> None:
    src = (
        "def f():\n"
        "    from pathlib import Path\n"
        '    return (Path(__file__).parent / "a.txt").read_text()\n'
    )
    assert _loaded("pkg/m.py", src, {"pkg/a.txt"}) == ["pkg/a.txt"]


def test_str_path_and_conditional_bases_link_nothing() -> None:
    src = (
        "from pathlib import Path\n"
        'a = (str(Path(__file__).parent) / "a.txt").read_text()\n'
        'b = ((Path(__file__).parent if cond else Path(".")) / "a.txt").read_text()\n'
        'c = (Path(__file__, "x").parent / "a.txt").read_text()\n'
    )
    assert _candidates("pkg/m.py", src) == []


def test_io_open_and_str_open_attribute_link_nothing() -> None:
    src = (
        "import io, os\n"
        'a = io.open(os.path.join(os.path.dirname(__file__), "a.txt"))\n'
        "b = os.path.dirname(__file__).open()\n"
    )
    assert _candidates("pkg/m.py", src) == []


def test_rebound_package_name_links_nothing() -> None:
    src = (
        "from importlib.resources import files\n"
        '__package__ = "x"\n'
        'y = files(__package__).joinpath("a.txt").read_text()\n'
    )
    assert _candidates("pkg/m.py", src) == []


def _file_info(path: str, language: str) -> FileInfo:
    return FileInfo(
        path=path,
        abs_path=f"/repo/{path}",
        language=language,
        size_bytes=100,
        git_hash="",
        last_modified=datetime.now(),
        is_test=False,
        is_config=False,
        is_api_contract=False,
        is_entry_point=False,
    )


_LANGUAGES = {".py": "python", ".js": "javascript", ".lua": "lua"}


def _graph(root: Path, files: dict[str, str]) -> nx.DiGraph:
    _write(root, files)
    builder = GraphBuilder()
    for path, text in files.items():
        language = _LANGUAGES[Path(path).suffix]
        builder.add_file(_PARSER.parse_file(_file_info(path, language), text.encode()))
    builder.build()
    builder.add_dynamic_edges(PythonDynamicHints().extract(root))
    return builder.graph()


def _unreachable(graph: nx.DiGraph) -> set[str]:
    report = DeadCodeAnalyzer(graph, git_meta_map={}).analyze(
        {"detect_unused_exports": False, "detect_zombie_packages": False}
    )
    return {f.file_path for f in report.findings if f.kind == DeadCodeKind.UNREACHABLE_FILE}


def test_bundled_assets_read_by_path_are_not_unreachable_files(tmp_path: Path) -> None:
    unreachable = _unreachable(_graph(tmp_path, _REPRO))
    assert "app/templates/scripts.js" not in unreachable
    assert "app/backends/_redis_flushall.lua" not in unreachable
    assert "app/backends/_redis_publish.lua" not in unreachable


def test_unreferenced_asset_is_still_an_unreachable_file(tmp_path: Path) -> None:
    unreachable = _unreachable(_graph(tmp_path, _REPRO))
    assert "app/orphan.lua" in unreachable


def test_asset_read_only_through_an_f_string_stays_unreachable(tmp_path: Path) -> None:
    files = {
        **_REPRO,
        "app/debug.py": (
            "from pathlib import Path\n"
            "def render(name):\n"
            '    return (Path(__file__).parent / "templates" / f"{name}").read_text()\n'
        ),
    }
    assert "app/templates/scripts.js" in _unreachable(_graph(tmp_path, files))


def test_asset_stays_unreachable_when_no_module_reads_it(
    tmp_path: Path,
) -> None:
    files = {**_REPRO, "app/debug.py": "x = 1\n"}
    graph = _graph(tmp_path, files)
    assert "app/templates/scripts.js" in _unreachable(graph)


def test_empty_directory_read_through_full_walk_snapshot_yields_no_edge(tmp_path: Path) -> None:
    files = {
        "app/__init__.py": "",
        "app/loader.py": (
            'from pathlib import Path\nx = (Path(__file__).parent / "templates").read_text()\n'
        ),
    }
    _write(tmp_path, files)
    (tmp_path / "app" / "templates").mkdir()
    edges = [
        e
        for e in HintRegistry([PythonDynamicHints()]).extract_all(tmp_path)
        if e.hint_source == _HINT
    ]
    assert edges == []


def test_empty_directory_opened_through_full_walk_snapshot_yields_no_edge(tmp_path: Path) -> None:
    files = {
        "app/__init__.py": "",
        "app/loader.py": (
            'from pathlib import Path\nx = open(Path(__file__).parent / "templates")\n'
        ),
    }
    _write(tmp_path, files)
    (tmp_path / "app" / "templates").mkdir()
    edges = [
        e
        for e in HintRegistry([PythonDynamicHints()]).extract_all(tmp_path)
        if e.hint_source == _HINT
    ]
    assert edges == []


def test_full_walk_snapshot_still_links_real_files(tmp_path: Path) -> None:
    _write(tmp_path, _REPRO)
    edges = {
        (e.source, e.target)
        for e in HintRegistry([PythonDynamicHints()]).extract_all(tmp_path)
        if e.hint_source == _HINT
    }
    assert ("app/debug.py", "app/templates/scripts.js") in edges
    assert all((tmp_path / target).is_file() for _, target in edges)


def test_method_named_open_does_not_shadow_module_level_open() -> None:
    source = (
        "from pathlib import Path\n"
        "class C:\n"
        "    def open(self, name):\n"
        "        return name\n"
        'x = open(Path(__file__).parent / "a.txt")\n'
    )
    assert _loaded("pkg/m.py", source, {"pkg/a.txt"}) == ["pkg/a.txt"]


def test_method_named_files_does_not_shadow_module_level_files() -> None:
    source = (
        "from importlib.resources import files\n"
        "class C:\n"
        "    def files(self):\n"
        "        pass\n"
        'x = (files(__package__) / "a.txt").read_text()\n'
    )
    assert _loaded("pkg/m.py", source, {"pkg/a.txt"}) == ["pkg/a.txt"]


def test_function_local_open_rebinding_blocks_the_link() -> None:
    source = (
        "from pathlib import Path\n"
        "def f(something):\n"
        "    open = something\n"
        '    return open(Path(__file__).parent / "a.txt")\n'
    )
    assert _loaded("pkg/m.py", source, {"pkg/a.txt"}) == []


def test_global_open_rebinding_in_function_blocks_module_level_link() -> None:
    source = (
        "from pathlib import Path\n"
        "def f(s):\n"
        "    global open\n"
        "    open = s\n"
        'x = open(Path(__file__).parent / "a.txt")\n'
    )
    assert _loaded("pkg/m.py", source, {"pkg/a.txt"}) == []


def test_class_body_open_binding_blocks_call_in_class_body() -> None:
    source = (
        "from pathlib import Path\n"
        "class C:\n"
        "    open = 1\n"
        '    x = open(Path(__file__).parent / "a.txt")\n'
    )
    assert _loaded("pkg/m.py", source, {"pkg/a.txt"}) == []


def test_class_body_open_binding_does_not_block_call_in_method() -> None:
    source = (
        "from pathlib import Path\n"
        "class C:\n"
        "    open = 1\n"
        "    def m(self):\n"
        '        return open(Path(__file__).parent / "a.txt")\n'
    )
    assert _loaded("pkg/m.py", source, {"pkg/a.txt"}) == ["pkg/a.txt"]


@pytest.mark.parametrize(
    ("source", "parsed"),
    [
        ("from importlib.resources import files\nx = files('p').joinpath('a').read_text()\n", True),
        ("import importlib_resources as r\nx = open (r.files('p') / 'a')\n", True),
        ("here = __file__\nx = open(here)\n", True),
        ("here = __file__\n", False),
        ("rows = list_files(root)\nx = open(rows[0])\n", False),
        ("x = open('a.txt')\n", False),
    ],
)
def test_only_a_file_that_names_a_place_and_a_read_is_parsed(
    source: str, parsed: bool, monkeypatch
) -> None:
    seen: list[bytes] = []
    real = python_path_loads.parse_python
    monkeypatch.setattr(
        python_path_loads, "parse_python", lambda blob: seen.append(blob) or real(blob)
    )
    _candidates("pkg/m.py", source)
    assert bool(seen) is parsed


def test_a_test_file_is_never_parsed_for_its_loads(tmp_path: Path, monkeypatch) -> None:
    def _boom(_blob: bytes):
        raise AssertionError("only production files can make these edges")

    monkeypatch.setattr(python_path_loads, "parse_python", _boom)
    assert (
        _edges(tmp_path, {"tests/test_debug.py": _DEBUG, "tests/templates/scripts.js": _JS})
        == set()
    )
