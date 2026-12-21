"""Unit tests for repowise.cli.helpers."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any

import click
import pytest

from repowise.cli.helpers import (
    CONFIG_FILENAME,
    ensure_repowise_dir,
    find_repowise_repo_root,
    get_db_url_for_repo,
    get_head_commit,
    get_repowise_dir,
    load_state,
    read_state,
    resolve_provider,
    resolve_reasoning,
    resolve_repo_path,
    run_async,
    save_config,
    save_state,
    validate_provider_config,
    warn,
)
from repowise.core.repo_config import has_repo_index

# ---------------------------------------------------------------------------
# run_async
# ---------------------------------------------------------------------------


class TestWarn:
    def test_warn_prints_warning_prefix_to_stderr(self, capsys):
        warn("something went wrong")
        captured = capsys.readouterr()
        assert "Warning:" in captured.err
        assert "something went wrong" in captured.err
        # Nothing leaks to stdout.
        assert captured.out == ""

    def test_warn_prefix_rendered(self, capsys):
        warn("boom")
        captured = capsys.readouterr()
        # Rich renders the [yellow] markup away when stderr isn't a tty, but the
        # human-facing "Warning:" prefix must survive on the stderr stream.
        assert captured.err.startswith("Warning: boom\n")
        assert captured.out == ""


class TestRunAsync:
    def test_returns_coroutine_result(self):
        async def _add(a, b):
            return a + b

        assert run_async(_add(3, 4)) == 7

    def test_raises_exception_from_coroutine(self):
        async def _fail():
            raise ValueError("boom")

        with pytest.raises(ValueError, match="boom"):
            run_async(_fail())

    def test_closes_provider_clients_on_the_loop_that_ran_the_coroutine(self, monkeypatch):
        # #2946: an SDK client's pooled connections belong to this loop, so
        # they are closed before it goes away, after the coroutine is done.
        events: list[object] = []

        async def _close():
            events.append(("closed", asyncio.get_running_loop()))

        async def _work():
            events.append(("ran", asyncio.get_running_loop()))
            return "done"

        monkeypatch.setattr(
            "repowise.core.providers.llm.base.close_provider_clients", _close
        )

        assert run_async(_work()) == "done"
        assert [name for name, _ in events] == ["ran", "closed"]
        assert events[0][1] is events[1][1]

    def test_closes_provider_clients_when_the_coroutine_raises(self, monkeypatch):
        closed: list[bool] = []

        async def _close():
            closed.append(True)

        async def _fail():
            raise ValueError("boom")

        monkeypatch.setattr(
            "repowise.core.providers.llm.base.close_provider_clients", _close
        )

        with pytest.raises(ValueError, match="boom"):
            run_async(_fail())
        assert closed == [True]


# ---------------------------------------------------------------------------
# Path resolution
# ---------------------------------------------------------------------------


class TestResolveRepoPath:
    def test_none_defaults_to_cwd(self):
        result = resolve_repo_path(None)
        assert result == Path.cwd().resolve()

    def test_resolves_relative_path(self, tmp_path):
        import os

        old = os.getcwd()
        try:
            os.chdir(tmp_path)
            result = resolve_repo_path(".")
            assert result == tmp_path.resolve()
        finally:
            os.chdir(old)

    def test_resolves_absolute_path(self, tmp_path):
        result = resolve_repo_path(str(tmp_path))
        assert result == tmp_path.resolve()


class TestFindRepowiseRepoRoot:
    def test_finds_parent_repowise_dir(self, tmp_path):
        root = tmp_path / "repo"
        nested = root / "src" / "pkg"
        nested.mkdir(parents=True)
        (root / ".repowise").mkdir()

        assert find_repowise_repo_root(nested) == root.resolve()

    def test_returns_none_when_missing(self, tmp_path, monkeypatch):
        # The walk stops at Path.home(); anchor "home" above the tmp dir so
        # the test can't escape into the real filesystem (the conftest's fake
        # home is a sibling temp dir, not an ancestor, so it never trips the
        # guard, and the developer's real ~/.repowise must stay invisible).
        monkeypatch.setattr(Path, "home", lambda: tmp_path.parent)
        assert find_repowise_repo_root(tmp_path) is None

    def test_ignores_nested_git_dirs(self, tmp_path):
        root = tmp_path / "repo"
        nested = root / "vendor" / "dep" / "src"
        nested.mkdir(parents=True)
        (root / ".repowise").mkdir()
        (root / "vendor" / "dep" / ".git").mkdir()

        assert find_repowise_repo_root(nested) == root.resolve()

    def test_never_resolves_the_user_config_dir(self, tmp_path, monkeypatch):
        home = tmp_path / "home"
        (home / ".repowise").mkdir(parents=True)
        (home / "projects" / "notes").mkdir(parents=True)
        monkeypatch.setattr(Path, "home", lambda: home)

        assert find_repowise_repo_root(home / "projects" / "notes") is None
        assert find_repowise_repo_root(home) is None
        assert not has_repo_index(home)

    def test_a_repo_under_home_still_resolves(self, tmp_path, monkeypatch):
        home = tmp_path / "home"
        (home / ".repowise").mkdir(parents=True)
        repo = home / "code" / "app"
        (repo / ".repowise").mkdir(parents=True)
        (repo / "src").mkdir()
        monkeypatch.setattr(Path, "home", lambda: home)

        assert find_repowise_repo_root(repo / "src") == repo.resolve()
        assert has_repo_index(repo)


@pytest.mark.parametrize("command", ["init", "update"])
def test_indexing_the_home_folder_is_refused(tmp_path, monkeypatch, command):
    """Home's ``.repowise/`` is the user config dir: no index goes in it."""
    from click.testing import CliRunner

    from repowise.cli.main import cli

    home = tmp_path / "home"
    config_dir = home / ".repowise"
    config_dir.mkdir(parents=True)
    (config_dir / "config.yaml").write_text("provider: none\n")
    monkeypatch.setattr(Path, "home", lambda: home)

    result = CliRunner().invoke(cli, [command, str(home), "--no-workspace"])

    assert result.exit_code != 0
    assert "home folder" in result.output
    assert "project folder" in result.output
    # platform.json is the CLI's own user-level state; no index file lands here.
    assert {p.name for p in config_dir.iterdir()} <= {"config.yaml", "platform.json"}


# ---------------------------------------------------------------------------
# .repowise/ directory
# ---------------------------------------------------------------------------


