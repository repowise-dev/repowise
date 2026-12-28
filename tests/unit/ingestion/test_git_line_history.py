"""The one-pass blame says what ``git blame`` says, or says nothing and git blame runs."""

from __future__ import annotations

import asyncio
import io
import os
import random
import shutil
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

from repowise.core.ingestion.git_indexer import GitIndexer, function_blame
from repowise.core.ingestion.git_indexer._folders import remove_tree
from repowise.core.ingestion.git_indexer.function_blame import BlameIndex, parse_blame
from repowise.core.ingestion.git_indexer.line_history import (
    LineHistory,
    _changes,
    _git,
    _read,
    _result,
    _scratch,
    _trace,
    read_line_history,
)

Tree = dict[str, bytes]


def _git_out(root: Path, *args: str, given: bytes | None = None) -> bytes:
    return subprocess.run(
        ["git", *args], cwd=root, input=given, capture_output=True, check=True
    ).stdout


class _Repo:
    """A history written commit by commit through ``git fast-import``: any shape, one process."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.trees: list[Tree] = []
        self._out: list[bytes] = []

    def commit(
        self,
        tree: Tree,
        *parents: int,
        links: tuple[str, ...] = (),
        author: bytes | None = None,
        encoding: bytes | None = None,
    ) -> int:
        """A commit holding exactly *tree*; *parents* are earlier return values."""
        n = len(self.trees)
        who = b"Dev %d <dev%d@example.com> %d +0000" % (n % 4, n % 4, 1_700_000_000 + n * 60)
        out = [b"commit refs/heads/main\nmark :%d\n" % (n + 1)]
        name = who if author is None else b"%s %d +0000" % (author, 1_700_000_000 + n * 60)
        out.append(b"author %s\ncommitter %s\n" % (name, who))
        out.append(b"encoding %s\n" % encoding if encoding else b"")
        out.append(b"data 5\nstep\n\n")
        if parents:
            out.append(b"from :%d\n" % (parents[0] + 1))
            out += [b"merge :%d\n" % (p + 1) for p in parents[1:]]
        else:
            out.insert(0, b"reset refs/heads/main\n")
        out.append(b"deleteall\n")
        for path, data in tree.items():
            mode = b"120000" if path in links else b"100644"
            out.append(b"M %s inline %s\ndata %d\n%s\n" % (mode, path.encode(), len(data), data))
        self._out += out
        self.trees.append(dict(tree))
        return n

    def write(self, *init: str) -> Path:
        self.root.mkdir(parents=True, exist_ok=True)
        _git_out(self.root, "init", "-q", "-b", "main", *init)
        _git_out(self.root, "config", "core.autocrlf", "false")
        _git_out(self.root, "config", "core.symlinks", "false")
        _git_out(self.root, "config", "user.name", "Dev")
        _git_out(self.root, "config", "user.email", "dev@example.com")
        _git_out(self.root, "fast-import", "--quiet", given=b"".join(self._out))
        _git_out(self.root, "reset", "-q", "--hard", "main")
        return self.root


def _lines(*names: object, end: str = "\n") -> bytes:
    return "".join(f"value_{n} = compute({n}){end}" for n in names).encode()


def _blame(root: Path, path: str, *options: str) -> BlameIndex:
    raw = _git_out(root, "blame", "--line-porcelain", *options, "HEAD", "--", path)
    return parse_blame(raw.decode("utf-8", "surrogateescape"))


def _same_as_blame(root: Path, history: LineHistory, files: list[str]) -> list[str]:
    """Compare every answered file with git; returns the files with no answer."""
    unanswered = []
    for path in files:
        answer = history.blame(path)
        if answer is None:
            unanswered.append(path)
            continue
        expected = _blame(root, path)
        assert answer == expected, path
        # Ownership ties go to who comes first.
        assert list(answer.lines) == list(expected.lines), path
        assert list(answer.authors) == list(expected.authors), path
    return unanswered


@pytest.fixture(autouse=True)
def _any_size(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_read, "_MIN_FILES", 1)
    monkeypatch.setattr(_read, "_COMMITS_PER_FILE", 10_000)


@pytest.fixture
def no_answer_left(monkeypatch: pytest.MonkeyPatch):
    """Turn off the pass's own check, so a wrong answer reaches the test."""
    monkeypatch.setattr(_read, "_check", lambda *_: None)


