"""Relevance-ranked decision injection for the agent hooks.

Two delivery moments, both pure indexed-SQLite lookups (no LLM, no network,
target well under 100ms):

  * SessionStart (off unless ``decisions.session_start`` is on) — score the
    repo's decisions against the session's likely
    working set (dirty/staged files, branch-vs-main changed files, the previous
    session's edited files, branch-name tokens) expanded one hop via import
    edges and co-change partners, and inject the top few under a hard token
    cap. Relevance or silence: nothing clears the floor, nothing is injected.
    Never top-confidence-globally. Two labelled sections under two separate
    caps: decisions in force, then background records nobody put in force. The
    second cannot shrink the first. A dismissed record is in neither.
  * Edit-time (PostToolUse Edit/Write) — when the edited file has decisions
    in force over it (via decision_node_links), name up to three of them, one
    line each, once per session per decision, under a per-session cap.
    Background records never reach this moment.

Working agreements (records whose ``kind`` says they govern how the work is
conducted rather than the code) are not delivered by either moment: rules for
how the work is done belong in the agent's own instruction files. They stay
stored. A store written before ``kind`` existed cannot name them, so there an
unlinked session record still gets the flat base relevance it always had.

Every injected decision id is recorded in the sessions.db sidecar so the
update-time miner can check whether the guidance was followed or contradicted
(usage feedback v1). Same operational rules as the rest of augment: any
failure degrades to silence, never an error in the agent transcript.
"""

from __future__ import annotations

import contextlib
import json
import re
import sqlite3
from pathlib import Path

from repowise.core.analysis.decisions.provenance import holds_private_text
from repowise.core.co_change import parse_partners

# --- SessionStart tunables -------------------------------------------------

#: Hard budget for the whole injected block, in estimated tokens (chars/4).
_TOKEN_CAP = 400
#: Minimum final score a decision needs to be injected at all. Rescaled when
#: confidence stopped being near-constant per source: keeping 0.25 would have
#: turned this into a gate on how much a record states.
_RELEVANCE_FLOOR = 0.20
#: Never inject more than this many decisions regardless of the token cap.
_MAX_ITEMS = 6
#: Working-set caps keep the SQL IN-lists and the hop expansion bounded.
_MAX_SEEDS = 30
_MAX_HOP = 100

#: Hop weights: a decision governing a file the session is actually touching
#: outranks one governing a neighbor of that file.
_W_SEED_FILE = 0.6
_W_HOP_FILE = 0.3
#: Module links are broader claims than file links, so they count for half.
_MODULE_FACTOR = 0.5
#: Score contribution when a branch-name token appears in the decision text.
_W_BRANCH_TOKEN = 0.4
#: Base relevance for working agreements (accepted, ``kind = 'agreement'``, no
#: node links). They apply everywhere, so SessionStart is their only path.
_W_GLOBAL_RULE = 0.5
#: At most this many unlinked global rules per block. Working-set-relevant
#: decisions must never be crowded out by always-eligible rules, and a
#: mis-promoted one-off (dogfood: "merge the backend PRs" made it to active)
#: costs at most one slot until it is dismissed.
_MAX_GLOBAL_RULES = 2

#: Budget for the background section, held separately from ``_TOKEN_CAP``
#: rather than carved out of it. A shared cap would mean every background
#: record admitted displaces a decision in force, which this section must never
#: do; a separate cap makes the trade explicit and bounded instead. Tighter
#: than the first section by design: none of these is in force. The header is
#: charged to this cap; 80 tokens are left for the lines.
_CANDIDATE_TOKEN_CAP = 103
#: Never more than this many candidates, whatever the token budget allows.
_MAX_CANDIDATE_ITEMS = 2
#: And at most one of those slots may go to an unlinked repo-wide rule. A
#: repo-wide candidate clears the relevance floor on every session by
#: construction, so without this the lane would never carry a candidate that
#: is actually about the files in hand.
_MAX_CANDIDATE_GLOBALS = 1

#: Branch-name tokens that identify workflow, not topic.
_GENERIC_BRANCH_TOKENS = frozenset(
    {
        "feat",
        "feature",
        "fix",
        "bugfix",
        "hotfix",
        "chore",
        "refactor",
        "docs",
        "test",
        "tests",
        "wip",
        "dev",
        "main",
        "master",
        "head",
        "release",
        "branch",
    }
)

# --- Edit-time tunables ------------------------------------------------------

#: At most this many decisions named for one edited file, one line each.
_MAX_EDIT_DECISIONS_PER_FILE = 3
#: Per-session cap on edit-time decisions named, across files: two fully
#: governed files' worth, then silence.
_MAX_EDIT_NOTICES = 6
#: Per-session cap on bug-history notices, one per file.
_MAX_FIX_NOTICES = 3

_CLIP_DECISION = 220
_CLIP_RATIONALE = 160


# ---------------------------------------------------------------------------
# Shared SQLite plumbing (read-only wiki.db, stdlib sqlite3 — the hook path
# must not pay the sqlalchemy import; same pattern as fast_lookup)
# ---------------------------------------------------------------------------


