"""Next-action rules over synthetic facts: when each fires, when it stays quiet,
and what the engine does with the result. No store; the loader has its own
tests.
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timedelta

from repowise.core.analysis.actions import ActionStateRecord, RepoFacts, compose_actions
from repowise.core.analysis.actions.context import build_context
from repowise.core.analysis.actions.engine import (
    KEEP_PER_HORIZON,
    do_next_places,
    rank_actions,
    rule_actions,
)
from repowise.core.analysis.actions.facts import (
    CoverageState,
    DeadFacts,
    DecisionFacts,
    DriftFacts,
    FileFacts,
    LeadFinding,
    RecentFinding,
    RuntimeState,
    SecretFacts,
)
from repowise.core.analysis.actions.model import SEVERITY_VALUE, TIER_RANK, Action
from repowise.core.analysis.actions.rules import code, hygiene, signal

ANCHOR = datetime(2026, 9, 28, 12, 0)
NOW = ANCHOR + timedelta(days=1)


def _file(path: str, **kw) -> FileFacts:
    base = dict(
        path=path,
        is_test=False,
        score=5.0,
        max_ccn=10,
        nloc=200,
        line_coverage_pct=None,
        commits_90d=10,
        last_commit_at=ANCHOR - timedelta(days=30),
        bug_magnet=True,
        fix_commits_90d=5,
        bus_factor=1,
        owner_key=None,
        owner_name=None,
        owner_pct=None,
        dependents=None,
        tests_reaching=0,
    )
    base.update(kw)
    return FileFacts(**base)


def _facts(files: list[FileFacts] = (), **kw) -> RepoFacts:
    kw.setdefault("fix_commits_90d", sum(f.fix_commits_90d for f in files))
    return RepoFacts(anchor=kw.pop("anchor", ANCHOR), files={f.path: f for f in files}, **kw)


def _run(rule, facts: RepoFacts, **ctx_overrides):
    ctx = build_context(facts)
    if ctx_overrides:
        ctx = replace(ctx, **ctx_overrides)
    return rule(facts, ctx)


def _text(a: Action) -> str:
    return " ".join([a.title, a.impact, a.done_when, *(w.value for w in a.why)]).lower()


# ---------------------------------------------------------------------------
# fragile_file
# ---------------------------------------------------------------------------


def test_fragile_without_coverage_states_graph_absence_and_basis_unknown() -> None:
    out = _run(code.fragile_file, _facts([_file("src/a.py")]))
    (a,) = out.actions
    assert a.title == (
        "No test reaches `src/a.py` in the code graph: "
        "confirm it is tested before its next change"
    )
    cov = next(w for w in a.why if w.label == "line coverage")
    assert cov.basis == "unknown"
    assert a.confidence == "medium"
    # Unknown is not zero: nothing may call it untested.
    assert "untested" not in _text(a)


def test_fragile_impact_names_the_fix_window_and_what_counts() -> None:
    (a,) = _run(code.fragile_file, _facts([_file("src/a.py")])).actions
    # 90-day code fixes, not commit prefixes or get_risk's 6-month fix_count.
    assert a.impact.startswith(
        "Changed 10 times in 90 days; 5 of those were bug fixes that changed its code."
    )
    assert next(w for w in a.why if w.label == "bug-fix commits in 90 days").value == "5"


def test_fragile_below_80_says_raise_coverage() -> None:
    (a,) = _run(code.fragile_file, _facts([_file("src/a.py", line_coverage_pct=62.0)])).actions
    assert a.title == "Raise test coverage on `src/a.py` from 62%"
    assert next(w for w in a.why if w.label == "line coverage").basis == "measured"


def test_fragile_covered_with_lead_says_simplify() -> None:
    lead = LeadFinding("complex_method", "high", "build", 12, "CCN 45", worth=True)
    f = _file("src/a.py", line_coverage_pct=91.0, lead=lead)
    (a,) = _run(code.fragile_file, _facts([f])).actions
    assert a.title.startswith("Simplify `build` in `src/a.py`")
    assert a.target_symbol == "build"
    assert a.marker == "complex_method"


def test_fragile_lead_not_worth_breaking_up_says_review_and_names_no_finding() -> None:
    """Ours: call_language_strategies.py at 93% led by coverage_gradient, and
    health/engine.py led by `__init__` at CCN 10, both read "Simplify"."""
    for lead in (
        LeadFinding("coverage_gradient", "low", None, None, "7% of lines uncovered"),
        LeadFinding("complex_method", "medium", "__init__", 40, "CCN 10"),
    ):
        f = _file("src/a.py", line_coverage_pct=93.0, lead=lead)
        (a,) = _run(code.fragile_file, _facts([f])).actions
        assert a.title == "Review why fixes keep landing in `src/a.py`: it is tested"
        assert a.done_when == "Bug-fix commits slow down."
        assert (a.target_symbol, a.marker, a.details) == (None, None, ())
        assert a.confidence == "high"
    reached = _file("src/a.py", lead=lead, tests_reaching=3)
    (a,) = _run(code.fragile_file, _facts([reached])).actions
    assert a.title == "Review why fixes keep landing in `src/a.py`: tests reach it"
    assert a.confidence == "medium"


def test_leads_carry_the_shared_break_up_verdict() -> None:
    from repowise.core.analysis.actions.build import with_leads

    def row(path: str, marker: str, fn: str | None, details: dict) -> dict:
        return {"file_path": path, "biomarker_type": marker, "severity": "high",
                "function_name": fn, "line_start": 1, "line_end": 90, "reason": "",
                "health_impact": 1.0, "details_json": json.dumps(details)}

    files = {p: _file(p) for p in ("src/big.py", "src/small.py", "src/cov.py")}
    out = with_leads(files, [
        row("src/big.py", "complex_method", "run", {"ccn": 44, "nloc": 90, "max_nesting": 3}),
        row("src/small.py", "complex_method", "__init__", {"ccn": 10, "nloc": 30}),
        row("src/cov.py", "coverage_gradient", None, {}),
    ])
    assert {p: (f.lead.biomarker, f.lead.worth) for p, f in out.items()} == {
        "src/big.py": ("complex_method", True),
        "src/small.py": ("complex_method", False),
        "src/cov.py": ("coverage_gradient", False),
    }


def test_a_finding_that_costs_no_points_still_leads_to_a_review() -> None:
    from repowise.core.analysis.actions.build import with_leads

    def row(marker: str, impact: float) -> dict:
        return {"file_path": "src/a.py", "biomarker_type": marker, "severity": "medium",
                "function_name": "run", "line_start": 1, "line_end": 9, "reason": "",
                "health_impact": impact, "details_json": "{}"}

    files = {"src/a.py": _file("src/a.py", tests_reaching=3)}
    out = with_leads(files, [row("io_in_loop", 0.0), row("change_entropy", 0.5)])
    (a,) = _run(code.fragile_file, _facts(list(out.values()))).actions
    assert a.title == "Review why fixes keep landing in `src/a.py`: tests reach it"
    # Advisory alone stays silent.
    out = with_leads(files, [row("assertion_free_test", 0.0)])
    assert out["src/a.py"].lead is None


def test_fragile_covered_without_lead_is_silent() -> None:
    f = _file("src/a.py", line_coverage_pct=91.0)
    assert _run(code.fragile_file, _facts([f])).actions == ()


def test_fragile_skips_declaration_only_files() -> None:
    f = _file("src/types.ts", max_ccn=1)
    out = _run(code.fragile_file, _facts([f]))
    assert out.status == "evaluated"
    assert out.actions == ()


def test_fragile_respects_repo_fix_threshold() -> None:
    # Two files with fixes: the 95th percentile is the larger count, so the
    # file with 3 fixes sits below the bar the repository sets.
    files = [_file("src/hot.py", fix_commits_90d=10), _file("src/warm.py", fix_commits_90d=3)]
    out = _run(code.fragile_file, _facts(files))
    assert [a.target_path for a in out.actions] == ["src/hot.py"]


def test_fragile_not_applicable_without_fixes() -> None:
    out = _run(code.fragile_file, _facts([_file("src/a.py", fix_commits_90d=0)]))
    assert out.status == "not_applicable"


def test_fragile_week_horizon_only_for_top_five_touched_this_week() -> None:
    this_week = ANCHOR - timedelta(days=1)
    files = [_file(f"src/f{n}.py", fix_commits_90d=n, last_commit_at=this_week) for n in range(3, 10)]
    files.append(_file("src/quiet.py", fix_commits_90d=20, last_commit_at=ANCHOR - timedelta(days=30)))
    out = _run(code.fragile_file, _facts(files), busy_threshold=5, fix_threshold=3)
    by_path = {a.target_path: a.horizons for a in out.actions}
    assert {p for p, h in by_path.items() if "week" in h} == {f"src/f{n}.py" for n in range(5, 10)}
    assert by_path["src/f3.py"] == ("quarter",)
    assert by_path["src/f4.py"] == ("quarter",)
    assert by_path["src/quiet.py"] == ("quarter",)


# ---------------------------------------------------------------------------
# fresh_regressions
# ---------------------------------------------------------------------------


def _recent(
    path: str,
    symbol: str | None = "fn",
    severity: str = "high",
    sha: str = "c1",
    kind: str = "coverage",
) -> RecentFinding:
    return RecentFinding(
        sha=sha,
        subject="feat: thing",
        committed_at=ANCHOR - timedelta(days=1),
        file_path=path,
        symbol=symbol,
        biomarker={"shape": "complex_method", "performance": "io_in_loop"}.get(kind, "coverage_gap"),
        severity=severity,
        change_kind="introduced",
        line=10,
        kind=kind,
    )


def test_regressions_up_to_three_files_are_per_file() -> None:
    found = (
        _recent("src/a.py", "build", kind="performance"),
        _recent("src/b.py", "x"),
        _recent("src/b.py", "y"),
    )
    out = _run(code.fresh_regressions, _facts(recent_findings=found))
    assert {a.target_path for a in out.actions} == {"src/a.py", "src/b.py"}
    a = next(a for a in out.actions if a.target_path == "src/a.py")
    assert a.tier == "act_now"
    assert a.horizons == ("week",)
    assert a.target_kind == "symbol"
    assert a.title == "Fix the performance regression in `build` in `src/a.py`"
    b = next(a for a in out.actions if a.target_path == "src/b.py")
    assert b.title == "Restore the test coverage recent changes lost in `src/b.py`"
    assert "2 coverage drops" in b.impact
    # The window is named by its last commit: an old index must not read as the last 7 days.
    assert b.impact.startswith(f"1 commit in the 7 days to {ANCHOR:%b} {ANCHOR.day} added")


def test_regressions_over_three_files_roll_up() -> None:
    found = (
        *(_recent(f"src/f{i}.py") for i in range(4)),
        _recent("src/worst.py", kind="performance"),
    )
    out = _run(code.fresh_regressions, _facts(recent_findings=found))
    (a,) = out.actions
    assert a.target_kind == "repo"
    assert a.tier == "act_now"
    assert a.severity == "high"
    assert a.includes[0] == "src/worst.py"
    assert set(a.includes) == {"src/worst.py", *(f"src/f{i}.py" for i in range(4))}
    assert a.title == (
        "Fix what recent commits added: 1 performance regression and 4 coverage drops in 5 files"
    )


def test_code_shape_from_the_week_is_one_maintainability_item_to_plan() -> None:
    """heyputer/everything: 132 detector-critical code-shape findings in a week
    of feature work read as a CRITICAL action, every week. They are one item to
    plan, below anything defect-class."""
    found = tuple(
        _recent(f"src/f{i}.py", severity="critical", sha=f"s{i}", kind="shape") for i in range(40)
    )
    for subset in (found, found[:1]):
        (a,) = _run(code.fresh_regressions, _facts(recent_findings=subset)).actions
        # Its severity is its evidence's, held at high; its value keeps it below defects.
        assert (a.tier, a.severity, a.effective_value) == ("plan", "high", SEVERITY_VALUE["medium"])
        assert a.horizons == ("week",)
        assert dict((w.label, w.value) for w in a.why)["code-shape findings"] == str(len(subset))
    (single,) = _run(code.fresh_regressions, _facts(recent_findings=found[:1])).actions
    assert single.target_path == "src/f0.py"
    assert single.title == "Tidy the code shape recent commits left: 1 finding in `src/f0.py`"


def test_shape_and_defects_in_one_week_are_separate_actions() -> None:
    found = (
        _recent("src/a.py", kind="shape"),
        _recent("src/a.py", kind="performance"),
        *(_recent(f"src/s{i}.py", kind="shape") for i in range(5)),
    )
    out = _run(code.fresh_regressions, _facts(recent_findings=found))
    by_tier = {a.tier: a for a in out.actions}
    assert set(by_tier) == {"act_now", "plan"}
    assert by_tier["act_now"].evidence_total == 1
    assert by_tier["plan"].evidence_total == 6
    assert by_tier["act_now"].action_id != by_tier["plan"].action_id


def test_a_proven_performance_regression_outranks_lost_coverage() -> None:
    perf = _run(
        code.fresh_regressions, _facts(recent_findings=(_recent("src/a.py", kind="performance"),))
    ).actions[0]
    cov = _run(code.fresh_regressions, _facts(recent_findings=(_recent("src/a.py"),))).actions[0]
    assert perf.effective_value == SEVERITY_VALUE["critical"]
    assert cov.effective_value == SEVERITY_VALUE["high"]
    assert perf.effective_priority > cov.effective_priority
    assert perf.severity == cov.severity == "high"


def test_only_a_live_credential_is_critical() -> None:
    """Every rule over facts that would push it hardest: the one critical
    action is the credential in the working tree."""
    hot = _file(
        "src/hot.py", commits_90d=80, fix_commits_90d=40, dependents=50, lead=_LEAD,
        last_commit_at=ANCHOR - timedelta(days=1), line_coverage_pct=10.0,
    )
    facts = _facts(
        [hot],
        recent_findings=tuple(
            _recent(f"src/f{i}.py", severity="critical", sha=f"s{i}", kind=kind)
            for i in range(10)
            for kind in ("performance", "shape")
        ),
        secrets=(SecretFacts("src/config.py", "stripe_key", 4, 'API_KEY = "sk_live_abc1"'),),
        fix_first=_fix_items(),
    )
    view = compose_actions(facts, now=NOW)
    week = view["horizons"]["week"]["actions"]
    assert [a["rule"] for a in week if a["severity"] == "critical"] == ["live_secret"]
    # The secret still leads, and the week's regressions follow it in the same tier.
    assert [a["rule"] for a in week[:2]] == ["live_secret", "fresh_regressions"]


def test_regressions_unavailable_store() -> None:
    out = _run(code.fresh_regressions, _facts(unavailable={"commit_health": "missing"}))
    assert out.status == "unavailable"
    assert out.reason == "missing"


# ---------------------------------------------------------------------------
# fix_concentration
# ---------------------------------------------------------------------------


def _concentration_facts() -> RepoFacts:
    """10 of 25 fixes in 4 of 100 files under `pkg/cli/update/` (lift 10); its
    ancestor `pkg/cli/` also clears the bar (lift 5.2) but is broader."""
    update_shas = [
        {"u0", "u1", "u2", "u3"},
        {"u3", "u4", "u5", "u6"},
        {"u6", "u7", "u8", "u9"},
        {"u0", "u2", "u5", "u9"},
    ]
    files: list[FileFacts] = []
    fix_shas: dict[str, frozenset[str]] = {}
    for i, shas in enumerate(update_shas):
        p = f"pkg/cli/update/a{i}.py"
        files.append(_file(p, fix_commits_90d=len(shas)))
        fix_shas[p] = frozenset(shas)
    for i in range(6):
        p = f"pkg/cli/misc/b{i}.py"
        fixes = 3 if i < 2 else 0
        files.append(_file(p, fix_commits_90d=fixes, bug_magnet=False))
        if fixes:
            fix_shas[p] = frozenset({"m0", "m1", "m2"})
    for i in range(90):
        p = f"lib/l{i}.py"
        fixes = 1 if i < 12 else 0
        files.append(_file(p, fix_commits_90d=fixes, commits_90d=1, bug_magnet=False))
        if fixes:
            fix_shas[p] = frozenset({f"l{i}"})
    return _facts(files, fix_shas_by_file=fix_shas, fix_commits_90d=25)


def test_concentration_needs_twenty_fixes() -> None:
    out = _run(code.fix_concentration, _facts([_file("src/a.py")], fix_commits_90d=19))
    assert out.status == "not_applicable"


def test_concentration_picks_the_narrow_high_lift_folder() -> None:
    out = _run(code.fix_concentration, _concentration_facts())
    (a,) = out.actions
    assert a.target_path == "pkg/cli/update"
    assert a.target_kind == "folder"
    assert set(a.includes) == {f"pkg/cli/update/a{i}.py" for i in range(4)}


def test_a_folder_names_its_first_step() -> None:
    (a,) = _run(code.fix_concentration, _concentration_facts()).actions
    # Every file here is untested; the most fixed one comes first.
    assert a.title == (
        "Stabilise `pkg/cli/update/`: first, no test reaches `pkg/cli/update/a0.py` "
        "in the code graph: confirm it is tested before its next change"
    )
    # The window ends at the last indexed commit, not today.
    assert f"10 of the 25 bug-fix commits in the 90 days to {ANCHOR:%b} {ANCHOR.day} (" in a.impact


def test_a_folder_with_no_first_step_is_left_out_and_counted() -> None:
    facts = _concentration_facts()
    # No coverage report and no test map: no file can name a step.
    unknown = {p: replace(f, tests_reaching=None) for p, f in facts.files.items()}
    out = _run(code.fix_concentration, replace(facts, files=unknown))
    assert out.actions == ()
    assert out.reason == "1 folder left out: no file in it names a first step."


def test_a_folder_whose_files_fix_first_names_has_no_first_step() -> None:
    assert code._first_step((), {}) is None


def test_engine_drops_fragile_rows_a_folder_absorbed() -> None:
    facts = _concentration_facts()
    # Sanity: on their own, the folder's files are fragile.
    fragile = _run(code.fragile_file, facts).actions
    assert {a.target_path for a in fragile} >= {f"pkg/cli/update/a{i}.py" for i in range(4)}

    view = compose_actions(facts, now=NOW)
    quarter = view["horizons"]["quarter"]["actions"]
    assert not any(
        a["rule"] == "fragile_file" and a["target"]["path"].startswith("pkg/cli/update/")
        for a in quarter
    )
    folder = next(a for a in quarter if a["rule"] == "fix_concentration")
    assert len(folder["includes"]) == 4


# ---------------------------------------------------------------------------
# fix_first
# ---------------------------------------------------------------------------


def _fix_items():
    """The shared Fix-first fixture's queue: one now, one next, one later."""
    from repowise.core.analysis.health.fix_first import build_fix_first
    from tests.unit.health import fix_first_rows as rows

    items = build_fix_first(
        metrics=rows.METRICS,
        findings=rows.FINDINGS,
        refactoring=rows.REFACTORING,
        performance=rows.PERFORMANCE,
        plans=rows.PLANS,
        limit=3,
    ).items
    # The rules read the tier as given: the perf item stands in for a next one.
    return (replace(items[0], tier="next"), *items[1:])