def _every_shape(root: Path, *init: str) -> tuple[Path, list[str]]:
    """One history with each thing that decides whose a line is."""
    repo = _Repo(root)
    ten = _lines(*range(10))
    tree: Tree = {
        "plain.py": ten,
        "moved_from.py": _lines(*range(20, 40)),
        "moved_and_edited_from.py": _lines(*range(40, 60)),
        "deep/folder/same.py": _lines(*range(60, 70)),
        "crlf.py": _lines(*range(5), end="\r\n"),
        "müller/größe.py": _lines(*range(70, 75)),
        "empty.py": b"",
        "no_newline.py": b"a = 1\nb = 2",
        "back_and_forth.py": ten,
        "conflict.py": ten,
        "gone.py": ten,
        "readme.md": b"# Title\n",
    }
    first = repo.commit(tree)
    tree = {**tree, "plain.py": _lines(0, "x", *range(2, 10), "tail")}
    tree["back_and_forth.py"] = _lines("changed", *range(1, 10))
    tree["no_newline.py"] = b"a = 1\nb = 2\n"
    tree["crlf.py"] = _lines(0, 1, "x", 3, 4, end="\r\n")
    second = repo.commit(tree, first)
    tree = {k: v for k, v in tree.items() if k not in ("moved_from.py", "gone.py")}
    tree["deep/moved_to.py"] = repo.trees[second]["moved_from.py"]
    del tree["moved_and_edited_from.py"]
    tree["moved_and_edited_to.py"] = _lines(*range(40, 50), "new", *range(52, 60))
    tree["brand_new.py"] = _lines(*range(900, 930))
    third = repo.commit(tree, second)
    # A revert makes a version that was there before, a file comes back after a deletion.
    tree = {**tree, "back_and_forth.py": ten, "gone.py": _lines(*range(9), "again")}
    tree["conflict.py"] = _lines("ours", *range(1, 10))
    ours = repo.commit(tree, third)
    side = dict(repo.trees[third])
    side["conflict.py"] = _lines("theirs", *range(1, 9), "their end")
    side["only_theirs.py"] = _lines(*range(300, 310))
    side["plain.py"] = _lines("side", *range(1, 10))
    theirs = repo.commit(side, second)
    merged = {**tree, "only_theirs.py": side["only_theirs.py"]}
    merged["conflict.py"] = _lines("both", *range(1, 9), "their end")
    merged["plain.py"] = side["plain.py"]
    merged["added_by_the_merge.py"] = _lines(*range(400, 405))
    merge = repo.commit(merged, ours, theirs)
    merged = {**merged, "crlf.py": _lines(0, 1, "x", 3, 4)}  # only the line endings change
    repo.commit(merged, merge)
    return repo.write(*init), [p for p in merged if p.endswith(".py")]


@pytest.mark.parametrize("ids", ["sha1", "sha256"])
@pytest.mark.usefixtures("no_answer_left")
def test_every_line_has_the_commit_git_blame_names(tmp_path: Path, ids: str) -> None:
    root, files = _every_shape(tmp_path / "r", f"--object-format={ids}")
    history = read_line_history(root, files)
    assert history is not None
    # The merge added it: blame would look for a rename from each parent.
    assert _same_as_blame(root, history, files) == ["added_by_the_merge.py"]


def _random_history(root: Path, seed: int) -> tuple[Path, list[str]]:
    """Branches, conflict merges, renames, reverts, cherry-picks and re-added files at random."""
    rng = random.Random(seed)
    repo = _Repo(root)
    names = [f"{d}{n}.py" for d in ("", "a/", "a/b/") for n in ("one", "two", "three", "four")]
    versions: dict[str, list[bytes]] = {}

    def edited(data: bytes) -> bytes:
        lines = data.splitlines(keepends=True) or [b"start\n"]
        for _ in range(rng.randint(1, 3)):
            at = rng.randrange(len(lines) + 1)
            # Few distinct lines, so diffs have more than one way to match.
            new = [b"line %d\n" % rng.randrange(12) for _ in range(rng.randint(0, 3))]
            lines[at : at + rng.randint(0, 3)] = new
        return b"".join(lines)

    def step(tree: Tree) -> Tree:
        tree = dict(tree)
        for _ in range(rng.randint(1, 3)):
            path, do = rng.choice(names), rng.random()
            if path not in tree:
                source = rng.choice(sorted(tree)) if tree else None
                if source and do < 0.5:
                    data = tree.pop(source)
                    tree[path] = data if do < 0.2 else edited(data)
                elif do < 0.6 and versions.get(path):
                    tree[path] = rng.choice(versions[path])
                else:
                    tree[path] = b"".join(b"line %d\n" % rng.randrange(12) for _ in range(8))
            elif do < 0.12:
                del tree[path]
            elif do < 0.3:
                tree[path] = rng.choice(versions[path])
            else:
                tree[path] = edited(tree[path])
            if path in tree:
                versions.setdefault(path, []).append(tree[path])
        return tree

    def merge(ours: Tree, theirs: Tree) -> Tree:
        out: Tree = {}
        for path in sorted({*ours, *theirs}):
            sides = [t[path] for t in (ours, theirs) if path in t]
            if len(sides) == 1 and rng.random() < 0.3:
                continue
            if len(sides) == 2 and sides[0] != sides[1] and rng.random() < 0.5:
                half = [s.splitlines(keepends=True) for s in sides]
                out[path] = b"".join(half[0][:4] + half[1][4:])
                versions.setdefault(path, []).append(out[path])
            else:
                out[path] = rng.choice(sides)
        return out

    tips = [repo.commit(step({}))]
    for _ in range(60):
        kind, tip = rng.random(), rng.randrange(len(tips))
        if kind < 0.2 and len(tips) < 4:
            tips.append(repo.commit(step(repo.trees[tips[tip]]), tips[tip]))
        elif kind < 0.45 and len(tips) > 1:
            other = tips.pop(rng.choice([i for i in range(len(tips)) if i != tip]))
            mine = tips[tip if tip < len(tips) else -1]
            if mine != other:
                tree = merge(repo.trees[mine], repo.trees[other])
                tips[tips.index(mine)] = repo.commit(tree, mine, other)
        else:
            tips[tip] = repo.commit(step(repo.trees[tips[tip]]), tips[tip])
    while len(tips) > 1:
        other = tips.pop()
        tips[0] = repo.commit(merge(repo.trees[tips[0]], repo.trees[other]), tips[0], other)
    last = repo.commit(repo.trees[tips[0]], tips[0])
    return repo.write(), sorted(repo.trees[last])


