"""A bad argument is named, not answered with a reassuring negative (#1496).

Every test calls the real tool entry point. The bugs these cover survived
because a misspelled filter is a *successful* call: it matches nothing, and an
empty result reads as an answer.
"""

from __future__ import annotations

import pytest


def _entry(result: dict, argument: str) -> dict:
    """The ignored_arguments entry for *argument*, or fail saying what is there."""
    entries = result.get("ignored_arguments", [])
    for e in entries:
        if e["argument"] == argument:
            return e
    pytest.fail(f"no ignored_arguments entry for {argument!r}; got {entries!r}")


class TestDeadCodeKind:
    @pytest.mark.asyncio
    async def test_unknown_kind_is_named_and_not_filtered_on(self, setup_mcp):
        # Issue #1496's own call: the plural is not a kind, and filtering on it
        # reported "No dead code found matching your filters" over 3 findings.
        from repowise.server.mcp_server import get_dead_code

        result = await get_dead_code(kind="unused_exports")

        assert result["summary"]["filtered_findings"] == 3
        assert "No dead code found" not in result["impact"]["recommendation"]
        entry = _entry(result, "kind")
        assert entry["values"] == ["unused_exports"]
        assert "unused_export" in entry["valid"]

    @pytest.mark.asyncio
    async def test_known_kind_still_filters(self, setup_mcp):
        from repowise.server.mcp_server import get_dead_code

        result = await get_dead_code(kind="unused_export")

        assert result["summary"]["filtered_findings"] == 2
        assert "ignored_arguments" not in result

    @pytest.mark.asyncio
    async def test_valid_kinds_are_the_analyzer_vocabulary(self, setup_mcp):
        # Pinned to the enum the analyzer writes, not to a hand-copied twin:
        # a fifth kind added there must not read as a typo here.
        from repowise.core.analysis.dead_code.models import DeadCodeKind
        from repowise.server.mcp_server import get_dead_code

        result = await get_dead_code(kind="nonsense")

        assert _entry(result, "kind")["valid"] == sorted(k.value for k in DeadCodeKind)


class TestDeadCodeMinConfidence:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("value", "expected"),
        # Engine bands (0.7 / 0.4): dc1 0.9 and dc2 0.7 are high, dc3 0.5 medium.
        [("high", 2), ("medium", 3), ("low", 3)],
    )
    async def test_tier_names_resolve_to_their_own_bands(self, setup_mcp, value, expected):
        # The response is organised by these words and each tier description
        # states its band; passing one back used to be a float_parsing error.
        from repowise.server.mcp_server import get_dead_code

        result = await get_dead_code(min_confidence=value)

        assert result["summary"]["filtered_findings"] == expected
        assert "ignored_arguments" not in result

    @pytest.mark.asyncio
    async def test_tier_name_agrees_with_the_tier_it_names(self, setup_mcp):
        # min_confidence="high" must return exactly what tiers.high holds,
        # or the input and output vocabularies mean different things again.
        from repowise.server.mcp_server import get_dead_code

        floored = await get_dead_code(min_confidence="high")
        full = await get_dead_code()

        assert floored["summary"]["filtered_findings"] == full["tiers"]["high"]["count"]

    @pytest.mark.asyncio
    async def test_numeric_string_is_still_a_number(self, setup_mcp):
        # Widening the annotation to float | str is what lets "0.8" through.
        from repowise.server.mcp_server import get_dead_code

        result = await get_dead_code(min_confidence="0.8")

        assert result["summary"]["filtered_findings"] == 1
        assert "ignored_arguments" not in result

    @pytest.mark.asyncio
    async def test_float_is_unchanged(self, setup_mcp):
        from repowise.server.mcp_server import get_dead_code

        result = await get_dead_code(min_confidence=0.8)

        assert result["summary"]["filtered_findings"] == 1
        assert "ignored_arguments" not in result

    @pytest.mark.asyncio
    async def test_unrecognised_string_falls_back_and_is_named(self, setup_mcp):
        from repowise.server.mcp_server import get_dead_code

        result = await get_dead_code(min_confidence="hgih")

        assert result["summary"]["filtered_findings"] == 3
        assert _entry(result, "min_confidence")["values"] == ["hgih"]


