"""Linear issues for repowise: the ``issue-source`` named ``linear``.

A commit is linked to a Linear issue two ways:

* its message names the issue's identifier (``ENG-42: handle empty carts``),
  for the workspace's own team keys only, so ``UTF-8`` never reads as a key;
* its pull or merge request number (``Handle empty carts (#12)``) is a pull
  request that Linear's GitHub or GitLab integration attached to the issue
  as closing it (a magic word, the branch name or the title). A request that
  only refers to the issue (``Related to``, ``Part of``) links nothing.

Linear has no issue types, so labels decide: a label in
``plugins.linear.bug_labels`` makes the issue a ``bug`` (``incident`` for a
label named incident), ``Feature`` or ``Improvement`` a ``feature``, anything
else ``other``. Only bugs and incidents count as fixes.

Nothing about people is read: no assignee, creator, subscriber or email.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

import httpx

from repowise.core.issues import (
    IssueCommit,
    IssueLink,
    IssueRequest,
    SourceRefused,
    SourceUnavailable,
    issue_sources,
    tracker_keys,
)
from repowise.core.settings.plugins import plugin_setting, register_settings

__all__ = ["BUG_LABELS", "TEAMS", "TOKEN", "LinearIssues", "link_type", "register"]

API_URL = "https://api.linear.app/graphql"

TOKEN = plugin_setting(
    "linear",
    "token",
    "str",
    None,
    "Linear personal API key (lin_api_...) or OAuth access token that can read the "
    "workspace's issues.",
    secret=True,
)
TEAMS = plugin_setting(
    "linear",
    "teams",
    "list",
    [],
    "Team keys whose issues commits may name (ENG, OPS). Empty reads every team the token can see.",
)
BUG_LABELS = plugin_setting(
    "linear",
    "bug_labels",
    "list",
    ["bug", "defect", "regression", "incident"],
    "Labels that make a Linear issue a bug (incident for a label named incident), "
    "matched without case. Feature and Improvement make it a feature, anything else other.",
)

#: A commit naming this many issues or more, or a pull request closing as
#: many, is a rollup (release notes, a branch merge) that lists work done
#: elsewhere: it gives no links. Same rule as the built-in forge source.
ROLLUP = 5
#: Identifiers or pull request URLs per query: each costs a few complexity
#: points of the hour's budget.
BATCH = 50

_FEATURE_LABELS = frozenset({"feature", "improvement"})
#: Attachments the GitHub and GitLab integrations make; a link pasted by hand is not read.
_INTEGRATIONS = frozenset({"github", "gitlab"})

# Ceiling: an issue's first 20 labels are read, as the forge source does; more is rare.
_ISSUE_FIELDS = """
  identifier previousIdentifiers title url
  state { name }
  labels(first: 20) { nodes { name } }
