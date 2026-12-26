"""``repowise impacted-tests --format args|json``: selection against a real repo and index."""

from __future__ import annotations

import asyncio
import inspect
import json
import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from repowise.cli.main import cli
from repowise.core.ci.base import CI_BASE_VARS, CI_ENV_VARS


def _git(cwd, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


def _write(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")


async def _index(root: Path, head_commit: str) -> None:
    """A wiki.db whose graph has tests/test_a.py importing src/a.py."""
    from repowise.cli.helpers import resolve_command_target
    from repowise.core.persistence.database import init_db
    from repowise.core.persistence.models import GraphEdge, GraphNode, Repository

    db = root / ".repowise" / "wiki.db"
    db.parent.mkdir(parents=True, exist_ok=True)
    engine = create_async_engine(f"sqlite+aiosqlite:///{db.as_posix()}")
    await init_db(engine)
    local_path = str(resolve_command_target(path=str(root)).repo_path)
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        session.add(Repository(id="r1", name="r", local_path=local_path, head_commit=head_commit))
        for path, is_test in (("src/a.py", False), ("src/b.py", False), ("tests/test_a.py", True)):
            # A test the indexer checked and found ordinary carries "".
            reason = "" if is_test else None
            node = GraphNode(
                repository_id="r1",
                node_id=path,
                node_type="file",
                is_test=is_test,
                always_run_reason=reason,
            )
            session.add(node)
        session.add(
            GraphEdge(
                repository_id="r1",
                source_node_id="tests/test_a.py",
                target_node_id="src/a.py",
                edge_type="imports",
            )
        )
        await session.commit()
    await engine.dispose()


@pytest.fixture
def repo(tmp_path):
    """``main`` holds the code and an index built there; ``feat`` edits src/a.py and a doc."""
    _git(tmp_path, "init", "-q", "-b", "main")
    _git(tmp_path, "config", "user.email", "t@t.co")
    _git(tmp_path, "config", "user.name", "t")
    _write(
        tmp_path,
        {
            "src/a.py": "A = 1\n",
            "src/b.py": "B = 1\n",
            "tests/test_a.py": "from src.a import A\n\ndef test_a():\n    assert A\n",
            "README.md": "docs\n",
            ".gitignore": ".repowise/\n",
        },
    )
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "init")
    asyncio.run(_index(tmp_path, _git(tmp_path, "rev-parse", "HEAD")))
    _git(tmp_path, "switch", "-qc", "feat")
    _write(tmp_path, {"src/a.py": "A = 2\n", "README.md": "more docs\n"})
    _git(tmp_path, "commit", "-qam", "feat")
    return tmp_path


def _run(repo, *args: str, env: dict[str, str] | None = None):
    # The host CI's own variables must not pick the change.
    env = {**dict.fromkeys((*CI_ENV_VARS, *CI_BASE_VARS), ""), **(env or {})}
    # Separate streams: click 8.1 mixes stderr into stdout unless told not to.
    split = "mix_stderr" in inspect.signature(CliRunner.__init__).parameters
    runner = CliRunner(env=env, mix_stderr=False) if split else CliRunner(env=env)
    return runner.invoke(cli, ["impacted-tests", "--path", str(repo), *args])


def _err(result) -> str:
    """Stderr with rich's line wrapping undone."""
    return " ".join(result.stderr.split())


def test_args_prints_the_subset_on_one_line(repo) -> None:
    result = _run(repo, "main...feat", "--format", "args")
    assert result.exit_code == 0, result.output
    assert result.stdout == "tests/test_a.py\n"
    assert "1 argument(s) for pytest." in _err(result)
    assert "documentation: no tests needed" in _err(result)


def test_the_args_header_counts_the_broadcast_and_import_closure_apart() -> None:
    from repowise.cli.commands.impacted_tests_cmd import _args_header
    from repowise.core.analysis.test_selection import Selection

    tests = ("tests/test_a.py", "tests/test_b.py", "tests/test_c.py")
    selection = Selection(
        run_all=False,
        reasons=(),
        tests=tests,
        test_files=tests,
        broadcast={"tests/test_b.py": "tests/conftest.py"},
        import_closure={"tests/test_c.py": 3},
    )
    assert _args_header(selection, list(tests), "pytest", False) == (
        "3 argument(s) for pytest; selected test files that must still run but are counted "
        "apart: 1 only because a conftest on a route keeps every test under it; 1 only "
        "through imports, with no call path to the change."
    )
    assert selection.to_dict()["import_closure"] == {"tests/test_c.py": 3}


def test_json_adds_the_selection_to_the_report(repo) -> None:
    result = _run(repo, "main...feat", "--format", "json", "--runner", "files")
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert data["inferred_tests"] == [
        {"source_file": "src/a.py", "test_file": "tests/test_a.py", "via": "import-graph"}
    ]
    assert data["run_all"] is False
    assert data["runner"] == "files" and data["args"] == ["tests/test_a.py"]
    assert data["selected"]["skipped_files"] == ["README.md"]
    assert data["selected"]["basis"] == {"README.md": "no-tests-needed", "src/a.py": "import-graph"}


def test_a_lockfile_change_runs_its_ecosystem_tests_and_says_why(repo) -> None:
    _write(repo, {"uv.lock": "lock\n"})
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "deps")
    result = _run(repo, "main...feat", "--format", "args")
    assert result.exit_code == 0, result.output
    assert result.stdout == "tests/test_a.py\n"
    assert "uv.lock changed: it can change any Python test; 1 test file(s)" in _err(result)


