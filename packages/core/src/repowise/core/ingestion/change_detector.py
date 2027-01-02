"""Change detector for the repowise maintenance pipeline.

ChangeDetector uses GitPython to identify changed files between commits, then
re-parses changed files to produce symbol-level diffs and determine which wiki
pages need to be regenerated.

Key design decisions:
  - Graceful fallback: works on non-git directories (returns empty diffs).
  - Symbol rename detection uses a heuristic (same kind + similar line position
    or similar name) — no LLM involved.
  - Cascade budget: limits how many pages are fully regenerated per maintenance
    run (expensive pages beyond the budget get confidence decay only).
"""

from __future__ import annotations

import difflib
import os
import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Literal

import structlog

from ..author_identity import clean_git_text
from ..fsutils import link_leaves
from .models import FileInfo, ParsedFile, Symbol
from .traverser import _detect_language, is_candidate_source_path, is_repowise_output

if TYPE_CHECKING:
    from .extractor_claims import ClaimChanges

log = structlog.get_logger(__name__)


# ---------------------------------------------------------------------------
# Data models
# ---------------------------------------------------------------------------


@dataclass
class SymbolRename:
    """A detected symbol rename: old_name → new_name."""

    old_name: str
    new_name: str
    kind: str
    confidence: float  # 0.0-1.0; 1.0 = certain rename


@dataclass
class SymbolDiff:
    """Symbol-level diff between two versions of the same file."""

    added: list[Symbol] = field(default_factory=list)
    removed: list[Symbol] = field(default_factory=list)
    renamed: list[SymbolRename] = field(default_factory=list)
    modified: list[Symbol] = field(default_factory=list)  # same name, different body


@dataclass
class FileDiff:
    """Diff information for a single changed file."""

    path: str
    status: Literal["added", "deleted", "modified", "renamed"]
    old_path: str | None  # only set when status == "renamed"
    old_parsed: ParsedFile | None  # None for new files
    new_parsed: ParsedFile | None  # None for deleted files
    symbol_diff: SymbolDiff | None  # None if parsing failed
    trigger_commit_sha: str | None = None
    trigger_commit_message: str | None = None
    trigger_commit_author: str | None = None
    diff_text: str | None = None  # unified diff, capped at 4K chars
    # A claimed document still on disk that can no longer be indexed, or a tracked file
    # deleted with an uncommitted edit in its rows: "deleted" must outweigh disk and git
    # when rows are pruned.
    unindexable: bool = False


@dataclass
class AffectedPages:
    """Output of get_affected_pages — pages that need attention."""

    regenerate: list[str]  # page IDs to fully regenerate
    rename_patch: list[str]  # pages that only need a symbol rename text patch
    decay_only: list[str]  # pages to mark stale without immediate regeneration
    stale_due_to_budget: int = 0  # pages skipped due to cascade budget cap


def compute_adaptive_budget(file_diffs: list[FileDiff], total_files: int) -> int:
    """Compute a cascade budget scaled to the magnitude of the change.

    Small changes get a small budget to avoid unnecessary LLM calls.
    Large refactors get a proportionally larger budget so important
    dependent pages are regenerated in the same run.  Hard cap at 50.

    Returns an integer cascade budget.
    """
    n = len(file_diffs)
    if n == 0:
        return 0
    if n == 1:
        return 10
    if n <= 5:
        return 30
    # 6+ files: scale proportionally, hard cap at 50
    return min(n * 3, 50, total_files)


# ---------------------------------------------------------------------------
# ChangeDetector
# ---------------------------------------------------------------------------