def _open_wiki_ro(repo_path: Path) -> sqlite3.Connection | None:
    db_path = repo_path / ".repowise" / "wiki.db"
    if not db_path.exists():
        return None
    try:
        return sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True, timeout=1)
    except sqlite3.Error:
        return None


def _clip(text: str, cap: int) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= cap else text[: cap - 1] + "…"


def _norm_path(node_id: str) -> str:
    """Link node ids are stored OS-native (backslashes on Windows); the seed
    set is POSIX. Compare everything in POSIX."""
    return (node_id or "").replace("\\", "/")


def _module_deep_enough(node_id: str) -> bool:
    """A top-level module link ("packages") governs the whole tree — that is
    an extraction artifact, not governance, and injecting it on every edit is
    pure noise (dogfood: a truncated legacy record linked to `packages` fired
    on unrelated files). Require at least two path segments."""
    return "/" in _norm_path(node_id).strip("/")


def _echoes_title(title: str, text: str) -> bool:
    """True when *text* is just the title again (legacy records often store
    the same truncated string in title, decision, and rationale)."""
    a = " ".join((title or "").lower().split())
    b = " ".join((text or "").lower().split())
    if not a or not b:
        return False
    probe = min(len(a), len(b), 60)
    return a[:probe] == b[:probe]


def _estimate_tokens(text: str) -> int:
    return len(text) // 4


# ---------------------------------------------------------------------------
# SessionStart: seed collection
# ---------------------------------------------------------------------------


def _git_lines(repo_path: Path, *args: str) -> list[str] | None:
    import subprocess

    from repowise.core.git_timeout import run_git_bounded

    try:
        # A status past the timeout is stopped, never killed holding the index lock.
        out = run_git_bounded(
            # A path with a non-ASCII byte prints quoted by default, a name no file has.
            ["git", "--no-optional-locks", "-c", "core.quotepath=off", *args],
            cwd=str(repo_path),
            encoding="utf-8",
            errors="replace",
            timeout=5,
            stdin=subprocess.DEVNULL,
        )
    except Exception:
        return None
    if out.returncode != 0:
        return None
    return [ln for ln in out.stdout.split("\n") if ln.strip()]


def _dirty_files_and_branch(repo_path: Path) -> tuple[list[str], str]:
    """Dirty + staged paths and the branch name, from one git call.

    ``git status --porcelain --branch`` carries both (the ``## branch...``
    header line), halving the subprocess cost of seed collection — git
    startup dominates this hook's latency on Windows. Renames yield the new
    path; untracked directories are skipped.
    """
    lines = _git_lines(repo_path, "status", "--porcelain", "--branch") or []
    files: list[str] = []
    branch = ""
    for ln in lines:
        if ln.startswith("## "):
            head = ln[3:].split("...", 1)[0].strip()
            branch = "" if "(" in head else head  # "## HEAD (no branch)" etc.
            continue
        path = ln[3:].strip()
        if " -> " in path:
            path = path.split(" -> ", 1)[1]
        path = path.strip().strip('"')
        if path and not path.endswith("/"):
            files.append(path)
    return files, branch


def _branch_changed_files(repo_path: Path, branch: str) -> list[str]:
    """Files changed on this branch vs the default branch (merge-base diff)."""
    if branch in ("", "HEAD", "main", "master"):
        return []
    for base in ("main", "master"):
        lines = _git_lines(repo_path, "diff", "--name-only", f"{base}...HEAD")
        if lines is not None:
            return [ln.strip() for ln in lines if ln.strip()]
    return []


def _previous_session_edits(repo_path: Path) -> list[str]:
    """Edited files recorded by the previous session's read/edit state.

    At SessionStart the state file still holds the last session's entries
    (the new session_id resets it only on the first PostToolUse event).
    """
    state_path = repo_path / ".repowise" / ".augment-session.json"
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    edits = state.get("edits") if isinstance(state, dict) else None
    return [f for f in edits if isinstance(f, str)] if isinstance(edits, dict) else []


_BRANCH_SPLIT_RE = re.compile(r"[^a-z0-9]+")


def _branch_tokens(branch: str) -> list[str]:
    """Topic-bearing tokens from a branch name (workflow prefixes dropped)."""
    return [
        t
        for t in _BRANCH_SPLIT_RE.split(branch.lower())
        if len(t) >= 3 and t not in _GENERIC_BRANCH_TOKENS
    ]


def _collect_seeds(repo_path: Path, checkout: Path | None = None) -> tuple[list[str], str]:
    """The session's likely working set (repo-relative POSIX) + branch name.

    Git runs in *checkout* (a worktree reading *repo_path*'s index), else in
    *repo_path*. The previous session's edits are the main checkout's, so a
    worktree does not take them.
    """
    tree = checkout or repo_path
    dirty, branch = _dirty_files_and_branch(tree)
    previous = _previous_session_edits(repo_path) if tree == repo_path else []
    seen: dict[str, None] = {}
    for f in dirty + _branch_changed_files(tree, branch) + previous:
        norm = f.replace("\\", "/").removeprefix("./")
        if norm:
            seen.setdefault(norm, None)
    return list(seen)[:_MAX_SEEDS], branch