def test_a_build_file_change_runs_everything_and_says_why(repo) -> None:
    _write(repo, {"Dockerfile": "FROM python\n"})
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "image")
    result = _run(repo, "main...feat", "--format", "args")
    assert result.stdout == ":all\n"
    assert "Dockerfile changed: build or test configuration can change any test." in _err(result)


def test_a_new_file_runs_the_tests_reaching_the_code_beside_it(repo) -> None:
    _write(repo, {"src/c.py": "C = 1\n"})
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "new")
    result = _run(repo, "main...feat", "--format", "json")
    data = json.loads(result.stdout)
    assert data["run_all"] is False and data["args"] == ["tests/test_a.py"]
    assert data["selected"]["basis"]["src/c.py"] == "new-file"
    assert any(
        r.startswith("src/c.py changed: it is new in this change, beside 2 existing code file(s)")
        for r in data["reasons"]
    )


def test_a_new_file_nothing_names_or_sits_beside_runs_everything(repo) -> None:
    _write(repo, {"lone/c.py": "C = 1\n"})
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "new")
    result = _run(repo, "main...feat", "--format", "json")
    data = json.loads(result.stdout)
    assert data["run_all"] is True and data["args"] == [":all"]
    assert data["reasons"][0] == (
        "lone/c.py changed: it is new in this change, no changed file names it and no "
        "existing code sits beside it."
    )


def test_no_index_runs_everything(repo) -> None:
    (repo / ".repowise" / "wiki.db").unlink()
    result = _run(repo, "main...feat", "--format", "args")
    assert result.exit_code == 0, result.output
    assert result.stdout == ":all\n"
    assert "No index" in _err(result)


def _move_main(repo, files: dict[str, str]) -> None:
    """main moves past the indexed commit, and the branch is rebased onto it."""
    _git(repo, "switch", "-q", "main")
    _write(repo, files)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "main moves")
    _git(repo, "switch", "-q", "feat")
    _git(repo, "rebase", "-q", "main")


def test_an_index_behind_the_base_adds_the_tests_reaching_the_gap(repo) -> None:
    # src/c.py was added since, so no test in the index reaches it; src/b.py's
    # new import leads nowhere near the change.
    _move_main(repo, {"src/b.py": "import os\n\nB = 2\n", "src/c.py": "C = 1\n"})
    result = _run(repo, "main...feat", "--format", "args")
    assert result.stdout == "tests/test_a.py\n"
    assert (
        "The index predates 1 changed file(s) outside this change; none of their new "
        "imports or strings leads to it."
    ) in _err(result)


def test_a_lockfile_changed_after_the_index_runs_everything(repo) -> None:
    _move_main(repo, {"src/b.py": "B = 2\n", "uv.lock": "lock\n"})
    result = _run(repo, "main...feat", "--format", "args")
    assert result.stdout == ":all\n"
    assert "uv.lock changed after the index was built (1 such): dependencies" in _err(result)


def test_in_ci_the_default_change_is_the_pull_requests(repo) -> None:
    # Nothing is staged, so the local default would select nothing at all.
    result = _run(repo, "--format", "args", env={"CI": "true"})
    assert result.exit_code == 0, result.output
    assert result.stdout == "tests/test_a.py\n"
    # Locally the default is the staged changes, and nothing is staged: that is
    # no change to select from, never "no tests needed".
    local = _run(repo, "--format", "args")
    assert local.stdout == ":all\n"
    assert "No change against staged changes; nothing to select from." in _err(local)


def test_a_bad_config_cannot_evaluate(repo) -> None:
    _write(repo, {".repowise/config.yaml": "tests:\n  full_run_on: schema/**\n"})
    result = _run(repo, "main...feat", "--format", "json")
    assert result.exit_code == 2
    data = json.loads(result.stdout)
    assert data["error"] == "config_invalid"
    assert data["message"].startswith("tests.full_run_on must be a list")
    args = _run(repo, "main...feat", "--format", "args")
    assert args.exit_code == 2 and args.stdout == ""


def test_config_extends_the_full_run_triggers(repo) -> None:
    _write(repo, {".repowise/config.yaml": "tests:\n  full_run_on: ['README.md']\n"})
    result = _run(repo, "main...feat", "--format", "args")
    assert result.stdout == ":all\n"
    assert "README.md changed: it matches tests.full_run_on." in _err(result)