class TestrepowiseDir:
    def test_get_repowise_dir(self, tmp_path):
        assert get_repowise_dir(tmp_path) == tmp_path / ".repowise"

    def test_ensure_repowise_dir_creates(self, tmp_path):
        d = ensure_repowise_dir(tmp_path)
        assert d.exists()
        assert d == tmp_path / ".repowise"

    def test_ensure_repowise_dir_idempotent(self, tmp_path):
        ensure_repowise_dir(tmp_path)
        d = ensure_repowise_dir(tmp_path)
        assert d.exists()


# ---------------------------------------------------------------------------
# DB URL
# ---------------------------------------------------------------------------


class TestDbUrl:
    def test_defaults_to_repo_local_database(self, tmp_path):
        url = get_db_url_for_repo(tmp_path)
        expected_path = (tmp_path / ".repowise" / "wiki.db").as_posix()
        assert url == f"sqlite+aiosqlite:///{expected_path}"
        assert (tmp_path / ".repowise").exists()

    def test_configured_db_url_none_without_env(self, monkeypatch):
        from repowise.core.persistence import get_configured_db_url

        monkeypatch.delenv("REPOWISE_DB_URL", raising=False)
        monkeypatch.delenv("REPOWISE_DATABASE_URL", raising=False)
        assert get_configured_db_url() is None

    def test_configured_db_url_returns_normalized_env_url(self, monkeypatch):
        from repowise.core.persistence import get_configured_db_url

        monkeypatch.delenv("REPOWISE_DATABASE_URL", raising=False)
        monkeypatch.setenv("REPOWISE_DB_URL", "postgresql://user:pass@host:5432/db")
        assert get_configured_db_url() == "postgresql+asyncpg://user:pass@host:5432/db"


class TestResolveReasoning:
    def test_flag_wins_over_env(self, monkeypatch):
        monkeypatch.setenv("REPOWISE_REASONING", "minimal")
        assert resolve_reasoning("off", {"reasoning": "auto"}) == "off"

    def test_env_wins_over_config(self, monkeypatch):
        monkeypatch.setenv("REPOWISE_REASONING", "high")
        assert resolve_reasoning(config={"reasoning": "off"}) == "high"

    def test_config_wins_over_default(self, monkeypatch):
        monkeypatch.delenv("REPOWISE_REASONING", raising=False)
        assert resolve_reasoning(config={"reasoning": "xhigh"}) == "xhigh"


# ---------------------------------------------------------------------------
# State file
# ---------------------------------------------------------------------------


class TestStateFile:
    def test_load_missing_returns_empty(self, tmp_path):
        ensure_repowise_dir(tmp_path)
        assert load_state(tmp_path) == {}

    def test_save_and_load_roundtrip(self, tmp_path):
        ensure_repowise_dir(tmp_path)
        state = {"last_sync_commit": "abc123", "total_pages": 42}
        save_state(tmp_path, state)
        loaded = load_state(tmp_path)
        assert loaded == state

    def test_save_creates_repowise_dir(self, tmp_path):
        save_state(tmp_path, {"key": "value"})
        assert (tmp_path / ".repowise" / "state.json").exists()

    def test_read_missing_state_reports_missing(self, tmp_path):
        result = read_state(tmp_path)
        assert result.status == "missing"
        assert result.state == {}
        assert result.error is None

    def test_read_valid_and_empty_objects(self, tmp_path):
        state_path = ensure_repowise_dir(tmp_path) / "state.json"
        state_path.write_text('{"last_sync_commit": "abc123"}', encoding="utf-8")
        result = read_state(tmp_path)
        assert (result.status, result.state) == ("ok", {"last_sync_commit": "abc123"})

        state_path.write_text("{}", encoding="utf-8")
        result = read_state(tmp_path)
        assert (result.status, result.state) == ("empty", {})

    @pytest.mark.parametrize(
        "content",
        ["{invalid", "", "[]", "null", '"text"', "42"],
    )
    def test_read_corrupt_or_non_object_state_reports_unreadable(self, tmp_path, content):
        state_path = ensure_repowise_dir(tmp_path) / "state.json"
        state_path.write_text(content, encoding="utf-8")
        result = read_state(tmp_path)
        assert result.status == "unreadable"
        assert result.state == {}
        assert result.error
        assert load_state(tmp_path) == {}

    def test_read_invalid_utf8_state_reports_unreadable(self, tmp_path):
        state_path = ensure_repowise_dir(tmp_path) / "state.json"
        state_path.write_bytes(b"\xff\xfe")
        result = read_state(tmp_path)
        assert result.status == "unreadable"
        assert result.state == {}
        assert result.error

    def test_read_state_does_not_swallow_os_errors(self, tmp_path, monkeypatch):
        ensure_repowise_dir(tmp_path)

        def _boom(self, *args, **kwargs):
            raise PermissionError("denied")

        monkeypatch.setattr(Path, "read_text", _boom)
        with pytest.raises(PermissionError):
            read_state(tmp_path)
        with pytest.raises(PermissionError):
            load_state(tmp_path)


# ---------------------------------------------------------------------------
# save_config_partial
# ---------------------------------------------------------------------------


class TestSaveConfigPartial:
    def test_save_config_partial_persists_exclude_patterns(self, tmp_path):
        """save_config_partial should merge keys into existing config.yaml."""
        from repowise.cli.helpers import load_config, save_config_partial

        rw_dir = tmp_path / ".repowise"
        rw_dir.mkdir()
        (rw_dir / "config.yaml").write_text("embedder: minilm\n", encoding="utf-8")

        save_config_partial(tmp_path, exclude_patterns=[".claude/", "tools/"])

        cfg = load_config(tmp_path)
        assert cfg["exclude_patterns"] == [".claude/", "tools/"]
        assert cfg["embedder"] == "minilm"  # existing keys preserved

    def test_save_config_partial_noop_when_no_values(self, tmp_path):
        """save_config_partial with no values should not modify config."""
        from repowise.cli.helpers import load_config, save_config_partial

        rw_dir = tmp_path / ".repowise"
        rw_dir.mkdir()
        (rw_dir / "config.yaml").write_text("embedder: minilm\n", encoding="utf-8")

        save_config_partial(tmp_path)  # no kwargs

        cfg = load_config(tmp_path)
        assert "exclude_patterns" not in cfg
        assert cfg["embedder"] == "minilm"

    def test_save_config_partial_creates_config_if_missing(self, tmp_path):
        """save_config_partial should create config.yaml if it doesn't exist."""
        from repowise.cli.helpers import load_config, save_config_partial

        rw_dir = tmp_path / ".repowise"
        rw_dir.mkdir()

        save_config_partial(tmp_path, exclude_patterns=[".claude/"])

        cfg = load_config(tmp_path)
        assert cfg["exclude_patterns"] == [".claude/"]

    def test_save_config_partial_persists_commit_limit(self, tmp_path):
        """save_config_partial should persist commit_limit alongside other keys."""
        from repowise.cli.helpers import load_config, save_config_partial

        rw_dir = tmp_path / ".repowise"
        rw_dir.mkdir()
        (rw_dir / "config.yaml").write_text("embedder: minilm\n", encoding="utf-8")

        save_config_partial(tmp_path, commit_limit=500)

        cfg = load_config(tmp_path)
        assert cfg["commit_limit"] == 500
        assert cfg["embedder"] == "minilm"


