"""Change-feature extraction for just-in-time (commit/PR-level) risk.

Computes Kamei-style change metrics from a git diff — the size, diffusion and
authorship of a *change*, not the size of any one file — so the resulting risk
signal sidesteps the file-size confound that dominates the file-level health
score and is directly useful as a pre-merge gate.

Pure ``git`` subprocess walking (no new dependency, deterministic). The runtime
scores a *live* diff and never blames: SZZ labelling lives entirely in the
offline calibration. Two entry points:

* :func:`extract_commit_features` — features of a single commit.
* :func:`extract_range_features` — features of a ``base..head`` range scored as
  one cumulative change (the "score this PR" case).
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import PurePosixPath

from ...changelist import without_changelist_number
from ...code_origin import path_origin
from ...ingestion.git_indexer.fix_rule import is_typed_fix_commit
from ...ingestion.git_indexer.records import _rename_sides
from ...ingestion.traverser import is_candidate_source_path
from ...owned_paths import MANAGED_FILES
from ...support_paths import DOC_EXTENSIONS
from ..changed_lines import untracked_diffs

# All but path_filter are re-exported: callers across the package import them from here.
from ..git_cli import (  # noqa: F401
    GIT_TIMEOUT_SECONDS,
    _git,
    generated_worktree_paths,
    path_filter,
    run_git,
    split_revspec,
)

#: ``ChangeFeatures.ref`` for a score of the uncommitted change. Not a revspec —
#: it names the unit scored, in the same slot a sha or ``base..head`` occupies.
WORKING_TREE_REF = "working tree"


@dataclass
class ChangeFeatures:
    """Kamei change metrics for one change (a commit or a base..head range)."""

    la: int  # lines added
    ld: int  # lines deleted
    nf: int  # files touched
    nd: int  # distinct directories touched
    ns: int  # distinct top-level subsystems touched
    entropy: float  # Shannon entropy of the per-file churn distribution
    # Author's prior commit count (experience). ``None`` = unknown (e.g. a
    # diff-only caller with no git history); the scorer treats unknown as a
    # neutral, no-push feature rather than imputing inexperience.
    exp: int | None
    # Informational only (NOT model features) — surfaced in the breakdown.
    is_fix: bool = False
    author: str = ""
    subject: str = ""
    ref: str = ""  # the commit sha or "base..head" range scored
    # ``(path, churn)`` per counted file, from the same walk the counts above
    # come from. Carried so fix-history attribution costs no extra git call.
    # Empty when the vector was rebuilt from stored metrics, which keep no paths.
    file_churn: tuple[tuple[str, int], ...] = ()
    # ``(kind, lines)`` the size above leaves out (:func:`line_share`), so a
    # README-only commit that reads "+0 -0" says why. Informational, not a feature.
    lines_set_aside: tuple[tuple[str, int], ...] = ()


def revspec_head(revspec: str | None) -> str:
    """The revision a change ends at: a range's head, else the revision itself."""
    parts = split_revspec(revspec) if revspec else None
    return parts[2] if parts else revspec or "HEAD"


#: The share of a file's changed lines the diff size counts, by where the file
#: comes from (:mod:`repowise.core.code_origin`). The model ranks diff size, and
#: a README rewrite, a lockfile bump or a rebuilt docs site is size that ships
#: nothing: ranked in full it put such commits above real feature work. Test
#: lines count a quarter: a test change is code, but not code that ships.
#: Prose docs, generated files (lockfiles too), vendored copies, docs examples
#: and data count nothing. The files still count toward ``nf``/``nd``/``ns``, so
#: a docs-only commit is a scored change of size zero, not "nothing to score".
#: The live target and the baseline it ranks against read this one rule, so a
#: rank stays like-with-like. Stored commit rows keep raw sizes (a ceiling: a
#: stored score still counts every line, until the rows carry counted columns).
_ORIGIN_LINE_SHARE: dict[str, float] = {
    "production": 1.0,
    "build": 1.0,
    "tooling": 1.0,
    "test": 0.25,
}