# ---------------------------------------------------------------------------
# SessionStart: one-hop expansion (import edges + co-change partners)
# ---------------------------------------------------------------------------


def _looks_like_file_node(node_id: str) -> bool:
    return "::" not in node_id and not node_id.startswith("external:")


def _expand_one_hop(conn: sqlite3.Connection, seeds: list[str]) -> set[str]:
    """Files one graph/co-change hop away from the seed set."""
    if not seeds:
        return set()
    hop: set[str] = set()
    marks = ",".join("?" * len(seeds))
    with contextlib.suppress(sqlite3.Error):
        rows = conn.execute(
            f"SELECT source_node_id, target_node_id FROM graph_edges "
            f"WHERE source_node_id IN ({marks}) OR target_node_id IN ({marks})",
            (*seeds, *seeds),
        ).fetchall()
        seed_set = set(seeds)
        for src, dst in rows:
            for node in (src, dst):
                if isinstance(node, str) and node not in seed_set and _looks_like_file_node(node):
                    hop.add(node)
                    if len(hop) >= _MAX_HOP:
                        return hop
    with contextlib.suppress(sqlite3.Error):
        rows = conn.execute(
            f"SELECT co_change_partners_json FROM git_metadata WHERE file_path IN ({marks})",
            tuple(seeds),
        ).fetchall()
        for (raw,) in rows:
            for partner in parse_partners(raw):
                if partner.file_path not in seeds:
                    hop.add(partner.file_path)
                    if len(hop) >= _MAX_HOP:
                        return hop
    return hop


# ---------------------------------------------------------------------------
# Decision loading + scoring
# ---------------------------------------------------------------------------


#: Governance is acceptance, not a status string. Spelled out here rather than
#: imported because this path opens the store with stdlib sqlite3 and never
#: imports ``repowise.core``; it mirrors ``crud.authority.ACCEPTED_SQL_PREDICATE``.
_ACCEPTED = "EXISTS (SELECT 1 FROM decision_acceptances a WHERE a.decision_id = {ref}.id)"

#: What to add to a governance query on a store that predates the entity split.
#: Nothing, deliberately. This path opens the store read-only and never runs the
#: schema reconciler, so it cannot create the table and cannot wait for one: an
#: acceptance filter there would silently strip every standing decision from the
#: agent, with no error and no way for this process to fix it. The status column
#: is what such a store has, and it is what the split's own migration reads.
_UNMIGRATED = "1 = 1"

#: ``lifecycle.AGREEMENT_KIND``, spelled out for the same reason as _ACCEPTED.
_AGREEMENT_KIND = "agreement"

#: Measured trust per capture tier, for ordering the background section only.
#: It orders, it does not admit: the relevance floor still decides what enters.
_TIER_TRUST: dict[tuple[str, str], int] = {
    ("comment", ""): 2,
    ("pr", "commit_selected"): 1,
    ("git_archaeology", "commit_selected"): 1,
}


def _accepted_clause(conn: sqlite3.Connection, ref: str) -> str:
    """The acceptance filter for *ref*, or a no-op on a pre-split store."""
    try:
        found = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            ("decision_acceptances",),
        ).fetchone()
    except sqlite3.Error:
        return _UNMIGRATED
    return _ACCEPTED.format(ref=ref) if found else _UNMIGRATED


def _kind_column(conn: sqlite3.Connection) -> str:
    """``kind`` where the store has the column, ``NULL`` where it does not.

    Probed the way :func:`_accepted_clause` probes for the acceptance table,
    and for the same reason: this path opens the store read-only, never runs
    the schema reconciler, and so has to read whatever it is given. Selecting
    a literal NULL keeps one shape of row for both stores, and NULL is what
    :func:`_is_repo_wide` reads as "this store cannot answer".
    """
    try:
        cols = conn.execute("PRAGMA table_info(decision_records)").fetchall()
    except sqlite3.Error:
        return "NULL"
    return "kind" if any(c[1] == "kind" for c in cols) else "NULL"


def _has_column(conn: sqlite3.Connection, column: str) -> bool:
    """Whether ``decision_records`` has *column* on this store.

    Probed for the reason :func:`_kind_column` gives. A store without
    ``scope_basis`` cannot say how a record was scoped, so it delivers nothing
    on evidence and keeps the acceptance path it has.
    """
    try:
        return any(c[1] == column for c in conn.execute("PRAGMA table_info(decision_records)"))
    except sqlite3.Error:
        return False


def _load_active_decisions(conn: sqlite3.Connection) -> list[dict]:
    """Accepted, current decisions with their node links, as plain dicts."""
    return _load_decisions(
        conn,
        "status = 'active' AND " + _accepted_clause(conn, "decision_records"),
    )


