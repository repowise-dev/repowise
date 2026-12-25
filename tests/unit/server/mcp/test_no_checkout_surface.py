"""The instructions and ``tools/list`` a server with no checkout can send.

A host that answers from a stored index cannot keep the promises the default
words make (``lines`` read from live files, a verified edit set, uncommitted
work). ``no_checkout=True`` rewords those parts; the default output stays
byte for byte what it was, and the reworded output is never larger.
"""

from __future__ import annotations

import json
import re

import pytest

from repowise.core.registry.instructions import (
    CHECK_CLAUSES,
    NO_CHECKOUT_CHECK_CLAUSES,
    NO_CHECKOUT_TOOL_LINES,
    NO_INDEX_LINE,
    TOOL_LINES,
    server_instructions,
)
from repowise.server.mcp_server import tool_definitions
from repowise.server.mcp_server._no_checkout import (
    NO_CHECKOUT_DESCRIPTIONS,
    NO_CHECKOUT_DROPPED,
    NO_CHECKOUT_WORDING,
    phrase_pattern,
    without_arguments,
)

_ALL = sorted({*TOOL_LINES, *CHECK_CLAUSES, "get_overview", "get_health", "get_dead_code"})
#: Words a server with no checkout cannot stand behind.
_CHECKOUT_PROMISES = (
    "live files",
    "uncommitted",
    "verified, line-numbered",
    "line-verified",
    "live range",
    "the whole edit set",
    "tree is clean",
    "repowise update",
    "repowise init",
)


def _size(value: object) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode())


@pytest.mark.parametrize("served", [None, _ALL, ["get_answer"], ["search_codebase", "get_why"]])
@pytest.mark.parametrize("workspace", [False, True])
def test_default_instructions_are_unchanged_and_the_variant_is_no_larger(served, workspace):
    default = server_instructions(served, workspace=workspace, repo_line="why line")
    assert default == server_instructions(
        served, workspace=workspace, repo_line="why line", no_checkout=False
    )
    for line in (*NO_CHECKOUT_TOOL_LINES.values(), *NO_CHECKOUT_CHECK_CLAUSES.values()):
        assert line not in default
    variant = server_instructions(
        served, workspace=workspace, repo_line="why line", no_checkout=True
    )
    assert len(variant.encode()) <= len(default.encode())


def test_no_checkout_instructions_reword_the_checkout_lines():
    text = server_instructions(None, no_checkout=True, extra=["host line"])

    assert NO_CHECKOUT_TOOL_LINES["search_codebase"] in text
    assert NO_CHECKOUT_TOOL_LINES["get_context"] in text
    assert NO_CHECKOUT_CHECK_CLAUSES["get_change_risk"] in text
    assert NO_INDEX_LINE not in text
    assert not [w for w in _CHECKOUT_PROMISES if w in text]
    # Engine lines in their usual place, host lines last.
    assert text.index("search_codebase") < text.index("get_change_risk") < text.index("host line")
    assert text.endswith("host line")
    # A tool the server does not serve is still never named.
    assert "get_change_risk" not in server_instructions(["get_answer"], no_checkout=True)


def test_every_no_checkout_phrase_still_matches_the_default_definitions():
    """A docstring edit that drops a phrase must update the wording table too."""
    defaults = {d["name"]: d for d in tool_definitions(NO_CHECKOUT_WORDING, workspace=False)}
    assert set(defaults) == set(NO_CHECKOUT_WORDING)
    for name, swaps in NO_CHECKOUT_WORDING.items():
        props = defaults[name]["inputSchema"].get("properties", {})
        for where, old, _new in swaps:
            assert phrase_pattern(old).search(props[where]["description"]), (name, where, old)


def test_a_phrase_matches_whatever_the_docstring_indentation():
    """Python 3.13 strips docstring indentation; a phrase must still match."""
    pattern = phrase_pattern("Omit for uncommitted work, or ``HEAD`` when the tree is clean.")
    for indent in ("", "    ", "            "):
        text = f"Omit for uncommitted work, or\n{indent}``HEAD`` when the tree is clean."
        assert pattern.fullmatch(text), indent


_ENGINE_TOOLS = sorted(NO_CHECKOUT_DESCRIPTIONS)
#: Compact JSON bytes of the no-checkout tools/list for the lean-worded tools.
#: A host resends it every turn under its own byte budget, so it never grows.
NO_CHECKOUT_LIST_CEILING = 10_760


def test_the_no_checkout_list_stays_under_its_byte_ceiling():
    listed = tool_definitions(_ENGINE_TOOLS, workspace=False, no_checkout=True)
    assert [d["name"] for d in listed] == _ENGINE_TOOLS
    assert _size(listed) <= NO_CHECKOUT_LIST_CEILING, _size(listed)


@pytest.mark.parametrize(
    ("tool", "argument"), [("get_answer", "identifiers"), ("search_codebase", "scope")]
)
def test_an_argument_waits_for_the_hosted_port(tool, argument):
    (full,) = tool_definitions([tool], workspace=False)
    (lean,) = tool_definitions([tool], workspace=False, no_checkout=True)
    assert argument in full["inputSchema"]["properties"]
    assert argument not in lean["inputSchema"]["properties"]


def _named(description: str, arg: str) -> bool:
    """*arg* named before the colon of an ``Args:`` line, alone or under a ``prefix_*``."""
    _head, _heading, args = description.partition("\nArgs:\n")
    words = {w for line in args.split("\n") for w in re.findall(r"[\w*]+", line.split(": ")[0])}
    return arg in words or any(w.endswith("_*") and arg.startswith(w[:-1]) for w in words)


