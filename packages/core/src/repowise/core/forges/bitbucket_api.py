"""Bitbucket REST APIs: the pull-request comment ``repowise ci-summary`` posts.

Bitbucket Cloud answers at one fixed root, ``https://api.bitbucket.org/2.0``,
so its token goes nowhere else. Bitbucket Data Center (and Server) answers
under its own base URL at ``/rest/api/1.0``. That base comes from the pull
request's web address, which Jenkins sets as ``CHANGE_URL``.

The token goes in a Bearer header (a repository, project or workspace access
token, or a Data Center HTTP access token), or in a Basic header with a user
name for an account token.
"""

from __future__ import annotations

import base64
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Any, ClassVar
from urllib.parse import quote

import httpx

from .rest import ForgeApi, ForgeApiError

CLOUD_API = "https://api.bitbucket.org/2.0"
#: Answers to an edit that mean "not this comment". Data Center refuses an edit
#: of another account's comment with 401, Cloud with 403.
NOT_OURS = frozenset({401, 403, 404})
PAGE_SIZE = 100

# A pull request's web address on Data Center (a project's or a user's
# repository, under any context path) and on Cloud. The host part takes no
# user info or backslash, so the token goes to the host a reader sees.
_DATA_CENTER_URL = re.compile(
    r"^(?P<base>https?://[^/?#@\\\s]+(?:/[^?#\\\s]*?)?)"
    r"/(?:projects/(?P<project>[^/?#]+)|users/(?P<user>[^/?#]+))"
    r"/repos/(?P<repo>[^/?#]+)/pull-requests/(?P<number>[0-9]{1,9})(?:[/?#].*)?$"
)
_CLOUD_URL = re.compile(
    r"^https://bitbucket\.org/(?P<workspace>[^/?#]+)/(?P<repo>[^/?#]+)"
    r"/pull-requests/(?P<number>[0-9]{1,9})(?:[/?#].*)?$"
)


class BitbucketError(ForgeApiError):
    """A Bitbucket request failed."""