class ChangeDetector:
    """Detect changed files and symbol renames between git commits.

    Args:
        repo_path: Path to the git repository root.
    """

    def __init__(
        self,
        repo_path: Path,
        *,
        exclude_patterns: list[str] | None = None,
        include_submodules: bool = False,
        include_nested_repos: bool = False,
    ) -> None:
        self.repo_path = repo_path
        self._document_options = {
            "extra_exclude_patterns": exclude_patterns,
            "include_submodules": include_submodules,
            "include_nested_repos": include_nested_repos,
        }
        self._document_policy = None
        self._document_cache = None
        # Claimed documents whose latest parse was refused (ineligible source
        # or Markdown over the ceiling), so a diff can tell them from failures.
        self._unindexable_documents: set[str] = set()
        self._repo: object = None  # lazy git.Repo
        # Where repo_path sits inside the git working tree ("" when it is the
        # root). Git reports root-relative paths; the index is keyed relative
        # to repo_path, so every path is translated through this prefix.
        self._prefix: str = ""

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def get_changed_files(
        self,
        base_ref: str = "HEAD~1",
        until_ref: str = "HEAD",
    ) -> list[FileDiff]:
        """Return a list of FileDiff objects for files changed between *base_ref* and *until_ref*.

        Falls back to an empty list if the directory is not a git repo; git
        failures on a real repository are raised so callers never mistake a
        missing base commit or broken diff for "no changes".
        """
        repo = self._get_repo()
        if repo is None:
            return []

        try:
            base_commit = repo.commit(base_ref)
            until_commit = repo.commit(until_ref)
            diff_items = _diff_items(repo, self._prefix, base_commit.hexsha, until_commit.hexsha)
        except Exception as exc:
            log.warning("git diff failed", base=base_ref, until=until_ref, error=str(exc))
            raise

        diffs = [self._file_diff_from_item(i) for i in diff_items if self._item_in_scope(i)]
        return diffs + self._link_diffs(diffs)

    def get_working_tree_changes(self) -> list[FileDiff]:
        """Return FileDiffs for changes that are in the working tree, not in git.

        Everything ``git status`` would show: staged and unstaged edits to
        tracked files (diffed against ``HEAD``) plus untracked files, which git
        reports as additions. Gitignored paths never appear — ``git ls-files``
        applies the standard exclusions — and paths the index would skip anyway
        (``.repowise/``, ``node_modules/``, lockfiles, non-source extensions)
        are dropped here rather than travelling through the pipeline as no-op
        page work. Unlike :meth:`get_changed_files`, which is bounded by what a
        commit touched, this sees the whole untracked tree, so the filter is
        what stops one un-gitignored build directory from swamping every run.

        This is what ``repowise watch`` needs and what :meth:`get_changed_files`
        cannot give it: a commit-range diff of ``HEAD..HEAD`` is empty by
        definition, so a repo with unsaved-to-git edits reads as "already up to
        date" no matter how much has changed on disk.

        Falls back to an empty list on a non-git directory or an unborn HEAD
        (a repo with no commits yet), matching :meth:`get_changed_files`.
        """
        repo = self._get_repo()
        if repo is None:
            return []

        results: list[FileDiff] = []
        output_dirs: dict[Path, bool] = {}  # one listing per output-named dir
        try:
            head_commit = repo.head.commit
            # ``None`` as the diff target means "the working tree", so this
            # covers staged and unstaged changes in one pass.
            for item in _diff_items(repo, self._prefix, head_commit.hexsha):
                if not self._item_in_scope(item):
                    continue
                # Git returns root-relative paths for a nested index. Prefer
                # the in-scope side (a rename may cross the module boundary),
                # then apply the same source/output filter as root indexing.
                path = self._within(item.b_path) or self._within(item.a_path) or ""
                if not path or not _counts_as_change(path, self.repo_path, output_dirs, item):
                    continue
                results.append(self._file_diff_from_item(item))
            untracked = self._untracked_files(repo)
        except Exception as exc:
            from .document_extractors import DocumentExtractionError

            if isinstance(exc, DocumentExtractionError):
                raise
            log.warning("working tree diff failed", error=str(exc))
            return []

        for rel_path in untracked:
            path = rel_path.replace("\\", "/")
            if not _counts_as_change(path, self.repo_path, output_dirs):
                continue
            abs_path = self.repo_path / path
            if not abs_path.is_file():
                continue
            results.append(self._added_from_disk(path, abs_path))

        return results + self._link_diffs(results)

    def _link_diffs(self, diffs: list[FileDiff]) -> list[FileDiff]:
        """A diff for each tracked symbolic link to a file of *diffs*.

        The index holds a link as a file of its own, and git reports only the file it
        points at.

        Ceiling: *diffs* lacks an uncommitted change that leaves a file no index would
        read (an edit of ``data.dat``, a rename to it), so its link waits for the commit,
        as the file itself does.
        """
        known = {path for diff in diffs for path in (diff.path, diff.old_path) if path}
        out: list[FileDiff] = []
        for link in self._links_to(known) - known:
            abs_path = self.repo_path / link
            if abs_path.is_file() and not link_leaves(abs_path, self.repo_path):
                diff = self._added_from_disk(link, abs_path, status="modified")
                out.append(self._unindexable_as_deleted(diff))
            else:
                out.append(FileDiff(link, "deleted", link, None, None, None, unindexable=True))
        return sorted(out, key=lambda diff: diff.path)

    def _links_to(self, paths: set[str]) -> set[str]:
        """The tracked symbolic links that lead to one of *paths*, through other links too."""
        if not paths:
            return set()
        scope = ("--", self._prefix) if self._prefix else ()
        listing = self._get_repo().git.ls_files("--stage", "-z", *scope)
        entries = (e.partition("\t") for e in listing.split("\0") if e.startswith("120000 "))
        # A name that is not valid UTF-8 is in no index.
        names = (path for _, _, path in entries if clean_git_text(path) == path)
        links = filter(None, map(self._within, names))
        wanted = set(map(_folded, paths))
        return {
            link
            for link in links
            if not wanted.isdisjoint(map(_folded, self._link_steps(link)))
        }

    def _link_steps(self, link: str) -> set[str]:
        """Every path of the index that *link* goes through to its file, each link on the
        way and the file itself included, whether it exists or not."""
        root = here = Path(os.path.realpath(self.repo_path))
        ahead = list(reversed(PurePosixPath(link).parts))
        steps: set[str] = set()
        hops = 0
        while ahead and hops <= 40:  # where Linux gives a loop up
            part = ahead.pop()
            if part == "..":
                here = here.parent
                continue
            here /= part
            if here.is_relative_to(root):
                steps.add(here.relative_to(root).as_posix())
            if here.is_symlink():
                hops += 1
                try:
                    target = Path(os.readlink(here).removeprefix("\\\\?\\"))
                except OSError:
                    break  # Gone since the look above.
                here = Path(os.path.realpath(target.anchor)) if target.is_absolute() else here.parent
                ahead += reversed(target.relative_to(target.anchor).parts)
        return steps

    def get_content_changes(
        self, baseline: dict[str, str], current: dict[str, str]
    ) -> list[FileDiff]:
        """FileDiffs between two content snapshots (see :mod:`.content_baseline`).

        There is no old blob to parse, so a modified file's symbols all read
        as added and no rename is detected: its pages regenerate in full.
        """
        diffs: list[FileDiff] = []
        for path, fingerprint in sorted(current.items()):
            previous = baseline.get(path)
            if previous == fingerprint:
                continue
            status: Literal["added", "modified"] = "added" if previous is None else "modified"
            diffs.append(
                self._unindexable_as_deleted(
                    self._added_from_disk(path, self.repo_path / path, status=status)
                )
            )
        diffs.extend(
            FileDiff(path, "deleted", path, None, None, None)
            for path in sorted(baseline.keys() - current.keys())
        )
        return diffs

    def stale_working_tree_diffs(
        self,
        previous_paths: Iterable[str],
        current_paths: set[str],
    ) -> list[FileDiff]:
        """Diffs that undo working-tree work the index still reflects.

        Working-tree state has no equivalent of ``last_sync_commit``: a path
        stops being reported the moment it stops differing from ``HEAD``, so
        nothing would ever tell a later run that the index is still carrying
        it. Undo an edit, or delete an untracked file the watcher indexed, and
        that content would otherwise be served forever — a symbol whose file
        no longer has it, or a page for a file that no longer exists.

        *previous_paths* is what the last working-tree run indexed. Anything
        in it that is no longer diverging is re-diffed here: as ``deleted``
        when it is gone from disk, and as ``modified`` (re-read from disk,
        i.e. back to the committed content) when it is still there.
        """
        stale: list[FileDiff] = []
        for rel_path in previous_paths:
            path = str(rel_path).replace("\\", "/")
            if path in current_paths:
                continue
            abs_path = self.repo_path / path
            if abs_path.is_file():
                stale.append(
                    self._unindexable_as_deleted(
                        self._added_from_disk(path, abs_path, status="modified")
                    )
                )
            else:
                stale.append(
                    FileDiff(
                        path=path,
                        status="deleted",
                        old_path=path,
                        old_parsed=None,
                        new_parsed=None,
                        symbol_diff=None,
                    )
                )
        return stale

    def with_undone_commits(
        self, file_diffs: list[FileDiff], base_ref: str, synced: str | None, head: str
    ) -> list[FileDiff]:
        """*file_diffs* plus the files the index holds as of *synced* that went back since.

        A run may diff from an older commit than the one the index was written at, to repair
        a failed update or to catch the pages up. A file changed between the two and reverted
        after is in no such diff, yet the index holds its rows.
        """
        if not synced or synced in (base_ref, head):
            return file_diffs
        known = {path for diff in file_diffs for path in (diff.path, diff.old_path) if path}
        moved = {
            path
            for diff in self.get_changed_files(synced, head)
            for path in (diff.path, diff.old_path)
            if path
        }
        return file_diffs + self.stale_working_tree_diffs(sorted(moved), known)

    def unsettled_working_tree_paths(
        self, previous_paths: Iterable[str], file_diffs: list[FileDiff]
    ) -> list[str]:
        """*previous_paths* less the ones a commit-anchored run has settled.

        A path is settled when this run re-reads it (it is in *file_diffs*) and
        it matches ``HEAD``: the index then holds the committed content. A path
        the run does not re-read stays, since the index may still hold an edit
        that was reverted without a commit. So does everything when git cannot
        say what is uncommitted.
        """
        previous = sorted({str(path).replace("\\", "/") for path in previous_paths})
        reread = {path for diff in file_diffs for path in (diff.path, diff.old_path) if path}
        if reread.isdisjoint(previous):
            return previous
        uncommitted = self.uncommitted_paths()
        if uncommitted is None:
            return previous
        return [path for path in previous if path not in reread or path in uncommitted]

    def uncommitted_paths(self) -> set[str] | None:
        """Every path whose file on disk is not ``HEAD``'s, None when git cannot say."""
        repo = self._get_repo()
        if repo is None:
            return None
        try:
            # Not ``git status``: it names a staged edit whose file on disk is ``HEAD``'s again.
            differ = repo.git.diff("HEAD", "--name-only", "--no-renames", "-z").split("\0")
            # git names each path from its root.
            paths = {path for path in map(self._within, differ) if path}
            paths.update(self._untracked_files(repo))
            return paths | self._links_to(paths)
        except Exception as exc:
            log.warning("working tree status failed", error=str(exc))
            return None

    def with_claim_changes(
        self, file_diffs: list[FileDiff], changes: ClaimChanges | None
    ) -> list[FileDiff]:
        """*file_diffs* plus the files whose document extractor moved.

        A newly claimed extension's tracked files arrive as added, a re-versioned
        one's as modified (re-extracted), and a released one's as deleted with
        ``unindexable`` set so the prune drops rows of a file still on disk, the
        way a fresh index would never have read it. A released file's diff
        replaces any other for its path: an earlier source parsed it with no
        extractor. Any other claim diff only fills a path the commit range and
        working tree did not already report. Untracked files are left to the
        working-tree source, as on every other update.
        """
        if not changes:
            return file_diffs
        merged = {diff.path: diff for diff in file_diffs}
        for diff in merged.values():
            # A content-synced index (no git) needs no listing: its snapshot is
            # the walk with the installed extractors, fingerprinted with their
            # name and version, so claimed and re-versioned files already read
            # as added or modified, and a released one as deleted. Still on
            # disk, that file left only because its claim did.
            if (
                diff.status == "deleted"
                and PurePosixPath(diff.path).suffix.lower() in changes.released
                and (self.repo_path / diff.path).is_file()
            ):
                diff.unindexable = True
        for diff in self._claim_change_diffs(changes):
            replaced = merged.get(diff.path)
            if replaced is not None and not diff.unindexable:
                continue
            merged[diff.path] = diff
            if replaced is not None and replaced.status == "renamed" and replaced.old_path:
                # The rename's source still has rows; the deletion drops them.
                gone = replaced.old_path
                merged.setdefault(gone, FileDiff(gone, "deleted", gone, None, None, None))
        return list(merged.values())

    def with_newly_covered_extensions(
        self, file_diffs: list[FileDiff], extensions: frozenset[str] | None
    ) -> list[FileDiff]:
        """*file_diffs* plus tracked files whose extension is newly supported.

        Only fills paths the commit range and working tree did not already
        report, so existing edits/renames/deletions keep their exact status.
        """
        if not extensions:
            return file_diffs
        merged = {diff.path: diff for diff in file_diffs}
        for diff in self._newly_covered_extension_diffs(extensions):
            if diff.path not in merged:
                merged[diff.path] = diff
        return list(merged.values())

    def _newly_covered_extension_diffs(self, extensions: frozenset[str]) -> list[FileDiff]:
        repo = self._get_repo()
        if repo is None:
            return []
        base = re.sub(r"([*?\[\\])", r"\\\1", f"{self._prefix}/") if self._prefix else ""
        specs = [f":(icase){base}*{ext}" for ext in sorted(extensions)]
        listing = repo.git.ls_files("-z", "--", *specs)
        diffs: list[FileDiff] = []
        for raw in listing.split("\0"):
            if not raw:
                continue
            path = self._within(raw)
            if not path:
                continue
            if not (self.repo_path / path).is_file():
                continue
            diffs.append(FileDiff(path, "added", None, None, None, None))
        return diffs

    def _claim_change_diffs(self, changes: ClaimChanges) -> list[FileDiff]:
        repo = self._get_repo()
        if repo is None:
            return []
        # Pathspec wildcards in a module directory's name must match literally.
        base = re.sub(r"([*?\[\\])", r"\\\1", f"{self._prefix}/") if self._prefix else ""
        specs = [f":(icase){base}*{ext}" for ext in sorted(changes.extensions)]
        listing = repo.git.ls_files("-z", "--", *specs)
        paths = (self._within(raw) for raw in listing.split("\0") if raw)
        diffs = (self._claim_change_diff(path, changes) for path in paths if path)
        return [diff for diff in diffs if diff is not None]

    def _claim_change_diff(self, path: str, changes: ClaimChanges) -> FileDiff | None:
        abs_path = self.repo_path / path
        if not abs_path.is_file():
            return None  # gone from disk: the commit or working-tree diff says so
        suffix = PurePosixPath(path).suffix.lower()
        if suffix in changes.released:
            if _detect_language(abs_path) != "unknown":
                return None  # a script read as code, never by the extractor
            return FileDiff(path, "deleted", path, None, None, None, unindexable=True)
        status: Literal["added", "modified"] = (
            "added" if suffix in changes.claimed else "modified"
        )
        diff = self._unindexable_as_deleted(self._added_from_disk(path, abs_path, status=status))
        if diff.status == "added" and diff.new_parsed is None:
            return None  # excluded, over its ceiling or code: a fresh index skips it too
        return diff

    def _added_from_disk(
        self,
        path: str,
        abs_path: Path,
        status: Literal["added", "modified"] = "added",
    ) -> FileDiff:
        """A FileDiff whose new side is the file as it is on disk right now.

        Used where there is no git blob to diff against: an untracked file,
        and a file whose working-tree change has just been undone.
        """
        new_parsed = self._parse_path(abs_path, path)
        return FileDiff(
            path=path,
            status=status,
            old_path=None,
            old_parsed=None,
            new_parsed=new_parsed,
            symbol_diff=SymbolDiff(added=list(new_parsed.symbols)) if new_parsed else None,
        )

    def _within(self, path: str | None) -> str | None:
        """*path* (git-root-relative) relative to repo_path, or None if outside it."""
        if path is None:
            return None
        path = path.replace("\\", "/")
        if not self._prefix:
            return path
        if path.startswith(self._prefix + "/"):
            return path[len(self._prefix) + 1 :]
        return None

    def _item_in_scope(self, item: object) -> bool:
        return self._within(item.a_path) is not None or self._within(item.b_path) is not None

    def _untracked_files(self, repo: object) -> list[str]:
        """Untracked, non-ignored files inside repo_path, relative to it.

        Scoped to the module when it is nested: walking the whole working tree
        of a large repository is most of the cost of detecting one changed file.
        Not ``repo.untracked_files``, which cannot read a name git prints quoted
        for its space once non-ASCII bytes in it are left as they are.
        """
        scope = ("--", self._prefix) if self._prefix else ()
        listing = repo.git.ls_files("--others", "--exclude-standard", "-z", *scope)
        # A name that is not valid UTF-8 is in no index.
        names = (raw for raw in listing.split("\0") if raw and clean_git_text(raw) == raw)
        return [p for p in map(self._within, names) if p]

    def _file_diff_from_item(self, item: object) -> FileDiff:
        """Build a :class:`FileDiff` from one GitPython ``Diff``.

        Shared by the commit-range and working-tree change sources so both
        resolve status, old/new blobs and the symbol diff identically. The new
        version is read from disk when the path exists there, which is what
        makes the same code correct for a diff whose right-hand side *is* the
        working tree.
        """
        # Paths inside the module, however deep the module sits in the repo.
        status, old_path, new_path = _classify_change(
            item.change_type, self._within(item.a_path), self._within(item.b_path)
        )

        path = new_path or old_path or ""

        # Parse old version (from git blob)
        old_parsed = None
        if old_path and item.a_blob:
            old_parsed = self._parse_blob(item.a_blob, old_path)

        # Parse new version (from working tree)
        new_parsed = None
        if new_path:
            abs_path = self.repo_path / new_path
            if abs_path.exists():
                new_parsed = self._parse_path(abs_path, new_path)
            elif item.b_blob:
                new_parsed = self._parse_blob(item.b_blob, new_path)

        sym_diff = None
        if old_parsed and new_parsed:
            sym_diff = self._compute_symbol_diff(old_parsed, new_parsed)
        elif old_parsed:
            sym_diff = SymbolDiff(removed=list(old_parsed.symbols))
        elif new_parsed:
            sym_diff = SymbolDiff(added=list(new_parsed.symbols))

        return self._unindexable_as_deleted(
            FileDiff(
                path=path,
                status=status,
                old_path=old_path,
                old_parsed=old_parsed,
                new_parsed=new_parsed,
                symbol_diff=sym_diff,
            )
        )

    def _unindexable_as_deleted(self, diff: FileDiff) -> FileDiff:
        """Report a document whose new version cannot be indexed as a deletion.

        Its source grew past its ceiling or its Markdown is over the limit, so
        the index must drop what it holds for the old version. A "modified"
        diff with no new side would keep those rows and its page; "deleted"
        removes them, tombstones the page and reports the old symbols removed.
        """
        if (
            diff.new_parsed is not None
            or diff.status not in ("modified", "renamed")
            or diff.path not in self._unindexable_documents
        ):
            return diff
        old_path = diff.old_path or diff.path
        return FileDiff(
            path=old_path,
            status="deleted",
            old_path=old_path,
            old_parsed=diff.old_parsed,
            new_parsed=None,
            symbol_diff=SymbolDiff(removed=list(diff.old_parsed.symbols))
            if diff.old_parsed
            else None,
            unindexable=True,
        )

    def detect_symbol_renames(
        self,
        old_file: ParsedFile,
        new_file: ParsedFile,
    ) -> list[SymbolRename]:
        """Detect renamed symbols between two versions of the same file.

        Heuristic: a symbol is considered renamed if:
          - It has the same kind as a removed symbol
          - AND its name is similar (Levenshtein/SequenceMatcher ratio > 0.7)
             OR it occupies the same line range (same start_line ± 2)
        """
        old_syms = {s.name: s for s in old_file.symbols}
        new_syms = {s.name: s for s in new_file.symbols}

        removed_names = set(old_syms) - set(new_syms)
        added_names = set(new_syms) - set(old_syms)

        renames: list[SymbolRename] = []
        used_added: set[str] = set()

        for old_name in removed_names:
            old_sym = old_syms[old_name]
            best_match: tuple[float, str] | None = None

            for new_name in added_names:
                if new_name in used_added:
                    continue
                new_sym = new_syms[new_name]
                if new_sym.kind != old_sym.kind:
                    continue

                # Name similarity
                name_ratio = difflib.SequenceMatcher(
                    None, old_name.lower(), new_name.lower()
                ).ratio()

                # Line proximity (same-ish position in file)
                line_close = abs(new_sym.start_line - old_sym.start_line) <= 5
                line_bonus = 0.2 if line_close else 0.0

                confidence = min(name_ratio + line_bonus, 1.0)
                if confidence >= 0.65 and (best_match is None or confidence > best_match[0]):
                    best_match = (confidence, new_name)

            if best_match:
                conf, new_name = best_match
                renames.append(
                    SymbolRename(
                        old_name=old_name,
                        new_name=new_name,
                        kind=old_sym.kind,
                        confidence=conf,
                    )
                )
                used_added.add(new_name)

        return renames

    def get_affected_pages(
        self,
        file_diffs: list[FileDiff],
        graph: object,  # nx.DiGraph
        cascade_budget: int = 30,
        pagerank: dict[str, float] | None = None,
        stale_pages: dict[str, float] | None = None,
    ) -> AffectedPages:
        """Compute which wiki pages need action after a set of file changes.

        Args:
            file_diffs: Output of get_changed_files().
            graph: The dependency graph (networkx DiGraph, nodes are file paths).
            cascade_budget: Max number of pages to fully regenerate per run.
            pagerank: Precomputed scores for budget ordering (the update path
                passes GraphBuilder's cached file pagerank so this function
                does not recompute a full-graph pass). Falls back to an
                internal computation when omitted.
            stale_pages: ``{file_path: staleness_age_seconds}`` for pages whose
                prose is already stale, oldest-stale mapping to the largest
                value. When the cascade budget is constrained, these bubble to
                the top of the regenerate slice so the run spends its LLM calls
                on the pages that actually lag the code rather than the
                highest-importance pages that may already be current (issues
                #847 / #851). Pages with no entry count as fresh and sort last.
                Absent (or empty) keeps the historical pure-importance order.
        """
        import networkx as nx

        directly_changed: set[str] = set()
        rename_candidates: set[str] = set()

        for diff in file_diffs:
            path = diff.new_parsed.file_info.path if diff.new_parsed else diff.path
            directly_changed.add(path)

            # Collect files referenced by symbol renames
            if diff.symbol_diff and diff.symbol_diff.renamed:
                for _rename in diff.symbol_diff.renamed:
                    rename_candidates.add(path)

        if not isinstance(graph, nx.DiGraph):
            # Graph not available — only regenerate directly changed files
            return AffectedPages(
                regenerate=list(directly_changed),
                rename_patch=[],
                decay_only=[],
            )

        from .graph._metrics import without_non_code_edges

        # A doc link or co-change partner is not an importer: no cascade, no rank.
        code_graph = without_non_code_edges(graph)

        # 1-hop cascade: files that import changed files
        one_hop: set[str] = set()
        for changed in directly_changed:
            if changed in code_graph:
                one_hop.update(code_graph.predecessors(changed))  # files that import this
        one_hop -= directly_changed

        # Co-change partner staleness: decay only. The edge is stored once in path
        # order, so a partner is a successor or a predecessor depending on how it sorts.
        co_change_decay: set[str] = set()
        for changed in directly_changed:
            if changed in graph:
                co_change_decay.update(
                    v for _, v, t in graph.out_edges(changed, data="edge_type") if t == "co_changes"
                )
                co_change_decay.update(
                    u for u, _, t in graph.in_edges(changed, data="edge_type") if t == "co_changes"
                )
        co_change_decay -= directly_changed | one_hop

        # 2-hop (weak) cascade for rename candidates
        two_hop: set[str] = set()
        for changed in rename_candidates:
            if changed in code_graph:
                for pred in code_graph.predecessors(changed):
                    two_hop.update(code_graph.predecessors(pred))
        two_hop -= directly_changed | one_hop | co_change_decay

        # Apply cascade budget sorted by PageRank (highest priority first)
        if pagerank is not None:
            pr = pagerank
        else:
            try:
                from repowise.core.ingestion.graph._pagerank import pagerank as _pagerank

                pr = _pagerank(code_graph)
            except Exception:
                pr = {}

        all_pages_needing_regen = sorted(
            directly_changed | one_hop,
            key=lambda p: (
                # A changed file's own page first: it is the one page the
                # change is certain to alter, so the budget cuts importers first.
                p in directly_changed,
                # Then staleness: an already-stale page (larger age) outranks a
                # fresh page no matter how central the fresh one is, so a
                # constrained budget spends its LLM calls on the pages that
                # actually lag the code (issues #847 / #851). Fresh pages sort
                # below every stale page, importance then breaking the tie
                # within each staleness class.
                0.0 if not stale_pages else float(stale_pages.get(p, -1.0)),
                pr.get(p, 0.0),
            ),
            reverse=True,
        )

        regenerate = all_pages_needing_regen[:cascade_budget]
        decay_only = (
            all_pages_needing_regen[cascade_budget:] + sorted(two_hop) + sorted(co_change_decay)
        )
        stale_due_to_budget = max(0, len(all_pages_needing_regen) - cascade_budget)
        rename_patch = [p for p in rename_candidates if p in regenerate]

        return AffectedPages(
            regenerate=regenerate,
            rename_patch=rename_patch,
            decay_only=decay_only,
            stale_due_to_budget=stale_due_to_budget,
        )

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _get_repo(self) -> object | None:
        if self._repo is not None:
            return self._repo
        try:
            from repowise.core.git_repo import Repo

            self._repo = Repo(self.repo_path, search_parent_directories=True)
            self._prefix = _prefix_in_repo(self._repo, self.repo_path)
            return self._repo
        except Exception as exc:
            log.info(
                "Not a git repository or GitPython unavailable",
                path=str(self.repo_path),
                reason=str(exc),
            )
            return None

    def _parse_blob(self, blob: object, path: str) -> ParsedFile | None:
        """Parse a git blob (old file version from git history)."""
        try:
            source = blob.data_stream.read()
            return self.parse_bytes(source, path)
        except Exception as exc:
            from .document_extractors import DocumentExtractionError

            if isinstance(exc, DocumentExtractionError):
                raise
            log.warning("Failed to parse blob", path=path, error=str(exc))
            return None

    def _parse_path(self, abs_path: Path, rel_path: str) -> ParsedFile | None:
        """Parse a file from the working tree."""
        try:
            return self.parse_bytes(abs_path.read_bytes(), rel_path)
        except Exception as exc:
            from .document_extractors import DocumentExtractionError

            if isinstance(exc, DocumentExtractionError):
                raise
            log.warning("Failed to parse file", path=rel_path, error=str(exc))
            return None

    def parse_bytes(self, source: bytes, path: str) -> ParsedFile | None:
        """Parse one file's *source* as *path* with the repository's parser, or ``None``."""
        from datetime import datetime

        from .document_extractors import (
            document_extractor_for_path,
            source_fingerprint,
        )
        from .parser import parse_file
        from .traverser import _detect_language

        self._unindexable_documents.discard(path)
        lang = _detect_language(Path(path), source)
        claim = document_extractor_for_path(Path(path), language=lang)
        if claim is not None:
            if not self._document_eligible(path, source):
                self._unindexable_documents.add(path)
                return None
            extractor_name, extractor = claim
            lang = "markdown"
        else:
            extractor_name = None
            extractor = None
        file_info = FileInfo(
            path=path,
            abs_path=str(self.repo_path / path),
            language=lang,
            size_bytes=len(source),
            git_hash="",
            last_modified=datetime.now(),
            is_test=False,
            is_config=False,
            is_api_contract=False,
            is_entry_point=False,
            extractor_name=extractor_name,
            extractor_version=extractor.version if extractor is not None else None,
        )
        try:
            if extractor_name is not None:
                return self._parse_document(file_info, source)
            parsed = parse_file(file_info, source)
            parsed.content_hash = source_fingerprint(file_info, source)
            return parsed
        except Exception as exc:
            from .document_extractors import DocumentExtractionError

            if isinstance(exc, DocumentExtractionError):
                raise
            log.warning("parse_file failed in ChangeDetector", path=path, error=str(exc))
            return None

    def _parse_document(self, file_info: FileInfo, source: bytes) -> ParsedFile | None:
        """Parse a claimed document from the parse cache or its extracted Markdown."""
        from .document_extractors import source_fingerprint
        from .parse_cache import ParseCache
        from .parser import parse_file
        from .source_reader import read_document_sources

        if self._document_cache is None:
            self._document_cache = ParseCache(self.repo_path / ".repowise")
            self._document_cache.load()
        cached = self._document_cache.get(file_info, source_fingerprint(file_info, source))
        if cached is not None:
            return cached
        markdown = read_document_sources(
            self.repo_path,
            [
                (
                    file_info.extractor_name,
                    file_info.extractor_version,
                    Path(file_info.abs_path),
                    file_info.path,
                    source,
                )
            ],
        )[0]
        if not isinstance(markdown, bytes):
            self._unindexable_documents.add(file_info.path)
            return None
        parsed = parse_file(file_info, markdown)
        parsed.content_hash = source_fingerprint(file_info, source)
        return parsed

    def _document_eligible(self, path: str, source: bytes) -> bool:
        from .traverser import FileTraverser

        if self._document_policy is None:
            options = self._document_options.copy()
            if options["extra_exclude_patterns"] is None:
                from repowise.core.repo_config import load_repo_config

                options["extra_exclude_patterns"] = load_repo_config(self.repo_path).get(
                    "exclude_patterns"
                )
            self._document_policy = FileTraverser(self.repo_path, **options)
        return self._document_policy.document_source_eligible(path, source)

    def _compute_symbol_diff(
        self,
        old_file: ParsedFile,
        new_file: ParsedFile,
    ) -> SymbolDiff:
        old_syms = {s.name: s for s in old_file.symbols}
        new_syms = {s.name: s for s in new_file.symbols}

        added = [new_syms[n] for n in set(new_syms) - set(old_syms)]
        removed = [old_syms[n] for n in set(old_syms) - set(new_syms)]
        modified = [
            new_syms[n]
            for n in set(old_syms) & set(new_syms)
            if old_syms[n].signature != new_syms[n].signature
            or old_syms[n].start_line != new_syms[n].start_line
        ]
        renames = self.detect_symbol_renames(old_file, new_file)

        return SymbolDiff(
            added=added,
            removed=removed,
            renamed=renames,
            modified=modified,
        )


