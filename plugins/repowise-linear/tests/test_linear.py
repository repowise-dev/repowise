"""The ``linear`` issue source, against recorded and hand-built Linear answers.

``fixtures/linear_live.json`` was recorded from a Linear workspace with
GitHub connected: pull requests that close an issue, one that is only "part
of" one, one only "related to" one, a moved issue, a missing key, a revert, a
release-notes commit and a link pasted by hand. Names are scrubbed. No test
here touches the network: an unrecorded request fails the test.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest
from repowise_linear import BATCH, BUG_LABELS, TEAMS, TOKEN, LinearIssues, link_type

from repowise.core.forges.remote import parse_remote
from repowise.core.issues import (
    IssueCommit,
    IssueRequest,
    SourceRefused,
    SourceUnavailable,
    run_issue_fetch,
)
from repowise.core.plugin_testing import assert_plugin_passes

FIXTURES = Path(__file__).parent / "fixtures"
SECRET = "lin_api_sentinel-4f1e"


def _replay(name: str):
    """The fixture's commits and remote, and a transport that answers only its recorded requests."""
    doc = json.loads((FIXTURES / name).read_text(encoding="utf-8"))
    answers = {json.dumps(e["body"], sort_keys=True): e for e in doc["exchanges"]}
    seen: list[dict] = []

    def handle(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        entry = answers.get(json.dumps(body, sort_keys=True))
        assert entry is not None, f"unrecorded query {body}"
        assert request.headers["authorization"] == SECRET
        seen.append(body)
        return httpx.Response(entry["status"], json=entry["json"])

    commits = [IssueCommit(**c) for c in doc["commits"]]
    return commits, parse_remote(doc["remote"]), httpx.MockTransport(handle), seen


def _request(commits, remote=None, token=SECRET, **settings):
    return IssueRequest(
        "r", commits=commits, remote=remote, settings=settings, credentials={TOKEN.key: token}
    )


def _rows(links):
    return [(link.sha[:8], link.key, link.type, link.status, link.basis) for link in links]


def test_plugin_meets_every_contract() -> None:
    assert_plugin_passes("repowise_linear:register")


def test_recorded_workspace_links_named_and_closing_issues_only() -> None:
    commits, remote, transport, seen = _replay("linear_live.json")
    links = list(LinearIssues(transport=transport).fetch(_request(commits, remote)))
    assert _rows(links) == [
        # Moved from REP to OPS: found under its old identifier, shown under its new one.
        ("a3a3a3a3", "OPS-1", "other", "Backlog", "message names REP-8"),
        # Two commits name the bug: both are linked, and the PR attachment adds nothing new.
        ("b006ee7f", "REP-9", "bug", "Done", "message names REP-9"),
        ("b872294e", "REP-9", "bug", "Done", "message names REP-9"),
        # Squash commits with no key: the PR's closing attachment links them.
        ("7b629e7f", "REP-6", "incident", "Done", "PR #3 closes REP-6"),
        ("f661bf99", "REP-5", "bug", "Done", "PR #1 closes REP-5"),
    ]
    # Not linked: REP-999 (no such issue), the revert, the release notes naming
    # five keys, UTF-8 and RFC-7231 (not team keys), PR #5 ("Part of"), PR #6
    # ("Related to") and PR #12 (a link pasted by hand).
    assert [list(body["variables"]) for body in seen] == [["after"], ["ids"], ["urls", "after"]]


def test_configured_teams_skip_the_team_lookup() -> None:
    commits, remote, transport, seen = _replay("linear_live.json")
    request = _request(commits, remote, **{TEAMS.key: ["rep"]})
    links = list(LinearIssues(transport=transport).fetch(request))
    assert {link.key for link in links} == {"OPS-1", "REP-9", "REP-6", "REP-5"}
    assert all("teams" not in body["query"] for body in seen)


def test_links_pass_the_host_checks() -> None:
    commits, remote, transport, _ = _replay("linear_live.json")
    stored: list = []

    async def store(links, complete):
        stored.extend(links)
        return {"stored": len(links), "complete": complete}

    request = _request(commits, remote)
    outcome = asyncio.run(run_issue_fetch(LinearIssues(transport=transport), request, store))
    assert outcome.status == "ok", outcome.error
    assert len(stored) == 5


@pytest.mark.parametrize(
    ("labels", "expected"),
    [
        (["Bug"], "bug"),
        (["Feature", "Regression"], "bug"),
        (["bug", "Incident"], "incident"),
        (["Improvement"], "feature"),
        (["Design"], "other"),
        ([], "other"),
    ],
)
def test_labels_decide_the_type(labels, expected) -> None:
    assert link_type(labels, BUG_LABELS.default) == expected


def test_bug_labels_setting_replaces_the_default() -> None:
    assert link_type(["Bug"], ["crash"]) == "other"
    assert link_type(["Crash"], ["crash"]) == "bug"


# ---------------------------------------------------------------------------
# Hand-built answers
# ---------------------------------------------------------------------------


def _issue(key, labels=(), state="Done"):
    return {
        "identifier": key,
        "previousIdentifiers": [],
        "title": f"title of {key}",
        "url": f"https://linear.app/acme/issue/{key}",
        "state": {"name": state},
        "labels": {"nodes": [{"name": n} for n in labels]},
    }


def _page(nodes, name):
    return {"data": {name: {"nodes": nodes, "pageInfo": {"hasNextPage": False, "endCursor": None}}}}


class FakeLinear:
    """Answers the three queries from in-memory issues and attachments, and records them."""

    def __init__(self, issues=(), attachments=(), teams=("ENG",)) -> None:
        self.issues = {i["identifier"]: i for i in issues}
        self.attachments = list(attachments)
        self.teams = teams
        self.bodies: list[dict] = []
        self.headers: list[str] = []

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def handle(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.bodies.append(body)
        self.headers.append(request.headers["authorization"])
        query, variables = body["query"], body["variables"]
        if "teams(" in query:
            return httpx.Response(200, json=_page([{"key": k} for k in self.teams], "teams"))
        if "issues(" in query:
            found = [self.issues[k] for k in variables["ids"] if k in self.issues]
            return httpx.Response(200, json={"data": {"issues": {"nodes": found}}})
        urls = set(variables["urls"])
        return httpx.Response(
            200, json=_page([a for a in self.attachments if a["url"] in urls], "attachments")
        )


def _attachment(url, issue, kind="closes", source="github", status="merged"):
    metadata = {"linkKind": kind, "status": status} if kind else {}
    return {"url": url, "sourceType": source, "metadata": metadata, "issue": issue}


def _commit(n, subject, change=None, body=""):
    return IssueCommit(sha=f"{n:040x}", subject=subject, body=body, change=change)


GITHUB = parse_remote("https://github.com/acme/shop.git")
GITLAB = parse_remote("https://gitlab.com/acme/shop.git")


def test_identifiers_are_looked_up_in_batches() -> None:
    commits = [_commit(n, f"ENG-{n}: work") for n in range(1, 2 * BATCH + 21)]
    fake = FakeLinear(issues=[_issue(f"ENG-{n}", ["Bug"]) for n in range(1, 2 * BATCH + 21)])
    links = list(LinearIssues(transport=fake.transport()).fetch(_request(commits)))
    assert len(links) == 2 * BATCH + 20
    sizes = [len(b["variables"]["ids"]) for b in fake.bodies if "ids" in b["variables"]]
    assert sizes == [BATCH, BATCH, 20]
    # No remote: no attachment lookup.
    assert not any("urls" in b["variables"] for b in fake.bodies)


def test_gitlab_merge_requests_and_the_oldest_closer() -> None:
    bug = _issue("ENG-7", ["Bug"])
    fake = FakeLinear(
        issues=[bug],
        attachments=[
            _attachment("https://gitlab.com/acme/shop/-/merge_requests/9", bug, source="gitlab"),
            _attachment("https://gitlab.com/acme/shop/-/merge_requests/3", bug, source="gitlab"),
        ],
    )
    # Newest first: !9 (a later release merge) closes ENG-7 again; !3 fixed it.
    commits = [_commit(2, "Release (!9)", 9), _commit(1, "Fix totals (!3)", 3)]
    links = list(LinearIssues(transport=fake.transport()).fetch(_request(commits, GITLAB)))
    assert _rows(links) == [(f"{1:040x}"[:8], "ENG-7", "bug", "Done", "MR !3 closes ENG-7")]


def test_a_pull_request_closing_five_issues_is_a_rollup() -> None:
    issues = [_issue(f"ENG-{n}", ["Bug"]) for n in range(1, 6)]
    url = "https://github.com/acme/shop/pull/40"
    fake = FakeLinear(issues=issues, attachments=[_attachment(url, i) for i in issues])
    commits = [_commit(1, "Release 2.0 (#40)", 40)]
    assert list(LinearIssues(transport=fake.transport()).fetch(_request(commits, GITHUB))) == []


def test_attachments_outside_the_teams_or_not_closing_link_nothing() -> None:
    url = "https://github.com/acme/shop/pull/8"
    fake = FakeLinear(
        attachments=[
            _attachment(url, _issue("OPS-1", ["Bug"])),  # another team
            _attachment(url, _issue("ENG-2", ["Bug"]), kind="links"),
            _attachment(url, _issue("ENG-3", ["Bug"]), source="unknown"),  # pasted by hand
            _attachment(url, _issue("ENG-4", ["Bug"])),
        ]
    )
    commits = [_commit(1, "Fix the thing (#8)", 8)]
    request = _request(commits, GITHUB, **{TEAMS.key: ["ENG"]})
    links = list(LinearIssues(transport=fake.transport()).fetch(request))
    assert [(link.key, link.basis) for link in links] == [("ENG-4", "PR #8 closes ENG-4")]


def test_a_message_naming_five_keys_or_a_revert_links_nothing() -> None:
    fake = FakeLinear(issues=[_issue(f"ENG-{n}", ["Bug"]) for n in range(1, 6)])
    commits = [
        _commit(1, "Changelog", body="ENG-1 ENG-2 ENG-3 ENG-4 ENG-5"),
        _commit(2, 'Revert "ENG-1: fix totals"'),
    ]
    assert list(LinearIssues(transport=fake.transport()).fetch(_request(commits))) == []


@pytest.mark.parametrize(
    ("token", "header"),
    [
        ("lin_api_abc", "lin_api_abc"),
        ("lin_oauth_abc", "Bearer lin_oauth_abc"),
        ("Bearer lin_oauth_abc", "Bearer lin_oauth_abc"),
    ],
)
def test_a_personal_key_goes_bare_and_an_oauth_token_as_bearer(token, header) -> None:
    fake = FakeLinear(issues=[_issue("ENG-1")])
    list(
        LinearIssues(transport=fake.transport()).fetch(_request([_commit(1, "ENG-1")], token=token))
    )
    assert set(fake.headers) == {header}


def test_no_token_is_refused() -> None:
    with pytest.raises(SourceRefused, match=TOKEN.key):
        list(LinearIssues().fetch(_request([_commit(1, "ENG-1")], token="")))


def _failing(status, errors=None, headers=None, exc=None):
    def handle(request):
        if exc is not None:
            raise exc
        body = {"errors": errors} if errors is not None else {}
        return httpx.Response(status, json=body, headers=headers or {})

    return httpx.MockTransport(handle)


def _err(code, message="m", user=True):
    return [{"message": message, "extensions": {"code": code, "userError": user}}]


@pytest.mark.parametrize(
    ("transport", "status", "words"),
    [
        (_failing(401, _err("AUTHENTICATION_ERROR")), "refused", "expired or revoked"),
        (_failing(403, _err("FORBIDDEN")), "refused", "cannot read issues"),
        (
            _failing(
                400,
                _err("RATELIMITED"),
                {
                    "x-ratelimit-requests-remaining": "0",
                    "x-ratelimit-requests-reset": "1796449154197",
                },
            ),
            "unavailable",
            "after 2026-12-05",
        ),
        (_failing(429), "unavailable", "within the hour"),
        (_failing(503), "unavailable", "answered 503"),
        (_failing(0, exc=httpx.ConnectError("boom")), "unavailable", "did not answer"),
        (_failing(400, _err("INPUT_ERROR", "Use the bare key")), "refused", "Use the bare key"),
        (_failing(200, _err("INTERNAL_ERROR", user=False)), "unavailable", "INTERNAL_ERROR"),
    ],
)
def test_failures_follow_the_contract(transport, status, words) -> None:
    async def store(links, complete):
        return {}

    request = _request([_commit(1, "ENG-1")], **{TEAMS.key: ["ENG"]})
    outcome = asyncio.run(run_issue_fetch(LinearIssues(transport=transport), request, store))
    assert outcome.status == status
    assert words in outcome.error
    assert SECRET not in outcome.error


def test_an_error_alongside_data_fails_rather_than_drops_links() -> None:
    """A partial answer must not complete the fetch, or stored links would be dropped."""
    answer = {"data": {"issues": {"nodes": []}}, "errors": _err("INTERNAL_ERROR", user=False)}
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=answer))
    request = _request([_commit(1, "ENG-1")], **{TEAMS.key: ["ENG"]})
    with pytest.raises(SourceUnavailable):
        list(LinearIssues(transport=transport).fetch(request))


