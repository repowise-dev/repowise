"""Repo-wide commit index for git_indexer: one ``git log --numstat`` pass, bucketed per file.

Used when ``follow_renames=False`` (the default). The walk reads git's rename
rows newest first and files older commits under each file's current name (see
:class:`~.git_indexer.records.RenameTrail`).
"""

from __future__ import annotations

import contextlib
import functools
import hashlib
import json
import os
import re
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

import structlog

if TYPE_CHECKING:
    from concurrent.futures import Future

    from .git_indexer import RenameTrail, _CommitRec
    from .git_indexer.agent_provenance import AgentProvenance, GitAiNote

logger = structlog.get_logger(__name__)


@dataclass
class HistorySample:
    """One monotonic per-file history sample and its achieved coverage.

    Every eligible file keeps its newest
    ``min(per_file_limit, available_non_merge_history)`` commits. The recent and deep
    repo-wide walks are only optimisations for satisfying that contract;
    files they cannot prove complete use the per-file fallback.
    """

    commits: dict[str, list[_CommitRec]] = field(default_factory=dict)
    fallback_files: set[str] = field(default_factory=set)
    recent_files: set[str] = field(default_factory=set)
    deep_files: set[str] = field(default_factory=set)
    global_commits: int = 0
    deep_commits: int = 0
    history_complete_through_depth: int = 0


def _count_non_merge_commits(repo: object) -> int | None:
    """Return reachable non-merge commits, or ``None`` when unavailable."""
    try:
        return int(repo.git.rev_list("--count", "--no-merges", "HEAD").strip())  # type: ignore[attr-defined]
    except Exception:
        return None


def load_git_ai_note_agents(repo: object, commit_limit: int | None) -> dict[str, GitAiNote]:
    """Map ``commit_sha → GitAiNote`` from git-ai authorship notes (``refs/notes/ai``).

    Only notes that name an agent or attest a human are kept. A repo without
    the ref costs one ``for-each-ref`` and gets ``{}``, as does a repo with
    ``attribution.enabled: false``. The notes walk covers *commit_limit*
    commits, or the whole history with ``None``. Any failure returns ``{}``: a
    notes read must never break the git index. See the git-ai standard v3.0.0
    for the note format.
    """
    from repowise.core.attribution import attribution_enabled

    from .git_indexer import _FIELD_SEP, _RECORD_SEP
    from .git_indexer.agent_provenance import parse_git_ai_note

    if not attribution_enabled(getattr(repo, "working_tree_dir", None)):
        return {}
    notes: dict[str, GitAiNote] = {}
    for chunk in _git_ai_notes_log(repo, commit_limit).split(_RECORD_SEP):
        if not chunk.strip():
            continue
        sha, sep, raw = chunk.partition(_FIELD_SEP)
        if not sep:
            continue
        note = parse_git_ai_note(raw)
        if note.agent or note.human:
            notes[sha.strip()] = note
    _merge_capture_bindings(repo, notes)
    return notes


def _merge_capture_bindings(repo: object, notes: dict[str, GitAiNote]) -> None:
    """Add commits this machine's edit capture bound; a real note wins."""
    root = getattr(repo, "working_tree_dir", None)
    if not root:
        return
    from repowise.core.attribution import load_attribution_settings
    from repowise.core.edit_capture.store import bound_commits

    # Bindings are consent-gated at read time too: turning capture off stops them.
    if load_attribution_settings(root).capture == "off":
        return

    from .git_indexer.agent_provenance import GitAiNote, _normalize_agent_token

    for sha, row in bound_commits(root).items():
        label = _normalize_agent_token(row["agent"].replace("_", " "), allow_slug=True)
        if label and sha not in notes:
            notes[sha] = GitAiNote(
                agent=label, source="edit_capture", model=_binding_model(row, row["agent"])
            )


def _binding_model(row: dict, agent: str) -> str | None:
    """The model behind most of *agent*'s lines in a binding row; None if unrecorded or tied."""
    from .git_indexer.agent_provenance import _MODEL_ID_MAXLEN, _dominant

    lines: Counter[str] = Counter()
    for session in row.get("sessions") or []:
        if not isinstance(session, dict) or session.get("agent") != agent:
            continue
        model, files = session.get("model"), session.get("files")
        if isinstance(model, str) and model.strip() and isinstance(files, dict):
            count = sum(len(n) for n in files.values() if isinstance(n, list))
            lines[model.strip()[:_MODEL_ID_MAXLEN]] += count
    return _dominant(+lines)


def _git_ai_notes_log(repo: object, commit_limit: int | None) -> str:
    """The raw ``refs/notes/ai`` log, or ``""`` when the ref is absent or git fails."""
    try:
        if not repo.git.for_each_ref("refs/notes/ai"):  # type: ignore[attr-defined]
            return ""
    except Exception:
        return ""

    try:
        # ``%N`` is the note body; the leading ``%x00``/``%x1f`` mirror the main
        # walk's record/field separators so multi-line notes parse unambiguously.
        args = ["--no-merges", "--notes=ai", "--format=%x00%H%x1f%N"]
        if commit_limit is not None:
            args.insert(0, f"-{commit_limit}")
        return repo.git.log(*args)  # type: ignore[attr-defined, no-any-return]
    except Exception as exc:
        logger.warning("git_ai_notes_load_failed", error=str(exc))
        return ""


#: Cache file name under the repository's ``.repowise`` directory, and the
#: shape version it carries. Bump the version when ``_LOG_FORMAT`` or the
#: record layout changes, so an older cache is re-walked rather than misread.
_WINDOW_CACHE_NAME = "commit_window_cache.json"
#: Each deep region's records, cached the same way: the first region in
#: ``commit_deep_cache.json``, region ``n`` (from 2) in ``commit_deep_cache_<n>.json``.
_DEEP_CACHE_NAME = "commit_deep_cache.json"
#: Matches every deep region's file (:func:`_deep_cache_name`).
_DEEP_CACHE_GLOB = "commit_deep_cache*.json"
_WINDOW_CACHE_VERSION = 4  # v4: records read under other attributes or settings are out
#: Past this many scattered commits the cache lacks, one full walk beats patching it.
_MAX_PATCHED_COMMITS = 2_000
#: A run of at least this many adjacent missing commits is read with one ranged
#: walk (``--skip``/``-N``), which diffs only the run. Deepening the window
#: leaves one such run below the cached commits however deep the jump.
_MIN_WALKED_RUN = 400
#: Each ranged walk re-traverses (without diffing) every commit above its run,
#: so past this many runs one full walk is cheaper. A deeper window, with or
#: without new commits on top, leaves at most two.
_MAX_WALKED_RUNS = 8
#: A message line that reads as a numstat row, for ``git log -E --grep``.
_ROW_IN_MESSAGE = "^([0-9]+|-)\t([0-9]+|-)\t"
#: The path of a numstat row.
_ROW_PATH = re.compile(r"^(?:\d+|-)\t(?:\d+|-)\t(.+)$", re.MULTILINE)
#: Commits per ``git log --no-walk`` call, well inside the Windows command-line limit.
_PATCH_CHUNK = 400


