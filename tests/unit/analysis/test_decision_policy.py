"""Resolution, presets, and persistence of the decision capture policy."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path

import pytest
import yaml

from repowise.core.analysis.decisions.policy import (
    CAPTURE_SOURCE_KEYS,
    INDEX_SOURCE_KEYS,
    PRESET_NAMES,
    SOURCE_SPECS,
    DiscoveryBudget,
    preset_policy,
    resolve_policy,
)
from repowise.core.analysis.decisions.policy_store import (
    PolicyConflictError,
    load_policy,
    policy_etag,
    write_policy,
)
from repowise.core.analysis.decisions.provenance import RETIRED_SOURCES
from repowise.core.repo_config import load_repo_config


def _write_config(repo: Path, text: str) -> None:
    cfg_dir = repo / ".repowise"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "config.yaml").write_text(text, encoding="utf-8")


# ---------------------------------------------------------------------------
# Resolution
# ---------------------------------------------------------------------------


# Sources that shipped off: an upgrade must not switch them on.
_OFF_BY_DEFAULT = frozenset(spec.key for spec in SOURCE_SPECS if not spec.default_enabled)


@pytest.mark.parametrize("config", [None, {}, {"decisions": {}}, {"decisions": None}])
def test_absent_config_resolves_to_prior_behaviour(config):
    """A repo indexed before the policy existed must not change on upgrade."""
    policy = resolve_policy(config).policy

    assert policy.enabled is True
    assert policy.llm is True
    legacy = [key for key in CAPTURE_SOURCE_KEYS if key not in _OFF_BY_DEFAULT]
    assert all(policy.source_enabled(key) for key in legacy)
    assert all(policy.llm_allowed(key) for key in legacy if key != "conventions")
    # A source added after this config shape existed is off until asked for:
    # an upgrade must not start capture nobody enabled.
    assert policy.source_enabled("session_discovery") is False
    assert policy.source_enabled("conventions") is False
    assert policy.preset_name() == "default"


def test_legacy_session_mining_false_disables_the_session_source():
    policy = resolve_policy({"decisions": {"session_mining": False}}).policy

    assert policy.source_enabled("session") is False
    assert policy.source_enabled("adr") is True


def test_legacy_session_mining_is_reported_not_swallowed():
    resolution = resolve_policy({"decisions": {"session_mining": True}})

    assert resolution.legacy_keys == ("session_mining",)


def test_legacy_session_mining_true_still_enables_an_off_by_default_lane():
    """`session` ships off, so a config that says on must still read as on."""
    policy = resolve_policy({"decisions": {"session_mining": True}}).policy

    assert policy.source_enabled("session") is True


def test_legacy_session_mining_defers_only_to_a_stated_source_enabled():
    """`{"llm": false}` configures the source without saying whether it runs."""
    policy = resolve_policy(
        {"decisions": {"session_mining": True, "sources": {"session": {"llm": False}}}}
    ).policy

    assert policy.source_enabled("session") is True
    assert policy.llm_allowed("session") is False


def test_legacy_session_mining_off_cannot_be_widened_by_a_source_key():
    """The kill switch wins. Widening past it would start reading transcripts
    on a config that had switched them off."""
    policy = resolve_policy(
        {"decisions": {"session_mining": False, "sources": {"session": True}}}
    ).policy

    assert policy.source_enabled("session") is False


def test_a_source_key_can_still_narrow_past_legacy_session_mining():
    policy = resolve_policy(
        {"decisions": {"session_mining": True, "sources": {"session": False}}}
    ).policy

    assert policy.source_enabled("session") is False


def test_legacy_bool_sources_resolve_unchanged():
    policy = resolve_policy({"decisions": {"sources": {"comment": False, "pr": False}}}).policy

    assert policy.source_enabled("comment") is False
    assert policy.source_enabled("pr") is False
    assert policy.source_enabled("adr") is True


@pytest.mark.parametrize("retired", RETIRED_SOURCES)
def test_retired_source_keys_say_retired_not_unknown(retired):
    """These were documented switches. "Unknown" reads as the user's typo."""
    resolution = resolve_policy({"decisions": {"sources": {retired: False}}})

    assert any(retired in w and "retired" in w for w in resolution.warnings)
    assert not any("Unknown decision source" in w for w in resolution.warnings)
    assert all(
        resolution.policy.source_enabled(key)
        for key in CAPTURE_SOURCE_KEYS
        if key not in _OFF_BY_DEFAULT
    )


@pytest.mark.parametrize(
    "config",
    [
        {"decisions": "nope"},
        {"decisions": {"sources": "nope"}},
        {"decisions": {"enabled": "yes"}},
        {"decisions": {"llm": 1}},
        {"decisions": {"sources": {"adr": "yes"}}},
        {"decisions": {"preset": "aggressive"}},
        {"decisions": {"nonsense": True}},
    ],
)
def test_malformed_config_warns_and_falls_back(config):
    """Never silently discarded: a typo that reads as a working switch is worse
    than a loud one."""
    resolution = resolve_policy(config)

    assert resolution.warnings
    assert resolution.policy.source_enabled("adr") is True


