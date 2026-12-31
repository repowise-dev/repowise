"""Native clone-pair detection over tree-sitter tokens.

Pipeline:

1. Tokenize every parsed file with the duplication ``tokenizer``.
2. Rolling-hash each token stream into fixed-size windows, dropping
   windows made almost entirely of literals and punctuation (data tables).
3. Bucket windows by hash; for each multi-window bucket, verify token
   equality (hash collision-proof) and that the two windows share most of
   their raw identifier names, then emit a ``ClonePair``.
4. Merge adjacent windows in the same (file_a, file_b) pair into a
   single contiguous clone region.
5. Weight active vs dormant clone pairs using
   ``git_meta_map[path]['co_change_partners_json']`` — when two files
   that contain a clone also frequently change together, the clone is
   *actively maintained duplication* and should be rated higher.

The Phase-3 plan calls for co-change correlation from day one so that
the ``dry_violation`` biomarker can rank clones by activity, not just
size.
"""

from __future__ import annotations

import posixpath
import time
from collections import Counter, defaultdict
from collections.abc import Iterable
from contextlib import closing, nullcontext
from dataclasses import dataclass, field, replace
from operator import itemgetter
from pathlib import Path
from typing import Any

import structlog

from repowise.core.cancellation import check_cancelled
from repowise.core.co_change import parse_partners
from repowise.core.code_origin import code_origin
from repowise.core.one_file import only_this_file

from ..source_fingerprint import grammar_failed
from ..source_reader import reads_working_tree
from .budget_cut import collection_order
from .limits import DuplicationDiagnostics, DuplicationLimits, looks_minified
from .rabin_karp import WindowRow
from .token_entry import tokenize_entry
from .tokenizer import decision_lines

log = structlog.get_logger(__name__)


# Tunables — locked in for v1, may move to ``HealthConfig`` later.
DEFAULT_WINDOW_TOKENS = 50
DEFAULT_MIN_LINES = 6

# Same shape with mostly different names is not copied code.
_MIN_NAME_JACCARD = 0.5

# One file's token stream: (normalized kinds, raw identifier names). The
# lists are parallel; ``names[i]`` is empty unless token ``i`` is an ``ID``.
_Stream = tuple[list[str], list[str]]

# Hash buckets are scoped to a grammar tag so Python and TypeScript windows
# with the same normalized token shape never verify together.
_BucketKey = tuple[str, int]

# One window and the file it is in.
_Window = tuple[str, WindowRow]

# One file's path and its windows.
_FileWindows = tuple[str, list[WindowRow]]


@dataclass(slots=True)
class ClonePair:
    """One verified clone region between two files (or two regions in
    the same file)."""

    file_a: str
    file_b: str
    a_start_line: int
    a_end_line: int
    b_start_line: int
    b_end_line: int
    token_count: int
    co_change_count: int = 0  # shared commits; 0 when the files have no history together

    @property
    def is_intra_file(self) -> bool:
        return self.file_a == self.file_b

    @property
    def a_line_count(self) -> int:
        return self.a_end_line - self.a_start_line + 1

    @property
    def b_line_count(self) -> int:
        return self.b_end_line - self.b_start_line + 1


@dataclass
class DuplicationReport:
    pairs: list[ClonePair] = field(default_factory=list)
    # Per-file duplication percent: ratio of duplicated lines vs file's
    # total non-blank line count. Used by the dry_violation biomarker
    # and surfaced on HealthFileMetric.duplication_pct.
    duplication_pct: dict[str, float] = field(default_factory=dict)
    # Per-file pair index for fast lookups by biomarker.
    pairs_by_file: dict[str, list[ClonePair]] = field(default_factory=dict)
    # Flat counters describing how the resource guards behaved (files
    # skipped as minified, degenerate buckets dropped, deadline hit, …).
    # Empty on the no-op fallback path. See ``limits.DuplicationDiagnostics``.
    diagnostics: dict[str, int | bool] = field(default_factory=dict)
    # Set on a read against the index (:func:`clones_against_index`): how much
    # of the repo the index holds, from ``budget_cut.index_coverage``.
    coverage: dict[str, Any] | None = None


def _read_source(abs_path: str, read_source: Any | None = None) -> bytes | None:
    if read_source is not None:
        return read_source(abs_path)
    try:
        return Path(abs_path).read_bytes()
    except OSError:
        return None


def _content_key(source: bytes, grammar: str) -> str:
    """The token cache and pair index key for a file's bytes.

    The grammar is part of it: the same bytes tokenize differently as .ts and
    .tsx, or after a rename from .js to .py.
    """
    from repowise.core.ingestion import compute_content_hash

    return f"{grammar}:{compute_content_hash(source)}"


def _moved_since_index(
    index: Any, parsed_files: list[Any], read_source: Any | None
) -> set[str] | None:
    """Files whose bytes differ from what *index* last read, new files included.

    ``None`` when the index cannot answer: it recorded no non-survivor keys, or
    a window-budget cut left files it never read.
    """
    from repowise.core.ingestion.parser import grammar_tag_for

    if index.budget_stop is not None or index.nonsurvivor_keys is None:
        return None
    known = {**index.nonsurvivor_keys, **index.files}
    moved: set[str] = set()
    for pf in parsed_files:
        check_cancelled()
        path, language = pf.file_info.path, pf.file_info.language
        source = _read_source(pf.file_info.abs_path, read_source)
        key = "" if source is None else _content_key(source, grammar_tag_for(language, path))
        if known.get(path) != key:
            moved.add(path)
    return moved


def _nonsurvivor_keys(
    nonsurvivors: set[str], *known: dict[str, str] | None
) -> dict[str, str] | None:
    """Content keys for *nonsurvivors* from *known* maps; ``None`` if any is missing."""
    merged: dict[str, str] = {}
    for keys in known:
        if keys is None:
            return None
        merged.update(keys)
    if not nonsurvivors <= merged.keys():
        return None
    return {p: merged[p] for p in nonsurvivors}


def _spliced_gated_fields(
    paths: set[str],
    survivors: set[str],
    cut: Any,
    stored: dict[str, str] | None,
    live: dict[str, str],
) -> dict[str, Any]:
    """The pair-index fields a splice persists for its gated files.

    Their keys are the stored ones, updated by the files it read live, and
    ``None`` under a window-budget cut, which leaves files unread and their
    keys unknown.
    """
    nonsurvivors = paths - survivors
    keys = None if cut is not None else _nonsurvivor_keys(nonsurvivors, stored, live)
    return {"nonsurvivors": nonsurvivors, "nonsurvivor_keys": keys}


