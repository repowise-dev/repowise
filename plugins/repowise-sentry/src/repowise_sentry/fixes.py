"""Commits Sentry records as resolving an error: what the ``issue-source`` named ``sentry`` links.

A commit counts as a fix only when Sentry itself says it resolved the issue:

* the issue's activity has ``set_resolved_in_commit`` naming the commit (an
  issue resolved in that commit), or ``set_resolved_in_release`` naming it
  (Sentry resolved the issue when a release shipped the commit whose message
  says ``Fixes API-4F2``);
* or the issue is resolved now and its ``statusDetails.inCommit`` is the commit.

A commit message naming an issue is not enough, nor an issue resolved with no
commit, in the next release, or in a release without one: a release's commit
list is everything it shipped, not what fixed the issue. Sentry finds the
issues to ask about the way it reads them itself, from fix words before short
ids in the commit messages, for the configured projects only. Only errors
count: unhandled, or at level error or fatal. A commit Sentry names that is
not one the request asked about (another repository, a branch commit that
never landed) is skipped and counted, never linked.

Sentry forgets an issue after its retention and lists only an issue's latest
activity, while a commit it resolved an issue in stays a fix, so the source
keeps its links (``keeps_links``): a sync adds, and never removes one.

Ceiling: an issue resolved in a commit whose message does not name it (the
API's resolve-in-commit with no fix words anywhere) is not found. Finding it
would mean listing every resolved issue on each sync.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from typing import Any

from repowise.core.git_sha import is_full_sha
from repowise.core.issues import IssueCommit, IssueLink, IssueNote
from repowise.core.issues.sources import MAX_KEY

from .api import SentryApi

#: A commit naming this many issues or more is a rollup (release notes, a
#: branch merge) listing work done elsewhere: it links nothing, as the built-in
#: forge source and repowise-linear rule.
ROLLUP = 5
#: The most issues one sync asks Sentry about, newest commits first: two
#: requests each.
MAX_ISSUES = 200
#: Levels that make an issue a defect when it was handled.
DEFECT_LEVELS = frozenset({"error", "fatal"})
#: The activity that names the commit Sentry resolved an issue in.
RESOLVED_ACTIVITY = frozenset({"set_resolved_in_commit", "set_resolved_in_release"})
#: Key prefix: a Sentry short id reads like a Jira key (``API-42``), so both
#: can sit on one commit without one replacing the other.
KEY_PREFIX = "sentry:"

# Sentry's own reading of a commit message (sentry.utils.groupreference): fix
# words, then a run of short ids.
_FIX_WORDS = re.compile(
    r"\b(?:Fix|Fixes|Fixed|Close|Closes|Closed|Resolve|Resolves|Resolved):?\s+"
    r"([A-Za-z0-9_\-\s\,]+)\b",
    re.IGNORECASE,
)
_SHORT_ID = re.compile(r"\b([A-Z0-9_-]+-[A-Z0-9]+)\b", re.IGNORECASE)
#: The alphabet of a short id's number (sentry.utils.numbers.base32_encode).
_BASE32 = frozenset("0123456789ABCDEFGHJKMNPQRSTVWXYZ")


def short_ids(message: str, projects: Iterable[str] | None) -> list[str]:
    """Short ids of *projects*' issues that *message* says it fixes, first mention first.

    ``Fixes API-4F2`` gives ``API-4F2`` when ``api`` is a configured project.
    The prefix is the project slug, so ``MY-API-1A`` is issue ``1A`` of ``my-api``.
    *projects* None keeps every project's.
    """
    wanted = None if projects is None else {p.lower() for p in projects}
    found: dict[str, None] = {}
    for words in _FIX_WORDS.finditer(message or ""):
        for short in _SHORT_ID.findall(words.group(1)):
            prefix, _, number = short.rpartition("-")
            number = number.upper()
            if (wanted is None or prefix.lower() in wanted) and set(number) <= _BASE32:
                found.setdefault(f"{prefix.upper()}-{number}", None)
    return list(found)


def is_defect(issue: Mapping[str, Any]) -> bool:
    """An error Sentry captured: unhandled, or handled at level error or fatal.

    Performance, cron and feedback issues are not errors, and a handled
    warning is a log line, so neither counts.
    """
    if issue.get("issueCategory") not in (None, "error"):
        return False
    return issue.get("isUnhandled") is True or str(issue.get("level") or "") in DEFECT_LEVELS


def resolving_commits(issue: Mapping[str, Any]) -> list[str]:
    """The commits Sentry records as resolving *issue*, as full lowercase shas, each once."""
    found: list[Any] = []
    if issue.get("status") == "resolved":
        found.append(_commit_id(_mapping(issue.get("statusDetails")).get("inCommit")))
    activities = issue.get("activity")
    for activity in activities if isinstance(activities, list) else ():
        if isinstance(activity, Mapping) and activity.get("type") in RESOLVED_ACTIVITY:
            found.append(_commit_id(_mapping(activity.get("data")).get("commit")))
    shas = (str(sha).lower() for sha in found if isinstance(sha, str))
    return list(dict.fromkeys(sha for sha in shas if is_full_sha(sha)))


def _commit_id(commit: Any) -> Any:
    return _mapping(commit).get("id")


def _mapping(value: Any) -> Mapping[str, Any]:
    """*value* when Sentry sent an object, else an empty one."""
    return value if isinstance(value, Mapping) else {}


def resolved_links(
    api: SentryApi,
    org: str,
    projects: Sequence[str],
    commits: Sequence[IssueCommit],
    issue_url: str,
) -> Iterator[IssueLink | IssueNote]:
    """One link per (asked commit, issue) Sentry resolved in it, then a note on what was found.

    *issue_url* is the issue pages' address up to the issue id
    (``https://sentry.io/organizations/acme/issues/``), or empty for no link.
    """
    asked = {c.sha for c in commits}
    ignored = {c.sha for c in commits if _ignored(c, projects)}
    named = list(
        dict.fromkeys(s for c in commits if c.sha not in ignored for s in _named(c, projects))
    )
    fixed: dict[str, list[str]] = {}
    outside: set[str] = set()
    for short in named[:MAX_ISSUES]:
        for link in _issue_links(api, org, short, projects, issue_url):
            if link.sha not in asked:
                outside.add(link.sha)
            elif link.sha not in ignored and link.key not in fixed.get(link.sha, ()):
                fixed.setdefault(link.sha, []).append(link.key)
                yield link
    if text := _note(fixed, len(outside), max(0, len(named) - MAX_ISSUES)):
        yield IssueNote(text)


def _issue_links(
    api: SentryApi, org: str, short: str, projects: Sequence[str], issue_url: str
) -> list[IssueLink]:
    """A link for each commit Sentry records as resolving *short*, asked about or not."""
    found = _issue(api, org, short, projects)
    if found is None:
        return []
    issue_id, issue = found
    shown = str(issue.get("shortId") or short)
    links = (_link(sha, shown, issue_id, issue, issue_url) for sha in resolving_commits(issue))
    return [link for link in links if link is not None]


def _named(commit: IssueCommit, projects: Sequence[str]) -> list[str]:
    return short_ids(f"{commit.subject}\n{commit.body}", projects)


def _ignored(commit: IssueCommit, projects: Sequence[str]) -> bool:
    """A revert (it quotes the fix it undoes) or a rollup: Sentry may still name it, it never counts.

    The rollup counts every project's short ids, so the project filter cannot
    shrink a release-notes commit below the cap.
    """
    message = f"{commit.subject}\n{commit.body}"
    return commit.subject.startswith('Revert "') or len(short_ids(message, None)) >= ROLLUP


def _issue(
    api: SentryApi, org: str, short: str, projects: Sequence[str]
) -> tuple[str, Mapping[str, Any]] | None:
    """``(issue id, issue)`` for *short* in one of *projects*, when it is a defect Sentry still has."""
    found = api.short_id(org, short)
    if found is None:
        return None
    issue_id = str(found.get("groupId") or "")
    project = str(found.get("projectSlug") or "").lower()
    if not issue_id.isdigit() or project not in {p.lower() for p in projects}:
        return None
    issue = api.issue(org, issue_id)
    if issue is None or not is_defect(issue):
        return None
    return issue_id, issue


def _link(
    sha: str, short: str, issue_id: str, issue: Mapping[str, Any], issue_url: str
) -> IssueLink | None:
    key = f"{KEY_PREFIX}{short}"
    if len(key) > MAX_KEY:
        return None
    return IssueLink(
        key=key,
        type="bug",
        sha=sha,
        status=_status(issue),
        title=_title(issue),
        url=f"{issue_url}{issue_id}/" if issue_url else "",
        basis=f"Sentry resolved {short} in this commit",
    )


def _status(issue: Mapping[str, Any]) -> str:
    """Sentry's status now: ``resolved``, or ``regressed`` once the error came back."""
    if issue.get("substatus") == "regressed":
        return "regressed"
    return str(issue.get("status") or "")


def _title(issue: Mapping[str, Any]) -> str:
    """The exception type and where Sentry says it was raised, never its message.

    A Sentry title quotes the error's message, which can hold user data;
    repowise never stores one (the error readers drop it too).
    """
    kind = str(_mapping(issue.get("metadata")).get("type") or "").strip()
    culprit = str(issue.get("culprit") or "").strip()
    return f"{kind} in {culprit}" if kind and culprit else kind or culprit


def _note(fixed: Mapping[str, list[str]], outside: int, unread: int) -> str:
    """What the sync found, in plain words; empty when it found nothing to say."""
    parts = []
    if fixed:
        keys = (k for found in fixed.values() for k in found)
        shorts = list(dict.fromkeys(k.removeprefix(KEY_PREFIX) for k in keys))
        listed = ", ".join(shorts[:3]) + (f" and {len(shorts) - 3} more" if len(shorts) > 3 else "")
        counted = (
            "1 commit counts as a fix"
            if len(fixed) == 1
            else f"{len(fixed)} commits count as fixes"
        )
        parts.append(f"{counted}: Sentry resolved {listed}.")
    if outside:
        those = "1 commit that is" if outside == 1 else f"{outside} commits that are"
        parts.append(
            f"Sentry also resolved issues in {those} not in this repository's recent history, "
            "which do not count."
        )
    if unread:
        those = "1 older issue was" if unread == 1 else f"{unread} older issues were"
        parts.append(f"{those} not read: a sync reads the newest {MAX_ISSUES} the messages name.")
    return " ".join(parts)


def _plural(n: int, noun: str) -> str:
    return f"{n} {noun}{'' if n == 1 else 's'}"


__all__ = [
    "DEFECT_LEVELS",
    "KEY_PREFIX",
    "MAX_ISSUES",
    "ROLLUP",
    "is_defect",
    "resolved_links",
    "resolving_commits",
    "short_ids",
]