def test_fix_first_emits_now_and_next_and_leaves_later() -> None:
    items = _fix_items()
    # The growing, reachable database loop leads; it needs judgment.
    assert [i.tier for i in items] == ["next", "now", "later"]
    actions = _run(code.fix_first, _facts(fix_first=items)).actions
    assert [(a.tier, a.title) for a in actions] == [
        ("plan", items[0].title),
        ("act_now", items[1].title),
    ]
    # Both are due, so both are this week's as well as this quarter's.
    assert actions[1].horizons == actions[0].horizons == ("week", "quarter")
    assert [a.value for a in actions] == [i.value for i in items[:2]]
    assert actions[0].surface == "performance"
    assert actions[1].commands[0].mcp == f'get_health(fix_id="{items[1].id}")'
    assert len({a.action_id for a in actions}) == 2


def test_fix_first_leaves_a_measured_hotspot_to_investigate() -> None:
    items = _fix_items()
    labelled = (replace(items[0], tier="investigate"), *items[1:])
    actions = _run(code.fix_first, _facts(fix_first=labelled)).actions
    assert [a.title for a in actions] == [items[1].title]


def test_a_fix_first_row_reads_its_findings_severity() -> None:
    """GraphFlow's row said medium while its own severity fact said high."""
    from repowise.core.analysis.health.fix_first.model import FixFact

    item = _fix_items()[0]
    for fact, tier, expected in (
        ("high", "next", "high"),
        ("critical", "now", "high"),
        ("medium", "now", "medium"),
        (None, "next", "medium"),
        (None, "now", "high"),
    ):
        facts = (FixFact("severity", fact),) if fact else ()
        (a,) = _run(code.fix_first, _facts(fix_first=(replace(item, tier=tier, facts=facts),))).actions
        assert a.severity == expected, (fact, tier)
        if fact:
            assert dict((w.label, w.value) for w in a.why)["severity"] == fact


