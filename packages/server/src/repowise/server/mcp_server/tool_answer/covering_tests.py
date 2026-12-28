"""The tests that call a symbol, for a question asking which tests cover it.

Read from the stored test map through ``symbol_card_facts``, the lookup behind
``get_context``'s symbol card. Only tests that call the symbol themselves are
named: one that calls it through another function often takes a branch that
never gets there.
"""

from __future__ import annotations

import re
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from repowise.core.analysis.function_test_map import FUNCTION_TEST_K, decode_tests
from repowise.core.ingestion.resolution_basis import GUESS_PHRASE
from repowise.core.persistence.crud import get_graph_nodes_by_ids
from repowise.core.persistence.models import FunctionFact
from repowise.server.mcp_server._helpers import node_is_excluded
from repowise.server.mcp_server._symbol_facts import symbol_card_facts
from repowise.server.mcp_server.tool_answer.callers import _named_ids, _named_targets

_ASKS_FOR_TESTS = re.compile(
    # "What does / is / the test check" asks what a test does, not which tests there are.
    r"\b(?:which|what(?!\s+the\b))\s+(?:(?!(?:do|does|did|is|was|will|would|should|can)\b)[\w-]+\s+){0,2}?"
    r"tests?(?:\s+(?:files?|cases?|functions?|suites?))?"
    r"\s+(?:[a-z]+ly\s+)?(?:cover|exercis|call|hit|run|reach|touch|check|verif|test|exist)"
    r"(?:e|y|e?s|e?d|ies|ied|(?:y|t|n)?ing)?\b(?!\s+(?:do|does|did)\b)"
    r"|\b(?:is|are)\s+there\s+(?:any\s+|a\s+)?(?:[\w-]+\s+)?tests?\s+(?:for|that|cover(?:ing)?)\b"
    r"|\bwhere\s+(?:is|are)\s+[^?\n]{1,80}?\s+(?:unit[- ])?tested\b"
    r"|\b(?:is|are)\s+[^?\n]{1,80}?\s+covered\s+by\s+(?:any\s+|a\s+)?tests?\b",
    re.IGNORECASE,
)
#: Before the match, a question about code that itself deals with tests.
_ASKS_HOW = re.compile(r"\b(?:how|why)\b", re.IGNORECASE)


def asks_for_tests(question: str, question_ids: set[str]) -> bool:
    """Whether the question names code and asks which tests cover it."""
    asked = _ASKS_FOR_TESTS.search(question) if _named_ids(question_ids, question) else None
    return asked is not None and not _ASKS_HOW.search(question, 0, asked.start())


async def covering_tests(
    session: AsyncSession, repo_id: str, question: str, question_ids: set[str], exclude_spec: Any
) -> str | None:
    """One statement about the tests of the one symbol the question names."""
    if not asks_for_tests(question, question_ids):
        return None
    targets = await _named_targets(
        session, repo_id, _named_ids(question_ids, question), question, exclude_spec
    )
    if len(targets) != 1:
        return None
    target = targets[0]
    more = f'get_context(targets=["{target.node_id}"], include=["callers"])'
    fact = await session.get(FunctionFact, (repo_id, target.node_id))
    mapped = decode_tests(fact.tests_json if fact is not None else None)
    if mapped is None:
        return f"The index has no test map for {target.name}: {more} lists what calls it."
    # Decided before excluded tests go: a full map may have left out allowed ones.
    full = sum(t.hops == 1 for t in mapped) == FUNCTION_TEST_K
    mapped = [t for t in mapped if not node_is_excluded(t.selector, exclude_spec)]
    if not mapped:
        return f"The stored test map has no test that reaches {target.name}."
    card = await symbol_card_facts(session, repo_id, target.node_id, exclude_spec)
    direct = [t for t in card.get("tests") or () if "via" not in t]
    if not direct:
        return f"The stored test map has no test that calls {target.name} itself: {more}."
    nodes = await get_graph_nodes_by_ids(session, repo_id, [t["run"] for t in direct])
    count = f"{sum(t.hops == 1 for t in mapped)}{' or more' if full else ''}"
    said = "; ".join(_place(t, nodes.get(t["run"])) for t in direct)
    return f"Tests known to call {target.name} ({count}): {said}. More: {more}."


def _place(test: dict[str, Any], node: Any) -> str:
    """``name (file:line)``, or the file alone where the map holds no more."""
    path, _, name = test["run"].partition("::")
    line = node.start_line if node is not None else None
    where = f"{path}:{line}" if line else path
    guess = f" ({GUESS_PHRASE})" if test.get("guess") else ""
    return (f"{name} ({where})" if name else where) + guess
