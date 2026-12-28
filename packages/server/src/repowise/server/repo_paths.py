"""Caller-supplied file paths, reduced to the repo-relative form the stores key on.

Shared by every surface that matches a path by exact string equality: the MCP
risk and symbol tools and the code-health routes.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any


def repo_relative_path(path: str, repo_root: str) -> str | None:
    """*path* relative to *repo_root* in POSIX form, or None when it lies outside.

    A relative *path* resolves against the repo root, not the process cwd: the
    MCP server's cwd is not the repo, so a relative path that happens to exist
    there could resolve somewhere unrelated.
    """
    root_path = Path(repo_root).resolve()
    try:
        candidate = Path(path)
        resolved = (candidate if candidate.is_absolute() else root_path / candidate).resolve()
        return resolved.relative_to(root_path).as_posix()
    except (OSError, ValueError):
        # Resolution can fail for malformed paths; relative_to() rejects a
        # path outside the repository.
        return None


def normalize_target_path(target: str, repo_root: str | None = None) -> str:
    """Normalize a caller-supplied file path to the POSIX-relative form stored
    in ``git_metadata.file_path``.

    ``get_risk`` matches ``file_path`` by exact string equality, but callers
    reach it through git tools, shell completion, or editors that hand over a
    backslash form (Windows), a leading ``./``, an absolute path, or a trailing
    separator. Any of those makes the row lookup miss, and ``_assess_one_target``
    then reports the indistinguishable ``no git metadata available`` card
    (hotspot_score=0, primary_owner=None, empty co_change_partners) even though
    the row exists — issue #1279. Normalizing the caller's side closes that gap.
    """
    normalized = target.replace("\\", "/")
    # Make a repo-absolute path (``/abs/repo/src/x.py``) relative to the repo
    # root when we know it. Uses a prefix check on the normalized forms, so a
    # path that is already repo-relative is left untouched.
    if repo_root:
        normalized = repo_relative_path(normalized, repo_root) or normalized
    # Strip a leading cwd-relative prefix and any leading slash left over.
    # A prefix strip, not lstrip: lstrip takes a character set, so it would
    # eat every leading dot (``.github/...`` -> ``github/...``).
    if normalized.startswith("./"):
        normalized = normalized[2:]
    normalized = normalized.lstrip("/")
    # Collapse duplicate slashes and any trailing separator.
    parts = [p for p in normalized.split("/") if p]
    return "/".join(parts)


def stored_target(target: str, repo_root: str | None) -> str:
    """*target*, a path or ``path::Name``, with its path in the form the stores key on.

    A path outside *repo_root* and every target already in that form come back as given,
    so a name, a directory's trailing slash and a miss read as the caller wrote them.
    """
    path, sep, name = target.partition("::")
    posix = path.replace("\\", "/")
    if posix.startswith("/") or Path(path).is_absolute():
        stored = repo_relative_path(posix, repo_root) if repo_root else None
    elif posix != path or path.startswith("./"):
        stored = normalize_target_path(path, repo_root)
    else:
        return target
    # The root itself has no stored path.
    return target if stored in (None, "", ".") else f"{stored}{sep}{name}"


def missing_path_hint(repo_root: str | None, path: str) -> dict[str, Any]:
    """Why a ``no_such_path`` target is absent from *repo_root*, when git can say.

    ``moved_to``/``removed_by_commit`` when the served branch renamed or removed
    it (#2633). Otherwise, when another local branch has it (a worktree's
    branch, typically), ``on_branch`` and a ``note`` naming the checkout and
    commit that were read, so the miss does not read as a typo.
    """
    from repowise.core.git_head import read_head_commit
    from repowise.core.git_refs import branch_with_path, find_path_removal

    if not repo_root:
        return {}
    try:
        if (Path(repo_root) / path).exists():
            return {}  # there, only not indexed: git would name a file once deleted under it
        removal = find_path_removal(repo_root, path)
        if removal is not None:
            return {"removed_by_commit": removal.commit, "moved_to": removal.moved_to}
        branch = branch_with_path(repo_root, path)
    except (OSError, ValueError):
        return {}
    if branch is None:
        return {}
    head = (read_head_commit(repo_root) or "")[:12] or "its HEAD"
    return {
        "on_branch": branch,
        "note": (
            f"Not in the served checkout {repo_root} at {head}; branch {branch} has it. "
            "Only the served checkout is indexed."
        ),
    }