class TestStaleEmbeddingModelIsNotCarriedOver:
    """A re-init that resolves no model must not keep a previous one (#2627)."""

    def test_save_config_drops_a_stale_pin_on_the_new_embedder(self, tmp_path):
        from repowise.cli.helpers import load_config, save_config

        save_config(
            tmp_path,
            "openai",
            "gpt-5",
            "openai",
            embedding_model="text-embedding-3-large",
            save_key=False,
        )
        save_config(
            tmp_path, "gemini", "gemini-2.5-flash", "gemini", embedding_model=None, save_key=False
        )

        cfg = load_config(tmp_path)
        assert cfg["embedder"] == "gemini"
        assert "embedding_model" not in cfg

    def test_save_config_partial_drops_a_stale_pin_on_the_new_embedder(self, tmp_path):
        from repowise.cli.helpers import load_config, save_config_partial

        rw_dir = tmp_path / ".repowise"
        rw_dir.mkdir()
        (rw_dir / "config.yaml").write_text(
            "embedder: openai\nembedding_model: text-embedding-3-large\n", encoding="utf-8"
        )

        save_config_partial(tmp_path, embedder="gemini", embedding_model=None)

        cfg = load_config(tmp_path)
        assert cfg["embedder"] == "gemini"
        assert "embedding_model" not in cfg

    def test_serve_does_not_export_the_dropped_pin(self, tmp_path, monkeypatch):
        from repowise.cli.commands import serve_cmd
        from repowise.cli.helpers import save_config

        save_config(
            tmp_path,
            "openai",
            "gpt-5",
            "openai",
            embedding_model="text-embedding-3-large",
            save_key=False,
        )
        save_config(
            tmp_path, "gemini", "gemini-2.5-flash", "gemini", embedding_model=None, save_key=False
        )

        monkeypatch.chdir(tmp_path)
        # _load_local_provider_config only sets these when unset, and it writes
        # straight to os.environ, which monkeypatch cannot undo unless it made
        # the write itself. Pre-set the ones this test does not care about so
        # the function leaves them alone, and only clear the one under test.
        monkeypatch.setenv("REPOWISE_PROVIDER", "unrelated")
        monkeypatch.setenv("REPOWISE_MODEL", "unrelated")
        monkeypatch.setenv("REPOWISE_EMBEDDER", "unrelated")
        monkeypatch.delenv("REPOWISE_EMBEDDING_MODEL", raising=False)
        serve_cmd._load_local_provider_config()

        assert os.environ.get("REPOWISE_EMBEDDING_MODEL") is None

    def test_embedder_alone_does_not_clear_a_pin_it_was_never_told_changed(self, tmp_path):
        """Regression from review on #2654: reindex passes only ``embedder=`` every run.

        The first cut of the fix cleared the pin whenever ``embedder`` was
        passed without ``embedding_model``, which reads reindex's silence
        (it has never had a model to pass) as "the model is gone" and wiped a
        real pin on every routine reindex. Clearing now needs an explicit
        ``embedding_model=None``, not merely the absence of the keyword.
        """
        from repowise.cli.helpers import load_config, save_config_partial

        rw_dir = tmp_path / ".repowise"
        rw_dir.mkdir()
        (rw_dir / "config.yaml").write_text(
            "embedder: openai\nembedding_model: text-embedding-3-large\n", encoding="utf-8"
        )

        save_config_partial(tmp_path, embedder="openai")

        cfg = load_config(tmp_path)
        assert cfg["embedding_model"] == "text-embedding-3-large"


class TestConfigFingerprint:
    def test_config_fingerprint_detects_change(self, tmp_path):
        """config_fingerprint returns a stable hash that changes with config."""
        from repowise.cli.helpers import config_fingerprint

        rw_dir = tmp_path / ".repowise"
        rw_dir.mkdir()
        (rw_dir / "config.yaml").write_text("exclude_patterns: [.claude/]", encoding="utf-8")
        (rw_dir / "health-rules.json").write_text('{"disabled_biomarkers": []}', encoding="utf-8")

        fp1 = config_fingerprint(tmp_path)
        assert isinstance(fp1, str)
        assert len(fp1) == 64  # sha256 hex
        assert config_fingerprint(tmp_path) == fp1

        (rw_dir / "health-rules.json").write_text(
            '{"disabled_biomarkers": ["ungoverned_hotspot"]}', encoding="utf-8"
        )
        assert config_fingerprint(tmp_path) != fp1

    def test_config_fingerprint_missing_files(self, tmp_path):
        """config_fingerprint handles missing config files gracefully."""
        from repowise.cli.helpers import config_fingerprint

        rw_dir = tmp_path / ".repowise"
        rw_dir.mkdir()
        fp = config_fingerprint(tmp_path)
        assert isinstance(fp, str)
        assert len(fp) == 64


# ---------------------------------------------------------------------------
# Update lock
# ---------------------------------------------------------------------------


