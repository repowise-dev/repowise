"""The Bitbucket comment poster and ``ci-summary --bitbucket-comment``.

Local servers play Bitbucket Cloud (API 2.0) and Bitbucket Data Center under
a ``/bitbucket`` context path (REST 1.0), with the rule both enforce: only a
comment's author may edit it. The pages in ``fixtures/bitbucket_api`` follow
the shapes Bitbucket documents (inline comments, replies, deleted comments and
other activity mixed in).
"""

from __future__ import annotations

import base64
import inspect
import json
from pathlib import Path

import httpx
import pytest
from click.testing import CliRunner

from repowise.cli.commands.ci_summary_cmd import ci_summary_command, post_bitbucket_comment
from repowise.core.ci.summary import GateSummary, with_exit_code
from repowise.core.forges import bitbucket_api, rest
from repowise.core.forges.bitbucket_api import (
    BitbucketClient,
    pull_request_from_url,
    summary_comments,
)
from tests.unit.core._forge_server import serve

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"
CLOUD_PAGE = json.loads((FIXTURES / "bitbucket_api" / "cloud_comments.json").read_text("utf-8"))
DC_PAGE = json.loads(
    (FIXTURES / "bitbucket_api" / "data_center_activities.json").read_text("utf-8")
)
GITLAB = json.loads((FIXTURES / "gitlab_api" / "notes.json").read_text(encoding="utf-8"))
GATES = ("doc-drift", "security", "health")
MARKER = "[//]: # (repowise-ci-summary)"
CLOUD_PATH = "/2.0/repositories/acme/web%20app/pullrequests/12/comments"
DC_PR = "/bitbucket/rest/api/1.0/projects/PROJ/repos/app/pull-requests/12"


@pytest.fixture(autouse=True)
def no_waits(monkeypatch) -> None:
    monkeypatch.setattr(rest.time, "sleep", lambda _s: None)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")


def _rows(key: str = "rows", codes: dict[str, int] | None = None) -> list[GateSummary]:
    codes = codes or {}
    return [
        with_exit_code(GateSummary.from_dict(GITLAB[key][g]), g, codes.get(g, 0)) for g in GATES
    ]


def _who(headers: dict[str, str]) -> str | None:
    scheme, _, value = headers.get("Authorization", "").partition(" ")
    if scheme == "Bearer":
        return {"bot-token": "bot", "dana-token": "dana"}.get(value)
    if scheme == "Basic":
        return {"ci-user:app-pass": "ci-user"}.get(base64.b64decode(value).decode())
    return None


class FakeCloud:
    """Comments on one Cloud pull request, served a page at a time."""

    def __init__(self, page_size: int = 1) -> None:
        self.comments: list[dict] = []
        self.page_size = page_size
        self.origin = ""

    def handle(self, method, path, query, headers, body):
        who = _who(headers)
        if who is None:
            return 401, {"type": "error", "error": {"message": "Unauthorized"}}, {}
        if method == "GET" and path == CLOUD_PATH:
            page = int(query.get("page", ["1"])[0])
            assert page > 1 or query["pagelen"] == ["100"]
            size = self.page_size
            values = self.comments[(page - 1) * size : page * size]
            answer = {"values": values, "page": page}
            if page * size < len(self.comments):
                answer["next"] = f"{self.origin}{CLOUD_PATH}?page={page + 1}"
            return 200, answer, {}
        if method == "POST" and path == CLOUD_PATH:
            comment = {"id": 600 + len(self.comments), "content": body["content"], "user": who}
            self.comments.append(comment)
            return 201, comment, {}
        if method == "PUT" and path.startswith(CLOUD_PATH + "/"):
            comment = next(c for c in self.comments if c["id"] == int(path.rsplit("/", 1)[1]))
            if comment["user"] != who:
                return 403, {"type": "error", "error": {"message": "Forbidden"}}, {}
            comment["content"] = body["content"]
            return 200, comment, {}
        return 404, {"type": "error", "error": {"message": "Not found"}}, {}


