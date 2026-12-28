"""Effects of a function and of an entry point, read from stored facts."""

from __future__ import annotations

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from repowise.core.persistence.database import init_db
from repowise.core.persistence.models import (
    ExternalCallSiteRow,
    GraphEdge,
    GraphNode,
    StatementSiteRow,
)
from repowise.core.workspace import effects
from repowise.core.workspace.effects import call_effects, entry_effects
from tests.unit.persistence.helpers import insert_repo


@pytest.fixture
async def async_session():
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    await init_db(engine)
    async with async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)() as session:
        yield session
    await engine.dispose()


@pytest.fixture
async def repo(async_session):
    return await insert_repo(async_session)


def _contract(kind: str, role: str, ref: str, symbol: str | None = "a.py::f", **meta) -> dict:
    return {
        "contract_type": kind,
        "role": role,
        "contract_id": ref,
        "symbol_id": symbol,
        "line": 3,
        "origin": "client_call",
        "meta": meta,
    }


def _site(ordinal: int, symbol: str | None, name: str | None, verb: str | None, **over):
    return StatementSiteRow(
        repository_id=over.pop("repository_id", "r"),
        ordinal=ordinal,
        file_path=(symbol or "a.py").split("::")[0],
        line=over.pop("line", 5),
        channel="sql",
        target=over.pop("target", "table"),
        name=name,
        verb=verb,
        via="model",
        symbol_id=symbol,
    )


@pytest.mark.parametrize(
    ("contract", "effect"),
    [
        (_contract("http", "consumer", "http::GET::/x"), "requests"),
        (_contract("http", "provider", "http::GET::/x"), None),
        (_contract("grpc", "consumer", "grpc::Basket/Get"), "requests"),
        # A client that is only held or registered.
        (_contract("grpc", "consumer", "grpc::Basket/*"), None),
        (_contract("topic", "provider", "topic::orders"), "sends"),
        (_contract("topic", "consumer", "topic::orders"), None),
        (_contract("socket", "provider", "socket::/#join", event="join"), "sends"),
        (_contract("socket", "consumer", "socket::/#join", event="join"), None),
        (_contract("socket", "consumer", "socket::/ws", path="/ws"), "requests"),
        (_contract("socket", "provider", "socket::/ws", path="/ws"), None),
        (_contract("data", "consumer", "data::orders", verb="join"), "reads"),
        (_contract("data", "consumer", "data::orders", verb="delete"), "writes"),
        (_contract("data", "provider", "data::orders"), None),
        (_contract("http", "consumer", "http::GET::/x", symbol=None), None),
    ],
)
def test_a_contract_is_an_effect_only_where_the_code_acts(contract, effect):
    assert [e.effect for e in call_effects([contract], [])] == ([effect] if effect else [])


def test_a_statement_site_wins_over_the_contract_of_the_same_table():
    data = [
        _contract("data", "consumer", "data::orders", verb="select"),
        _contract("data", "consumer", "data::users", verb="select"),
    ]
    found = call_effects(data, [_site(0, "a.py::f", "orders", "update")])
    assert [(e.effect, e.ref) for e in found] == [
        ("writes", "data::orders"),
        ("reads", "data::users"),
    ]


def test_a_table_is_spelled_as_its_contract_spells_it():
    data = [_contract("data", "consumer", "data::billing.invoices", verb="select")]
    sites = [_site(0, "a.py::f", "Invoices", "select"), _site(1, "a.py::f", "users", "select")]
    sites[0].schema_name, sites[1].schema_name = "billing", "public"
    assert [e.ref for e in call_effects(data, sites)] == ["data::billing.invoices", "data::users"]


def test_an_unread_verb_keeps_its_table_and_a_function_is_run():
    found = call_effects(
        [],
        [
            _site(0, "a.py::f", "orders", None),
            _site(1, "a.py::f", "refresh", "call", target="function"),
            _site(2, "a.py::f", None, "select"),
            _site(3, None, "jobs", "select"),
        ],
    )
    assert [(e.effect, e.ref) for e in found] == [
        ("runs", "data::orders"),
        ("runs", "function::refresh"),
        ("reads", None),
    ]


