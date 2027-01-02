"""The per-function store: facts counted on the complexity walk, roles restamped every run."""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import networkx as nx
import pytest
from sqlalchemy import select

from repowise.core.analysis.execution_roles import ExecutionRoles
from repowise.core.analysis.health import HealthAnalyzer
from repowise.core.analysis.health.complexity.walker import walk_file
from repowise.core.analysis.health.dataflow import FunctionFacts

_PY = b'''
class Store:
    async def save(self, rows):
        if not rows:
            return 0
        await flush()
        self.count = len(rows)
        self.cache[rows[0]] = 1
        return self.count

    def each(self):
        for row in self.rows:
            yield row


def plain(a):
    if a:
        raise ValueError(a)
    return a
'''

_TS = b"""class Counter { bump() { if (this.off) return; this.n++; return this.n; } }
async function load() { await fetch("x"); throw new Error("no"); }
function* ids() { yield 1; }
"""


def _facts(path: str, language: str, source: bytes) -> dict[str, FunctionFacts | None]:
    return {fc.name: fc.facts for fc in walk_file(path, language, source).functions}


def test_the_walk_reads_whole_function_facts_in_python() -> None:
    facts = _facts("store.py", "python", _PY)
    assert facts["save"] == FunctionFacts(
        awaits=True,
        is_generator=False,
        uses_receiver=True,
        receiver_assigns=("cache", "count"),
        early_exits=1,
    )
    assert facts["each"] == FunctionFacts(False, True, True, (), 0)
    assert facts["plain"] == FunctionFacts(False, False, False, (), 1)


def test_the_walk_reads_whole_function_facts_in_typescript() -> None:
    facts = _facts("counter.ts", "typescript", _TS)
    assert facts["bump"] == FunctionFacts(False, False, True, ("n",), 1)
    assert facts["load"] == FunctionFacts(True, False, False, (), 0)
    assert facts["ids"] is not None and facts["ids"].is_generator


class _File:
    def __init__(self, path: str, *, is_test: bool = False) -> None:
        self.file_info = type("FI", (), {"path": path, "is_test": is_test})()


def test_the_walk_digests_each_body_as_the_move_map_does() -> None:
    """The stored digest is the move passes' digest: one normaliser, a stable hash."""
    from repowise.core.analysis.change_health.moves import symbol_bodies
    from repowise.core.ingestion.models import Symbol

    fcs = walk_file("store.py", "python", _PY).functions
    symbols = [
        Symbol(
            id=f"store.py::{fc.name}",
            name=fc.name,
            qualified_name=fc.name,
            kind="function",
            signature="",
            start_line=fc.start_line,
            end_line=fc.end_line,
            docstring=None,
        )
        for fc in fcs
    ]
    moved = {b.name: (b.digest, b.tokens) for b in symbol_bodies("store.py", _PY, symbols)}
    assert {fc.name: (fc.body_digest, fc.body_tokens) for fc in fcs} == moved
    assert all(len(fc.body_digest or "") == 32 for fc in fcs)

    # A rename, a reindent and a comment leave the body alone; an edit does not.
    renamed = _PY.replace(b"def plain(a):", b"def simple(a):  # renamed").replace(
        b"        raise", b"        raise  "
    )
    edited = _PY.replace(b"return a\n", b"return a + 1\n")
    digest = {fc.name: fc.body_digest for fc in walk_file("store.py", "python", renamed).functions}
    assert digest["simple"] == {fc.name: fc.body_digest for fc in fcs}["plain"]
    changed = {fc.name: fc.body_digest for fc in walk_file("store.py", "python", edited).functions}
    assert changed["plain"] != digest["simple"]


def _digest(language: str, source: str) -> str | None:
    ext = {"python": "py", "typescript": "ts", "go": "go", "java": "java", "rust": "rs"}[language]
    return walk_file(f"m.{ext}", language, source.encode()).functions[0].body_digest


_FMT_GO = "package p\n\nfunc f(a int) int {\n\tif a > 0 {\n\t\tg(a)\n\t}\n\treturn a\n}\n"