def _load_candidate_decisions(conn: sqlite3.Connection) -> list[dict]:
    """Records nobody has accepted, and that nobody has tombstoned either.

    The mirror image of :func:`_load_active_decisions`, and the same statuses
    ``_answer_context.fetch_relevant_decisions`` reads: ``active`` and
    ``proposed`` are live claims, while ``deprecated``, ``superseded`` and
    ``dismissed`` are history and must not be put to an agent as something to
    consider. Dismissed is the load-bearing one — a candidate tombstoned
    without ever having been accepted carries no acceptance row, so the
    acceptance test alone reads it as an ordinary candidate.

    On a store that predates the entity split :func:`_accepted_clause` is
    ``1 = 1``, so this returns nothing at all. That is the right answer rather
    than a degradation: such a store cannot tell a candidate from a decision,
    and the fallback it does have already delivers its records through the
    accepted path. Guessing here would inject its whole review queue.
    """
    return _load_decisions(
        conn,
        "status IN ('active', 'proposed') AND NOT ("
        + _accepted_clause(conn, "decision_records")
        + ")",
    )


def _load_decisions(conn: sqlite3.Connection, where: str) -> list[dict]:
    """Decision rows matching *where*, with their node links, as plain dicts.

    Working agreements are never among them (see the module docstring).
    """
    kind = _kind_column(conn)
    if kind == "kind":
        where = f"({where}) AND COALESCE(kind, '') <> '{_AGREEMENT_KIND}'"
    try:
        rows = conn.execute(
            "SELECT id, title, decision, rationale, confidence, staleness_score, source, "
            + kind
            + ", "
            + ("COALESCE(scope_basis, '')" if _has_column(conn, "scope_basis") else "''")
            + ", evidence_file FROM decision_records WHERE "
            + where
        ).fetchall()
    except sqlite3.Error:
        return []
    decisions = [
        {
            "id": r[0],
            "title": r[1] or "",
            "decision": r[2] or "",
            "rationale": r[3] or "",
            "confidence": r[4] if isinstance(r[4], (int, float)) else 0.5,
            "staleness": r[5] if isinstance(r[5], (int, float)) else 0.0,
            "source": r[6] or "",
            "kind": r[7],
            "basis": r[8] or "",
            "links": [],
        }
        for r in rows
        if not holds_private_text(r[6], r[9])
    ]
    if not decisions:
        return []
    by_id = {d["id"]: d for d in decisions}
    marks = ",".join("?" * len(by_id))
    with contextlib.suppress(sqlite3.Error):
        for decision_id, node_id, link_type in conn.execute(
            f"SELECT decision_id, node_id, link_type FROM decision_node_links "
            f"WHERE decision_id IN ({marks})",
            tuple(by_id),
        ):
            by_id[decision_id]["links"].append((_norm_path(node_id), link_type))
    return decisions


def _is_repo_wide(decision: dict) -> bool:
    """Whether *decision* governs the repository rather than particular files.

    Mirrors ``decisions.lifecycle.is_repo_wide``:
    an agreement that names files has been given a real scope by something and
    the ordinary overlap rules apply to it, so the noun is necessary and not
    sufficient.

    A store written before the entity split has no noun to read, and refusing
    to call anything repo-wide there would stop delivering the rules it does
    hold. That store gets the guess this function replaces.
    """
    if decision["kind"] is None:
        return not decision["links"] and decision["source"] == "session"
    return decision["kind"] == _AGREEMENT_KIND and not decision["links"]


def _freshness(staleness: float) -> float:
    """Staleness discounts relevance but never zeroes an otherwise-relevant hit."""
    return 1.0 - 0.6 * max(0.0, min(1.0, staleness))


def _overlap_score(links: list[tuple[str, str]], seeds: set[str], hop: set[str]) -> float:
    score = 0.0
    for node_id, link_type in links:
        if link_type == "module":
            if not _module_deep_enough(node_id):
                continue  # a top-level module link "governs" everything: noise
            prefix = node_id.rstrip("/") + "/"
            if any(f.startswith(prefix) for f in seeds):
                score += _W_SEED_FILE * _MODULE_FACTOR
            elif any(f.startswith(prefix) for f in hop):
                score += _W_HOP_FILE * _MODULE_FACTOR
        elif node_id in seeds:
            score += _W_SEED_FILE
        elif node_id in hop:
            score += _W_HOP_FILE
    return min(1.0, score)


def _score_decision(
    decision: dict, seeds: set[str], hop: set[str], branch_tokens: list[str]
) -> float:
    relevance = _overlap_score(decision["links"], seeds, hop)
    if branch_tokens:
        text = f"{decision['title']} {decision['decision']}".lower()
        if any(t in text for t in branch_tokens):
            relevance = min(1.0, relevance + _W_BRANCH_TOKEN)
    if _is_repo_wide(decision):
        # A working agreement: it applies everywhere, so it gets a base
        # relevance instead of file overlap.
        relevance = max(relevance, _W_GLOBAL_RULE)
    return relevance * decision["confidence"] * _freshness(decision["staleness"])


# ---------------------------------------------------------------------------
# SessionStart entry point
# ---------------------------------------------------------------------------


