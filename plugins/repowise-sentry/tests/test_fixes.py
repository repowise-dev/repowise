"""The ``sentry`` issue source against a fake Sentry: which commits count as fixes, and why.

The issue answers start from ``fixtures/issue_details.json``, recorded from a
live organization (an unresolved, unhandled native crash), and gain the
resolution Sentry's serializers write: a ``set_resolved_in_release`` or
``set_resolved_in_commit`` activity whose ``data.commit`` is the serialized
commit (``id`` is its sha), or ``statusDetails.inCommit``.
"""

from __future__ import annotations

import asyncio
import copy
import json
from typing import Any

import pytest
from conftest import FIXTURES, SECRET, FakeSentry
from repowise_sentry import BASE_URL, ORG, PROJECTS, TOKEN, SentryFixes
from repowise_sentry.fixes import MAX_ISSUES, short_ids

from repowise.core.issues import IssueCommit, IssueLink, IssueNote, IssueRequest, run_issue_fetch

FIX = "f1" + "0" * 38
OTHER = "0b" * 20
ELSEWHERE = "e" * 40
ISSUE_ID = "6081234567"
URL = f"https://sentry.io/organizations/acme/issues/{ISSUE_ID}/"


def _commit(sha: str = ELSEWHERE) -> dict[str, Any]:
    """A commit as Sentry serializes one in an activity or ``inCommit``."""
    return {
        "id": sha,
        "message": "Handle the missing key\n\nFixes MY-API-26",
        "dateCreated": "2026-12-08T07:10:00Z",
        "repository": {"id": "77", "name": "acme/shop", "provider": None},
        "author": {"name": "Alice", "email": "alice@example.com"},
        "releases": [],
    }


def _activity(kind: str, data: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": "1563270699",
        "type": kind,
        "source": "system",
        "user": None,
        "data": data,
        "dateCreated": "2026-12-08T07:12:00Z",
    }


def _issue(*activity: dict[str, Any], **fields: Any) -> dict[str, Any]:
    recorded = json.loads((FIXTURES / "issue_details.json").read_text(encoding="utf-8"))
    recorded["activity"] = [*recorded["activity"], *activity]
    return {**recorded, **fields}


def _resolved_in_release(sha: str = FIX, **fields: Any) -> dict[str, Any]:
    """What Sentry shows once a release shipped the commit saying ``Fixes MY-API-26``."""
    data = {"version": "2026.12.8", "commit": _commit(sha)}
    issue = _issue(
        _activity("referenced_in_commit", {"commit": _commit(sha)}),
        _activity("set_resolved_in_release", data),
        status="resolved",
        substatus=None,
        statusDetails={"inRelease": "2026.12.8", "actor": None},
    )
    return {**issue, **fields}


def _known(sentry: FakeSentry, issue: Any, short: str = "MY-API-26") -> None:
    found = json.loads((FIXTURES / "shortid.json").read_text(encoding="utf-8"))
    sentry.short_ids[short] = {**found, "shortId": short}
    sentry.details[ISSUE_ID] = {**issue, "shortId": short}


def _request(*commits: IssueCommit, token: str = SECRET, **settings: Any) -> IssueRequest:
    values = {ORG.key: "acme", PROJECTS.key: ["my-api"], **settings}
    return IssueRequest(
        "r",
        commits=commits or (IssueCommit(FIX, "Handle the missing key", "Fixes MY-API-26"),),
        settings=values,
        credentials={TOKEN.key: token},
    )


def _fetch(sentry: FakeSentry, request: IssueRequest | None = None) -> list[Any]:
    return list(SentryFixes(transport=sentry.transport()).fetch(request or _request()))


def _links(found: list[Any]) -> list[IssueLink]:
    return [x for x in found if isinstance(x, IssueLink)]


def _notes(found: list[Any]) -> list[str]:
    return [x.text for x in found if isinstance(x, IssueNote)]


def test_a_commit_sentry_resolved_through_its_fix_words_counts(sentry: FakeSentry) -> None:
    _known(sentry, _resolved_in_release())
    found = _fetch(sentry)
    assert _links(found) == [
        IssueLink(
            key="sentry:MY-API-26",
            type="bug",
            sha=FIX,
            status="resolved",
            title="SIGSEGV / SEGV_MAPERR / 0x0",
            url=URL,
            basis="Sentry resolved MY-API-26 in this commit",
        )
    ]
    assert _notes(found) == ["1 commit counts as a fix: Sentry resolved MY-API-26."]


