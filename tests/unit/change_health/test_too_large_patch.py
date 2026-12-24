"""A change over the file ceiling is refused before git writes its patch."""

from __future__ import annotations

import pytest

from repowise.core.analysis import changed_lines as lines_mod
from repowise.core.analysis import git_cli
from repowise.core.analysis.change_health import service as service_mod
from repowise.core.analysis.change_health import sources
from repowise.core.analysis.change_health.service import ChangeHealthDeltaService, DeltaRequest
from repowise.server.mcp_server import tool_change_risk as tool

CEILING = 3


@pytest.fixture
def patch_reads(monkeypatch):
    """The git calls that asked for a patch, with the ceiling lowered to three files."""
    seen: list[list[str]] = []
    real = git_cli.run_git

    def run(args, *rest, **kwargs):
        if "--unified=0" in args:
            seen.append(list(args))
        return real(args, *rest, **kwargs)

    monkeypatch.setattr(git_cli, "run_git", run)
    monkeypatch.setattr(sources, "run_git", run)
    monkeypatch.setattr(service_mod, "MAX_CHANGED_FILES", CEILING)
    return seen


def _repo(make_repo, count: int, *, commit: bool = True):
    repo = make_repo("wide")
    repo.commit("base", {f"src/m{i}.py": "a = 1\n" for i in range(count)})
    changed = {f"src/m{i}.py": "a = 2\n" for i in range(count)}
    if commit:
        repo.commit("wide", changed)
    else:
        for path, content in changed.items():
            repo.write(path, content)
    return repo


@pytest.mark.parametrize("revspec", ["HEAD", "HEAD~1..HEAD", None])
def test_health_comparison_never_reads_the_patch(make_repo, patch_reads, revspec):
    repo = _repo(make_repo, CEILING + 1, commit=revspec is not None)

    delta = ChangeHealthDeltaService(repo_path=str(repo.path)).compare(
        DeltaRequest(str(repo.path), revspec)
    )

    assert patch_reads == []
    assert delta.scope.eligible == CEILING + 1
    assert "4 health-scored files of 4 changed exceed the 3-file ceiling" in delta.explanation


def test_health_comparison_counts_with_the_request_filters(make_repo, patch_reads):
    repo = _repo(make_repo, CEILING + 1)
    request = DeltaRequest(str(repo.path), "HEAD", exclude_patterns=("src/m0.py",))

    delta = ChangeHealthDeltaService(repo_path=str(repo.path)).compare(request)

    assert len(patch_reads) == 1
    assert delta.scope.eligible == CEILING
    assert delta.scope.analyzed == CEILING


@pytest.mark.parametrize("working_tree", [False, True])
def test_change_set_lists_every_path_without_the_patch(make_repo, patch_reads, working_tree):
    repo = _repo(make_repo, CEILING, commit=not working_tree)
    if working_tree:
        repo.write("src/new.py", "b = 1\n")
    revspec = None if working_tree else "HEAD"
    limit = CEILING if working_tree else CEILING - 1

    wide = lines_mod.change_set(str(repo.path), revspec, working_tree=working_tree, max_files=limit)
    assert patch_reads == []

    whole = lines_mod.change_set(str(repo.path), revspec, working_tree=working_tree)
    assert patch_reads
    assert (set(wide.files), wide.deleted, wide.added) == (
        set(whole.files),
        whole.deleted,
        whole.added,
    )


@pytest.mark.parametrize("working_tree", [False, True])
def test_changed_lines_stop_at_the_ceiling(make_repo, patch_reads, working_tree):
    repo = _repo(make_repo, CEILING, commit=not working_tree)
    revspec = None if working_tree else "HEAD"

    def read(limit, **kwargs):
        return lines_mod.changed_lines(
            str(repo.path), revspec, working_tree=working_tree, max_files=limit, **kwargs
        )

    with pytest.raises(lines_mod.ChangeTooLargeError, match="3 changed files exceed the 2-file"):
        read(CEILING - 1)
    assert patch_reads == []
    assert read(CEILING) == lines_mod.changed_lines(
        str(repo.path), revspec, working_tree=working_tree
    )
    # Only the files the caller counts weigh against the ceiling.
    assert len(read(CEILING - 1, counts=lambda p: p != "src/m0.py")[0]) == CEILING


@pytest.mark.asyncio
async def test_change_risk_names_the_ceiling_for_unread_lines(make_repo, patch_reads):
    repo = _repo(make_repo, CEILING + 1)

    changed, error = await tool._changed_in_scope(str(repo.path), "HEAD", (), ())

    assert (changed, patch_reads) == ({}, [])
    assert error == (
        "too_large",
        "Changed lines were not read: 4 changed files exceed the 3-file ceiling.",
    )
    changed, error = await tool._changed_in_scope(str(repo.path), "HEAD", (), ("src/m0.py",))
    assert (len(changed), error) == (CEILING, None)
