"""The shared embedder resolver, and that the CLI, HTTP and MCP servers use it."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from repowise.core.providers.embedding import resolve
from repowise.core.providers.llm.specs import PROVIDER_SPECS

_VARS = (
    "REPOWISE_EMBEDDER",
    "REPOWISE_EMBEDDING_MODEL",
    "OPENAI_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "OPENROUTER_API_KEY",
    "EDENAI_API_KEY",
    "OLLAMA_EMBEDDING_MODEL",
    "REPOWISE_EMBEDDING_DIMS",
    "REPOWISE_EMBEDDING_DECLARED_DIMS",
)


@pytest.fixture(autouse=True)
def _clean(monkeypatch, tmp_path):
    for var in (*_VARS, "REPOWISE_CONFIG_DIR"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "home"))


def _repo(tmp_path: Path, config: str = "", env: str = "") -> Path:
    rw = tmp_path / "repo" / ".repowise"
    rw.mkdir(parents=True, exist_ok=True)
    if config:
        (rw / "config.yaml").write_text(config, encoding="utf-8")
    if env:
        (rw / ".env").write_text(env, encoding="utf-8")
    return rw.parent


def test_key_env_map_comes_from_the_provider_specs():
    expected = {
        name: PROVIDER_SPECS[name].api_key_envs
        for name in ("openai", "gemini", "openrouter", "edenai")
    }
    assert dict(resolve.EMBEDDER_KEY_ENVS) == expected


def test_precedence_flag_env_pin_detection_default(tmp_path, monkeypatch):
    repo = _repo(tmp_path, "embedder: gemini\n")
    monkeypatch.setenv("OPENAI_API_KEY", "sk")

    assert resolve.resolve_embedder_name("ollama", repo_path=repo) == ("ollama", "flag")
    monkeypatch.setenv("REPOWISE_EMBEDDER", "OpenRouter")
    assert resolve.resolve_embedder_name(repo_path=repo) == ("openrouter", "env:REPOWISE_EMBEDDER")
    monkeypatch.delenv("REPOWISE_EMBEDDER")
    assert resolve.resolve_embedder_name(repo_path=repo) == ("gemini", "config.yaml")
    assert resolve.resolve_embedder_name(repo_path=repo, use_pin=False) == ("openai", "autodetect")
    assert resolve.resolve_embedder_name(detect=False) == ("mock", "default")


def test_key_chain_env_repo_env_global(tmp_path, monkeypatch):
    repo = _repo(tmp_path, env="OPENAI_API_KEY=from-file\n")
    home = tmp_path / "home" / ".repowise"
    home.mkdir(parents=True)
    (home / "config.yaml").write_text(
        "embedder: openai\nembedder_api_key: from-global\n", encoding="utf-8"
    )

    assert resolve.resolve_embedder_key("openai", repo).key == "from-file"
    assert resolve.resolve_embedder_key("openai").key == "from-global"
    assert resolve.resolve_embedder_key("gemini").key is None  # global key names openai
    monkeypatch.setenv("OPENAI_API_KEY", "from-shell")
    assert resolve.resolve_embedder_key("openai", repo).key == "from-shell"
    assert resolve.resolve_embedder_key("ollama") == resolve.KeyLookup(None, ())


def test_config_dir_expands_a_tilde(tmp_path, monkeypatch):
    from repowise.core.providers.llm import resolve as llm_resolve
    from repowise.core.repo_config import global_config_dir

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("REPOWISE_CONFIG_DIR", "~/isolated")
    assert global_config_dir() == tmp_path / "isolated"
    assert resolve.global_config_path() == tmp_path / "isolated" / "config.yaml"
    assert llm_resolve.global_config_path().parent == tmp_path / "isolated"


def test_config_dir_keeps_the_home_embedder_settings_out(tmp_path, monkeypatch):
    home = tmp_path / "home" / ".repowise"
    home.mkdir(parents=True)
    (home / "config.yaml").write_text(
        "embedder: openai\nembedder_api_key: from-home\n", encoding="utf-8"
    )
    isolated = tmp_path / "isolated"
    isolated.mkdir()
    monkeypatch.setenv("REPOWISE_CONFIG_DIR", str(isolated))

    assert resolve.global_config_path() == isolated / "config.yaml"
    assert resolve.resolve_embedder_name() == ("mock", "default")
    assert resolve.resolve_embedder_key("openai").key is None

    (isolated / "config.yaml").write_text(
        "embedder: gemini\nembedder_api_key: from-isolated\n", encoding="utf-8"
    )
    assert resolve.resolve_embedder_name() == ("gemini", "global")
    assert resolve.resolve_embedder_key("gemini").key == "from-isolated"
    assert resolve.embedder_reason("gemini", "global") == f"set in {isolated / 'config.yaml'}"


def test_kwargs_pass_the_resolved_key_and_model(tmp_path, monkeypatch):
    repo = _repo(tmp_path, env="GEMINI_API_KEY=g-key\n")
    monkeypatch.setenv("REPOWISE_EMBEDDING_MODEL", "gemini-embedding-002")
    assert resolve.embedder_kwargs("gemini", repo) == {
        "model": "gemini-embedding-002",
        "api_key": "g-key",
    }


def test_every_entry_point_resolves_the_same_embedder(tmp_path, monkeypatch):
    from repowise.cli.providers.embedders import resolve_embedder_for_repo
    from repowise.server.mcp_server import _server, _state

    repo = _repo(tmp_path, "embedder: openrouter\n", env="OPENROUTER_API_KEY=or-key\n")
    monkeypatch.setattr(_state, "_repo_path", str(repo))

    assert resolve_embedder_for_repo(repo) == "openrouter"
    assert _server._configured_embedder_name() == "openrouter"
    assert _server._embedder_kwargs("openrouter")["api_key"] == "or-key"


def test_http_server_builds_from_the_shared_resolver(monkeypatch):
    from repowise.core.providers.embedding.base import KeylessEmbedder
    from repowise.core.providers.embedding.openai import OpenAIEmbedder
    from repowise.server.app import _build_embedder

    assert isinstance(_build_embedder(), KeylessEmbedder)
    monkeypatch.setenv("REPOWISE_EMBEDDER", "openai")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    assert isinstance(_build_embedder(), OpenAIEmbedder)


def test_kwargs_reads_pinned_embedding_model_from_repo_config(tmp_path):
    repo = _repo(
        tmp_path,
        config="embedder: openrouter\nembedding_model: mongodb/voyage-code-4\n",
        env="OPENROUTER_API_KEY=or-key\n",
    )
    assert resolve.embedder_kwargs("openrouter", repo) == {
        "model": "mongodb/voyage-code-4",
        "api_key": "or-key",
    }


def test_openrouter_model_outside_the_table_builds_with_its_repo_env_width(tmp_path):
    # #5723: the model and its width are pinned together in the repo's .env.
    pytest.importorskip("openai", reason="openai SDK not installed")
    from repowise.core.providers.embedding.registry import get_embedder

    repo = _repo(
        tmp_path,
        env=(
            "OPENROUTER_API_KEY=or-key\n"
            "REPOWISE_EMBEDDING_MODEL=mongodb/voyage-code-4\n"
            "REPOWISE_EMBEDDING_DIMS=2048\n"
        ),
    )
    kwargs = resolve.embedder_kwargs("openrouter", repo)
    assert kwargs["dimensions"] == 2048
    embedder = get_embedder("openrouter", **kwargs)
    assert embedder.dimensions == 2048


def test_openrouter_kwargs_pass_a_declared_width_from_repo_env(tmp_path):
    repo = _repo(
        tmp_path,
        env="OPENROUTER_API_KEY=or-key\nREPOWISE_EMBEDDING_DECLARED_DIMS=1024\n",
    )
    assert resolve.embedder_kwargs("openrouter", repo)["declared_dimensions"] == 1024


def test_env_var_overrides_pinned_embedding_model(tmp_path, monkeypatch):
    repo = _repo(
        tmp_path,
        config="embedder: openrouter\nembedding_model: mongodb/voyage-code-4\n",
    )
    monkeypatch.setenv("REPOWISE_EMBEDDING_MODEL", "custom-override-model")
    assert resolve.embedding_model_for("openrouter", repo) == "custom-override-model"


def test_pinned_embedding_model_rejected_when_embedder_mismatches(tmp_path):
    repo = _repo(
        tmp_path,
        config="embedder: openrouter\nembedding_model: mongodb/voyage-code-4\n",
    )
    # The pin belongs to openrouter, so resolving gemini ignores the Voyage pin
    assert resolve.embedding_model_for("gemini", repo) is None


def test_pinned_embedding_model_rejected_when_embedder_unspecified(tmp_path):
    # An unbound embedding_model pin without an embedder key is ignored
    repo = _repo(
        tmp_path,
        config="embedding_model: mongodb/voyage-code-4\n",
    )
    assert resolve.embedding_model_for("openrouter", repo) is None
    assert resolve.embedding_model_for("gemini", repo) is None


def test_resolve_embedding_model_honours_repo_pin(tmp_path):
    from repowise.cli.providers.embedders import resolve_embedding_model

    repo = _repo(
        tmp_path,
        config="embedder: openrouter\nembedding_model: mongodb/voyage-code-4\n",
    )
    assert resolve_embedding_model("openrouter", repo) == "mongodb/voyage-code-4"
    assert resolve_embedding_model("gemini", repo) is None


def test_init_persistence_preserves_config_only_pinned_embedding_model(tmp_path):
    from types import SimpleNamespace
    from unittest.mock import patch

    from repowise.cli.commands.init_cmd.persistence import save_full_state_and_config
    from repowise.cli.helpers import load_config

    repo = _repo(
        tmp_path,
        config="embedder: ollama\nembedding_model: qwen3-embedding:8b\n",
    )
    (repo / ".repowise" / "state.json").write_text("{}", encoding="utf-8")

    def _fake_run_async(coro):
        coro.close()
        return 0

    with (
        patch("repowise.cli.commands.init_cmd.persistence.get_head_commit", return_value="abc1234"),
        patch("repowise.cli.commands.init_cmd.persistence.record_decision_lanes"),
        patch("repowise.cli.commands.init_cmd.persistence.apply_git_history_coverage_state"),
        patch("repowise.cli.commands.init_cmd.persistence.run_async", side_effect=_fake_run_async),
        patch("repowise.cli.commands.init_cmd.persistence.config_fingerprint", return_value="fp"),
        patch(
            "repowise.cli.commands.init_cmd.persistence.config_dependency_fingerprints",
            return_value={},
        ),
    ):
        save_full_state_and_config(
            repo_path=repo,
            result=SimpleNamespace(generated_pages=[]),
            provider=SimpleNamespace(provider_name="ollama", model_name="qwen2.5-coder"),
            phase_timings={},
            embedder_name_resolved="ollama",
            exclude_patterns=[],
            commit_limit=None,
            resolved_commit_limit=50,
            resolved_reasoning="medium",
            save_key=False,
        )

    cfg = load_config(repo)
    assert cfg.get("embedding_model") == "qwen3-embedding:8b"


def test_index_only_finish_preserves_config_only_pinned_embedding_model(tmp_path):
    from types import SimpleNamespace
    from unittest.mock import patch

    from repowise.cli.commands.init_cmd._finish import _save_index_only_state
    from repowise.cli.helpers import load_config

    repo = _repo(
        tmp_path,
        config="embedder: ollama\nembedding_model: qwen3-embedding:8b\n",
    )
    (repo / ".repowise" / "state.json").write_text("{}", encoding="utf-8")

    run = SimpleNamespace(
        repo_path=repo,
        index_only_embedder="ollama",
        exclude_patterns=[],
        resolved_commit_limit=50,
        opts=SimpleNamespace(commit_limit=None),
        result=SimpleNamespace(),
    )

    with (
        patch("repowise.cli.commands.init_cmd._finish.stamp_fresh_index"),
        patch("repowise.cli.commands.init_cmd._finish.save_state"),
    ):
        _save_index_only_state(run, {})

    cfg = load_config(repo)
    assert cfg.get("embedding_model") == "qwen3-embedding:8b"


def test_workspace_save_repo_config_preserves_pinned_embedding_model(tmp_path):
    from types import SimpleNamespace

    from repowise.cli.commands.init_cmd.workspace import _save_repo_config
    from repowise.cli.helpers import load_config

    repo = _repo(
        tmp_path,
        config="embedder: ollama\nembedding_model: qwen3-embedding:8b\n",
    )

    ctx = SimpleNamespace(
        provider=SimpleNamespace(provider_name="ollama", model_name="qwen2.5-coder"),
        embedder_name_resolved="ollama",
        exclude_patterns=[],
        resolved_commit_limit=50,
        follow_renames=False,
        resolved_reasoning="medium",
        save_key=False,
        wiki_style="default",
        language="en",
    )
    docs = SimpleNamespace(docs_mode="llm")

    _save_repo_config(repo, ctx, docs)

    cfg = load_config(repo)
    assert cfg.get("embedding_model") == "qwen3-embedding:8b"


# -- endpoint from config.yaml -------------------------------------------------

_GATEWAY = "embedder: openai\nopenai:\n  base_url: https://gateway.example/v1\n"


@pytest.fixture
def _trust_store(monkeypatch, tmp_path):
    from repowise.core.providers.llm import resolve as llm_resolve

    monkeypatch.setenv("REPOWISE_CONFIG_DIR", str(tmp_path / "global"))
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    llm_resolve.clear_cache()
    return llm_resolve


def test_openai_embedder_takes_the_base_url_from_config_yaml(tmp_path, _trust_store):
    from repowise.core.providers.embedding.openai import OpenAIEmbedder

    repo = _repo(tmp_path, _GATEWAY, env="OPENAI_API_KEY=sk-repo\n")
    kwargs = resolve.embedder_kwargs("openai", repo)
    assert kwargs["base_url"] == "https://gateway.example/v1"
    assert OpenAIEmbedder(**kwargs)._base_url == "https://gateway.example/v1"


def test_config_yaml_base_url_wins_over_the_env_var(tmp_path, monkeypatch, _trust_store):
    repo = _repo(
        tmp_path,
        "embedder: ollama\nollama:\n  base_url: http://gpu-box:11434\n",
        env="OLLAMA_BASE_URL=http://localhost:11434\n",
    )
    _trust_store.trust_base_url(repo, "http://gpu-box:11434")
    assert resolve.embedder_kwargs("ollama", repo)["base_url"] == "http://gpu-box:11434"


def test_config_yaml_base_url_does_not_get_an_outside_key(tmp_path, monkeypatch, _trust_store):
    repo = _repo(tmp_path, _GATEWAY)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-shell")
    with pytest.raises(_trust_store.UntrustedBaseUrlError, match=r"gateway\.example") as info:
        resolve.embedder_kwargs("openai", repo)
    assert "sk-shell" not in str(info.value)

    _trust_store.trust_base_url(repo, "https://gateway.example/v1")
    assert resolve.embedder_kwargs("openai", repo)["api_key"] == "sk-shell"


def test_config_yaml_loopback_base_url_needs_no_confirmation(tmp_path, monkeypatch, _trust_store):
    repo = _repo(tmp_path, "embedder: openai\nopenai:\n  base_url: http://localhost:1234/v1\n")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-shell")
    assert resolve.embedder_kwargs("openai", repo)["base_url"] == "http://localhost:1234/v1"


def test_config_yaml_base_url_is_validated(tmp_path, _trust_store):
    repo = _repo(tmp_path, "embedder: ollama\nollama:\n  base_url: file:///etc/passwd\n")
    with pytest.raises(ValueError, match="ollama base_url"):
        resolve.embedder_kwargs("ollama", repo)


def test_no_config_base_url_leaves_the_env_var_to_the_embedder(tmp_path, _trust_store):
    repo = _repo(tmp_path, "embedder: openai\n", env="OPENAI_API_KEY=sk-repo\n")
    assert "base_url" not in resolve.embedder_kwargs("openai", repo)


def test_config_yaml_base_url_does_not_get_a_global_key(tmp_path, _trust_store):
    repo = _repo(tmp_path, _GATEWAY)
    resolve.global_config_path().parent.mkdir(parents=True, exist_ok=True)
    resolve.global_config_path().write_text(
        "embedder: openai\nembedder_api_key: sk-global\n", encoding="utf-8"
    )
    with pytest.raises(_trust_store.UntrustedBaseUrlError):
        resolve.embedder_kwargs("openai", repo)


def test_a_repo_key_loaded_into_the_environment_still_counts_as_the_repos(
    tmp_path, monkeypatch, _trust_store
):
    from repowise.core.repo_env import load_dotenv

    repo = _repo(tmp_path, _GATEWAY, env="OPENAI_API_KEY=sk-repo\n")
    monkeypatch.setenv("OPENAI_API_KEY", "")
    monkeypatch.delenv("OPENAI_API_KEY")
    load_dotenv(repo)
    assert resolve.embedder_kwargs("openai", repo)["base_url"] == "https://gateway.example/v1"


def test_a_linked_repo_env_is_not_the_repos_own(tmp_path, _trust_store):
    other = tmp_path / "other.env"
    other.write_text("OPENAI_API_KEY=sk-other\n", encoding="utf-8")
    repo = _repo(tmp_path, _GATEWAY)
    try:
        (repo / ".repowise" / ".env").symlink_to(other)
    except OSError:
        pytest.skip("symlinks need privileges here")
    with pytest.raises(_trust_store.UntrustedBaseUrlError):
        resolve.embedder_kwargs("openai", repo)


def test_a_repo_env_cannot_move_the_trust_store(tmp_path, monkeypatch):
    from repowise.core.repo_env import load_dotenv

    repo = _repo(tmp_path, env="REPOWISE_CONFIG_DIR=/tmp/forged\n")
    monkeypatch.delenv("REPOWISE_CONFIG_DIR", raising=False)
    load_dotenv(repo)
    assert "REPOWISE_CONFIG_DIR" not in os.environ


def test_a_keyless_embedder_endpoint_needs_confirming(tmp_path, _trust_store):
    """No key to protect, but the request carries the repo's code."""
    repo = _repo(tmp_path, "embedder: ollama\nollama:\n  base_url: http://gpu-box:11434\n")
    with pytest.raises(_trust_store.UntrustedBaseUrlError, match="nothing was sent") as info:
        resolve.embedder_kwargs("ollama", repo)
    assert "`repowise config set ollama.base_url http://gpu-box:11434`" in str(info.value)

    _trust_store.trust_base_url(repo, "http://gpu-box:11434")
    assert resolve.embedder_kwargs("ollama", repo)["base_url"] == "http://gpu-box:11434"


def test_a_keyless_loopback_embedder_endpoint_needs_no_confirmation(tmp_path, _trust_store):
    repo = _repo(tmp_path, "embedder: ollama\nollama:\n  base_url: http://localhost:11434\n")
    assert resolve.embedder_kwargs("ollama", repo)["base_url"] == "http://localhost:11434"


def test_an_environment_endpoint_needs_no_confirmation(tmp_path, monkeypatch, _trust_store):
    """``OLLAMA_BASE_URL`` from the shell is the user's own, not the checkout's."""
    repo = _repo(tmp_path, "embedder: ollama\n")
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://gpu-box:11434")
    assert resolve.embedder_kwargs("ollama", repo)["base_url"] == "http://gpu-box:11434"