def _deep_cache_name(region: int) -> str:
    """The cache file of deep region *region* (1 is the region just below the window)."""
    return _DEEP_CACHE_NAME if region <= 1 else f"commit_deep_cache_{region}.json"


def _record_sha(record: str) -> str:
    from .git_indexer import _FIELD_SEP

    return record.split(_FIELD_SEP, 1)[0].strip()


def _record_has_parents(record: str) -> bool:
    """Whether the record lists a parent (``%P``, the eighth field)."""
    from .git_indexer import _FIELD_SEP

    parts = record.split(_FIELD_SEP, 8)
    return len(parts) > 8 and bool(parts[7].strip())


def _window_records(
    repo: object,
    depth: int,
    cache_dir: Path | None,
    *,
    skip: int = 0,
    cache_writable: bool = True,
    cache_name: str = _WINDOW_CACHE_NAME,
    head: str | None = None,
) -> list[str]:
    """The raw log records of ``depth`` non-merge commits after the newest *skip*.

    Git computes ``--numstat`` for every commit in the slice, and on a
    repository with wide or many commits that walk costs seconds however few
    commits are new. With *cache_dir* the last walk's records are kept beside
    the index. A commit's record depends only on the commit and on the few
    repository settings :func:`_record_context` fingerprints, so the next call
    asks git only for the slice's order (``%H``, no diff) and diffs just the
    commits the cache lacks. The order comes from git itself, so the result is
    the fresh walk's whatever the commit dates, rebases, force pushes or branch
    switches did in between. ``cache_writable=False`` reads the cache but
    leaves it as it was, for the commands that only read the repo.

    Every failure on the cache path falls back to the full walk; the cache can
    only ever save time, never change the answer.

    *head*, when given, is HEAD's sha already resolved. Worker threads pass it:
    resolving it goes through the repo's one ``cat-file`` pipe, which two
    threads must not share.
    """
    window = [f"--skip={skip}", f"-{depth}"] if skip else [f"-{depth}"]
    if cache_dir is None:
        return _log_records(repo, *window)

    cache_path = Path(cache_dir) / cache_name
    try:
        head = head or repo.head.commit.hexsha  # type: ignore[attr-defined]
        context = _record_context(repo, head)
    except Exception:
        return _log_records(repo, *window)

    try:
        cached = _cached_window_records(repo, cache_path, head, context, skip, depth)
    except Exception:
        cached = _CachedWindow(None, at_head=False)
    records = cached.records
    if records is None:
        # The sha, not ``HEAD``: a HEAD moved meanwhile must not be cached under it.
        records = _log_records(repo, head, *window)
    logger.debug("commit_slice_read", skip=skip, depth=depth, from_cache=cached.records is not None)
    if cache_writable and not cached.at_head:
        key = {"head": head, "context": context, "skip": skip, "depth": depth}
        key["strays"] = cached.strays or _stray_attributes(repo, records)
        _write_window_cache(cache_path, key, bool(_shallow_commits(repo)), records)
    return records


def _write_window_cache(cache_path: Path, key: dict, shallow: bool, records: list[str]) -> None:
    try:
        from repowise.core.fsutils import atomic_write_text

        payload = {"version": _WINDOW_CACHE_VERSION, **key, "shallow": shallow}
        atomic_write_text(cache_path, json.dumps({**payload, "records": records}))
    except Exception as exc:
        logger.debug("commit_window_cache_write_failed", error=str(exc))


def _log_records(repo: object, *revisions: str) -> list[str]:
    """The non-empty raw ``--numstat`` log records git returns for *revisions*."""
    from .git_indexer import _LOG_FORMAT, _RECORD_SEP

    # ``-M`` explicitly: the rename trail needs rename rows whatever the
    # repository's ``diff.renames`` says.
    raw = repo.git.log(  # type: ignore[attr-defined]
        *revisions, "-M", "--numstat", "--no-merges", f"--format={_LOG_FORMAT}"
    )
    # Without the trailing newline, which only the last record of a call lacks,
    # a record reads the same whichever call it came from.
    return [rec.rstrip("\n") for rec in raw.split(_RECORD_SEP) if rec.strip()]


def _record_context(repo: object, head: str) -> str:
    """A fingerprint of what, besides the commit, shapes a record's text.

    ``%aN``/``%cN`` follow the ``.mailmap`` at HEAD, replace refs and grafts
    change parents and diffs, and a few settings change the rendered paths, the
    rename rows or, like the attribute files, how a file's lines are counted. A
    cache taken under another fingerprint is not reused.
    """
    git = repo.git  # type: ignore[attr-defined]
    names = (
        r"^(mailmap\.|core\.(quotepath|bigfilethreshold|attributesfile|ignorecase)$"
        r"|log\.show(root|signature)$|diff\.(renamelimit|ignoresubmodules|orderfile)$"
        r"|diff\.(.*\.)?(algorithm|binary)$|submodule\..*\.ignore$|i18n\.logoutputencoding$)"
    )
    settings = _git_or_empty(git.config, "--get-regexp", names)
    parts = [
        _git_or_empty(git.rev_parse, "-q", "--verify", f"{head}:.mailmap"),
        settings,
        _git_or_empty(git.for_each_ref, "refs/replace"),
        _read_or_empty(_git_dir(repo), "info", "grafts"),
    ]
    if blob := "mailmap.blob" in settings and _git_or_empty(git.config, "--get", "mailmap.blob"):
        parts.append(_git_or_empty(git.rev_parse, "-q", "--verify", blob))
    if files := _files_git_reads(repo, settings):
        parts.append(files)
    return hashlib.sha256("\0".join(parts).encode("utf-8", "surrogateescape")).hexdigest()


