"""``repowise ci-summary``: one summary over the gates a CI job ran.

The GitHub Action runs it after the gates. Each gate run in ``github`` format
leaves its row in ``$REPOWISE_GATE_SUMMARY_DIR``; this reads the rows back,
reconciles each with the gate's exit code, appends the verdict table to the
job summary, writes the sticky pull-request comment and prints the combined
verdict (``pass``, ``warn`` or ``fail``). Rendering is
:mod:`repowise.core.ci.summary`.

In GitLab CI, ``--gitlab-note`` posts the same comment as one merge-request
note that later pipelines edit in place (:mod:`repowise.core.forges.gitlab_api`).
In Azure Pipelines, ``--azure-thread`` does the same with one pull-request
thread (:mod:`repowise.core.forges.azure_api`), and ``--bitbucket-comment``
with one Bitbucket Cloud or Data Center comment
(:mod:`repowise.core.forges.bitbucket_api`).
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

import click

from repowise.cli.ci import append_step_summary


def _gate_exit(value: str) -> tuple[str, int]:
    name, _, code = value.partition("=")
    if not name or not code.isdigit():
        raise click.UsageError(f"--gate expects NAME=EXIT_CODE, got {value!r}")
    return name, int(code)


def _read(directory: Path, gate: str):
    """The row *gate* left, or ``None`` when it left none or an unreadable one."""
    from repowise.core.ci.summary import GateSummary

    try:
        doc = json.loads(Path(directory, f"{gate}.json").read_text(encoding="utf-8"))
        summary = GateSummary.from_dict(doc)
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return summary if summary.gate == gate else None


#: The access token that posts the merge-request note.
GITLAB_TOKEN_ENV = "REPOWISE_GITLAB_TOKEN"


def post_gitlab_note(
    rows, key: str = "", *, env: Mapping[str, str] | None = None, transport=None
) -> None:
    """Post *rows* as this pipeline's merge-request note, or edit the one an earlier
    pipeline posted. Says on stderr what it did; never raises, so the gates alone
    decide the job.
    """
    from repowise.core.ci.summary import comment_marker, render_comment
    from repowise.core.forges.gitlab_api import GitLabClient, find_note, upsert_note

    env = os.environ if env is None else env
    iid = env.get("CI_MERGE_REQUEST_IID", "")
    if not iid.isdigit():
        click.echo("Not a merge-request pipeline, so no merge-request note is posted.", err=True)
        return
    token = env.get(GITLAB_TOKEN_ENV)
    api_url, project = env.get("CI_API_V4_URL"), env.get("CI_PROJECT_ID")
    if not token or not api_url or not project:
        click.echo(
            f"No merge-request note: {GITLAB_TOKEN_ENV}, CI_API_V4_URL and CI_PROJECT_ID "
            "must all be set.",
            err=True,
        )
        return

    def run():
        with GitLabClient(api_url, token, transport=transport) as client:
            mr_iid = int(iid)
            marker = comment_marker(key)
            existing = find_note(client, project, mr_iid, marker)
            previous = existing.get("body") if existing else None
            body = render_comment(rows, previous=previous, key=key)
            note, created = upsert_note(client, project, mr_iid, body, existing=existing)
            if created:
                return _reconcile_posted_note(client, project, mr_iid, marker, note)
        return note["id"], "Updated"

    _report("merge-request note", run)


def _reconcile_posted_note(client, project: str, mr_iid: int, marker: str, note: dict):
    from repowise.core.forges.gitlab_api import GitLabError, reconcile_created_note

    note_id = note["id"]
    try:
        kept_id = reconcile_created_note(client, project, mr_iid, marker, note)["id"]
    except (GitLabError, LookupError, TypeError, AttributeError) as exc:
        click.echo(
            f"Could not clean up duplicate notes for merge-request note {note_id}. {exc}",
            err=True,
        )
        return note_id, "Posted"
    return kept_id, "Posted" if kept_id == note_id else "Updated"


#: A personal access token that posts the pull-request thread; else the
#: pipeline's ``System.AccessToken``, mapped into the step as ``SYSTEM_ACCESSTOKEN``.
AZURE_TOKEN_ENV = "REPOWISE_AZURE_TOKEN"
_AZURE_PULL_REQUEST = "SYSTEM_PULLREQUEST_PULLREQUESTID"
_AZURE_PLACE = ("SYSTEM_COLLECTIONURI", "SYSTEM_TEAMPROJECT", "BUILD_REPOSITORY_ID")


def post_azure_thread(
    rows, key: str = "", *, env: Mapping[str, str] | None = None, transport=None
) -> None:
    """Post *rows* as this pipeline's pull-request thread, or edit the one an
    earlier run posted. Says on stderr what it did; never raises, so the gates
    alone decide the job.
    """
    from repowise.core.forges.azure_api import (
        NOT_OURS,
        AzureDevOpsClient,
        edit_comment,
        post_thread,
        summary_comments,
        threads_path,
    )

    env = os.environ if env is None else env
    pull_request = env.get(_AZURE_PULL_REQUEST, "")
    # Azure Pipelines building a GitHub or Bitbucket pull request sets the same
    # variable to that host's own id.
    provider = env.get("BUILD_REPOSITORY_PROVIDER", "TfsGit")
    if not _is_number(pull_request) or provider != "TfsGit":
        click.echo(
            "Not an Azure Repos pull-request build, so no pull-request thread is posted.",
            err=True,
        )
        return
    token = env.get(AZURE_TOKEN_ENV) or env.get("SYSTEM_ACCESSTOKEN")
    collection, project, repository = (env.get(name, "") for name in _AZURE_PLACE)
    if not token or not collection or not project or not repository:
        click.echo(
            f"No pull-request thread: set {AZURE_TOKEN_ENV} or map System.AccessToken to "
            f"SYSTEM_ACCESSTOKEN, and {', '.join(_AZURE_PLACE)} must all be set.",
            err=True,
        )
        return
    _warn_plain_http(collection)

    def run():
        threads = threads_path(project, repository, int(pull_request))
        with AzureDevOpsClient(collection, token, transport=transport) as client:

            def edit(found, body):
                thread_id, comment = found
                edit_comment(client, threads, thread_id, comment["id"], body)
                return {"id": thread_id}

            answer, created = _post_with_reference_markers(
                key,
                summary_comments(client, threads, _reference_marker(key)),
                rows,
                edit=edit,
                post=lambda body: post_thread(client, threads, body),
                previous=lambda found: found[1].get("content"),
                not_ours=NOT_OURS,
            )
        return answer["id"], "Posted" if created else "Updated"

    _report("pull-request thread", run)


def _is_number(value: str) -> bool:
    """A pull request number as CI variables hold one: ASCII digits only."""
    return value.isascii() and value.isdigit() and len(value) <= 9


def _warn_plain_http(url: str) -> None:
    if url.lower().startswith("http://"):
        click.echo(
            f"Warning: {url} is plain http, so the token crosses the network unencrypted.",
            err=True,
        )


#: The token that posts the Bitbucket comment, and the account it belongs to
#: when it is an account token sent with a user name (Basic auth).
BITBUCKET_TOKEN_ENV = "REPOWISE_BITBUCKET_TOKEN"
BITBUCKET_USER_ENV = "REPOWISE_BITBUCKET_USER"
#: A pull request's web address, for a CI that is not Bitbucket Pipelines;
#: Jenkins sets ``CHANGE_URL``.
BITBUCKET_PR_URL_ENV = "REPOWISE_BITBUCKET_PR_URL"


def _bitbucket_pull_request(env: Mapping[str, str]):
    """The pull request this build is for: Bitbucket Pipelines' variables, else
    the web address in ``REPOWISE_BITBUCKET_PR_URL`` or Jenkins' ``CHANGE_URL``."""
    from repowise.core.forges.bitbucket_api import cloud_pull_request, pull_request_from_url

    number, full_name = env.get("BITBUCKET_PR_ID", ""), env.get("BITBUCKET_REPO_FULL_NAME", "")
    if _is_number(number) and full_name.count("/") == 1:
        return cloud_pull_request(full_name, int(number))
    url = env.get(BITBUCKET_PR_URL_ENV) or env.get("CHANGE_URL") or ""
    return pull_request_from_url(url) if url else None


