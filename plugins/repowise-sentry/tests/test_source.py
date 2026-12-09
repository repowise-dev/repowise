"""The ``sentry`` evidence source against a fake Sentry: windows, cursors, failures and the bytes it hands over."""

from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime, timedelta
from typing import Any

import pytest
from conftest import END, SECRET, FakeSentry, issue, latest_event
from repowise_sentry import BASE_URL, ENVIRONMENTS, MAX_GROUPS, ORG, PROJECTS, TOKEN, SentrySource
from repowise_sentry.export import slim_sample

from repowise.core.evidence.sources import (
    SourceNotDue,
    SourceRefused,
    SourceRequest,
    SourceUnavailable,
    run_fetch,
)

START = END - timedelta(days=1)


def _request(
    cursor: str | None = START.isoformat(),
    token: str = SECRET,
    projects: list[str] | None = None,
    **settings: Any,
) -> SourceRequest:
    values = {
        ORG.key: "acme",
        PROJECTS.key: projects or ["api"],
        ENVIRONMENTS.key: ["production"],
        **settings,
    }
    return SourceRequest(
        "r", until=END, cursor=cursor, settings=values, credentials={TOKEN.key: token}
    )


def _fetch(sentry: FakeSentry, request: SourceRequest) -> list:
    return list(SentrySource(transport=sentry.transport()).fetch(request))


def _sync(sentry: FakeSentry, request: SourceRequest) -> tuple[Any, list[bytes]]:
    """run_fetch with a store that keeps each batch's bytes, as the host's would."""
    stored: list[bytes] = []

    async def store(batch):
        stored.append(batch.data)
        return {"stored": True}

    return asyncio.run(
        run_fetch(SentrySource(transport=sentry.transport()), request, store)
    ), stored


def _doc(batch) -> dict[str, Any]:
    return json.loads(batch.data)


def _api_with_two_issues(sentry: FakeSentry) -> None:
    sentry.issues[("1801", "production")] = [issue("4211", "812", 97), issue("4212", "5", None)]
    sentry.events[("4211", "production")] = latest_event()


def test_a_window_becomes_one_sentry_issues_export(sentry: FakeSentry) -> None:
    _api_with_two_issues(sentry)
    (batch,) = _fetch(sentry, _request())
    assert (batch.kind, batch.format, batch.workload, batch.environment, batch.commit) == (
        "error_event",
        "sentry-issues",
        "sentry:sentry.io/acme/api",
        "production",
        None,
    )
    assert batch.measured_at == END and batch.next_cursor == "2026-12-06T00:00:00Z"
    # The marker is the first key: the reader detects the format by it.
    assert batch.data.startswith(b'{"repowise_sentry_export":1,')
    doc = _doc(batch)
    assert {k: doc[k] for k in ("instance", "org", "project", "environment", "truncated")} == {
        "instance": "sentry.io",
        "org": "acme",
        "project": "api",
        "environment": "production",
        "truncated": 0,
    }
    assert doc["window"] == {"start": "2026-12-05T00:00:00Z", "end": "2026-12-06T00:00:00Z"}
    first, second = doc["issues"]
    assert (first["id"], first["count"], first["users"], first["seen_scope"]) == (
        "4211",
        812,
        97,
        "window",
    )
    # The sample is the event as Sentry sent it, slimmed; release passes through untouched.
    assert first["sample"] == slim_sample(latest_event())
    assert first["sample"]["release"] == latest_event()["release"]
    # No latest event (404): the issue is kept, with no sample.
    assert (second["count"], second["users"], second["sample"]) == (5, None, None)
    # Its type comes from the list item, so it is known without a sample.
    assert second["type"] == "KeyError"
    assert SECRET.encode() not in batch.data


