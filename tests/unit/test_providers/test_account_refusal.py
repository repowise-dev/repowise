"""An account out of credit is refused once, where a rate limit is waited out.

The calls go to a loopback server, because the SDKs retry inside their own HTTP
layer, which a mocked client does not have.
"""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from typing import Any

import pytest

pytest.importorskip("anthropic", reason="anthropic SDK not installed")
pytest.importorskip("openai", reason="openai SDK not installed")

from repowise.core.providers.embedding.openai import OpenAIEmbedder
from repowise.core.providers.llm import base
from repowise.core.providers.llm.anthropic import AnthropicProvider
from repowise.core.providers.llm.base import (
    AccountRefusedError,
    RateLimitError,
    is_account_refusal,
    rate_limit_error_from,
)
from repowise.core.providers.llm.deepseek import DeepSeekProvider
from repowise.core.providers.llm.gemini import _gemini_error
from repowise.core.providers.llm.kimi import KimiProvider
from repowise.core.providers.llm.openai import OpenAIProvider

_ANTHROPIC_TIER_CAP = {
    "type": "error",
    "error": {
        "type": "rate_limit_error",
        "message": "You have reached your API usage limits.",
        "details": {"error_code": "enforced_spend_limit_reached"},
    },
}
_ANTHROPIC_NO_CREDIT = {
    "type": "error",
    "error": {"type": "invalid_request_error", "message": "Your credit balance is too low."},
}
_OPENAI_NO_CREDIT = {
    "error": {
        "message": "You exceeded your current quota, please check your plan and billing details.",
        "type": "insufficient_quota",
        "code": "insufficient_quota",
    }
}
_KIMI_NO_CREDIT = {
    "error": {"message": "Token quota is insufficient", "type": "exceeded_current_quota_error"}
}
_SLOW_DOWN = {"error": {"message": "Rate limit reached for requests", "type": "requests"}}


class _Vendor:
    """A server that gives every request the same answer and counts them."""

    def __init__(self) -> None:
        self.requests = 0
        self.status = 429
        self.body: dict[str, Any] = {}
        vendor = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                self.rfile.read(int(self.headers["content-length"]))
                vendor.requests += 1
                body = json.dumps(vendor.body).encode()
                self.send_response(vendor.status)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(body)))
                # Keeps the SDK's own backoff out of the test's time.
                self.send_header("retry-after-ms", "1")
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args: Any) -> None:
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"

    def answers(self, status: int, body: dict[str, Any]) -> None:
        self.status, self.body = status, body

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


@pytest.fixture
def vendor() -> Iterator[_Vendor]:
    server = _Vendor()
    yield server
    server.close()


def _provider(name: str, url: str) -> Any:
    if name == "anthropic":
        return AnthropicProvider(api_key="k", base_url=url)
    return {"openai": OpenAIProvider, "kimi": KimiProvider, "deepseek": DeepSeekProvider}[name](api_key="k", base_url=f"{url}/v1")


_REFUSALS = [
    pytest.param("anthropic", 429, _ANTHROPIC_TIER_CAP, id="anthropic-tier-cap"),
    pytest.param("anthropic", 400, _ANTHROPIC_NO_CREDIT, id="anthropic-no-credit"),
    pytest.param("openai", 429, _OPENAI_NO_CREDIT, id="openai"),
    pytest.param("kimi", 429, _KIMI_NO_CREDIT, id="kimi"),
    pytest.param("deepseek", 402, {"error": {"message": "Insufficient Balance"}}, id="deepseek"),
]


@pytest.mark.parametrize("name, status, body", _REFUSALS)
async def test_a_refused_account_is_asked_once_for_the_whole_run(
    vendor: _Vendor, name: str, status: int, body: dict[str, Any]
) -> None:
    vendor.answers(status, body)
    provider = _provider(name, vendor.url)

    messages = set()
    for _ in range(3):
        with pytest.raises(AccountRefusedError) as caught:
            await provider.generate("s", "u", max_tokens=16)
        messages.add(str(caught.value))

    assert vendor.requests == 1
    assert len(messages) == 1
    assert "out of credit or over its usage limit" in messages.pop()


@pytest.mark.parametrize("name", ["anthropic", "openai"])
async def test_a_rate_limit_is_still_retried(vendor: _Vendor, name: str) -> None:
    vendor.answers(429, _SLOW_DOWN)

    with pytest.raises(RateLimitError) as caught:
        await _provider(name, vendor.url).generate("s", "u", max_tokens=16)

    assert not isinstance(caught.value, AccountRefusedError)
    # Our six attempts, each with the SDK's two retries.
    assert vendor.requests == 18


