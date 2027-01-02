"""An update from commit A to B leaves the store a fresh init at B writes.

The fixture's A..B range edits, adds, removes and renames files, lands a bug
fix, drops the only import of a package, moves a function an unchanged
file calls, and adds a file under a directory the traverser skips. Each table
below is compared row for row, minus the columns an update deliberately
carries forward; those are listed with the reason.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path

import pytest
from click.testing import CliRunner
from sqlalchemy import text as sql_text

from repowise.cli.helpers import release_update_lock
from repowise.cli.main import cli
from repowise.core.ingestion.change_detector import FileDiff
from repowise.core.pipeline.incremental import rebuild_graph_and_git
from repowise.core.pipeline.incremental.changes import NO_SNAPSHOT, GraphDelta, Unknown
from repowise.core.workspace.update import update_single_repo_index

from .update_parity.fixture_repo import BEFORE, STEPS, build
from .update_parity.known_differences import KNOWN, names
from .update_parity.replays import PYTEST_TIMEOUT, Replayed, replay, shown
from .update_parity.store_compare import unknown_files

_INIT = (
    "init",
    "--embedder",
    "mock",
    "--no-editor-setup",
    "--no-hook",
    "--no-agents",
    "--no-codex",
    "--no-claude-md",
    "--no-cost-tracking",
    "--no-workspace",
    "--no-prose",
    "-y",
)

# Row identity and clocks.
_GIT_METADATA_SKIPPED = {"id", "repository_id", "created_at", "updated_at"}

_A = {
    "src/app/__init__.py": "",
    "src/app/util.py": (
        "def helper(x):\n"
        "    return x + 1\n"
        "\n"
        "\n"
        "def scale(x):\n"
        "    total = 0\n"
        "    for i in range(x):\n"
        "        total += i\n"
        "    return total\n"
    ),
    "src/app/caller.py": ("from app.util import helper\n\n\ndef run(x):\n    return helper(x)\n"),
    "src/app/legacy.py": (
        "import xml.dom.minidom\n"
        "\n"
        "\n"
        "def parse(text):\n"
        "    return xml.dom.minidom.parseString(text)\n"
    ),
    "src/app/names.py": "def label(x):\n    return str(x)\n",
    "tests/test_util.py": (
        "from app.util import helper\n\n\ndef test_helper():\n    assert helper(1) == 2\n"
    ),
    "pyproject.toml": "[project]\nname = 'parity'\n",
}


def _git(repo: Path, *args: str) -> None:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Store Parity",
        "GIT_AUTHOR_EMAIL": "store-parity@example.invalid",
        "GIT_COMMITTER_NAME": "Store Parity",
        "GIT_COMMITTER_EMAIL": "store-parity@example.invalid",
    }
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, env=env)


def _write(repo: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text, encoding="utf-8")


def _commit(repo: Path, message: str) -> None:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", message)


def _seed(repo: Path) -> None:
    repo.mkdir(parents=True)
    _write(repo, _A)
    _git(repo, "init", "-q")
    _commit(repo, "seed")
    _write(repo, {"src/app/util.py": _A["src/app/util.py"].replace("x + 1", "x + 2")})
    _commit(repo, "feat: widen helper")


def _advance(repo: Path) -> None:
    """Commit A..B: a fix, a move, an add, a removal and a rename."""
    _write(repo, {"src/app/util.py": _A["src/app/util.py"].replace("x + 2", "x + 1")})
    _commit(repo, "fix: helper returned the wrong value")
    # helper moves to a new file that util.py re-exports; caller.py is
    # untouched, but its call now resolves to the new file.
    _write(
        repo,
        {
            "src/app/helpers.py": "def helper(x):\n    return x + 1\n",
            "src/app/util.py": (
                "from app.helpers import helper\n"
                "\n\ndef scale(x):\n    total = 0\n    for i in range(x):\n"
                "        total += i\n    return total\n"
            ),
        },
    )
    _commit(repo, "refactor: move helper")
    # The traverser skips fixtures/ dirs; a full index still gives the file
    # its git history.
    _write(repo, {"src/app/fixtures/sample.py": "def sample():\n    return 1\n"})
    (repo / "src/app/legacy.py").unlink()
    _git(repo, "mv", "src/app/names.py", "src/app/labels.py")
    _commit(repo, "chore: drop legacy parser, rename names")


def _invoke(runner: CliRunner, repo: Path, *args: str, exit_code: int = 0) -> None:
    try:
        result = runner.invoke(cli, [*args, str(repo)], catch_exceptions=False)
        assert result.exit_code == exit_code, result.output
    finally:
        release_update_lock(repo)


def _rows(conn: sqlite3.Connection, sql: str) -> list[tuple]:
    return sorted(conn.execute(sql).fetchall(), key=repr)


def _git_metadata(conn: sqlite3.Connection) -> list[tuple]:
    columns = [
        row[1]
        for row in conn.execute("PRAGMA table_info(git_metadata)")
        if row[1] not in _GIT_METADATA_SKIPPED
    ]
    return _rows(conn, f"SELECT {', '.join(columns)} FROM git_metadata")


def _kg_summaries(repo: Path) -> list[tuple]:
    kg = json.loads((repo / ".repowise" / "knowledge-graph.json").read_text(encoding="utf-8"))
    return sorted((n["id"], n.get("summary", "")) for n in kg["nodes"])


def _store(repo: Path) -> dict[str, list[tuple]]:
    db = repo / ".repowise" / "wiki.db"
    with closing(sqlite3.connect(db)) as conn:
        return {
            "kg_summaries": _kg_summaries(repo),
            "graph_nodes": _rows(
                conn,
                "SELECT node_id, node_type, community_id, community_meta_json, "
                "file_path, start_line, end_line FROM graph_nodes",
            ),
            "graph_edges": _rows(
                conn,
                "SELECT source_node_id, target_node_id, edge_type, imported_names_json, "
                "confidence, hint_source, resolution_origin, call_lines_json "
                "FROM graph_edges",
            ),
            "graph_metrics": _rows(conn, "SELECT node_id, community_id FROM graph_metrics"),
            "fix_events": _rows(
                conn,
                "SELECT fix_sha, file_path, shape_kind, old_ranges_json, "
                "inducing_shas_json, symbol_ids_json, attribution FROM fix_events",
            ),
            "git_metadata": _git_metadata(conn),
            # Open rows only: an update keeps resolved plans as payoff history.
            "refactoring_suggestions": _rows(
                conn,
                "SELECT public_id, file_path, target_symbol FROM refactoring_suggestions "
                "WHERE status = 'open'",
            ),
            "health_findings": _rows(
                conn,
                "SELECT public_id, file_path, biomarker_type, function_name FROM health_findings "
                "WHERE status = 'open'",
            ),
        }


@pytest.mark.parametrize(
    ("update_args", "graph_delta_known"),
    [(("--index-only",), True), ((), True), (("--index-only",), False)],
    ids=["index-only", "docs", "graph-delta-unknown"],
)
def test_update_store_matches_init_at_the_same_commit(
    tmp_path: Path, monkeypatch, update_args: tuple[str, ...], graph_delta_known: bool
) -> None:
    if not graph_delta_known:
        monkeypatch.setattr(
            "repowise.core.pipeline.incremental.graph._graph_delta",
            lambda *_args, **_kwargs: Unknown(NO_SNAPSHOT),
        )
    incremental = tmp_path / "incremental" / "repo"
    _seed(incremental)
    runner = CliRunner()
    monkeypatch.setenv(
        "REPOWISE_DB_URL", f"sqlite+aiosqlite:///{incremental / '.repowise' / 'wiki.db'}"
    )
    _invoke(runner, incremental, *_INIT)
    util = "file:src/app/util.py"
    stale_util = dict(_kg_summaries(incremental))[util]

    _advance(incremental)
    _invoke(runner, incremental, "update", *update_args, "--no-workspace", "--no-agents")

    control = tmp_path / "control" / "repo"
    shutil.copytree(incremental, control, ignore=shutil.ignore_patterns(".repowise"))
    monkeypatch.setenv(
        "REPOWISE_DB_URL", f"sqlite+aiosqlite:///{control / '.repowise' / 'wiki.db'}"
    )
    _invoke(runner, control, *_INIT)

    expected = _store(control)
    assert expected["fix_events"], "fixture must produce a fix event"
    assert ("src/app/caller.py::run", "src/app/helpers.py::helper", "calls") in {
        edge[:3] for edge in expected["graph_edges"]
    }, "fixture must move the call target of an unchanged file"
    assert "helper" in stale_util and dict(expected["kg_summaries"])[util] != stale_util, (
        "fixture must change a file's floor summary"
    )
    with closing(sqlite3.connect(control / ".repowise" / "wiki.db")) as conn:
        assert conn.execute(
            "SELECT commit_count_total FROM git_metadata WHERE file_path = ?",
            ("src/app/fixtures/sample.py",),
        ).fetchone() == (1,), "fixture must index a file the traverser skips"
    actual = _store(incremental)
    bad = [table for table, rows in expected.items() if actual[table] != rows]
    assert not bad, bad
    _assert_centrality_matches(control, incremental)
    assert _views(incremental) == _views(control)


def _branchy(name: str) -> str:
    # A name of its own per condition, or the function reads as one dispatch.
    args = "abcdefgh"
    body = "".join(f"    if {arg} > {i}:\n        total += {arg}\n" for i, arg in enumerate(args))
    return f"def {name}({', '.join(args)}):\n    total = 0\n{body}    return total\n"


def _health_rows(repo: Path) -> tuple[list[tuple], list[tuple]]:
    with closing(sqlite3.connect(repo / ".repowise" / "wiki.db")) as conn:
        return (
            _rows(
                conn,
                "SELECT file_path, has_test_file, duplication_pct, score, defect_score, "
                "maintainability_score, "
                "structure_deduction, history_deduction FROM health_file_metrics",
            ),
            _rows(
                conn,
                "SELECT file_path, biomarker_type, function_name, severity, health_impact, "
                "reason, details_json FROM health_findings WHERE status = 'open'",
            ),
        )


def test_a_test_added_or_removed_moves_its_unchanged_file(tmp_path: Path, monkeypatch) -> None:
    """The files a commit's tests import are not in the commit; their verdict is."""
    incremental = tmp_path / "incremental" / "repo"
    incremental.mkdir(parents=True)
    _git(incremental, "init", "-q")
    _write(
        incremental,
        {
            "src/app/__init__.py": "",
            "src/app/gains.py": _branchy("gains"),
            "src/app/loses.py": _branchy("loses"),
            "src/app/other.py": "def other():\n    return 1\n",
            "src/inline.rs": "fn one() -> i32 { 1 }\n\n#[cfg(test)]\nmod tests {}\n",
            "tests/test_loses.py": (
                "from app.loses import loses\n\n\ndef test_loses():\n    assert loses(*range(8)) >= 0\n"
            ),
            "pyproject.toml": "[project]\nname = 'parity'\n",
        },
    )
    _commit(incremental, "feat: seed")
    runner = CliRunner()
    monkeypatch.setenv(
        "REPOWISE_DB_URL", f"sqlite+aiosqlite:///{incremental / '.repowise' / 'wiki.db'}"
    )
    _invoke(runner, incremental, *_INIT)
    before = {row[0]: row[1] for row in _health_rows(incremental)[0]}
    assert (before["src/app/gains.py"], before["src/app/loses.py"]) == (0, 1)

    (incremental / "tests/test_loses.py").unlink()
    _write(
        incremental,
        {
            "tests/test_gains.py": (
                "from app.gains import gains\n\n\ndef test_gains():\n    assert gains(*range(8)) >= 0\n"
            )
        },
    )
    _commit(incremental, "test: cover gains")
    _invoke(runner, incremental, "update", "--index-only", "--no-workspace", "--no-agents")

    control = tmp_path / "control" / "repo"
    shutil.copytree(incremental, control, ignore=shutil.ignore_patterns(".repowise"))
    monkeypatch.setenv(
        "REPOWISE_DB_URL", f"sqlite+aiosqlite:///{control / '.repowise' / 'wiki.db'}"
    )
    _invoke(runner, control, *_INIT)

    metrics, findings = _health_rows(control)
    tested = {row[0]: row[1] for row in metrics}
    assert (tested["src/app/gains.py"], tested["src/app/loses.py"]) == (1, 0)
    assert tested["src/inline.rs"] == 1
    untested = {row[0] for row in findings if row[1] == "untested_complexity"}
    assert untested == {"src/app/loses.py"}, "fixture must move a finding, not only the flag"
    assert _health_rows(incremental) == (metrics, findings)


