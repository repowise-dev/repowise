"""Module constants and regexes for git indexing.

Kept in one place so the per-tier modules share a single source of truth for
the commit-depth defaults, decay half-lives, and skip heuristics.
"""

from __future__ import annotations

import math
import os
import re
from typing import Any

from ...co_change import (
    CO_CHANGE_COMMIT_DECAY_TAU,
    CO_CHANGE_DECAY_TAU,
    MAX_PARTNERS_PER_FILE,
    MIN_CO_CHANGE_SUPPORT,
)
from ..languages.registry import REGISTRY as _LANG_REGISTRY

# Commit message prefixes that are ALWAYS skipped (no signal value).
_HARD_SKIP_PREFIXES = ("Merge ",)

# Conventional-commit prefixes normally skipped — but kept if the message
# contains a decision-signal keyword (e.g. "build: migrate from webpack to vite").
_SOFT_SKIP_PREFIXES = ("Bump ", "chore:", "ci:", "style:", "build:", "release:")

# Lightweight subset of decision-signal keywords (mirrors decision_extractor.py).
# Used to rescue soft-skipped commits that carry architectural intent.
_DECISION_SIGNAL_WORDS: frozenset[str] = frozenset(
    {
        "migrate",
        "migration",
        "switch to",
        "replace",
        "refactor",
        "adopt",
        "introduce",
        "deprecate",
        "remove",
        "upgrade",
        "rewrite",
        "extract",
        "convert",
        "transition",
    }
)

_MIN_MESSAGE_LEN = 12

# Default history window: the newest commits walked for per-file history and
# stored as commit rows. Every default ``commit_limit`` reads this one value.
_DEFAULT_COMMIT_LIMIT: int = 5000


def parse_commit_limit(raw: object) -> int:
    """A configured ``commit_limit`` as the window it gives, or ``ValueError``.

    No upper bound: a window deeper than the history reads the whole history.
    Anything but a positive whole number is not a limit.
    """
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise ValueError("must be a whole number")
    if raw < 1:
        raise ValueError("must be at least 1")
    return raw


def clamp_commit_limit(raw: object) -> int:
    """:func:`parse_commit_limit`, with the default for unset or unusable values.

    Every reader of ``commit_limit`` goes through this, so ``update`` walks the
    same window ``init`` did for the same config.
    """
    try:
        return parse_commit_limit(raw)
    except ValueError:
        return _DEFAULT_COMMIT_LIMIT

# Depth of the second, deeper repo-wide log walk that serves files absent
# from the recent-window commit index. On repos whose history is much
# deeper than _DEFAULT_COMMIT_LIMIT, most tracked files miss the window
# and previously each took a per-file ``git log`` subprocess (3,295
# spawns on a 9k-commit WinUI monorepo). One --skip walk this deep
# replaces them. Files older than window+deep still take the per-file
# path, so behaviour degrades gracefully on very deep histories.
_DEEP_WALK_COMMIT_LIMIT: int = 20_000

# Minimum number of window-index misses before the deep walk pays for
# itself. Below this, the handful of per-file ``git log`` fallbacks is
# cheaper than walking the full history again (small repos typically
# have zero misses and skip the deep walk entirely).
_DEEP_WALK_MIN_FALLBACK: int = 100

# Per-file persisted contributor / commit fan-out. Previously hard-coded
# to 5 / 10 inline, which silently hid co-owners and meaningful history on
# multi-team modules. 50 is generous enough that any realistic UI surface
# can render the full list while keeping the JSON blob bounded.
_MAX_TOP_AUTHORS: int = 50
_MAX_SIGNIFICANT_COMMITS: int = 50

# Byte ceiling for the commit body (``%b``) retained on a significant-commit
# entry. Squash-merge repos put the whole "why" in the body, which unlocks
# PR/squash decision mining. But the body is stored once *per file the commit
# touched*, so a wide squash commit duplicates it many times — measuring a real
# repo showed a 2 KB cap inflating ``significant_commits_json`` ~8x. 1 KB holds
# the decision-bearing lead of a PR description (## Why / ## Motivation /
# before-after) while halving that overhead, and bodies are further gated to
# commits that actually look like decisions (see ``_body_carries_decision``).
# Truncation is byte-accurate (UTF-8) so the cap is a real storage ceiling.
_MAX_COMMIT_BODY_BYTES: int = 1024