def _format_decision_line(decision: dict) -> str:
    title = _clip(decision["title"], 100)
    body = _clip(decision["decision"], _CLIP_DECISION)
    rationale = _clip(decision["rationale"], _CLIP_RATIONALE)
    # Legacy records echo the title into decision/rationale; saying a thing
    # once is guidance, saying it three times is noise.
    if _echoes_title(decision["title"], body):
        body = ""
    if _echoes_title(decision["title"], rationale) or _echoes_title(body, rationale):
        rationale = ""
    line = f"- {title}: {body}" if body else f"- {title}"
    if rationale:
        line += f" (because {rationale})"
    return line


_ACCEPTED_HEADER = (
    "[repowise] Standing decisions relevant to this session's working set "
    "(accumulated from prior sessions; follow them unless the user says otherwise):"
)

#: Background records are not in force. The header carries the whole of that
#: distinction in the transcript, so it says it in words rather than leaving an
#: agent to infer it from a blank line. Source-neutral: these come from PRs,
#: commits, comments and unmerged agent records as well as sessions.
_CANDIDATE_HEADER = (
    "[repowise] Background from this repository's history, not in force; "
    "context only, not rules:"
)


def _tier_trust(decision: dict) -> int:
    """How far the capture tier of *decision* was measured to be trusted."""
    return _TIER_TRUST.get((decision.get("source") or "", decision.get("basis") or ""), 0)


def _rank(
    decisions: list[dict],
    seeds: set[str],
    hop: set[str],
    tokens: list[str],
    *,
    by_tier: bool = False,
) -> list[dict]:
    """Decisions above the relevance floor, most relevant first.

    *by_tier* orders by measured capture tier before relevance, for the
    candidate lane only: nobody has agreed to anything there, so how a record
    was scoped is all that separates two of them. The accepted lane does not
    use it, because a signature outranks a capture tier.
    """
    scored = [(d, _score_decision(d, seeds, hop, tokens)) for d in decisions]
    scored = [(d, score) for d, score in scored if score >= _RELEVANCE_FLOOR]
    if by_tier:
        scored.sort(key=lambda pair: (_tier_trust(pair[0]), pair[1]), reverse=True)
    else:
        scored.sort(key=lambda pair: pair[1], reverse=True)
    return [d for d, _ in scored]


def _select_lines(
    ranked: list[dict], header: str, token_cap: int, max_items: int, max_globals: int
) -> tuple[list[str], list[dict]]:
    """Render *ranked* under its own caps.

    Returns the header plus the rendered lines, and the decisions behind them.
    The caps are arguments rather than module reads because the two sections
    are budgeted separately, which is the point of having two.

    A line that does not fit is skipped, not read as the end of the list. One
    line can cost more than a whole section's budget, so stopping there makes
    the section's contents a function of the top record's verbosity rather
    than of its rank, and a single wordy record silences the section.
    """
    lines = [header]
    budget = token_cap - _estimate_tokens(header)
    shown: list[dict] = []
    globals_shown = 0
    for decision in ranked:
        if len(shown) >= max_items:
            break
        is_global = _is_repo_wide(decision)
        if is_global and globals_shown >= max_globals:
            continue
        line = _format_decision_line(decision)
        cost = _estimate_tokens(line)
        if cost > budget:
            continue
        lines.append(line)
        budget -= cost
        shown.append(decision)
        if is_global:
            globals_shown += 1
    return lines, shown


def _session_start_enabled(repo_path: Path) -> bool:
    """Whether this repository asked for decisions at session start. Off by default."""
    from repowise.core.analysis.decisions.policy_store import load_policy

    try:
        return load_policy(repo_path).policy.session_start_on
    except Exception:  # an unreadable config never fails a session start
        return False


def _delivers(repo_path: Path) -> bool:
    """Whether this repository shows decisions at all (``decisions.mode`` not off)."""
    from repowise.core.analysis.decisions.policy_store import layer_mode

    return layer_mode(repo_path) != "off"


def _session_decision_block(
    repo_path: Path, session_id: str, checkout: Path | None = None
) -> str | None:
    """The SessionStart decision block, or None while ``decisions.session_start`` is off.

    Checked before any git call or store read, so the default costs one config
    read and nothing else.
    """
    if not _session_start_enabled(repo_path):
        return None
    return _ranked_session_block(repo_path, session_id, checkout)


