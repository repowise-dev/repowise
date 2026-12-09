"""The built-in ``forge`` issue source: GitHub and GitLab issues for the repository's own forge.

Registered by default and run only once ``REPOWISE_PLUGIN_FORGE_TOKEN`` is
set. For each commit in the defect window it finds the pull or merge request
the commit came from and the issues that request closes, plus issues the
commit message itself closes (``Fixes #12``). A bare ``#12`` is never read:
it names a pull request as often as an issue.

``bug`` or ``incident`` comes only from the issue's own type (GitHub issue
types, GitLab's incident type) or, when the type is missing or one this
source does not know (an ``Epic``), from a label in
``plugins.forge.bug_labels``. Anything else
is ``feature``, ``task`` or ``other``, which change no count.

Every forge fact (API URLs, queries, field names, closing keywords) lives in
``github.py`` and ``gitlab.py`` beside this file. Azure Boards (``AB#12``)
and Bitbucket are not read: the source refuses those remotes by name.
"""

from __future__ import annotations

import os
import shlex
from collections.abc import Iterable, Iterator
from importlib import import_module
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from repowise.core.forges.registry import HOSTS_ENV_VAR
from repowise.core.settings.areas.plugins import FORGE_API_URL, FORGE_BUG_LABELS, FORGE_TOKEN

from ..sources import IssueCommit, IssueLink, IssueRequest, SourceRefused

__all__ = ["ROLLUP", "ForgeIssues", "closing_mentions", "first_closers", "link_type"]

#: A pull or merge request closing this many issues or more is a rollup (a
#: release, a branch merge) that lists fixes made elsewhere: its links are
#: dropped. A release PR's changelog names every issue since the last one.
ROLLUP = 5

#: The forges this source reads, by kind, and the module beside this one for each.
_MODULES = {"github": "github", "gitlab": "gitlab"}

#: Issue types a forge names natively, folded to the seam's types.
_NATIVE_TYPES = {"bug": "bug", "incident": "incident", "feature": "feature", "task": "task"}


def link_type(native: str | None, labels: Iterable[str], bug_labels: Iterable[str]) -> str:
    """The seam type for an issue: its own type first, then a configured bug label.

    A native type outside the known four (GitHub's ``Epic``, GitLab's plain
    ``issue``) says nothing, so the labels decide. A label named
    ``incident`` gives ``incident``; any other configured label gives ``bug``.
    """
    kind = _NATIVE_TYPES.get((native or "").strip().lower())
    if kind is not None:
        return kind
    wanted = {str(label).strip().lower() for label in bug_labels}
    for label in labels:
        name = str(label).strip().lower()
        if name in wanted:
            return "incident" if name == "incident" else "bug"
    return "other"


def closing_mentions(commit: IssueCommit, pattern: Any) -> list[int]:
    """Issue numbers *commit*'s message closes with *pattern*, first mention first.

    A revert's message quotes the commit it undoes, closing words included,
    so a revert closes nothing. The commit's own change number is left out.
    """
    if commit.subject.startswith('Revert "'):
        return []
    text = f"{commit.subject}\n{commit.body}"
    found = dict.fromkeys(int(m.group(1)) for m in pattern.finditer(text))
    found.pop(commit.change, None)
    # A message closing a whole list is a rollup too (a merge of a branch).
    return list(found) if len(found) < ROLLUP else []


def first_closers(candidates: Iterable[tuple[str, IssueLink]]) -> list[IssueLink]:
    """One change per issue: the oldest that closes it, with each of its commits.

    *candidates* are ``(via, link)`` pairs in the request's commit order,
    newest first, where *via* names the change (``PR #12``, or the commit for
    a message that closes the issue itself). An issue closed again later, by
    a release or a merge of one branch into another, keeps only its first
    fix. Each (commit, issue) comes out once.
    """
    pairs = list(candidates)
    oldest = {link.key: via for via, link in pairs}  # the last seen is the oldest
    out: list[IssueLink] = []
    seen: set[tuple[str, str]] = set()
    for via, link in pairs:
        if oldest[link.key] == via and (link.sha, link.key) not in seen:
            seen.add((link.sha, link.key))
            out.append(link)
    return out