def test_unknown_per_source_key_warns():
    resolution = resolve_policy({"decisions": {"sources": {"adr": {"enabled": True, "wat": 1}}}})

    assert any("wat" in w for w in resolution.warnings)


def test_global_llm_off_stops_every_model_stage():
    policy = resolve_policy({"decisions": {"llm": False}}).policy

    assert policy.any_llm_allowed() is False
    assert all(not policy.llm_allowed(key) for key in CAPTURE_SOURCE_KEYS)
    # Deterministic capture survives.
    assert policy.source_enabled("adr") is True
    assert policy.enabled_index_sources() == ("inline_marker", "adr")


def test_per_source_llm_off_leaves_other_sources_alone():
    policy = resolve_policy({"decisions": {"sources": {"adr": {"enabled": True, "llm": False}}}}).policy

    assert policy.llm_allowed("adr") is False
    assert policy.llm_allowed("pr") is True
    assert policy.source_enabled("adr") is True


def test_global_off_disables_capture_but_not_manual_entry():
    policy = resolve_policy({"decisions": {"enabled": False}}).policy

    assert all(not policy.source_enabled(key) for key in CAPTURE_SOURCE_KEYS)
    assert policy.source_enabled("cli") is True
    assert policy.enabled_index_sources() == ()


def test_llm_only_source_is_dropped_from_the_index_run_when_the_model_is_off():
    """It would run, call nothing and return zero, which reads as an empty repo."""
    policy = resolve_policy({"decisions": {"llm": False}}).policy

    assert "pr" not in policy.enabled_index_sources()
    assert "git_archaeology" not in policy.enabled_index_sources()


def test_unknown_source_is_never_enabled():
    policy = resolve_policy(None).policy

    assert policy.source_enabled("code_comment") is False
    assert policy.llm_allowed("code_comment") is False


# ---------------------------------------------------------------------------
# Presets and runtime status
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", PRESET_NAMES)
def test_every_preset_round_trips_to_its_own_name(name):
    assert preset_policy(name).preset_name() == name


def test_unknown_preset_raises():
    with pytest.raises(ValueError, match="Unknown preset"):
        preset_policy("aggressive")


def test_off_preset_keeps_manual_entry_and_stops_everything_else():
    policy = preset_policy("off")

    assert policy.source_enabled("cli") is True
    assert policy.any_llm_allowed() is False
    assert policy.enabled_index_sources() == ()


def test_local_only_preset_makes_no_model_calls():
    policy = preset_policy("local_only")

    assert policy.any_llm_allowed() is False
    assert policy.source_enabled("session") is True
    assert policy.source_enabled("inline_marker") is True


def test_custom_policy_reports_custom():
    policy = preset_policy("full").with_source("adr", enabled=False)

    assert policy.preset_name() == "custom"


def test_runtime_names_a_reason_for_every_source():
    runtime = preset_policy("full").runtime(provider_available=False)

    assert {rt.key for rt in runtime} == {spec.key for spec in SOURCE_SPECS}
    assert all(rt.reason for rt in runtime)


def test_missing_provider_degrades_rather_than_fails():
    by_key = {
        rt.key: rt for rt in preset_policy("full").runtime(provider_available=False)
    }

    # An LLM-only source is skipped, not failed.
    assert by_key["pr"].status == "skipped_no_provider"
    # A hybrid source keeps its deterministic stage.
    assert by_key["adr"].status == "deterministic_only"
    assert by_key["cli"].status == "always_on"


def test_llm_off_status_says_skipped_not_failed():
    by_key = {
        rt.key: rt
        for rt in preset_policy("full").with_llm(False).runtime(provider_available=True)
    }

    assert "off" in by_key["pr"].reason.lower()
    assert by_key["adr"].status == "deterministic_only"


def test_authority_routes_cannot_be_switched_off():
    with pytest.raises(ValueError, match="authority route"):
        preset_policy("full").with_source("cli", enabled=False)


def test_with_source_rejects_unknown_keys():
    with pytest.raises(ValueError, match="Unknown decision source"):
        preset_policy("full").with_source("code_comment", enabled=False)


# ---------------------------------------------------------------------------
# Persistence
# ---------------------------------------------------------------------------


def test_write_preserves_unrelated_config_keys(tmp_path):
    _write_config(tmp_path, "provider: anthropic\nmodel: claude-x\ncoverage:\n  path: cov.xml\n")

    write_policy(tmp_path, preset_policy("local_only"))

    cfg = load_repo_config(tmp_path)
    assert cfg["provider"] == "anthropic"
    assert cfg["coverage"] == {"path": "cov.xml"}
    assert cfg["decisions"]["llm"] is False


