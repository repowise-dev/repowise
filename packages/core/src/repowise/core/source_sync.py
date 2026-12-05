"""Run the sources plugins register against this repository's index.

A fetching seam is one whose implementations read from a service with
settings and credentials the host holds (``evidence-source``). Each source
declares what it reads as ``settings``, a tuple of
:class:`~repowise.core.settings.Setting` built with
:func:`~repowise.core.settings.plugins.plugin_setting` (an empty tuple for
one that needs none). A source is *configured* once each of those with no
default resolves. A source with no ``settings`` attribute is run only by a host
that calls ``run_fetch`` with credentials of its own, never by repowise. ``repowise sources sync`` and ``repowise update``
run each configured source through its seam's ``run_fetch``, storing with the
seam's own store, and keep where each one stopped in ``state.json``.

The host builds :class:`~repowise.core.evidence.sources.SourceRequest` from the
registry: plain values in ``settings`` and secrets in ``credentials``, both
keyed by setting key (``credentials`` is ``None`` for a source with no secret).
Credentials are read from the environment when the source runs and are never
written to ``state.json``, a log or a result.

A sync of one source holds that source's lock (:func:`source_lock`) from
reading its cursor to writing the new one, so two syncs at once (a cron job
and ``repowise update``) never fetch from the same cursor and store one window
twice.

A new fetching seam is one more entry in :func:`fetching_seams`.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
import time
from collections.abc import Awaitable, Callable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

__all__ = [
    "LEDGER_KEY",
    "FetchingSeam",
    "PlannedSource",
    "busy",
    "fetching_seams",
    "ledger_cursor",
    "not_configured",
    "plan_sources",
    "record_result",
    "source_lock",
    "sync_command",
    "sync_source",
    "unsynced_sources",
]

#: ``state.json`` key holding ``{"<seam>:<name>": {cursor, settings_fp, last_state,
#: last_run_at, last_stored_at, last_batches, last_message}}``. ``last_message`` is
#: the result's message, which has every secret masked.
LEDGER_KEY = "source_sync"


def sync_command(name: str | None = None) -> str:
    """``repowise sources sync``, for one source when *name* is given."""
    return f"repowise sources sync --source {name}" if name else "repowise sources sync"


@dataclass(frozen=True)
class FetchingSeam:
    """One seam whose sources ``sources sync`` runs."""

    name: str
    #: The seam's ``SeamRegistry``.
    registry: Any
    #: ``run_fetch(source, request, store) -> FetchOutcome`` for this seam.
    run: Callable[..., Awaitable[Any]]
    #: ``store_for(session, repo, repo_path)`` -> the ``store`` ``run`` hands each batch to.
    store_for: Callable[[Any, Any, Path], Callable[[Any], Awaitable[dict[str, Any]]]]
    #: The command that shows what a sync stored.
    review: str
    #: What the stores of one fetch hold, for the line a sync prints:
    #: ``{"runs": n}`` for evidence, ``{"links": n, "bug_links": m}`` for issues.
    tally: Callable[[list[dict[str, Any]]], dict[str, int]] = lambda stored: {}
    #: Sync at the start of ``repowise update`` instead of its end, for a seam
    #: whose facts the update itself reads (``issue-source``).
    before_update: bool = False


def _evidence_store(
    session: Any, repo: Any, repo_path: Path
) -> Callable[[Any], Awaitable[dict[str, Any]]]:
    async def store(batch: Any) -> dict[str, Any]:
        from repowise.core.evidence.add import ingest_batch

        return await ingest_batch(session, repo, batch, repo_path=repo_path)

    return store


@dataclass(frozen=True)
class _IssueTarget:
    """What an ``issue-source`` sync writes to: it builds its own request from the checkout."""

    session: Any
    repo_path: Path


def _issue_target(session: Any, repo: Any, repo_path: Path) -> Any:
    return _IssueTarget(session, repo_path)


async def _run_issue_sync(source: Any, request: Any, target: _IssueTarget) -> Any:
    """Ask *source* about the defect window's commits and store its links."""
    from repowise.core.issues.sync import sync_issues

    return await sync_issues(
        target.session,
        request.repository_id,
        target.repo_path,
        source,
        repository_name=request.repository_name,
        settings=request.settings,
        credentials=request.credentials,
    )