#: Prose, by suffix, wherever it sits: ``code_origin`` judges code and calls a
#: root README production. ``.txt`` stays out: ``requirements.txt`` and
#: ``CMakeLists.txt`` are build inputs.
_PROSE_SUFFIXES = (DOC_EXTENSIONS - {".txt"}) | {".markdown"}


def line_share(path: str) -> tuple[float, str | None]:
    """``(share, kind)``: the share of *path*'s changed lines the diff size counts.

    *kind* names why lines were left out (``docs``, ``test``, ``generated``,
    ``vendored``, ``docs_example``, ``data``), ``None`` when all count.
    """
    # A moved file is judged where it lands: ``{src => tests}/foo.py``.
    path = _rename_sides(path)[1] or path
    if PurePosixPath(path).suffix.lower() in _PROSE_SUFFIXES:
        return 0.0, "docs"
    origin = path_origin(path)
    share = _ORIGIN_LINE_SHARE.get(origin, 0.0)
    return share, None if share == 1.0 else origin


def _accumulate(
    changes: Iterable[tuple[str, int, int]], *, by_origin: bool = True
) -> tuple[int, int, int, set[str], set[str], list[float], list[tuple[str, int]], dict[str, int]]:
    """Totals over ``(path, additions, deletions)`` rows, lines counted by origin.

    Shares add up unrounded and round once per change, so ten one-line test
    edits count as the 2.5 lines they are, not as zero. ``files`` keeps each
    file's raw churn: fix-history attribution weighs a file by how much of it
    changed, which is not the size question.
    """
    la = ld = 0.0
    nf = 0
    dirs: set[str] = set()
    subs: set[str] = set()
    per_file: list[float] = []
    files: list[tuple[str, int]] = []
    set_aside: dict[str, float] = {}
    for path, additions, deletions in changes:
        a = max(int(additions or 0), 0)
        d = max(int(deletions or 0), 0)
        share, kind = line_share(path) if by_origin else (1.0, None)
        la += a * share
        ld += d * share
        nf += 1
        if kind is not None and a + d:
            set_aside[kind] = set_aside.get(kind, 0.0) + (a + d) * (1.0 - share)
        if (a + d) * share:
            per_file.append((a + d) * share)
        if a + d:
            files.append((path, a + d))
        segs = path.split("/")
        dirs.add("/".join(segs[:-1]))
        subs.add(segs[0])
    # Floored, so counted and set-aside lines never add up past the diff.
    # (The epsilon keeps 7.4999... from float sums at 7.5's floor.)
    floored = {kind: int(lines + 1e-9) for kind, lines in set_aside.items()}
    aside = {kind: lines for kind, lines in floored.items() if lines}
    return round(la), round(ld), nf, dirs, subs, per_file, files, aside


def _numstat_changes(numstat: str, counts: Callable[[str], bool]) -> list[tuple[str, int, int]]:
    """``git --numstat`` rows as ``(path, additions, deletions)``; binary counts 0."""
    changes: list[tuple[str, int, int]] = []
    for row in numstat.strip().split("\n"):
        parts = row.split("\t")
        if len(parts) != 3:
            continue
        a_raw, d_raw, path = parts
        if not counts(path):
            continue
        changes.append(
            (path, int(a_raw) if a_raw.isdigit() else 0, int(d_raw) if d_raw.isdigit() else 0)
        )
    return changes


def _entropy(per_file: list[float]) -> float:
    """Shannon entropy of the per-file churn distribution (diffusion)."""
    total = sum(per_file)
    if total <= 0 or len(per_file) < 2:
        return 0.0
    return -sum((p / total) * math.log2(p / total) for p in per_file if p > 0)


