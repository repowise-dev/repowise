"""Component facts for one index run, read from the stores that run left behind.

The figures reuse the component rollups (:func:`component_rollups`) and add
what a diff needs on top: the full hotspot set, observed ownership as opaque
digests, governing decisions with their staleness, and the provided contract
set. Nothing here names a
person: owners are counted, and the main-owner set is kept only as HMAC digests
under a per-repository random key (``.repowise/events.key``), which is all a
set comparison between two runs needs. A digest cannot be checked against a
guessed email without the key. A declared owner is named only when it is a
group ref. One more row, :data:`~.model.REPO_ROW`, holds the repository-wide
facts the file-level kinds diff (:func:`repo_facts`).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import secrets
from collections import Counter
from collections.abc import Callable, Iterable
from datetime import timedelta
from functools import cache
from pathlib import Path
from typing import Any

from sqlalchemy import func, select

from .model import REPO_ROW

logger = logging.getLogger(__name__)

#: Bumped when a fact's definition changes; part of the stamp.
SNAPSHOT_FACTS_VERSION = 1
#: Window for "recent" activity, back from the newest indexed commit.
RECENT_DAYS = 90
#: Ceiling on ``(file, commit)`` rows read for the recent window, newest first.
#: Past it the window is partial and says so (``recent_capped``); the rules
#: that read recent activity skip it. Upgrade path: aggregate per component in SQL.
MAX_RECENT_ROWS = 200_000
#: Per-repository key the owner digests are made with.
OWNER_KEY_FILE = "events.key"
#: Most findings of one kind a run keeps by key. Past it the run stores the
#: fact as capped, and the rules that read it skip the pair rather than read a
#: partial set as findings appearing. Upgrade path: a per-finding table.
MAX_TRACKED_FINDINGS = 5000
#: Rows fetched at a time while reading findings up to that cap.
FINDING_CHUNK = 1000
#: Severities a finding must reach to be tracked: the security gate's default
#: ``--fail-on``, and the top of the health ladder.
SECURITY_SEVERITIES = frozenset({"high", "critical"})
HEALTH_SEVERITIES = frozenset({"high", "critical"})


def read_facts(component: str, facts_json: str) -> dict[str, Any] | None:
    """The facts a snapshot row stored, or None for a row that is damaged.

    Every reader skips such a row: a run is kept for the whole retention, so one that
    raised would stop each later snapshot.
    """
    try:
        facts = json.loads(facts_json)
    except ValueError:
        facts = None
    if isinstance(facts, dict):
        return facts
    _warn_damaged(component)
    return None


@cache
def _warn_damaged(component: str) -> None:
    """Once per process: one update reads the same rows several times."""
    logger.warning("skipped a stored snapshot of %r that could not be read", component)


def current_stamp() -> str:
    """The analyzer and parser versions facts are computed under, as one string."""
    from repowise.core.analysis.health.version import HEALTH_ANALYZER_VERSION
    from repowise.core.ingestion.git_indexer._constants import GIT_HISTORY_VERSION
    from repowise.core.upgrade.version import PARSER_SCHEMA_VERSION
    from repowise.core.workspace.contracts import CONTRACTS_VERSION

    return (
        f"h{HEALTH_ANALYZER_VERSION}.p{PARSER_SCHEMA_VERSION}.g{GIT_HISTORY_VERSION}"
        f".c{CONTRACTS_VERSION}.s{SNAPSHOT_FACTS_VERSION}"
    )


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def owner_key(repo_root: Path) -> bytes | None:
    """The repository's digest key, made on first use; ``None`` when it cannot
    be read or written. A new key gets a new id, so the next diff of owner
    sets is skipped rather than reading every owner as replaced."""
    from repowise.core.repo_config import write_private_file

    path = Path(repo_root) / ".repowise" / OWNER_KEY_FILE
    try:
        if path.is_file():
            key = bytes.fromhex(path.read_text(encoding="ascii").strip())
            if len(key) >= 16:
                return key
        key = secrets.token_bytes(32)
        write_private_file(
            repo_root, OWNER_KEY_FILE, key.hex(), comment="repowise owner-digest key (local)"
        )
        return key
    except (OSError, ValueError) as exc:
        logger.warning("owner-digest key unavailable, owner sets not kept: %s", exc)
        return None


def _keyed(key: bytes, text: str) -> str:
    return hmac.new(key, text.encode("utf-8"), hashlib.sha256).hexdigest()[:16]


async def collect_facts(
    session: Any,
    repository_id: str,
    repo_root: Path,
    *,
    head_commit: str | None,
) -> dict[str, dict[str, Any]]:
    """Facts per component name for the repository's current index."""
    from repowise.core.components.store import component_rollups

    out: dict[str, dict[str, Any]] = {REPO_ROW: await repo_facts(session, repository_id)}
    found, files = await _components(session, repository_id, repo_root)
    if not files:
        return out
    rollups = await component_rollups(
        session, repository_id, files, found.test_files, every_stored=True
    )
    git_rows = await _git_rows(session, repository_id)
    recent = await _recent_commit_files(session, repository_id)
    capped = len(recent) >= MAX_RECENT_ROWS
    key = owner_key(repo_root)
    key_id = _digest(key.hex()) if key else None
    governing, stale = await governing_decisions(session, repository_id)
    contracts = provided_contracts(repo_root, head_commit)

    from repowise.core.analysis.owners import people_resolver
    from repowise.core.components.catalog import owner_group_name

    resolve = people_resolver(git_rows.values(), recent)
    recent_by_file: dict[str, list[dict[str, Any]]] = {}
    for row in recent:
        recent_by_file.setdefault(row["file_path"], []).append(row)

    for comp in found.resolved.components:
        paths = files.get(comp.name)
        if not paths:
            continue
        rolled = rollups.get(comp.name, {})
        commits = {r["sha"]: r for p in paths for r in recent_by_file.get(p, ())}
        facts: dict[str, Any] = {
            "definition": _definition(comp),
            "criticality": comp.criticality,
            "tags": sorted(comp.tags),
            # Named only as a group; any other owner ref is compared by digest.
            "declared_owner": owner_group_name(comp.owner),
            "declared_owner_key": _keyed(key, comp.owner) if key and comp.owner else None,
            "key_id": key_id,
            "file_count": len(paths),
            "health": rolled.get("health"),
            "bus_factor": rolled.get("bus_factor"),
            "test_reach": rolled.get("test_reach"),
            "dead_code": rolled.get("dead_code"),
            "hotspots": sorted(p for p in paths if _shown_hotspot(p, git_rows)),
            "ownership": _ownership(paths, git_rows, commits.values(), resolve, key, capped),
            "decisions": _component_decisions(paths, governing, stale),
            "contracts": _component_contracts(paths, contracts),
        }
        out[comp.name] = facts
    return out