def test_an_unknown_revision_cannot_evaluate(repo) -> None:
    result = _run(repo, "nope...feat", "--format", "args")
    assert result.exit_code == 2
    assert result.stdout == ""


def test_json_reports_the_indexed_commit_and_map_state(repo) -> None:
    data = json.loads(_run(repo, "main...feat", "--format", "json").stdout)
    assert data["indexed_commit"] == _git(repo, "rev-parse", "main")
    assert data["map_current"] is True


def test_list_prints_one_test_per_line(repo) -> None:
    result = _run(repo, "main...feat", "--format", "list")
    assert result.exit_code == 0, result.output
    assert result.stdout == "tests/test_a.py\n"


def test_list_says_run_everything_in_one_line_instead_of_a_partial_list(repo) -> None:
    # src/a.py alone would list tests/test_a.py; the Dockerfile makes it a full run.
    _write(repo, {"src/a.py": "A = 2\n", "Dockerfile": "FROM python\n"})
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "image")
    result = _run(repo, "main...feat", "--format", "list")
    assert result.exit_code == 0, result.output
    # Empty, so `| xargs pytest` runs the whole suite.
    assert result.stdout == ""
    lines = result.stderr.strip().splitlines()
    assert lines[-1].startswith(
        "Run every test: Dockerfile changed: build or test configuration can change any test."
    )
    # The same verdict --format args gives.
    assert _run(repo, "main...feat", "--format", "args").stdout == ":all\n"


def test_list_counts_the_further_run_everything_reasons(repo) -> None:
    _write(repo, {"Dockerfile": "FROM python\n", "uv.lock": "lock\n"})
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "image")
    result = _run(repo, "main...feat", "--format", "list")
    assert result.stdout == ""
    line = result.stderr.strip().splitlines()[-1]
    assert line.startswith("Run every test: ")
    assert line.endswith("more reason(s); --format json lists them)")


def test_stamps_one_commit_apart_select_from_the_older(repo) -> None:
    # The database row says main; state.json says feat, one commit later.
    (repo / ".repowise" / "state.json").write_text(
        json.dumps({"last_sync_commit": _git(repo, "rev-parse", "feat")}), encoding="utf-8"
    )
    result = _run(repo, "main...feat", "--format", "args")
    assert result.exit_code == 0, result.output
    assert result.stdout == "tests/test_a.py\n"


def test_an_index_whose_stamps_diverge_runs_everything(repo) -> None:
    _git(repo, "switch", "-q", "--orphan", "other")
    _write(repo, {"src/b.py": "B = 2\n"})
    _git(repo, "add", "src/b.py")
    _git(repo, "commit", "-qm", "other")
    other = _git(repo, "rev-parse", "HEAD")
    _git(repo, "switch", "-qf", "feat")
    # The row says main, and other shares no history with it: the index is in doubt.
    (repo / ".repowise" / "state.json").write_text(
        json.dumps({"last_sync_commit": other}), encoding="utf-8"
    )
    result = _run(repo, "main...feat", "--format", "args")
    assert result.stdout == ":all\n"
    assert "The index records two commits" in _err(result)


def test_a_graph_that_cannot_be_read_runs_everything(repo, monkeypatch) -> None:
    from repowise.core.analysis import test_collection

    async def _broken(*_a, **_k):
        raise RuntimeError("edge table locked")

    monkeypatch.setattr(test_collection, "_graph_candidates", _broken)
    result = _run(repo, "main...feat", "--format", "args")
    assert result.stdout == ":all\n"
    assert "The graph could not be read (RuntimeError: edge table locked)" in _err(result)


def test_a_changed_file_in_the_test_tree_that_is_not_a_test_runs_everything(repo) -> None:
    _write(repo, {"tests/data/users.json": "[]\n"})
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "data")
    result = _run(repo, "main...feat", "--format", "args")
    assert result.stdout == ":all\n"
    assert "tests/data/users.json is in a test tree but is not code" in _err(result)


def _land_on_main(repo, files: dict[str, str]) -> None:
    """Commit *files* on main, re-index there, and rebase the change onto it."""
    _git(repo, "switch", "-q", "main")
    _write(repo, files)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "main moves")
    (repo / ".repowise" / "wiki.db").unlink()
    asyncio.run(_index(repo, _git(repo, "rev-parse", "HEAD")))
    _git(repo, "switch", "-q", "feat")
    _git(repo, "rebase", "-q", "main")


def test_a_doc_a_test_reads_selects_that_test(repo) -> None:
    _land_on_main(repo, {"tests/test_readme.py": 'README = "README.md"\n'})
    result = _run(repo, "main...feat", "--format", "args")
    assert result.stdout == "tests/test_a.py tests/test_readme.py\n"
    assert "README.md changed: it is named by tests/test_readme.py; 1 test file(s)" in _err(result)