class _CoChange:
    """How often two files changed together, each file's partners parsed once.

    The plain count, not the decayed weight: consumers render it as "co-changed
    N times" and compare it to a whole number.
    """

    def __init__(self, git_meta_map: dict[str, dict[str, Any]]) -> None:
        self._meta = git_meta_map
        self._support: dict[str, dict[str, int]] = {}

    def _partners(self, path: str) -> dict[str, int]:
        found = self._support.get(path)
        if found is None:
            found = self._support[path] = {}
            raw = (self._meta.get(path) or {}).get("co_change_partners_json")
            for p in parse_partners(raw):
                found.setdefault(p.file_path, p.support)
        return found

    def score(self, file_a: str, file_b: str) -> int:
        """Bidirectional max — co-change matrices are stored per file, but
        the same pair shows up from both sides, and a per-file cap can drop it from
        one of them. Take the max."""
        return max(self._partners(file_a).get(file_b, 0), self._partners(file_b).get(file_a, 0))


def _merge_adjacent_pairs(raw: list[ClonePair]) -> list[ClonePair]:
    """Merge overlapping/adjacent clone windows in the same (a, b) pair.

    Two pairs are merged when:
      - they share file_a and file_b
      - their A-side and B-side ranges both touch or overlap (within 1
        line of slack for token-level windows that don't perfectly
        align with statement boundaries).
    """
    if not raw:
        return []

    def _key(p: ClonePair) -> tuple[str, str, int, int]:
        return (p.file_a, p.file_b, p.a_start_line, p.b_start_line)

    raw = sorted(raw, key=_key)
    merged: list[ClonePair] = []
    last: ClonePair | None = None
    for p in raw:
        if (
            last is not None
            and p.a_start_line <= last.a_end_line + 1
            and p.b_start_line <= last.b_end_line + 1
            and p.file_a == last.file_a
            and p.file_b == last.file_b
        ):
            last.a_end_line = max(last.a_end_line, p.a_end_line)
            last.b_end_line = max(last.b_end_line, p.b_end_line)
            last.token_count += p.token_count
            last.co_change_count = max(last.co_change_count, p.co_change_count)
        else:
            # A copy: the caller still reads its raw pairs.
            last = replace(p)
            merged.append(last)
    return merged


def detect_clones(
    parsed_files: Iterable[Any],
    git_meta_map: dict[str, dict[str, Any]] | None = None,
    *,
    window_tokens: int = DEFAULT_WINDOW_TOKENS,
    min_lines: int = DEFAULT_MIN_LINES,
    limits: DuplicationLimits | None = None,
    cache_dir: Path | None = None,
    changed_files: set[str] | None = None,
    source_reader: Any | None = None,
    splice: bool = True,
) -> DuplicationReport:
    """Run the duplication pipeline over the supplied parsed files.

    Thin orchestrator over four bounded stages:

    1. :func:`_collect_windows` — read + tokenize each file, skipping
       minified/generated content and over-budget files.
    2. :func:`_shared_windows` — group the windows whose rolling hash repeats.
    3. :func:`_pairs_from_buckets` — verify collisions into clone pairs,
       capping degenerate buckets and honouring a wall-clock deadline.
    4. :func:`_finalize_pairs` / :func:`_aggregate` — merge, filter by
       size, weight by co-change, and roll up per-file metrics.

    Every stage is bounded by :class:`~.limits.DuplicationLimits` so no
    repo shape (minified bundles, generated tables) can wedge the run —
    see issue #341.

    When a persisted pair index from a previous run validates, the raw
    pair multiset is spliced instead of recomputed: only hash buckets
    touched by a changed/deleted file are re-verified. *changed_files*
    names the moved files on an incremental ``repowise update``; without
    it, a working-tree run takes the files whose bytes differ from what the
    index read, and any other reader recomputes in full.
    Any validity miss falls back to this full pipeline, which rewrites the
    artifact. *splice* false skips the attempt, for a caller that already
    made it through :func:`splice_clones`.
    """
    meta_map = git_meta_map or {}
    lim = limits or DuplicationLimits()
    diag = DuplicationDiagnostics()
    cache = _load_token_cache(cache_dir, window_tokens)
    parsed_list = collection_order(list(parsed_files))

    if cache is not None and splice:
        report = _splice_from_index(
            parsed_list,
            meta_map,
            changed_files,
            window_tokens,
            min_lines,
            lim,
            cache,
            cache_dir,
            source_reader,
        )
        if report is not None:
            return report
        # Fall through to the full pipeline; it refreshes the artifact.

    content_keys: dict[str, str] = {}
    with closing(cache) if cache is not None else nullcontext():  # also when cancelled
        per_file_streams, per_file_nloc, windows_by_grammar, per_file_hash = _collect_windows(
            parsed_list, window_tokens, lim, diag, cache, source_reader, content_keys
        )
    if cache is not None:
        cache.save()
        # The persisted form holds another representation of every token
        # stream and window. Collision verification only needs the returned
        # per-file streams, so release the cache's owning dictionaries before
        # allocating the repo-wide hash index and clone-pair lists.
        cache.release_memory()
        log.debug(
            "duplication_token_cache",
            hits=cache.hits,
            misses=cache.misses,
        )
    if not windows_by_grammar:
        return DuplicationReport(diagnostics=diag.as_log_fields())

    raw_pairs: list[ClonePair] = []
    for grammar_windows in windows_by_grammar.values():
        raw_pairs.extend(
            _pairs_from_buckets(
                _shared_windows(grammar_windows), per_file_streams, window_tokens, lim, diag
            )
        )
    # Drop the window rows before merge/finalize so freed arenas can be reused.
    del windows_by_grammar, grammar_windows

    # The streams take no part in merge/finalize/aggregation. Drop them
    # before those stages allocate their output lists so freed arenas can be
    # reused inside this phase rather than growing the process again.
    survivors = list(per_file_streams)
    del per_file_streams

    merged = _merge_adjacent_pairs(raw_pairs)
    if cache is not None and cache_dir is not None:
        _persist_pair_index(
            cache_dir,
            window_tokens,
            lim,
            diag,
            survivors,
            per_file_hash,
            raw_pairs,
            merged,
            [pf.file_info.path for pf in parsed_list],
            content_keys,
        )
    del raw_pairs

    final = _finalize_pairs(
        merged,
        min_lines,
        meta_map,
        {pf.file_info.path: pf for pf in parsed_list},
        source_reader,
    )
    pairs_by_file, duplication_pct = _aggregate(final, per_file_nloc)

    return DuplicationReport(
        pairs=final,
        duplication_pct=duplication_pct,
        pairs_by_file=pairs_by_file,
        diagnostics=diag.as_log_fields(),
    )