def test_a_regression_row_reads_its_findings_severity() -> None:
    def severity(*found: RecentFinding) -> str:
        return _run(code.fresh_regressions, _facts(recent_findings=found)).actions[0].severity

    assert severity(_recent("src/a.py", severity="medium")) == "medium"
    assert severity(_recent("src/a.py", severity="critical", kind="performance")) == "high"
    assert severity(_recent("src/a.py", severity="low", kind="shape")) == "low"


def test_fix_first_leaves_a_cause_the_week_added_to_fresh_regressions() -> None:
    perf = _fix_items()[0]
    assert perf.kind == "perf_fix" and perf.target.symbol
    path, symbol = perf.target.file_path, perf.target.symbol.rsplit(".", 1)[-1]
    same = _recent(path, symbol, kind="performance")
    other = _recent(path, "elsewhere", kind="performance")
    for found, listed in (((same,), False), ((other,), True)):
        actions = _run(code.fix_first, _facts(fix_first=_fix_items(), recent_findings=found)).actions
        assert (perf.title in [a.title for a in actions]) is listed


def test_fix_first_unavailable_is_named() -> None:
    outcome = _run(code.fix_first, _facts(unavailable={"fix_first": "Not here."}))
    assert (outcome.status, outcome.reason) == ("unavailable", "Not here.")


