"""The Azure DevOps thread poster and ``ci-summary --azure-thread``.

A local server plays Azure DevOps Server under a ``/tfs/DefaultCollection``
path, with the rule the real one enforces: only a comment's author may edit
it. The thread list in ``fixtures/azure_api/threads.json`` follows the shape
Azure DevOps documents for a pull request's threads (system threads, replies,
deleted threads, another directory's comment).
"""

from __future__ import annotations

import base64
import inspect
import json
from pathlib import Path

import httpx
import pytest
from click.testing import CliRunner

from repowise.cli.commands.ci_summary_cmd import ci_summary_command, post_azure_thread
from repowise.core.ci.summary import (
    GateSummary,
    comment_marker,
    from_reference_markers,
    render_comment,
    with_exit_code,
    with_reference_markers,
)
from repowise.core.forges import rest
from repowise.core.forges.azure_api import AzureDevOpsClient, summary_comments, threads_path
from tests.unit.core._forge_server import serve

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"
THREADS = json.loads((FIXTURES / "azure_api" / "threads.json").read_text(encoding="utf-8"))
GITLAB = json.loads((FIXTURES / "gitlab_api" / "notes.json").read_text(encoding="utf-8"))
GATES = ("doc-drift", "security", "health")
TOKENS = {"build-token": "build-service", "pat-dana": "dana"}
PREFIX = "/tfs/DefaultCollection/Fabrikam%20Fiber/_apis/git/repositories/repo-guid/pullRequests/7/threads"


@pytest.fixture(autouse=True)
def no_waits(monkeypatch) -> None:
    monkeypatch.setattr(rest.time, "sleep", lambda _s: None)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")


def _rows(key: str = "rows", codes: dict[str, int] | None = None) -> list[GateSummary]:
    codes = codes or {}
    return [
        with_exit_code(GateSummary.from_dict(GITLAB[key][g]), g, codes.get(g, 0)) for g in GATES
    ]


class FakeAzure:
    """Threads on one pull request, with author-only edits."""

    def __init__(self) -> None:
        self.threads: list[dict] = []

    def user(self, headers: dict[str, str]) -> str | None:
        scheme, _, value = headers.get("Authorization", "").partition(" ")
        if scheme != "Basic":
            return None
        token = base64.b64decode(value).decode().partition(":")[2]
        return TOKENS.get(token)

    def handle(self, method, path, query, headers, body):
        who = self.user(headers)
        if who is None:  # Azure's answer to a refused token: a sign-in page
            return 203, "<html>Sign in to your account</html>", {}
        if query.get("api-version") != ["5.0"] or not path.startswith(PREFIX):
            return 404, {"message": "TF400898: not found"}, {}
        rest_of = path[len(PREFIX) :].strip("/").split("/")
        if method == "GET" and rest_of == [""]:
            return 200, {"count": len(self.threads), "value": self.threads}, {}
        if method == "POST" and rest_of == [""]:
            first = {**body["comments"][0], "id": 1, "author": {"id": who}}
            thread = {"id": len(self.threads) + 1, "comments": [first], "status": body["status"]}
            self.threads.append(thread)
            return 200, thread, {}
        if method == "PATCH" and len(rest_of) == 3 and rest_of[1] == "comments":
            thread = next(t for t in self.threads if t["id"] == int(rest_of[0]))
            comment = next(c for c in thread["comments"] if c["id"] == int(rest_of[2]))
            if comment["author"]["id"] != who:
                return 403, {"message": "TF401181: You can only edit your own comments."}, {}
            comment["content"] = body["content"]
            return 200, comment, {}
        return 405, {"message": "unexpected"}, {}


def _env(origin: str, **extra: str) -> dict[str, str]:
    return {
        "SYSTEM_COLLECTIONURI": f"{origin}/tfs/DefaultCollection/",
        "SYSTEM_TEAMPROJECT": "Fabrikam Fiber",
        "BUILD_REPOSITORY_ID": "repo-guid",
        "BUILD_REPOSITORY_PROVIDER": "TfsGit",
        "SYSTEM_PULLREQUEST_PULLREQUESTID": "7",
        "SYSTEM_ACCESSTOKEN": "build-token",
        **extra,
    }


def _post(azure: FakeAzure, rows, capsys, **env: str) -> tuple[str, list]:
    with serve(azure.handle) as (origin, seen):
        post_azure_thread(rows, env=_env(origin, **env))
    # The local server is plain http, which the poster warns about first.
    said = capsys.readouterr().err.strip().split("\n")
    return "\n".join(line for line in said if not line.startswith("Warning: ")), seen


