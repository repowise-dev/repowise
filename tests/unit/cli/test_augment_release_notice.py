"""The SessionStart hook names a newer release to the person, from the cached check."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from click.testing import CliRunner

from repowise.cli.commands.augment_cmd import release_notice as rn
from repowise.cli.main import cli


def _cache(latest: str, *, age_s: float = 0) -> None:
    home = Path.home() / ".repowise"
    home.mkdir(parents=True, exist_ok=True)
    (home / "update-check.json").write_text(
        json.dumps({"checked_at": time.time() - age_s, "latest_version": latest, "error": None}),
        encoding="utf-8",
    )


@pytest.fixture(autouse=True)
def _running(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("repowise.cli.__version__", "0.63.0")
    monkeypatch.setattr(
        "repowise.core.upgrade.release.running_upgrade_command", lambda: "pipx upgrade repowise"
    )
    monkeypatch.setattr(rn.sys, "platform", "linux")


def test_a_newer_cached_release_is_named_once_a_day() -> None:
    _cache("0.64.1")

    line = rn.release_notice()

    assert line == (
        "repowise 0.64.1 is available (you have 0.63.0). "
        "Upgrade: pipx upgrade repowise, then restart your MCP client."
    )
    assert rn.release_notice() is None


def test_a_release_named_a_day_ago_is_named_again() -> None:
    _cache("0.64.1")
    stamp = Path.home() / ".repowise" / rn._STAMP_NAME
    stamp.write_text(json.dumps({"version": "0.64.1", "at": time.time() - 2 * 86400}))

    assert rn.release_notice() is not None


def test_a_still_newer_release_is_named_within_the_day() -> None:
    _cache("0.64.1")
    assert rn.release_notice() is not None
    _cache("0.65.0")

    assert "0.65.0" in (rn.release_notice() or "")


@pytest.mark.parametrize("latest", ["0.63.0", "0.62.9", "not-a-version"])
def test_nothing_without_a_newer_release(latest: str) -> None:
    _cache(latest)

    assert rn.release_notice() is None


def test_windows_is_told_to_close_the_client_first(monkeypatch: pytest.MonkeyPatch) -> None:
    """The installed files are locked while the MCP server runs from them."""
    monkeypatch.setattr(rn.sys, "platform", "win32")
    _cache("0.64.1")

    assert "Close your MCP client first." in (rn.release_notice() or "")


def test_a_week_old_check_is_not_named() -> None:
    """The release it names may have been withdrawn since."""
    _cache("0.64.1", age_s=8 * 86400)

    assert rn.release_notice() is None


def test_nothing_without_a_cache_or_with_checks_off(monkeypatch: pytest.MonkeyPatch) -> None:
    assert rn.release_notice() is None
    _cache("0.64.1")
    monkeypatch.setenv("DO_NOT_TRACK", "1")

    assert rn.release_notice() is None


def test_session_start_shows_it_to_the_person(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """systemMessage, which Claude Code shows the person, even with no agent context."""
    monkeypatch.setattr(
        "repowise.cli.commands.augment_cmd.command._claim_emission", lambda e, c: True
    )
    _cache("0.64.1")
    payload = {"hook_event_name": "SessionStart", "source": "startup", "cwd": str(tmp_path)}

    result = CliRunner().invoke(cli, ["augment"], input=json.dumps(payload))

    response = json.loads(result.output)
    assert response["systemMessage"].startswith("repowise 0.64.1 is available")
    assert "additionalContext" not in response["hookSpecificOutput"]


def test_the_notice_is_counted_only_once_it_is_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A racing hook whose copy is dropped must not count a notice nobody saw."""
    from repowise.cli.commands.augment_cmd import command

    sent: list[str] = []
    monkeypatch.setattr(command, "record_notice_shown", lambda: sent.append("shown"))
    monkeypatch.setattr(command, "_claim_emission", lambda e, c: False)
    _cache("0.64.1")
    payload = {"hook_event_name": "SessionStart", "source": "startup", "cwd": str(tmp_path)}

    result = CliRunner().invoke(cli, ["augment"], input=json.dumps(payload))

    assert result.output == ""
    assert sent == []
