"""The GitLab notes client and ``ci-summary --gitlab-note``, replayed against
exchanges recorded from gitlab.com (identities anonymised, no headers kept).

The recorded runs, in order, on one merge request: the first pipeline posts
the note; the second finds it on page two of the notes and edits it; a push
adding a security finding edits it to fail; reverting the push edits it again,
counting the finding as resolved.
"""

from __future__ import annotations

import inspect
import json
import ssl
from pathlib import Path

import httpx
import pytest
from click.testing import CliRunner

from repowise.cli.commands.ci_summary_cmd import ci_summary_command, post_gitlab_note
from repowise.core.ci.summary import GateSummary, with_exit_code
from repowise.core.forges import gitlab_api, rest
from repowise.core.forges.gitlab_api import (
    GitLabClient,
    GitLabError,
    find_note,
    project_path,
    reconcile_created_note,
    upsert_note,
)

FIXTURE = Path(__file__).resolve().parents[2] / "fixtures" / "gitlab_api" / "notes.json"
RECORDED = json.loads(FIXTURE.read_text(encoding="utf-8"))
API = "https://gitlab.com/api/v4"
ENV = {
    "CI_API_V4_URL": API,
    "CI_PROJECT_ID": "88814111",
    "CI_MERGE_REQUEST_IID": "1",
    "REPOWISE_GITLAB_TOKEN": "test-token",
}
GATES = ("doc-drift", "security", "health")


class Replay(httpx.BaseTransport):
    """Answers each request with the next recorded exchange, after checking the
    request is the one that was recorded (method, URL and JSON body)."""

    def __init__(self, exchanges: list[dict]) -> None:
        self.exchanges = list(exchanges)
        self.seen: list[httpx.Request] = []

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        assert self.exchanges, f"unexpected request {request.method} {request.url}"
        ex = self.exchanges.pop(0)
        assert (request.method, str(request.url)) == (ex["method"], ex["url"])
        sent = json.loads(request.content) if request.content else None
        assert sent == ex["request_json"]
        assert request.headers["PRIVATE-TOKEN"] == "test-token"
        self.seen.append(request)
        headers = {"Link": ex["link"]} if ex["link"] else {}
        return httpx.Response(ex["status"], json=ex["json"], headers=headers)


def _rows(key: str = "rows", codes: dict[str, int] | None = None) -> list[GateSummary]:
    codes = codes or {}
    return [
        with_exit_code(GateSummary.from_dict(RECORDED[key][g]), g, codes.get(g, 0)) for g in GATES
    ]


def _post(scenario: str, rows: list[GateSummary], capsys, env=None) -> tuple[Replay, str]:
    replay = Replay(RECORDED[scenario])
    post_gitlab_note(rows, env={**ENV, **(env or {})}, transport=replay)
    assert not replay.exchanges, "a recorded request was never made"
    return replay, capsys.readouterr().err.strip()


def test_the_first_pipeline_posts_one_note(capsys, monkeypatch) -> None:
    monkeypatch.setattr(gitlab_api, "PER_PAGE", 1)  # as recorded
    user, listing, posted = RECORDED["first"]
    reread = dict(listing, json=[posted["json"]], link=None)
    replay = Replay([user, listing, posted, reread])
    post_gitlab_note(_rows(), env=ENV, transport=replay)
    assert not replay.exchanges
    assert capsys.readouterr().err.strip() == "Posted merge-request note 4213537997."
    body = json.loads(replay.seen[2].content)["body"]
    assert body.startswith("<!-- repowise-ci-summary -->\n### Repowise gates: pass")


def test_a_later_pipeline_finds_its_note_across_pages_and_edits_it(capsys, monkeypatch) -> None:
    monkeypatch.setattr(gitlab_api, "PER_PAGE", 1)  # as recorded, to page through the notes
    replay, said = _post("second", _rows(), capsys)
    assert said == "Updated merge-request note 4213537997."
    # The second page came from the Link header's URL, not a rebuilt query.
    assert "page=2" in str(replay.seen[2].url)
    assert replay.seen[-1].method == "PUT"


def test_a_failing_gate_lists_its_finding_in_the_note(capsys) -> None:
    replay, said = _post("finding", _rows("finding_rows", {"security": 1}), capsys)
    assert said == "Updated merge-request note 4213537997."
    body = json.loads(replay.seen[-1].content)["body"]
    assert "### Repowise gates: fail" in body
    assert "eval_call (high)" in body and "repowise-fingerprint:v1:security:" in body