def test_write_round_trips_through_resolution(tmp_path):
    policy = preset_policy("full").with_source("comment", enabled=False, llm=False)

    write_policy(tmp_path, policy)

    assert load_policy(tmp_path).policy == policy


def test_write_replaces_the_legacy_session_mining_key(tmp_path):
    _write_config(tmp_path, "decisions:\n  session_mining: false\n")

    write_policy(tmp_path, load_policy(tmp_path).policy)

    raw = yaml.safe_load((tmp_path / ".repowise" / "config.yaml").read_text(encoding="utf-8"))
    assert "session_mining" not in raw["decisions"]
    assert raw["decisions"]["sources"]["session"] is False


def test_stale_etag_conflicts_and_writes_nothing(tmp_path):
    write_policy(tmp_path, preset_policy("full"))
    stale = policy_etag(preset_policy("local_only"))
    before = (tmp_path / ".repowise" / "config.yaml").read_bytes()

    with pytest.raises(PolicyConflictError):
        write_policy(tmp_path, preset_policy("off"), expected_etag=stale)

    assert (tmp_path / ".repowise" / "config.yaml").read_bytes() == before


def test_matching_etag_writes(tmp_path):
    resolution = write_policy(tmp_path, preset_policy("full"))

    write_policy(tmp_path, preset_policy("off"), expected_etag=policy_etag(resolution.policy))

    assert load_policy(tmp_path).policy.enabled is False


def test_etag_changes_with_the_policy():
    assert policy_etag(preset_policy("full")) != policy_etag(preset_policy("off"))
    assert policy_etag(preset_policy("full")) == policy_etag(preset_policy("full"))


def test_a_write_that_dies_before_serializing_leaves_the_config_untouched(tmp_path, monkeypatch):
    _write_config(tmp_path, "provider: anthropic\n")
    original = (tmp_path / ".repowise" / "config.yaml").read_bytes()

    def _boom(*_args, **_kwargs):
        raise RuntimeError("serializer died")

    monkeypatch.setattr("yaml.dump", _boom)
    with pytest.raises(RuntimeError):
        write_policy(tmp_path, preset_policy("off"))

    assert (tmp_path / ".repowise" / "config.yaml").read_bytes() == original
    assert not list((tmp_path / ".repowise").glob(".config.*.tmp"))


def test_a_write_that_dies_mid_flight_leaves_the_config_untouched(tmp_path, monkeypatch):
    """The case the temp file exists for: the failure lands after mkstemp.

    Patching yaml.dump alone never reaches that code, because serialization
    happens before the temp file is opened.
    """
    import os

    _write_config(tmp_path, "provider: anthropic\n")
    original = (tmp_path / ".repowise" / "config.yaml").read_bytes()

    def _boom(*_args, **_kwargs):
        raise OSError("disk went away")

    monkeypatch.setattr(os, "replace", _boom)
    with pytest.raises(OSError):
        write_policy(tmp_path, preset_policy("off"))

    assert (tmp_path / ".repowise" / "config.yaml").read_bytes() == original
    assert not list((tmp_path / ".repowise").glob(".config.*.tmp"))


def test_a_broken_config_file_raises_rather_than_resolving_to_defaults(tmp_path):
    """A malformed decisions block is a warning; a malformed file is an error."""
    from repowise.core.repo_config import RepoConfigError

    _write_config(tmp_path, "decisions:\n\tsources: {}\n")

    with pytest.raises(RepoConfigError):
        load_policy(tmp_path)


# ---------------------------------------------------------------------------
# Broad session discovery: opt-in, and its budget
# ---------------------------------------------------------------------------


def test_discovery_is_off_by_default_and_on_in_the_discovery_presets():
    assert preset_policy("default").source_enabled("session_discovery") is False
    assert preset_policy("off").source_enabled("session_discovery") is False
    assert preset_policy("local_only").llm_allowed("session_discovery") is False
    assert preset_policy("balanced").llm_allowed("session_discovery") is True
    assert preset_policy("full").llm_allowed("session_discovery") is True


def test_session_is_off_in_the_default_preset_only():
    """`default` is the one preset that drops the lane."""
    assert preset_policy("default").source_enabled("session") is False
    assert resolve_policy(None).policy.source_enabled("session") is False
    # `local_only` is the preset for a machine with no key, where the
    # transcript miner is the only lane that produces anything at all;
    # `balanced` needs it to feed discovery; `full` means every source.
    for preset in ("local_only", "balanced", "full"):
        assert preset_policy(preset).source_enabled("session") is True, preset


