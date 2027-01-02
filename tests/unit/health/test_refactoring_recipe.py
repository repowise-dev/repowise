"""A stored plan read as a recipe: preconditions, ordered steps, postconditions.

The prompt wording is pinned by ``tests/unit/agent_prompts/test_golden.py``;
these pin the structure an agent or the CLI's JSON reads.
"""

from __future__ import annotations

import json
import pathlib
from typing import get_args

import pytest

from repowise.core.analysis.health.perf.actionability import FixStrategy
from repowise.core.analysis.health.refactoring.recipe import (
    PRECONDITION_KINDS,
    RECIPE_ACTIONS,
    RENAME_NOTE,
    build_recipe,
)
from repowise.core.analysis.health.refactoring.render import csharp_async_note

_CASES = json.loads(
    (
        pathlib.Path(__file__).resolve().parents[2] / "fixtures/agent_prompts/refactoring.json"
    ).read_text(encoding="utf-8")
)
_PLANS = {case["name"]: case["detail"] for case in _CASES["plans"]}


def _kinds(recipe: dict) -> list[str]:
    return [p["kind"] for p in recipe["preconditions"]]


def test_extract_method_carries_the_texts_to_copy() -> None:
    recipe = build_recipe(_PLANS["extract_method_typed"])
    (step,) = recipe["steps"]
    assert step["action"] == "extract"
    assert step["span"] == {"start": 61, "end": 78}
    assert step["new_symbol"]["signature_text"].startswith("async def _extracted_helper(self")
    assert step["call_site"]["new_text"] == "config = await self._extracted_helper(path, strict)"
    # A placeholder in the texts is named, so the agent fills it.
    assert any("<type>" in note for note in step["new_symbol"]["notes"])
    assert recipe["does_not"][1]["constraint"].startswith("touch anything outside lines 61-78")
    assert recipe["does_not"][0] == {
        "constraint": "change behaviour",
        "reason": "what the code returns, raises or writes stays the same",
    }


def test_preconditions_list_tests_risks_and_each_governing_decision_once() -> None:
    pre = build_recipe(_PLANS["extract_method_typed"])["preconditions"]
    assert [p["kind"] for p in pre] == ["tests", "decision", "active_edit", "decision"]
    assert [p.get("ref") for p in pre if p["kind"] == "decision"] == ["dec_1", "dec_2"]
    assert {p["kind"] for p in pre} <= set(PRECONDITION_KINDS)


def test_an_untested_plan_asks_for_a_characterization_test_first() -> None:
    recipe = build_recipe(_PLANS["performance_fix_steps"])
    assert recipe["preconditions"][0]["kind"] == "characterization"
    verify = recipe["postconditions"][0]
    assert verify["kind"] == "verify" and verify["tests"] == []


def test_a_site_listed_twice_is_one_step_and_keeps_its_own_verify() -> None:
    steps = build_recipe(_PLANS["performance_fix_steps"])["steps"]
    assert [s["n"] for s in steps] == [1, 2]
    assert steps[1]["verify"]["commands"] == ["pytest tests/test_rows.py"]
    assert all(s["applicability"] == "judgment" for s in steps)


def test_a_site_listed_twice_with_differing_checks_keeps_both_checks() -> None:
    site = {"order": 1, "action": "Batch it", "symbol": "f", "file_path": "a.py", "line": 3}
    check = {"commands": ["pytest t1.py"], "tests": ["t1.py"], "coverage": "inferred"}
    other = {"commands": ["pytest t2.py"], "tests": ["t2.py"], "coverage": "inferred"}
    plan = {"steps": [{**site, "verify": check}, {**site, "verify": other}]}
    (step,) = build_recipe({"refactoring_type": "performance_fix", "plan": plan})["steps"]
    assert step["verify"]["commands"] == ["pytest t1.py", "pytest t2.py"]
    assert step["verify"]["tests"] == ["t1.py", "t2.py"]


def test_a_label_target_is_not_reported_as_a_symbol() -> None:
    recipe = build_recipe(_PLANS["split_file_older_row"])
    assert recipe["target"] == {"file": "pkg/big.py", "symbol": None, "span": None}
    assert [s["action"] for s in recipe["steps"]] == ["move", "move", "keep", "reexport"]
    # An older row with no validation still ends on a check.
    assert recipe["postconditions"][0]["kind"] == "verify"


