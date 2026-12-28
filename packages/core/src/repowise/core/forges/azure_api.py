"""Azure DevOps REST API: the pull-request thread ``repowise ci-summary`` posts.

Works the same on Azure DevOps Services and Server (on-prem): the caller passes
the collection URL, which Azure Pipelines exposes as ``System.CollectionUri``
(``https://dev.azure.com/org/`` or ``https://tfs.corp.example/tfs/DefaultCollection/``).
API version 5.0 is the oldest Azure DevOps Server 2019 serves, and Services
still serves it. The token goes in a Basic header with an empty user name,
which takes both the pipeline's ``System.AccessToken`` and a personal access
token.
"""

from __future__ import annotations

import base64
from collections.abc import Iterator, Mapping
from typing import Any, ClassVar
from urllib.parse import quote

import httpx

from . import rest
from .rest import ForgeApi, ForgeApiError

#: Azure refuses an edit of another account's comment. The status it uses is
#: not documented, so 400 counts too. Ceiling: a 400 for another reason would
#: post a second thread, and the comment's size (a capped list of findings)
#: stays far below the one limit Azure checks.
NOT_OURS = rest.NOT_OURS | {400}
#: A thread posted closed never holds up a "check for comment resolution" policy.
_CLOSED = 4
_TEXT = 1


class AzureDevOpsError(ForgeApiError):
    """An Azure DevOps request failed."""


class AzureDevOpsClient(ForgeApi):
    """Requests against one collection (``https://dev.azure.com/org``)."""

    label = "Azure DevOps"
    error = AzureDevOpsError
    status_hints: ClassVar[Mapping[int, str]] = {
        401: "Azure DevOps rejected the token (401): it is missing, expired or revoked.",
        403: (
            "The token may not do this (403): the pipeline's build service account, "
            "or the personal access token's user, needs Contribute to pull requests "
            "on the repository."
        ),
        404: (
            "Azure DevOps found nothing at {path} (404): check the collection URL, "
            "project, repository and pull request, and that the token can see them."
        ),
    }
    # Azure answers a refused token with a 203 sign-in page, not a 401.
    not_json_hint = (
        "check the collection URL, and that the token is valid (a refused token "
        "gets a sign-in page)"
    )

    def __init__(
        self,
        collection_url: str,
        token: str,
        *,
        timeout: float = 30.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        basic = base64.b64encode(f":{token}".encode()).decode("ascii")
        super().__init__(
            collection_url,
            {"Authorization": f"Basic {basic}", "Accept": "application/json"},
            timeout=timeout,
            transport=transport,
            secrets=(token, basic),
        )


def threads_path(project: str, repository: str, pull_request: int) -> str:
    """The pull request's threads, under the collection URL."""
    if {project, repository} & {".", ".."}:
        # httpx would resolve a dot segment and leave the collection path.
        raise ValueError(f"{project}/{repository} is not a project and repository.")
    return (
        f"{quote(project, safe='')}/_apis/git/repositories/{quote(repository, safe='')}"
        f"/pullRequests/{int(pull_request)}/threads"
    )


#: The oldest REST version Azure DevOps Server 2019 serves, which Services serves too.
_VERSION = {"api-version": "5.0"}


def summary_comments(
    client: AzureDevOpsClient, threads: str, marker: str
) -> Iterator[tuple[int, dict[str, Any]]]:
    """``(thread id, first comment)`` for each live thread whose first comment
    starts with *marker*, oldest first. Anyone can write the marker: the
    caller edits only what Azure lets its token edit."""
    answer = client.request("GET", threads, params=_VERSION)
    if not isinstance(answer, dict) or not isinstance(answer.get("value"), list):
        raise AzureDevOpsError(f"Azure DevOps' answer to {threads} was not a thread list.")
    for thread in answer["value"]:
        comments = thread.get("comments") or []
        if thread.get("isDeleted") or not comments:
            continue
        first = comments[0]
        if not first.get("isDeleted") and str(first.get("content") or "").startswith(marker):
            yield int(thread["id"]), first


def post_thread(client: AzureDevOpsClient, threads: str, body: str) -> dict[str, Any]:
    payload = {
        "comments": [{"parentCommentId": 0, "content": body, "commentType": _TEXT}],
        "status": _CLOSED,
    }
    return client.request("POST", threads, params=_VERSION, json=payload)


def edit_comment(
    client: AzureDevOpsClient, threads: str, thread_id: int, comment_id: int, body: str
) -> dict[str, Any]:
    path = f"{threads}/{int(thread_id)}/comments/{int(comment_id)}"
    return client.request("PATCH", path, params=_VERSION, json={"content": body})
