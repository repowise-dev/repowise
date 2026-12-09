"""A host that embeds the tools brings get_answer's provider and bills its usage.

``serving(ctx, answer_provider=..., on_usage=...)`` is the seam: synthesis uses
the injected provider instead of the repo's config, and each call's token
counts go to the hook instead of the local cost ledger. With neither set,
nothing changes.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from repowise.core.persistence.models import LlmCost, Repository
from repowise.core.providers.llm.base import GeneratedResponse
from repowise.server.mcp_server import _state, embed
from repowise.server.mcp_server.tool_answer.synthesis import (
    _resolve_provider_for_answer,
    synthesize,
)

_CTX = SimpleNamespace(path=None, git=False)


class _Provider:
    provider_name = "hostprov"
    model_name = "host-model"
    interactive_timeout_s = 30.0

    def __init__(self, *responses: GeneratedResponse) -> None:
        self._responses = list(responses)

    async def generate(self, **_kwargs) -> GeneratedResponse:
        return self._responses.pop(0) if len(self._responses) > 1 else self._responses[0]


def _reply(text="the answer", input_tokens=1_200, output_tokens=90, cached_tokens=800, **kw):
    return GeneratedResponse(
        content=text,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cached_tokens=cached_tokens,
        **kw,
    )


@pytest.fixture
async def factory(engine):
    sessionmaker = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    async with sessionmaker() as session:
        session.add(
            Repository(
                id="repo1",
                name="test-repo",
                url="https://github.com/example/test-repo",
                local_path="/tmp/test-repo",
                default_branch="main",
                settings_json="{}",
            )
        )
        await session.commit()
    return sessionmaker


async def _ledger(factory) -> list[tuple]:
    async with factory() as session:
        rows = (await session.execute(select(LlmCost))).scalars().all()
    return [(r.operation, r.model, r.input_tokens, r.output_tokens, r.cost_usd) for r in rows]


def _identity(provider) -> tuple | None:
    if provider is None:
        return None
    return (type(provider), provider.provider_name, provider.model_name)


def test_nothing_injected_resolves_exactly_as_before(tmp_path):
    outside = _identity(_resolve_provider_for_answer(tmp_path))
    with embed.serving(_CTX, telemetry=False):
        inside = _identity(_resolve_provider_for_answer(tmp_path))
    assert inside == outside


async def test_nothing_injected_writes_the_same_ledger_row(factory):
    await synthesize(_Provider(_reply()), "s", "u", session_factory=factory, repo_id="repo1")
    with embed.serving(_CTX):
        await synthesize(_Provider(_reply()), "s", "u", session_factory=factory, repo_id="repo1")
    first, second = await _ledger(factory)
    assert first == second


def test_an_injected_provider_is_used_without_reading_config(tmp_path):
    host = _Provider(_reply())
    with embed.serving(_CTX, answer_provider=host):
        assert _resolve_provider_for_answer(tmp_path / "no-such-repo") is host
    assert _state.answer_provider() is None


async def test_the_hook_gets_the_counts_and_no_ledger_row_is_written(factory):
    seen: list[dict] = []
    with embed.serving(_CTX, on_usage=seen.append):
        text, note, _ = await synthesize(
            _Provider(_reply()), "s", "u", session_factory=factory, repo_id="repo1"
        )
    assert (text, note) == ("the answer", None)
    assert seen == [
        {
            "input_tokens": 1_200,
            "output_tokens": 90,
            "cached_tokens": 800,
            "model": "host-model",
            "provider": "hostprov",
        }
    ]
    assert await _ledger(factory) == []


async def test_a_retry_past_the_token_cap_reports_each_call(factory):
    seen: list[dict] = []
    cut = _reply(text="half", input_tokens=500, output_tokens=40, stop_reason="max_tokens")
    with embed.serving(_CTX, on_usage=seen.append):
        await synthesize(
            _Provider(cut, _reply()), "s", "u", session_factory=factory, repo_id="repo1"
        )
    assert [u["input_tokens"] for u in seen] == [500, 1_200]
    assert await _ledger(factory) == []


async def test_an_async_hook_is_awaited(factory):
    seen: list[dict] = []

    async def _bill(usage):
        await asyncio.sleep(0)
        seen.append(usage)

    with embed.serving(_CTX, on_usage=_bill):
        await synthesize(_Provider(_reply()), "s", "u", session_factory=factory, repo_id="repo1")
    assert [u["output_tokens"] for u in seen] == [90]
    assert await _ledger(factory) == []


async def test_a_call_with_no_usage_does_not_reach_the_hook(factory):
    seen: list[dict] = []
    with embed.serving(_CTX, on_usage=seen.append):
        await synthesize(_Provider(_reply(input_tokens=0, output_tokens=0)), "s", "u")
    assert seen == []


async def test_a_failing_hook_does_not_fail_the_answer(factory):
    def _boom(_usage):
        raise RuntimeError("billing down")

    with embed.serving(_CTX, on_usage=_boom):
        text, note, _ = await synthesize(
            _Provider(_reply()), "s", "u", session_factory=factory, repo_id="repo1"
        )
    assert (text, note) == ("the answer", None)
    assert await _ledger(factory) == []


def test_a_nested_block_keeps_the_enclosing_seams():
    host, hook = _Provider(_reply()), lambda _u: None
    with (
        embed.serving(_CTX, answer_provider=host, on_usage=hook),
        embed.serving(_CTX, telemetry=False),
    ):
        assert _state.answer_provider() is host
        assert _state.usage_hook() is hook
    assert _state.answer_provider() is None
    assert _state.usage_hook() is None


async def test_concurrent_requests_never_see_each_other(tmp_path):
    both_inside = asyncio.Barrier(2)

    async def ask(name: str):
        provider = _Provider(_reply())
        provider.provider_name = name
        seen: list[dict] = []
        with embed.serving(_CTX, answer_provider=provider, on_usage=seen.append):
            await both_inside.wait()
            resolved = _resolve_provider_for_answer(tmp_path)
            await synthesize(resolved, "s", "u")
        return resolved, seen

    (a, seen_a), (b, seen_b) = await asyncio.gather(ask("host-a"), ask("host-b"))
    assert (a.provider_name, b.provider_name) == ("host-a", "host-b")
    assert [u["provider"] for u in seen_a] == ["host-a"]
    assert [u["provider"] for u in seen_b] == ["host-b"]