def test_fragile_file_does_not_repeat_a_file_fix_first_names() -> None:
    fragile = _file("src/core.py", fix_commits_90d=9, commits_90d=20)
    ctx = dict(busy_threshold=5, fix_threshold=3)
    assert _run(code.fragile_file, _facts([fragile]), **ctx).actions
    named = _facts([fragile], fix_first=_fix_items())
    assert _run(code.fragile_file, named, **ctx).actions == ()


# ---------------------------------------------------------------------------
# live_secret
# ---------------------------------------------------------------------------


def test_provider_key_in_code_is_act_now_critical() -> None:
    s = SecretFacts("src/config.py", "stripe_key", 4, 'API_KEY = "sk_live_abc"')
    (a,) = _run(hygiene.live_secret, _facts(secrets=(s,))).actions
    assert (a.tier, a.severity) == ("act_now", "critical")
    assert a.title == "Rotate the Stripe secret key in `src/config.py`"
    assert a.done_when == "Rotate the credential with its provider, then remove it from the file."


def test_keyword_secret_in_code_is_a_plan_check_first() -> None:
    """A public app key shipped on purpose reads the same as a private one, so
    the step checks before it rotates."""
    s = SecretFacts("plugins/catalog.py", "hardcoded_secret", 4, 'API_KEY = "rAz7UQYRao2j"')
    (a,) = _run(hygiene.live_secret, _facts(secrets=(s,))).actions
    assert (a.tier, a.severity) == ("plan", "high")
    assert a.title == (
        "Check whether the hard-coded secret in `plugins/catalog.py` is a private credential"
    )
    assert a.done_when == (
        "Check whether this is a private credential; if it is, rotate it and move it out of the file."
    )


def test_a_provider_key_leads_a_file_that_also_holds_a_keyword_match() -> None:
    found = (
        SecretFacts("src/config.py", "hardcoded_password", 3, 'PASSWORD = "hunter2x9"'),
        SecretFacts("src/config.py", "aws_access_key", 4, 'KEY = "AKIA****"'),
    )
    (a,) = _run(hygiene.live_secret, _facts(secrets=found)).actions
    assert (a.tier, a.severity) == ("act_now", "critical")
    assert a.title == "Rotate the AWS access key in `src/config.py`"


def test_every_provider_key_format_has_a_label() -> None:
    from repowise.core.analysis.security.paths import is_provider_key
    from repowise.core.analysis.security.patterns import SECRET_KINDS as SCANNER_KINDS

    providers = {k for k in SCANNER_KINDS if is_provider_key(k)}
    assert providers <= set(hygiene.SECRET_KINDS)


def test_public_env_secret_is_plan() -> None:
    s = SecretFacts("web/env.ts", "public_env_secret", 2, "NEXT_PUBLIC_SECRET = process.env.X")
    (a,) = _run(hygiene.live_secret, _facts(secrets=(s,))).actions
    assert (a.tier, a.severity) == ("plan", "high")


def test_secret_ignores_docs_comments_and_quotes() -> None:
    quiet = (
        SecretFacts("README.md", "hardcoded_secret", 3, 'API_KEY = "abc"'),
        SecretFacts("docs/setup.py", "hardcoded_secret", 3, 'API_KEY = "abc"'),
        SecretFacts("src/a.py", "hardcoded_password", 3, '# password = "hunter2"'),
        SecretFacts("src/b.py", "hardcoded_password", 3, '"password": "example"'),
        SecretFacts("src/c.py", "os_system", 3, "os.system(cmd)"),
    )
    assert _run(hygiene.live_secret, _facts(secrets=quiet)).actions == ()


def test_secret_action_carries_location_and_kind_only() -> None:
    from repowise.core.agent_prompts import render_action
    from repowise.core.analysis.security.credentials import masked_snippet

    value = "Zq9XjW7vK3pLm2NbQ8tR"  # made up for this test
    snippet = masked_snippet(f'    API_KEY = "{value}"')
    assert snippet.startswith('API_KEY = "Zq9X')  # what the store keeps
    s = SecretFacts("src/config.py", "hardcoded_secret", 4, snippet)
    (a,) = _run(hygiene.live_secret, _facts(secrets=(s,))).actions
    wire = a.as_dict()
    surfaces = [json.dumps(wire), render_action(wire), render_action(wire, "claude-code-mcp")]
    for text in surfaces:
        assert "API_KEY" not in text and "****" not in text
        for at in range(len(value) - 2):
            assert value[at : at + 3] not in text
    assert "`src/config.py:4`" in surfaces[1]
    assert [(d["path"], d["line"], d["marker"], d["reason"]) for d in wire["details"]] == [
        ("src/config.py", 4, "hardcoded_secret", "")
    ]


# ---------------------------------------------------------------------------
# broken_doc_refs
# ---------------------------------------------------------------------------


def _drift(**kw) -> DriftFacts:
    base = dict(
        document="docs/guide.md",
        kind="path",
        target="src/old.py",
        raw="src/old.py",
        line=3,
        reason="gone",
        confidence=0.9,
        target_known=True,
    )
    base.update(kw)
    return DriftFacts(**base)


def test_doc_path_ref_needs_a_known_target() -> None:
    assert _run(hygiene.broken_doc_refs, _facts(drift=(_drift(target_known=False),))).actions == ()
    (a,) = _run(hygiene.broken_doc_refs, _facts(drift=(_drift(),))).actions
    assert a.title == "Fix 1 broken reference in `docs/guide.md`"


def test_doc_anchor_ignores_site_root_links() -> None:
    site = _drift(kind="anchor", raw="/#install", target="docs/guide.md#install")
    local = _drift(kind="anchor", raw="#usage", target="docs/guide.md#usage")
    (a,) = _run(hygiene.broken_doc_refs, _facts(drift=(site, local))).actions
    assert a.why[1].value == "docs/guide.md#usage"


def test_doc_low_confidence_ignored() -> None:
    assert _run(hygiene.broken_doc_refs, _facts(drift=(_drift(confidence=0.5),))).actions == ()


# ---------------------------------------------------------------------------
# dead_code_batch
# ---------------------------------------------------------------------------


def test_dead_code_below_floor_is_silent() -> None:
    dead = (DeadFacts("d1", "src/a.py", "f", 10), DeadFacts("d2", "src/a.py", "g", 10))
    out = _run(hygiene.dead_code_batch, _facts(dead=dead))
    assert out.status == "evaluated"
    assert out.actions == ()


def test_dead_code_excludes_standalone_dirs() -> None:
    standalone = tuple(
        DeadFacts(f"s{i}", path, "f", 50)
        for i, path in enumerate(("docs_src/tut.py", "examples/demo.py", "scripts/run.py"))
    )
    assert _run(hygiene.dead_code_batch, _facts(dead=standalone)).actions == ()
    real = tuple(DeadFacts(f"d{i}", "src/a.py", f"f{i}", 5) for i in range(3))
    (a,) = _run(hygiene.dead_code_batch, _facts(dead=standalone + real)).actions
    assert a.evidence_total == 3
    assert a.title == "Delete 3 unused symbols and files (15 lines)"


# ---------------------------------------------------------------------------
# knowledge_loss, stale_decision
# ---------------------------------------------------------------------------


def _owned() -> FileFacts:
    return _file("src/a.py", owner_key="k", owner_name="Ada", owner_pct=0.9)


def test_knowledge_loss_needs_a_team() -> None:
    facts = _facts(
        [_owned()],
        active_authors_90d=2,
        author_last_commit={"k": ANCHOR - timedelta(days=100)},
    )
    assert _run(hygiene.knowledge_loss, facts).status == "not_applicable"