def splice_clones(
    parsed_files: Iterable[Any],
    git_meta_map: dict[str, dict[str, Any]] | None,
    cache_dir: Path,
    *,
    window_tokens: int = DEFAULT_WINDOW_TOKENS,
    min_lines: int = DEFAULT_MIN_LINES,
    limits: DuplicationLimits | None = None,
    changed_files: set[str] | None = None,
    source_reader: Any | None = None,
    max_entries_read: int | None = None,
) -> DuplicationReport | None:
    """The incremental splice of :func:`detect_clones` alone.

    The report :func:`detect_clones` returns when its splice succeeds, with
    the same writes to *cache_dir*; ``None`` when only the full pipeline can
    answer, with nothing written. It also is when more than *max_entries_read*
    cached files would have to be read.
    """
    return _splice_from_index(
        list(parsed_files),
        git_meta_map or {},
        changed_files,
        window_tokens,
        min_lines,
        limits or DuplicationLimits(),
        None,
        cache_dir,
        source_reader,
        max_entries_read,
    )


def splice_may_apply(changed_count: int, file_count: int) -> bool:
    """Whether *changed_count* moved files out of *file_count* are few enough to splice.

    A floor of the bound the splice applies, which also counts deleted files.
    """
    return changed_count <= max(_CHANGED_COUNT_FLOOR, _MAX_CHANGED_FRACTION * file_count)


def _load_token_cache(cache_dir: Path | None, window_tokens: int) -> Any | None:
    if cache_dir is None:
        return None
    from .token_cache import DuplicationTokenCache

    cache = DuplicationTokenCache(cache_dir, window_tokens)
    cache.load()
    return cache


def _splice_from_index(
    parsed_list: list[Any],
    meta_map: dict[str, dict[str, Any]],
    changed_files: set[str] | None,
    window_tokens: int,
    min_lines: int,
    lim: DuplicationLimits,
    cache: Any | None,
    cache_dir: Path,
    source_reader: Any | None,
    max_entries_read: int | None = None,
) -> DuplicationReport | None:
    """Splice the persisted pair index, or ``None`` when it cannot be.

    *cache* ``None`` loads the token cache only once the index validates.
    """
    from .pair_index import load_pair_index

    index = load_pair_index(cache_dir, window_tokens, lim)
    if index is None or not index.spliceable:
        return None  # checked before the token cache, the expensive load
    if changed_files is not None:
        moved = set(changed_files)
    elif reads_working_tree(source_reader):
        # The index keys the working tree's bytes; another revision's
        # reader recomputes in full rather than compare against them.
        moved = _moved_since_index(index, parsed_list, source_reader)
    else:
        return None
    if moved is None:
        return None
    cache = cache if cache is not None else _load_token_cache(cache_dir, window_tokens)
    with closing(cache):
        return _detect_clones_incremental(
            parsed_list,
            meta_map,
            moved,
            window_tokens,
            min_lines,
            lim,
            DuplicationDiagnostics(),
            cache,
            index,
            cache_dir,
            source_reader,
            max_entries_read=max_entries_read,
        )


def clones_against_index(
    parsed_files: Iterable[Any],
    git_meta_map: dict[str, dict[str, Any]] | None,
    cache_dir: Path,
    *,
    window_tokens: int = DEFAULT_WINDOW_TOKENS,
    min_lines: int = DEFAULT_MIN_LINES,
    limits: DuplicationLimits | None = None,
    source_reader: Any | None = None,
) -> DuplicationReport | None:
    """Clone pairs for *parsed_files* against every file the index holds, read-only.

    The same splice ``repowise update`` runs with these files as the changed
    ones, so a file scores as the next update would score it, with its clone
    partners as the index last read them. Nothing in *cache_dir* is written.

    An index the window budget cut short still answers: *parsed_files* are all
    read, and their partners are the files the index holds. The report's
    ``coverage`` says how many files that is, and which origins went unread.
    ``None`` when the index's pair state cannot be spliced (missing, from
    another analyzer version, timed out, or too many files moved).
    """
    from .pair_index import load_pair_index

    lim = limits or DuplicationLimits()
    index = load_pair_index(cache_dir, window_tokens, lim)
    if index is None or not index.spliceable:
        return None  # checked before the token cache, the expensive load
    cache = _load_token_cache(cache_dir, window_tokens)
    parsed_list = list(parsed_files)
    with closing(cache):
        return _detect_clones_incremental(
            parsed_list,
            git_meta_map or {},
            {pf.file_info.path for pf in parsed_list},
            window_tokens,
            min_lines,
            lim,
            DuplicationDiagnostics(),
            cache,
            index,
            cache_dir,
            source_reader,
            persist=False,
        )


# ---------------------------------------------------------------------------
# Stage 1 — windowing
# ---------------------------------------------------------------------------