async def contract_facts(
    session: Any, repository_id: str, repo_root: Path, *, head_commit: str | None
) -> dict[str, tuple[str, dict[str, Any]]] | None:
    """``{component: (definition, contracts fact)}`` measured now; ``None``
    while the contracts at *head_commit* are unavailable."""
    contracts = provided_contracts(repo_root, head_commit)
    if contracts is None:
        return None
    found, files = await _components(session, repository_id, repo_root)
    return {
        comp.name: (_definition(comp), _component_contracts(files[comp.name], contracts))
        for comp in found.resolved.components
        if files.get(comp.name)
    }


async def _components(session: Any, repository_id: str, repo_root: Path) -> tuple[Any, dict]:
    from repowise.core.components.store import load_repo_components

    found = await load_repo_components(session, repository_id, repo_root)
    return found, {name: paths for name, paths in found.resolved.files.items() if paths}


def component_definition(paths: Iterable[str], root: str | None, source: str) -> str:
    """What a component is, as every snapshot has stored it."""
    return _digest(json.dumps([sorted(paths), root, source]))


def _definition(comp: Any) -> str:
    return component_definition(comp.paths, comp.root, comp.source)


def _shown_hotspot(path: str, git_rows: dict[str, dict[str, Any]]) -> bool:
    """A hotspot the hotspot list shows: flagged, and its stored origin not held."""
    from repowise.core.analysis.held_origins import counts_as_hotspot

    row = git_rows.get(path, {})
    return counts_as_hotspot(
        row.get("is_hotspot"),
        row.get("code_origin"),
        row.get("is_test"),
        unscored_path=path if row.get("health_row_id") is None else None,
    )