def _steps_of(name: str, lines: int, branches: int = 0) -> str:
    """A function with a line per change to come, and enough branches to be a hotspot."""
    args = [f"a{i}" for i in range(branches)]
    body = "".join(f"    s{i} = 0\n" for i in range(lines))
    body += "".join(f"    if {a} > {i}:\n        s0 += {a}\n" for i, a in enumerate(args))
    return f"def {name}({', '.join(args)}):\n{body}    return s0\n\n\n"


def test_a_moved_hotspot_bar_judges_the_files_it_was_not_moved_by(
    tmp_path: Path, monkeypatch
) -> None:
    """The bar is over the whole repository, and a commit touches a few files of it."""
    incremental = tmp_path / "incremental" / "repo"
    incremental.mkdir(parents=True)
    _git(incremental, "init", "-q")
    hot, plain = "src/app/hot.py", "src/app/plain.py"
    # Two methods of one name, so counts kept by name would give another bar.
    twins = "".join(
        f"class {c}:\n" + "".join(f"    {row}\n" if row else "\n" for row in body.split("\n"))
        for c in ("One", "Two")
        for body in [_steps_of("run", 9).rstrip()]
    )
    _write(
        incremental,
        {
            hot: _steps_of("six", 9, 11) + _steps_of("eight", 9, 11),
            plain: _steps_of("plain", 9) + twins,
            "pyproject.toml": "[project]\nname = 'parity'\n",
        },
    )
    _commit(incremental, "feat: seed")

    def change(path: str, function: str, line: int, nth: int = 0) -> None:
        text = (incremental / path).read_text(encoding="utf-8")
        at = -1
        for _ in range(nth + 1):
            at = text.index(f"def {function}(", at + 1)
        at = text.index(f"s{line} = 0", at)
        _write(incremental, {path: text[:at] + f"s{line} = 1" + text[at + len("s0 = 0") :]})

    for i in range(1, 8):
        if i < 6:
            change(hot, "six", i)
        change(hot, "eight", i)
        _commit(incremental, f"feat: change {i}")
        if i < 6:
            change(plain, "run", i)
        change(plain, "run", i, nth=1)
        _commit(incremental, f"feat: change plain {i}")
    runner = CliRunner()

    def bar_and_hotspots(repo: Path) -> tuple[int | None, set]:
        with closing(sqlite3.connect(repo / ".repowise" / "wiki.db")) as conn:
            ((bar,),) = conn.execute("SELECT function_mod_p80 FROM repositories").fetchall()
        findings = _health_rows(repo)[1]
        return bar, {row[2] for row in findings if row[1] == "function_hotspot"}

    def use(repo: Path) -> None:
        monkeypatch.setenv(
            "REPOWISE_DB_URL", f"sqlite+aiosqlite:///{repo / '.repowise' / 'wiki.db'}"
        )

    use(incremental)
    _invoke(runner, incremental, *_INIT)
    assert bar_and_hotspots(incremental) == (8, {"eight"})

    def lower() -> None:
        text = "".join(_steps_of(f"small{i}", 2) for i in range(10))
        for i in range(5):
            _write(incremental, {"src/app/small.py": text + f"\nN = {i}\n"})
            _commit(incremental, f"feat: small {i}")

    def rename() -> None:
        _git(incremental, "mv", hot, "src/app/moved.py")
        _commit(incremental, "refactor: rename")

    def delete() -> None:
        (incremental / "src/app/small.py").unlink()
        _commit(incremental, "chore: drop small")

    def edit() -> None:
        for i in range(6, 9):
            change("src/app/moved.py", "six", i)
            _commit(incremental, f"feat: change moved {i}")

    def grow() -> None:
        # Past the size whose blame health reads.
        text = (incremental / "src/app/moved.py").read_text(encoding="utf-8")
        _write(incremental, {"src/app/moved.py": text + f"# {'x' * 77}\n" * 1400})
        _commit(incremental, "docs: notes")

    def empty() -> None:
        _write(incremental, {"src/app/moved.py": "A = 1\n", plain: "B = 1\n"})
        _commit(incremental, "refactor: constants")

    def update() -> None:
        _invoke(runner, incremental, "update", "--index-only", "--no-workspace", "--no-agents")

    def rescore_in_a_workspace() -> None:
        asyncio.run(update_single_repo_index(incremental, rescore_health=True))

    for step, (move, follow, expected) in enumerate(
        (
            (lower, update, (6, {"six", "eight"})),
            (rename, update, (6, {"six", "eight"})),
            (delete, update, (8, {"eight"})),
            (edit, rescore_in_a_workspace, (9, {"six"})),
            (grow, rescore_in_a_workspace, (8, set())),
            (empty, update, (None, set())),
        )
    ):
        move()
        use(incremental)
        follow()
        control = tmp_path / f"control{step}" / "repo"
        shutil.copytree(incremental, control, ignore=shutil.ignore_patterns(".repowise"))
        use(control)
        _invoke(runner, control, *_INIT)
        assert bar_and_hotspots(incremental) == bar_and_hotspots(control)
        assert _health_rows(incremental) == _health_rows(control)
        assert bar_and_hotspots(incremental) == expected

    # An index from before the counts were kept: its bar stays, whatever a run blames.
    db = incremental / ".repowise" / "wiki.db"
    for follow in (update, rescore_in_a_workspace):
        with closing(sqlite3.connect(db)) as conn, conn:
            conn.execute("UPDATE repositories SET function_churn = NULL, function_mod_p80 = 7")
        lower()
        use(incremental)
        follow()
        with closing(sqlite3.connect(db)) as conn:
            kept = conn.execute("SELECT function_churn, function_mod_p80 FROM repositories")
            assert kept.fetchall() == [(None, 7)]


