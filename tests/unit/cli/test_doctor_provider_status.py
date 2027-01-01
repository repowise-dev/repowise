"""Provider diagnostics distinguish availability from valid configuration."""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.cli.commands.doctor_cmd import repo_checks
from repowise.cli.commands.doctor_cmd._checks import providers


def _rows(repo_path: Path) -> dict[str, tuple[bool, str]]:
    return {
        check.name: (check.ok, check.detail) for check in repo_checks._provider_checks(repo_path)
    }


def _patch_provider_state(
    monkeypatch: pytest.MonkeyPatch,
    *,
    available: bool,
    warnings: list[str] | None = None,
) -> None:
    monkeypatch.setattr(
        "repowise.core.providers.list_providers",
        lambda: ["gemini", "openai"],
    )
    monkeypatch.setattr(
        "repowise.core.providers.llm.registry.provider_available_for_repo",
        lambda _repo_path: available,
    )
    monkeypatch.setattr(
        "repowise.cli.helpers.validate_provider_config",
        lambda **_kw: warnings or [],
    )


def test_keyless_repo_reports_structural_fallback_without_failing_doctor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_provider_state(monkeypatch, available=False)

    rows = _rows(tmp_path)

    assert rows["Providers"] == (True, "Implementations loaded: gemini, openai")
    assert rows["Provider config"] == (True, "No misconfigured provider keys")
    ok, detail = rows["LLM provider"]
    assert ok is True
    assert detail.startswith("None configured. ")
    assert "a provider key or a local model" in detail


def test_keyless_repo_names_a_signed_in_plan(tmp_path: Path, monkeypatch) -> None:
    from repowise.core.index_scope import FreeRoute

    _patch_provider_state(monkeypatch, available=False)
    monkeypatch.setattr(
        "repowise.cli.ui.subscription.upgrade_route",
        lambda _repo: FreeRoute("claude_cli", "Claude Code"),
    )
    detail = _rows(tmp_path)["LLM provider"][1]
    assert "uses your Claude Code sign-in and plan quota" in detail


def test_resolvable_provider_is_reported_for_this_repository(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_provider_state(monkeypatch, available=True)

    assert _rows(tmp_path)["LLM provider"] == (True, "Resolves for this repository")


def test_misconfigured_provider_key_still_fails_its_own_check(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_provider_state(
        monkeypatch,
        available=False,
        warnings=["openai requires environment variables: OPENAI_API_KEY"],
    )

    assert _rows(tmp_path)["Provider config"] == (
        False,
        "openai requires environment variables: OPENAI_API_KEY",
    )


@pytest.fixture
def openai_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A repo that resolves openai, with a made-up key and no address yet."""
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    monkeypatch.setenv("REPOWISE_CONFIG_DIR", str(tmp_path / "global"))
    monkeypatch.setenv("REPOWISE_PROVIDER", "openai")
    monkeypatch.setenv("OPENAI_API_KEY", "made-up")
    return tmp_path


@pytest.mark.parametrize(
    ("url", "message"),
    [
        ("localhost:4000/v1", "Base URL must start with http:// or https://"),
        ("ftp://x", "Base URL must start with http:// or https://"),
        ("http://[bad", "Invalid IPv6 URL"),
    ],
)
def test_an_address_that_is_not_a_web_address_fails(
    openai_repo: Path, monkeypatch: pytest.MonkeyPatch, url: str, message: str
) -> None:
    monkeypatch.setenv("OPENAI_BASE_URL", url)

    ok, detail = _rows(openai_repo)["LLM provider"]

    assert ok is False
    assert detail.startswith(message)


def test_a_web_address_reads_as_resolving(
    openai_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_BASE_URL", "http://localhost:4000/v1")

    assert _rows(openai_repo)["LLM provider"] == (True, "Resolves for this repository")


@pytest.mark.parametrize(
    ("url", "secret"),
    [
        ("me:hunter2@localhost:4000", "hunter2"),
        # urlparse quotes the host in its own message for this one.
        ("http://me:hunter2@host\uff03", "hunter2"),
        ("sk-proj-abcdefghijklmnop1234567890", "abcdefghijklmnop"),
        ("http://sk-proj-abcdefghijklmnop1234567890\uff03", "abcdefghijklmnop"),
    ],
)
def test_a_password_or_key_in_the_address_is_not_printed(
    openai_repo: Path, monkeypatch: pytest.MonkeyPatch, url: str, secret: str
) -> None:
    monkeypatch.setenv("OPENAI_BASE_URL", url)

    rows = _rows(openai_repo)

    assert rows["LLM provider"][0] is False
    assert all(secret not in detail for _ok, detail in rows.values())


def test_stale_hosted_session_warns_without_failing_doctor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("repowise.cli.platform.credentials.load", lambda: {"stale": True})

    check = providers._hosted_account_check()

    assert check.level == "warn"
    assert check.ok is True
    assert check.fix == "repowise login"
