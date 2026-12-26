"""``changed_symbols`` rows of ``get_change_risk`` name who calls each symbol from outside the change."""

from __future__ import annotations

import importlib
from datetime import UTC, datetime
from types import SimpleNamespace

import networkx as nx
import pytest

from repowise.core.ingestion.open_calls import OpenCall, stamp_open_calls
from repowise.core.persistence.crud import replace_open_calls
from repowise.core.persistence.models import GraphEdge, GraphNode
from repowise.server.mcp_server import _basis, _graph_files
from tests.unit.server.mcp.test_change_risk import _commit, _factory_with_repo, _git

_NOW = datetime(2026, 3, 19, 12, 0, 0, tzinfo=UTC)

APP, OTHER, USE = "src/app.py", "src/other.py", "src/use.py"
SEED = (
    "def serve():\n    return 1\n\n\n"
    "class Kind:\n    size = 1\n\n\n"
    "class Box:\n    def __init__(self):\n        self.size = 1\n"
)
SERVE, NEAR = f"{APP}::serve", f"{OTHER}::near"


def _node(node_id: str, node_type: str = "symbol", **fields) -> GraphNode:
    return GraphNode(
        id=f"n_{node_id}",
        repository_id="repo1",
        node_id=node_id,
        node_type=node_type,
        name=node_id.rpartition("::")[2],
        language=fields.pop("language", "python"),
        created_at=_NOW,
        **fields,
    )


def _edge(source: str, target: str, origin: str = "import_scoped", kind: str = "calls"):
    return GraphEdge(
        id=f"e_{source}_{target}_{kind}",
        repository_id="repo1",
        source_node_id=source,
        target_node_id=target,
        edge_type=kind,
        confidence=0.9,
        resolution_origin=origin,
        created_at=_NOW,
    )


#: One call somewhere, so the index resolves calls of the language at all.
SOME_CALL = (_node, "src/x.py::x"), (_edge, "src/x.py::x", "src/x.py::y")


async def _index(engine, rows, open_calls: dict[str, list[OpenCall]] | None = None, calls=True):
    factory = await _factory_with_repo(engine, None)
    async with factory() as s:
        s.add_all([*(_node(p, "file") for p in (APP, OTHER, USE)), _node(SERVE), *rows])
        if calls:
            s.add_all(make(*args) for make, *args in SOME_CALL)
        await s.flush()
        if open_calls is not None:
            graph = nx.DiGraph()
            for path, found in open_calls.items():
                graph.add_node(path)
                stamp_open_calls(graph, path, found)
            await replace_open_calls(s, "repo1", graph)
        await s.commit()
    return factory


@pytest.fixture
def repo(tmp_path):
    path = tmp_path / "repo"
    path.mkdir()
    _git(["init", "-q"], path)
    return path


@pytest.fixture
def symbols(repo, monkeypatch):
    """``changed_symbols`` of ``HEAD`` by name."""
    module = importlib.import_module("repowise.server.mcp_server.tool_change_risk")

    async def read(factory, include=("findings",)):
        async def context(_):
            return SimpleNamespace(path=str(repo), session_factory=factory)

        monkeypatch.setattr(module, "_resolve_repo_context", context)
        # Every index here has the same id and commit.
        _graph_files.reset_cache()
        _basis.reset_cache()
        got = await module.get_change_risk("HEAD", baseline=0, include=list(include))
        return {r["symbol"]: r for r in got["health_delta"].get("changed_symbols", ())}

    return read


@pytest.fixture
def edited(repo):
    """A commit that edits ``serve``, ``Kind`` and ``Box.__init__``, adds ``fresh``, and only
    removes a line from the other file."""
    _commit(repo, {APP: SEED, OTHER: "def near():\n    a = 1\n    return 1\n"}, "chore: seed")
    head = SEED.replace("1", "2") + "\n\ndef fresh():\n    return 3\n"
    _commit(repo, {APP: head, OTHER: "def near():\n    return 1\n"}, "feat: serve")