async def _git_rows(session: Any, repository_id: str) -> dict[str, dict[str, Any]]:
    from repowise.core.persistence.crud import code_file_rows
    from repowise.core.persistence.models import GitMetadata, HealthFileMetric

    g, h = GitMetadata, HealthFileMetric
    rows = await session.execute(
        select(
            g.file_path,
            g.is_hotspot,
            g.primary_owner_name,
            g.primary_owner_email,
            g.top_authors_json,
            h.code_origin,
            h.is_test,
            h.id.label("health_row_id"),
        )
        .outerjoin(h, (h.repository_id == g.repository_id) & (h.file_path == g.file_path))
        .where(code_file_rows(repository_id))
    )
    return {r.file_path: dict(r._mapping) for r in rows}


async def _recent_commit_files(session: Any, repository_id: str) -> list[dict[str, Any]]:
    """``(file, commit)`` rows of the window before the newest indexed commit.

    Anchored on that commit, not the clock, so a snapshot of an old checkout
    reads the activity around it.
    """
    from repowise.core.persistence.models import GitCommit, GitCommitFile

    newest = await session.scalar(
        select(func.max(GitCommit.committed_at)).where(GitCommit.repository_id == repository_id)
    )
    if newest is None:
        return []
    rows = await session.execute(
        select(
            GitCommitFile.file_path,
            GitCommit.sha,
            GitCommit.author_name,
            GitCommit.author_email,
        )
        .join(
            GitCommit,
            (GitCommit.repository_id == GitCommitFile.repository_id)
            & (GitCommit.sha == GitCommitFile.sha),
        )
        .where(
            GitCommitFile.repository_id == repository_id,
            GitCommit.committed_at >= newest - timedelta(days=RECENT_DAYS),
        )
        .order_by(GitCommit.committed_at.desc())
        .limit(MAX_RECENT_ROWS)
    )
    return [dict(r._mapping) for r in rows]


async def governing_decisions(
    session: Any, repository_id: str
) -> tuple[dict[str, list[tuple[str, str]]], set[str]]:
    """Governing ``(id, title)`` pairs per file, and the ids of those that are stale.

    Stale is ``get_stale_decisions``' meaning, the one ``decision health`` counts.
    """
    from repowise.core.persistence.crud.authority import governing_decisions_by_file
    from repowise.core.persistence.crud.decision_staleness import get_stale_decisions
    from repowise.core.persistence.models import DecisionRecord

    governing = await governing_decisions_by_file(session, repository_id)
    ids = {d for pairs in governing.values() for d, _ in pairs}
    if not ids:
        return governing, set()
    records = await session.scalars(
        select(DecisionRecord).where(
            DecisionRecord.repository_id == repository_id,
            DecisionRecord.id.in_(sorted(ids)),
        )
    )
    return governing, {d.id for d in await get_stale_decisions(session, repository_id, records)}


def provided_contracts(repo_root: Path, head_commit: str | None) -> dict[str, dict[str, int]] | None:
    """``{file: {contract_id: consumer links}}`` for this repo's provided contracts.

    ``None`` outside a workspace, or when the workspace's contracts were not
    extracted at this repo's current commit: an older extraction would read as
    contracts appearing and disappearing.
    """
    from repowise.core.workspace.config import WorkspaceConfig, find_workspace_root
    from repowise.core.workspace.contracts import load_contract_store

    ws_root = find_workspace_root(repo_root)
    if ws_root is None or not head_commit:
        return None
    try:
        config = WorkspaceConfig.load(ws_root)
    except Exception:
        return None
    root = repo_root.resolve()
    alias = next((r.alias for r in config.repos if (ws_root / r.path).resolve() == root), None)
    store = load_contract_store(ws_root) if alias else None
    if store is None or store.repo_provenance.get(alias, {}).get("head") != head_commit:
        return None
    return contract_consumer_counts(store).get(alias, {})