def post_bitbucket_comment(
    rows, key: str = "", *, env: Mapping[str, str] | None = None, transport=None
) -> None:
    """Post *rows* as this build's pull-request comment on Bitbucket Cloud or Data
    Center, or edit the one an earlier build posted. Says on stderr what it did;
    never raises, so the gates alone decide the job.
    """
    from repowise.core.forges.bitbucket_api import (
        NOT_OURS,
        BitbucketClient,
        current_text,
        edit_comment,
        post_comment,
        summary_comments,
    )

    env = os.environ if env is None else env
    pr = _bitbucket_pull_request(env)
    address = env.get(BITBUCKET_PR_URL_ENV, "")
    if pr is None and address:
        click.echo(
            f"No pull-request comment: {BITBUCKET_PR_URL_ENV} is not a Bitbucket pull request "
            "address (https://HOST/projects/KEY/repos/SLUG/pull-requests/N, or "
            "https://bitbucket.org/WORKSPACE/REPO/pull-requests/N).",
            err=True,
        )
        return
    if pr is None:
        click.echo(
            "Not a Bitbucket pull-request build, so no pull-request comment is posted. "
            f"Outside Bitbucket Pipelines, set {BITBUCKET_PR_URL_ENV} to the pull request's "
            "address.",
            err=True,
        )
        return
    token = env.get(BITBUCKET_TOKEN_ENV)
    if not token:
        click.echo(f"No pull-request comment: {BITBUCKET_TOKEN_ENV} is not set.", err=True)
        return

    _warn_plain_http(pr.api_url)

    def run():
        with BitbucketClient(
            pr.api_url, token, user=env.get(BITBUCKET_USER_ENV, ""), transport=transport
        ) as client:
            marker = _reference_marker(key)
            answer, created = _post_with_reference_markers(
                key,
                summary_comments(client, pr, marker),
                rows,
                edit=lambda found, body: edit_comment(client, pr, found, body),
                post=lambda body: post_comment(client, pr, body),
                previous=lambda found: current_text(client, pr, found, marker),
                not_ours=NOT_OURS,
            )
        return answer["id"], "Posted" if created else "Updated"

    _report("pull-request comment", run)


