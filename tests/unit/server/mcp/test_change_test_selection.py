"""get_change_risk and get_risk name the tests ``repowise impacted-tests`` selects.

Each case is a change the agent tools used to answer from their own shallow
walk, and got wrong: tests that run with every subset were missing, a conftest
named two tests instead of every test under it, a manifest read as "no map",
a test-package ``__init__.py`` was listed as a test, runner wiring read as an
import in ``tests_to_update``, and a map measured at the base was matched on
the head's line numbers.
"""

from __future__ import annotations

import importlib
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

_NOW = datetime(2026, 7, 18, tzinfo=UTC)


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()


def _commit(repo: Path, files: dict[str, str], message: str) -> str:
    for relative_path, content in files.items():
        path = repo / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        _git(repo, "add", relative_path)
    _git(repo, "-c", "user.name=Dev", "-c", "user.email=dev@example.com", "commit", "-qm", message)
    return _git(repo, "rev-parse", "HEAD")


def _repo(tmp_path: Path, seed: dict[str, str]) -> tuple[Path, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    return repo, _commit(repo, seed, "chore: seed")


async def _index(
    engine,
    base: str,
    nodes: dict[str, bool | str],
    edges: list[tuple[str, str, str]] = (),
    coverage: list | None = None,
    measured_at: str | None = None,
):
    """An index built at *base* in *engine*: file nodes (``True`` test, ``str`` always-run reason), edges."""
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from repowise.core.persistence.crud import save_test_coverage
    from repowise.core.persistence.models import GraphEdge, GraphNode, Repository

    factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    async with factory() as s:
        s.add(
            Repository(
                id="repo1",
                name="repo",
                url="https://example.com/repo",
                local_path="/tmp/repo",
                default_branch="main",
                settings_json="{}",
                head_commit=base,
                created_at=_NOW,
                updated_at=_NOW,
            )
        )
        await s.flush()  # the store enforces foreign keys; the repository row goes first
        for path, kind in nodes.items():
            s.add(
                GraphNode(
                    repository_id="repo1",
                    node_id=path,
                    node_type="file",
                    is_test=kind is not False,
                    # Stamped by the indexer: "" for an ordinary test.
                    always_run_reason=kind if isinstance(kind, str) else ("" if kind else None),
                )
            )
        for source, target, edge_type in edges:
            s.add(
                GraphEdge(
                    repository_id="repo1",
                    source_node_id=source,
                    target_node_id=target,
                    edge_type=edge_type,
                )
            )
        await s.flush()
        if coverage:
            await save_test_coverage(
                s, "repo1", coverage, source_format="coverage.py", ingested_commit_sha=measured_at
            )
        await s.commit()
    return factory


def _tc(test_id: str, source_file: str, covered_lines: list[int]):
    from repowise.core.analysis.health.coverage import TestCoverage

    return TestCoverage(
        test_id=test_id,
        file_path=source_file,
        covered_lines=covered_lines,
        source_format="coverage.py",
        test_file=test_id.split("::", 1)[0],
    )


async def _change_risk(monkeypatch, repo: Path, factory, **filters) -> dict:
    module = importlib.import_module("repowise.server.mcp_server.tool_change_risk")

    async def _context(_: str | None) -> SimpleNamespace:
        return SimpleNamespace(path=str(repo), session_factory=factory)

    monkeypatch.setattr(module, "_resolve_repo_context", _context)
    return await module.get_change_risk("HEAD", baseline=0, include=["tests"], **filters)


async def _risk_directive(monkeypatch, repo: Path, factory, changed: list[str]) -> dict:
    import repowise.server.mcp_server as mcp_mod
    from repowise.server.mcp_server.tool_risk.get_risk import get_risk

    monkeypatch.setattr(mcp_mod, "_session_factory", factory)
    monkeypatch.setattr(mcp_mod, "_repo_path", str(repo))
    return (await get_risk(changed_files=changed))["directive"]


_STATUS = {
    "src/status.py": "def status():\n    return 1\n",
    "tests/test_status.py": "from src.status import status\n",
    "tests/test_walks.py": "import pathlib\n",
}


@pytest.mark.asyncio
async def test_a_test_that_runs_with_every_subset_is_named(engine, tmp_path, monkeypatch) -> None:
    repo, base = _repo(tmp_path, _STATUS)
    _commit(repo, {"src/status.py": "def status():\n    return 2\n"}, "fix: status")
    factory = await _index(
        engine,
        base,
        {
            "src/status.py": False,
            "tests/test_status.py": True,
            "tests/test_walks.py": "it lists and reads files under a source directory",
        },
        [("tests/test_status.py", "src/status.py", "imports")],
    )

    it = (await _change_risk(monkeypatch, repo, factory))["impacted_tests"]

    assert it["status"] == "selected"
    assert it["run_all"] is False
    # It runs, and is counted, but is never listed as a test of the change.
    assert it["tests_to_run"] == ["tests/test_status.py"]
    assert "tests/test_walks.py" not in it["why"]
    assert it["total"] == 2 and it["always_run_total"] == 1
    assert "1 of them because they run with every subset (not listed)" in it["summary"]
    assert it["basis_by_file"] == {"src/status.py": "import-graph"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "filters",
    [
        {},
        {"exclude_patterns": ["docs/"]},
        {"extensions": [".py"]},
        {"include_paths": ["src/"]},
    ],
    ids=["none", "exclude_patterns", "extensions", "include_paths"],
)
async def test_change_risk_selects_tests_once_while_it_scores(
    engine, tmp_path, monkeypatch, filters
) -> None:
    """The selection starts beside the score, and the tests block joins it.

    The request's path filters narrow the score, not the tests block's change,
    so a filtered call shares the same selection.
    """
    import asyncio
    from collections import OrderedDict

    from repowise.server.mcp_server import _test_selection

    repo, base = _repo(tmp_path, {**_STATUS, "docs/notes.md": "one\n"})
    # The docs edit is what each filter drops from the score.
    _commit(
        repo,
        {"src/status.py": "def status():\n    return 2\n", "docs/notes.md": "two\n"},
        "fix: status",
    )
    factory = await _index(
        engine,
        base,
        {"src/status.py": False, "tests/test_status.py": True},
        [("tests/test_status.py", "src/status.py", "imports")],
    )
    runs: list[str] = []
    real = _test_selection._select_here

    async def _recording(*args, **kwargs):
        runs.append(args[2].label)
        return await real(*args, **kwargs)

    monkeypatch.setattr(_test_selection, "_select_here", _recording)
    monkeypatch.setattr(_test_selection, "_DONE", OrderedDict())
    tool = importlib.import_module("repowise.server.mcp_server.tool_change_risk.tool")
    real_score = tool._score_change
    during: list[bool] = []

    async def _slow_score(*args, **kwargs):
        for _ in range(500):
            if runs:
                break
            await asyncio.sleep(0.01)
        during.append(bool(runs))
        return await real_score(*args, **kwargs)

    monkeypatch.setattr(tool, "_score_change", _slow_score)

    it = (await _change_risk(monkeypatch, repo, factory, **filters))["impacted_tests"]

    assert it["status"] == "selected"
    assert "tests/test_status.py" in it["tests_to_run"]
    assert during == [True]
    assert len(runs) == 1


@pytest.mark.asyncio
async def test_a_change_that_only_deletes_lines_still_selects_its_tests(
    engine, tmp_path, monkeypatch
) -> None:
    two = {**_STATUS, "src/status.py": "def status():\n    x = 1\n    return 1\n"}
    repo, base = _repo(tmp_path, two)
    _commit(repo, {"src/status.py": _STATUS["src/status.py"]}, "fix: drop a line")
    nodes = {"src/status.py": False, "tests/test_status.py": True, "tests/test_walks.py": True}
    edges = [("tests/test_status.py", "src/status.py", "imports")]
    factory = await _index(engine, base, nodes, edges)
    it = (await _change_risk(monkeypatch, repo, factory))["impacted_tests"]
    assert (it["status"], it["run_all"]) == ("selected", False)
    assert it["tests_to_run"] == ["tests/test_status.py"]


@pytest.mark.asyncio
async def test_a_docs_only_change_needs_no_tests(engine, tmp_path, monkeypatch) -> None:
    repo, base = _repo(tmp_path, {**_STATUS, "README.md": "one\ntwo\n"})
    _commit(repo, {"README.md": "one\n"}, "docs: trim")
    nodes = {"src/status.py": False, "tests/test_status.py": True}
    factory = await _index(
        engine, base, nodes, [("tests/test_status.py", "src/status.py", "imports")]
    )
    it = (await _change_risk(monkeypatch, repo, factory))["impacted_tests"]
    assert (it["status"], it["run_all"], it["tests_to_run"]) == ("selected", False, []), it


@pytest.mark.asyncio
async def test_a_change_past_the_ceiling_runs_every_test_without_selecting(
    engine, tmp_path, monkeypatch
) -> None:
    """Past the ceiling the answer is "run every test" at once.

    Selecting from a change that wide spent the whole selection budget, and
    held the interpreter against the rest of the reply, before saying the same.
    """
    from repowise.core.analysis.change_health import service
    from repowise.server.mcp_server import _test_selection

    repo, base = _repo(tmp_path, _STATUS)
    _commit(
        repo,
        {"src/status.py": "def status():\n    return 2\n", "tests/test_status.py": "x = 1\n"},
        "fix: status",
    )
    factory = await _index(
        engine,
        base,
        {"src/status.py": False, "tests/test_status.py": True},
        [("tests/test_status.py", "src/status.py", "imports")],
    )

    started: list[str] = []
    real = _test_selection.select_change_tests

    async def _recording(*args, **kwargs):
        started.append(args[2].label)
        return await real(*args, **kwargs)

    # The head start reads it off the tool package, the tests block off its module.
    tool_pkg = importlib.import_module("repowise.server.mcp_server.tool_change_risk")
    monkeypatch.setattr(tool_pkg, "select_change_tests", _recording)
    monkeypatch.setattr(_test_selection, "select_change_tests", _recording)
    monkeypatch.setattr(service, "MAX_CHANGED_FILES", 1)

    it = (await _change_risk(monkeypatch, repo, factory))["impacted_tests"]

    assert it["status"] == "too_large"
    assert it["run_all"] is True
    assert "2 changed paths (a rename counts twice) exceed the 1-path ceiling" in it["summary"]
    assert started == []


@pytest.mark.asyncio
async def test_a_change_at_the_ceiling_is_still_selected_from(engine, tmp_path, monkeypatch) -> None:
    from repowise.core.analysis.change_health import service

    repo, base = _repo(tmp_path, _STATUS)
    _commit(
        repo,
        {"src/status.py": "def status():\n    return 2\n", "tests/test_status.py": "x = 1\n"},
        "fix: status",
    )
    factory = await _index(
        engine,
        base,
        {"src/status.py": False, "tests/test_status.py": True},
        [("tests/test_status.py", "src/status.py", "imports")],
    )
    monkeypatch.setattr(service, "MAX_CHANGED_FILES", 2)

    it = (await _change_risk(monkeypatch, repo, factory))["impacted_tests"]

    assert it["status"] != "too_large"


@pytest.mark.asyncio
async def test_a_conftest_change_runs_every_test_under_it(engine, tmp_path, monkeypatch) -> None:
    files = {
        "tests/conftest.py": "import pytest\n",
        "tests/test_a.py": "def test_a():\n    pass\n",
        "tests/sub/test_b.py": "def test_b():\n    pass\n",
        "src/a.py": "A = 1\n",
    }
    repo, base = _repo(tmp_path, files)
    _commit(repo, {"tests/conftest.py": "import pytest\n\nX = 1\n"}, "test: fixture")
    factory = await _index(
        engine,
        base,
        {
            "tests/conftest.py": True,
            "tests/test_a.py": True,
            "tests/sub/test_b.py": True,
            "src/a.py": False,
        },
        [("tests/test_a.py", "src/a.py", "imports"), ("tests/sub/test_b.py", "src/a.py", "imports")],
    )

    it = (await _change_risk(monkeypatch, repo, factory))["impacted_tests"]

    assert it["run_all"] is False
    assert sorted(it["tests_to_run"]) == ["tests/sub/test_b.py", "tests/test_a.py"]
    assert it["basis_by_file"] == {"tests/conftest.py": "conftest"}


@pytest.mark.asyncio
async def test_a_manifest_change_runs_everything_on_both_tools(engine, tmp_path, monkeypatch) -> None:
    repo, base = _repo(tmp_path, {**_STATUS, "package.json": "{}\n"})
    _commit(repo, {"package.json": '{"name": "x"}\n'}, "chore: manifest")
    nodes = {"src/status.py": False, "tests/test_status.py": True, "tests/test_walks.py": True}
    edges = [
        ("tests/test_status.py", "src/status.py", "imports"),
        ("tests/test_walks.py", "src/status.py", "imports"),
    ]
    factory = await _index(engine, base, nodes, edges)

    result = await _change_risk(monkeypatch, repo, factory)
    it = result["impacted_tests"]
    assert it["status"] == "run_all"
    assert it["reasons"][0].startswith("package.json changed:")
    assert it["tests_to_run"] == []
    assert result["directive"]["next_actions"][-1] == "Run every test: see impacted_tests."
    assert result["impacted_tests"]["reasons"][0].startswith("package.json")

    directive = await _risk_directive(monkeypatch, repo, factory, ["package.json"])
    assert directive["tests_run_all"] is True
    assert directive["tests_run_all_reasons"][0].startswith("package.json changed:")


@pytest.mark.asyncio
async def test_get_risk_never_lists_a_test_package_init_as_a_test(engine, tmp_path, monkeypatch) -> None:
    files = {
        "src/a.py": "A = 1\n",
        "tests/__init__.py": "from src import a\n",
        "tests/test_a.py": "def test_a():\n    pass\n",
    }
    repo, base = _repo(tmp_path, files)
    factory = await _index(
        engine,
        base,
        {"src/a.py": False, "tests/__init__.py": True, "tests/test_a.py": True},
        [("tests/__init__.py", "src/a.py", "imports"), ("tests/test_a.py", "src/a.py", "imports")],
    )

    directive = await _risk_directive(monkeypatch, repo, factory, ["src/a.py"])

    assert directive["tests_to_run"] == ["tests/test_a.py"]
    assert directive["tests_run_all"] is False
    assert directive["tests_to_run_why"] == {"tests/test_a.py": "src/a.py changed (import-graph)"}


@pytest.mark.asyncio
async def test_tests_to_update_reads_imports_not_runner_wiring(engine, tmp_path, monkeypatch) -> None:
    files = {
        "src/core.py": "C = 1\n",
        "tests/test_direct.py": "from src import core\n",
        "tests/test_wired.py": "def test_w():\n    pass\n",
    }
    repo, base = _repo(tmp_path, files)
    factory = await _index(
        engine,
        base,
        {"src/core.py": False, "tests/test_direct.py": True, "tests/test_wired.py": True},
        [
            ("tests/test_direct.py", "src/core.py", "imports"),
            # A setup file's wiring: every test it runs for, no import of its own.
            ("tests/test_wired.py", "src/core.py", "framework"),
        ],
    )

    directive = await _risk_directive(monkeypatch, repo, factory, ["src/core.py"])

    assert sorted(directive["tests_to_run"]) == ["tests/test_direct.py", "tests/test_wired.py"]
    assert directive["tests_to_update"] == [{"path": "tests/test_direct.py", "reason": "imports"}]


@pytest.mark.asyncio
async def test_a_map_measured_at_the_base_matches_the_old_lines(engine, tmp_path, monkeypatch) -> None:
    files = {
        "src/app.py": "a\nb\nc\nd\ne\nf\n",
        "tests/test_line2.py": "def test_2():\n    pass\n",
        "tests/test_line6.py": "def test_6():\n    pass\n",
        "tests/test_graph.py": "from src import app\n",
        "src/other.py": "O = 1\n",
    }
    repo, base = _repo(tmp_path, files)
    # Two lines inserted at the top and the old line 6 replaced: the head's
    # numbers (1, 2, 8) would hit the test of the untouched old line 2.
    _commit(repo, {"src/app.py": "n1\nn2\na\nb\nc\nd\ne\nF\n"}, "feat: app")
    factory = await _index(
        engine,
        base,
        {
            "src/app.py": False,
            "tests/test_line2.py": True,
            "tests/test_line6.py": True,
            "tests/test_graph.py": True,
            "src/other.py": False,
        },
        [
            # The covering tests reach the app only at run time.
            ("tests/test_line2.py", "src/other.py", "imports"),
            ("tests/test_line6.py", "src/other.py", "imports"),
            ("tests/test_graph.py", "src/app.py", "imports"),
        ],
        coverage=[
            _tc("tests/test_line2.py::test_2", "src/app.py", [2]),
            _tc("tests/test_line6.py::test_6", "src/app.py", [6]),
        ],
        measured_at=base,
    )

    it = (await _change_risk(monkeypatch, repo, factory))["impacted_tests"]

    assert it["basis"] == "measured"
    assert it["map_present"] is True
    assert "tests/test_line6.py::test_6" in it["tests_to_run"]
    assert "tests/test_line2.py::test_2" not in it["tests_to_run"]
    # Coverage adds to the graph's answer; it never replaces it.
    assert "tests/test_graph.py" in it["tests_to_run"]
    assert it["line_coverage"]["untested_changes"] == []
    assert [c["source_file"] for c in it["line_coverage"]["stale_test_candidates"]] == [
        "src/app.py"
    ]


@pytest.mark.asyncio
async def test_a_selection_over_its_time_budget_says_so(engine, tmp_path, monkeypatch) -> None:
    import asyncio

    from repowise.server.mcp_server import _test_selection

    async def _slow(*_a, **_k):
        await asyncio.sleep(1)

    monkeypatch.setattr(_test_selection, "SELECTION_TIMEOUT_SECONDS", 0.01)
    monkeypatch.setattr(_test_selection, "_select", _slow)
    repo, base = _repo(tmp_path, _STATUS)
    factory = await _index(engine, base, {"src/status.py": False})

    directive = await _risk_directive(monkeypatch, repo, factory, ["src/status.py"])

    assert directive["tests_to_run"] == []
    assert directive["tests_status"] == "timeout"
    assert "repowise impacted-tests" in directive["tests_status_reason"]


@pytest.mark.asyncio
async def test_a_path_nothing_knows_is_named_not_deleted_and_backslashes_are_paths(
    engine, tmp_path, monkeypatch
) -> None:
    repo, base = _repo(tmp_path, _STATUS)
    factory = await _index(
        engine,
        base,
        {"src/status.py": False, "tests/test_status.py": True, "tests/test_walks.py": True},
        [
            ("tests/test_status.py", "src/status.py", "imports"),
            ("tests/test_walks.py", "src/status.py", "imports"),
        ],
    )

    windows = await _risk_directive(monkeypatch, repo, factory, ["src\\status.py"])
    assert windows["tests_run_all"] is False
    assert sorted(windows["tests_to_run"]) == ["tests/test_status.py", "tests/test_walks.py"]
    assert "unresolved_files" not in windows

    # A path neither the checkout nor the index holds is not a deletion.
    unknown = await _risk_directive(monkeypatch, repo, factory, ["src/status.py", "src/nope.py"])
    assert unknown["unresolved_files"] == ["src/nope.py"]
    assert "1 changed path(s) are in neither this checkout nor its index" in unknown["summary"]
    assert unknown["tests_run_all"] is False
    assert sorted(unknown["tests_to_run"]) == ["tests/test_status.py", "tests/test_walks.py"]

    nothing = await _risk_directive(monkeypatch, repo, factory, ["src/nope.py"])
    assert nothing["unresolved_files"] == ["src/nope.py"]
    assert nothing["tests_run_all_reasons"][0] == (
        "None of the changed paths is in this checkout or its index."
    )

    # A file the index knows and the checkout lacks was deleted: its tests still run.
    (repo / "src" / "status.py").unlink()
    deleted = await _risk_directive(monkeypatch, repo, factory, ["src/status.py"])
    assert "unresolved_files" not in deleted
    assert sorted(deleted["tests_to_run"]) == ["tests/test_status.py", "tests/test_walks.py"]


def test_a_checkout_git_could_not_list_does_not_read_as_no_tests() -> None:
    from repowise.core.analysis.changed_lines import ChangeSet, FileDiff
    from repowise.core.analysis.test_collection import Checkout, Plan, empty_result, select
    from repowise.core.analysis.test_selection import TestSelectionConfig
    from repowise.core.pytest_roots import PytestRoots

    change = ChangeSet({"src/a.py": FileDiff(path="src/a.py")}, set(), "HEAD", None, None)
    result = empty_result(1)
    result.update(
        index_gap=[],
        placed_tests=set(),
        inferred=[{"source_file": "src/a.py", "test_file": "tests/test_a.py", "via": "import-graph"}],
    )
    empty = Checkout([], [], PytestRoots(), lambda _p: None, lambda _p: True)

    selection = select(change, result, TestSelectionConfig(), empty, Plan({}, {}, [], {}))

    assert selection.run_all is True
    assert any("git could not list" in r for r in selection.reasons)


@pytest.mark.asyncio
async def test_workspace_get_risk_selects_in_the_member_repository(engine, tmp_path, monkeypatch) -> None:
    """In a workspace the selection reads the aliased member's checkout and index."""
    import repowise.server.mcp_server as mcp_mod

    get_risk_mod = importlib.import_module("repowise.server.mcp_server.tool_risk.get_risk")

    repo, base = _repo(tmp_path, _STATUS)
    factory = await _index(
        engine,
        base,
        {"src/status.py": False, "tests/test_status.py": True},
        [("tests/test_status.py", "src/status.py", "imports")],
    )
    member = SimpleNamespace(alias="backend", path=repo, session_factory=factory)
    seen: list[str | None] = []

    async def _context(alias: str | None = None) -> SimpleNamespace:
        seen.append(alias)
        return member

    other = tmp_path / "elsewhere"
    other.mkdir()
    monkeypatch.setattr(mcp_mod, "_repo_path", str(other))
    monkeypatch.setattr(get_risk_mod, "_resolve_repo_context", _context)

    directive = (await get_risk_mod.get_risk(changed_files=["src/status.py"], repo="backend"))[
        "directive"
    ]

    assert seen == ["backend"]
    # test_walks.py is tracked there but not indexed, so it runs with every
    # subset: counted, not listed as a test of the change.
    assert directive["tests_to_run"] == ["tests/test_status.py"]
    assert directive["tests_always_run_total"] == 1
    assert directive["tests_run_all"] is False


@pytest.mark.asyncio
async def test_both_tools_list_tests_in_the_selections_run_order(engine, tmp_path, monkeypatch) -> None:
    import json

    from repowise.core.persistence.models import GitMetadata

    repo, base = _repo(tmp_path, {**_STATUS, "tests/test_z.py": "from src.status import status\n"})
    _commit(repo, {"src/status.py": "def status():\n    return 2\n"}, "fix: status")
    factory = await _index(
        engine,
        base,
        {"src/status.py": False, "tests/test_status.py": True, "tests/test_z.py": True},
        [
            ("tests/test_status.py", "src/status.py", "imports"),
            ("tests/test_z.py", "src/status.py", "imports"),
        ],
    )
    # History pairs tests/test_z.py with the changed file, so it leads its tier.
    partners = [{"file_path": "tests/test_z.py", "co_change_count": 3.0, "frequency": 3}]
    async with factory() as s:
        s.add(
            GitMetadata(
                repository_id="repo1",
                file_path="src/status.py",
                co_change_partners_json=json.dumps(partners),
            )
        )
        await s.commit()

    it = (await _change_risk(monkeypatch, repo, factory))["impacted_tests"]
    directive = await _risk_directive(monkeypatch, repo, factory, ["src/status.py"])

    # tests/test_walks.py imports nothing indexed, so it runs with every subset,
    # last, and is not listed.
    order = ["tests/test_z.py", "tests/test_status.py"]
    assert it["tests_to_run"] == order and list(it["why"]) == order
    assert directive["tests_to_run"] == order


@pytest.mark.asyncio
async def test_a_repeated_selection_is_reused_until_the_tree_or_index_moves(
    engine, tmp_path, monkeypatch
) -> None:
    import threading
    from collections import OrderedDict

    from sqlalchemy import update

    from repowise.core.persistence.models import Repository
    from repowise.server.mcp_server import _test_selection

    repo, base = _repo(tmp_path, _STATUS)
    factory = await _index(
        engine,
        base,
        {"src/status.py": False, "tests/test_status.py": True},
    )
    threads: list[int] = []
    real = _test_selection._select_here

    async def _recording(*args, **kwargs):
        threads.append(threading.get_ident())
        return await real(*args, **kwargs)

    monkeypatch.setattr(_test_selection, "_select_here", _recording)
    monkeypatch.setattr(_test_selection, "_DONE", OrderedDict())

    async def _select() -> tuple:
        change = _test_selection.files_change(repo, ["src/status.py"])
        return await _test_selection.select_change_tests(repo, factory, change)

    first = await _select()
    assert await _select() is first
    # The selection ran on a worker thread, off the server's loop.
    assert threads == [threads[0]] and threads[0] != threading.get_ident()

    (repo / "src" / "status.py").write_text("def status():\n    return 2\n", encoding="utf-8")
    dirty = await _select()
    assert dirty is not first and len(threads) == 2
    assert await _select() is dirty

    async with factory() as session:
        await session.execute(update(Repository).values(head_commit="moved"))
        await session.commit()
    assert await _select() is not dirty and len(threads) == 3


def _broad(*, run_all: bool = False) -> object:
    from repowise.core.analysis.test_selection import Selection

    suite = tuple(f"tests/test_{i}.py" for i in range(20))
    return Selection(
        run_all=run_all,
        reasons=("an index-gap reason",),
        tests=suite[:15],
        test_files=suite[:15],
        known_tests=suite,
    )


@pytest.mark.parametrize("gap", [["src/elsewhere.py"], []])
def test_a_lagging_index_that_fills_most_of_the_suite_reads_degraded(tmp_path, gap) -> None:
    from repowise.server.mcp_server._budget import OmissionCollector
    from repowise.server.mcp_server._test_selection import selection_block

    collector = OmissionCollector("get_change_risk", store_path=tmp_path / "omissions.db")
    block = selection_block(
        {"index_gap": gap}, _broad(), collector, limit=10, label="impacted_tests", detail=False
    )

    assert "why" not in block and "basis_by_file" not in block
    if gap:
        assert block["status"] == "degraded" and block["run_all"] is False
        assert "so 15 of 20 test files were selected, listed likeliest to fail first; run the whole" in block["summary"]
        # Most of the suite under a run-everything verdict: no tail is stored.
        assert collector.empty
    else:
        # Without a lag to explain it, get_change_risk says what get_risk says.
        assert block["status"] == "run_all" and block["run_all"] is True
        assert block["reasons"] == ["selection_covers_most_of_suite: 15 of 20 test files."]
        assert block["summary"].startswith(
            "Run every test: selection_covers_most_of_suite: 15 of 20 test files."
        )
        assert collector.empty


def test_a_run_all_list_holding_most_of_the_suite_stores_no_tail(tmp_path) -> None:
    from repowise.server.mcp_server._budget import OmissionCollector
    from repowise.server.mcp_server._test_selection import selection_block

    collector = OmissionCollector("get_change_risk", store_path=tmp_path / "omissions.db")
    block = selection_block({}, _broad(run_all=True), collector, limit=10, label="impacted_tests")

    assert block["status"] == "run_all" and block["truncated"] is True
    assert collector.empty
    # "First" names the listed head, never the selection's total.
    listed = len(block["tests_to_run"])
    assert block["total"] > listed
    assert block["summary"].endswith(f" Run these {listed} first.")


def _spread(*, run_all: bool = False) -> object:
    from repowise.core.analysis.test_selection import Selection

    suite = tuple(f"tests/test_{i}.py" for i in range(20))
    return Selection(
        run_all=run_all,
        reasons=("tests/conftest.py keeps every test under it",),
        tests=suite[:5],
        test_files=suite[:5],
        known_tests=suite,
        why=dict.fromkeys(suite[:5], "src/a.py changed (import-graph)"),
        broadcast=dict.fromkeys(suite[2:5], "tests/conftest.py"),
        import_closure={suite[1]: 3},
    )


def test_the_broadcast_and_import_closure_are_counted_apart_from_the_headline(tmp_path) -> None:
    from repowise.server.mcp_server._budget import OmissionCollector
    from repowise.server.mcp_server._test_selection import selection_block

    collector = OmissionCollector("get_change_risk", store_path=tmp_path / "omissions.db")
    block = selection_block({}, _spread(), collector, limit=10, label="impacted_tests")

    assert block["total"] == 1
    assert block["broadcast_total"] == 3 and block["import_closure_total"] == 1
    assert block["tests_to_run"] == ["tests/test_0.py"]
    assert block["summary"].startswith(
        "1 test(s) to run for this change (1 of 20 test files), listed likeliest to fail first."
    )
    assert "3 more test(s) must still run because a conftest" in block["summary"]
    assert "1 more test(s) must still run because they import the change" in block["summary"]
    # The tests counted apart are stored for recovery, not dropped.
    assert not collector.empty

    # A full run has no broadcast: every listed test is what to run first.
    full = selection_block({}, _spread(run_all=True), collector, limit=10, label="impacted_tests")
    assert full["total"] == 5 and "broadcast_total" not in full
    assert "import_closure_total" not in full


def test_an_agents_list_ends_with_tests_counted_apart_where_it_has_room(tmp_path) -> None:
    from repowise.core.analysis.test_selection import Selection
    from repowise.server.mcp_server._budget import OmissionCollector
    from repowise.server.mcp_server._test_selection import selection_block

    collector = OmissionCollector("get_change_risk", store_path=tmp_path / "omissions.db")
    suite = tuple(f"tests/test_{i:02}.py" for i in range(20))

    def block(held=5, reached=1, *, limit=10, direct=(), gap=False):
        """*held* tests of the suite: the *reached* ones, two of a conftest's, the rest by imports."""
        tests = suite[:held]
        chain = tests[reached + 2 :]
        selection = Selection(
            run_all=False,
            reasons=(),
            tests=tests,
            test_files=tests,
            known_tests=suite,
            why=dict.fromkeys(tests, "src/a.py changed (import-graph)"),
            broadcast=dict.fromkeys(tests[reached : reached + 2], "tests/conftest.py"),
            import_closure=dict.fromkeys(chain, 3),
        )
        result = {"index_gap": ["src/b.py"]} if gap else {}
        return selection_block(
            result, selection, collector, limit=limit, label="impacted_tests", direct=direct
        )

    got = block()
    # The reached test, those of the import chain, then the conftest's.
    assert got["tests_to_run"] == [suite[i] for i in (0, 3, 4, 1, 2)]
    assert got["total"] == 1 and got["truncated"] is False
    assert got["broadcast_total"] == 2 and got["import_closure_total"] == 2
    assert got["summary"].endswith(" The list ends with 4 of the tests that must still run.")
    assert "showing" not in got["summary"]
    none_reached = block(4, 0)
    assert none_reached["tests_to_run"] == [suite[i] for i in (2, 3, 0, 1)]
    assert none_reached["summary"].startswith("No test the change reaches directly.")
    assert "The list ends" not in block(limit=1)["summary"]

    # A reached test the head left out for its length comes before any of them.
    long = [f"{suite[0]}::test_{name * 40}" for name in "xy"]
    cut = block(8, 4, direct=long)
    assert cut["tests_to_run"][-7:] == [suite[i] for i in (1, 2, 3, 6, 7, 4, 5)]
    assert cut["truncated"] is False and "showing" not in cut["summary"]
    full = block(9, 6, direct=long, limit=4)
    assert not {*full["tests_to_run"]} & {*suite[6:9]} and full["truncated"] is True

    # Most of the suite: the count of what to run first is the list's own.
    share = block(12)
    assert share["run_all"] is True and len(set(share["tests_to_run"])) == 10
    assert share["summary"].startswith("Run these 10 first")
    stale = block(12, gap=True)
    assert stale["status"] == "degraded" and len(set(stale["tests_to_run"])) == 10
    assert "run the whole suite" in stale["summary"]


def test_get_risk_counts_the_broadcast_and_import_closure_apart(tmp_path) -> None:
    from repowise.server.mcp_server._budget import OmissionCollector
    from repowise.server.mcp_server.tool_risk.directives import ChangeTests, _tests_to_run
    from repowise.server.mcp_server.tool_risk.directives_pr import tests_summary

    collector = OmissionCollector("get_risk", store_path=tmp_path / "omissions.db")
    population, basis, fields = _tests_to_run(ChangeTests(selection=_spread()), collector)

    assert population == ["tests/test_0.py"]
    assert fields["tests_broadcast_total"] == 3
    assert fields["tests_import_closure_total"] == 1
    summary = tests_summary(len(population), basis, fields, {}, False, 10)
    assert "3 more test(s) must still run because a conftest" in summary
    assert "1 more test(s) must still run because they import the change" in summary


def test_only_a_named_commit_starts_a_selection_before_the_score() -> None:
    from repowise.server.mcp_server.tool_change_risk.impacted import _start_selection

    ctx = SimpleNamespace(path=".", session_factory=object())
    # Both read as uncommitted or staged work to git, never as the scored HEAD.
    assert _start_selection(ctx, None) is None
    assert _start_selection(ctx, "") is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "filters",
    [{}, {"exclude_patterns": ["docs/"]}],
    ids=["none", "exclude_patterns"],
)
async def test_change_risk_compares_health_once_while_it_scores(
    engine, tmp_path, monkeypatch, filters
) -> None:
    """A named change's health comparison starts beside the score, with the excludes it counts."""
    import asyncio

    repo, base = _repo(tmp_path, {**_STATUS, "docs/notes.md": "one\n", ".riskignore": "*.lock\n"})
    _commit(
        repo,
        {"src/status.py": "def status():\n    return 2\n", "docs/notes.md": "two\n"},
        "fix: status",
    )
    factory = await _index(engine, base, {"src/status.py": False, "tests/test_status.py": True})
    module = importlib.import_module("repowise.server.mcp_server.tool_change_risk")
    real_compare = module._compare_health
    compared: list[tuple] = []

    def _recording(repo_path, revspec, extensions, excludes, *rest):
        compared.append(tuple(excludes))
        return real_compare(repo_path, revspec, extensions, excludes, *rest)

    monkeypatch.setattr(module, "_compare_health", _recording)
    tool = importlib.import_module("repowise.server.mcp_server.tool_change_risk.tool")
    real_score = tool._score_change
    during: list[bool] = []
    counted: list[tuple] = []

    async def _slow_score(*args, **kwargs):
        for _ in range(500):
            if compared:
                break
            await asyncio.sleep(0.01)
        during.append(bool(compared))
        result, error = await real_score(*args, **kwargs)
        counted.append(tuple(result.riskignore_excludes + result.request_excludes))
        return result, error

    monkeypatch.setattr(tool, "_score_change", _slow_score)

    out = await _change_risk(monkeypatch, repo, factory, **filters)

    assert out["health_delta"]["status"]
    assert during == [True]
    assert compared == counted
    assert "*.lock" in compared[0]


