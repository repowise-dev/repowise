"""Per-file git history indexing: the ESSENTIAL baseline plus FULL-tier blame.

``index_file`` derives commit counts, authorship, churn, the temporal hotspot
score and significant commits from a precomputed commit index or a per-file
``git log``. *include_blame* gates the expensive ``git blame`` pass.
"""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import structlog

from repowise.core.author_identity import IdentityResolver, build_identity_resolver
from repowise.core.code_origin import path_origin
from repowise.core.forges import CHANGE_BODY_MARKERS, ForgeKind, change_number

from ._constants import (
    _COMMIT_CATEGORIES,
    _DECISION_SIGNAL_WORDS,
    _MAX_BLAME_SIZE_BYTES,
    _MAX_FUNCTION_BLAME_SIZE_BYTES,
    _MAX_SIGNIFICANT_COMMITS,
    _MAX_TOP_AUTHORS,
    HOTSPOT_HALFLIFE_DAYS,
    _truncate_body,
    is_fix_commit,
)
from .enrich import detect_original_path, is_significant_commit
from .function_blame import (
    _MIN_COMMITS_FOR_BLAME,
    build_blame_index,
    top_blame_identity,
)
from .line_history import LineHistory
from .records import (
    _LOG_FORMAT,
    _RECORD_SEP,
    _CommitRec,
    _extract_rename_paths,
    _parse_commit_record,
    commit_credit,
)


def _body_carries_decision(subject: str, body: str) -> bool:
    """Whether a commit body is worth retaining for decision mining.

    The body is stored once per file the commit touched, so it is kept only
    when the subject or body carries a decision-signal keyword or a
    PR-description marker: the commits the PR and git-archaeology miners read.
    """
    if not body:
        return False
    blob = f"{subject}\n{body}".lower()
    if any(marker in blob for marker in CHANGE_BODY_MARKERS):
        return True
    return any(word in blob for word in _DECISION_SIGNAL_WORDS)


logger = structlog.get_logger(__name__)

__all__ = ["DECAY_REFRESH_KEYS", "blamed_size", "decay_meta", "index_file", "new_meta"]

# The fields that move for a file nobody touched, as the repo's newest-commit
# anchor advances or its people resolver learns another name. An update
# recomputes just these for idle files off the repo-wide walk and persists a
# partial row. The primary owner is left out: blame decides it, and an idle file
# is not blamed. The co-change, entropy and prior-defect keys are merged onto
# the metadata after the per-file pass, so they refresh together.
DECAY_REFRESH_KEYS = (
    "commit_count_total",
    "commit_count_capped",
    "first_commit_at",
    "last_commit_at",
    "age_days",
    "avg_commit_size",
    "is_stable",
    "contributor_count",
    "bus_factor",
    "top_authors_json",
    "recent_owner_name",
    "recent_owner_commit_pct",
    "commit_count_90d",
    "commit_count_30d",
    "lines_added_90d",
    "lines_deleted_90d",
    "merge_commit_count_90d",
    "temporal_hotspot_score",
    "prior_defect_count",
    "prior_defect_raw_count",
    "change_entropy",
    "co_change_partners_json",
    "co_change_partner_count",
    "co_change_mass",
)