def test_a_place_that_may_touch_several_tables_names_none():
    def passed(ordinal, name, verb, via, line=5):
        site = _site(ordinal, "a.py::paged", name, verb, line=line)
        site.via = via
        return site

    found = call_effects(
        [],
        [
            passed(0, "users", "select", "passed"),
            passed(1, "posts", "select", "passed"),
            passed(2, "posts", "select", "open", line=9),
            # An include: both statements are sent.
            passed(3, "users", "select", "model", line=12),
            passed(4, "teams", "select", "model", line=12),
        ],
    )
    assert [(e.line, e.ref) for e in found] == [
        (5, None),
        (9, "data::posts"),
        (12, "data::users"),
        (12, "data::teams"),
    ]


async def _graph(session, repo_id, edges, *, language="python"):
    nodes = dict.fromkeys(n for source, target, *_ in edges for n in (source, target))
    for node in nodes:
        session.add(
            GraphNode(
                repository_id=repo_id,
                node_id=node,
                node_type="symbol",
                name=node.split("::")[-1],
                file_path=node.split("::")[0],
                language=language,
            )
        )
    for source, target, edge_type, origin in edges:
        session.add(
            GraphEdge(
                repository_id=repo_id,
                source_node_id=source,
                target_node_id=target,
                edge_type=edge_type,
                resolution_origin=origin,
                confidence=0.9,
            )
        )
    await session.flush()


async def test_the_walk_names_the_nearest_place_and_the_weakest_link(async_session, repo):
    await _graph(
        async_session,
        repo.id,
        [
            ("a.py::entry", "a.py::load", "calls", "same_file"),
            ("a.py::load", "b.py::store", "calls", "import_merged"),
            ("b.py::store", "a.py::entry", "calls", "import_scoped"),
        ],
    )
    async_session.add_all(
        [
            _site(0, "a.py::load", "orders", "select", repository_id=repo.id),
            _site(1, "b.py::store", "orders", "select", repository_id=repo.id),
            _site(2, "b.py::store", "orders", "insert", repository_id=repo.id),
            _site(3, "b.py::store", None, "select", repository_id=repo.id),
            _site(4, "c.py::other", "secrets", "select", repository_id=repo.id),
            # The same line again, for a second caller of the helper.
            _site(5, "b.py::store", "orders", "insert", repository_id=repo.id),
        ]
    )
    await async_session.flush()
    rows = {"a.py::entry": [_contract("http", "consumer", "http::GET::/x", "a.py::entry")]}

    found = await entry_effects(async_session, repo.id, "a.py::entry", lambda s: rows.get(s, []))

    assert [
        (r.effect.effect, r.effect.ref, r.effect.symbol_id, r.hops, r.level, r.more_places)
        for r in found.effects
    ] == [
        ("requests", "http::GET::/x", "a.py::entry", 0, None, 0),
        ("reads", "data::orders", "a.py::load", 1, "proven", 1),
        ("writes", "data::orders", "b.py::store", 2, "unmeasured", 0),
    ]
    assert found.functions == 3
    assert found.unnamed_statements == 1


async def test_a_guess_a_test_and_an_excluded_file_are_not_walked(async_session, repo):
    await _graph(
        async_session,
        repo.id,
        [
            ("a.py::entry", "b.py::guessed", "calls", "receiver_global"),
            ("a.py::entry", "tests/test_a.py::fake", "calls", "import_scoped"),
            ("a.py::entry", "old/c.py::gone", "calls", "import_scoped"),
        ],
    )
    found = await entry_effects(
        async_session,
        repo.id,
        "a.py::entry",
        lambda _s: [],
        excluded=lambda node_id: node_id.startswith("old/"),
    )
    assert (found.functions, found.guessed, found.skipped) == (1, 1, 2)

    found = await entry_effects(async_session, repo.id, "a.py::entry", lambda _s: [], max_depth=0)
    assert found.skipped == 0  # past the limit, it was not met


async def test_a_function_in_a_sample_reaches_its_own_callees(async_session, repo):
    base = "src/main/java/org/springframework/samples"
    await _graph(
        async_session,
        repo.id,
        [(f"{base}/A.java::A::get", f"{base}/B.java::B::load", "calls", "same_file")],
    )
    found = await entry_effects(async_session, repo.id, f"{base}/A.java::A::get", lambda _s: [])
    assert (found.functions, found.skipped) == (2, 0)


