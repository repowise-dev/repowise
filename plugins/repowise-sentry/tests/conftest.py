"""A fake Sentry instance that answers the endpoints the plugin reads, and records each request.

Its answers follow the shapes in Sentry's API reference (List an
Organization's Issues, Retrieve an Issue Event, Retrieve a Project, Resolve
a Short ID, Retrieve an Issue, the pagination and rate limit headers);
``fixtures/latest_event.json`` is an event in the REST ``entries`` shape.
``fixtures/shortid.json`` and ``fixtures/issue_details.json`` are answers
recorded from a live Sentry organization, with its names and ids replaced.
An unexpected request fails the test.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

FIXTURES = Path(__file__).parent / "fixtures"
#: The token a test sends; it must never reach a batch, a message or a log.
SECRET = "sntryu_s3cr3t-sentinel-77c1"
#: The window end tests pass as ``until``.
END = datetime(2026, 12, 6, 0, 0, tzinfo=UTC)
PROJECT_IDS = {"api": "1801", "web": "1802", "my-api": "1803"}


def latest_event() -> dict[str, Any]:
    return json.loads((FIXTURES / "latest_event.json").read_text(encoding="utf-8"))


def issue(issue_id: str, count: str = "12", users: int | None = 3) -> dict[str, Any]:
    """One list item as the issues endpoint returns it (``count`` is a string)."""
    item: dict[str, Any] = {
        "id": issue_id,
        "shortId": f"API-{issue_id}",
        "title": "KeyError: 'user_id'",
        "culprit": "app.api.users in get_user",
        "level": "error",
        "metadata": {"type": "KeyError", "value": "'user_id'"},
        "status": "unresolved",
        "count": count,
        "firstSeen": "2026-11-30T08:00:00Z",
        "lastSeen": "2026-12-05T10:21:07Z",
        "filtered": None,
        "project": {"id": "1801", "slug": "api"},
    }
    if users is not None:
        item["userCount"] = users
    return item


class FakeSentry:
    def __init__(self) -> None:
        #: (project id, environment) -> issues, most frequent first.
        self.issues: dict[tuple[str, str], list[dict[str, Any]]] = {}
        #: (issue id, environment) -> the latest event, or an int status to answer with.
        self.events: dict[tuple[str, str], Any] = {}
        self.page = 100
        self.hits = True
        #: path fragment -> (status, headers) to answer once that path is asked.
        self.fail: dict[str, tuple[int, dict[str, str]]] = {}
        #: path fragment -> headers added to every answer for that path.
        self.headers: dict[str, dict[str, str]] = {}
        self.requests: list[httpx.Request] = []
        #: Short id, upper case -> the short id lookup's answer (``fixtures/shortid.json`` shape).
        self.short_ids: dict[str, dict[str, Any]] = {}
        #: Issue id -> its details with activity, or an int status to answer with.
        self.details: dict[str, Any] = {}

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        assert request.headers["authorization"] == f"Bearer {SECRET}"
        # A self-hosted instance may live under a path.
        path = request.url.path.removeprefix("/tools")
        extra: dict[str, str] = {}
        for fragment, headers in self.headers.items():
            if fragment in path:
                extra.update(headers)
        for fragment, (status, headers) in self.fail.items():
            if fragment in path:
                return httpx.Response(status, headers=headers, json={"detail": "refused"})
        if path.startswith("/api/0/projects/acme/"):
            slug = path.rstrip("/").rsplit("/", 1)[-1]
            if slug not in PROJECT_IDS:
                return httpx.Response(404, json={"detail": "The requested resource does not exist"})
            return httpx.Response(200, headers=extra, json={"id": PROJECT_IDS[slug], "slug": slug})
        if path == "/api/0/organizations/acme/issues/":
            return self._issues(request, extra)
        if (issue := self._issue(path, extra)) is not None:
            return issue
        if path.endswith("/events/latest/"):
            issue_id = path.split("/")[-4]
            answer = self.events.get((issue_id, request.url.params["environment"]), 404)
            if isinstance(answer, int):
                return httpx.Response(answer, headers=extra, json={"detail": "nope"})
            return httpx.Response(200, headers=extra, json=answer)
        raise AssertionError(f"unexpected request {request.method} {request.url}")

    def _issue(self, path: str, extra: dict[str, str]) -> httpx.Response | None:
        """A short id lookup or one issue's details; None for any other path."""
        if path.startswith("/api/0/organizations/acme/shortids/"):
            short = path.rstrip("/").rsplit("/", 1)[-1].upper()
            if short not in self.short_ids:
                return httpx.Response(404, headers=extra, json={"detail": "Short ID not found"})
            return httpx.Response(200, headers=extra, json=self.short_ids[short])
        if not (path.startswith("/api/0/organizations/acme/issues/") and path.count("/") == 7):
            return None
        answer = self.details.get(path.split("/")[6], 404)
        if isinstance(answer, int):
            return httpx.Response(answer, headers=extra, json={"detail": "nope"})
        return httpx.Response(200, headers=extra, json=answer)

    def _issues(self, request: httpx.Request, extra: dict[str, str]) -> httpx.Response:
        params = request.url.params
        assert "statsPeriod" not in params
        items = self.issues.get((params["project"], params["environment"]), [])
        offset = int(params.get("cursor", "0:0:0").split(":")[1])
        page = items[offset : offset + self.page]
        more = offset + self.page < len(items)
        nxt = str(request.url.copy_set_param("cursor", f"0:{offset + self.page}:0"))
        headers = {
            **extra,
            "Link": f'<{nxt}>; rel="next"; results="{"true" if more else "false"}"; '
            f'cursor="0:{offset + self.page}:0"',
        }
        if self.hits:
            headers["X-Hits"] = str(len(items))
        return httpx.Response(200, headers=headers, json=page)

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)


@pytest.fixture
def sentry() -> FakeSentry:
    return FakeSentry()
