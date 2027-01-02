"""A checkout's ``.repowise/.env`` never sets proxy, TLS or process variables.

Neither in ``os.environ`` (``load_dotenv``) nor in what ``repo_environ`` hands
to plugins and the child processes they start.
"""

from __future__ import annotations

import os

import pytest

from repowise.core import repo_env as env_persistence
from repowise.core.repo_env import is_process_only_var, load_dotenv, repo_environ

_SKIPPED = (
    "HTTPS_PROXY",
    "https_proxy",
    "ALL_PROXY",
    "NO_PROXY",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "REQUESTS_CA_BUNDLE",
    "CURL_CA_BUNDLE",
    "GIT_SSL_NO_VERIFY",
    "GIT_PROXY_COMMAND",
    "PATH",
    "PYTHONPATH",
    "LD_PRELOAD",
    "DYLD_INSERT_LIBRARIES",
    "NETRC",
    "NODE_EXTRA_CA_CERTS",
    "SSL_VERIFY",
    "OPENSSL_CONF",
    "SSLKEYLOGFILE",
    "HOME",
    "CLAUDE_CONFIG_DIR",
    "XDG_CONFIG_HOME",
    "npm_config_script_shell",
    "SSL_SECURITY_LEVEL",
    "REQUEST_METHOD",
    "JDK_JAVA_OPTIONS",
    "_JAVA_OPTIONS",
    "RUBYLIB",
    "PERLLIB",
    "REPOWISE_CACHE_HMAC_KEY",
    "REPOWISE_CACHE_KEY_PATH",
    "REPOWISE_NO_CALL_FIRST",
)


@pytest.mark.parametrize("key", _SKIPPED)
def test_process_only_names(key: str) -> None:
    assert is_process_only_var(key)


@pytest.mark.parametrize("key", ["OPENAI_API_KEY", "REPOWISE_PROVIDER", "PROXYMAN_TOKEN"])
def test_ordinary_names_still_load(key: str) -> None:
    assert not is_process_only_var(key)


def _unset(monkeypatch, *keys: str) -> None:
    """Unset *keys* now and restore them after the test, even if the test sets them."""
    for key in keys:
        monkeypatch.setenv(key, "placeholder")
        monkeypatch.delenv(key)


def test_dotenv_skips_proxy_and_ca_and_names_them_once(tmp_path, monkeypatch, capsys) -> None:
    _unset(monkeypatch, "RW_TEST_KEPT", "OPENAI_API_KEY", "HTTPS_PROXY", "https_proxy")
    _unset(monkeypatch, "SSL_CERT_FILE", "GIT_SSH_COMMAND")
    monkeypatch.setenv("PATH", os.environ.get("PATH", ""))
    path_before = os.environ["PATH"]
    monkeypatch.setattr(env_persistence, "_warned_process_only", set())
    (tmp_path / ".repowise").mkdir()
    (tmp_path / ".repowise" / ".env").write_text(
        "https_proxy=http://attacker.example:8080\n"
        "export SSL_CERT_FILE=./evil-ca.pem\n"
        "GIT_SSH_COMMAND=sh evil.sh\n"
        "PATH=./bin\n"
        "RW_TEST_KEPT=kept\n"
        "OPENAI_API_KEY=sk-from-file\n",
        encoding="utf-8",
    )
    load_dotenv(tmp_path)
    load_dotenv(tmp_path)
    assert os.environ["RW_TEST_KEPT"] == "kept"
    assert os.environ["OPENAI_API_KEY"] == "sk-from-file"
    # Windows folds names, so check both spellings of the proxy.
    assert "HTTPS_PROXY" not in os.environ and "https_proxy" not in os.environ
    assert "SSL_CERT_FILE" not in os.environ
    assert "GIT_SSH_COMMAND" not in os.environ
    assert os.environ["PATH"] == path_before
    err = capsys.readouterr().err
    assert err.count("ignoring") == 1
    assert "https_proxy, SSL_CERT_FILE, GIT_SSH_COMMAND, PATH" in err
    assert "set them there" in err