def test_the_list_is_asked_for_the_window_explicitly(sentry: FakeSentry) -> None:
    _api_with_two_issues(sentry)
    _fetch(sentry, _request())
    listing = next(r for r in sentry.requests if r.url.path.endswith("/organizations/acme/issues/"))
    params = listing.url.params
    assert (params["start"], params["end"]) == ("2026-12-05T00:00:00Z", "2026-12-06T00:00:00Z")
    assert (params["project"], params["environment"]) == ("1801", "production")
    assert (params["query"], params["sort"]) == ("is:unresolved", "freq")
    assert "statsPeriod" not in params
    latest = [r for r in sentry.requests if r.url.path.endswith("/events/latest/")]
    assert [r.url.params["environment"] for r in latest] == ["production", "production"]


def test_an_empty_window_is_still_a_batch(sentry: FakeSentry) -> None:
    (batch,) = _fetch(sentry, _request())
    assert _doc(batch)["issues"] == [] and batch.next_cursor == "2026-12-06T00:00:00Z"


def test_only_the_windows_last_batch_moves_the_cursor(sentry: FakeSentry) -> None:
    batches = _fetch(
        sentry, _request(projects=["api", "web"], **{ENVIRONMENTS.key: ["production", "staging"]})
    )
    assert [(b.workload, b.environment) for b in batches] == [
        ("sentry:sentry.io/acme/api", "production"),
        ("sentry:sentry.io/acme/api", "staging"),
        ("sentry:sentry.io/acme/web", "production"),
        ("sentry:sentry.io/acme/web", "staging"),
    ]
    assert [b.next_cursor for b in batches] == [None, None, None, "2026-12-06T00:00:00Z"]


def test_a_retry_after_a_partial_failure_reads_the_whole_window_again(sentry: FakeSentry) -> None:
    _api_with_two_issues(sentry)
    request = _request(projects=["api", "web"])
    sentry.fail["/projects/acme/web/"] = (502, {})
    outcome, first = _sync(sentry, request)
    # The api batch was stored, but the cursor stays where it was.
    assert (outcome.status, outcome.cursor, len(first)) == ("unavailable", request.cursor, 1)
    sentry.fail.clear()
    outcome, second = _sync(sentry, request)
    assert (outcome.status, outcome.cursor) == ("ok", "2026-12-06T00:00:00Z")
    # The same window reads to the same bytes, so storing it again is idempotent.
    assert second[0] == first[0]


def test_the_cursor_is_the_next_windows_start(sentry: FakeSentry) -> None:
    (batch,) = _fetch(sentry, _request())
    later = SourceRequest(
        "r",
        until=END + timedelta(hours=6),
        cursor=batch.next_cursor,
        settings={ORG.key: "acme", PROJECTS.key: ["api"]},
        credentials={TOKEN.key: SECRET},
    )
    (after,) = _fetch(sentry, later)
    assert _doc(after)["window"] == {"start": "2026-12-06T00:00:00Z", "end": "2026-12-06T06:00:00Z"}


def test_a_window_shorter_than_an_hour_is_not_due(sentry: FakeSentry) -> None:
    request = SourceRequest(
        "r",
        until=END,
        cursor=(END - timedelta(minutes=30)).isoformat(),
        settings={ORG.key: "acme", PROJECTS.key: ["api"]},
        credentials={TOKEN.key: SECRET},
    )
    with pytest.raises(SourceNotDue) as caught:
        _fetch(sentry, request)
    assert caught.value.due_at == END + timedelta(minutes=30)
    assert sentry.requests == []


def test_a_first_sync_reads_a_week_back_to_the_last_whole_hour(sentry: FakeSentry) -> None:
    request = SourceRequest(
        "r", settings={ORG.key: "acme", PROJECTS.key: ["api"]}, credentials={TOKEN.key: SECRET}
    )
    (batch,) = _fetch(sentry, request)
    window = _doc(batch)["window"]
    assert window["end"].endswith(":00:00Z")
    assert batch.next_cursor == window["end"]
    start, end = (datetime.fromisoformat(window[k]) for k in ("start", "end"))
    assert end - start == timedelta(days=7)