def _author_experience(repo_path: str, author: str, upto_ref: str) -> int | None:
    """Author's prior commit count reachable from *upto_ref*, or ``None``.

    ``None`` means *unknown*, which the scorer treats as a neutral no-push
    feature. Never ``0`` on failure: a real zero is a first-ever commit and the
    model reads it as a risk-raising signal, so imputing it for a lookup that
    merely failed would silently penalize the change.
    """
    if not author:
        return None
    # check=False: --author is a regex, so a name with metacharacters can make
    # git error.
    out = _git(
        ["rev-list", "--count", "--author", author, "--no-merges", upto_ref],
        repo_path,
        check=False,
    ).strip()
    try:
        return int(out)
    except ValueError:
        return None


def features_from_file_changes(
    changes: Iterable[tuple[str, int, int]],
    *,
    exp: int | None = None,
    is_fix: bool = False,
    author: str = "",
    subject: str = "",
    ref: str = "",
    by_origin: bool = False,
) -> ChangeFeatures:
    """Build :class:`ChangeFeatures` from a list of ``(path, additions, deletions)``.

    The diff-only entry point — for callers that already have a change's file
    list (e.g. a GitHub PR's ``files`` payload) and no local git checkout to
    walk. *exp* (author experience) cannot be derived from a diff, so the caller
    supplies it; leave it ``None`` when unknown (the scorer then treats it as a
    neutral feature rather than imputing inexperience).

    *by_origin* counts lines by :func:`line_share`, as every live score and its
    baseline do. Off, every line counts: the stored commit rows keep raw sizes,
    since their columns are shown as lines and re-scored as they are.
    """
    la, ld, nf, dirs, subs, per_file, files, set_aside = _accumulate(changes, by_origin=by_origin)
    return ChangeFeatures(
        la=la,
        ld=ld,
        nf=nf,
        nd=len(dirs),
        ns=len(subs),
        entropy=_entropy(per_file),
        exp=exp,
        is_fix=is_fix,
        author=author,
        subject=subject,
        ref=ref,
        file_churn=tuple(files),
        lines_set_aside=tuple(sorted(set_aside.items())),
    )


def change_features_from_stored(
    *,
    la: int,
    ld: int,
    nf: int,
    nd: int,
    ns: int,
    entropy: float,
    exp: int | None,
    is_fix: bool = False,
    author: str = "",
    subject: str = "",
    ref: str = "",
) -> ChangeFeatures:
    """Rebuild a feature vector from already-computed (persisted) metrics.

    The model ships its constants and is deterministic, so re-scoring these
    reproduces the score that was stored alongside them. Used wherever a commit
    has to be re-scored without its diff: the API's per-driver breakdown and the
    update pass that repairs a stale ``exp``. Shared so both build the vector the
    same way — a field that drifted between them would make the re-scored
    breakdown disagree with the stored score.
    """
    return ChangeFeatures(
        la=la or 0,
        ld=ld or 0,
        nf=nf or 0,
        nd=nd or 0,
        ns=ns or 0,
        entropy=entropy or 0.0,
        exp=exp,
        is_fix=bool(is_fix),
        author=author or "",
        subject=subject or "",
        ref=ref or "",
    )


def working_tree_is_dirty(repo_path: str) -> bool:
    """Whether the checkout holds staged, unstaged or untracked changes.

    The repo's own ``.repowise/`` does not count: it is repowise's state, never
    a change to the code, and a fresh ``init`` leaves it untracked. Nor does a
    managed file (CLAUDE.md, ``.vscode/mcp.json``) whose change is only
    repowise's block or entry: ``init`` writes those too.
    """
    return dirty_worktree(repo_path) is not None


