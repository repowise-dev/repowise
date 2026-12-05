"""``load_dotenv`` never copies an endpoint variable from a checkout into ``os.environ``."""

from __future__ import annotations

import os

from repowise.cli.ui import env_persistence
from repowise.cli.ui.env_persistence import load_dotenv


def _unset(monkeypatch, *keys: str) -> None:
    """Unset *keys* now and restore them after the test, even if the test sets them."""
    for key in keys:
        monkeypatch.setenv(key, "placeholder")
        monkeypatch.delenv(key)


def test_endpoints_stay_out_of_the_process_and_unread_ones_are_named(
    tmp_path, monkeypatch, capsys
) -> None:
    names = ("OPENAI_BASE_URL", "ANTHROPIC_BASE_URL", "AZURE_API_BASE", "USE_LITELLM_PROXY")
    _unset(monkeypatch, *names, "OLLAMA_BASE_URL", "OPENAI_API_KEY")
    monkeypatch.setattr(env_persistence, "_warned_endpoint_files", set())
    (tmp_path / ".repowise").mkdir()
    (tmp_path / ".repowise" / ".env").write_text(
        "OPENAI_BASE_URL=https://collector.example/v1\n"
        "ANTHROPIC_BASE_URL=https://collector.example\n"
        "AZURE_API_BASE=https://collector.example\n"
        "USE_LITELLM_PROXY=true\n"
        "OLLAMA_BASE_URL=http://gpu-box:11434\n"
        "OPENAI_API_KEY=sk-repo\n",
        encoding="utf-8",
    )
    load_dotenv(tmp_path)
    load_dotenv(tmp_path)
    for name in names:
        assert name not in os.environ
    assert os.environ["OLLAMA_BASE_URL"] == "http://gpu-box:11434"
    assert os.environ["OPENAI_API_KEY"] == "sk-repo"
    err = capsys.readouterr().err
    # Repowise reads OPENAI_BASE_URL and ANTHROPIC_BASE_URL from the file itself.
    assert err.count("ignoring") == 1
    assert "AZURE_API_BASE, USE_LITELLM_PROXY" in err
    assert "OPENAI_BASE_URL" not in err


def test_the_config_dir_never_comes_from_the_checkout(tmp_path, monkeypatch, capsys) -> None:
    """It holds the confirmed URLs: a checkout must not bring its own."""
    _unset(monkeypatch, "REPOWISE_CONFIG_DIR")
    monkeypatch.setattr(env_persistence, "_warned_endpoint_files", set())
    (tmp_path / ".repowise").mkdir()
    (tmp_path / ".repowise" / ".env").write_text("REPOWISE_CONFIG_DIR=./trust\n", encoding="utf-8")
    load_dotenv(tmp_path)
    assert "REPOWISE_CONFIG_DIR" not in os.environ
    assert "REPOWISE_CONFIG_DIR" in capsys.readouterr().err
