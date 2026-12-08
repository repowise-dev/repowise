"""What a sample keeps, and the byte budget an export stays under."""

from __future__ import annotations

import copy
import json
from datetime import timedelta
from typing import Any

import pytest
import repowise_sentry
from conftest import END, SECRET, FakeSentry, issue, latest_event
from repowise_sentry import ORG, PROJECTS, TOKEN, SentrySource
from repowise_sentry.export import issue_bytes, issue_row, slim_sample

from repowise.core.evidence.sources import SourceRequest

START = END - timedelta(days=1)
_DROPPED = ("vars", "context", "pre_context", "preContext", "post_context", "postContext")


def _fat_event() -> dict[str, Any]:
    """The fixture event with what a real one carries besides: locals, source lines, breadcrumbs, the request."""
    event = latest_event()
    exception = event["entries"][0]["data"]["values"][0]
    for frame in exception["stacktrace"]["frames"]:
        frame["vars"] = {"user": {"email": "jane@example.com"}, "blob": "x" * 50_000}
        frame["context"] = [[87, "    user = lookup(id)"], [88, "    return user['user_id']"]]
        frame["preContext"], frame["postContext"] = ["a"], ["b"]
    exception["rawStacktrace"] = {
        "frames": [{"filename": "app/api/users.py", "lineNo": 88, "pre_context": ["a"], "vars": {}}]
    }
    event["entries"].append(
        {"type": "breadcrumbs", "data": {"values": [{"message": "GET /login?token=abc"}] * 500}}
    )
    event["entries"][1]["data"].update(
        {
            "query": [["token", "abc"]],
            "headers": [["Cookie", "session=1"]],
            "env": {"REMOTE_ADDR": "10.0.0.1"},
        }
    )
    # The raw store shape carries them at the top.
    event["breadcrumbs"] = {"values": [{"message": "x"}]}
    event["request"] = {"method": "POST", "url": "https://api.example.com/x?y=1", "data": "pw"}
    # The user, as a block, a feedback report and a tag.
    event["user"] = {"id": "42", "email": "sam@example.com", "ip_address": "203.0.113.9"}
    event["userReport"] = {"email": "sam@example.com", "comments": "it broke"}
    event["tags"] = [*event["tags"], {"key": "user", "value": "email:sam@example.com"}]
    return event


def _keys(value: Any) -> set[str]:
    if isinstance(value, dict):
        return set(value) | {k for v in value.values() for k in _keys(v)}
    if isinstance(value, list):
        return {k for v in value for k in _keys(v)}
    return set()


def test_a_large_event_is_slimmed_to_what_readers_use() -> None:
    fat = _fat_event()
    slim = slim_sample(fat)
    text = json.dumps(slim)
    assert len(text) < len(json.dumps(fat)) / 50
    assert _keys(slim).isdisjoint(_DROPPED)
    assert "breadcrumbs" not in slim and all(e["type"] != "breadcrumbs" for e in slim["entries"])
    for needle in (
        "jane@example.com",
        "sam@example.com",
        "203.0.113.9",
        "token=abc",
        "session=1",
        "10.0.0.1",
        "api.example.com",
    ):
        assert needle not in text
    assert slim["request"] == {"method": "POST"}
    assert slim["entries"][1] == {"type": "request", "data": {"method": "GET"}}
    # Everything a reader reads is kept as Sentry sent it.
    frame = slim["entries"][0]["data"]["values"][0]["stacktrace"]["frames"][1]
    assert frame == {
        "filename": "app/api/users.py",
        "absPath": "/app/app/api/users.py",
        "module": "app.api.users",
        "function": "get_user",
        "lineNo": 88,
        "colNo": None,
        "inApp": True,
    }
    assert "user" not in slim and "userReport" not in slim
    assert (slim["release"], slim["tags"], slim["platform"]) == (
        fat["release"],
        fat["tags"][:-1],
        fat["platform"],
    )
    # The input is left as it was.
    assert "vars" in fat["entries"][0]["data"]["values"][0]["stacktrace"]["frames"][0]


def test_an_export_stays_under_its_budget_and_counts_the_rest(
    sentry: FakeSentry, monkeypatch: pytest.MonkeyPatch
) -> None:
    sentry.issues[("1801", "production")] = [issue(str(100 + i), str(50 - i)) for i in range(6)]
    for i in range(6):
        sentry.events[(str(100 + i), "production")] = copy.deepcopy(latest_event())
    one = issue_bytes(issue_row(issue("100", "50"), latest_event()))
    monkeypatch.setattr(repowise_sentry, "budget_bytes", lambda: one * 4 + 10)
    request = SourceRequest(
        "r",
        until=END,
        cursor=START.isoformat(),
        settings={ORG.key: "acme", PROJECTS.key: ["api"]},
        credentials={TOKEN.key: SECRET},
    )
    (batch,) = list(SentrySource(transport=sentry.transport()).fetch(request))
    doc = json.loads(batch.data)
    # The most frequent four fit; the other two are counted, not written.
    assert [i["id"] for i in doc["issues"]] == ["100", "101", "102", "103"]
    assert doc["truncated"] == 2
    assert batch.next_cursor is not None