def test_a_doc_named_by_code_no_test_reaches_runs_everything(repo) -> None:
    _land_on_main(repo, {"src/b.py": 'DOC = "README.md"\n'})
    result = _run(repo, "main...feat", "--format", "args")
    assert result.stdout == ":all\n"
    assert "README.md is named by src/b.py, and no test is known to reach it." in _err(result)


def _commit_on_branch(repo, branch: str, files: dict[str, str]) -> None:
    _git(repo, "switch", "-qc", branch, "main")
    _write(repo, files)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", branch)


@pytest.mark.parametrize("doc", ["docs/running.adoc", "docs/guide.md", "content/docs/intro.mdx"])
def test_a_docs_only_change_does_not_say_run_the_full_suite(repo, doc: str) -> None:
    _commit_on_branch(repo, "docs-only", {doc: "words\n"})
    report = json.loads(_run(repo, "main...docs-only", "--format", "json").stdout)
    assert report["run_all"] is False
    assert report["selected"]["basis"] == {doc: "no-tests-needed"}
    assert report["unknown_files"] == []
    for fmt in ("table", "list"):
        result = _run(repo, "main...docs-only", "--format", fmt)
        assert result.exit_code == 0, result.output
        assert "full suite" not in " ".join(result.stdout.split()) + _err(result)


def test_an_unknown_file_beside_a_doc_still_says_run_the_full_suite(repo) -> None:
    _commit_on_branch(repo, "mixed", {"docs/guide.md": "words\n", "tools/gen.sh": "echo\n"})
    report = json.loads(_run(repo, "main...mixed", "--format", "json").stdout)
    assert report["unknown_files"] == ["tools/gen.sh"]
    table = " ".join(_run(repo, "main...mixed").stdout.split())
    assert "1 changed file(s) have no per-test coverage" in table
    assert "tools/gen.sh" in table
    assert "docs/guide.md" not in table


def test_tests_the_graph_cannot_see_run_and_production_modules_do_not(repo) -> None:
    # Neither file is in the index; src/test_util.py is outside testpaths.
    _land_on_main(
        repo,
        {
            "tests/test_cli.py": "def test_cli():\n    pass\n",
            "src/test_util.py": "def helper():\n    pass\n",
            "pytest.ini": "[pytest]\ntestpaths = tests\n",
        },
    )
    result = _run(repo, "main...feat", "--format", "args", "--runner", "pytest")
    assert result.exit_code == 0, result.output
    assert result.stdout == "tests/test_a.py tests/test_cli.py\n"
    # src/test_util.py is production code, not a test the graph cannot see into.
    assert "1 test file(s) the graph cannot see into" in _err(result)


def test_a_changed_test_package_init_selects_the_tests_under_it(repo) -> None:
    _write(repo, {"tests/__init__.py": "# package\n"})
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "tests package")
    result = _run(repo, "main...feat", "--format", "json")
    data = json.loads(result.stdout)
    assert data["run_all"] is False, data["reasons"]
    assert data["selected"]["basis"]["tests/__init__.py"] == "test-package"
    assert data["args"] == ["tests/test_a.py"]


async def _add_to_index(root: Path, test: str, source: str) -> None:
    """*test* imports *source* in the graph, and *source* has health metrics."""
    from repowise.core.persistence.models import GraphEdge, GraphNode, HealthFileMetric

    db = root / ".repowise" / "wiki.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db.as_posix()}")
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        session.add(
            GraphNode(
                repository_id="r1",
                node_id=test,
                node_type="file",
                is_test=True,
                always_run_reason="",
            )
        )
        session.add(
            GraphEdge(
                repository_id="r1", source_node_id=test, target_node_id=source, edge_type="imports"
            )
        )
        session.add(HealthFileMetric(repository_id="r1", file_path=source))
        await session.commit()
    await engine.dispose()


@pytest.mark.parametrize(
    ("b_after", "expected"),
    [
        ("B = 2\n", "tests/test_a.py\n"),
        # A new import leading nowhere near the change adds nothing.
        ("import os\n\nB = 2\n", "tests/test_a.py\n"),
        # One onto the change: test_b.py now reaches it through src/b.py.
        ("from src import a\n\nB = 2\n", "tests/test_a.py tests/test_b.py\n"),
    ],
)
def test_only_files_whose_imports_moved_since_the_index_add_their_tests(
    repo, b_after, expected
) -> None:
    _land_on_main(repo, {"tests/test_b.py": "from src.b import B\n\ndef test_b():\n    assert B\n"})
    asyncio.run(_add_to_index(repo, "tests/test_b.py", "src/b.py"))
    _move_main(repo, {"src/b.py": b_after})
    result = _run(repo, "main...feat", "--format", "args", "--runner", "pytest")
    assert result.exit_code == 0, result.output
    assert result.stdout == expected


_UNITTEST_CASE = "class XTests(TestCase):\n    def test_x(self): pass\n"


