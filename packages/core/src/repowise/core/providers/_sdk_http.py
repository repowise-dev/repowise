"""HTTP clients for the ``openai`` and ``anthropic`` SDKs that stop on a refused account.

The SDKs retry every 429 twice by themselves, before repowise sees it. They skip
that when the answer carries ``x-should-retry: false``, so the clients here add
the header to an answer that refuses the account. A real rate limit keeps the
SDK's retries.
"""

from __future__ import annotations

from typing import Any

from repowise.core.providers.llm.base import is_account_refusal, parse_retry_after

_NO_RETRY = {"x-should-retry": "false"}


def _refused(provider: str, response: Any) -> bool:
    return is_account_refusal(
        provider, response.text, response.status_code, parse_retry_after(response.headers)
    )


def async_http_client(sdk: Any, provider: str, **options: Any) -> Any:
    """*sdk*'s default async HTTP client, for *provider*."""

    async def stop_on_refusal(response: Any) -> None:
        if response.status_code == 429:
            await response.aread()
            if _refused(provider, response):
                response.headers.update(_NO_RETRY)

    return sdk.DefaultAsyncHttpxClient(event_hooks={"response": [stop_on_refusal]}, **options)


def sync_http_client(sdk: Any, provider: str) -> Any:
    """*sdk*'s default HTTP client, for *provider*."""

    def stop_on_refusal(response: Any) -> None:
        if response.status_code == 429:
            response.read()
            if _refused(provider, response):
                response.headers.update(_NO_RETRY)

    return sdk.DefaultHttpxClient(event_hooks={"response": [stop_on_refusal]})