class FakeDataCenter:
    """Activities and comments on one Data Center pull request."""

    def __init__(self, stale: bool = False) -> None:
        self.comments: list[dict] = []
        #: The activity list shows each comment as first posted.
        self.stale = stale

    def handle(self, method, path, query, headers, body):
        who = _who(headers)
        if who is None:
            return 401, {"errors": [{"message": "Authentication failed."}]}, {}
        if method == "GET" and path == f"{DC_PR}/activities":
            start = int(query["start"][0])
            shown = [
                {**c, "version": 0, "text": c["first"]} if self.stale else c
                for c in self.comments[start : start + 1]
            ]
            values = [
                {"action": "COMMENTED", "commentAction": "ADDED", "comment": c} for c in shown
            ]
            values.append({"action": "APPROVED"})
            last = start + 1 >= len(self.comments)
            answer = {"values": values, "isLastPage": last, "start": start}
            if not last:
                answer["nextPageStart"] = start + 1
            return 200, answer, {}
        if method == "POST" and path == f"{DC_PR}/comments":
            comment = {
                "id": 40 + len(self.comments),
                "version": 0,
                "text": body["text"],
                "first": body["text"],
                "by": who,
            }
            self.comments.append(comment)
            return 201, comment, {}
        if path.startswith(f"{DC_PR}/comments/"):
            comment = next(c for c in self.comments if c["id"] == int(path.rsplit("/", 1)[1]))
            return self.comment(method, comment, who, body)
        return 404, {"errors": [{"message": "No such pull request."}]}, {}

    @staticmethod
    def comment(method, comment, who, body):
        if method == "GET":
            return 200, comment, {}
        if comment["by"] != who:  # Data Center's answer, documented as 401
            return 401, {"errors": [{"message": "You may only edit your own comments."}]}, {}
        if body["version"] != comment["version"]:
            return 409, {"errors": [{"message": "The comment was modified."}]}, {}
        comment.update(text=body["text"], version=comment["version"] + 1)
        return 200, comment, {}


def _cloud_env(**extra: str) -> dict[str, str]:
    return {
        "BITBUCKET_PR_ID": "12",
        "BITBUCKET_REPO_FULL_NAME": "acme/web app",
        "REPOWISE_BITBUCKET_TOKEN": "bot-token",
        **extra,
    }


def _post_cloud(cloud: FakeCloud, rows, capsys, monkeypatch, **env: str):
    with serve(cloud.handle) as (origin, seen):
        cloud.origin = origin
        monkeypatch.setattr(bitbucket_api, "CLOUD_API", f"{origin}/2.0")
        post_bitbucket_comment(rows, env=_cloud_env(**env))
    return _said(capsys), seen


def _post_dc(dc: FakeDataCenter, rows, capsys, **env: str):
    with serve(dc.handle) as (origin, seen):
        url = f"{origin}/bitbucket/projects/PROJ/repos/app/pull-requests/12/overview"
        post_bitbucket_comment(
            rows,
            env={"CHANGE_URL": url, "REPOWISE_BITBUCKET_TOKEN": "bot-token", **env},
        )
    return _said(capsys), seen


def _said(capsys) -> str:
    """stderr without the warning about the local server's plain http."""
    lines = capsys.readouterr().err.strip().split("\n")
    return "\n".join(line for line in lines if not line.startswith("Warning: "))


# -- Bitbucket Cloud ----------------------------------------------------------------


def test_cloud_first_build_posts_one_comment_with_hidden_markers(capsys, monkeypatch) -> None:
    cloud = FakeCloud()
    said, seen = _post_cloud(cloud, _rows(), capsys, monkeypatch)
    assert said == "Posted pull-request comment 600."
    assert seen == [("GET", CLOUD_PATH), ("POST", CLOUD_PATH)]
    raw = cloud.comments[0]["content"]["raw"]
    assert raw.startswith(f"{MARKER}\n### Repowise gates: pass") and "<!--" not in raw


def test_cloud_later_builds_page_to_the_comment_edit_it_and_count_resolved(
    capsys, monkeypatch
) -> None:
    cloud = FakeCloud()
    _post_cloud(cloud, _rows(), capsys, monkeypatch, REPOWISE_BITBUCKET_TOKEN="dana-token")
    _post_cloud(cloud, _rows(), capsys, monkeypatch)  # Dana's refused, ours posted
    said, seen = _post_cloud(cloud, _rows("finding_rows", {"security": 1}), capsys, monkeypatch)
    assert said == "Updated pull-request comment 601."
    # Two pages, Dana's comment refused, then ours edited.
    assert [m for m, _ in seen] == ["GET", "PUT", "GET", "PUT"]
    assert "eval_call (high)" in cloud.comments[1]["content"]["raw"]
    assert cloud.comments[0]["user"] == "dana"
    assert "Repowise gates: pass" in cloud.comments[0]["content"]["raw"]

    said, _ = _post_cloud(cloud, _rows(), capsys, monkeypatch)
    assert "Resolved since the last run: 1 finding." in cloud.comments[1]["content"]["raw"]
    assert len(cloud.comments) == 2