def test_session_off_by_default_is_still_switchable_back_on():
    """`decision source set session --on` must reach it, config-less."""
    assert resolve_policy(None).policy.with_source("session", enabled=True).source_enabled(
        "session"
    )
    written = resolve_policy({"decisions": {"sources": {"session": True}}}).policy
    assert written.source_enabled("session") is True


@pytest.mark.parametrize("preset", ["local_only", "full", "balanced"])
def test_a_partial_enumeration_does_not_switch_off_a_source_older_than_presets(preset):
    """`session` is missing from a hand-written list because it predates it.

    The absent-means-new rule exists for sources added after the presets. A
    source that shipped on and was later defaulted off is not one of those, and
    reading it that way would drop it from the two presets that name it.
    """
    policy = resolve_policy({"decisions": {"preset": preset, "sources": {"comment": False}}}).policy

    assert policy.source_enabled("session") is True
    # The rule itself still holds for the sources it was written for.
    assert policy.source_enabled("session_discovery") is False


def test_every_default_off_source_is_declared_new_or_deliberately_flipped():
    """Guards `_POST_PRESET_SOURCES`, which a new source must be added to.

    `off` and `full` enrol every machine source automatically, so a source
    added tomorrow joins `full`. If it is not also named here, a config that
    stored `preset: full` with its sources enumerated *before* that source
    existed would silently acquire it — the exact thing the absent-means-new
    rule prevents. The set is hand-maintained because `default_enabled` can no
    longer distinguish "new" from "shipped on and later flipped off"; this
    test is what keeps the two readings in sync.
    """
    from repowise.core.analysis.decisions.policy import _POST_PRESET_SOURCES

    default_off = {spec.key for spec in SOURCE_SPECS if spec.togglable and not spec.default_enabled}

    # `session` is the one deliberate flip: it predates the presets, so it is
    # absent from an old enumeration because it was always there.
    assert default_off - _POST_PRESET_SOURCES == {"session"}
    assert default_off >= _POST_PRESET_SOURCES


def test_a_preset_overriding_the_legacy_key_says_so():
    """Silently discarding a written `true` is what P1f was about."""
    resolution = resolve_policy({"decisions": {"preset": "default", "session_mining": True}})

    assert resolution.policy.source_enabled("session") is False
    assert any("session_mining" in w and "preset" in w for w in resolution.warnings), (
        resolution.warnings
    )


def test_balanced_keeps_the_lane_its_discovery_pass_depends_on():
    """Discovery's queue is filled by the transcript miner; without it the
    switch cannot produce."""
    policy = preset_policy("balanced")

    assert policy.source_enabled("session_discovery") is True
    assert policy.source_enabled("session") is True


def test_a_preset_outranks_the_legacy_session_key():
    """`session_mining` predates presets, so it may narrow one, never widen it."""
    policy = resolve_policy({"decisions": {"preset": "off", "session_mining": True}}).policy

    assert policy.source_enabled("session") is False
    assert policy.sources["session"].enabled is False
    assert policy.preset_name() == "off"


def test_the_legacy_default_is_not_the_full_preset():
    """Reusing ``full`` here is how a new source switches itself on everywhere."""
    assert resolve_policy(None).policy != preset_policy("full")


def test_discovery_has_no_deterministic_stage_so_llm_off_disables_it():
    policy = preset_policy("balanced").with_llm(False)
    runtime = {rt.key: rt for rt in policy.runtime(provider_available=True)}

    assert runtime["session_discovery"].status == "disabled"
    assert policy.llm_allowed("session_discovery") is False


def test_discovery_without_a_provider_is_skipped_not_failed():
    runtime = {
        rt.key: rt for rt in preset_policy("balanced").runtime(provider_available=False)
    }
    assert runtime["session_discovery"].status == "skipped_no_provider"


def test_discovery_budget_round_trips_through_the_config_block():
    policy = preset_policy("balanced").with_discovery(max_sessions=4, max_input_tokens=9000)
    block = policy.to_config_block()

    assert block["discovery"] == {"max_sessions": 4, "max_input_tokens": 9000}
    assert resolve_policy({"decisions": block}).policy == policy
    assert policy.preset_name() == "custom"


def test_a_default_budget_is_not_written_back():
    assert "discovery" not in preset_policy("balanced").to_config_block()


@pytest.mark.parametrize(
    "raw",
    [
        {"max_sessions": 0},
        {"max_sessions": 999},
        {"max_input_tokens": 10},
        {"max_input_tokens": 10_000_000},
        {"max_sessions": "twelve"},
        {"max_sessions": True},
    ],
)
def test_out_of_range_budgets_warn_and_fall_back(raw):
    resolution = resolve_policy({"decisions": {"discovery": raw}})

    assert resolution.warnings
    assert resolution.policy.discovery == DiscoveryBudget()


