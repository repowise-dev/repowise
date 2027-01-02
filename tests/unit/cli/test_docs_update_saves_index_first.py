"""A docs-mode update saves the index before the model writes pages.

Each test drives the real command with the mock provider and either looks at
the store at the moment page generation starts, or stops the run there.
"""

from __future__ import annotations

import json
import sqlite3
import subprocess
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from repowise.cli.commands.doctor_cmd import collect_repo_checks
from repowise.cli.commands.update_cmd import command
from repowise.cli.commands.update_cmd.command import release_update_lock
from repowise.cli.main import cli


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, check=True
    ).stdout.strip()


def _state(repo: Path) -> dict[str, Any]:
    return json.loads((repo / ".repowise" / "state.json").read_text(encoding="utf-8"))


def _rows(repo: Path, query: str) -> list[tuple]:
    with closing(sqlite3.connect(repo / ".repowise" / "wiki.db")) as conn:
        return conn.execute(query).fetchall()


def _symbols(repo: Path) -> set[str]:
    return {name for (name,) in _rows(repo, "SELECT name FROM wiki_symbols")}


def _freshness(repo: Path) -> dict[str, str]:
    return dict(_rows(repo, "SELECT id, freshness_status FROM wiki_pages"))


def _readable_pages(repo: Path) -> set[str]:
    return {page for page, status in _freshness(repo).items() if status != "tombstone"}


def _snapshots(repo: Path) -> int:
    return _rows(repo, "SELECT COUNT(*) FROM health_snapshots")[0][0]


def _init(repo: Path) -> None:
    result = CliRunner().invoke(cli, ["init", str(repo), "--provider", "mock", "--yes"])
    assert result.exit_code == 0, result.output
    release_update_lock(repo)


def _update(repo: Path, *args: str) -> Any:
    try:
        return CliRunner().invoke(cli, ["update", str(repo), "--docs", "--no-workspace", *args])
    finally:
        # Released at process exit otherwise, which never comes in-process.
        release_update_lock(repo)


def _commit(repo: Path, message: str) -> str:
    _git(repo, "add", "-A", ":!.repowise")
    _git(repo, "commit", "-q", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


def _write_sources(root: Path) -> None:
    root.mkdir()
    (root / "a.py").write_text("def alpha():\n    return 1\n", encoding="utf-8")
    (root / "b.py").write_text(
        "from a import alpha\n\n\ndef beta():\n    return alpha() + 1\n", encoding="utf-8"
    )


@pytest.fixture
def repo(tmp_path: Path, monkeypatch) -> tuple[Path, str]:
    """An indexed and documented repository, and its first commit."""
    monkeypatch.setenv("REPOWISE_SKIP_EDITOR_SETUP", "1")
    root = tmp_path / "repo"
    _write_sources(root)
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "t@example.com")
    _git(root, "config", "user.name", "T")
    first = _commit(root, "c0")
    _init(root)
    return root, first