class TestDeadCodeTier:
    @pytest.mark.asyncio
    async def test_unknown_tier_returns_every_tier_and_is_named(self, setup_mcp):
        # The worst of the three: a wrong tier emptied the whole tiers object,
        # so the response carried no structure to read the miss off.
        from repowise.server.mcp_server import get_dead_code

        result = await get_dead_code(tier="High")

        assert sorted(result["tiers"]) == ["high", "low", "medium"]
        assert _entry(result, "tier")["values"] == ["High"]

    @pytest.mark.asyncio
    async def test_known_tier_still_scopes(self, setup_mcp):
        from repowise.server.mcp_server import get_dead_code

        result = await get_dead_code(tier="high")

        assert sorted(result["tiers"]) == ["high"]
        assert "ignored_arguments" not in result


class TestContextInclude:
    @pytest.mark.asyncio
    async def test_unknown_include_key_is_named(self, setup_mcp):
        from repowise.server.mcp_server import get_context

        result = await get_context(["src/auth/service.py"], include=["ownersip"])

        entry = _entry(result, "include")
        assert entry["values"] == ["ownersip"]
        assert "ownership" in entry["valid"]

    @pytest.mark.asyncio
    async def test_several_unknown_keys_share_one_entry(self, setup_mcp):
        # One vocabulary listing however many values miss it — the note ships
        # on the agent surface, where a repeated 12-item list is real budget.
        from repowise.server.mcp_server import get_context

        result = await get_context(["src/auth/service.py"], include=["ownersip", "caller"])

        assert len(result["ignored_arguments"]) == 1
        assert _entry(result, "include")["values"] == ["ownersip", "caller"]

    @pytest.mark.asyncio
    async def test_a_known_key_alongside_a_typo_still_resolves(self, setup_mcp):
        from repowise.server.mcp_server import get_context

        result = await get_context(["src/auth/service.py"], include=["ownership", "ownersip"])

        assert "ownership" in result["targets"]["src/auth/service.py"]
        assert _entry(result, "include")["values"] == ["ownersip"]

    @pytest.mark.asyncio
    async def test_health_is_a_real_block_not_a_typo(self, setup_mcp):
        # Tested in targets.py but missing from both docstrings, so it was the
        # one live key a hand-written allow-list would have rejected.
        from repowise.server.mcp_server import get_context

        result = await get_context(["src/auth/service.py"], include=["health"])

        assert "ignored_arguments" not in result

    @pytest.mark.asyncio
    async def test_always_on_defaults_are_legal_to_pass(self, setup_mcp):
        from repowise.server.mcp_server import get_context

        result = await get_context(["src/auth/service.py"], include=["docs", "freshness"])

        assert "ignored_arguments" not in result

    @pytest.mark.asyncio
    async def test_unadvertised_keys_are_still_served(self, setup_mcp):
        # Left out of the tool description, never out of the vocabulary.
        from repowise.server.mcp_server import get_context, get_risk

        card = await get_context(
            ["src/auth/service.py"], include=["metrics", "community", "provenance"]
        )
        risk = await get_risk(["src/auth/service.py"], include=["churn", "scales", "changes"])

        assert "ignored_arguments" not in card and "ignored_arguments" not in risk
        target = card["targets"]["src/auth/service.py"]
        assert {"metrics", "provenance"} <= target.keys()
        assert "risk_scales" in risk

    @pytest.mark.asyncio
    async def test_clean_call_adds_nothing(self, setup_mcp):
        from repowise.server.mcp_server import get_context

        result = await get_context(["src/auth/service.py"])

        assert "ignored_arguments" not in result


class TestSearchKind:
    @pytest.mark.asyncio
    async def test_unknown_kind_is_named(self, setup_mcp):
        from repowise.server.mcp_server import search_codebase

        result = await search_codebase("authentication service", kind="tests")

        entry = _entry(result, "kind")
        assert entry["values"] == ["tests"]
        assert entry["valid"] == ["code", "config", "doc", "implementation", "test"]

    @pytest.mark.asyncio
    async def test_known_kind_adds_nothing(self, setup_mcp):
        from repowise.server.mcp_server import search_codebase

        result = await search_codebase("authentication service", kind="implementation")

        assert "ignored_arguments" not in result

    @pytest.mark.asyncio
    async def test_symbol_mode_carries_the_note_too(self, setup_mcp):
        # search_codebase has three return paths and they are easy to fix one
        # at a time; an identifier-shaped query routes past the concept path.
        from repowise.server.mcp_server import search_codebase

        result = await search_codebase("AuthService", kind="tests")

        assert _entry(result, "kind")["values"] == ["tests"]