"""
_TEAMS_QUERY = """
query($after: String) {
  teams(first: 100, after: $after, includeArchived: true) {
    nodes { key }
    pageInfo { hasNextPage endCursor }
  }
}
"""
# Linear archives closed issues after a while, so archived ones are read too.
_ISSUES_QUERY = f"""
query($ids: [ID!]) {{
  issues(first: {BATCH}, includeArchived: true, filter: {{ id: {{ in: $ids }} }}) {{
    nodes {{ {_ISSUE_FIELDS} }}
  }}
}}
"""
# ``metadata`` is read for its ``linkKind`` only (closes, contributes, links).
_ATTACHMENTS_QUERY = f"""
query($urls: [String!], $after: String) {{
  attachments(first: 100, after: $after, includeArchived: true, filter: {{ url: {{ in: $urls }} }}) {{
    nodes {{ url sourceType metadata issue {{ {_ISSUE_FIELDS} }} }}
    pageInfo {{ hasNextPage endCursor }}
  }}
}}
"""


def link_type(labels: Iterable[str], bug_labels: Iterable[str]) -> str:
    """The seam type for an issue with *labels*: a configured bug label first."""
    names = [str(label).strip().lower() for label in labels]
    wanted = {str(label).strip().lower() for label in bug_labels}
    hits = [name for name in names if name in wanted]
    if hits:
        return "incident" if "incident" in hits else "bug"
    if any(name in _FEATURE_LABELS for name in names):
        return "feature"
    return "other"


class LinearIssues:
    """Issue links read from Linear. *transport* stands in for the network in tests."""

    name = "linear"
    settings = (TOKEN, TEAMS, BUG_LABELS)

    def __init__(self, transport: httpx.BaseTransport | None = None) -> None:
        self._transport = transport

    def fetch(self, request: IssueRequest) -> Iterator[IssueLink]:
        token = str((request.credentials or {}).get(TOKEN.key) or "").strip()
        if not token:
            raise SourceRefused(
                f"{TOKEN.key} is not set. Create a Linear API key and save it with "
                f"`repowise config set-secret {TOKEN.key}`."
            )
        if not token.isascii():
            raise SourceRefused(f"{TOKEN.key} holds characters no Linear token has: set it again.")
        settings = request.settings or {}
        teams = {str(t).strip().upper() for t in settings.get(TEAMS.key) or () if str(t).strip()}
        labels = settings.get(BUG_LABELS.key)
        bug_labels = list(BUG_LABELS.default if labels is None else labels)
        api = _Linear(token, self._transport)
        try:
            yield from _links(api, request, teams, bug_labels)
        finally:
            api.close()


def _links(
    api: _Linear, request: IssueRequest, teams: set[str], bug_labels: list[str]
) -> Iterator[IssueLink]:
    commits = list(request.commits)
    # Listed only when something could name an issue, so a sync with nothing to read asks nothing.
    if not teams and (
        _reads_attachments(request.remote, commits) or any(map(_key_shaped, commits))
    ):
        teams = api.team_keys()
    named = {c.sha: _named_keys(c, teams) for c in commits}
    issues = api.issues(sorted({key for keys in named.values() for key in keys}))
    seen: set[tuple[str, str]] = set()
    for commit in commits:
        for key in named[commit.sha]:
            issue = issues.get(key)
            if issue is not None:
                link = _link(commit.sha, issue, f"message names {key}", bug_labels)
                seen.add((link.sha, link.key))
                yield link
    for sha, issue, basis in _attached(api, request.remote, commits, teams):
        link = _link(sha, issue, basis, bug_labels)
        if (link.sha, link.key) not in seen:
            seen.add((link.sha, link.key))
            yield link


def _message(commit: IssueCommit) -> str:
    return f"{commit.subject}\n{commit.body}"


def _key_shaped(commit: IssueCommit) -> bool:
    return bool(tracker_keys(_message(commit)))


def _ignored(commit: IssueCommit) -> bool:
    """A revert (it quotes the message it undoes, keys included) or a rollup message.

    The rollup counts every key-shaped word, so a team filter cannot shrink one
    below the cap. Neither path links such a commit.
    """
    return commit.subject.startswith('Revert "') or len(tracker_keys(_message(commit))) >= ROLLUP


def _reads_attachments(remote: Any, commits: Sequence[IssueCommit]) -> bool:
    """Whether the pull request path applies: a GitHub or GitLab remote and a change number."""
    on_forge = remote is not None and str(remote.forge) in _INTEGRATIONS
    return on_forge and any(c.change for c in commits)


def _named_keys(commit: IssueCommit, teams: set[str]) -> list[str]:
    """The identifiers *commit*'s message names, or none for a revert or a rollup."""
    return [] if _ignored(commit) else tracker_keys(_message(commit), teams)


def _attached(
    api: _Linear, remote: Any, commits: Sequence[IssueCommit], teams: set[str]
) -> Iterator[tuple[str, dict[str, Any], str]]:
    """``(sha, issue, basis)`` for issues a commit's pull request closes.

    Only GitHub and GitLab remotes, and only commits whose message carries the
    change number (a squash or merge commit). Ceiling: Linear compares URLs
    exactly, so a remote spelled in another case than the forge shows misses.
    """
    if not _reads_attachments(remote, commits):
        return
    from repowise.core.forges.registry import get_forge

    forge = get_forge(remote.forge)
    term = "MR" if str(remote.forge) == "gitlab" else "PR"
    kept = [c for c in commits if c.change and not _ignored(c)]
    by_url = {forge.change_url(remote, c.change): c.change for c in kept}
    closing = _closing(api.attachments(sorted(by_url)), by_url, teams)
    oldest = _oldest_change(kept, closing)
    for commit in kept:
        for key, issue in closing.get(commit.change, {}).items():
            if oldest[key] == commit.change:
                ref = f"{term} {forge.format_change_ref(commit.change)}"
                yield commit.sha, issue, f"{ref} closes {key}"