def test_the_first_run_posts_one_closed_thread_with_hidden_markers(capsys) -> None:
    azure = FakeAzure()
    said, seen = _post(azure, _rows(), capsys)
    assert said == "Posted pull-request thread 1."
    assert seen == [("GET", PREFIX), ("POST", PREFIX)]
    (thread,) = azure.threads
    assert thread["status"] == 4  # closed: a comment-resolution policy never waits on it
    body = thread["comments"][0]["content"]
    assert body.startswith("[//]: # (repowise-ci-summary)\n### Repowise gates: pass")
    assert "<!--" not in body


def test_later_runs_edit_the_thread_and_count_what_a_push_resolved(capsys) -> None:
    azure = FakeAzure()
    _post(azure, _rows(), capsys)
    said, seen = _post(azure, _rows("finding_rows", {"security": 1}), capsys)
    assert said == "Updated pull-request thread 1."
    assert seen[-1] == ("PATCH", f"{PREFIX}/1/comments/1")
    body = azure.threads[0]["comments"][0]["content"]
    assert "### Repowise gates: fail" in body and "eval_call (high)" in body
    assert "\n\n[//]: # (repowise-fingerprint:v1:security:" in body
    assert "<!--" not in body

    said, _ = _post(azure, _rows(), capsys)
    assert said == "Updated pull-request thread 1."
    assert "Resolved since the last run: 1 finding." in azure.threads[0]["comments"][0]["content"]
    assert len(azure.threads) == 1


def test_a_thread_someone_else_started_with_the_marker_is_left_alone(capsys) -> None:
    azure = FakeAzure()
    _post(azure, _rows(), capsys, SYSTEM_ACCESSTOKEN="pat-dana")  # Dana posts first
    said, _ = _post(azure, _rows(), capsys)
    assert said == "Posted pull-request thread 2."
    said, seen = _post(azure, _rows(), capsys)
    assert said == "Updated pull-request thread 2."
    assert [s[0] for s in seen] == ["GET", "PATCH", "PATCH"]  # Dana's refused, then ours
    assert azure.threads[0]["comments"][0]["author"]["id"] == "dana"


def test_a_personal_access_token_wins_over_the_pipeline_token(capsys) -> None:
    azure = FakeAzure()
    _post(azure, _rows(), capsys, REPOWISE_AZURE_TOKEN="pat-dana")
    assert azure.threads[0]["comments"][0]["author"]["id"] == "dana"


def test_a_refused_token_says_to_check_it(capsys) -> None:
    said, seen = _post(FakeAzure(), _rows(), capsys, SYSTEM_ACCESSTOKEN="expired")
    assert said.startswith("Could not post the pull-request thread.")
    assert "sign-in page" in said and "expired" not in said
    assert len(seen) == 1


def test_a_wrong_project_says_what_to_check(capsys) -> None:
    said, _ = _post(FakeAzure(), _rows(), capsys, SYSTEM_TEAMPROJECT="Other")
    assert "Azure DevOps found nothing at Other/_apis/git/repositories/repo-guid" in said


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({"SYSTEM_PULLREQUEST_PULLREQUESTID": ""}, "Not an Azure Repos pull-request build"),
        ({"BUILD_REPOSITORY_PROVIDER": "GitHub"}, "Not an Azure Repos pull-request build"),
        ({"SYSTEM_ACCESSTOKEN": ""}, "map System.AccessToken to SYSTEM_ACCESSTOKEN"),
        ({"BUILD_REPOSITORY_ID": ""}, "BUILD_REPOSITORY_ID must all be set"),
    ],
)
def test_without_a_pull_request_or_a_token_nothing_is_sent(capsys, env, expected) -> None:
    said, seen = _post(FakeAzure(), _rows(), capsys, **env)
    assert expected in said and "\n" not in said
    assert seen == []


def test_a_redirect_is_not_followed_with_the_token(capsys) -> None:
    def handle(method, path, query, headers, body):
        return 302, {}, {"Location": "https://elsewhere.example/steal"}

    with serve(handle) as (origin, seen):
        post_azure_thread(_rows(), env=_env(origin))
    said = capsys.readouterr().err
    assert "Could not post the pull-request thread." in said and "302" in said
    assert len(seen) == 1