def _add_test(repo, path: str, imports: str, reason: str | None = "") -> None:
    """Land test *path* on main, index it there importing *imports*, rebase the change."""
    from sqlalchemy import update

    from repowise.core.persistence.models import GraphEdge, GraphNode, Repository

    _git(repo, "switch", "-q", "main")
    _write(repo, {path: _UNITTEST_CASE})
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", f"add {path}")
    head = _git(repo, "rev-parse", "HEAD")
    _git(repo, "switch", "-q", "feat")
    _git(repo, "rebase", "-q", "main")

    async def add() -> None:
        db = (repo / ".repowise" / "wiki.db").as_posix()
        engine = create_async_engine(f"sqlite+aiosqlite:///{db}")
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            node = GraphNode(
                repository_id="r1",
                node_id=path,
                node_type="file",
                is_test=True,
                always_run_reason=reason,
            )
            edge = GraphEdge(
                repository_id="r1", source_node_id=path, target_node_id=imports, edge_type="imports"
            )
            session.add_all([node, edge])
            await session.execute(update(Repository).values(head_commit=head))
            await session.commit()
        await engine.dispose()

    asyncio.run(add())


def test_a_test_only_its_text_shows_is_selected(repo) -> None:
    _add_test(repo, "tests/a_tests.py", "src/a.py")
    data = json.loads(_run(repo, "main...feat", "--format", "json").stdout)
    assert data["selected"]["tests"] == ["tests/a_tests.py", "tests/test_a.py"]


def test_a_changed_test_only_its_text_shows_is_selected_before_it_is_indexed(repo) -> None:
    _commit_on_branch(repo, "more", {"tests/a_tests.py": _UNITTEST_CASE})
    data = json.loads(_run(repo, "main...more", "--format", "json").stdout)
    assert "tests/a_tests.py" in data["selected"]["tests"]


def test_a_test_the_indexer_found_walking_the_tree_runs_with_every_subset(repo) -> None:
    walks = "it lists and reads files under a source directory"
    _add_test(repo, "tests/test_lint.py", "src/b.py", walks)
    _add_test(repo, "tests/test_b.py", "src/b.py")
    result = _run(repo, "main...feat", "--format", "args", "--runner", "pytest")
    assert result.exit_code == 0, result.output
    # src/a.py changed: tests/test_b.py stays out, the tree walker comes in.
    assert result.stdout == "tests/test_a.py tests/test_lint.py\n"
    assert (
        "1 test file(s) that reach code outside their imports run with every selection "
        "(e.g. tests/test_lint.py: it lists and reads files under a source directory)."
        in _err(result)
    )


def test_an_index_that_never_checked_its_tests_runs_everything(repo) -> None:
    _add_test(repo, "tests/test_b.py", "src/b.py", reason=None)
    result = _run(repo, "main...feat", "--format", "args")
    assert result.stdout == ":all\n"
    assert (
        "The index has not checked 1 test file(s) for reaching code outside their imports "
        "(e.g. tests/test_b.py); run `repowise update`." in _err(result)
    )


def test_explain_names_the_changed_file_and_the_route(repo) -> None:
    _add_test(repo, "tests/test_b.py", "src/b.py")
    result = _run(repo, "main...feat", "--explain", "tests/test_a.py")
    assert result.exit_code == 0, result.output
    assert result.stdout.splitlines() == [
        "Selected: src/a.py changed (import-graph).",
        "Route: tests/test_a.py -> src/a.py",
        # tests/test_a.py imports src/a.py: one hop, a direct edge.
        "Order: 1 of 1 (its calls or a direct import reach a changed file; "
        "1 hop(s)).",
    ]
    missed = _run(repo, "main...feat", "--explain", "./tests/test_b.py")
    assert missed.stdout.startswith("Not selected: no changed file reaches it")


def test_explain_joins_the_json_report(repo) -> None:
    result = _run(repo, "main...feat", "--format", "json", "--explain", "tests/test_a.py")
    data = json.loads(result.stdout)
    assert data["explain"] == {
        "test": "tests/test_a.py",
        "selected": True,
        "lines": [
            "Selected: src/a.py changed (import-graph).",
            "Route: tests/test_a.py -> src/a.py",
            "Order: 1 of 1 (its calls or a direct import reach a changed file; "
            "1 hop(s)).",
        ],
        "route": ["tests/test_a.py", "src/a.py"],
        "order": {
            "position": 1,
            "of": 1,
            "test": "tests/test_a.py",
            "tier": "direct",
            "hops": 1,
            "co_change": 0,
            "failed_last_run": False,
            "reason": "its calls or a direct import reach a changed file; 1 hop(s)",
        },
    }
    assert data["selected"]["why"] == {"tests/test_a.py": "src/a.py changed (import-graph)"}


