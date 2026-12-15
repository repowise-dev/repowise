"""The changed-path commit-graph speeds up blame without changing what it reports."""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

from repowise.core.ingestion.git_indexer import GitIndexer, GitIndexTier, blame_graph
from repowise.core.ingestion.git_indexer import indexer as indexer_mod
from repowise.core.ingestion.git_indexer.blame_graph import BlameGraph

#: Enough files to blame for a whole graph to be worth writing.
_MANY = blame_graph._MIN_FILES_TO_WRITE


def _commit(path: Path, i: int) -> None:
    import git as gitpython

    repo = gitpython.Repo(path)
    (path / "b.py").write_text(f"w = {i}\n")
    repo.index.add(["b.py"])
    repo.index.commit(f"feat: step {i}")
    repo.close()


def _build_repo(path: Path) -> None:
    import git as gitpython

    repo = gitpython.Repo.init(path)
    with repo.config_writer() as cw:
        cw.set_value("user", "name", "Alice")
        cw.set_value("user", "email", "alice@example.com")
    lines: list[str] = []
    for i in range(8):
        lines.append(f"v{i} = {i}")
        (path / "a.py").write_text("\n".join(lines) + "\n")
        (path / "b.py").write_text(f"w = {i}\n")
        repo.index.add(["a.py", "b.py"])
        repo.index.commit(f"feat: step {i}")
    repo.close()


def _repo(path: Path):
    from repowise.core.git_repo import Repo

    return Repo(path)


def _build(repo, *, files: int = _MANY, in_repo: bool = False) -> BlameGraph:
    target = BlameGraph.target(repo)
    return BlameGraph.prepare(*target, files=files, in_repo=in_repo) if target else BlameGraph()


def _objects(path: Path) -> Path:
    return path / ".git" / "objects"


def _info_listing(path: Path) -> list[str]:
    info = _objects(path) / "info"
    return sorted(str(p.relative_to(info)) for p in info.rglob("*")) if info.is_dir() else []


def _blame(path: Path, *, graphs: bool = True, env: dict[str, str] | None = None) -> str:
    """``a.py``'s blame, with git told to ignore every commit-graph unless *graphs*."""
    config = [] if graphs else ["-c", "core.commitGraph=false"]
    return subprocess.run(
        ["git", *config, "blame", "--line-porcelain", "HEAD", "--", "a.py"],
        cwd=path,
        capture_output=True,
        text=True,
        check=True,
        env={**os.environ, **(env or {})},
    ).stdout


def test_graph_goes_into_the_repository_and_leaves_blame_unchanged(tmp_path: Path) -> None:
    _build_repo(tmp_path)
    repo = _repo(tmp_path)
    try:
        graph = _build(repo, in_repo=True)
        assert graph.in_repo and graph.env is None
        assert blame_graph._has_changed_paths(_objects(tmp_path))
        assert (_objects(tmp_path) / "info" / "commit-graphs" / "commit-graph-chain").is_file()
        assert _blame(tmp_path) == _blame(tmp_path, graphs=False)
        graph.close()
        assert blame_graph._has_changed_paths(_objects(tmp_path))
    finally:
        repo.close()


def test_too_few_files_write_no_graph(tmp_path: Path) -> None:
    _build_repo(tmp_path)
    repo = _repo(tmp_path)
    try:
        for in_repo in (True, False):
            graph = _build(repo, files=_MANY - 1, in_repo=in_repo)
            assert graph.env is None and not graph.in_repo
        assert _build(repo, files=0, in_repo=True).in_repo is False
    finally:
        repo.close()
    assert _info_listing(tmp_path) == []


def test_a_graph_already_there_gets_new_commits_appended(tmp_path, monkeypatch) -> None:
    """An update blaming one file still extends a graph the repository has."""
    _build_repo(tmp_path)
    repo = _repo(tmp_path)
    try:
        _build(repo, in_repo=True)
        before = _info_listing(tmp_path)
        _commit(tmp_path, 99)
        calls: list[tuple[str, ...]] = []
        real_write = blame_graph._write

        def _record(working_dir, env, *split):
            calls.append(split)
            return real_write(working_dir, env, *split)

        monkeypatch.setattr(blame_graph, "_write", _record)
        graph = _build(repo, files=1, in_repo=True)
    finally:
        repo.close()
    assert graph.in_repo
    assert calls == [("--split",)]
    # The new commit landed in a new or merged layer.
    assert _info_listing(tmp_path) != before
    assert blame_graph._has_changed_paths(_objects(tmp_path))
    subprocess.run(["git", "commit-graph", "verify"], cwd=tmp_path, check=True)