def test_a_finding_fixed_since_the_last_pipeline_counts_as_resolved(capsys) -> None:
    replay, said = _post("resolved", _rows(), capsys)
    assert said == "Updated merge-request note 4213537997."
    body = json.loads(replay.seen[-1].content)["body"]
    assert "Resolved since the last run: 1 finding." in body


@pytest.mark.parametrize(
    ("scenario", "env", "expected"),
    [
        ("bad_token", {}, "rejected the token (401)"),
        ("no_mr", {"CI_MERGE_REQUEST_IID": "999"}, "found nothing at projects/88814111"),
    ],
)
def test_a_refused_request_says_what_to_check_and_never_raises(
    capsys, scenario, env, expected
) -> None:
    _, said = _post(scenario, _rows(), capsys, env)
    assert said.startswith("Could not post the merge-request note.")
    assert expected in said


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({"CI_MERGE_REQUEST_IID": ""}, "Not a merge-request pipeline"),
        ({"REPOWISE_GITLAB_TOKEN": ""}, "REPOWISE_GITLAB_TOKEN, CI_API_V4_URL and CI_PROJECT_ID"),
        ({"CI_API_V4_URL": ""}, "REPOWISE_GITLAB_TOKEN, CI_API_V4_URL and CI_PROJECT_ID"),
    ],
)
def test_without_a_merge_request_or_a_token_nothing_is_sent(capsys, env, expected) -> None:
    replay = Replay([])
    post_gitlab_note(_rows(), env={**ENV, **env}, transport=replay)
    said = capsys.readouterr().err.strip()
    assert expected in said and "\n" not in said
    assert not replay.seen


# -- the client on its own ----------------------------------------------------


@pytest.fixture(autouse=True)
def waits(monkeypatch) -> list[float]:
    """The backoff waits a test caused, instead of sleeping through them."""
    slept: list[float] = []
    monkeypatch.setattr(rest.time, "sleep", slept.append)
    return slept


def _client(handler) -> GitLabClient:
    return GitLabClient(API, "test-token", transport=httpx.MockTransport(handler))


def _note(note_id: int, body: str, author: int, system: bool = False) -> dict:
    return {"id": note_id, "body": body, "author": {"id": author}, "system": system}


def test_interleaved_first_upserts_keep_the_oldest_own_summary() -> None:
    marker = "<!-- repowise-ci-summary -->"
    mr_path = "/api/v4/projects/88814111/merge_requests/1/notes"
    notes = {
        1: _note(1, marker, author=7),
        2: _note(2, "<!-- repowise-ci-summary:other -->", author=1001),
        3: _note(3, marker, author=1001, system=True),
    }
    deleted = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/user"):
            return httpx.Response(200, json={"id": 1001})
        if request.method == "POST":
            note_id = max(notes) + 1
            notes[note_id] = _note(note_id, json.loads(request.content)["body"], author=1001)
            return httpx.Response(201, json=notes[note_id])
        if request.method == "DELETE":
            note_id = int(request.url.path.rsplit("/", 1)[1])
            deleted.append(note_id)
            return httpx.Response(204 if notes.pop(note_id, None) else 404)
        if request.method == "PUT":
            note = notes[int(request.url.path.rsplit("/", 1)[1])]
            note["body"] = json.loads(request.content)["body"]
            return httpx.Response(200, json=note)
        if request.url.params.get("page") == "2":
            return httpx.Response(200, json=list(notes.values())[3:])
        link = f'<https://gitlab.com{mr_path}?page=2>; rel="next"'
        return httpx.Response(200, headers={"Link": link}, json=list(notes.values())[:3])

    with _client(handler) as first, _client(handler) as second:
        found_first = find_note(first, 88814111, 1, marker)
        found_second = find_note(second, 88814111, 1, marker)
        assert found_first is None and found_second is None
        older, _ = upsert_note(first, 88814111, 1, f"{marker}\nA", existing=found_first)
        newer, _ = upsert_note(second, 88814111, 1, f"{marker}\nB", existing=found_second)

        assert reconcile_created_note(first, 88814111, 1, marker, older) == older
        # The second pipeline still has its POST response after the first
        # pipeline deleted the duplicate. Its DELETE gets a harmless 404.
        kept = reconcile_created_note(second, 88814111, 1, marker, newer)
        assert (kept["id"], kept["body"]) == (older["id"], f"{marker}\nB")

    assert deleted == [newer["id"], newer["id"]]
    assert set(notes) == {1, 2, 3, older["id"]}