def test_a_copied_assertion_block_edited_on_one_side_moves_the_other(
    tmp_path: Path, monkeypatch
) -> None:
    """New expected values leave the clone as long as it was, and the blocks no longer equal."""
    incremental = tmp_path / "incremental" / "repo"
    incremental.mkdir(parents=True)
    _git(incremental, "init", "-q")

    def checks(name: str, value: int) -> str:
        fields = ("price", "weight", "height", "width", "depth", "label", "stock", "owner")
        body = "".join(f"    assert row.{field} == {value}\n" for field in fields)
        return f"def test_{name}():\n    row = load(1, 2, 3)\n{body}"

    _write(
        incremental,
        {
            "src/app/rows.py": "def load(a, b, c):\n    return a\n",
            "tests/test_one.py": checks("one", 7),
            "tests/test_two.py": checks("two", 7),
            "pyproject.toml": "[project]\nname = 'parity'\n",
        },
    )
    _commit(incremental, "feat: seed")
    runner = CliRunner()
    monkeypatch.setenv(
        "REPOWISE_DB_URL", f"sqlite+aiosqlite:///{incremental / '.repowise' / 'wiki.db'}"
    )
    _invoke(runner, incremental, *_INIT)
    copied = {row[0] for row in _health_rows(incremental)[1] if "assertion_block" in row[1]}
    assert copied == {"tests/test_one.py", "tests/test_two.py"}

    _write(incremental, {"tests/test_two.py": checks("two", 8)})
    _commit(incremental, "test: new values")
    _invoke(runner, incremental, "update", "--index-only", "--no-workspace", "--no-agents")

    control = tmp_path / "control" / "repo"
    shutil.copytree(incremental, control, ignore=shutil.ignore_patterns(".repowise"))
    monkeypatch.setenv(
        "REPOWISE_DB_URL", f"sqlite+aiosqlite:///{control / '.repowise' / 'wiki.db'}"
    )
    _invoke(runner, control, *_INIT)
    after = _health_rows(control)
    assert not [row for row in after[1] if "assertion_block" in row[1]]
    assert _health_rows(incremental) == after


def test_a_clone_added_or_removed_moves_its_unchanged_partner(tmp_path: Path, monkeypatch) -> None:
    """Both sides of a clone read as duplicated, and a commit may touch only one."""
    incremental = tmp_path / "incremental" / "repo"
    incremental.mkdir(parents=True)
    _git(incremental, "init", "-q")
    copied = "\n\n".join(
        f"def {name}(rows, limit):\n    out = []\n    for row in rows:\n"
        f"        if row.{name} > limit:\n            out.append(row.{name} * 2)\n"
        f"        elif row.{name} == limit:\n            out.append(limit)\n"
        f"        else:\n            out.extend([row.{name}, limit, len(rows)])\n    return out\n"
        for name in ("price", "weight", "height")
    )
    plain = "def only():\n    return 1\n"
    _write(
        incremental,
        {
            "src/app/gains.py": copied,
            "src/app/gains_copy.py": plain,
            "src/web/loses.py": copied.replace("limit", "bound").replace("rows", "items") + plain,
            "src/web/loses_copy.py": copied.replace("limit", "bound").replace("rows", "items"),
            "pyproject.toml": "[project]\nname = 'parity'\n",
        },
    )
    _commit(incremental, "feat: seed")
    runner = CliRunner()
    monkeypatch.setenv(
        "REPOWISE_DB_URL", f"sqlite+aiosqlite:///{incremental / '.repowise' / 'wiki.db'}"
    )
    _invoke(runner, incremental, *_INIT)
    before = _health_rows(incremental)

    _write(incremental, {"src/app/gains_copy.py": copied, "src/web/loses_copy.py": plain})
    _commit(incremental, "refactor: move the copy")
    _invoke(runner, incremental, "update", "--index-only", "--no-workspace", "--no-agents")

    control = tmp_path / "control" / "repo"
    shutil.copytree(incremental, control, ignore=shutil.ignore_patterns(".repowise"))
    monkeypatch.setenv(
        "REPOWISE_DB_URL", f"sqlite+aiosqlite:///{control / '.repowise' / 'wiki.db'}"
    )
    _invoke(runner, control, *_INIT)
    after = _health_rows(control)

    for path in ("src/app/gains.py", "src/web/loses.py"):
        assert [r for r in before[1] if r[0] == path and r[1] == "dry_violation"] != [
            r for r in after[1] if r[0] == path and r[1] == "dry_violation"
        ], f"fixture must move {path}"
    assert _health_rows(incremental) == after


def _activity(repo: Path) -> str:
    with closing(sqlite3.connect(repo / ".repowise" / "wiki.db")) as conn:
        ((content,),) = conn.execute(
            "SELECT content FROM wiki_pages WHERE target_path = 'onboarding/active_landscape'"
        ).fetchall()
    return content