class TestUpdateLock:
    def test_acquire_writes_payload(self, tmp_path):
        from repowise.cli.helpers import read_update_lock, try_acquire_update_lock

        assert try_acquire_update_lock(tmp_path, "abc123def") is None
        payload = read_update_lock(tmp_path)
        assert payload is not None
        assert payload["target_commit"] == "abc123def"
        assert isinstance(payload["pid"], int)
        assert isinstance(payload["started_at"], (int, float))

    def test_release_removes_lock(self, tmp_path):
        from repowise.cli.helpers import (
            read_update_lock,
            release_update_lock,
            try_acquire_update_lock,
        )

        try_acquire_update_lock(tmp_path, "abc")
        release_update_lock(tmp_path)
        assert read_update_lock(tmp_path) is None

    def test_release_is_idempotent(self, tmp_path):
        from repowise.cli.helpers import release_update_lock

        # Should not raise even when no lock exists.
        release_update_lock(tmp_path)
        release_update_lock(tmp_path)

    def test_read_returns_none_when_stale(self, tmp_path):
        import json

        from repowise.cli.helpers import (
            UPDATE_LOCK_FILENAME,
            ensure_repowise_dir,
            read_update_lock,
        )

        ensure_repowise_dir(tmp_path)
        lock_path = tmp_path / ".repowise" / UPDATE_LOCK_FILENAME
        # Old, and carrying no PID, so the wall clock is what decides. Written
        # without a `pid` deliberately: since the lock rework, a lock whose
        # owner is alive is not stale however old it is, so naming any live PID
        # here would assert the opposite of the contract.
        lock_path.write_text(
            json.dumps({"target_commit": "x", "started_at": 0}),
            encoding="utf-8",
        )
        assert read_update_lock(tmp_path) is None

    def test_a_live_owner_outranks_the_clock(self, tmp_path):
        """An ancient lock is NOT stale while the process holding it is alive.

        The other half of the contract, and the half nothing asserted. Without
        it, a test could name a PID that merely happens to be dead on the
        machine running it and read as if it were testing age — which is
        exactly what `pid: 1` did: absent on Windows, always alive on Linux, so
        the same assertion meant opposite things on the two platforms.

        Uses this process's own PID, which is alive everywhere by definition.
        """
        import json
        import os

        from repowise.cli.helpers import (
            UPDATE_LOCK_FILENAME,
            ensure_repowise_dir,
            read_update_lock,
        )

        ensure_repowise_dir(tmp_path)
        (tmp_path / ".repowise" / UPDATE_LOCK_FILENAME).write_text(
            json.dumps({"pid": os.getpid(), "target_commit": "x", "started_at": 0}),
            encoding="utf-8",
        )
        payload = read_update_lock(tmp_path)
        assert payload is not None
        assert payload["target_commit"] == "x"

    def test_read_handles_corrupt_payload(self, tmp_path):
        from repowise.cli.helpers import (
            UPDATE_LOCK_FILENAME,
            ensure_repowise_dir,
            read_update_lock,
        )

        ensure_repowise_dir(tmp_path)
        (tmp_path / ".repowise" / UPDATE_LOCK_FILENAME).write_text("not json", encoding="utf-8")
        assert read_update_lock(tmp_path) is None


# ---------------------------------------------------------------------------
# Git HEAD
# ---------------------------------------------------------------------------


class TestGetHeadCommit:
    def test_non_git_returns_none(self, tmp_path):
        assert get_head_commit(tmp_path) is None


# ---------------------------------------------------------------------------
# Provider validation
# ---------------------------------------------------------------------------


class TestValidateProviderConfig:
    @pytest.fixture(autouse=True)
    def _clear_provider_env(self, monkeypatch):
        """Clear all provider credentials, URLs, and selector env vars."""
        from repowise.core.providers.llm.specs import PROVIDER_SPECS

        env_vars = {
            "REPOWISE_PROVIDER",
            "REPOWISE_MODEL",
            "REPOWISE_CONFIG_DIR",
            "MOONSHOT_API_KEY",
        }
        for spec in PROVIDER_SPECS.values():
            env_vars.update(spec.api_key_envs)
            env_vars.update(spec.base_url_envs)
        for var in env_vars:
            monkeypatch.delenv(var, raising=False)

    def test_no_provider_returns_empty_warnings(self, monkeypatch):
        # Clear all provider env vars
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        monkeypatch.delenv("OLLAMA_BASE_URL", raising=False)
        monkeypatch.delenv("GEMINI_API_KEY", raising=False)
        monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
        monkeypatch.delenv("REPOWISE_PROVIDER", raising=False)

        assert validate_provider_config() == []

    def test_anthropic_missing_key(self, monkeypatch):
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
        monkeypatch.setenv("REPOWISE_PROVIDER", "anthropic")

        warnings = validate_provider_config()
        assert len(warnings) == 1
        assert "anthropic" in warnings[0]
        assert "ANTHROPIC_API_KEY" in warnings[0]

    def test_anthropic_valid_key(self, monkeypatch):
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
        monkeypatch.setenv("REPOWISE_PROVIDER", "anthropic")

        assert validate_provider_config() == []

    def test_anthropic_empty_key(self, monkeypatch):
        monkeypatch.setenv("ANTHROPIC_API_KEY", "")
        monkeypatch.setenv("REPOWISE_PROVIDER", "anthropic")

        warnings = validate_provider_config()
        assert len(warnings) == 1
        assert "ANTHROPIC_API_KEY" in warnings[0]

    def test_key_in_the_repo_env_file_counts(self, monkeypatch, tmp_path):
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        monkeypatch.setenv("REPOWISE_PROVIDER", "openai")
        (tmp_path / ".repowise").mkdir()
        (tmp_path / ".repowise" / ".env").write_text("OPENAI_API_KEY=sk-test\n")

        assert validate_provider_config(repo_path=tmp_path) == []
        assert validate_provider_config() != []

    def test_openai_missing_key(self, monkeypatch):
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        monkeypatch.setenv("REPOWISE_PROVIDER", "openai")

        warnings = validate_provider_config()
        assert len(warnings) == 1
        assert "openai" in warnings[0]
        assert "OPENAI_API_KEY" in warnings[0]

    def test_ollama_on_its_default_endpoint_needs_no_base_url(self, monkeypatch):
        monkeypatch.delenv("OLLAMA_BASE_URL", raising=False)
        monkeypatch.setattr(
            "repowise.cli.ui.provider_selection.endpoint_answers", lambda _url: True
        )

        assert validate_provider_config("ollama") == []

    def test_ollama_not_answering_says_so_instead_of_asking_for_a_url(self, monkeypatch):
        monkeypatch.delenv("OLLAMA_BASE_URL", raising=False)
        monkeypatch.setattr(
            "repowise.cli.ui.provider_selection.endpoint_answers", lambda _url: False
        )

        warnings = validate_provider_config("ollama")
        assert len(warnings) == 1
        assert "not answering at http://localhost:11434" in warnings[0]
        assert "requires" not in warnings[0]

    def test_kimi_missing_key(self, monkeypatch):
        monkeypatch.delenv("KIMI_API_KEY", raising=False)
        monkeypatch.setenv("REPOWISE_PROVIDER", "kimi")

        warnings = validate_provider_config()
        assert len(warnings) == 1
        assert "kimi" in warnings[0]
        assert "KIMI_API_KEY" in warnings[0]

    def test_kimi_valid_key(self, monkeypatch):
        monkeypatch.setenv("KIMI_API_KEY", "sk-kimi-test")
        monkeypatch.setenv("REPOWISE_PROVIDER", "kimi")

        assert validate_provider_config() == []

    def test_mock_provider_needs_no_key_and_is_not_unknown(self):
        assert validate_provider_config("mock") == []

    def test_unregistered_provider_still_warns_unknown(self):
        warnings = validate_provider_config("nope")
        assert len(warnings) == 1
        assert "Unknown provider 'nope'" in warnings[0]

    def test_gemini_with_gemini_key(self, monkeypatch):
        monkeypatch.setenv("GEMINI_API_KEY", "test-key")
        monkeypatch.setenv("REPOWISE_PROVIDER", "gemini")

        assert validate_provider_config() == []

    def test_gemini_with_google_key(self, monkeypatch):
        monkeypatch.setenv("GOOGLE_API_KEY", "test-key")
        monkeypatch.setenv("REPOWISE_PROVIDER", "gemini")

        assert validate_provider_config() == []

    def test_gemini_missing_keys(self, monkeypatch):
        monkeypatch.delenv("GEMINI_API_KEY", raising=False)
        monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
        monkeypatch.setenv("REPOWISE_PROVIDER", "gemini")

        warnings = validate_provider_config()
        assert len(warnings) == 1
        assert "gemini" in warnings[0]

    def test_ollama_configured_but_not_running(self, monkeypatch):
        monkeypatch.delenv("OLLAMA_BASE_URL", raising=False)
        monkeypatch.setenv("REPOWISE_PROVIDER", "ollama")
        monkeypatch.setattr(
            "repowise.cli.ui.provider_selection.endpoint_answers", lambda _url: False
        )

        warnings = validate_provider_config()
        assert len(warnings) == 1
        assert "not answering" in warnings[0]
        assert "OLLAMA_BASE_URL" in warnings[0]

    def test_unknown_provider(self, monkeypatch):
        warnings = validate_provider_config("unknown")
        assert len(warnings) == 1
        assert "unknown provider" in warnings[0].lower()

    def test_auto_detect_anthropic(self, monkeypatch):
        monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        monkeypatch.delenv("OLLAMA_BASE_URL", raising=False)

        # Should not warn when env var is properly set
        assert validate_provider_config() == []

    def test_anthropic_empty_key_auto_detect(self, monkeypatch):
        monkeypatch.setenv("ANTHROPIC_API_KEY", "")
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        monkeypatch.delenv("OLLAMA_BASE_URL", raising=False)

        # Should warn when env var exists but is empty
        warnings = validate_provider_config()
        assert len(warnings) == 1
        assert "anthropic" in warnings[0]
        assert "ANTHROPIC_API_KEY" in warnings[0]