def test_a_revert_or_a_rollup_message_takes_no_link_from_its_pull_request() -> None:
    bug = _issue("ENG-1", ["Bug"])
    fake = FakeLinear(
        issues=[bug],
        attachments=[
            _attachment("https://github.com/acme/shop/pull/8", bug),
            _attachment("https://github.com/acme/shop/pull/9", bug),
        ],
    )
    commits = [
        _commit(2, 'Revert "Fix checkout (#3)" (#8)', 8),
        _commit(1, "Release (#9)", 9, body="ENG-2 ENG-3 ENG-4 ENG-5 ENG-6"),
    ]
    request = _request(commits, GITHUB, **{TEAMS.key: ["ENG"]})
    assert list(LinearIssues(transport=fake.transport()).fetch(request)) == []


def test_open_unmarked_or_team_filtered_rollup_pull_requests_link_nothing() -> None:
    attachments = [
        _attachment("https://github.com/acme/shop/pull/1", _issue("ENG-1", ["Bug"]), status="open"),
        _attachment("https://github.com/acme/shop/pull/2", _issue("ENG-2", ["Bug"]), kind=None),
        _attachment("https://github.com/acme/shop/pull/3", _issue("ENG-3", ["Bug"])),
        *(
            _attachment("https://github.com/acme/shop/pull/3", _issue(f"OPS-{n}", ["Bug"]))
            for n in range(1, 5)
        ),
    ]
    fake = FakeLinear(attachments=attachments)
    commits = [_commit(n, f"Change (#{n})", n) for n in (3, 2, 1)]
    request = _request(commits, GITHUB, **{TEAMS.key: ["ENG"]})
    assert list(LinearIssues(transport=fake.transport()).fetch(request)) == []


