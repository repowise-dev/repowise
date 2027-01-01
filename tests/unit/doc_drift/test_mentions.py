"""The word search answers what ``git grep`` answers, over every kind of file."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from repowise.core.analysis.doc_drift import mentions
from repowise.core.analysis.doc_drift.mentions import commit_mentions, tree_mentions

_OWN = ".repowise"
_NAMES = ["load_items", "loadItems", "tail_name", "Widget", "nowhere_at_all"]


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        check=True,
        capture_output=True,
        encoding="utf-8",
    ).stdout.strip()


def _write(root: Path, files: dict[str, bytes | None]) -> None:
    for rel, data in files.items():
        path = root / rel
        if data is None:
            path.unlink()
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


def _commit(root: Path, files: dict[str, bytes | None]) -> str:
    _write(root, files)
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "step")
    return _git(root, "rev-parse", "HEAD")


def _grepped(root: Path, name: str, *where: str) -> set[str]:
    """The files ``git grep`` finds *name* in as a word."""
    pattern = f"(^|[^A-Za-z0-9_]){name}([^A-Za-z0-9_]|$)"
    ran = subprocess.run(
        ["git", "grep", "-l", "-z", "-I", "-E", "-e", pattern, *where],
        cwd=root,
        capture_output=True,
        env={**os.environ, "LC_ALL": "C"},
    )
    assert ran.returncode in (0, 1), ran.stderr
    return {path for path in os.fsdecode(ran.stdout).split("\0") if path}


#: One file per way a name can touch what is around it, or a file be left out.
_FILES: dict[str, bytes | None] = {
    "bounds/dot.py": b"x.load_items.y\n",
    "bounds/slash.py": b"a/load_items/b\n",
    "bounds/dash.py": b"--load_items-now\n",
    "bounds/dollar.py": b"$load_items$\n",
    "bounds/start.py": b"load_items",
    "bounds/crlf.py": b"load_items\r\nend\r\n",
    "bounds/feed.py": b"\x0cload_items\n",
    "bounds/prefix.py": b"reload_items\n",
    "bounds/suffix.py": b"load_items2\n",
    "bounds/digit.py": b"1load_items\n",
    "bounds/joined.py": b"load_items_all\n",
    "bounds/case.py": b"Load_Items LOAD_ITEMS loaditems\n",
    "bounds/accent.py": "é load_items é\n".encode(),
    "bounds/touching.py": "éload_items\n".encode(),
    "bounds/cafe.py": "caféload_items\n".encode(),
    "bounds/japanese.py": "項目load_itemsを読む\n".encode(),
    "bounds/latin.py": b"caf\xe9load_items\xe9\n",
    "kinds/zero.py": b"\0 load_items\n",
    "kinds/late_nul.py": b"load_items\n" + b"x" * 9000 + b"\0",
    "kinds/utf16.py": "load_items\n".encode("utf-16"),
    "kinds/latin.py": b"\xe9t\xe9 load_items\n",
    "kinds/empty.py": b"",
    "kinds/long.py": b"x " * 700_000 + b"tail_name\n",
    "attr/hidden.gen.py": b"load_items\n",
    "attr/shown.bin.py": b"\0 load_items\n",
    "attr/driver.drv.py": b"load_items\n",
    "attr/named.go.py": b"load_items\n",
    "naïve dir/ü.py": b"loadItems Widget\n",
    ".gitattributes": b"*.gen.py -diff\n*.bin.py diff\n*.drv.py diff=drv\n*.go.py diff=golang\n",
}


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "r"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "core.autocrlf", "false")
    _git(root, "config", "diff.drv.binary", "true")
    return root


@pytest.fixture
def held_first(monkeypatch: pytest.MonkeyPatch) -> None:
    """Search the files at hand however few names there are."""
    monkeypatch.setattr(mentions, "_MIN_HELD_NAMES", 1)


def _anything(_path: str) -> bool:
    return True


def test_the_working_tree_reads_as_git_grep_reads_it(
    repo: Path, held_first: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _commit(repo, _FILES)
    _write(repo, {".gitignore": b"*.log\n", "new.py": b"Widget\n", "out.log": b"nowhere_at_all\n"})
    for path in _FILES:
        for name in _NAMES:
            grepped = path in _grepped(repo, name, "--untracked", "--", ".")
            found = tree_mentions(repo, [name], lambda p, path=path: p == path, {}, _OWN)
            assert (found == {name}) == grepped, (path, name)
    expected = {n for n in _NAMES if _grepped(repo, n, "--untracked", "--", ".")}
    assert "nowhere_at_all" not in expected
    assert tree_mentions(repo, _NAMES, _anything, {}, _OWN) == expected
    held = {path: data for path, data in _FILES.items() if data is not None}
    for path, data in held.items():
        for name in _NAMES:
            in_file = path in _grepped(repo, name, "--untracked", "--", ".")
            found = mentions._held_mentions(
                repo, [name], [path], {path: data}, mentions._Clock.start()
            )
            assert (found == {name}) == in_file, (path, name)
    monkeypatch.setattr(mentions, "_SLICE_BYTES", 3)
    assert tree_mentions(repo, _NAMES, _anything, held, _OWN) == expected


@pytest.mark.parametrize("locale", ["C", "C.UTF-8", "en_US.UTF-8"])
def test_a_letter_outside_ascii_ends_a_name_in_every_locale(
    repo: Path, held_first: None, monkeypatch: pytest.MonkeyPatch, locale: str
) -> None:
    monkeypatch.setenv("LC_ALL", locale)
    paths = ["bounds/cafe.py", "bounds/japanese.py", "bounds/latin.py"]
    sha = _commit(repo, {path: _FILES[path] for path in paths})
    clock = mentions._Clock.start()
    for path in paths:
        held = {path: _FILES[path]}
        assert mentions._held_mentions(repo, ["load_items"], [path], held, clock) == {"load_items"}
        by_git = tree_mentions(repo, ["load_items"], lambda p, path=path: p == path, {}, _OWN)
        assert by_git == {"load_items"}, path
    assert commit_mentions(repo, [sha], ["load_items"], _anything) == {
        (sha, "load_items"): set(paths)
    }


def test_other_repositories_and_ignored_files_are_not_the_tree(
    repo: Path, tmp_path: Path, held_first: None
) -> None:
    inner = tmp_path / "inner"
    inner.mkdir()
    _git(inner, "init", "-q")
    _commit(inner, {"a.py": b"load_items\n"})
    _git(repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(inner), "sub")
    _write(repo, {"forced.log": b"Widget\n", ".gitignore": b"*.log\n"})
    _git(repo, "add", "-f", "forced.log")
    sha = _commit(repo, {"b.py": b"tail_name\n"})
    expected = {n for n in _NAMES if _grepped(repo, n, "--untracked", "--", ".")}
    assert tree_mentions(repo, _NAMES, _anything, {}, _OWN) == expected == {"tail_name"}
    held = {"forced.log": b"Widget\n", "sub/a.py": b"load_items\n"}
    assert tree_mentions(repo, _NAMES, _anything, held, _OWN) == {"tail_name"}
    # Nor with the setting that lets git look into submodules.
    _git(repo, "config", "submodule.recurse", "true")
    assert tree_mentions(repo, _NAMES, _anything, {}, _OWN) == {"tail_name"}
    # The commit has the forced file, though not what the submodule holds.
    assert commit_mentions(repo, [sha], _NAMES, _anything) == {
        (sha, "tail_name"): {"b.py"},
        (sha, "Widget"): {"forced.log"},
    }


@pytest.fixture(params=["each commit", "shared files"])
def fewest_shared(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Both ways of reading old commits, however few there are."""
    monkeypatch.setattr(mentions, "_MIN_SHARED_COMMITS", 2 if "shared" in request.param else 99)