def test_knowledge_loss_fires_for_a_quiet_owner() -> None:
    facts = _facts(
        [_owned()],
        active_authors_90d=3,
        author_last_commit={"k": ANCHOR - timedelta(days=100)},
    )
    (a,) = _run(hygiene.knowledge_loss, facts).actions
    assert a.title == "Share what Ada knew about `src/a.py`"


def test_stale_decision_needs_accepted_decisions() -> None:
    d = (DecisionFacts("dec1", "Use SQLite"),)
    assert _run(hygiene.stale_decision, _facts(stale_decisions=d)).status == "not_applicable"
    (a,) = _run(hygiene.stale_decision, _facts(stale_decisions=d, accepted_decisions=1)).actions
    assert a.tier == "plan"
    assert a.impact.startswith("Agents and reviewers")  # no files looked up, none named


def test_stale_decision_names_a_few_changed_files_and_counts_the_rest() -> None:
    def impact(*paths: str) -> str:
        d = (DecisionFacts("dec1", "Use SQLite", paths),)
        (a,) = _run(hygiene.stale_decision, _facts(stale_decisions=d, accepted_decisions=1)).actions
        return a.impact.split(". ")[0]

    assert impact("a", "b") == "Changed: `a`, `b`"
    assert impact("a", "b", "c", "d", "e") == "Changed: `a`, `b`, `c` and 2 more"


# ---------------------------------------------------------------------------
# improve_signal rules
# ---------------------------------------------------------------------------


def _many_files(n: int = 25) -> list[FileFacts]:
    return [_file(f"src/f{i}.py", fix_commits_90d=0, bug_magnet=False) for i in range(n)]


def test_coverage_missing_is_improve_signal() -> None:
    (a,) = _run(signal.coverage_missing, _facts(_many_files())).actions
    assert a.tier == "improve_signal"
    assert _run(signal.coverage_missing, _facts(_many_files(5))).status == "not_applicable"


def test_coverage_stale_is_improve_signal() -> None:
    cov = CoverageState("stale", ANCHOR - timedelta(days=30), 40)
    (a,) = _run(signal.coverage_stale, _facts(coverage=cov)).actions
    assert a.tier == "improve_signal"
    recent = CoverageState("stale", ANCHOR - timedelta(days=3), 40)
    outcome = _run(signal.coverage_stale, _facts(coverage=recent))
    assert outcome.actions == ()
    # Stale is one thing everywhere: measured at an earlier commit.
    assert outcome.reason.startswith("Coverage was measured at an earlier commit;")
    file = _file("src/a.py", line_coverage_pct=62.0)
    (row,) = _run(code.fragile_file, _facts([file], coverage=recent)).actions
    assert dict((w.label, w.value) for w in row.why)["line coverage"] == (
        "62% (measured at an earlier commit)"
    )


def test_coverage_actions_hand_over_the_setup_command() -> None:
    stale = CoverageState("stale", ANCHOR - timedelta(days=30), 40)
    for a in (
        *_run(signal.coverage_missing, _facts(_many_files())).actions,
        *_run(signal.coverage_stale, _facts(coverage=stale)).actions,
    ):
        assert a.command == "repowise coverage setup"
        (cmd,) = a.as_dict()["commands"]
        assert cmd["cli"] == "repowise coverage setup --format json"
        assert cmd["mcp"] is None


def test_runtime_missing_fires_only_with_something_to_run() -> None:
    files = _many_files()
    found = RuntimeState("unknown", targets=("entry_point", "unit_test"))
    (a,) = _run(signal.runtime_missing, _facts(files, runtime=found)).actions
    assert (a.tier, a.surface) == ("improve_signal", "performance")
    assert a.command == "repowise evidence setup"
    assert a.commands[0].cli == "repowise evidence setup --format json"
    why = {w.label: (w.value, w.basis) for w in a.why}
    assert why["runtime evidence"] == ("None stored", "unknown")
    assert why["found to run"] == ("entry points, a test suite", "inferred")
    assert "hot" not in _text(a).split() and "cold" not in _text(a).split()

    nothing = _run(signal.runtime_missing, _facts(files))
    assert (nothing.status, nothing.actions) == ("not_applicable", ())
    small = _run(signal.runtime_missing, _facts(_many_files(5), runtime=found))
    assert small.status == "not_applicable"
    stored = RuntimeState("measured", ANCHOR, "head", 2)
    assert _run(signal.runtime_missing, _facts(files, runtime=stored)).actions == ()
    gone = _run(signal.runtime_missing, _facts(files, unavailable={"runtime": "Not here."}))
    assert (gone.status, gone.reason) == ("unavailable", "Not here.")


def test_runtime_missing_stays_open_until_a_run_of_the_program_is_stored() -> None:
    files = _many_files()
    # Only test runs are stored and setup offers an entry point: a speed answer leads
    # with neither, so the step stays, saying what is missing.
    tests_only = RuntimeState("measured", ANCHOR, "head", 2, ("entry_point", "unit_test"))
    (a,) = _run(signal.runtime_missing, _facts(files, runtime=tests_only)).actions
    why = {w.label: (w.value, w.basis) for w in a.why}
    assert why["runtime evidence"] == ("Tests or benchmarks only", "measured")
    assert a.done_when == "A profile of a real run of the program is ingested."
    assert "leads only with a run of the program" in a.impact
    none = RuntimeState("unknown", targets=("entry_point", "unit_test"))
    (b,) = _run(signal.runtime_missing, _facts(files, runtime=none)).actions
    assert b.fingerprint != a.fingerprint and b.done_when == a.done_when
    # A stale test-only run asks for the program's run, not for a refresh of the tests.
    stale = replace(tests_only, status="stale", ingested_at=ANCHOR - timedelta(days=30))
    assert _run(signal.runtime_missing, _facts(files, runtime=stale)).actions
    assert _run(signal.runtime_stale, _facts(files, runtime=stale)).actions == ()
    # A run of the program closes it; so does a repository where only tests can run.
    led = replace(tests_only, leads=True)
    assert _run(signal.runtime_missing, _facts(files, runtime=led)).actions == ()
    only_tests = replace(tests_only, targets=("unit_test",))
    assert _run(signal.runtime_missing, _facts(files, runtime=only_tests)).actions == ()
    unknown_tests = RuntimeState("unknown", targets=("unit_test",))
    (c,) = _run(signal.runtime_missing, _facts(files, runtime=unknown_tests)).actions
    assert c.done_when == "A profile or benchmark run is ingested."


def test_runtime_stale_asks_once_the_newest_run_is_old() -> None:
    old = RuntimeState("stale", ANCHOR - timedelta(days=30), "abc" * 10, 3)
    (a,) = _run(signal.runtime_stale, _facts(runtime=old)).actions
    assert a.tier == "improve_signal"
    assert a.command == "repowise evidence setup"
    why = {w.label: w.value for w in a.why}
    assert why == {"newest run age": "30 days", "measured at": "abcabcabcabc", "runs stored": "3"}
    recent = replace(old, ingested_at=ANCHOR - timedelta(days=3))
    outcome = _run(signal.runtime_stale, _facts(runtime=recent))
    assert outcome.actions == ()
    assert outcome.reason.startswith("Runtime evidence was measured at an earlier commit;")
    current = replace(old, status="measured")
    assert _run(signal.runtime_stale, _facts(runtime=current)).actions == ()



# ---------------------------------------------------------------------------
# engine
# ---------------------------------------------------------------------------