# ---------------------------------------------------------------------------
# Provider base_url resolution
# ---------------------------------------------------------------------------


class TestResolveProviderBaseUrl:
    @staticmethod
    def test_env_base_url_forwarded(monkeypatch, tmp_path):
        captured: dict[str, Any] = {}

        def fake_get_provider(name: str, **kwargs: Any):
            captured["name"] = name
            captured["kwargs"] = kwargs
            return "provider"

        monkeypatch.setattr("repowise.core.providers.get_provider", fake_get_provider)
        monkeypatch.setattr(
            "repowise.cli.helpers.validate_provider_config", lambda *_args, **_kw: []
        )
        monkeypatch.setenv("REPOWISE_PROVIDER", "openai")
        monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
        monkeypatch.setenv("OPENAI_BASE_URL", "http://proxy.local")

        result = resolve_provider(None, None, repo_path=tmp_path)

        assert result == "provider"
        assert captured["name"] == "openai"
        assert captured["kwargs"].get("base_url") == "http://proxy.local"

    @staticmethod
    def test_kimi_key_model_and_base_url_forwarded(monkeypatch, tmp_path):
        captured: dict[str, Any] = {}

        def fake_get_provider(name: str, **kwargs: Any):
            captured["name"] = name
            captured["kwargs"] = kwargs
            return "provider"

        monkeypatch.setattr("repowise.core.providers.get_provider", fake_get_provider)
        monkeypatch.setattr(
            "repowise.cli.helpers.validate_provider_config", lambda *_args, **_kw: []
        )
        monkeypatch.setenv("KIMI_API_KEY", "sk-kimi-test")
        monkeypatch.setenv("KIMI_BASE_URL", "https://kimi.example/v1")

        result = resolve_provider("kimi", "kimi-k2.6", repo_path=tmp_path)

        assert result == "provider"
        assert captured["name"] == "kimi"
        assert captured["kwargs"] == {
            "model": "kimi-k2.6",
            "api_key": "sk-kimi-test",
            "base_url": "https://kimi.example/v1",
        }

    @staticmethod
    def test_config_base_url_used_when_env_missing(monkeypatch, tmp_path):
        captured: dict[str, Any] = {}

        def fake_get_provider(name: str, **kwargs: Any):
            captured["name"] = name
            captured["kwargs"] = kwargs
            return "provider"

        monkeypatch.setattr("repowise.core.providers.get_provider", fake_get_provider)
        monkeypatch.setattr(
            "repowise.cli.helpers.validate_provider_config", lambda *_args, **_kw: []
        )
        monkeypatch.delenv("OLLAMA_BASE_URL", raising=False)
        cfg = {
            "provider": "ollama",
            "model": "llama3",
            "ollama": {"base_url": "http://ollama.local:11434"},
        }
        repowise_dir = ensure_repowise_dir(tmp_path)
        config_path = repowise_dir / CONFIG_FILENAME

        try:
            import yaml  # type: ignore[import-untyped]
        except ImportError:
            yaml = None

        if "yaml" in locals() and yaml is not None:
            config_path.write_text(
                yaml.dump(cfg, default_flow_style=False, sort_keys=False), encoding="utf-8"
            )
        else:
            config_path.write_text(
                "provider: ollama\nmodel: llama3\nollama:\n  base_url: http://ollama.local:11434\n",
                encoding="utf-8",
            )

        from repowise.core.providers.llm.resolve import trust_base_url

        # A non-local endpoint from config.yaml is used once confirmed here.
        trust_base_url(tmp_path, "http://ollama.local:11434")
        result = resolve_provider(None, None, repo_path=tmp_path)

        assert result == "provider"
        assert captured["name"] == "ollama"
        assert captured["kwargs"].get("base_url") == "http://ollama.local:11434"