@pytest.mark.parametrize(
    ("language", "before", "after", "changed"),
    [
        # What runs changed, though no token moved or the tokenizer drops it.
        ("python", "def f():\n    from cheap import work\n    work()\n",
         "def f():\n    from costly import work\n    work()\n", True),
        ("python", "def f(x):\n    if x:\n        a()\n        work()\n",
         "def f(x):\n    if x:\n        a()\n    work()\n", True),
        ("python", "def f():\n    return {'t': \"open('docs/a.md')\\n\"}\n",
         "def f():\n    return {'t': \"open('../docs/a.md')\\n\"}\n", True),
        # Layout and comments only.
        ("python", "def f(x):\n  if x:\n    a()  # one\n  return x\n",
         "def f(x):\n    if x:\n        a()  # two\n\n    return x\n", False),
        ("python", "def f(a, b):\n    return g(a, b)\n",
         "def f(a, b):\n    return g(\n        a,\n        b)\n", False),
        ("typescript", "function f(a: number) { if (a) { g(a); } return a; }\n",
         "function f(a: number) {\n  if (a) {\n    g(a);\n  }\n  return a;\n}\n", False),
        ("go", "package p\nfunc f(a int) int {\n if a > 0 { g(a) }\n return a\n}\n", _FMT_GO, False),
        ("python", "def f(a, b):\n    x = a + \\\n        b\n    return x\n",
         "def f(a, b):\n    x = a + b\n    return x\n", False),
        ("java", "class C {\n  int f(int a) { if (a > 0) { g(a); } return a; }\n}\n",
         "class C {\n  int f(int a)\n  {\n    if (a > 0)\n    {\n      g(a);\n    }\n    return a;\n  }\n}\n",
         False),
        ("rust", "fn f(a: i32) -> i32 { if a > 0 { g(a); } a }\n",
         "fn f(a: i32) -> i32 {\n    if a > 0 {\n        g(a);\n    }\n    a\n}\n", False),
        # A string's spaces around an escape are its text.
        ("python", "def f():\n    return \"  a\\n\"\n", "def f():\n    return \"a\\n\"\n", True),
        ("python", "def f():\n    return \" \"\n", "def f():\n    return \"  \"\n", True),
    ],
)
def test_the_body_digest_changes_with_what_runs_and_not_with_layout(
    language: str, before: str, after: str, changed: bool
) -> None:
    assert (_digest(language, before) != _digest(language, after)) is changed


def test_a_function_nested_one_level_deeper_keeps_its_body() -> None:
    top = "def f(x):\n    if x:\n        a()\n    work()\n"
    nested = "class C:\n    def f(x):\n        if x:\n            a()\n        work()\n"
    fn = walk_file("m.py", "python", nested.encode()).functions
    assert _digest("python", top) == next(f for f in fn if f.name == "f").body_digest


def test_fact_rows_are_keyed_on_the_graph_symbol_and_skip_tests() -> None:
    fcx = walk_file("store.py", "python", _PY)
    graph = nx.DiGraph()
    for fc in fcx.functions:
        graph.add_node(
            f"store.py::{fc.name}",
            node_type="symbol",
            kind="function",
            name=fc.name,
            file_path="store.py",
            start_line=fc.start_line,
            end_line=fc.end_line,
        )
    analyzer = HealthAnalyzer(graph)
    rows = analyzer._function_fact_rows([(_File("store.py"), fcx)])
    assert analyzer._function_fact_rows([(_File("tests/test_store.py", is_test=True), fcx)]) == []
    # No graph: no rows to key, so the writers keep what is stored.
    assert HealthAnalyzer(None)._function_fact_rows([(_File("store.py"), fcx)]) is None
    by_id = {row["symbol_id"]: row for row in rows}
    assert set(by_id) == {"store.py::save", "store.py::each", "store.py::plain"}
    assert by_id["store.py::save"]["receiver_assigns"] == ("cache", "count")
    assert by_id["store.py::save"]["receiver_assigns_known"] is True
    walked = {fc.name: fc for fc in fcx.functions}
    assert by_id["store.py::plain"]["body_digest"] == walked["plain"].body_digest
    assert by_id["store.py::plain"]["body_tokens"] == walked["plain"].body_tokens


