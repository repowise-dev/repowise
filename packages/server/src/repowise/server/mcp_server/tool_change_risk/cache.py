"""The committed-range change-risk cache: one scoring per range and index state.

A revspec names commits, so the score, the delta and every block are fixed
once the revisions, the request's filters, the index and the few live inputs
the blocks read (riskignore, repo config, coverage ingests, the checkout's
dirty state) are. A repeat call or a ``finding_id`` drill-down is then served
from here instead of rerunning the comparison. Uncommitted work is never
cached: its revspec is ``None`` and its content moves without any of those
changing.

Branch tips are kept out of the key: only the branch-overlap block reads them,
so a stored payload carries the tips it saw and the scan's answer. When the
tips move the scan runs again, and the payload is served only when the answer
is unchanged.

The scans themselves are kept too, keyed on the tips and the reviewed commit,
so uncommitted work, which is never cached here, does not rescan every ref on
each review either.
"""

from __future__ import annotations

import asyncio
import hashlib
import subprocess
import threading
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

#: Scored ranges kept per process; each holds its delta and served payloads.
_CAPACITY = 16

_TRANSIENT = frozenset({"unavailable", "timeout"})


@dataclass
class Stored:
    """One served payload, its changed files, and the branch inputs it was built on.

    ``overlap`` is the branch scan's whole answer before capping, ``None`` when
    there was no scan or it failed.
    """

    payload: dict
    targets: list[str] | None
    branches: str | None
    overlap: dict | None


@dataclass
class Scored:
    """One scored range: its ref and delta, and each payload served for it.

    Callers only read ``delta``; it is shared, not copied.
    """

    ref: str
    delta: Any
    payloads: dict[str, Stored] = field(default_factory=dict)


_SCORED: OrderedDict[str, Scored] = OrderedDict()


def lookup(key: str | None) -> Scored | None:
    if key is None:
        return None
    hit = _SCORED.get(key)
    if hit is not None:
        _SCORED.move_to_end(key)
    return hit


def remember(key: str | None, ref: str, delta: Any) -> Scored | None:
    """Keep *delta* for *key*, or ``None`` when the call is not cacheable."""
    # A failed or timed-out comparison may succeed next time, so it is not kept.
    if key is None or getattr(delta, "status", None) in _TRANSIENT:
        return None
    entry = _SCORED.get(key)
    if entry is None:
        entry = _SCORED[key] = Scored(ref, delta)
    _SCORED.move_to_end(key)
    while len(_SCORED) > _CAPACITY:
        _SCORED.popitem(last=False)
    return entry


def payload_key(include: list[str] | None) -> str:
    return repr(sorted(include or ()))


async def cache_key(
    ctx: Any,
    revspec: str | None,
    extensions: list[str] | None,
    exclude_patterns: list[str] | None,
    include_paths: tuple[str, ...],
    baseline: int,
) -> str | None:
    """The range's cache identity, or ``None`` when this call must not be cached."""
    from repowise.server.mcp_server import _state

    # Workspace mode joins other repositories' indexes into the tests block.
    # Ceiling: those members' index states are not in the key, so the cache
    # stays off there; adding each member's state key is the upgrade.
    if not revspec or _state._registry is not None:
        return None
    # A host's decision log or finding triage is not in the key either; the
    # answer it shapes is not cached, and nothing it shapes is read back.
    from repowise.core.persistence.crud.host_authority import current_authority
    from repowise.core.persistence.finding_status import current_overlay

    if current_authority() is not None or current_overlay() is not None:
        return None
    root = str(Path(ctx.path).resolve())
    live = await asyncio.to_thread(_live_inputs, root, revspec)
    if live is None:
        return None
    parts = (
        root,
        revspec,
        *live,
        repr(tuple(extensions or ())),
        repr(tuple(exclude_patterns or ())),
        repr(include_paths),
        str(baseline),
        await _index_inputs(ctx),
        # The in-repo contract block reads this store; a rewrite is a new answer.
        await asyncio.to_thread(_contracts_stamp, root),
    )
    return hashlib.sha256("\x00".join(parts).encode("utf-8")).hexdigest()


def _contracts_stamp(root: str) -> str:
    """``.repowise/contracts.json``'s mtime and size, or ``-`` when none is read."""
    from repowise.core.workspace.config import in_repo_contracts_on
    from repowise.core.workspace.repo_contracts import repo_contracts_path

    try:
        stat = repo_contracts_path(Path(root)).stat()
    except OSError:
        return "-"
    if not in_repo_contracts_on(root):
        return "-"
    return f"{stat.st_mtime_ns}:{stat.st_size}"