def test_a_non_mapping_discovery_block_warns():
    resolution = resolve_policy({"decisions": {"discovery": "big"}})

    assert any("discovery" in w for w in resolution.warnings)
    assert resolution.policy.discovery == DiscoveryBudget()


def test_with_discovery_rejects_an_out_of_range_value():
    with pytest.raises(ValueError, match="max_sessions"):
        preset_policy("balanced").with_discovery(max_sessions=0)


def test_a_stored_preset_does_not_adopt_a_source_added_after_it_was_written():
    """The upgrade path that `_LEGACY_DEFAULT` alone does not cover.

    `write_policy` stamps `preset:` into every config it writes, alongside a
    `sources:` block enumerating every source that existed then. Resolving the
    preset's *current* membership over that block is how a stored `balanced`
    would silently acquire a model call on upgrade.
    """
    stored = {
        "decisions": {
            "preset": "balanced",
            "enabled": True,
            "llm": True,
            "sources": {
                "inline_marker": True,
                "git_archaeology": True,
                "adr": True,
                "pr": True,
                "comment": False,
                "session": True,
            },
        }
    }
    policy = resolve_policy(stored).policy

    assert policy.source_enabled("session_discovery") is False
    assert policy.llm_allowed("session_discovery") is False
    assert policy.source_enabled("session") is True


def test_a_bare_preset_declaration_still_gets_its_current_membership():
    """No enumeration means no claim about which sources it covered."""
    policy = resolve_policy({"decisions": {"preset": "balanced"}}).policy

    assert policy.llm_allowed("session_discovery") is True


def test_a_preset_written_today_round_trips_with_discovery_on():
    policy = preset_policy("balanced")
    stored = {"decisions": {**policy.to_config_block(), "preset": "balanced"}}

    assert resolve_policy(stored).policy == policy


# ---------------------------------------------------------------------------
# Conventions
# ---------------------------------------------------------------------------


def test_conventions_runs_at_index_time_but_is_off_by_default():
    assert "conventions" in INDEX_SOURCE_KEYS
    policy = preset_policy("default")
    assert policy.source_enabled("conventions") is False
    assert "conventions" not in policy.enabled_index_sources()


def test_full_preset_turns_conventions_on():
    policy = preset_policy("full")
    assert "conventions" in policy.enabled_index_sources()


def test_conventions_runs_with_no_model_once_it_is_switched_on():
    policy = resolve_policy(
        {"decisions": {"llm": False, "sources": {"conventions": True}}}
    ).policy

    assert policy.source_enabled("conventions") is True
    assert policy.llm_allowed("conventions") is False
    assert "conventions" in policy.enabled_index_sources()


# ---------------------------------------------------------------------------
# Agent acceptance
# ---------------------------------------------------------------------------


def test_agent_acceptance_is_on_in_every_preset():
    """Agents accept by default, signed as themselves; a preset is capture only."""
    for name in PRESET_NAMES:
        assert preset_policy(name).agent_acceptance is True


def test_agent_acceptance_is_on_with_no_block():
    assert resolve_policy({}).policy.agent_acceptance is True


@pytest.mark.parametrize("value", ["no", "yes", 0])
def test_a_non_boolean_agent_acceptance_reads_as_off(value):
    """Someone wrote something there; a quoted "no" must not grant."""
    resolution = resolve_policy({"decisions": {"agent_acceptance": value}})

    assert resolution.policy.agent_acceptance is False
    assert any("agent_acceptance" in w for w in resolution.warnings)


def test_an_explicit_off_persists(tmp_path):
    """The block omits a defaulted setting, so off has to be written out or a
    reload would read the default back on."""
    from repowise.core.repo_config import load_repo_config

    write_policy(tmp_path, preset_policy("default").with_agent_acceptance(False))

    assert load_repo_config(tmp_path)["decisions"]["agent_acceptance"] is False
    assert load_policy(tmp_path).policy.agent_acceptance is False


def test_turning_agent_acceptance_back_on_actually_writes_it(tmp_path):
    """A merging write would keep the stored ``false`` and ``--on`` would change
    nothing, so the policy's keys are replaced, not merged."""
    write_policy(tmp_path, preset_policy("default").with_agent_acceptance(False))
    assert load_policy(tmp_path).policy.agent_acceptance is False

    write_policy(tmp_path, load_policy(tmp_path).policy.with_agent_acceptance(True))

    assert load_policy(tmp_path).policy.agent_acceptance is True


def test_a_policy_write_keeps_unrelated_keys_under_decisions(tmp_path):
    """The replace is scoped to the keys the policy owns, not the whole block."""
    from repowise.core.repo_config import load_repo_config, save_repo_config

    write_policy(tmp_path, preset_policy("default"))
    config = load_repo_config(tmp_path)
    config["decisions"]["something_else"] = 7
    save_repo_config(tmp_path, config)

    write_policy(tmp_path, preset_policy("full"))

    assert load_repo_config(tmp_path)["decisions"]["something_else"] == 7


