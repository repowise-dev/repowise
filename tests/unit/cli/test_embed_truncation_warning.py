"""CLI summary warnings when embedding inputs exceed EMBED_TEXT_MAX_CHARS (issue #7051)."""

from __future__ import annotations

import logging
import subprocess
from pathlib import Path

from click.testing import CliRunner

from repowise.cli.commands.update_cmd import command as update_command_mod
from repowise.cli.commands.update_cmd.command import UpdateOutcome
from repowise.cli.main import cli
from repowise.cli.providers.vector_store import truncated_embed_warning
from repowise.core.persistence.vector_store import (
    EMBED_TEXT_MAX_CHARS,
    cap_embed_text,
    reset_truncated_embed_count,
)

#: ``mock`` resolves to :class:`KeylessEmbedder`, whose truncation tally is now
#: suppressed (issue #7438), so a test that wants the warning has to run a
#: semantic embedder. The CLI's ``--embedder`` choices are fixed, so the test
#: swaps the constructed embedder instead of the name.


def _use_semantic_test_embedder(monkeypatch) -> None:
    """Make a ``--embedder mock`` init embed with the semantic MockEmbedder."""
    from repowise.cli.commands.init_cmd import generation
    from repowise.core.providers.embedding.base import MockEmbedder

    real_build_embedder = generation.build_embedder

    def _build_embedder(name, repo_path=None, **kwargs):
        if name == "mock":
            return MockEmbedder()
        return real_build_embedder(name, repo_path, **kwargs)

    monkeypatch.setattr(generation, "build_embedder", _build_embedder)


def test_truncated_embed_warning_formats_singular_and_plural() -> None:
    assert truncated_embed_warning(0) is None
    assert truncated_embed_warning(1) == (
        "1 page was longer than the 16,000-character embedding input "
        "and was embedded from its start. Run with -v to list it."
    )
    assert truncated_embed_warning(3) == (
        "3 pages were longer than the 16,000-character embedding input "
        "and were embedded from their start. Run with -v to list them."
    )


def _git_commit_big_repo(repo: Path) -> None:
    lines = []
    for idx in range(400):
        lines.append(
            f"def documented_helper_{idx}(value: int) -> int:\n"
            f'    """Compute deterministic documented helper result #{idx} for input validation."""\n'
            f"    return value + {idx}\n\n"
        )
    (repo / "big.py").write_text("".join(lines), encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
    subprocess.run(["git", "add", "big.py"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True)


def test_init_emits_one_summary_warning_and_no_raw_log_without_verbose(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("REPOWISE_SKIP_EDITOR_SETUP", "1")
    monkeypatch.setenv("REPOWISE_NO_UPDATE_CHECK", "1")
    _use_semantic_test_embedder(monkeypatch)
    _git_commit_big_repo(tmp_path)

    core_logger = logging.getLogger("repowise.core")
    prev_level = core_logger.level
    try:
        result = CliRunner(mix_stderr=False).invoke(
            cli,
            [
                "init",
                str(tmp_path),
                "--no-workspace",
                "--no-prose",
                "--embedder",
                "mock",
                "-y",
                "--no-editor-setup",
                "--no-hook",
                "--no-distill-hook",
            ],
        )
    finally:
        core_logger.setLevel(prev_level)
        reset_truncated_embed_count()

    assert result.exit_code == 0, result.stdout + result.stderr
    assert "embed_text_truncated" not in result.stdout
    assert "embed_text_truncated" not in result.stderr
    normalized_stderr = " ".join(result.stderr.split())
    assert "Warning:" in normalized_stderr
    assert "longer than the 16,000-character embedding input" in normalized_stderr
    assert "Run with -v to list" in normalized_stderr


def test_init_verbose_surfaces_per_page_truncation_log(tmp_path: Path, monkeypatch, caplog) -> None:
    monkeypatch.setenv("REPOWISE_SKIP_EDITOR_SETUP", "1")
    monkeypatch.setenv("REPOWISE_NO_UPDATE_CHECK", "1")
    _use_semantic_test_embedder(monkeypatch)
    _git_commit_big_repo(tmp_path)

    core_logger = logging.getLogger("repowise.core")
    prev_level = core_logger.level
    try:
        with caplog.at_level(logging.DEBUG, logger="repowise.core"):
            result = CliRunner(mix_stderr=False).invoke(
                cli,
                [
                    "init",
                    str(tmp_path),
                    "--no-workspace",
                    "--no-prose",
                    "--embedder",
                    "mock",
                    "-v",
                    "-y",
                    "--no-editor-setup",
                    "--no-hook",
                    "--no-distill-hook",
                ],
            )
    finally:
        core_logger.setLevel(prev_level)
        reset_truncated_embed_count()

    assert result.exit_code == 0, result.stdout + result.stderr
    assert any("embed_text_truncated" in r.getMessage() for r in caplog.records)


def test_init_keyless_run_does_not_warn_about_truncation(tmp_path: Path, monkeypatch) -> None:
    """A keyless run embeds nothing semantic, so a cut page is a non-problem (#7438)."""
    monkeypatch.setenv("REPOWISE_SKIP_EDITOR_SETUP", "1")
    monkeypatch.setenv("REPOWISE_NO_UPDATE_CHECK", "1")
    _git_commit_big_repo(tmp_path)

    core_logger = logging.getLogger("repowise.core")
    prev_level = core_logger.level
    try:
        result = CliRunner(mix_stderr=False).invoke(
            cli,
            [
                "init",
                str(tmp_path),
                "--no-workspace",
                "--no-prose",
                "--embedder",
                "mock",
                "-y",
                "--no-editor-setup",
                "--no-hook",
                "--no-distill-hook",
            ],
        )
    finally:
        core_logger.setLevel(prev_level)
        reset_truncated_embed_count()

    assert result.exit_code == 0, result.stdout + result.stderr
    normalized_stderr = " ".join(result.stderr.split())
    assert "longer than the 16,000-character embedding input" not in normalized_stderr
    assert "Run with -v to list" not in normalized_stderr


def test_update_emits_summary_warning_for_truncated_pages(tmp_path: Path, monkeypatch) -> None:
    warnings_seen: list[str] = []
    monkeypatch.setattr("repowise.cli._helpers.console.warn", warnings_seen.append)
    monkeypatch.setattr(update_command_mod, "_prepare_repo", lambda _p: None)
    monkeypatch.setattr(update_command_mod, "refuse_user_config_root", lambda _p: None)
    monkeypatch.setattr(
        "repowise.cli.commands.sources_cmd.sync_after_update", lambda *_a, **_k: None
    )
    monkeypatch.setattr(update_command_mod, "_sync_workspace_entry", lambda *_a, **_k: None)

    def _fake_update(_opts, _run):
        cap_embed_text("file_page:big.py", "x" * (EMBED_TEXT_MAX_CHARS + 50))
        return UpdateOutcome.REGENERATED

    monkeypatch.setattr(update_command_mod, "_update_single_repo", _fake_update)

    core_logger = logging.getLogger("repowise.core")
    prev_level = core_logger.level
    try:
        outcome = update_command_mod.run_update(
            path=str(tmp_path),
            provider_name=None,
            model=None,
            since=None,
            reasoning=None,
            cascade_budget=None,
            dry_run=False,
            workspace=False,
            no_workspace=True,
            repo_alias=None,
        )
    finally:
        core_logger.setLevel(prev_level)
        reset_truncated_embed_count()

    assert outcome == UpdateOutcome.REGENERATED
    assert warnings_seen == [
        "1 page was longer than the 16,000-character embedding input "
        "and was embedded from its start. Run with -v to list it."
    ]
