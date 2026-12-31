"""Tests for the incremental deleted-file prune and its floor guard.

The incremental update path used to prune nothing: deleting a file tombstoned
its wiki page and left its graph nodes, edges, metrics, symbols, health rows
and git metadata serving a file that no longer existed. These cover both
halves of the fix — that a real deletion is cleaned out of every file-scoped
table, and that a run whose parser fell over cannot be mistaken for one.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from sqlalchemy import select

from repowise.core.persistence.models import (
    CoverageFile,
    DeadCodeFinding,
    GitMetadata,
    GraphEdge,
    GraphMetric,
    GraphNode,
    HealthFileMetric,
    HealthFinding,
    SecurityFinding,
    WikiSymbol,
)
from repowise.core.pipeline.persist import HeldPrune, prune_deleted_file_rows
from tests.unit.persistence.helpers import insert_repo
from tests.unit.persistence.test_persist_prune import KEPT, STALE, _paths, _seed

# Every file-scoped table the audit found surviving a delete, with the column
# that carries the path. Kept in one list so a new table cannot be covered by
# the "deleted" assertion and forgotten by the "transient failure" one.
FILE_SCOPED = [
    (GraphMetric, GraphMetric.node_id),
    (WikiSymbol, WikiSymbol.file_path),
    (SecurityFinding, SecurityFinding.file_path),
    (DeadCodeFinding, DeadCodeFinding.file_path),
    (HealthFileMetric, HealthFileMetric.file_path),
    (HealthFinding, HealthFinding.file_path),
    (GitMetadata, GitMetadata.file_path),
]
# The tables whose rows can wait for the file to return.
OUTLIVES_FILE = (DeadCodeFinding, HealthFinding, CoverageFile)


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


@pytest.fixture
def repo_with_kept_file(tmp_path: Path) -> Path:
    """A git repo where KEPT exists and is tracked, and STALE does not exist."""
    repo = tmp_path / "repo"
    (repo / Path(KEPT).parent).mkdir(parents=True)
    (repo / KEPT).write_text("export const main = () => {};\n", encoding="utf-8")
    _git(repo, "init", "-q")
    _git(repo, "config", "user.name", "Seed")
    _git(repo, "config", "user.email", "seed@e.com")
    _git(repo, "add", KEPT)
    _git(repo, "commit", "-q", "-m", "seed")
    return repo


async def test_deleted_file_is_pruned_from_every_table(async_session, repo_with_kept_file):
    repo = await insert_repo(async_session)
    await _seed(async_session, repo.id)

    pruned, refusals = await prune_deleted_file_rows(
        async_session, repo.id, repo_with_kept_file, live_hint={KEPT}
    )
    await async_session.commit()

    assert refusals == []
    assert pruned == 1

    # The deleted file's graph node and its symbol node are both gone.
    assert await _paths(async_session, GraphNode, GraphNode.node_id, repo.id) == {
        KEPT,
        f"{KEPT}::main",
    }
    # ...along with the edge that pointed at it.
    edges = (
        (await async_session.execute(select(GraphEdge).where(GraphEdge.repository_id == repo.id)))
        .scalars()
        .all()
    )
    assert [(e.source_node_id, e.target_node_id) for e in edges] == [(KEPT, f"{KEPT}::main")]

    for model, column in FILE_SCOPED:
        assert await _paths(async_session, model, column, repo.id) == {KEPT}, model.__name__


@pytest.mark.parametrize(
    ("left", "git_row_stays"),
    [({"left_index": {"web/own.py"}}, False), ({"outside_links": {"web/own.py"}}, True)],
)
async def test_a_path_that_left_the_index_is_matched_in_each_tables_own_spelling(
    async_session, tmp_path: Path, left: dict, git_row_stays: bool
):
    """Git rows start at the git root, the other tables at the indexed folder."""
    root = tmp_path / "web"
    for path in (root / "own.py", root / "web" / "own.py"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x = 1\n", encoding="utf-8")
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "add", ".")
    repo = await insert_repo(async_session)
    for path in ("web/own.py", "web/web/own.py"):
        async_session.add(GitMetadata(repository_id=repo.id, file_path=path))
    for path in ("own.py", "web/own.py"):
        async_session.add(GraphMetric(repository_id=repo.id, node_id=path))
    await async_session.flush()

    await prune_deleted_file_rows(async_session, repo.id, root, **left)

    assert await _paths(async_session, GraphMetric, GraphMetric.node_id, repo.id) == {"own.py"}
    kept = {"web/own.py", "web/web/own.py"} if git_row_stays else {"web/own.py"}
    assert await _paths(async_session, GitMetadata, GitMetadata.file_path, repo.id) == kept


async def test_transient_parse_failure_prunes_nothing(async_session, repo_with_kept_file):
    """A run where nothing parsed must not read as a run where everything was deleted.

    This is the failure mode the parse-derived authority has and the liveness
    one does not: on Windows a file lock or an antivirus scan drops a live file
    out of ``parsed_files``, and that must never delete its rows.
    """
    # Both files exist on disk this time, so the only thing saying they are
    # gone is the empty parse result.
    (repo_with_kept_file / Path(STALE).parent).mkdir(parents=True, exist_ok=True)
    (repo_with_kept_file / STALE).write_text("// locked\n", encoding="utf-8")

    repo = await insert_repo(async_session)
    await _seed(async_session, repo.id)

    pruned, refusals = await prune_deleted_file_rows(
        async_session, repo.id, repo_with_kept_file, live_hint=set()
    )
    await async_session.commit()

    assert (pruned, refusals) == (0, [])
    assert await _paths(async_session, GraphNode, GraphNode.node_id, repo.id) == {
        KEPT,
        STALE,
        f"{KEPT}::main",
        f"{STALE}::main",
    }
    for model, column in FILE_SCOPED:
        assert await _paths(async_session, model, column, repo.id) == {KEPT, STALE}, model.__name__


async def test_git_tracked_file_missing_from_disk_survives(async_session, repo_with_kept_file):
    """The second witness: a stat that fails must not count as a deletion.

    ``Path.exists()`` answers False for a file it cannot stat, which is the
    same answer it gives for a file that is really gone. git tracking is what
    separates the two.
    """
    (repo_with_kept_file / KEPT).unlink()  # tracked, but unreadable/absent now

    repo = await insert_repo(async_session)
    await _seed(async_session, repo.id)

    pruned, _ = await prune_deleted_file_rows(
        async_session, repo.id, repo_with_kept_file, live_hint=set()
    )
    await async_session.commit()

    # STALE is neither on disk nor tracked, so it goes; KEPT is still tracked.
    assert pruned == 1
    assert await _paths(async_session, GitMetadata, GitMetadata.file_path, repo.id) == {KEPT}


async def test_synthetic_nodes_are_not_deleted_files(async_session, repo_with_kept_file):
    """``external:``/``framework:`` nodes are stored as file nodes and name no file.

    They answer "not live" to every witness there is, because no such file was
    ever meant to exist. Counting them as deletions drops their graph rows and
    every edge that reaches them, and on this path only the *changed* files'
    edges are rebuilt afterwards, so the edges do not come back. It also
    dominates the floor guard: on a Spring sample app they are 70% of the file
    nodes, so the whole prune would be refused rather than corrected.
    """
    repo = await insert_repo(async_session)
    await _seed(async_session, repo.id)
    for node_id in ("external:github.com/spf13/cobra", "framework:conftest"):
        async_session.add(GraphNode(repository_id=repo.id, node_id=node_id, node_type="file"))
        async_session.add(GraphMetric(repository_id=repo.id, node_id=node_id))
    async_session.add(
        GraphEdge(
            repository_id=repo.id,
            source_node_id=KEPT,
            target_node_id="external:github.com/spf13/cobra",
            edge_type="imports",
        )
    )
    await async_session.flush()

    pruned, refusals = await prune_deleted_file_rows(
        async_session, repo.id, repo_with_kept_file, live_hint={KEPT}
    )
    await async_session.commit()

    assert (pruned, refusals) == (1, [])
    node_ids = await _paths(async_session, GraphNode, GraphNode.node_id, repo.id)
    assert "external:github.com/spf13/cobra" in node_ids
    assert "framework:conftest" in node_ids
    assert await _paths(async_session, GraphMetric, GraphMetric.node_id, repo.id) == {
        KEPT,
        "external:github.com/spf13/cobra",
        "framework:conftest",
    }
    # The edge into the external node survives with it.
    edges = (
        (await async_session.execute(select(GraphEdge).where(GraphEdge.repository_id == repo.id)))
        .scalars()
        .all()
    )
    assert ("external:github.com/spf13/cobra") in {e.target_node_id for e in edges}


async def test_mass_deletion_is_refused_not_applied(async_session, repo_with_kept_file):
    """A prune that would take most of a table reads as a broken run, and is refused."""
    repo = await insert_repo(async_session)
    for i in range(40):
        async_session.add(GitMetadata(repository_id=repo.id, file_path=f"src/module_{i}.js"))
    await async_session.flush()

    pruned, refusals = await prune_deleted_file_rows(
        async_session, repo.id, repo_with_kept_file, live_hint=set()
    )
    await async_session.commit()

    assert pruned == 0
    assert len(refusals) == 1
    assert "git_metadata" in refusals[0]
    assert len(await _paths(async_session, GitMetadata, GitMetadata.file_path, repo.id)) == 40


@pytest.fixture
def repo_after_bulk_delete(repo_with_kept_file: Path) -> Path:
    """40 more files, committed and then deleted by the last commit."""
    root = repo_with_kept_file
    for i in range(40):
        (root / f"src/module_{i}.js").write_text(f"export const m{i} = {i};\n", encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "add modules")
    _git(root, "rm", "-q", *(f"src/module_{i}.js" for i in range(40)))
    _git(root, "commit", "-q", "-m", "drop modules")
    return root


async def _seed_modules(session, *extra: str) -> str:
    repo = await insert_repo(session)
    for path in (*(f"src/module_{i}.js" for i in range(40)), *extra):
        session.add(GitMetadata(repository_id=repo.id, file_path=path))
    await session.flush()
    return repo.id


@pytest.mark.parametrize("base_known", [True, False])
async def test_a_committed_bulk_deletion_is_pruned(async_session, repo_after_bulk_delete, base_known):
    """Asked of the sync base's tree, and of history when the store names no usable base."""
    root = repo_after_bulk_delete
    if base_known:
        base = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD~1"], capture_output=True, text=True
        ).stdout.strip()
        (root / ".repowise").mkdir()
        (root / ".repowise/state.json").write_text(f'{{"last_sync_commit": "{base}"}}')
    repo_id = await _seed_modules(async_session, KEPT)
    assert await prune_deleted_file_rows(async_session, repo_id, root) == (40, [])
    assert await _paths(async_session, GitMetadata, GitMetadata.file_path, repo_id) == {KEPT}