def _evidence_tally(stored: list[dict[str, Any]]) -> dict[str, int]:
    return {"runs": len(stored)}  # each batch is one run


def _issue_tally(stored: list[dict[str, Any]]) -> dict[str, int]:
    return {
        "links": sum(s.get("stored", 0) for s in stored),
        "bug_links": sum(s.get("defect_links", 0) for s in stored),
    }


def fetching_seams() -> tuple[FetchingSeam, ...]:
    """Every seam ``sources sync`` runs, in the order it runs them."""
    from repowise.core.evidence.sources import evidence_sources, run_fetch
    from repowise.core.issues import issue_sources

    return (
        FetchingSeam(
            "evidence-source",
            evidence_sources,
            run_fetch,
            _evidence_store,
            "repowise evidence status",
            tally=_evidence_tally,
        ),
        # Before the update, so a commit it indexes is counted with its linked issues.
        FetchingSeam(
            "issue-source",
            issue_sources,
            _run_issue_sync,
            _issue_target,
            "repowise update",
            tally=_issue_tally,
            before_update=True,
        ),
    )


@dataclass(frozen=True)
class PlannedSource:
    """One registered source, with what the registry resolved for it."""

    seam: FetchingSeam
    name: str
    source: Any
    settings: dict[str, Any]
    #: Secret values by key, ``None`` when the source declares no secret. Never printed.
    credentials: dict[str, Any] | None = field(repr=False)
    #: Required settings with no value, in declaration order.
    missing: tuple[Any, ...] = ()
    #: The source declares ``settings``, so repowise may run it; else only its host does.
    declared: bool = True
    #: ``(why, next command)`` when the source has nothing to read in this
    #: repository (the forge source with no GitHub or GitLab remote).
    inapplicable: tuple[str, str] | None = None

    @property
    def ledger_id(self) -> str:
        return f"{self.seam.name}:{self.name}"

    @property
    def settings_fp(self) -> str:
        """A short hash of the plain settings, so a changed one starts from no cursor.

        Secrets are left out: they are never written down, even hashed, and a
        rotated token still reads the same data.
        """
        text = json.dumps(self.settings, sort_keys=True, default=str)
        return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]

    @property
    def settings_ready(self) -> bool:
        """Every setting it needs has a value, whether or not it applies here."""
        return self.declared and not self.missing

    @property
    def configured(self) -> bool:
        return self.settings_ready and self.inapplicable is None


def plan_sources(
    config: Mapping[str, Any] | None,
    environ: Mapping[str, str] | None = None,
    *,
    root: Path | None = None,
) -> list[PlannedSource]:
    """Every source on every fetching seam, loading plugins first, configured or not.

    With *root*, a source that has a ``not_applicable(root)`` method is asked
    whether it has anything to read in that repository.
    """
    from repowise.core.settings.plugins import source_values

    planned = []
    for seam in fetching_seams():
        for name, source in seam.registry.all():
            declared = tuple(getattr(source, "settings", None) or ())
            plain, secrets, missing = source_values(declared, config, environ)
            has_secret = any(s.secret for s in declared)
            planned.append(
                PlannedSource(
                    seam,
                    name,
                    source,
                    plain,
                    secrets if has_secret else None,
                    tuple(missing),
                    declared=hasattr(source, "settings"),
                    inapplicable=_inapplicable(source, root),
                )
            )
    return planned


def _inapplicable(source: Any, root: Path | None) -> tuple[str, str] | None:
    check = getattr(source, "not_applicable", None)
    if root is None or check is None:
        return None
    try:
        found = check(root)
    except Exception:  # a broken check must not hide the source; its fetch reports
        return None
    if isinstance(found, tuple) and len(found) == 2 and all(isinstance(x, str) for x in found):
        return found
    return None