def _collect_windows(
    parsed_files: Iterable[Any],
    window_tokens: int,
    limits: DuplicationLimits,
    diag: DuplicationDiagnostics,
    cache: Any | None = None,
    read_source: Any | None = None,
    content_keys: dict[str, str] | None = None,
) -> tuple[dict[str, _Stream], dict[str, int], dict[str, list[_FileWindows]], dict[str, str]]:
    """Tokenize each file once and emit its informative rolling-hash windows.

    Files are dropped (and counted in *diag*) when they are unreadable,
    minified/generated, shorter than one window, or exceed the per-file
    token cap. Collection stops cleanly once the repo-wide window budget
    is reached so peak memory stays bounded.

    When a :class:`~.token_cache.DuplicationTokenCache` is supplied,
    unchanged files (by content hash) skip the tokenize + rolling-hash
    work and replay their cached stream and window tuples; every
    gate above still re-evaluates live against the cached lengths. The
    returned hash map (path -> content hash, gate survivors only) feeds
    the persisted pair index; it is empty when no cache is supplied.
    *content_keys*, when given, collects every considered file's content
    key ("" for an unreadable one), survivors and gated files alike.
    """
    from repowise.core.ingestion.parser import grammar_tag_for

    per_file_streams: dict[str, _Stream] = {}
    per_file_nloc: dict[str, int] = {}
    windows_by_grammar: dict[str, list[_FileWindows]] = defaultdict(list)
    per_file_hash: dict[str, str] = {}

    for pf in parsed_files:
        check_cancelled()
        diag.files_considered += 1
        path = pf.file_info.path
        language = pf.file_info.language

        source = _read_source(pf.file_info.abs_path, read_source)
        if source is None:
            if content_keys is not None:
                content_keys[path] = ""
            diag.skipped_unreadable += 1
            continue

        grammar = grammar_tag_for(language, path)
        content_hash = ""
        if cache is not None or content_keys is not None:
            content_hash = _content_key(source, grammar)
        if content_keys is not None:
            content_keys[path] = content_hash
        if looks_minified(source, limits):
            diag.skipped_minified += 1
            continue

        cached = cache.get(content_hash) if cache is not None else None

        if cached is not None:
            kinds, names, nloc, window_tuples = cached
        else:
            read = False
            with only_this_file("clone detection", path):
                entry = tokenize_entry(
                    language, source, path, window_tokens, limits.max_tokens_per_file
                )
                read = True
            if not read:
                if content_keys is not None:
                    content_keys[path] = ""  # as for an unreadable file
                diag.skipped_unreadable += 1
                continue
            if entry is None:
                diag.skipped_token_cap += 1
                continue
            kinds, names, nloc, window_tuples = entry
            # An unloadable grammar tokenizes to nothing; that is not the file's entry.
            if cache is not None and not grammar_failed(grammar):
                cache.put(content_hash, kinds, names, nloc, window_tuples)

        if len(kinds) < window_tokens:
            continue
        if len(kinds) > limits.max_tokens_per_file:
            diag.skipped_token_cap += 1
            continue

        if diag.total_windows + len(window_tuples) > limits.max_total_windows:
            diag.window_budget_hit = True
            break

        per_file_streams[path] = (kinds, names)
        per_file_nloc[path] = nloc
        windows_by_grammar[grammar].append((path, window_tuples))
        diag.total_windows += len(window_tuples)
        if content_hash and cache is not None:
            per_file_hash[path] = content_hash
        diag.files_tokenized += 1

    return per_file_streams, per_file_nloc, dict(windows_by_grammar), per_file_hash


# ---------------------------------------------------------------------------
# Stage 2 — bucket verification
# ---------------------------------------------------------------------------


def _shared_windows(files: list[_FileWindows]) -> list[tuple[int, list[_Window]]]:
    """The windows whose hash occurs more than once, one bucket per hash.

    Most windows of a repository are unique and can pair with nothing, so they
    are counted out before anything is built per window. Each bucket comes with
    its hash's position among all distinct hashes, which paces the deadline.
    """
    counts: Counter[int] = Counter()
    for _path, rows in files:
        counts.update(map(itemgetter(0), rows))
    buckets: dict[int, tuple[int, list[_Window]]] = {
        h: (i, []) for i, (h, count) in enumerate(counts.items()) if count > 1
    }
    del counts  # one entry per distinct window, no longer needed beside the buckets
    for path, rows in files:
        for row in rows:
            bucket = buckets.get(row[0])
            if bucket is not None:
                bucket[1].append((path, row))
    return list(buckets.values())


def _pairs_from_buckets(
    buckets: list[tuple[int, list[_Window]]],
    per_file_streams: dict[str, _Stream],
    window_tokens: int,
    limits: DuplicationLimits,
    diag: DuplicationDiagnostics,
) -> list[ClonePair]:
    """Verify each hash bucket into clone pairs.

    Buckets larger than ``limits.max_bucket_windows`` are degenerate
    repetition (boilerplate, generated code) — emitting their O(k²) pairs
    is pure noise, so they are skipped and counted. A soft wall-clock
    deadline guards against any unanticipated pathology: on expiry we
    return the pairs found so far rather than spinning indefinitely.
    """
    raw_pairs: list[ClonePair] = []
    deadline = (time.monotonic() + limits.time_budget_secs) if limits.time_budget_secs else None

    for i, windows in buckets:
        if len(windows) > limits.max_bucket_windows:
            diag.degenerate_buckets += 1
            continue
        # Bail promptly on Ctrl-C, and check the clock occasionally (cheap)
        # rather than per-pair.
        check_cancelled()
        if deadline is not None and (i & 0x3FF) == 0 and time.monotonic() > deadline:
            diag.timed_out = True
            break
        _verify_bucket(windows, per_file_streams, window_tokens, raw_pairs)

    return raw_pairs


def _verify_bucket(
    windows: list[_Window],
    per_file_streams: dict[str, _Stream],
    window_tokens: int,
    out: list[ClonePair],
) -> None:
    """Confirm every unordered pair in one (bounded) hash bucket.

    Hash equality is necessary but not sufficient: a pair must have equal
    token kinds (rules out collisions) and share at least
    ``_MIN_NAME_JACCARD`` of their raw identifier names (rules out renamed
    look-alikes). Each window's kind slice and name set is built once per
    bucket rather than once per pair. A window has one hash, so it sits in
    exactly one bucket and no pair is seen twice.
    """
    kind_slices: list[list[str] | None] = []
    name_sets: list[set[str] | None] = []
    for path, (_hash, start, _sl, _el) in windows:
        kinds = per_file_streams[path][0]
        end = start + window_tokens
        kind_slices.append(kinds[start:end] if end <= len(kinds) else None)
        name_sets.append(None)

    for i in range(len(windows)):
        a_kinds = kind_slices[i]
        if a_kinds is None:
            continue
        for j in range(i + 1, len(windows)):
            if kind_slices[j] != a_kinds:
                continue
            a_names = name_sets[i]
            if a_names is None:
                a_names = name_sets[i] = _window_names(windows[i], per_file_streams, window_tokens)
            b_names = name_sets[j]
            if b_names is None:
                b_names = name_sets[j] = _window_names(windows[j], per_file_streams, window_tokens)
            common = len(a_names & b_names)
            union = len(a_names) + len(b_names) - common
            if not (union > 0 and common >= _MIN_NAME_JACCARD * union):
                continue
            # One bucket, one hash, so tuple order is (path, start index) order:
            # (file_a, file_b) ordering is stable.
            a, b = windows[i], windows[j]
            if a > b:
                a, b = b, a
            (path_a, (_, _, a_start, a_end)), (path_b, (_, _, b_start, b_end)) = a, b
            out.append(ClonePair(path_a, path_b, a_start, a_end, b_start, b_end, window_tokens))


def _window_names(w: _Window, per_file_streams: dict[str, _Stream], window_tokens: int) -> set[str]:
    """The raw identifier names inside one window."""
    path, (_hash, start, _sl, _el) = w
    names = set(per_file_streams[path][1][start : start + window_tokens])
    names.discard("")
    return names


