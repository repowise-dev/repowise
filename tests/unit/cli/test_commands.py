"""Unit tests for CLI commands using CliRunner."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from repowise.cli import __version__
from repowise.cli.commands.generate_cmd.command import _write_state
from repowise.cli.main import cli


@pytest.fixture
def runner():
    return CliRunner()


def test_generate_state_preserves_sync_commit_when_head_is_unavailable():
    state = {"last_sync_commit": "known-good-commit"}
    outcome = SimpleNamespace(total_pages=1, remaining_template_pages=0, generated_pages=[])
    provider = SimpleNamespace(provider_name="mock", model_name="mock")

    with (
        patch(
            "repowise.cli.commands.generate_cmd.command.get_head_commit",
            return_value=None,
        ),
        patch("repowise.cli.commands.generate_cmd.command.save_state"),
    ):
        _write_state(Path("/tmp/not-a-git-repository"), state, provider, outcome)

    assert state["last_sync_commit"] == "known-good-commit"


# ---------------------------------------------------------------------------
# Basic CLI tests
# ---------------------------------------------------------------------------


class TestCliBasics:
    def test_version(self, runner):
        result = runner.invoke(cli, ["--version"])
        assert result.exit_code == 0
        assert "repowise" in result.output
        assert __version__ in result.output

    def test_help(self, runner):
        result = runner.invoke(cli, ["--help"])
        assert result.exit_code == 0
        assert "repowise" in result.output

    def test_init_help(self, runner):
        result = runner.invoke(cli, ["init", "--help"])
        assert result.exit_code == 0
        assert "--provider" in result.output
        assert "--dry-run" in result.output
        assert "--skip-tests" in result.output
        assert "--reasoning" in result.output
        assert "xhigh" in result.output
        assert "--codex" in result.output
        assert "--agents" in result.output
        assert "--no-workspace" in result.output

    def test_update_help(self, runner):
        result = runner.invoke(cli, ["update", "--help"])
        assert result.exit_code == 0
        assert "--since" in result.output
        assert "--reasoning" in result.output
        assert "xhigh" in result.output

    def test_search_help(self, runner):
        result = runner.invoke(cli, ["search", "--help"])
        assert result.exit_code == 0
        assert "--mode" in result.output

    def test_reindex_help(self, runner):
        result = runner.invoke(cli, ["reindex", "--help"])
        assert result.exit_code == 0
        assert "--embedder" in result.output
        assert "mock" in result.output

    def test_export_help(self, runner):
        result = runner.invoke(cli, ["export", "--help"])
        assert result.exit_code == 0
        assert "--format" in result.output

    def test_status_help(self, runner):
        result = runner.invoke(cli, ["status", "--help"])
        assert result.exit_code == 0

    def test_doctor_help(self, runner):
        result = runner.invoke(cli, ["doctor", "--help"])
        assert result.exit_code == 0

    def test_watch_help(self, runner):
        result = runner.invoke(cli, ["watch", "--help"])
        assert result.exit_code == 0
        assert "--debounce" in result.output
        assert "--verbose" in result.output


# ---------------------------------------------------------------------------
# Stub commands
# ---------------------------------------------------------------------------


class TestStubs:
    def test_serve_help(self, runner):
        result = runner.invoke(cli, ["serve", "--help"])
        assert result.exit_code == 0
        assert "--port" in result.output

    def test_mcp_help(self, runner):
        result = runner.invoke(cli, ["mcp", "--help"])
        assert result.exit_code == 0
        assert "--transport" in result.output
        assert "stdio" in result.output


# ---------------------------------------------------------------------------
# Error cases
# ---------------------------------------------------------------------------


class TestErrorCases:
    def test_init_nonexistent_path(self, runner, tmp_path):
        bad_path = str(tmp_path / "nonexistent")
        result = runner.invoke(cli, ["init", bad_path])
        assert result.exit_code != 0

    @staticmethod
    def _clear_provider_env_impl(monkeypatch):
        for var in (
            "ANTHROPIC_API_KEY",
            "OPENAI_API_KEY",
            "OPENROUTER_API_KEY",
            "DEEPSEEK_API_KEY",
            "KIMI_API_KEY",
            "GOOGLE_API_KEY",
            "GEMINI_API_KEY",
            "OLLAMA_BASE_URL",
            "LITELLM_API_KEY",
            "REPOWISE_PROVIDER",
        ):
            monkeypatch.delenv(var, raising=False)

    def test_init_no_provider_falls_back_to_templates(self, runner, tmp_path, monkeypatch):
        """init with no provider renders the wiki from structure instead of dying.

        Workspace init, workspace update and the OSS server have all degraded
        this way since #999; single-repo init was the last path that refused to
        run without a key. An explicitly named --provider still errors, which
        the test below covers.
        """
        self._clear_provider_env_impl(monkeypatch)
        (tmp_path / "app.py").write_text("def main():\n    return 1\n", encoding="utf-8")
        result = runner.invoke(cli, ["init", str(tmp_path)])
        assert result.exit_code == 0, result.output
        assert "No model configured" in result.output
        # Built from code: `generate` is the model step, not the fast-to-full one.
        out = " ".join(result.output.split())
        assert "run repowise generate to have a model write it" in out
        assert "update --full" not in out

    def test_init_explicit_provider_still_errors(self, runner, tmp_path, monkeypatch):
        """A named --provider that cannot resolve is a real error, not a fallback.

        The user asked for that provider by name, so silently rendering
        templates instead would hide the thing they need to fix.
        """
        self._clear_provider_env_impl(monkeypatch)
        result = runner.invoke(cli, ["init", str(tmp_path), "--provider", "anthropic"])
        assert result.exit_code != 0

    def test_init_empty_provider_env_is_unset(self, runner, tmp_path, monkeypatch):
        """``REPOWISE_PROVIDER=""`` means unset, not a provider named ''.

        CI matrices and agent harnesses declare empty env vars routinely, and
        this used to reach get_provider('') and raise a bare ValueError.
        """
        self._clear_provider_env_impl(monkeypatch)
        monkeypatch.setenv("REPOWISE_PROVIDER", "")
        (tmp_path / "app.py").write_text("def main():\n    return 1\n", encoding="utf-8")
        result = runner.invoke(cli, ["init", str(tmp_path)])
        assert result.exit_code == 0, result.output
        assert "Unknown provider" not in result.output

    def test_status_no_repowise_dir(self, runner, tmp_path):
        result = runner.invoke(cli, ["status", str(tmp_path)])
        assert result.exit_code == 0
        assert "No .repowise/" in result.output

    def test_update_no_state(self, runner, tmp_path):
        """update without prior init should error."""
        (tmp_path / ".repowise").mkdir()
        result = runner.invoke(cli, ["update", str(tmp_path)])
        assert result.exit_code != 0


class TestInitNoWorkspaceFlag:
    """Tests for ``repowise init --no-workspace``."""

    def test_no_workspace_forces_single_repo(self, runner, tmp_path, monkeypatch):
        """--no-workspace skips the workspace branch even when scan returns >1 repo."""
        from unittest.mock import MagicMock, patch

        # Simulate a workspace with two repos detected.
        fake_repo = MagicMock()
        fake_repo.path = tmp_path
        fake_scan = MagicMock()
        fake_scan.repos = [fake_repo, MagicMock()]  # 2 repos -> would trigger workspace

        workspace_entered = []

        def fake_workspace_init(**kwargs):
            workspace_entered.append(True)

        # Patch scan_for_repos so we control what it returns, and patch
        # _workspace_init so we can detect if the workspace branch runs.
        with (
            patch(
                "repowise.core.workspace.scan_for_repos",
                return_value=fake_scan,
            ),
            patch(
                "repowise.cli.commands.init_cmd.command._workspace_init",
                side_effect=fake_workspace_init,
            ),
        ):
            # Without --no-workspace the workspace branch should be entered.
            result = runner.invoke(cli, ["init", str(tmp_path)])
            assert workspace_entered, "expected workspace branch without --no-workspace"

            workspace_entered.clear()

            # With --no-workspace the workspace branch must NOT be entered.
            result = runner.invoke(cli, ["init", "--no-workspace", str(tmp_path)])
            assert not workspace_entered, (
                f"--no-workspace should skip workspace branch, but it was entered. "
                f"exit_code={result.exit_code}, output={result.output}"
            )

    def test_no_workspace_in_help(self, runner):
        """--no-workspace flag is documented in init --help output."""
        result = runner.invoke(cli, ["init", "--help"])
        assert result.exit_code == 0
        assert "--no-workspace" in result.output


class TestInitYesFlag:
    """Tests that -y/--yes makes init fully non-interactive."""

    def test_yes_skips_offer_hook_install(self):
        """offer_hook_install returns immediately when yes=True, never calling click.confirm."""
        from pathlib import Path
        from unittest.mock import patch

        from repowise.cli.commands.init_cmd._interactive import offer_hook_install

        console_mock = type(
            "C", (), {"print": lambda self, *a, **kw: None, "line": lambda self: None}
        )()

        with patch(
            "click.confirm", side_effect=AssertionError("should not prompt")
        ) as mock_confirm:
            # With yes=True and a TTY-like stdin, confirm must never be called.
            offer_hook_install(console_mock, [Path("/tmp/repo")], yes=True)
            mock_confirm.assert_not_called()

    def test_yes_skips_offer_distill_rewrite_hook_when_flag_is_none(self):
        """offer_distill_rewrite_hook skips any prompt when yes=True and flag=None."""
        from pathlib import Path
        from unittest.mock import patch

        from repowise.cli.commands.init_cmd._interactive import offer_distill_rewrite_hook

        console_mock = type(
            "C", (), {"print": lambda self, *a, **kw: None, "line": lambda self: None}
        )()

        with patch(
            "click.confirm", side_effect=AssertionError("should not prompt")
        ) as mock_confirm:
            offer_distill_rewrite_hook(console_mock, [Path("/tmp/repo")], flag=None, yes=True)
            mock_confirm.assert_not_called()

    def test_yes_skips_wiki_style_prompt(self, runner, tmp_path, monkeypatch):
        """With -y, the wiki-style interactive prompt is never shown."""
        from unittest.mock import MagicMock, patch

        # Single-repo scan (no workspace branch).
        fake_repo = MagicMock()
        fake_repo.path = tmp_path
        fake_scan = MagicMock()
        fake_scan.repos = [fake_repo]

        prompt_called = []

        def _fake_prompt_wiki_style(_console):
            prompt_called.append(True)
            return "comprehensive"

        with (
            patch(
                "repowise.core.workspace.scan_for_repos",
                return_value=fake_scan,
            ),
            patch(
                "repowise.cli.ui.mode_selection.prompt_wiki_style",
                side_effect=_fake_prompt_wiki_style,
            ),
            patch(
                "repowise.cli.commands.init_cmd._prepare._resolve_provider_stage",
                side_effect=Exception("stop early"),
            ),
        ):
            runner.invoke(cli, ["init", "-y", "--index-only", str(tmp_path)])
            assert not prompt_called, "-y should bypass the wiki-style interactive prompt"

    def test_yes_skips_plan_screen_on_tty(self, runner, tmp_path):
        """With -y on a TTY, the plan screen is never shown.

        Without the ``and not yes`` guard on ``is_interactive`` a scripted
        ``init -y`` would still block on the plan screen whenever stdin
        happens to be a TTY.
        """
        from unittest.mock import MagicMock, patch

        fake_repo = MagicMock()
        fake_repo.path = tmp_path
        fake_scan = MagicMock()
        fake_scan.repos = [fake_repo]

        mode_select_called = []

        with (
            patch(
                "repowise.core.workspace.scan_for_repos",
                return_value=fake_scan,
            ),
            patch("sys.stdin.isatty", return_value=True),
            patch(
                "repowise.cli.commands.init_cmd._plan.run_plan_screen",
                side_effect=lambda *_a, **_kw: mode_select_called.append(True),
            ),
            # Stop before the real pipeline runs.
            patch(
                "repowise.cli.commands.init_cmd._prepare._resolve_provider_stage",
                side_effect=Exception("stop early"),
            ),
        ):
            runner.invoke(cli, ["init", "-y", str(tmp_path)])
            assert not mode_select_called, (
                "-y must bypass the plan screen even on a TTY"
            )


class TestBuildFilteredChangedPaths:
    def test_excludes_matching_patterns(self):
        from unittest.mock import MagicMock

        from repowise.cli.commands.update_cmd import _build_filtered_changed_paths

        fds = [
            MagicMock(path="src/main.py"),
            MagicMock(path=".claude/config.yml"),
            MagicMock(path="tools/build.sh"),
        ]
        result = _build_filtered_changed_paths(fds, [".claude/", "tools/"])
        assert result == ["src/main.py"]

    def test_no_patterns_returns_all(self):
        from unittest.mock import MagicMock

        from repowise.cli.commands.update_cmd import _build_filtered_changed_paths

        fds = [MagicMock(path="src/main.py"), MagicMock(path=".claude/config.yml")]
        result = _build_filtered_changed_paths(fds, [])
        assert result == ["src/main.py", ".claude/config.yml"]


class TestRescoreFailureFingerprint:
    def test_failed_rescore_does_not_advance_fingerprint(self, tmp_path, monkeypatch):
        """A failed re-score must not persist the new fingerprint, so the next
        update retries instead of treating the config change as handled."""
        import json

        from repowise.cli.commands import update_cmd

        def _boom(coro):
            coro.close()  # avoid 'coroutine never awaited' warning
            raise RuntimeError("db down")

        # _run_full_health_rescore now lives in update_cmd.persistence, which
        # is where it looks up run_async — patch the name there.
        monkeypatch.setattr(update_cmd.persistence, "run_async", _boom)
        (tmp_path / "f.py").write_text("x = 1\n", encoding="utf-8")

        with pytest.raises(RuntimeError, match="db down"):
            update_cmd._run_full_health_rescore(
                tmp_path, [], {"last_sync_commit": "base"}, "head1", "NEWFP"
            )

        state_file = tmp_path / ".repowise" / "state.json"
        if state_file.exists():
            assert json.loads(state_file.read_text()).get("config_fingerprint") != "NEWFP"


def _config_page(page_id: str):
    from types import SimpleNamespace

    return SimpleNamespace(
        page_id=page_id,
        title=page_id,
        page_type="file_page",
        target_path=f"{page_id}.py",
        summary="",
        content="body",
        metadata={},
        digest=None,
    )


class _FailingStore:
    async def embed_batch(self, items):
        raise ConnectionError("embedder unreachable")


def test_config_embed_failure_is_counted_not_raised():
    """A config-driven re-embed that fails reports a count; the run carries on.

    Raising here kept the sync pointer behind, so a broken embedder failed
    every later update before anything was saved.
    """
    from repowise.cli.commands.update_cmd.command import _embed_config_pages

    pages = [_config_page("a"), _config_page("b")]

    outcome = _embed_config_pages(_FailingStore(), pages)

    assert (len(outcome.failed), outcome.error_type) == (2, "ConnectionError")


def test_config_vector_store_routes_failed_embeds_to_the_embed_failed_exit(monkeypatch):
    from types import SimpleNamespace

    from repowise.cli.commands.update_cmd import command

    monkeypatch.setattr(command, "_build_update_vector_store", lambda *a, **k: _FailingStore())
    monkeypatch.setattr(command, "_vector_refresh_required", lambda run: True)
    run = SimpleNamespace(
        config=SimpleNamespace(traversal_changed=False, generation_changed=True),
        repo_path=None,
        cfg={},
        degraded=[],
    )
    pages = SimpleNamespace(
        docs_deferred=False,
        pages=[_config_page("a"), _config_page("b")],
        render_stats={"embed_failed_pages": 1},
    )

    command._config_vector_store(run, pages)

    # Not summed with the render step's count: both cover the same pages.
    assert pages.render_stats["embed_failed_pages"] == 2
    assert pages.render_stats["embed_error_type"] == "ConnectionError"
    # Not degraded, which a config rebuild would turn into an abort.
    assert run.degraded == []


def test_config_run_defers_structure_page_embeds_to_the_config_re_embed(monkeypatch):
    """Structure pages rendered on a config run are embedded once, at persist.

    Embedding them at render time put a failed embed into ``degraded``, which a
    config run turns into an abort before anything is saved.
    """
    from types import SimpleNamespace

    from repowise.cli.commands.update_cmd import command, deterministic

    calls: dict[str, bool] = {}
    kg_data = {"layers": []}

    def _pages(**kwargs):
        calls["pages"] = kwargs.get("embed_during_generation", True)
        # The stored file still holds the graph of the run before.
        assert kwargs["kg_data"] is kg_data
        return []

    def _page_ids(**kwargs):
        calls["page_ids"] = kwargs.get("embed_during_generation", True)
        assert kwargs["kg_data"] is kg_data
        return []

    monkeypatch.setattr(deterministic, "regenerate_deterministic_pages", _pages)
    monkeypatch.setattr(deterministic, "regenerate_deterministic_page_ids", _page_ids)
    monkeypatch.setattr(command, "structure_ids_to_render", lambda run, prior: {"scc:1"})
    run = SimpleNamespace(
        config=SimpleNamespace(generation_changed=True),
        **{
            name: None
            for name in ["repo_path", "parsed_files", "source_map", "graph_builder", "repo_structure", "render_git_meta", "git_decay_map", "cfg", "degraded", "dead_code_report"]
        },
        kg_data=kg_data,
        affected=SimpleNamespace(regenerate=[]),
    )

    command._render_template_page_set(
        SimpleNamespace(concurrency=1),
        run,
        SimpleNamespace(render_stats={}),
        {},
        full_scope=False,
    )

    assert calls == {"pages": False, "page_ids": False}


class TestBuildRepoGraph:
    """The shared traverse/parse/build helper used by both the incremental
    rebuild and the config-triggered re-score paths."""

    def test_reports_parse_skips_instead_of_swallowing(self, tmp_path, monkeypatch):
        """Files that fail to parse are skipped and surfaced as a count."""
        from repowise.cli.commands import update_cmd
        from repowise.core.ingestion import ASTParser

        (tmp_path / "good.py").write_text("x = 1\n", encoding="utf-8")
        (tmp_path / "bad.py").write_text("y = 2\n", encoding="utf-8")

        real_parse = ASTParser.parse_file

        def _maybe_raise(self, fi, source, *facts):
            if fi.path.endswith("bad.py"):
                raise ValueError("boom")
            return real_parse(self, fi, source, *facts)

        monkeypatch.setattr(ASTParser, "parse_file", _maybe_raise)
        # The patch above cannot reach a spawned parse worker, so run the
        # pool's in-process fallback, where it applies.
        from repowise.core.pipeline.phases import ingestion as ing

        def _no_pool(*_args, **_kwargs):
            raise OSError("no pool in this test")

        monkeypatch.setattr(ing, "run_with_deadline", _no_pool)

        printed: list[str] = []

        class _FakeConsole:
            def print(self, *args, **kwargs):
                printed.append(" ".join(str(a) for a in args))

        # _build_repo_graph now lives in update_cmd.incremental, which is where
        # it looks up console — patch the name there.
        monkeypatch.setattr(update_cmd.incremental, "console", _FakeConsole())

        parsed_files, _src, graph_builder, _struct, _count = update_cmd._build_repo_graph(
            tmp_path, []
        )

        paths = [pf.file_info.path for pf in parsed_files]
        assert any(p.endswith("good.py") for p in paths)
        assert not any(p.endswith("bad.py") for p in paths)
        assert "bad.py" in graph_builder.traversed_file_paths
        assert any("Skipped" in line for line in printed)

    def test_includes_framework_edge_step(self, tmp_path, monkeypatch):
        """The shared path always runs the framework-aware synthetic edge step,
        so the re-score graph matches the incremental rebuild graph."""
        from repowise.cli.commands import update_cmd
        from repowise.core.ingestion import GraphBuilder

        (tmp_path / "good.py").write_text("x = 1\n", encoding="utf-8")

        monkeypatch.setattr(
            "repowise.core.ingestion.tech_stack.detect_tech_stack",
            lambda _p, _units=None: [],
        )

        calls: list = []
        real_add = GraphBuilder.add_framework_edges

        def _spy(self, names):
            calls.append(list(names))
            return real_add(self, names)

        monkeypatch.setattr(GraphBuilder, "add_framework_edges", _spy)

        update_cmd._build_repo_graph(tmp_path, [])

        assert calls, "framework-edge step must run in the shared rebuild path"


def test_required_vector_refresh_rejects_incompatible_existing_store(
    tmp_path, monkeypatch
):
    import repowise.cli.providers as providers
    from repowise.cli.commands.update_cmd.incremental import _build_update_vector_store
    from repowise.core.persistence.vector_store import NumpyVectorStore

    store = NumpyVectorStore(tmp_path / ".repowise" / "vectors", embedder=object())
    asyncio.run(store.upsert_vectors([("page", [1.0] * 8, {"title": "Page"})]))
    monkeypatch.setattr(providers, "build_embedder", lambda *_args, **_kwargs: object())
    monkeypatch.setattr(providers, "resolve_embedder", lambda *_args, **_kwargs: "mock")
    monkeypatch.setattr(providers, "build_vector_store", lambda *_args, **_kwargs: None)
    degraded: list[str] = []

    with pytest.raises(RuntimeError, match="cannot safely refresh"):
        _build_update_vector_store(tmp_path, {"embedder": "mock"}, degraded, required=True)

    assert degraded and "cannot safely refresh" in degraded[0]


def test_delete_empties_the_repositorys_vector_stores(tmp_path):
    """Every vector left after the repository's rows are gone is an orphan."""
    from repowise.cli.commands.delete_cmd import _remove_vector_stores
    from repowise.core.persistence.vector_store import NumpyVectorStore

    store = NumpyVectorStore(tmp_path / ".repowise" / "vectors", embedder=object())
    asyncio.run(store.upsert_vectors([("page", [1.0] * 8, {"title": "Page"})]))
    asyncio.run(store.list_page_ids())  # a reader loaded it: it holds no file open
    (tmp_path / ".repowise" / "lancedb" / "wiki_pages.lance").mkdir(parents=True)
    (tmp_path / ".repowise" / "wiki.db").write_bytes(b"")

    asyncio.run(_remove_vector_stores(str(tmp_path)))

    # Emptied under the writer lock, with a manifest left so a LanceDB store
    # an older process still holds open never reads as needing a reindex.
    assert asyncio.run(store.list_page_ids()) == set()
    assert (tmp_path / ".repowise" / "vectors" / "manifest.json").is_file()
    assert not (tmp_path / ".repowise" / "lancedb").exists()
    assert (tmp_path / ".repowise" / "wiki.db").exists()