def test_cloud_an_account_token_goes_with_its_user_name(capsys, monkeypatch) -> None:
    cloud = FakeCloud()
    said, _ = _post_cloud(
        cloud,
        _rows(),
        capsys,
        monkeypatch,
        REPOWISE_BITBUCKET_TOKEN="app-pass",
        REPOWISE_BITBUCKET_USER="ci-user",
    )
    assert said == "Posted pull-request comment 600." and cloud.comments[0]["user"] == "ci-user"


def test_cloud_a_refused_token_says_so(capsys, monkeypatch) -> None:
    said, seen = _post_cloud(
        FakeCloud(), _rows(), capsys, monkeypatch, REPOWISE_BITBUCKET_TOKEN="nope"
    )
    assert said == (
        "Could not post the pull-request comment. Bitbucket rejected the token (401): "
        "it is missing, expired or revoked."
    )
    assert len(seen) == 1


def test_cloud_a_next_page_on_another_host_is_refused() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"values": [], "next": "https://evil.example/2.0/x"})

    pr = bitbucket_api.cloud_pull_request("acme/app", 1)
    client = BitbucketClient(pr.api_url, "t", transport=httpx.MockTransport(handler))
    with client, pytest.raises(bitbucket_api.BitbucketError, match="another host"):
        list(summary_comments(client, pr, MARKER))


def test_cloud_only_live_top_level_comments_are_candidates() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=CLOUD_PAGE)

    pr = bitbucket_api.cloud_pull_request("acme/app", 1)
    with BitbucketClient(pr.api_url, "t", transport=httpx.MockTransport(handler)) as client:
        found = list(summary_comments(client, pr, MARKER))
    # 502 is inline, 503 a reply, 504 deleted.
    assert [c["id"] for c in found] == [501]


# -- Bitbucket Data Center -------------------------------------------------------


def test_data_center_posts_then_edits_with_the_version_it_read(capsys) -> None:
    dc = FakeDataCenter()
    said, seen = _post_dc(dc, _rows(), capsys)
    assert said == "Posted pull-request comment 40."
    assert seen == [("GET", f"{DC_PR}/activities"), ("POST", f"{DC_PR}/comments")]
    assert dc.comments[0]["text"].startswith(MARKER) and "<!--" not in dc.comments[0]["text"]

    said, _ = _post_dc(dc, _rows("finding_rows", {"security": 1}), capsys)
    assert said == "Updated pull-request comment 40."
    said, _ = _post_dc(dc, _rows(), capsys)
    assert said == "Updated pull-request comment 40."
    assert dc.comments[0]["version"] == 2
    assert "Resolved since the last run: 1 finding." in dc.comments[0]["text"]


def test_data_center_counts_resolved_against_the_comment_as_it_is_now(capsys) -> None:
    dc = FakeDataCenter(stale=True)
    _post_dc(dc, _rows("finding_rows", {"security": 1}), capsys)
    _post_dc(dc, _rows(), capsys)  # the finding is fixed: resolved, version 1
    said, _ = _post_dc(dc, _rows(), capsys)
    # The activity list still shows the first text (with the finding) at version
    # 0; the edit reads the comment itself, so nothing is resolved twice.
    assert said == "Updated pull-request comment 40."
    assert dc.comments[0]["version"] == 2
    assert "Resolved since the last run" not in dc.comments[0]["text"]


def test_data_center_pages_past_a_comment_another_account_wrote(capsys) -> None:
    dc = FakeDataCenter()
    _post_dc(dc, _rows(), capsys, REPOWISE_BITBUCKET_TOKEN="dana-token")
    _post_dc(dc, _rows(), capsys)
    said, seen = _post_dc(dc, _rows(), capsys)
    assert said == "Updated pull-request comment 41."
    # Each edit reads the comment's current version first.
    assert [m for m, _ in seen] == ["GET", "GET", "PUT", "GET", "GET", "PUT"]


def test_data_center_says_what_bitbucket_said(capsys) -> None:
    said, _ = _post_dc(FakeDataCenter(), _rows(), capsys, REPOWISE_BITBUCKET_TOKEN="nope")
    assert said.endswith("Bitbucket rejected the token (401): it is missing, expired or revoked.")

    def handle(method, path, query, headers, body):
        return 400, {"errors": [{"message": "Comment text is too long."}]}, {}

    with serve(handle) as (origin, _):
        url = f"{origin}/projects/P/repos/r/pull-requests/1"
        post_bitbucket_comment(
            _rows(),
            env={"REPOWISE_BITBUCKET_PR_URL": url, "REPOWISE_BITBUCKET_TOKEN": "bot-token"},
        )
    assert "Comment text is too long." in _said(capsys)