def new_meta(file_path: str) -> dict[str, Any]:
    """Return the default metadata dict for *file_path* (all fields zeroed)."""
    return {
        "file_path": file_path,
        # A non-code file: history tier only (counts, span, authors). No blame,
        # no churn signals, and kept out of the repo-relative rankings.
        "history_only": False,
        "commit_count_total": 0,
        "commit_count_90d": 0,
        "commit_count_30d": 0,
        "commit_count_capped": False,
        "first_commit_at": None,
        "last_commit_at": None,
        "primary_owner_name": None,
        "primary_owner_email": None,
        # The primary owner's share of the file's commits, and (FULL tier) of
        # its current lines by blame. The owner is the blame owner when blame
        # ran, so the two can rank different people first.
        "primary_owner_commit_pct": None,
        "primary_owner_line_pct": None,
        "top_authors_json": "[]",
        "significant_commits_json": "[]",
        "co_change_partners_json": "[]",
        "commit_categories_json": "{}",
        "is_hotspot": False,
        "is_stable": False,
        "churn_percentile": 0.0,
        "age_days": 0,
        "lines_added_90d": 0,
        "lines_deleted_90d": 0,
        "avg_commit_size": 0.0,
        "recent_owner_name": None,
        "recent_owner_commit_pct": None,
        "bus_factor": 0,
        "contributor_count": 0,
        "original_path": None,
        "merge_commit_count_90d": 0,
        # Bug-fix commits touching this file in the trailing
        # PRIOR_DEFECT_WINDOW_DAYS, anchored to as_of_ts; read by ``prior_defect``.
        # The raw count is the same walk before fix-shape filtering.
        "prior_defect_count": 0,
        "prior_defect_raw_count": 0,
        # Repo-relative rank of prior_defect_count; see enrich.compute_percentiles.
        "prior_defect_pct": 0.0,
        # Agent share of the file's commits with a known source (agent or
        # human-attested); None when no commit has one. Never a share of all
        # commits: unknown is not human (see repowise.core.attribution).
        "agent_commit_count": 0,
        "attribution_known_count": 0,
        "agent_authored_pct": None,
        "agent_tier_counts_json": "{}",
        # Distinct agent-written lines and {model_id: line_count} from the
        # repo-wide trace index, merged in by the orchestrator; default unless
        # the repo ships .agent-trace/.
        "agent_line_count": 0,
        "agent_line_model_json": "{}",
        "temporal_hotspot_score": 0.0,
        # Change entropy (Hassan HCM) from the repo-wide co-change walk. 0.0
        # keeps the signal silent on the ESSENTIAL tier and never-co-changed files.
        "change_entropy": 0.0,
        "change_entropy_pct": 0.0,
        # Co-change breadth over every partner found, not the truncated list's
        # length; defaults keep ``co_change_scatter`` silent without the walk.
        "co_change_partner_count": 0,
        "co_change_mass": 0.0,
        "co_change_scatter_pct": 0.0,
    }


def _parse_per_file_log(
    repo: Any,
    file_path: str,
    *,
    commit_limit: int,
    follow_renames: bool,
    provenance_classifier: Any | None = None,
    note_agents: dict[str, Any] | None = None,
    trace_index: Any | None = None,
) -> tuple[list[_CommitRec] | None, str | None]:
    """Run a per-file ``git log --numstat`` and parse it into commit records.

    Returns ``(commits, original_path)``. Only used when no precomputed commit
    index is available (i.e. when rename-tracking is on).
    """
    try:
        raw = repo.git.log(*_per_file_log_args(file_path, commit_limit, follow_renames))
    except Exception:
        return None, None

    if not raw.strip():
        return [], None

    known_paths, orig_path = _known_paths(repo, file_path, commit_limit, follow_renames)
    labeler = (
        _CommitLabeler(provenance_classifier, note_agents, trace_index)
        if provenance_classifier is not None
        else None
    )
    # Split on the NUL record separator rather than newlines so multi-line
    # commit bodies (``%b``) don't get mistaken for numstat rows.
    commits: list[_CommitRec] = []
    for record in raw.split(_RECORD_SEP):
        if not record.strip():
            continue
        parsed = _parse_commit_record(record)
        if parsed is None:
            continue
        header, numstat_lines = parsed
        current = _CommitRec(
            sha=header["sha"],
            author_name=header["author_name"],
            author_email=header["author_email"],
            ts=header["ts"],
            is_merge=header["is_merge"],
            subject=header["subject"],
            body=header["body"],
            credit=commit_credit(header),
            changelist=header.get("changelist"),
        )
        commits.append(current)
        changed_paths = _add_own_churn(current, numstat_lines, known_paths)
        if labeler is not None:
            prov = labeler.label(header, changed_paths)
            current.agent = prov.agent
            current.agent_tier = prov.autonomy_tier
            current.attribution = prov.attribution
    return commits, orig_path


def _per_file_log_args(file_path: str, commit_limit: int, follow_renames: bool) -> list[str]:
    # No merges in any lane: "commits" means non-merge commits everywhere, so a
    # file's count means the same thing whichever lane produced it.
    walk = [
        "--no-merges",
        f"-{commit_limit}",
        "-M",
        "--numstat",
        f"--format={_LOG_FORMAT}",
        "--",
        file_path,
    ]
    if follow_renames:
        return ["--follow", *walk]
    # The repo-wide lanes' contract also carries the full diff for churn and
    # changed paths, so a file moving between lanes keeps the same history.
    return ["--full-diff", *walk]