@pytest.fixture
async def store(tmp_path: Path):
    from repowise.core.persistence import (
        create_engine,
        create_session_factory,
        get_session,
        init_db,
        upsert_repository,
    )

    engine = create_engine(f"sqlite+aiosqlite:///{(tmp_path / 'wiki.db').as_posix()}")
    try:
        await init_db(engine)
        async with get_session(create_session_factory(engine)) as session:
            repo = await upsert_repository(session, name="repo", local_path=str(tmp_path))
            await session.commit()
            yield session, repo.id
    finally:
        await engine.dispose()


def _row(symbol: str, **facts) -> dict:
    return {"symbol_id": symbol, **facts}


async def _index(session, repository_id: str, *symbol_ids: str) -> None:
    """The graph nodes that make stored rows readable."""
    from repowise.core.persistence.models import GraphNode

    session.add_all(
        GraphNode(repository_id=repository_id, node_id=sid, node_type="symbol")
        for sid in symbol_ids
    )
    await session.flush()


async def _stored(session, repository_id: str) -> dict[str, tuple]:
    from repowise.core.persistence.models import FunctionFact

    result = await session.execute(
        select(
            FunctionFact.symbol_id,
            FunctionFact.execution_role,
            FunctionFact.awaits,
            FunctionFact.receiver_assigns_known,
            FunctionFact.receiver_assigns_json,
        ).where(FunctionFact.repository_id == repository_id)
    )
    return {row[0]: tuple(row[1:]) for row in result.all()}


async def test_facts_rewrite_walked_files_and_roles_restamp_every_row(store) -> None:
    from repowise.core.persistence.crud import get_function_facts, write_function_facts

    session, repo = store
    roles = ExecutionRoles({"a.py::f": "request", "b.py::g": "cli"})
    written = await write_function_facts(
        session,
        repo,
        [
            _row("a.py::f", awaits=True, receiver_assigns=("n",), receiver_assigns_known=True),
            _row("b.py::g", awaits=False, receiver_assigns=None, receiver_assigns_known=False),
            _row("a.py::h", awaits=False, receiver_assigns=(), receiver_assigns_known=True),
            # A second walked function resolving to the same symbol: the first keeps it.
            _row("b.py::g", awaits=True),
        ],
        roles=roles,
    )
    assert written == 3
    # Unknown and none both store no list; the flag tells them apart.
    assert await _stored(session, repo) == {
        "a.py::f": ("request", True, True, json.dumps(["n"])),
        "a.py::h": ("unknown", False, True, None),
        "b.py::g": ("cli", False, False, None),
    }

    # An update that walked only a.py: b.py keeps its facts, and its role moves
    # because a seed moved elsewhere.
    await write_function_facts(
        session,
        repo,
        [_row("a.py::f", awaits=False, receiver_assigns_known=False)],
        # A Windows path names the same file.
        file_paths={"a.py"},
        roles=ExecutionRoles({"a.py::f": "request", "b.py::g": "request"}),
    )
    assert await _stored(session, repo) == {
        "a.py::f": ("request", False, False, None),
        "b.py::g": ("request", False, False, None),
    }
    # The body digest and size are stored as given.
    await write_function_facts(
        session, repo, [_row("a.py::f", body_digest="ab" * 16, body_tokens=40)], file_paths={"a.py"}
    )
    # A row whose function is not in the graph waits for its pairing and is not read.
    assert await get_function_facts(session, repo, ["a.py::f"]) == {}
    await _index(session, repo, "a.py::f", "b.py::g")
    stored = (await get_function_facts(session, repo, ["a.py::f"]))["a.py::f"]
    assert (stored.body_digest, stored.body_tokens) == ("ab" * 16, 40)
    assert stored.lineage_id is not None
    # A walked file whose function is gone loses its row.
    await write_function_facts(session, repo, [], file_paths={"a.py"}, roles=None)
    assert set(await get_function_facts(session, repo, ["a.py::f", "b.py::g"])) == {"b.py::g"}


