"""Sentry's REST API with the evidence-source failure rules.

No retries: a sync runs again on the next ``repowise update`` from the same
cursor. Messages are written here and never quote a request or a header, so
the token cannot leak into one. Redirects are not followed, so the token only
ever goes to the configured instance.
"""

from __future__ import annotations

import re
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

from repowise.core.evidence.sources import SourceRefused, SourceUnavailable

#: What an internal integration needs: Organization, Project and Issue & Event, read.
SCOPES = "org:read, project:read and event:read"
#: Sentry's largest page.
PAGE = 100
#: Longest pause for a spent rate limit budget before the sync stops instead.
SHORT_WAIT = 5.0

_NEXT = re.compile(r'<([^>]+)>;\s*rel="next";\s*results="(true|false)"')


class _NoAnswer(SourceUnavailable):
    """The network failed or the answer was not JSON: a sample call keeps its issue."""


class SentryApi:
    """GET requests against one Sentry instance with one token."""

    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        token_name: str,
        transport: httpx.BaseTransport | None = None,
        deadline: float | None = None,
    ) -> None:
        self._token_name = token_name
        self._deadline = deadline
        #: Endpoint -> when its budget resets, once Sentry says this token spent it.
        #: Sentry limits each endpoint on its own.
        self._spent: dict[str, datetime] = {}
        self._project_ids: dict[tuple[str, str], str] = {}
        self._http = httpx.Client(
            base_url=base_url.rstrip("/") + "/api/0/",
            headers={"Authorization": f"Bearer {token}"},
            timeout=30.0,
            transport=transport,
            follow_redirects=False,
        )

    def close(self) -> None:
        self._http.close()

    def project_id(self, org: str, project: str) -> str:
        """The numeric id of *project*, which also proves the token can read it."""
        if (org, project) in self._project_ids:
            return self._project_ids[(org, project)]
        response = self._get("project", f"projects/{org}/{project}/", {})
        if response.status_code == 404:
            raise SourceRefused(
                f"Sentry has no project {project} in organization {org}, or the token "
                f"cannot see it; check plugins.sentry.org and plugins.sentry.projects."
            )
        body = _json(self._checked(response))
        if not isinstance(body, Mapping) or not str(body.get("id") or "").strip():
            raise SourceUnavailable("Sentry's project answer held no id; sync again later.")
        self._project_ids[(org, project)] = str(body["id"])
        return self._project_ids[(org, project)]

    def issues(
        self, org: str, params: Mapping[str, Any], cap: int
    ) -> tuple[list[Mapping[str, Any]], int]:
        """Up to *cap* issues of the list endpoint, following ``Link``, and how many were left out."""
        kept: list[Mapping[str, Any]] = []
        left_out = 0
        url: str | None = f"organizations/{org}/issues/"
        query: Mapping[str, Any] | None = {**params, "limit": PAGE}
        while url is not None:
            items, headers = self._issue_page(org, url, query)
            room = cap - len(kept)
            kept.extend(items[:room])
            left_out += max(0, len(items) - room)
            if len(kept) >= cap:
                return kept, _past_cap(
                    headers, len(kept), left_out, _next_link(headers) is not None
                )
            url = _next_page(headers, self._http.base_url)
            query = None  # the next link carries every parameter
        return kept, left_out

    def _issue_page(
        self, org: str, url: str, query: Mapping[str, Any] | None
    ) -> tuple[list[Mapping[str, Any]], Mapping[str, str]]:
        response = self._get("issues", url, query)
        if response.status_code == 404:
            raise SourceRefused(
                f"Sentry has no organization {org}, or the token cannot see it; "
                "check plugins.sentry.org."
            )
        page = _json(self._checked(response))
        if not isinstance(page, list):
            raise SourceUnavailable("Sentry's issue list was not a list; sync again later.")
        items = [i for i in page if isinstance(i, Mapping) and str(i.get("id") or "")]
        return items, response.headers

    def latest_event(self, org: str, issue_id: str, environment: str, start: str, end: str) -> Any:
        """The issue's latest event in *environment* within the window, or None when Sentry cannot give it.

        Bounded by the window, so a retry of the same window picks the same
        event. A refused token, a spent budget and a passed deadline still stop
        the fetch; any other failure keeps the issue with no sample.
        """
        try:
            response = self._get(
                "latest",
                f"organizations/{org}/issues/{issue_id}/events/latest/",
                {
                    "environment": environment,
                    "start": start,
                    "end": end,
                    "collapse": "adjacentEvents",
                },
            )
            if response.status_code in (401, 403, 429):
                self._checked(response)
            if not response.is_success:
                return None
            body = _json(response)
        except _NoAnswer:
            return None
        return body if isinstance(body, Mapping) else None

    def short_id(self, org: str, short_id: str) -> Mapping[str, Any] | None:
        """Sentry's answer for the issue *short_id* names (``API-4F2``), or None when it names none."""
        return self._found("shortid", f"organizations/{org}/shortids/{short_id}/")

    def issue(self, org: str, issue_id: str) -> Mapping[str, Any] | None:
        """The issue with its activity, or None when Sentry no longer has it."""
        return self._found("issue", f"organizations/{org}/issues/{issue_id}/")

    def _found(self, endpoint: str, url: str) -> Mapping[str, Any] | None:
        """A JSON object at *url*, None for a 404; any other failure stops the fetch."""
        response = self._get(endpoint, url, {})
        if response.status_code == 404:
            return None
        body = _json(self._checked(response))
        return body if isinstance(body, Mapping) else None

    def _get(self, endpoint: str, url: str, params: Mapping[str, Any] | None) -> httpx.Response:
        self._check_deadline()
        spent = self._spent.get(endpoint)
        if spent is not None:
            self._wait_for(spent)
            del self._spent[endpoint]
        try:
            response = self._http.get(url, params=params, timeout=self._timeout())
        except httpx.HTTPError as exc:
            raise _NoAnswer(
                f"Sentry did not answer ({type(exc).__name__}); sync again later."
            ) from None
        # An answer that came after the host stopped waiting is not used.
        self._check_deadline()
        if response.headers.get("X-Sentry-Rate-Limit-Remaining", "").strip() == "0":
            self._spent[endpoint] = _reset_at(response.headers) or datetime.now(UTC)
        return response

    def _wait_for(self, reset: datetime) -> None:
        """Wait out a budget that resets within :data:`SHORT_WAIT` seconds; else stop, cursor kept.

        Sentry's budgets are short windows, so a sync that reads many issues
        usually only has to pause a moment. Never past the host's deadline.
        """
        wait = (reset - datetime.now(UTC)).total_seconds()
        if wait <= 0:
            return
        if wait > SHORT_WAIT or (
            self._deadline is not None and time.monotonic() + wait >= self._deadline
        ):
            raise _rate_limited(reset)
        time.sleep(wait)

    def _check_deadline(self) -> None:
        if self._deadline is not None and time.monotonic() >= self._deadline:
            raise SourceUnavailable(
                "the sync ran out of time; the next sync reads this window again."
            )

    def _timeout(self) -> float:
        """30 seconds, or less when the host's deadline is nearer."""
        if self._deadline is None:
            return 30.0
        return max(0.1, min(30.0, self._deadline - time.monotonic()))

    def _checked(self, response: httpx.Response) -> httpx.Response:
        """*response* when it succeeded, else the seam's failure for its status."""
        status = response.status_code
        if response.is_success:
            return response
        if status == 401:
            raise SourceRefused(
                f"Sentry rejected {self._token_name} (401): it is missing, expired or revoked. "
                f"Create one with {SCOPES}.",
                reauth=True,
            )
        if status == 403:
            raise SourceRefused(
                f"Sentry refused the request (403): {self._token_name} needs the {SCOPES} "
                "scopes (an internal integration with read access to Organization, Project "
                "and Issue & Event)."
            )
        if status == 429:
            raise _rate_limited(_retry_at(response.headers))
        if status >= 500:
            raise SourceUnavailable(f"Sentry answered {status}; sync again later.")
        # Fixed text: an answer's own words could echo what was sent.
        raise SourceRefused(
            f"Sentry refused the request ({status}); check the plugins.sentry settings."
        )


