"""Unit tests for the shared pruned filesystem walk (``repowise.core.fs_walk``)
plus the regression guard that keeps new unpruned walk call sites (``rglob``,
``os.walk``, recursive ``glob``) out of packages/core, cli, and server.

Why this exists: unpruned ``Path.rglob`` over a repo that physically contains
sibling/vendored repos (or ``node_modules`` / ``.venv``) has caused two
separate multi-minute perf incidents AND leaks foreign manifests
(``hugo/go.mod``, ``eShop/*.sln``) into the current repo's resolver context.
Every repo-wide scan must go through ``fs_walk``.
"""

from __future__ import annotations

import fnmatch
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from repowise.core.fs_walk import (
    INDEX_BLOCKED_DIRS,
    POLICY_BLOCKED_DIRS,
    PRUNED_DIRS,
    PRUNED_DIRS_DERIVED,
    WalkSnapshot,
    _matcher,
    iter_files,
    iter_glob,
    walk_repo,
)


def _write(root: Path, rel: str, content: str = "x") -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")


# ---------------------------------------------------------------------------
# iter_glob — basic rglob parity
# ---------------------------------------------------------------------------


class TestIterGlobParity:
    def test_matches_rglob_on_clean_tree(self, tmp_path: Path) -> None:
        """On a tree with no junk dirs, iter_glob == rglob exactly."""
        _write(tmp_path, "go.mod")
        _write(tmp_path, "services/foo/go.mod")
        _write(tmp_path, "libs/bar/baz/go.mod")
        _write(tmp_path, "libs/bar/baz/main.go")
        expected = sorted(tmp_path.rglob("go.mod"))
        assert sorted(iter_glob(tmp_path, "go.mod")) == expected

    def test_yields_matching_directories_too(self, tmp_path: Path) -> None:
        """rglob semantics: directories with a matching basename are yielded."""
        (tmp_path / "src" / "META-INF" / "services").mkdir(parents=True)
        results = list(iter_glob(tmp_path, "services"))
        assert results == [tmp_path / "src" / "META-INF" / "services"]

    def test_slash_pattern_matches_path_tail(self, tmp_path: Path) -> None:
        """Patterns with '/' mirror rglob("META-INF/services") semantics."""
        (tmp_path / "a" / "META-INF" / "services").mkdir(parents=True)
        (tmp_path / "b" / "other" / "services").mkdir(parents=True)
        expected = sorted(tmp_path.rglob("META-INF/services"))
        assert sorted(iter_glob(tmp_path, "META-INF/services")) == expected
        assert (tmp_path / "b" / "other" / "services") not in set(
            iter_glob(tmp_path, "META-INF/services")
        )

    def test_slash_pattern_with_glob_component(self, tmp_path: Path) -> None:
        _write(tmp_path, "x/META-INF/spring/auto.imports")
        _write(tmp_path, "x/META-INF/spring/readme.txt")
        expected = sorted(tmp_path.rglob("META-INF/spring/*.imports"))
        assert sorted(iter_glob(tmp_path, "META-INF/spring/*.imports")) == expected

    def test_slash_pattern_matches_at_root(self, tmp_path: Path) -> None:
        """rglob("META-INF/services") also matches directly under the root."""
        (tmp_path / "META-INF" / "services").mkdir(parents=True)
        expected = sorted(tmp_path.rglob("META-INF/services"))
        assert sorted(iter_glob(tmp_path, "META-INF/services")) == expected

    def test_multiple_patterns_single_walk(self, tmp_path: Path) -> None:
        _write(tmp_path, "app/tsconfig.json")
        _write(tmp_path, "app/jsconfig.json")
        _write(tmp_path, "app/package.json")
        found = set(iter_glob(tmp_path, ("tsconfig*.json", "jsconfig.json")))
        assert found == {tmp_path / "app" / "tsconfig.json", tmp_path / "app" / "jsconfig.json"}

    def test_missing_root_yields_nothing(self, tmp_path: Path) -> None:
        assert list(iter_glob(tmp_path / "nope", "*.go")) == []


# ---------------------------------------------------------------------------
# Pruning — junk dirs and nested git repos
# ---------------------------------------------------------------------------