def _truncate_body(body: str) -> str:
    """Trim *body* to the byte ceiling, never splitting a UTF-8 sequence.

    Lives beside its ceiling rather than in one of the two modules that need it
    (``file_history`` retains bodies on significant-commit entries, the
    prior-defect walk carries them on fix commits) so the cap has exactly one
    implementation.
    """
    if not body:
        return ""
    encoded = body.encode("utf-8")
    if len(encoded) <= _MAX_COMMIT_BODY_BYTES:
        return body
    return encoded[:_MAX_COMMIT_BODY_BYTES].decode("utf-8", errors="ignore")


def body_was_cut(body: str) -> bool:
    """Whether a stored *body* reached the byte ceiling, so its end is missing.

    :func:`_truncate_body` drops at most three bytes of a split UTF-8
    sequence, so a cut body keeps at least the ceiling less three bytes.
    """
    return len(body.encode("utf-8")) >= _MAX_COMMIT_BODY_BYTES - 3


#: Where a cut body may end cleanly: after a sentence's closing mark (and any
#: closing quote, bracket or emphasis), at a blank line, or before a list item.
#: A lone newline is not one, so a hard-wrapped paragraph never ends at a wrap.
#: A period that numbers a list item (``2.`` opening a line) or closes a
#: dotted abbreviation (``e.g.``) is not a sentence end.
_BODY_BREAK = re.compile(
    r"(?<!\n\d)(?<!\n\d\d)(?<!^\d)(?<!^\d\d)(?<!\.\w)[.!?][\"')\]`*_]*(?=\s)"
    r"|\n[ \t]*\r?\n"
    r"|\n(?=[ \t]*(?:[-*+]|\d+[.)])[ \t])"
)


def whole_body(body: str) -> str:
    """*body* without the partial sentence a cut at the byte ceiling left at its end.

    The stored body is cut at a byte count, mid-sentence and often mid-word,
    and the miners quote it verbatim, so a decision mined from that tail ended
    mid-word. A body under the ceiling is returned unchanged, as is a cut body
    with no clean end to fall back to. Applied where the body is read rather
    than where it is stored, so existing indexes benefit and a stored body
    still reads as cut by its length.
    """
    if not body or not body_was_cut(body):
        return body
    end = max((m.end() for m in _BODY_BREAK.finditer(body)), default=0)
    return body[:end].rstrip() if end else body


# Co-change pair extraction widens the window because individual files
# may only co-change a handful of times in 500 commits. On low-churn repos
# the 500-commit window produced 0 co-change pairs every run; 2000 commits
# captures enough history without meaningfully blowing up wall-clock time
# (single `git log` call).
_DEFAULT_CO_CHANGE_COMMIT_LIMIT: int = 2000

# What a pair must clear to be recorded, and how many survive per file. Both
# are counts rather than weights: a cutoff on the weight has to be re-tuned
# whenever the weighting changes, and the value that keeps a monorepo honest
# empties a library's table entirely.
_MIN_CO_CHANGE_SUPPORT: int = MIN_CO_CHANGE_SUPPORT
_MAX_PARTNERS_PER_FILE: int = MAX_PARTNERS_PER_FILE

# Commits that touch a very large number of files (mass renames,
# copyright header sweeps, code-mod runs) produce O(N^2) pairs and
# contribute no useful co-change signal. Skip pair generation for any
# commit above this threshold. The decay-weighted score already
# de-prioritises mass-edit commits, but the pairs are materialised
# first — for a worst-case 500 files/commit x 2000 commits run that's
# 250M pairs ~= 16 GB RAM. The cap is a memory safeguard, not a
# correctness change: typical commits sit well under 20 files.
_MAX_FILES_PER_COMMIT_FOR_COCHANGE: int = 200

# Change-entropy uses a tighter file-set cap than co-change. Hassan (2009)
# excludes very wide commits from the History Complexity Metric because a
# sweeping edit spreads its "change probability" so thinly that it adds noise
# rather than signal. 30 follows the commonly cited Hassan filter; commits
# above it are dropped from the entropy accumulation entirely, and from the
# focused co-change count hidden coupling reads as evidence.
_MAX_FILES_PER_COMMIT_FOR_ENTROPY: int = 30

