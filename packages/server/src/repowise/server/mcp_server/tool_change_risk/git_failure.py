"""Name why git could not read a change, and what the caller should pass instead.

Runs only after a score has failed, so the happy path pays nothing. Each check
is one cheap git call, asked in the order that tells the states apart: git
refusing the repository, no repository at all, no commits yet, then a revision
that names no commit.
"""

from __future__ import annotations

from typing import Any

from repowise.core import git_refs
from repowise.core.analysis.change_risk.features import split_revspec

#: The forms a revspec takes, said once wherever a revspec is refused.
REVSPEC_FORMS = "Pass a commit sha, a ref, or a base..head range."

#: git's stderr for a revision that does not resolve. English only: under a
#: localized git the revision checks below still name it.
_BAD_REVISION = ("unknown revision", "bad revision", "invalid revision", "bad object")


def first_message(stderr: str) -> str:
    """git's first ``fatal:`` or ``error:`` line, else its first line.

    git follows some failures with its whole usage text (``git diff`` outside
    a repository prints thousands of characters of it); the first message line
    is what the caller can act on.
    """
    lines = [line.strip() for line in stderr.splitlines() if line.strip()]
    for line in lines:
        if line.startswith(("fatal:", "error:")):
            return line
    return lines[0] if lines else ""


def diagnose(repo_path: str, revspec: str | None, stderr: str, fallback: str) -> dict[str, Any]:
    """The reply for a failed read, its error reason noted; not an error for a fresh repository.

    *fallback* is the failure's own text, used when git wrote nothing.
    """
    from repowise.server.mcp_server._savings.interaction import error_reply

    label = revspec or "HEAD"
    detail = first_message(stderr) or fallback
    if "safe.directory" in stderr:
        return error_reply(
            "git_unavailable",
            {
                "error": f"git refuses to read {repo_path}: {detail}",
                "remedy": f'Mark it safe: git config --global --add safe.directory "{repo_path}"',
            },
        )
    if not git_refs.toplevel(repo_path):
        return error_reply(
            "no_repository",
            {
                "error": f"{repo_path} is not inside a git repository, so there is no change to read.",
                "remedy": "Start the server from a git checkout, or pass repo= naming one.",
            },
        )
    if not git_refs.resolve(repo_path, "HEAD"):
        if revspec is None:
            # A fresh repository is a state, not a failure: nothing is committed
            # to compare against yet.
            return {
                "ref": label,
                "status": "nothing_to_score",
                "warning": (
                    "The repository has no commits yet, so there is no change to compare. "
                    "Commit once, then call again."
                ),
            }
        return error_reply(
            "invalid_args",
            {
                "error": f"Could not read change {label!r}: the repository has no commits yet.",
                "remedy": "Commit once, then call again.",
            },
        )
    missing = [r for r in _revisions(revspec) if not git_refs.resolve(repo_path, r)]
    if missing:
        return error_reply(
            "invalid_args",
            {
                "error": f"Could not read change {label!r}: {missing[0]!r} names no commit here.",
                "remedy": _revision_remedy(repo_path),
            },
        )
    bad_revision = any(marker in stderr for marker in _BAD_REVISION)
    return error_reply(
        "invalid_args" if bad_revision else "git_unavailable",
        {"error": f"Could not read change {label!r}: {detail}"},
    )


def _revisions(revspec: str | None) -> list[str]:
    """The revisions *revspec* names: both sides of a range, else itself; none for ``None``."""
    if not revspec:
        return []
    parts = split_revspec(revspec)
    return [revspec] if parts is None else [parts[0], parts[2]]


def _revision_remedy(repo_path: str) -> str:
    """The revspec forms, the base a branch change most likely starts from, and a shallow clone's cut."""
    remedy = REVSPEC_FORMS
    base = git_refs.default_base(repo_path)
    # On the trunk itself, trunk...HEAD is an empty change: the last commit is the answer.
    if base != "HEAD" and base.removeprefix("origin/") != git_refs.current_branch(repo_path):
        remedy += f" This branch's change: revspec='{base}...HEAD'."
    remedy += " The last commit: revspec='HEAD'. Uncommitted work: omit revspec."
    if git_refs.is_shallow(repo_path):
        remedy += " This clone is shallow, so older commits are absent: git fetch --deepen=50."
    return remedy