def test_a_runner_is_told_of_always_run_tests_for_another(repo) -> None:
    (repo / ".repowise" / "config.yaml").write_text(
        "tests:\n  always_run: [web/app.test.ts]\n", encoding="utf-8"
    )
    result = _run(repo, "main...feat", "--format", "args", "--runner", "pytest")
    assert result.exit_code == 0, result.output
    assert result.stdout == "tests/test_a.py\n"
    assert "not in these pytest arguments (1 for jest; e.g. web/app.test.ts)" in _err(result)
    data = json.loads(_run(repo, "main...feat", "--format", "json", "--runner", "pytest").stdout)
    assert data["left_out"] == {"jest": ["web/app.test.ts"]}
    files = _run(repo, "main...feat", "--format", "args", "--runner", "files")
    assert files.stdout == "tests/test_a.py web/app.test.ts\n"


def _co_change(repo, path: str, partners: dict[str, int]) -> None:
    """Store *partners* as *path*'s co-change record, each with that many shared commits."""
    from repowise.core.persistence.models import GitMetadata

    async def add() -> None:
        db = (repo / ".repowise" / "wiki.db").as_posix()
        engine = create_async_engine(f"sqlite+aiosqlite:///{db}")
        records = [
            {"file_path": p, "co_change_count": float(n), "frequency": n}
            for p, n in partners.items()
        ]
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            session.add(
                GitMetadata(
                    repository_id="r1", file_path=path, co_change_partners_json=json.dumps(records)
                )
            )
            await session.commit()
        await engine.dispose()

    asyncio.run(add())


def test_prioritize_lists_the_whole_suite_selected_first(repo) -> None:
    _add_test(repo, "tests/test_b.py", "src/b.py")
    _add_test(repo, "tests/test_c.py", "src/b.py")
    _co_change(repo, "src/a.py", {"tests/test_c.py": 4})
    result = _run(repo, "main...feat", "--format", "args", "--runner", "pytest", "--prioritize")
    assert result.exit_code == 0, result.output
    # The selected test leads; of the rest, the one history pairs with src/a.py.
    assert result.stdout == "tests/test_a.py tests/test_c.py tests/test_b.py\n"
    assert "the 1 selected first" in _err(result)
    listed = _run(repo, "main...feat", "--format", "list", "--prioritize")
    assert listed.stdout.splitlines() == ["tests/test_a.py", "tests/test_c.py", "tests/test_b.py"]
    data = json.loads(_run(repo, "main...feat", "--format", "json", "--prioritize").stdout)
    assert data["run_all"] is False and data["selected"]["tests"] == ["tests/test_a.py"]
    assert [(o["test"], o["tier"], o["co_change"]) for o in data["order"]] == [
        ("tests/test_a.py", "direct", 0),
        ("tests/test_c.py", "rest", 4),
        ("tests/test_b.py", "rest", 0),
    ]


def test_prioritize_still_orders_a_full_run(repo) -> None:
    _write(repo, {"Makefile": "all:\n"})
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "build")
    result = _run(repo, "main...feat", "--format", "args", "--runner", "pytest", "--prioritize")
    assert result.stdout == "tests/test_a.py\n"
    assert _err(result).startswith("Run every test, in this order:")
    assert "Makefile changed" in _err(result)


def test_selected_tests_run_in_order_and_a_last_failure_breaks_a_tie(repo) -> None:
    _add_test(repo, "tests/test_z.py", "src/a.py")
    plain = _run(repo, "main...feat", "--format", "args", "--runner", "pytest")
    assert plain.stdout == "tests/test_a.py tests/test_z.py\n"
    cache = repo / ".pytest_cache" / "v" / "cache"
    cache.mkdir(parents=True)
    (cache / "lastfailed").write_text('{"tests/test_z.py::test_x": true}', encoding="utf-8")
    result = _run(repo, "main...feat", "--format", "args", "--runner", "pytest")
    assert result.stdout == "tests/test_z.py tests/test_a.py\n"
    explained = _run(repo, "main...feat", "--explain", "tests/test_z.py")
    assert explained.stdout.splitlines()[-1] == (
        "Order: 1 of 2 (its calls or a direct import reach a changed file; "
        "1 hop(s); failed in the last run)."
    )


def test_prioritize_needs_a_machine_format(repo) -> None:
    result = _run(repo, "main...feat", "--prioritize")
    assert result.exit_code != 0
    assert "--prioritize needs --format args, list or json" in result.output + result.stderr


@pytest.fixture
def nested_repo(tmp_path):
    """The ``repo`` layout indexed in ``svc/``, below the git top level, beside ``lib/``."""
    top = tmp_path / "mono"
    svc = top / "svc"
    svc.mkdir(parents=True)
    _git(top, "init", "-q", "-b", "main")
    _git(top, "config", "user.email", "t@t.co")
    _git(top, "config", "user.name", "t")
    _write(
        svc,
        {
            "src/a.py": "A = 1\n",
            "src/b.py": "B = 1\n",
            "tests/test_a.py": "from src.a import A\n\ndef test_a():\n    assert A\n",
            "README.md": "docs\n",
            ".gitignore": ".repowise/\n",
        },
    )
    _write(top, {"lib/x.py": "X = 1\n"})
    _git(top, "add", "-A")
    _git(top, "commit", "-qm", "init")
    asyncio.run(_index(svc, _git(top, "rev-parse", "HEAD")))
    _git(top, "switch", "-qc", "feat")
    _write(svc, {"src/a.py": "A = 2\n", "README.md": "more docs\n"})
    _git(top, "commit", "-qam", "feat")
    return svc


