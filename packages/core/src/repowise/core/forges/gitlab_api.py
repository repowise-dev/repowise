"""GitLab REST API (v4): one request helper and merge-request notes.

Works the same on gitlab.com and a self-managed host: the caller passes the
API root, which GitLab CI exposes as ``CI_API_V4_URL``. The token goes in a
``PRIVATE-TOKEN`` header, so a project, group or personal access token works.
A CI job token does not: GitLab does not let it write merge-request notes.

Errors raise :class:`GitLabError` with a message that says what to check.
A busy or briefly failing GitLab (429, a 5xx, a dropped connection) is
retried with backoff first (:mod:`.rest`).
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from typing import Any, ClassVar
from urllib.parse import quote

import httpx

from .rest import ForgeApi, ForgeApiError, edit_own_or_post

#: Largest page GitLab serves.
PER_PAGE = 100
#: The one answer to an edit that moves on to a new note: the note was deleted.
#: GitLab lets a Maintainer's token edit other people's notes, so a refused edit
#: can't tell whose note it is. :func:`find_note` checks the author instead, and a
#: 403 on the token's own note is an error.
_DELETED = frozenset({404})


class GitLabError(ForgeApiError):
    """A GitLab request failed; ``status`` is the HTTP status, ``None`` when unreachable."""


class GitLabClient(ForgeApi):
    """Requests against one GitLab API root (``https://gitlab.example.com/api/v4``).

    *transport* stands in for the network in tests.
    """

    label = "GitLab"
    error = GitLabError
    status_hints: ClassVar[Mapping[int, str]] = {
        401: "GitLab rejected the token (401): it is missing, expired or revoked.",
        403: (
            "The token may not do this (403): it needs the api scope and at least the "
            "Reporter role on the project."
        ),
        404: (
            "GitLab found nothing at {path} (404): check the API URL, project and merge "
            "request, and that the token can see the project."
        ),
    }
    not_json_hint = "check that the API URL ends in /api/v4"

    def __init__(
        self,
        api_url: str,
        token: str,
        *,
        timeout: float = 30.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        super().__init__(
            api_url,
            {"PRIVATE-TOKEN": token},
            timeout=timeout,
            transport=transport,
            secrets=(token,),
        )

    def paginate(self, path: str, *, params: Mapping[str, Any] | None = None) -> Iterator[Any]:
        """Every item of a list endpoint, page by page, following GitLab's ``Link`` header."""
        url: str | None = self.url(path)
        query: Mapping[str, Any] | None = {"per_page": PER_PAGE, **(params or {})}
        while url:
            response = self.send("GET", url, path, query, None)
            page = self.decode(response, path)
            if not isinstance(page, list):
                raise GitLabError(f"GitLab's answer to {path} was not a list.")
            yield from page
            url = response.links.get("next", {}).get("url")
            # The next link carries the whole query.
            query = None
            if url:
                self.on_this_host(url)


def project_path(project: int | str) -> str:
    """``projects/<id>``: a numeric id, or a ``group/name`` path encoded as one segment."""
    return f"projects/{quote(str(project), safe='')}"


def _notes_path(project: int | str, mr_iid: int) -> str:
    return f"{project_path(project)}/merge_requests/{int(mr_iid)}/notes"


def _matching_notes(
    client: GitLabClient, path: str, marker: str, author_id: int
) -> Iterator[dict[str, Any]]:
    for note in client.paginate(path, params={"sort": "asc", "order_by": "created_at"}):
        if (
            not note.get("system")
            and (note.get("author") or {}).get("id") == author_id
            and str(note.get("body") or "").startswith(marker)
        ):
            yield note


def find_note(
    client: GitLabClient, project: int | str, mr_iid: int, marker: str
) -> dict[str, Any] | None:
    """The token's own note on the merge request whose body starts with *marker*."""
    me = client.request("GET", "user")["id"]
    return next(_matching_notes(client, _notes_path(project, mr_iid), marker, me), None)


def create_note(client: GitLabClient, project: int | str, mr_iid: int, body: str) -> dict[str, Any]:
    return client.request("POST", _notes_path(project, mr_iid), json={"body": body})


def update_note(
    client: GitLabClient, project: int | str, mr_iid: int, note_id: int, body: str
) -> dict[str, Any]:
    return client.request(
        "PUT", f"{_notes_path(project, mr_iid)}/{int(note_id)}", json={"body": body}
    )


def reconcile_created_note(
    client: GitLabClient, project: int | str, mr_iid: int, marker: str, created: dict[str, Any]
) -> dict[str, Any]:
    """Keep the lowest note ID if concurrent pipelines created the same summary.

    When that is another pipeline's note, it takes this run's text before the
    new note goes, so the newer result is the one that stays.
    The POST response identifies the token's author. Take a snapshot of all
    matching pages before deleting so deletions do not shift the pagination.
    """
    path = _notes_path(project, mr_iid)
    author_id = created["author"]["id"]
    created_id = created["id"]
    if type(author_id) is not int or type(created_id) is not int:
        raise GitLabError("GitLab did not identify the newly posted note or its author.")
    notes = {created_id: created}
    for note in _matching_notes(client, path, marker, author_id):
        if type(note.get("id")) is int:
            notes[note["id"]] = note
    oldest_id = min(notes)
    if oldest_id != created_id:
        notes[oldest_id] = update_note(client, project, mr_iid, oldest_id, created["body"])
    # This run's own note goes last, so when a delete fails it still exists.
    for note_id in sorted(notes.keys() - {oldest_id}, key=lambda found: (found == created_id, found)):
        note_path = f"{path}/{note_id}"
        try:
            client.send("DELETE", client.url(note_path), note_path, None, None)
        except GitLabError as exc:
            if exc.status != 404:
                raise
    return notes[oldest_id]


def upsert_note(
    client: GitLabClient,
    project: int | str,
    mr_iid: int,
    body: str,
    *,
    existing: Mapping[str, Any] | None,
) -> tuple[dict[str, Any], bool]:
    """Edit *existing* (from :func:`find_note`) to *body*, or post a new note.

    Returns the note and whether it was created. A note deleted since it was
    found is replaced by a new one.
    """
    return edit_own_or_post(
        () if existing is None else (existing,),
        previous=lambda note: note.get("body"),
        render=lambda _previous: body,
        edit=lambda note, text: update_note(client, project, mr_iid, note["id"], text),
        post=lambda text: create_note(client, project, mr_iid, text),
        not_ours=_DELETED,
    )
