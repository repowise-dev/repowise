"""Questions asking which tests cover a symbol (``tool_answer/covering_tests.py``)."""

from __future__ import annotations

from types import SimpleNamespace

import pathspec
import pytest

from repowise.core.persistence.models import FunctionFact, GraphEdge, GraphNode
from repowise.server.mcp_server import get_answer
from repowise.server.mcp_server.tool_answer import answer as answer_mod
from repowise.server.mcp_server.tool_answer.covering_tests import asks_for_tests, covering_tests

_TARGET = "pkg/store.py::Store::flush_rows"
_ASK = "Which tests cover flush_rows?"


def _node(rid: str, node_id: str, line: int, kind: str = "function") -> GraphNode:
    path, _, name = node_id.partition("::")
    return GraphNode(
        repository_id=rid,
        node_id=node_id,
        node_type="symbol",
        name=name.rsplit("::", 1)[-1],
        kind=kind,
        language="python",
        file_path=path,
        start_line=line,
        end_line=line + 5,
    )


async def _index(session, rid: str, tests_json: str | None, callers: int = 0) -> None:
    session.add(_node(rid, _TARGET, 10, "method"))
    session.add(
        FunctionFact(
            repository_id=rid, symbol_id=_TARGET, execution_role="unknown", tests_json=tests_json
        )
    )
    for i in range(callers):
        test = f"tests/test_store.py::test_{i}"
        session.add(_node(rid, test, 20 + i))
        session.add(
            GraphEdge(
                repository_id=rid,
                source_node_id=test,
                target_node_id=_TARGET,
                edge_type="calls",
                confidence=0.95,
                resolution_origin="same_file",
            )
        )
    await session.commit()


def _mapped(count: int, hops: int = 1) -> str:
    return "[" + ",".join(f'["tests/test_store.py::test_{i}",{hops}]' for i in range(count)) + "]"


async def _said(session, rid: str, question: str = _ASK) -> str | None:
    return await covering_tests(session, rid, question, {"flush_rows"}, None)


async def test_three_tests_are_named_with_their_lines_and_the_total(session, populated_db) -> None:
    await _index(session, populated_db, _mapped(5), callers=5)
    assert await _said(session, populated_db) == (
        "Tests known to call flush_rows (5 or more): test_0 (tests/test_store.py:20); "
        "test_1 (tests/test_store.py:21); test_2 (tests/test_store.py:22). "
        f'More: get_context(targets=["{_TARGET}"], include=["callers"]).'
    )


async def test_a_short_list_has_an_exact_count(session, populated_db) -> None:
    await _index(session, populated_db, _mapped(1), callers=1)
    said = await _said(session, populated_db)
    assert said.startswith("Tests known to call flush_rows (1): test_0 (tests/test_store.py:20).")


@pytest.mark.parametrize(
    ("tests_json", "said"),
    [
        ("[]", "The stored test map has no test that reaches flush_rows."),
        (None, "The index has no test map for flush_rows: "),
        # Reached through another function only: that function may never get to it.
        (_mapped(2, hops=2), "The stored test map has no test that calls flush_rows itself: "),
    ],
)
async def test_a_map_without_a_direct_test_says_so(session, populated_db, tests_json, said) -> None:
    await _index(session, populated_db, tests_json)
    answer = await _said(session, populated_db)
    assert answer.startswith(said)
    assert "test_0" not in answer


async def test_a_test_in_an_excluded_file_is_not_counted(session, populated_db) -> None:
    await _index(session, populated_db, _mapped(1), callers=1)
    spec = pathspec.PathSpec.from_lines("gitwildmatch", ["tests/"])
    said = await covering_tests(session, populated_db, _ASK, {"flush_rows"}, spec)
    assert said == "The stored test map has no test that reaches flush_rows."


async def test_an_unknown_name_gets_no_statement(session, populated_db) -> None:
    assert await _said(session, populated_db) is None


@pytest.mark.parametrize(
    ("question", "asks"),
    [
        (_ASK, True),
        ("What unit tests exercise flush_rows today?", True),
        ("Where is flush_rows tested?", True),
        ("Is there a test for flush_rows?", True),
        ("Is flush_rows covered by any tests?", True),
        ("How does flush_rows work?", False),
        ("Why does the test for flush_rows fail on Windows?", False),
        ("Which tests directly cover flush_rows?", True),
        ("Is there test coverage for flush_rows?", False),
        ("How do tests mock flush_rows?", False),
        ("How does flush_rows find which tests cover a diff?", False),
        ("Why does flush_rows skip lines not covered by tests?", False),
        ("Which tests cover the store?", False),
        ("What does the test suite check about flush_rows?", False),
        ("What is the test suite checking in flush_rows?", False),
        ("Explain what the test suite checks in flush_rows.", False),
        ("What are the tests covering flush_rows?", True),
        ("Which of the tests cover flush_rows?", True),
        ("Which test runner runs flush_rows?", False),
        ("Which test runs did flush_rows record?", False),
        ("Are there tests formatting the output of flush_rows?", False),
        ("Are there tests covering flush_rows?", True),
        ("Which test runs flush_rows?", True),
        ("Which test checksums does flush_rows write?", False),
        ("Which test is running flush_rows?", False),
        ("What tests exist for flush_rows?", True),
        ("Which unit test verifies flush_rows?", True),
        ("Which test exercises flush_rows?", True),
    ],
)
def test_only_a_question_for_the_tests_of_named_code_counts(question: str, asks: bool) -> None:
    ids = {"flush_rows"} if "flush_rows" in question else set()
    assert asks_for_tests(question, ids) is asks


class _Writer:
    """A model that repeats its prompt back, so the test can read it."""

    provider_name = "stub"
    model_name = "stub-1"

    def __init__(self) -> None:
        self.prompts: list[str] = []

    async def generate(self, *args, **kwargs):
        self.prompts.append(kwargs.get("user_prompt") or args[1])
        return SimpleNamespace(
            content="`flush_rows` writes the rows (pkg/store.py).", input_tokens=1, output_tokens=1
        )


@pytest.mark.parametrize("keyed", [False, True])
async def test_get_answer_names_the_tests_with_and_without_a_model(
    setup_mcp, session, monkeypatch, keyed: bool
) -> None:
    await _index(session, setup_mcp, _mapped(1), callers=1)
    model = _Writer() if keyed else None
    monkeypatch.setattr(answer_mod, "_resolve_provider_for_answer", lambda _path: model)
    said = "Tests known to call flush_rows (1): test_0 (tests/test_store.py:20)."

    reply = await get_answer("Which tests cover flush_rows in the auth service login?")
    if model is not None:
        assert said in model.prompts[0]
        assert reply["covering_tests"].startswith(said)
    else:
        assert reply["answer"].startswith(said)

    other = await get_answer("How does flush_rows work?")
    assert "Tests known to call" not in str(other)