def _ranked_session_block(
    repo_path: Path, session_id: str, checkout: Path | None = None
) -> str | None:
    """The relevance-ranked SessionStart decision block, or None (silence).

    Two sections under two budgets: accepted decisions under ``_TOKEN_CAP``,
    exactly as before, then candidates under ``_CANDIDATE_TOKEN_CAP``. The
    accepted section is selected first and nothing in the second can reduce
    what it holds, so restoring candidates cannot cost an agent a rule it is
    given today. Either section may come back empty; the block is emitted when
    either one is not.
    """
    conn = _open_wiki_ro(repo_path)
    if conn is None:
        return None
    try:
        decisions = _load_active_decisions(conn)
        candidates = _load_candidate_decisions(conn)
        if not decisions and not candidates:
            return None
        seeds, branch = _collect_seeds(repo_path, checkout)
        seed_set = set(seeds)
        hop = _expand_one_hop(conn, seeds)
        tokens = _branch_tokens(branch)
        ranked = _rank(decisions, seed_set, hop, tokens)
        ranked_candidates = _rank(candidates, seed_set, hop, tokens, by_tier=True)
    finally:
        conn.close()

    accepted_lines, shown = _select_lines(
        ranked, _ACCEPTED_HEADER, _TOKEN_CAP, _MAX_ITEMS, _MAX_GLOBAL_RULES
    )
    candidate_lines, candidates_shown = _select_lines(
        ranked_candidates,
        _CANDIDATE_HEADER,
        _CANDIDATE_TOKEN_CAP,
        _MAX_CANDIDATE_ITEMS,
        _MAX_CANDIDATE_GLOBALS,
    )
    lines: list[str] = []
    if shown:
        lines += accepted_lines
    if candidates_shown:
        lines += candidate_lines
    if not lines:
        return None
    from repowise.cli.hook_ledger import _record_injections

    block = "\n".join(lines)
    _record_injections(
        repo_path,
        session_id,
        [d["id"] for d in shown + candidates_shown],
        node_id="",
        chars=len(block),
    )
    return block


# ---------------------------------------------------------------------------
# Edit-time governing-decision notice
# ---------------------------------------------------------------------------


def _governing_decisions(conn: sqlite3.Connection, rel: str) -> list[dict]:
    """Decisions in force over *rel*, the most specific first.

    In force means accepted: by a person, by an agent, or by the merge of the
    commit an agent's record cites. A record nobody put in force is background
    and is never delivered here, however it was mined. A record held until its
    commit lands has no acceptance yet, so it never reaches this moment either.

    A decision governs the paths its scope names: the file itself, or a
    directory the file sits under when the scope names a directory, which is
    what makes a file created there governed too. Module links are not read. A
    record's module list is the folders its files sit in, so reading it would
    let a decision about two files govern their whole directory tree; ``get_why``
    path mode and the core governing-by-file query follow the same rule.

    Link node ids are matched in POSIX regardless of how they were stored
    (Windows extraction persists backslashes).
    """
    out: list[dict] = []
    seen: set[str] = set()
    in_force = f"d.status = 'active' AND {_accepted_clause(conn, 'd')}"
    # char(92) is a backslash; a directory scope may be stored with a trailing slash.
    node = "RTRIM(REPLACE(l.node_id, char(92), '/'), '/')"
    with contextlib.suppress(sqlite3.Error):
        for row in conn.execute(
            f"SELECT d.id, d.title, d.decision, d.rationale, {_currency_inputs(conn)} "
            "FROM decision_node_links l JOIN decision_records d ON d.id = l.decision_id "
            f"WHERE l.link_type = 'file' AND ({node} = ?1 "
            f"OR substr(?1, 1, length({node}) + 1) = {node} || '/') "
            f"AND ({in_force}) "
            f"ORDER BY {node} = ?1 DESC, length({node}) DESC, "
            "COALESCE(d.staleness_score, 0) ASC, COALESCE(d.confidence, 0) DESC, d.id",
            (rel,),
        ):
            if row[0] not in seen and not holds_private_text(*row[-2:]):
                seen.add(row[0])
                decision = _governing_row(row)
                if decision is not None:
                    out.append(decision)
    return out


def _currency_inputs(conn: sqlite3.Connection) -> str:
    """The columns :func:`effective_currency` reads, as a ``SELECT`` fragment over ``d``.

    The stored currency is the latest acceptance row that is not a pin mark,
    the row ``authority.decision_currencies`` reads. Spelled in SQL because
    this path opens the store with stdlib sqlite3 and cannot load the ORM that
    function runs on; the marks come from the same ``MARK_ACTIONS``. Each
    column is probed for the reason :func:`_kind_column` gives; one an older
    store lacks reads NULL.
    """
    from repowise.core.analysis.decisions.lifecycle import MARK_ACTIONS

    stored = "NULL"
    if {"currency", "seq", "action"} <= _table_columns(conn, "decision_acceptances"):
        marks = ", ".join(f"'{m}'" for m in sorted(MARK_ACTIONS))
        stored = (
            "(SELECT a.currency FROM decision_acceptances a WHERE a.decision_id = d.id "
            f"AND a.action NOT IN ({marks}) ORDER BY a.seq DESC LIMIT 1)"
        )
    have = _table_columns(conn, "decision_records")
    # The last two say whether the row may be shown at all.
    columns = (*_CURRENCY_COLUMNS, "source", "evidence_file")
    return ", ".join([stored, *(f"d.{c}" if c in have else "NULL" for c in columns)])


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    """Column names of *table*, empty when it is absent or unreadable."""
    try:
        return {c[1] for c in conn.execute(f"PRAGMA table_info({table})")}
    except sqlite3.Error:
        return set()


