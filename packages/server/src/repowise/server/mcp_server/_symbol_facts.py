"""The fact row and direct test links a symbol card carries.

``get_symbol`` and the ``get_context`` symbol card both serve these, so an agent
learns what a function does and which tests run it without opening a test file.

Everything here is a positive statement. The stores behind it are floors:
``tests_json`` misses tests reached through dispatch tables, monkeypatching and
callbacks, and the call graph misses calls it could not resolve, so an empty
store says nothing. Nothing is printed when a store is empty or unmapped.

Measured on a hand-checked sample of this repository's index:

* stored test links one hop out are right every time; two hops out are right
  when labelled with the function in between; three hops out reach code the
  test never runs, so they are never shown;
* call edges from the ``resolution_basis.STRONG_CALL_ORIGINS`` were all real
  calls; ``import_merged`` and ``global_unique`` were often wrong, and
  ``global_unique`` was wrong for every TypeScript edge checked.

Which caller counts is ``resolution_basis.link_level``'s answer.
"""

from __future__ import annotations

import json
from collections.abc import Collection
from pathlib import PurePosixPath
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from repowise.core.analysis.execution_graph import is_reliable_execution_edge
from repowise.core.code_origin import path_origin
from repowise.core.ingestion.models import (
    EXECUTION_EDGE_TYPES,
    EXTENSION_TO_LANGUAGE,
)
from repowise.core.ingestion.resolution_basis import (
    STRONG_CALL_ORIGINS,
    STRONG_CALL_ORIGINS_BY_LANGUAGE,
    is_guess,
    link_level,
)
from repowise.core.ingestion.symbol_identity import file_of_symbol, module_symbol_id
from repowise.core.persistence.models import FunctionFact, GraphEdge, GraphNode, HealthFileMetric
from repowise.server.mcp_server._helpers import node_is_excluded
from repowise.server.mcp_server._references import symbol_identity

#: Test links the card shows, nearest first.
MAX_TEST_LINKS = 3
#: Assigned fields named in the fact row; the rest are counted.
_MAX_FIELDS_NAMED = 4


def _language(path: str) -> str | None:
    return EXTENSION_TO_LANGUAGE.get(PurePosixPath(path).suffix)


def _counts_as_caller(source: str, origin: str | None, symbol_id: str, exclude_spec: Any) -> bool:
    """A proven caller other than the symbol itself, outside the excluded files."""
    if source == symbol_id or node_is_excluded(source, exclude_spec):
        return False
    return link_level(origin, _language(file_of_symbol(source))) == "proven"


def _body_facts(fact: FunctionFact | None) -> list[str]:
    """What the stored walk saw the body do, positive facts only."""
    if fact is None:
        return []
    parts: list[str] = []
    if fact.awaits:
        parts.append("awaits")
    if fact.is_generator:
        parts.append("generator")
    fields = _assigned_fields(fact.receiver_assigns_json)
    if fields:
        named = ", ".join(fields[:_MAX_FIELDS_NAMED])
        more = len(fields) - _MAX_FIELDS_NAMED
        parts.append(f"assigns fields {named}" + (f" (+{more} more)" if more > 0 else ""))
    if fact.ccn is not None:
        parts.append(f"complexity {fact.ccn}")
    return parts


def _assigned_fields(value: str | None) -> list[str]:
    if not value:
        return []
    try:
        fields = json.loads(value)
    except (TypeError, ValueError):
        return []
    return sorted(f for f in fields if isinstance(f, str)) if isinstance(fields, list) else []


async def _caller_fact(
    session: AsyncSession, repo_id: str, symbol_id: str, exclude_spec: Any = None
) -> str | None:
    """``"N resolved callers, M in tests"`` over strong-origin ``calls`` edges.

    Test callers are judged by the caller file's stored code origin, read in the
    same query, then the owning file flag and finally the path. A caller in a
    file the repo rules exclude is not counted.
    """
    owner = aliased(GraphNode)
    rows = await session.execute(
        select(
            GraphEdge.source_node_id,
            GraphEdge.resolution_origin,
            HealthFileMetric.code_origin,
            HealthFileMetric.is_test,
            owner.is_test,
        )
        .outerjoin(
            GraphNode,
            (GraphNode.repository_id == GraphEdge.repository_id)
            & (GraphNode.node_id == GraphEdge.source_node_id),
        )
        .outerjoin(
            owner,
            (owner.repository_id == GraphEdge.repository_id)
            & (owner.node_type == "file")
            & (owner.node_id == GraphNode.file_path),
        )
        .outerjoin(
            HealthFileMetric,
            (HealthFileMetric.repository_id == GraphEdge.repository_id)
            & (HealthFileMetric.file_path == GraphNode.file_path),
        )
        .where(
            GraphEdge.repository_id == repo_id,
            GraphEdge.target_node_id == symbol_id,
            GraphEdge.edge_type == "calls",
            GraphEdge.resolution_origin.in_(
                sorted(STRONG_CALL_ORIGINS.union(*STRONG_CALL_ORIGINS_BY_LANGUAGE.values()))
            ),
        )
    )
    from repowise.core.analysis.finding_registry import stored_origin

    origins: dict[str, str] = {}
    for source, edge_origin, code_origin, is_test, file_test in rows.all():
        if not _counts_as_caller(source, edge_origin, symbol_id, exclude_spec):
            continue
        has_row = code_origin is not None or is_test is not None
        origins[source] = (
            stored_origin(code_origin, is_test)
            if has_row
            else path_origin(file_of_symbol(source), is_test=file_test)
        )
    if not origins:
        return None
    in_tests = sum(1 for origin in origins.values() if origin == "test")
    noun = "caller" if len(origins) == 1 else "callers"
    fact = f"{len(origins)} resolved {noun}"
    return fact + (f", {in_tests} in tests" if in_tests else "")