# ---------------------------------------------------------------------------
# Incremental splice (update path)
# ---------------------------------------------------------------------------

# Raw pairs identified by line geometry; multiplicity preserved via Counter
# because the merge stage accumulates token_count per merged region.
_PairKey = tuple[str, str, int, int, int, int]

# An incremental run is only worth it when few files moved — past this
# fraction the full pipeline's flat cost wins (and stays simpler). The
# floor keeps typical small commits incremental even on small repos,
# where a handful of files is a large fraction but splicing is correct
# and still cheap.
_MAX_CHANGED_FRACTION = 0.2
_CHANGED_COUNT_FLOOR = 16


def _detect_clones_incremental(
    parsed_files: list[Any],
    meta_map: dict[str, dict[str, Any]],
    changed_files: set[str],
    window_tokens: int,
    min_lines: int,
    lim: DuplicationLimits,
    diag: DuplicationDiagnostics,
    cache: Any,
    index: Any,
    cache_dir: Path,
    read_source: Any | None = None,
    *,
    persist: bool = True,
    max_entries_read: int | None = None,
) -> DuplicationReport | None:
    """Splice the persisted raw-pair multiset instead of recomputing it.

    Equivalence argument: raw pairs are a pure function of the gate-
    surviving window set, and each (window, window) pair lives in exactly
    one hash bucket. For every bucket whose membership changes (a hash
    seen in a changed/deleted file's old windows or a changed file's new
    windows), subtract the bucket's old contribution and add its new one
    — both recomputed deterministically, including the degenerate-bucket
    cap on the bucket's *full* membership, so cap transitions in either
    direction are handled uniformly. Untouched buckets keep their pairs
    verbatim. Finalize (merge, min-lines, co-change weighting) always
    runs live against the current ``git_meta_map``.

    Returns ``None`` whenever the persisted state cannot be spliced
    safely (truncated/timed-out runs, missing cache entries, too many
    changes, accounting mismatch); the caller falls back to the full
    pipeline.

    *persist* false is the read-only form (:func:`clones_against_index`):
    *parsed_files* are the only files read, every other file the index holds
    is taken as unchanged rather than deleted, and nothing is written back.
    """
    from .budget_cut import index_coverage, persisted_cut, splice_scope

    if not index.spliceable:
        return None
    scope = splice_scope(index, parsed_files, changed_files, persist)
    if scope is None:
        return None
    read_files, cut = scope
    current = {pf.file_info.path: pf for pf in read_files}
    old_files: dict[str, str] = index.files
    present = set(current) if persist else set(current) | set(old_files)
    # Files the previous run considered but gated out are not "new";
    # unchanged ones stay gated (same bytes, same gates), changed ones
    # arrive via changed_files and re-evaluate the gates live.
    new_paths = set(current) - set(old_files) - index.nonsurvivors
    deleted = set(old_files) - present
    changed = (changed_files & set(current)) | new_paths
    moved = len(changed) + len(deleted)
    if moved > max(_CHANGED_COUNT_FLOOR, _MAX_CHANGED_FRACTION * len(present)):
        return None
    # Paths whose OLD windows leave the state (modified or deleted).
    affected_old = (changed | deleted) & set(old_files)
    unchanged = set(old_files) - affected_old - deleted
    # Old entries of deleted and edited files are read too, so they count.
    if max_entries_read is not None:
        max_entries_read -= len(affected_old)
        if max_entries_read < 0:
            return None

    # 1. Collect the changed files live (read, gates, tokenize, windows).
    #    Sorted for deterministic window-budget behaviour.
    changed_pfs = [current[p] for p in sorted(changed)]
    live_keys: dict[str, str] = {}
    new_streams, new_nloc, new_windows_by_grammar, new_hash = _collect_windows(
        changed_pfs, window_tokens, lim, diag, cache, read_source, live_keys
    )
    new_windows = [
        (path, row)
        for files in new_windows_by_grammar.values()
        for path, rows in files
        for row in rows
    ]
    if diag.window_budget_hit:
        return None

    # 2. Old windows + streams of affected files, from the token cache.
    old_aff: dict[str, tuple[_Stream, list[tuple[int, int, int, int]]]] = {}
    for p in affected_old:
        entry = cache.entry(old_files[p])
        if entry is None:
            return None
        kinds, names, _nloc, window_tuples = entry
        old_aff[p] = ((kinds, names), window_tuples)

    # 3. Window-budget equivalence: splicing is only valid when the full
    #    pipeline would not truncate either state.
    n_old_aff = sum(len(wt) for _s, wt in old_aff.values())
    new_total = index.total_windows - n_old_aff + len(new_windows)
    #    A read-only splice writes no state, so it answers past the budget
    #    and states its coverage instead.
    if persist and not _budget_allows(cut, new_total, window_tokens, lim, cache, read_source):
        return None
    diag.window_budget_hit = cut is not None or (not persist and index.budget_stop is not None)

    # 4. Touched buckets = (grammar, hash) pairs present in moving windows.
    path_grammar = {
        p: _grammar_tag_for_path(p, current) for p in set(current) | set(old_files)
    }
    touched: set[_BucketKey] = set()
    for p, row in new_windows:
        touched.add((path_grammar[p], row[0]))
    for p, (_stream, window_tuples) in old_aff.items():
        g = path_grammar[p]
        touched.update((g, row[0]) for row in window_tuples)

    # 5. One pass over the unchanged files' cached windows builds the
    #    touched buckets' membership; rows of unchanged files belong to
    #    both the old and the new bucket composition. Stream maps are
    #    split because a modified file verifies with its old stream on
    #    the old side and its new stream on the new side.
    old_rows: dict[_BucketKey, list[_Window]] = defaultdict(list)
    new_rows: dict[_BucketKey, list[_Window]] = defaultdict(list)
    old_streams_map: dict[str, _Stream] = {}
    new_streams_map: dict[str, _Stream] = dict(new_streams)
    per_file_nloc: dict[str, int] = dict(new_nloc)
    others = {p: old_files[p] for p in unchanged}
    found = _cached_unchanged(cache, others, touched, max_entries_read)
    if found is None:
        return None
    unchanged_nloc, sharing = found
    per_file_nloc.update(unchanged_nloc)
    for p, (kinds, names, _nloc, window_tuples) in sharing.items():
        g = path_grammar[p]
        for row in window_tuples:
            key = (g, row[0])
            if key in touched:
                old_rows[key].append((p, row))
                new_rows[key].append((p, row))
                # Streams of another grammar's hit are never looked at.
                old_streams_map[p] = new_streams_map[p] = (kinds, names)
    # A full run reads gated files too and keeps their entries (a file too
    # short to window still tokenizes); keep them here so a splice saves the
    # entries a full run would, and the token cache's delta stays small.
    if index.nonsurvivor_keys is not None:
        for p in (index.nonsurvivors & current.keys()) - changed:
            cache.retain(index.nonsurvivor_keys.get(p, ""))

    for p, (stream, window_tuples) in old_aff.items():
        g = path_grammar[p]
        for row in window_tuples:
            key = (g, row[0])
            if key in touched:
                old_rows[key].append((p, row))
        old_streams_map[p] = stream
    for p, row in new_windows:
        new_rows[(path_grammar[p], row[0])].append((p, row))

    # 6. Per-bucket contributions, old and new.
    old_contrib = _bucket_contributions(old_rows, old_streams_map, window_tokens, lim, None)
    new_contrib = _bucket_contributions(new_rows, new_streams_map, window_tokens, lim, diag)

    # 7. Splice the multiset, one file pair at a time. A raw pair changes
    #    only inside a touched bucket, so only the file pairs a contribution
    #    names can move; every other group keeps its stored raw rows and its
    #    stored merge output. A negative count means the persisted state
    #    disagrees with the recomputed old contribution: fall back.
    paths_table: list[str] = index.paths
    if not persist:
        # Read-only wants only the read files' pairs. A pair between two other
        # files is spliced independently of these, so leaving it out changes
        # nothing kept.
        old_contrib = [p for p in old_contrib if p.file_a in current or p.file_b in current]
        new_contrib = [p for p in new_contrib if p.file_a in current or p.file_b in current]
    old_by_pair = _contrib_by_file_pair(old_contrib)
    new_by_pair = _contrib_by_file_pair(new_contrib)
    pid = {p: i for i, p in enumerate(paths_table)}
    spliced_rows: dict[tuple[str, str], list[tuple[int, int, int, int, int]]] = {}
    spliced_merged: dict[tuple[str, str], list[ClonePair]] = {}
    for fp in old_by_pair.keys() | new_by_pair.keys():
        ids = (pid.get(fp[0]), pid.get(fp[1]))
        stored = index.pairs.get(ids, ()) if None not in ids else ()
        counts: Counter[tuple[int, int, int, int]] = Counter({row[:4]: row[4] for row in stored})
        counts.subtract(old_by_pair.get(fp, Counter()))
        if -counts:  # truthy when any count went negative
            return None
        counts.update(new_by_pair.get(fp, Counter()))
        rows = [(*geo, count) for geo, count in counts.items() if count > 0]
        spliced_rows[fp] = rows
        # One ClonePair per distinct key carrying the multiplicity in its
        # token_count: identical raw pairs are guaranteed to merge with each
        # other (same files, same starts), and merging sums token_count, so
        # this is exactly what expanding the multiset would produce.
        spliced_merged[fp] = _merge_adjacent_pairs(
            [
                ClonePair(fp[0], fp[1], a_sl, a_el, b_sl, b_el, window_tokens * count)
                for a_sl, a_el, b_sl, b_el, count in rows
            ]
        )

    # The merged pairs in full-run order: by file pair, then as merged.
    kept: dict[tuple[str, str], tuple[int, int]] = {}
    for ids in index.merged:
        fp = (paths_table[ids[0]], paths_table[ids[1]])
        if fp in spliced_merged:
            continue
        if not persist and fp[0] not in current and fp[1] not in current:
            continue
        kept[fp] = ids
    merged_pairs: list[ClonePair] = []
    for fp in sorted(kept.keys() | spliced_merged.keys()):
        if fp in spliced_merged:
            merged_pairs.extend(spliced_merged[fp])
        else:
            merged_pairs.extend(
                ClonePair(fp[0], fp[1], a_sl, a_el, b_sl, b_el, tokens)
                for a_sl, a_el, b_sl, b_el, tokens in index.merged[kept[fp]]
            )

    if not persist:
        final = _finalize_pairs(merged_pairs, min_lines, meta_map, current, read_source)
        pairs_by_file, duplication_pct = _aggregate(final, per_file_nloc)
        return DuplicationReport(
            pairs=final,
            duplication_pct=duplication_pct,
            pairs_by_file=pairs_by_file,
            diagnostics={**diag.as_log_fields(), "incremental": True, "read_only": True},
            coverage=index_coverage(index, lim.max_total_windows),
        )

    # 8. Persist the spliced state and the retained token cache before
    #    finalizing, mirroring the full path's ordering. Path ids stay
    #    stable: new paths are appended, and a deleted path's id is left
    #    unreferenced until the next full run rebuilds the table.
    from .pair_index import DuplicationPairIndex, limits_fingerprint, save_pair_index

    new_files = {p: old_files[p] for p in unchanged}
    new_files.update(new_hash)
    new_paths_table = paths_table + sorted(set(new_files) - pid.keys())
    pid.update((p, i) for i, p in enumerate(new_paths_table) if i >= len(paths_table))
    new_pairs = dict(index.pairs)
    new_merged = dict(index.merged)
    for fp, rows in spliced_rows.items():
        if rows and not (fp[0] in new_files and fp[1] in new_files):
            return None  # a pair outlived a file that left the state
        ids = (pid.get(fp[0]), pid.get(fp[1]))
        if rows:
            new_pairs[ids] = rows
            new_merged[ids] = [
                (p.a_start_line, p.a_end_line, p.b_start_line, p.b_end_line, p.token_count)
                for p in spliced_merged[fp]
            ]
        else:
            new_pairs.pop(ids, None)
            new_merged.pop(ids, None)
    save_pair_index(
        cache_dir,
        DuplicationPairIndex(
            window_tokens=window_tokens,
            limits_key=limits_fingerprint(lim),
            files=new_files,
            **_spliced_gated_fields(
                {pf.file_info.path for pf in parsed_files},
                set(new_files),
                cut,
                index.nonsurvivor_keys,
                live_keys,
            ),
            paths=new_paths_table,
            pairs=new_pairs,
            merged=new_merged,
            total_windows=new_total,
            **persisted_cut(cut),
        ),
    )
    cache.save()
    log.debug(
        "duplication_incremental_splice",
        changed=len(changed),
        deleted=len(deleted),
        touched_buckets=len(touched),
        file_pairs=len(spliced_rows),
        pairs=len(merged_pairs),
    )

    final = _finalize_pairs(merged_pairs, min_lines, meta_map, current, read_source)
    pairs_by_file, duplication_pct = _aggregate(final, per_file_nloc)

    diagnostics = diag.as_log_fields()
    diagnostics["incremental"] = True
    return DuplicationReport(
        pairs=final,
        duplication_pct=duplication_pct,
        pairs_by_file=pairs_by_file,
        diagnostics=diagnostics,
    )