# -- parsing a documented thread list -------------------------------------------


def test_only_live_threads_opening_with_this_marker_are_candidates() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=THREADS)

    with AzureDevOpsClient(
        "https://dev.azure.com/fabrikam", "t", transport=httpx.MockTransport(handler)
    ) as client:
        path = threads_path("Fabrikam", "repo", 7)
        plain = [t for t, _ in summary_comments(client, path, "[//]: # (repowise-ci-summary)")]
        keyed = [
            t
            for t, _ in summary_comments(client, path, "[//]: # (repowise-ci-summary:services/api)")
        ]
    # 1 is a system thread, 3 is deleted; 2 and 5 both open with the marker,
    # and the poster lets Azure's author-only edit decide between them.
    assert plain == [2, 5]
    assert keyed == [4]


def test_an_answer_that_is_not_a_thread_list_is_an_error(capsys) -> None:
    def handle(method, path, query, headers, body):
        return 200, ["not", "threads"], {}

    with serve(handle) as (origin, _):
        post_azure_thread(_rows(), env=_env(origin))
    assert "was not a thread list" in capsys.readouterr().err


# -- reference markers ------------------------------------------------------------


def test_reference_markers_round_trip_and_keep_fingerprints() -> None:
    rows = _rows("finding_rows", {"security": 1})
    body = render_comment(rows, key="services/api")
    moved = with_reference_markers(body)
    assert moved.startswith(with_reference_markers(comment_marker("services/api")).rstrip())
    assert "<!--" not in moved
    # Every hidden marker is back where a reader of the earlier comment looks.
    assert from_reference_markers(moved).startswith(comment_marker("services/api"))
    again = render_comment(_rows(), previous=from_reference_markers(moved), key="services/api")
    assert "Resolved since the last run: 1 finding." in again


def test_the_command_posts_with_the_flag(tmp_path) -> None:
    azure = FakeAzure()
    split = "mix_stderr" in inspect.signature(CliRunner.__init__).parameters
    runner = CliRunner(mix_stderr=False) if split else CliRunner()
    with serve(azure.handle) as (origin, _):
        result = runner.invoke(
            ci_summary_command,
            [str(tmp_path), "--gate", "security=0", "--azure-thread"],
            env={**_env(origin), "GITHUB_STEP_SUMMARY": "", "NO_PROXY": "127.0.0.1"},
        )
    assert result.exit_code == 0
    assert result.stdout.strip() == "warn"
    assert result.stderr.strip().endswith("\nPosted pull-request thread 1.")


def test_an_edit_refused_for_another_reason_never_posts_a_second_comment() -> None:
    posted: list[str] = []

    def edit(found, body):
        raise rest.ForgeApiError("rejected the token", 401)

    with pytest.raises(rest.ForgeApiError):
        rest.edit_own_or_post(
            ["ours"], previous=lambda c: c, render=lambda p: "body", edit=edit, post=posted.append
        )
    assert posted == []


def test_a_host_echoing_the_request_never_puts_the_token_in_a_message(capsys) -> None:
    def handle(method, path, query, headers, body):
        return 502, {"message": f"bad gateway for {headers.get('Authorization')}"}, {}

    with serve(handle) as (origin, _):
        post_azure_thread(_rows(), env=_env(origin))
    said = capsys.readouterr().err
    encoded = base64.b64encode(b":build-token").decode()
    assert "answered 502" in said and "***" in said
    assert encoded not in said and "build-token" not in said


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({"SYSTEM_COLLECTIONURI": "https://tfs.corp.example:port/tfs/"}, "is not valid"),
        ({"SYSTEM_TEAMPROJECT": ".."}, "is not a project and repository"),
    ],
)
def test_a_url_that_cannot_be_used_is_reported_not_raised(capsys, env, expected) -> None:
    post_azure_thread(_rows(), env={**_env("https://x.example"), **env})
    said = capsys.readouterr().err
    assert said.startswith("Could not post the pull-request thread") and expected in said


def test_a_plain_http_collection_is_warned_about(capsys) -> None:
    azure = FakeAzure()
    with serve(azure.handle) as (origin, _):
        post_azure_thread(_rows(), env=_env(origin))
    said = capsys.readouterr().err.strip()
    assert said.startswith("Warning: http://127.0.0.1:") and "unencrypted" in said
    assert said.endswith("Posted pull-request thread 1.")