def test_a_failed_duplicate_cleanup_is_best_effort(capsys) -> None:
    marker = "<!-- repowise-ci-summary -->"
    notes = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/user"):
            return httpx.Response(200, json={"id": 1001})
        if request.method == "POST":
            note = _note(2, json.loads(request.content)["body"], author=1001)
            notes.extend([_note(1, marker, author=1001), note])
            return httpx.Response(201, json=note)
        if request.method == "PUT":
            return httpx.Response(200, json=notes[0])
        if request.method == "DELETE":
            assert request.url.path.endswith("/notes/2")
            return httpx.Response(403)
        return httpx.Response(200, json=notes)

    post_gitlab_note(_rows(), env=ENV, transport=httpx.MockTransport(handler))
    said = capsys.readouterr().err
    assert "Could not clean up duplicate notes for merge-request note 2." in said
    assert "Posted merge-request note 2." in said
    assert "403" in said
    assert "Could not post" not in said
    assert [note["id"] for note in notes] == [1, 2]


def test_only_the_tokens_own_note_counts() -> None:
    marker = "<!-- repowise-ci-summary -->"
    notes = [
        _note(1, f"{marker}\nposted by someone else", author=7),
        _note(2, f"{marker}\nthe system", author=1001, system=True),
        _note(3, "a reply quoting nothing", author=1001),
        _note(4, f"{marker}\nours", author=1001),
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/user"):
            return httpx.Response(200, json={"id": 1001})
        return httpx.Response(200, json=notes)

    with _client(handler) as client:
        assert find_note(client, 88814111, 1, marker)["id"] == 4
        assert find_note(client, 88814111, 1, "<!-- repowise-ci-summary:sub -->") is None


def test_a_note_deleted_since_it_was_found_is_posted_again() -> None:
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.method)
        if request.method == "PUT":
            return httpx.Response(404, json={"message": "404 Not found"})
        return httpx.Response(201, json={"id": 9})

    with _client(handler) as client:
        note, created = upsert_note(client, 88814111, 1, "body", existing={"id": 4})
    assert (note["id"], created, calls) == (9, True, ["PUT", "POST"])


def test_an_edit_refused_for_another_reason_is_not_reposted() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "PUT"
        return httpx.Response(403, json={"message": "403 Forbidden"})

    with _client(handler) as client, pytest.raises(GitLabError) as exc:
        upsert_note(client, 88814111, 1, "body", existing={"id": 4})
    assert exc.value.status == 403 and "Reporter role" in str(exc.value)


def _merge_request(notes: list[dict], *, user: httpx.Response, calls: list[str]):
    """GitLab for a Maintainer token: it accepts an edit of anyone's note."""

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path.rsplit("/", 1)[1]
        calls.append(f"{request.method} {path}")
        if path == "user":
            return user
        if request.method == "GET":
            return httpx.Response(200, json=notes)
        if request.method == "POST":
            return httpx.Response(201, json=_note(9, "ours", author=1001))
        return httpx.Response(200, json={"id": int(path)})

    return httpx.MockTransport(handler)


def test_a_maintainer_token_never_edits_another_authors_note(capsys) -> None:
    marker = "<!-- repowise-ci-summary -->"
    theirs = _note(1, f"{marker}\nposted by someone else", author=7)
    me = httpx.Response(200, json={"id": 1001})

    calls: list[str] = []
    post_gitlab_note(
        _rows(), env=ENV, transport=_merge_request([theirs], user=me, calls=calls)
    )
    assert [c for c in calls if not c.startswith("GET")] == ["POST notes"]
    assert capsys.readouterr().err.strip() == "Posted merge-request note 9."

    calls.clear()
    ours = _note(4, f"{marker}\nours", author=1001)
    post_gitlab_note(
        _rows(), env=ENV, transport=_merge_request([theirs, ours], user=me, calls=calls)
    )
    assert [c for c in calls if not c.startswith("GET")] == ["PUT 4"]
    assert capsys.readouterr().err.strip() == "Updated merge-request note 4."