def _known_paths(
    repo: Any, file_path: str, commit_limit: int, follow_renames: bool
) -> tuple[set[str], str | None]:
    """The names this file's churn is matched under, and its original path under ``--follow``."""
    known_paths: set[str] = {file_path}
    if not follow_renames:
        return known_paths, None
    orig_path = detect_original_path(repo, file_path, commit_limit)
    if orig_path:
        known_paths.add(orig_path)
    return known_paths, orig_path


def _add_own_churn(
    current: _CommitRec, numstat_lines: list[str], known_paths: set[str]
) -> set[str]:
    """Add the churn of rows naming this file to *current*; return every changed path.

    A rename row naming one of this file's paths adds its other name to *known_paths*.
    """
    changed_paths: set[str] = set()
    for line in numstat_lines:
        numstat_parts = line.split("\t")
        if len(numstat_parts) < 3:
            continue
        match_path = numstat_parts[2]
        renamed = "=>" in match_path
        if renamed:
            _old, _new = _extract_rename_paths(match_path, known_paths)
            match_path = _new or match_path
        changed_paths.add(match_path)
        if match_path in known_paths:
            _add_row_churn(current, numstat_parts)
            # Accumulate: a later row for the file must not clear the rename.
            current.pure_move |= renamed and numstat_parts[:2] == ["0", "0"]
    # Still a pure move only if no row for the file changed a line.
    current.pure_move = current.pure_move and not (current.added or current.deleted)
    return changed_paths


def _add_row_churn(current: _CommitRec, numstat_parts: list[str]) -> None:
    try:
        current.added += int(numstat_parts[0]) if numstat_parts[0] != "-" else 0
        current.deleted += int(numstat_parts[1]) if numstat_parts[1] != "-" else 0
    except ValueError:
        pass


class _CommitLabeler:
    """Labels a commit's agent provenance from its header and changed paths."""

    def __init__(
        self, classifier: Any, note_agents: dict[str, Any] | None, trace_index: Any | None
    ) -> None:
        self._classifier = classifier
        self._note_agents = note_agents or {}
        self._trace_index = trace_index

    def label(self, header: dict, changed_paths: set[str]) -> Any:
        from .agent_provenance import classify_commit

        return classify_commit(
            self._classifier, header, changed_paths, self._note_agents, self._trace_index
        )[0]


def index_file(
    repo: Any,
    file_path: str,
    *,
    repo_path: Path,
    commit_limit: int,
    follow_renames: bool,
    include_blame: bool = True,
    precomputed_commits: list[_CommitRec] | None = None,
    as_of_ts: float | None = None,
    provenance_classifier: Any | None = None,
    note_agents: dict[str, Any] | None = None,
    trace_index: Any | None = None,
    history_only: bool = False,
    forge: ForgeKind = ForgeKind.GENERIC,
    shallow_roots: frozenset[str] = frozenset(),
    resolve: IdentityResolver | None = None,
    line_history: LineHistory | None = None,
) -> dict:
    """Index a single file's git history. Runs in executor.

    With *precomputed_commits* (the batched full-repo path) no per-file
    ``git log`` runs. *include_blame* gates the FULL-tier ``git blame``
    ownership pass; the ESSENTIAL tier falls back to commit-author ownership.

    *as_of_ts* anchors the 90d/30d windows, age and temporal decay to the
    repo's newest commit, so re-indexing the same commit yields the same
    windows and a historical checkout measures the 90 days before it. Falls
    back to ``now()``.

    *history_only* (a non-code file) keeps the history tier: commit counts and
    windows, first and last commit, and authorship. Blame, the decayed churn
    score, agent provenance and commit-message mining stay code-only.

    *forge* is the repo's forge, read first when a commit message names the
    change it merged.

    *shallow_roots* are the commits a shallow clone cut. Git shows each as
    adding every file it holds, so they still count as commits here but credit
    no author, are never a key commit and add no churn. A file whose history
    reaches one is marked ``commit_count_capped``: its first commit is where
    the clone's history starts, not when the file was made.

    *resolve* is the repo's people resolver (:func:`.records.repo_people`):
    every author figure keys on it. Without one, the file's own authors are
    merged by the same rules.

    *line_history* is the run's one-pass blame; a file it cannot answer is
    blamed on its own.
    """
    now = _window_anchor(as_of_ts)

    meta = new_meta(file_path)
    meta["history_only"] = history_only

    orig_path: str | None = None
    if precomputed_commits is not None:
        commits: list[_CommitRec] = precomputed_commits
    else:
        commits, orig_path = _parse_per_file_log(
            repo,
            file_path,
            commit_limit=commit_limit,
            follow_renames=follow_renames,
            provenance_classifier=provenance_classifier,
            note_agents=note_agents,
            trace_index=trace_index,
        )
        if commits is None:
            return {"file_path": file_path}

    if not commits:
        return meta

    authored = _authored(commits, shallow_roots)
    _add_counts(meta, commits, authored, commit_limit)

    # Each step writes its fields in turn, so a failure keeps the fields
    # the earlier steps already wrote.
    try:
        authors = _add_history(meta, commits, authored, now, resolve)
        if history_only:
            return meta
        _add_agent_rollup(meta, commits)
        meta["temporal_hotspot_score"] = _temporal_hotspot_score(authored, now)
        if include_blame:
            _add_blame_ownership(meta, repo, repo_path, now, authors, authored, line_history)
        _add_commit_messages(meta, authored, forge)
        # Only the per-file ``--follow`` walk reports an original path.
        if orig_path:
            meta["original_path"] = orig_path
    except Exception:
        logger.debug("git_indexer_partial_failure", file_path=file_path, exc_info=True)

    return meta