def _cached_unchanged(
    cache: Any, files: dict[str, str], touched: set[_BucketKey], max_read: int | None
) -> tuple[dict[str, int], dict[str, Any]] | None:
    """Every unchanged file's line count, and the entry of each sharing a touched hash.

    Only those are read; all of *files* (path -> content hash) stay cached.
    ``None`` when the cache cannot answer for one of them, or more than
    *max_read* of them would be read.
    """
    nloc: dict[str, int] = {}
    sharing: dict[str, Any] = {}
    surveyed = cache.survey(list(files.values()), {h for _grammar, h in touched})
    if max_read is not None and sum(f is not None and f[1] for f in surveyed) > max_read:
        return None
    for (path, content_hash), found in zip(files.items(), surveyed, strict=True):
        check_cancelled()
        if found is None:
            return None
        nloc[path], shares = found
        cache.retain(content_hash)
        if not shares:
            continue
        entry = cache.entry(content_hash)
        if entry is None:
            return None
        sharing[path] = entry
    return nloc, sharing


def _budget_allows(
    cut: Any,
    new_total: int,
    window_tokens: int,
    lim: DuplicationLimits,
    cache: Any,
    read_source: Any | None,
) -> bool:
    """Whether a full run would collect the spliced window set, cut where it was."""
    from .budget_cut import cut_holds

    if cut is None:
        return new_total <= lim.max_total_windows
    stop_diag = DuplicationDiagnostics()
    _s, _n, stop_windows, _h = _collect_windows(
        [cut.stop], window_tokens, lim, stop_diag, cache, read_source
    )
    n_stop = sum(len(rows) for files in stop_windows.values() for _path, rows in files)
    return cut_holds(new_total, n_stop, stop_diag.window_budget_hit, lim.max_total_windows)