#: Record columns :func:`_currency_inputs` reads, in the order :func:`_governing_row` takes them.
_CURRENCY_COLUMNS = ("staleness_score", "artifacts_gone", "rule_check")


def _governing_row(row: tuple) -> dict | None:
    """One ``_governing_decisions`` row, with whether it is at ``needs_review``.

    ``None`` when its currency no longer governs: a decision whose files are
    all gone at HEAD is history, as every other surface counts it. Scoped by a
    file link, so it has a scope and is not repo-wide.
    """
    from repowise.core.analysis.decisions.lifecycle import effective_currency, is_governing

    stored, staleness, gone, rule_check = row[4:8]
    currency = effective_currency(
        stored or "active",
        has_scope=True,
        staleness=staleness or 0.0,
        artifacts_gone=bool(gone),
        rule_check=rule_check,
    )
    if not is_governing(currency):
        return None
    return {
        "id": row[0],
        "title": row[1],
        "decision": row[2],
        "rationale": row[3],
        "needs_review": currency == "needs_review",
    }


def _session_evidence_count(conn: sqlite3.Connection, decision_id: str) -> int:
    """Distinct sessions that attested to this decision (evidence rows)."""
    try:
        row = conn.execute(
            "SELECT COUNT(DISTINCT evidence_commit) FROM decision_evidence "
            "WHERE decision_id = ? AND source = 'session' AND evidence_commit IS NOT NULL",
            (decision_id,),
        ).fetchone()
    except sqlite3.Error:
        return 0
    return row[0] if row and isinstance(row[0], int) else 0


def _governing_reason(decision: dict, sessions_n: int) -> str:
    """``<title> because <why>.`` for one governing decision, then its id tag.

    The tag carries the first eight characters of the id, which ``get_why(id=)``
    and ``decision show`` resolve as a prefix, and ``needs review`` when the
    code the decision names has moved since it was accepted: it is still
    delivered, but the agent must be able to tell it from one that holds.
    """
    why = _clip(decision["rationale"] or decision["decision"], _CLIP_RATIONALE)
    if _echoes_title(decision["title"], why):
        why = ""  # legacy rows echo the title into decision/rationale
    text = _clip(decision["title"], 100)
    # The line supplies its own closing marks, so neither a title nor a
    # rationale that already ends a sentence may add a second one.
    if not text.endswith("…"):
        text = text.rstrip(".!? ")
    why = why.rstrip(".!? ")
    if why:
        # A rationale written as its own sentence reads as one, not as
        # "because The ...".
        if why[:1].isupper():
            text += f"{'' if text.endswith('…') else '.'} {why}"
        else:
            text += f" because {why}"
    if sessions_n >= 2:
        text += f" (seen in {sessions_n} sessions)"
    # A clipped rationale already ends in an ellipsis; do not follow it with ".".
    text = text if text.endswith("…") else text + "."
    review = ", needs review" if decision.get("needs_review") else ""
    return f"{text} (id {decision['id'][:8]}{review})"


def _edit_decision_notice(repo_path: Path, rel: str, session_id: str, state: dict) -> str | None:
    """The decisions governing an edited file, one line each, deduplicated.

    At most :data:`_MAX_EDIT_DECISIONS_PER_FILE` per file, each once per
    session, and at most :data:`_MAX_EDIT_NOTICES` per session in all: an
    agent editing many governed files gets the first few, not a drumbeat. One
    governing decision is one line; several are a header and a line each. The
    authoritative dedup is the atomic ``INSERT OR IGNORE`` into the injections
    sidecar: the JSON session state is written read-modify-write by
    concurrently racing hook processes and loses updates (dogfood: the same
    decision re-fired minutes apart), so it is kept only as a cheap fast-path.
    The caller owns loading/saving *state*.
    """
    shown: list = state.setdefault("decisions_shown", [])
    if len(shown) >= _MAX_EDIT_NOTICES or not _delivers(repo_path):
        return None
    conn = _open_wiki_ro(repo_path)
    if conn is None:
        return None
    try:
        governing = [d for d in _governing_decisions(conn, rel) if d["id"] not in shown]
        picked = _claim_lines(conn, repo_path, rel, session_id, governing, shown)
    finally:
        conn.close()
    if not picked:
        return None
    if len(picked) == 1:
        return f"[repowise] {rel} is governed by a standing decision: {picked[0]}"
    header = f"[repowise] {rel} is governed by standing decisions:"
    return "\n".join([header, *(f"- {r}" for r in picked)])


def _claim_lines(
    conn: sqlite3.Connection,
    repo_path: Path,
    rel: str,
    session_id: str,
    governing: list[dict],
    shown: list,
) -> list[str]:
    """Render and claim up to :data:`_MAX_EDIT_DECISIONS_PER_FILE` of *governing*.

    A decision another hook process already showed this session is skipped,
    so the next one in rank takes its slot; the per-session cap stops it all.
    """
    picked: list[str] = []
    for decision in governing:
        if len(picked) >= _MAX_EDIT_DECISIONS_PER_FILE:
            break
        reason = _governing_reason(decision, _session_evidence_count(conn, decision["id"]))
        shown.append(decision["id"])
        if session_id:
            from repowise.cli.hook_ledger import _claim_injection

            # Claimed with what this line costs: the cost model sums that
            # column, and a row claimed at zero chars reads as free.
            claimed, session_total = _claim_injection(
                repo_path, session_id, decision["id"], rel, chars=len(reason)
            )
            if session_total > _MAX_EDIT_NOTICES:
                break
            if not claimed:
                continue
        picked.append(reason)
    return picked