_ChangeStatus = Literal["added", "deleted", "modified", "renamed"]


def _classify_change(
    change_type: str, a_path: str | None, b_path: str | None
) -> tuple[_ChangeStatus, str | None, str | None]:
    """``(status, old_path, new_path)`` for one git change, paths already in scope."""
    if change_type == "A":
        return "added", None, b_path
    if change_type == "D":
        return "deleted", a_path, None
    if change_type != "R":
        return "modified", a_path, b_path
    if a_path and b_path:
        return "renamed", a_path, b_path
    if b_path:
        # Moved into the module from outside it.
        return "added", None, b_path
    # Moved out of the module.
    return "deleted", a_path, None


def _diff_items(repo: object, prefix: str, *revisions: str) -> list[object]:
    """GitPython's ``Diff`` items between two commits, or from one to the working tree.

    ``Commit.diff`` decodes git's output on a reader thread. One name that is
    not valid UTF-8 fails there, and the caller gets no items and no error, so
    every other change is lost. Here such a name is left out by itself, as it
    is from the index. Raises when git fails.
    """
    from git.diff import Diff, DiffIndex

    run = repo.git.diff if len(revisions) == 1 else repo.git.diff_tree
    tree = () if len(revisions) == 1 else ("-r",)
    scope = ("--", prefix) if prefix else ()

    def read(renames: str) -> bytes:
        options = ("--abbrev=40", "--full-index", renames, "--raw", "-z", "--no-color")
        return run(*revisions, *tree, *options, *scope, stdout_as_string=False)

    raw = read("-M")
    if not _is_utf8(raw):
        # Without renames a record names one file, so it can be dropped alone.
        fields = read("--no-renames").split(b"\0")
        records = zip(fields[::2], fields[1::2], strict=False)
        raw = b"".join(b"%s\0%s\0" % r for r in records if _is_utf8(r[1]))
    items = DiffIndex()
    Diff._handle_diff_line(raw, repo, items)
    return items


