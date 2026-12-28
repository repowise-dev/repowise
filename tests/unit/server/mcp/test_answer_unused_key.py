"""A keyless get_answer reply names the key it found and did not use, on every shape."""

from __future__ import annotations

import pytest

_LINE = "Found OPENAI_API_KEY. Not used, because no model was chosen."


@pytest.mark.parametrize("score", [5.0, 0.01], ids=["strong", "weak"])
async def test_a_keyless_reply_names_the_unused_key(setup_mcp, monkeypatch, score):
    import repowise.server.mcp_server.tool_answer.answer as answer_mod
    from repowise.server.mcp_server import get_answer

    async def _hits(question, ctx):
        return [{"page_id": "file_page:src/auth/service.py", "score": score}]

    monkeypatch.setattr(answer_mod, "_hybrid_retrieve", _hits)
    monkeypatch.setattr(answer_mod, "_resolve_provider_for_answer", lambda _p: None)
    monkeypatch.setattr(answer_mod, "_unused_key_note", lambda _p: _LINE)

    question = f"how does the login session expire ({score})?"
    first = await get_answer(question)
    again = await get_answer(question)

    assert first["degraded"] == "no-llm-provider"
    assert first["unused_key"] == again["unused_key"] == _LINE

    # The key was set up or taken away since: the kept reply no longer names it.
    monkeypatch.setattr(answer_mod, "_unused_key_note", lambda _p: None)
    assert "unused_key" not in await get_answer(question)
