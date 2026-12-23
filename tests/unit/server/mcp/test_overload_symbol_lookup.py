"""Symbol lookup across overload ids.

Java and C# overloads of different arity carry ``#<parameter count>`` in their
ids. An id held from before that change, or typed from the source name, still
names the method: it returns every overload as one ambiguous answer, and a
suffixed id returns exactly its member.
"""

from __future__ import annotations

import json

import pytest
from sqlalchemy import select

from repowise.core.persistence.models import Repository, WikiSymbol
from repowise.server.mcp_server._symbol_lookup import resolve_symbol_rows

_FILE = "src/Validate.java"


async def _add_overloads(session) -> str:
    repo = (await session.execute(select(Repository))).scalars().first()
    for suffix, start in (("#1", 3), ("#2", 7)):
        session.add(
            WikiSymbol(
                repository_id=repo.id,
                file_path=_FILE,
                symbol_id=f"{_FILE}::Validate::notNull{suffix}",
                name="notNull",
                qualified_name="src.Validate.Validate.notNull",
                kind="method",
                signature="notNull(Object obj) -> void",
                start_line=start,
                end_line=start + 2,
                language="java",
            )
        )
    await session.flush()
    return repo.id


@pytest.mark.asyncio
async def test_the_plain_id_returns_the_whole_set(setup_mcp, session) -> None:
    repo_id = await _add_overloads(session)
    rows = await resolve_symbol_rows(session, repo_id, f"{_FILE}::Validate::notNull")
    assert sorted(r.symbol_id for r in rows) == [
        f"{_FILE}::Validate::notNull#1",
        f"{_FILE}::Validate::notNull#2",
    ]


@pytest.mark.asyncio
async def test_a_suffixed_id_returns_exactly_its_member(setup_mcp, session) -> None:
    repo_id = await _add_overloads(session)
    rows = await resolve_symbol_rows(session, repo_id, f"{_FILE}::Validate.notNull#2")
    assert [r.symbol_id for r in rows] == [f"{_FILE}::Validate::notNull#2"]


@pytest.mark.asyncio
async def test_an_unknown_member_falls_back_to_the_name(setup_mcp, session) -> None:
    """``notNull#9`` matches no row; its bare name still finds the set."""
    repo_id = await _add_overloads(session)
    rows = await resolve_symbol_rows(session, repo_id, f"{_FILE}::Other::notNull#9")
    assert len(rows) == 2


@pytest.mark.asyncio
async def test_a_count_only_id_returns_the_members_typed_under_it(setup_mcp, session) -> None:
    """``notNull#1`` held from before same-count overloads carried their types."""
    repo = (await session.execute(select(Repository))).scalars().first()
    for suffix, start in (("#1(Object)", 3), ("#1(String)", 7), ("#2", 11)):
        session.add(
            WikiSymbol(
                repository_id=repo.id,
                file_path=_FILE,
                symbol_id=f"{_FILE}::Validate::notNull{suffix}",
                name="notNull",
                qualified_name="src.Validate.Validate.notNull",
                kind="method",
                signature="notNull(Object obj) -> void",
                start_line=start,
                end_line=start + 2,
                language="java",
            )
        )
    await session.flush()
    rows = await resolve_symbol_rows(session, repo.id, f"{_FILE}::Validate::notNull#1")
    assert sorted(r.symbol_id for r in rows) == [
        f"{_FILE}::Validate::notNull#1(Object)",
        f"{_FILE}::Validate::notNull#1(String)",
    ]


_RUST_FROM = [
    "src/error.rs::Error::from#impl(From<io_Error>)",
    "src/error.rs::Error::from#impl(From<(A,B)>)",
]


@pytest.mark.asyncio
@pytest.mark.parametrize("target", ["src/error.rs::Error::from", "Error::from", "Error.from"])
async def test_a_rust_method_of_several_trait_impls_is_found_by_its_name(
    setup_mcp, session, target
) -> None:
    """Each tool lists both ``from``; the id one of them prints reads back as that one."""
    from repowise.server.mcp_server import get_context, get_symbol, search_codebase

    repo = (await session.execute(select(Repository))).scalars().first()
    for symbol_id, start in zip(_RUST_FROM, (3, 7), strict=True):
        session.add(
            WikiSymbol(
                repository_id=repo.id,
                file_path="src/error.rs",
                symbol_id=symbol_id,
                name="from",
                qualified_name="src.error.Error.from",
                kind="method",
                signature="fn from(e) -> Self",
                start_line=start,
                end_line=start + 2,
                language="rust",
            )
        )
    await session.commit()

    rows = await resolve_symbol_rows(session, repo.id, target)
    assert sorted(r.symbol_id for r in rows) == sorted(_RUST_FROM)
    for symbol_id in _RUST_FROM:
        rows = await resolve_symbol_rows(session, repo.id, symbol_id)
        assert [r.symbol_id for r in rows] == [symbol_id]

    symbol = json.dumps(await get_symbol(target))
    [card] = (await get_context([target]))["targets"].values()
    assert card["docs"]["match_note"].startswith("2 symbols match")
    assert [c["symbol_id"] for c in card["docs"]["candidates"]][0] in _RUST_FROM
    found = await search_codebase(target, mode="symbol", limit=10)
    listed = [r.get("symbol_id") for r in found["results"]]
    for symbol_id in _RUST_FROM:
        assert symbol_id in symbol
        assert symbol_id in listed