def _docs(n: int) -> tuple[DriftFacts, ...]:
    return tuple(_drift(document=f"docs/d{i}.md", target=f"src/gone{i}.py") for i in range(n))


def _mixed() -> RepoFacts:
    return _facts(
        _many_files(),
        secrets=(SecretFacts("src/config.py", "stripe_key", 4, 'KEY = "sk_live_a1b2c3"'),),
        drift=_docs(4),
        dead=tuple(DeadFacts(f"d{i}", "src/a.py", f"f{i}", 20) for i in range(3)),
    )


def test_engine_orders_by_tier() -> None:
    quarter = compose_actions(_mixed(), now=NOW)["horizons"]["quarter"]["actions"]
    ranks = [TIER_RANK[a["tier"]] for a in quarter]
    assert ranks == sorted(ranks)
    assert quarter[0]["rule"] == "live_secret"
    assert quarter[-1]["tier"] == "improve_signal"


def test_engine_caps_each_rule_in_the_tier_head() -> None:
    quarter = compose_actions(_mixed(), now=NOW)["horizons"]["quarter"]["actions"]
    plan = [a["rule"] for a in quarter if a["tier"] == "plan"]
    assert plan == [
        "broken_doc_refs",
        "broken_doc_refs",
        "dead_code_batch",
        "broken_doc_refs",
        "broken_doc_refs",
    ]


def test_engine_reports_totals_and_every_rule() -> None:
    view = compose_actions(_mixed(), now=NOW)
    quarter = view["horizons"]["quarter"]
    assert quarter["total"] == len(quarter["actions"]) == 7
    assert quarter["hidden"] == 0
    assert quarter["by_tier"] == {"act_now": 1, "plan": 5, "improve_signal": 1}
    assert len(view["rules"]) == 13
    # The week sees the secret and the coverage prompt, not the quarter's plan work.
    assert view["horizons"]["week"]["total"] == 2


def test_engine_keeps_the_full_total_past_the_cap() -> None:
    view = compose_actions(_facts(drift=_docs(KEEP_PER_HORIZON + 5)), now=NOW)
    quarter = view["horizons"]["quarter"]
    assert len(quarter["actions"]) == KEEP_PER_HORIZON
    assert quarter["total"] == KEEP_PER_HORIZON + 5


def test_keep_setup_keeps_every_setup_step_past_the_cap() -> None:
    """Setup steps rank last; the Setup page asks for all of them, so a busy week drops none."""
    work = [_act("fragile_file", "plan", f"src/f{i}.py") for i in range(KEEP_PER_HORIZON)]
    steps = [_act("coverage_found", "improve_signal", "", target_kind="repo")]
    ruled = _ruled(*work, *steps)
    capped = rank_actions(ruled, now=NOW)["horizons"]["week"]
    assert len(capped["actions"]) == KEEP_PER_HORIZON
    assert capped["by_tier"]["improve_signal"] == 1
    assert "coverage_found" not in {a["rule"] for a in capped["actions"]}
    kept = rank_actions(ruled, now=NOW, keep_setup=True)["horizons"]["week"]
    assert [a["rule"] for a in kept["actions"]][KEEP_PER_HORIZON:] == ["coverage_found"]
    assert kept["total"] == capped["total"]


def _ruled(*actions: Action) -> dict:
    return {
        "anchor": None, "week_start": None, "context": {}, "rules": [],
        "actions": [(a.weight, a.as_dict()) for a in actions],
    }


def _act(rule: str, tier: str, path: str, **kw) -> Action:
    base = dict(
        rule=rule, tier=tier, horizons=("week", "quarter"), severity="high", title=path,
        impact="", why=(), target_kind="file", target_path=path, surface="file",
        effort="M", confidence="medium", done_when="",
    )
    return Action(**{**base, **kw})


def test_engine_ranks_a_tier_by_value_confidence_and_effort() -> None:
    # Rule order alone put the folder first; per unit of effort the Fix first
    # item (value 4, M) and a one-line doc fix (low, S, high) are worth more.
    ruled = _ruled(
        _act("fix_concentration", "plan", "src/", effort="L"),
        _act("fix_first", "plan", "src/big.py", value=4),
        _act("broken_doc_refs", "plan", "docs/a.md", severity="low", effort="S",
             confidence="high"),
    )
    quarter = rank_actions(ruled, now=NOW)["horizons"]["quarter"]["actions"]
    assert [a["rule"] for a in quarter] == ["fix_first", "broken_doc_refs", "fix_concentration"]
    assert [a["value"] for a in quarter] == [4, 1, 3]


def test_the_fix_first_lead_leads_its_tier_and_never_crosses_one() -> None:
    secrets = [_act("live_secret", "act_now", f"src/s{i}.py", effort="S") for i in range(3)]
    fragile = _act("fragile_file", "plan", "src/hot.py", confidence="high")  # priority 1.5
    lead = _act("fix_first", "plan", "src/big.py", value=4, weight=3.0, priority=1.0)
    second = _act("fix_first", "plan", "src/other.py", value=4, weight=2.0, priority=1.0)
    view = rank_actions(_ruled(*secrets, fragile, second, lead), now=NOW)
    for horizon in ("week", "quarter"):
        actions = view["horizons"][horizon]["actions"]
        # Every act_now row stays above it; the lead opens the plan block.
        assert [a["tier"] for a in actions[:3]] == ["act_now"] * 3
        assert [a["target"]["path"] for a in actions[3:]] == [
            "src/big.py", "src/hot.py", "src/other.py",
        ]


def test_the_file_fixes_land_in_leads_ahead_of_the_fix_first_lead() -> None:
    secret = _act("live_secret", "act_now", "src/s.py", effort="S")
    lead = _act("fix_first", "plan", "src/big.py", value=4, weight=3.0, priority=1.0)
    cool = _act("fragile_file", "plan", "src/cool.py", hotspot=10.0)
    hot = _act("fragile_file", "plan", "src/hot.py", effort="L", hotspot=900.0)
    ruled = _ruled(secret, lead, cool, hot)
    # A view stored before hotspots were still leads on the Fix first item.
    old = rank_actions(ruled, now=NOW)["horizons"]["week"]["actions"]
    assert [a["target"]["path"] for a in old[:2]] == ["src/s.py", "src/big.py"]
    ruled["hotspots"] = {a.action_id: a.hotspot for a in (cool, hot)}
    view = rank_actions(ruled, now=NOW)
    week = view["horizons"]["week"]["actions"]
    assert [a["target"]["path"] for a in week] == ["src/s.py", "src/hot.py", "src/big.py", "src/cool.py"]
    assert "hotspot" not in week[1]
    # Once answered, the next hotspot leads.
    states = {hot.action_id: ActionStateRecord("done", hot.fingerprint)}
    week = rank_actions(ruled, states, now=NOW)["horizons"]["week"]["actions"]
    assert [a["target"]["path"] for a in week] == ["src/s.py", "src/cool.py", "src/big.py"]
    assert do_next_places(view)[hot.action_id] == 1


def test_fixes_churn_reach_and_health_order_the_hotspots() -> None:
    base = _file("src/a.py", fix_commits_90d=10, commits_90d=20, dependents=5, score=5.0)
    pressure = code.fix_pressure(base)
    for worse in (
        {"fix_commits_90d": 11}, {"commits_90d": 21}, {"dependents": 6}, {"score": 4.9},
    ):
        assert code.fix_pressure(replace(base, **worse)) > pressure
    # Reach alone does not lead: a hub with few fixes stays below.
    assert code.fix_pressure(replace(base, dependents=500, fix_commits_90d=3)) < pressure
    # Complexity picks the step, never the place.
    assert code.fix_pressure(replace(base, max_ccn=200)) == pressure
    # An unscored file reads as a healthy one, and no known importer still counts.
    assert 0 < code.fix_pressure(replace(base, score=None, dependents=None)) < pressure