@pytest.mark.parametrize(
    ("status", "expected"), [(401, "rejected the token (401)"), (403, "may not do this (403)")]
)
def test_a_token_that_cannot_read_its_account_writes_nothing(capsys, status, expected) -> None:
    calls: list[str] = []
    notes = [_note(1, "<!-- repowise-ci-summary -->\nwhose is it", author=7)]
    refused = httpx.Response(status, json={"message": "no"})
    post_gitlab_note(
        _rows(), env=ENV, transport=_merge_request(notes, user=refused, calls=calls)
    )
    assert calls == ["GET user"]
    said = capsys.readouterr().err
    assert said.startswith("Could not post the merge-request note.") and expected in said


def test_a_next_page_on_another_host_is_refused() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        link = '<https://evil.example/api/v4/next?page=2>; rel="next"'
        return httpx.Response(200, json=[{"id": 1}], headers={"Link": link})

    with _client(handler) as client, pytest.raises(GitLabError, match="another host"):
        list(client.paginate("projects/1/merge_requests/1/notes"))


def test_an_unexpected_status_carries_gitlabs_own_message() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(422, json={"message": {"note": ["is too long {x}"]}})

    with _client(handler) as client, pytest.raises(GitLabError) as exc:
        client.request("POST", "projects/1/merge_requests/1/notes", json={"body": "x"})
    assert exc.value.status == 422
    assert "GitLab answered 422 to POST projects/1/merge_requests/1/notes" in str(exc.value)
    assert "is too long {x}" in str(exc.value)


def test_an_unreachable_host_is_an_error_without_a_status() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route to host", request=request)

    with _client(handler) as client, pytest.raises(GitLabError) as exc:
        client.request("GET", "user")
    assert exc.value.status is None and "Could not reach GitLab at" in str(exc.value)


def test_an_answer_in_the_wrong_shape_never_raises(capsys) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/user"):
            return httpx.Response(200, json={"id": 1001})
        if request.method == "GET":
            return httpx.Response(200, json={"not": "a list"})
        return httpx.Response(201, json=["no id"])

    post_gitlab_note(_rows(), env=ENV, transport=httpx.MockTransport(handler))
    assert "was not a list" in capsys.readouterr().err

    def no_id(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/user"):
            return httpx.Response(200, json={"id": 1001})
        return httpx.Response(
            200 if request.method == "GET" else 201, json=[] if request.method == "GET" else ["x"]
        )

    post_gitlab_note(_rows(), env=ENV, transport=httpx.MockTransport(no_id))
    assert "unexpected answer" in capsys.readouterr().err


def test_a_web_page_instead_of_the_api_is_an_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>sign in</html>")

    with _client(handler) as client, pytest.raises(GitLabError, match="was not JSON"):
        client.request("GET", "user")


def test_a_self_managed_api_root_and_a_project_path_both_work() -> None:
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, json={"id": 1})

    client = GitLabClient(
        "https://git.corp.example/api/v4/", "t", transport=httpx.MockTransport(handler)
    )
    client.request("GET", project_path("group/sub group/app"))
    assert seen == ["https://git.corp.example/api/v4/projects/group%2Fsub%20group%2Fapp"]


# -- the command --------------------------------------------------------------


def test_outside_a_merge_request_the_command_still_prints_the_verdict(tmp_path) -> None:
    env = {k: "" for k in ENV} | {"GITHUB_STEP_SUMMARY": ""}
    # Click 8.2 always keeps stderr apart and dropped the argument.
    split = "mix_stderr" in inspect.signature(CliRunner.__init__).parameters
    runner = CliRunner(mix_stderr=False) if split else CliRunner()
    result = runner.invoke(
        ci_summary_command, [str(tmp_path), "--gate", "security=0", "--gitlab-note"], env=env
    )
    assert result.exit_code == 0
    assert result.stdout.strip() == "warn"  # exited 0 but left no row
    assert (
        result.stderr.strip() == "Not a merge-request pipeline, so no merge-request note is posted."
    )


def _flaky(*answers):
    """A handler that gives *answers* in order (a status, or an exception class), then 200."""
    queue = list(answers)
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.method)
        answer = queue.pop(0) if queue else 200
        if isinstance(answer, type):
            raise answer("dropped", request=request)
        return httpx.Response(
            answer,
            json={"id": 1} if answer == 200 else {"message": "busy"},
            headers={"Retry-After": "7"} if answer == 429 else {},
        )

    return handler, calls