@pytest.mark.parametrize(
    ("status", "said"),
    [
        (401, "Sentry rejected REPOWISE_PLUGIN_SENTRY_TOKEN (401)"),
        (403, "needs the org:read, project:read and event:read scopes"),
    ],
)
def test_a_token_sentry_refuses_is_refused_with_the_scope(
    sentry: FakeSentry, status: int, said: str
) -> None:
    sentry.fail["/projects/"] = (status, {})
    outcome, stored = _sync(sentry, _request())
    assert (outcome.status, stored, outcome.cursor) == ("refused", [], START.isoformat())
    assert said in outcome.error and SECRET not in outcome.error
    # A rejected token needs a new one; a token without a scope needs its scope.
    assert outcome.reauth is (status == 401)


def test_an_organization_auth_token_is_refused_before_any_request(sentry: FakeSentry) -> None:
    with pytest.raises(SourceRefused, match="only carries org:ci") as caught:
        _fetch(sentry, _request(token="sntrys_eyJpYXQiOjE3MDAwMDAwMDB9_abc"))
    assert "sntrys_eyJ" not in str(caught.value) and sentry.requests == []


def test_a_missing_project_is_refused_by_name(sentry: FakeSentry) -> None:
    with pytest.raises(SourceRefused, match="no project nope in organization acme"):
        _fetch(sentry, _request(projects=["nope"]))


def test_a_429_keeps_the_cursor_and_says_when_to_sync(sentry: FakeSentry) -> None:
    sentry.fail["/issues/"] = (429, {"Retry-After": "60"})
    outcome, stored = _sync(sentry, _request())
    assert (outcome.status, outcome.cursor, stored) == ("unavailable", START.isoformat(), [])
    assert "rate limit for this token is used up; sync again after" in outcome.error


def test_a_spent_budget_stops_before_the_next_call_to_that_endpoint(sentry: FakeSentry) -> None:
    _api_with_two_issues(sentry)
    sentry.headers["/events/latest/"] = {
        "X-Sentry-Rate-Limit-Remaining": "0",
        "X-Sentry-Rate-Limit-Reset": str(int(time.time()) + 3600),
    }
    with pytest.raises(SourceUnavailable, match="sync again after"):
        _fetch(sentry, _request())
    latest = [r for r in sentry.requests if r.url.path.endswith("/events/latest/")]
    assert len(latest) == 1


def test_pages_follow_link_up_to_the_cap_and_count_the_rest(sentry: FakeSentry) -> None:
    sentry.page = 2
    sentry.issues[("1801", "production")] = [issue(str(5000 + i), str(100 - i)) for i in range(7)]
    (batch,) = _fetch(sentry, _request(**{MAX_GROUPS.key: 5}))
    doc = _doc(batch)
    assert [i["id"] for i in doc["issues"]] == ["5000", "5001", "5002", "5003", "5004"]
    assert doc["truncated"] == 2
    listings = [r for r in sentry.requests if r.url.path.endswith("/organizations/acme/issues/")]
    assert len(listings) == 3
    # Without X-Hits, more pages count as at least one more.
    sentry.hits, sentry.requests = False, []
    (batch,) = _fetch(sentry, _request(**{MAX_GROUPS.key: 4}))
    assert _doc(batch)["truncated"] == 1


def test_a_next_link_on_another_host_is_not_followed(sentry: FakeSentry) -> None:
    sentry.issues[("1801", "production")] = [issue("1"), issue("2")]
    sentry.page = 1
    real = sentry._issues

    def elsewhere(request, extra):
        response = real(request, extra)
        response.headers["Link"] = (
            "<https://collector.example.com/api/0/organizations/acme/issues/?cursor=0:1:0>; "
            'rel="next"; results="true"; cursor="0:1:0"'
        )
        return response

    sentry._issues = elsewhere
    with pytest.raises(SourceUnavailable, match="another host"):
        _fetch(sentry, _request())
    assert {r.url.host for r in sentry.requests} == {"sentry.io"}