async def test_files_no_commit_deleted_are_held_whatever_a_commit_did(
    async_session, repo_after_bulk_delete
):
    # Fewer than half of the files, but all that the commit left.
    root = repo_after_bulk_delete
    lost = [f"gen/{i}.js" for i in range(30)]
    repo_id = await _seed_modules(async_session, *lost)
    held = HeldPrune()
    pruned, refusals = await prune_deleted_file_rows(async_session, repo_id, root, held=held)
    assert pruned == 0
    assert "30 of 30 files are missing" in refusals[0] and "gen/0.js" in refusals[0]
    # A retry has to see these files come back, though only git's rows name them.
    assert (held.missing, held.certain) == (set(lost), True)


async def test_small_repo_can_still_lose_most_of_its_files(async_session, repo_with_kept_file):
    """The fraction only bites above a row floor, so a 3-file repo still prunes."""
    repo = await insert_repo(async_session)
    for name in ("a.js", "b.js", "c.js"):
        async_session.add(GitMetadata(repository_id=repo.id, file_path=f"src/{name}"))
    await async_session.flush()

    pruned, refusals = await prune_deleted_file_rows(
        async_session, repo.id, repo_with_kept_file, live_hint=set()
    )
    await async_session.commit()

    assert refusals == []
    assert pruned == 3
    assert await _paths(async_session, GitMetadata, GitMetadata.file_path, repo.id) == set()


