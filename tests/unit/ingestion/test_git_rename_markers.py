"""Numstat rename-marker expansion, including empty-side directory moves."""

from __future__ import annotations

import pytest

from repowise.core.ingestion.git_indexer.records import _extract_rename_paths


@pytest.mark.parametrize(
    ("stat_path", "want_old", "want_new"),
    [
        # Whole-segment rename with shared suffix.
        ("{old => new}/shared/file.py", "old/shared/file.py", "new/shared/file.py"),
        # Filename rename inside a stable directory.
        ("old_dir/{old_name => new_name}.py", "old_dir/old_name.py", "old_dir/new_name.py"),
        # Directory INSERTED into the path (empty old side) — git emits
        # ``{ => newdir}``; expanding the empty side must not leave a
        # doubled slash.
        (
            "src/settings-ui/Settings.UI/{ => SettingsXAML}/Views/Page.xaml.cs",
            "src/settings-ui/Settings.UI/Views/Page.xaml.cs",
            "src/settings-ui/Settings.UI/SettingsXAML/Views/Page.xaml.cs",
        ),
        # Directory REMOVED from the path (empty new side).
        (
            "src/{legacy => }/Views/Page.xaml.cs",
            "src/legacy/Views/Page.xaml.cs",
            "src/Views/Page.xaml.cs",
        ),
        # Mid-path segment rename.
        ("a/{b => c}/d.py", "a/b/d.py", "a/c/d.py"),
        # No shared leading or trailing component: git prints no braces.
        ("a.py => src/b.py", "a.py", "src/b.py"),
        # A file renamed inside a folder whose name has braces: the folder's
        # brace is not the rename marker.
        (
            "{{cookiecutter.slug}}/{old.py => new.py}",
            "{{cookiecutter.slug}}/old.py",
            "{{cookiecutter.slug}}/new.py",
        ),
        # A brace folder itself renamed, in both directions.
        (
            "{{{cookiecutter.slug}} => app}/x.py",
            "{{cookiecutter.slug}}/x.py",
            "app/x.py",
        ),
        (
            "{app => {{cookiecutter.slug}}}/x.py",
            "app/x.py",
            "{{cookiecutter.slug}}/x.py",
        ),
        # Both brace folders and the filename change with no shared component:
        # git prints the plain form, so both paths keep their braces.
        (
            "{{cookiecutter.old}}/old.py => {{cookiecutter.new}}/new.py",
            "{{cookiecutter.old}}/old.py",
            "{{cookiecutter.new}}/new.py",
        ),
        # Braces inside the renamed names and the shared suffix.
        (
            "dir/{a}b.py => c}b.py}",
            "dir/a}b.py",
            "dir/c}b.py",
        ),
        (
            "dir/{foo => bar}/weird}.py",
            "dir/foo/weird}.py",
            "dir/bar/weird}.py",
        ),
        (
            "{a/{x => b}/y.py",
            "a/{x/y.py",
            "b/y.py",
        ),
    ],
)
def test_rename_marker_forms(stat_path: str, want_old: str, want_new: str) -> None:
    known: set[str] = {want_new}
    old, new = _extract_rename_paths(stat_path, known)
    assert old == want_old
    assert new == want_new
    assert known == {want_old, want_new}


def test_rename_of_another_file_leaves_known_paths_alone() -> None:
    known: set[str] = {"a.py"}
    assert _extract_rename_paths("b.py => c.py", known) == ("b.py", "c.py")
    assert known == {"a.py"}


def test_plain_path_returns_none() -> None:
    known: set[str] = set()
    assert _extract_rename_paths("src/plain/file.py", known) == (None, None)
    assert known == set()