def test_old_commits_read_as_git_grep_reads_them(repo: Path, fewest_shared: None) -> None:
    shas = [_commit(repo, _FILES)]
    shas.append(_commit(repo, {"bounds/dot.py": None, "kinds/empty.py": b"Widget\n"}))
    shas.append(_commit(repo, {"moved/dot.py": _FILES["bounds/dot.py"], "kinds/empty.py": b""}))
    _git(repo, "checkout", "-q", "-b", "side", shas[0])
    shas.append(_commit(repo, {"attr/shown.bin.py": b"nothing\n", "side.py": b"Widget\n"}))
    expected = {
        (sha, name): {path.partition(":")[2] for path in found}
        for sha in shas
        for name in _NAMES
        if (found := _grepped(repo, name, sha))
    }
    assert commit_mentions(repo, shas, _NAMES, _anything) == expected
    assert commit_mentions(repo, shas[2:3], ["Widget"], lambda p: p.startswith("kinds/")) == {}
    assert commit_mentions(repo, [], _NAMES, _anything) == {}


def test_a_file_many_commits_share_is_read_once(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mentions, "_MIN_SHARED_COMMITS", 2)
    shas = [_commit(repo, {"a.py": b"Widget\n", "b.py": b"%d\n" % at}) for at in range(3)]
    asked: list[tuple[str, ...]] = []
    grep = mentions._grep

    def recorded(root: Path, names: list[str], *where: str, **options):
        asked.append(where)
        return grep(root, names, *where, **options)

    monkeypatch.setattr(mentions, "_grep", recorded)
    objects = _git(repo, "count-objects", "-v")
    found = commit_mentions(repo, shas, _NAMES, _anything)
    assert found == {(sha, "Widget"): {"a.py"} for sha in shas}
    assert len(asked) == 2  # one commit, then everything new in the others
    assert _git(repo, "count-objects", "-v") == objects  # nothing written to the repository