@pytest.mark.asyncio
async def test_an_early_comparison_with_other_excludes_is_replaced(monkeypatch) -> None:
    import asyncio

    from repowise.server.mcp_server.tool_change_risk import tool

    async def _never(*_a):
        await asyncio.Event().wait()

    monkeypatch.setattr(tool, "_delta_with_index", _never)
    early = asyncio.get_running_loop().create_future()
    result = SimpleNamespace(riskignore_excludes=("a",), request_excludes=("b",))
    assert tool._delta_for((("a", "b"), early), None, "HEAD", None, result, (), {}) is early

    fresh = tool._delta_for((("a",), early), None, "HEAD", None, result, (), {})

    assert fresh is not early
    assert early.cancelled()
    fresh.cancel()


def _with_rule_tests(*, run_all: bool = False) -> object:
    from repowise.core.analysis.test_selection import Selection

    suite = ("tests/test_a.py", "tests/lens.test.ts", "tests/test_b.py")
    return Selection(
        run_all=run_all,
        reasons=("an index-gap reason",) if run_all else (),
        tests=suite,
        test_files=suite,
        known_tests=(*suite, *(f"tests/test_{i}.py" for i in range(10))),
        why={
            "tests/test_a.py": "src/a.py changed (call-graph)",
            "tests/lens.test.ts": "runs with every subset: it runs a prebuilt bundle",
            "tests/test_b.py": "src/a.py changed (import-graph)",
        },
    )