def _add_counts(
    meta: dict[str, Any],
    commits: list[_CommitRec],
    authored: list[_CommitRec],
    commit_limit: int,
) -> None:
    meta["commit_count_total"] = len(commits)
    meta["commit_count_capped"] = _history_capped(commits, authored, commit_limit)


def _add_history(
    meta: dict[str, Any],
    commits: list[_CommitRec],
    authored: list[_CommitRec],
    now: datetime,
    resolve: IdentityResolver | None,
) -> _Authors:
    """Span, windows and commit ownership: what the file's commits alone give."""
    ninety_days_ago_ts = (now - timedelta(days=90)).timestamp()
    thirty_days_ago_ts = (now - timedelta(days=30)).timestamp()
    _add_span(meta, commits, authored, now)
    authors = _Authors.tally(authored, ninety_days_ago_ts, resolve)
    _add_windows(meta, authored, ninety_days_ago_ts, thirty_days_ago_ts)
    _add_ownership(meta, authors)
    meta["is_stable"] = _is_stable(meta)
    return authors


def _authored(commits: list[_CommitRec], shallow_roots: frozenset[str]) -> list[_CommitRec]:
    """*commits* without a shallow clone's cut commits, which changed no file here."""
    if not shallow_roots:
        return commits
    return [c for c in commits if c.sha not in shallow_roots]


def _history_capped(
    commits: list[_CommitRec], authored: list[_CommitRec], commit_limit: int
) -> bool:
    """Whether older history is missing: the commit cap was hit or a shallow clone cut it."""
    return len(commits) >= commit_limit or len(authored) < len(commits)


def decay_meta(
    file_path: str,
    commits: list[_CommitRec],
    as_of_ts: float | None,
    shallow_roots: frozenset[str] = frozenset(),
    resolve: IdentityResolver | None = None,
    *,
    commit_limit: int,
) -> dict:
    """A code file's :data:`DECAY_REFRESH_KEYS`, as :func:`index_file` computes them.

    Skips the provenance and commit-message work the idle refresh would discard.
    """
    now = _window_anchor(as_of_ts)
    meta = new_meta(file_path)
    if commits:
        authored = _authored(commits, shallow_roots)
        _add_counts(meta, commits, authored, commit_limit)
        _add_history(meta, commits, authored, now, resolve)
        meta["temporal_hotspot_score"] = _temporal_hotspot_score(authored, now)
    return meta


def _window_anchor(as_of_ts: float | None) -> datetime:
    if as_of_ts is not None:
        return datetime.fromtimestamp(as_of_ts, tz=UTC)
    return datetime.now(UTC)