class TestSearchMode:
    # An unknown mode used to be remapped to ``auto`` inside ``_resolve_mode``
    # with nothing in the response, so the caller got a different search
    # strategy than the one it asked for and could not tell (#2347).

    @pytest.mark.asyncio
    async def test_unknown_mode_is_named(self, setup_mcp):
        from repowise.server.mcp_server import search_codebase

        result = await search_codebase("authentication service", mode="symbl")

        entry = _entry(result, "mode")
        assert entry["values"] == ["symbl"]
        assert entry["valid"] == ["auto", "concept", "hybrid", "path", "symbol"]

    @pytest.mark.asyncio
    async def test_unknown_mode_still_runs_under_auto(self, setup_mcp):
        # An identifier-shaped query is what ``auto`` routes to symbol search,
        # so landing there shows the dropped mode fell back to ``auto``.
        from repowise.server.mcp_server import search_codebase

        result = await search_codebase("AuthService", mode="symbl")

        assert result["mode"] == "symbol"
        assert _entry(result, "mode")["values"] == ["symbl"]

    @pytest.mark.asyncio
    async def test_unknown_mode_falls_back_to_auto_not_a_fixed_mode(self, setup_mcp):
        # ``auto`` sends a path-shaped query to path search, so this tells a
        # real ``auto`` fallback apart from one pinned to any single mode.
        from repowise.server.mcp_server import search_codebase

        result = await search_codebase("src/auth/service.py", mode="symbl")

        assert result["mode"] == "path"
        assert _entry(result, "mode")["values"] == ["symbl"]

    @pytest.mark.asyncio
    async def test_unknown_mode_is_reported_as_spelled(self, setup_mcp):
        # Only a valid mode is case-folded; a miss is named as the caller wrote it.
        from repowise.server.mcp_server import search_codebase

        result = await search_codebase("authentication service", mode="Symbl")

        assert _entry(result, "mode")["values"] == ["Symbl"]

    @pytest.mark.asyncio
    async def test_known_mode_adds_nothing(self, setup_mcp):
        from repowise.server.mcp_server import search_codebase

        result = await search_codebase("authentication service", mode="concept")

        assert "ignored_arguments" not in result

    @pytest.mark.asyncio
    async def test_mode_is_still_case_insensitive(self, setup_mcp):
        # ``_resolve_mode`` has always lowercased the mode; validation must not
        # turn a capitalised but valid mode into a typo.
        from repowise.server.mcp_server import search_codebase

        result = await search_codebase("authentication service", mode="Symbol")

        assert result["mode"] == "symbol"
        assert "ignored_arguments" not in result


class TestSearchPatternAlias:
    # A host that defers tool schemas lets the model call search_codebase before
    # it has seen one, so it guesses grep's `pattern` for `query`.

    @pytest.mark.asyncio
    async def test_pattern_alone_runs_as_the_query(self, setup_mcp):
        from repowise.server.mcp_server import search_codebase

        by_pattern = await search_codebase(pattern="AuthService")
        by_query = await search_codebase("AuthService")

        assert "error" not in by_pattern
        assert by_pattern["mode"] == by_query["mode"] == "symbol"
        assert by_pattern["results"] == by_query["results"]
        assert "ignored_arguments" not in by_pattern

    @pytest.mark.asyncio
    async def test_query_wins_and_pattern_is_named(self, setup_mcp):
        from repowise.server.mcp_server import search_codebase

        result = await search_codebase("AuthService", pattern="src/auth/service.py")

        assert result["mode"] == "symbol"
        entry = _entry(result, "pattern")
        assert entry["values"] == ["src/auth/service.py"]
        assert entry["superseded_by"] == "query"

    @pytest.mark.asyncio
    async def test_neither_names_the_required_argument(self, setup_mcp):
        from repowise.server.mcp_server import search_codebase

        result = await search_codebase()

        assert result["results"] == []
        assert "`query`" in result["error"]
        assert "`pattern`" in result["error"]

    @pytest.mark.asyncio
    async def test_schema_accepts_pattern_without_query(self):
        # The original failure was FastMCP's own validation, before the body ran.
        # pattern is not advertised, but that validation still takes it.
        from repowise.server.mcp_server import mcp

        tools = await mcp.list_tools()
        schema = next(t for t in tools if t.name == "search_codebase").inputSchema
        arg_model = mcp._tool_manager.get_tool("search_codebase").fn_metadata.arg_model

        assert "query" not in schema.get("required", [])
        assert arg_model.model_validate({"pattern": "AuthService"}).pattern == "AuthService"

    @pytest.mark.asyncio
    async def test_unadvertised_pattern_works_through_the_server(self, setup_mcp):
        import json

        from repowise.server.mcp_server import mcp

        result = await mcp.call_tool("search_codebase", {"pattern": "AuthService"})
        content = result.content if hasattr(result, "content") else result[0]
        payload = json.loads(content[0].text)

        assert "error" not in payload
        assert payload["mode"] == "symbol"


