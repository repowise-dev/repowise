"""get_answer provider resolution: a model set up for repowise is used, a key only found is not."""

from __future__ import annotations

import json as _json

import pytest

from repowise.core.providers.llm.resolve import clear_cache
from repowise.server.mcp_server.tool_answer import synthesis as synthesis_module
from repowise.server.mcp_server.tool_answer.synthesis import (
    _resolve_provider_for_answer,
    _unused_key_note,
)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch, tmp_path_factory):
    monkeypatch.setenv("REPOWISE_CONFIG_DIR", str(tmp_path_factory.mktemp("user-config")))
    clear_cache()
    for var in (
        "REPOWISE_PROVIDER",
        "REPOWISE_DOC_MODEL",
        "REPOWISE_MODEL",
        "REPOWISE_REASONING",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "DEEPSEEK_API_KEY",
        "KIMI_API_KEY",
        "OPENROUTER_API_KEY",
        "EDENAI_API_KEY",
        "LITELLM_API_KEY",
        "OLLAMA_BASE_URL",
        "OPENAI_BASE_URL",
    ):
        monkeypatch.delenv(var, raising=False)


def _write_repo(tmp_path, *, config=None, state=None):
    d = tmp_path / ".repowise"
    d.mkdir(parents=True, exist_ok=True)
    if config is not None:
        (d / "config.yaml").write_text(
            "\n".join(f"{k}: {v}" for k, v in config.items()), encoding="utf-8"
        )
    if state is not None:
        (d / "state.json").write_text(_json.dumps(state), encoding="utf-8")
    return tmp_path


def test_config_yaml_outranks_the_env_provider(tmp_path, monkeypatch):
    """config.yaml is the repo's choice; REPOWISE_PROVIDER is a lower default."""
    repo = _write_repo(tmp_path, config={"provider": "openai", "model": "gpt-5.4-nano"})
    monkeypatch.setenv("REPOWISE_PROVIDER", "anthropic")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    seen = _record_get_provider(monkeypatch)

    assert _resolve_provider_for_answer(repo) is not None
    assert seen["name"] == "openai"
    assert seen["kwargs"]["model"] == "gpt-5.4-nano"


def test_doc_model_overrides_the_configured_model(tmp_path, monkeypatch):
    repo = _write_repo(tmp_path, config={"provider": "openai", "model": "gpt-5.4-nano"})
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("REPOWISE_DOC_MODEL", "gpt-5.4")
    seen = _record_get_provider(monkeypatch)

    assert _resolve_provider_for_answer(repo) is not None
    assert seen["kwargs"]["model"] == "gpt-5.4"