def not_configured(planned: PlannedSource) -> dict[str, Any]:
    """The result for a source whose required settings are not all set, or that does not apply."""
    from repowise.core.settings.plugins import fix_command

    if planned.declared and planned.inapplicable is not None:
        why, fix = planned.inapplicable
        return _result(planned, "not_configured", message=why, next_command=fix)
    if not planned.declared:
        return _result(
            planned,
            "not_configured",
            message="it declares no settings, so only a host that holds its credentials runs it",
            next_command="repowise plugins",
        )
    fixes = [
        {"key": s.key, "env": s.env.name if s.env else None, "fix": fix_command(s)}
        for s in planned.missing
    ]
    names = ", ".join(s.env.name if s.secret and s.env else s.key for s in planned.missing)
    return _result(
        planned,
        "not_configured",
        message=f"needs {names}",
        next_command=fixes[0]["fix"],
        missing=fixes,
    )


def _result(
    planned: PlannedSource,
    state: str,
    *,
    message: str | None = None,
    next_command: str | None = None,
    batches: int = 0,
    counts: dict[str, int] | None = None,
    missing: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "source": planned.name,
        "seam": planned.seam.name,
        "state": state,
        "batches": batches,
        "counts": counts or {},
        "message": message,
        "next_command": next_command,
        "missing": missing or [],
    }


def _next_command(planned: PlannedSource, status: str) -> str | None:
    """The one command that follows a fetch that ended in *status*; none when not due."""
    if status == "ok":
        return planned.seam.review
    if status == "not_due":
        return None
    if status == "unavailable":
        return sync_command(planned.name)
    if status == "refused":
        if planned.inapplicable is not None:  # run by name where it does not apply
            return planned.inapplicable[1]
        # The far side refused a value the settings hold: list them to fix one.
        return "repowise config list --area plugins"
    return "repowise plugins"


async def sync_source(
    planned: PlannedSource,
    *,
    session: Any,
    repo: Any,
    repo_path: Path,
    cursor: str | None,
) -> tuple[dict[str, Any], str | None]:
    """Fetch *planned* from *cursor* into the index; ``(result, cursor to keep)``.

    The caller commits *session* and then records the cursor, so a crash in
    between fetches again from the old cursor, which stores nothing twice.
    """
    from repowise.core.evidence.sources import SourceRequest

    request = SourceRequest(
        repository_id=repo.id,
        repository_name=repo.name or "",
        cursor=cursor,
        settings=planned.settings,
        credentials=planned.credentials,
    )
    store = planned.seam.store_for(session, repo, repo_path)
    outcome = await planned.seam.run(planned.source, request, store)
    state = "stored" if outcome.status == "ok" else outcome.status
    # A fetch that stored everything may still say something about its runs.
    notes = " ".join(getattr(outcome, "notes", None) or ()) or None
    message = _not_due_text(outcome) if state == "not_due" else outcome.error or notes
    result = _result(
        planned,
        state,
        message=_masked(message, planned.credentials),
        next_command=_next_command(planned, outcome.status),
        batches=len(outcome.stored),
        counts=planned.seam.tally(outcome.stored),
    )
    return result, outcome.cursor


def _not_due_text(outcome: Any, now: datetime | None = None) -> str:
    """When the next window is due: ``next window due in 7 h, after 2026-12-05 18:00 UTC``.

    Both, since the line is printed now and the panel shows it hours later.
    Without a time, the source's own message.
    """
    due = getattr(outcome, "due_at", None)
    if not isinstance(due, datetime) or due.tzinfo is None:
        return outcome.error or "nothing is due yet"
    seconds = (due - (now or datetime.now(UTC))).total_seconds()
    if seconds >= 3600:
        wait = f"in {round(seconds / 3600)} h"
    elif seconds >= 60:
        wait = f"in {round(seconds / 60)} min"
    else:
        wait = "in under a minute"
    at = due.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")
    return f"next window due {wait}, after {at}"


#: How long a sync waits for another sync of the same source before skipping it.
LOCK_WAIT_SECONDS = 15.0
_LOCK_POLL_SECONDS = 0.1