class TestPruning:
    def test_junk_dirs_pruned(self, tmp_path: Path) -> None:
        _write(tmp_path, "real/go.mod")
        _write(tmp_path, "node_modules/dep/go.mod")
        _write(tmp_path, ".venv/lib/go.mod")
        _write(tmp_path, "sub/__pycache__/go.mod")
        assert list(iter_glob(tmp_path, "go.mod")) == [tmp_path / "real" / "go.mod"]

    def test_nested_git_dir_pruned(self, tmp_path: Path) -> None:
        """A subdirectory with its own .git directory is another repo — skip it."""
        _write(tmp_path, "go.mod")
        (tmp_path / "sibling-repo" / ".git").mkdir(parents=True)
        _write(tmp_path, "sibling-repo/go.mod")
        _write(tmp_path, "sibling-repo/deep/go.mod")
        assert list(iter_glob(tmp_path, "go.mod")) == [tmp_path / "go.mod"]

    def test_nested_git_file_pruned(self, tmp_path: Path) -> None:
        """Worktrees and submodules mark themselves with a .git FILE."""
        _write(tmp_path, "main.go")
        _write(tmp_path, "submodule/.git", "gitdir: ../.git/modules/submodule")
        _write(tmp_path, "submodule/sub.go")
        assert list(iter_glob(tmp_path, "*.go")) == [tmp_path / "main.go"]

    def test_walk_root_with_git_not_pruned(self, tmp_path: Path) -> None:
        """The walk root IS the repo being scanned — its own .git is exempt."""
        (tmp_path / ".git").mkdir()
        _write(tmp_path, "src/go.mod")
        assert list(iter_glob(tmp_path, "go.mod")) == [tmp_path / "src" / "go.mod"]

    def test_nested_git_pruning_can_be_disabled(self, tmp_path: Path) -> None:
        (tmp_path / "vendored" / ".git").mkdir(parents=True)
        _write(tmp_path, "vendored/go.mod")
        found = list(iter_glob(tmp_path, "go.mod", prune_nested_git=False))
        assert found == [tmp_path / "vendored" / "go.mod"]

    def test_custom_prune_dirs(self, tmp_path: Path) -> None:
        """Callers may pass their own prune set (narrower or broader)."""
        _write(tmp_path, "dist/package.json")
        _write(tmp_path, "node_modules/x/package.json")
        narrow = frozenset({"node_modules"})
        found = set(iter_glob(tmp_path, "package.json", prune_dirs=narrow))
        assert found == {tmp_path / "dist" / "package.json"}

    def test_default_keeps_possible_source_dirs(self, tmp_path: Path) -> None:
        """The DEFAULT set must not prune dirs real projects use for source —
        coveragepy's main package is literally ``coverage/``; a module rooted
        at ``build/go.mod`` must stay discoverable."""
        _write(tmp_path, "coverage/__init__.py")
        _write(tmp_path, "build/go.mod")
        _write(tmp_path, "Library/app.py")
        _write(tmp_path, "Logs/worker.py")
        assert list(iter_glob(tmp_path, "__init__.py")) == [tmp_path / "coverage" / "__init__.py"]
        assert list(iter_glob(tmp_path, "go.mod")) == [tmp_path / "build" / "go.mod"]
        assert list(iter_glob(tmp_path, "app.py")) == [tmp_path / "Library" / "app.py"]
        assert list(iter_glob(tmp_path, "worker.py")) == [tmp_path / "Logs" / "worker.py"]

    def test_derived_set_prunes_out(self, tmp_path: Path) -> None:
        """PRUNED_DIRS_DERIVED (dynamic hints) prunes ``out`` by name."""
        _write(tmp_path, "out/settings.py")
        _write(tmp_path, "src/settings.py")
        found = list(iter_glob(tmp_path, "settings.py", prune_dirs=PRUNED_DIRS_DERIVED))
        assert found == [tmp_path / "src" / "settings.py"]

    def test_prune_predicate_decides_per_directory(self, tmp_path: Path) -> None:
        """``prune`` sees each directory's path, so two dirs with one name can differ."""
        _write(tmp_path, "a/gen/settings.py")
        _write(tmp_path, "b/gen/settings.py")
        found = list(
            iter_glob(tmp_path, "settings.py", prune=lambda d: d == tmp_path / "a" / "gen")
        )
        assert found == [tmp_path / "b" / "gen" / "settings.py"]

    def test_default_prune_set_contents(self) -> None:
        """Canary: the dirs behind past incidents stay pruned."""
        for d in ("node_modules", ".venv", "__pycache__", ".git", ".repowise", ".next"):
            assert d in PRUNED_DIRS
        for d in ("Library", "Temp", "Logs", "UserSettings", "MemoryCaptures"):
            assert d not in PRUNED_DIRS
        for d in ("dist", "build", "out", "coverage", "target"):
            assert d not in PRUNED_DIRS  # possible source dirs — derived set only
        # The traverser's is_output_dir decides these per directory.
        for d in ("dist", "build", "coverage", "target"):
            assert d not in PRUNED_DIRS_DERIVED
        assert "out" in PRUNED_DIRS_DERIVED

    def test_skip_dir_policy_has_one_owner(self) -> None:
        """The index's blocked set is the never-source set plus the policy set."""
        from repowise.core.ingestion import traverser
        from repowise.core.ingestion.dynamic_hints import _walk

        assert INDEX_BLOCKED_DIRS == PRUNED_DIRS | POLICY_BLOCKED_DIRS
        assert traverser._BLOCKED_DIRS is INDEX_BLOCKED_DIRS
        # Dynamic hints read what the index reads.
        assert INDEX_BLOCKED_DIRS <= _walk.PRUNED_DIRS
        # Vendored code is skipped by policy, never by the default walk:
        # manifest discovery still has to see a vendored tree.
        for d in ("vendor", "fixtures", "conftest"):
            assert d in POLICY_BLOCKED_DIRS
            assert d not in PRUNED_DIRS
        for d in (".yarn", ".nox", ".turbo", ".eggs", "site-packages", ".idea", ".repowise"):
            assert d in PRUNED_DIRS

    def test_default_walk_keeps_vendor(self, tmp_path: Path) -> None:
        _write(tmp_path, "vendor/github.com/x/y/go.mod")
        _write(tmp_path, "go.mod")
        found = sorted(p.relative_to(tmp_path).as_posix() for p in iter_glob(tmp_path, "go.mod"))
        assert found == ["go.mod", "vendor/github.com/x/y/go.mod"]