def _is_utf8(data: bytes) -> bool:
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def _prefix_in_repo(repo: object, repo_path: Path) -> str:
    """Where *repo_path* sits inside *repo*'s working tree, POSIX, "" at the root."""
    try:
        root = Path(repo.working_tree_dir).resolve()
        parts = Path(repo_path).resolve().relative_to(root).parts
    except Exception:
        return ""
    return "/".join(parts)


def has_working_tree_changes(repo_path: Path) -> bool:
    """Whether the working tree holds changes ``HEAD`` does not.

    The same question :meth:`ChangeDetector.get_working_tree_changes` answers,
    over the same paths, without parsing any of them. Callers that only need
    the yes/no (a staleness check that runs on every watcher trigger) should
    use this; parsing every changed and untracked source file just to learn
    that one exists is the cost it avoids.

    Repo resolution and the path filter deliberately match the detector's, or
    the two would disagree: a "clean" verdict here followed by a non-empty
    diff there is how a staleness gate skips work that exists.

    False on a non-git directory or a repo with no commits yet.
    """
    try:
        from repowise.core.git_repo import Repo

        repo = Repo(repo_path, search_parent_directories=True)
    except Exception:
        return False
    try:
        detector = ChangeDetector(repo_path)
        detector._repo = repo
        detector._prefix = _prefix_in_repo(repo, repo_path)
        output_dirs: dict[Path, bool] = {}
        for item in _diff_items(repo, detector._prefix, repo.head.commit.hexsha):
            if not detector._item_in_scope(item):
                continue
            path = detector._within(item.b_path) or detector._within(item.a_path)
            if path and _counts_as_change(path, repo_path, output_dirs, item):
                return True
        return any(
            _counts_as_change(p.replace("\\", "/"), repo_path, output_dirs)
            for p in detector._untracked_files(repo)
        )
    except Exception as exc:
        log.warning("working tree check failed", path=str(repo_path), error=str(exc))
        return False
    finally:
        repo.close()