@pytest.mark.usefixtures("no_answer_left")
@pytest.mark.parametrize("seed", range(6))
def test_random_histories_match_git_blame(tmp_path: Path, seed: int) -> None:
    root, files = _random_history(tmp_path / "r", seed)
    history = read_line_history(root, files)
    assert history is not None
    unanswered = _same_as_blame(root, history, files)
    assert len(unanswered) < len(files)


@pytest.fixture(scope="module")
def _built(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, list[str]]:
    return _every_shape(tmp_path_factory.mktemp("shapes") / "r")


@pytest.fixture
def shaped(_built: tuple[Path, list[str]], tmp_path: Path) -> tuple[Path, list[str]]:
    """A copy of the history with every shape, for a test that changes the repository."""
    root = tmp_path / "copy"
    shutil.copytree(_built[0], root)
    return root, _built[1]


@pytest.fixture
def scratch_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An empty temp directory, to see what a pass leaves in it."""
    home = tmp_path / "scratch home"
    home.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(home))
    return home


def _everything_in(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def test_writes_nothing_to_the_repository_and_leaves_no_scratch(
    shaped: tuple[Path, list[str]], scratch_home: Path
) -> None:
    root, files = shaped
    # Any command that ends in git's automatic gc would repack at these limits.
    _git_out(root, "config", "gc.auto", "1")
    _git_out(root, "config", "gc.autoPackLimit", "1")
    before = _everything_in(root)
    assert read_line_history(root, files) is not None
    assert _everything_in(root) == before
    assert list(scratch_home.iterdir()) == []


@pytest.mark.parametrize(
    "settings",
    [
        ["diff.renames=false", "diff.renameLimit=1", "diff.noprefix=true", "color.ui=always"],
        ["diff.mnemonicPrefix=true", "diff.interHunkContext=9", "diff.context=7"],
        ["log.showRoot=false", "log.showSignature=true", "diff.relative=true"],
        ["diff.external=false", "diff.wordRegex=.", "core.quotePath=true", "diff.submodule=log"],
        ["diff.indentHeuristic=false", "core.abbrev=7", "log.date=relative", "log.follow=true"],
    ],
)
@pytest.mark.usefixtures("no_answer_left")
def test_the_users_settings_do_not_change_the_answer(
    shaped: tuple[Path, list[str]], settings: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, files = shaped
    monkeypatch.setenv("GIT_DIFF_OPTS", "--unified=4")
    for setting in settings:
        _git_out(root, "config", *setting.split("=", 1))
    history = read_line_history(root, files)
    assert history is not None
    assert _same_as_blame(root, history, files) == ["added_by_the_merge.py"]


def test_blocks_are_placed_as_the_indent_setting_says(tmp_path: Path) -> None:
    def functions(*names: int) -> bytes:
        return b"".join(b"def f():\n    if x:\n        g(%d)\n    end()\n\n" % n for n in names)

    repo = _Repo(tmp_path / "r")
    first = repo.commit({"a.py": functions(0, 1)})
    repo.commit({"a.py": functions(0, 2, 1)}, first)
    root = repo.write()
    lines = []
    for value in ("true", "false"):
        _git_out(root, "config", "diff.indentHeuristic", value)
        history = read_line_history(root, ["a.py"])
        assert history is not None
        assert _same_as_blame(root, history, ["a.py"]) == []
        lines.append(history.blame("a.py").lines)
    assert lines[0] != lines[1]


@pytest.mark.usefixtures("no_answer_left")
def test_a_file_of_the_same_name_is_the_source_of_a_rename_before_a_closer_one(
    tmp_path: Path,
) -> None:
    repo = _Repo(tmp_path / "r")
    lines = list(range(40))
    first = repo.commit({"old/name.py": _lines(*lines[:-6], *"abcdef"), "keep.py": _lines(1)})
    second = repo.commit(
        {
            "old/name.py": _lines(*lines[:-6], *"abcdef"),
            "old/closer.py": _lines(*lines),
            "keep.py": _lines(1),
        },
        first,
    )
    repo.commit({"new/name.py": _lines(*lines[:-1], "z"), "keep.py": _lines(1)}, second)
    root = repo.write()
    owners = {sha for sha, _ in _blame(root, "new/name.py").lines.values()}
    commits = _git_out(root, "rev-list", "HEAD").decode().split()
    assert commits[2] in owners  # git went to old/name.py, not to the closer file
    assert commits[1] not in owners
    history = read_line_history(root, ["new/name.py", "keep.py"])
    assert history is not None
    assert _same_as_blame(root, history, ["keep.py", "new/name.py"]) == ["new/name.py"]


@pytest.mark.usefixtures("no_answer_left")
def test_a_file_with_nul_bytes_is_answered_like_any_other(tmp_path: Path) -> None:
    repo = _Repo(tmp_path / "r")
    first = repo.commit({"a.py": _lines(1, 2), "Strings.cs": "one\ntwo\n".encode("utf-16")})
    repo.commit({"a.py": _lines(1), "Strings.cs": "one\n2\nthree\n".encode("utf-16")}, first)
    root = repo.write()
    history = read_line_history(root, ["a.py", "Strings.cs"])
    assert history is not None
    assert _same_as_blame(root, history, ["a.py", "Strings.cs"]) == []


@pytest.mark.usefixtures("no_answer_left")
def test_a_version_made_again_is_followed_from_where_it_is_seen(tmp_path: Path) -> None:
    """Reformatted and reverted, on two branches and long ago."""
    repo = _Repo(tmp_path / "r")
    ten, other = _lines(*range(10)), _lines("x", *range(1, 9), "y")
    at = repo.commit({"a.py": ten, "n.py": _lines(0)})
    for i, text in enumerate([other, ten, other, ten]):
        at = repo.commit({"a.py": text, "n.py": _lines(i)}, at)
    fork = at
    ours = repo.commit({"a.py": other, "n.py": _lines("o")}, fork)
    ours = repo.commit({"a.py": ten, "n.py": _lines("o")}, ours)
    theirs = repo.commit({"a.py": ten, "n.py": _lines("t")}, fork)
    at = repo.commit({"a.py": ten, "n.py": _lines("m")}, theirs, ours)
    for i in range(20):
        at = repo.commit({"a.py": ten, "n.py": _lines("late", i)}, at)
    repo.commit({"a.py": _lines(*range(9), "end"), "n.py": _lines("late", 19)}, at)
    root = repo.write()
    history = read_line_history(root, ["a.py", "n.py"])
    assert history is not None
    assert _same_as_blame(root, history, ["a.py", "n.py"]) == []


@pytest.mark.usefixtures("no_answer_left")
def test_an_author_time_past_32_bits_is_left_to_blame(tmp_path: Path) -> None:
    repo = _Repo(tmp_path / "r")
    first = repo.commit({"a.py": _lines(1), "b.py": _lines(1)})
    repo.commit({"a.py": _lines(1, 2), "b.py": _lines(1)}, first)
    root = repo.write()
    raw = _git_out(root, "cat-file", "commit", "HEAD")
    late = raw.replace(b"%d +0000" % (1_700_000_000 + 60), b"5000000000 +0000")
    assert late != raw
    sha = _git_out(root, "hash-object", "-t", "commit", "-w", "--literally", "--stdin", given=late)
    _git_out(root, "update-ref", "HEAD", sha.decode().strip())
    history = read_line_history(root, ["a.py", "b.py"])
    assert history is not None
    assert history.blame("a.py") is None
    assert history.blame("b.py") == _blame(root, "b.py")


@pytest.mark.parametrize("shown_as", ["utf-8", "iso-8859-1"])
@pytest.mark.usefixtures("no_answer_left")
def test_author_names_in_any_encoding_read_as_blame_reads_them(
    tmp_path: Path, shown_as: str
) -> None:
    repo = _Repo(tmp_path / "r")
    first = repo.commit(
        {"a.py": _lines(1, 2)},
        author="Jürgen Groß <jürgen@example.com>".encode("iso-8859-1"),
        encoding=b"iso-8859-1",
    )
    second = repo.commit(
        {"a.py": _lines(1, 2, 3)}, first, author="Zoë Müller <zoë@example.com>".encode()
    )
    # Neither valid UTF-8 nor marked as anything else.
    repo.commit({"a.py": _lines(1, 2, 3, 4)}, second, author=b"Ren\xe9 <rene@example.com>")
    root = repo.write()
    _git_out(root, "config", "i18n.logOutputEncoding", shown_as)
    history = read_line_history(root, ["a.py"])
    assert history is not None
    assert _same_as_blame(root, history, ["a.py"]) == []


def _shallow(root: Path) -> None:
    head = _git_out(root, "rev-parse", "HEAD~1")
    (root / ".git" / "shallow").write_bytes(head)


def _partial(root: Path) -> None:
    _git_out(root, "config", "remote.origin.promisor", "true")


def _grafted(root: Path) -> None:
    info = root / ".git" / "info"
    info.mkdir(exist_ok=True)
    (info / "grafts").write_bytes(_git_out(root, "rev-parse", "HEAD"))


def _replaced(root: Path) -> None:
    _git_out(root, "replace", "HEAD~1", "HEAD~2")


def _ignores_by_setting(root: Path) -> None:
    (root / "ignored").write_bytes(_git_out(root, "rev-parse", "HEAD"))
    _git_out(root, "config", "blame.ignoreRevsFile", "ignored")


def _other_algorithm(root: Path) -> None:
    _git_out(root, "config", "diff.algorithm", "patience")


def _converts_by_default(root: Path) -> None:
    _git_out(root, "config", "diff.default.textconv", "cat")


def _shows_roots(root: Path) -> None:
    _git_out(root, "config", "blame.showRoot", "true")


@pytest.mark.parametrize(
    "change",
    [
        *(_shallow, _partial, _grafted, _replaced),
        *(_ignores_by_setting, _other_algorithm, _converts_by_default, _shows_roots),
    ],
)
def test_a_repository_blame_reads_differently_is_left_to_blame(
    shaped: tuple[Path, list[str]], change: Callable[[Path], None]
) -> None:
    root, files = shaped
    assert read_line_history(root, files) is not None
    change(root)
    assert read_line_history(root, files) is None


def test_other_objects_in_the_environment_are_left_to_blame(
    shaped: tuple[Path, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, files = shaped
    monkeypatch.setenv("GIT_OBJECT_DIRECTORY", str(root / ".git" / "objects"))
    assert read_line_history(root, files) is None


@pytest.mark.parametrize("linked", [False, True], ids=["main worktree", "linked worktree"])
def test_a_run_from_a_hook_leaves_the_repository_as_it_was(
    shaped: tuple[Path, list[str]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, linked: bool
) -> None:
    root, files = shaped
    tree = tmp_path / "linked" if linked else root
    if linked:
        _git_out(root, "worktree", "add", "-q", "--detach", str(tree))
    hook = root / ".git" / "hooks" / "post-commit"
    hook.parent.mkdir(exist_ok=True)
    hook.write_bytes(b"#!/bin/sh\nenv | grep ^GIT_ > hook-env\n")
    hook.chmod(0o755)
    _git_out(tree, "commit", "-q", "--allow-empty", "-m", "hooked")
    given = dict(line.split("=", 1) for line in (tree / "hook-env").read_text("utf-8").splitlines())
    assert "GIT_INDEX_FILE" in given or "GIT_DIR" in given
    before = _everything_in(root)
    monkeypatch.chdir(tree)  # where git runs the hook
    with monkeypatch.context() as hooked:
        for name, value in given.items():
            hooked.setenv(name, value)
        history = read_line_history(tree, files)
    assert _everything_in(root) == before
    if "GIT_DIR" in given:
        assert history is None
    else:
        assert history is not None
        assert _same_as_blame(tree, history, files) == ["added_by_the_merge.py"]


def test_lines_of_an_ignored_commit_are_left_to_blame(shaped: tuple[Path, list[str]]) -> None:
    root, files = shaped
    commits = _git_out(root, "rev-list", "HEAD").decode().split()
    owner = _blame(root, "brand_new.py").lines[1][0]
    _git_out(root, "tag", "-a", "-m", "t", "bulk", owner)
    ignore = root / ".git-blame-ignore-revs"
    # An annotated tag's own id stands for its commit; an unknown id is skipped.
    tag = _git_out(root, "rev-parse", "bulk").decode().strip()
    ignore.write_text(f"# formatting\n{tag}  # bulk\n{'0' * 39}1\n", encoding="utf-8")
    history = read_line_history(root, files, ignore_revs=ignore)
    assert history is not None
    assert history.ignored == {owner} <= set(commits)
    unanswered = set()
    for path in files:
        answer = history.blame(path)
        if answer is None:
            unanswered.add(path)
        else:
            assert answer == _blame(root, path, "--ignore-revs-file", str(ignore))
    assert "brand_new.py" in unanswered
    assert "deep/folder/same.py" not in unanswered


def test_a_file_read_through_a_converter_is_left_to_blame(shaped: tuple[Path, list[str]]) -> None:
    root, files = shaped
    (root / ".gitattributes").write_text("plain.py diff=shout\n", encoding="utf-8")
    _git_out(root, "config", "diff.shout.textconv", "cat")
    history = read_line_history(root, files)
    assert history is not None
    assert history.blame("plain.py") is None
    assert history.blame("crlf.py") == _blame(root, "crlf.py")


@pytest.mark.usefixtures("no_answer_left")
@pytest.mark.parametrize("attribute", ["-diff", "diff", "diff=own", ""])
def test_attributes_decide_a_rename_with_other_line_endings(tmp_path: Path, attribute: str) -> None:
    # Git compares a text file's lines without their CR, a binary one's with it.
    repo = _Repo(tmp_path / "r")
    first = repo.commit({"old.py": _lines(*range(30), end="\r\n"), "keep.py": _lines(1)})
    repo.commit({"new.py": _lines(*range(30)), "keep.py": _lines(1, 2)}, first)
    root = repo.write()
    (root / ".gitattributes").write_text(f"*.py {attribute}\n", encoding="utf-8")
    _git_out(root, "config", "diff.own.binary", "true")
    history = read_line_history(root, ["new.py", "keep.py"])
    assert history is not None
    assert _same_as_blame(root, history, ["new.py", "keep.py"]) == []


@pytest.mark.usefixtures("no_answer_left")
def test_links_and_submodules_are_no_earlier_version(tmp_path: Path) -> None:
    repo = _Repo(tmp_path / "r")
    first = repo.commit({"a.py": b"target.py", "gone.py": _lines(*range(4))}, links=("a.py",))
    repo.commit({"a.py": _lines(*range(5)), "b.py": _lines(*range(5, 9))}, first)
    link = b"commit refs/heads/main\ncommitter x <x@x> 1700009999 +0000\ndata 1\nm\n"
    repo._out.append(link + b"M 160000 %s sub\nD b.py\n\n" % (b"1" * 40))
    repo._out.append(link + b"D sub\nM 100644 inline sub/c.py\ndata 6\nc = 1\n\n\n")
    root = repo.write()
    history = read_line_history(root, ["a.py", "sub/c.py"])
    assert history is not None
    assert _same_as_blame(root, history, ["a.py", "sub/c.py"]) == []


def test_a_link_with_the_same_bytes_is_not_the_file(tmp_path: Path) -> None:
    repo = _Repo(tmp_path / "r")

    def tree(n: int) -> Tree:
        return {"a.py": b"../shared/a.py", "n.py": _lines(n)}

    first = repo.commit(tree(0))
    link = repo.commit(tree(0), first, links=("a.py",))
    file_again = repo.commit(tree(0), link)
    still_link = repo.commit(tree(1), link, links=("a.py",))
    repo.commit(tree(1), still_link, file_again)
    root = repo.write()
    history = read_line_history(root, ["a.py", "n.py"])
    assert history is not None
    assert _same_as_blame(root, history, ["a.py", "n.py"]) == ["a.py"]


def test_edits_not_committed_are_not_blamed(shaped: tuple[Path, list[str]]) -> None:
    # An index run blames HEAD, so both ways leave the working tree out.
    root, files = shaped
    (root / "plain.py").write_text("something = else\n", encoding="utf-8")
    (root / "staged.py").write_text("x = 1\n", encoding="utf-8")
    _git_out(root, "add", "staged.py")
    history = read_line_history(root, [*files, "staged.py"])
    assert history is not None
    assert history.blame("plain.py") == _blame(root, "plain.py")
    assert history.blame("staged.py") is None


def test_a_linked_worktree_reads_the_shared_objects(shaped: tuple[Path, list[str]]) -> None:
    root, files = shaped
    linked = root.parent / "linked"
    _git_out(root, "worktree", "add", "-q", "--detach", str(linked))
    history = read_line_history(linked, files)
    assert history is not None
    assert history.blame("plain.py") == _blame(root, "plain.py")


@pytest.mark.parametrize("broken", [b"", b"nonsense\0", b":100644 100644 a b M\0", b"\x01abc\0"])
def test_unexpected_log_output_answers_nothing(broken: bytes) -> None:
    reader = _changes._Reader()
    with pytest.raises(_git.GiveUpError):
        reader.feed(broken)
        reader.finish()


def test_a_git_failing_at_any_call_answers_nothing(
    shaped: tuple[Path, list[str]],
    scratch_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root, files = shaped
    calls = 0
    fail_at = 0
    run, start = _git.Git.run, _git.Git.open

    def counted() -> None:
        nonlocal calls
        calls += 1
        if calls == fail_at:
            raise (_git.GiveUpError, OSError, MemoryError)[calls % 3]("made to fail")

    def failing_run(self, *args, **kwargs):
        counted()
        return run(self, *args, **kwargs)

    def failing_open(self, *args, **kwargs):
        counted()
        return start(self, *args, **kwargs)

    monkeypatch.setattr(_git.Git, "run", failing_run)
    monkeypatch.setattr(_git.Git, "open", failing_open)
    assert read_line_history(root, files) is not None
    total = calls
    assert total > 10
    for fail_at in range(1, total + 1):
        calls = 0
        assert read_line_history(root, files) is None, fail_at
        assert list(scratch_home.iterdir()) == []


@pytest.mark.parametrize(
    ("module", "name", "value"),
    [
        (_read, "_BASE_SECONDS", -1),
        (_changes, "_MAX_KEPT", 5),
        (_scratch, "_MAX_HUNKS", 1),
        (_read, "_COMMITS_PER_FILE", 0),
        (_git, "_program", lambda: None),
        (_read, "_MIN_GIT", (99, 0)),
        (_read, "_MIN_FILES", 1000),
    ],
)
def test_a_limit_reached_answers_nothing(
    shaped: tuple[Path, list[str]],
    scratch_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    module: object,
    name: str,
    value: object,
) -> None:
    root, files = shaped
    monkeypatch.setattr(_read, "_SECONDS_PER_FILE", 0)
    monkeypatch.setattr(module, name, value)
    assert read_line_history(root, files) is None
    assert list(scratch_home.iterdir()) == []


def test_each_pass_looks_for_git_once(
    shaped: tuple[Path, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, files = shaped
    looked: list[int] = []
    find = _git._program
    monkeypatch.setattr(_git, "_program", lambda: looked.append(1) or find())
    for passes in (1, 2):
        assert read_line_history(root, files) is not None
        assert len(looked) == passes
    stopped = _git.StopSignal()
    stopped.stop()
    assert read_line_history(root, files, stop=stopped) is None
    assert len(looked) == 2


def test_no_room_for_a_scratch_answers_nothing(
    shaped: tuple[Path, list[str]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "missing"))
    assert read_line_history(*shaped) is None


def test_deleted_files_count_towards_the_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _Repo(tmp_path / "r")
    data = {f"data/{i}.txt": _lines(i) for i in range(100)}
    first = repo.commit({"a.py": _lines(1), **data})
    # Kept only beside an added code file: it may be renamed from any of them.
    second = repo.commit({"a.py": _lines(1)}, first)
    third = repo.commit({"a.py": _lines(1), **data}, second)
    repo.commit({"a.py": _lines(1), "b.py": _lines(2)}, third)
    root = repo.write()
    monkeypatch.setattr(_changes, "_MAX_KEPT", 150)
    assert read_line_history(root, ["a.py", "b.py"]) is not None
    monkeypatch.setattr(_changes, "_MAX_KEPT", 100)
    assert read_line_history(root, ["a.py", "b.py"]) is None


@pytest.mark.parametrize("limit", ["_MAX_STEPS", "_MAX_LINES"])
def test_a_file_of_too_many_edits_or_lines_is_left_to_blame(
    shaped: tuple[Path, list[str]], monkeypatch: pytest.MonkeyPatch, limit: str
) -> None:
    root, files = shaped
    monkeypatch.setattr(_read, "_check", lambda *_: None)
    monkeypatch.setattr(_result, limit, 8)
    history = read_line_history(root, files)
    assert history is not None
    left = _same_as_blame(root, history, files)
    assert "conflict.py" in left
    assert left != files


def test_deletions_of_the_commit_at_hand_count_towards_the_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_changes, "_MAX_KEPT", 10)
    reader = _changes._Reader()
    reader.feed(b"\x01" + b"\x02".join((b"1" * 40, b"", b"0", b"A", b"a@x")) + b"\0")
    row = b":100644 000000 %s %s D\0data.bin\0" % (b"2" * 40, b"0" * 40)
    with pytest.raises(_git.GiveUpError):
        reader.feed(row * 20)


def test_a_line_of_any_length_is_not_held_whole() -> None:
    header = b"@@ -1 +1 @@\n"
    out = b"short\n-" + b"x" * (5 << 20) + b"\n" + header + b"+y"
    pieces = list(_git.chunks(SimpleNamespace(stdout=io.BytesIO(out)), b"\n", keep=100))
    assert max(map(len, pieces)) <= (1 << 20) + 100
    lines = b"".join(pieces).split(b"\n")
    assert [line[:100] for line in lines] == [b"short", b"-" + b"x" * 99, header.strip(), b"+y"]


def test_the_nearest_maker_of_a_version_is_found_in_each_run() -> None:
    draw = random.Random(1)
    for _ in range(200):
        size = draw.randint(1, 30)
        parents = [
            tuple(
                sorted(draw.sample(range(i + 1, size), min(size - i - 1, draw.choice((1, 1, 2)))))
            )
            for i in range(size)
        ]
        makers = draw.sample(range(size), draw.randint(1, size))
        stretches = _trace._Stretches(parents)
        for commit in range(size):
            at, expected = commit, None
            while expected is None:
                expected = at if at in makers else None
                if at == stretches._end[stretches._place[commit][0]]:
                    break
                (at,) = parents[at]
            assert stretches.first_of((b"p", b"b"), makers, commit) == (
                expected,
                stretches._end[stretches._place[commit][0]],
            )


@pytest.mark.skipif(os.name != "nt", reason="only Windows starts git through a launcher")
def test_a_deadline_ends_the_git_that_does_the_work(tmp_path: Path) -> None:
    if _git._program() is None:
        pytest.skip("this git was installed without the program itself")
    _git_out(tmp_path, "init", "-q")
    started = time.monotonic()
    git = _git.Git(tmp_path, started + 1)
    with pytest.raises(_git.GiveUpError), git.open("cat-file", "--batch-check", talks=True) as ask:
        assert ask.stdout.read() == b""  # waits for a question that never comes
    assert time.monotonic() - started < 20


def test_a_killed_git_is_no_answer(tmp_path: Path) -> None:
    # On Windows it exits with 1, which means "not set" to a question about settings.
    _git_out(tmp_path, "init", "-q")
    git = _git.Git(tmp_path, time.monotonic() + 60)
    git.stop.stop()
    with pytest.raises(_git.GiveUpError):
        git.run("config", "--get", "no.such", ok=(0, 1))


def test_a_cancelled_index_stops_the_pass_and_its_git(
    shaped: tuple[Path, list[str]], scratch_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _files = shaped
    waiting = threading.Event()
    ended = threading.Event()

    def stuck(self, *_args, **_kwargs):
        with self._git.open("cat-file", "--batch-check", talks=True) as ask:
            waiting.set()
            try:
                ask.stdout.read()  # an answer that never comes
            finally:
                ended.set()

    monkeypatch.setattr(_scratch.Scratch, "hunks", stuck)

    async def cancelled() -> None:
        task = asyncio.create_task(GitIndexer(root).index_repo("r"))
        assert await asyncio.to_thread(waiting.wait, 60)
        assert not ended.is_set()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    started = time.monotonic()
    asyncio.run(cancelled())  # also waits for the worker threads
    assert ended.is_set()
    assert time.monotonic() - started < 25  # the pass alone may take 30 s
    assert list(scratch_home.iterdir()) == []


def test_an_update_cancelled_during_the_pass_closes_the_repository(
    shaped: tuple[Path, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, files = shaped
    closed: list[bool] = []

    async def cancelled() -> None:
        indexer = GitIndexer(root)
        repo = indexer._get_repo()
        close = repo.close
        monkeypatch.setattr(repo, "close", lambda: closed.append(True) or close())
        monkeypatch.setattr(indexer, "_get_repo", lambda: repo)
        waiting = asyncio.Event()

        async def stuck(*_args) -> None:
            waiting.set()
            await asyncio.sleep(60)

        monkeypatch.setattr(indexer, "_changed_line_history", stuck)
        task = asyncio.create_task(indexer.index_changed_files(files, set(files)))
        await asyncio.wait_for(waiting.wait(), 60)
        assert not closed
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(cancelled())
    assert closed == [True]


def test_an_interrupted_pass_removes_its_scratch(
    shaped: tuple[Path, list[str]], scratch_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def interrupted(*_args, **_kwargs):
        assert len(list(scratch_home.iterdir())) == 1
        raise KeyboardInterrupt

    monkeypatch.setattr(_scratch.Scratch, "hunks", interrupted)
    with pytest.raises(KeyboardInterrupt):
        read_line_history(*shaped)
    assert list(scratch_home.iterdir()) == []


def test_a_folder_with_read_only_files_is_removed(tmp_path: Path) -> None:
    inner = tmp_path / "scratch" / "objects"
    inner.mkdir(parents=True)
    for name in ("a", "b"):
        (inner / name).write_bytes(b"x")
        (inner / name).chmod(0o444)
    remove_tree(tmp_path / "scratch")
    assert list(tmp_path.iterdir()) == []
    remove_tree(tmp_path / "scratch")  # already gone


def test_two_passes_at_once_do_not_share_a_scratch(shaped: tuple[Path, list[str]]) -> None:
    root, files = shaped
    with ThreadPoolExecutor(2) as pool:
        both = list(pool.map(lambda _: read_line_history(root, files), range(2)))
    for history in both:
        assert history is not None
        assert _same_as_blame(root, history, files) == ["added_by_the_merge.py"]


def test_a_pass_that_disagrees_with_blame_is_dropped(
    shaped: tuple[Path, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    hunks = _scratch.Scratch.hunks

    def shifted(self, pairs, **kwargs):
        return [[(a + 1, n, after) for a, n, after in h] for h in hunks(self, pairs, **kwargs)]

    monkeypatch.setattr(_scratch.Scratch, "hunks", shifted)
    assert read_line_history(*shaped) is None


def _index(root: Path, changed: list[str] | None = None) -> dict[str, dict]:
    indexer = GitIndexer(root)
    if changed is None:
        rows = asyncio.run(indexer.index_repo("r"))[1]
    else:
        rows = asyncio.run(indexer.index_changed_files(changed, set(changed)))
    for row in rows:
        for key in ("blame_index", "history_blame_index"):
            if key in row:
                row[key].resolve = None
    return {row["file_path"]: row for row in rows}


def test_an_update_of_a_few_files_writes_what_an_index_writes(
    shaped: tuple[Path, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _files = shaped
    changed = ["plain.py", "conflict.py", "deep/moved_to.py"]
    monkeypatch.setattr(_read, "_MIN_FILES", len(changed) + 1)
    answered: set[str] = set()
    blame = LineHistory.blame

    def recorded(self, path):
        index = blame(self, path)
        if index is not None:
            answered.add(path)
        return index

    monkeypatch.setattr(LineHistory, "blame", recorded)
    full = _index(root)
    assert answered.issuperset(changed)
    answered.clear()
    small = _index(root, changed)
    assert answered == set()  # too few files for the pass
    monkeypatch.setattr(_read, "_MIN_FILES", 1)
    large = _index(root, changed)
    assert answered.issuperset(changed)
    compared = ("blame_index", "history_blame_index", "primary_owner_name")
    compared += ("primary_owner_email", "primary_owner_line_pct")
    for path in changed:
        assert full[path]["history_blame_index"].lines
        assert small[path] == large[path]
        for key in compared:
            assert small[path].get(key) == full[path].get(key), (path, key)


def test_a_failure_while_answering_leaves_the_file_to_blame(
    shaped: tuple[Path, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _files = shaped
    expected = _index(root)
    owners = LineHistory._owners

    def failing(self, path):
        if path == b"plain.py":
            raise MemoryError
        return owners(self, path)

    monkeypatch.setattr(LineHistory, "_owners", failing)
    assert _index(root) == expected


@pytest.mark.parametrize("update", [False, True])
def test_index_rows_are_the_same_with_and_without_the_pass(
    shaped: tuple[Path, list[str]], monkeypatch: pytest.MonkeyPatch, update: bool
) -> None:
    root, files = shaped
    changed = files if update else None
    # One file the pass leaves to blame.
    ignored = _blame(root, "brand_new.py").lines[1][0]
    (root / ".git-blame-ignore-revs").write_text(f"{ignored}\n", encoding="utf-8")
    blamed: list[str] = []
    run_blame = function_blame._run_blame

    def recorded(repo, file_path, ignore_revs_args):
        blamed.append(file_path)
        return run_blame(repo, file_path, ignore_revs_args)

    monkeypatch.setattr(function_blame, "_run_blame", recorded)
    with_pass = _index(root, changed)
    assert "plain.py" not in blamed
    assert "brand_new.py" in blamed
    monkeypatch.setattr(_read, "_MIN_FILES", 1000)
    blamed.clear()
    without = _index(root, changed)
    assert "plain.py" in blamed
    assert with_pass == without
    assert with_pass["plain.py"]["primary_owner_line_pct"] is not None