def _test_node(selector: str) -> str:
    """The graph node a selector's walk starts from: the test, or a JS/TS test file's module."""
    return selector if "::" in selector else module_symbol_id(selector)


async def _links_into(
    session: AsyncSession, repo_id: str, targets: Collection[str], sources: Collection[str] | None
) -> dict[tuple[str, str], bool]:
    """``{(source, target): guess}`` over the reliable execution edges the test map walked.

    A pair with one known edge is no guess. *sources* narrows the read when given.
    """
    stmt = select(
        GraphEdge.source_node_id,
        GraphEdge.target_node_id,
        GraphEdge.edge_type,
        GraphEdge.resolution_origin,
    ).where(
        GraphEdge.repository_id == repo_id,
        GraphEdge.target_node_id.in_(sorted(targets)),
        GraphEdge.edge_type.in_(sorted(EXECUTION_EDGE_TYPES)),
    )
    if sources is not None:
        stmt = stmt.where(GraphEdge.source_node_id.in_(sorted(sources)))
    out: dict[tuple[str, str], bool] = {}
    for source, target, edge_type, origin in (await session.execute(stmt)).all():
        if is_reliable_execution_edge(edge_type, origin):
            pair = (source, target)
            out[pair] = out.get(pair, True) and is_guess(origin, source)
    return out


def _test_link(selector: str, guess: bool, **via: str) -> dict[str, Any]:
    return {"run": selector, **via, **({"guess": True} if guess else {})}


def _guessed_selectors(into: dict[str, bool]) -> set[str]:
    """The selectors whose every call is a guess: *into* is ``{caller: guess}``.

    Several symbols of a file can share one selector (its test macros). A caller
    whose name does not say it is a test (Java, C#) is quoted by its own id.
    """
    from repowise.core.analysis.function_test_map import runnable_selector

    known = {runnable_selector(s) or s for s, guess in into.items() if not guess}
    return {runnable_selector(s) or s for s, guess in into.items() if guess} - known


async def _two_hop_links(
    session: AsyncSession,
    repo_id: str,
    symbol_id: str,
    selectors: list[str],
    middles: dict[str, bool],
) -> list[dict[str, Any]]:
    """Links of the tests that call the symbol through one of *middles*, ``{caller: guess}``."""
    if not selectors or not middles:
        return []
    chains = await _links_into(session, repo_id, middles, {_test_node(t) for t in selectors})
    links = []
    for selector in selectors:
        # A known chain first; then sorted, so the same index always names the same function.
        found = sorted(
            (guess or middles[x], x)
            for (s, x), guess in chains.items()
            if s == _test_node(selector)
        )
        if found:
            guess, x = found[0]
            via = _short_via(symbol_identity(x), selector, symbol_id)
            links.append(_test_link(selector, guess, via=via))
    return links


async def _test_links(
    session: AsyncSession,
    repo_id: str,
    symbol_id: str,
    fact: FunctionFact | None,
    exclude_spec: Any = None,
) -> list[dict[str, Any]]:
    """Runnable selectors of the tests that call the symbol, or call it through one function.

    A two-hop test names that function, a caller of the symbol the test calls directly. One
    with no such function found is left out rather than shown unlabelled. ``guess`` marks a
    link that rests on a guessed call.
    """
    from repowise.core.analysis.function_test_map import decode_tests

    mapped = decode_tests(fact.tests_json if fact is not None else None) or ()
    # A test in a file the repo rules exclude is not one to run.
    mapped = [t for t in mapped if not node_is_excluded(t.selector, exclude_spec)]
    if not mapped:
        return []
    into = {s: g for (s, _), g in (await _links_into(session, repo_id, [symbol_id], None)).items()}
    guessed = _guessed_selectors(into)
    direct = [t.selector for t in mapped if t.hops == 1][:MAX_TEST_LINKS]
    links = [_test_link(t, t in guessed) for t in direct]
    if len(links) == MAX_TEST_LINKS:
        return links
    # Every two-hop test is looked up, so one with no chain found never takes
    # the slot of a later one that has it. At most k=5 are stored.
    two_hop = [t.selector for t in mapped if t.hops == 2]
    middles = {
        s: g for s, g in into.items() if s != symbol_id and not node_is_excluded(s, exclude_spec)
    }
    links += await _two_hop_links(session, repo_id, symbol_id, two_hop, middles)
    return links[:MAX_TEST_LINKS]


def _short_via(via: str, selector: str, symbol_id: str) -> str:
    """*via* by its name alone when it sits in the test's file or the symbol's own."""
    path, _, name = via.partition("::")
    if path in (file_of_symbol(selector), file_of_symbol(symbol_id)):
        return name
    return via


async def symbol_card_facts(
    session: AsyncSession, repo_id: str, symbol_id: str, exclude_spec: Any = None
) -> dict[str, Any]:
    """``facts`` (one line) and ``tests`` for *symbol_id*; keys absent when there is nothing true to say.

    *exclude_spec* leaves out callers, tests and middle functions in files the
    repo rules exclude.
    """
    fact = await session.get(FunctionFact, (repo_id, symbol_id))
    parts = _body_facts(fact)
    callers = await _caller_fact(session, repo_id, symbol_id, exclude_spec)
    if callers:
        parts.append(callers)
    out: dict[str, Any] = {}
    if parts:
        out["facts"] = "; ".join(parts)
    tests = await _test_links(session, repo_id, symbol_id, fact, exclude_spec)
    if tests:
        out["tests"] = tests
    return out


__all__ = [
    "MAX_TEST_LINKS",
    "symbol_card_facts",
]