def _live_inputs(root: str, revspec: str) -> tuple[str, ...] | None:
    """The resolved revisions and the checkout inputs the blocks read, or ``None``."""
    from repowise.core import git_refs
    from repowise.core.analysis.change_risk.service import riskignore_patterns
    from repowise.core.analysis.git_cli import split_revspec
    from repowise.core.repo_config import health_rules_fingerprint
    from repowise.server.mcp_server._test_selection import _tree_stamp

    parts = split_revspec(revspec)
    sides = (parts[0], parts[2]) if parts else (revspec, f"{revspec}^1")
    shas = [git_refs.resolve(root, side) for side in sides]
    head = git_refs.resolve(root, "HEAD") or ""
    # A root commit has no parent; any other unresolvable side is git's error to report.
    if not shas[0] or (parts and not shas[1]):
        return None
    # The tests and fix blocks read tracked paths and conftests from the checkout.
    tree = _tree_stamp(root)
    if tree is None:
        return None
    return (
        *shas,
        head,
        tree,
        repr(riskignore_patterns(root)),
        health_rules_fingerprint(root),
    )


def branch_inputs(root: str) -> str | None:
    """A digest of what the branch-overlap scan reads, or ``None`` when git fails.

    The scan lists local and remote branches, picks its base from
    ``origin/HEAD`` or a trunk among them, and names the checked-out branch.
    """
    tips = _git_out(
        root,
        [
            "for-each-ref",
            "--format=%(objectname) %(refname) %(symref)",
            "refs/heads",
            "refs/remotes",
        ],
    )
    # Exit 1 is a detached HEAD, which is an answer, not a failure.
    branch = _git_out(root, ["symbolic-ref", "-q", "HEAD"], ok=(0, 1))
    if tips is None or branch is None:
        return None
    return hashlib.sha256(tips + b"\n" + branch).hexdigest()


#: Branch scans kept per process. Uncommitted work is never in the range cache,
#: so without these every review of it walks every ref again.
_SCANS: OrderedDict[tuple, Any] = OrderedDict()
_SCAN_CAPACITY = 16
_SCANS_LOCK = threading.Lock()


def scan_key(
    root: str, files: list[str], current: str, branches: str | None = None
) -> tuple | None:
    """What a branch scan's answer depends on, or ``None`` when git cannot say.

    The scan reads the branch tips, the remotes' default branches and the
    checked-out branch (all in :func:`branch_inputs`), and *current*'s commit.
    Everything else it reads is fixed by those commits. *branches* is that
    digest when the caller already read it, before the scan.
    """
    from repowise.core import git_refs

    branches = branches or branch_inputs(root)
    head = git_refs.resolve(root, current)
    if branches is None or not head:
        return None
    return (str(Path(root).resolve()), branches, current, head, tuple(sorted(files)))


def remembered_scan(key: tuple | None) -> Any:
    """The scan kept for *key*, or ``None``."""
    if key is None:
        return None
    with _SCANS_LOCK:
        hit = _SCANS.get(key)
        if hit is not None:
            _SCANS.move_to_end(key)
        return hit


def remember_scan(key: tuple | None, scan: Any) -> None:
    if key is None:
        return
    with _SCANS_LOCK:
        _SCANS[key] = scan
        _SCANS.move_to_end(key)
        while len(_SCANS) > _SCAN_CAPACITY:
            _SCANS.popitem(last=False)


def _git_out(root: str, args: list[str], ok: tuple[int, ...] = (0,)) -> bytes | None:
    try:
        done = subprocess.run(
            ["git", *args], cwd=root, capture_output=True, stdin=subprocess.DEVNULL, timeout=10
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode in ok else None


async def _index_inputs(ctx: Any) -> str:
    """The index state and the newest coverage and evidence ingests; ``""`` without an index."""
    from sqlalchemy import func, select
    from sqlalchemy.exc import SQLAlchemyError

    from repowise.core.persistence.database import get_session
    from repowise.core.persistence.models import CoverageIngest
    from repowise.server.mcp_server import tool_change_risk as _pkg
    from repowise.server.mcp_server._index_state import index_state_key

    session_factory = getattr(ctx, "session_factory", None)
    if session_factory is None:
        return ""
    try:
        async with get_session(session_factory) as session:
            repository = await _pkg._get_repo(session)
            # An ingest writes no index stamp, so its own row is the signal.
            newest, count = (
                await session.execute(
                    select(func.max(CoverageIngest.ingested_at), func.count()).where(
                        CoverageIngest.repository_id == repository.id
                    )
                )
            ).one()
    except (LookupError, SQLAlchemyError):
        return ""
    return f"{index_state_key(repository)}|{newest or ''}|{count}|{await _evidence_inputs(ctx)}"


async def _evidence_inputs(ctx: Any) -> str:
    """The newest evidence ingest and the run count, which the measured block
    reads and an ingest writes without an index stamp; ``""`` when unreadable
    (an index older than the evidence tables), which keeps the rest of the key."""
    from sqlalchemy import func, select
    from sqlalchemy.exc import SQLAlchemyError

    from repowise.core.persistence.database import get_session
    from repowise.core.persistence.models import EvidenceRun
    from repowise.server.mcp_server import tool_change_risk as _pkg

    try:
        async with get_session(ctx.session_factory) as session:
            repository = await _pkg._get_repo(session)
            newest, count = (
                await session.execute(
                    select(func.max(EvidenceRun.ingested_at), func.count()).where(
                        EvidenceRun.repository_id == repository.id
                    )
                )
            ).one()
    except (LookupError, SQLAlchemyError):
        return ""
    return f"{newest or ''}|{count}"