def test_a_checkout_below_the_git_top_level_selects_as_the_top_level_does(nested_repo) -> None:
    result = _run(nested_repo, "main...feat", "--format", "args")
    assert result.exit_code == 0, result.output
    assert result.stdout == "tests/test_a.py\n"
    assert "documentation: no tests needed" in _err(result)


def test_a_change_outside_the_checkout_runs_every_test(nested_repo) -> None:
    # A path the index cannot place pushes toward more tests, never fewer.
    _write(nested_repo.parent, {"lib/x.py": "X = 2\n"})
    _git(nested_repo.parent, "commit", "-qam", "lib")
    result = _run(nested_repo, "feat~1...feat", "--format", "json", "--runner", "files")
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert data["run_all"] is True and data["args"] == [":all"], data


@pytest.mark.parametrize("fmt", ["table", "json", "list", "args"])
def test_outside_a_git_repository_reports_not_a_git_repository(tmp_path, fmt: str) -> None:
    result = _run(tmp_path, "--format", fmt)
    assert result.exit_code == 2, result.output
    combined = result.output + result.stderr
    assert "Not a git repository (or git is not installed)." in combined
    assert "--output" not in combined
    assert "shallow CI clone" not in combined
    if fmt == "json":
        data = json.loads(result.stdout)
        assert data["error"] == "not_a_git_repository"
        assert "Not a git repository" in data["message"]


def test_the_tables_print_bracketed_paths_as_written(monkeypatch) -> None:
    """#6032: rich read a Next.js `[slug]` segment as markup and dropped it."""
    from rich.console import Console

    from repowise.cli.commands import impacted_tests_cmd as mod

    record = Console(record=True, width=240, color_system=None)
    monkeypatch.setattr(mod, "console", record)
    page = "app/blog/[slug]/page.tsx"
    many = [
        {"source_file": page, "test_file": f"__tests__/[id]/t{i}.test.tsx", "via": "call-graph"}
        for i in range(mod._TABLE_CANDIDATES + 1)
    ]
    mod._print_covered(
        {"covered": {"tests/[slug].test.ts::renders": {"source_files": [page]}}, "map_empty": False}
    )
    mod._print_inferred(many)
    mod._print_unknown(["app/[locale]/layout.tsx"])

    out = record.export_text()
    assert "tests/[slug].test.ts::renders" in out
    assert out.count(page) == mod._TABLE_CANDIDATES + 2  # covered, each row, and the "more" row
    assert "__tests__/[id]/t0.test.tsx" in out
    assert "app/[locale]/layout.tsx" in out
    assert "app/blog//page.tsx" not in out


def test_inferred_candidates_say_no_per_test_coverage(capsys) -> None:
    from repowise.cli.commands.impacted_tests_cmd import _print_inferred

    _print_inferred(
        [
            {
                "source_file": "src/a.py",
                "test_file": "tests/test_a.py",
                "via": "import-graph",
            }
        ]
    )

    output = capsys.readouterr().out
    assert "1 candidate(s) for 1 file(s)" in output
    assert "with no per-test coverage" in output
    assert "with no coverage." not in output


def test_an_unreadable_index_cannot_evaluate(repo, monkeypatch) -> None:
    # A store that cannot answer used to end in a raw traceback (#3284).
    from sqlalchemy.exc import OperationalError

    from repowise.cli.commands import impacted_tests_cmd

    async def broken(*_args, **_kwargs):
        raise OperationalError("SELECT", {}, Exception("no such table: health_file_metrics"))

    monkeypatch.setattr(impacted_tests_cmd, "_collect", broken)

    result = _run(repo, "main...feat", "--format", "json")

    assert result.exit_code == 2
    data = json.loads(result.stdout)
    assert data["error"] == "index_unreadable"
    assert "repowise update" in data["message"]
    assert "SELECT" not in data["message"]


_CALC = "def low(x):\n    return x - 1\n\n\ndef high(x):\n    return x + 1\n"