def test_config_base_url_reaches_the_provider(tmp_path, monkeypatch):
    """An OpenAI-compatible server (LM Studio) set once in config.yaml."""
    d = tmp_path / ".repowise"
    d.mkdir()
    (d / "config.yaml").write_text(
        "provider: openai\nmodel: qwen3\nopenai:\n  base_url: http://localhost:1234/v1\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("OPENAI_API_KEY", "lm-studio")
    seen = _record_get_provider(monkeypatch)

    assert _resolve_provider_for_answer(tmp_path) is not None
    assert seen["kwargs"]["base_url"] == "http://localhost:1234/v1"
    assert seen["kwargs"]["model"] == "qwen3"


def test_reasoning_is_loaded_from_repo_config(tmp_path):
    repo = _write_repo(tmp_path, config={"reasoning": "low"})

    assert synthesis_module._resolve_reasoning_for_answer(repo) == "low"


def test_a_provider_without_its_key_falls_back_to_one_set_up_for_repowise(tmp_path):
    """gemini configured without a key, an openai key saved in .repowise/.env."""
    repo = _write_repo(tmp_path, config={"provider": "gemini", "model": "gemini-3.1-flash"})
    (repo / ".repowise" / ".env").write_text("OPENAI_API_KEY=sk-test", encoding="utf-8")
    provider = _resolve_provider_for_answer(repo)
    assert provider is not None
    assert getattr(provider, "provider_name", "") == "openai"
    # The persisted gemini model must not leak into the openai call.
    assert "gemini" not in (getattr(provider, "model_name", "") or "")


def test_no_keys_at_all_resolves_to_none(tmp_path):
    repo = _write_repo(tmp_path, config={"provider": "gemini"})
    assert _resolve_provider_for_answer(repo) is None


def test_explicit_env_provider_still_wins(tmp_path, monkeypatch):
    repo = _write_repo(tmp_path)
    monkeypatch.setenv("REPOWISE_PROVIDER", "openai")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    provider = _resolve_provider_for_answer(repo)
    assert provider is not None
    assert getattr(provider, "provider_name", "") == "openai"


def _record_get_provider(monkeypatch):
    """Capture the kwargs resolution hands to the registry."""
    from repowise.core.providers.llm import registry

    seen: dict = {}

    def _fake(name, **kwargs):
        seen["name"] = name
        seen["kwargs"] = kwargs
        return object()

    monkeypatch.setattr(registry, "get_provider", _fake)
    return seen


def test_agent_cli_provider_is_told_which_repo_to_run_in(tmp_path, monkeypatch):
    """#1119: codex exec inherited the MCP server's cwd, not the user's repo.

    For a server launched by an editor that is some arbitrary directory, so the
    CLI reasoned about the wrong tree (when it ran at all).
    """
    repo = _write_repo(tmp_path, config={"provider": "codex_cli"})
    seen = _record_get_provider(monkeypatch)

    assert _resolve_provider_for_answer(repo) is not None
    assert seen["name"] == "codex_cli"
    assert seen["kwargs"]["repo_path"] == repo


def test_keyless_provider_resolves_without_any_api_key(tmp_path, monkeypatch):
    """codex_cli authenticates out of band; a missing key is not a reason to skip it."""
    repo = _write_repo(tmp_path, config={"provider": "opencode"})
    seen = _record_get_provider(monkeypatch)

    assert _resolve_provider_for_answer(repo) is not None
    assert seen["name"] == "opencode"


def test_repo_path_is_not_forwarded_to_an_http_provider(tmp_path, monkeypatch):
    """AnthropicProvider has no repo_path parameter; passing it would TypeError."""
    repo = _write_repo(tmp_path, config={"provider": "anthropic"})
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    seen = _record_get_provider(monkeypatch)

    assert _resolve_provider_for_answer(repo) is not None
    assert "repo_path" not in seen["kwargs"]


def test_env_file_key_is_used_when_the_process_env_has_none(tmp_path, monkeypatch):
    """The MCP server is not launched from the shell that ran `repowise init`."""
    repo = _write_repo(tmp_path, config={"provider": "openai"})
    (repo / ".repowise" / ".env").write_text('OPENAI_API_KEY="sk-from-dotenv"', encoding="utf-8")
    seen = _record_get_provider(monkeypatch)

    assert _resolve_provider_for_answer(repo) is not None
    assert seen["kwargs"]["api_key"] == "sk-from-dotenv"


def test_process_env_key_outranks_the_env_file(tmp_path, monkeypatch):
    repo = _write_repo(tmp_path, config={"provider": "openai"})
    (repo / ".repowise" / ".env").write_text("OPENAI_API_KEY=sk-from-dotenv", encoding="utf-8")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-from-shell")
    seen = _record_get_provider(monkeypatch)

    assert _resolve_provider_for_answer(repo) is not None
    assert seen["kwargs"]["api_key"] == "sk-from-shell"


def test_autodetect_does_not_pick_a_keyless_provider_out_of_thin_air(tmp_path):
    """No config, no keys: a keyless provider must not be silently assumed."""
    repo = _write_repo(tmp_path)
    assert _resolve_provider_for_answer(repo) is None


@pytest.mark.parametrize(
    ("variable", "provider"),
    [
        ("OPENAI_API_KEY", "openai"),
        ("OPENROUTER_API_KEY", "openrouter"),
        ("OLLAMA_BASE_URL", "ollama"),
    ],
)
def test_a_key_only_found_is_named_and_not_used(tmp_path, monkeypatch, variable, provider):
    repo = _write_repo(tmp_path)
    monkeypatch.setenv(variable, "http://localhost:11434" if "URL" in variable else "sk-test")
    seen = _record_get_provider(monkeypatch)

    assert _resolve_provider_for_answer(repo) is None
    assert seen == {}
    monkeypatch.chdir(repo)
    assert _unused_key_note(repo) == (
        f"Found {variable}. Not used, because no model was chosen. "
        f"To use it: `repowise config set provider {provider}`"
    )


@pytest.mark.parametrize("cwd", [".", "repo/nested"], ids=["outside", "below"])
def test_the_note_names_the_repo_unless_run_at_its_root(tmp_path, monkeypatch, cwd):
    # A folder below the root can be an indexed repo of its own.
    repo = _write_repo(tmp_path / "repo")
    (repo / "nested").mkdir()
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.chdir(tmp_path / cwd)

    note = _unused_key_note(repo)
    assert f"--path {repo.as_posix()}" in note.replace("'", "")
    assert "sk-test" not in note


def test_a_found_key_does_not_stand_in_for_the_chosen_provider(tmp_path, monkeypatch):
    repo = _write_repo(tmp_path, config={"provider": "gemini"})
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")

    assert _resolve_provider_for_answer(repo) is None
    assert (
        "Found OPENAI_API_KEY. Not used, because gemini is the chosen provider and is "
        "not ready to use."
    ) in _unused_key_note(repo)


@pytest.mark.parametrize("set_up", ["repo_env", "key_store", "global_default", "env", "doc_model", "wiki"])
def test_every_way_to_set_a_model_up_answers(tmp_path, monkeypatch, set_up):
    import os
    from pathlib import Path

    store = Path(os.environ["REPOWISE_CONFIG_DIR"]) / "provider_config.json"
    state = {"docs_mode": "llm", "provider": "openai"} if set_up == "wiki" else None
    repo = _write_repo(tmp_path, state=state)
    if set_up == "repo_env":
        (repo / ".repowise" / ".env").write_text("OPENAI_API_KEY=sk-test", encoding="utf-8")
    elif set_up == "key_store":
        store.write_text('{"keys": {"openai": "sk-test"}}', encoding="utf-8")
    else:
        monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    if set_up == "global_default":
        store.write_text('{"active_provider": "openai"}', encoding="utf-8")
    elif set_up == "env":
        monkeypatch.setenv("REPOWISE_PROVIDER", "openai")
    elif set_up == "doc_model":
        monkeypatch.setenv("REPOWISE_DOC_MODEL", "gpt-5.4")
    seen = _record_get_provider(monkeypatch)

    assert _resolve_provider_for_answer(repo) is not None
    assert seen["name"] == "openai"
    assert _unused_key_note(repo) is None


def test_a_key_saved_for_the_repo_counts_when_the_shell_exports_one_too(tmp_path, monkeypatch):
    repo = _write_repo(tmp_path)
    (repo / ".repowise" / ".env").write_text("OPENAI_API_KEY=sk-test", encoding="utf-8")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-other")

    assert _resolve_provider_for_answer(repo) is not None


def test_a_wiki_another_provider_wrote_does_not_allow_a_found_key(tmp_path, monkeypatch):
    repo = _write_repo(tmp_path, state={"docs_mode": "llm", "provider": "anthropic"})
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")

    assert _resolve_provider_for_answer(repo) is None