def _closing(
    attachments: Iterable[Mapping[str, Any]], by_url: Mapping[str, int], teams: set[str]
) -> dict[int | None, dict[str, Any]]:
    """Change number -> the issues it closes, by identifier; a rollup closes none.

    The rollup counts every issue an integration attached the change to, before
    the team and closing filters, so filtering cannot shrink one below the cap.
    """
    closing: dict[int | None, dict[str, Any]] = {}
    attached: dict[int, set[str]] = {}
    for attachment in attachments:
        change = by_url.get(attachment.get("url") or "")
        if change is None or attachment.get("sourceType") not in _INTEGRATIONS:
            continue
        attached.setdefault(change, set()).add(
            str((attachment.get("issue") or {}).get("identifier"))
        )
        key = _closed_key(attachment, teams)
        if key:
            closing.setdefault(change, {})[key] = attachment["issue"]
    return {n: found for n, found in closing.items() if len(attached[n]) < ROLLUP}


def _closed_key(attachment: Mapping[str, Any], teams: set[str]) -> str:
    """The identifier of the issue *attachment* says its request closes, or ``""``.

    Only a request the integration marks as closing the issue (``linkKind``
    ``closes``) counts, not one that is only "part of" or "related to" it
    (``contributes``, ``links``), not one without the mark, and not one the
    integration records as open or closed unmerged.
    """
    key = str((attachment.get("issue") or {}).get("identifier") or "")
    metadata = attachment.get("metadata")
    if not isinstance(metadata, Mapping) or not key or _team(key) not in teams:
        return ""
    closes = metadata.get("linkKind") == "closes"
    return key if closes and metadata.get("status") in (None, "merged") else ""


def _oldest_change(
    commits: Sequence[IssueCommit], closing: Mapping[int | None, Mapping[str, Any]]
) -> dict[str, int | None]:
    """Issue -> the oldest change closing it; a later release closing it again does not count."""
    oldest: dict[str, int | None] = {}
    for commit in commits:  # newest first, so the last one seen is the oldest
        for key in closing.get(commit.change, {}):
            oldest[key] = commit.change
    return oldest


def _team(identifier: str) -> str:
    return identifier.rpartition("-")[0].upper()


def _link(sha: str, issue: Mapping[str, Any], basis: str, bug_labels: list[str]) -> IssueLink:
    labels = [n.get("name", "") for n in ((issue.get("labels") or {}).get("nodes") or ()) if n]
    return IssueLink(
        key=str(issue["identifier"]),
        type=link_type(labels, bug_labels),
        sha=sha,
        status=str((issue.get("state") or {}).get("name") or ""),
        title=str(issue.get("title") or ""),
        url=str(issue.get("url") or ""),
        basis=basis,
    )


class _Linear:
    """GraphQL queries against Linear with the issue-source failure rules.

    No retries: a sync runs again on the next ``repowise update``, as the
    built-in forge source does. Messages are written here and never quote the
    request, so the token cannot leak into one. Redirects are not followed.
    """

    def __init__(self, token: str, transport: httpx.BaseTransport | None) -> None:
        if token.lower().startswith("bearer "):
            token = token[7:].strip()
        self._token = token
        # A personal API key goes bare; Linear refuses one sent as a Bearer token.
        auth = token if token.startswith("lin_api_") else f"Bearer {token}"
        self._http = httpx.Client(
            headers={"Authorization": auth}, timeout=30.0, transport=transport
        )

    def close(self) -> None:
        self._http.close()

    def team_keys(self) -> set[str]:
        keys: set[str] = set()
        after = None
        while True:
            page = self._query(_TEAMS_QUERY, {"after": after}, "teams")
            keys.update(
                str(n["key"]).upper() for n in page.get("nodes") or () if n and n.get("key")
            )
            after = _next(page)
            if after is None:
                return keys

    def issues(self, keys: list[str]) -> dict[str, dict[str, Any]]:
        """Identifier -> issue, for the identifiers Linear knows; a moved issue under its old one too."""
        out: dict[str, dict[str, Any]] = {}
        wanted = set(keys)
        for chunk in _chunks(keys, BATCH):
            for issue in self._query(_ISSUES_QUERY, {"ids": chunk}, "issues").get("nodes") or ():
                out.update(dict.fromkeys(_identifiers(issue) & wanted, issue))
        return out

    def attachments(self, urls: list[str]) -> Iterator[dict[str, Any]]:
        for chunk in _chunks(urls, BATCH):
            after = None
            while True:
                page = self._query(
                    _ATTACHMENTS_QUERY, {"urls": chunk, "after": after}, "attachments"
                )
                yield from (n for n in page.get("nodes") or () if n)
                after = _next(page)
                if after is None:
                    break

    def _query(self, query: str, variables: Mapping[str, Any], field: str) -> dict[str, Any]:
        """The answer's *field* object; anything else fails the fetch as unavailable."""
        try:
            response = self._http.post(API_URL, json={"query": query, "variables": variables})
        except httpx.HTTPError as exc:
            raise SourceUnavailable(
                f"Linear did not answer ({type(exc).__name__}); sync again later."
            ) from None
        try:
            answer = response.json()
        except ValueError:
            answer = None
        errors = (answer.get("errors") or []) if isinstance(answer, dict) else []
        if errors or not response.is_success or not isinstance(answer, dict):
            raise _failure(response, errors, self._token)
        page = (answer.get("data") or {}).get(field)
        if not isinstance(page, dict):
            raise SourceUnavailable(f"Linear's answer held no {field}; sync again later.")
        return page