def dirty_worktree(repo_path: str) -> tuple[str, ...] | None:
    """:func:`working_tree_is_dirty`, answered with the managed files it left out.

    ``None`` for a clean tree, else the :func:`generated_worktree_paths`
    patterns, which a caller scoring the tree excludes too, so it need not
    read them again.
    """
    # check=False so a non-repo path answers "not dirty" rather than raising:
    # the caller falls back to scoring a committed ref, which then reports the
    # real git error with its own revspec in the message.
    # The exclude pathspec is relative to repo_path, so a package's .repowise/
    # inside a larger git repo is the one left out.
    if not _holds_changes(repo_path, (":(exclude).repowise",)):
        return None
    generated = generated_worktree_paths(repo_path)
    ours = [f":(top,exclude,literal){p.lstrip('/')}" for p in generated]
    if not ours:
        return generated
    return generated if _holds_changes(repo_path, (":(exclude).repowise", *ours)) else None


def _untracked_counts(path: str) -> bool:
    """Whether an untracked *path* is a change: source, or a managed file.

    A managed file (``.vscode/mcp.json``) is not source, but the user's own
    entry in it is their change. The callers leave repowise-only ones out.
    """
    return is_candidate_source_path(path) or path in MANAGED_FILES


def _holds_changes(repo_path: str, pathspecs: tuple[str, ...]) -> bool:
    """Whether *pathspecs* hold a change the uncommitted-change score would read.

    ``git status`` alone is not the answer: it lists a file whose only
    difference is line endings ``core.autocrlf`` normalises away, which
    ``git diff HEAD`` (what the score reads) shows as no change at all. Status
    stays the cheap first look; a tracked entry is confirmed against ``HEAD``.
    """
    # --untracked-files=all: a wholly untracked directory is one "?? dir/" line by default, which the path filter would reject even when it holds source files.
    # -z: otherwise a name with a space comes back in quotes.
    status = _git(["status", "--porcelain", "-z", "--untracked-files=all", "--", *pathspecs], repo_path, check=False)
    if not status:
        return False
    for entry in status.split("\0"):
        if entry.startswith("??") and _untracked_counts(entry[3:]):
            return True
    # Exit 1 is a real difference; any other failure (no HEAD yet) leaves
    # status's word standing.
    return run_git(["diff", "HEAD", "--quiet", "--", *pathspecs], repo_path).returncode != 0


def extract_worktree_features(
    repo_path: str,
    *,
    extensions: tuple[str, ...] = (),
    exclude_patterns: tuple[str, ...] = (),
    include_paths: tuple[str, ...] = (),
) -> ChangeFeatures:
    """Extract features for the uncommitted change: the diff against ``HEAD``.

    Covers staged and unstaged edits to tracked files plus untracked files,
    which is what a caller who just wrote code and asked "how risky is this?"
    means by "this". Untracked files are invisible to ``git diff HEAD``, so they
    are folded in as pure additions, from the same listing the changed lines
    and the health delta read.

    Experience is the configured author's prior commit count at ``HEAD``, and
    ``is_fix`` is always false — an uncommitted change has no subject to read.
    """
    # Both walks run from the repo root, where untracked paths are read from.
    root = _git(["rev-parse", "--show-toplevel"], repo_path, check=False).strip() or repo_path
    numstat = _git(["diff", "--numstat", "HEAD"], root, check=False)
    untracked = untracked_diffs(root, exclude_patterns)
    untracked = {p: d for p, d in untracked.items() if _untracked_counts(p)}
    rows = [f"{len(diff.new_lines)}\t0\t{path}" for path, diff in untracked.items()]
    if rows:
        numstat = numstat.rstrip("\n") + "\n" + "\n".join(rows)
    counts = path_filter(extensions, exclude_patterns, include_paths)
    la, ld, nf, dirs, subs, per_file, files, set_aside = _accumulate(
        _numstat_changes(numstat, counts)
    )
    author = _git(["config", "user.name"], root, check=False).strip()
    return ChangeFeatures(
        la=la,
        ld=ld,
        nf=nf,
        nd=len(dirs),
        ns=len(subs),
        entropy=_entropy(per_file),
        exp=_author_experience(root, author, "HEAD"),
        file_churn=tuple(files),
        lines_set_aside=tuple(sorted(set_aside.items())),
        is_fix=False,
        author=author,
        subject="",
        ref=WORKING_TREE_REF,
    )