# Commit message classification regexes. "fix" is not here: a
# commit is a fix exactly when ``is_fix_commit`` says so, on every surface.
_COMMIT_CATEGORIES: dict[str, re.Pattern[str]] = {
    "feature": re.compile(
        r"\b(add|implement|introduce|create|new|feat)\b",
        re.IGNORECASE,
    ),
    "refactor": re.compile(
        r"\b(refactor|restructure|cleanup|clean.up|rename|reorganize|extract|simplify|move)\b",
        re.IGNORECASE,
    ),
    "dependency": re.compile(
        r"\b(upgrade|bump|update.dep|migrate.to|switch.to|dependency|dependencies)\b",
        re.IGNORECASE,
    ),
}

# Bug-fix commit classifier: the defect benchmark's
# ``lib/defect_counter.find_fix_commits`` keyword strategy, byte for byte. A
# subject is a fix iff it matches an INCLUDE pattern and NO EXCLUDE pattern;
# merge commits are excluded upstream, mirroring the bench's ``--no-merges``.
# Accepts verb forms, compounds ("hotfix") and issue references ("fixes #12").
#
# Commit rows, the per-file category counts and the evolution timeline label a
# commit "fix" exactly when this rule does. ``prior_defect`` and the change-risk
# ``is_fix`` flag read the type first instead (``fix_rule.py``).
_FIX_COMMIT_INCLUDE: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?:hot|bug)?fix(?:e[sd]|ing)?\b", re.IGNORECASE),
    re.compile(r"\bbug\b", re.IGNORECASE),
    re.compile(r"\bpatch\b", re.IGNORECASE),
    re.compile(r"\bresolves?\b", re.IGNORECASE),
    re.compile(r"\bcloses?\s+#\d+", re.IGNORECASE),
    re.compile(r"\bfix(?:e[sd])?\s+#\d+", re.IGNORECASE),
)
_FIX_COMMIT_EXCLUDE: tuple[re.Pattern[str], ...] = (
    re.compile(r"^Merge ", re.IGNORECASE),
    re.compile(r"\btypo\b", re.IGNORECASE),
    re.compile(r"\bbump\b", re.IGNORECASE),
    re.compile(r"\bdeps?\b", re.IGNORECASE),
    re.compile(r"\bchore\b", re.IGNORECASE),
    re.compile(r"\blint\b", re.IGNORECASE),
    re.compile(r"\bformat\b", re.IGNORECASE),
    re.compile(r"\bstyle\b", re.IGNORECASE),
    re.compile(r"\bdocs?\b", re.IGNORECASE),
)

# Trailing window over which ``prior_defect`` counts bug-fix commits. 180 days
# (≈6 months) intentionally matches the benchmark's ``defect_window_months: 6``
# prior-defects baseline — a wider window than the 90d activity signals because
# defect history is a slower-moving cluster than recent churn.
PRIOR_DEFECT_WINDOW_DAYS: int = 180
# The window as a surface prints it beside a count: a bare fix total next to a
# 90-day commit count reads as a 90-day figure.
PRIOR_DEFECT_WINDOW_LABEL: str = f"{PRIOR_DEFECT_WINDOW_DAYS // 30} months"


def is_fix_commit(subject: str) -> bool:
    """Whether a commit *subject* is a bug-fix, per the benchmark's keyword rule."""
    if not subject:
        return False
    if any(p.search(subject) for p in _FIX_COMMIT_EXCLUDE):
        return False
    return any(p.search(subject) for p in _FIX_COMMIT_INCLUDE)


# ---------------------------------------------------------------------------
# Single-label commit-category classification (powers the "Code Evolution"
# timeline on the commits page). Unlike ``_COMMIT_CATEGORIES`` — which is
# *multi-label* and tuned for per-file category *ratios* — this assigns each
# commit exactly ONE category so a stacked timeline sums cleanly to 100%.
#
# Resolution order: an explicit conventional-commit prefix (``feat:``,
# ``fix(scope):`` …) wins outright; otherwise the keyword patterns below are
# tried in priority order and the first match decides. Anything unmatched
# falls through to "other". The labels are the seven that read as a story arc
# (feature-born → fix/refactor/docs as a repo matures) plus deps/chore/test.
# ---------------------------------------------------------------------------