def test_facts_ignore_what_a_lambda_or_nested_function_does() -> None:
    source = b"""
class C:
    async def outer(self):
        def inner():
            yield 1
        f = lambda: self.touch()
        return [x async for x in y]
"""
    facts = _facts("nest.py", "python", source)["outer"]
    assert facts is not None
    assert (facts.is_generator, facts.early_exits) == (False, 0)
    # A lambda shares the instance, so its receiver use counts.
    assert facts.uses_receiver is True


def test_a_windows_path_selects_the_same_rows() -> None:
    from repowise.core.persistence.crud.analysis.function_facts import key_range

    assert key_range(r"pkg\a.py") == key_range("pkg/a.py") == ("pkg/a.py::", "pkg/a.py:;")


async def test_many_files_are_deleted_in_chunked_statements(store) -> None:
    """More files than one statement holds: every one goes, nothing else does."""
    from repowise.core.persistence.crud import write_function_facts

    session, repo = store
    paths = [f"pkg/m{i:04d}.py" for i in range(450)]
    rows = [_row(f"{path}::f") for path in paths] + [_row("keep/a.py::f"), _row("pkg/m0000.pyi::f")]
    await write_function_facts(session, repo, rows)
    statements: list[str] = []
    real = session.execute

    async def counting(statement, *args, **kwargs):
        statements.append(str(statement))
        return await real(statement, *args, **kwargs)

    session.execute = counting
    try:
        await write_function_facts(session, repo, [], file_paths=paths)
    finally:
        del session.execute
    assert sum(text.startswith("DELETE") for text in statements) == 3
    assert set(await _stored(session, repo)) == {"keep/a.py::f", "pkg/m0000.pyi::f"}


def test_an_expression_body_is_counted() -> None:
    """``() => expr`` has no statements: the body node itself is what is read."""
    source = b"const f = async () => await g();\nconst h = () => this.x = 1;\n"
    facts = _facts("expr.ts", "typescript", source)
    assert facts["f"] is not None and facts["f"].awaits is True
    assert facts["h"] is not None and facts["h"].receiver_assigns == ("x",)


def test_an_exit_macro_is_an_early_exit() -> None:
    source = b"""fn check(x: i32) -> Result<(), E> {
    if x < 0 { bail!("negative"); }
    if x > 9 { return Err(E); }
    Ok(())
}
fn tail() -> Result<(), E> {
    bail!("always");
}
"""
    facts = _facts("check.rs", "rust", source)
    assert facts["check"] is not None and facts["check"].early_exits == 2
    assert facts["tail"] is not None and facts["tail"].early_exits == 0


def test_a_fresh_analysis_fills_the_size_measures(tmp_path: Path) -> None:
    from types import SimpleNamespace

    (tmp_path / "store.py").write_bytes(_PY)
    graph = nx.DiGraph()
    graph.add_node("store.py", node_type="file")
    for fc in walk_file("store.py", "python", _PY).functions:
        graph.add_node(
            f"store.py::{fc.name}",
            node_type="symbol",
            kind="function",
            name=fc.name,
            file_path="store.py",
            start_line=fc.start_line,
            end_line=fc.end_line,
        )
    parsed = SimpleNamespace(
        file_info=SimpleNamespace(
            path="store.py", abs_path=str(tmp_path / "store.py"), language="python", is_test=False
        ),
        symbols=[],
    )
    report = HealthAnalyzer(graph=graph, parsed_files=[parsed], repo_root=tmp_path).analyze()

    by_id = {row["symbol_id"]: row for row in report.function_facts or []}
    plain = by_id["store.py::plain"]
    assert (plain["ccn"], plain["max_nesting"], plain["params"]) == (2, 1, 1)
    assert plain["nloc"] > 0
    # No parameter besides the receiver: unknown, never 0.
    assert by_id["store.py::each"]["params"] is None