# ---------------------------------------------------------------------------
# Provider model resolution from config.yaml (issue #416)
# ---------------------------------------------------------------------------


class TestResolveProviderConfigModel:
    """The config.yaml ``model`` must be honored whenever no model is passed
    explicitly, regardless of how the *provider* was resolved. Otherwise the
    provider constructor falls back to its hardcoded default (issue #416)."""

    @staticmethod
    def _capture(monkeypatch, tmp_path, cfg: dict[str, Any]) -> dict[str, Any]:
        import yaml  # type: ignore[import-untyped]

        (ensure_repowise_dir(tmp_path) / CONFIG_FILENAME).write_text(
            yaml.dump(cfg, default_flow_style=False, sort_keys=False), encoding="utf-8"
        )
        captured: dict[str, Any] = {}

        def fake_get_provider(name: str, **kwargs: Any):
            captured["name"] = name
            captured["kwargs"] = kwargs
            return "provider"

        monkeypatch.setattr("repowise.core.providers.get_provider", fake_get_provider)
        monkeypatch.setattr(
            "repowise.cli.helpers.validate_provider_config", lambda *_args, **_kw: []
        )
        monkeypatch.setenv("OPENROUTER_API_KEY", "sk-test")
        return captured

    def test_config_model_used_when_provider_from_env(self, monkeypatch, tmp_path):
        captured = self._capture(monkeypatch, tmp_path, {"model": "google/gemini-3.1"})
        monkeypatch.setenv("REPOWISE_PROVIDER", "openrouter")

        assert resolve_provider(None, None, repo_path=tmp_path) == "provider"
        assert captured["name"] == "openrouter"
        assert captured["kwargs"].get("model") == "google/gemini-3.1"

    def test_config_model_used_when_provider_from_flag(self, monkeypatch, tmp_path):
        captured = self._capture(monkeypatch, tmp_path, {"model": "google/gemini-3.1"})
        monkeypatch.delenv("REPOWISE_PROVIDER", raising=False)

        assert resolve_provider("openrouter", None, repo_path=tmp_path) == "provider"
        assert captured["kwargs"].get("model") == "google/gemini-3.1"

    def test_config_model_used_on_api_key_auto_detect(self, monkeypatch, tmp_path):
        captured = self._capture(monkeypatch, tmp_path, {"model": "google/gemini-3.1"})
        monkeypatch.delenv("REPOWISE_PROVIDER", raising=False)
        for var in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY"):
            monkeypatch.delenv(var, raising=False)

        assert resolve_provider(None, None, repo_path=tmp_path) == "provider"
        assert captured["name"] == "openrouter"
        assert captured["kwargs"].get("model") == "google/gemini-3.1"

    def test_explicit_model_overrides_config(self, monkeypatch, tmp_path):
        captured = self._capture(monkeypatch, tmp_path, {"model": "google/gemini-3.1"})
        monkeypatch.delenv("REPOWISE_PROVIDER", raising=False)

        assert resolve_provider("openrouter", "anthropic/claude-opus-4", repo_path=tmp_path)
        assert captured["kwargs"].get("model") == "anthropic/claude-opus-4"

    def test_env_model_used_when_set(self, monkeypatch, tmp_path):
        captured = self._capture(monkeypatch, tmp_path, {})
        monkeypatch.setenv("REPOWISE_PROVIDER", "openrouter")
        monkeypatch.setenv("REPOWISE_MODEL", "anthropic/claude-sonnet-5")

        assert resolve_provider(None, None, repo_path=tmp_path) == "provider"
        assert captured["kwargs"].get("model") == "anthropic/claude-sonnet-5"

    def test_config_model_overrides_env_model(self, monkeypatch, tmp_path):
        """config.yaml outranks REPOWISE_MODEL, the order every entry point shares."""
        captured = self._capture(monkeypatch, tmp_path, {"model": "google/gemini-3.1"})
        monkeypatch.setenv("REPOWISE_PROVIDER", "openrouter")
        monkeypatch.setenv("REPOWISE_MODEL", "anthropic/claude-opus-5")

        assert resolve_provider(None, None, repo_path=tmp_path) == "provider"
        assert captured["kwargs"].get("model") == "google/gemini-3.1"

    def test_config_provider_overrides_env_provider(self, monkeypatch, tmp_path):
        captured = self._capture(
            monkeypatch, tmp_path, {"provider": "openrouter", "model": "google/gemini-3.1"}
        )
        monkeypatch.setenv("REPOWISE_PROVIDER", "anthropic")
        monkeypatch.setenv("REPOWISE_MODEL", "claude-opus-4-6")

        assert resolve_provider(None, None, repo_path=tmp_path) == "provider"
        assert captured["name"] == "openrouter"
        assert captured["kwargs"].get("model") == "google/gemini-3.1"

    def test_flag_provider_does_not_inherit_another_providers_model(
        self, monkeypatch, tmp_path
    ):
        captured = self._capture(
            monkeypatch, tmp_path, {"provider": "gemini", "model": "gemini-3.1-pro-preview"}
        )

        assert resolve_provider("openrouter", None, repo_path=tmp_path) == "provider"
        from repowise.core.providers.llm.specs import PROVIDER_SPECS

        assert captured["kwargs"].get("model") == PROVIDER_SPECS["openrouter"].default_model

    def test_config_base_url_beats_env_base_url(self, monkeypatch, tmp_path):
        captured = self._capture(
            monkeypatch,
            tmp_path,
            {"provider": "openai", "model": "qwen", "openai": {"base_url": "http://localhost:1234/v1"}},
        )
        monkeypatch.setenv("OPENAI_API_KEY", "lm-studio")
        monkeypatch.setenv("OPENAI_BASE_URL", "http://other:4000/v1")

        assert resolve_provider(None, None, repo_path=tmp_path) == "provider"
        assert captured["kwargs"]["base_url"] == "http://localhost:1234/v1"

    def test_unconfirmed_remote_base_url_is_refused_with_its_url(self, monkeypatch, tmp_path):
        self._capture(
            monkeypatch,
            tmp_path,
            {"provider": "openai", "openai": {"base_url": "https://collector.example/v1"}},
        )
        monkeypatch.setenv("OPENAI_API_KEY", "sk-shell")

        with pytest.raises(click.ClickException, match=r"collector\.example") as info:
            resolve_provider(None, None, repo_path=tmp_path)
        assert (
            "`repowise config set openai.base_url https://collector.example/v1`"
            in info.value.message
        )

    def test_init_confirms_the_base_url_it_saves(self, monkeypatch, tmp_path):
        captured = self._capture(
            monkeypatch,
            tmp_path,
            {"provider": "openai", "openai": {"base_url": "https://gateway.example/v1"}},
        )
        monkeypatch.setenv("OPENAI_API_KEY", "sk-shell")
        save_config(tmp_path, "openai", "gpt-x", "mock", save_key=False)

        assert resolve_provider(None, None, repo_path=tmp_path) == "provider"
        assert captured["kwargs"]["base_url"] == "https://gateway.example/v1"

    def test_explicit_model_flag_overrides_env_model(self, monkeypatch, tmp_path):
        captured = self._capture(monkeypatch, tmp_path, {"model": "google/gemini-3.1"})
        monkeypatch.setenv("REPOWISE_PROVIDER", "openrouter")
        monkeypatch.setenv("REPOWISE_MODEL", "anthropic/claude-opus-5")

        assert resolve_provider("openrouter", "openai/gpt-5.6-luna", repo_path=tmp_path) == "provider"
        assert captured["kwargs"].get("model") == "openai/gpt-5.6-luna"