def _lock_path(repo_path: Path, planned: PlannedSource) -> Path:
    name = re.sub(r"[^A-Za-z0-9_.-]", "_", planned.ledger_id)
    return repo_path / ".repowise" / "locks" / f"source-{name}.lock"


@contextlib.contextmanager
def source_lock(
    repo_path: Path, planned: PlannedSource, *, wait: float | None = None
) -> Iterator[bool]:
    """Hold *planned*'s sync lock; yields False when another sync kept it past *wait* seconds.

    Held from reading the cursor to writing the new one, so a second sync of
    the same source waits and then reads the cursor the first one kept. The
    operating system's file lock, so a crashed sync never leaves it held.

    Ceiling: a crash after the commit and before ``state.json`` is written
    still fetches again from the old cursor; the cursor kept in the index,
    committed with the batch, would close that too.
    """
    from repowise.core.procutils import try_lock_file, unlock_file

    path = _lock_path(repo_path, planned)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+b") as fh:
        deadline = time.monotonic() + (LOCK_WAIT_SECONDS if wait is None else wait)
        while not try_lock_file(fh):
            if time.monotonic() >= deadline:
                yield False
                return
            time.sleep(_LOCK_POLL_SECONDS)
        try:
            yield True
        finally:
            unlock_file(fh)


def busy(planned: PlannedSource) -> dict[str, Any]:
    """The result for a sync skipped because another sync of the same source held its lock."""
    return _result(
        planned,
        "busy",
        message="another sync of this source is running, so this one stored nothing",
    )


def _masked(message: str | None, credentials: Mapping[str, Any] | None) -> str | None:
    """*message* with each secret value replaced by ``***``.

    A driver's error can quote the connection string it was given, and this
    message is printed and returned as JSON.
    """
    if not message:
        return message
    for value in (credentials or {}).values():
        text = str(value)
        if text:
            message = message.replace(text, "***")
    return message


def _ledger(state: Mapping[str, Any] | None) -> dict[str, Any]:
    raw = (state or {}).get(LEDGER_KEY)
    return raw if isinstance(raw, dict) else {}


def ledger_cursor(state: Mapping[str, Any] | None, planned: PlannedSource) -> str | None:
    """The cursor *planned*'s last sync kept, ``None`` before its first.

    Also ``None`` once its plain settings changed (another database, another
    team): the cursor is the source's own position, which means nothing there.
    """
    entry = _ledger(state).get(planned.ledger_id)
    if not isinstance(entry, dict) or entry.get("settings_fp") != planned.settings_fp:
        return None
    cursor = entry.get("cursor")
    return cursor if isinstance(cursor, str) else None


def record_result(
    state: dict[str, Any], planned: PlannedSource, result: Mapping[str, Any], cursor: str | None
) -> None:
    """Keep *cursor* and how the sync ended for *planned* in *state* (``state.json``)."""
    ledger = state.get(LEDGER_KEY)
    if not isinstance(ledger, dict):
        ledger = state[LEDGER_KEY] = {}
    entry = ledger.get(planned.ledger_id)
    entry = entry if isinstance(entry, dict) else {}
    at = datetime.now(UTC).isoformat(timespec="seconds")
    entry.update(
        cursor=cursor,
        settings_fp=planned.settings_fp,
        last_state=result["state"],
        last_run_at=at,
        last_batches=result["batches"],
        last_message=result["message"],
    )
    if result["state"] == "stored":
        entry["last_stored_at"] = at
    ledger[planned.ledger_id] = entry


def unsynced_sources(root: Path) -> tuple[str, ...]:
    """Configured sources that have never stored a sync into the index at *root*, by name."""
    from repowise.core.repo_config import load_repo_config
    from repowise.core.workspace.state import read_repo_state

    planned = [p for p in plan_sources(load_repo_config(root), root=root) if p.configured]
    if not planned:
        return ()
    ledger = _ledger(read_repo_state(root))

    def stored_once(p: PlannedSource) -> bool:
        entry = ledger.get(p.ledger_id)
        return isinstance(entry, dict) and bool(entry.get("last_stored_at"))

    return tuple(p.name for p in planned if not stored_once(p))