def extract_commit_features(
    repo_path: str,
    sha: str,
    *,
    extensions: tuple[str, ...] = (),
    exclude_patterns: tuple[str, ...] = (),
    include_paths: tuple[str, ...] = (),
) -> ChangeFeatures:
    """Extract change features for a single commit.

    *extensions* optionally restricts the counted files to a set of suffixes
    (e.g. ``(".py",)``); *exclude_patterns* and *include_paths* use gitignore
    syntax to omit or keep changed paths. Empty filters count every changed file.
    """
    meta = _git(["show", "-s", "--format=%an%x00%s", sha], repo_path).strip("\n")
    author, _, subject = meta.partition("\x00")
    subject = without_changelist_number(subject)
    # -m --first-parent: on a merge, score the diff the merge brought onto the
    # first parent — the PR's content. Without it the answer depends on git's
    # combined-diff defaults, which can drop every file that matches a parent.
    # No effect on a non-merge commit.
    numstat = _git(["show", sha, "--numstat", "--format=", "-m", "--first-parent"], repo_path)
    counts = path_filter(extensions, exclude_patterns, include_paths)
    la, ld, nf, dirs, subs, per_file, files, set_aside = _accumulate(
        _numstat_changes(numstat, counts)
    )
    # check=False: a root commit has no parent and that is not an error.
    parent = _git(["rev-parse", "--verify", "--quiet", f"{sha}^"], repo_path, check=False).strip()
    exp = _author_experience(repo_path, author, parent or sha)
    return ChangeFeatures(
        la=la,
        ld=ld,
        nf=nf,
        nd=len(dirs),
        ns=len(subs),
        entropy=_entropy(per_file),
        exp=exp,
        is_fix=is_typed_fix_commit(subject),
        author=author,
        subject=subject,
        ref=sha,
        file_churn=tuple(files),
        lines_set_aside=tuple(sorted(set_aside.items())),
    )


def extract_range_features(
    repo_path: str,
    base: str,
    head: str,
    *,
    extensions: tuple[str, ...] = (),
    exclude_patterns: tuple[str, ...] = (),
    include_paths: tuple[str, ...] = (),
    sep: str = "..",
) -> ChangeFeatures:
    """Extract features for a ``base..head`` range scored as one change.

    Diff size/diffusion come from the cumulative ``base{sep}head`` diff (``...``
    diffs from the merge-base); author and fix-flag come from the head commit;
    experience is the head author's prior commit count at *base*.
    """
    numstat = _git(["diff", "--numstat", f"{base}{sep}{head}"], repo_path)
    counts = path_filter(extensions, exclude_patterns, include_paths)
    la, ld, nf, dirs, subs, per_file, files, set_aside = _accumulate(
        _numstat_changes(numstat, counts)
    )
    meta = _git(["show", "-s", "--format=%an%x00%s", head], repo_path).strip("\n")
    author, _, subject = meta.partition("\x00")
    subject = without_changelist_number(subject)
    # Any fix commit in the range marks the change as a fix (informational).
    range_subjects = _git(["log", "--format=%s", f"{base}..{head}"], repo_path)
    is_fix = any(is_typed_fix_commit(s) for s in range_subjects.split("\n") if s)
    exp = _author_experience(repo_path, author, base)
    return ChangeFeatures(
        la=la,
        ld=ld,
        nf=nf,
        nd=len(dirs),
        ns=len(subs),
        entropy=_entropy(per_file),
        exp=exp,
        is_fix=is_fix,
        author=author,
        subject=subject,
        ref=f"{base}{sep}{head}",
        file_churn=tuple(files),
        lines_set_aside=tuple(sorted(set_aside.items())),
    )