@pytest.mark.parametrize("run_all", [False, True])
def test_a_rule_selected_test_is_never_listed_as_a_test_of_the_change(tmp_path, run_all) -> None:
    from repowise.server.mcp_server._budget import OmissionCollector
    from repowise.server.mcp_server._test_selection import selection_block

    collector = OmissionCollector("get_change_risk", store_path=tmp_path / "omissions.db")
    block = selection_block(
        {}, _with_rule_tests(run_all=run_all), collector, limit=10, label="impacted_tests",
        direct=[],
    )

    assert block["tests_to_run"] == ["tests/test_a.py", "tests/test_b.py"]
    assert block["total"] == 3 and block["always_run_total"] == 1
    assert block["truncated"] is True and not collector.empty

    # The Review page and ``repowise risk`` build the command from the list:
    # without an agent head it is the whole run list, rule-selected tests too.
    review = selection_block(
        {}, _with_rule_tests(run_all=run_all), collector, limit=10, label="impacted_tests"
    )
    assert review["tests_to_run"] == ["tests/test_a.py", "tests/lens.test.ts", "tests/test_b.py"]
    assert review["truncated"] is False


def test_a_direct_selector_stands_for_its_file(tmp_path) -> None:
    from repowise.server.mcp_server._budget import OmissionCollector
    from repowise.server.mcp_server._test_selection import selection_block

    collector = OmissionCollector("get_change_risk", store_path=tmp_path / "omissions.db")
    block = selection_block(
        {},
        _with_rule_tests(),
        collector,
        limit=200,
        label="impacted_tests",
        direct=["tests/test_a.py::t"],
    )

    # The id stands for its file, which is not listed again; test_b.py takes
    # one of the places left.
    assert block["tests_to_run"] == ["tests/test_a.py::t", "tests/test_b.py"]
    assert block["truncated"] is True
    assert block["summary"].startswith("3 test(s) to run for this change")