def test_only_production_code_is_a_hotspot() -> None:
    facts = _facts([_file("src/a.py", origin="production"), _file("scripts/b.py", origin="tooling")])
    found = {a.target_path: a.hotspot for a in _run(code.fragile_file, facts).actions}
    assert found["src/a.py"] and found["scripts/b.py"] is None


def test_fix_first_leads_when_it_names_the_hotspot_file() -> None:
    items = _fix_items()
    path = items[1].target.file_path
    hot = _file(path, fix_commits_90d=9, commits_90d=20, origin="production")
    actions = _run(code.fix_first, _facts([hot], fix_first=items)).actions
    assert {a.target_path for a in actions if a.hotspot} == {path}
    week = compose_actions(_facts([hot], fix_first=items), now=NOW)["horizons"]["week"]["actions"]
    assert (week[0]["rule"], week[0]["target"]["path"]) == ("fix_first", path)


def test_a_folder_leads_where_its_hottest_file_would() -> None:
    facts = _concentration_facts()
    (folder,) = _run(code.fix_concentration, facts).actions
    ctx = build_context(facts)
    assert folder.hotspot == max(code._hotspot(facts.files[p], ctx) for p in folder.includes)
    assert folder.action_id in rule_actions(facts)["hotspots"]


def test_fix_first_actions_keep_the_queue_order() -> None:
    items = _fix_items()
    actions = _run(code.fix_first, _facts(fix_first=items)).actions
    priorities = [a.effective_priority for a in actions]
    # A later item never outranks an earlier one, whatever its effort.
    assert priorities == sorted(priorities, reverse=True)
    assert [a["priority"] for a in (x.as_dict() for x in actions)] == [
        round(p, 4) for p in priorities
    ]


def test_an_older_fix_first_snapshot_ranks_on_severity() -> None:
    from repowise.core.analysis.health.fix_first import FixFirstQueue
    from repowise.core.persistence.read_snapshots import decode_or_none

    stored = FixFirstQueue(items=_fix_items()).as_dict()
    for item in stored["items"]:
        del item["value"]
    old = decode_or_none(FixFirstQueue, stored)
    assert old is not None and all(i.value is None for i in old.items)
    actions = _run(code.fix_first, _facts(fix_first=old.items)).actions
    assert [a.effective_value for a in actions] == [
        SEVERITY_VALUE[a.severity] for a in actions
    ]


def test_a_stored_action_without_a_value_ranks_on_its_severity() -> None:
    old = _act("stale_decision", "plan", "docs/d.md", severity="critical").as_dict()
    del old["value"], old["priority"]
    new = _act("fix_concentration", "plan", "src/").as_dict()
    ruled = {**_ruled(), "actions": [(0.0, new), (0.0, old)]}
    quarter = rank_actions(ruled, now=NOW)["horizons"]["quarter"]["actions"]
    assert [a["rule"] for a in quarter] == ["stale_decision", "fix_concentration"]


def _secret_action(view) -> dict:
    return next(a for a in view["horizons"]["quarter"]["actions"] if a["rule"] == "live_secret")


def test_dismissal_holds_only_while_the_fingerprint_matches() -> None:
    facts = _mixed()
    action = _secret_action(compose_actions(facts, now=NOW))
    same = {action["id"]: ActionStateRecord("dismissed", action["fingerprint"])}
    view = compose_actions(facts, same, now=NOW)
    assert not any(a["id"] == action["id"] for a in view["horizons"]["quarter"]["actions"])
    assert view["horizons"]["quarter"]["hidden"] == 1
    assert view["horizons"]["quarter"]["total"] == 6

    changed = {action["id"]: ActionStateRecord("dismissed", "stale-fingerprint")}
    view = compose_actions(facts, changed, now=NOW)
    assert _secret_action(view)["id"] == action["id"]
    assert view["horizons"]["quarter"]["hidden"] == 0


def test_snooze_hides_until_it_expires() -> None:
    facts = _mixed()
    action = _secret_action(compose_actions(facts, now=NOW))
    later = {action["id"]: ActionStateRecord("snoozed", "", NOW + timedelta(days=3))}
    view = compose_actions(facts, later, now=NOW)
    assert view["horizons"]["quarter"]["hidden"] == 1
    expired = {action["id"]: ActionStateRecord("snoozed", "", NOW - timedelta(days=1))}
    assert _secret_action(compose_actions(facts, expired, now=NOW))


def test_action_id_is_stable_for_rule_and_target() -> None:
    (a,) = _run(hygiene.broken_doc_refs, _facts(drift=(_drift(),))).actions
    (b,) = _run(
        hygiene.broken_doc_refs, _facts(drift=(_drift(target="src/other.py"), _drift()))
    ).actions
    assert a.action_id == b.action_id
    assert a.title != b.title
    (c,) = _run(hygiene.broken_doc_refs, _facts(drift=(_drift(document="docs/x.md"),))).actions
    assert c.action_id != a.action_id
    assert a.action_id.startswith("act_")


# ---------------------------------------------------------------------------
# Review regressions
# ---------------------------------------------------------------------------


def test_week_rollup_does_not_hide_a_fragile_file_from_the_quarter() -> None:
    fragile = _file("src/f0.py", fix_commits_90d=9, commits_90d=20)
    found = tuple(_recent(f"src/f{i}.py") for i in range(4))
    view = compose_actions(_facts([fragile], recent_findings=found), now=ANCHOR)
    quarter = [a["target"]["path"] for a in view["horizons"]["quarter"]["actions"]]
    assert "src/f0.py" in quarter


def test_fragile_id_survives_a_change_of_lead_function() -> None:
    lead = LeadFinding("complex_method", "high", "a", 1, "", worth=True)
    before = _file("src/x.py", fix_commits_90d=9, commits_90d=20, line_coverage_pct=90.0, lead=lead)
    after = replace(before, lead=replace(lead, function="b"))
    ctx = dict(busy_threshold=5, fix_threshold=3)
    (a,) = _run(code.fragile_file, _facts([before]), **ctx).actions
    (b,) = _run(code.fragile_file, _facts([after]), **ctx).actions
    assert a.action_id == b.action_id


def test_secret_ignores_placeholder_examples_in_code() -> None:
    examples = (
        SecretFacts("src/embed.py", "hardcoded_secret", 15, 'embedder = Embedder(api_key="AIza...")'),
        SecretFacts("src/p.py", "hardcoded_secret", 12, 'p = get("openai", api_key="sk-...", model="gpt")'),
        SecretFacts("src/q.py", "hardcoded_secret", 3, 'token = "your-token-here"'),
    )
    assert _run(hygiene.live_secret, _facts(secrets=examples)).actions == ()
    real = SecretFacts("src/r.py", "hardcoded_secret", 3, 'API_KEY = "sk-live-a****"')
    assert len(_run(hygiene.live_secret, _facts(secrets=(real,))).actions) == 1


def test_secret_ignores_a_dummy_word_value() -> None:
    dummy = SecretFacts("src/ollama.py", "hardcoded_secret", 3, 'OpenAI(api_key="ollama", base_url=u)')
    assert _run(hygiene.live_secret, _facts(secrets=(dummy,))).actions == ()