def _add_span(
    meta: dict[str, Any], commits: list[_CommitRec], authored: list[_CommitRec], now: datetime
) -> None:
    """First commit and age from every commit, last commit from *authored* ones.

    A shallow clone's cut commit is where the visible history starts, but it
    changed nothing here, so it is never the file's last change.
    """
    timestamps = [c.ts for c in commits if c.ts > 0]
    if timestamps:
        first_ts = min(timestamps)
        meta["first_commit_at"] = datetime.fromtimestamp(first_ts, tz=UTC)
        meta["age_days"] = (now - datetime.fromtimestamp(first_ts, tz=UTC)).days
    changed = [c.ts for c in authored if c.ts > 0]
    if changed:
        meta["last_commit_at"] = datetime.fromtimestamp(max(changed), tz=UTC)


def _add_windows(
    meta: dict[str, Any],
    commits: list[_CommitRec],
    ninety_days_ago_ts: float,
    thirty_days_ago_ts: float,
) -> None:
    """Commit counts and churn over the trailing 90 and 30 days."""
    for c in commits:
        if c.ts >= ninety_days_ago_ts:
            meta["commit_count_90d"] += 1
            meta["lines_added_90d"] += c.added
            meta["lines_deleted_90d"] += c.deleted
            if c.is_merge:
                meta["merge_commit_count_90d"] += 1
        if c.ts >= thirty_days_ago_ts:
            meta["commit_count_30d"] += 1

    c90 = meta["commit_count_90d"]
    total_churn = meta["lines_added_90d"] + meta["lines_deleted_90d"]
    meta["avg_commit_size"] = total_churn / c90 if c90 > 0 else 0.0


_BACKPORT_TAG_RE = re.compile(
    r"\[(?:PR\s*#(\d+)[^\]]*backport|[^\]]*\bbackport\b[^\]]*)\]", re.IGNORECASE
)
_BACKPORT_PREFIX_RE = re.compile(
    r"^backport\s+(?:of\s+)?(?:#\d+|v?\d+\.\d+|to\s+)", re.IGNORECASE
)
_REVERT_RE = re.compile(r"^revert\b", re.IGNORECASE)
_PR_PAREN_RE = re.compile(r"\(#(\d+)\)")
_PR_TAG_RE = re.compile(r"#(\d+)")


def _extract_backport_pr(
    subject: str,
    parens: list[str],
    tag_match: re.Match[str] | None,
) -> str | None:
    if len(parens) >= 2:
        return parens[0]
    if tag_match and tag_match.group(1):
        return tag_match.group(1)
    if parens:
        return parens[0]
    all_prs = _PR_TAG_RE.findall(subject)
    return all_prs[0] if all_prs else None


def _commit_change_key(subject: str, sha: str = "") -> tuple[str, bool, str | None]:
    """Return ``(change_id, is_backport, pr_number)`` for *subject*.

    A backport subject carries the original PR number alongside the backport PR,
    e.g. ``[PR #13930/b1f6c87b backport][3.14] ... (#13942)`` or
    ``... (#13833) (#13836)``.
    """
    parens = _PR_PAREN_RE.findall(subject)
    is_revert = bool(_REVERT_RE.search(subject))
    tag_match = _BACKPORT_TAG_RE.search(subject)
    prefix_match = _BACKPORT_PREFIX_RE.search(subject)

    is_backport = (
        not is_revert
        and (len(parens) >= 2 or bool(tag_match) or bool(prefix_match))
    )

    if is_backport:
        original_pr = _extract_backport_pr(subject, parens, tag_match)
        ckey = f"pr:{original_pr}" if original_pr else f"backport:{sha}"
        return ckey, True, original_pr

    # Ordinary non-backport commits are keyed by sha so distinct commits
    # sharing a PR suffix (e.g. from GitHub rebase-and-merge) count individually.
    ckey = f"sha:{sha}"
    pr_num = parens[-1] if parens else None
    return ckey, False, pr_num