def test_the_agent_switch_does_not_rewrite_the_stored_preset(tmp_path):
    """It is authority, not source membership, so it must not read as `custom`.

    Dropping `preset:` also drops the pinning that keeps a source added in a
    later release switched off, which is a capture change from a switch that
    has nothing to do with capture.
    """
    from repowise.core.repo_config import load_repo_config

    write_policy(tmp_path, preset_policy("balanced"))
    write_policy(tmp_path, load_policy(tmp_path).policy.with_agent_acceptance(False))

    resolved = load_policy(tmp_path).policy
    assert resolved.agent_acceptance is False
    assert resolved.preset_name() == "balanced"
    assert load_repo_config(tmp_path)["decisions"]["preset"] == "balanced"


# ---------------------------------------------------------------------------
# Approval
# ---------------------------------------------------------------------------


def test_approval_is_off_with_no_block_and_in_every_preset():
    assert resolve_policy({}).policy.require_approval is False
    for name in PRESET_NAMES:
        assert preset_policy(name).require_approval is False


def test_a_non_boolean_approval_reads_as_on():
    """Someone asked for a gate; a quoted value must not silently open it."""
    resolution = resolve_policy({"decisions": {"require_approval": "yes"}})

    assert resolution.policy.require_approval is True
    assert any("require_approval" in w for w in resolution.warnings)


def test_approval_round_trips_and_keeps_the_preset(tmp_path):
    from repowise.core.repo_config import load_repo_config

    write_policy(tmp_path, preset_policy("balanced"))
    write_policy(tmp_path, load_policy(tmp_path).policy.with_require_approval(True))

    resolved = load_policy(tmp_path).policy
    assert resolved.require_approval is True
    assert resolved.agent_grants is False
    assert resolved.preset_name() == "balanced"
    assert load_repo_config(tmp_path)["decisions"]["require_approval"] is True

    write_policy(tmp_path, resolved.with_require_approval(False))
    assert load_policy(tmp_path).policy.require_approval is False
    assert "require_approval" not in load_repo_config(tmp_path)["decisions"]


# ---------------------------------------------------------------------------
# Update mining
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "block",
    [None, {}, {"agent_acceptance": False}, {"session_mining": True}, {"harnesses": ["claude_code"]}],
)
def test_update_mining_is_off_where_capture_was_never_chosen(block):
    cfg = {} if block is None else {"decisions": block}

    policy = resolve_policy(cfg).policy

    assert policy.update_mining is False
    assert policy.update_llm is False
    # Init still mines history as before.
    assert policy.llm_allowed("pr") and policy.llm_allowed("git_archaeology")


@pytest.mark.parametrize(
    "block",
    [{"preset": "default"}, {"preset": "off"}, {"sources": {"pr": True}}, {"sources": {}}],
)
def test_a_block_that_chose_capture_keeps_update_mining_on_upgrade(block):
    assert resolve_policy({"decisions": block}).policy.update_mining is True


@pytest.mark.parametrize("value", [True, False])
def test_a_stated_update_mining_wins(value):
    block = {"preset": "full", "sources": {"pr": True}, "update_mining": value}

    assert resolve_policy({"decisions": block}).policy.update_mining is value


def test_a_non_boolean_update_mining_warns_and_falls_back():
    resolution = resolve_policy({"decisions": {"update_mining": "yes"}})

    assert resolution.policy.update_mining is False
    assert any("update_mining" in w for w in resolution.warnings)


def test_update_llm_needs_capture_and_the_model():
    on = resolve_policy({"decisions": {"update_mining": True}}).policy

    assert on.update_llm is True
    assert on.with_llm(False).update_llm is False
    assert on.with_enabled(False).update_llm is False


def test_update_mining_off_round_trips_through_a_written_block(tmp_path):
    """A write enumerates sources, which alone would read back as on."""
    write_policy(tmp_path, resolve_policy({}).policy.with_capture_prompt(False))

    block = load_repo_config(tmp_path)["decisions"]
    assert block["update_mining"] is False
    assert load_policy(tmp_path).policy.update_mining is False


def test_update_mining_survives_a_preset_and_does_not_rename_it(tmp_path):
    write_policy(tmp_path, preset_policy("balanced").with_update_mining(True))

    resolved = load_policy(tmp_path).policy
    assert resolved.update_mining is True
    assert resolved.preset_name() == "balanced"
    assert resolve_policy({}).policy.to_dict()["update_mining"] is False


# ---------------------------------------------------------------------------
# Session start
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("block", [None, {}, {"preset": "full"}, {"sources": {"pr": True}}])
def test_session_start_is_off_unless_asked_for(block):
    cfg = {} if block is None else {"decisions": block}

    assert resolve_policy(cfg).policy.session_start is False