def test_a_graph_without_filters_is_written_again(tmp_path: Path) -> None:
    """``git gc`` writes a graph with no filters; appending would filter only new commits."""
    _build_repo(tmp_path)
    subprocess.run(["git", "commit-graph", "write", "--reachable"], cwd=tmp_path, check=True)
    assert not blame_graph._has_changed_paths(_objects(tmp_path))
    repo = _repo(tmp_path)
    try:
        assert _build(repo, in_repo=True).in_repo
    finally:
        repo.close()
    assert blame_graph._has_changed_paths(_objects(tmp_path))


def test_a_single_graph_file_with_filters_is_extended(tmp_path, monkeypatch) -> None:
    """``git commit-graph write --changed-paths`` without --split leaves one filtered file."""
    _build_repo(tmp_path)
    subprocess.run(
        ["git", "commit-graph", "write", "--reachable", "--changed-paths"], cwd=tmp_path, check=True
    )
    assert blame_graph._has_changed_paths(_objects(tmp_path))
    _commit(tmp_path, 99)
    calls: list[tuple[str, ...]] = []
    real_write = blame_graph._write

    def _record(working_dir, env, *split):
        calls.append(split)
        return real_write(working_dir, env, *split)

    monkeypatch.setattr(blame_graph, "_write", _record)
    repo = _repo(tmp_path)
    try:
        assert _build(repo, files=1, in_repo=True).in_repo
    finally:
        repo.close()
    assert calls == [("--split",)]
    assert blame_graph._has_changed_paths(_objects(tmp_path))
    subprocess.run(["git", "commit-graph", "verify"], cwd=tmp_path, check=True)


def test_an_unreadable_graph_file_counts_as_no_filters(tmp_path: Path) -> None:
    info = tmp_path / "objects" / "info"
    info.mkdir(parents=True)
    for content in (b"", b"CGP", b"XXXX\x01\x01\x02\x00", b"CGPH\x01\x01\x05\x00BIDX"):
        (info / "commit-graph").write_bytes(content)
        assert not blame_graph._has_changed_paths(tmp_path / "objects")
    (info / "commit-graphs").mkdir()
    (info / "commit-graphs" / "commit-graph-chain").write_text("deadbeef\n")
    assert not blame_graph._has_changed_paths(tmp_path / "objects")


def test_setting_off_keeps_the_repository_untouched(tmp_path: Path) -> None:
    _build_repo(tmp_path)
    (tmp_path / ".repowise").mkdir()
    (tmp_path / ".repowise" / "config.yaml").write_text("commit_graph: false\n")
    repo = _repo(tmp_path)
    try:
        graph = _build(repo, in_repo=BlameGraph.allowed_in_repo(tmp_path))
        assert graph.env is not None and not graph.in_repo
        scratch = Path(graph.env["GIT_OBJECT_DIRECTORY"])
        assert (scratch / "info" / "commit-graph").is_file()
        assert _blame(tmp_path, env=graph.env) == _blame(tmp_path, graphs=False)
        graph.close()
        assert not scratch.exists()
    finally:
        repo.close()
    assert _info_listing(tmp_path) == []


def test_a_dropped_graph_still_removes_its_scratch(tmp_path: Path) -> None:
    """A cancelled or failed run never calls close; the scratch must not outlive it."""
    import gc

    _build_repo(tmp_path)
    repo = _repo(tmp_path)
    try:
        graph = _build(repo)
    finally:
        repo.close()
    scratch = Path(graph.env["GIT_OBJECT_DIRECTORY"])
    assert scratch.is_dir()
    del graph
    gc.collect()
    assert not scratch.exists()


def test_graph_steps_aside_for_a_caller_object_directory(tmp_path, monkeypatch) -> None:
    _build_repo(tmp_path)
    monkeypatch.setenv("GIT_OBJECT_DIRECTORY", str(tmp_path / ".git" / "objects"))
    repo = _repo(tmp_path)
    try:
        assert BlameGraph.target(repo) is None
    finally:
        repo.close()