def _files_git_reads(repo: object, settings: str) -> str:
    """The files on disk that decide any commit's names and line counts; ``""`` without one.

    A ``.gitattributes`` counts in each folder of the working tree with a tracked
    file, tracked itself or not (:func:`_stray_attributes` has the others), and a
    ``.mailmap`` before it is committed. Not seen: the default attributes file on
    a Windows with no ``HOME`` whose ``HOMEDRIVE`` is not the profile's.
    *settings* is git's own listing: it is asked for a path only where one is set.
    """
    git = repo.git  # type: ignore[attr-defined]
    root = getattr(repo, "working_tree_dir", None) or ""
    # By name, not by place: the records stay good when the checkout moves.
    found = {"info/attributes": Path(_git_dir(repo) or root, "info", "attributes")}
    digests = []
    if root:
        listing = git.ls_files("-s", "-z", "--full-name", "--", ":(top)")
        tracked = [entry.partition("\t") for entry in listing.split("\0")]
        # Git reads the staged one where the disk has none.
        git_reads = (".gitattributes", ".gitmodules")
        digests = [blob + path for blob, _, path in tracked if path.endswith(git_reads)]
        names = [f"{folder}/.gitattributes" for folder in _folders(path for *_, path in tracked)]
        for name in (".mailmap", ".gitmodules", ".gitattributes", *names):
            found[name] = Path(root, name)
    home = os.environ.get("HOME") or Path.home()  # as git: Windows may have both
    config = Path(os.environ.get("XDG_CONFIG_HOME") or Path(home, ".config"))
    found["core.attributesfile"] = config / "git" / "attributes"
    for name in ("core.attributesfile", "mailmap.file"):
        if name in settings and (own := _git_or_empty(git.config, "--type=path", "--get", name)):
            found[name] = Path(root, own)
    for name, path in found.items():
        with contextlib.suppress(OSError):  # most folders have none
            digests.append(f"{name}\0{hashlib.sha256(path.read_bytes()).hexdigest()}")
    return "\0".join(digests)


def _stray_attributes(repo: object, records: list[str]) -> bool:
    """Whether a folder of *records* with no tracked file left has a ``.gitattributes`` on disk.

    Git heeds it for the folder's old commits, and :func:`_files_git_reads` does not know it.
    """
    root = getattr(repo, "working_tree_dir", None)
    if not root:
        return False
    try:
        named = _folders(_paths_named(records))
        found = {name for name in named if os.path.isfile(f"{root}/{name}/.gitattributes")}
        listing = repo.git.ls_files("-z", "--full-name", "--", ":(top)") if found else ""  # type: ignore[attr-defined]
        return not found.issubset(_folders(listing.split("\0")))
    except Exception as exc:  # not known, so not relied on
        logger.debug("stray_attributes_unknown", error=str(exc))
        return True


def _paths_named(records: list[str]) -> set[str]:
    """Every path in the numstat rows of *records*, a rename's old and new one too."""
    from .git_indexer import _extract_rename_paths

    paths = {row for record in records for row in _ROW_PATH.findall(record)}
    for row in [path for path in paths if " => " in path]:
        paths.update(path for path in _extract_rename_paths(row, set()) if path)
    for quoted in [path for path in paths if path.startswith('"')]:
        raw = quoted.strip('"').encode("utf-8", "surrogateescape").decode("unicode_escape")
        paths.add(raw.encode("latin-1").decode("utf-8", "surrogateescape"))
    return paths


def _folders(paths: Iterable[str]) -> list[str]:
    """Every folder above *paths*, the top one left out."""
    folders = {path.rpartition("/")[0] for path in paths}
    for folder in list(folders):
        while folder := folder.rpartition("/")[0]:
            folders.add(folder)
    return sorted(folders - {""})


def _git_or_empty(command: Callable[..., str], *args: str) -> str:
    """The command's output, or ``""`` when git exits non-zero (nothing set)."""
    try:
        return command(*args)
    except Exception:
        return ""


def _git_dir(repo: object) -> str | None:
    """The repository's shared git directory (a worktree's common dir)."""
    return getattr(repo, "common_dir", None) or getattr(repo, "git_dir", None)


def _read_or_empty(git_dir: str | None, *parts: str) -> str:
    if not git_dir:
        return ""
    try:
        return Path(git_dir, *parts).read_text(encoding="utf-8")
    except OSError:
        return ""


class _CachedWindow(NamedTuple):
    records: list[str] | None  # None: the cache cannot serve
    at_head: bool  # the cache was already taken at HEAD, so nothing to rewrite
    strays: bool = False  # some were kept while :func:`_stray_attributes` held


def _cached_window_records(
    repo: object, cache_path: Path, head: str, context: str, skip: int, depth: int
) -> _CachedWindow:
    """The slice's records, taken from the cache wherever a commit's record is there.

    Raises on an unreadable cache; the caller treats that as a miss.
    """
    cached = json.loads(cache_path.read_text(encoding="utf-8"))
    if (
        cached.get("version") != _WINDOW_CACHE_VERSION
        or cached.get("context") != context
        or not isinstance(cached.get("records"), list)
    ):
        return _CachedWindow(None, at_head=False)
    if _taken_at_head(repo, cached, head, skip, depth):
        return _CachedWindow(list(cached["records"]), at_head=True)

    order = _slice_order(repo, head, skip, depth)
    pool = _reusable_records(repo, cached["records"], cached.get("shallow") is not False)
    strays = cached.get("strays") is not False
    return _CachedWindow(_patched(repo, order, pool, head, skip), at_head=False, strays=strays)


def _taken_at_head(repo: object, cached: dict, head: str, skip: int, depth: int) -> bool:
    """Whether the cache is this very slice, from a full clone that is still full."""
    same_slice = (cached.get("head"), cached.get("skip"), cached.get("depth")) == (
        head,
        skip,
        depth,
    )
    return same_slice and cached.get("shallow") is False and not _shallow_commits(repo)


def _patched(
    repo: object, order: list[str], pool: dict[str, str], head: str, skip: int
) -> list[str] | None:
    """*order*'s records, diffing only the commits *pool* lacks; ``None`` to walk afresh.

    *order* is the slice of ``head``'s walk that starts *skip* commits down. A
    long run of adjacent missing commits (a deeper window, or many new
    commits) is read with one ranged walk over the same revisions, so it
    costs what diffing those commits costs and nothing more. The rest are
    diffed by sha, which pays per call and so stops at
    :data:`_MAX_PATCHED_COMMITS`. A ranged walk whose shas are not exactly the
    run's is a miss, never a guess.
    """
    runs = _missing_runs(order, pool)
    long_runs = [(start, end) for start, end in runs if end - start >= _MIN_WALKED_RUN]
    scattered = [
        sha for start, end in runs if end - start < _MIN_WALKED_RUN for sha in order[start:end]
    ]
    if len(scattered) > _MAX_PATCHED_COMMITS or len(long_runs) > _MAX_WALKED_RUNS:
        return None
    if not _walk_runs(repo, order, long_runs, pool, head, skip):
        return None
    for start in range(0, len(scattered), _PATCH_CHUNK):
        chunk = scattered[start : start + _PATCH_CHUNK]
        for record in _log_records(repo, "--no-walk=unsorted", *chunk):
            pool[_record_sha(record)] = record
    if any(sha not in pool for sha in order):
        return None
    return [pool[sha] for sha in order]