# ---------------------------------------------------------------------------
# Edit-time bug-history notice
# ---------------------------------------------------------------------------

#: Silence past this age, no matter how large the historical count. A file fixed
#: four times two years ago is history; the notice exists to interrupt an edit,
#: and only a recent run of fixes earns that. Mirrors the ``prior_defect``
#: window the count itself is drawn from.
_FIX_NOTICE_MAX_AGE_DAYS = 180
#: Below this many counted fixes the notice is not worth an agent's attention.
_FIX_NOTICE_MIN_COUNT = 3


def _humanize_age(days: int) -> str:
    """Render an age as "2 weeks ago" / "3 months ago", never as a bare count."""
    if days <= 1:
        return "today" if days <= 0 else "yesterday"
    if days < 14:
        return f"{days} days ago"
    if days < 60:
        weeks = round(days / 7)
        return f"{weeks} week{'' if weeks == 1 else 's'} ago"
    months = round(days / 30)
    return f"{months} month{'' if months == 1 else 's'} ago"


def _edit_fix_history_notice(repo_path: Path, rel: str, session_id: str) -> str | None:
    """One-line bug-history heads-up for an edited file, or ``None`` for silence.

    Fires on files with a real recent run of fixes and nothing else. Three gates,
    all of which have to hold: at least :data:`_FIX_NOTICE_MIN_COUNT` counted
    fixes, a last fix inside :data:`_FIX_NOTICE_MAX_AGE_DAYS`, and one claim per
    file per session (the same atomic ``INSERT OR IGNORE`` ledger the decision
    notice uses, so two racing hook processes cannot double-fire).

    The age is mandatory in the copy. A two-week-old fix and a two-year-old fix
    must never read the same, which is also why the age gate exists rather than
    a count gate alone.
    """
    conn = _open_wiki_ro(repo_path)
    if conn is None:
        return None
    try:
        row = conn.execute(
            "SELECT prior_defect_count, bug_magnet, last_fix_at, fix_symbol_counts_json "
            "FROM git_metadata WHERE file_path = ? LIMIT 1",
            (rel,),
        ).fetchone()
    except sqlite3.Error:
        # A pre-fix-events index has no such columns: silence, not an error.
        return None
    finally:
        conn.close()
    if row is None:
        return None

    count = row[0] or 0
    if count < _FIX_NOTICE_MIN_COUNT:
        return None
    days = _days_since(row[2])
    if days is None or days > _FIX_NOTICE_MAX_AGE_DAYS:
        return None

    line = (
        f"[repowise] {rel} has been bug-fixed {count}x in the last 6 months, "
        f"last {_humanize_age(days)}"
    )
    if row[1]:
        line += " (bug magnet)"
    symbol = _top_fix_symbol(row[3])
    if symbol:
        # Hedged on purpose: symbol spans are current-tree and the fix ranges
        # are from each fix's own parent, so this is "mostly", not "exactly".
        line += f"; mostly in {symbol}"
    line += "."

    if session_id:
        from repowise.cli.hook_ledger import _claim_ledger

        from ._shared import _ledger_key

        claimed, shown = _claim_ledger(
            repo_path,
            session_id,
            _ledger_key("fix_history", "edit_notice", line),
            node_id=rel,
            surface="fix_history",
            category="edit_notice",
            chars=len(line),
        )
        if not claimed or shown > _MAX_FIX_NOTICES:
            return None
    return line


def _days_since(raw: object) -> int | None:
    """Whole days between a stored ``last_fix_at`` and now, or ``None``.

    The column round-trips through sqlite as a naive-UTC string (the ORM writes
    naive UTC), so it is read here without a timezone and compared to a naive
    UTC now. Anything unparseable is no signal.
    """
    from datetime import UTC, datetime

    if isinstance(raw, str):
        try:
            moment = datetime.fromisoformat(raw)
        except ValueError:
            return None
    elif isinstance(raw, datetime):
        moment = raw
    else:
        return None
    if moment.tzinfo is not None:
        moment = moment.astimezone(UTC).replace(tzinfo=None)
    return max(0, (datetime.now(UTC).replace(tzinfo=None) - moment).days)


def _top_fix_symbol(raw: object) -> str | None:
    """The most-fixed symbol's bare name, or ``None``.

    The stored map is already in descending-count order, so the first key wins.
    Keys are ``path/to/file.py::Name`` and the line already names the path.
    """
    if not isinstance(raw, str) or not raw:
        return None
    try:
        counts = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(counts, dict) or not counts:
        return None
    return str(next(iter(counts))).rsplit("::", 1)[-1] or None