def test_steps_without_a_line_are_never_merged() -> None:
    unplaced = {"order": 1, "action": "Add a bulk form", "symbol": "f", "file_path": "a.py"}
    plan = {"steps": [{**unplaced, "line": None}, {**unplaced, "order": 2, "line": None}]}
    steps = build_recipe({"refactoring_type": "performance_fix", "plan": plan})["steps"]
    assert [s["n"] for s in steps] == [1, 2]


def test_break_cycle_is_advisory_and_unaudited_types_say_so() -> None:
    cycle = build_recipe(_PLANS["break_cycle_advisory"])
    assert cycle["advisory"] is True
    assert build_recipe(_PLANS["extract_method_typed"])["advisory"] is False
    move = build_recipe(_PLANS["move_method_unaudited"])
    assert "kind_unaudited" in _kinds(move)
    assert "kind_unaudited" in _kinds(build_recipe({"refactoring_type": "extract_helper"}))
    assert "kind_unaudited" not in _kinds(cycle)


def test_never_checked_annotations_say_so_and_checked_empty_does_not() -> None:
    assert "unchecked" in _kinds(build_recipe(_PLANS["split_file_older_row"]))
    # Checked, nothing found: both keys present and empty.
    assert "unchecked" not in _kinds(build_recipe(_PLANS["performance_fix_steps"]))


def test_tests_counted_but_not_listed_still_run_before_the_edit() -> None:
    recipe = build_recipe(_PLANS["move_method_unaudited"])
    assert _kinds(recipe)[0] == "tests"
    assert recipe["postconditions"][0]["text"].startswith("The 4 guarding tests")


def test_every_plan_type_yields_steps_in_the_shared_vocabulary() -> None:
    plans = {
        "extract_helper": {
            "occurrences": [
                {"file": "a.py", "line_start": 1, "line_end": 9},
                {"file": "b.py", "line_start": 3, "line_end": 11},
            ],
            "suggested_site": {"directory": "pkg"},
        },
        "extract_class": {"groups": [{"name": None, "methods": ["get"], "fields": ["x"]}]},
        "move_method": {"method": "m", "from_class": "A", "to_class": "B", "to_file": "b.py"},
        "break_cycle": {"cycle": ["a.py", "b.py"], "cut_edges": [{"from": "a.py", "to": "b.py"}]},
        "unknown_type": {},
    }
    for kind, plan in plans.items():
        recipe = build_recipe({"refactoring_type": kind, "file_path": "a.py", "plan": plan})
        assert recipe["steps"], kind
        assert {s["action"] for s in recipe["steps"]} <= set(RECIPE_ACTIONS), kind
    helper = build_recipe(
        {"refactoring_type": "extract_helper", "file_path": "a.py", "plan": plans["extract_helper"]}
    )
    assert [s["action"] for s in helper["steps"]] == [
        "add_helper",
        "replace_with_call",
        "replace_with_call",
    ]


def test_an_extract_method_plan_says_once_that_its_names_are_placeholders() -> None:
    (step,) = build_recipe(_PLANS["extract_method_typed"])["steps"]
    assert step["text"].endswith(RENAME_NOTE)
    staged = build_recipe(_PLANS["extract_method_staged_anchored"])["steps"]
    texts = " ".join(s["text"] for s in staged)
    assert texts.count("placeholder") == 1
    assert "Each stage's helper name is a placeholder" in texts



def test_a_plan_stored_with_a_real_name_is_not_called_a_placeholder() -> None:
    detail = json.loads(json.dumps(_PLANS["extract_method_typed"]))
    detail["plan"]["suggested_name"] = "_read_config"
    (step,) = build_recipe(detail)["steps"]
    assert "placeholder: rename" not in step["text"]


def test_a_pascal_case_placeholder_still_gets_the_rename_note() -> None:
    detail = json.loads(json.dumps(_PLANS["extract_method_typed"]))
    detail["plan"]["suggested_name"] = "ExtractedHelper2"
    (step,) = build_recipe(detail)["steps"]
    assert step["text"].endswith(RENAME_NOTE)


_ASYNC_NOTE = "The lines await, so declare the helper async and await its call."


def _untexted_async(notes: list[str] | None) -> dict:
    """``extract_method_typed`` as a language without a header renders it: an
    awaiting span with no ``signature_text``."""
    detail = json.loads(json.dumps(_PLANS["extract_method_typed"]))
    plan = detail["plan"]
    plan["needs_async"] = True
    symbol = {"kind": None, "async": True, "signature_text": None}
    plan["new_symbol"] = symbol if notes is None else {**symbol, "notes": notes}
    return detail


