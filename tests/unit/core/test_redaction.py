"""``redact_secrets``: what it blanks and what it must leave readable.

Every value is made up and joined from parts, so no scanner reads one here.
"""

from __future__ import annotations

import time

import httpx
import pytest

from repowise.core.forges.rest import ForgeApiError, _reason
from repowise.core.providers.embedding.ollama import _refusal_detail
from repowise.core.providers.llm.agent_cli import tail
from repowise.core.providers.llm.base import ProviderError
from repowise.core.redaction import redact_secrets

_RUN = "Ab3dEf6hIj9kLm2nOp5qRs8tUv1wXy4zAb3dEf6h"


@pytest.mark.parametrize(
    "token",
    [
        "gh" + "p_" + _RUN,
        "github" + "_pat_" + _RUN[:22] + "_" + _RUN,
        "gh" + "s_" + "1234567890_" + _RUN + "." + _RUN + "." + _RUN,
        "A" + "Q.A" + _RUN,
        "gs" + "k_" + _RUN,
        "xa" + "i-" + _RUN,
        "tgp" + "_v1_" + _RUN,
        "h" + "f_" + _RUN[:34],
        "ey" + "J" + _RUN + ".ey" + "J" + _RUN + "." + _RUN,
        "AT" + "BB" + _RUN[:32],
        "AT" + "ATT3xFf" + _RUN + "=1A2B3C4D",
        "xox" + "b-1234567890-" + _RUN,
        "xap" + "p-1-A0123-" + _RUN,
        "sk" + "_live_" + _RUN[:24],
        "rk" + "_test_" + _RUN[:24],
        "AK" + "IA" + "ABCDEFGH234567AB",
        "np" + "m_" + _RUN[:36],
        "py" + "pi-AgE" + _RUN,
        "AS" + "IA" + "ABCDEFGH234567AB",
        "AS" + "IA" + "QWERTYUIOPLKJHGF",
        "AS" + "IA" + "PACIFIC" + "QWERTYUIO",
    ],
)
def test_a_token_with_an_issuer_prefix_is_blanked(token: str) -> None:
    assert redact_secrets(f"rejected: {token} (401)") == "rejected: [redacted] (401)"
    assert redact_secrets(f"at https://{token}@github.com/o/r") == "at https://***@github.com/o/r"


@pytest.mark.parametrize(
    "userinfo",
    [
        "0123456789abcdef0123456789abcdef01234567",  # a bare hex token  # pragma: allowlist secret
        "ci:" + _RUN,
        ":" + _RUN,
        _RUN + ":",
    ],
)
def test_a_token_before_the_host_is_blanked(userinfo: str) -> None:
    text = f"fatal: unable to access 'https://{userinfo}@git.internal/o/r.git/'"
    assert redact_secrets(text) == "fatal: unable to access 'https://***@git.internal/o/r.git/'"


@pytest.mark.parametrize(
    "text",
    [
        "ssh://git@github.com/o/r.git",
        "https://alice@git.internal/o/r.git",
        "https://contoso-platform-2024@dev.azure.com/contoso/_git/r",
        "https://build_agent_for_releases@git.internal/o/r.git",
        "https://host:8443/a@b",
        "https://unpkg.com/@scope/package@1.2.3/index.js",
        "commit 0123456789abcdef0123456789abcdef01234567",  # pragma: allowlist secret
        "npm_config_registry_for_internal_packages_only",
        "pypi-publish-to-the-internal-index",
        "github_patches/ghs_helpers.py and hf_hub_download",
        "github_pat_authentication and github_pat_expiry_warning",
        "sk_test_authentication, rk_prod_environment1",
        "xoxo-hugs-and-kisses",
        "ASIA" + "PACIFICSOUTHEAST",
        "ASIA" + "PACIFICNORTHEAST",
    ],
)
def test_names_paths_and_hashes_stay_readable(text: str) -> None:
    assert redact_secrets(text) == text


def test_a_key_is_blanked_after_a_name_joined_to_it() -> None:
    assert redact_secrets("key_" + "sk" + "-" + _RUN) == "key_[redacted]"


@pytest.mark.parametrize("piece", ["ey" + "J-", "github" + "_pat_", "xox" + "b-", "sk" + "-", "a:"])
def test_a_long_line_of_repeats_takes_no_time(piece: str) -> None:
    text = piece * 20_000
    started = time.perf_counter()
    redact_secrets(text)
    assert time.perf_counter() - started < 2


def test_text_is_blanked_before_it_is_cut() -> None:
    token = "sk" + "-" + _RUN

    def answer(length: int, **body: str) -> httpx.Response:
        text = "x" * (length - 6) + f" {token}"
        return (
            httpx.Response(400, json={k: text for k in body})
            if body
            else httpx.Response(400, text=text)
        )

    assert _reason(answer(200)).endswith("x [reda")
    assert _reason(answer(180, other="")).endswith("x [redacted]'}")
    assert _refusal_detail(answer(500)).endswith("x [reda")
    assert _refusal_detail(answer(500, error="")).endswith("x [reda")
    assert tail(f"{token} rejected", 20) == "[redacted] rejected"


def test_provider_and_forge_errors_hold_no_token() -> None:
    token = "sk" + "-" + _RUN
    assert str(ProviderError("openai", f"bad key {token}", 401)) == "[openai] bad key [redacted]"
    assert str(ForgeApiError(f"bad token {token}", 401)) == "bad token [redacted]"