class BitbucketClient(ForgeApi):
    """Requests against one Bitbucket API root."""

    label = "Bitbucket"
    error = BitbucketError
    status_hints: ClassVar[Mapping[int, str]] = {
        401: "Bitbucket rejected the token (401): it is missing, expired or revoked.",
        403: (
            "The token may not do this (403): it needs read and write access to the "
            "repository's pull requests."
        ),
        404: (
            "Bitbucket found nothing at {path} (404): check the repository and pull "
            "request, and that the token can see them."
        ),
    }
    not_json_hint = "check the Bitbucket URL"

    def __init__(
        self,
        api_url: str,
        token: str,
        *,
        user: str = "",
        timeout: float = 30.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if user:
            auth = "Basic " + base64.b64encode(f"{user}:{token}".encode()).decode("ascii")
        else:
            auth = f"Bearer {token}"
        super().__init__(
            api_url,
            {"Authorization": auth, "Accept": "application/json"},
            timeout=timeout,
            transport=transport,
            secrets=(token, auth.partition(" ")[2]),
        )


@dataclass(frozen=True, slots=True)
class PullRequest:
    """One pull request: the API root its comments live under, and their path."""

    api_url: str
    comments: str
    cloud: bool


def cloud_pull_request(full_name: str, number: int) -> PullRequest:
    workspace, _, repo = full_name.partition("/")
    path = (
        f"repositories/{quote(workspace, safe='')}/{quote(repo, safe='')}"
        f"/pullrequests/{int(number)}/comments"
    )
    return PullRequest(CLOUD_API, path, cloud=True)


def pull_request_from_url(url: str) -> PullRequest | None:
    """The pull request a web address names, on Cloud or Data Center, else ``None``."""
    url = url.strip()
    if match := _CLOUD_URL.match(url):
        return cloud_pull_request(f"{match['workspace']}/{match['repo']}", int(match["number"]))
    match = _DATA_CENTER_URL.match(url)
    if match is None:
        return None
    project = match["project"] or f"~{match['user']}"
    path = (
        f"projects/{quote(project, safe='~')}/repos/{quote(match['repo'], safe='')}"
        f"/pull-requests/{int(match['number'])}/comments"
    )
    return PullRequest(f"{match['base'].rstrip('/')}/rest/api/1.0", path, cloud=False)


def summary_comments(
    client: BitbucketClient, pr: PullRequest, marker: str
) -> Iterator[dict[str, Any]]:
    """Each top-level comment whose text starts with *marker*, oldest first, as
    ``{"id", "text", "version"}``. Anyone can write the marker: the caller edits
    only what Bitbucket lets its token edit."""
    found = _cloud_comments(client, pr) if pr.cloud else _data_center_comments(client, pr)
    for comment in found:
        if str(comment.get("text") or "").startswith(marker):
            yield comment


def _cloud_comments(client: BitbucketClient, pr: PullRequest) -> Iterator[dict[str, Any]]:
    url: str | None = client.url(pr.comments)
    params: dict[str, Any] | None = {"pagelen": PAGE_SIZE}
    while url:
        page = _page(client, client.send("GET", url, pr.comments, params, None), pr.comments)
        for comment in page["values"]:
            if comment.get("deleted") or comment.get("inline") or comment.get("parent"):
                continue
            text = (comment.get("content") or {}).get("raw")
            yield {"id": comment["id"], "text": text}
        # The next link carries the whole query.
        url, params = page.get("next"), None
        if url:
            client.on_this_host(url)


def _data_center_comments(client: BitbucketClient, pr: PullRequest) -> Iterator[dict[str, Any]]:
    """Comments from the pull request's activity: Data Center lists general
    comments only there."""
    activities = pr.comments.removesuffix("/comments") + "/activities"
    start: int | None = 0
    while start is not None:
        params = {"limit": PAGE_SIZE, "start": start}
        page = _page(
            client, client.send("GET", client.url(activities), activities, params, None), activities
        )
        for activity in page["values"]:
            comment = activity.get("comment")
            if activity.get("action") != "COMMENTED" or not comment:
                continue
            if activity.get("commentAction") != "ADDED" or activity.get("commentAnchor"):
                continue
            if comment.get("parent"):
                continue
            yield {
                "id": comment["id"],
                "text": comment.get("text"),
                "version": comment.get("version", 0),
            }
        start = None if page.get("isLastPage", True) else page.get("nextPageStart")


def _page(client: BitbucketClient, response: httpx.Response, path: str) -> dict[str, Any]:
    page = client.decode(response, path)
    if not isinstance(page, dict) or not isinstance(page.get("values"), list):
        raise BitbucketError(f"Bitbucket's answer to {path} was not a page of values.")
    return page


def post_comment(client: BitbucketClient, pr: PullRequest, body: str) -> dict[str, Any]:
    payload = {"content": {"raw": body}} if pr.cloud else {"text": body}
    return client.request("POST", pr.comments, json=payload)


def edit_comment(
    client: BitbucketClient, pr: PullRequest, comment: dict[str, Any], body: str
) -> dict[str, Any]:
    path = f"{pr.comments}/{int(comment['id'])}"
    if pr.cloud:
        return client.request("PUT", path, json={"content": {"raw": body}})
    # Data Center refuses an edit that does not name the version it replaces.
    return client.request("PUT", path, json={"text": body, "version": comment["version"]})


def current_text(
    client: BitbucketClient, pr: PullRequest, comment: dict[str, Any], marker: str
) -> str:
    """*comment*'s text to count resolved findings against, as the edit will replace it.

    Data Center's activity list can show an older text and version, so the
    comment is read again and both are kept together for :func:`edit_comment`.
    A comment that no longer opens with *marker* is skipped (as a 404).
    """
    if pr.cloud:
        return str(comment.get("text") or "")
    fresh = client.request("GET", f"{pr.comments}/{int(comment['id'])}")
    text = str(fresh.get("text") or "")
    if not text.startswith(marker):
        raise BitbucketError("The comment no longer opens with the summary marker.", 404)
    comment.update(text=text, version=fresh["version"])
    return text