def test_a_changed_hotspot_without_a_test_keeps_its_finding(tmp_path: Path, monkeypatch) -> None:
    """The fresh history of a changed file has no rank until the other files' rows join it."""
    incremental = tmp_path / "incremental" / "repo"
    _seed(incremental)
    runner = CliRunner()

    def edit(turn: int) -> None:
        body = "".join(f"    x{i} = {turn} + {i}\n" for i in range(60))
        _write(incremental, {"src/app/core.py": f"def core(x):\n{body}    return x\n"})
        _commit(incremental, f"feat: core {turn}")

    def use(repo: Path) -> None:
        monkeypatch.setenv(
            "REPOWISE_DB_URL", f"sqlite+aiosqlite:///{repo / '.repowise' / 'wiki.db'}"
        )

    def health(repo: Path) -> list[tuple]:
        with closing(sqlite3.connect(repo / ".repowise" / "wiki.db")) as conn:
            return _rows(
                conn,
                "SELECT m.score, f.biomarker_type, f.severity FROM health_file_metrics m "
                "LEFT JOIN health_findings f ON f.file_path = m.file_path "
                "AND f.biomarker_type != 'ungoverned_hotspot' "  # not of the health pass
                "WHERE m.file_path = 'src/app/core.py'",
            )

    for turn in range(4):
        edit(turn)
    user = "from app.core import core\n\n\ndef use{0}():\n    return core({0})\n"
    _write(incremental, {f"src/app/user{i}.py": user.format(i) for i in range(5)})
    _commit(incremental, "feat: users")
    use(incremental)
    _invoke(runner, incremental, *_INIT)
    edit(4)
    _invoke(runner, incremental, "update", "--index-only", "--no-workspace", "--no-agents")

    control = tmp_path / "control" / "repo"
    shutil.copytree(incremental, control, ignore=shutil.ignore_patterns(".repowise"))
    use(control)
    _invoke(runner, control, *_INIT)

    found = health(incremental)
    assert "untested_hotspot" in {row[1] for row in found}
    assert found == health(control)


def test_project_activity_counts_the_same_files_on_a_full_update(tmp_path: Path, monkeypatch) -> None:
    """Two unchanged files whose origin only their text and the remote's name tell."""
    incremental = tmp_path / "incremental" / "repo"
    incremental.mkdir(parents=True)
    generated = "# Code generated by tablegen. DO NOT EDIT.\nTABLE = {}\n"
    own_release = "/*! lens v1.2.{} | MIT License */\nfunction lens() {{ return 1; }}\n"
    _git(incremental, "init", "-q")
    _git(incremental, "remote", "add", "origin", "https://github.com/acme/lens.git")
    for n in range(6):
        _write(
            incremental,
            {
                **{f"src/app/m{i}.py": f"def f{i}():\n    return {n}\n" for i in range(12)},
                "src/app/tables.py": generated.format(n),
                "src/web/lens.js": own_release.format(n),
            },
        )
        _commit(incremental, f"feat: step {n}")
    runner = CliRunner()
    monkeypatch.setenv(
        "REPOWISE_DB_URL", f"sqlite+aiosqlite:///{incremental / '.repowise' / 'wiki.db'}"
    )
    _invoke(runner, incremental, *_INIT)
    first = _activity(incremental)
    assert "13 code files changed, 78 times" in first
    assert "tables.py" not in first

    _write(incremental, {"src/app/m0.py": "def f0():\n    return 'new'\n"})
    _commit(incremental, "feat: one more")
    _invoke(runner, incremental, "update", "--full", "--no-workspace", "--no-agents")

    control = tmp_path / "control" / "repo"
    shutil.copytree(incremental, control, ignore=shutil.ignore_patterns(".repowise"))
    monkeypatch.setenv(
        "REPOWISE_DB_URL", f"sqlite+aiosqlite:///{control / '.repowise' / 'wiki.db'}"
    )
    _invoke(runner, control, *_INIT)
    assert "13 code files changed, 79 times" in _activity(incremental)
    assert _activity(incremental) == _activity(control)

    # An excluded file is still on disk and in git.
    config = incremental / ".repowise" / "config.yaml"
    with config.open("a", encoding="utf-8") as out:
        out.write("\nexclude_patterns: [src/app/m1.py]\n")
    monkeypatch.setenv(
        "REPOWISE_DB_URL", f"sqlite+aiosqlite:///{incremental / '.repowise' / 'wiki.db'}"
    )
    _invoke(runner, incremental, "update", "--full", "--no-workspace", "--no-agents")
    assert "12 code files changed, 73 times" in _activity(incremental)


def _views(repo: Path) -> dict[str, object]:
    """The graph and C4 views a reader of this store is served, repo id masked."""
    import asyncio
    from dataclasses import asdict

    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

    from repowise.core.persistence import Repository
    from repowise.server.services import c4_builder
    from repowise.server.services.c4_builder.serialize import build_architecture_view_response
    from repowise.server.services.graph_views import (
        Population,
        build_architecture_graph,
        build_community_slice,
    )

    everything = Population(include_tests=True, include_examples=True, include_docs=True)

    async def read() -> dict[str, object]:
        engine = create_async_engine(f"sqlite+aiosqlite:///{repo / '.repowise' / 'wiki.db'}")
        try:
            async with async_sessionmaker(engine, class_=AsyncSession)() as session:
                repo_id = (await session.execute(select(Repository.id))).scalar_one()
                arch = await build_architecture_graph(session, repo_id, population=everything)
                l2 = await c4_builder.build_l2(session, repo_id)
                views: dict[str, object] = {
                    "architecture": arch.model_dump(mode="json"),
                    "slices": [
                        (
                            await build_community_slice(
                                session, repo_id, node.community_id, population=everything
                            )
                        ).model_dump(mode="json")
                        for node in arch.nodes
                    ],
                    "l1": asdict(await c4_builder.build_l1(session, repo_id)),
                    "l2": asdict(l2),
                    "l3": [
                        asdict(await c4_builder.build_l3(session, repo_id, c.id))
                        for c in l2.containers
                    ],
                    "view": (
                        await build_architecture_view_response(
                            session, repo_id, include_symbols=False
                        )
                    ).model_dump(mode="json"),
                }
        finally:
            await engine.dispose()
        masked = json.loads(json.dumps(views, default=str).replace(repo_id, "<repo>"))
        # The architecture view lists nodes and edges in row order, which follows
        # the order the rows were written in, not what they hold.
        for key in ("nodes", "edges"):
            masked["view"][key] = sorted(masked["view"][key], key=json.dumps)
        return masked

    return asyncio.run(read())


def _centrality(repo: Path) -> dict[str, dict[str, tuple]]:
    with closing(sqlite3.connect(repo / ".repowise" / "wiki.db")) as conn:
        return {
            table: {
                row[0]: row[1:]
                for row in conn.execute(f"SELECT node_id, pagerank, betweenness FROM {table}")
            }
            for table in ("graph_nodes", "graph_metrics")
        }


def _assert_centrality_matches(control: Path, incremental: Path) -> None:
    """Centrality equals init's within the persist gate's float tolerance.

    The update writes these through the gate, which keeps a stored value that
    differs from the fresh one by no more than ``_CENTRALITY_ATOL``.
    """
    from repowise.core.persistence.crud.graph import _CENTRALITY_ATOL

    expected = _centrality(control)
    actual = _centrality(incremental)
    for table, rows in expected.items():
        assert rows.keys() == actual[table].keys(), table
        assert any(value[0] for value in rows.values()), f"{table} must carry pagerank"
        for node_id, values in rows.items():
            assert actual[table][node_id] == pytest.approx(values, rel=0, abs=_CENTRALITY_ATOL), (
                table,
                node_id,
            )


def _kg_graph(repo: Path) -> tuple[str, list[str]]:
    kg = json.loads((repo / ".repowise" / "knowledge-graph.json").read_text(encoding="utf-8"))
    nodes = sorted(json.dumps(n, sort_keys=True) for n in kg["nodes"] + kg["edges"])
    state = json.loads((repo / ".repowise" / "state.json").read_text(encoding="utf-8"))
    return state["knowledge_graph"]["fingerprint"], nodes