@pytest.fixture
def older_map(repo):
    """``(repo, map commit)``: src/calc.py's map, measured before main moved it down two lines.

    ``feat`` edits ``high``, which only tests/test_high.py runs; tests/test_low.py
    imports the file too. tests/test_b.py covers src/b.py.
    """
    from repowise.core.analysis.health.coverage import TestCoverage
    from repowise.core.persistence.crud import save_test_coverage
    from repowise.core.persistence.models import GraphEdge, GraphNode

    covers = {
        "tests/test_low.py": ("src/calc.py", [2]),
        "tests/test_high.py": ("src/calc.py", [6]),
        "tests/test_b.py": ("src/b.py", [1]),
    }
    _land_on_main(
        repo,
        {
            "src/calc.py": _CALC,
            "tests/conftest.py": "",
            **{t: f"import {s[:-3].replace('/', '.')}\n" for t, (s, _) in covers.items()},
        },
    )
    measured = _git(repo, "rev-parse", "main")

    async def index_with_map() -> None:
        db = (repo / ".repowise" / "wiki.db").as_posix()
        engine = create_async_engine(f"sqlite+aiosqlite:///{db}")
        rows = [
            TestCoverage(
                test_id=f"{test}::test_it|run",
                file_path=source,
                covered_lines=lines,
                test_file=test,
            )
            for test, (source, lines) in covers.items()
        ]
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            session.add(GraphNode(repository_id="r1", node_id="src/calc.py", node_type="file"))
            for test, (source, _) in covers.items():
                session.add(
                    GraphNode(
                        repository_id="r1",
                        node_id=test,
                        node_type="file",
                        is_test=True,
                        always_run_reason="",
                    )
                )
                session.add(
                    GraphEdge(
                        repository_id="r1",
                        source_node_id=test,
                        target_node_id=source,
                        edge_type="imports",
                    )
                )
            await save_test_coverage(
                session, "r1", rows, source_format="coverage.py", ingested_commit_sha=measured
            )
            await session.commit()
        await engine.dispose()

    asyncio.run(index_with_map())
    _move_main(repo, {"src/calc.py": f"# Moved\n# down.\n{_CALC}"})
    _git(repo, "switch", "-qC", "feat", "main")
    _write(repo, {"src/calc.py": f"# Moved\n# down.\n{_CALC.replace('x + 1', 'x + 2')}"})
    _git(repo, "commit", "-qam", "edit high")
    return repo, measured


def _selected(repo, revspec: str) -> dict:
    result = _run(repo, revspec, "--format", "json", "--runner", "pytest")
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


def test_a_range_from_the_maps_commit_is_matched_by_the_maps_own_lines(older_map) -> None:
    repo, measured = older_map
    data = _selected(repo, f"{measured}...feat")
    assert (data["run_all"], data["map_current"]) == (False, True)
    # Line 6 is high() in the map and low() at the base and the head.
    assert data["selected"]["test_files"] == ["tests/test_high.py"]
    # From the base the map is another commit's, so an importer cannot be left out.
    assert _selected(repo, "main...feat")["selected"]["test_files"] == [
        "tests/test_high.py",
        "tests/test_low.py",
    ]


@pytest.mark.parametrize(
    ("git_args", "files", "also"),
    [
        ((), {"tests/test_new.py": "def test_new():\n    pass\n"}, "tests/test_new.py"),
        ((), {"src/b.py": "B = 3\n"}, "tests/test_b.py"),
        (("rm", "-q", "src/b.py"), {}, "tests/test_b.py"),
        (("mv", "src/b.py", "src/c.py"), {}, "tests/test_b.py"),
        ((), {"tests/conftest.py": "import os\n"}, "tests/test_low.py"),
    ],
    ids=["test-added", "source-edited", "source-deleted", "source-renamed", "conftest"],
)
def test_what_merged_since_the_map_adds_its_tests(older_map, git_args, files, also) -> None:
    repo, measured = older_map
    _git(repo, "switch", "-q", "main")
    if git_args:
        _git(repo, *git_args)
    _write(repo, files)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "merged since the map")
    _git(repo, "switch", "-q", "feat")
    _git(repo, "rebase", "-q", "main")
    data = _selected(repo, f"{measured}...feat")
    assert data["run_all"] is False, data["reasons"]
    assert {"tests/test_high.py", also} <= set(data["selected"]["test_files"])


@pytest.mark.parametrize("path", ["uv.lock", "pytest.ini", ".github/workflows/ci.yml"])
def test_configuration_merged_since_the_map_runs_every_test(older_map, path) -> None:
    repo, measured = older_map
    _move_main(repo, {path: "[pytest]\n"})
    _git(repo, "rebase", "-q", "main")
    data = _selected(repo, f"{measured}...feat")
    # A lockfile or pytest config runs every Python test, CI config every test.
    every = {"tests/test_a.py", "tests/test_b.py", "tests/test_high.py", "tests/test_low.py"}
    assert data["run_all"] or set(data["selected"]["test_files"]) == every
    assert any(path in reason for reason in data["reasons"])


def test_a_cut_map_runs_everything_from_its_own_commit_too(older_map, monkeypatch) -> None:
    from repowise.core.persistence.crud.analysis import coverage_map

    repo, measured = older_map
    monkeypatch.setattr(coverage_map, "MAX_TEST_COVERAGE_ROWS", 3)
    data = _selected(repo, f"{measured}...feat")
    assert data["run_all"] is True
    assert "row cap" in data["reasons"][0]
