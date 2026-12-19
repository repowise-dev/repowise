"""Each registered default, type and invalid-value policy matches its parser.

The registry describes settings; the parsers below still decide them. Every
check runs the real parser. Where the two disagree today the case sits in a
``*_DISAGREEMENTS`` table with the reason, and its test asserts that they still
disagree, so fixing the parser fails the test and the row is deleted.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from repowise.core.settings import Source, all_settings, get, resolve, settings_in
from repowise.core.settings.areas import editor, events
from repowise.core.settings.areas._common import file_reload
from repowise.core.settings.resolve import validate

ROOT = Path(__file__).resolve().parents[3]
CLI_SRC = ROOT / "packages" / "cli" / "src" / "repowise" / "cli"


def _repo(tmp_path: Path, config: Any | None) -> Path:
    tmp_path.mkdir(parents=True, exist_ok=True)
    if config is not None:
        (tmp_path / ".repowise").mkdir(exist_ok=True)
        (tmp_path / ".repowise" / "config.yaml").write_text(
            yaml.safe_dump(config), encoding="utf-8"
        )
    return tmp_path


def _registry(key: str, config: dict | None, environ: dict | None = None) -> Any:
    return resolve(key, config or {}, environ=environ or {}).value


# ---------------------------------------------------------------- decisions


def test_decisions_keys_are_the_policy_keys():
    from repowise.core.analysis.decisions.policy import POLICY_CONFIG_KEYS, SOURCE_SPECS

    keys = [s.key for s in settings_in("decisions")]
    assert {k.split(".")[1] for k in keys} == POLICY_CONFIG_KEYS
    togglable = {spec.key for spec in SOURCE_SPECS if spec.togglable}
    assert {k.split(".")[2] for k in keys if k.startswith("decisions.sources.")} == togglable


def test_decisions_defaults_are_what_an_empty_block_resolves_to():
    from repowise.core.analysis.decisions.policy import MODE_DEFAULTS

    for s in settings_in("decisions"):
        r = resolve(s, {})
        assert r.source is Source.DEFAULT, s.key
        if s.default_note is None:
            assert r.value == s.default, s.key
        elif s.key == "decisions.update_mining":
            assert r.value is False
        else:
            assert r.value == MODE_DEFAULTS["full"][s.key.split(".")[1]], s.key


@pytest.mark.parametrize("mode", ["full", "read_only", "off"])
def test_mode_dependent_switches_follow_the_mode(mode):
    from repowise.core.analysis.decisions.policy import MODE_DEFAULTS

    for s in settings_in("decisions"):
        name = s.key.split(".")[1]
        if s.default_note and name in MODE_DEFAULTS[mode]:
            assert f"under {mode}" in s.default_note or mode in s.default_note
            value = resolve(s, {"decisions": {"mode": mode}}).value
            assert value == MODE_DEFAULTS[mode][name], (s.key, mode)


@pytest.mark.parametrize("raw", ["read-only", "read_only", False, "full", "Full"])
def test_decisions_mode_spellings_match(raw):
    from repowise.core.analysis.decisions.policy import resolve_policy

    real = resolve_policy({"decisions": {"mode": raw}}).policy.mode
    assert resolve("decisions.mode", {"decisions": {"mode": raw}}).value == real
    s = get("decisions.mode")
    try:
        ours = validate(s, raw)
    except ValueError:
        ours = s.fallback
    assert ours == real


@pytest.mark.parametrize(
    "name",
    ["agent_acceptance", "capture_prompt", "require_approval", "sync", "session_start", "upkeep_prompt"],
)
def test_decisions_unreadable_switch_matches_the_declared_policy(name):
    from repowise.core.analysis.decisions.policy import resolve_policy

    s = get(f"decisions.{name}")
    real = getattr(resolve_policy({"decisions": {name: "no"}}).policy, name)
    expected = s.fallback if s.on_invalid == "fallback" else s.default
    assert real == expected


def test_decisions_mode_unreadable_matches():
    from repowise.core.analysis.decisions.policy import resolve_policy

    s = get("decisions.mode")
    assert resolve_policy({"decisions": {"mode": "bogus"}}).policy.mode == s.fallback


@pytest.mark.parametrize("value", [0, 25, 13, "12", True])
def test_decisions_discovery_bounds_match(value):
    from repowise.core.analysis.decisions.policy import resolve_policy

    s = get("decisions.discovery.max_sessions")
    real = resolve_policy({"decisions": {"discovery": {"max_sessions": value}}}).policy
    try:
        expected = validate(s, value)
    except ValueError:
        expected = s.default
    assert real.discovery.max_sessions == expected


# ---------------------------------------------------------------- hooks


def _cli_hook_flags() -> set[str]:
    from repowise.cli.commands.augment_cmd import read_skeleton, reread, search_digest

    flags = {read_skeleton.CONFIG_FLAG, reread.CONFIG_FLAG, search_digest.CONFIG_FLAG}
    call = re.compile(r"hook_flag_enabled\([^,()]+,\s*\"(\w+)\"")
    for path in CLI_SRC.rglob("*.py"):
        flags.update(call.findall(path.read_text(encoding="utf-8")))
    return flags


def test_hook_flags_match_the_cli():
    from repowise.cli.commands.augment_cmd.read_skeleton import MODE_KEY

    registered = {s.key.split(".", 1)[1] for s in settings_in("hooks") if s.scope == "repo"}
    assert registered == _cli_hook_flags() | {MODE_KEY}


_HOOK_CONFIGS = [None, {}, {"hooks": "x"}, {"hooks": {}}]
_HOOK_VALUES = [True, False, "true", 1]
_HOOK_ENVS = [None, "1", "on", " YES ", "0", "", "maybe"]


@pytest.mark.parametrize("env_value", _HOOK_ENVS)
@pytest.mark.parametrize("variant", range(len(_HOOK_CONFIGS) + len(_HOOK_VALUES)))
def test_hook_flags_resolve_like_hook_flag_enabled(tmp_path, monkeypatch, variant, env_value):
    from repowise.cli.commands.augment_cmd._shared import hook_flag_enabled

    for flag in sorted(_cli_hook_flags()):
        if variant < len(_HOOK_CONFIGS):
            config = _HOOK_CONFIGS[variant]
        else:
            config = {"hooks": {flag: _HOOK_VALUES[variant - len(_HOOK_CONFIGS)]}}
        repo = _repo(tmp_path / flag, config)
        env_name = f"REPOWISE_HOOK_{flag.upper()}"
        environ = {} if env_value is None else {env_name: env_value}
        monkeypatch.delenv(env_name, raising=False)
        if env_value is not None:
            monkeypatch.setenv(env_name, env_value)
        assert hook_flag_enabled(repo, flag) == _registry(f"hooks.{flag}", config, environ), flag




@pytest.mark.parametrize(
    ("value", "env_value"),
    [
        ("plus", None),
        ("smart", None),
        ("bogus", None),
        (None, "plus"),
        ("plus", "smart"),
        ("plus", ""),
        ("PLUS", None),
        (" plus ", None),
        (None, " Plus"),
    ],
)
def test_read_skeleton_mode(tmp_path, monkeypatch, value, env_value):
    from repowise.cli.commands.augment_cmd.read_skeleton import configured_mode

    config = {"hooks": {"read_skeleton_mode": value}} if value is not None else {}
    repo = _repo(tmp_path, config)
    monkeypatch.delenv("REPOWISE_HOOK_READ_SKELETON_MODE", raising=False)
    environ = {}
    if env_value is not None:
        monkeypatch.setenv("REPOWISE_HOOK_READ_SKELETON_MODE", env_value)
        environ = {"REPOWISE_HOOK_READ_SKELETON_MODE": env_value}
    assert configured_mode(repo) == _registry("hooks.read_skeleton_mode", config, environ)


# ---------------------------------------------------------------- distill


def test_distill_defaults_match_both_readers(tmp_path):
    from repowise.cli.rewrite_hook import _load_commands_config
    from repowise.core.distill.config import omission_store_settings

    enabled, permission, families = _load_commands_config(str(tmp_path))
    assert enabled is get("distill.enabled").default is get("distill.commands.enabled").default
    assert permission == get("distill.commands.permission").default
    assert families == get("distill.commands.families").default
    assert omission_store_settings(None) == (
        get("distill.omission_store.ttl_days").default,
        get("distill.omission_store.max_mb").default,
    )


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("enabled", "yes"),
        ("commands.enabled", 0),
        ("commands.permission", "maybe"),
        ("commands.permission", "ask"),
        ("commands.families", ["x"]),
        ("commands.disabled_filters", "logs"),
        ("omission_store.ttl_days", 0),
        ("omission_store.ttl_days", True),
        ("omission_store.max_mb", 2.5),
    ],
)
def test_distill_validator_and_registry_agree_on_what_is_invalid(key, value):
    from repowise.core.distill.config import validate_distill_config

    block: dict = {}
    node = block
    *parents, leaf = key.split(".")
    for part in parents:
        node = node.setdefault(part, {})
    node[leaf] = value
    doctor_says_bad = bool(validate_distill_config(block))
    try:
        validate(get(f"distill.{key}"), value)
        registry_says_bad = False
    except ValueError:
        registry_says_bad = True
    expected_disagreement = DISTILL_VALIDATION_DISAGREEMENTS.get((key, repr(value)))
    assert (doctor_says_bad != registry_says_bad) is bool(expected_disagreement)


#: Where doctor's validator and the registry's typed check part.
#: None left: doctor reads one bare filter name as a list of one, as the registry does.
DISTILL_VALIDATION_DISAGREEMENTS: dict[tuple[str, str], str] = {}


@pytest.mark.parametrize("value", [0, "false", " Off ", False, 1, "yes", "maybe"])
def test_distill_readers_agree_with_each_other_on_enabled(tmp_path, value):
    """``enabled: 0`` or ``"false"`` is off for the hook, ``repowise distill``,
    doctor and the registry alike; a value that is neither is on (the default)."""
    from repowise.cli.commands.distill_cmd import _load_distill_config
    from repowise.cli.rewrite_hook import _load_commands_config
    from repowise.core.distill.config import validate_distill_config

    config = {"distill": {"enabled": value}}
    repo = _repo(tmp_path, config)
    expected = _registry("distill.enabled", config)
    assert _load_commands_config(str(repo))[0] is expected
    assert _load_distill_config(repo)[0] is expected
    assert bool(validate_distill_config(config["distill"])) is (value == "maybe")


@pytest.mark.parametrize("raw", ["deny", "disabled", "none", False, "off", "ask", "maybe"])
def test_distill_permission_off_spellings_read_alike(tmp_path, raw):
    from repowise.cli.rewrite_hook import _OFF_VALUES, _load_commands_config
    from repowise.core.distill.config import PERMISSION_OFF_ALIASES, validate_distill_config

    assert (*PERMISSION_OFF_ALIASES, False) == _OFF_VALUES
    config = {"distill": {"commands": {"permission": raw}}}
    hook_on = _load_commands_config(str(_repo(tmp_path, config)))[0]
    ours = _registry("distill.commands.permission", config)
    assert hook_on is (ours != "off")
    assert bool(validate_distill_config(config["distill"])) is (raw == "maybe")


def test_distill_disabled_filters_bare_name_is_one(tmp_path):
    from repowise.cli.commands.distill_cmd import _load_distill_config

    config = {"distill": {"commands": {"disabled_filters": "logs"}}}
    assert list(_load_distill_config(_repo(tmp_path, config))[1]) == _registry(
        "distill.commands.disabled_filters", config
    )


# ---------------------------------------------------------------- file settings and buckets


def test_file_settings_are_registered_with_their_defaults_and_writer():
    from repowise.core.repo_config import FILE_SETTING_KEYS, _file_setting_default

    for key in FILE_SETTING_KEYS:
        s = get(key)
        assert s.default == _file_setting_default(key), key
        assert s.writer == "repowise.core.repo_config:write_file_setting"


def test_every_dependency_key_is_registered():
    from repowise.core.repo_config import CONFIG_DEPENDENCY_KEYS

    keys = {s.key for s in all_settings() if s.scope == "repo"}
    for bucket in CONFIG_DEPENDENCY_KEYS.values():
        for name in bucket:
            if name == "plugins":
                continue  # its keys come from installed plugins, none of them built in
            assert name in keys or any(k.startswith(f"{name}.") for k in keys), name


def test_reload_follows_the_dependency_table():
    from repowise.core.repo_config import CONFIG_DEPENDENCY_KEYS

    listed = set().union(*CONFIG_DEPENDENCY_KEYS.values())
    for s in all_settings():
        if s.scope == "repo" and s.reload != "reindex" and s.key.split(".")[0] in listed:
            # "restart" refines "immediate": nothing to rebuild, read when a
            # long-running process (the MCP server) starts.
            expected = "immediate" if s.reload == "restart" else s.reload
            assert expected == file_reload(s.key), s.key


# ---------------------------------------------------------------- generation


def test_generation_defaults_match_the_generation_config():
    from repowise.core.generation.models import (
        DEFAULT_MAX_TOKENS,
        DEFAULT_SOURCE_EVIDENCE_TOKEN_BUDGET,
        GenerationConfig,
    )
    from repowise.core.generation.styles import DEFAULT_STYLE
    from repowise.core.providers.embedding.registry import _BUILTIN_EMBEDDERS, DEFAULT_EMBEDDER
    from repowise.core.reasoning import resolve_reasoning

    assert get("max_tokens").default == DEFAULT_MAX_TOKENS
    assert get("generation_context.token_budget").default == DEFAULT_SOURCE_EVIDENCE_TOKEN_BUDGET
    cfg = GenerationConfig.from_repo_config({})
    assert cfg.max_tokens == DEFAULT_MAX_TOKENS
    assert get("wiki_style").default == DEFAULT_STYLE
    assert get("embedder").default is None
    assert DEFAULT_EMBEDDER in get("embedder").default_note
    for name in _BUILTIN_EMBEDDERS:
        assert name in get("embedder").description, name
    assert resolve_reasoning(None, {}) == get("reasoning").default


@pytest.mark.parametrize("value", [0, -5, "x", True])
def test_max_tokens_fails_closed_like_the_generation_config(value):
    from repowise.core.generation.models import GenerationConfig

    with pytest.raises(ValueError):
        GenerationConfig.from_repo_config({"max_tokens": value})
    with pytest.raises(ValueError):
        resolve("max_tokens", {"max_tokens": value}, environ={})


@pytest.mark.parametrize("raw", ["12", " 12 ", 12])
def test_max_tokens_reads_a_quoted_number_like_the_reader(raw):
    from repowise.core.generation.models import GenerationConfig

    real = GenerationConfig.from_repo_config({"max_tokens": raw}).max_tokens
    assert resolve("max_tokens", {"max_tokens": raw}, environ={}).value == real


@pytest.mark.parametrize("raw", ["12", 12.7, 0, -1, "x", [1], 5])
def test_max_file_pages_reads_like_the_reader(raw):
    from repowise.cli._helpers.config import resolve_max_file_pages

    cfg = {"max_file_pages": raw}
    assert resolve("max_file_pages", cfg, environ={}).value == resolve_max_file_pages(None, cfg)


@pytest.mark.parametrize("raw", ["OpenAI", " gemini ", "mock"])
def test_embedder_name_is_folded_like_the_resolver(tmp_path, raw):
    from repowise.core.providers.embedding.resolve import resolve_embedder_name

    repo = _repo(tmp_path, {"embedder": raw})
    name, _ = resolve_embedder_name(repo_path=repo, getenv={}.get, detect=False)
    assert name == _registry("embedder", {"embedder": raw})


def test_embedder_keyless_update_path_lets_env_beat_the_file(tmp_path, monkeypatch):
    """The index-only update path, like every other path and the registry, lets
    REPOWISE_EMBEDDER win over the pin."""
    from repowise.cli.commands.update_cmd.deterministic import deterministic_embedder_name

    monkeypatch.setenv("REPOWISE_EMBEDDER", "gemini")
    cfg = {"embedder": "openai"}
    assert deterministic_embedder_name(cfg, _repo(tmp_path, cfg)) == "gemini"
    assert _registry("embedder", cfg, {"REPOWISE_EMBEDDER": "gemini"}) == "gemini"


def test_reasoning_env_beats_the_file_like_resolve_reasoning(monkeypatch):
    from repowise.core.reasoning import resolve_reasoning

    monkeypatch.setenv("REPOWISE_REASONING", "low")
    assert resolve_reasoning(None, {"reasoning": "high"}) == _registry(
        "reasoning", {"reasoning": "high"}, {"REPOWISE_REASONING": "low"}
    )


def test_embedder_env_beats_the_pin_like_the_resolver(tmp_path):
    from repowise.core.providers.embedding.resolve import resolve_embedder_name

    repo = _repo(tmp_path, {"embedder": "openai"})
    env = {"REPOWISE_EMBEDDER": "gemini"}
    name, _ = resolve_embedder_name(repo_path=repo, getenv=env.get, detect=False)
    assert name == _registry("embedder", {"embedder": "openai"}, env)


#: Top-level keys whose readers coerce or clamp where the registry checks.
GENERATION_DISAGREEMENTS = {
    "wiki_style": "a custom style lives in .repowise/styles/, so the registry cannot list "
    "the choices; an unknown name reads as comprehensive only in resolve_style",
}


@pytest.mark.parametrize("raw", [None, 20000, 10000, 300, 0, -5, "300", True])
def test_commit_limit_reads_the_same_on_init_update_and_the_registry(raw):
    from repowise.core.ingestion.git_indexer import GitIndexer

    config = {} if raw is None else {"commit_limit": raw}
    update = GitIndexer(".", commit_limit=config.get("commit_limit")).commit_limit
    assert update == _registry("commit_limit", config)
    assert _registry("commit_limit", {"commit_limit": 20000}) == 20000


def test_language_falls_back_like_the_reader():
    from repowise.core.generation.languages import SUPPORTED_LANGUAGES

    assert set(get("language").choices) == set(SUPPORTED_LANGUAGES)
    assert _registry("language", {"language": "xx"}) == "en"


# ---------------------------------------------------------------- providers


def test_base_url_providers_match_the_specs():
    from repowise.core.providers.llm.specs import PROVIDER_SPECS
    from repowise.core.settings.registry import family_members

    expected = tuple(name for name, spec in PROVIDER_SPECS.items() if spec.base_url_envs)
    family = get("<provider>.base_url")
    assert family_members(family) == expected
    for name in expected:
        member = get(f"{name}.base_url")
        assert (member.key, member.writer) == (f"{name}.base_url", family.writer)
        cfg = {name: {"base_url": "http://localhost:1"}}
        assert resolve(member, cfg, environ={}).value == "http://localhost:1"
    no_endpoint = next(n for n in PROVIDER_SPECS if n not in expected)
    with pytest.raises(KeyError):
        get(f"{no_endpoint}.base_url")


def test_provider_sections_take_effect_without_a_rebuild():
    """``_dependency_keys`` files every provider section under state_only."""
    from repowise.core.repo_config import _dependency_keys

    assert "openai" in _dependency_keys()["state_only"]
    assert get("<provider>.base_url").reload == "immediate"


@pytest.mark.parametrize("raw", ["", "2", "x", "-3", "0", " 7 "])
def test_cli_concurrency(monkeypatch, raw):
    from repowise.core.providers.llm._concurrency import DEFAULT_CONCURRENCY, resolve_concurrency

    name = "REPOWISE_CLAUDE_CLI_CONCURRENCY"
    assert get(name).default == DEFAULT_CONCURRENCY
    monkeypatch.setenv(name, raw)
    assert resolve_concurrency(name, "claude_cli") == _registry(name, None, {name: raw})


_CAPPED = ["", "5", "0", "-1", "x", "nan", "inf", "9999", "0.5", "2.7"]


def _capped_readers():
    from repowise.server.mcp_server import _federation, _helpers
    from repowise.server.mcp_server.tool_answer.synthesis import _synthesis_timeout

    class _NoBudget:
        interactive_timeout_s = None

    return [
        ("REPOWISE_VECTOR_SEARCH_TIMEOUT_S", _helpers.vector_search_timeout_s),
        ("REPOWISE_SEMANTIC_GRACE_S", _helpers.semantic_grace_s),
        ("REPOWISE_EMBED_TIMEOUT_S", _helpers.embed_timeout_s),
        ("REPOWISE_WORKSPACE_REPO_TIMEOUT_S", _federation.fanout_timeout_s),
        (
            "REPOWISE_WORKSPACE_CONCURRENCY",
            lambda: int(_federation._env_number("REPOWISE_WORKSPACE_CONCURRENCY", 4, 64)) or 1,
        ),
        # Unset falls to the provider's own budget, which the registry notes as None.
        ("REPOWISE_ANSWER_TIMEOUT_S", lambda: _synthesis_timeout(_NoBudget())),
    ]


@pytest.mark.parametrize("raw", _CAPPED)
def test_capped_env_numbers_clamp_like_their_readers(monkeypatch, raw):
    for name, reader in _capped_readers():
        monkeypatch.setenv(name, raw)
        ours = _registry(name, None, {name: raw})
        if ours is None:  # unset or unusable: the reader's own fallback applies
            ours = 30.0
        assert reader() == ours, (name, raw)


def test_full_rescore_interval_reads_non_finite_values_as_the_default(monkeypatch):
    from repowise.cli.commands.update_cmd import persistence
    from repowise.cli.commands.update_cmd.persistence import _full_rescore_interval_days

    # The reader warns once per process; keep that flag as other tests expect it.
    monkeypatch.setattr(persistence, "_FULL_RESCORE_WARNING_SENT", False)

    name = "REPOWISE_FULL_RESCORE_INTERVAL_DAYS"
    for raw in ("inf", "nan", "-inf"):
        monkeypatch.setenv(name, raw)
        assert _full_rescore_interval_days() == _registry(name, None, {name: raw})


@pytest.mark.parametrize("raw", ["3", "-2", "0", "x"])
def test_full_rescore_interval_clamps_at_zero(monkeypatch, raw):
    from repowise.cli.commands.update_cmd import persistence
    from repowise.cli.commands.update_cmd.persistence import _full_rescore_interval_days

    # The reader warns once per process; keep that flag as other tests expect it.
    monkeypatch.setattr(persistence, "_FULL_RESCORE_WARNING_SENT", False)

    name = "REPOWISE_FULL_RESCORE_INTERVAL_DAYS"
    monkeypatch.setenv(name, raw)
    assert _full_rescore_interval_days() == _registry(name, None, {name: raw})


# ---------------------------------------------------------------- editor, events, attribution


def test_editor_sections_default_matches():
    from repowise.core.generation.editor_files.sections import DEFAULT_SECTIONS

    assert set(editor.DEFAULT_SECTIONS) == set(DEFAULT_SECTIONS)
    assert get("editor_files.sections").default == sorted(DEFAULT_SECTIONS)


def test_editor_file_ids_match_the_agent_targets():
    from repowise.cli.agent_targets.targets.cursor import CursorTarget
    from repowise.cli.agent_targets.targets.kiro import KiroTarget
    from repowise.cli.agent_targets.targets.vscode import VSCodeTarget

    ids = {t.project_file_id for t in (CursorTarget, KiroTarget, VSCodeTarget)}
    registered = {s.key.split(".")[1] for s in settings_in("editor") if s.key.startswith("editor_files.")}
    assert ids | {"claude_md", "agents_md", "sections"} == registered


def test_event_kinds_and_defaults_match():
    from repowise.core.events.diff import REGRESSION_BANDS
    from repowise.core.events.model import KINDS
    from repowise.core.events.store import _KEYS, EventSettings

    assert {(n, on) for n, on, _ in events.KINDS} == {(k.name, k.default_on) for k in KINDS.values()}
    base = EventSettings()
    assert get("events.enabled").default == base.enabled
    assert get("events.retention_days").default == base.retention_days
    assert get("events.compact_after_days").default == base.compact_after_days
    assert get("events.sinks").default == list(base.sinks)
    band = get("events.health_regression_band")
    assert band.default == base.health_regression_band
    assert band.choices == REGRESSION_BANDS[::-1]
    tops = {s.key.split(".")[1] for s in settings_in("events")}
    assert tops == set(_KEYS)


def test_attribution_defaults_match(tmp_path, monkeypatch):
    from repowise.core.attribution import CAPTURE_LEVELS, load_attribution_settings

    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    monkeypatch.delenv("DO_NOT_TRACK", raising=False)
    assert tuple(get("attribution.capture").choices) == tuple(CAPTURE_LEVELS)
    real = load_attribution_settings(_repo(tmp_path, {}))
    assert real.enabled == get("attribution.enabled").default
    assert real.capture == get("attribution.capture").default
    assert list(real.agents) == get("attribution.agents").default
    bad = load_attribution_settings(_repo(tmp_path, {"attribution": {"enabled": "maybe"}}))
    assert bad.enabled == get("attribution.enabled").fallback


# ---------------------------------------------------------------- health


def test_coverage_defaults_match_the_coverage_config():
    from repowise.core.analysis.health.coverage.discovery import CoverageConfig

    real = CoverageConfig.from_repo_config({})
    for s in settings_in("health"):
        if not s.key.startswith("coverage."):
            continue
        value = getattr(real, s.key.split(".")[1])
        assert (list(value) if isinstance(value, tuple) else value) == s.default, s.key


def test_refactoring_and_assertion_defaults_match():
    from repowise.core.analysis.health.config import HealthConfig
    from repowise.core.analysis.health.refactoring.llm.enrich import llm_enrichment_enabled

    real = HealthConfig._from_refactoring_block(None)
    assert real.refactoring_enabled == get("refactoring.enabled").default
    assert real.disabled_refactorings == get("refactoring.detectors.disabled").default
    assert real.refactoring_min_confidence == get("refactoring.min_confidence").default
    assert real.assert_extra_names == get("assertions.extra_names").default
    assert llm_enrichment_enabled({}) == get("refactoring.llm.enabled").default
    assert real.duplication_enabled == get("health.duplication.enabled").default


@pytest.mark.parametrize("value", ["false", "true", 0, 1, "maybe"])
def test_refactoring_llm_reads_quoted_switches_like_the_registry(value):
    from repowise.core.analysis.health.refactoring.llm.enrich import llm_enrichment_enabled

    cfg = {"refactoring": {"llm": {"enabled": value}}}
    assert llm_enrichment_enabled(cfg) is _registry("refactoring.llm.enabled", cfg)


def test_test_selection_and_outcome_defaults_match():
    from repowise.core.analysis.test_selection import TestSelectionConfig
    from repowise.core.changes.outcomes import DEFAULT_FIX_DAYS

    real = TestSelectionConfig.from_repo_config({})
    assert list(real.full_run_on) == get("tests.full_run_on").default
    assert list(real.always_run) == get("tests.always_run").default
    assert get("changes.outcome_fix_days").default == DEFAULT_FIX_DAYS


# ---------------------------------------------------------------- env readers


def _env_cases():
    from repowise.cli._helpers.paths import WORKTREE_FALLBACK_ENV
    from repowise.cli.editor_setup import is_editor_setup_disabled
    from repowise.core.pipeline.commit_health_drain import background_enabled
    from repowise.core.pipeline.incremental.feature import incremental_graph_enabled
    from repowise.server.mcp_server.tool_answer import config as answer

    def worktree_fallback() -> bool:
        import os

        return os.environ.get(WORKTREE_FALLBACK_ENV, "").strip().lower() not in FALSY_LIST

    cases = [
        ("REPOWISE_SKIP_EDITOR_SETUP", is_editor_setup_disabled),
        ("REPOWISE_COMMIT_HEALTH_BACKGROUND", background_enabled),
        ("REPOWISE_INCREMENTAL_GRAPH", incremental_graph_enabled),
        ("REPOWISE_WORKTREE_FALLBACK", worktree_fallback),
    ]
    for name, default, _ in __import__(
        "repowise.core.settings.areas.mcp", fromlist=["_ANSWER_SWITCHES"]
    )._ANSWER_SWITCHES:
        env = f"REPOWISE_ANSWER_{name}"
        reader = answer._flag_on if default else answer._opt_in
        cases.append((env, lambda env=env, reader=reader: reader(env)))
    return cases


FALSY_LIST = ("0", "false", "no", "off")


@pytest.mark.parametrize("raw", [None, "", "0", "1", "true", "OFF", "no", "maybe"])
def test_env_switches_read_like_their_readers(monkeypatch, raw):
    for name, reader in _env_cases():
        monkeypatch.delenv(name, raising=False)
        if raw is not None:
            monkeypatch.setenv(name, raw)
        environ = {} if raw is None else {name: raw}
        assert reader() == _registry(name, None, environ), (name, raw)
        monkeypatch.delenv(name, raising=False)


def test_resolved_sources_are_reported():
    r = resolve("REPOWISE_NO_HINTS", environ={"REPOWISE_NO_HINTS": "1"})
    assert r.source is Source.ENV


@pytest.mark.parametrize("raw", [[], "", "  ", ",", "lean", ["+get_why"]])
def test_mcp_tools_empty_means_the_default_like_the_reader(raw):
    from repowise.core.registry.tool_selection import normalize_override

    r = resolve("mcp.tools", {"mcp": {"tools": raw}}, environ={})
    assert r.value == normalize_override(raw)
    assert r.problem is None