async def test_the_provider_asks_again_after_the_hold(
    vendor: _Vendor, monkeypatch: pytest.MonkeyPatch
) -> None:
    vendor.answers(429, _OPENAI_NO_CREDIT)
    provider = _provider("openai", vendor.url)
    with pytest.raises(AccountRefusedError):
        await provider.generate("s", "u", max_tokens=16)

    monkeypatch.setattr(base, "ACCOUNT_REFUSAL_HOLD_S", 0.0)
    with pytest.raises(AccountRefusedError):
        await provider.generate("s", "u", max_tokens=16)

    assert vendor.requests == 2


@pytest.mark.parametrize(
    "name, body", [("anthropic", _ANTHROPIC_TIER_CAP), ("openai", _OPENAI_NO_CREDIT)]
)
async def test_chat_is_refused_in_one_request(
    vendor: _Vendor, name: str, body: dict[str, Any]
) -> None:
    vendor.answers(429, body)

    with pytest.raises(AccountRefusedError):
        async for _ in _provider(name, vendor.url).stream_chat(
            [{"role": "user", "content": "u"}], [], "s"
        ):
            pass

    assert vendor.requests == 1


async def test_a_call_already_waiting_is_stopped_by_the_refusal(
    vendor: _Vendor,
) -> None:
    """It waits for a slot while another call learns the account is refused."""
    provider = _provider("openai", vendor.url)
    waiting, refused = asyncio.Event(), asyncio.Event()

    class Slots:
        async def acquire(self, estimated_tokens: int) -> None:
            waiting.set()
            await refused.wait()

    provider._rate_limiter = Slots()
    call = asyncio.create_task(provider.generate("s", "u", max_tokens=16))
    await waiting.wait()
    provider._account_hold.remember(AccountRefusedError("openai", "insufficient_quota"))
    refused.set()

    with pytest.raises(AccountRefusedError):
        await call
    assert vendor.requests == 0


@pytest.mark.parametrize("body, requests", [(_OPENAI_NO_CREDIT, 1), (_SLOW_DOWN, 6)])
async def test_embed_batches_stop_at_a_refused_account(
    vendor: _Vendor, body: dict[str, Any], requests: int
) -> None:
    vendor.answers(429, body)
    embedder = OpenAIEmbedder(api_key="k", base_url=f"{vendor.url}/v1")

    for _ in range(2):
        with pytest.raises(Exception, match=r"429|out of credit"):
            await embedder.embed(["a", "b"])

    assert vendor.requests == requests


@pytest.mark.parametrize(
    "provider, text, status, retry_after",
    [
        # Gemini words its per-minute quota like a bill.
        ("gemini", "You exceeded your current quota, please check your plan and billing", 429, None),
        # A listed phrase with a wait attached is a limit that lifts.
        ("anthropic", "enforced_spend_limit_reached", 429, 20.0),
        ("openrouter", "This request requires more credits, or fewer max_tokens.", 402, None),
        ("openrouter", "Insufficient credits for the requests in flight", 402, 5.0),
        ("openai", "Payment required", 402, None),
        # Another vendor's code proves nothing about this account.
        ("openrouter", "upstream: insufficient_quota", 429, None),
        ("openai", "insufficient_quota", 500, None),
        ("unknown", "insufficient_quota", 429, None),
    ],
)
def test_anything_else_is_not_a_refusal(
    provider: str, text: str, status: int, retry_after: float | None
) -> None:
    assert not is_account_refusal(provider, text, status, retry_after)


def test_gemini_prepaid_credit_used_up() -> None:
    spent = Exception("429 RESOURCE_EXHAUSTED. Your prepayment credits are depleted.")
    minute = Exception("429 RESOURCE_EXHAUSTED. You exceeded your current quota.")

    assert isinstance(_gemini_error(spent), AccountRefusedError)
    assert type(_gemini_error(minute)) is RateLimitError


def test_litellm_keeps_the_vendors_code_on_the_error_it_wrapped() -> None:
    wrapped = Exception("RateLimitError: OpenAIException - You exceeded your current quota")
    wrapped.__cause__ = Exception("{'code': 'insufficient_quota'}")
    wrapped.response = SimpleNamespace(headers={})  # type: ignore[attr-defined]

    assert isinstance(rate_limit_error_from("litellm", wrapped), AccountRefusedError)