def test_direct_test_links_lead_the_listed_tests(tmp_path) -> None:
    from repowise.server.mcp_server._budget import OmissionCollector
    from repowise.server.mcp_server._test_selection import selection_block

    collector = OmissionCollector("get_change_risk", store_path=tmp_path / "omissions.db")
    block = selection_block(
        {},
        _with_rule_tests(run_all=True),
        collector,
        limit=2,
        label="impacted_tests",
        direct=["tests/test_b.py::test_edit"],
    )

    # The test id leads, and the other reached test takes the place left.
    assert block["tests_to_run"] == ["tests/test_b.py::test_edit", "tests/test_a.py"]
    assert block["tests_to_run_kind"] == "test_id"
    assert block["total"] == 3 and block["truncated"] is True


def test_tests_the_change_edits_lead_without_crowding_out_direct_ones(tmp_path) -> None:
    from repowise.core.analysis.test_selection import Selection
    from repowise.server.mcp_server._budget import OmissionCollector
    from repowise.server.mcp_server._test_selection import selection_block

    edited = tuple(f"tests/test_e{i}.py" for i in range(4))
    suite = ("tests/test_a0.py", "tests/test_b0.py", *edited)
    selection = Selection(
        run_all=True,
        reasons=("an index-gap reason",),
        tests=suite,
        test_files=suite,
        basis={"src/a.py": "call-graph", **dict.fromkeys(edited, "changed-test")},
        why=dict.fromkeys(suite, "src/a.py changed (call-graph)"),
    )
    collector = OmissionCollector("get_change_risk", store_path=tmp_path / "omissions.db")
    block = selection_block(
        {}, selection, collector, limit=4, label="t",
        direct=["tests/test_e0.py::t", "tests/test_b0.py"],
    )

    # test_e0.py is listed whole, so the selector inside it is not repeated.
    assert block["tests_to_run"] == [*edited[:2], "tests/test_b0.py", edited[2]]
    assert block["run_all"] is True and block["reasons"] == ["an index-gap reason"]
    assert block["summary"] == "Run these 4 first, then every other test, here or in CI."