# ---------------------------------------------------------------------------
# walk_repo — low-level walk
# ---------------------------------------------------------------------------


class TestWalkRepo:
    def test_caller_can_bound_depth_via_dirnames(self, tmp_path: Path) -> None:
        _write(tmp_path, "a/b/c/d/deep.txt")
        _write(tmp_path, "a/shallow.txt")
        seen: list[str] = []
        for dirpath, dirnames, filenames in walk_repo(tmp_path):
            if len(dirpath.relative_to(tmp_path).parts) >= 1:
                dirnames[:] = []
            seen.extend(filenames)
        assert "shallow.txt" in seen
        assert "deep.txt" not in seen

    def test_nested_git_subtree_never_yielded(self, tmp_path: Path) -> None:
        _write(tmp_path, "ours.txt")
        (tmp_path / "other" / ".git").mkdir(parents=True)
        _write(tmp_path, "other/theirs.txt")
        yielded_dirs = [d for d, _, _ in walk_repo(tmp_path)]
        assert tmp_path / "other" not in yielded_dirs


class TestIterFiles:
    def _seed(self, root: Path) -> None:
        _write(root, "top.txt")
        _write(root, "pkg/a.py")
        _write(root, "pkg/sub/b.py")
        (root / "empty_dir").mkdir()
        (root / "pkg" / "empty_sub").mkdir()
        _write(root, "node_modules/dep/index.js")
        _write(root, "other/.git/HEAD")
        _write(root, "other/theirs.txt")

    def _rels(self, root: Path, paths) -> list[str]:
        return sorted(p.relative_to(root).as_posix() for p in paths)

    def test_module_level_excludes_directories(self, tmp_path: Path) -> None:
        self._seed(tmp_path)
        found = list(iter_files(tmp_path))
        assert found
        assert all(p.is_file() for p in found)
        assert not any(p.name in {"empty_dir", "empty_sub", "pkg", "sub"} for p in found)

    def test_module_level_prunes_like_walk_repo(self, tmp_path: Path) -> None:
        self._seed(tmp_path)
        expected = sorted(
            (dirpath / name).relative_to(tmp_path).as_posix()
            for dirpath, _dirs, names in walk_repo(tmp_path)
            for name in names
        )
        assert self._rels(tmp_path, iter_files(tmp_path)) == expected
        assert not any(r.startswith("node_modules/") for r in expected)
        assert not any(r.startswith("other/") for r in expected)
        assert "pkg/sub/b.py" in expected

    def test_module_level_honors_custom_prune(self, tmp_path: Path) -> None:
        self._seed(tmp_path)
        rels = self._rels(tmp_path, iter_files(tmp_path, prune=lambda d: d.name == "sub"))
        assert "pkg/a.py" in rels
        assert "pkg/sub/b.py" not in rels

    def test_module_level_can_keep_default_pruned_dirs(self, tmp_path: Path) -> None:
        self._seed(tmp_path)
        rels = self._rels(tmp_path, iter_files(tmp_path, prune_dirs=frozenset()))
        assert "node_modules/dep/index.js" in rels

    def test_snapshot_excludes_directories(self, tmp_path: Path) -> None:
        self._seed(tmp_path)
        snap = WalkSnapshot(tmp_path)
        found = list(snap.iter_files(tmp_path))
        assert found
        assert all(p.is_file() for p in found)
        assert self._rels(tmp_path, found) == self._rels(tmp_path, iter_files(tmp_path))

    def test_snapshot_subtree_query(self, tmp_path: Path) -> None:
        self._seed(tmp_path)
        snap = WalkSnapshot(tmp_path)
        assert self._rels(tmp_path, snap.iter_files(tmp_path / "pkg")) == [
            "pkg/a.py",
            "pkg/sub/b.py",
        ]
        assert self._rels(tmp_path, snap.iter_files(tmp_path / "pkg" / "sub")) == ["pkg/sub/b.py"]

    def test_snapshot_subtree_does_not_match_name_prefix_siblings(self, tmp_path: Path) -> None:
        _write(tmp_path, "pkg/a.py")
        _write(tmp_path, "pkg2/c.py")
        snap = WalkSnapshot(tmp_path)
        assert self._rels(tmp_path, snap.iter_files(tmp_path / "pkg")) == ["pkg/a.py"]

    def test_snapshot_root_outside_falls_back_to_live_walk(self, tmp_path: Path) -> None:
        inside = tmp_path / "inside"
        outside = tmp_path / "outside"
        _write(inside, "x.py")
        _write(outside, "y/z.py")
        (outside / "empty").mkdir()
        _write(outside, "node_modules/dep.js")
        snap = WalkSnapshot(inside)
        found = list(snap.iter_files(outside))
        assert self._rels(outside, found) == ["y/z.py"]
        assert all(p.is_file() for p in found)