def _group_by_author_change(
    authored: list[_CommitRec],
    credited: list[tuple[str, str]],
    resolve: IdentityResolver,
    seen_names: dict[str, str],
) -> dict[tuple[str, str], list[_CommitRec]]:
    by_change: dict[tuple[str, str], list[_CommitRec]] = {}
    pr_keys: dict[tuple[str, str], str] = {}
    parsed: list[tuple[_CommitRec, str, str, bool, str | None]] = []

    for c, (name, email) in zip(authored, credited, strict=True):
        key = resolve(name, email)
        seen_names.setdefault(key, name)
        ckey, is_bp, pr_num = _commit_change_key(c.subject, c.sha)
        parsed.append((c, key, ckey, is_bp, pr_num))

    for c, key, ckey, is_bp, pr_num in parsed:
        if not is_bp:
            by_change.setdefault((key, ckey), []).append(c)
            if pr_num and (key, pr_num) not in pr_keys:
                pr_keys[(key, pr_num)] = ckey

    for c, key, ckey, is_bp, pr_num in parsed:
        if not is_bp:
            continue
        target = pr_keys.get((key, pr_num)) if pr_num else None
        if target:
            by_change[(key, target)].append(c)
        else:
            if pr_num:
                pr_keys[(key, pr_num)] = ckey
            by_change.setdefault((key, ckey), []).append(c)

    return by_change


@dataclass
class _Authors:
    """Per-identity commit counts and first/last commit times.

    Keyed on the people resolver, never the display name: one person who
    commits as "Jane Doe" and "jdoe", or from a real and a noreply email, is
    one author, so the bus factor, owners and top authors do not split them.
    """

    resolve: IdentityResolver
    counts: Counter[str] = field(default_factory=Counter)
    recent_counts: Counter[str] = field(default_factory=Counter)
    # The name each identity was seen under here, for an identity the
    # resolver was not built from (a merge-only author of a repo-wide one).
    seen_names: dict[str, str] = field(default_factory=dict)
    # Each author's own first/last commit to this file, not the file's: a
    # co-owner touching a shared file must not refresh everyone's "last touched".
    first_ts: dict[str, int] = field(default_factory=dict)
    last_ts: dict[str, int] = field(default_factory=dict)

    @classmethod
    def tally(
        cls,
        commits: list[_CommitRec],
        recent_since_ts: float,
        resolve: IdentityResolver | None = None,
    ) -> _Authors:
        """*resolve* is the repo's people resolver; without one, the file's own
        authors are merged by the same rules."""
        authored = [c for c in commits if not c.pure_move]  # moving a file is not authoring it
        # A coding agent's commit counts for the person behind it, when git names one.
        credited = [c.credit or (c.author_name, c.author_email) for c in authored]
        if resolve is None:
            resolve = build_identity_resolver(credited)
        authors = cls(resolve)

        # Count one commit per change: backports to release branches of the same
        # change/fix must not count as multiple commits for the author.
        by_author_change = _group_by_author_change(
            authored, credited, resolve, authors.seen_names
        )

        for (key, _ckey), group in by_author_change.items():
            authors.counts[key] += 1
            if any(c.ts >= recent_since_ts for c in group):
                authors.recent_counts[key] += 1
            valid_ts = [c.ts for c in group if c.ts > 0]
            if valid_ts:
                authors.last_ts[key] = max(authors.last_ts.get(key, 0), max(valid_ts))
                authors.first_ts[key] = min(authors.first_ts.get(key, valid_ts[0]), min(valid_ts))

        return authors

    def name(self, key: str) -> str:
        return self.resolve.display_name(key, self.seen_names.get(key))

    def entry(self, key: str, count: int) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "name": self.name(key),
            "email": self.resolve.email(key),
            "commit_count": count,
            "recent_commit_count": self.recent_counts.get(key, 0),
        }
        if key in self.last_ts:
            entry["last_commit_ts"] = self.last_ts[key]
        if key in self.first_ts:
            entry["first_commit_ts"] = self.first_ts[key]
        return entry


def _add_agent_rollup(meta: dict[str, Any], commits: list[_CommitRec]) -> None:
    """Agent commits, commits with a known source, and the per-tier breakdown.

    Leaves the defaults when attribution is off (every label ``None``).
    """
    if all(c.attribution is None for c in commits):
        return
    agent_commits = [c for c in commits if c.agent]
    known = len(agent_commits) + sum(1 for c in commits if c.attribution == "human_attested")
    meta["agent_commit_count"] = len(agent_commits)
    meta["attribution_known_count"] = known
    meta["agent_authored_pct"] = len(agent_commits) / known if known else None
    tier_counts: Counter[str] = Counter(str(c.agent_tier) for c in agent_commits if c.agent_tier)
    meta["agent_tier_counts_json"] = json.dumps(dict(tier_counts))