def test_a_selector_too_long_for_the_head_is_listed_as_its_file() -> None:
    from repowise.core.analysis.test_selection import Selection
    from repowise.server.mcp_server._test_selection import agent_head

    suite = ("tests/test_auth.py", "tests/test_login.py")
    selection = Selection(
        run_all=False,
        reasons=(),
        tests=suite,
        test_files=suite,
        basis={"src/a.py": "call-graph", "tests/test_auth.py": "changed-test"},
        why=dict.fromkeys(suite, "src/a.py changed (call-graph)"),
    )
    direct = ["tests/test_login.py::test_login_rejects_a_wrong_password"]
    assert agent_head(selection, list(suite), direct, 10) == (list(suite), [])


def test_a_file_listed_whole_stands_for_its_tests() -> None:
    from repowise.core.analysis.test_selection import Selection
    from repowise.server.mcp_server._test_selection import agent_head

    suite = ("tests/test_b.py::t1", "tests/test_a.py::t2", "tests/test_a.py::t3", "tests/test_b.py::t4")
    selection = Selection(
        run_all=False,
        reasons=(),
        tests=suite,
        test_files=("tests/test_a.py", "tests/test_b.py"),
        basis={"src/a.py": "coverage"},
        why=dict.fromkeys(("tests/test_a.py", "tests/test_b.py"), "src/a.py changed (coverage)"),
    )
    direct = ["tests/test_b.py::t1", f"tests/test_a.py::test_{'long_' * 30}"]
    head, rest = agent_head(selection, list(suite), direct, 2)
    assert head == ["tests/test_b.py::t1", "tests/test_a.py"]
    assert rest == ["tests/test_b.py::t4"]