async def test_prune_is_scoped_to_one_repo(async_session, repo_with_kept_file):
    repo_a = await insert_repo(async_session, local_path="/tmp/repo-a", name="a")
    repo_b = await insert_repo(async_session, local_path="/tmp/repo-b", name="b")
    await _seed(async_session, repo_a.id)
    await _seed(async_session, repo_b.id)

    await prune_deleted_file_rows(async_session, repo_a.id, repo_with_kept_file, live_hint={KEPT})
    await async_session.commit()

    assert await _paths(async_session, GitMetadata, GitMetadata.file_path, repo_b.id) == {
        STALE,
        KEPT,
    }


async def test_function_facts_of_a_deleted_file_are_pruned(async_session, repo_with_kept_file):
    """Keyed on the symbol, so the rows go with the deleted file's graph nodes."""
    from repowise.core.persistence.crud import write_function_facts
    from repowise.core.persistence.models import FunctionFact

    repo = await insert_repo(async_session)
    await _seed(async_session, repo.id)
    await write_function_facts(
        async_session, repo.id, [{"symbol_id": f"{KEPT}::main"}, {"symbol_id": f"{STALE}::gone"}]
    )
    await prune_deleted_file_rows(async_session, repo.id, repo_with_kept_file, live_hint={KEPT})
    await async_session.commit()

    assert await _paths(async_session, FunctionFact, FunctionFact.symbol_id, repo.id) == {
        f"{KEPT}::main"
    }