def _temporal_hotspot_score(commits: list[_CommitRec], now: datetime) -> float:
    """Exponentially decayed per-commit churn."""
    _ln2 = math.log(2)
    temporal_score = 0.0
    for c in commits:
        age_days = max((now.timestamp() - c.ts) / 86400.0, 0.0)
        weight = math.exp(-_ln2 * age_days / HOTSPOT_HALFLIFE_DAYS)
        lines = min((c.added + c.deleted) / 100.0, 3.0)
        temporal_score += weight * lines
    return temporal_score


def _add_ownership(meta: dict[str, Any], authors: _Authors) -> None:
    """Contributor count, bus factor, top authors and the overall and 90-day owners.

    Automation accounts (kind ``bot``: dependabot, renovate, CI) are not
    owners or contributors, so they are left out of every figure here. Coding
    agents (kind ``agent``) are kept. Commit counts and churn are computed
    elsewhere and still include bot commits.
    """
    resolve = authors.resolve
    counts = Counter({k: n for k, n in authors.counts.items() if resolve.kind(k) != "bot"})
    recent_counts = Counter(
        {k: n for k, n in authors.recent_counts.items() if resolve.kind(k) != "bot"}
    )
    meta["contributor_count"] = len(counts)
    total_commits = sum(counts.values())
    if total_commits > 0:
        meta["bus_factor"] = _bus_factor(counts, total_commits)

    top_authors = [authors.entry(key, count) for key, count in counts.most_common(_MAX_TOP_AUTHORS)]
    meta["top_authors_json"] = json.dumps(top_authors)

    if top_authors:
        primary = top_authors[0]
        meta["primary_owner_name"] = primary["name"]
        meta["primary_owner_email"] = primary["email"]
        meta["primary_owner_commit_pct"] = primary["commit_count"] / total_commits

    if recent_counts:
        recent_top = recent_counts.most_common(1)[0]
        meta["recent_owner_name"] = authors.name(recent_top[0])
        recent_total = sum(recent_counts.values())
        meta["recent_owner_commit_pct"] = recent_top[1] / recent_total if recent_total > 0 else 0.0


def _bus_factor(author_counts: Counter[str], total_commits: int) -> int:
    """How many top authors it takes to cover 80% of the commits."""
    threshold = total_commits * 0.8
    running = 0
    bus = 0
    for _name, cnt in author_counts.most_common():
        running += cnt
        bus += 1
        if running >= threshold:
            break
    return bus


def blamed_size(repo_path: Path, file_path: str) -> int | None:
    """The size of a file the FULL tier blames, or ``None`` for one it does not."""
    try:
        size = (repo_path / file_path).stat().st_size
    except OSError:
        return None
    if size > _MAX_BLAME_SIZE_BYTES and (
        size > _MAX_FUNCTION_BLAME_SIZE_BYTES or path_origin(file_path) != "production"
    ):
        return None
    return size