@pytest.mark.parametrize("workspace", [False, True])
def test_every_argument_keeps_its_meaning_in_the_lean_wording(workspace):
    """A new argument cannot go undocumented: its property or the description names it."""
    default = {d["name"]: d for d in tool_definitions(_ENGINE_TOOLS, workspace=workspace)}
    for lean in tool_definitions(_ENGINE_TOOLS, workspace=workspace, no_checkout=True):
        assert lean["inputSchema"] == {
            **default[lean["name"]]["inputSchema"],
            "properties": lean["inputSchema"]["properties"],
        }
        props = lean["inputSchema"]["properties"]
        dropped = set(NO_CHECKOUT_DROPPED.get(lean["name"], ()))
        assert props.keys() == default[lean["name"]]["inputSchema"]["properties"].keys() - dropped
        for arg, spec in props.items():
            assert spec.get("description") or _named(lean["description"], arg), (lean["name"], arg)


def test_rename_to_is_listed_only_with_a_checkout():
    (full,) = tool_definitions(["get_context"], workspace=False)
    (lean,) = tool_definitions(["get_context"], workspace=False, no_checkout=True)
    assert "rename_to" in full["inputSchema"]["properties"]
    assert "rename_to" not in lean["inputSchema"]["properties"]
    assert "rename_to" not in json.dumps(lean)


def test_without_arguments_drops_the_property_and_its_args_line():
    (health,) = tool_definitions(["get_health"], workspace=False, no_checkout=True)
    gone = ["repo", "cursor", "fix_id", "plan_id", "finding_id", "opportunity_id"]
    gone += [p for p in health["inputSchema"]["properties"] if p.startswith("refactoring_")]
    text = without_arguments(health, gone)["description"]

    assert not set(gone) & set(health["inputSchema"]["properties"])
    assert "repo:" not in text and "fix_id" not in text and "refactoring_*" not in text
    assert "\nperformance_*: queue filters." in text
    assert "\nlimit: rows per ranked list" in text and "cursor" not in text

    for gone, kept in (
        ("include_paths", "exclude_patterns"),
        ("exclude_patterns", "include_paths"),
    ):
        (change,) = tool_definitions(["get_change_risk"], workspace=False, no_checkout=True)
        text = without_arguments(change, [gone])["description"]
        assert f"\n{gone}:" not in text
        (line,) = [ln for ln in text.split("\n") if ln.startswith(f"{kept}:")]
        assert line.endswith(
            "to keep (a list or one comma-separated string)."
            if kept == "include_paths"
            else "to omit."
        )

    mixed = {
        "name": "t",
        "description": "Lead.\nArgs:\na, b/c: three.\nNote: kept prose.",
        "inputSchema": {"properties": {"a": {}, "b": {}, "c": {}}},
    }
    assert without_arguments(mixed, ["c"])["description"] == (
        "Lead.\nArgs:\na, b: three.\nNote: kept prose."
    )

    (overview,) = tool_definitions(["get_overview"], workspace=False, no_checkout=True)
    text = without_arguments(overview, ["repo", "include"])["description"]
    assert text == NO_CHECKOUT_DESCRIPTIONS["get_overview"].partition("\nArgs:\n")[0]
    assert overview["inputSchema"]["properties"] == {}

    (answer,) = tool_definitions(["get_answer"], workspace=False, no_checkout=True)
    before = answer["description"]
    without_arguments(answer, ["question"])
    assert answer["description"] == before
    assert "question" not in answer["inputSchema"].get("required", [])


@pytest.mark.parametrize("workspace", [False, True])
def test_no_checkout_definitions_change_only_the_checkout_words(workspace):
    from repowise.core.registry import mcp_tool_registry
    from repowise.server.mcp_server import _register_tools

    _register_tools()
    names = sorted({entry.name for entry in mcp_tool_registry.entries()})
    default = tool_definitions(names, workspace=workspace)
    assert json.dumps(default) == json.dumps(
        tool_definitions(names, workspace=workspace, no_checkout=False)
    )
    variant = tool_definitions(names, workspace=workspace, no_checkout=True)

    assert [d["name"] for d in variant] == [d["name"] for d in default]
    for before, after in zip(default, variant, strict=True):
        if before["name"] not in {*NO_CHECKOUT_WORDING, *NO_CHECKOUT_DESCRIPTIONS}:
            assert json.dumps(after) == json.dumps(before)
            continue
        assert after != before
        assert {k: v for k, v in after.items() if k not in ("description", "inputSchema")} == {
            k: v for k, v in before.items() if k not in ("description", "inputSchema")
        }
        assert _size(after) <= _size(before)
        promised = json.dumps(after)
        assert not [w for w in _CHECKOUT_PROMISES if w in promised], before["name"]
    assert _size(variant) < _size(default)
    # The variant rewords a fresh dump: a default call after it is unchanged.
    assert json.dumps(tool_definitions(names, workspace=workspace)) == json.dumps(default)


@pytest.mark.parametrize("name", _ALL)
def test_no_reworded_line_is_longer_than_the_one_it_replaces(name):
    """No served set grows, even one tool with no no-index line to drop."""
    for new, old in (
        (NO_CHECKOUT_TOOL_LINES, TOOL_LINES),
        (NO_CHECKOUT_CHECK_CLAUSES, CHECK_CLAUSES),
    ):
        if name in new:
            assert len(new[name].encode()) <= len(old[name].encode())
    default = server_instructions([name], indexed=True)
    assert len(server_instructions([name], indexed=True, no_checkout=True).encode()) <= len(
        default.encode()
    )