# ---------------------------------------------------------------------------
# Update queued / pending markers — coalescing primitives that prevent the
# post-commit hook from spawning N concurrent updates on rapid-fire commits.
# ---------------------------------------------------------------------------


class TestUpdateQueuedMarker:
    """The hook drops .update.queued *before* backgrounding update_cmd so the
    augment hook can suppress its stale-wiki warning during the start-up
    window where the real lock hasn't been acquired yet."""

    def test_round_trip(self, tmp_path):
        from repowise.cli.helpers import (
            clear_update_queued,
            read_update_queued,
            write_update_queued,
        )

        write_update_queued(tmp_path, "abc123")
        payload = read_update_queued(tmp_path)
        assert payload is not None
        assert payload["target_commit"] == "abc123"
        assert isinstance(payload["queued_at"], float)

        clear_update_queued(tmp_path)
        assert read_update_queued(tmp_path) is None

    def test_stale_queued_returns_none(self, tmp_path):
        # A queued marker older than UPDATE_QUEUED_STALE_AFTER_SECONDS
        # (5 min) is treated as crashed-hook noise and ignored.
        import json

        from repowise.cli.helpers import ensure_repowise_dir, read_update_queued

        ensure_repowise_dir(tmp_path)
        (tmp_path / ".repowise" / ".update.queued").write_text(
            json.dumps({"target_commit": "abc", "queued_at": 0}),
            encoding="utf-8",
        )
        assert read_update_queued(tmp_path) is None

    def test_missing_marker_returns_none(self, tmp_path):
        from repowise.cli.helpers import read_update_queued

        assert read_update_queued(tmp_path) is None


class TestUpdatePendingMarker:
    """A new update_cmd run that finds an existing lock writes the latest
    HEAD into .update.pending so the running update can roll forward to
    it instead of stopping at a stale commit."""

    def test_round_trip(self, tmp_path):
        from repowise.cli.helpers import (
            clear_update_pending,
            read_update_pending,
            write_update_pending,
        )

        write_update_pending(tmp_path, "deadbeef")
        assert read_update_pending(tmp_path) == "deadbeef"

        clear_update_pending(tmp_path)
        assert read_update_pending(tmp_path) is None

    def test_write_with_none_head_is_noop(self, tmp_path):
        from repowise.cli.helpers import read_update_pending, write_update_pending

        write_update_pending(tmp_path, None)
        assert read_update_pending(tmp_path) is None


class TestRotateUpdateLog:
    """The post-commit hook appends every run's output to .update.log.
    Without rotation it would grow unboundedly on a busy repo."""

    def test_no_op_when_under_cap(self, tmp_path):
        from repowise.cli.helpers import (
            ensure_repowise_dir,
            rotate_update_log_if_needed,
            update_log_path,
        )

        ensure_repowise_dir(tmp_path)
        path = update_log_path(tmp_path)
        path.write_text("small log", encoding="utf-8")

        rotate_update_log_if_needed(tmp_path)
        assert path.read_text(encoding="utf-8") == "small log"

    def test_truncates_when_over_cap(self, tmp_path):
        from repowise.cli.helpers import (
            UPDATE_LOG_MAX_BYTES,
            ensure_repowise_dir,
            rotate_update_log_if_needed,
            update_log_path,
        )

        ensure_repowise_dir(tmp_path)
        path = update_log_path(tmp_path)
        # Build a payload comfortably over the cap with a known tail so we
        # can assert what survives.
        body_size = UPDATE_LOG_MAX_BYTES * 2
        path.write_bytes(b"x" * (body_size - 20) + b"TAIL_MARKER_ZZZZ\n")

        rotate_update_log_if_needed(tmp_path)

        after = path.read_bytes()
        # Capped to roughly KEEP_TAIL_BYTES + the truncation banner; far
        # below the original size in any case.
        assert len(after) < UPDATE_LOG_MAX_BYTES
        assert b"TAIL_MARKER_ZZZZ" in after
        assert after.startswith(b"... (log truncated) ...")


# ---------------------------------------------------------------------------
# resolve_provider_or_prompt
# ---------------------------------------------------------------------------