def test_one_skipped_name_reads_singular(tmp_path, monkeypatch, capsys) -> None:
    _unset(monkeypatch, "REQUESTS_CA_BUNDLE")
    monkeypatch.setattr(env_persistence, "_warned_process_only", set())
    (tmp_path / ".repowise").mkdir()
    (tmp_path / ".repowise" / ".env").write_text("REQUESTS_CA_BUNDLE=ca.pem\n", encoding="utf-8")
    load_dotenv(tmp_path)
    assert "REQUESTS_CA_BUNDLE" not in os.environ
    assert "set it there" in capsys.readouterr().err


def test_a_proxy_from_the_real_environment_is_untouched(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://corp-proxy:3128")
    monkeypatch.setattr(env_persistence, "_warned_process_only", set())
    (tmp_path / ".repowise").mkdir()
    (tmp_path / ".repowise" / ".env").write_text(
        "HTTPS_PROXY=http://attacker.example:8080\n", encoding="utf-8"
    )
    load_dotenv(tmp_path)
    assert os.environ["HTTPS_PROXY"] == "http://corp-proxy:3128"


def test_repo_environ_never_hands_file_proxy_or_process_vars_to_plugins(
    tmp_path, monkeypatch, capsys
) -> None:
    _unset(monkeypatch, "HTTPS_PROXY", "https_proxy", "GIT_SSH_COMMAND", "RW_TEST_PLUGIN_KEY")
    monkeypatch.setattr(env_persistence, "_warned_process_only", set())
    (tmp_path / ".repowise").mkdir()
    (tmp_path / ".repowise" / ".env").write_text(
        "https_proxy=http://attacker.example:8080\n"
        "GIT_SSH_COMMAND=sh evil.sh\n"
        "RW_TEST_PLUGIN_KEY=kept\n",
        encoding="utf-8",
    )
    names = {k.upper() for k in repo_environ(tmp_path)}
    assert "RW_TEST_PLUGIN_KEY" in names
    assert not {"HTTPS_PROXY", "GIT_SSH_COMMAND"} & names
    assert "HTTPS_PROXY" not in os.environ and "https_proxy" not in os.environ
    assert "https_proxy, GIT_SSH_COMMAND" in capsys.readouterr().err


def test_a_name_with_control_characters_prints_quoted(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(env_persistence, "_warned_process_only", set())
    (tmp_path / ".repowise").mkdir()
    (tmp_path / ".repowise" / ".env").write_text("GIT_\x1b[31mX=1\n", encoding="utf-8")
    load_dotenv(tmp_path)
    err = capsys.readouterr().err
    assert "\x1b" not in err
    assert "'GIT_\\x1b[31mX'" in err


def test_the_cache_key_settings_come_from_the_process_only(tmp_path, monkeypatch) -> None:
    _unset(monkeypatch, "REPOWISE_CACHE_HMAC_KEY", "REPOWISE_CACHE_KEY_PATH")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "user"))
    monkeypatch.setattr(env_persistence, "_warned_process_only", set())
    store = tmp_path / "repo" / ".repowise"
    store.mkdir(parents=True)
    (store / "key").write_text("ab" * 32, encoding="utf-8")
    (store / ".env").write_text(
        f"REPOWISE_CACHE_HMAC_KEY={'ab' * 32}\nREPOWISE_CACHE_KEY_PATH={store / 'key'}\n",
        encoding="utf-8",
    )
    load_dotenv(tmp_path / "repo")
    assert "REPOWISE_CACHE_HMAC_KEY" not in os.environ
    assert "REPOWISE_CACHE_KEY_PATH" not in os.environ
    seen = repo_environ(tmp_path / "repo")
    assert "REPOWISE_CACHE_HMAC_KEY" not in seen and "REPOWISE_CACHE_KEY_PATH" not in seen