@pytest.mark.parametrize("status", [500, 502, 503, 504])
def test_a_brief_5xx_on_a_read_is_retried_with_backoff(status, waits) -> None:
    handler, calls = _flaky(status, status)
    with _client(handler) as client:
        assert client.request("GET", "user") == {"id": 1}
    assert calls == ["GET"] * 3 and waits == [1.0, 4.0]


def test_a_5xx_that_persists_fails_after_three_tries(waits) -> None:
    handler, calls = _flaky(502, 502, 502, 502)
    with _client(handler) as client, pytest.raises(GitLabError) as exc:
        client.request("PUT", "projects/1/merge_requests/1/notes/5", json={"body": "x"})
    assert exc.value.status == 502 and len(calls) == 3 and waits == [1.0, 4.0]


def test_a_post_is_not_sent_twice_after_a_5xx_or_a_timeout(waits) -> None:
    for answer in (502, httpx.ReadTimeout):
        handler, calls = _flaky(answer)
        with _client(handler) as client, pytest.raises(GitLabError):
            client.request("POST", "projects/1/merge_requests/1/notes", json={"body": "x"})
        assert calls == ["POST"]
    assert waits == []


def test_a_rate_limit_or_a_refused_connection_is_retried_for_any_method(waits) -> None:
    handler, calls = _flaky(429, httpx.ConnectError)
    with _client(handler) as client:
        assert client.request("POST", "projects/1/merge_requests/1/notes", json={"body": "x"}) == {
            "id": 1
        }
    assert calls == ["POST"] * 3 and waits == [7.0, 4.0]


@pytest.mark.parametrize(("retry_after", "wait"), [("900", 30.0), ("12", 12.0), ("soon", 1.0)])
def test_a_long_retry_after_waits_the_cap(retry_after, wait, waits) -> None:
    answers = [
        httpx.Response(429, headers={"Retry-After": retry_after}),
        httpx.Response(200, json={}),
    ]
    with _client(lambda request: answers.pop(0)) as client:
        client.request("GET", "user")
    assert waits == [wait]


def test_a_retry_after_date_waits_until_then_up_to_the_cap(waits) -> None:
    from datetime import UTC, datetime, timedelta
    from email.utils import format_datetime

    later = format_datetime(datetime.now(UTC) + timedelta(hours=1), usegmt=True)
    answers = [httpx.Response(429, headers={"Retry-After": later}), httpx.Response(200, json={})]
    with _client(lambda request: answers.pop(0)) as client:
        client.request("GET", "user")
    assert waits == [30.0]


@pytest.mark.parametrize("error", [httpx.ProxyError, httpx.UnsupportedProtocol])
def test_an_error_that_would_only_repeat_is_not_retried(error, waits) -> None:
    handler, calls = _flaky(error)
    with _client(handler) as client, pytest.raises(GitLabError):
        client.request("GET", "user")
    assert calls == ["GET"] and waits == []


def test_a_bad_certificate_is_not_retried(waits) -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.method)
        try:
            raise ssl.SSLCertVerificationError("certificate verify failed")
        except ssl.SSLError as cause:
            raise httpx.ConnectError("handshake failed", request=request) from cause

    with _client(handler) as client, pytest.raises(GitLabError):
        client.request("GET", "user")
    assert calls == ["GET"] and waits == []


@pytest.mark.parametrize("error", [httpx.ReadError, httpx.RemoteProtocolError])
def test_a_broken_answer_to_a_read_is_retried(error, waits) -> None:
    handler, calls = _flaky(error)
    with _client(handler) as client:
        assert client.request("GET", "user") == {"id": 1}
    assert len(calls) == 2 and waits == [1.0]


def test_a_dropped_read_is_retried(waits) -> None:
    handler, calls = _flaky(httpx.ReadTimeout)
    with _client(handler) as client:
        assert client.request("GET", "user") == {"id": 1}
    assert len(calls) == 2 and waits == [1.0]


def test_a_refusal_is_never_retried(waits) -> None:
    handler, calls = _flaky(403)
    with _client(handler) as client, pytest.raises(GitLabError):
        client.request("GET", "user")
    assert len(calls) == 1 and waits == []