def _walk_runs(
    repo: object,
    order: list[str],
    runs: list[tuple[int, int]],
    pool: dict[str, str],
    head: str,
    skip: int,
) -> bool:
    """Read each run of *order* into *pool* with one ranged walk; ``False`` on any mismatch."""
    for start, end in runs:
        records = _log_records(repo, head, f"--skip={skip + start}", f"-{end - start}")
        if [_record_sha(record) for record in records] != order[start:end]:
            return False
        pool.update(zip(order[start:end], records, strict=True))
    return True


def _missing_runs(order: list[str], pool: dict[str, str]) -> list[tuple[int, int]]:
    """``(start, end)`` positions in *order* of each maximal run of shas *pool* lacks."""
    runs: list[tuple[int, int]] = []
    start: int | None = None
    for position, sha in enumerate(order):
        if sha in pool:
            if start is not None:
                runs.append((start, position))
                start = None
        elif start is None:
            start = position
    if start is not None:
        runs.append((start, len(order)))
    return runs


def _slice_order(repo: object, head: str, skip: int, depth: int) -> list[str]:
    """The slice's commit shas in the full walk's order: one cheap pass with no diff."""
    args = [f"--skip={skip}"] if skip else []
    return repo.git.rev_list(head, *args, f"-{depth}", "--no-merges").split()  # type: ignore[attr-defined]


def _reusable_records(repo: object, records: list[str], taken_shallow: bool) -> dict[str, str]:
    """Cached records by sha, less those whose diff depends on the clone's depth.

    A shallow clone's boundary commits show no parent and diff against the
    empty tree, so their record changes when the clone is deepened or cut
    elsewhere. Current boundary commits are always asked of git again, and so
    is every parentless record a shallow clone wrote (*taken_shallow*); in a
    cache from a full clone a parentless record is a true root.
    """
    shallow = _shallow_commits(repo)
    pool: dict[str, str] = {}
    for record in records:
        sha = _record_sha(record)
        if sha and sha not in shallow and (not taken_shallow or _record_has_parents(record)):
            pool[sha] = record
    return pool


def _readable_records(
    repo: object, cache_path: Path, context: str, wanted: set[str]
) -> dict[str, str]:
    """The *wanted* records in one cache file, if all of it was read as git reads today."""
    cached = json.loads(cache_path.read_text(encoding="utf-8"))
    taken = cached["version"], cached["context"], cached["strays"]
    if taken != (_WINDOW_CACHE_VERSION, context, False):
        return {}
    records = [record for record in cached["records"] if _record_sha(record) in wanted]
    if _stray_attributes(repo, records):
        return {}
    return _reusable_records(repo, records, cached.get("shallow") is not False)


def cached_records(
    repo: object, cache_dir: Path | None, head: str, wanted: Iterable[str]
) -> dict[str, str]:
    """The raw records of the *wanted* non-merge commits the caches under *cache_dir* hold, by sha.

    Only what a fresh walk at *head* would print the same, and only records whose
    rows cannot be lines of the message; ``{}`` when nothing is.
    """
    if cache_dir is None:
        return {}
    signed = _git_or_empty(repo.git.config, "--type=bool", "--get", "log.showSignature")  # type: ignore[attr-defined]
    if signed == "true":
        return {}  # what gpg says is printed among the records
    pool: dict[str, str] = {}
    lacking = set(wanted)
    context = None
    for path in (Path(cache_dir, _WINDOW_CACHE_NAME), *Path(cache_dir).glob(_DEEP_CACHE_GLOB)):
        if not lacking:
            break
        try:
            context = context or _record_context(repo, head)
            pool.update(_readable_records(repo, path, context, lacking))
            lacking.difference_update(pool)
        except Exception as exc:  # absent or unreadable: those commits are asked of git
            logger.debug("commit_cache_unread", path=path.name, error=str(exc))
    if not pool:
        return {}
    try:
        # A commit without a diff ends in its message, and the kept text alone does not say so.
        quoting = repo.git.log(  # type: ignore[attr-defined]
            "--no-merges", "-E", f"--grep={_ROW_IN_MESSAGE}", "--format=%H", head
        )
    except Exception:
        return {}
    for sha in quoting.split():
        pool.pop(sha, None)
    return pool


def split_history(
    repo: object, cache_dir: Path | None, head: str, count: int
) -> tuple[list[str], list[tuple[int, int]]] | None:
    """*head*'s *count* non-merge commits: the records at hand, and the slices to walk.

    A slice is ``(skip, count)``. ``None`` when one walk over everything is cheaper.
    """
    if cache_dir is None:
        return None
    order = _slice_order(repo, head, 0, count)
    pool = cached_records(repo, cache_dir, head, order)
    if not pool:
        return None
    runs = _missing_runs(order, pool)
    if len(runs) > _MAX_WALKED_RUNS:
        return None
    return [pool[sha] for sha in order if sha in pool], [(a, b - a) for a, b in runs]


def _shallow_commits(repo: object) -> set[str]:
    """The boundary commits of a shallow clone; empty for a full clone."""
    return set(_read_or_empty(_git_dir(repo), "shallow").split())


def _report(stats_sink: dict[str, int | bool] | None, *, succeeded: bool, commits: int) -> None:
    if stats_sink is not None:
        stats_sink.update(succeeded=succeeded, commits=commits)


def _depth_newer_than(
    repo: object,
    commit_limit: int,
    since_ts: int,
    *,
    known_shas: frozenset[str] | set[str] | None = None,
) -> int | None:
    """How deep in the window the commits newer than *since_ts* reach.

    ``None`` when git fails. A ``%H %ct``-only pass is cheap next to the numstat
    walk, and both traverse the same revisions in the same order, so every
    commit past this depth is one the walk's ``ts <= since_ts`` check drops.
    """
    fmt = "%H %ct" if known_shas is not None else "%ct"
    try:
        lines = repo.git.log(  # type: ignore[attr-defined]
            f"-{commit_limit}", "--no-merges", f"--format={fmt}"
        ).splitlines()
    except Exception as exc:
        logger.warning("repo_commit_index_failed", error=str(exc))
        return None
    return max(
        (
            position + 1
            for position, line in enumerate(lines)
            if _entry_needed(line, since_ts, known_shas)
        ),
        default=0,
    )