async def _call(name: str, arguments: dict) -> dict:
    """*name* called through the server, as a client calls it, decoded."""
    import json

    from repowise.server.mcp_server import mcp

    result = await mcp.call_tool(name, arguments)
    content = result.content if hasattr(result, "content") else result[0]
    return json.loads(content[0].text)


class TestClientArgumentShapes:
    # Clients send arguments in shapes the schema does not name. FastMCP turned
    # the first two into a validation error before the tool ran, and dropped
    # the third without a word, so the tool said a required argument was missing.

    @pytest.mark.asyncio
    async def test_bare_string_for_a_list_is_one_item(self, setup_mcp):
        as_list = await _call("get_context", {"targets": ["src/auth/service.py"]})
        as_string = await _call("get_context", {"targets": "src/auth/service.py"})

        assert "error" not in as_string
        assert as_string["targets"].keys() == as_list["targets"].keys()

    @pytest.mark.asyncio
    async def test_bare_string_include_is_one_item(self, setup_mcp):
        result = await _call(
            "get_context", {"targets": ["src/auth/service.py"], "include": "callers"}
        )

        assert "error" not in result
        assert "ignored_arguments" not in result

    @pytest.mark.asyncio
    async def test_json_encoded_list_is_still_parsed(self, setup_mcp):
        result = await _call("get_context", {"targets": '["src/auth/service.py"]'})

        assert list(result["targets"]) == ["src/auth/service.py"]

    @pytest.mark.asyncio
    async def test_null_optional_argument_takes_its_default(self, setup_mcp):
        result = await _call("search_codebase", {"query": "AuthService", "limit": None})

        assert "error" not in result
        assert result["mode"] == "symbol"

    @pytest.mark.asyncio
    async def test_unknown_key_is_named_with_the_tool_arguments(self, setup_mcp):
        result = await _call("get_risk", {"files": ["src/auth/service.py"]})

        assert result["unrecognized_arguments"] == ["files"]
        assert {"targets", "changed_files"} <= set(result["expected_arguments"])

    @pytest.mark.asyncio
    async def test_unknown_key_is_forgotten_after_the_call(self, setup_mcp):
        await _call("get_symbol", {"name": "AuthService"})
        result = await _call("get_symbol", {})

        assert "requires `symbol_id`" in result["error"]
        assert "unrecognized_arguments" not in result

    @pytest.mark.asyncio
    async def test_unknown_key_is_refused_when_every_argument_is_optional(self, setup_mcp):
        # Issue #7871's call: get_change_risk takes no required argument, so a
        # dropped key used to review HEAD and answer as if nothing was wrong.
        result = await _call("get_change_risk", {"ref": "HEAD~1", "baseline": 0})

        assert result["unrecognized_arguments"] == ["ref"]
        assert "revspec" in result["expected_arguments"]
        assert "`ref`" in result["error"]

    @pytest.mark.asyncio
    async def test_known_arguments_add_nothing_to_an_error(self, setup_mcp):
        result = await _call("get_risk", {"targets": [], "since": "soon"})

        assert "unrecognized_arguments" not in result


async def _call_raw(name: str, arguments: dict):
    """*name* called through the server, the result as the client receives it."""
    from repowise.server.mcp_server import mcp

    return await mcp.call_tool(name, arguments)