def _remove_stale(repo: Path, how: str) -> None:
    """STALE as it left the checkout; it was written once in each case."""
    (repo / STALE).parent.mkdir(parents=True, exist_ok=True)
    (repo / STALE).write_text("export const main = () => {};\n", encoding="utf-8")
    if how != "never committed":
        _git(repo, "add", STALE)
        _git(repo, "commit", "-q", "-m", "add stale")
        _git(repo, "rm", "-q", "--cached", STALE)
    (repo / STALE).unlink()
    if how == "committed":
        base = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True
        ).stdout.strip()
        (repo / ".repowise").mkdir()
        (repo / ".repowise/state.json").write_text(f'{{"last_sync_commit": "{base}"}}')
        _git(repo, "commit", "-q", "-m", "drop stale")


@pytest.mark.parametrize(
    ("how", "paired", "waits"),
    [
        # The commit that removes it comes later, or its health is owed.
        ("uncommitted", False, True),
        ("committed", False, True),
        # No commit will ever name it.
        ("never committed", False, False),
        ("uncommitted", True, False),
        ("committed", True, False),
    ],
)
async def test_function_facts_wait_for_the_write_that_pairs_them(
    async_session, repo_with_kept_file, how, paired, waits
):
    """While they wait, nobody reads them as indexed functions."""
    from repowise.core.persistence.crud import (
        stored_bodies,
        tests_for_functions,
        write_function_facts,
    )
    from repowise.core.persistence.crud.analysis.evidence import _eager_defaults

    _remove_stale(repo_with_kept_file, how)
    repo = await insert_repo(async_session)
    await _seed(async_session, repo.id)
    kept, gone = f"{KEPT}::main", f"{STALE}::main"
    rows = [{"symbol_id": s, "eager_defaults": (("Tracker", 3),)} for s in (kept, gone)]
    await write_function_facts(async_session, repo.id, rows, tests={kept: (), gone: ()})

    await prune_deleted_file_rows(
        async_session,
        repo.id,
        repo_with_kept_file,
        live_hint={KEPT},
        # A file read uncommitted before and gone now reaches the prune like an excluded one.
        left_index={STALE},
        unpaired=() if paired else {STALE},
    )

    stored = await stored_bodies(async_session, repo.id, None)
    current = await stored_bodies(async_session, repo.id, None, indexed=True)
    assert {b.symbol_id for b in stored} == ({kept, gone} if waits else {kept})
    assert [b.symbol_id for b in current] == [kept]
    assert await tests_for_functions(async_session, repo.id, [kept, gone]) == {kept: ()}
    eager = await _eager_defaults(async_session, repo.id, [kept, gone])
    assert [fact["symbol"] for fact in eager] == [kept]


async def test_a_file_that_left_the_index_leaves_no_function_facts(
    async_session, repo_with_kept_file
):
    """An excluded file is in HEAD, and no commit will remove it."""
    from repowise.core.persistence.crud import stored_bodies, write_function_facts

    repo = await insert_repo(async_session)
    await _seed(async_session, repo.id)
    await write_function_facts(async_session, repo.id, [{"symbol_id": f"{KEPT}::main"}])

    await prune_deleted_file_rows(
        async_session, repo.id, repo_with_kept_file, left_index={KEPT}, unpaired={KEPT}
    )

    assert await stored_bodies(async_session, repo.id, None) == []