def _pair_key(p: ClonePair) -> _PairKey:
    return (p.file_a, p.file_b, p.a_start_line, p.a_end_line, p.b_start_line, p.b_end_line)


def _grouped_rows(
    counts: Iterable[tuple[_PairKey, int]], pid: dict[str, int]
) -> dict[tuple[int, int], list[tuple[int, int, int, int, int]]]:
    """Raw pair counts as the pair index stores them: rows per file pair."""
    groups: dict[tuple[int, int], list[tuple[int, int, int, int, int]]] = defaultdict(list)
    for key, count in counts:
        groups[(pid[key[0]], pid[key[1]])].append((key[2], key[3], key[4], key[5], count))
    return dict(groups)


def _grouped_merged(
    merged: Iterable[ClonePair], pid: dict[str, int]
) -> dict[tuple[int, int], list[tuple[int, int, int, int, int]]]:
    """Merged pairs as the pair index stores them: rows per file pair, in merge order.

    Merged pairs carry no co-change weight yet, so the token count is all
    a row needs beyond its geometry.
    """
    groups: dict[tuple[int, int], list[tuple[int, int, int, int, int]]] = defaultdict(list)
    for p in merged:
        groups[(pid[p.file_a], pid[p.file_b])].append(
            (p.a_start_line, p.a_end_line, p.b_start_line, p.b_end_line, p.token_count)
        )
    return dict(groups)


def _contrib_by_file_pair(contrib: list[ClonePair]) -> dict[tuple[str, str], Any]:
    """Bucket contributions as raw pair counts per file pair."""
    groups: dict[tuple[str, str], Counter] = defaultdict(Counter)
    for p in contrib:
        groups[(p.file_a, p.file_b)][
            (p.a_start_line, p.a_end_line, p.b_start_line, p.b_end_line)
        ] += 1
    return groups


def _grammar_tag_for_path(path: str, current: dict[str, Any]) -> str:
    """Grammar tag used to tokenize *path* in the current parse set."""
    from repowise.core.analysis.change_health.analyzer import language_of
    from repowise.core.ingestion.parser import grammar_tag_for

    pf = current.get(path)
    language = pf.file_info.language if pf is not None else (language_of(path) or "")
    return grammar_tag_for(language, path)


def _bucket_contributions(
    rows_by_hash: dict[_BucketKey, list[_Window]],
    streams_map: dict[str, _Stream],
    window_tokens: int,
    lim: DuplicationLimits,
    diag: DuplicationDiagnostics | None,
) -> list[ClonePair]:
    """Verify the touched buckets exactly as the full pipeline would.

    The degenerate-bucket cap applies to each bucket's full membership
    (rows here cover it: every window with a touched hash was gathered),
    so a bucket crossing the cap in either direction contributes pairs on
    exactly one side of the splice.
    """
    out: list[ClonePair] = []
    for rows in rows_by_hash.values():
        if len(rows) < 2:
            continue
        if len(rows) > lim.max_bucket_windows:
            if diag is not None:
                diag.degenerate_buckets += 1
            continue
        check_cancelled()
        _verify_bucket(rows, streams_map, window_tokens, out)
    return out


def _persist_pair_index(
    cache_dir: Path,
    window_tokens: int,
    lim: DuplicationLimits,
    diag: DuplicationDiagnostics,
    survivors: list[str],
    per_file_hash: dict[str, str],
    raw_pairs: list[ClonePair],
    merged: list[ClonePair],
    paths: list[str],
    content_keys: dict[str, str],
) -> None:
    """Persist the full run's raw and merged pairs for the next incremental splice.

    *survivors* are the files that contributed windows; *paths* every file
    the run was given, in collection order; *content_keys* the content key of
    every file it read.
    """
    from .budget_cut import cut_of_run
    from .pair_index import DuplicationPairIndex, limits_fingerprint, save_pair_index

    files = {p: per_file_hash[p] for p in survivors if p in per_file_hash}
    if len(files) != len(survivors):
        # A gate survivor without a content hash should be impossible
        # when the cache is active; don't persist a state we can't trust.
        return
    paths_table = sorted(files)
    pid = {p: i for i, p in enumerate(paths_table)}
    pair_counter = Counter(_pair_key(p) for p in raw_pairs)
    budget_stop, unread = cut_of_run(paths, diag.files_considered, diag.window_budget_hit)
    save_pair_index(
        cache_dir,
        DuplicationPairIndex(
            window_tokens=window_tokens,
            limits_key=limits_fingerprint(lim),
            files=files,
            nonsurvivors=set(paths) - set(files),
            nonsurvivor_keys=_nonsurvivor_keys(set(paths) - set(files), content_keys),
            paths=paths_table,
            pairs=_grouped_rows(pair_counter.items(), pid),
            merged=_grouped_merged(merged, pid),
            total_windows=diag.total_windows,
            window_budget_hit=diag.window_budget_hit,
            timed_out=diag.timed_out,
            budget_stop=budget_stop,
            unread=unread,
        ),
    )