def test_rollup_carries_evidence_starting_with_the_worst_file_and_commands() -> None:
    found = (
        *(_recent(f"src/f{i}.py", sha=f"s{i}") for i in range(4)),
        _recent("src/worst.py", sha="w1", kind="performance"),
    )
    (a,) = _run(code.fresh_regressions, _facts(recent_findings=found)).actions
    assert a.details[0].path == "src/worst.py" == a.includes[0]
    assert a.details_total == 5
    mcp = [c.mcp for c in a.commands]
    assert any(m and m.startswith('get_health(targets=["src/worst.py"') for m in mcp)
    assert 'get_change_risk(revspec="w1")' in mcp


# ---------------------------------------------------------------------------
# Self-checks: "add tests" needs no test reaching the file; short history
# ---------------------------------------------------------------------------

_LEAD = LeadFinding("complex_method", "high", "runEmbeddedAttempt", 40, "CCN 90", worth=True)


def test_fragile_reached_by_tests_says_simplify_not_add_tests() -> None:
    """openclaw's attempt.ts: no coverage report, but tests reach it in the graph."""
    path = "src/agents/embedded-agent-runner/run/attempt.ts"
    f = _file(path, lead=_LEAD, tests_reaching=36, tests_reaching_via="import-graph")
    (a,) = _run(code.fragile_file, _facts([f])).actions
    assert not a.title.startswith("Add tests")
    assert a.title == (
        f"Simplify `runEmbeddedAttempt` in `{path}`: tests reach it, and fixes keep landing"
    )
    reach = next(w for w in a.why if w.label == "tests that reach it")
    assert (reach.value, reach.basis) == ("36 test files, import graph", "inferred")
    assert a.confidence == "medium"
    assert a.target_symbol == "runEmbeddedAttempt"


def test_fragile_file_the_graph_cannot_answer_for_keeps_its_step() -> None:
    f = _file("src/a.py", lead=_LEAD, tests_reaching=None, tests_reaching_via="cannot-tell")
    (a,) = _run(code.fragile_file, _facts([f])).actions
    assert a.title.startswith("Simplify `runEmbeddedAttempt` in `src/a.py`: a test may reach it")
    reach = next(w for w in a.why if w.label == "tests that reach it")
    assert reach.value == "The code graph cannot tell"


def test_fragile_reached_by_tests_without_a_lead_is_silent() -> None:
    out = _run(code.fragile_file, _facts([_file("src/a.py", tests_reaching=2)]))
    assert out.actions == ()


def test_fragile_no_test_reaches_states_graph_absence_not_untested() -> None:
    (a,) = _run(code.fragile_file, _facts([_file("src/a.py", tests_reaching=0)])).actions
    assert a.title.startswith("No test reaches `src/a.py` in the code graph")
    assert "Add tests" not in a.title
    reach = next(w for w in a.why if w.label == "tests that reach it")
    assert (reach.value, reach.basis) == ("None in the code graph", "inferred")


def test_fragile_reached_only_by_replacing_tests_gives_that_reason_not_none() -> None:
    f = _file("src/a.py", tests_reaching=0, tests_reaching_via="mocked-only")
    (a,) = _run(code.fragile_file, _facts([f])).actions
    assert a.title.startswith("Add tests around `src/a.py`")
    reach = next(w for w in a.why if w.label == "tests that reach it")
    assert (reach.value, reach.basis) == ("Only tests that replace it reach it", "inferred")


def test_fragile_unknown_reach_is_not_zero() -> None:
    """A failed test-map walk claims neither "add tests" nor "tests reach it"."""
    lead = LeadFinding("complex_method", "high", "run", 10, "")
    unknown = _file("src/a.py", lead=lead, tests_reaching=None)
    facts = _facts([unknown], unavailable={"test_map": "Not in this index yet."})
    assert _run(code.fragile_file, facts).actions == ()
    (zero,) = _run(code.fragile_file, _facts([replace(unknown, tests_reaching=0)])).actions
    assert zero.title.startswith("No test reaches")


def test_an_anonymous_lead_function_is_left_out_of_the_title() -> None:
    lead = LeadFinding("complex_method", "high", "<anonymous@3167>", 3167, "", worth=True)
    f = _file("src/gateway/chat.ts", lead=lead, tests_reaching=3)
    (a,) = _run(code.fragile_file, _facts([f])).actions
    assert a.title == "Simplify `src/gateway/chat.ts`: tests reach it, and fixes keep landing"
    assert a.target_symbol is None


def test_measured_coverage_wins_over_the_test_map() -> None:
    """Ours: update_cmd/command.py (68 changes, 27 fixes, 70%) keeps "raise coverage",
    and a covered file keeps its simplify step, whatever reaches them."""
    raise_path = "packages/cli/src/repowise/cli/commands/update_cmd/command.py"
    tested_path = "packages/core/src/repowise/core/ingestion/call_resolver.py"
    lead = LeadFinding("complex_method", "high", "_csharp_type_id", 10, "", worth=True)
    files = [
        _file(raise_path, commits_90d=68, fix_commits_90d=27, line_coverage_pct=70.0,
              tests_reaching=40),
        _file(tested_path, commits_90d=68, fix_commits_90d=27, line_coverage_pct=91.0,
              lead=lead, tests_reaching=40),
    ]
    titles = {a.target_path: a.title for a in _run(code.fragile_file, _facts(files)).actions}
    assert titles[raise_path] == f"Raise test coverage on `{raise_path}` from 70%"
    assert titles[tested_path] == (
        f"Simplify `_csharp_type_id` in `{tested_path}`: it is tested, and fixes keep landing"
    )


def test_one_commit_history_stands_history_rules_down_and_flags_the_view() -> None:
    """hermes-dogfood: a one-commit copy has churn and fix counts that describe the copy."""
    files = [_file(f"src/m{i}/a{j}.py", commits_90d=30, fix_commits_90d=10)
             for i in range(2) for j in range(4)]
    facts = _facts(files, history_commits=1, active_authors_90d=5)
    for rule in (code.fragile_file, code.fix_concentration, hygiene.knowledge_loss):
        out = _run(rule, facts)
        assert (out.status, out.actions) == ("not_applicable", ())
        assert "too few commits" in out.reason
    view = compose_actions(facts, now=NOW)
    assert view["context"]["history_too_short"] is True


def test_history_at_the_busy_floor_or_uncounted_is_not_flagged() -> None:
    files = [_file("src/a.py")]
    for commits in (5, None):
        facts = _facts(files, history_commits=commits)
        assert build_context(facts).history_too_short is False
        assert _run(code.fragile_file, facts).status == "evaluated"


def _dead_row(path: str) -> dict:
    return {"id": path, "kind": "unused_export", "file_path": path, "symbol_name": "old",
            "lines": 5, "confidence": 0.9, "safe_to_delete": True, "status": "open"}


def test_dead_code_actions_skip_tests_by_the_shared_classifier() -> None:
    from repowise.core.analysis.actions.build import build_dead

    paths = ("src/components/tests/tests-view.tsx", "src/components/foo.test.ts")
    dead = build_dead([_dead_row(p) for p in paths], {})
    assert [d.file_path for d in dead["dead"]] == ["src/components/tests/tests-view.tsx"]


def test_dead_code_actions_read_the_stored_test_flag_first() -> None:
    from repowise.core.analysis.actions.build import build_dead

    path = "core/check_test.py"
    stored = {path: _file(path, is_test=False)}
    assert [d.file_path for d in build_dead([_dead_row(path)], stored)["dead"]] == [path]
    assert build_dead([_dead_row(path)], {})["dead"] == ()