@pytest.mark.asyncio
async def test_callers_outside_the_change_are_named_the_surest_first(
    engine, symbols, edited
) -> None:
    base = "src/base.py::Base::serve"
    factory = await _index(
        engine,
        [
            *(_node(i) for i in (NEAR, base, f"{APP}::fresh")),
            _node(f"{APP}::Kind", kind="class"),
            _edge("src/a_guess.py::f", SERVE, "global_unique"),
            _edge("src/b_table.py::f", SERVE, kind="references"),
            _edge("src/c_iface.py::f", base),
            _edge(base, SERVE, "", "dispatches_to"),
            _edge(f"{USE}::go", SERVE),
            # Two ways in: the surest one counts.
            _edge(f"{USE}::go", SERVE, kind="references"),
            # Under review already, a test, its own recursion, a kind most of whose links are wrong.
            _edge(NEAR, SERVE),
            _edge("tests/test_app.py::test_serve", SERVE),
            _edge(SERVE, SERVE),
            _edge("web/a.ts::f", SERVE, "global_unique"),
            _edge(f"{USE}::go", f"{APP}::fresh"),
            _edge(f"{USE}::go", f"{APP}::Kind"),
        ],
    )

    rows = await symbols(factory)

    assert rows["serve"]["callers"] == [
        {"symbol_id": f"{USE}::go"},
        {"symbol_id": "src/c_iface.py::f", "via": "interface"},
        {"symbol_id": "src/b_table.py::f", "via": "reference"},
        {"symbol_id": "src/a_guess.py::f", "guess": True},
    ]
    assert rows["serve"]["callers_total"] == 4 and rows["serve"]["guessed_callers"] == 1
    # This index recorded no undecided calls, so it does not claim there are none.
    assert "unresolved_call_sites" not in rows["serve"]
    # Nor that nothing calls the one it found no caller of.
    assert not {"callers", "callers_total", "guessed_callers"} & rows["near"].keys()
    # The change added one, and the other is a class: their callers say nothing about it.
    assert "callers" not in rows["fresh"] and "callers" not in rows["Kind"]
    assert await symbols(factory, include=()) == {}


@pytest.mark.asyncio
async def test_what_constructs_a_class_calls_its_constructor(engine, symbols, edited) -> None:
    factory = await _index(
        engine,
        [
            _node(f"{APP}::Box", kind="class"),
            _node(f"{APP}::Box::__init__", kind="method"),
            _edge(f"{USE}::go", f"{APP}::Box"),
        ],
    )

    row = (await symbols(factory))["Box::__init__"]

    assert row["callers"] == [{"symbol_id": f"{USE}::go", "via": "constructs Box"}]


@pytest.mark.asyncio
async def test_undecided_calls_are_counted_and_not_listed_as_callers(
    engine, symbols, edited
) -> None:
    calls = [
        OpenCall("serve", f"{USE}::go", 3, "receiver"),
        OpenCall("serve", f"{USE}::run", 5, "receiver"),
        OpenCall("serve", f"{USE}::run", 9, "limit"),
    ]
    changed = [OpenCall("serve", NEAR, 1, "receiver")]
    factory = await _index(
        engine, [_edge(f"{USE}::go", SERVE)], {APP: [], OTHER: changed, USE: calls}
    )

    row = (await symbols(factory))["serve"]

    assert row["callers"] == [{"symbol_id": f"{USE}::go"}]
    # Two functions, one of them listed for another call; the one under review is not counted.
    assert row["unresolved_call_sites"] == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("unread", [False, True])
async def test_no_zero_is_stated_while_a_file_went_unread(engine, symbols, edited, unread) -> None:
    more = [_node("src/unread.py", "file")] if unread else []
    factory = await _index(engine, more, {APP: [], OTHER: [], USE: []})

    row = (await symbols(factory))["serve"]

    zero = None if unread else 0
    assert row.get("callers_total") == zero and row.get("unresolved_call_sites") == zero
    assert ("callers" in row) is not unread


@pytest.mark.asyncio
async def test_a_language_without_call_edges_states_nothing(engine, symbols, edited) -> None:
    read = {APP: [], OTHER: [], USE: []}
    rows = [_node(NEAR), _edge(f"{USE}::go", NEAR, kind="references")]
    got = await symbols(await _index(engine, rows, read, calls=False))

    assert "callers_total" not in got["serve"]
    # A mention is known, and still no zero for the calls.
    assert got["near"]["callers_total"] == 1 and "unresolved_call_sites" not in got["near"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "name", "text"),
    [
        ("box.ts", "constructor", "class Box {{\n  constructor() {{\n    f({0})\n  }}\n}}\n"),
        (
            "Box.php",
            "__construct",
            "<?php\nclass Box {{\n  function __construct() {{\n    f({0});\n  }}\n}}\n",
        ),
        ("box.py", "__new__", "class Box:\n    def __new__(cls):\n        return f({0})\n"),
    ],
)
async def test_a_constructor_the_class_is_called_for_names_no_callers(
    engine, symbols, repo, path, name, text
) -> None:
    _commit(repo, {path: text.format(1)}, "chore: seed")
    _commit(repo, {path: text.format(2)}, "feat: box")
    lang = {"ts": "typescript", "hp": "php", "py": "python"}[path[-2:]]
    new = f"{path}::Box::{name}"
    # Only the subclass calls it by name; ``new Box`` is a call of the class.
    rows = [_node(new, kind="method", language=lang), _edge(f"sub/{path}::Sub::{name}", new)]

    row = (await symbols(await _index(engine, rows)))[f"Box::{name}"]

    assert not {"callers", "callers_total", "unresolved_call_sites"} & row.keys()