def test_resolved_in_a_commit_counts_from_its_activity_or_its_status(sentry: FakeSentry) -> None:
    _known(sentry, _issue(_activity("set_resolved_in_commit", {"commit": _commit(FIX)})))
    assert [link.sha for link in _links(_fetch(sentry))] == [FIX]
    in_commit = {"inCommit": _commit(FIX.upper()), "actor": None}
    _known(sentry, _issue(status="resolved", statusDetails=in_commit))
    assert [link.sha for link in _links(_fetch(sentry))] == [FIX]


@pytest.mark.parametrize(
    "issue",
    [
        # Named by the commit, but Sentry never resolved it.
        _issue(_activity("referenced_in_commit", {"commit": _commit(FIX)})),
        # Resolved by hand, with no commit.
        _issue(_activity("set_resolved", {}), status="resolved", statusDetails={}),
        # Resolved in the next release: no commit.
        _issue(
            _activity("set_resolved_in_next_release", {"version": ""}),
            status="resolved",
            statusDetails={"inNextRelease": True, "actor": None},
        ),
        # Resolved in a release picked by hand: the release's commits are not the fix.
        _issue(
            _activity("set_resolved_in_release", {"version": "2026.12.8"}),
            status="resolved",
            statusDetails={"inRelease": "2026.12.8", "actor": None},
        ),
        # Resolved in a pull request: no commit sha Sentry names.
        _issue(_activity("set_resolved_in_pull_request", {"pullRequest": {"id": "12"}})),
        # An inCommit on an issue that is not resolved any more is not read.
        _issue(status="unresolved", statusDetails={"inCommit": _commit(FIX)}),
    ],
)
def test_no_commit_sentry_resolved_in_means_no_link(sentry: FakeSentry, issue: dict) -> None:
    _known(sentry, issue)
    assert _fetch(sentry) == []


@pytest.mark.parametrize(
    ("fields", "counts"),
    [
        ({"isUnhandled": False, "level": "info"}, False),
        ({"isUnhandled": False, "level": "warning"}, False),
        ({"isUnhandled": False, "level": "error"}, True),
        ({"isUnhandled": True, "level": "warning"}, True),
        ({"issueCategory": "performance"}, False),
        ({"issueCategory": "feedback", "isUnhandled": False, "level": "info"}, False),
    ],
)
def test_only_errors_count(sentry: FakeSentry, fields: dict, counts: bool) -> None:
    _known(sentry, _resolved_in_release(**fields))
    assert bool(_links(_fetch(sentry))) is counts


def test_a_commit_not_asked_about_is_skipped_and_counted(sentry: FakeSentry) -> None:
    issue = _resolved_in_release(ELSEWHERE)
    issue["activity"].append(_activity("set_resolved_in_commit", {"commit": _commit(OTHER)}))
    _known(sentry, issue)
    found = _fetch(sentry)
    assert _links(found) == []
    assert _notes(found) == [
        "Sentry also resolved issues in 2 commits that are not in this repository's recent "
        "history, which do not count."
    ]


def test_one_link_per_commit_and_issue(sentry: FakeSentry) -> None:
    # Resolved, regressed, resolved again: both commits fixed it once each.
    issue = _resolved_in_release(FIX, substatus="regressed", status="unresolved")
    issue["activity"] += [
        _activity("set_regression", {}),
        _activity("set_resolved_in_release", {"version": "2026.12.9", "commit": _commit(OTHER)}),
        _activity("set_resolved_in_release", {"version": "2026.12.9", "commit": _commit(OTHER)}),
    ]
    _known(sentry, issue)
    commits = (
        IssueCommit(OTHER, "Fix it again", "Fixes MY-API-26, fixes my-api-26"),
        IssueCommit(FIX, "Handle the missing key", "Fixes MY-API-26"),
    )
    found = _fetch(sentry, _request(*commits))
    assert [(link.sha, link.key, link.status) for link in _links(found)] == [
        (FIX, "sentry:MY-API-26", "regressed"),
        (OTHER, "sentry:MY-API-26", "regressed"),
    ]
    # Each issue is asked about once, however many commits name it.
    assert sum("/shortids/" in str(r.url) for r in sentry.requests) == 1
    assert _notes(found) == ["2 commits count as fixes: Sentry resolved MY-API-26."]


def test_one_issue_counts_once_per_file_in_the_fix_walk() -> None:
    from repowise.core.ingestion.git_indexer.prior_defects import FixCommit, issue_repeats

    def fix(sha: str, ts: int) -> FixCommit:
        return FixCommit(
            sha=sha,
            ts=ts,
            paths=["app/db.py"],
            rule_fix=False,
            issues=frozenset({"sentry:MY-API-26"}),
        )

    assert issue_repeats([fix(OTHER, 2), fix(FIX, 1)], history=False) == {(OTHER, "app/db.py")}