#: Error codes and statuses that mean the token is the problem, and what to say.
_REFUSALS = {
    "AUTHENTICATION_ERROR": "Linear rejected {token} ({status}): it is missing, expired or revoked.",
    "FORBIDDEN": "Linear refused the request ({status}): the token cannot read issues.",
}
_REFUSALS["401"] = _REFUSALS["AUTHENTICATION_ERROR"]
_REFUSALS["403"] = _REFUSALS["FORBIDDEN"]


def _failure(response: httpx.Response, errors: list[Any], token: str) -> Exception:
    status = response.status_code
    message, code, user_error = _first_error(errors)
    # The host masks the credential as given; the key sent may be shorter (no "Bearer ").
    message = message.replace(token, "***")
    if status == 429 or code == "RATELIMITED":
        return _rate_limited(response.headers)
    refusal = _REFUSALS.get(code) or _REFUSALS.get(str(status))
    if refusal:
        return SourceRefused(refusal.format(token=TOKEN.key, status=status))
    if status < 500 and user_error:
        # A user error (a key sent the wrong way, a query Linear no longer takes):
        # Linear's own words say what to change.
        return SourceRefused(f"Linear refused the query ({status}): {message or code}")
    what = (
        f"answered with an error ({code or 'untyped'})"
        if errors and status < 500
        else f"answered {status}"
    )
    return SourceUnavailable(f"Linear {what}; sync again later.")


def _first_error(errors: list[Any]) -> tuple[str, str, bool]:
    """``(message, code, user error)`` of the first GraphQL error, cut to fit a message."""
    first = next((e for e in errors if isinstance(e, Mapping)), {})
    extensions = first.get("extensions") or {}
    return (
        str(first.get("message") or "")[:200],
        str(extensions.get("code") or ""),
        bool(extensions.get("userError")),
    )


def _rate_limited(headers: Mapping[str, str]) -> SourceUnavailable:
    at = _reset_at(headers)
    when = f"after {at:%Y-%m-%d %H:%M:%S} UTC" if at else "within the hour"
    return SourceUnavailable(f"Linear's rate limit is used up; sync again {when}.")


def _reset_at(headers: Mapping[str, str]) -> datetime | None:
    """When the used-up budget comes back: Linear sends epoch milliseconds."""
    for kind in ("requests", "complexity"):
        if headers.get(f"x-ratelimit-{kind}-remaining", "").strip() == "0":
            stamp = headers.get(f"x-ratelimit-{kind}-reset", "").strip()
            if stamp.isdigit():
                return datetime.fromtimestamp(int(stamp) / 1000, UTC)
    return None


def _identifiers(issue: Mapping[str, Any] | None) -> set[str]:
    """Every identifier *issue* has had: its own and those from before a move."""
    if not issue or not issue.get("identifier"):
        return set()
    return {issue["identifier"], *(issue.get("previousIdentifiers") or ())}


def _next(page: Mapping[str, Any]) -> str | None:
    info = page.get("pageInfo") or {}
    return info.get("endCursor") if info.get("hasNextPage") else None


def _chunks(items: list[Any], size: int) -> Iterator[list[Any]]:
    for start in range(0, len(items), size):
        yield items[start : start + size]


def register() -> None:
    register_settings(TOKEN, TEAMS, BUG_LABELS)
    issue_sources.register(LinearIssues.name, LinearIssues())


# The oldest plugin API this plugin works with; `repowise plugins` shows the current one.
MIN_PLUGIN_API_VERSION = 1