# ---------------------------------------------------------------------------
# Links: a link must never delete its target's subtree
# ---------------------------------------------------------------------------


def _walked(root: Path) -> tuple[list[str], list[str]]:
    """``(dirs, files)`` of one walk, root-relative and posix, sorted."""
    dirs: list[str] = []
    files: list[str] = []
    for dirpath, _dirnames, filenames in walk_repo(root):
        rel = dirpath.relative_to(root).as_posix()
        dirs.append(rel)
        files.extend(f"{rel}/{f}".removeprefix("./") for f in filenames)
    return sorted(dirs), sorted(files)


def _seed_tree(root: Path) -> None:
    _write(root, "svc/svc.py")
    _write(root, "svc/api/main.py")
    _write(root, "zz/z.py")


def _symlink(link: Path, target: Path) -> None:
    try:
        os.symlink(target, link, target_is_directory=True)
    except (OSError, NotImplementedError) as exc:  # pragma: no cover - env dependent
        pytest.skip(f"cannot create a directory symlink here: {exc}")


def _junction(link: Path, target: Path) -> None:
    if sys.platform != "win32":  # pragma: no cover - platform dependent
        pytest.skip("junctions are Windows-only")
    r = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(target)],
        capture_output=True,
        text=True,
    )
    if r.returncode:  # pragma: no cover - env dependent
        pytest.skip(f"mklink /J unavailable: {r.stderr.strip()}")


_EXPECTED_DIRS = [".", "svc", "svc/api", "zz"]
_EXPECTED_FILES = ["svc/api/main.py", "svc/svc.py", "zz/z.py"]


class TestLinksDoNotShadowTheirTarget:
    """``visited_real`` recorded a link's *target* as visited, and
    ``followlinks=False`` meant the walk then never went there — so whichever
    of the pair sorted first won, and a link sorted ahead of its target removed
    the target's whole subtree from the result.

    The walk is shared by module attribution (a persisted, user-visible column),
    package-root discovery, the manifest scan, the TS/.NET resolvers and the
    workspace service-boundary extractor, so a shadowed subtree is silently
    wrong in all of them at once.
    """

    def test_a_symlink_sorted_ahead_of_its_target_keeps_the_target(
        self, tmp_path: Path
    ) -> None:
        _seed_tree(tmp_path)
        # "linked" sorts before "svc", so os.walk reaches the link first.
        _symlink(tmp_path / "linked", tmp_path / "svc")

        dirs, files = _walked(tmp_path)
        assert dirs == _EXPECTED_DIRS
        assert files == _EXPECTED_FILES

    def test_a_symlink_sorted_after_its_target_is_still_not_duplicated(
        self, tmp_path: Path
    ) -> None:
        """The order that always worked has to keep working — and the subtree
        must appear once, under its real name, not twice."""
        _seed_tree(tmp_path)
        _symlink(tmp_path / "zzz_linked", tmp_path / "svc")

        dirs, files = _walked(tmp_path)
        assert dirs == _EXPECTED_DIRS
        assert files == _EXPECTED_FILES

    def test_a_junction_reports_files_under_their_real_path(self, tmp_path: Path) -> None:
        """Junctions are the worse half and were filed as merely "the same
        shape". ``followlinks=False`` does not suppress them — Windows tags a
        junction a mount point rather than a symlink — so the walk descended
        the link, claimed the target as visited, and then reported every file
        under ``linked/...`` instead of ``svc/...``: not a missing subtree but
        a wrongly-named one, which is worse for a persisted path column.
        """
        _seed_tree(tmp_path)
        _junction(tmp_path / "linked", tmp_path / "svc")

        dirs, files = _walked(tmp_path)
        assert dirs == _EXPECTED_DIRS
        assert files == _EXPECTED_FILES

    def test_an_unlinked_tree_is_untouched(self, tmp_path: Path) -> None:
        """The fix must be invisible on a tree with no links in it, which is
        every repo this has ever been run against."""
        _seed_tree(tmp_path)
        assert _walked(tmp_path) == (_EXPECTED_DIRS, _EXPECTED_FILES)