def test_session_start_round_trips_and_keeps_the_preset(tmp_path):
    write_policy(tmp_path, preset_policy("balanced").with_session_start(True))

    resolved = load_policy(tmp_path).policy
    assert resolved.session_start is True
    assert resolved.preset_name() == "balanced"

    write_policy(tmp_path, resolved.with_session_start(False))
    assert load_policy(tmp_path).policy.session_start is False
    assert "session_start" not in load_repo_config(tmp_path)["decisions"]


def test_an_unreadable_session_start_reads_as_off():
    resolution = resolve_policy({"decisions": {"session_start": "yes"}})

    assert resolution.policy.session_start is False
    assert any("session_start" in w for w in resolution.warnings)



def test_upkeep_prompt_is_off_unless_asked_for(tmp_path):
    assert resolve_policy({}).policy.upkeep_prompt is False
    assert resolve_policy({"decisions": {"upkeep_prompt": "yes"}}).policy.upkeep_prompt is False

    write_policy(tmp_path, preset_policy("full").with_upkeep_prompt(True))
    assert load_policy(tmp_path).policy.upkeep_prompt is True
    write_policy(tmp_path, load_policy(tmp_path).policy.with_upkeep_prompt(False))
    assert "upkeep_prompt" not in load_repo_config(tmp_path)["decisions"]


# ---------------------------------------------------------------------------
# decisions.mode: the one switch
# ---------------------------------------------------------------------------


def _mode(block: dict):
    return resolve_policy({"decisions": block}).policy


def test_mode_is_full_when_absent():
    policy = resolve_policy(None).policy

    assert policy.mode == "full"
    assert policy.captures and policy.delivers
    assert policy.commit_prompt and policy.agent_grants


def test_read_only_delivers_and_captures_nothing():
    policy = _mode({"mode": "read_only", "update_mining": True, "sync": True})

    assert policy.delivers
    assert not policy.captures
    assert policy.enabled_index_sources() == ()
    assert not policy.update_llm
    assert not policy.commit_prompt and not policy.agent_grants
    # Pull still runs; nothing goes up.
    assert policy.sync and not policy.sends


def test_off_delivers_nothing_whatever_the_switches_say():
    policy = _mode(
        {
            "mode": "off",
            "capture_prompt": True,
            "upkeep_prompt": True,
            "session_start": True,
            "sync": True,
        }
    )

    assert not policy.delivers and not policy.captures
    assert not policy.commit_prompt
    assert not policy.commit_upkeep
    assert not policy.session_start_on
    assert not policy.sends
    assert policy.enabled_index_sources() == ()


def test_under_read_only_a_stated_switch_wins_over_the_mode_default():
    policy = _mode({"mode": "read_only", "upkeep_prompt": True, "capture_prompt": True})

    assert policy.commit_upkeep
    assert policy.commit_prompt


def test_the_cli_spelling_reads_the_same():
    assert _mode({"mode": "read-only"}).mode == "read_only"


def test_a_bare_yaml_off_reads_as_off():
    """YAML loads an unquoted ``mode: off`` as the boolean false."""
    loaded = yaml.safe_load("decisions:\n  mode: off\n")
    assert loaded["decisions"]["mode"] is False
    assert resolve_policy(loaded).policy.mode == "off"


def test_an_unknown_mode_reads_as_read_only_with_a_warning():
    resolution = resolve_policy({"decisions": {"mode": "of"}})

    assert resolution.policy.mode == "read_only"
    assert any("decisions.mode" in w for w in resolution.warnings)


@pytest.mark.parametrize("mode", ["off", "read_only", "full"])
def test_each_mode_round_trips_through_the_config_block(mode):
    policy = resolve_policy(None).policy.with_mode(mode)
    block = policy.to_config_block()

    assert resolve_policy({"decisions": block}).policy == policy
    # Switches at the mode's default stay out of the block.
    assert "capture_prompt" not in block and "agent_acceptance" not in block
    assert block.get("mode", "full") == mode


def test_setting_a_mode_resets_the_switches_it_governs():
    policy = _mode({"upkeep_prompt": True, "agent_acceptance": False}).with_mode("full")

    assert policy.upkeep_prompt is False
    assert policy.agent_acceptance is True


def test_a_mode_keeps_capture_membership():
    policy = preset_policy("balanced").with_mode("off").with_mode("full")

    assert policy.preset_name() == "balanced"


def test_status_names_the_mode_for_a_source_it_stops(tmp_path: Path):
    runtime = {rt.key: rt for rt in _mode({"mode": "read_only"}).runtime(provider_available=True)}

    assert runtime["adr"].status == "disabled"
    assert "read-only" in runtime["adr"].reason
    assert runtime["cli"].status == "always_on"


