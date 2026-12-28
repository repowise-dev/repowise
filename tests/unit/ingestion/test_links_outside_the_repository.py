"""A link to a file outside the repository is not part of it; one inside is."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from repowise.core.analysis.decisions.adr import find_adr_files
from repowise.core.analysis.decisions.source_files import iter_source_files
from repowise.core.fsutils import link_leaves
from repowise.core.generation.concept_tree.vocabulary import _scan_tree
from repowise.core.generation.context.readme_digest import module_readmes, readme_opening
from repowise.core.generation.flow_entries import doc_files
from repowise.core.ingestion.traverser import FileTraverser

_ADR = "# ADR 1: Use a queue\n\n## Status\nAccepted\n\n## Decision\nWe use a queue.\n"


def _link(link: Path, target: Path | str, *, folder: bool = False) -> None:
    link.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.symlink(target, link, target_is_directory=folder)
    except (OSError, NotImplementedError) as exc:  # pragma: no cover - env dependent
        pytest.skip(f"cannot create a symlink here: {exc}")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "shared.py").write_text("def shared():\n    return 1\n")
    (outside / "note.md").write_text("# Shared\n\nProse from another folder.\n")
    (outside / "0001-use-a-queue.md").write_text(_ADR)
    root = tmp_path / "repo"
    (root / "pkg").mkdir(parents=True)
    (root / "pkg" / "a.py").write_text("def a():\n    return 1\n")
    _link(root / "pkg" / "shared.py", outside / "shared.py")
    _link(root / "pkg" / "inside.py", "a.py")
    return root


def _walked(root: Path) -> tuple[set[str], FileTraverser]:
    traverser = FileTraverser(root)
    return {info.path for info in traverser.traverse()}, traverser


def test_the_walk_leaves_out_only_the_link_that_leads_outside(repo: Path) -> None:
    paths, traverser = _walked(repo)

    assert paths == {"pkg/a.py", "pkg/inside.py"}
    assert traverser.stats.skipped_outside_link == 1
    assert traverser.stats.outside_links == ["pkg/shared.py"]


def test_a_repository_reached_through_a_link_keeps_its_files(repo: Path, tmp_path: Path) -> None:
    alias = tmp_path / "alias"
    _link(alias, repo, folder=True)

    paths, traverser = _walked(alias)

    assert paths == {"pkg/a.py", "pkg/inside.py"}
    assert traverser.stats.outside_links == ["pkg/shared.py"]


def test_an_excluded_link_counts_as_excluded(repo: Path) -> None:
    (repo / ".repowiseIgnore").write_text("pkg/shared.py\n")

    _paths, traverser = _walked(repo)

    assert traverser.stats.outside_links == []
    assert traverser.stats.skipped_extra_ignore == 1


def test_a_link_to_nothing_is_passed_over(repo: Path) -> None:
    _link(repo / "pkg" / "gone.py", "missing.py")

    paths, traverser = _walked(repo)

    assert "pkg/gone.py" not in paths
    assert traverser.stats.outside_links == ["pkg/shared.py"]


def test_the_decision_and_document_readers_leave_it_out(repo: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    _link(repo / "README.md", outside / "note.md")
    _link(repo / "pkg" / "README.md", outside / "note.md")
    _link(repo / "docs" / "note.md", outside / "note.md")
    _link(repo / "docs" / "adr" / "0001-use-a-queue.md", outside / "0001-use-a-queue.md")
    (repo / "docs" / "guide.md").write_text("# Guide\n\nOurs.\n")

    assert {p.name for p in iter_source_files(repo)} == {"a.py", "inside.py", "guide.md"}
    assert find_adr_files(repo) == []
    assert doc_files(repo) == ["docs/guide.md"]
    assert readme_opening(repo) == ""
    assert not any("another folder" in str(text) for text in module_readmes(repo, ["pkg"]))


def test_a_linked_docs_folder_outside_is_not_read(repo: Path, tmp_path: Path) -> None:
    _link(repo / "docs", tmp_path / "outside", folder=True)

    assert doc_files(repo) == []


def _junction(link: Path, target: Path) -> None:
    if sys.platform != "win32":  # pragma: no cover - platform dependent
        pytest.skip("junctions are Windows-only")
    link.parent.mkdir(parents=True, exist_ok=True)
    made = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True
    )
    if made.returncode:  # pragma: no cover - env dependent
        pytest.skip("mklink /J unavailable")


def test_no_reader_enters_a_junction_that_leads_outside(repo: Path, tmp_path: Path) -> None:
    _junction(repo / "docs" / "adr", tmp_path / "outside")
    (repo / "docs" / "guide.md").write_text("# Guide\n\nOurs.\n")

    assert {p.name for p in iter_source_files(repo)} == {"a.py", "inside.py", "guide.md"}
    assert find_adr_files(repo) == []
    assert doc_files(repo) == ["docs/guide.md"]
    assert "another folder" not in str(_scan_tree(repo))


def test_the_walk_names_the_files_behind_a_junction(repo: Path, tmp_path: Path) -> None:
    _junction(repo / "linked", tmp_path / "outside")

    paths, traverser = _walked(repo)

    assert paths == {"pkg/a.py", "pkg/inside.py"}
    assert sorted(traverser.stats.outside_links) == [
        "linked/0001-use-a-queue.md",
        "linked/note.md",
        "linked/shared.py",
        "pkg/shared.py",
    ]


@pytest.fixture
def looped(repo: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The repository with links to themselves, on a Python whose ``resolve`` raises for one."""
    loops = [
        repo / rel
        for rel in ("README.md", "pkg/README.md", "pkg/x.py", "docs/x.md", "docs/adr/0001-x.md")
    ]
    for loop in loops:
        _link(loop, loop.name)
    (repo / "docs" / "guide.md").write_text("# Guide\n\nOurs.\n")
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True, capture_output=True)
    resolve = Path.resolve

    def before_3_13(self: Path, strict: bool = False) -> Path:
        if self in loops:
            raise RuntimeError(f"Symlink loop from {self}")
        return resolve(self, strict)

    monkeypatch.setattr(Path, "resolve", before_3_13)
    return repo


@pytest.mark.parametrize(
    ("read", "expected"),
    [
        (lambda root: _walked(root)[0], {"pkg/a.py", "pkg/inside.py", "docs/guide.md"}),
        (
            lambda root: {p.name for p in iter_source_files(root)},
            {"a.py", "inside.py", "guide.md"},
        ),
        (find_adr_files, []),
        (doc_files, ["docs/guide.md"]),
        (readme_opening, ""),
        (lambda root: [text for text in module_readmes(root, ["pkg"]) if text], []),
        (lambda root: "x.md" in str(_scan_tree(root)), False),
        (lambda root: link_leaves(root / "docs" / "x.md", root), True),
    ],
    ids=["walk", "decisions", "adr", "docs", "readme", "module-readme", "glossary", "helper"],
)
def test_a_link_to_itself_is_passed_over(looped: Path, read, expected) -> None:
    assert read(looped) == expected


def test_link_leaves_answers_for_links_only(repo: Path, tmp_path: Path) -> None:
    assert link_leaves(repo / "pkg" / "shared.py", repo)
    assert not link_leaves(repo / "pkg" / "inside.py", repo)
    assert not link_leaves(repo / "pkg" / "a.py", repo)
    assert not link_leaves(repo / "pkg" / "no-such-file.py", repo)
    assert not link_leaves(tmp_path / "outside" / "shared.py", repo)