def _folder_without_git(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setenv("REPOWISE_SKIP_EDITOR_SETUP", "1")
    # A parent checkout would make the directory part of its git repository.
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    root = tmp_path / "plain"
    _write_sources(root)
    _init(root)
    return root


def _add_function(repo: Path) -> None:
    (repo / "a.py").write_text(
        "def alpha():\n    return 1\n\n\ndef gamma(x):\n    return x * 3\n", encoding="utf-8"
    )


def _when_pages_start(monkeypatch, action: Callable[[], None]) -> None:
    real = command.generate_pages

    def generate(*args: Any) -> None:
        action()
        real(*args)

    monkeypatch.setattr(command, "generate_pages", generate)


def _stop() -> None:
    raise RuntimeError("the model went away")


def _stopped_update(repo: Path, monkeypatch, *args: str) -> None:
    """A docs update that ends when its first page would start."""
    with monkeypatch.context() as patch:
        _when_pages_start(patch, _stop)
        assert _update(repo, "--provider", "mock", *args).exit_code != 0
    assert "index_ahead" in _state(repo)


def _finished_update(repo: Path, *args: str) -> str:
    done = _update(repo, "--provider", "mock", *args)
    assert done.exit_code == 0, done.output
    assert "index_ahead" not in _state(repo)
    return done.output


def test_a_stopped_docs_run_keeps_its_index_and_the_next_one_writes_the_pages(
    repo, monkeypatch
) -> None:
    root, first = repo
    _add_function(root)
    head = _commit(root, "c1")
    before = _state(root)
    # Never recorded: the first save must fill it in, or the pages would read as current.
    assert not before.get("last_docs_commit")
    with monkeypatch.context() as patch:
        _when_pages_start(patch, _stop)
        assert _update(root, "--provider", "mock").exit_code != 0

    state = _state(root)
    assert "gamma" in _symbols(root)
    assert state["last_sync_commit"] == head
    assert state["last_docs_commit"] == first
    # Every stamp that says the documentation followed waits for the docs write.
    for key in (
        command.STALE_PAGES_PLANNED_KEY,
        command.FILE_PAGE_FILL_KEY,
        "knowledge_graph",
        "renderer_fingerprint",
        "config_fingerprint",
        "config_dependency_fingerprints",
        "phase_timings",
        "phase_cpu_seconds",
        "pages_rendered",
    ):
        assert state.get(key) == before.get(key), key
    assert _freshness(root)["file_page:a.py"] == "stale"

    done = _update(root, "--provider", "mock")

    assert done.exit_code == 0, done.output
    assert _state(root)["last_docs_commit"] == head
    assert _freshness(root)["file_page:a.py"] == "fresh"


@pytest.mark.parametrize("back", ["reset", "revert"])
def test_going_back_after_a_stopped_docs_run_takes_the_index_back(repo, monkeypatch, back) -> None:
    """The range from the documented commit names no file then, but the store holds the newer one."""
    root, first = repo
    _add_function(root)
    (root / "c.py").write_text("def delta():\n    return 4\n", encoding="utf-8")
    _git(root, "mv", "b.py", "moved.py")
    head = _commit(root, "c1")
    with monkeypatch.context() as patch:
        _when_pages_start(patch, _stop)
        assert _update(root, "--provider", "mock").exit_code != 0
    assert {"gamma", "delta"} <= _symbols(root)

    if back == "reset":
        _git(root, "reset", "-q", "--hard", first)
    else:
        _git(root, "revert", "--no-edit", head)
    now = _git(root, "rev-parse", "HEAD")
    done = _update(root, "--provider", "mock")

    assert done.exit_code == 0, done.output
    assert not {"gamma", "delta"} & _symbols(root)
    paths = {path for (path,) in _rows(root, "SELECT file_path FROM wiki_symbols")}
    assert paths == {"a.py", "b.py"}
    nodes = {node for (node,) in _rows(root, "SELECT node_id FROM graph_nodes")}
    assert not {"c.py", "moved.py"} & nodes
    state = _state(root)
    assert (state["last_sync_commit"], state["last_docs_commit"]) == (now, now)
    assert _freshness(root)["file_page:a.py"] == "fresh"
    assert "up to date" in _update(root, "--provider", "mock").output.lower()


def test_a_rename_undone_after_a_stopped_run_keeps_no_row_under_the_old_name(
    repo, monkeypatch
) -> None:
    root, first = repo
    _git(root, "mv", "b.py", "moved.py")
    _commit(root, "c1")
    with monkeypatch.context() as patch:
        _when_pages_start(patch, _stop)
        assert _update(root, "--provider", "mock").exit_code != 0

    _git(root, "reset", "-q", "--hard", first)
    _git(root, "mv", "b.py", "elsewhere.py")
    _commit(root, "c2")
    done = _update(root, "--provider", "mock")

    assert done.exit_code == 0, done.output
    paths = {path for (path,) in _rows(root, "SELECT file_path FROM wiki_symbols")}
    assert paths == {"a.py", "elsewhere.py"}
    assert "file_page:moved.py" not in _readable_pages(root)


def test_an_uncommitted_edit_undone_after_a_stopped_run_leaves_the_index(repo, monkeypatch) -> None:
    root, _first = repo
    original = (root / "a.py").read_text(encoding="utf-8")
    _add_function(root)
    (root / "new.py").write_text("def delta():\n    return 4\n", encoding="utf-8")
    _stopped_update(root, monkeypatch, "--working-tree")
    assert {"gamma", "delta"} <= _symbols(root)

    (root / "a.py").write_text(original, encoding="utf-8")
    (root / "new.py").unlink()
    _finished_update(root)

    assert _symbols(root) == {"alpha", "beta"}
    assert _freshness(root)["file_page:a.py"] == "fresh"
    assert "file_page:new.py" not in _readable_pages(root)


def test_a_folder_without_git_going_back_after_a_stopped_run_leaves_the_index(
    tmp_path, monkeypatch
) -> None:
    root = _folder_without_git(tmp_path, monkeypatch)
    original = (root / "a.py").read_text(encoding="utf-8")
    _add_function(root)
    (root / "new.py").write_text("def delta():\n    return 4\n", encoding="utf-8")
    _stopped_update(root, monkeypatch)
    assert {"gamma", "delta"} <= _symbols(root)

    # The stored baseline is the older content, so nothing differs from it now.
    (root / "a.py").write_text(original, encoding="utf-8")
    (root / "new.py").unlink()
    _finished_update(root)

    assert _symbols(root) == {"alpha", "beta"}
    assert "up to date" in _update(root, "--provider", "mock").output.lower()


def test_a_config_edit_undone_after_a_stopped_run_is_undone_in_the_index(repo, monkeypatch) -> None:
    root, _first = repo
    (root / "Dockerfile").write_text("FROM python:3.12\nCMD python a.py\n", encoding="utf-8")
    _commit(root, "c1")
    _finished_update(root)
    config = root / ".repowise" / "config.yaml"
    before = config.read_text(encoding="utf-8")
    config.write_text(
        before + "\nexclude_patterns:\n  - b.py\n  - Dockerfile\n", encoding="utf-8"
    )
    pages = _freshness(root)
    assert pages["infra_page:Dockerfile"] == "fresh"
    _stopped_update(root, monkeypatch)
    assert "beta" not in _symbols(root)
    assert "fresh" not in _freshness(root).values()

    config.write_text(before, encoding="utf-8")
    _finished_update(root)

    assert {"alpha", "beta"} <= _symbols(root)
    assert _freshness(root) == pages


def test_rewriting_a_file_does_not_certify_the_old_summaries(repo, monkeypatch) -> None:
    root, _ = repo
    with closing(sqlite3.connect(root / ".repowise" / "wiki.db")) as conn:
        conn.execute(
            "UPDATE wiki_pages SET content = 'Call beta()' "
            "WHERE page_type IN ('module_page', 'repo_overview')"
        )
        conn.commit()
    old_text = "SELECT id FROM wiki_pages WHERE content = 'Call beta()'"
    summaries = {page for (page,) in _rows(root, old_text)}
    assert summaries == {"module_page:root", "repo_overview:repo"}
    source = root / "b.py"
    source.write_text(source.read_text(encoding="utf-8").replace("beta", "delta"), encoding="utf-8")
    _commit(root, "Rename beta to delta")

    seen: dict[str, str] = {}
    with monkeypatch.context() as patch:
        _when_pages_start(patch, lambda: seen.update(_freshness(root)))
        _finished_update(root)
    assert all(seen[page] == "stale" for page in summaries)
    symbols = _symbols(root)
    assert "delta" in symbols and "beta" not in symbols
    states = _freshness(root)
    assert states["file_page:b.py"] == "fresh"
    assert all(states[page] == "stale" for page in summaries), states

    _finished_update(root, "--full", "--yes")
    assert not _rows(root, old_text)
    states = _freshness(root)
    assert all(states[page] == "fresh" for page in summaries)


def test_a_page_the_run_only_marks_stale_is_stale_after_a_stop(repo, monkeypatch) -> None:
    root, _first = repo
    real = command._plan_pages

    def plan(opts: Any, run: Any) -> None:
        real(opts, run)
        run.affected.regenerate = [path for path in run.affected.regenerate if path != "b.py"]
        run.affected.decay_only = ["b.py"]

    _add_function(root)
    _commit(root, "c1")
    before = _freshness(root)
    assert before["file_page:b.py"] == "fresh"
    with monkeypatch.context() as patch:
        patch.setattr(command, "_plan_pages", plan)
        _stopped_update(root, patch)
    stopped = _freshness(root)
    assert stopped["file_page:b.py"] == "stale"
    # As a finished run does, with the pages that summarise the file.
    lagging = {page for page in before if stopped[page] != "fresh"}
    assert lagging > {"file_page:a.py", "file_page:b.py"}, stopped


def test_an_index_only_update_leaves_the_pages_to_the_next_docs_run(repo, monkeypatch) -> None:
    root, first = repo
    (root / "notes.md").write_text("# Notes\n\nThe first text.\n", encoding="utf-8")
    _add_function(root)
    _commit(root, "c1")
    _stopped_update(root, monkeypatch)
    _git(root, "reset", "-q", "--hard", first)

    index = CliRunner().invoke(cli, ["update", str(root), "--index-only", "--no-workspace"])
    release_update_lock(root)

    assert index.exit_code == 0, index.output
    assert _symbols(root) == {"alpha", "beta"}
    again = CliRunner().invoke(cli, ["update", str(root), "--index-only", "--no-workspace"])
    release_update_lock(root)
    assert "up to date" in again.output.lower()
    _finished_update(root)
    assert _freshness(root)["file_page:a.py"] == "fresh"
    assert "file_page:notes.md" not in _readable_pages(root)


def test_a_retried_rename_keeps_the_redirect_of_the_old_page(repo, monkeypatch) -> None:
    root, _first = repo
    _git(root, "mv", "b.py", "moved.py")
    _commit(root, "c1")
    _stopped_update(root, monkeypatch)
    _finished_update(root)

    ((meta,),) = _rows(root, "SELECT metadata_json FROM wiki_pages WHERE id = 'file_page:b.py'")
    assert json.loads(meta)["successor_paths"] == ["moved.py"]


def test_a_run_planned_before_another_one_stopped_writes_nothing(repo, monkeypatch) -> None:
    """Its older state would otherwise be saved over the record of what is indexed."""
    root, _first = repo
    original = (root / "a.py").read_text(encoding="utf-8")
    _git(root, "commit", "-q", "--allow-empty", "-m", "empty")
    real, taken = command._acquire_update_lock, []

    def acquire(run: Any) -> Any:
        if not taken:
            taken.append(True)
            _add_function(root)
            _stopped_update(root, monkeypatch, "--working-tree")
        return real(run)

    with monkeypatch.context() as patch:
        patch.setattr(command, "_acquire_update_lock", acquire)
        late = _update(root, "--provider", "mock")
    assert late.exit_code == 0, late.output
    assert "Nothing was written" in late.output
    assert "index_ahead" in _state(root)

    (root / "a.py").write_text(original, encoding="utf-8")
    _finished_update(root)
    assert _symbols(root) == {"alpha", "beta"}


def test_a_run_planned_before_another_one_finished_goes_on(repo, monkeypatch) -> None:
    root, _ = repo
    _add_function(root)
    middle = _commit(root, "c1")
    _stopped_update(root, monkeypatch)
    (root / "late.py").write_text("def late():\n    return 1\n", encoding="utf-8")
    head = _commit(root, "c2")
    real = command._acquire_update_lock
    waiting = [True]

    def acquire(run: Any) -> Any:
        if waiting:
            waiting.clear()
            _git(root, "checkout", "-q", middle)
            _finished_update(root)
            _git(root, "checkout", "-q", head)
        return real(run)

    monkeypatch.setattr(command, "_acquire_update_lock", acquire)
    _finished_update(root)

    assert "late" in _symbols(root)
    assert _state(root)["last_docs_commit"] == head


def test_an_undone_page_setting_does_not_rewrite_the_wiki(tmp_path) -> None:
    from repowise.cli.commands.update_cmd.config_changes import classify_config_changes
    from repowise.cli.helpers import config_fingerprint
    from repowise.core.pipeline.index_ahead import read_index_ahead, record_index_ahead
    from repowise.core.repo_config import config_dependency_fingerprints

    (tmp_path / ".repowise").mkdir()
    (tmp_path / ".repowise" / "config.yaml").write_text("{}", encoding="utf-8")

    def changes(stopped_with: dict[str, Any]) -> Any:
        state: dict[str, Any] = {
            "config_fingerprint": config_fingerprint(tmp_path),
            "config_dependency_fingerprints": config_dependency_fingerprints(tmp_path, config={}),
        }
        record_index_ahead(state, [], config_dependency_fingerprints(tmp_path, config=stopped_with))
        return classify_config_changes(tmp_path, state, {}, read_index_ahead(state, docs=True))

    language = changes({"language": "fr"})
    assert not (language.changed or language.generation_changed)
    scope = changes({"exclude_patterns": ["b.py"]})
    assert scope.changed and scope.traversal_changed and scope.rebuild_required
    assert scope.generation_changed


def test_init_drops_the_record(repo, monkeypatch) -> None:
    root, _first = repo
    _add_function(root)
    _commit(root, "c1")
    _stopped_update(root, monkeypatch)

    result = CliRunner().invoke(cli, ["init", str(root), "--provider", "mock", "--yes", "--force"])
    release_update_lock(root)

    assert result.exit_code == 0, result.output
    assert "index_ahead" not in _state(root)


def test_a_workspace_retries_a_member_whose_docs_run_stopped(repo, monkeypatch) -> None:
    from repowise.cli.commands.update_cmd.workspace import _repo_staleness, _wants_docs_update

    root, _first = repo
    # A file nothing had a page for: no stale page says the member owes work.
    (root / "alone.py").write_text("def delta():\n    return 4\n", encoding="utf-8")
    head = _commit(root, "c1")
    _stopped_update(root, monkeypatch)
    with closing(sqlite3.connect(root / ".repowise" / "wiki.db")) as conn, conn:
        conn.execute("UPDATE wiki_pages SET freshness_status = 'fresh'")

    member = _repo_staleness(root, head, False)

    assert member.is_stale
    # The fast path reads only the commit range, which is empty here.
    assert _wants_docs_update(member.state, index_only=True, docs_flag=None)
    _finished_update(root)
    assert not _repo_staleness(root, head, False).is_stale


def test_a_state_without_the_record_is_not_ahead() -> None:
    from repowise.core.pipeline.index_ahead import read_index_ahead

    assert read_index_ahead({"last_sync_commit": "abc"}, docs=True) is None


@pytest.mark.parametrize(
    "damage", ["text", {}, {"paths": None}, {"paths": [1], "config": {"a": "b"}}]
)
def test_a_damaged_record_re_reads_every_file(repo, monkeypatch, damage) -> None:
    root, first = repo
    _add_function(root)
    _commit(root, "c1")
    _stopped_update(root, monkeypatch)
    _git(root, "reset", "-q", "--hard", first)
    state = _state(root)
    state["index_ahead"] = damage
    (root / ".repowise" / "state.json").write_text(json.dumps(state), encoding="utf-8")

    _finished_update(root)

    assert _symbols(root) == {"alpha", "beta"}


def test_two_stopped_runs_keep_the_files_and_settings_of_both() -> None:
    from repowise.core.ingestion.change_detector import FileDiff
    from repowise.core.pipeline.index_ahead import read_index_ahead, record_index_ahead

    state: dict[str, Any] = {}
    record_index_ahead(
        state, [FileDiff("new.py", "renamed", "old.py", None, None, None)], {"traversal": "x"}
    )
    record_index_ahead(
        state, [FileDiff("c.py", "modified", None, None, None, None)], {"traversal": "y"}
    )

    ahead = read_index_ahead(state, docs=False)
    assert ahead is not None
    assert ahead.paths == ["c.py", "new.py", "old.py"]
    # Neither x nor y may read as what the index holds.
    assert ahead.config == {"traversal": ""}


def test_a_page_whose_generation_failed_stays_stale(repo, monkeypatch) -> None:
    from repowise.core.generation.page_generator.core import PageGenerator

    root, _first = repo
    _add_function(root)
    (root / "b.py").write_text(
        "from a import alpha\n\n\ndef beta():\n    return alpha() + 2\n", encoding="utf-8"
    )
    head = _commit(root, "c1")
    real = PageGenerator._render_file_page

    async def render(self: Any, parsed: Any, ctx: Any) -> Any:
        if parsed.file_info.path == "b.py":
            raise RuntimeError("cannot render this file")
        return await real(self, parsed, ctx)

    with monkeypatch.context() as patch:
        patch.setattr(PageGenerator, "_render_file_page", render)
        done = _update(root, "--provider", "mock")
    assert done.exit_code == 0, done.output
    pages = _freshness(root)
    assert (pages["file_page:a.py"], pages["file_page:b.py"]) == ("fresh", "stale")
    assert _state(root)["last_docs_commit"] == head

    # The next commit's update writes it, whatever that commit touches.
    (root / "d.py").write_text("def epsilon():\n    return 5\n", encoding="utf-8")
    _commit(root, "c2")
    assert _update(root, "--provider", "mock").exit_code == 0
    assert _freshness(root)["file_page:b.py"] == "fresh"


def test_a_docs_run_never_puts_the_previous_commit_back(repo, monkeypatch) -> None:
    root, first = repo
    _add_function(root)
    head = _commit(root, "c1")
    seen: list[tuple] = []
    real = command._finish_outcome

    def finish(*args: Any, **kwargs: Any) -> Any:
        stored = _rows(root, "SELECT head_commit FROM repositories")[0][0]
        seen.append((_state(root)["last_sync_commit"], _state(root)["last_docs_commit"], stored))
        return real(*args, **kwargs)

    monkeypatch.setattr(command, "_finish_outcome", finish)
    assert _update(root, "--provider", "mock").exit_code == 0

    assert seen == [(head, first, head)]
    runs = _rows(root, "SELECT commit_sha FROM snapshot_runs ORDER BY taken_at")
    assert runs[-1] == (head,)


def test_the_index_is_readable_when_the_first_page_starts(repo, monkeypatch) -> None:
    import repowise.core.pipeline.commit_health as commit_health

    root, _first = repo
    _add_function(root)
    head = _commit(root, "c1")
    layers = _rows(root, "SELECT * FROM knowledge_graph_layers")
    snapshots = _snapshots(root)
    was = _freshness(root)
    seen: dict[str, Any] = {}
    events: list[str] = []
    real_scan = commit_health.refresh_commit_health_after_update

    async def scan(*args: Any, **kwargs: Any) -> Any:
        events.append("scan")
        return await real_scan(*args, **kwargs)

    def look() -> None:
        events.append("pages")
        now = _freshness(root)
        seen.update(
            symbols=_symbols(root),
            sync=_state(root)["last_sync_commit"],
            snapshots=_snapshots(root),
            stale={page for page in now if now[page] == "stale" and was.get(page) != "stale"},
            layers=_rows(root, "SELECT * FROM knowledge_graph_layers"),
        )

    monkeypatch.setattr(commit_health, "refresh_commit_health_after_update", scan)
    _when_pages_start(monkeypatch, look)
    done = _update(root, "--provider", "mock")

    assert done.exit_code == 0, done.output
    assert "gamma" in seen["symbols"]
    assert seen["sync"] == head
    # Only what this run rewrites is stale meanwhile.
    assert seen["stale"] <= {"file_page:a.py", "file_page:b.py"}
    assert "file_page:a.py" in seen["stale"]
    # The enriched knowledge graph is not replaced by the raw one.
    assert seen["layers"] == layers
    # Scored once, in the index write.
    assert seen["snapshots"] == _snapshots(root) == snapshots + 1
    # The scan would compete with the page writes.
    assert events == ["pages", "scan"]
    assert _state(root)["phase_timings"]["run"] > 0
    assert _state(root)["phase_cpu_seconds"]["run"] > 0
    assert _state(root)["pages_rendered"] > 0


def test_a_failed_index_step_is_marked_before_the_pages_and_stays_marked(repo, monkeypatch) -> None:
    import repowise.core.pipeline.persist as persist

    root, first = repo
    _add_function(root)
    head = _commit(root, "c1")
    marker = {"from_commit": first, "steps": ["Symbol persist"]}
    seen: list[Any] = []

    async def boom(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("disk full")

    monkeypatch.setattr(persist, "persist_incremental_symbols", boom)
    _when_pages_start(monkeypatch, lambda: seen.append(_state(root).get("pending_repair")))
    done = _update(root, "--provider", "mock")

    assert done.exit_code == 0, done.output
    assert seen == [marker]
    state = _state(root)
    assert state["pending_repair"] == marker
    assert state["last_docs_commit"] == head


def _failed_symbols(
    root: Path, monkeypatch, *args: str, step: str = "persist.persist_incremental_symbols"
) -> None:
    async def boom(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(f"repowise.core.pipeline.{step}", boom)
        done = _update(root, "--provider", "mock", *args)
    assert done.exit_code == 0, done.output
    assert "pending_repair" in _state(root)


def test_the_next_docs_update_repairs_what_an_earlier_one_did_not_store(repo, monkeypatch) -> None:
    root, _first = repo
    _add_function(root)
    _commit(root, "c1")
    _failed_symbols(root, monkeypatch)
    assert "gamma" not in _symbols(root)

    # Does not touch the file whose symbols are owed.
    (root / "b.py").write_text("def beta():\n    return 5\n", encoding="utf-8")
    _commit(root, "c2")
    done = _update(root, "--provider", "mock")

    assert done.exit_code == 0, done.output
    assert "gamma" in _symbols(root)
    assert "pending_repair" not in _state(root)


def _unfinished(root: Path) -> list[Any]:
    """What ``status`` and ``doctor`` say of an update that could not store everything."""
    args = ["status", str(root), "--no-workspace", "--format", "json"]
    status = CliRunner().invoke(cli, args)
    assert status.exit_code == 0, status.output
    rows = {row.id: (row.level, row.detail, row.fix) for row in collect_repo_checks(root)}
    return [json.loads(status.output)["unfinished_update"], rows.get("unfinished-update")]


def test_status_and_doctor_name_a_repair_until_their_command_ran(repo, monkeypatch) -> None:
    root, _first = repo
    assert _unfinished(root) == [None, None]
    _add_function(root)
    _commit(root, "c1")
    _failed_symbols(root, monkeypatch)
    monkeypatch.chdir(root)
    command = "repowise update --index-only"
    line = (
        "An earlier update could not store everything (Symbol persist). "
        f"`{command}` settles it."
    )
    assert _unfinished(root) == [line, ("warn", line, command)]
    table = CliRunner().invoke(cli, ["status", str(root), "--no-workspace"], terminal_width=400)
    assert "Unfinished update" in table.output

    done = CliRunner().invoke(cli, [*command.split()[1:], str(root), "--no-workspace"])
    release_update_lock(root)
    assert done.exit_code == 0, done.output
    assert "gamma" in _symbols(root)
    assert _unfinished(root) == [None, None]


def test_a_repair_no_update_can_redo_is_named_no_longer(repo, monkeypatch) -> None:
    from repowise.core.pipeline.incremental import repair

    root, _first = repo
    _add_function(root)
    _commit(root, "c1")
    _failed_symbols(root, monkeypatch)
    given_up = lambda _repo, _state, base, _head: (base, "the range has grown")  # noqa: E731
    monkeypatch.setattr(repair, "resolve_repair_base", given_up)
    done = _update(root, "--index-only")
    assert "Dropping the pending repair" in done.output
    assert _unfinished(root) == [None, None]


def test_an_init_leaves_no_earlier_repair(repo, monkeypatch) -> None:
    root, _first = repo
    _add_function(root)
    _commit(root, "c1")
    _failed_symbols(root, monkeypatch)
    args = ["init", str(root), "--provider", "mock", "--yes", "--force"]
    result = CliRunner().invoke(cli, args)
    release_update_lock(root)
    assert result.exit_code == 0, result.output
    assert "pending_repair" not in _state(root)


def test_the_owed_repair_is_settled_after_a_reset_to_its_commit(repo) -> None:
    root, _first = repo
    _add_function(root)
    _commit(root, "c1")
    assert _update(root, "--index-only").exit_code == 0
    assert "gamma" in _symbols(root)
    marker = {"from_commit": _git(root, "rev-parse", "HEAD~1"), "steps": ["Git persist"]}
    state = json.dumps({**_state(root), "pending_repair": marker})
    (root / ".repowise" / "state.json").write_text(state, encoding="utf-8")
    _git(root, "reset", "-q", "--hard", "HEAD~1")
    done = _update(root, "--index-only")
    assert done.exit_code == 0, done.output
    assert "gamma" not in _symbols(root)
    assert _unfinished(root) == [None, None]


def test_the_command_status_names_is_for_that_repo(repo, monkeypatch) -> None:
    from repowise.core.workspace import RepoEntry, WorkspaceConfig
    from repowise.core.workspace.members import quoted_path

    root, _first = repo
    _add_function(root)
    _commit(root, "c1")
    _failed_symbols(root, monkeypatch)
    entry = RepoEntry(path=root.name, alias="api", is_primary=True)
    WorkspaceConfig(repos=[entry], default_repo="api").save(root.parent)
    monkeypatch.chdir(root.parent)
    status = CliRunner().invoke(cli, ["status", "--workspace", "--format", "json"])
    assert status.exit_code == 0, status.output
    [member] = json.loads(status.output[status.output.index("{") :])["repos"]
    command = member["unfinished_update"].split("`")[1]
    assert command == f"repowise update {quoted_path(root)} --index-only"
    doctor = CliRunner().invoke(cli, ["doctor", "--workspace", "--format", "json"])
    checks = json.loads(doctor.output[doctor.output.index("{") :])["checks"]
    assert [c["fix"] for c in checks if c["id"] == "unfinished-update"] == [command]
    done = CliRunner().invoke(cli, ["update", "--repo", "api", "--index-only"])
    release_update_lock(root)
    assert done.exit_code == 0, done.output
    assert "gamma" in _symbols(root)
    assert "pending_repair" not in _state(root)


def test_the_workspace_update_says_which_repair_it_gave_up(repo, monkeypatch) -> None:
    from repowise.core.workspace import RepoEntry, WorkspaceConfig
    from repowise.core.workspace.members import quoted_path

    root, _first = repo
    _add_function(root)
    _commit(root, "c1")
    _failed_symbols(root, monkeypatch)
    # A rebase leaves the recorded commit outside the history of the new HEAD.
    _git(root, "checkout", "-q", "--orphan", "rebased")
    _commit(root, "rewritten")
    state = _state(root)
    state["last_sync_commit"] = _git(root, "rev-parse", "HEAD").strip()
    (root / ".repowise" / "state.json").write_text(json.dumps(state), encoding="utf-8")
    entry = RepoEntry(path=root.name, alias="api", is_primary=True)
    WorkspaceConfig(repos=[entry], default_repo="api").save(root.parent)
    monkeypatch.chdir(root.parent)
    done = CliRunner().invoke(cli, ["update", "--repo", "api", "--index-only"])
    release_update_lock(root)
    assert done.exit_code == 0, done.output
    said = "".join(done.output.split())
    assert "isnotanancestor" in said
    assert f"{quoted_path(root)}--force`torebuildtheindex" in said
    assert "pending_repair" not in _state(root)


@pytest.mark.parametrize("empty_commit", [False, True])
def test_an_update_without_a_changed_file_leaves_the_repair(
    repo, monkeypatch, empty_commit
) -> None:
    root, _first = repo
    _add_function(root)
    _commit(root, "c1")
    _failed_symbols(root, monkeypatch)
    marker = _state(root)["pending_repair"]
    if empty_commit:
        _git(root, "commit", "-q", "--allow-empty", "-m", "c2")
    done = _update(root, "--provider", "mock")

    assert done.exit_code == 0, done.output
    assert _state(root)["pending_repair"] == marker


def test_a_repair_re_reads_a_file_that_went_back_since_the_pages(repo, monkeypatch) -> None:
    """The pages know the file as the failed update left it, the marker as it was before."""
    root, _first = repo
    before = (root / "a.py").read_text(encoding="utf-8")
    _add_function(root)
    _commit(root, "c1")
    _failed_symbols(root, monkeypatch, step="persist.persist_incremental_security_findings")
    assert "gamma" in _symbols(root)
    (root / "a.py").write_text(before, encoding="utf-8")
    _commit(root, "c2")
    _failed_symbols(root, monkeypatch, "--index-only")
    assert "gamma" in _symbols(root)
    (root / "b.py").write_text("def beta():\n    return 5\n", encoding="utf-8")
    _commit(root, "c3")
    done = _update(root, "--provider", "mock")

    assert done.exit_code == 0, done.output
    assert "gamma" not in _symbols(root)


def test_a_step_that_keeps_failing_asks_the_model_nothing_again(repo, monkeypatch) -> None:
    from repowise.core.providers.llm.mock import MockProvider

    root, _first = repo
    config = root / ".repowise" / "config.yaml"
    sources = "sources: {inline_marker: {enabled: true, llm: true}}"
    config.write_text(
        f"{config.read_text(encoding='utf-8')}\ndecisions: {{update_mining: true, {sources}}}\n",
        encoding="utf-8",
    )
    done = _update(root, "--provider", "mock")
    assert done.exit_code == 0, done.output

    prompts: list[str] = []
    real = MockProvider.generate

    async def generate(self, system_prompt: str, user_prompt: str, **kwargs: Any) -> Any:
        prompts.append(user_prompt)
        return await real(self, system_prompt, user_prompt, **kwargs)

    monkeypatch.setattr(MockProvider, "generate", generate)
    asked = []
    for name, text in (
        ("ledger.py", "# WHY: the ledger closes before noon\nCLOSED = 1\n"),
        ("other.py", "# WHY: two is enough\nOTHER = 2\n"),
        ("third.py", "# WHY: three is a crowd\nTHIRD = 3\n"),
    ):
        (root / name).write_text(text, encoding="utf-8")
        _commit(root, name)
        prompts.clear()
        _failed_symbols(root, monkeypatch)
        marked = [prompt for prompt in prompts if "Marker (WHY)" in prompt]
        asked.append([n for n in ("ledger.py", "other.py", "third.py") if n in "".join(marked)])
        assert name == "ledger.py" or not any("closes before noon" in p for p in prompts)

    assert asked == [["ledger.py"], ["other.py"], ["third.py"]]


def test_a_docs_update_from_an_older_commit_repairs_an_edit_that_came_and_went(
    repo, monkeypatch
) -> None:
    root, first = repo
    before = (root / "a.py").read_text(encoding="utf-8")
    _add_function(root)
    _commit(root, "c1")
    done = CliRunner().invoke(cli, ["update", str(root), "--index-only", "--no-workspace"])
    release_update_lock(root)
    assert done.exit_code == 0, done.output
    assert _state(root)["last_docs_commit"] == first
    (root / "a.py").write_text(before, encoding="utf-8")
    _commit(root, "c2")
    _failed_symbols(root, monkeypatch, "--index-only")
    assert "gamma" in _symbols(root)
    (root / "b.py").write_text("def beta():\n    return 5\n", encoding="utf-8")
    _commit(root, "c3")

    done = _update(root, "--provider", "mock")

    assert done.exit_code == 0, done.output
    assert "gamma" not in _symbols(root)
    assert "pending_repair" not in _state(root)


def test_a_missing_provider_does_not_cost_the_index(repo, monkeypatch) -> None:
    root, first = repo
    _add_function(root)
    head = _commit(root, "c1")

    def no_key(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("no API key")

    monkeypatch.setattr(command, "resolve_provider_or_prompt", no_key)

    assert _update(root).exit_code != 0

    assert "gamma" in _symbols(root)
    state = _state(root)
    assert (state["last_sync_commit"], state["last_docs_commit"]) == (head, first)


def test_a_stopped_run_without_git_reads_the_same_files_again(tmp_path, monkeypatch) -> None:
    root = _folder_without_git(tmp_path, monkeypatch)
    baseline = root / ".repowise" / "content_baseline.json"
    before = baseline.read_text(encoding="utf-8")
    _add_function(root)
    with monkeypatch.context() as patch:
        _when_pages_start(patch, _stop)
        assert _update(root, "--provider", "mock").exit_code != 0

    assert "gamma" in _symbols(root)
    assert baseline.read_text(encoding="utf-8") == before
    assert _state(root)["last_sync_commit"] is None

    done = _update(root, "--provider", "mock")

    assert done.exit_code == 0, done.output
    assert "Already up to date" not in done.output
    assert _freshness(root)["file_page:a.py"] == "fresh"
    assert baseline.read_text(encoding="utf-8") != before


async def test_a_planned_page_nobody_wrote_is_fresh_again(tmp_path) -> None:
    from tests.unit._docs_update import write_docs_update
    from tests.unit.cli.test_update_persist_reliability import _page, _seed_pages

    (tmp_path / ".repowise").mkdir()
    await _seed_pages(tmp_path, "repo", ["file_page:a.py", "file_page:b.py"])

    await write_docs_update(
        repo_path=tmp_path,
        repo_name="repo",
        rewritten_paths=["a.py", "b.py"],
        generated_pages=[_page("file_page:a.py")],
        file_diffs=[],
        git_meta_map={},
        dead_code_report=None,
        partial_health_report=None,
        graph_builder=None,
        degraded=[],
    )

    assert _freshness(tmp_path) == {"file_page:a.py": "fresh", "file_page:b.py": "fresh"}


@pytest.mark.parametrize("mode", [["--provider", "mock"], ["--index-only"]])
def test_update_sees_checkout_change_during_init(tmp_path, monkeypatch, mode):
    from repowise.cli.commands.init_cmd import command as init_command

    root = tmp_path / "repo"
    _write_sources(root)
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "t@example.com")
    _git(root, "config", "user.name", "T")
    before = _commit(root, "before")
    (root / "b.py").write_text("def replacement():\n    return 2\n", encoding="utf-8")
    after = _commit(root, "after")
    _git(root, "checkout", "-q", "--detach", before)
    index = init_command.index_repository

    def switch_after_indexing(run):
        index(run)
        _git(root, "checkout", "-q", "--detach", after)

    monkeypatch.setattr(init_command, "index_repository", switch_after_indexing)
    result = CliRunner().invoke(
        cli, ["init", str(root), "--yes", "--no-editor-setup", "--no-workspace", *mode]
    )
    assert result.exit_code == 0, result.output
    assert "beta" in _symbols(root)
    assert _state(root)["last_sync_commit"] == before
    update = _update(root, "--provider", "mock")
    assert update.exit_code == 0, update.output
    assert _state(root)["last_sync_commit"] == after
    assert "replacement" in _symbols(root)
    assert "beta" not in _symbols(root)