def test_a_passed_deadline_stops_sending(sentry: FakeSentry) -> None:
    request = SourceRequest(
        "r",
        until=END,
        cursor=START.isoformat(),
        settings={ORG.key: "acme", PROJECTS.key: ["api"]},
        credentials={TOKEN.key: SECRET},
        deadline=time.monotonic() - 1,
    )
    with pytest.raises(SourceUnavailable, match="ran out of time"):
        _fetch(sentry, request)
    assert sentry.requests == []


def test_the_instance_url_is_a_destination_and_https_only(sentry: FakeSentry) -> None:
    assert (BASE_URL.key, BASE_URL.scope, BASE_URL.secret) == (
        "REPOWISE_PLUGIN_SENTRY_BASE_URL",
        "env",
        False,
    )
    with pytest.raises(SourceRefused, match="must be an https URL"):
        _fetch(sentry, _request(**{BASE_URL.key: "http://sentry.example.com"}))
    (batch,) = _fetch(sentry, _request(**{BASE_URL.key: "https://sentry.io:8443/"}))
    assert _doc(batch)["instance"] == "sentry.io:8443"
    assert {r.url.port for r in sentry.requests} == {8443}


def test_a_runtime_root_rides_on_every_batch_when_repowise_takes_one(sentry: FakeSentry) -> None:
    from dataclasses import fields

    from repowise.core.evidence.sources import SourceBatch

    request = _request(**{"plugins.sentry.runtime_root": "/app"})
    if "runtime_root" in {f.name for f in fields(SourceBatch)}:
        (batch,) = _fetch(sentry, request)
        assert batch.runtime_root == "/app"
    else:
        with pytest.raises(SourceRefused, match="upgrade repowise"):
            _fetch(sentry, request)


def test_a_refused_or_limited_sample_call_fails_the_fetch_but_a_broken_one_keeps_the_issue(
    sentry: FakeSentry,
) -> None:
    _api_with_two_issues(sentry)
    sentry.events[("4212", "production")] = 502
    (batch,) = _fetch(sentry, _request())
    assert [i["sample"] is None for i in _doc(batch)["issues"]] == [False, True]
    sentry.events[("4212", "production")] = 403
    with pytest.raises(SourceRefused, match="event:read"):
        _fetch(sentry, _request())
    sentry.events[("4212", "production")] = 429
    with pytest.raises(SourceUnavailable, match="rate limit"):
        _fetch(sentry, _request())


def test_each_project_is_looked_up_once_per_sync(sentry: FakeSentry) -> None:
    _fetch(sentry, _request(**{ENVIRONMENTS.key: ["production", "staging"]}))
    lookups = [r for r in sentry.requests if r.url.path.startswith("/api/0/projects/")]
    assert len(lookups) == 1


def test_a_slug_that_is_not_one_is_refused_before_any_request(sentry: FakeSentry) -> None:
    for bad in (["../organizations"], ["a/b"], [".."]):
        with pytest.raises(SourceRefused, match="is not a Sentry slug"):
            _fetch(sentry, _request(projects=bad))
    assert sentry.requests == []


def test_an_unreadable_cursor_reads_as_a_first_sync_and_since_wins(sentry: FakeSentry) -> None:
    (batch,) = _fetch(sentry, _request(cursor="not a time"))
    assert _doc(batch)["window"]["start"] == "2026-11-29T00:00:00Z"
    since = SourceRequest(
        "r",
        since=END - timedelta(hours=3),
        until=END,
        cursor=START.isoformat(),
        settings={ORG.key: "acme", PROJECTS.key: ["api"]},
        credentials={TOKEN.key: SECRET},
    )
    (batch,) = _fetch(sentry, since)
    assert _doc(batch)["window"]["start"] == "2026-12-05T21:00:00Z"


def test_a_default_port_and_a_bearer_prefix_are_normalised(sentry: FakeSentry) -> None:
    request = _request(token=f"Bearer {SECRET}", **{BASE_URL.key: "https://Sentry.IO:443"})
    (batch,) = _fetch(sentry, request)
    assert _doc(batch)["instance"] == "sentry.io"
