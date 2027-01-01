"""No batch advice for a call no batch can hold.

A loop over providers or listeners asks another object on each pass, and a call
the loop ends with runs once: collecting the keys for one call fixes neither.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core.analysis.health.complexity import walk_file
from repowise.core.analysis.health.perf import collect_crossfn_io_in_loop
from repowise.core.analysis.health.perf.opportunities import build_performance_opportunities
from repowise.core.analysis.health.refactoring.performance_fix import performance_fix_suggestions
from tests.unit.health.test_perf_crossfn import _build
from tests.unit.health.test_perf_opportunities import _finding

_STORE = """package m;
import java.sql.*;
public class UserProvider {
    Connection con;
    void deleteUser(String id) {
        PreparedStatement p = con.prepareStatement("DELETE FROM u WHERE id = ?");
        p.executeUpdate();
    }
    String label(String id) { return id; }
}
"""


def _java_reason(tmp_path: Path, body: str) -> str | None:
    caller = (
        "package m;\nimport java.util.*;\npublic class Users {\n"
        "    UserProvider store;\n"
        "    void record(String id) { store.deleteUser(id); }\n"
        "    void run(List<UserProvider> all, List<String> ids, String id) {\n"
        f"        {body}\n    }}\n}}\n"
    )
    walked, graph = _build(tmp_path, {"m/UserProvider.java": _STORE, "m/Users.java": caller})
    hits = [h for hs in collect_crossfn_io_in_loop(walked, graph).values() for h in hs]
    assert len(hits) == 1
    return hits[0].loop_facts().get("loop_not_batchable")


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        ("for (UserProvider p : all) { p.deleteUser(id); }", "other_receiver"),
        # The element is only handed over: one call could take them all.
        ("for (UserProvider p : all) { record(p.label(id)); }", None),
        # A key loop around the providers leaves a batch per provider.
        ("for (String i : ids) { for (UserProvider p : all) { p.deleteUser(i); } }", None),
        ("for (String i : ids) { store.deleteUser(i); }", None),
    ],
)
def test_a_call_on_each_provider_is_not_batchable(
    tmp_path: Path, body: str, reason: str | None
) -> None:
    assert _java_reason(tmp_path, body) == reason


@pytest.mark.parametrize(
    ("header", "call", "expected"),
    [
        ("foreach (var provider in providers)", "provider", True),
        ("foreach (IPickupPointProvider p in all)", "p", True),
        # A row, whatever it is asked.
        ("foreach (var order in orders)", "order", False),
        ("foreach (Order provider in orders)", "provider", False),
    ],
)
def test_the_declared_type_or_the_name_says_what_the_element_is(
    header: str, call: str, expected: bool
) -> None:
    src = (
        "class A { async Task F() {\n"
        f"    {header} {{ var r = await {call}.GetPointsAsync(cart); }}\n"
        "} }\n"
    )
    facts = walk_file("A.cs", "csharp", src.encode()).perf_fn_facts
    calls = {c for fact in facts for c in fact.other_receiver_calls}
    assert calls == ({("GetPointsAsync", 2)} if expected else set())


def _csharp(body: str) -> dict[int, str | None]:
    src = (
        "using Microsoft.Data.SqlClient;\n"
        "class A { int F(SqlCommand cmd, List<int> ids) {\n"
        f"    foreach (var id in ids) {{\n{body}\n    }}\n    return 0;\n}} }}\n"
    )
    hits = walk_file("A.cs", "csharp", src.encode()).perf_hits
    return {h.line: h.loop.not_batchable if h.loop else None for h in hits if h.kind == "io_in_loop"}


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        ("if (id > 3) { cmd.ExecuteNonQuery(); break; }", "first_match"),
        ("if (id > 3) return cmd.ExecuteNonQuery();", "first_match"),
        ("cmd.ExecuteNonQuery();", None),
        ("switch (id) { case 1: cmd.ExecuteNonQuery(); break; }", None),
        ("cmd.ExecuteNonQuery(); if (id > 3) continue; return 1;", None),
        ("cmd.ExecuteNonQuery(); return 1;", "first_match"),
        ("if (id > 3) { cmd.ExecuteNonQuery(); continue; } return 1;", None),
    ],
)
def test_a_csharp_call_the_loop_ends_with_is_reported_but_not_batchable(
    body: str, reason: str | None
) -> None:
    assert _csharp(body) == {4: reason}


def test_a_java_fallback_that_returns_the_call_is_not_batchable(tmp_path: Path) -> None:
    body = (
        "for (String i : ids) { try { return lookup(i); } "
        "catch (RuntimeException e) { continue; } }"
    )
    src = (
        "package m;\nimport java.util.*;\npublic class Q {\n"
        "    int f(List<String> ids) {\n"
        f"        {body}\n        return 0;\n    }}\n}}\n"
    )
    (fact,) = walk_file("Q.java", "java", src.encode()).perf_fn_facts
    assert dict(fact.loop_call_facts)[5].not_batchable == "first_match"


@pytest.mark.parametrize(
    "body", ["if (id > 3) return Lookup(id); Record(id);", "Record(id); return Lookup(id);"]
)
def test_a_line_with_a_call_the_loop_ends_with_is_not_batchable(body: str) -> None:
    src = f"class A {{ int F(List<int> ids) {{\n foreach (var id in ids) {{ {body} }}\n return 0; }} }}"
    (fact,) = walk_file("A.cs", "csharp", src.encode()).perf_fn_facts
    assert dict(fact.loop_call_facts)[2].not_batchable == "first_match"


def test_a_plan_leaves_out_the_site_no_batch_can_hold() -> None:
    sink = "core/db.py::delete"
    rows = [
        _finding("a.py", 10, call_path=("a.py::run", sink), loop_not_batchable="other_receiver"),
        _finding("b.py", 20, call_path=("b.py::run", sink)),
    ]
    (plan,) = performance_fix_suggestions(build_performance_opportunities(rows))
    assert [loc["file_path"] for loc in plan.plan["affected_locations"]] == ["b.py"]
    assert plan.plan["affected_locations_total"] == 1
    assert "a.py" not in {step["file_path"] for step in plan.plan["steps"]}
    assert [path[0] for path in plan.plan["paths"]] == ["b.py::run"]
    assert plan.plan["paths_total"] == 1
    assert plan.blast_radius == {"files": ["b.py"], "file_count": 1, "call_sites": 1}


def test_a_site_that_can_be_batched_is_within_the_evidence_cap() -> None:
    sink = "core/db.py::delete"
    rows = [
        _finding("a.py", 10, call_path=("a.py::run", sink), loop_not_batchable="other_receiver"),
        _finding("b.py", 20, call_path=("b.py::run", sink)),
    ]
    (plan,) = performance_fix_suggestions(build_performance_opportunities(rows, evidence_limit=1))
    assert [loc["file_path"] for loc in plan.plan["affected_locations"]] == ["b.py"]