def _json(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError:
        raise _NoAnswer("Sentry's answer was not JSON; sync again later.") from None


def _next_link(headers: Mapping[str, str]) -> str | None:
    """The next page's URL when Sentry says it has results."""
    found = _NEXT.search(headers.get("Link", ""))
    return found.group(1) if found is not None and found.group(2) == "true" else None


def _next_page(headers: Mapping[str, str], base: httpx.URL) -> str | None:
    """The next page to read, refusing one on another host: the token goes to the instance only."""
    link = _next_link(headers)
    if link is None:
        return None
    url = httpx.URL(link)
    if (url.scheme, url.host, url.port) != (base.scheme, base.host, base.port):
        raise SourceUnavailable("Sentry's next page is on another host; it is not read.")
    return link


def _past_cap(headers: Mapping[str, str], kept: int, seen_past: int, more: bool) -> int:
    """Issues left out once the cap is reached.

    The ones read past the cap, and when another page has results, Sentry's
    ``X-Hits`` total (an estimate it may give) or at least one more. With no
    next page, only what was read counts.
    """
    if not more:
        return seen_past
    hits = _int(headers.get("X-Hits"))
    return max(seen_past + 1, hits - kept) if hits is not None else seen_past + 1


def _int(value: Any) -> int | None:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _reset_at(headers: Mapping[str, str]) -> datetime | None:
    seconds = _int(headers.get("X-Sentry-Rate-Limit-Reset"))
    return datetime.fromtimestamp(seconds, UTC) if seconds else None


def _retry_at(headers: Mapping[str, str]) -> datetime | None:
    """When ``Retry-After`` (seconds or an HTTP date) or Sentry's reset says to try again."""
    raw = headers.get("Retry-After", "").strip()
    wait = _int(raw)
    if wait is not None:
        return datetime.fromtimestamp(time.time() + wait, UTC)
    try:
        return parsedate_to_datetime(raw).astimezone(UTC)
    except (TypeError, ValueError):
        return _reset_at(headers)


def _rate_limited(at: datetime | None) -> SourceUnavailable:
    when = f"after {at:%Y-%m-%d %H:%M:%S} UTC" if at else "later"
    return SourceUnavailable(f"Sentry's rate limit for this token is used up; sync again {when}.")


__all__ = ["PAGE", "SCOPES", "SentryApi"]