def _entry_needed(
    entry: str,
    since_ts: int,
    known_shas: frozenset[str] | set[str] | None,
) -> bool:
    parts = entry.split()
    if not parts:
        return False
    if len(parts) == 1:
        return _stamp_after(parts[0], since_ts, allow_equal=known_shas is not None)
    sha, stamp = parts[0], parts[1]
    try:
        val = int(stamp)
    except ValueError:
        return True
    if val > since_ts:
        return True
    if val == since_ts:
        return sha not in (known_shas if known_shas is not None else ())
    return False


def _stamp_after(stamp: str, since_ts: int, *, allow_equal: bool = False) -> bool:
    try:
        val = int(stamp)
        return val >= since_ts if allow_equal else val > since_ts
    except ValueError:  # unparseable stamp: keep it in the window
        return True


def _numstat_counts(cols: list[str]) -> tuple[int, int]:
    """``(added, deleted)`` of one numstat row; binary (``-``) and garbled rows count 0."""
    try:
        added = int(cols[0]) if cols[0] != "-" else 0
        deleted = int(cols[1]) if cols[1] != "-" else 0
    except ValueError:
        return 0, 0
    return added, deleted


def _parse_numstat(
    numstat_lines: list[str],
) -> tuple[list[tuple[str, int, int]], list[tuple[str, str]]]:
    """A commit's ``(path, added, deleted)`` rows and its ``(old, new)`` renames.

    A rename row's churn goes to the new path.
    """
    from .git_indexer import _extract_rename_paths

    changes: list[tuple[str, int, int]] = []
    moved: list[tuple[str, str]] = []
    for line in numstat_lines:
        cols = line.split("\t")
        if len(cols) < 3:
            continue
        target = cols[2]
        if "=>" in target:
            old_path, new_path = _extract_rename_paths(target, set())
            if old_path and new_path:
                moved.append((old_path, new_path))
            target = new_path or target
        changes.append((target, *_numstat_counts(cols)))
    return changes, moved


def _resolved(
    changes: list[tuple[str, int, int]], renames: RenameTrail | None
) -> list[tuple[str, int, int]]:
    """*changes* filed under each path's name at HEAD."""
    if renames is None:
        return changes
    return [(renames.resolve(target), added, deleted) for target, added, deleted in changes]


def _pure_moves(
    changes: list[tuple[str, int, int]],
    moved: list[tuple[str, str]],
    renames: RenameTrail | None,
) -> set[str]:
    """Paths (at HEAD) this commit only moved: a rename row with no lines changed."""
    moved_to = {new_path for _old, new_path in moved}
    return {
        renames.resolve(target) if renames is not None else target
        for target, added, deleted in changes
        if target in moved_to and added == 0 and deleted == 0
    }


def _record_moves(renames: RenameTrail | None, moved: list[tuple[str, str]]) -> None:
    # Only after the commit's own paths are resolved (see RenameTrail).
    if renames is not None:
        for old_path, new_path in moved:
            renames.record(old_path, new_path)


class _CommitLabeler:
    """Labels each walked commit's agent provenance, once per commit.

    git-ai notes are read to *note_depth* (``{}`` unless the repo uses them);
    the map is read by sha, so a wider notes pass buys nothing. A caller may
    share its classifier and trace index so the trace file is read once per
    index. With *sink*, every labelled commit is also appended as a raw row.
    """

    def __init__(
        self,
        repo: object,
        note_depth: int,
        classifier: object | None,
        trace_index: object | None,
        sink: list[dict] | None = None,
    ) -> None:
        from .git_indexer.agent_provenance import AgentProvenanceClassifier, AgentTraceIndex

        self._classifier = classifier if classifier is not None else AgentProvenanceClassifier()
        enabled = getattr(self._classifier, "enabled", True)
        self._notes = load_git_ai_note_agents(repo, note_depth) if enabled else {}
        if not enabled:
            trace_index = AgentTraceIndex()
        self._trace_index = trace_index if trace_index is not None else AgentTraceIndex.load(repo)
        self._sink = sink

    def label(self, header: dict, changes: list[tuple[str, int, int]]) -> AgentProvenance:
        from .git_indexer.agent_provenance import classify_commit

        prov, trace_hit = classify_commit(
            self._classifier, header, {t for t, _, _ in changes}, self._notes, self._trace_index
        )
        if self._sink is not None:
            note = self._notes.get(header["sha"])
            self._sink.append(_sink_row(header, changes, prov, trace_hit, note))
        return prov


def _sink_row(
    header: dict,
    changes: list[tuple[str, int, int]],
    prov: AgentProvenance,
    trace_hit: tuple[str, str, str | None] | None,
    note: GitAiNote | None = None,
) -> dict:
    return {
        "sha": header["sha"],
        "author_name": header["author_name"],
        "author_email": header["author_email"],
        "ts": header["ts"],
        "tz_offset_minutes": header.get("tz_offset_minutes"),
        "subject": header["subject"],
        "changes": changes,
        "agent_name": prov.agent,
        "agent_autonomy_tier": prov.autonomy_tier,
        "agent_channel": prov.channel,
        "agent_confidence": prov.confidence,
        "attribution": prov.attribution,
        # Model id only from the record whose channel won: a
        # service-identity match carries none.
        "agent_model_id": _winning_model(prov, trace_hit, note),
    }


def _winning_model(
    prov: AgentProvenance,
    trace_hit: tuple[str, str, str | None] | None,
    note: GitAiNote | None,
) -> str | None:
    if trace_hit and prov.channel == "agent_trace":
        return trace_hit[2]
    if note and prov.agent and prov.channel == note.source:
        return note.model
    return None