def test_an_empty_bug_labels_list_means_no_label_is_a_bug() -> None:
    fake = FakeLinear(issues=[_issue("ENG-1", ["Bug"])])
    request = _request([_commit(1, "ENG-1")], **{BUG_LABELS.key: []})
    [link] = LinearIssues(transport=fake.transport()).fetch(request)
    assert link.type == "other"


def test_nothing_key_shaped_and_no_remote_asks_linear_nothing() -> None:
    fake = FakeLinear()
    request = _request([_commit(1, "Tidy the cart module")])
    assert list(LinearIssues(transport=fake.transport()).fetch(request)) == []
    assert fake.bodies == []


def test_a_token_with_pasted_quotes_is_refused() -> None:
    with pytest.raises(SourceRefused, match="characters"):
        list(LinearIssues().fetch(_request([_commit(1, "ENG-1")], token="“lin_api_x”")))


def test_an_error_echoing_the_key_sent_is_masked() -> None:
    def handle(request):
        sent = request.headers["authorization"]
        error = {
            "message": f"bad header {sent}",
            "extensions": {"code": "INPUT_ERROR", "userError": True},
        }
        return httpx.Response(400, json={"errors": [error]})

    async def store(links, complete):
        return {}

    request = _request([_commit(1, "ENG-1")], token=f"Bearer {SECRET}", **{TEAMS.key: ["ENG"]})
    source = LinearIssues(transport=httpx.MockTransport(handle))
    outcome = asyncio.run(run_issue_fetch(source, request, store))
    assert outcome.status == "refused"
    assert SECRET not in outcome.error