def test_layer_mode_reads_full_for_a_missing_or_broken_config(tmp_path: Path):
    from repowise.core.analysis.decisions.policy_store import layer_mode

    assert layer_mode(None) == "full"
    assert layer_mode(tmp_path) == "full"
    _write_config(tmp_path, "decisions: [unclosed\n")
    assert layer_mode(tmp_path) == "full"
    _write_config(tmp_path, "decisions:\n  mode: off\n")
    assert layer_mode(tmp_path) == "off"


# ---------------------------------------------------------------------------
# Resolution edge cases: warning order, legacy precedence, boundaries
# ---------------------------------------------------------------------------


def test_warning_order_is_stable_across_a_composite_bad_config():
    config = {
        "decisions": {
            "preset": "bogus",
            "enabled": "yes",
            "llm": 1,
            "sources": {
                "code_comment": True,
                "cli": True,
                "adr": {"wat": 1},
                "pr": "yes",
            },
            "session_mining": "yes",
            "discovery": {"max_sessions": 0},
            "harnesses": "codex",
            "mode": "bogus",
            "sync": "no",
            "update_mining": "yes",
            "nonsense": True,
        }
    }

    resolution = resolve_policy(config)

    assert resolution.warnings == (
        "Unknown preset 'bogus'; ignoring it.",
        "`decisions.enabled` is not a boolean; ignoring it.",
        "`decisions.llm` is not a boolean; ignoring it.",
        (
            "`decisions.sources.code_comment` names a retired source that no "
            "longer extracts; it has no effect."
        ),
        "Unknown decision source 'cli' in config; ignoring it.",
        "Unknown key `decisions.sources.adr.wat`; ignoring it.",
        "`decisions.sources.pr` must be a boolean or a mapping; ignoring it.",
        "`decisions.session_mining` is not a boolean; ignoring it.",
        "`decisions.discovery.max_sessions` must be between 1 and 24; using 12.",
        "`decisions.harnesses:` is not a list; ignoring it.",
        "Unknown `decisions.mode` 'bogus'; treating it as read_only.",
        "`decisions.sync` is not a boolean; treating it as false.",
        "`decisions.update_mining` is not a boolean; ignoring it.",
        "Unknown key `decisions.nonsense`; ignoring it.",
    )
    assert resolution.legacy_keys == ("session_mining",)
    assert resolution.policy.mode == "read_only"
    assert resolution.policy.sources["adr"].enabled is True
    assert resolution.policy.sources["adr"].llm is True
    assert resolution.policy.sources["session"].enabled is False


@pytest.mark.parametrize(
    ("config", "warnings", "legacy_keys", "session_enabled", "session_llm"),
    [
        (
            {"decisions": {"session_mining": "yes"}},
            ("`decisions.session_mining` is not a boolean; ignoring it.",),
            ("session_mining",),
            False,
            True,
        ),
        (
            {"decisions": {"session_mining": None}},
            (),
            (),
            False,
            True,
        ),
        (
            {
                "decisions": {
                    "preset": "balanced",
                    "sources": {"session": False},
                    "session_mining": True,
                }
            },
            (
                "`decisions.session_mining: true` is overridden by "
                "`preset: balanced`, which switches this source off.",
            ),
            ("session_mining",),
            False,
            True,
        ),
    ],
)
def test_legacy_session_mining_edge_cases(
    config, warnings, legacy_keys, session_enabled, session_llm
):
    resolution = resolve_policy(config)

    assert resolution.warnings == warnings
    assert resolution.legacy_keys == legacy_keys
    assert resolution.policy.sources["session"].enabled is session_enabled
    assert resolution.policy.sources["session"].llm is session_llm


def test_sources_boundaries_keep_silent_fields_and_leave_input_alone():
    config = {
        "decisions": {
            "preset": "balanced",
            "sources": {"adr": {"enabled": "yes", "llm": "no"}},
        }
    }
    original = deepcopy(config)

    resolution = resolve_policy(config)

    assert resolution.warnings == ()
    assert resolution.policy.sources["adr"].enabled is True
    assert resolution.policy.sources["adr"].llm is True
    assert config == original

    full_partial = resolve_policy(
        {"decisions": {"preset": "full", "sources": {"session_discovery": True}}}
    )
    assert full_partial.policy.sources["conventions"].enabled is False
    assert full_partial.policy.sources["session_discovery"].enabled is True

    empty_enumeration = resolve_policy({"decisions": {"preset": "balanced", "sources": {}}})
    assert empty_enumeration.policy.sources["session_discovery"].enabled is False
    assert empty_enumeration.policy.source_enabled("session") is True

    non_mapping = resolve_policy({"decisions": {"preset": "balanced", "sources": "nope"}})
    assert non_mapping.policy.sources["session_discovery"].enabled is True
    assert any("`decisions.sources:` is not a mapping" in w for w in non_mapping.warnings)