def contract_consumer_counts(store: Any) -> dict[str, dict[str, dict[str, int]]]:
    """``{repo: {file: {contract_id: consumer links}}}`` for every provided contract in *store*.

    Links from other repos only: what another member changes can move them.
    """
    consumers = Counter(
        (lk.provider_repo, lk.provider_file, lk.contract_id)
        for lk in store.contract_links
        if lk.consumer_repo != lk.provider_repo
    )
    out: dict[str, dict[str, dict[str, int]]] = {}
    for c in store.contracts:
        if c.role == "provider":
            out.setdefault(c.repo, {}).setdefault(c.file_path, {})[c.contract_id] = consumers[
                (c.repo, c.file_path, c.contract_id)
            ]
    return out


def _ownership(
    paths: list[str],
    git_rows: dict[str, dict[str, Any]],
    commits: Any,
    resolve: Any,
    key: bytes | None,
    capped: bool,
) -> dict[str, Any]:
    """Observed ownership as counts and opaque digests of the main owners.

    Main owners are the fewest primary owners who together own over half the
    owned files (the bus-factor set). Digests let two runs compare the set
    without storing who is in it.
    """
    owners: Counter[str] = Counter()
    for p in paths:
        row = git_rows.get(p)
        name = row and row.get("primary_owner_name")
        if not name:
            continue
        person = resolve(name, row.get("primary_owner_email"))
        if person and not resolve.is_bot(person):
            owners[person] += 1
    owned = sum(owners.values())
    main: list[str] = []
    held = 0
    ranked = sorted(owners.items(), key=lambda kv: (-kv[1], kv[0]))
    for person, count in ranked:
        if held * 2 > owned:
            break
        main.append(person)
        held += count
    # Keep the deterministic main set for activity checks. A tie split by the
    # majority cutoff carries no ownership signal in the diff, however.
    margin = (
        [person for person, count in ranked if count == owners[main[-1]]]
        if main and len(main) < len(ranked) and ranked[len(main)][1] == owners[main[-1]]
        else []
    )
    recent_authors = {resolve(c["author_name"], c["author_email"]) for c in commits}
    return {
        "owned_files": owned,
        "owner_count": len(owners),
        # Without a key there is nothing safe to compare, so no set is kept.
        "main_owners": sorted(_keyed(key, k) for k in main) if key else None,
        "margin_tied_owners": sorted(_keyed(key, k) for k in margin) if key else None,
        "active_main_owners": sum(1 for k in main if k in recent_authors),
        "recent_commits": len({c["sha"] for c in commits}),
        "recent_capped": capped,
        "window_days": RECENT_DAYS,
    }


def _component_decisions(
    paths: list[str], governing: dict[str, list[tuple[str, str]]], stale: set[str]
) -> dict[str, Any]:
    ids = sorted({d for p in paths for d, _ in governing.get(p, ())})
    return {"governing": len(ids), "stale": [d for d in ids if d in stale]}


def _component_contracts(
    paths: list[str], contracts: dict[str, dict[str, int]] | None
) -> dict[str, Any]:
    if contracts is None:
        return {"basis": "unavailable"}
    provided: dict[str, int] = {}
    for p in paths:
        for cid, n in contracts.get(p, {}).items():
            provided[cid] = provided.get(cid, 0) + n
    return {"basis": "measured", "provided": dict(sorted(provided.items()))}


async def repo_facts(session: Any, repository_id: str) -> dict[str, Any]:
    """Repository-wide facts the file-level kinds diff: high security findings,
    high health findings on production files, and the health snapshot current
    at this run (whose per-file scores the band rule reads)."""
    return {
        "definition": REPO_ROW,
        "security": await _security_facts(session, repository_id),
        "health": await _health_facts(session, repository_id),
    }