class TestALinkedWalkRootStillSeesItsOwnTree:
    """The topology every other test in this file happens to avoid.

    Found by adversarial review, and it is the interesting kind of miss: the
    first fix asked "is this child a link?" as ``realpath(child) !=
    abspath(child)``. ``abspath`` resolves nothing, so a symlink anywhere in the
    **root's own prefix** makes every child at every depth compare unequal, and
    the walk prunes the whole tree — ``walk_repo(linked_root)`` returned the
    root and nothing under it.

    Not exotic: macOS ``/tmp`` is a symlink to ``/private/tmp``, container bind
    mounts and mapped drives do the same, and ``walk_repo`` is shared by module
    attribution, package-root discovery, both resolvers and the CLI scanner —
    a repo checked out under one would have indexed as empty. Every link test
    above seeds a real ``tmp_path`` and links only *inside* it, so all of them
    passed on the broken version.
    """

    def test_a_symlinked_root_walks_the_same_tree_as_the_real_one(
        self, tmp_path: Path
    ) -> None:
        real = tmp_path / "real"
        real.mkdir()
        _seed_tree(real)
        _symlink(tmp_path / "via_link", real)

        assert _walked(tmp_path / "via_link") == _walked(real)
        assert _walked(real) == (_EXPECTED_DIRS, _EXPECTED_FILES)

    def test_a_junctioned_root_walks_the_same_tree_as_the_real_one(
        self, tmp_path: Path
    ) -> None:
        real = tmp_path / "real"
        real.mkdir()
        _seed_tree(real)
        _junction(tmp_path / "via_junction", real)

        assert _walked(tmp_path / "via_junction") == _walked(real)

    def test_an_in_tree_link_is_still_caught_under_a_linked_root(
        self, tmp_path: Path
    ) -> None:
        """Both halves at once — the prefix must not mask a real reparse point."""
        real = tmp_path / "real"
        real.mkdir()
        _seed_tree(real)
        _symlink(real / "linked", real / "svc")

        assert _walked(real) == (_EXPECTED_DIRS, _EXPECTED_FILES)
        _symlink(tmp_path / "via_link", real)
        assert _walked(tmp_path / "via_link") == (_EXPECTED_DIRS, _EXPECTED_FILES)