def _folded(path: str) -> str:
    """*path* as a disk reads it that ignores case or the way an accent is written:
    there a link to ``Core.py`` leads to ``core.py``."""
    return unicodedata.normalize("NFC", path).casefold()


def _counts_as_change(
    path: str, repo_path: Path, output_dirs: dict[Path, bool], item: object | None = None
) -> bool:
    """Whether a working-tree path is a change the index has to see.

    A path the index would read, unless repowise wrote the change itself: its
    own ``.claude/CLAUDE.md`` block left untracked or refreshed in a tracked
    file is not the user's work, and counting it marked every repo with an
    editor file dirty on every run. *item* is the ``HEAD`` diff entry of a
    tracked path, whose committed text tells a refreshed block from an edit.
    """
    a_blob = getattr(item, "a_blob", None) if item is not None else None
    source: bytes | None = None
    if a_blob is not None and not (repo_path / path).is_file():
        # A deleted file has no bytes on disk; its committed blob's first
        # line says whether the indexed file was a script (#5787). Only the
        # head is read — the shebang check never needs the whole blob.
        try:
            source = a_blob.data_stream.read(800)
        except Exception:
            source = None
    if not is_candidate_source_path(path, repo_path, output_dirs, source=source):
        return False
    committed = (lambda: a_blob.data_stream.read().decode("utf-8", "replace")) if a_blob else None
    try:
        return not is_repowise_output(repo_path / path, path, committed)
    except Exception:
        # An unreadable committed blob (LFS pointer, missing object) must not
        # hide the repo's other changes; counting this one is the safe side.
        return True


def merge_file_diffs(*sources: list[FileDiff]) -> list[FileDiff]:
    """Union FileDiffs from several change sources, first mention winning.

    Order matters: the commit-range diff is passed first because its
    ``old_parsed`` is the last *indexed* version of the file, which is the
    right baseline for a symbol diff. The working-tree diff's baseline is
    ``HEAD``, so for a file that changed in both it would under-report what
    the index has yet to see. Both already read the new version from disk, so
    nothing is lost by preferring the earlier entry.

    One exception: a deletion loses to any later source that says the file is
    there. A commit can delete a path that the working tree then recreates,
    and a deleted ``FileDiff`` carries ``new_parsed=None`` — keeping it would
    tombstone the page and prune the symbols of a file that exists on disk
    with content, until the recreation happened to be committed.
    """
    merged: dict[str, FileDiff] = {}
    for source in sources:
        for diff in source:
            existing = merged.get(diff.path)
            if existing is None or (existing.status == "deleted" and diff.status != "deleted"):
                merged[diff.path] = diff
    return list(merged.values())