def _reference_marker(key: str) -> str:
    from repowise.core.ci.summary import comment_marker, with_reference_markers

    return with_reference_markers(comment_marker(key)).rstrip("\n")


def _post_with_reference_markers(key, candidates, rows, *, edit, post, previous, not_ours):
    """The comment in reference-marker form, edited into the token's own one or posted."""
    from repowise.core.ci.summary import (
        from_reference_markers,
        render_comment,
        with_reference_markers,
    )
    from repowise.core.forges.rest import edit_own_or_post

    def render(earlier: str | None) -> str:
        before = from_reference_markers(earlier) if earlier is not None else None
        return with_reference_markers(render_comment(rows, previous=before, key=key))

    return edit_own_or_post(
        candidates,
        previous=previous,
        render=render,
        edit=edit,
        post=post,
        not_ours=not_ours,
    )


def _report(what: str, run) -> None:
    """Run *run* (returning the comment id and action) and say
    on stderr what happened. Never raises."""
    from repowise.core.forges.rest import ForgeApiError

    try:
        comment_id, action = run()
        comment_id = int(comment_id)  # the host's answer, printed below
    except ForgeApiError as exc:
        click.echo(f"Could not post the {what}. {exc}", err=True)
        return
    except (LookupError, TypeError, AttributeError, ValueError) as exc:
        # A proxy or a page that is not the API can answer in the wrong shape.
        click.echo(f"Could not post the {what}: unexpected answer ({exc!r}).", err=True)
        return
    click.echo(f"{action} {what} {comment_id}.", err=True)


@dataclass(frozen=True, slots=True)
class CiPoster:
    """A code host the summary comment can be posted to, behind its own flag."""

    flag: str
    help: str
    post: Callable[..., None]

    @property
    def param(self) -> str:
        return self.flag.removeprefix("--").replace("-", "_")


#: Every host ``ci-summary`` posts to, in the order of ``--help``. A new host is
#: one entry here. ``post(rows, key)`` says on stderr what it did and never raises.
CI_POSTERS = (
    CiPoster(
        "--gitlab-note",
        "In a GitLab merge-request pipeline, post the comment as one merge-request "
        f"note that later pipelines edit in place. Needs {GITLAB_TOKEN_ENV}.",
        post_gitlab_note,
    ),
    CiPoster(
        "--azure-thread",
        "In an Azure Repos pull-request build, post the comment as one pull-request "
        f"thread that later runs edit in place. Needs {AZURE_TOKEN_ENV} or SYSTEM_ACCESSTOKEN.",
        post_azure_thread,
    ),
    CiPoster(
        "--bitbucket-comment",
        "On a Bitbucket Cloud or Data Center pull request, post the comment as one "
        f"pull-request comment that later builds edit in place. Needs {BITBUCKET_TOKEN_ENV}.",
        post_bitbucket_comment,
    ),
)


def _poster_options(command):
    """One flag per :data:`CI_POSTERS` entry, passed to *command* as ``param``."""
    for poster in reversed(CI_POSTERS):  # decorators apply bottom-up
        command = click.option(poster.flag, poster.param, is_flag=True, help=poster.help)(command)
    return command


@click.command("ci-summary")
@click.argument("summary_dir", type=click.Path(file_okay=False, path_type=Path))
@click.option(
    "--gate",
    "gates",
    multiple=True,
    required=True,
    metavar="NAME=EXIT_CODE",
    help="A gate that ran and its exit code, in the order to list them.",
)
@click.option(
    "--previous",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="The comment this run replaces; findings it listed that are gone count as resolved.",
)
@click.option(
    "--comment-file",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="Write the pull-request comment here.",
)
@click.option(
    "--comment-key",
    default="",
    help="Tells this comment apart from another run's on the same pull request "
    "(the Action passes its working directory).",
)
@_poster_options
def ci_summary_command(
    summary_dir: Path,
    gates: tuple[str, ...],
    previous: Path | None,
    comment_file: Path | None,
    comment_key: str,
    **post_to: bool,
) -> None:
    """Combine the gates' results: job-summary table, PR comment, verdict on stdout."""
    from repowise.core.ci.summary import (
        combined_verdict,
        render_comment,
        render_job_summary,
        with_exit_code,
    )

    ran = [_gate_exit(g) for g in gates]
    rows = [with_exit_code(_read(summary_dir, name), name, code) for name, code in ran]
    append_step_summary(render_job_summary(rows))
    if comment_file is not None:
        earlier = None
        if previous is not None:
            try:
                earlier = previous.read_text(encoding="utf-8")
            except OSError:
                earlier = None
        body = render_comment(rows, previous=earlier, key=comment_key)
        comment_file.write_text(body, encoding="utf-8")
    for poster in CI_POSTERS:
        if post_to[poster.param]:
            poster.post(rows, comment_key)
    click.echo(combined_verdict(rows))
