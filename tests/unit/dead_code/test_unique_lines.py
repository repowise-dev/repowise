"""``unique_lines``: the lines dead-code findings cover, each counted once."""

from __future__ import annotations

from repowise.core.analysis.dead_code.serving import unique_lines


def _f(kind: str, path: str, lines: int | None, start: int | None = None, end: int | None = None):
    return {"kind": kind, "file_path": path, "lines": lines, "start_line": start, "end_line": end}


def test_an_export_inside_an_unreachable_file_adds_nothing():
    assert (
        unique_lines([_f("unreachable_file", "a.py", 57), _f("unused_export", "a.py", 30, 5, 34)])
        == 57
    )


def test_a_file_inside_a_zombie_package_adds_nothing():
    found = [_f("zombie_package", "pkg", 200), _f("unreachable_file", "pkg/x.py", 40)]
    assert unique_lines(found) == 200


def test_nested_and_overlapping_spans_in_one_file_merge():
    found = [
        _f("unused_export", "a.py", 20, 1, 20),
        _f("unused_export", "a.py", 5, 3, 7),
        _f("unused_export", "a.py", 10, 15, 24),
    ]
    assert unique_lines(found) == 24


def test_disjoint_findings_and_unknown_counts():
    found = [
        _f("unused_export", "a.py", 3, 1, 3),
        _f("unused_export", "b.py", 4),
        _f("unreachable_file", "c.py", None),
    ]
    assert unique_lines(found) == 7