class _FileBuckets:
    """Per-file commit records, newest first, for *files* only.

    With *cap*, a file stops collecting once it holds that many records.
    """

    def __init__(self, files: set[str], cap: int | None = None) -> None:
        self.files = files
        self.cap = cap
        self.records: dict[str, list[_CommitRec]] = {}

    def add(
        self,
        header: dict,
        prov: AgentProvenance,
        changes: list[tuple[str, int, int]],
        pure_moves: set[str],
    ) -> None:
        """File one commit under each of its changed paths that is tracked here."""
        from .git_indexer import _CommitRec
        from .git_indexer.records import commit_credit

        credit = commit_credit(header)
        for target, added, deleted in changes:
            if target not in self.files:
                continue
            records = self.records.setdefault(target, [])
            if self.cap is None or len(records) < self.cap:
                records.append(
                    _CommitRec(
                        sha=header["sha"],
                        author_name=header["author_name"],
                        author_email=header["author_email"],
                        ts=header["ts"],
                        is_merge=header["is_merge"],
                        subject=header["subject"],
                        body=header["body"],
                        changelist=header.get("changelist"),
                        added=added,
                        deleted=deleted,
                        agent=prov.agent,
                        agent_tier=prov.autonomy_tier,
                        attribution=prov.attribution,
                        pure_move=target in pure_moves,
                        credit=credit,
                    )
                )


def load_commit_index(
    repo: object,
    commit_limit: int,
    indexable_files: set[str],
    *,
    commit_sink: list[dict] | None = None,
    since_ts: int | None = None,
    known_shas: set[str] | None = None,
    provenance_classifier: object | None = None,
    trace_index: object | None = None,
    cache_dir: Path | None = None,
    cache_writable: bool = True,
    stats_sink: dict[str, int | bool] | None = None,
    renames: RenameTrail | None = None,
) -> dict[str, list[_CommitRec]]:
    """Bucket every commit in the recent history by the files it touched.

    *commit_limit* caps the depth (newest first); *indexable_files* is
    the allowlist of paths the caller will later read. Files outside
    this set are silently dropped — they are still seen by co-change
    detection upstream, but per-file metadata is only produced for the
    indexable set so there is no benefit to retaining their commits
    here.

    Returns a dict mapping ``file_path → [commit records, newest first]``.
    Files with no commits in the window simply aren't present in the
    dict; callers should treat ``KeyError`` / ``get(file, [])`` as
    "no recorded history" rather than an error.

    When *commit_sink* is supplied, each parsed commit is appended to it as a
    raw dict (``sha``, ``author_name``, ``author_email``, ``ts``, ``subject``,
    and ``changes`` — the full ``(path, added, deleted)`` list across *all*
    files in the commit, not just the indexable subset, so change diffusion is
    measured against the real footprint). This rides the same single walk —
    no extra git pass — and lets the caller build per-commit rows downstream
    (see :mod:`git_indexer.commit_rows`).

    When *since_ts* is supplied (unix seconds), commits at or before it are
    skipped — used by the incremental path to capture only commits newer than
    the newest already-persisted one, so the commits surface stays current
    without re-walking the full window. Default (``None``) processes the whole
    depth.

    *provenance_classifier* (an
    :class:`~.git_indexer.agent_provenance.AgentProvenanceClassifier`) labels
    each commit's agent provenance once per commit — pure in-memory regex on
    the already-parsed record, no extra git pass. ``None`` uses the built-in
    pattern registry; callers with repo-local pattern extensions pass the
    config-aware instance instead.

    *cache_dir*, when given, keeps the window's raw records between runs so
    only the commits since the last walk are asked of git (see
    :func:`_window_records`). Ignored with *since_ts*, whose own bound already
    keeps that walk short.

    *renames*, when given, files each commit under the path its file has at
    HEAD and learns the window's renames, so a deeper walk can continue it.
    The commit sink keeps the paths as the commit wrote them.

    Failures (git unavailable, corrupt log output, etc.) return an
    empty dict so the caller can fall back to per-file indexing.
    """
    _report(stats_sink, succeeded=False, commits=0)

    # With *since_ts* only the prefix newer than it is asked of git; the
    # ``ts <= since_ts`` check in the walk stays, this only stops git from
    # diffing commits whose fate is already known.
    depth = commit_limit
    if since_ts is not None:
        newer = _depth_newer_than(repo, commit_limit, since_ts, known_shas=known_shas)
        if newer is None:
            return {}
        depth = newer
        if depth == 0:
            _report(stats_sink, succeeded=True, commits=0)
            logger.debug(
                "repo_commit_index_built",
                commits_parsed=0,
                files_with_history=0,
                indexable_files=len(indexable_files),
            )
            return {}

    try:
        records = _window_records(
            repo,
            depth,
            cache_dir if since_ts is None else None,
            cache_writable=cache_writable,
        )
    except Exception as exc:
        logger.warning("repo_commit_index_failed", error=str(exc))
        return {}

    if not records:
        _report(stats_sink, succeeded=True, commits=0)
        return {}

    labeler = _CommitLabeler(repo, depth, provenance_classifier, trace_index, commit_sink)
    buckets = _FileBuckets(indexable_files)
    commits_parsed = 0
    for header, numstat_lines in _commits_after(records, since_ts, known_shas=known_shas):
        commits_parsed += 1
        # The full footprint (every file, not just the indexable subset): the
        # agent-trace overlap check and the commit sink both need it.
        commit_changes, moved = _parse_numstat(numstat_lines)
        prov = labeler.label(header, commit_changes)
        buckets.add(
            header,
            prov,
            _resolved(commit_changes, renames),
            _pure_moves(commit_changes, moved, renames),
        )
        _record_moves(renames, moved)

    logger.debug(
        "repo_commit_index_built",
        commits_parsed=commits_parsed,
        files_with_history=len(buckets.records),
        indexable_files=len(indexable_files),
    )
    _report(stats_sink, succeeded=True, commits=commits_parsed)
    return buckets.records


def _commits_after(
    records: list[str],
    since_ts: int | None,
    *,
    known_shas: set[str] | None = None,
) -> Iterator[tuple[dict, list[str]]]:
    """``(header, numstat_lines)`` of each parseable record newer than *since_ts*.

    Skips rather than stops at an older commit: the walk is newest first, but
    commit times can be slightly out of order. When *known_shas* is supplied,
    commits occurring at *since_ts* whose shas are not in *known_shas* are
    retained so same-second commits are not dropped (#6150).
    """
    from .git_indexer import _parse_commit_record

    for record in records:
        parsed = _parse_commit_record(record)
        if parsed is None:
            continue
        ts = parsed[0]["ts"]
        sha = parsed[0].get("sha")
        if since_ts is None:
            yield parsed
        elif known_shas is not None:
            if ts > since_ts or (ts == since_ts and sha not in known_shas):
                yield parsed
        elif ts > since_ts:
            yield parsed