def _unread_remote(remote: Any) -> tuple[str, str] | None:
    """``(why, next command)`` when the token may not be sent for *remote*, else None.

    That is a remote off GitHub and GitLab, or a self-managed host not
    declared outside the checkout.
    """
    from repowise.core.forges.base import ForgeKind
    from repowise.core.forges.registry import get_forge

    if remote is None:
        return (
            "this repository has no origin or upstream remote, so there is no "
            "GitHub or GitLab project to read issues from.",
            "git remote add origin <url>",
        )
    if remote.forge in _MODULES:
        return _undeclared(remote)
    why = (
        f"the forge issue source reads GitHub and GitLab, and this repository's "
        f"remote is on {get_forge(remote.forge).label}. For a self-managed GitHub or "
        f"GitLab, declare its host in {HOSTS_ENV_VAR}."
    )
    if remote.forge is ForgeKind.GENERIC:
        return why, f"export REPOWISE_FORGE_HOSTS={remote.host}=<forge>"
    # A tracker on another forge (Azure Boards, Bitbucket) needs a plugin of its own.
    return why, "repowise plugins new issue-source"


def _undeclared(remote: Any) -> tuple[str, str] | None:
    """``(why, next command)`` when *remote* is self-managed and not declared outside the checkout.

    The token goes to github.com and gitlab.com, or to a self-managed host the
    user names in ``REPOWISE_FORGE_HOSTS``. A ``forges.hosts`` entry in the
    repository's own config is anyone's to commit: it still reads clone URLs
    and links, but it never decides where the token goes.
    """
    from repowise.core.forges.registry import forge_hosts

    if not remote.is_self_hosted or forge_hosts(None).get(remote.host) == remote.forge:
        return None
    pair = f"{remote.host}={remote.forge.value}"
    return (
        f"the forge token goes only to github.com, gitlab.com or a self-managed host "
        f"declared outside the repository. Declare {remote.host} with {HOSTS_ENV_VAR}={pair}, "
        "since a forges.hosts entry in the repository's own config never receives the token.",
        f"export {HOSTS_ENV_VAR}={pair}",
    )


def _checked(api_url: str, remote: Any) -> str:
    """*api_url* when it is set outside the checkout and https on the remote's host (or ``api.``).

    The token goes wherever this points. A repository's own config and
    ``.env`` are anyone's to commit, so only the process environment's
    ``REPOWISE_PLUGIN_FORGE_API_URL`` may move it (a destination setting, never
    read from either), and only on the remote's host. Ceiling: a host that
    passes its own settings sets the variable too.
    """
    variable = FORGE_API_URL.key
    if os.environ.get(variable, "").strip() != api_url:
        raise SourceRefused(
            f"an API URL from anywhere but this process's {variable} never receives the "
            f"forge token. Set it outside the repository with "
            f"export {variable}={shlex.quote(api_url)}."
        )
    parts = urlsplit(api_url)
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or host not in (remote.host, f"api.{remote.host}"):
        raise SourceRefused(
            f"{variable} must be an https URL on {remote.host}, the remote's host, "
            f"since the token is sent there; it names {parts.scheme}://{host}."
        )
    return api_url


class ForgeIssues:
    """Issue links read from the repository's own GitHub or GitLab.

    *transport* stands in for the network in tests.
    """

    name = "forge"
    settings = (FORGE_TOKEN, FORGE_API_URL, FORGE_BUG_LABELS)

    def __init__(self, transport: Any = None) -> None:
        self._transport = transport

    def not_applicable(self, repo_path: Path) -> tuple[str, str] | None:
        """``(why, next command)`` when *repo_path*'s remote is not on GitHub or GitLab.

        Such a repository has no project to read issues from, so the source
        is not set up there however the token is set, and update skips it.
        """
        from repowise.core.forges.detect import read_remote_ref

        return _unread_remote(read_remote_ref(repo_path))

    def fetch(self, request: IssueRequest) -> Iterator[IssueLink]:
        remote = request.remote
        off_forge = _unread_remote(remote)
        if off_forge is not None:
            raise SourceRefused(off_forge[0])
        settings = request.settings or {}
        token = (request.credentials or {}).get(FORGE_TOKEN.key, "")
        api_url = str(settings.get(FORGE_API_URL.key) or "").strip()
        labels = settings.get(FORGE_BUG_LABELS.key, FORGE_BUG_LABELS.default)
        forge_api = import_module(f"{__name__}.{_MODULES[remote.forge]}")
        yield from forge_api.fetch_links(
            request.commits,
            remote,
            token=token,
            api_url=_checked(api_url, remote) if api_url else forge_api.api_url(remote),
            bug_labels=labels,
            transport=self._transport,
            deadline=request.deadline,
        )