async def test_an_implementation_does_not_reach_its_siblings(async_session, repo):
    """From one implementation up to its base and down again is no call."""
    await _graph(
        async_session,
        repo.id,
        [
            ("a.py::A.run", "base.py::Base.run", "method_implements", None),
            ("base.py::Base.run", "b.py::B.run", "dispatches_to", None),
        ],
    )
    found = await entry_effects(async_session, repo.id, "a.py::A.run", lambda _s: [])
    assert found.functions == 1
    found = await entry_effects(async_session, repo.id, "base.py::Base.run", lambda _s: [])
    assert found.functions == 2


async def test_a_test_word_in_a_function_name_does_not_leave_it_out(async_session, repo):
    await _graph(
        async_session,
        repo.id,
        [("a.py::entry", "b.py::latest_orders", "calls", "import_scoped")],
    )
    found = await entry_effects(async_session, repo.id, "a.py::entry", lambda _s: [])
    assert (found.functions, found.skipped) == (2, 0)


async def test_building_an_object_runs_its_constructor_alone(async_session, repo):
    await _graph(
        async_session,
        repo.id,
        [
            ("a.py::entry", "b.py::Store", "calls", "import_scoped"),
            ("b.py::Store", "b.py::Store::__init__", "has_method", None),
            ("b.py::Store", "b.py::Store::drop", "has_method", None),
            ("b.py::Store::__init__", "b.py::connect", "calls", "same_file"),
        ],
    )
    async_session.add_all(
        [
            _site(0, "b.py::connect", "users", "select", repository_id=repo.id),
            _site(1, "b.py::Store::drop", "users", "delete", repository_id=repo.id),
        ]
    )
    await async_session.flush()
    found = await entry_effects(async_session, repo.id, "a.py::entry", lambda _s: [])
    assert [(r.effect.effect, r.effect.ref) for r in found.effects] == [("reads", "data::users")]


async def test_building_a_swift_object_does_not_run_its_deinit(async_session, repo):
    await _graph(
        async_session,
        repo.id,
        [
            ("a.swift::entry", "b.swift::Store", "calls", "import_scoped"),
            ("b.swift::Store", "b.swift::Store::init", "has_method", None),
            ("b.swift::Store", "b.swift::Store::deinit", "has_method", None),
        ],
        language="swift",
    )
    async_session.add_all(
        [
            _site(0, "b.swift::Store::init", "users", "select", repository_id=repo.id),
            _site(1, "b.swift::Store::deinit", "users", "delete", repository_id=repo.id),
        ]
    )
    await async_session.flush()
    found = await entry_effects(async_session, repo.id, "a.swift::entry", lambda _s: [])
    assert [(r.effect.effect, r.effect.ref) for r in found.effects] == [("reads", "data::users")]


async def test_the_limits_say_what_they_left(async_session, repo, monkeypatch):
    chain = [(f"a.py::f{i}", f"a.py::f{i + 1}", "calls", "same_file") for i in range(3)]
    await _graph(async_session, repo.id, [*chain, ("a.py::f0", "a.py::g", "calls", "same_file")])

    found = await entry_effects(async_session, repo.id, "a.py::f0", lambda _s: [], max_depth=1)
    assert (found.functions, found.beyond_depth) == (3, 1)

    monkeypatch.setattr(effects, "MAX_FUNCTIONS", 2)
    found = await entry_effects(async_session, repo.id, "a.py::f0", lambda _s: [])
    assert (found.functions, found.beyond_cap) == (2, 1)


async def test_outside_packages_are_counted_by_calling_function(async_session, repo):
    await _graph(async_session, repo.id, [("a.py::f", "a.py::g", "calls", "same_file")])
    for line, caller, kind, package in (
        (1, "a.py::f", "call", "requests"),
        (2, "a.py::f", "call", "requests"),
        (3, "a.py::g", "type", "requests"),
        # It holds only types: the call runs another library.
        (4, "a.py::f", "call", "mypy_boto3_s3"),
    ):
        async_session.add(
            ExternalCallSiteRow(
                repository_id=repo.id,
                file_path="a.py",
                line=line,
                caller_symbol_id=caller,
                local_name=package,
                symbol_path="get",
                ecosystem="pypi",
                module=package,
                package=package,
                external_node=f"external:{package}",
                binding="module",
                kind=kind,
            )
        )
    await async_session.flush()
    found = await entry_effects(async_session, repo.id, "a.py::f", lambda _s: [])
    assert found.packages == {"requests": 1}