def test_only_fix_words_before_a_configured_projects_short_id_are_read() -> None:
    # Sentry's own reading: fix words, then a run of short ids.
    message = "Fixes MY-API-26 and my-api-1a, closes WEB-12. Resolved: MY-API-2O"
    # O is not in Sentry's alphabet; WEB is not configured.
    assert short_ids(message, ["my-api"]) == ["MY-API-26", "MY-API-1A"]
    assert short_ids("See MY-API-99", ["my-api"]) == []
    assert short_ids("Fixes API-42", ["my-api"]) == []


def test_a_jira_key_of_the_same_shape_stays_its_own_issue(sentry: FakeSentry) -> None:
    """``API-42`` is a Jira key and a Sentry short id: the Sentry link is keyed apart."""
    _known(sentry, _resolved_in_release(), short="API-42")
    sentry.short_ids["API-42"] = {**sentry.short_ids["API-42"], "projectSlug": "api"}
    commits = (IssueCommit(FIX, "Checkout total (API-42)", "Fixes API-42"),)
    (link,) = _links(_fetch(sentry, _request(*commits, **{PROJECTS.key: ["api"]})))
    assert link.key == "sentry:API-42"
    # A short id of a project not configured is never asked about.
    sentry.requests.clear()
    assert _fetch(sentry, _request(*commits)) == []
    assert sentry.requests == []


def test_an_issue_in_another_project_is_not_linked(sentry: FakeSentry) -> None:
    _known(sentry, _resolved_in_release())
    sentry.short_ids["MY-API-26"]["projectSlug"] = "web"
    assert _fetch(sentry) == []


def test_reverts_and_rollups_never_count(sentry: FakeSentry) -> None:
    _known(sentry, _resolved_in_release())
    revert = IssueCommit(FIX, 'Revert "Handle the missing key"', "Fixes MY-API-26")
    assert _fetch(sentry, _request(revert)) == []
    rollup = IssueCommit(
        FIX, "Release notes", "Fixes MY-API-26, MY-API-27, MY-API-28, MY-API-29, MY-API-2A"
    )
    assert _fetch(sentry, _request(rollup)) == []


def test_no_fix_words_means_no_request(sentry: FakeSentry) -> None:
    assert _fetch(sentry, _request(IssueCommit(FIX, "Tidy the cart"))) == []
    assert sentry.requests == []


def test_the_link_goes_to_the_configured_https_instance_only(
    sentry: FakeSentry, monkeypatch
) -> None:
    _known(sentry, _resolved_in_release())
    request = _request(**{BASE_URL.key: "https://sentry.acme.test/tools/"})
    (link,) = _links(_fetch(sentry, request))
    assert link.url == f"https://sentry.acme.test/tools/organizations/acme/issues/{ISSUE_ID}/"
    (link,) = _links(_fetch(sentry, _request(**{BASE_URL.key: "http://localhost:9000"})))
    assert link.url == ""
    # Sentry's own permalink is never used, whatever it says.
    sentry.details[ISSUE_ID]["permalink"] = "https://evil.test/x"
    (link,) = _links(_fetch(sentry))
    assert link.url == URL


def test_the_title_never_holds_the_errors_message(sentry: FakeSentry) -> None:
    metadata = {"type": "KeyError", "value": "'alice@example.com'"}
    _known(sentry, _resolved_in_release(metadata=metadata, culprit="app.db in load"))
    (link,) = _links(_fetch(sentry))
    assert link.title == "KeyError in app.db in load"


def test_more_issues_than_the_cap_says_so(sentry: FakeSentry, monkeypatch) -> None:
    monkeypatch.setattr("repowise_sentry.fixes.MAX_ISSUES", 1)
    _known(sentry, _resolved_in_release())
    commits = (IssueCommit(FIX, "Two fixes", "Fixes MY-API-26, fixes MY-API-27"),)
    found = _fetch(sentry, _request(*commits))
    assert _notes(found)[-1].endswith(
        "1 older issue was not read: a sync reads the newest 1 the messages name."
    )
    assert MAX_ISSUES == 200


def _sync(sentry: FakeSentry, request: IssueRequest) -> tuple[Any, list]:
    handed: list = []

    async def store(links, complete):
        handed.append((links, complete))
        return {"stored": len(links)}

    source = SentryFixes(transport=sentry.transport())
    return asyncio.run(run_issue_fetch(source, request, store)), handed


