"""Change summaries work on every built-in provider, not only the one they were tried on.

Two shapes can break a summary call: the reasoning mode it asks for (a provider
that offers no explicit modes rejects ``low`` before any request), and the
reply's wrapping (JSON is asked for by instruction, not an API flag, so a reply
may arrive fenced or with prose around it).
"""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest

from repowise.core.changes import summary as sm
from repowise.core.providers.llm.base import ensure_reasoning_supported, light_reasoning
from repowise.core.providers.llm.registry import _BUILTIN_PROVIDERS

#: Constructor arguments per provider shape; keyed API providers take a key.
_NO_KEY = {"claude_cli", "codex_cli", "copilot_cli", "opencode", "mock", "ollama"}


def _build(name: str) -> Any:
    from repowise.core.providers import get_provider

    if name == "litellm":
        return get_provider(name, model="openai/gpt-5.4-nano", api_key="k")
    if name in _NO_KEY:
        return get_provider(name)
    return get_provider(name, api_key="k")


@pytest.fixture(autouse=True)
def _no_cli_catalog_probes(monkeypatch) -> None:
    """The CLI providers find their CLI on PATH and read its model catalog by running
    it; answer for them so the test needs no CLI installed and never shells out
    (Codex offers ``low``, OpenCode reports nothing). LiteLLM reads its bundled
    price map rather than downloading one."""
    from repowise.core.providers.llm.codex_cli import CodexModelReasoning

    monkeypatch.setattr("shutil.which", lambda cmd, *a, **k: cmd)
    monkeypatch.setenv("LITELLM_LOCAL_MODEL_COST_MAP", "True")

    monkeypatch.setattr(
        "repowise.core.providers.llm.codex_cli._load_codex_model_catalog",
        lambda _cmd: {
            slug: CodexModelReasoning(slug, "medium", ("low", "medium", "high"))
            for slug in ("gpt-5.5", "gpt-5.4", "gpt-5")
        },
    )
    monkeypatch.setattr(
        "repowise.core.providers.llm.opencode._load_opencode_model_catalog", lambda _cmd: None
    )


@pytest.mark.parametrize("name", sorted(_BUILTIN_PROVIDERS))
def test_the_summary_reasoning_mode_is_one_every_provider_accepts(name: str) -> None:
    try:
        provider = _build(name)
    except ImportError as exc:  # an optional SDK that is not installed here
        pytest.skip(str(exc))
    mode = light_reasoning(provider)
    try:
        modes = tuple(provider.supported_reasoning_modes())
    except Exception:
        modes = ()
    # The same check every provider runs before it sends a request.
    assert ensure_reasoning_supported(name, provider.model_name, mode, modes) == mode
    assert mode in {"auto", "low"}


def test_ollama_keeps_auto_which_is_its_lightest_mode() -> None:
    # On Ollama ``low`` turns a thinking model's thinking on and ``auto`` turns it off.
    provider = _build("ollama")
    assert "low" in provider.supported_reasoning_modes()
    assert light_reasoning(provider) == "auto"


def test_a_probe_that_cannot_answer_keeps_the_default() -> None:
    class _Broken:
        def supported_reasoning_modes(self) -> tuple[str, ...]:
            raise OSError("cli not installed")

    assert light_reasoning(_Broken()) == "auto"


# -- real requests against a loopback server --------------------------------------

_SUMMARY = {"headline": "Downloads can resume by byte range", "watch": "none"}
#: Prose around the object, as a chat model may write it.
_TEXT = "Here is the summary:\n```json\n" + json.dumps(_SUMMARY) + "\n```\nLet me know."


class _Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        sent = json.loads(self.rfile.read(int(self.headers.get("content-length", 0))))
        type(self).seen.append(sent)
        if self.path.endswith("/messages"):
            reply: dict[str, Any] = {
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": sent.get("model", "m"),
                "content": [{"type": "text", "text": _TEXT}],
                "stop_reason": "end_turn",
                "stop_sequence": None,
                "usage": {"input_tokens": 1, "output_tokens": 1},
            }
        else:
            reply = {
                "id": "chatcmpl-1",
                "object": "chat.completion",
                "created": 0,
                "model": sent.get("model", "m"),
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": _TEXT},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            }
        body = json.dumps(reply).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: Any) -> None:
        pass


@pytest.fixture
def endpoint(monkeypatch) -> Iterator[str]:
    # A proxy set in the environment must not carry the loopback calls away.
    for var in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    _Handler.seen = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def _anthropic(url: str) -> Any:
    pytest.importorskip("anthropic", reason="anthropic SDK not installed")
    from repowise.core.providers.llm.anthropic import AnthropicProvider

    return AnthropicProvider(api_key="k", model="claude-haiku-5-5", base_url=url)


def _openai(url: str) -> Any:
    pytest.importorskip("openai", reason="openai SDK not installed")
    from repowise.core.providers.llm.openai import OpenAIProvider

    return OpenAIProvider(api_key="k", model="gpt-5.6-luna", base_url=f"{url}/v1")


def _deepseek(url: str) -> Any:
    pytest.importorskip("openai", reason="openai SDK not installed")
    from repowise.core.providers.llm.deepseek import DeepSeekProvider

    return DeepSeekProvider(api_key="k", base_url=f"{url}/v1")


def _openrouter(url: str) -> Any:
    pytest.importorskip("openai", reason="openai SDK not installed")
    from repowise.core.providers.llm.openrouter import OpenRouterProvider

    return OpenRouterProvider(api_key="k", base_url=f"{url}/v1")


@pytest.mark.parametrize("make", [_anthropic, _openai, _deepseek, _openrouter])
def test_a_summary_call_reaches_the_api_and_reads_a_wrapped_reply(make, endpoint) -> None:
    from repowise.core.providers.llm.base import close_provider_clients

    provider = make(endpoint)

    async def ask() -> Any:
        try:
            return await sm._ask(provider, "Change pr-1: add byte ranges")
        finally:
            await close_provider_clients()

    assert asyncio.run(ask()) == _SUMMARY
    assert len(_Handler.seen) == 1  # the request was sent, not refused on its reasoning mode