def test_same_shape_edit_refreshes_the_changed_file_nodes(tmp_path: Path, monkeypatch) -> None:
    """An edit that keeps the graph's shape skips the KG rebuild; the changed
    file's node still matches what a fresh init writes."""
    incremental = tmp_path / "incremental" / "repo"
    _seed(incremental)
    runner = CliRunner()
    monkeypatch.setenv(
        "REPOWISE_DB_URL", f"sqlite+aiosqlite:///{incremental / '.repowise' / 'wiki.db'}"
    )
    _invoke(runner, incremental, *_INIT)
    fingerprint, before = _kg_graph(incremental)

    # Renamed in place: the same nodes, edges and communities, a new top symbol.
    _write(incremental, {"src/app/names.py": "def title(x):\n    # renamed\n    return str(x)\n"})
    _commit(incremental, "refactor: rename label")
    _invoke(runner, incremental, "update", "--index-only", "--no-workspace", "--no-agents")

    control = tmp_path / "control" / "repo"
    shutil.copytree(incremental, control, ignore=shutil.ignore_patterns(".repowise"))
    monkeypatch.setenv(
        "REPOWISE_DB_URL", f"sqlite+aiosqlite:///{control / '.repowise' / 'wiki.db'}"
    )
    _invoke(runner, control, *_INIT)

    expected_fingerprint, expected = _kg_graph(control)
    assert expected_fingerprint == fingerprint, "fixture must keep the graph's shape"
    assert expected != before, "fixture must move the changed file's node"
    assert _kg_graph(incremental) == (fingerprint, expected)


def test_update_after_a_force_push_matches_init(tmp_path: Path, monkeypatch) -> None:
    """History rewritten under a warm commit cache: the update still writes
    what a fresh init at the new head writes. A commit limit of 2 sends the
    walk below the window, so the deep-region cache is exercised too."""
    incremental = tmp_path / "incremental" / "repo"
    _seed(incremental)
    _advance(incremental)
    runner = CliRunner()
    monkeypatch.setenv(
        "REPOWISE_DB_URL", f"sqlite+aiosqlite:///{incremental / '.repowise' / 'wiki.db'}"
    )
    _invoke(runner, incremental, *_INIT, "--commit-limit", "2")
    assert (incremental / ".repowise" / "commit_deep_cache.json").is_file()

    # Force push: drop the last two commits and land a different one.
    _git(incremental, "reset", "-q", "--hard", "HEAD~2")
    _write(incremental, {"src/app/caller.py": _A["src/app/caller.py"] + "\n# rewritten\n"})
    _commit(incremental, "fix: caller rewritten after the force push")
    _invoke(runner, incremental, "update", "--index-only", "--no-workspace", "--no-agents")

    control = tmp_path / "control" / "repo"
    shutil.copytree(incremental, control, ignore=shutil.ignore_patterns(".repowise"))
    monkeypatch.setenv(
        "REPOWISE_DB_URL", f"sqlite+aiosqlite:///{control / '.repowise' / 'wiki.db'}"
    )
    _invoke(runner, control, *_INIT, "--commit-limit", "2")

    expected, actual = _store(control), _store(incremental)
    bad = [table for table, rows in expected.items() if actual[table] != rows]
    assert not bad, bad


_REGISTRAR = {
    "src/app/__init__.py": "",
    "src/app/registry.py": (
        "_RULES = []\n\n\ndef rule(fn):\n    _RULES.append(fn)\n    return fn\n\n\n"
        "def run(value):\n    return [check(value) for check in _RULES]\n"
    ),
    "src/app/checks_a.py": (
        "from app.registry import rule\n\n\n@rule\ndef check_a(value):\n    return value + 1\n"
    ),
    "src/app/checks_b.py": (
        "from app.registry import rule\nfrom app.util import helper\n\n\n"
        "@rule\ndef check_b(value):\n    return helper(value)\n"
    ),
    "src/app/util.py": "def helper(value):\n    return value + 1\n",
    "pyproject.toml": "[project]\nname = 'registrar'\n",
    ".gitignore": ".repowise/\n",
}


def _graph_update(repo: Path) -> dict:
    state = json.loads((repo / ".repowise" / "state.json").read_text(encoding="utf-8"))
    return state["graph_update"]


def test_editing_one_decorated_file_keeps_the_graph_patchable(
    tmp_path: Path, monkeypatch
) -> None:
    """A decorator that registers two files' functions: an update that
    reconciles one of them keeps the decorator's edge into the other, so the
    store matches the graph and the next update patches from its snapshot."""
    incremental = tmp_path / "incremental" / "repo"
    incremental.mkdir(parents=True)
    _write(incremental, _REGISTRAR)
    _git(incremental, "init", "-q")
    _commit(incremental, "seed")
    runner = CliRunner()
    monkeypatch.setenv(
        "REPOWISE_DB_URL", f"sqlite+aiosqlite:///{incremental / '.repowise' / 'wiki.db'}"
    )
    _invoke(runner, incremental, *_INIT)

    # A util.py edit reconciles its caller check_b but not the decorator's file;
    # a checks_a.py edit reconciles the decorator's file but not check_b.
    util = _REGISTRAR["src/app/util.py"]
    edits = [
        ("src/app/util.py", util.replace("+ 1", "+ 2")),
        ("src/app/checks_a.py", _REGISTRAR["src/app/checks_a.py"].replace("+ 1", "+ 5")),
        ("src/app/util.py", util.replace("+ 1", "+ 3")),
    ]
    for path, text in edits:
        _write(incremental, {path: text})
        _commit(incremental, f"chore: edit {path}")
        _invoke(runner, incremental, "update", "--index-only", "--no-workspace", "--no-agents")
        assert _graph_update(incremental)["mode"] == "patch", (path, _graph_update(incremental))

    control = tmp_path / "control" / "repo"
    shutil.copytree(incremental, control, ignore=shutil.ignore_patterns(".repowise"))
    monkeypatch.setenv(
        "REPOWISE_DB_URL", f"sqlite+aiosqlite:///{control / '.repowise' / 'wiki.db'}"
    )
    _invoke(runner, control, *_INIT)

    expected = _store(control)["graph_edges"]
    registrations = {
        edge[:2] for edge in expected if edge[5] == "decorator_registration"
    }
    assert registrations == {
        ("src/app/registry.py::rule", "src/app/checks_a.py::check_a"),
        ("src/app/registry.py::rule", "src/app/checks_b.py::check_b"),
    }, "fixture must register both checks"
    assert _store(incremental)["graph_edges"] == expected


def _timings(repo: Path) -> dict[str, float]:
    state = json.loads((repo / ".repowise" / "state.json").read_text(encoding="utf-8"))
    return state["phase_timings"]


def _node_rows(repo: Path) -> dict[str, list[tuple]]:
    """Every column of the node tables, write stamps included."""
    with closing(sqlite3.connect(repo / ".repowise" / "wiki.db")) as conn:
        return {
            table: _rows(conn, f"SELECT * FROM {table}")
            for table in ("graph_nodes", "graph_metrics", "graph_node_membership")
        }


def _assert_store_matches_init(
    tmp_path: Path, monkeypatch, incremental: Path, name: str, *, exit_code: int = 0
) -> None:
    runner = CliRunner()
    control = tmp_path / name / "repo"
    shutil.copytree(incremental, control, ignore=shutil.ignore_patterns(".repowise"))
    monkeypatch.setenv(
        "REPOWISE_DB_URL", f"sqlite+aiosqlite:///{control / '.repowise' / 'wiki.db'}"
    )
    _invoke(runner, control, *_INIT, exit_code=exit_code)
    expected, actual = _store(control), _store(incremental)
    bad = [table for table, rows in expected.items() if actual[table] != rows]
    assert not bad, bad
    _assert_centrality_matches(control, incremental)
    monkeypatch.setenv(
        "REPOWISE_DB_URL", f"sqlite+aiosqlite:///{incremental / '.repowise' / 'wiki.db'}"
    )