def test_nothing_is_written_to_a_repository_the_environment_names(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Git sets these for the hooks it runs.
    monkeypatch.setattr(mentions, "_MIN_SHARED_COMMITS", 2)
    shas = [_commit(repo, {"a.py": b"Widget\n%d\n" % at}) for at in range(3)]
    before = _git(repo, "count-objects", "-v")
    config = (repo / ".git" / "config").read_bytes()
    with monkeypatch.context() as hook:
        hook.setenv("GIT_DIR", str(repo / ".git"))
        hook.setenv("GIT_WORK_TREE", str(repo))
        hook.setenv("GIT_INDEX_FILE", str(repo / ".git" / "index"))
        found = commit_mentions(repo, shas, ["Widget"], _anything)
    assert found == {(sha, "Widget"): {"a.py"} for sha in shas}
    assert _git(repo, "count-objects", "-v") == before
    assert (repo / ".git" / "config").read_bytes() == config


@pytest.mark.parametrize("name", ["_borrow_objects", "_listed_mentions", "_trees"])
@pytest.mark.parametrize("error", [None, OSError("no space left")])
def test_without_the_scratch_repository_git_reads_each_commit(
    repo: Path, monkeypatch: pytest.MonkeyPatch, name: str, error: OSError | None
) -> None:
    monkeypatch.setattr(mentions, "_MIN_SHARED_COMMITS", 2)
    shas = [_commit(repo, {"a.py": b"Widget\n%d\n" % at}) for at in range(3)]

    def failing(*_args, **_kwargs):
        if error is not None:
            raise error

    monkeypatch.setattr(mentions, name, failing)
    found = commit_mentions(repo, shas, ["Widget"], _anything)
    assert found == {(sha, "Widget"): {"a.py"} for sha in shas}


def test_all_the_ways_together_wait_no_longer_than_one_grep(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mentions, "_MIN_SHARED_COMMITS", 2)
    shas = [_commit(repo, {"a.py": b"Widget\n%d\n" % at}) for at in range(3)]
    clock = [0.0]
    monkeypatch.setattr(mentions, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    allowed: list[float] = []
    run = mentions.git_run

    def slow(root: Path, *args: str, **options):
        if args[0] != slow_command:
            return run(root, *args, **options)
        allowed.append(options["timeout"])
        clock[0] += options["timeout"]
        return None

    monkeypatch.setattr(mentions, "git_run", slow)
    slow_command = "grep"
    assert commit_mentions(repo, shas, ["Widget"], _anything) is None
    assert allowed == [60]
    slow_command, clock[0] = "diff-tree", 0.0
    found = commit_mentions(repo, shas, ["Widget"], _anything)  # git's own grep, in the 50 s left
    assert found == {(sha, "Widget"): {"a.py"} for sha in shas}
    assert allowed == [60, 10]


def test_attributes_come_from_the_files_on_disk_only(repo: Path) -> None:
    shas = [_commit(repo, _FILES)]
    shas += [_commit(repo, {"attr/hidden.gen.py": b"load_items %d\n" % at}) for at in range(9)]
    (repo / ".gitattributes").unlink()
    expected = {
        (sha, "load_items"): {path.partition(":")[2] for path in _grepped(repo, "load_items", sha)}
        for sha in shas
    }
    assert commit_mentions(repo, shas, ["load_items"], _anything) == expected
    assert "attr/hidden.gen.py" in expected[shas[0], "load_items"]


@pytest.mark.parametrize(
    "setting", ["diff.other.binary=auto", "diff.default.binary=true", "diff.unset.binary=false"]
)
def test_a_driver_setting_that_is_no_plain_yes_or_no_is_left_to_git(
    repo: Path, held_first: None, fewest_shared: None, setting: str
) -> None:
    _git(repo, "config", *setting.split("="))
    shas = [_commit(repo, {**_FILES, "a.py": b"%d\n" % at}) for at in range(3)]
    held = {path: data for path, data in _FILES.items() if data is not None}
    expected = {n for n in _NAMES if _grepped(repo, n, "--untracked", "--", ".")}
    assert tree_mentions(repo, _NAMES, _anything, held, _OWN) == expected
    assert commit_mentions(repo, shas, _NAMES, _anything) == {
        (sha, name): {path.partition(":")[2] for path in found}
        for sha in shas
        for name in _NAMES
        if (found := _grepped(repo, name, sha))
    }


def test_a_subdirectory_is_searched_by_its_own_paths(repo: Path, fewest_shared: None) -> None:
    shas = [_commit(repo, _FILES), _commit(repo, {"kinds/empty.py": b"Widget\n"})]
    below = repo / "kinds"
    assert tree_mentions(below, _NAMES, _anything, {}, _OWN) == {
        "load_items",
        "tail_name",
        "Widget",
    }
    found = commit_mentions(below, shas, ["Widget"], _anything)
    assert found == {(shas[1], "Widget"): {"empty.py"}}


def test_settings_for_how_grep_prints_change_nothing(repo: Path, fewest_shared: None) -> None:
    shas = [_commit(repo, _FILES), _commit(repo, {"kinds/empty.py": b"Widget\n"})]
    below = repo / "kinds"
    expected = commit_mentions(below, shas, _NAMES, _anything)
    settings = ("grep.fullName", "grep.lineNumber", "grep.column")
    for setting in settings:
        _git(repo, "config", setting, "true")
    _git(repo, "config", "color.ui", "always")
    assert commit_mentions(below, shas, _NAMES, _anything) == expected
    assert tree_mentions(repo, ["nowhere_at_all", "Widget"], _anything, {}, _OWN) == {"Widget"}


def test_a_link_is_not_searched(repo: Path, tmp_path: Path, held_first: None) -> None:
    (tmp_path / "outside.py").write_bytes(b"load_items\n")
    try:
        (repo / "link.py").symlink_to(tmp_path / "outside.py")
    except OSError:
        pytest.skip("no links here")
    assert tree_mentions(repo, _NAMES, _anything, {}, _OWN) == set()
    assert tree_mentions(repo, _NAMES, _anything, {"link.py": b"load_items\n"}, _OWN) == set()


def test_a_link_at_an_old_commit_is_not_searched(repo: Path, fewest_shared: None) -> None:
    old = _commit(repo, {"target": b"load_items"})
    blob = _git(repo, "rev-parse", "HEAD:target").strip()
    _git(repo, "update-index", "--add", "--cacheinfo", f"120000,{blob},link.py")
    _git(repo, "commit", "-q", "-m", "link")
    linked = _git(repo, "rev-parse", "HEAD").strip()
    assert _git(repo, "ls-tree", "HEAD", "link.py").startswith("120000")
    found = commit_mentions(repo, [old, linked], ["load_items"], _anything)
    assert found == {(sha, "load_items"): {"target"} for sha in (old, linked)}


def test_text_read_out_of_a_document_is_not_the_file(repo: Path, held_first: None) -> None:
    _commit(repo, {"spec.docx": b"PK\0\0"})
    held = {"spec.docx": b"load_items, as the document says\n"}
    assert tree_mentions(repo, _NAMES, _anything, held, _OWN) == set()


def test_git_is_asked_only_for_the_names_left(
    repo: Path, held_first: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _commit(repo, {"a.py": b"load_items\n", "b.txt": b"Widget\n", ".repowise/c.py": b"tail_name\n"})
    asked: list[list[str]] = []
    grep = mentions._grep
    monkeypatch.setattr(
        mentions,
        "_grep",
        lambda root, names, *a, **k: asked.append(names) or grep(root, names, *a, **k),
    )
    found = tree_mentions(repo, _NAMES, _anything, {"a.py": b"load_items\n"}, _OWN)
    assert found == {"load_items", "Widget"}
    assert asked == [sorted(set(_NAMES) - {"load_items"})]


def test_a_partial_clone_fetches_nothing(repo: Path, tmp_path: Path, fewest_shared: None) -> None:
    old = [_commit(repo, {"a.py": body}) for body in (b"load_items\n", b"loadItems\n")]
    _commit(repo, {"a.py": b"Widget\n"})
    _git(repo, "config", "uploadpack.allowFilter", "true")
    _git(tmp_path, "clone", "-q", "--filter=blob:none", repo.as_uri(), "partial")
    clone = tmp_path / "partial"
    count = ("rev-list", "--objects", "--all", "--missing=print")
    before = _git(clone, *count)
    assert "?" in before
    assert tree_mentions(clone, _NAMES, _anything, {}, _OWN) == {"Widget"}
    # By its version, git leaves out what is not here or fails; neither names a file.
    assert not commit_mentions(clone, old, _NAMES, _anything)
    assert _git(clone, *count) == before


def test_a_failing_git_is_not_an_absent_name(tmp_path: Path) -> None:
    assert tree_mentions(tmp_path / "no-repo", _NAMES, _anything, {}, _OWN) is None
    assert commit_mentions(tmp_path, ["0" * 40], _NAMES, _anything) is None