def load_deep_commit_index(
    repo: object,
    per_file_limit: int,
    wanted_files: set[str],
    *,
    skip: int,
    deep_limit: int,
    provenance_classifier: object | None = None,
    trace_index: object | None = None,
    stats_sink: dict[str, int | bool] | None = None,
    renames: RenameTrail | None = None,
    cache_dir: Path | None = None,
    cache_writable: bool = True,
    cache_name: str = _DEEP_CACHE_NAME,
    records: list[str] | None = None,
) -> dict[str, list[_CommitRec]]:
    """Bucket commits OLDER than the recent window for *wanted_files* only.

    Walks ``git log --skip=<skip> -<deep_limit>`` — the region strictly
    beyond what :func:`load_commit_index` parsed (``--skip`` counts after
    ``--no-merges`` filtering, exactly like the window walk's ``-N`` cap,
    so the two regions partition the history with no gap or overlap).

    *wanted_files* is the set of indexable paths the window index missed;
    only their commits are retained, newest first, capped at
    *per_file_limit* per file — mirroring the per-file fallback's
    ``git log -<limit> -- <file>`` cap. One subprocess replaces one
    fallback spawn per missed file, which dominates the git phase on
    repos whose history is much deeper than the window.

    Churn comes from the repo-wide diff (rename rows attribute edit churn
    through the rename) rather than the pathspec-limited fallback diff (which
    shows a rename as a whole-file addition). All three rename-free lanes use
    ``--no-merges`` so changing lanes cannot change the retained commit set.
    That makes deep-bucketed files CONSISTENT with window-indexed files,
    which always had repo-walk semantics. *renames* continues the newer
    walks' rename trail, so a pre-rename commit here lands under the current
    name. Files absent from this bucket (history deeper than *deep_limit*)
    keep the per-file fallback path.

    Failures return an empty dict; every missed file then falls back to
    the per-file path.

    *cache_dir* keeps this region's records between runs in *cache_name*
    (see :func:`_window_records`), so an update diffs only the commits that
    entered the region since the last walk.

    *records*, when given, are this region's raw records already read (see
    :class:`_RegionReader`); no git runs then.
    """
    if not wanted_files:
        return {}
    _report(stats_sink, succeeded=False, commits=0)

    if records is None:
        try:
            records = _window_records(
                repo,
                deep_limit,
                cache_dir,
                skip=skip,
                cache_writable=cache_writable,
                cache_name=cache_name,
            )
        except Exception as exc:
            logger.warning("deep_commit_index_failed", error=str(exc))
            return {}

    if not records:
        _report(stats_sink, succeeded=True, commits=0)
        return {}

    labeler = _CommitLabeler(repo, skip + deep_limit, provenance_classifier, trace_index)
    buckets = _FileBuckets(wanted_files, cap=per_file_limit)
    commits_parsed = 0
    for header, numstat_lines in _commits_after(records, None):
        commits_parsed += 1
        raw_changes, moved = _parse_numstat(numstat_lines)
        changes = _resolved(raw_changes, renames)
        pure_moves = _pure_moves(raw_changes, moved, renames)
        _record_moves(renames, moved)
        # Only commits touching a wanted file pay for provenance (the window
        # walk classifies every commit because the commit sink needs labels).
        if any(target in wanted_files for target, _, _ in changes):
            buckets.add(header, labeler.label(header, changes), changes, pure_moves)

    logger.debug(
        "deep_commit_index_built",
        commits_parsed=commits_parsed,
        files_bucketed=len(buckets.records),
        wanted_files=len(wanted_files),
        skip=skip,
    )
    _report(stats_sink, succeeded=True, commits=commits_parsed)
    return buckets.records


def _underfilled(sample: HistorySample, indexable_files: set[str], per_file_limit: int) -> set[str]:
    return {path for path in indexable_files if len(sample.commits.get(path, ())) < per_file_limit}


#: Deep regions read at once. Git diffs each region on one core, the regions
#: are independent, and only their parse must run in order (the rename trail),
#: so reading a few ahead turns the deep walk's wall time from their sum into
#: roughly the slowest few (four ClickHouse regions: 103 s together, 101 s alone).
_DEEP_READ_AHEAD = 4


