"""load_frame_symbols: exact paths always, case folded only when asked."""

from __future__ import annotations

import asyncio

import pytest

from repowise.core.frame_resolver import load_frame_symbols
from repowise.core.persistence import create_session_factory, get_session
from repowise.core.persistence.database import create_engine, init_db
from repowise.core.persistence.models import HealthFileMetric, Repository, WikiSymbol


def _load(tmp_path, paths, **kw):
    async def run():
        engine = create_engine(f"sqlite+aiosqlite:///{tmp_path / 'wiki.db'}")
        try:
            await init_db(engine)
            async with get_session(create_session_factory(engine)) as session:
                session.add(Repository(id="r1", name="t", local_path=str(tmp_path), url=""))
                await session.flush()
                session.add(WikiSymbol(
                    repository_id="r1", file_path="Pkg/App.py", symbol_id="Pkg/App.py::run",
                    name="run", qualified_name="run", kind="function", start_line=1, end_line=3,
                ))
                session.add(HealthFileMetric(repository_id="r1", file_path="pkg/empty.py",
                                             code_origin="production"))
                await session.flush()
                return await load_frame_symbols(session, "r1", paths, **kw)
        finally:
            await engine.dispose()

    return asyncio.run(run())


def test_exact_paths_load_symbols_and_files_without_symbols(tmp_path) -> None:
    symbols, origins = _load(tmp_path, ["Pkg/App.py", "pkg/empty.py", "pkg/app.py"])
    assert set(symbols) == {"Pkg/App.py", "pkg/empty.py"}
    assert [s.qualified_name for s in symbols["Pkg/App.py"]] == ["run"]
    assert symbols["pkg/empty.py"] == [] and origins == {"pkg/empty.py": "production"}


def test_fold_case_finds_a_path_spelled_in_another_case(tmp_path) -> None:
    symbols, _ = _load(tmp_path, ["pkg/app.py"], fold_case=True)
    assert set(symbols) == {"Pkg/App.py"}


def test_fold_case_still_looks_when_one_spelling_is_found_exactly(tmp_path) -> None:
    # pkg/APP.py folds onto Pkg/App.py, found exactly for the other frame; its
    # lookup still runs, so a second file differing only in case would show.
    symbols, _ = _load(tmp_path, ["Pkg/App.py", "PKG/APP.py"], fold_case=True)
    assert set(symbols) == {"Pkg/App.py"}
    assert [s.qualified_name for s in symbols["Pkg/App.py"]] == ["run"]


def test_ingest_knows_a_file_indexed_without_symbols(tmp_path) -> None:
    # An import row's file may have no symbols (an ``__init__.py`` of imports):
    # ingest must still know it, or the row is skipped as an unknown file.
    from repowise.core.evidence.ingest import load_symbols

    async def run():
        engine = create_engine(f"sqlite+aiosqlite:///{tmp_path / 'wiki.db'}")
        try:
            await init_db(engine)
            async with get_session(create_session_factory(engine)) as session:
                session.add(Repository(id="r1", name="t", local_path=str(tmp_path), url=""))
                await session.flush()
                session.add(
                    HealthFileMetric(
                        repository_id="r1", file_path="pkg/empty.py", code_origin="production"
                    )
                )
                await session.flush()
                return await load_symbols(session, "r1", ["pkg/empty.py", "pkg/gone.py"])
        finally:
            await engine.dispose()

    assert asyncio.run(run()) == {"pkg/empty.py": {}}


def test_clr_symbols_are_each_cs_files_namespaces_types_and_callables(tmp_path) -> None:
    from repowise.core.frame_resolver import load_clr_symbols

    rows = [
        ("src/Cart.cs", "src/Cart.cs::Shop.Billing", "Shop.Billing", "module", 3, 3),
        ("src/Cart.cs", "src/Cart.cs::Cart", "Cart", "class", 5, 40),
        ("src/Cart.cs", "src/Cart.cs::Cart::Total", "Total", "method", 7, 15),
        ("src/Cart.cs", "src/Cart.cs::Cart::_items", "_items", "variable", 6, 6),
        ("src/app.py", "src/app.py::run", "run", "function", 1, 3),
    ]

    async def run():
        engine = create_engine(f"sqlite+aiosqlite:///{tmp_path / 'wiki.db'}")
        try:
            await init_db(engine)
            async with get_session(create_session_factory(engine)) as session:
                session.add(Repository(id="r1", name="t", local_path=str(tmp_path), url=""))
                await session.flush()
                for path, sid, name, kind, start, end in rows:
                    session.add(WikiSymbol(
                        repository_id="r1", file_path=path, symbol_id=sid, name=name,
                        qualified_name=name, kind=kind, start_line=start, end_line=end,
                    ))
                await session.flush()
                return await load_clr_symbols(session, "r1")
        finally:
            await engine.dispose()

    symbols = asyncio.run(run())
    assert set(symbols) == {"src/Cart.cs"}
    assert sorted(s.name for s in symbols["src/Cart.cs"]) == ["Cart", "Shop.Billing", "Total"]


def _cpp_symbols(tmp_path, rows):
    from repowise.core.frame_resolver import load_cpp_symbols

    async def run():
        engine = create_engine(f"sqlite+aiosqlite:///{tmp_path / 'wiki.db'}")
        try:
            await init_db(engine)
            async with get_session(create_session_factory(engine)) as session:
                session.add(Repository(id="r1", name="t", local_path=str(tmp_path), url=""))
                await session.flush()
                for path, sid, name, kind in rows:
                    session.add(WikiSymbol(
                        repository_id="r1", file_path=path, symbol_id=sid, name=name,
                        qualified_name=name, kind=kind, start_line=1, end_line=3,
                    ))
                await session.flush()
                return await load_cpp_symbols(session, "r1")
        finally:
            await engine.dispose()

    return asyncio.run(run())


CPP_ROWS = [
    ("src/tree.cpp", "src/tree.cpp::Tree", "Tree", "class"),
    ("src/tree.cpp", "src/tree.cpp::Tree::Find", "Find", "method"),
    ("src/tree.h", "src/tree.h::Tree::kMax", "kMax", "variable"),
    ("tools/gen.py", "tools/gen.py::run", "run", "function"),
]


def test_cpp_symbols_are_each_c_and_cpp_files_types_and_callables(tmp_path) -> None:
    symbols = _cpp_symbols(tmp_path, CPP_ROWS)
    assert set(symbols) == {"src/tree.cpp"}
    assert sorted(s.name for s in symbols["src/tree.cpp"]) == ["Find", "Tree"]


@pytest.mark.parametrize("other", ["src/lib.rs", "lib/worker.rb", "src/Worker.php"])
def test_no_cpp_symbols_when_another_scoped_language_is_indexed_too(tmp_path, other: str) -> None:
    # A pathless ``a::B::c`` frame could be either language's.
    rows = [*CPP_ROWS, (other, f"{other}::find", "find", "function")]
    assert _cpp_symbols(tmp_path, rows) == {}