async def _events(session, repository_id: str) -> list[tuple]:
    from repowise.core.persistence.models import SymbolLineageEvent

    result = await session.execute(
        select(
            SymbolLineageEvent.from_symbol_id,
            SymbolLineageEvent.to_symbol_id,
            SymbolLineageEvent.method,
            SymbolLineageEvent.reason,
            SymbolLineageEvent.commit_sha,
        )
        .where(SymbolLineageEvent.repository_id == repository_id)
        .order_by(SymbolLineageEvent.id)
    )
    return [tuple(row) for row in result.all()]


async def test_a_moved_function_keeps_its_lineage_across_a_rewrite(store) -> None:
    from repowise.core.persistence.crud import get_function_facts, write_function_facts

    session, repo = store
    await _index(session, repo, "a.py::f", "b.py::f", "gone.py::g")
    body = {"body_digest": "ab" * 16, "body_tokens": 40}
    await write_function_facts(
        session,
        repo,
        [_row("a.py::f", **body), _row("gone.py::g", **body | {"body_digest": "cd" * 16})],
    )
    first = (await get_function_facts(session, repo, ["a.py::f"]))["a.py::f"].lineage_id
    assert first is not None

    # f moved to b.py; gone.py was deleted and its row is read, not removed here.
    await write_function_facts(
        session,
        repo,
        [_row("b.py::f", **body)],
        file_paths={"a.py", "b.py"},
        departed={"gone.py"},
        commit="c1",
    )
    stored = await get_function_facts(session, repo, ["b.py::f", "gone.py::g"])
    assert stored["b.py::f"].lineage_id == first
    assert "gone.py::g" in stored
    assert await _events(session, repo) == [("a.py::f", "b.py::f", "verbatim_move", None, "c1")]

    # A full rewrite carries lineage by id.
    await write_function_facts(session, repo, [_row("b.py::f", **body)])
    assert (await get_function_facts(session, repo, ["b.py::f"]))["b.py::f"].lineage_id == first


async def test_the_event_log_keeps_only_the_newest(store, monkeypatch) -> None:
    from repowise.core.persistence.crud import write_function_facts
    from repowise.core.persistence.crud.analysis import function_facts

    monkeypatch.setattr(function_facts, "LINEAGE_EVENT_CAP", 3)
    session, repo = store
    for i in range(5):
        await write_function_facts(
            session,
            repo,
            [_row(f"f{i + 1}.py::f", body_digest="ab" * 16, body_tokens=40)],
            file_paths={f"f{i}.py", f"f{i + 1}.py"},
            commit=f"c{i}",
        )
    assert [e[4] for e in await _events(session, repo)] == ["c2", "c3", "c4"]


_EAGER = b"""
def track(self, rows):
    for row in rows:
        self.trackers.setdefault(row.key, ValueTracker()).add(row)
"""


async def test_a_stored_fact_row_reads_back_as_the_walk_wrote_it(store) -> None:
    """Every key the walk's row carries survives the store and ``stored_fact_row``."""
    from repowise.core.persistence.crud import get_function_facts, write_function_facts
    from repowise.core.persistence.crud.analysis.function_facts import stored_fact_row

    session, repo = store
    rows = [
        fc.fact_row(f"{path}::{fc.name}")
        for path, language, source in (
            ("store.py", "python", _PY),
            ("track.py", "python", _EAGER),
            ("counter.ts", "typescript", _TS),
        )
        for fc in walk_file(path, language, source).functions
    ]
    # A function the walk read no facts for (a language with no map, a failed read).
    unread = dataclasses.replace(walk_file("store.py", "python", _PY).functions[0], facts=None)
    rows.append(unread.fact_row("bare.py::f"))
    assert any(r["eager_defaults"] for r in rows)
    assert any(r["receiver_assigns"] == () for r in rows)
    await write_function_facts(session, repo, rows)
    await _index(session, repo, *(r["symbol_id"] for r in rows))
    stored = await get_function_facts(session, repo, [r["symbol_id"] for r in rows])
    assert [stored_fact_row(stored[r["symbol_id"]]) for r in rows] == rows
