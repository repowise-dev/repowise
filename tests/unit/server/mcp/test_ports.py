"""``mcp_server.ports`` gives each pure piece a host reuses a public name."""

from __future__ import annotations

import importlib
import json

import pytest

from repowise.server.mcp_server import ports

# (public name, engine module, private name there)
_PORTS = [
    ("LINE_ID_RE", "repowise.server.mcp_server.tool_symbol.ranges", "_LINE_ID_RE"),
    ("RANGE_ID_RE", "repowise.server.mcp_server.tool_symbol.ranges", "_RANGE_ID_RE"),
    ("LINE_WINDOW", "repowise.server.mcp_server.tool_symbol.ranges", "_LINE_WINDOW"),
    ("SYMBOL_CAP", "repowise.server.mcp_server.tool_context.targets", "_SYMBOL_CAP"),
    ("normalize_scope", "repowise.server.mcp_server.tool_answer.synthesis", "_normalize_scope"),
    ("nearest", "repowise.server.mcp_server.tool_answer.scope", "_nearest"),
    ("outermost", "repowise.server.mcp_server.tool_answer.scope", "_outermost"),
    ("NEAREST_DIRS", "repowise.server.mcp_server.tool_answer.scope", "_NEAREST_DIRS"),
    ("by_alternative", "repowise.server.mcp_server.tool_search.structured", "_by_alternative"),
    ("MAX_ALTERNATIVES", "repowise.server.mcp_server._query_shape", "_MAX_ALTERNATIVES"),
    ("ENCLOSING_KINDS", "repowise.server.mcp_server._enclosing", "_ENCLOSING_KINDS"),
    ("Span", "repowise.server.mcp_server._enclosing", "_Span"),
    ("include_facets", "repowise.server.mcp_server._savings.wrapper", "_include_facets"),
    ("partner_rank", "repowise.server.mcp_server.tool_risk.assessment", "_partner_rank"),
    ("commit_leaders", "repowise.server.mcp_server.tool_context.sections", "_commit_leaders"),
    ("Interaction", "repowise.server.mcp_server._savings.interaction", "Interaction"),
    ("event_payload", "repowise.server.mcp_server._savings.event", "event_payload"),
    ("raw_response_tokens", "repowise.server.mcp_server._savings.event", "raw_response_tokens"),
    ("ESTIMATOR", "repowise.server.mcp_server._savings.event", "ESTIMATOR"),
    ("TOKEN_UNIT", "repowise.server.mcp_server._savings.event", "TOKEN_UNIT"),
    (
        "replaced_tokens_for",
        "repowise.server.mcp_server._savings.counterfactual",
        "replaced_tokens_for",
    ),
    ("without_arguments", "repowise.server.mcp_server._no_checkout", "without_arguments"),
]


@pytest.mark.parametrize(("public", "module", "private"), _PORTS)
def test_public_name_is_the_private_object(public, module, private):
    assert getattr(ports, public) is getattr(importlib.import_module(module), private)


def test_all_lists_exactly_the_ports():
    assert set(ports.__all__) == {public for public, _, _ in _PORTS}


def test_partner_rank_leads_with_shipped_code_and_keeps_a_test_target_s_tests():
    rank = ports.partner_rank
    assert rank("production", "production") == 0
    assert rank("tooling", "production") == 1
    assert rank("test", "production") == 2
    assert rank("test", "test") == 0
    assert rank("generated", "test") == 1


def test_commit_leaders_reads_stored_text_and_parsed_rows_alike():
    rows = [
        {"name": "Ann", "commit_count": 9, "recent_commit_count": 2},
        {"name": "Ben", "commit_count": 4, "recent_commit_count": 2},
    ]
    text = ports.commit_leaders(json.dumps(rows), "Ben")
    assert text == {"all_time": "Ann 9 of 13", "last_90d": "Ben 2 of 4"}
    assert ports.commit_leaders(rows, "Ben") == text
    assert ports.commit_leaders(json.dumps({"name": "Ann"}), None) == {}