class _Graph:
    def __init__(self, *files: str) -> None:
        import networkx as nx

        self._graph = nx.DiGraph()
        self._graph.add_nodes_from(files, node_type="file")

    def graph(self):
        return self._graph


def _shared_prune(session, repo_id, repo, live_paths, degraded, graph=()):
    from repowise.core.pipeline.incremental import prune_deleted_files

    def _skip(step: str, exc: Exception) -> None:
        raise AssertionError(f"{step}: {exc}")

    return prune_deleted_files(
        session,
        repo_id,
        repo,
        _Graph(*graph),
        live_paths,
        health_report=None,
        skip=_skip,
        log=lambda _m: None,
        degraded=degraded,
        timings=None,
    )


async def test_a_parsed_file_the_graph_lacks_is_not_pruned(async_session, repo_with_kept_file):
    """This run parsed STALE, so it is live even though disk, git and the graph
    all miss it: the parse half of the live set is not only an optimisation."""
    repo = await insert_repo(async_session)
    await _seed(async_session, repo.id)

    degraded: list[str] = []
    await _shared_prune(async_session, repo.id, repo_with_kept_file, {STALE}, degraded, (KEPT,))
    await async_session.commit()

    assert degraded == []
    for model, column in FILE_SCOPED:
        assert await _paths(async_session, model, column, repo.id) == {KEPT, STALE}, model


async def test_a_refused_prune_lands_in_degraded(async_session, repo_with_kept_file):
    repo = await insert_repo(async_session)
    for i in range(40):
        async_session.add(GitMetadata(repository_id=repo.id, file_path=f"src/module_{i}.js"))
    await async_session.flush()

    degraded: list[str] = []
    await _shared_prune(async_session, repo.id, repo_with_kept_file, set(), degraded)
    await async_session.commit()

    assert len(degraded) == 1
    assert "git_metadata" in degraded[0]


async def test_function_blame_of_a_deleted_file_is_pruned(async_session, repo_with_kept_file):
    from repowise.core.persistence.models import GitFunctionBlame

    repo = await insert_repo(async_session)
    await _seed(async_session, repo.id)
    for path in (STALE, KEPT):
        async_session.add(
            GitFunctionBlame(
                repository_id=repo.id,
                symbol_id=f"{path}::main",
                file_path=path,
                function_name="main",
            )
        )
    await async_session.flush()

    await prune_deleted_file_rows(async_session, repo.id, repo_with_kept_file, live_hint={KEPT})
    await async_session.commit()

    assert await _paths(async_session, GitFunctionBlame, GitFunctionBlame.file_path, repo.id) == {
        KEPT
    }


async def test_synthetic_nodes_the_rebuilt_graph_dropped_are_pruned(async_session):
    """The graph is the authority for nodes that name no file, unless an edge still needs one."""
    from types import SimpleNamespace

    import networkx as nx

    from repowise.core.pipeline.persist import prune_absent_synthetic_nodes

    repo = await insert_repo(async_session)
    for node_id in (
        "external:gone",
        "external:kept",
        "external:targeted",
        "framework:anchor",
        KEPT,
    ):
        async_session.add(GraphNode(repository_id=repo.id, node_id=node_id, node_type="file"))
        async_session.add(GraphMetric(repository_id=repo.id, node_id=node_id))
    # A file that failed to parse keeps its stored edge, and with it the target.
    async_session.add(
        GraphEdge(
            repository_id=repo.id,
            source_node_id="src/unparsed.js",
            target_node_id="external:targeted",
            edge_type="imports",
        )
    )
    # Edges a framework anchor sources are never reconciled, so they keep it.
    async_session.add(
        GraphEdge(
            repository_id=repo.id,
            source_node_id="framework:anchor",
            target_node_id=KEPT,
            edge_type="framework",
        )
    )
    await async_session.flush()
    graph = nx.DiGraph()
    graph.add_edge(KEPT, "external:kept")

    pruned = await prune_absent_synthetic_nodes(
        async_session, repo.id, SimpleNamespace(graph=lambda: graph)
    )
    await async_session.commit()

    assert pruned == 1
    expected = {KEPT, "external:kept", "external:targeted", "framework:anchor"}
    assert await _paths(async_session, GraphNode, GraphNode.node_id, repo.id) == expected
    assert await _paths(async_session, GraphMetric, GraphMetric.node_id, repo.id) == expected