# ---------------------------------------------------------------------------
# Stage 3 — finalize + roll up
# ---------------------------------------------------------------------------


class _SiblingSkeleton:
    """Recognizes a clone between two files of one directory that holds no
    branch and no lambda: the skeleton siblings share by contract (a handler's
    signatures, a keybinding table, a migration's columns, a constructor
    chain), not copied logic.

    Measured on 165 hand-labelled same-directory clone pairs from four
    repositories: it drops 67 of 95 skeleton pairs and keeps 59 of 61 copied
    logic pairs. Test files keep every pair, since duplicated assertion blocks
    read them. Only the side whose file was read is parsed; both sides have the
    same token kinds, so either answers.
    """

    def __init__(self, files: dict[str, Any], read_source: Any | None) -> None:
        self._files = files
        self._read_source = read_source
        self._lines: dict[str, frozenset[int] | None] = {}
        self._tests: dict[str, bool] = {}

    def matches(self, p: ClonePair) -> bool:
        if p.is_intra_file or posixpath.dirname(p.file_a) != posixpath.dirname(p.file_b):
            return False
        if self._is_test(p.file_a) or self._is_test(p.file_b):
            return False
        if p.file_a in self._files:
            path, start, end = p.file_a, p.a_start_line, p.a_end_line
        elif p.file_b in self._files:
            path, start, end = p.file_b, p.b_start_line, p.b_end_line
        else:
            return False
        lines = self._decision_lines(path)
        return lines is not None and not any(start <= line <= end for line in lines)

    def _is_test(self, path: str) -> bool:
        # A file sits in many pairs; its origin is asked once.
        if path not in self._tests:
            pf = self._files.get(path)
            stored = getattr(pf.file_info, "is_test", None) if pf is not None else None
            self._tests[path] = code_origin(path, is_test=stored) == "test"
        return self._tests[path]

    def _decision_lines(self, path: str) -> frozenset[int] | None:
        if path not in self._lines:
            info = self._files[path].file_info
            source = _read_source(info.abs_path, self._read_source)
            self._lines[path] = (
                None if source is None else decision_lines(info.language, source, path)
            )
        return self._lines[path]


def _finalize_pairs(
    merged: list[ClonePair],
    min_lines: int,
    meta_map: dict[str, dict[str, Any]],
    files: dict[str, Any] | None = None,
    read_source: Any | None = None,
) -> list[ClonePair]:
    """Drop sub-threshold pairs and sibling skeletons, attach co-change weight.

    *files* maps a path to its parsed file; a pair neither of whose files is
    in it is kept as found.
    """
    skeleton = _SiblingSkeleton(files or {}, read_source)
    co_change = _CoChange(meta_map)
    final: list[ClonePair] = []
    for p in merged:
        if min(p.a_line_count, p.b_line_count) < min_lines or skeleton.matches(p):
            continue
        score = co_change.score(p.file_a, p.file_b)
        if score:
            p = ClonePair(
                file_a=p.file_a,
                file_b=p.file_b,
                a_start_line=p.a_start_line,
                a_end_line=p.a_end_line,
                b_start_line=p.b_start_line,
                b_end_line=p.b_end_line,
                token_count=p.token_count,
                co_change_count=score,
            )
        final.append(p)
    return final


def _aggregate(
    final: list[ClonePair],
    per_file_nloc: dict[str, int],
) -> tuple[dict[str, list[ClonePair]], dict[str, float]]:
    """Build the per-file pair index and duplication percentages.

    The percentage is the *union* of the line ranges involved in clone
    pairs, not the sum of per-pair line counts — the same physical lines
    often appear in many pairs (repeated handler blocks), and summing
    would overstate duplication well past 100% (#377).
    """
    pairs_by_file: dict[str, list[ClonePair]] = defaultdict(list)
    dup_ranges: dict[str, list[tuple[int, int]]] = defaultdict(list)
    for p in final:
        pairs_by_file[p.file_a].append(p)
        dup_ranges[p.file_a].append((p.a_start_line, p.a_end_line))
        if p.is_intra_file:
            # Both regions live in the same file; the b-side is
            # duplicated coverage too.
            dup_ranges[p.file_a].append((p.b_start_line, p.b_end_line))
        else:
            pairs_by_file[p.file_b].append(p)
            dup_ranges[p.file_b].append((p.b_start_line, p.b_end_line))

    duplication_pct: dict[str, float] = {}
    for path, ranges in dup_ranges.items():
        nloc = per_file_nloc.get(path, 0)
        if nloc <= 0:
            continue
        # Cap at 100% — covered ranges count physical lines (blanks and
        # comments included) while the denominator is NLOC, so dense
        # clone coverage can still nudge past 100.
        pct = 100.0 * union_line_count(ranges) / nloc
        duplication_pct[path] = round(min(100.0, pct), 2)

    return dict(pairs_by_file), duplication_pct


def clone_ranges(
    path: str, clones: list[ClonePair], *, cross_file_only: bool = False
) -> list[tuple[int, int]]:
    """*path*'s line ranges among *clones*: its side of each cross-file pair
    and, unless *cross_file_only*, both regions of a clone inside the file."""
    ranges: list[tuple[int, int]] = []
    for p in clones:
        if p.is_intra_file:
            if not cross_file_only:
                ranges += [(p.a_start_line, p.a_end_line), (p.b_start_line, p.b_end_line)]
        elif p.file_a == path:
            ranges.append((p.a_start_line, p.a_end_line))
        else:
            ranges.append((p.b_start_line, p.b_end_line))
    return ranges


def union_line_count(ranges: list[tuple[int, int]]) -> int:
    """Total number of distinct lines covered by inclusive ``ranges``."""
    merged_total = 0
    cur_start, cur_end = -1, -2  # empty sentinel
    for start, end in sorted(ranges):
        if start > cur_end + 1:
            merged_total += cur_end - cur_start + 1
            cur_start, cur_end = start, end
        elif end > cur_end:
            cur_end = end
    return merged_total + (cur_end - cur_start + 1)