def test_edited_tests_leave_room_for_a_direct_test_with_a_long_path() -> None:
    from repowise.core.analysis.test_selection import Selection
    from repowise.server.mcp_server._test_selection import agent_head

    edited = [f"tests/test_e{i:02}.py" for i in range(8)]
    far = f"tests/{'deep/' * 20}test_far.py"
    suite = (*edited, "tests/test_a.py", "tests/test_b.py", far)
    selection = Selection(
        run_all=True,
        reasons=(),
        tests=suite,
        test_files=suite,
        basis={"src/a.py": "call-graph", **dict.fromkeys(edited, "changed-test")},
        why=dict.fromkeys(suite, "src/a.py changed (call-graph)"),
    )
    head, rest = agent_head(selection, list(suite), [f"{far}::test_x"], 10)

    assert head[:3] == [*edited[:2], f"{far}::test_x"]
    assert far not in rest
    assert sum(map(len, head)) <= sum(map(len, suite[:10]))


def test_an_edited_test_with_the_longer_path_still_leads() -> None:
    from repowise.core.analysis.test_selection import Selection
    from repowise.server.mcp_server._test_selection import agent_head

    suite = ("tests/test_authentication.py", "tests/test_login.py")
    selection = Selection(
        run_all=False,
        reasons=(),
        tests=suite,
        test_files=suite,
        basis={"src/a.py": "call-graph", suite[0]: "changed-test"},
        why=dict.fromkeys(suite, "src/a.py changed (call-graph)"),
    )
    direct = ["tests/test_login.py::test_login_rejects_bad_password"]
    assert agent_head(selection, list(suite), direct, 10) == (list(suite), [])
    # A direct test inside the edited file leaves the file whole: it may hold a new test.
    inside = [f"{suite[0]}::test_old"]
    assert agent_head(selection, [suite[0]], inside, 10) == ([suite[0]], [])