@pytest.mark.asyncio
async def test_a_python_method_an_operator_runs_states_no_zero(engine, symbols, repo) -> None:
    text = "class Box:\n    def __len__(self):\n        return {0}\n"
    _commit(repo, {APP: text.format(1)}, "chore: seed")
    _commit(repo, {APP: text.format(2)}, "feat: box")
    calls = {APP: [], OTHER: [], USE: [OpenCall("__len__", f"{USE}::go", 3, "receiver")]}
    rows = [_node(f"{APP}::Box::__len__", kind="method")]

    row = (await symbols(await _index(engine, rows, calls)))["Box::__len__"]

    # What the resolver left open is still told.
    assert "callers_total" not in row and row["unresolved_call_sites"] == 1


@pytest.mark.asyncio
async def test_a_typescript_method_nothing_calls_states_no_zero(engine, symbols, repo) -> None:
    # A getter, a setter and a constructor are all stored as methods and never called by name.
    text = "class Box {{\n  get size() {{\n    return {0}\n  }}\n  grow() {{\n    return {0}\n  }}\n}}\n"
    text += "function free() {{\n  return {0}\n}}\n"
    _commit(repo, {"box.ts": text.format(1)}, "chore: seed")
    _commit(repo, {"box.ts": text.format(2)}, "feat: box")
    ts = {"language": "typescript"}
    factory = await _index(
        engine,
        [
            _node("box.ts::Box::size", kind="method", **ts),
            _node("box.ts::Box::grow", kind="method", **ts),
            _node("box.ts::free", kind="function", **ts),
            _node("web/a.ts::f", **ts),
            _edge("web/a.ts::f", "box.ts::Box::grow"),
        ],
        {APP: [], OTHER: [], USE: []},
    )

    rows = await symbols(factory)

    assert "callers" not in rows["Box::size"]
    assert rows["Box::grow"]["callers"] == [{"symbol_id": "web/a.ts::f"}]
    assert rows["free"]["callers_total"] == 0


@pytest.mark.asyncio
async def test_a_renamed_file_and_a_moved_symbol_are_found_where_they_were(
    engine, symbols, repo
) -> None:
    stays = "def stays():\n    a = 1\n    b = 2\n    c = 3\n    return a + b + c\n\n\n"
    moves = "def moves(rows):\n    total = 0\n    for row in rows:\n        total += row\n    return total\n"
    pad = "".join(f"X{i} = {i}\n" for i in range(30))
    _commit(repo, {"src/old.py": pad + stays, "src/from.py": pad + moves}, "chore: seed")
    _git(["mv", "src/old.py", "src/new.py"], repo)
    _commit(
        repo,
        {
            "src/new.py": pad + stays.replace("a = 1", "a = 5"),
            "src/from.py": pad,
            "src/to.py": moves,
        },
        "refactor: move",
    )
    factory = await _index(
        engine,
        [
            _node("src/old.py::stays"),
            _node("src/from.py::moves"),
            _edge(f"{USE}::go", "src/old.py::stays"),
            _edge(f"{USE}::run", "src/from.py::moves"),
        ],
    )

    rows = await symbols(factory)

    assert rows["stays"]["path"] == "src/new.py"
    assert rows["stays"]["callers"] == [{"symbol_id": f"{USE}::go"}]
    assert rows["moves"]["change"] == "moved"
    assert rows["moves"]["callers"] == [{"symbol_id": f"{USE}::run"}]


@pytest.mark.asyncio
async def test_the_list_is_capped_and_the_total_is_not(engine, symbols, edited) -> None:
    factory = await _index(engine, [_edge(f"src/u{i}.py::f", SERVE) for i in range(7)])

    row = (await symbols(factory))["serve"]

    assert len(row["callers"]) == 5 and row["callers_total"] == 7