def test_an_update_that_leaves_the_graph_unchanged_keeps_its_snapshot(
    tmp_path: Path, monkeypatch
) -> None:
    """An edit no graph step reads replays the last update's graph metrics,
    writes no graph node row, leaves the snapshot file as it was, and the
    store ends as init's. An edge change computes the metrics afresh."""
    incremental = tmp_path / "incremental" / "repo"
    incremental.mkdir(parents=True)
    _write(incremental, {**_REGISTRAR, "NOTES.txt": "first\n"})
    _git(incremental, "init", "-q")
    _commit(incremental, "seed")
    runner = CliRunner()
    monkeypatch.setenv(
        "REPOWISE_DB_URL", f"sqlite+aiosqlite:///{incremental / '.repowise' / 'wiki.db'}"
    )
    _invoke(runner, incremental, *_INIT)
    snapshot = incremental / ".repowise" / "graph_seed_edges.pkl"

    # Init primes its metrics before the co-change edges go in, so the first
    # update computes them on the final graph and stores them with the snapshot.
    _write(incremental, {"NOTES.txt": "second\n"})
    _commit(incremental, "docs: notes")
    _invoke(runner, incremental, "update", "--index-only", "--no-workspace", "--no-agents")

    assert _graph_update(incremental)["mode"] == "patch", _graph_update(incremental)
    assert "metrics" not in _graph_update(incremental)
    assert "rebuild.metrics" in _timings(incremental)
    before = (snapshot.read_bytes(), snapshot.stat().st_mtime_ns)
    rows = _node_rows(incremental)
    assert rows["graph_nodes"] and rows["graph_metrics"]

    _write(incremental, {"NOTES.txt": "third\n"})
    _commit(incremental, "docs: more notes")
    _invoke(runner, incremental, "update", "--index-only", "--no-workspace", "--no-agents")

    assert _graph_update(incremental)["mode"] == "patch", _graph_update(incremental)
    record = _graph_update(incremental)
    assert record["metrics"] == "reused"
    assert record["moved"] == {"nodes": 0, "edges": 0}
    assert record["edited_files"] == 1 < record["indexed_files"]
    timings = _timings(incremental)
    assert "rebuild.metrics" not in timings
    assert "persist.graph_nodes.upsert" not in timings
    assert _node_rows(incremental) == rows
    assert (snapshot.read_bytes(), snapshot.stat().st_mtime_ns) == before
    assert not snapshot.with_name("graph_seed_edges.pkl.kept").exists()
    _assert_store_matches_init(tmp_path, monkeypatch, incremental, "control-unchanged")

    # An edge change computes afresh, rewrites the snapshot, and the update
    # still patches from the kept file.
    util = "def helper(value):\n    return value + 2\n\n\ndef other():\n    return helper(1)\n"
    _write(incremental, {"src/app/util.py": util})
    _commit(incremental, "feat: other")
    _invoke(runner, incremental, "update", "--index-only", "--no-workspace", "--no-agents")

    assert _graph_update(incremental)["mode"] == "patch", _graph_update(incremental)
    assert "metrics" not in _graph_update(incremental)
    assert "rebuild.metrics" in _timings(incremental)
    assert snapshot.read_bytes() != before[0]
    _assert_store_matches_init(tmp_path, monkeypatch, incremental, "control-changed")


# Renaming ``old`` to ``later`` takes one unchanged file's call edge away and gives
# another one: the edge count stays, so only the rows show a store left behind.
# Both reach it through a package that re-exports it, so nothing else ties them to it.
_RENAMED_CALLEE = {
    "src/app/__init__.py": "",
    "src/app/util.py": "def old(value):\n    return value + 1\n",
    "src/app/api.py": "from app.util import *\n",
    "src/app/loses.py": "from app.api import old\n\n\ndef loses(value):\n    return old(value)\n",
    "src/app/gains.py": (
        "from app.api import later\n\n\ndef gains(value):\n    return later(value)\n"
    ),
    "src/app/other.py": "def other(value):\n    return value\n",
    "pyproject.toml": "[project]\nname = 'renamed'\n",
    ".gitignore": ".repowise/\n",
}


async def _raises_async(*_args: object, **_kwargs: object) -> None:
    raise RuntimeError("the write failed")


def _fail_edges(patch: pytest.MonkeyPatch) -> None:
    patch.setattr("repowise.core.pipeline.persist.persist_incremental_edges", _raises_async)


def _fail_edges_in_an_earlier_release(patch: pytest.MonkeyPatch) -> None:
    """It saved the snapshot all the same, in the format before this one."""
    _fail_edges(patch)
    patch.setattr("repowise.core.pipeline.incremental.persist_index.GRAPH_ROW_STEPS", frozenset())
    patch.setattr("repowise.core.pipeline.incremental.graph_seed._CACHE_VERSION", 2)


def _fail_nodes(patch: pytest.MonkeyPatch) -> None:
    patch.setattr("repowise.core.pipeline.persist.persist_graph_nodes", _raises_async)


def _turn_the_incremental_graph_off(patch: pytest.MonkeyPatch) -> None:
    patch.setenv("REPOWISE_INCREMENTAL_GRAPH", "0")


def _hold_the_snapshot_open(patch: pytest.MonkeyPatch) -> None:
    """The snapshot can be read, not moved, replaced or removed: another program has it open."""
    name = "graph_seed_edges.pkl"
    replace, unlink = os.replace, Path.unlink

    def held(path: object) -> bool:
        return Path(str(path)).name == name

    def replace_(src, dst, *args, **kwargs):
        if held(src) or held(dst):
            raise PermissionError("file is in use")
        return replace(src, dst, *args, **kwargs)

    def unlink_(self, *args, **kwargs):
        if held(self):
            raise PermissionError("file is in use")
        return unlink(self, *args, **kwargs)

    patch.setattr(os, "replace", replace_)
    patch.setattr(Path, "unlink", unlink_)


@pytest.mark.parametrize(
    ("fault", "reverted"),
    [
        (_fail_edges, False),
        (_fail_nodes, False),
        (_fail_edges_in_an_earlier_release, False),
        (_turn_the_incremental_graph_off, True),
        # The snapshot left in place is of the graph the revert brings back.
        (_hold_the_snapshot_open, True),
    ],
)
def test_an_update_after_one_that_lost_the_graph_matches_init(
    tmp_path: Path, monkeypatch, fault, reverted: bool
) -> None:
    """After an update that could not write its graph rows, or not replace the graph
    snapshot, the next one starts without a snapshot and ends as init's."""
    repo = tmp_path / "incremental" / "repo"
    repo.mkdir(parents=True)
    _write(repo, _RENAMED_CALLEE)
    _git(repo, "init", "-q")
    _commit(repo, "seed")
    runner = CliRunner()
    monkeypatch.setenv("REPOWISE_DB_URL", f"sqlite+aiosqlite:///{repo / '.repowise' / 'wiki.db'}")
    _invoke(runner, repo, *_INIT)
    update = ("update", "--index-only", "--no-workspace", "--no-agents")

    before = _RENAMED_CALLEE["src/app/util.py"]
    _write(repo, {"src/app/util.py": before.replace("old", "later")})
    _commit(repo, "refactor: rename old")
    with monkeypatch.context() as patch:
        fault(patch)
        _invoke(runner, repo, *update)

    if reverted:
        _write(repo, {"src/app/util.py": before})
    _write(repo, {"src/app/other.py": _RENAMED_CALLEE["src/app/other.py"] + "\n\nOTHER = 1\n"})
    _commit(repo, "feat: a constant")
    _invoke(runner, repo, *update)

    _assert_store_matches_init(tmp_path, monkeypatch, repo, "control")
    calls = {edge[:2] for edge in _store(repo)["graph_edges"] if edge[2] == "calls"}
    caller, callee = ("loses", "old") if reverted else ("gains", "later")
    assert calls == {(f"src/app/{caller}.py::{caller}", f"src/app/util.py::{callee}")}
    assert _graph_update(repo)["reason"] == "no valid persisted graph snapshot"

    # The run above stored the graph and may save it again.
    _write(repo, {"src/app/other.py": _RENAMED_CALLEE["src/app/other.py"] + "\n\nOTHER = 2\n"})
    _commit(repo, "feat: another constant")
    _invoke(runner, repo, *update)
    assert _graph_update(repo)["mode"] == "patch", _graph_update(repo)


