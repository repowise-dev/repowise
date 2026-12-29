"""Setup steps: live rules in the improve_signal tier, ranked with the stored ones."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from repowise.core.agent_prompts.setup import EVIDENCE_RULES, SETUP_STEP_RULES
from repowise.core.analysis.actions import ACTION_RULES, ActionStateRecord, RepoFacts
from repowise.core.analysis.actions.engine import (
    find_action,
    rank_actions,
    rule_actions,
    with_setup,
)
from repowise.core.analysis.actions.model import RULE_PAYOFF, RULE_RUNG, RULE_VIEW, RUNGS
from repowise.core.analysis.actions.rules import setup as rules
from repowise.core.analysis.actions.setup import (
    AGENT_CALLS_UNLOCK,
    LADDER_RUNGS,
    NAMED_FILES,
    SETUP_STATE_ID,
    STAGE_RUNG,
    SYNCED_COMMITS_UNLOCK,
    FoundFile,
    SetupFacts,
    ladder_left,
)
from repowise.core.plugins.catalog import CatalogRow, Signal
from repowise.core.plugins.catalog import entry as catalog_entry

NOW = datetime(2026, 11, 19, tzinfo=UTC)

#: A fresh index on a machine with nothing set up yet, and one agent call.
FRESH = SetupFacts(
    root="",
    sync_hook=False,
    unsynced_commits=38,
    coverage_ingested=False,
    coverage_reports=(FoundFile("coverage.xml", 2),),
    runtime_stored=False,
    evidence_files=(FoundFile(".benchmarks/Linux/0001_x.json", 1, "pytest-benchmark"),),
    background_records=24,
    unsynced_sources=(),
    errors_stored=False,
    plugins=(),
    agent_calls=1,
    claude_code_calls=1,
    first_call_at="2026-11-19T10:42:07Z",
    synced_commits=0,
    always_load=False,
    rewrite_hook=False,
)


def _fired(facts: SetupFacts) -> dict[str, object]:
    return {o.rule: o.actions[0] for r in rules.SETUP_RULES if (o := r(facts)).actions}


def test_the_screen_rows_fire_from_their_facts() -> None:
    fired = _fired(FRESH)
    assert set(fired) == {
        "sync_hook_missing",
        "coverage_found",
        "evidence_found",
        "decisions_unchecked",
    }
    sync = fired["sync_hook_missing"]
    assert sync.command == "repowise hook install"
    assert [(w.label, w.value) for w in sync.why] == [("commits since last sync", "38")]
    assert fired["coverage_found"].title == "Add the coverage report at `coverage.xml`"
    assert fired["coverage_found"].command == "repowise coverage add coverage.xml"
    assert fired["evidence_found"].title == "Connect the benchmark results in `.benchmarks/`"
    assert fired["evidence_found"].command == "repowise evidence setup"
    assert fired["decisions_unchecked"].title == "Check 24 background records on the busiest files"
    for action in fired.values():
        assert action.tier == "improve_signal" and action.command


def test_a_step_leaves_when_its_fact_is_met() -> None:
    done = replace(
        FRESH, sync_hook=True, coverage_ingested=True, runtime_stored=True, background_records=0
    )
    assert _fired(done) == {}


def test_an_unread_fact_is_unavailable_never_clear() -> None:
    unknown = SetupFacts(unavailable={"sync_hook": "Could not be read on this machine."})
    outcomes = {r(unknown).rule: r(unknown) for r in rules.SETUP_RULES}
    assert outcomes["sync_hook_missing"].status == "unavailable"
    assert outcomes["sync_hook_missing"].reason == "Could not be read on this machine."
    assert outcomes["coverage_found"].status == "unavailable"
    assert outcomes["decisions_unchecked"].status == "unavailable"
    assert not any(o.actions for o in outcomes.values())


@pytest.mark.parametrize(
    ("calls", "fires"), [(AGENT_CALLS_UNLOCK - 1, False), (AGENT_CALLS_UNLOCK, True)]
)
def test_always_load_and_distill_unlock_on_claude_code_calls(calls: int, fires: bool) -> None:
    facts = replace(FRESH, claude_code_calls=calls)
    fired = _fired(facts)
    assert ("always_load_suggested" in fired) is fires
    assert ("distill_suggested" in fired) is fires
    assert facts.unlocks()["always_load"] is fires and facts.unlocks()["distill"] is fires
    if fires:
        always = fired["always_load_suggested"]
        assert always.command == "repowise config set mcp.always_load true"
        assert "about 2.5k more tokens a turn" in always.impact
        assert fired["distill_suggested"].command == "repowise hook rewrite install"


def test_distill_waits_for_a_known_rewrite_hook() -> None:
    facts = replace(FRESH, claude_code_calls=AGENT_CALLS_UNLOCK, rewrite_hook=None)
    assert rules.distill_suggested(facts).status == "unavailable"


@pytest.mark.parametrize("hook", [False, None])
def test_a_declined_distill_is_not_proposed_again(hook) -> None:
    """init records a declined rewrite hook; the agent pass must not install it anyway."""
    facts = replace(
        FRESH, claude_code_calls=AGENT_CALLS_UNLOCK, rewrite_hook=hook, distill_declined=True
    )
    outcome = rules.distill_suggested(facts)
    assert outcome.status == "evaluated" and not outcome.actions


@pytest.mark.parametrize(
    ("commits", "fires"), [(SYNCED_COMMITS_UNLOCK - 1, False), (SYNCED_COMMITS_UNLOCK, True)]
)
def test_suggested_settings_unlock_on_synced_commits(commits: int, fires: bool) -> None:
    facts = replace(FRESH, synced_commits=commits, suggested_settings=("indexing.exclude",))
    assert ("settings_suggested" in _fired(facts)) is fires
    assert facts.unlocks()["suggested_settings"] is fires
    assert "dead_code_batch" not in facts.unlocks()


def test_a_model_row_names_the_source_and_asks_before_spending() -> None:
    facts = replace(
        FRESH,
        model_source=(
            "anthropic",
            "Uses your Anthropic key",
            "repowise generate --provider anthropic",
        ),
    )
    action = _fired(facts)["docs_model_ready"]
    assert action.command == "repowise generate --provider anthropic"
    assert "ask first" in action.impact
    assert [(w.label, w.value) for w in action.why] == [("model found", "Uses your Anthropic key")]


def test_provider_missing_fires_when_signed_in_cli_found_and_stops_when_cleared() -> None:
    facts = replace(
        FRESH,
        free_route=(
            "claude_cli",
            "Claude Code",
            "uses your Claude Code sign-in and plan quota",
        ),
    )
    action = _fired(facts)["provider_missing"]
    assert action.command == "repowise config set provider claude_cli"
    assert "Answers are code-only until a provider is set." in action.impact
    assert "uses your Claude Code sign-in and plan quota" in action.impact
    assert [(w.label, w.value) for w in action.why] == [
        ("agent CLI found", "uses your Claude Code sign-in and plan quota")
    ]

    absent = replace(FRESH, free_route=None)
    assert "provider_missing" not in _fired(absent)
    assert rules.provider_missing(absent).status == "evaluated"


def test_provider_none_offers_answers_when_nothing_can_write_them() -> None:
    action = _fired(replace(FRESH, provider_none=True))["provider_none"]
    assert action.title == "Answers that explain how and why"
    assert "get_answer" in action.impact and "ask first" in action.impact
    assert action.command == "repowise config set provider <provider>"
    assert [c.cli for c in action.commands] == ["repowise config explain provider"]
    assert action.done_when == "A model provider is configured."
    # One colon: `repowise next` prints it as "model found: <value>".
    assert [(w.label, w.value) for w in action.why] == [
        ("model found", "none (no key, local model or signed-in agent CLI)")
    ]
    # Keyless is a complete setup: the offer stands on the tuning rung, which
    # the setup count does not read, so it never holds the ladder open.
    assert RULE_RUNG["provider_none"] == RUNGS["depth"]
    assert RUNGS["depth"] not in LADDER_RUNGS
    assert RULE_VIEW["provider_none"] == "repo.chat"

    assert "provider_none" not in _fired(FRESH)
    assert rules.provider_none(FRESH).status == "evaluated"


def test_provider_unkeyed_fires_when_configured_provider_has_no_key() -> None:
    action = _fired(replace(FRESH, provider_unkeyed="anthropic"))["provider_unkeyed"]
    assert "anthropic" in action.title
    assert "anthropic" in action.impact and "ask first" in action.impact
    assert action.command == "repowise config explain provider"
    assert action.done_when == "An API key for anthropic is set."
    assert [(w.label, w.value) for w in action.why] == [
        ("configured provider", "anthropic (no key found)")
    ]
    assert RULE_RUNG["provider_unkeyed"] == RUNGS["depth"]
    assert RUNGS["depth"] not in LADDER_RUNGS
    assert RULE_VIEW["provider_unkeyed"] == "repo.chat"

    assert "provider_unkeyed" not in _fired(FRESH)
    assert rules.provider_unkeyed(FRESH).status == "evaluated"


def test_a_found_report_or_profile_replaces_the_stored_ask() -> None:
    stored = rule_actions(RepoFacts(anchor=None))
    stored["actions"] += [
        (0.0, {"rule": "coverage_missing", "id": "act_cov"}),
        (0.0, {"rule": "runtime_missing", "id": "act_rt"}),
    ]
    merged = with_setup(stored, FRESH)
    rules_left = {a["rule"] for _, a in merged["actions"]}
    assert "coverage_missing" not in rules_left and "runtime_missing" not in rules_left
    assert {"coverage_found", "evidence_found"} <= rules_left

    nothing_found = replace(FRESH, coverage_reports=(), evidence_files=())
    kept = {a["rule"] for _, a in with_setup(stored, nothing_found)["actions"]}
    assert {"coverage_missing", "runtime_missing"} <= kept


def test_the_view_ranks_setup_steps_in_their_tier_and_carries_the_offer() -> None:
    ruled = rule_actions(RepoFacts(anchor=None))
    view = rank_actions(ruled, {}, now=NOW, setup=FRESH)
    week = view["horizons"]["week"]
    assert [a["rule"] for a in week["actions"]][:4] == [
        "sync_hook_missing",
        "coverage_found",
        "evidence_found",
        "decisions_unchecked",
    ]
    setup = view["setup"]
    # Four rows on three rungs (sync, coverage, the running system) and a depth row.
    assert week["by_tier"]["improve_signal"] == 4 and setup["open"] == 3
    assert setup["offer"] == "finish_setup"
    assert setup["first_call_at"] == "2026-11-19T10:42:07Z"
    assert "setup" not in rank_actions(ruled, {}, now=NOW)


def test_the_offer_waits_for_an_agent_call_and_stops_when_dismissed() -> None:
    ruled = rule_actions(RepoFacts(anchor=None))
    no_calls = rank_actions(ruled, {}, now=NOW, setup=replace(FRESH, agent_calls=0))["setup"]
    assert no_calls["open"] == 4 and no_calls["offer"] is None

    declined = {SETUP_STATE_ID: ActionStateRecord("dismissed", "")}
    setup = rank_actions(ruled, declined, now=NOW, setup=FRESH)["setup"]
    assert setup["dismissed"] is True and setup["offer"] is None and setup["open"] == 3

    done = replace(
        FRESH, sync_hook=True, coverage_ingested=True, runtime_stored=True, background_records=0
    )
    finished = rank_actions(ruled, {}, now=NOW, setup=done)["setup"]
    assert finished["open"] == 0 and finished["offer"] is None


def test_a_dismissed_report_row_returns_when_another_report_appears() -> None:
    ruled = rule_actions(RepoFacts(anchor=None))
    row = rules.coverage_found(FRESH).actions[0]
    states = {row.action_id: ActionStateRecord("dismissed", row.fingerprint)}
    week = rank_actions(ruled, states, now=NOW, setup=FRESH)["horizons"]["week"]
    assert "coverage_found" not in {a["rule"] for a in week["actions"]}

    more = replace(FRESH, coverage_reports=(*FRESH.coverage_reports, FoundFile("web/lcov.info", 0)))
    week = rank_actions(ruled, states, now=NOW, setup=more)["horizons"]["week"]
    assert "coverage_found" in {a["rule"] for a in week["actions"]}


def test_a_setup_step_opens_by_id() -> None:
    row = rules.sync_hook_missing(FRESH).actions[0]
    assert find_action(RepoFacts(anchor=None), row.action_id, FRESH) == row
    assert find_action(RepoFacts(anchor=None), row.action_id) is None


def test_every_setup_rule_is_in_the_vocabulary_and_has_a_setup_prompt() -> None:
    names = {r.__name__ for r in rules.SETUP_RULES}
    assert names <= set(ACTION_RULES)
    assert names | EVIDENCE_RULES == SETUP_STEP_RULES
    # A found report outranks "add a report".
    assert ACTION_RULES.index("coverage_found") < ACTION_RULES.index("coverage_missing")


def test_setup_rows_rank_in_ladder_order() -> None:
    """The improve_signal block of ACTION_RULES is the ladder: every rule there has a
    rung, the block is sorted by it, and nothing else follows it."""
    stored = {"coverage_missing", "coverage_stale", "runtime_missing", "runtime_stale"}
    assert set(RULE_RUNG) == {r.__name__ for r in rules.SETUP_RULES} | stored
    assert set(RULE_RUNG.values()) <= set(RUNGS.values())
    # Every setup rule names the web view its payoff shows on; None is a value, a gap is not.
    assert set(RULE_VIEW) == set(RULE_RUNG)
    block = ACTION_RULES[-len(RULE_RUNG) :]
    assert set(block) == set(RULE_RUNG)
    assert [RULE_RUNG[r] for r in block] == sorted(RULE_RUNG[r] for r in block)
    # The running system's plugin sources sit with the evidence rows, before depth.
    assert block.index("sources_unsynced") < block.index("settings_suggested")
    assert RUNGS == {
        "map": 1,
        "agent": 2,
        "answers": 3,
        "coverage": 4,
        "running_system": 5,
        "team": 6,
        "depth": 7,
    }


def test_every_step_a_page_shows_has_a_short_payoff() -> None:
    # The band on the page says this one line; impact keeps the full account.
    assert set(RULE_PAYOFF) == {r for r, v in RULE_VIEW.items() if v is not None}
    for rule, payoff in RULE_PAYOFF.items():
        assert len(payoff) <= 72, rule
        assert payoff.endswith(".") and not any(c in payoff for c in ";:—"), rule


def test_rows_carry_the_payoff_of_their_rule() -> None:
    view = rank_actions(rule_actions(RepoFacts(anchor=None)), {}, now=NOW, setup=FRESH)
    rows = {a["rule"]: a for a in view["horizons"]["week"]["actions"]}
    assert rows["coverage_found"]["payoff"] == RULE_PAYOFF["coverage_found"]
    assert rows["sync_hook_missing"]["payoff"] is None


def test_setup_rules_run_in_action_rules_order() -> None:
    names = [r.__name__ for r in rules.SETUP_RULES]
    assert names == sorted(names, key=ACTION_RULES.index)


def test_every_row_in_the_view_carries_its_rung() -> None:
    view = rank_actions(rule_actions(RepoFacts(anchor=None)), {}, now=NOW, setup=FRESH)
    rows = view["horizons"]["week"]["actions"]
    assert {a["rule"]: a["rung"] for a in rows} == {
        "sync_hook_missing": 1,
        "coverage_found": 4,
        "evidence_found": 5,
        "decisions_unchecked": 7,
    }
    assert {a["rule"]: a["view"] for a in rows} == {
        "sync_hook_missing": None,
        "coverage_found": "repo.tests",
        "evidence_found": "repo.production",
        "decisions_unchecked": "repo.decisions",
    }


def test_an_unread_history_reports_the_settings_step_unavailable() -> None:
    outcome = rules.settings_suggested(replace(FRESH, synced_commits=None))
    assert outcome.status == "unavailable" and not outcome.actions


def test_once_completed_later_rows_appear_quietly_without_the_offer() -> None:
    ruled = rule_actions(RepoFacts(anchor=None))
    done = replace(
        FRESH, sync_hook=True, coverage_ingested=True, runtime_stored=True, background_records=0
    )
    first = rank_actions(ruled, {}, now=NOW, setup=done)["setup"]
    assert first["open"] == 0 and first["completed"] is True

    assert first["rungs_done"] == sorted(RUNGS.values())

    later = replace(
        done, claude_code_calls=AGENT_CALLS_UNLOCK, rungs_done=frozenset(first["rungs_done"])
    )
    view = rank_actions(ruled, {}, now=NOW, setup=later)
    rows = {a["rule"] for a in view["horizons"]["week"]["actions"]}
    assert {"always_load_suggested", "distill_suggested"} <= rows
    # Depth rows are tuning, not setup: they show, and count no step.
    assert view["setup"]["open"] == 0 and view["setup"]["offer"] is None


@pytest.mark.parametrize(
    "unread",
    [
        {"unavailable": {"sync_hook": "Could not be read on this machine."}, "sync_hook": None},
        {"background_records": None},
        {"coverage_ingested": None},
        {"synced_commits": None},
    ],
)
def test_zero_steps_with_an_unread_fact_is_not_completed(unread: dict) -> None:
    ruled = rule_actions(RepoFacts(anchor=None))
    done = replace(
        FRESH, sync_hook=True, coverage_ingested=True, runtime_stored=True, background_records=0
    )
    assert rank_actions(ruled, {}, now=NOW, setup=done)["setup"]["completed"] is True
    partial = rank_actions(ruled, {}, now=NOW, setup=replace(done, **unread))["setup"]
    assert partial["open"] == 0 and partial["completed"] is False


@pytest.mark.parametrize(
    ("model", "rule"),
    [
        ({"provider_none": True}, "provider_none"),
        ({"provider_unkeyed": "anthropic"}, "provider_unkeyed"),
        ({"free_route": ("claude-code", "Claude Code", "uses your plan")}, "provider_missing"),
        (
            {"model_source": ("anthropic", "ANTHROPIC_API_KEY", "repowise generate")},
            "docs_model_ready",
        ),
    ],
)
def test_a_keyless_index_completes_setup_with_the_model_offer_still_listed(
    model: dict, rule: str
) -> None:
    """No model writing the docs: the offer stays a listed row, and setup is complete without it."""
    done = replace(
        FRESH,
        sync_hook=True,
        coverage_ingested=True,
        runtime_stored=True,
        background_records=0,
        **model,
    )
    view = rank_actions(rule_actions(RepoFacts(anchor=None)), {}, now=NOW, setup=done)
    setup = view["setup"]
    assert setup["open"] == 0 and setup["completed"] is True and setup["offer"] is None
    assert {1, 2, 3, 4, 5} <= set(setup["rungs_done"])
    listed = {a["rule"] for h in view["horizons"].values() for a in h["actions"]}
    assert rule in listed


def test_a_snoozed_step_keeps_setup_from_completing() -> None:
    ruled = rule_actions(RepoFacts(anchor=None))
    one_left = replace(
        FRESH, sync_hook=False, coverage_ingested=True, runtime_stored=True, background_records=0
    )
    sync = _fired(one_left)["sync_hook_missing"]
    snoozed = ActionStateRecord(
        "snoozed", sync.fingerprint, until=datetime(2026, 12, 3, tzinfo=UTC)
    )
    block = rank_actions(ruled, {sync.action_id: snoozed}, now=NOW, setup=one_left)["setup"]
    assert block["open"] == 0 and block["completed"] is False

    dismissed = ActionStateRecord("dismissed", sync.fingerprint)
    block = rank_actions(ruled, {sync.action_id: dismissed}, now=NOW, setup=one_left)["setup"]
    assert block["open"] == 0 and block["completed"] is True


def test_many_coverage_reports_are_counted_and_ingested_in_full() -> None:
    reports = tuple(FoundFile(f"pkg{i}/coverage.xml", i) for i in range(NAMED_FILES + 2))
    step = _fired(replace(FRESH, coverage_reports=reports))["coverage_found"]
    assert step.title == f"Add the {NAMED_FILES + 2} coverage reports found on disk"
    assert step.command == "repowise coverage add"
    assert len(step.details) == NAMED_FILES


def test_sync_hook_shadowed_surfaces_explanation() -> None:
    reason = "post-commit hook is in .git/hooks but core.hooksPath is .githooks; run 'repowise hook install'"
    facts = replace(FRESH, sync_hook_shadowed=reason)
    fired = _fired(facts)
    sync = fired["sync_hook_missing"]
    assert ("hook status", reason) in [(w.label, w.value) for w in sync.why]
    assert sync.impact == "A hook was installed in .git/hooks, but it is not the one git runs."


# -- the one onboarding step ----------------------------------------------------


@pytest.mark.parametrize(
    ("scope", "calls", "stage", "command"),
    [
        ({"content_provenance": "template"}, 0, "connect_agent", "repowise agents add"),
        ({"content_provenance": "model"}, None, "connect_agent", "repowise agents add"),
        ({"content_provenance": "none"}, 1, "build_docs", "repowise update --full"),
        (
            {"content_provenance": "unknown", "run_mode": "fast"},
            1,
            "build_docs",
            "repowise update --full",
        ),
        ({"content_provenance": "template"}, 1, "write_docs", "repowise generate --dry-run"),
        ({"content_provenance": "model"}, 1, "explore", "repowise next"),
        (None, 4, "explore", "repowise next"),
    ],
)
def test_onboarding_step_is_the_first_layer_not_reached(scope, calls, stage, command):
    from repowise.core.analysis.actions.setup import onboarding_step

    step = onboarding_step(scope, calls)
    assert (step.stage, step.command) == (stage, command)
    assert step.title and step.impact


def test_a_connected_agent_that_has_not_called_is_asked_not_connected_again():
    from repowise.core.analysis.actions.setup import onboarding_step

    scope = {"content_provenance": "template"}
    step = onboarding_step(scope, 0, connected=("Claude Code", "VS Code"))
    assert step.stage == "connect_agent" and step.command == ""
    assert step.title == "Ask your agent about this repo"
    assert "Claude Code, VS Code" in step.impact and "Restart them" in step.impact
    assert "Restart it" in onboarding_step(scope, 0, connected=("Codex CLI",)).impact
    # Once it has called, the connected agents no longer matter.
    assert onboarding_step(scope, 1, connected=("Claude Code",)).stage == "write_docs"


def test_priced_docs_move_the_step_on_to_the_ranked_list():
    from repowise.core.analysis.actions.setup import onboarding_step

    scope = {"content_provenance": "template"}
    assert onboarding_step(scope, 1, docs_priced=True).stage == "explore"
    # Pricing never skips connecting an agent or building an Index only repo's pages.
    assert onboarding_step(scope, 0, docs_priced=True).stage == "connect_agent"
    assert (
        onboarding_step({"content_provenance": "none"}, 1, docs_priced=True).stage == "build_docs"
    )


def test_onboarding_step_at_reads_the_call_ledger(monkeypatch, tmp_path):
    from types import SimpleNamespace

    import repowise.core.index_scope as index_scope
    import repowise.core.savings.service as service
    from repowise.core.analysis.actions.setup import onboarding_step_at

    monkeypatch.setattr(
        index_scope, "load_index_scope", lambda root: {"content_provenance": "template"}
    )
    monkeypatch.setattr(service, "load_agent_usage", lambda root: None)
    assert onboarding_step_at(tmp_path).stage == "connect_agent"
    monkeypatch.setattr(
        service,
        "load_agent_usage",
        lambda root: {"claude-code": SimpleNamespace(calls=3, first="2026-12-01T10:00:00Z")},
    )
    assert onboarding_step_at(tmp_path).stage == "write_docs"
    from repowise.core.setup_state import record_docs_priced

    (tmp_path / ".repowise").mkdir()
    record_docs_priced(tmp_path)
    assert onboarding_step_at(tmp_path).stage == "explore"


def test_writing_the_docs_is_not_a_setup_step_to_lead_with(tmp_path, monkeypatch):
    """A keyless index with an agent connected has no onboarding step left: docs are optional."""
    import repowise.core.index_scope as index_scope
    from repowise.core.analysis.actions.setup import counted_stage, view_onboarding

    monkeypatch.setattr(
        index_scope, "load_index_scope", lambda root: {"content_provenance": "template"}
    )
    view = {"setup": {"agent_calls": 3}, "horizons": {}}
    assert view_onboarding(view, tmp_path) is None
    assert not counted_stage("write_docs") and not counted_stage("explore")
    assert counted_stage("connect_agent") and counted_stage("build_docs")


def test_a_missing_sync_hook_leads_before_the_docs_step():
    """Sync comes before docs on the ladder: the ranked list, which opens with it, leads."""
    from repowise.core.analysis.actions.setup import onboarding_step

    scope = {"content_provenance": "template"}
    assert onboarding_step(scope, 1, sync_missing=True).stage == "explore"
    assert onboarding_step(scope, 1).stage == "write_docs"
    # Connecting an agent still comes first.
    assert onboarding_step(scope, 0, sync_missing=True).stage == "connect_agent"


def test_decisions_step_is_done_once_discover_ran_until_more_records_appear():
    """The pass cannot see "left as background", so running the prompt ends the step."""
    ran = replace(FRESH, ran={"decisions_unchecked": 24})
    assert "decisions_unchecked" not in _fired(ran)
    # Records the agent settled lower the count: still done.
    assert "decisions_unchecked" not in _fired(replace(ran, background_records=10))
    # More records than it saw bring the row back.
    assert "decisions_unchecked" in _fired(replace(ran, background_records=30))


def test_settings_step_is_done_once_listed_until_a_new_setting_is_suggested():
    facts = replace(FRESH, synced_commits=SYNCED_COMMITS_UNLOCK, suggested_settings=("a.b", "c.d"))
    assert "settings_suggested" in _fired(facts)
    listed = replace(facts, ran={"settings_suggested": ["a.b", "c.d"]})
    assert "settings_suggested" not in _fired(listed)
    assert "settings_suggested" not in _fired(replace(listed, suggested_settings=("a.b",)))
    assert "settings_suggested" in _fired(replace(listed, suggested_settings=("a.b", "e.f")))


def test_steps_the_pass_ran_let_setup_complete(tmp_path):
    from repowise.core.setup_state import record_step_ran, steps_ran

    (tmp_path / ".repowise").mkdir()
    record_step_ran(tmp_path, "decisions_unchecked", 24)
    record_step_ran(tmp_path, "settings_suggested", ["a.b"])
    assert steps_ran(tmp_path) == {"decisions_unchecked": 24, "settings_suggested": ["a.b"]}
    # Every other step done: only the unobservable decisions row was left.
    facts = replace(
        FRESH,
        sync_hook=True,
        coverage_ingested=True,
        runtime_stored=True,
        ran=steps_ran(tmp_path),
    )
    view = rank_actions(
        {**rule_actions(RepoFacts(anchor=None)), "actions": []}, now=NOW, setup=facts
    )
    assert view["setup"]["open"] == 0 and view["setup"]["completed"] is True


def _plugin(
    entry_id: str, state: str, evidence: str, *, missing=(), next_command=None
) -> CatalogRow:
    item = catalog_entry(entry_id)
    return CatalogRow(
        item,
        state,
        Signal(entry_id, "test", evidence),
        missing=tuple(missing),
        next_command=next_command,
    )


_SENTRY = _plugin(
    "sentry",
    "not_installed",
    "sentry-sdk in requirements.txt",
    next_command="repowise plugins add sentry",
)
_OTEL = _plugin("opentelemetry", "not_synced", "opentelemetry-sdk in go.mod")
_POSTGRES = _plugin(
    "postgres",
    "needs_settings",
    "psycopg in requirements.txt",
    missing=(
        {
            "key": "REPOWISE_PLUGIN_POSTGRES_URL",
            "env": "REPOWISE_PLUGIN_POSTGRES_URL",
            "fix": "export REPOWISE_PLUGIN_POSTGRES_URL=<value>",
        },
    ),
)
_FORGE = _plugin(
    "forge",
    "not_synced",
    "remote on github.com",
    next_command="repowise sources sync --source forge",
)


def test_each_suggested_plugin_is_its_own_row_at_its_first_step() -> None:
    facts = replace(FRESH, plugins=(_SENTRY, _OTEL, _POSTGRES, _FORGE))
    rows = rules.plugin_suggested(facts).actions
    # Catalog order; one error tracker, Sentry over OpenTelemetry.
    assert [r.plugin for r in rows] == ["sentry", "postgres", "forge"]
    assert len({r.action_id for r in rows}) == 3
    sentry, postgres, forge = rows
    # The web still finds the error tracker by this title.
    assert sentry.title == "Connect production errors from Sentry"
    assert sentry.impact.startswith("Found sentry-sdk in requirements.txt. Connected, each")
    assert "REPOWISE_PLUGIN_SENTRY_BASE_URL" in sentry.impact
    assert sentry.command == "repowise plugins add sentry"
    clis = [c.cli for c in sentry.commands]
    assert clis[0] == "repowise plugins add sentry"
    assert clis[-1] == "repowise sources sync --source sentry"
    # The secret only the person has comes after the settings an agent can set.
    assert clis[-2] == "repowise config set-secret REPOWISE_PLUGIN_SENTRY_TOKEN"
    assert "repowise config set plugins.sentry.org '<value>'" in clis
    assert sentry.done_when == "A production error run is stored."
    assert postgres.title == "Connect Postgres"
    assert postgres.command == "export REPOWISE_PLUGIN_POSTGRES_URL=<value>"
    assert "repowise config set-secret" in postgres.impact
    assert forge.command == "repowise sources sync --source forge"
    assert [c.cli for c in forge.commands] == ["repowise sources sync --source forge"]
    for row in rows:
        assert row.as_dict()["plugin"] == row.plugin
        assert row.tier == "improve_signal" and row.command


def test_opentelemetry_alone_offers_its_collector_steps() -> None:
    (row,) = rules.plugin_suggested(replace(FRESH, plugins=(_OTEL,))).actions
    assert row.title == "Connect production errors from OpenTelemetry"
    assert row.command == "repowise evidence setup"
    assert [c.cli for c in row.commands] == ["repowise evidence setup --format json"]


def test_a_stored_error_run_ends_the_error_tracker_rows() -> None:
    facts = replace(FRESH, errors_stored=True, plugins=(_SENTRY, _OTEL, _FORGE))
    assert [r.plugin for r in rules.plugin_suggested(facts).actions] == ["forge"]


def test_synced_and_inapplicable_plugins_have_no_row() -> None:
    done = _plugin("forge", "synced", "remote on github.com")
    elsewhere = _plugin("postgres", "not_applicable", "psycopg in requirements.txt")
    outcome = rules.plugin_suggested(replace(FRESH, plugins=(done, elsewhere)))
    assert outcome.status == "evaluated" and outcome.actions == ()


def test_unread_plugin_facts_are_unavailable() -> None:
    unread = replace(FRESH, plugins=None, unavailable={"plugins": "Could not be read."})
    assert rules.plugin_suggested(unread).status == "unavailable"


def test_a_source_a_plugin_row_walks_is_not_listed_again_as_unsynced() -> None:
    facts = replace(FRESH, plugins=(_FORGE,), unsynced_sources=("forge", "custom"))
    (row,) = rules.sources_unsynced(facts).actions
    assert row.title == "Sync the `custom` source"
    alone = replace(FRESH, plugins=(_FORGE,), unsynced_sources=("forge",))
    assert rules.sources_unsynced(alone).actions == ()


def test_a_dismissed_plugin_row_hides_only_itself() -> None:
    facts = replace(FRESH, plugins=(_SENTRY, _FORGE))
    sentry = rules.plugin_suggested(facts).actions[0]
    states = {sentry.action_id: ActionStateRecord("dismissed", sentry.fingerprint)}
    view = rank_actions(rule_actions(RepoFacts(anchor=None)), states, now=NOW, setup=facts)
    shown = [a["plugin"] for a in view["horizons"]["week"]["actions"] if a["plugin"]]
    assert shown == ["forge"]
    # A step done changes the row: installed, it asks for its settings and shows again.
    moved = replace(
        _SENTRY,
        state="needs_settings",
        missing=(
            {"key": "plugins.sentry.org", "fix": "repowise config set plugins.sentry.org <value>"},
        ),
    )
    assert rules.plugin_suggested(replace(facts, plugins=(moved,))).actions[0].fingerprint != (
        sentry.fingerprint
    )


def test_the_evidence_step_no_longer_carries_the_error_tracker() -> None:
    for runtime_stored in (True, False):
        quiet = replace(FRESH, runtime_stored=runtime_stored, evidence_files=(), plugins=(_SENTRY,))
        assert rules.evidence_found(quiet).actions == ()


#: Every fact read, and every step done: what a finished setup reads.
DONE = replace(
    FRESH, sync_hook=True, coverage_ingested=True, runtime_stored=True, background_records=0
)


def test_rungs_done_are_sticky_and_a_step_on_a_done_rung_stays_quiet() -> None:
    ruled = rule_actions(RepoFacts(anchor=None))
    # Rungs with no step on a read that saw every fact join at once; open ones wait.
    first = rank_actions(ruled, {}, now=NOW, setup=FRESH)["setup"]
    assert first["rungs_done"] == [2, 3, 6] and first["completed"] is False
    # A read with a fact unavailable adds none, and keeps the ones stored.
    unread = replace(FRESH, rungs_done=frozenset({2, 3, 6}), background_records=None)
    assert rank_actions(ruled, {}, now=NOW, setup=unread)["setup"]["rungs_done"] == [2, 3, 6]
    # A depth row on a rung done already does not reopen setup.
    later = replace(
        DONE, claude_code_calls=AGENT_CALLS_UNLOCK, rungs_done=frozenset(RUNGS.values())
    )
    block = rank_actions(ruled, {}, now=NOW, setup=later)["setup"]
    assert block["open"] == 0 and block["completed"] is True and block["offer"] is None


def test_a_finished_setup_from_before_rungs_is_offered_again_for_the_running_system() -> None:
    from repowise.core.analysis.actions.setup import LEGACY_RUNGS_DONE, stored_rungs_done

    legacy = stored_rungs_done({"completed": True})
    assert legacy == LEGACY_RUNGS_DONE and 5 not in legacy
    assert stored_rungs_done({}) == frozenset()
    assert stored_rungs_done({"completed": True, "rungs_done": [1, 5]}) == {1, 5}

    ruled = rule_actions(RepoFacts(anchor=None))
    # A rung-5 row open (an error tracker in the code): the pass is offered once more.
    errors = replace(
        DONE,
        runtime_stored=False,
        evidence_files=(FoundFile(".benchmarks/x.json", 1, "pytest-benchmark"),),
        rungs_done=legacy,
    )
    block = rank_actions(ruled, {}, now=NOW, setup=errors)["setup"]
    assert block["completed"] is False and block["offer"] == "finish_setup"
    assert 5 not in block["rungs_done"]
    # Declined before: declined still.
    declined = {SETUP_STATE_ID: ActionStateRecord("dismissed", "")}
    block = rank_actions(ruled, declined, now=NOW, setup=errors)["setup"]
    assert block["dismissed"] is True and block["offer"] is None

    # No rung-5 row: still complete, and the running system is marked done.
    block = rank_actions(ruled, {}, now=NOW, setup=replace(DONE, rungs_done=legacy))["setup"]
    assert block["completed"] is True and block["offer"] is None
    assert block["rungs_done"] == sorted(RUNGS.values())


def test_a_snoozed_step_keeps_its_rung_open() -> None:
    ruled = rule_actions(RepoFacts(anchor=None))
    one_left = replace(DONE, sync_hook=False)
    sync = _fired(one_left)["sync_hook_missing"]
    until = datetime(2026, 12, 3, tzinfo=UTC)
    snoozed = ActionStateRecord("snoozed", sync.fingerprint, until=until)
    block = rank_actions(ruled, {sync.action_id: snoozed}, now=NOW, setup=one_left)["setup"]
    assert 1 not in block["rungs_done"] and block["completed"] is False


@pytest.mark.parametrize(
    ("calls", "configured", "state"),
    [(3, ("Claude Code",), "called"), (0, ("Claude Code",), "configured"), (0, (), "none")],
)
def test_the_agent_fact(calls: int, configured: tuple[str, ...], state: str) -> None:
    from repowise.core.analysis.actions.setup import agent_fact

    facts = replace(FRESH, agent_calls=calls, configured_agents=configured)
    assert agent_fact(facts) == {
        "state": state,
        "first_call_at": FRESH.first_call_at,
        "configured": list(configured),
    }
    block = rank_actions(rule_actions(RepoFacts(anchor=None)), {}, now=NOW, setup=facts)["setup"]
    assert block["agent"]["state"] == state


def test_the_onboarding_step_reads_the_views_agent_fact(tmp_path) -> None:
    from repowise.core.analysis.actions.setup import view_onboarding

    view = {"horizons": {}, "setup": {"agent_calls": 0, "agent": {"configured": ["Cursor"]}}}
    step = view_onboarding(view, tmp_path)
    assert step["stage"] == "connect_agent" and step["rung"] == 2
    assert step["command"] is None and "Connected: Cursor." in step["impact"]
    view["setup"]["agent"]["configured"] = []
    assert view_onboarding(view, tmp_path)["command"] == "repowise agents add"


def test_a_rung_whose_rule_could_not_tell_is_not_marked_done() -> None:
    ruled = rule_actions(RepoFacts(anchor=None))
    # The hook could not be read, though every fact readable() checks was.
    unread_hook = replace(DONE, sync_hook=None)
    assert unread_hook.readable
    block = rank_actions(ruled, {}, now=NOW, setup=unread_hook)["setup"]
    assert 1 not in block["rungs_done"] and block["rungs_open"] == []


def test_a_synced_sentry_still_keeps_opentelemetry_off_the_list() -> None:
    synced = _plugin("sentry", "synced", "sentry-sdk in requirements.txt")
    facts = replace(FRESH, plugins=(synced, _OTEL))
    assert rules.plugin_suggested(facts).actions == ()


def test_a_plugin_rows_prompt_lists_every_step_and_asks_for_values() -> None:
    from repowise.core.agent_prompts.setup import render_setup_step

    row = rules.plugin_suggested(replace(FRESH, plugins=(_SENTRY,))).actions[0]
    prompt = render_setup_step(row.as_dict())
    assert "- Install repowise-sentry where repowise runs: `repowise plugins add sentry`" in prompt
    assert "`repowise sources sync --source sentry`" in prompt
    assert "never make one up" in prompt


def test_plugin_rows_keep_catalog_order_once_ranked() -> None:
    facts = replace(FRESH, plugins=(_SENTRY, _POSTGRES, _FORGE))
    view = rank_actions(rule_actions(RepoFacts(anchor=None)), {}, now=NOW, setup=facts)
    rows = view["horizons"]["week"]["actions"]
    assert [a["plugin"] for a in rows if a["plugin"]] == ["sentry", "postgres", "forge"]


def test_the_running_system_is_done_once_connected_not_while_nothing_asks() -> None:
    ruled = rule_actions(RepoFacts(anchor=None))
    # Finished with nothing connected and no running-system step: complete, rung 5 open.
    quiet = replace(DONE, runtime_stored=False, evidence_files=(), source_synced=False)
    block = rank_actions(ruled, {}, now=NOW, setup=quiet)["setup"]
    assert block["completed"] is True and 5 not in block["rungs_done"]
    # A plugin source configured later: its step offers the pass once.
    later = replace(quiet, unsynced_sources=("errors",), rungs_done=frozenset(block["rungs_done"]))
    block = rank_actions(ruled, {}, now=NOW, setup=later)["setup"]
    assert block["completed"] is False and block["offer"] == "finish_setup"
    # A synced source (or an evidence run) is what marks it done, and done stays done.
    synced = replace(quiet, source_synced=True)
    assert 5 in rank_actions(ruled, {}, now=NOW, setup=synced)["setup"]["rungs_done"]
    kept = replace(quiet, rungs_done=frozenset(RUNGS.values()))
    assert 5 in rank_actions(ruled, {}, now=NOW, setup=kept)["setup"]["rungs_done"]


def test_a_reached_rung_with_a_step_open_now_is_not_counted_done() -> None:
    from repowise.core.analysis.actions.setup import setup_block

    # Coverage did not apply under 20 production files, so rung 4 was reached;
    # past 20 its step opens. It shows quietly (no new offer) but is not done.
    week = {"week": {"by_tier": {"improve_signal": 1}}}
    reached = replace(DONE, rungs_done=frozenset({1, 2, 3, 4, 6, 7}))
    block = setup_block(week, reached, False, pending_rungs=[4])
    assert block["rungs_open"] == [4]
    assert 4 not in block["rungs_done"] and 4 in block["rungs_reached"]
    assert block["completed"] is True and block["offer"] is None


def test_the_agent_rung_is_done_only_after_the_first_call() -> None:
    from repowise.core.analysis.actions.setup import setup_block

    none = replace(DONE, agent_calls=0, claude_code_calls=0, first_call_at=None)
    block = setup_block({}, none, False)
    assert RUNGS["agent"] not in block["rungs_done"]
    assert block["agent"]["state"] == "none"
    assert RUNGS["agent"] in setup_block({}, DONE, False)["rungs_done"]


@pytest.mark.parametrize(
    ("missing", "says"),
    [
        (
            [{"key": "REPOWISE_PLUGIN_FORGE_TOKEN", "fix": "x"}],
            "It still needs REPOWISE_PLUGIN_FORGE_TOKEN, a secret only the person has",
        ),
        (
            [
                {"key": "plugins.postgres.schema", "fix": "x"},
                {"key": "REPOWISE_PLUGIN_POSTGRES_URL", "fix": "y"},
            ],
            "It still needs plugins.postgres.schema. It also needs REPOWISE_PLUGIN_POSTGRES_URL, a secret",
        ),
    ],
)
def test_a_plugin_row_names_each_missing_setting_once(missing, says) -> None:
    row = _plugin("forge", "needs_settings", "remote on github.com", missing=missing)
    impact = rules.plugin_suggested(replace(FRESH, plugins=(row,))).actions[0].impact
    assert says in impact
    for m in missing:
        assert impact.count(m["key"]) == 1


def test_the_setup_count_is_rungs_with_a_row_and_the_agent_until_it_calls() -> None:
    from repowise.core.analysis.actions.setup import ladder_left

    # Rows on rungs 1, 5 and 5, a depth row, no call: four rows, three rungs.
    assert ladder_left({1, 5, 7}, agent_called=False) == [1, 2, 5]
    assert ladder_left({1, 5, 7}, agent_called=True) == [1, 5]
    assert ladder_left(set(), agent_called=True) == []


def test_a_keyless_setup_leaves_no_step_on_the_ladder() -> None:
    """No model at all, and the docs offer unpriced: both optional, so nothing is left."""
    shown = {RULE_RUNG["provider_none"], STAGE_RUNG["write_docs"]}
    assert ladder_left(shown, agent_called=True) == []
    # None of the model rows is a step: a keyless index has nothing left.
    model_rows = {RULE_RUNG[r] for r in ("docs_model_ready", "provider_missing", "provider_none")}
    assert ladder_left(model_rows, agent_called=True) == []


def _ranked_rung5(facts: SetupFacts, *stored: str) -> list[tuple[str, str | None]]:
    """Rung 5's rows as ``(rule, plugin)`` in ranked order, with a stored row
    for each rule in *stored*, worded as the setup rows are (low, S, high)."""
    ruled = rule_actions(RepoFacts(anchor=None))
    for rule in stored:
        row = rules._row(
            rule, title=rule, impact="", why=(), surface="performance",
            done_when="", command="repowise evidence setup", marks=(rule,),
        )  # fmt: skip
        ruled["actions"].append((0.0, row.as_dict()))
    rows = rank_actions(ruled, {}, now=NOW, setup=facts, keep_setup=True)
    week = rows["horizons"]["week"]["actions"]
    return [(a["rule"], a["plugin"]) for a in week if a["rung"] == RUNGS["running_system"]]


def test_rung_five_leads_with_the_plugins_and_profiles_a_run_last() -> None:
    # Error tracker, database, issue tracker, then the generic profiling ask,
    # even past two rows of one rule (the head's per-rule cap is not for setup).
    facts = replace(FRESH, evidence_files=(), plugins=(_SENTRY, _POSTGRES, _FORGE))
    assert _ranked_rung5(facts, "runtime_missing") == [
        ("plugin_suggested", "sentry"),
        ("plugin_suggested", "postgres"),
        ("plugin_suggested", "forge"),
        ("runtime_missing", None),
    ]
    # Profiles on disk lead: they are the running system's data already here.
    found = replace(facts, evidence_files=FRESH.evidence_files)
    assert _ranked_rung5(found)[0] == ("evidence_found", None)


def test_each_plugin_row_carries_its_own_payoff_and_view() -> None:
    facts = replace(FRESH, plugins=(_SENTRY, _POSTGRES, _FORGE))
    view = rank_actions(rule_actions(RepoFacts(anchor=None)), {}, now=NOW, setup=facts)
    rows = {a["plugin"]: a for a in view["horizons"]["week"]["actions"] if a["plugin"]}
    for plugin, row in rows.items():
        item = catalog_entry(plugin)
        assert (row["view"], row["payoff"]) == (item.view, item.payoff)
    assert rows["sentry"]["view"] == rows["postgres"]["view"] == "repo.production"
    # Issue history is not production data: it lands where commits are marked fixes.
    assert rows["forge"]["view"] == catalog_entry("linear").view == "repo.commits"
    assert len({r["payoff"] for r in rows.values()}) == 3