def test_a_refused_repository_write_falls_back_to_a_scratch_graph(tmp_path, monkeypatch) -> None:
    _build_repo(tmp_path)
    real_run = blame_graph.run_git

    def _refuse_in_repo(args, cwd=None, **kwargs):
        if "GIT_OBJECT_DIRECTORY" not in kwargs["env"]:
            return subprocess.CompletedProcess(args, 128, "", "fatal: read-only")
        return real_run(args, cwd, **kwargs)

    monkeypatch.setattr(blame_graph, "run_git", _refuse_in_repo)
    repo = _repo(tmp_path)
    try:
        graph = _build(repo, in_repo=True)
    finally:
        repo.close()
    assert graph.env is not None and not graph.in_repo
    graph.close()
    assert _info_listing(tmp_path) == []


def test_graph_skips_a_failed_write(tmp_path, monkeypatch) -> None:
    """A write git refuses leaves the pass on plain blame and no scratch behind."""
    _build_repo(tmp_path)
    scratches: list[str] = []

    def _refuse(args, cwd=None, **kwargs):
        if "GIT_OBJECT_DIRECTORY" in kwargs["env"]:
            scratches.append(kwargs["env"]["GIT_OBJECT_DIRECTORY"])
        assert kwargs["env"]["GIT_NO_LAZY_FETCH"] == "1"
        return subprocess.CompletedProcess(args, 128, "", "fatal: refused")

    monkeypatch.setattr(blame_graph, "run_git", _refuse)
    repo = _repo(tmp_path)
    try:
        graph = _build(repo, in_repo=True)
    finally:
        repo.close()
    assert graph.env is None and not graph.in_repo
    assert scratches and not os.path.exists(scratches[0])


def test_a_write_that_runs_out_of_time_leaves_no_lock(tmp_path, monkeypatch) -> None:
    """A killed git cannot delete its lock, which would refuse every later graph write."""
    _build_repo(tmp_path)
    graphs = _objects(tmp_path) / "info" / "commit-graphs"
    graphs.mkdir(parents=True)
    older = graphs / "other.lock"
    older.write_text("")
    os.utime(older, (time.time() - 600, time.time() - 600))
    just_before = graphs.parent / "commit-graph.lock"
    just_before.write_text("")
    os.utime(just_before, (time.time() - 0.5, time.time() - 0.5))
    scratches: list[str] = []

    def _hang(args, cwd=None, **kwargs):
        if "GIT_OBJECT_DIRECTORY" in kwargs["env"]:
            scratches.append(kwargs["env"]["GIT_OBJECT_DIRECTORY"])
        (graphs / "commit-graph-chain.lock").write_text("")
        (graphs / "tmp_graph_abc123").write_text("")
        raise subprocess.TimeoutExpired(args, 1)

    monkeypatch.setattr(blame_graph, "run_git", _hang)
    repo = _repo(tmp_path)
    try:
        graph = _build(repo, in_repo=True)
    finally:
        repo.close()
    assert graph.env is None and not graph.in_repo
    # No scratch write after a timeout: it would take as long again.
    assert scratches == []
    assert sorted(p.name for p in graphs.iterdir()) == ["other.lock", "tmp_graph_abc123"]
    # Taken by someone else half a second before this write began: not ours.
    assert just_before.is_file()


async def test_full_index_rows_match_without_the_graph(tmp_path, monkeypatch) -> None:
    _build_repo(tmp_path)
    monkeypatch.setattr(blame_graph, "_MIN_FILES_TO_WRITE", 1)
    _summary, with_graph = await GitIndexer(tmp_path, tier=GitIndexTier.FULL).index_repo("r")
    assert blame_graph._has_changed_paths(_objects(tmp_path))

    monkeypatch.setattr(indexer_mod.GitIndexer, "_start_blame_graph", lambda *_: None)
    monkeypatch.setenv("GIT_CONFIG_PARAMETERS", "'core.commitGraph=false'")
    _summary, without = await GitIndexer(tmp_path, tier=GitIndexTier.FULL).index_repo("r")

    def _comparable(rows: list[dict]) -> dict[str, dict]:
        out = {}
        for row in rows:
            row = dict(row)
            blame = row.pop("blame_index", None)
            row["blame_lines"] = sorted(blame.lines.items()) if blame else None
            out[row["file_path"]] = row
        return out

    assert _comparable(with_graph) == _comparable(without)
    assert _comparable(with_graph)["a.py"]["blame_lines"]