class TestArgumentValidation:
    # A value of the wrong type failed FastMCP's validation before any layer of
    # ours ran: the agent read pydantic's text as an isError result, and the
    # call left no mcp_tool_call event.

    @pytest.mark.asyncio
    async def test_wrong_type_is_named_with_the_type_and_a_value(self, setup_mcp):
        raw = await _call_raw(
            "get_symbol", {"symbol_id": "src/auth/service.py::AuthService", "depth": "two"}
        )
        result = await _call("get_symbol", {"symbol_id": "x", "depth": "two"})

        assert not getattr(raw, "isError", False)
        assert result["error"] == "get_symbol: `depth` takes an integer, got a string."
        assert result["remedy"] == "Retry with depth=1."
        assert "symbol_id" in result["expected_arguments"]
        assert "pydantic" not in str(result)

    @pytest.mark.asyncio
    async def test_missing_required_argument_is_named(self, setup_mcp):
        result = await _call("get_context", {"include": ["callers"]})

        assert result["error"] == "get_context: `targets` is required (a list of strings)."
        assert result["remedy"] == 'Retry with targets=["..."].'

    @pytest.mark.asyncio
    async def test_a_list_for_a_string_is_named(self, setup_mcp):
        result = await _call("search_codebase", {"query": ["AuthService", "login"]})

        assert result["error"] == "search_codebase: `query` takes a string, got a list."

    @pytest.mark.asyncio
    async def test_the_rejected_call_is_counted_under_invalid_args(self, setup_mcp, monkeypatch):
        from repowise.core.platform import telemetry

        events: list[tuple[str, dict]] = []
        monkeypatch.setattr(telemetry, "record_event", lambda e, p: events.append((e, p)))

        await _call("get_symbol", {"symbol_id": "x", "depth": "two"})

        calls = [p for e, p in events if e == "mcp_tool_call"]
        assert len(calls) == 1
        assert calls[0]["tool"] == "get_symbol"
        assert calls[0]["error_reason"] == "invalid_args"

    @pytest.mark.asyncio
    async def test_a_rejected_call_beside_a_valid_one_leaves_it_alone(self, setup_mcp):
        import asyncio

        rejected, ok = await asyncio.gather(
            _call("get_symbol", {"symbol_id": "x", "depth": "two"}),
            _call("search_codebase", {"query": "AuthService"}),
        )

        assert rejected["error"].startswith("get_symbol: `depth`")
        assert ok["results"]

    def test_a_constraint_failure_is_not_called_a_type_mismatch(self):
        from repowise.server.mcp_server import _argument_shapes
        from repowise.server.mcp_server._savings import interaction

        error = {
            "loc": ("depth",),
            "type": "greater_than_equal",
            "msg": "Input should be greater than or equal to 1",
            "input": 0,
        }
        _argument_shapes.reject("t", [error], {"properties": {"depth": {"type": "integer"}}})
        try:
            with interaction.begin("t"):
                reply = _argument_shapes.rejected_reply()
        finally:
            _argument_shapes.clear()

        assert reply["error"] == "t: `depth`: Input should be greater than or equal to 1."

    @pytest.mark.asyncio
    async def test_the_rejection_is_forgotten_after_the_call(self, setup_mcp):
        await _call("get_symbol", {"symbol_id": "x", "depth": "two"})
        result = await _call("search_codebase", {"query": "AuthService"})

        assert "error" not in result
        assert result["results"]


class TestMissRemedies:
    # Each remedy names a call that answers, checked by making that call.

    @pytest.mark.asyncio
    async def test_get_symbol_without_an_id_names_the_search_that_finds_one(self, setup_mcp):
        result = await _call("get_symbol", {})
        found = await _call("search_codebase", {"query": "AuthService"})

        assert result["remedy"] == 'search_codebase(query="Name") finds the id.'
        assert found["results"][0]["symbol_id"] == "src/auth/service.py::AuthService"

    @pytest.mark.asyncio
    async def test_unknown_symbol_in_a_file_names_the_files_symbol_list(self, setup_mcp):
        result = await _call("get_symbol", {"symbol_id": "src/auth/service.py::Nope"})
        listed = await _call(
            "get_context", {"targets": ["src/auth/service.py"], "include": ["symbols"]}
        )

        assert result["remedy"] == (
            "List the file's symbols: "
            'get_context(targets=["src/auth/service.py"], include=["symbols"]).'
        )
        assert listed["targets"]["src/auth/service.py"]["docs"]["symbols"]

    @pytest.mark.asyncio
    async def test_unknown_symbol_in_an_unknown_file_names_the_search(self, setup_mcp):
        result = await _call("get_symbol", {"symbol_id": "src/gone.py::Nope"})

        assert "get_context" not in result["remedy"]
        assert 'search_codebase(query="Nope")' in result["remedy"]

    @pytest.mark.asyncio
    async def test_bare_unknown_name_names_the_id_shape_and_the_search(self, setup_mcp):
        result = await _call("get_symbol", {"symbol_id": "Nope"})

        assert result["error"] == "Symbol not found: 'Nope'."
        assert "'path/to/file.py::Name'" in result["remedy"]
        assert 'search_codebase(query="Nope")' in result["remedy"]

    @pytest.mark.asyncio
    async def test_get_why_unknown_path_names_the_path_search(self, setup_mcp):
        result = await _call("get_why", {"query": "src/gone/service.py"})
        found = await _call("search_codebase", {"query": "service.py", "mode": "path"})

        assert result["remedy"] == (
            'Pass a repo-relative path. search_codebase(query="service.py", mode="path") finds it.'
        )
        assert found["results"][0]["path"] == "src/auth/service.py"

    @pytest.mark.asyncio
    async def test_repo_all_on_one_repo_says_to_omit_repo(self, setup_mcp):
        result = await _call("get_answer", {"question": "how does login work", "repo": "all"})

        assert result["error"] == "get_answer reads one repo at a time, not repo='all'."
        assert result["remedy"] == "Omit repo: this server serves one repository."