def _never_parse(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    from repowise.core.ingestion import ASTParser
    from repowise.core.pipeline.phases import ingestion

    parse = ASTParser.parse_file

    def parse_(self, file_info, *args):
        if file_info.path.endswith(name):
            raise ValueError("no parse")
        return parse(self, file_info, *args)

    def no_pool(*_args, **_kwargs):
        raise OSError("a worker process would not see the patch")

    monkeypatch.setattr(ASTParser, "parse_file", parse_)
    monkeypatch.setattr(ingestion, "run_with_deadline", no_pool)


def test_a_file_that_never_parses_does_not_keep_a_lost_graph_lost(
    tmp_path: Path, monkeypatch
) -> None:
    """It has no rows a caller could lose, so the other files still get theirs back."""
    _never_parse(monkeypatch, "broken.py")
    repo = tmp_path / "incremental" / "repo"
    repo.mkdir(parents=True)
    _write(repo, {**_RENAMED_CALLEE, "src/app/broken.py": "def broken():\n    return 1\n"})
    _git(repo, "init", "-q")
    _commit(repo, "seed")
    runner = CliRunner()
    monkeypatch.setenv("REPOWISE_DB_URL", f"sqlite+aiosqlite:///{repo / '.repowise' / 'wiki.db'}")
    _invoke(runner, repo, *_INIT, exit_code=2)  # a skipped file is a warning
    update = ("update", "--index-only", "--no-workspace", "--no-agents")

    _write(repo, {"src/app/util.py": _RENAMED_CALLEE["src/app/util.py"].replace("old", "later")})
    _commit(repo, "refactor: rename old")
    with monkeypatch.context() as patch:
        _fail_edges(patch)
        _invoke(runner, repo, *update)

    for value, mode in ((1, "full"), (2, "patch")):
        _write(
            repo,
            {"src/app/other.py": _RENAMED_CALLEE["src/app/other.py"] + f"\n\nOTHER = {value}\n"},
        )
        _commit(repo, f"feat: constant {value}")
        _invoke(runner, repo, *update)
        assert _graph_update(repo)["mode"] == mode, _graph_update(repo)
    _assert_store_matches_init(tmp_path, monkeypatch, repo, "control", exit_code=2)


_UPDATE = ("update", "--index-only", "--no-workspace", "--no-agents")
_LEAVES = "src/app/loses.py"


@pytest.fixture
def indexed(tmp_path: Path, monkeypatch) -> Path:
    repo = tmp_path / "incremental" / "repo"
    repo.mkdir(parents=True)
    _write(repo, _RENAMED_CALLEE)
    _git(repo, "init", "-q")
    _commit(repo, "seed")
    monkeypatch.setenv("REPOWISE_DB_URL", f"sqlite+aiosqlite:///{repo / '.repowise' / 'wiki.db'}")
    _invoke(CliRunner(), repo, *_INIT)
    return repo


def _leave_the_index_without_a_snapshot(repo: Path) -> None:
    (repo / ".repowise" / "graph_seed_edges.pkl").unlink()
    _write(repo, {_LEAVES: "# Generated by a tool. DO NOT EDIT.\n" + _RENAMED_CALLEE[_LEAVES]})
    _commit(repo, "chore: generate it")


def _update_other(repo: Path, value: int, exit_code: int = 0) -> None:
    _write(repo, {"src/app/other.py": _RENAMED_CALLEE["src/app/other.py"] + f"\n\nOTHER = {value}\n"})
    _commit(repo, f"feat: other is {value}")
    _invoke(CliRunner(), repo, *_UPDATE, exit_code=exit_code)


def _graph_ids(repo: Path) -> tuple[list[tuple], list[tuple]]:
    with closing(sqlite3.connect(repo / ".repowise" / "wiki.db")) as conn:
        return (
            _rows(conn, "SELECT node_id FROM graph_nodes"),
            _rows(conn, "SELECT source_node_id, target_node_id, edge_type FROM graph_edges"),
        )


def test_a_file_that_left_the_index_without_a_snapshot_lets_the_next_update_patch(
    indexed: Path, tmp_path: Path, monkeypatch
) -> None:
    """Its rows go, so the store holds the graph again and a snapshot can be saved."""
    _leave_the_index_without_a_snapshot(indexed)
    _invoke(CliRunner(), indexed, *_UPDATE)
    _update_other(indexed, 1)

    assert _graph_update(indexed)["mode"] == "patch", _graph_update(indexed)
    control = tmp_path / "control" / "repo"
    shutil.copytree(indexed, control, ignore=shutil.ignore_patterns(".repowise"))
    monkeypatch.setenv(
        "REPOWISE_DB_URL", f"sqlite+aiosqlite:///{control / '.repowise' / 'wiki.db'}"
    )
    _invoke(CliRunner(), control, *_INIT)
    assert _graph_ids(indexed) == _graph_ids(control)


def test_an_interrupted_update_keeps_the_rows_it_pruned(indexed: Path, monkeypatch) -> None:
    before = _graph_ids(indexed)
    _leave_the_index_without_a_snapshot(indexed)
    pruned = []

    async def interrupt(session, *_args, **_kwargs):
        rows = await session.execute(sql_text("SELECT node_id FROM graph_nodes"))
        pruned.append(_LEAVES not in set(rows.scalars()))
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr("repowise.core.pipeline.fix_rollups.apply_fix_rollups", interrupt)
        CliRunner().invoke(cli, [*_UPDATE, str(indexed)])
        release_update_lock(indexed)

    assert pruned == [True]
    assert _graph_ids(indexed) == before


def test_a_file_that_stops_parsing_without_a_snapshot_keeps_its_rows(
    indexed: Path, monkeypatch
) -> None:
    from repowise.core.pipeline import persist

    (indexed / ".repowise" / "graph_seed_edges.pkl").unlink()
    _never_parse(monkeypatch, "loses.py")
    before = _graph_ids(indexed)
    _write(indexed, {_LEAVES: _RENAMED_CALLEE[_LEAVES] + "\n"})
    _commit(indexed, "style: a blank line")
    built = []
    prune = persist.prune_graph_rows_without_snapshot

    async def spied(session, repo_id, graph_builder, *args):
        built.append(set(graph_builder.graph().nodes))
        await prune(session, repo_id, graph_builder, *args)

    monkeypatch.setattr(persist, "prune_graph_rows_without_snapshot", spied)
    _invoke(CliRunner(), indexed, *_UPDATE)

    symbol = f"{_LEAVES}::loses"
    assert [symbol in nodes for nodes in built] == [False], "the prune must meet a short graph"
    nodes, edges = _graph_ids(indexed)
    assert (symbol,) in nodes
    assert set(before[0]) <= set(nodes)
    assert set(before[1]) <= set(edges)


def test_an_uncommitted_edit_that_leaves_the_index_prunes_no_row(indexed: Path) -> None:
    """Undone, it is in no diff, so nothing would bring the rows back."""
    before = _graph_ids(indexed)
    (indexed / ".repowise" / "graph_seed_edges.pkl").unlink()
    _write(indexed, {"NOTES.txt": "first\n"})
    _commit(indexed, "docs: notes")
    _write(indexed, {_LEAVES: "# Generated by a tool. DO NOT EDIT.\n" + _RENAMED_CALLEE[_LEAVES]})
    _invoke(CliRunner(), indexed, *_UPDATE)

    assert set(before[0]) <= set(_graph_ids(indexed)[0])


def test_an_engine_change_prunes_no_row(indexed: Path, monkeypatch) -> None:
    """The snapshot is refused as a seed and still says which rows the store holds."""
    before = _graph_ids(indexed)
    pruned = []
    monkeypatch.setattr(
        "repowise.core.pipeline.persist.prune_graph_rows_without_snapshot",
        lambda *args: pruned.append(args),
    )
    monkeypatch.setattr(
        "repowise.core.ingestion.graph_fingerprint.graph_fingerprint", lambda: "another engine"
    )
    _write(indexed, {"NOTES.txt": "first\n"})
    _commit(indexed, "docs: notes")
    _invoke(CliRunner(), indexed, *_UPDATE)

    assert _graph_update(indexed)["reason"] == "no valid persisted graph snapshot"
    assert not pruned
    assert _graph_ids(indexed) == before
    assert (indexed / ".repowise" / "graph_seed_edges.pkl").is_file()


def test_a_rebuild_says_what_it_moved_in_the_graph(tmp_path: Path, monkeypatch) -> None:
    """An awaited call that becomes a scheduled one on the same line keeps its stored
    row, and is the one edge that moved."""
    repo = tmp_path / "repo"
    repo.mkdir()
    job = (
        "import asyncio\n\n\nasync def work():\n    return 1\n\n\n"
        "async def run():\n    await work()\n"
    )
    _write(repo, {"src/job.py": job, "src/other.py": "def other():\n    return 1\n"})
    _git(repo, "init", "-q")
    _commit(repo, "seed")
    monkeypatch.setenv("REPOWISE_DB_URL", f"sqlite+aiosqlite:///{repo / '.repowise' / 'wiki.db'}")
    _invoke(CliRunner(), repo, *_INIT)
    _write(repo, {"src/job.py": job.replace("await work()", "asyncio.create_task(work())")})
    _commit(repo, "perf: schedule the work")

    change = FileDiff("src/job.py", "modified", None, None, None, None)
    _, _, builder, *_ = asyncio.run(
        rebuild_graph_and_git(repo, [change], {}, [], patch_graph=True)
    )

    assert isinstance(builder.graph_delta, GraphDelta), builder.graph_delta
    moved = [e for e in builder.graph_delta.edges if (e.after or {}).get("edge_type") == "calls"]
    assert [(e.source, e.target) for e in moved] == [("src/job.py::run", "src/job.py::work")]
    (edge,) = moved
    assert edge.before["call_lines"] == edge.after["call_lines"] == [9]
    assert "spawn_lines" not in edge.before and edge.after["spawn_lines"] == [9]


def test_governance_findings_follow_the_hotspots_on_an_index_update(
    tmp_path: Path, monkeypatch
) -> None:
    """The update runs no page step, and the hotspot flag it acts on is ranked last.

    The refactoring queue reads these findings, and is composed once although they moved
    and, in the last commit, a file went."""
    from repowise.core.persistence import crud

    composed: list[str] = []
    compose = crud.finalize_refactoring_opportunities

    async def _compose(session, repo_id, **kwargs):
        composed.append(repo_id)
        return await compose(session, repo_id, **kwargs)

    monkeypatch.setattr(crud, "finalize_refactoring_opportunities", _compose)
    incremental = tmp_path / "incremental" / "repo"
    _seed(incremental)
    runner = CliRunner()

    def use(repo: Path) -> None:
        monkeypatch.setenv(
            "REPOWISE_DB_URL", f"sqlite+aiosqlite:///{repo / '.repowise' / 'wiki.db'}"
        )

    def governance(repo: Path) -> list[tuple]:
        with closing(sqlite3.connect(repo / ".repowise" / "wiki.db")) as conn:
            return _rows(
                conn,
                "SELECT file_path, biomarker_type, severity, status, details_json, public_id "
                "FROM health_findings WHERE biomarker_type = 'ungoverned_hotspot'",
            )

    def update(name: str) -> list[str]:
        composed.clear()
        _invoke(runner, incremental, "update", "--index-only", "--no-workspace", "--no-agents")
        times.append(len(composed))
        control = tmp_path / name / "repo"
        shutil.copytree(incremental, control, ignore=shutil.ignore_patterns(".repowise"))
        use(control)
        _invoke(runner, control, *_INIT)
        use(incremental)
        found = governance(incremental)
        assert found == governance(control)
        return [row[0] for row in found]

    times: list[int] = []
    use(incremental)
    _invoke(runner, incremental, *_INIT)
    assert governance(incremental) == []

    for turn in range(4):
        body = "".join(f"    x{i} = {turn} + {i}\n" for i in range(60))
        _write(incremental, {"src/app/names.py": f"def label(x):\n{body}    return str(x)\n"})
        _commit(incremental, f"feat: labels {turn}")
    assert update("control-hot") == ["src/app/names.py"]

    _git(incremental, "rm", "-q", "src/app/names.py")
    _commit(incremental, "refactor: drop labels")
    assert update("control-gone") == []
    assert times == [1, 1]


# After each commit of a small repository, every table, page and artifact against a fresh
# index of that commit. ``update_parity/known_differences.py`` lists what may differ.

_STEPS = [step.name for step in STEPS]
# Both replays run inside the first test that asks for them.
_replayed = pytest.mark.timeout(PYTEST_TIMEOUT)


@pytest.fixture(scope="module")
def replays(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Replayed]:
    """The stores of both sides at each commit, by step name (``first`` before any)."""
    out = tmp_path_factory.mktemp("update_parity")
    first, *commits = build(out / "source", (*BEFORE, *STEPS))[len(BEFORE) - 1 :]
    steps = [(name, commit, None) for name, commit in zip(_STEPS, commits, strict=True)]
    return replay(out, [(first, steps)])


@_replayed
def test_two_first_indexes_are_equal(replays: dict[str, Replayed]) -> None:
    differences, filled = replays["first"].compared
    assert not differences, shown(differences)
    assert {
        "dead_code_findings",
        "function_facts",
        "git_metadata",
        "graph_edges",
        "health_findings",
        "knowledge-graph.json",
        "wiki_pages",
    } <= filled


@_replayed
@pytest.mark.parametrize("step", _STEPS)
def test_an_update_stores_what_a_fresh_index_stores(replays: dict[str, Replayed], step: str) -> None:
    new = replays[step].unlisted(KNOWN)
    assert not new, f"{len(new)} new differences after {step}:\n{shown(new)}"


@_replayed
def test_every_known_difference_still_occurs(replays: dict[str, Replayed]) -> None:
    gone = []
    for known in KNOWN:
        for pattern in known.labels:
            steps = {
                step
                for step in _STEPS
                for found in replays[step].compared[0]
                if names(pattern, found) and known.covers(found, step, replays[step].stores)
            }
            if known.steps is None and not steps:
                gone.append(pattern)
            gone += [f"{pattern} after {s}" for s in known.steps or () if s not in steps]
    assert not gone, "Fixed? Take these off known_differences.py:\n" + "\n".join(gone)


@_replayed
def test_every_stored_file_is_compared_or_a_known_cache(replays: dict[str, Replayed]) -> None:
    for step in ("first", *_STEPS):
        for store in replays[step].stores[:2]:
            assert unknown_files(store) == [], (step, store)


@_replayed
def test_the_commits_move_what_they_are_there_for(replays: dict[str, Replayed]) -> None:
    """Read from the fresh stores, so that a step cannot go quiet unnoticed."""

    def rows(step: str, sql: str) -> set:
        with closing(sqlite3.connect(replays[step].stores.fresh / "wiki.db")) as db:
            return {row[0] for row in db.execute(sql)}

    hotspots = "SELECT file_path FROM git_metadata WHERE is_hotspot"
    assert {"shop/stock.py", "shop/tables.py"} <= rows("edit_a_body", hotspots)
    assert not {"shop/stock.py", "shop/tables.py"} & rows("cool_untouched_hotspots", hotspots)

    tested = "SELECT file_path FROM health_file_metrics WHERE has_test_file"
    assert "shop/sales.py" in rows("test_an_untouched_file", tested) - rows("rename_a_file", tested)

    clones = (
        "SELECT file_path FROM health_findings "
        "WHERE biomarker_type = 'dry_violation' AND status = 'open'"
    )
    assert "shop/sales.py" in rows("edit_one_side_of_a_clone", clones)
    assert "shop/sales.py" not in rows("break_a_clone", clones)

    generated = "SELECT file_path FROM health_file_metrics WHERE code_origin = 'generated'"
    assert rows("mark_a_file_generated", generated) == {"shop/tables.py"}
