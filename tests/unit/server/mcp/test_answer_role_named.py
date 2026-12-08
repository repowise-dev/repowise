"""A plain word the question types as code ("the main function of foo") joins the
question's identifiers when its other words pin the definition to one file."""

from __future__ import annotations

import pytest

from repowise.server.mcp_server.tool_answer.answer import _fallback_targets
from repowise.server.mcp_server.tool_answer.symbols import role_named_symbols


class _Rows:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return self._rows


class _Session:
    """Answers the one name/path query with the definitions given."""

    def __init__(self, defs: dict[str, list[str]]):
        self._defs = defs

    async def execute(self, _stmt):
        return _Rows([(name, path) for name, paths in self._defs.items() for path in paths])


_MAINS = {"main": ["cmd/agentd/agentd.go", "cmd/cli/main.go", "tools/gen/main.go"]}


@pytest.mark.asyncio
async def test_a_role_named_word_pinned_to_one_file_joins() -> None:
    q = "Where is the main function of the agentd daemon and what does it do?"
    assert await role_named_symbols(_Session(_MAINS), "r", q, set()) == {"main"}


@pytest.mark.asyncio
async def test_a_role_named_word_the_question_does_not_pin_stays_out() -> None:
    # Two definitions share the question's other words: no single file is named.
    defs = {"main": ["cmd/server/main.go", "cmd/edge-server/main.go", "tools/gen/main.go"]}
    q = "Where is the main function of the server command?"
    assert await role_named_symbols(_Session(defs), "r", q, set()) == set()
    assert (
        await role_named_symbols(_Session(_MAINS), "r", "What does the main function do?", set())
        == set()
    )


@pytest.mark.asyncio
async def test_a_role_named_word_with_one_definition_joins() -> None:
    defs = {"tokenize": ["src/lexer.py"]}
    assert await role_named_symbols(
        _Session(defs), "r", "How does the tokenize function split input?", set()
    ) == {"tokenize"}


@pytest.mark.asyncio
async def test_a_sentence_opening_capital_still_names_the_symbol() -> None:
    q = "Main function of the agentd daemon: what does it start?"
    # The identifier extractor already holds ``Main``; the definition is ``main``.
    assert await role_named_symbols(_Session(_MAINS), "r", q, {"Main"}) == {"main"}


@pytest.mark.asyncio
async def test_a_differently_cased_name_elsewhere_must_also_be_narrowed() -> None:
    defs = {"main": ["cmd/agentd/main.go"], "Main": ["lib/model.py"]}
    q = "Where is the main function of agentd?"
    assert await role_named_symbols(_Session(defs), "r", q, set()) == {"main"}


@pytest.mark.asyncio
async def test_no_role_noun_or_a_known_name_asks_nothing() -> None:
    class _NoQuery:
        async def execute(self, _stmt):  # pragma: no cover - must not run
            raise AssertionError("queried")

    assert await role_named_symbols(_NoQuery(), "r", "How does agentd start up?", set()) == set()
    # A word after the noun is a verb, never a name.
    assert (
        await role_named_symbols(
            _NoQuery(),
            "r",
            "Which class handles retries? How does the function validate input?",
            set(),
        )
        == set()
    )
    assert (
        await role_named_symbols(
            _Session({"parse_args": ["a.py"]}),
            "r",
            "How does the parse_args function work?",
            {"parse_args"},
        )
        == set()
    )


def test_fallback_targets_are_files_an_agent_can_open() -> None:
    hits = [
        {"target_path": "src/a.py::run"},
        {"target_path": "src/a.py"},
        {"target_path": "src/b.go::Server::Start"},
        {"target_path": "layer:application"},
    ]
    assert _fallback_targets(hits) == ["src/a.py", "src/b.go"]