def test_data_center_activity_lists_only_general_comments() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["start"] == "0"
        return httpx.Response(200, json=DC_PAGE)

    pr = pull_request_from_url("https://git.corp.example/projects/PROJ/repos/app/pull-requests/3")
    with BitbucketClient(pr.api_url, "t", transport=httpx.MockTransport(handler)) as client:
        found = list(summary_comments(client, pr, MARKER))
    assert found == [{"id": 41, "text": DC_PAGE["values"][1]["comment"]["text"], "version": 2}]


@pytest.mark.parametrize(
    ("url", "api_url", "comments"),
    [
        (
            "https://git.corp.example/bitbucket/projects/PROJ/repos/my-app/pull-requests/7/overview",
            "https://git.corp.example/bitbucket/rest/api/1.0",
            "projects/PROJ/repos/my-app/pull-requests/7/comments",
        ),
        (
            "http://bb.lan:7990/users/jdoe/repos/tools/pull-requests/2",
            "http://bb.lan:7990/rest/api/1.0",
            "projects/~jdoe/repos/tools/pull-requests/2/comments",
        ),
        (
            "https://bitbucket.org/acme/app/pull-requests/9",
            "https://api.bitbucket.org/2.0",
            "repositories/acme/app/pullrequests/9/comments",
        ),
    ],
)
def test_a_pull_request_address_names_its_api(url, api_url, comments) -> None:
    pr = pull_request_from_url(url)
    assert (pr.api_url, pr.comments) == (api_url, comments)


@pytest.mark.parametrize(
    "url",
    [
        "https://bitbucket.corp.example@evil.example/projects/P/repos/r/pull-requests/1",
        "https://evil.example\\@bitbucket.corp.example/projects/P/repos/r/pull-requests/1",
        "https://evil.example/x\\y/projects/P/repos/r/pull-requests/1",
        "https://github.com/acme/app/pull/3",
        "https://gitlab.com/acme/app/-/merge_requests/3",
    ],
)
def test_an_address_that_could_send_the_token_elsewhere_names_no_pull_request(url) -> None:
    assert pull_request_from_url(url) is None


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        (
            {"BITBUCKET_PR_ID": "", "CHANGE_URL": "https://github.com/acme/app/pull/3"},
            "Not a Bitbucket pull-request build",
        ),
        ({"BITBUCKET_PR_ID": ""}, "Not a Bitbucket pull-request build"),
        ({"REPOWISE_BITBUCKET_TOKEN": ""}, "REPOWISE_BITBUCKET_TOKEN is not set"),
        (
            {"BITBUCKET_PR_ID": "", "REPOWISE_BITBUCKET_PR_URL": "https://git.example/pr/3"},
            "REPOWISE_BITBUCKET_PR_URL is not a Bitbucket pull request address",
        ),
    ],
)
def test_without_a_pull_request_or_a_token_nothing_is_sent(capsys, env, expected) -> None:
    def handle(*args):
        raise AssertionError("nothing should be sent")

    with serve(handle) as (_, seen):
        post_bitbucket_comment(_rows(), env={**_cloud_env(), **env})
    said = capsys.readouterr().err.strip()
    assert expected in said and "\n" not in said and seen == []


def test_the_command_posts_with_the_flag(tmp_path) -> None:
    dc = FakeDataCenter()
    split = "mix_stderr" in inspect.signature(CliRunner.__init__).parameters
    runner = CliRunner(mix_stderr=False) if split else CliRunner()
    with serve(dc.handle) as (origin, _):
        result = runner.invoke(
            ci_summary_command,
            [str(tmp_path), "--gate", "security=0", "--bitbucket-comment"],
            env={
                "CHANGE_URL": f"{origin}/bitbucket/projects/PROJ/repos/app/pull-requests/12",
                "REPOWISE_BITBUCKET_TOKEN": "bot-token",
                "BITBUCKET_PR_ID": "",
                "GITHUB_STEP_SUMMARY": "",
                "NO_PROXY": "127.0.0.1",
            },
        )
    assert result.exit_code == 0
    assert result.stdout.strip() == "warn"
    assert result.stderr.strip().endswith("\nPosted pull-request comment 40.")