class _RegionReader:
    """Reads deep regions' raw records on worker threads, in region order.

    *regions* maps a region number to its ``(skip, cache_name)``. A region is
    started only when the walk is at most ``ahead - 1`` regions behind it, so
    a walk that stops early leaves at most that many reads unused.
    """

    def __init__(self, read: Callable[..., list[str]], regions: dict[int, tuple[int, str]]) -> None:
        from concurrent.futures import ThreadPoolExecutor

        self._ahead = max(1, min(_DEEP_READ_AHEAD, (os.cpu_count() or 1) // 2))
        self._read = read
        self._pending = dict(sorted(regions.items()))
        self._pool = ThreadPoolExecutor(max_workers=self._ahead, thread_name_prefix="git-deep")
        self._futures: dict[int, Future[list[str]]] = {}
        self._fill()

    def _fill(self) -> None:
        while self._pending and len(self._futures) < self._ahead:
            n, (skip, name) = next(iter(self._pending.items()))
            del self._pending[n]
            self._futures[n] = self._pool.submit(self._read, skip=skip, cache_name=name)

    def take(self, region: int) -> list[str]:
        """The region's records; raises what its read raised."""
        future = self._futures.pop(region)
        self._fill()
        return future.result()

    def close(self) -> None:
        # Ceiling: reads already running when the walk stops (at most
        # ``ahead - 1``) finish in the background, cache files included;
        # killing their git process would need our own Popen in place of GitPython.
        self._pool.shutdown(wait=False, cancel_futures=True)


class _SharedWalks:
    """How far the recent and deep repo-wide walks have read into the history.

    Deep walks start below the recent window and step *step* commits at a
    time. Without a reliable history total one bounded deep walk is the safe
    limit, and unresolved files keep the per-file fallback.
    """

    def __init__(
        self,
        walk_deep: Callable[..., dict[str, list[_CommitRec]]],
        *,
        total_commits: int | None,
        recent_commits: int,
        start: int,
        step: int,
        cache_dir: Path | None = None,
        cache_writable: bool = True,
        read_region: Callable[..., list[str]] | None = None,
    ) -> None:
        self._walk_deep = walk_deep
        self._total = total_commits
        self._step = step
        self._start = start
        self._cache_dir = cache_dir
        self._cache_writable = cache_writable
        self._read_region = read_region
        self._reader: _RegionReader | None = None
        self.cursor = start
        self.deep_walked = False
        self.recent_complete = total_commits is not None and total_commits <= recent_commits

    def has_more(self) -> bool:
        if self._total is None:
            return not self.deep_walked
        return self.cursor < self._total

    def walk_next(self, sample: HistorySample, per_file_limit: int, wanted: set[str]) -> bool:
        """Top up *sample* from the next deep region; ``False`` when that walk failed."""
        stats: dict[str, int | bool] = {}
        # Ceiling: each walked region keeps its own file, and HEAD moving shifts
        # every slice, so an update rewrites one file per region. Fine for the
        # one or two regions most repositories reach; past that, one sha-keyed
        # pool shared by every region would write each record once.
        region = (self.cursor - self._start) // self._step + 1
        try:
            records = self._read_ahead(region)
        except Exception as exc:
            logger.warning("deep_commit_index_failed", error=str(exc))
            return False
        deep = self._walk_deep(
            wanted,
            skip=self.cursor,
            stats_sink=stats,
            cache_dir=self._cache_dir,
            cache_writable=self._cache_writable,
            cache_name=_deep_cache_name(region),
            records=records,
        )
        for path, records in deep.items():
            remaining = per_file_limit - len(sample.commits.get(path, ()))
            if remaining > 0 and records:
                sample.commits.setdefault(path, []).extend(records[:remaining])
                sample.deep_files.add(path)
        if not stats.get("succeeded"):
            return False
        self.deep_walked = True
        sample.deep_commits += int(stats.get("commits", 0))
        self.cursor += self._step
        return True

    def _read_ahead(self, region: int) -> list[str] | None:
        """Region *region*'s raw records, reading the next regions meanwhile.

        ``None`` without a history total: then the walk reads its one region itself.
        """
        if self._read_region is None or self._total is None:
            return None
        if self._reader is None:
            regions = {
                n: (skip, _deep_cache_name(n))
                for n, skip in enumerate(range(self.cursor, self._total, self._step), start=region)
            }
            self._reader = _RegionReader(self._read_region, regions)
        return self._reader.take(region)

    def close(self) -> None:
        if self._reader is not None:
            self._reader.close()

    def reached_root(self) -> bool:
        if self.recent_complete:
            return True
        return self.deep_walked and self._total is not None and self.cursor >= self._total

    def complete_through(self, walked_depth: int) -> int:
        return walked_depth if self._total is None else min(self._total, walked_depth)


def _region_read(
    repo: object, deep_limit: int, cache_dir: Path | None, cache_writable: bool
) -> Callable[..., list[str]] | None:
    """How worker threads read one deep region; ``None`` to read on this thread.

    HEAD is resolved here, once, so the workers never touch the repo's shared
    object pipe (see :func:`_window_records`).
    """
    head = None
    if cache_dir is not None:
        try:
            head = repo.head.commit.hexsha  # type: ignore[attr-defined]
        except Exception:
            return None
    return functools.partial(
        _window_records, repo, deep_limit, cache_dir, cache_writable=cache_writable, head=head
    )


def _settle_fallback(
    sample: HistorySample, indexable_files: set[str], per_file_limit: int, reached_root: bool
) -> None:
    """Send files the shared walks left underfilled to the per-file walk.

    Not when those walks reached the repository root: then a short history is
    the whole history.
    """
    if not reached_root:
        # Ceiling: the per-file fallback log does not follow renames, so a
        # fallback file's history still starts at its last rename. Passing the
        # trail's old names as extra pathspecs, cut at the rename time, lifts it.
        sample.fallback_files = _underfilled(sample, indexable_files, per_file_limit)
        sample.deep_files.difference_update(sample.fallback_files)
    for path in indexable_files - sample.fallback_files:
        sample.commits.setdefault(path, [])


def load_sampled_commit_index(
    repo: object,
    per_file_limit: int,
    indexable_files: set[str],
    *,
    deep_limit: int,
    deep_threshold: int,
    commit_sink: list[dict] | None = None,
    provenance_classifier: object | None = None,
    trace_index: object | None = None,
    cache_dir: Path | None = None,
    cache_writable: bool = True,
    on_commits: Callable[[int, int | None], None] | None = None,
) -> HistorySample:
    """Resolve the recent, deep, and fallback sampling lanes once.

    Increasing ``per_file_limit`` can only add retained commits for a file.
    A recent-window hit never makes a file complete by itself: the deep walk
    tops it up, and a per-file walk remains required when the shared walks
    neither fill the cap nor reach the repository root.

    *on_commits*, when given, hears ``(commits read, history total)`` before
    the first walk and after each one; the total is ``None`` when git cannot
    count the history.
    """
    from .git_indexer import RenameTrail

    total_commits = _count_non_merge_commits(repo)
    report = on_commits or (lambda _done, _total: None)
    report(0, total_commits)
    # One trail across the recent and deep walks: they partition one
    # newest-first history, so a rename seen in the window applies below it.
    renames = RenameTrail()
    recent_stats: dict[str, int | bool] = {}
    recent = load_commit_index(
        repo,
        per_file_limit,
        indexable_files,
        commit_sink=commit_sink,
        provenance_classifier=provenance_classifier,
        trace_index=trace_index,
        cache_dir=cache_dir,
        cache_writable=cache_writable,
        stats_sink=recent_stats,
        renames=renames,
    )
    sample = HistorySample(
        commits={path: list(records[:per_file_limit]) for path, records in recent.items()},
        recent_files=set(recent),
        global_commits=int(recent_stats.get("commits", 0)),
    )
    report(sample.global_commits, total_commits)
    if not recent_stats.get("succeeded"):
        sample.fallback_files = set(indexable_files)
        return sample

    walks = _SharedWalks(
        functools.partial(
            load_deep_commit_index,
            repo,
            per_file_limit,
            deep_limit=deep_limit,
            provenance_classifier=provenance_classifier,
            trace_index=trace_index,
            renames=renames,
        ),
        total_commits=total_commits,
        recent_commits=sample.global_commits,
        start=per_file_limit,
        step=deep_limit,
        cache_dir=cache_dir,
        cache_writable=cache_writable,
        read_region=_region_read(repo, deep_limit, cache_dir, cache_writable),
    )
    underfilled = _underfilled(sample, indexable_files, per_file_limit)
    try:
        while not walks.recent_complete and len(underfilled) >= deep_threshold and walks.has_more():
            if not walks.walk_next(sample, per_file_limit, underfilled):
                break
            report(sample.global_commits + sample.deep_commits, total_commits)
            underfilled = _underfilled(sample, indexable_files, per_file_limit)
    finally:
        walks.close()

    sample.history_complete_through_depth = walks.complete_through(
        sample.global_commits + sample.deep_commits
    )
    _settle_fallback(sample, indexable_files, per_file_limit, walks.reached_root())
    return sample
