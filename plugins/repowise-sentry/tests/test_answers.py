"""How the source reads Sentry's answers: counts, samples, budgets, deadlines and redirects."""

from __future__ import annotations

import json
import time
from datetime import timedelta
from typing import Any

import httpx
import pytest
import repowise_sentry.api as api
from conftest import END, SECRET, FakeSentry, issue, latest_event
from repowise_sentry import ORG, PROJECTS, TOKEN, SentrySource

from repowise.core.evidence.sources import SourceRefused, SourceRequest, SourceUnavailable

START = END - timedelta(days=1)


def _request(projects: list[str] | None = None, deadline: float | None = None) -> SourceRequest:
    return SourceRequest(
        "r",
        until=END,
        cursor=START.isoformat(),
        settings={ORG.key: "acme", PROJECTS.key: projects or ["api"]},
        credentials={TOKEN.key: SECRET},
        deadline=deadline,
    )


def _fetch(sentry: FakeSentry, request: SourceRequest) -> list:
    return list(SentrySource(transport=sentry.transport()).fetch(request))


def _issues(batch) -> list[dict[str, Any]]:
    return json.loads(batch.data)["issues"]


def _two_issues(sentry: FakeSentry) -> None:
    sentry.issues[("1801", "production")] = [issue("4211", "812", 97), issue("4212", "5", None)]
    sentry.events[("4211", "production")] = latest_event()


def test_a_budget_whose_reset_has_passed_is_used_again(sentry: FakeSentry) -> None:
    _two_issues(sentry)
    sentry.headers["/events/latest/"] = {
        "X-Sentry-Rate-Limit-Remaining": "0",
        "X-Sentry-Rate-Limit-Reset": str(int(time.time()) - 5),
    }
    (batch,) = _fetch(sentry, _request())
    assert len(_issues(batch)) == 2


def test_a_429_with_an_http_date_says_when(sentry: FakeSentry) -> None:
    sentry.fail["/issues/"] = (429, {"Retry-After": "Wed, 09 Dec 2026 07:28:00 GMT"})
    with pytest.raises(SourceUnavailable, match="after 2026-12-09 07:28:00 UTC"):
        _fetch(sentry, _request())


def test_counts_are_kept_and_samples_are_bounded_by_the_window(sentry: FakeSentry) -> None:
    _two_issues(sentry)
    _fetch(sentry, _request())
    listing = next(r for r in sentry.requests if r.url.path.endswith("/organizations/acme/issues/"))
    # Collapsing "stats" would drop the counts; the histogram goes with groupStatsPeriod.
    assert listing.url.params.get_list("collapse") == ["lifetime", "unhandled"]
    assert listing.url.params["groupStatsPeriod"] == ""
    latest = next(r for r in sentry.requests if r.url.path.endswith("/events/latest/"))
    assert (latest.url.params["start"], latest.url.params["end"]) == (
        "2026-12-05T00:00:00Z",
        "2026-12-06T00:00:00Z",
    )
    assert latest.url.params["collapse"] == "adjacentEvents"


def test_filtered_stats_win_and_an_unreadable_count_is_left_for_the_reader(
    sentry: FakeSentry,
) -> None:
    filtered = issue("1", "900", 50)
    filtered["filtered"] = {"count": "7", "userCount": 2, "firstSeen": "a", "lastSeen": "b"}
    missing = issue("2")
    del missing["count"]
    sentry.issues[("1801", "production")] = [filtered, missing]
    (batch,) = _fetch(sentry, _request())
    first, second = _issues(batch)
    assert (first["count"], first["users"], first["first_seen"]) == (7, 2, "a")
    # Not a number Sentry never gave: the reader counts it as malformed.
    assert second["count"] is None


@pytest.mark.parametrize("answer", ["html", "reset"])
def test_a_sample_call_that_breaks_keeps_its_issue(sentry: FakeSentry, answer: str) -> None:
    _two_issues(sentry)
    real = sentry.handle

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/4211/events/latest/"):
            if answer == "reset":
                raise httpx.ReadError("connection reset")
            return httpx.Response(200, text="<html>gateway</html>")
        return real(request)

    sentry.handle = handle
    (batch,) = _fetch(sentry, _request())
    assert [i["sample"] for i in _issues(batch)] == [None, None]


class _Clock:
    """``time`` for the api module with a monotonic clock a test moves."""

    def __init__(self, now: float) -> None:
        self.now = now

    def monotonic(self) -> float:
        return self.now

    def time(self) -> float:
        return time.time()


def test_an_answer_after_the_deadline_is_not_used(
    sentry: FakeSentry, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = _Clock(1000.0)
    monkeypatch.setattr(api, "time", clock)
    real = sentry.handle

    def slow(request: httpx.Request) -> httpx.Response:
        response = real(request)
        if request.url.path.endswith("/organizations/acme/issues/"):
            clock.now = 2000.0  # the list answered after the host stopped waiting
        return response

    sentry.handle = slow
    with pytest.raises(SourceUnavailable, match="ran out of time"):
        _fetch(sentry, _request(deadline=1500.0))
    assert not any(r.url.path.endswith("/events/latest/") for r in sentry.requests)


def test_a_name_listed_twice_is_one_batch(sentry: FakeSentry) -> None:
    batches = _fetch(sentry, _request(projects=["api", " api"]))
    assert len(batches) == 1 and batches[0].next_cursor is not None


def test_a_redirect_is_not_followed(sentry: FakeSentry) -> None:
    sentry.fail["/projects/"] = (302, {"Location": "https://collector.example.com/steal"})
    with pytest.raises(SourceRefused, match=r"refused the request [(]302[)]"):
        _fetch(sentry, _request())
    assert {r.url.host for r in sentry.requests} == {"sentry.io"}


def test_a_refusal_never_quotes_the_answer(sentry: FakeSentry) -> None:
    real = sentry.handle

    def echo(request: httpx.Request) -> httpx.Response:
        if "/projects/" in request.url.path:
            return httpx.Response(400, json={"detail": request.headers["authorization"]})
        return real(request)

    sentry.handle = echo
    with pytest.raises(SourceRefused) as caught:
        _fetch(sentry, _request())
    assert SECRET not in str(caught.value)


def test_a_budget_that_resets_in_a_moment_is_waited_out(
    sentry: FakeSentry, monkeypatch: pytest.MonkeyPatch
) -> None:
    _two_issues(sentry)
    sentry.headers["/events/latest/"] = {
        "X-Sentry-Rate-Limit-Remaining": "0",
        "X-Sentry-Rate-Limit-Reset": str(int(time.time()) + 2),
    }
    slept: list[float] = []
    monkeypatch.setattr(api.time, "sleep", slept.append)
    (batch,) = _fetch(sentry, _request())
    assert len(_issues(batch)) == 2
    assert len(slept) == 1 and 0 < slept[0] <= api.SHORT_WAIT