def _add_blame_ownership(
    meta: dict[str, Any],
    repo: Any,
    repo_path: Path,
    now: datetime,
    authors: _Authors,
    commits: list[_CommitRec],
    line_history: LineHistory | None = None,
) -> None:
    """Blame ownership plus the per-line ``BlameIndex`` (FULL tier), best effort.

    The blame owner becomes the primary owner; ``primary_owner_line_pct`` is
    their share of current lines and ``primary_owner_commit_pct`` their own
    share of the file's commits (``None`` when they made none of the indexed
    commits, e.g. every commit of theirs is older than the walked depth).

    One ``git blame --line-porcelain`` pass serves both the primary-owner
    signal and the index ``function_hotspot`` / ``code_age_volatility`` read.
    Files over the size cap are skipped: blame is O(lines) and can block the
    executor thread. The commit floor and the size cap gate the index the
    biomarkers read (``"blame_index"``). A file under the floor, or a
    production file between the size cap and
    :data:`_MAX_FUNCTION_BLAME_SIZE_BYTES`, keeps its index under
    ``"history_blame_index"`` instead: its functions get an owner and a last
    change, and nothing health scores reads it. A file over the size cap keeps
    its commit-based file owner.

    Lines from a coding agent's commit go to the person the commit tally
    credits (:attr:`_CommitRec.credit`). *commits* are the file's walked
    commits, so an agent commit older than the walk keeps its agent author.
    """
    file_path = meta["file_path"]
    try:
        size = blamed_size(repo_path, file_path)
        if size is None:
            return
        oversize = size > _MAX_BLAME_SIZE_BYTES
        blame_idx = build_blame_index(
            repo,
            file_path,
            repo_path=repo_path,
            max_size_bytes=_MAX_FUNCTION_BLAME_SIZE_BYTES,
            line_history=line_history,
        )
        if not blame_idx.lines:
            return
        blame_idx.as_of_ts = int(now.timestamp())
        scored = not oversize and meta["commit_count_total"] >= _MIN_COMMITS_FOR_BLAME
        meta["blame_index" if scored else "history_blame_index"] = blame_idx
        # Blame credits lines to the same identities the commit tally counts.
        blame_idx.authors.update(
            {c.sha: c.credit for c in commits if c.credit and c.sha in blame_idx.authors}
        )
        blame_idx.resolve = authors.resolve
        if oversize:
            return
        for name, email in blame_idx.authors.values():
            authors.seen_names.setdefault(authors.resolve(name, email), name)
        blame_key, blame_pct = top_blame_identity(blame_idx, blame_idx.lines)
        if blame_key is not None and authors.resolve.kind(blame_key) != "bot":
            meta["primary_owner_name"] = authors.name(blame_key)
            meta["primary_owner_email"] = authors.resolve.email(blame_key)
            meta["primary_owner_line_pct"] = blame_pct
            total_commits = sum(
                n for k, n in authors.counts.items() if authors.resolve.kind(k) != "bot"
            )
            own_commits = authors.counts.get(blame_key, 0)
            meta["primary_owner_commit_pct"] = (
                own_commits / total_commits if own_commits and total_commits else None
            )
    except Exception:
        pass  # blame is best-effort


def _add_commit_messages(
    meta: dict[str, Any], commits: list[_CommitRec], forge: ForgeKind = ForgeKind.GENERIC
) -> None:
    """Significant commits (with PR numbers and decision bodies) and category counts."""
    sig_commits: list[dict[str, Any]] = []
    for c in commits:
        msg = c.subject[:200]
        if is_significant_commit(msg, c.author_name, c.author_email):
            sig_commits.append(_significant_entry(c, msg, forge))
            if len(sig_commits) >= _MAX_SIGNIFICANT_COMMITS:
                break
    # Every commit is classified, so the category ratios cover the whole history.
    category_counts: Counter[str] = Counter(
        cat for c in commits if (cat := _commit_category(c.subject[:200])) is not None
    )
    meta["significant_commits_json"] = json.dumps(sig_commits)
    meta["commit_categories_json"] = json.dumps(dict(category_counts))


def _significant_entry(
    c: _CommitRec, msg: str, forge: ForgeKind = ForgeKind.GENERIC
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "sha": c.sha[:8],
        "date": datetime.fromtimestamp(c.ts, tz=UTC).isoformat() if c.ts else "",
        "message": msg,
        "author": c.author_name,
    }
    # Squash-merge bodies carry the rationale the PR miner reads.
    raw_body = getattr(c, "body", "") or ""
    # The full subject: a squash suffix sits at its end, past the 200 kept.
    pr_number = change_number(c.subject, raw_body, forge)
    if pr_number is not None:
        entry["pr_number"] = pr_number
    if c.changelist:
        entry["changelist"] = c.changelist
    if _body_carries_decision(c.subject, raw_body):
        body = _truncate_body(raw_body)
        if body:
            entry["body"] = body
    return entry


def _commit_category(msg: str) -> str | None:
    if is_fix_commit(msg):
        return "fix"
    for cat, pattern in _COMMIT_CATEGORIES.items():
        if pattern.search(msg):
            return cat
    return None


def _is_stable(meta: dict[str, Any]) -> bool:
    """A long history with nothing in the last 90 days."""
    return meta["commit_count_total"] > 10 and meta["commit_count_90d"] == 0