class TestLinkCyclesStillTerminate:
    """The guard the fix had to preserve. ``visited_real`` exists because
    ``os.walk`` cannot detect a junction cycle by inode on Windows; pruning
    in-tree link targets must not give that up.
    """

    def test_a_self_referential_link_does_not_recurse(self, tmp_path: Path) -> None:
        _seed_tree(tmp_path)
        _symlink(tmp_path / "svc" / "loop", tmp_path / "svc")

        dirs, files = _walked(tmp_path)
        assert dirs == _EXPECTED_DIRS
        assert files == _EXPECTED_FILES

    def test_a_junction_to_an_ancestor_does_not_recurse(self, tmp_path: Path) -> None:
        _seed_tree(tmp_path)
        _junction(tmp_path / "svc" / "api" / "up", tmp_path)

        dirs, files = _walked(tmp_path)
        assert dirs == _EXPECTED_DIRS
        assert files == _EXPECTED_FILES

    def test_a_junction_to_an_external_tree_is_still_walked(self, tmp_path: Path) -> None:
        """Only *in-tree* targets are pruned. A link out of the tree is a
        genuine external mount the caller asked to include, and it is also the
        case that still needs its realpath recorded — ``os.walk`` will descend
        a junction into it, so a cycle inside that tree has to be caught.
        """
        outside = tmp_path.parent / f"{tmp_path.name}_external"
        (outside / "pkg").mkdir(parents=True)
        (outside / "pkg" / "ext.py").write_text("x", encoding="utf-8")
        root = tmp_path / "repo"
        root.mkdir()
        _seed_tree(root)
        _junction(root / "vendored", outside)

        _dirs, files = _walked(root)
        assert "vendored/pkg/ext.py" in files
        assert set(_EXPECTED_FILES) <= set(files)

    def test_a_cycle_inside_an_out_of_tree_target_is_still_caught(
        self, tmp_path: Path
    ) -> None:
        """``visited_real`` is still load-bearing, and only here.

        In-tree links never reach it now — they are pruned first — so it would
        be easy to conclude it is dead and delete it. It is not: an out-of-tree
        junction is *descended*, and a link inside that external tree pointing
        back at the external tree's own root is outside the walk root, so the
        in-tree rule does not fire. Without the realpath set the walk re-enters
        it until ``max_depth`` and reports the same files 60-odd times.

        Mutation-checked: neutering ``visited_real`` passes every other test in
        this file.
        """
        outside = tmp_path.parent / f"{tmp_path.name}_ext_cycle"
        (outside / "pkg").mkdir(parents=True)
        (outside / "pkg" / "ext.py").write_text("x", encoding="utf-8")
        _junction(outside / "pkg" / "back", outside)
        root = tmp_path / "repo"
        root.mkdir()
        _seed_tree(root)
        _junction(root / "vendored", outside)

        _dirs, files = _walked(root)
        # Every re-entry yields a *new* relative path
        # (``vendored/pkg/back/pkg/ext.py`` and so on down to ``max_depth``), so
        # asserting uniqueness or a per-path count proves nothing — the total is
        # what moves. Four files: the three seeded plus the external one, once.
        assert files == sorted([*_EXPECTED_FILES, "vendored/pkg/ext.py"]), files[:8]

    @pytest.mark.parametrize("link", [_symlink, _junction], ids=["symlink", "junction"])
    def test_siblings_linking_to_each_other_terminate(self, tmp_path: Path, link) -> None:
        _seed_tree(tmp_path)
        _write(tmp_path, "other/o.py")
        link(tmp_path / "svc" / "to_other", tmp_path / "other")
        link(tmp_path / "other" / "to_svc", tmp_path / "svc")

        dirs, files = _walked(tmp_path)
        assert dirs == sorted([*_EXPECTED_DIRS, "other"])
        assert files == sorted([*_EXPECTED_FILES, "other/o.py"])

    def test_an_out_of_tree_sibling_loop_lists_each_file_once(self, tmp_path: Path) -> None:
        """Two junctions into one external tree, the first at a subdirectory
        of the second's target. A plain directory under the second resolves by
        joining onto its parent, so it must still meet the visited set."""
        outside = tmp_path.parent / f"{tmp_path.name}_ext_siblings"
        _write(outside, "a/a.py")
        _write(outside, "b/b.py")
        _junction(outside / "a" / "to_b", outside / "b")
        _junction(outside / "b" / "to_a", outside / "a")
        root = tmp_path / "repo"
        root.mkdir()
        _seed_tree(root)
        _junction(root / "a_first", outside / "a")
        _junction(root / "b_all", outside)

        _dirs, files = _walked(root)
        ext = [f for f in files if f.endswith(("a.py", "b.py"))]
        assert sorted(Path(f).name for f in ext) == ["a.py", "b.py"], ext