class TestNumericStringLimit:
    # The transport turns limit="5" into 5 before a tool runs. A host calling a
    # tool in-process through tool_middleware gets no such step, and the tools
    # compared the string with an int, so the call crashed (#7716).

    @pytest.mark.asyncio
    async def test_search_takes_a_numeric_string_as_its_number(self, setup_mcp):
        from repowise.server.mcp_server import search_codebase

        as_int = await search_codebase(query="AuthService", limit=1)
        as_string = await search_codebase(query="AuthService", limit="1")

        assert "error" not in as_string
        assert "ignored_arguments" not in as_string
        assert as_string["results"] == as_int["results"]

    @pytest.mark.asyncio
    async def test_search_names_a_limit_that_spells_no_number(self, setup_mcp):
        from repowise.server.mcp_server import search_codebase
        from repowise.server.mcp_server.tool_search.tool import DEFAULT_LIMIT

        default = await search_codebase(query="AuthService")
        result = await search_codebase(query="AuthService", limit="many")

        assert result["results"] == default["results"]
        assert _entry(result, "limit") == {
            "argument": "limit",
            "values": ["many"],
            "default": DEFAULT_LIMIT,
        }

    @pytest.mark.asyncio
    async def test_search_still_clamps_a_numeric_string(self, setup_mcp):
        from repowise.server.mcp_server import search_codebase
        from repowise.server.mcp_server.tool_search.tool import MAX_LIMIT

        result = await search_codebase(query="AuthService", limit="500")

        assert _entry(result, "limit")["clamped_to"] == MAX_LIMIT

    @pytest.mark.asyncio
    async def test_dead_code_takes_a_numeric_string_as_its_number(self, setup_mcp):
        from repowise.server.mcp_server import get_dead_code

        as_int = await get_dead_code(limit=1)
        as_string = await get_dead_code(limit="1")

        assert "ignored_arguments" not in as_string
        assert as_string["tiers"] == as_int["tiers"]

    @pytest.mark.asyncio
    async def test_dead_code_names_a_limit_that_spells_no_number(self, setup_mcp):
        from repowise.server.mcp_server import get_dead_code
        from repowise.server.mcp_server.tool_dead_code import DEFAULT_LIMIT_PER_TIER

        default = await get_dead_code()
        result = await get_dead_code(limit="many")

        assert result["tiers"] == default["tiers"]
        assert _entry(result, "limit") == {
            "argument": "limit",
            "values": ["many"],
            "default": DEFAULT_LIMIT_PER_TIER,
        }

    @pytest.mark.asyncio
    async def test_health_takes_a_numeric_string_as_its_number(self, setup_mcp):
        from repowise.server.mcp_server import get_health

        as_int = await get_health(only=["high_leverage_files"], limit=1)
        as_string = await get_health(only=["high_leverage_files"], limit="1")

        assert "ignored_arguments" not in as_string
        assert as_string["high_leverage_files"] == as_int["high_leverage_files"]

    @pytest.mark.asyncio
    async def test_health_names_a_limit_that_spells_no_number(self, setup_mcp):
        from repowise.server.mcp_server import get_health

        default = await get_health(only=["high_leverage_files"])
        result = await get_health(only=["high_leverage_files"], limit="many")

        assert result["high_leverage_files"] == default["high_leverage_files"]
        assert result["ignored_arguments"] == {"limit": "many"}