async def _tracked(
    session: Any, query: Any, keyed: Callable[[Any], tuple[str, list[Any]] | None], version: int
) -> dict[str, Any]:
    """The findings of *query* as *keyed* maps each row (``None`` drops it).

    Rows are read in chunks and the read stops after the chunk that passes
    the cap. A ``LIMIT`` would count rows that *keyed* drops or that share a key,
    and so could store a partial set as measured. Those rows are still read,
    but only one chunk is held at a time.
    """
    found: dict[str, list[Any]] = {}
    # Without ``yield_per`` the ORM fetches every row before the first chunk.
    rows = await session.stream(query.execution_options(yield_per=FINDING_CHUNK))
    try:
        async for chunk in rows.partitions():
            found.update(item for row in chunk if (item := keyed(row)) is not None)
            if len(found) > MAX_TRACKED_FINDINGS:
                return {"basis": "capped", "version": version}
    finally:
        await rows.close()
    return {"basis": "measured", "version": version, "findings": dict(sorted(found.items()))}


async def _security_facts(session: Any, repository_id: str) -> dict[str, Any]:
    """The working tree's high security findings by a line-independent key.

    The scanner already rates a match in test, docs or sample code low and
    scans generated and vendored code for secrets only, so a high finding is
    one the code's origin does not explain away. The key is
    :func:`~repowise.core.analysis.security.fingerprint.fingerprint_of` over the
    masked snippet without the matched text, which stored rows do not keep.
    Ceiling: a different key pasted over an identical masked line keeps its key.
    The last value is the same fingerprint without the path, which pairs a
    finding with itself when its file is renamed (``diff._new_findings``).
    """
    from repowise.core.analysis.security.fingerprint import fingerprint_of
    from repowise.core.analysis.security.patterns import SECURITY_SCANNER_VERSION
    from repowise.core.persistence.models import SecurityFinding

    query = select(
        SecurityFinding.file_path,
        SecurityFinding.kind,
        SecurityFinding.severity,
        SecurityFinding.snippet,
        SecurityFinding.line_number,
    ).where(
        SecurityFinding.repository_id == repository_id,
        func.coalesce(SecurityFinding.commit_sha, "") == "",
        SecurityFinding.severity.in_(sorted(SECURITY_SEVERITIES)),
    )

    def keyed(r: Any) -> tuple[str, list[Any]]:
        snippet = r.snippet or ""
        content = fingerprint_of("", r.kind, snippet)
        key = fingerprint_of(r.file_path, r.kind, snippet)
        return key, [r.kind, r.severity, r.file_path, r.line_number, content]

    return await _tracked(session, query, keyed, SECURITY_SCANNER_VERSION)


async def _health_facts(session: Any, repository_id: str) -> dict[str, Any]:
    """Open high health findings on production files by public id, and the
    newest health snapshot.

    Only findings the default queue keeps (``queue_eligible``): its ladder
    leaves out history-only markers (a prior defect, change entropy), which
    move with git history rather than with an edit, and test, tooling,
    generated and vendored code.
    """
    from repowise.core.analysis.health.finding_identity import FINDING_ID_VERSION
    from repowise.core.code_origin import origins_of
    from repowise.core.persistence.models import HealthFileMetric, HealthFinding, HealthSnapshot

    query = (
        select(
            HealthFinding.public_id,
            HealthFinding.file_path,
            HealthFinding.biomarker_type,
            HealthFinding.severity,
            HealthFinding.function_name,
            HealthFileMetric.code_origin,
        )
        .outerjoin(
            HealthFileMetric,
            (HealthFileMetric.repository_id == HealthFinding.repository_id)
            & (HealthFileMetric.file_path == HealthFinding.file_path),
        )
        .where(
            HealthFinding.repository_id == repository_id,
            HealthFinding.status == "open",
            HealthFinding.public_id.is_not(None),
            HealthFinding.queue_eligible.is_(True),
            HealthFinding.severity.in_(sorted(HEALTH_SEVERITIES)),
        )
    )

    def keyed(r: Any) -> tuple[str, list[Any]] | None:
        path = r.file_path
        if origins_of([path], {path: r.code_origin})[path] != "production":
            return None
        return r.public_id, [r.biomarker_type, r.severity, path, r.function_name]

    facts = await _tracked(session, query, keyed, FINDING_ID_VERSION)
    facts["snapshot_id"] = await session.scalar(
        select(HealthSnapshot.id)
        .where(HealthSnapshot.repository_id == repository_id)
        .order_by(HealthSnapshot.taken_at.desc(), HealthSnapshot.id.desc())
        .limit(1)
    )
    return facts