@pytest.mark.parametrize(
    ("status", "headers", "state", "text", "reauth"),
    [
        (401, {}, "refused", "Sentry rejected REPOWISE_PLUGIN_SENTRY_TOKEN (401)", True),
        (403, {}, "refused", "needs the org:read, project:read and event:read scopes", False),
        (429, {"Retry-After": "120"}, "unavailable", "rate limit for this token is used up", False),
        (503, {}, "unavailable", "Sentry answered 503", False),
    ],
)
def test_a_failure_says_so_and_never_shows_the_token(
    sentry: FakeSentry, status: int, headers: dict, state: str, text: str, reauth: bool
) -> None:
    _known(sentry, _resolved_in_release())
    sentry.fail["/issues/6081234567/"] = (status, headers)
    outcome, handed = _sync(sentry, _request())
    assert outcome.status == state and text in outcome.error
    assert SECRET not in outcome.error
    # Nothing was read before the failure, so nothing is stored and nothing dropped.
    assert handed == []


def test_a_rate_limit_keeps_the_links_read_before_it(sentry: FakeSentry) -> None:
    _known(sentry, _resolved_in_release())
    later = copy.deepcopy(sentry.short_ids["MY-API-26"])
    sentry.short_ids["MY-API-27"] = {**later, "groupId": "6081234568", "shortId": "MY-API-27"}
    sentry.fail["/issues/6081234568/"] = (429, {"Retry-After": "60"})
    commits = (IssueCommit(FIX, "Two fixes", "Fixes MY-API-26, fixes MY-API-27"),)
    outcome, handed = _sync(sentry, _request(*commits))
    assert outcome.status == "unavailable"
    # Stored as a partial fetch: added, nothing removed.
    assert [([link.key for link in links], complete) for links, complete in handed] == [
        (["sentry:MY-API-26"], False)
    ]


def test_an_organization_token_is_refused_before_any_request(sentry: FakeSentry) -> None:
    outcome, _ = _sync(sentry, _request(token="sntrys_abc"))
    assert outcome.status == "refused" and "org:ci" in outcome.error
    assert sentry.requests == []


def test_a_complete_sync_hands_the_note_to_the_host(sentry: FakeSentry) -> None:
    _known(sentry, _resolved_in_release())
    outcome, handed = _sync(sentry, _request())
    assert outcome.status == "ok"
    assert outcome.notes == ["1 commit counts as a fix: Sentry resolved MY-API-26."]
    assert [(len(links), complete) for links, complete in handed] == [(1, False)]


@pytest.mark.parametrize(
    "odd",
    [
        {"activity": "not a list"},
        {
            "activity": [
                ["set_resolved_in_release"],
                {"type": "set_resolved_in_release", "data": []},
            ]
        },
        {"activity": [{"type": "set_resolved_in_commit", "data": {"commit": "f1" + "0" * 38}}]},
        {"statusDetails": ["inCommit"], "metadata": "KeyError"},
        {"activity": [{"type": "set_resolved_in_commit", "data": {"commit": {"id": "f10"}}}]},
    ],
)
def test_an_odd_answer_links_nothing_and_never_fails(sentry: FakeSentry, odd: dict) -> None:
    _known(sentry, {**_issue(status="resolved"), **odd})
    outcome, handed = _sync(sentry, _request())
    assert outcome.status == "ok", outcome.error
    assert [links for links, _ in handed] == [[]]


def test_a_rollup_counts_every_projects_short_ids(sentry: FakeSentry) -> None:
    _known(sentry, _resolved_in_release())
    notes = IssueCommit(FIX, "Release notes", "Fixes MY-API-26, WEB-1, WEB-2, WEB-3, OPS-4")
    assert _fetch(sentry, _request(notes)) == []
    assert sentry.requests == []


def test_a_revert_sentry_names_is_neither_linked_nor_counted(sentry: FakeSentry) -> None:
    _known(sentry, _resolved_in_release(OTHER))
    commits = (
        IssueCommit(OTHER, 'Revert "Handle the missing key"', "Fixes MY-API-26"),
        IssueCommit(FIX, "Handle the missing key", "Fixes MY-API-26"),
    )
    assert _fetch(sentry, _request(*commits)) == []


def test_an_instance_url_with_a_user_or_password_is_refused(sentry: FakeSentry) -> None:
    # The HTTP client would send them as Basic credentials in place of the token.
    request = _request(**{BASE_URL.key: "https://ops:hunter2@sentry.acme.test"})
    outcome, _ = _sync(sentry, request)
    assert outcome.status == "refused" and "user or password" in outcome.error
    assert "hunter2" not in outcome.error and sentry.requests == []


def test_every_sync_only_adds(sentry: FakeSentry) -> None:
    """Sentry forgets old issues; a fix it recorded stays one."""
    assert SentryFixes.keeps_links is True
    _known(sentry, _resolved_in_release())
    _, handed = _sync(sentry, _request())
    assert [complete for _, complete in handed] == [False]