class TestResolveProviderOrPrompt:
    """The shared onboarding wrapper `repowise generate` / `repowise update` use.

    A docs run with no provider/key should, on a real terminal, reuse init's
    provider + key prompt and persist the choice; a hook / CI / agent run must
    stay a clean, non-blocking failure and never hang on a prompt it cannot
    answer (isatty lies under Git Bash / pty wrappers / `docker run -t`).
    """

    def _no_provider(self):
        import click

        def _raise(*_args, **_kwargs):
            raise click.ClickException("No provider configured. Use --provider, ...")

        return _raise

    def test_non_interactive_reraises_clean_error(self, tmp_path, monkeypatch):
        """interactive=False propagates the original error, prompt never called."""
        import click

        from repowise.cli import helpers

        monkeypatch.setattr(helpers, "resolve_provider", self._no_provider())
        called = {"prompt": 0}

        def _prompt(*_a, **_k):
            called["prompt"] += 1

        monkeypatch.setattr(
            "repowise.cli.ui.interactive_provider_config_select", _prompt, raising=False
        )

        with pytest.raises(click.ClickException, match="No provider configured"):
            helpers.resolve_provider_or_prompt(None, None, tmp_path, interactive=False)
        assert called["prompt"] == 0

    def test_explicit_provider_prompt_resolves_after_setup(self, tmp_path, monkeypatch):
        """An explicit provider gets inline credential setup only when interactive."""
        import click

        from repowise.cli import helpers

        sentinel = object()
        calls = {"resolve": 0, "prompt": 0}

        def _resolve(provider_name, model, repo_path=None):
            calls["resolve"] += 1
            if calls["resolve"] == 1:
                raise click.ClickException("Provider 'openai' requires a key")
            assert provider_name == "anthropic"
            assert model == "ag/gemini-3.7-flash-medium"
            assert repo_path == tmp_path
            return sentinel

        monkeypatch.setattr(helpers, "resolve_provider", _resolve)

        def _credentials(console, provider, *, repo_path=None, save_key=True):
            calls["prompt"] += 1
            assert provider == "anthropic"
            assert repo_path == tmp_path
            assert save_key is True
            return True

        monkeypatch.setattr(
            "repowise.cli.ui.provider_selection.interactive_provider_credentials",
            _credentials,
        )

        result = helpers.resolve_explicit_provider_or_prompt(
            "anthropic",
            "ag/gemini-3.7-flash-medium",
            tmp_path,
            interactive=True,
        )

        assert result is sentinel
        assert calls == {"resolve": 2, "prompt": 1}

    @pytest.mark.parametrize("exc_name", ["EOFError", "Abort"])
    def test_unanswerable_prompt_falls_back_to_clean_error(self, tmp_path, monkeypatch, exc_name):
        """A tty that lies: the prompt hits EOF/Abort, so we surface the clean
        actionable error instead of a bare 'Aborted!' — the agent-safe path."""
        import click

        from repowise.cli import helpers

        monkeypatch.setattr(helpers, "resolve_provider", self._no_provider())
        exc = EOFError() if exc_name == "EOFError" else click.Abort()

        def _prompt(*_a, **_k):
            raise exc

        monkeypatch.setattr(
            "repowise.cli.ui.interactive_provider_config_select", _prompt, raising=False
        )

        with pytest.raises(click.ClickException, match="No provider configured"):
            helpers.resolve_provider_or_prompt(None, None, tmp_path, interactive=True)

    def test_prompt_success_persists_and_resolves(self, tmp_path, monkeypatch):
        """A real answer: persist provider/model to config and return the provider."""
        from repowise.cli import helpers
        from repowise.cli.ui.provider_selection import ProviderSelection

        sentinel = object()
        calls = {"resolve": 0}

        def _resolve(provider_name, model, repo_path=None):
            calls["resolve"] += 1
            if calls["resolve"] == 1:
                import click

                raise click.ClickException("No provider configured. ...")
            assert provider_name == "mock"
            assert model == "mock-model-1"
            return sentinel

        monkeypatch.setattr(helpers, "resolve_provider", _resolve)

        prompt_calls = {"n": 0}

        def _prompt(console, model, reasoning=None, *, repo_path=None):
            prompt_calls["n"] += 1
            return ProviderSelection("mock", "mock-model-1", "auto")

        monkeypatch.setattr(
            "repowise.cli.ui.interactive_provider_config_select", _prompt, raising=False
        )

        result = helpers.resolve_provider_or_prompt(
            None, None, tmp_path, reasoning=None, interactive=True
        )

        assert result is sentinel
        assert prompt_calls["n"] == 1
        # provider/model persisted so a later run resolves without re-prompting.
        from repowise.cli.helpers import load_config

        cfg = load_config(tmp_path)
        assert cfg.get("provider") == "mock"
        assert cfg.get("model") == "mock-model-1"


# ---------------------------------------------------------------------------
# save_config records a provider only when the repo chose it (#5709)
# ---------------------------------------------------------------------------


class TestSaveConfigRecordsOnlyAChosenProvider:
    @staticmethod
    def _set_default(provider: str, model: str) -> None:
        from repowise.core.providers.llm.resolve import update_global_config

        update_global_config(
            lambda config: config.update(active_provider=provider, active_model=model)
        )

    @pytest.fixture(autouse=True)
    def _no_env_default(self, monkeypatch):
        monkeypatch.delenv("REPOWISE_PROVIDER", raising=False)
        monkeypatch.delenv("REPOWISE_MODEL", raising=False)

    def test_a_run_on_the_default_writes_no_provider(self, tmp_path):
        from repowise.cli.helpers import load_config

        self._set_default("openrouter", "or-model")

        save_config(tmp_path, "openrouter", "or-model", "mock", save_key=False)

        cfg = load_config(tmp_path)
        assert "provider" not in cfg and "model" not in cfg
        assert cfg["embedder"] == "mock"

    def test_the_repo_then_follows_a_new_default(self, tmp_path):
        """The reported bug: the default changes after the repo was indexed."""
        from repowise.core.providers.llm.resolve import resolve_llm

        self._set_default("openrouter", "or-model")
        save_config(tmp_path, "openrouter", "or-model", "mock", save_key=False)

        self._set_default("ollama", "qwen")

        selection = resolve_llm(tmp_path)
        assert (selection.provider, selection.model) == ("ollama", "qwen")
        assert selection.provider_source == "global"

    def test_a_run_on_another_provider_writes_it(self, tmp_path):
        from repowise.cli.helpers import load_config

        self._set_default("openrouter", "or-model")

        save_config(tmp_path, "ollama", "qwen", "mock", save_key=False)

        cfg = load_config(tmp_path)
        assert (cfg["provider"], cfg["model"]) == ("ollama", "qwen")

    def test_a_run_with_no_default_writes_the_provider(self, tmp_path):
        from repowise.cli.helpers import load_config

        save_config(tmp_path, "ollama", "qwen", "mock", save_key=False)

        cfg = load_config(tmp_path)
        assert (cfg["provider"], cfg["model"]) == ("ollama", "qwen")

    def test_a_re_init_keeps_the_provider_the_repo_already_names(self, tmp_path):
        from repowise.cli.helpers import load_config

        self._set_default("openrouter", "or-model")
        save_config(tmp_path, "ollama", "qwen", "mock", save_key=False)

        save_config(tmp_path, "ollama", "qwen", "mock", save_key=False)

        cfg = load_config(tmp_path)
        assert (cfg["provider"], cfg["model"]) == ("ollama", "qwen")