def test_a_lagging_index_names_the_first_tests_and_keeps_its_reason_in_the_summary() -> None:
    from repowise.core.analysis.change_health.models import ChangeHealthDelta
    from repowise.core.analysis.review_directive import review_directive
    from repowise.server.mcp_server._change_health import _render_actions, _test_evidence

    block = {
        "status": "degraded",
        "run_all": False,
        "reasons": [],
        "tests_to_run": ["tests/test_a.py"],
        "summary": "The index lags; run the whole suite, or `repowise update` to narrow it.",
    }
    evidence = _test_evidence(block)
    assert evidence.run_all == block["summary"]
    decided = review_directive(
        ChangeHealthDelta("available", "", None, None, "", None), evidence
    )
    assert _render_actions(decided, run_all=True) == [
        "Run impacted_tests.tests_to_run first, then every other test, here or in CI."
    ]
    # With no test to name, the block still says why: a lagging index only in its summary.
    decided = review_directive(
        ChangeHealthDelta("available", "", None, None, "", None),
        _test_evidence({**block, "tests_to_run": []}),
    )
    assert _render_actions(decided, run_all=True) == ["Run every test: see impacted_tests."]


def test_running_every_test_always_has_a_reason(tmp_path) -> None:
    from repowise.core.analysis.test_selection import Selection
    from repowise.server.mcp_server._budget import OmissionCollector
    from repowise.server.mcp_server._test_selection import selection_block

    collector = OmissionCollector("get_change_risk", store_path=tmp_path / "omissions.db")
    silent = Selection(run_all=True, reasons=())
    block = selection_block({}, silent, collector, limit=10, label="impacted_tests", direct=[])
    assert (block["reasons"], block["summary"]) == (
        ["the selection could not vouch"],
        "Run every test: see reasons.",
    )