# Ordered: more specific / higher-signal intents first so a "fix typo in docs"
# resolves the way a human would skim it.
EVOLUTION_CATEGORIES: tuple[str, ...] = (
    "feature",
    "fix",
    "refactor",
    "docs",
    "test",
    "deps",
    "chore",
    "other",
)

# Conventional-commit type -> our category. The prefix is authoritative when
# present (``type(scope)!: subject``), so this short-circuits the keyword pass.
_CONVENTIONAL_PREFIX = re.compile(
    r"^\s*(?P<type>[a-z]+)(?:\([^)]*\))?!?:",
    re.IGNORECASE,
)
_CONVENTIONAL_MAP: dict[str, str] = {
    "feat": "feature",
    "feature": "feature",
    "perf": "refactor",
    "refactor": "refactor",
    "style": "refactor",
    "docs": "docs",
    "doc": "docs",
    "test": "test",
    "tests": "test",
    "build": "deps",
    "deps": "deps",
    "ci": "chore",
    "chore": "chore",
}

# Keyword fallback, tried in this exact order; first hit wins.
_EVOLUTION_KEYWORDS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("docs", re.compile(r"\b(docs?|documentation|readme|changelog|comment)\b", re.IGNORECASE)),
    ("test", re.compile(r"\b(test|tests|testing|spec|coverage|fixture)\b", re.IGNORECASE)),
    (
        "deps",
        re.compile(
            r"\b(bump|upgrade|downgrade|depend|dependency|dependencies|lockfile|"
            r"requirements|vendor|pin)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "refactor",
        re.compile(
            r"\b(refactor|restructure|cleanup|clean.up|rename|reorganize|extract|"
            r"simplify|move|tidy|dedupe|perf|optimi[sz]e)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "feature",
        re.compile(
            r"\b(add|adds|added|implement|introduce|create|new|feat|feature|support|enable)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "chore",
        re.compile(r"\b(chore|lint|format|style|ci|build|release|merge|config|tooling)\b", re.IGNORECASE),
    ),
)


def classify_commit_category(subject: str) -> str:
    """Assign a commit *subject* exactly one :data:`EVOLUTION_CATEGORIES` label.

    "fix" is exactly :func:`is_fix_commit`, checked first, so the timeline's
    fix band counts the same commits as every other fix count. Otherwise a
    leading conventional-commit prefix is authoritative, then the first
    matching keyword pattern (in priority order) wins. Unmatched -> ``"other"``.
    """
    if not subject:
        return "other"
    if is_fix_commit(subject):
        return "fix"
    m = _CONVENTIONAL_PREFIX.match(subject)
    if m:
        mapped = _CONVENTIONAL_MAP.get(m.group("type").lower())
        if mapped:
            return mapped
    for label, pattern in _EVOLUTION_KEYWORDS:
        if pattern.search(subject):
            return label
    return "other"


# Change-entropy temporal decay: half-life ~125 days (lambda for exp(-t/tau)).
# Keeps the co-change name; the pair weight uses the commit clock below.
_CO_CHANGE_DECAY_TAU: float = CO_CHANGE_DECAY_TAU

# Co-change pair decay, measured in commits rather than days.
_CO_CHANGE_COMMIT_DECAY_TAU: float = CO_CHANGE_COMMIT_DECAY_TAU

# Hotspot temporal decay: half-life for exponentially weighted churn score.
HOTSPOT_HALFLIFE_DAYS: float = 180.0

#: The rules that turn git history into stored per-file rows (change numbers,
#: author identity). Stamped into state.json as ``git_history_version`` by every
#: full git walk; an update that finds another value, or none, walks the whole
#: history once instead of only the changed files, since a changed file's row is
#: the only one an incremental walk rewrites. Bump it when such a rule changes.
#:
#: v1: change numbers and author identity read through ``repowise.core.forges``
#: (GitLab ``!N`` merge requests, Azure and Bitbucket PRs, GitLab noreply and
#: forge bot accounts).
#: v2: co-change records carry focused_frequency, the shared commits no wider
#: than the change-entropy sweep cap.
#: v3: commits carry their category, and changes are rebuilt from history; the
#: default history window grew from 500 to 5,000 commits.
#: v4: a per-file walk widens a file's names only through its own renames, not
#: those of other files in the same commit. A shallow clone's cut commit
#: credits no author and counts as neither churn nor a file's origin.
#: v5: one person counts once across names and emails (mailmap applied) in a
#: file's owners, top authors, bus factor and blame owners (#6045), and bot
#: accounts count toward neither ownership nor the contributor count (#6051).
#: v6: a commit a coding agent authored counts, in a file's owners, top
#: authors, bus factor and blame owners, for the human its ``Co-authored-by``
#: trailer or its committer names; with neither it stays the agent's.
#: v7: a machine-local or placeholder email (``none@none``) is no identity, so
#: the authors sharing it are told apart by name, case folded.
#: v8: files whose names hold letters outside ASCII keep their history (#7898),
#: and a rename inside a folder with braces in its name joins the two names (#8468).
GIT_HISTORY_VERSION: int = 8
GIT_HISTORY_VERSION_KEY = "git_history_version"
#: Stored under :data:`GIT_HISTORY_VERSION_KEY` by ``repowise attribution
#: backfill`` so the next update re-walks history to label the newly bound
#: commits, and can say so instead of reporting a rules change.
GIT_HISTORY_BACKFILL_REWALK = "attribution-backfill"
#: Stored the same way when a stored bug or incident issue link came or went on
#: a commit the index already holds, so its fix counts are read again.
GIT_HISTORY_ISSUE_LINKS_REWALK = "issue-links"
#: Set by an update of a subfolder's index whose git rows still carry the
#: repository's paths, so all of them are read again under the index's.
GIT_HISTORY_FOLDER_REWALK = "folder-paths"


def git_history_stale(state: dict[str, Any]) -> bool:
    """Whether the stored git rows predate :data:`GIT_HISTORY_VERSION`.

    Unlike the health analyzer stamp, a missing stamp counts as stale: the
    rows of an index written before it carry the change-number and identity
    defects v1 fixes, and only a full walk rewrites the rows of files that
    do not change.
    """
    return state.get(GIT_HISTORY_VERSION_KEY) != GIT_HISTORY_VERSION


def request_history_rewalk(repo_path: Any, marker: str) -> bool:
    """Make the next ``repowise update`` re-read git history once; False when there is no index.

    Replaces a current stamp in ``.repowise/state.json`` with *marker*, which
    the update reads as stale and names as the reason. A stamp already stale
    is left alone: that walk reads everything again too.
    """
    import json
    from pathlib import Path

    from repowise.core.fsutils import atomic_write_text

    state_path = Path(repo_path) / ".repowise" / "state.json"
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return False
    if not isinstance(state, dict):
        return False
    if state.get(GIT_HISTORY_VERSION_KEY) != GIT_HISTORY_VERSION:
        return True
    state[GIT_HISTORY_VERSION_KEY] = marker
    atomic_write_text(state_path, json.dumps(state, indent=2))
    return True

# Absolute activity floors for hotspot classification (issue #361). The
# churn percentile is repo-relative, so on a quiet repo "top quartile"
# degenerates to "any file touched in the last 90 days" — a single drive-by
# maintenance commit was enough to flag a hotspot. A file must clear BOTH
# the relative gate (top-quartile decayed churn) and these absolute floors:
#
# - at least HOTSPOT_MIN_COMMITS_90D commits in the window (repeated
#   recent activity, not one drive-by), AND
# - a decayed-churn score of at least HOTSPOT_MIN_TEMPORAL_SCORE (the
#   commits moved real lines — e.g. one ~50-line change today, or ~3
#   focused 20-line changes this month — not a string of one-liners),
#   OR HOTSPOT_HIGH_COMMITS_90D+ commits in the window (sustained high
#   commit volume is hotspot-grade activity even when numstat line counts
#   are unavailable, e.g. binary files). The 8-commit escape matches the
#   threshold the health biomarkers already treat as hotspot-equivalent.
#
# Mirrored in the SQL PERCENT_RANK path (crud/git.py::recompute_git_percentiles)
# — keep the two in sync.
HOTSPOT_MIN_COMMITS_90D: int = 3
HOTSPOT_MIN_TEMPORAL_SCORE: float = 0.5
HOTSPOT_HIGH_COMMITS_90D: int = 8

# Allowlist of extensions for which per-file git indexing (blame, commit
# history, hotspot/stable classification) is worth running.  Anything NOT in
# this set is skipped — data, config, markup, dotfiles, and binaries add no
# documentation value, and git blame on large JSON/YAML files is very slow.
# Co-change detection still runs across ALL tracked files regardless.
# Derived from the centralised LanguageRegistry — all code language extensions.
_CODE_EXTENSIONS: frozenset[str] = _LANG_REGISTRY.all_code_extensions()

# Pack memory each git process the indexer runs may map. Git maps pack files
# in windows and, with its 64-bit defaults, never unmaps one: on a 15 GiB pack a
# history walk or the commit-graph write touched every window and showed ~15 GiB
# resident, and eight blame workers each held their own windows. Those pages are
# file-backed (the machine's free memory barely moves) but they count toward a
# process's resident size and a container's limit. These bounds keep a blame or
# history walk well under 1 GiB; eight blames at once ran 2% slower with them.
_PACK_WINDOW_OPTIONS: tuple[str, ...] = ("core.packedGitLimit=1g", "core.packedGitWindowSize=128m")
# The commit-graph write reads every tree in the pack once, so remapping costs
# it more: 17% at these bounds (1 GiB resident instead of 17), 28% at the ones above.
_GRAPH_PACK_WINDOW_OPTIONS: tuple[str, ...] = (
    "core.packedGitLimit=2g",
    "core.packedGitWindowSize=256m",
)

# Files larger than this skip git blame.  blame is O(lines) and blocks the
# executor thread — for large files the commit-based ownership estimate is
# used as a fallback instead.
_MAX_BLAME_SIZE_BYTES: int = 100 * 1024  # 100 KB

# A production file up to this size is still blamed, for its functions' owner
# and last change only (``git_function_blame.history_only``): the file owner
# and the health biomarkers keep the cap above. Without it a function in a
# large module has no owner at all.
_MAX_FUNCTION_BLAME_SIZE_BYTES: int = 512 * 1024  # 512 KB

# Maximum seconds to wait for a single file's git indexing.  If exceeded the
# file is recorded with whatever data was collected before the timeout and the
# semaphore slot is released so other files can proceed.
#
# The default is deliberately generous: a first full index of a large
# repository can run several slow git subprocesses per file (log, blame,
# renames), and a premature fire here would silently record partial data for
# files that were simply still working. Override per-repo or per-machine
# with ``REPOWISE_GIT_INDEX_TIMEOUT_S`` (a positive float, seconds).
_FILE_INDEX_TIMEOUT_SECS_ENV = "REPOWISE_GIT_INDEX_TIMEOUT_S"
_FILE_INDEX_TIMEOUT_SECS_DEFAULT: float = 120.0


def _resolve_file_index_timeout() -> float:
    """Seconds one file's git indexing may take, from env or the default.

    An unparseable or non-positive value keeps the default rather than
    silently dropping the budget (matching the other ``REPOWISE_*_TIMEOUT_S``
    resolvers in the codebase).
    """
    raw = os.environ.get(_FILE_INDEX_TIMEOUT_SECS_ENV, "").strip()
    if not raw:
        return _FILE_INDEX_TIMEOUT_SECS_DEFAULT
    try:
        seconds = float(raw)
    except ValueError:
        seconds = float("nan")
    # NaN and inf both fail ``isfinite``/``> 0``, so they land on the default
    # rather than on a budget asyncio.wait_for would treat as already expired
    # (or one it would never fire at all).
    if not math.isfinite(seconds) or not seconds > 0:
        return _FILE_INDEX_TIMEOUT_SECS_DEFAULT
    return seconds


_FILE_INDEX_TIMEOUT_SECS: float = _resolve_file_index_timeout()