def test_an_awaiting_helper_without_a_header_is_told_to_be_async_once() -> None:
    (stored,) = build_recipe(_untexted_async(None))["steps"]
    assert stored["new_symbol"]["notes"].count(_ASYNC_NOTE) == 1
    csharp = csharp_async_note(returns_value=True, context_free=False)
    assert "`async Task<T>`" in csharp
    assert "`async Task`," in csharp_async_note(returns_value=False, context_free=False)
    (planned,) = build_recipe(_untexted_async([csharp]))["steps"]
    assert [n for n in planned["new_symbol"]["notes"] if "await" in n] == [csharp]


@pytest.mark.parametrize("strategy", get_args(FixStrategy))
def test_a_performance_plan_states_the_gain_of_its_own_strategy(strategy: str) -> None:
    detail = {
        "refactoring_type": "performance_fix",
        "file_path": "a.py",
        "target_symbol": "a.py::load",
        "plan": {"strategy": strategy, "steps": []},
        "blast_radius": {"call_sites": 2},
    }
    (gain,) = [p["text"] for p in build_recipe(detail)["postconditions"] if p["kind"] == "metric"]
    per_item = {"batch_or_prefetch_io", "eager_load_relationship"}
    assert ("once per item" in gain) is (strategy in per_item)
    assert "{" not in gain


def test_an_unknown_strategy_promises_no_gain() -> None:
    detail = {"refactoring_type": "performance_fix", "plan": {}, "blast_radius": {"call_sites": 2}}
    assert [p["kind"] for p in build_recipe(detail)["postconditions"]] == ["verify"]


@pytest.mark.parametrize(
    ("source", "target", "link", "local"),
    [
        ("app/a/Session.java", "app/a/Listener.java", "use", False),
        ("app/a/Session.java", "app/b/Listener.java", "import", False),
        ("app/a/Session.cs", "app/b/Listener.cs", "use", False),
        ("app/a/session.py", "app/a/listener.py", "import", True),
    ],
)
def test_a_cycle_plan_names_an_import_only_where_one_exists(
    source: str, target: str, link: str, local: bool
) -> None:
    edge, back = {"from": source, "to": target}, {"from": target, "to": source}
    plan = {"cycle": [source, target], "cut_edges": [edge], "equal_cuts": [back]}
    recipe = build_recipe({"refactoring_type": "break_cycle", "file_path": source, "plan": plan})
    (step,) = recipe["steps"]
    assert step["text"].startswith(f"Remove the {link} of `{target}`")
    assert f"Cutting the {link} of `{source}`" in step["text"]
    assert ("function-local import" in step["text"]) is local
    assert recipe["summary"].endswith("1 import." if link == "import" else "1 link.")


@pytest.mark.parametrize(
    "overload",
    ["get#1", "get#2(String,int)", "get#1(Func`1)`1", "get#1@const", "get#2(a:(Int)->Bool)~2"],
)
def test_no_overload_id_is_left_in_a_step(overload: str) -> None:
    step = {"action": f"Batch the {overload} call (a fixed set)", "file_path": "A.java", "line": 7}
    plan = {"refactoring_type": "performance_fix", "plan": {"steps": [step]}}
    assert build_recipe(plan)["steps"][0]["text"] == "Batch the get call (a fixed set)."


def test_an_overload_number_is_left_out_of_the_text_but_keeps_two_steps_apart() -> None:
    steps = [
        {"action": f"Batch {name}", "symbol": host, "file_path": "A.java", "line": 7}
        for name, host in (
            ("get#1", "A::save#3"),
            ("get#2(String,int)", "A::save#3"),
            ("get#1", "A::save#2"),
        )
    ]
    detail = {
        "refactoring_type": "performance_fix",
        "file_path": "A.java",
        "target_symbol": "A.java::A::get#2(String,int)",
        "plan": {"strategy": "batch_or_prefetch_io", "steps": steps},
    }
    recipe = build_recipe(detail)
    assert [s["text"] for s in recipe["steps"]] == ["Batch get in `save`."] * 3
    assert recipe["summary"].endswith("in `get`.")
    # The id a tool looks the symbol up by is unchanged.
    assert recipe["target"]["symbol"] == "A.java::A::get#2(String,int)"
