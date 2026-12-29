from __future__ import annotations

from types import SimpleNamespace

from repowise.core.cost_estimator import ModuleSize
from repowise.core.generation.page_generator.levels import (
    written_module_groups,
    written_module_sizes,
)


def _g(key: str, files: tuple[str, ...], rollup: bool = False, context: tuple[str, ...] = ()):
    return SimpleNamespace(
        key=key,
        display=key.title(),
        is_rollup=rollup,
        file_paths=list(files),
        context_paths=list(context),
    )


def _groups():
    top = _g(
        "pkg",
        ("pkg/core.py",),
        rollup=True,
        context=("pkg/core.py", "pkg/io/a.py", "pkg/io/b.py"),
    )
    io = _g("pkg/io", ("pkg/io/a.py", "pkg/io/b.py"))
    empty = _g("pkg/blank", ("pkg/blank/__init__.py",))
    return [top, io, empty]


_MATERIAL = {
    "pkg/core.py": True,
    "pkg/io/a.py": True,
    "pkg/io/b.py": False,
    "pkg/blank/__init__.py": False,
}
_BYTES = {"pkg/core.py": 400, "pkg/io/a.py": 1000, "pkg/io/b.py": 30, "pkg/blank/__init__.py": 0}


def test_a_map_page_owns_only_the_files_no_part_covers():
    sizes = written_module_sizes(_groups(), _MATERIAL, _BYTES)
    assert sizes == [
        ModuleSize(files=3, own_files=1, own_source_bytes=400),
        ModuleSize(files=2, own_files=2, own_source_bytes=1030),
    ]


def test_sizes_follow_the_groups_that_get_a_page():
    groups = _groups()
    written = written_module_groups(groups, _MATERIAL)
    assert [g.key for g in written] == ["pkg", "pkg/io"]
    assert len(written_module_sizes(groups, _MATERIAL, _BYTES)) == len(written)


def test_files_without_a_code_context_are_not_counted():
    material = {k: v for k, v in _MATERIAL.items() if k != "pkg/io/b.py"}
    sizes = written_module_sizes(_groups(), material, _BYTES)
    assert sizes[1] == ModuleSize(files=1, own_files=1, own_source_bytes=1000)


def test_a_sibling_prefix_is_not_mistaken_for_a_part():
    groups = [
        _g("pkg", ("pkg/core.py", "pkg/iox.py"), rollup=True),
        _g("pkg/io", ("pkg/io/a.py",)),
    ]
    material = {"pkg/core.py": True, "pkg/iox.py": True, "pkg/io/a.py": True}
    sizes = written_module_sizes(groups, material, {"pkg/iox.py": 7, "pkg/core.py": 3})
    assert sizes[0] == ModuleSize(files=2, own_files=2, own_source_bytes=10)


def test_a_group_with_nothing_to_write_has_no_size():
    sizes = written_module_sizes(_groups(), _MATERIAL, _BYTES)
    assert len(sizes) == 2
    assert all(s.files > 0 for s in sizes)


def test_a_file_with_no_known_size_counts_as_zero_bytes():
    sizes = written_module_sizes(_groups(), _MATERIAL, {})
    assert [s.own_source_bytes for s in sizes] == [0, 0]
    assert [s.files for s in sizes] == [3, 2]


def test_no_groups_give_no_sizes():
    assert written_module_sizes([], {}, {}) == []
