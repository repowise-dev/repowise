"""Shared fixtures for provider unit tests."""

from __future__ import annotations

import pytest

from repowise.core.providers.llm import base as _llm_base


@pytest.fixture(autouse=True)
def no_opencode_setup_queries(monkeypatch) -> None:
    """Building an OpenCode run asks the installed CLI for its version and config;
    answer for it so no test needs, or runs, a real OpenCode."""
    from repowise.core.providers.llm import opencode

    monkeypatch.setattr(opencode, "_private_server_args", lambda _cmd: ())
    monkeypatch.setattr(opencode, "_user_configs", lambda _cmd: [])


@pytest.fixture(autouse=True)
def fast_retry_waits(monkeypatch):
    """Collapse retry backoff waits so persistent-error tests stay fast.

    The production 429 policy waits up to ~60s cumulatively (see
    ``provider_retry_wait``). ``_WAIT_SCALE`` is read at call time, so
    scaling it down keeps the retry *shape* (attempt counts, retryability)
    under test while making the sleeps negligible.
    """
    monkeypatch.setattr(_llm_base, "_WAIT_SCALE", 0.001)


@pytest.fixture(autouse=True)
def no_codex_setup_queries(monkeypatch) -> None:
    """Building a Codex command asks the installed CLI for its features and MCP
    servers; answer for it so no test needs, or runs, a real Codex."""
    from repowise.core.providers.llm import codex_cli

    monkeypatch.setattr(codex_cli, "_text_only_args", lambda *_a: ("--disable", "shell_tool"))