class TestRealpathOnlyForLinks:
    """``realpath`` costs two ``_getfinalpathname`` calls on Windows and was
    paid for every directory; a plain directory resolves by a join."""

    def test_an_unlinked_tree_resolves_only_the_root(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _seed_tree(tmp_path)
        _write(tmp_path, "deep/a/b/c/d.py")
        calls: list[str] = []
        real = os.path.realpath
        monkeypatch.setattr(
            os.path, "realpath", lambda p, *a, **k: calls.append(p) or real(p, *a, **k)
        )

        dirs, _files = _walked(tmp_path)
        assert len(dirs) == 8
        assert len(calls) == 1

    def test_a_link_is_still_resolved(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _seed_tree(tmp_path)
        _symlink(tmp_path / "linked", tmp_path / "svc")
        calls: list[str] = []
        real = os.path.realpath
        monkeypatch.setattr(
            os.path, "realpath", lambda p, *a, **k: calls.append(p) or real(p, *a, **k)
        )

        assert _walked(tmp_path) == (_EXPECTED_DIRS, _EXPECTED_FILES)
        assert len(calls) == 2


# ---------------------------------------------------------------------------
# --include-submodules plumbing — scanners must honor prune_nested_git=False
# ---------------------------------------------------------------------------


class TestSubmodulePlumbing:
    def test_read_go_modules_can_include_submodules(self, tmp_path: Path) -> None:
        from repowise.core.ingestion.resolvers.go import read_go_modules

        _write(tmp_path, "go.mod", "module example.com/root\n")
        _write(tmp_path, "vendored/.git", "gitdir: ../.git/modules/vendored")
        _write(tmp_path, "vendored/go.mod", "module example.com/vendored\n")

        default = dict(read_go_modules(tmp_path))
        assert default == {"": "example.com/root"}

        included = dict(read_go_modules(tmp_path, prune_nested_git=False))
        assert included == {"": "example.com/root", "vendored": "example.com/vendored"}

    def test_graph_builder_threads_include_submodules(self, tmp_path: Path) -> None:
        """Either traverser flag that indexes .git-bearing subdirs must also
        stop resolver scans from pruning them."""
        from repowise.core.ingestion import GraphBuilder

        assert GraphBuilder(tmp_path)._prune_nested_git is True
        assert GraphBuilder(tmp_path, include_submodules=True)._prune_nested_git is False
        assert GraphBuilder(tmp_path, include_nested_repos=True)._prune_nested_git is False

    def test_resolver_context_default(self) -> None:
        from repowise.core.ingestion.resolvers.context import ResolverContext

        ctx = ResolverContext(path_set=set(), stem_map={}, graph=None)
        assert ctx.prune_nested_git is True


# ---------------------------------------------------------------------------
# Traverser monorepo detection — must share _walk's boundary semantics
# ---------------------------------------------------------------------------


class TestMonorepoDetectionBoundaries:
    def test_nested_repo_not_reported_as_package(self, tmp_path: Path) -> None:
        """A sibling/vendored repo inside the tree is not a package of THIS
        repo — and must not be rglob-scanned for language/entry points
        (that scan ran for minutes per sibling on multi-repo directories)."""
        from repowise.core.ingestion.traverser import FileTraverser

        _write(tmp_path, "packages/app/package.json", "{}")
        _write(tmp_path, "packages/app/index.ts", "export {}")
        (tmp_path / "sibling" / ".git").mkdir(parents=True)
        _write(tmp_path, "sibling/package.json", "{}")
        _write(tmp_path, "node_modules/dep/package.json", "{}")

        traverser = FileTraverser(tmp_path)
        packages, _ = traverser._detect_monorepo()
        paths = {p.path for p in packages}
        assert "packages/app" in paths
        assert "sibling" not in paths
        assert all(not p.startswith("node_modules") for p in paths)

    def test_nested_repo_reported_when_opted_in(self, tmp_path: Path) -> None:
        from repowise.core.ingestion.traverser import FileTraverser

        (tmp_path / "sibling" / ".git").mkdir(parents=True)
        _write(tmp_path, "sibling/package.json", "{}")

        traverser = FileTraverser(tmp_path, include_nested_repos=True)
        packages, _ = traverser._detect_monorepo()
        assert "sibling" in {p.path for p in packages}


# ---------------------------------------------------------------------------
# external_systems._discover — depth bound must match the historical rglob
# ---------------------------------------------------------------------------


class TestExternalSystemsDiscoverDepth:
    def test_depth_bound_matches_old_rglob_semantics(self, tmp_path: Path) -> None:
        """Old code: rglob("*") + skip files with >4 relative parts. The
        walk_repo rewrite bounds descent by clearing dirnames at dir-depth 3;
        files at exactly 4 relative parts must stay IN, 5 must stay OUT."""
        from repowise.core.ingestion.external_systems import _discover

        _write(tmp_path, "package.json", "{}")  # 1 part
        _write(tmp_path, "a/package.json", "{}")  # 2 parts
        _write(tmp_path, "a/b/c/package.json", "{}")  # 4 parts — boundary, kept
        _write(tmp_path, "a/b/c/d/package.json", "{}")  # 5 parts — too deep
        found = {p.relative_to(tmp_path).as_posix() for p in _discover(tmp_path)}
        assert "package.json" in found
        assert "a/package.json" in found
        assert "a/b/c/package.json" in found
        assert "a/b/c/d/package.json" not in found


# ---------------------------------------------------------------------------
# Regression guard — no new direct filesystem-walk call sites
# ---------------------------------------------------------------------------
#
# Three call shapes, three histories:
#   .rglob(        two multi-minute init stalls plus foreign-manifest leaks
#                  (see module docstring)
#   os.walk(       every hand-rolled walk re-invented (and drifted) its own
#                  prune list, and none carried the nested-git or
#                  junction-cycle guards
#   .glob("...**   recursive Path.glob descends into node_modules/.venv and
#                  nested repos even when matches are filtered afterwards;
#                  coverage discovery shipped exactly this bug
#
# Allowlist additions require a justification comment: the walk root is a
# tightly-bounded directory that cannot contain junk trees or nested repos,
# the file IS the shared implementation, or migration onto fs_walk is a
# tracked follow-up. Matching is on comment-stripped lines, so prose
# mentions of these names in ``#`` comments do not trip the guard
# (docstring mentions still do — keep call syntax out of docstrings).

_GUARD_KINDS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("rglob", re.compile(r"\.rglob\(")),
    ("os.walk", re.compile(r"\bos\.walk\(")),
    ("recursive-glob", re.compile(r"""\.glob\(\s*[rbuf]*['"][^'"]*\*\*""")),
)

_WALK_ALLOWLIST: dict[tuple[str, str], frozenset[str]] = {
    # The shared implementation (uses os.walk; docstrings reference rglob).
    ("core", "fs_walk.py"): frozenset({"rglob", "os.walk"}),
    # The gitignore-aware index walk; migration onto walk_repo is a tracked
    # follow-up (it must keep its pathspec layer on top).
    ("core", "ingestion/traverser.py"): frozenset({"os.walk"}),
    # Repo DISCOVERY: exists to find nested .git dirs, prunes in-place;
    # migration onto walk_repo(prune_nested_git=False) is a tracked follow-up.
    ("core", "workspace/scanner.py"): frozenset({"os.walk"}),
}


def _guarded_src_roots() -> dict[str, Path]:
    # tests/unit/ingestion/ → repo root → packages/<pkg>/src/repowise/<pkg>
    repo_root = Path(__file__).resolve().parents[3]
    return {
        "core": repo_root / "packages" / "core" / "src" / "repowise" / "core",
        "cli": repo_root / "packages" / "cli" / "src" / "repowise" / "cli",
        "server": repo_root / "packages" / "server" / "src" / "repowise" / "server",
    }


def _strip_comments(text: str) -> str:
    return "\n".join(line.split("#", 1)[0] for line in text.splitlines())


class TestNoUnprunedWalkRegression:
    def test_no_new_walk_call_sites(self) -> None:
        offenders: list[str] = []
        for tree, root in _guarded_src_roots().items():
            assert root.is_dir(), f"layout changed? {root}"
            for py in root.rglob("*.py"):  # tests may rglob; src may not.
                rel = py.relative_to(root).as_posix()
                allowed = _WALK_ALLOWLIST.get((tree, rel), frozenset())
                text = _strip_comments(py.read_text(encoding="utf-8", errors="ignore"))
                for kind, pattern in _GUARD_KINDS:
                    if kind in allowed:
                        continue
                    if pattern.search(text):
                        offenders.append(f"{tree}:{rel} [{kind}]")
        assert not offenders, (
            "Direct filesystem-walk calls found — use "
            "repowise.core.fs_walk.iter_glob/walk_repo/WalkSnapshot instead "
            "(prunes node_modules/.venv AND nested git repos, guards against "
            "junction cycles). Unpruned walks have caused multi-minute init "
            f"stalls and cross-repo manifest leaks. Offenders: {offenders}"
        )

    def test_allowlist_entries_still_needed(self) -> None:
        """An allowlist entry whose file no longer matches its kinds is stale —
        prune it so the exemption cannot silently cover future code."""
        roots = _guarded_src_roots()
        kind_res = dict(_GUARD_KINDS)
        stale: list[str] = []
        for (tree, rel), kinds in _WALK_ALLOWLIST.items():
            py = roots[tree] / rel
            if not py.is_file():
                stale.append(f"{tree}:{rel} (file gone)")
                continue
            text = _strip_comments(py.read_text(encoding="utf-8", errors="ignore"))
            for kind in kinds:
                if not kind_res[kind].search(text):
                    stale.append(f"{tree}:{rel} [{kind}]")
        assert not stale, f"Stale allowlist entries — remove them: {stale}"


@pytest.mark.parametrize("name", ["Go.mod", "a.JSON", "x.ts", "README", "b", "[odd].md"])
@pytest.mark.parametrize("folder", ["", "src/", "Src/deep/", "META-INF/spring/"])
def test_many_patterns_match_as_fnmatch_does_one_by_one(name: str, folder: str) -> None:
    patterns = ("go.mod", "*.json", "[xy].ts", "src/*", "META-INF/spring/*.md", "READ?E", "[[]*")

    def alone(pattern: str) -> bool:
        if "/" not in pattern:
            return fnmatch.fnmatch(name, pattern)
        return any(fnmatch.fnmatch(folder + name, p) for p in (pattern, "*/" + pattern))

    assert _matcher(patterns)(folder + name, name) == any(map(alone, patterns))
    assert not _matcher(())(folder + name, name)