def test_get_risk_never_lists_a_rule_selected_test(tmp_path) -> None:
    from repowise.server.mcp_server._budget import OmissionCollector
    from repowise.server.mcp_server.tool_risk.directives import ChangeTests, _tests_to_run
    from repowise.server.mcp_server.tool_risk.directives_pr import tests_summary

    collector = OmissionCollector("get_risk", store_path=tmp_path / "omissions.db")
    population, basis, fields = _tests_to_run(
        ChangeTests(selection=_with_rule_tests()), collector
    )

    assert population == ["tests/test_a.py", "tests/test_b.py"]
    assert fields["tests_always_run_total"] == 1
    assert "tests/lens.test.ts" not in fields["tests_to_run_why"]
    summary = tests_summary(len(population), basis, fields, {}, False, 10)
    assert "1 more run with every subset, not listed" in summary


@pytest.mark.asyncio
async def test_direct_test_selectors_read_the_edited_functions_links(engine, tmp_path) -> None:
    """One-hop tests of the functions whose lines changed, in a run the selection makes."""
    import json

    from repowise.core.persistence.models import FunctionFact, WikiSymbol
    from repowise.server.mcp_server._test_selection import direct_test_selectors

    factory = await _index(engine, "base", {"src/a.py": False, "tests/test_a.py": True})
    async with factory() as s:
        for name, start, end, tests in (
            ("edited", 1, 5, [["tests/test_a.py::test_edited", 1], ["tests/test_a.py::test_far", 2]]),
            ("untouched", 10, 12, [["tests/test_a.py::test_untouched", 1]]),
            ("elsewhere", 20, 22, [["tests/test_other.py::test_x", 1]]),
        ):
            sid = f"src/a.py::{name}"
            s.add(
                WikiSymbol(
                    repository_id="repo1", file_path="src/a.py", symbol_id=sid, name=name,
                    qualified_name=name, kind="function", start_line=start, end_line=end,
                )
            )
            s.add(FunctionFact(repository_id="repo1", symbol_id=sid, tests_json=json.dumps(tests)))
        await s.commit()
    selectors = await direct_test_selectors(factory, {"src/a.py": {3, 21}}, _with_rule_tests())

    # test_far is two hops out; test_other.py is not in the selection's run.
    assert selectors == ["tests/test_a.py::test_edited"]


def test_changed_lines_are_numbered_as_the_index_has_them(tmp_path) -> None:
    from repowise.core.analysis.changed_lines import change_set
    from repowise.server.mcp_server._test_selection import indexed_lines

    body = [f"def f{i}():\n    return {i}\n" for i in range(6)]
    repo, indexed = _repo(tmp_path, {"src/a.py": "".join(body)})
    head = "import os\n" * 7
    grown = head + "".join(body)
    base = _commit(repo, {"src/a.py": grown}, "imports")
    _commit(repo, {"src/a.py": "import re\n" * 5 + grown.replace("return 3", "return 33")}, "edit")

    change = change_set(str(repo), "HEAD")

    # Line 8 of the indexed file, 15 at the base and 20 now.
    assert indexed_lines(change, base, str(repo))["src/a.py"] == {15}
    assert indexed_lines(change, None, str(repo))["src/a.py"] == {1, 2, 3, 4, 5, 20}
    assert indexed_lines(change, indexed, str(repo))["src/a.py"] == {8}

    # A line the index has not seen has no number there: the change's own is kept.
    now = (repo / "src/a.py").read_text(encoding="utf-8")
    _commit(repo, {"src/a.py": now.replace("import re", "import sys", 1)}, "unseen line")
    unseen = change_set(str(repo), "HEAD")
    assert indexed_lines(unseen, indexed, str(repo))["src/a.py"] == {1}


def test_code_added_between_two_functions_edits_neither_the_next_nor_a_new_file(tmp_path) -> None:
    from repowise.core.analysis.changed_lines import change_set
    from repowise.server.mcp_server._test_selection import indexed_lines

    source = "def f():\n    return 1\n\n\ndef g():\n    return 2\n"
    repo, base = _repo(tmp_path, {"src/a.py": source})
    added = source.replace("def g", "def h():\n    return 3\n\n\ndef g")
    _commit(repo, {"src/a.py": added, "src/new.py": source}, "add h")

    # g starts on line 5 of the indexed file.
    assert indexed_lines(change_set(str(repo), "HEAD"), base, str(repo)) == {"src/a.py": {4}}


def test_a_failed_move_keeps_the_changes_own_lines(monkeypatch) -> None:
    from repowise.core.analysis import test_collection
    from repowise.core.analysis.changed_lines import ChangeSet, FileDiff
    from repowise.server.mcp_server._test_selection import indexed_lines

    def broken(*args, **kwargs):
        raise RuntimeError("no git")

    monkeypatch.setattr(test_collection, "query_lines", broken)
    change = ChangeSet(
        files={"src/a.py": FileDiff(path="src/a.py", new_lines={3})},
        deleted=set(), label="HEAD", base=None, head=None,
    )
    assert indexed_lines(change, "abc", None) == {"src/a.py": {3}}


def test_a_test_the_change_edits_is_listed_whatever_rule_runs_it(tmp_path) -> None:
    from repowise.core.analysis.test_selection import Selection
    from repowise.server.mcp_server._budget import OmissionCollector
    from repowise.server.mcp_server._test_selection import selection_block

    selection = Selection(
        run_all=False,
        reasons=(),
        tests=("tests/test_new.py",),
        test_files=("tests/test_new.py",),
        basis={"tests/test_new.py": "changed-test"},
        why={"tests/test_new.py": "runs with every subset: not indexed yet"},
    )
    collector = OmissionCollector("get_change_risk", store_path=tmp_path / "omissions.db")
    block = selection_block({}, selection, collector, limit=10, label="t", direct=[])

    assert block["tests_to_run"] == ["tests/test_new.py"]