async def test_a_module_index_reads_its_own_setting(tmp_path, monkeypatch) -> None:
    """A module index keeps its config under the module, not at the git root."""
    _build_repo(tmp_path)
    module = tmp_path / "module"
    module.mkdir()
    (module / "m.py").write_text("x = 1\n")
    _commit(tmp_path, 50)
    import git as gitpython

    git_repo = gitpython.Repo(tmp_path)
    git_repo.index.add(["module/m.py"])
    git_repo.index.commit("feat: module")
    git_repo.close()
    (module / ".repowise").mkdir()
    (module / ".repowise" / "config.yaml").write_text("commit_graph: false\n")
    monkeypatch.setattr(blame_graph, "_MIN_FILES_TO_WRITE", 1)
    await GitIndexer(module, tier=GitIndexTier.FULL).index_repo("m")
    assert _info_listing(tmp_path) == []


async def test_update_rows_match_without_the_graph(tmp_path, monkeypatch) -> None:
    _build_repo(tmp_path)
    repo = _repo(tmp_path)
    try:
        _build(repo, in_repo=True)
    finally:
        repo.close()
    _commit(tmp_path, 99)
    with_graph = await GitIndexer(tmp_path, tier=GitIndexTier.FULL).index_changed_files(
        ["a.py", "b.py"]
    )
    monkeypatch.setattr(blame_graph, "_has_changed_paths", lambda _objects: False)
    monkeypatch.setenv("GIT_CONFIG_PARAMETERS", "'core.commitGraph=false'")
    without = await GitIndexer(tmp_path, tier=GitIndexTier.FULL).index_changed_files(
        ["a.py", "b.py"]
    )

    def _comparable(rows: list[dict]) -> dict[str, dict]:
        out = {}
        for row in rows:
            row = dict(row)
            blame = row.pop("blame_index", None)
            row["blame_lines"] = sorted(blame.lines.items()) if blame else None
            out[row["file_path"]] = row
        return out

    assert _comparable(with_graph) == _comparable(without)
    assert _comparable(with_graph)["a.py"]["blame_lines"]


async def test_an_update_extends_the_repository_graph(tmp_path, monkeypatch) -> None:
    _build_repo(tmp_path)
    repo = _repo(tmp_path)
    try:
        _build(repo, in_repo=True)
    finally:
        repo.close()
    _commit(tmp_path, 99)
    prepared: list[BlameGraph] = []
    real_prepare = BlameGraph.prepare

    def _record(*args, **kwargs):
        graph = real_prepare(*args, **kwargs)
        prepared.append(graph)
        return graph

    monkeypatch.setattr(BlameGraph, "prepare", staticmethod(_record))
    rows = await GitIndexer(tmp_path, tier=GitIndexTier.FULL).index_changed_files(["b.py"])
    assert [row["file_path"] for row in rows] == ["b.py"]
    assert prepared and prepared[0].in_repo


def test_every_indexer_git_call_bounds_its_pack_windows(tmp_path, monkeypatch) -> None:
    """Git maps a pack in windows it never unmaps by default, so a walk of a
    large history shows the whole pack as resident; each indexer git call caps it."""
    _build_repo(tmp_path)
    calls: list[list[str]] = []

    def _record(args, cwd=None, **kwargs):
        calls.append(list(args))
        return subprocess.CompletedProcess(args, 128, "", "fatal: refused")

    monkeypatch.setattr(blame_graph, "run_git", _record)
    repo = _repo(tmp_path)
    try:
        _build(repo)
    finally:
        repo.close()
    assert calls[0][:4] == ["-c", "core.packedGitLimit=2g", "-c", "core.packedGitWindowSize=256m"]

    indexer = GitIndexer(tmp_path)
    shared = indexer._get_repo()
    per_thread, close_all = indexer._thread_repo_pool()
    try:
        for git_repo in (shared, per_thread()):
            assert "core.packedGitLimit=1g" in git_repo.git._persistent_git_options
    finally:
        shared.close()
        close_all()
