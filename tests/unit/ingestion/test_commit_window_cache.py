"""The commit-window cache answers exactly what a fresh walk answers.

``git log --numstat`` over the window costs seconds per update on a repository
with wide commits, whatever the number of new commits. The cache keeps the
last walk's records and asks git only for the commits since. These pin that
the cached answer is the fresh one, in every shape of history the cache has
to survive.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from git.exc import GitCommandError

from repowise.core.ingestion.git_commit_index import (
    _WINDOW_CACHE_NAME,
    cached_records,
    load_commit_index,
)


def _init(tmp_path: Path):
    import git as gitpython

    repo = gitpython.Repo.init(tmp_path)
    with repo.config_writer() as cw:
        cw.set_value("user", "name", "Alice")
        cw.set_value("user", "email", "alice@example.com")
    return repo


def _commit(repo, path: str, text: str, message: str, ts: int) -> str:
    root = Path(repo.working_dir)
    (root / path).parent.mkdir(parents=True, exist_ok=True)
    (root / path).write_text(text, encoding="utf-8")
    repo.index.add([path])
    stamp = f"{ts} +0000"
    return repo.index.commit(message, author_date=stamp, commit_date=stamp).hexsha


def _flat(index) -> dict[str, list[tuple]]:
    return {
        path: [(r.sha, r.ts, r.added, r.deleted, r.subject, r.author_name) for r in recs]
        for path, recs in index.items()
    }


def _walk(repo, files: set[str], cache_dir: Path | None, depth: int = 500):
    return _flat(load_commit_index(repo, depth, files, cache_dir=cache_dir))


def test_cache_appends_only_the_new_commits_and_matches_a_fresh_walk(tmp_path: Path) -> None:
    repo = _init(tmp_path)
    cache_dir = tmp_path / ".repowise"
    cache_dir.mkdir()
    files = {"a.py", "b.py"}
    base = 1_700_000_000
    _commit(repo, "a.py", "x = 1\n", "c0", base)
    _commit(repo, "b.py", "y = 1\n", "c1", base + 10)

    first = _walk(repo, files, cache_dir)
    assert first == _walk(repo, files, None)
    cached = json.loads((cache_dir / _WINDOW_CACHE_NAME).read_text(encoding="utf-8"))
    assert cached["head"] == repo.head.commit.hexsha
    assert len(cached["records"]) == 2

    _commit(repo, "a.py", "x = 2\n", "c2", base + 20)
    _commit(repo, "b.py", "y = 2\n", "c3", base + 30)

    assert _walk(repo, files, cache_dir) == _walk(repo, files, None)
    cached = json.loads((cache_dir / _WINDOW_CACHE_NAME).read_text(encoding="utf-8"))
    assert cached["head"] == repo.head.commit.hexsha
    assert len(cached["records"]) == 4


def test_cache_is_cut_to_the_depth_like_the_walk(tmp_path: Path) -> None:
    repo = _init(tmp_path)
    cache_dir = tmp_path / ".repowise"
    cache_dir.mkdir()
    base = 1_700_000_000
    for i in range(3):
        _commit(repo, "a.py", f"x = {i}\n", f"c{i}", base + i * 10)
    _walk(repo, {"a.py"}, cache_dir, depth=3)
    for i in range(3, 6):
        _commit(repo, "a.py", f"x = {i}\n", f"c{i}", base + i * 10)

    assert _walk(repo, {"a.py"}, cache_dir, depth=3) == _walk(repo, {"a.py"}, None, depth=3)
    cached = json.loads((cache_dir / _WINDOW_CACHE_NAME).read_text(encoding="utf-8"))
    assert len(cached["records"]) == 3


def test_a_merged_branch_with_older_commits_lands_where_the_walk_puts_it(tmp_path: Path) -> None:
    """New commits are not always newer: a merged branch carries its own dates."""
    repo = _init(tmp_path)
    cache_dir = tmp_path / ".repowise"
    cache_dir.mkdir()
    files = {"a.py", "b.py"}
    base = 1_700_000_000
    _commit(repo, "a.py", "x = 1\n", "c0", base)
    main_head = repo.head.commit.hexsha
    _walk(repo, files, cache_dir)

    repo.git.checkout("-b", "side")
    _commit(repo, "b.py", "y = 1\n", "side older", base + 5)
    repo.git.checkout(repo.head.reference.name and "master" if "master" in repo.heads else "main")
    _commit(repo, "a.py", "x = 2\n", "main newer", base + 50)
    repo.git.merge("side", "--no-ff", "-m", "merge side")
    assert repo.head.commit.hexsha != main_head

    assert _walk(repo, files, cache_dir) == _walk(repo, files, None)


def test_a_rewritten_history_falls_back_to_the_full_walk(tmp_path: Path) -> None:
    repo = _init(tmp_path)
    cache_dir = tmp_path / ".repowise"
    cache_dir.mkdir()
    base = 1_700_000_000
    _commit(repo, "a.py", "x = 1\n", "c0", base)
    _commit(repo, "a.py", "x = 2\n", "c1", base + 10)
    _walk(repo, {"a.py"}, cache_dir)

    repo.git.reset("--hard", "HEAD~1")
    _commit(repo, "a.py", "x = 3\n", "c1 rewritten", base + 20)

    assert _walk(repo, {"a.py"}, cache_dir) == _walk(repo, {"a.py"}, None)


def test_a_cache_of_another_depth_or_version_is_ignored(tmp_path: Path) -> None:
    repo = _init(tmp_path)
    cache_dir = tmp_path / ".repowise"
    cache_dir.mkdir()
    base = 1_700_000_000
    _commit(repo, "a.py", "x = 1\n", "c0", base)
    _walk(repo, {"a.py"}, cache_dir, depth=5)

    stale = json.loads((cache_dir / _WINDOW_CACHE_NAME).read_text(encoding="utf-8"))
    stale["records"] = ["garbage"]
    (cache_dir / _WINDOW_CACHE_NAME).write_text(json.dumps(stale), encoding="utf-8")
    # Same depth, same head: the cache is trusted, so garbage yields nothing.
    assert _walk(repo, {"a.py"}, cache_dir, depth=5) == {}
    # Another depth: the cache is ignored and the walk answers.
    assert _walk(repo, {"a.py"}, cache_dir, depth=7) == _walk(repo, {"a.py"}, None, depth=7)
    stale["version"] = 0
    stale["depth"] = 7
    (cache_dir / _WINDOW_CACHE_NAME).write_text(json.dumps(stale), encoding="utf-8")
    assert _walk(repo, {"a.py"}, cache_dir, depth=7) == _walk(repo, {"a.py"}, None, depth=7)


def test_no_cache_dir_writes_nothing(tmp_path: Path) -> None:
    repo = _init(tmp_path)
    _commit(repo, "a.py", "x = 1\n", "c0", 1_700_000_000)
    _walk(repo, {"a.py"}, None)
    assert not list(tmp_path.glob("**/" + _WINDOW_CACHE_NAME))


def _numstat_walks(monkeypatch) -> list[tuple[str, ...]]:
    """Every ``git log --numstat`` the commit index asks for, by its revision args."""
    from repowise.core.ingestion import git_commit_index

    walks: list[tuple[str, ...]] = []
    real = git_commit_index._log_records
    monkeypatch.setattr(
        git_commit_index,
        "_log_records",
        lambda repo, *revs: walks.append(revs) or real(repo, *revs),
    )
    return walks


def test_skewed_dates_still_reuse_the_cache(tmp_path: Path, monkeypatch) -> None:
    """A child dated before its parent leaves git's walk out of time order;
    the cache must still serve, diffing only the new commit."""
    repo = _init(tmp_path)
    cache_dir = tmp_path / ".repowise"
    cache_dir.mkdir()
    base = 1_700_000_000
    for i, ts in enumerate((100, 300, 200, 400)):
        _commit(repo, "a.py", f"x = {i}\n", f"c{i}", base + ts)
    _walk(repo, {"a.py"}, cache_dir)
    new = _commit(repo, "a.py", "x = 9\n", "c4", base + 150)

    walks = _numstat_walks(monkeypatch)
    warm = _walk(repo, {"a.py"}, cache_dir)
    assert walks == [("--no-walk=unsorted", new)]
    assert warm == _walk(repo, {"a.py"}, None)


def test_a_force_push_diffs_only_the_rewritten_commits(tmp_path: Path, monkeypatch) -> None:
    repo = _init(tmp_path)
    cache_dir = tmp_path / ".repowise"
    cache_dir.mkdir()
    base = 1_700_000_000
    for i in range(4):
        _commit(repo, "a.py", f"x = {i}\n", f"c{i}", base + i * 10)
    _walk(repo, {"a.py", "b.py"}, cache_dir)

    repo.git.reset("--hard", "HEAD~2")
    rewritten = _commit(repo, "b.py", "y = 1\n", "c2 rewritten", base + 25)

    walks = _numstat_walks(monkeypatch)
    files = {"a.py", "b.py"}
    warm = _walk(repo, files, cache_dir)
    assert walks == [("--no-walk=unsorted", rewritten)]
    assert warm == _walk(repo, files, None)


def test_a_branch_switch_matches_a_fresh_walk(tmp_path: Path) -> None:
    repo = _init(tmp_path)
    cache_dir = tmp_path / ".repowise"
    cache_dir.mkdir()
    base = 1_700_000_000
    _commit(repo, "a.py", "x = 0\n", "c0", base)
    trunk = repo.active_branch.name
    repo.git.checkout("-b", "side")
    _commit(repo, "b.py", "y = 1\n", "side", base + 10)
    _walk(repo, {"a.py", "b.py"}, cache_dir)
    repo.git.checkout(trunk)
    _commit(repo, "a.py", "x = 1\n", "trunk", base + 20)

    assert _walk(repo, {"a.py", "b.py"}, cache_dir) == _walk(repo, {"a.py", "b.py"}, None)


def test_deepening_a_shallow_clone_rediffs_its_old_boundary(tmp_path: Path) -> None:
    """A shallow clone's boundary commit diffs against the empty tree; once the
    clone is deepened its record changes, so the cached one must not be reused."""
    import git as gitpython

    origin = _init(tmp_path / "origin")
    base = 1_700_000_000
    for i in range(4):
        _commit(origin, "a.py", "x = 1\n" * (i + 1), f"c{i}", base + i * 10)
    clone_dir = tmp_path / "clone"
    gitpython.Repo.clone_from(f"file://{tmp_path / 'origin'}", clone_dir, depth=2)
    clone = gitpython.Repo(clone_dir)
    cache_dir = clone_dir / ".repowise"
    cache_dir.mkdir()
    shallow = _walk(clone, {"a.py"}, cache_dir)
    assert shallow == _walk(clone, {"a.py"}, None)

    clone.git.fetch("--deepen=2")
    deepened = _walk(clone, {"a.py"}, cache_dir)
    assert deepened == _walk(clone, {"a.py"}, None)
    assert deepened != shallow
    clone.close()


def test_unshallowing_at_the_same_head_drops_the_shallow_records(tmp_path: Path) -> None:
    import git as gitpython

    origin = _init(tmp_path / "origin")
    for i in range(4):
        _commit(origin, "a.py", "x = 1\n" * (i + 1), f"c{i}", 1_700_000_000 + i * 10)
    clone_dir = tmp_path / "clone"
    gitpython.Repo.clone_from(f"file://{tmp_path / 'origin'}", clone_dir, depth=2)
    clone = gitpython.Repo(clone_dir)
    cache_dir = clone_dir / ".repowise"
    cache_dir.mkdir()
    _walk(clone, {"a.py"}, cache_dir)

    clone.git.fetch("--unshallow")
    full = _walk(clone, {"a.py"}, cache_dir)
    assert full == _walk(clone, {"a.py"}, None)
    assert len(full["a.py"]) == 4
    clone.close()


def test_a_mailmap_change_is_not_served_from_the_cache(tmp_path: Path) -> None:
    """``%aN`` follows the .mailmap at HEAD, so cached author names go stale."""
    repo = _init(tmp_path)
    cache_dir = tmp_path / ".repowise"
    cache_dir.mkdir()
    _commit(repo, "a.py", "x = 1\n", "c0", 1_700_000_000)
    _walk(repo, {"a.py"}, cache_dir)
    _commit(repo, ".mailmap", "Carol <alice@example.com>\n", "mailmap", 1_700_000_010)

    warm = _walk(repo, {"a.py"}, cache_dir)
    assert warm == _walk(repo, {"a.py"}, None)
    assert warm["a.py"][0][-1] == "Carol"


def _small_patch_limits(monkeypatch, *, scattered: int, run: int) -> None:
    from repowise.core.ingestion import git_commit_index

    monkeypatch.setattr(git_commit_index, "_MAX_PATCHED_COMMITS", scattered)
    monkeypatch.setattr(git_commit_index, "_MIN_WALKED_RUN", run)


def test_a_deep_jump_walks_only_the_commits_below_the_cache(tmp_path: Path, monkeypatch) -> None:
    """Deepening past the scattered-patch cap reads the new older commits with
    one ranged walk, not a full walk, and still answers what a fresh walk does."""
    repo = _init(tmp_path)
    cache_dir = tmp_path / ".repowise"
    cache_dir.mkdir()
    files = {"a.py", "b.py"}
    base = 1_700_000_000
    for i in range(12):
        _commit(repo, "ab"[i % 2] + ".py", f"x = {i}\n", f"c{i}", base + i * 10)
    _walk(repo, files, cache_dir, depth=3)
    _small_patch_limits(monkeypatch, scattered=2, run=3)

    walks = _numstat_walks(monkeypatch)
    deep = _walk(repo, files, cache_dir, depth=10)
    head = repo.head.commit.hexsha
    assert walks == [(head, "--skip=3", "-7")]
    assert deep == _walk(repo, files, None, depth=10)
    cached = json.loads((cache_dir / _WINDOW_CACHE_NAME).read_text(encoding="utf-8"))
    assert (cached["depth"], len(cached["records"])) == (10, 10)


def test_new_commits_and_a_deeper_window_patch_both_ends(tmp_path: Path, monkeypatch) -> None:
    repo = _init(tmp_path)
    cache_dir = tmp_path / ".repowise"
    cache_dir.mkdir()
    base = 1_700_000_000
    for i in range(8):
        _commit(repo, "a.py", f"x = {i}\n", f"c{i}", base + i * 10)
    _walk(repo, {"a.py"}, cache_dir, depth=2)
    new = [_commit(repo, "a.py", f"y = {i}\n", f"n{i}", base + 100 + i) for i in range(4)]
    _small_patch_limits(monkeypatch, scattered=0, run=3)

    walks = _numstat_walks(monkeypatch)
    warm = _walk(repo, {"a.py"}, cache_dir, depth=12)
    assert walks == [(new[-1], "--skip=0", "-4"), (new[-1], "--skip=6", "-6")]
    assert warm == _walk(repo, {"a.py"}, None, depth=12)


def test_a_deep_region_extends_from_its_own_skip(tmp_path: Path, monkeypatch) -> None:
    """A slice that starts below the window offsets its ranged walk by its skip."""
    from repowise.core.ingestion.git_commit_index import _window_records

    repo = _init(tmp_path)
    cache_dir = tmp_path / ".repowise"
    cache_dir.mkdir()
    base = 1_700_000_000
    for i in range(10):
        _commit(repo, "a.py", f"x = {i}\n", f"c{i}", base + i * 10)
    _window_records(repo, 2, cache_dir, skip=3)
    _small_patch_limits(monkeypatch, scattered=0, run=2)

    walks = _numstat_walks(monkeypatch)
    warm = _window_records(repo, 6, cache_dir, skip=3)
    assert walks == [(repo.head.commit.hexsha, "--skip=5", "-4")]
    assert warm == _window_records(repo, 6, None, skip=3)


def test_a_ranged_walk_that_disagrees_with_the_order_is_a_miss(tmp_path: Path, monkeypatch) -> None:
    from repowise.core.ingestion import git_commit_index

    repo = _init(tmp_path)
    cache_dir = tmp_path / ".repowise"
    cache_dir.mkdir()
    base = 1_700_000_000
    for i in range(9):
        _commit(repo, "a.py", f"x = {i}\n", f"c{i}", base + i * 10)
    _walk(repo, {"a.py"}, cache_dir, depth=2)
    _small_patch_limits(monkeypatch, scattered=0, run=2)
    real = git_commit_index._log_records

    def _off_by_one(repo, *revs):
        # The run's length, one commit further down: right size, wrong commits.
        if len(revs) == 3 and revs[1].startswith("--skip="):
            head, skip, count = revs
            return real(repo, head, f"--skip={int(skip.split('=')[1]) + 1}", count)
        return real(repo, *revs)

    monkeypatch.setattr(git_commit_index, "_log_records", _off_by_one)
    warm = _walk(repo, {"a.py"}, cache_dir, depth=6)
    monkeypatch.setattr(git_commit_index, "_log_records", real)
    assert warm == _walk(repo, {"a.py"}, None, depth=6)


def test_too_many_walked_runs_take_one_full_walk(tmp_path: Path, monkeypatch) -> None:
    """Every ranged walk re-traverses the commits above it, so many runs walk afresh."""
    from repowise.core.ingestion import git_commit_index

    repo = _init(tmp_path)
    cache_dir = tmp_path / ".repowise"
    cache_dir.mkdir()
    base = 1_700_000_000
    for i in range(4):
        _commit(repo, "a.py", f"x = {i}\n", f"c{i}", base + i * 10)
    _walk(repo, {"a.py"}, cache_dir, depth=2)
    for i in range(4):
        _commit(repo, "a.py", f"y = {i}\n", f"n{i}", base + 100 + i)
    _small_patch_limits(monkeypatch, scattered=0, run=2)
    monkeypatch.setattr(git_commit_index, "_MAX_WALKED_RUNS", 1)

    walks = _numstat_walks(monkeypatch)
    warm = _walk(repo, {"a.py"}, cache_dir, depth=8)
    assert walks == [(repo.head.commit.hexsha, "-8")]
    assert warm == _walk(repo, {"a.py"}, None, depth=8)


def test_an_attributes_change_is_not_served_from_the_cache(tmp_path: Path) -> None:
    # git reads the attributes of today's tree for every old commit's diff.
    repo = _init(tmp_path)
    cache_dir = tmp_path / ".repowise"
    cache_dir.mkdir()
    base = 1_700_000_000
    _commit(repo, "sub/gen.py", "x = 1\n", "c0", base)
    _walk(repo, {"sub/gen.py"}, cache_dir)
    first = repo.head.commit.hexsha
    assert set(cached_records(repo, cache_dir, first, [first])) == {first}

    _commit(repo, "sub/.gitattributes", "gen.py -diff\n", "c1", base + 10)
    head = repo.head.commit.hexsha
    assert cached_records(repo, cache_dir, head, [first]) == {}
    fresh = _walk(repo, {"sub/gen.py"}, None)
    assert fresh["sub/gen.py"][0][2] == 0
    assert _walk(repo, {"sub/gen.py"}, cache_dir) == fresh
    assert set(cached_records(repo, cache_dir, head, [first, head])) == {first, head}


def _untracked_attributes(repo, root: Path) -> None:
    (root / "sub" / ".gitattributes").write_text("gen.py -diff\n", encoding="utf-8")


def _attributes_only_staged(repo, root: Path) -> None:
    _untracked_attributes(repo, root)
    repo.git.add("sub/.gitattributes")
    (root / "sub" / ".gitattributes").unlink()


def _attributes_no_utf8(repo, root: Path) -> None:
    (root / ".gitattributes").write_bytes(b"# \xe9\nsub/gen.py -diff\n")


def _own_attributes_file(repo, root: Path) -> None:
    (root / "own-attributes").write_text("gen.py -diff\n", encoding="utf-8")


def _own_mailmap(repo, root: Path) -> None:
    (root / "own-mailmap").write_text("Alicia <alice@example.com>\n", encoding="utf-8")


def _mailmap_blob(repo, root: Path) -> None:
    _commit(repo, "team.map", "Alicia <alice@example.com>\n", "c1", 1_700_000_010)


def _submodule_settings(repo, root: Path) -> None:
    (root / ".gitmodules").write_text('[submodule "sm"]\n\tignore = all\n', encoding="utf-8")


def _uncommitted_mailmap(repo, root: Path) -> None:
    (root / ".mailmap").write_text("Alicia <alice@example.com>\n", encoding="utf-8")


def _letter_case(repo, root: Path) -> None:
    now = repo.git.config("--type=bool", "--default=false", "--get", "core.ignoreCase")
    repo.git.config("core.ignoreCase", "false" if now == "true" else "true")


def _signatures(repo, root: Path) -> None:
    repo.git.config("log.showSignature", "true")


@pytest.mark.parametrize(
    "change",
    [
        _untracked_attributes,
        _attributes_only_staged,
        _attributes_no_utf8,
        _own_attributes_file,
        _own_mailmap,
        _mailmap_blob,
        _submodule_settings,
        _uncommitted_mailmap,
        _letter_case,
        _signatures,
    ],
)
def test_what_git_reads_beside_the_commits_drops_the_kept_records(tmp_path: Path, change) -> None:
    root, cache_dir = tmp_path / "repo", tmp_path / "kept"
    cache_dir.mkdir()
    repo = _init(root)
    for name in ("own-attributes", "own-mailmap"):
        (root / name).write_text("", encoding="utf-8")
    # Relative, so read from the working tree's root wherever this process runs.
    repo.git.config("core.attributesFile", "own-attributes")
    repo.git.config("mailmap.file", "own-mailmap")
    repo.git.config("mailmap.blob", "HEAD:team.map")
    sha = _commit(repo, "sub/gen.py", "x = 1\n", "c0", 1_700_000_000)
    _walk(repo, {"sub/gen.py"}, cache_dir)
    assert set(cached_records(repo, cache_dir, sha, [sha])) == {sha}

    change(repo, root)
    head = repo.head.commit.hexsha
    assert cached_records(repo, cache_dir, head, [sha]) == {}
    assert _walk(repo, {"sub/gen.py"}, cache_dir) == _walk(repo, {"sub/gen.py"}, None)


@pytest.mark.parametrize("folder", ["gone", "gone/caf\u00e9"])
@pytest.mark.parametrize("moved", [False, True])
def test_attributes_in_a_folder_git_no_longer_tracks(tmp_path: Path, folder: str, moved: bool):
    root, cache_dir = tmp_path / "repo", tmp_path / "kept"
    cache_dir.mkdir()
    repo = _init(root)
    shas = [_commit(repo, f"{folder}/a.dat", "a\n", "c0", 1_700_000_000)]
    if moved:
        (root / "kept").mkdir()
        repo.git.mv(f"{folder}/a.dat", "kept/a.dat")
    else:
        repo.git.rm(f"{folder}/a.dat")
    repo.git.commit("-m", "c1")
    shas.append(repo.head.commit.hexsha)
    _walk(repo, {"kept/a.dat"}, cache_dir)
    assert set(cached_records(repo, cache_dir, shas[-1], shas)) == set(shas)

    stray = root / folder / ".gitattributes"
    stray.parent.mkdir(parents=True, exist_ok=True)
    stray.write_text("*.dat -diff\n", encoding="utf-8")
    assert cached_records(repo, cache_dir, shas[-1], shas) == {}
    # Nor later, once records read while it was there are among the kept ones.
    head = _commit(repo, "b.py", "b\n", "c2", 1_700_000_020)
    _walk(repo, {"kept/a.dat"}, cache_dir)
    stray.unlink()
    assert cached_records(repo, cache_dir, head, [*shas, head]) == {}


def test_a_cache_from_before_attributes_counted_is_read_by_nobody(tmp_path: Path) -> None:
    repo = _init(tmp_path)
    sha = _commit(repo, "a.py", "a\n", "c0", 1_700_000_000)
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    fresh = _walk(repo, {"a.py"}, cache_dir)
    kept = cache_dir / _WINDOW_CACHE_NAME
    # As version 3 left it after a changed attribute: today's fingerprint, an old count.
    stale = kept.read_text(encoding="utf-8").replace("1\\t0\\ta.py", "-\\t-\\ta.py")
    kept.write_text(stale, encoding="utf-8")
    assert _walk(repo, {"a.py"}, cache_dir) != fresh
    kept.write_text(json.dumps({**json.loads(stale), "version": 3}), encoding="utf-8")
    assert cached_records(repo, cache_dir, sha, [sha]) == {}
    assert _walk(repo, {"a.py"}, cache_dir) == fresh


def test_a_failed_file_listing_keeps_nothing_and_loses_nothing(tmp_path: Path, monkeypatch) -> None:
    repo = _init(tmp_path)
    sha = _commit(repo, "a.py", "a\n", "c0", 1_700_000_000)
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    fresh = _walk(repo, {"a.py"}, None)
    _walk(repo, {"a.py"}, cache_dir)

    def fail(*args, **kwargs):
        raise GitCommandError("ls-files", 1)

    monkeypatch.setattr(type(repo.git), "ls_files", fail, raising=False)
    assert cached_records(repo, cache_dir, sha, [sha]) == {}
    (cache_dir / _WINDOW_CACHE_NAME).unlink()
    assert _walk(repo, {"a.py"}, cache_dir) == fresh != {}
    assert cached_records(repo, cache_dir, sha, [sha]) == {}


def test_a_folder_name_that_is_no_utf8_costs_nothing(tmp_path: Path) -> None:
    repo = _init(tmp_path)
    sha = _commit(repo, "a.py", "a\n", "c0", 1_700_000_000)
    blob = repo.git.rev_parse(f"{sha}:a.py")
    entry = f"100644 {blob}\tcaf".encode() + b"\xe9/.gitattributes\n"
    subprocess.run(
        ["git", "update-index", "--index-info"], cwd=repo.working_tree_dir, input=entry, check=True
    )
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    assert _walk(repo, {"a.py"}, cache_dir) == _walk(repo, {"a.py"}, None) != {}
    assert set(cached_records(repo, cache_dir, sha, [sha])) == {sha}


def test_a_moved_checkout_keeps_its_records(tmp_path: Path) -> None:
    import git as gitpython

    cache_dir = tmp_path / "kept"
    cache_dir.mkdir()
    repo = _init(tmp_path / "one")
    _commit(repo, "sub/.gitattributes", "gen.py -diff\n", "c0", 1_700_000_000)
    sha = _commit(repo, ".mailmap", "Alicia <alice@example.com>\n", "c1", 1_700_000_010)
    _walk(repo, {".mailmap"}, cache_dir)
    repo.git.clone("-q", "--no-hardlinks", tmp_path / "one", tmp_path / "two")
    moved = gitpython.Repo(tmp_path / "two")
    assert set(cached_records(moved, cache_dir, sha, [sha])) == {sha}


def test_a_message_line_like_a_row_is_left_to_git(tmp_path: Path) -> None:
    root, cache_dir = tmp_path / "repo", tmp_path / "kept"
    cache_dir.mkdir()
    repo = _init(root)
    plain = _commit(repo, "a.py", "x = 1\n", "c0", 1_700_000_000)
    repo.git.commit("-q", "--allow-empty", "-m", "notes\n\n7\t9\tghost.py")
    head = repo.head.commit.hexsha
    _walk(repo, {"a.py"}, cache_dir)
    assert set(cached_records(repo, cache_dir, head, [plain, head])) == {plain}


def test_only_the_wanted_records_are_kept(tmp_path: Path) -> None:
    root, cache_dir = tmp_path / "repo", tmp_path / "kept"
    cache_dir.mkdir()
    repo = _init(root)
    shas = [_commit(repo, "a.py", f"x = {i}\n", f"c{i}", 1_700_000_000 + i) for i in range(3)]
    _walk(repo, {"a.py"}, cache_dir)
    assert set(cached_records(repo, cache_dir, shas[-1], shas[1:2])) == {shas[1]}
